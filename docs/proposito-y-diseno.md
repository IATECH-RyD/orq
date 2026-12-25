# orq: para qué existe y cómo debe comportarse

Este documento explica **por qué existe orq**, **qué garantías debe dar** y **qué decisiones se tomaron a
propósito**. Está pensado para quien vaya a revisarlo o cambiarlo, sea una persona o un modelo de otro
laboratorio. El mapa del código está en `docs/arquitectura.md` y el uso diario en el `README.md`; aquí está lo
que esos dos dan por sabido.

Cada garantía dice **dónde se cumple en el código**. Si el código y este documento no coinciden, uno de los
dos está mal, y averiguar cuál es parte de cualquier revisión.

---

## 1. El problema

orq nace de trabajar en proyectos grandes (un juego en Unity, el propio orq, webs) con agentes de IA de varios
laboratorios a la vez. Esto falla cuando se trabaja con un solo agente o con varios sin coordinar:

1. **Un modelo que se revisa a sí mismo comparte sus puntos ciegos.** El mismo entrenamiento que le hizo
   escribir un error le hace leerlo como correcto. Un modelo de otro laboratorio falla en otros sitios.
2. **La persona es el cuello de botella.** Si cada paso necesita a alguien leyendo, el trabajo avanza al ritmo
   de esa persona. Pero si nadie revisa, entra en el proyecto lo que el agente dijo que hizo, no lo que hizo.
3. **Las afirmaciones sin prueba se cuelan.** Un agente dice «las pruebas pasan», «la causa es X» o «no
   hay más usos», y se da por bueno. En el proyecto piloto se aceptaron tres causas falsas en una semana.
4. **Varios agentes en paralelo se pisan.** Comparten la carpeta, la rama, Unity, el teléfono de pruebas.
5. **Las cuotas son de cada laboratorio y se agotan.** Sin gobierno, tres agentes de un mismo laboratorio
   agotan su ventana de 5 horas antes de tiempo y lo que estaba a medias se pierde.
6. **El contexto se malgasta.** Cada agente que recibe «todo el proyecto» paga por leer lo que no necesita.
7. **Elegir modelo es adivinar.** Sin medir, no se sabe qué modelo y qué esfuerzo bastan para qué trabajo.

## 2. Qué es orq (y qué no)

**Es** la entrada única a un proyecto. Se abre en una carpeta y se habla con un **Maestro**: una conversación
larga con el modelo y la CLI que elijas (Claude Code, agy/Gemini, Codex, un modelo local). El Maestro responde
él mismo o reparte **tickets** a **agentes** de cualquier laboratorio. Cada ticket pasa **compuertas
deterministas** y lo **revisa a ciegas otro laboratorio**. La persona decide lo que importa, desde la terminal
o desde el teléfono.

**No es:**
- **Un modelo ni una CLI nueva.** Lanza los binarios oficiales sin modificar, como procesos hijos, y cada uno
  gestiona su propia sesión.
- **Un servicio en la nube.** Corre en el ordenador de la persona. El relé del teléfono solo lleva mensajes
  cifrados que no puede leer.
- **Un agente autónomo.** Integrar, aprobar, borrar y publicar son decisiones de la persona. El piloto
  automático solo delega lo rutinario, y siempre dentro de límites escritos (sección 4).
  La única excepción es el **poder pleno** (`orq piloto pleno`): una delegación total, escrita, con plazo
  (como mucho 24 horas), que solo enciende la persona. Mientras dura, el Maestro **es** un agente autónomo:
  puede todo lo que puede la persona con orq (integrar, publicar, aprobar, cerrar, borrar carpetas, contestar
  preguntas y permisos, cambiar claves sensibles del perfil) menos encender el modo, alargarlo o cambiar su
  objetivo. La persona lo decidió así por escrito: «sin ningún límite salvo encenderlo y alargarlo». Lo que le
  queda es el rastro de todo lo hecho (`orq piloto pleno resumen`) y apagarlo cuando quiera.
- **Algo atado a un proyecto.** Lo propio de cada proyecto (compuertas, rutas de riesgo, roles, cerrojos) vive
  en su perfil, no en el núcleo.

Para el Maestro, la referencia es la **paridad**: hablar con el Maestro debe equivaler a hablar con Claude
Code o con agy directamente, con todas sus herramientas, más lo que orq añade. Si una función ya la ofrecen
esas CLI (retomar una conversación, memoria del proyecto, control del contexto), orq no debe quitarla ni
hacerla peor.

## 3. Garantías (invariantes)

Romper cualquiera de estas reglas es un fallo grave, aunque las pruebas pasen.

| # | Garantía | Por qué | Dónde se cumple |
|---|---|---|---|
| G1 | **Binarios oficiales sin modificar.** orq no toca credenciales ni intermedia sesiones de ningún laboratorio, y nunca usa `--dangerously-skip-permissions`. | Términos de servicio de cada laboratorio. Seguridad. | `adapters/*.py`. La búsqueda `dangerously` en `src/` no encuentra nada. |
| G2 | **El código que entra al proyecto lo revisa otro laboratorio.** Lo que cuenta es el laboratorio del modelo, no la CLI: agy también sirve modelos de Anthropic. La auditoría del mismo laboratorio (`audit_only` o `spec_review` con `--mismo-laboratorio`, cuando no queda otro) no es una excepción a esto: queda marcada siempre como NO independiente y su veredicto nunca cuenta como aprobación ni puntúa. | Puntos ciegos no correlacionados (problema 1). | `core/review.py` (`authorship`, `lab_rule_violation`, `audit_independence`), `core/labs.py`, `core/integrate.py` (solo lee los veredictos del propio ticket), `core/evaluacion.py`. |
| G3 | **El revisor trabaja a ciegas.** Ve el diff leído de objetos de git, los criterios y el resultado de las compuertas. Nunca ve el informe ni la justificación del autor. | Si lee el razonamiento del autor, se deja convencer por él. | `core/context.py` (`review_brief`), `core/scheduler.py` (copia del commit para el revisor). |
| G4 | **Las citas de los hallazgos se comprueban sin ningún modelo.** Un hallazgo cuyo `archivo:línea` o cita literal no existe en el commit se descarta y se cuenta. Si la cita existe una sola vez en el archivo pero en otra línea (y es lo bastante larga), orq corrige la línea y lo anota. | Un revisor también inventa. Sus hallazgos son material a verificar, no un veredicto. | `core/review.py` (`verify_findings`). |
| G5 | **Compuerta antes que revisor.** Si fallan las pruebas, el alcance o la compilación, el trabajo vuelve al autor sin gastar tokens de revisión (si solo se repitieron las compuertas con `orq ticket compuertas`, se para para la persona). | No pagar por revisar lo que una máquina ya rechaza. | `core/scheduler.py` (`_gates` antes de `_one_review`). |
| G6 | **Aislamiento.** Cada ticket trabaja en su propia carpeta y rama. El estado de orq vive fuera del repositorio. Los cerrojos con nombre ordenan lo que no se puede compartir (Unity, el teléfono, y en cada proyecto su `main`), con una sola cola por clase y llegada. | Problema 4. Además, no ensuciar `git status` de ningún proyecto. | `core/worktrees.py`, `paths.py`, `core/locks.py`, `core/write_guard.py`. |
| G7 | **Lo irreversible lo decide la persona.** Aprobar, integrar, cerrar, cancelar, borrar carpetas, contestar decisiones y encender el piloto. orq no hace push salvo que el perfil lo pida (`[integrate] push`, desactivado por defecto) o se pida al integrar (`--publicar`) o suelto con `orq publicar` (de la persona; el Maestro, solo con el poder pleno y `--motivo`; un agente, nunca), y nunca fuerza nada. **Excepción escrita: el poder pleno.** La persona puede delegarlo todo en el Maestro durante un plazo de como mucho 24 horas (`MAX_HOURS`, una constante del código, no una clave del perfil). Encenderlo, alargarlo o cambiar su objetivo sigue siendo solo suyo, también con el modo activo, igual que dar a otro dispositivo el control de la sesión. Todo lo hecho con él queda en un rastro, y lo que no se puede anotar no se hace. | La persona es responsable de lo que entra y se publica; si delega, lo hace por escrito, con plazo y sabiendo qué se hizo. | `adapters/base.py` (`PERSON_ONLY`), `core/caller.py` (`refusal`, `kept_by_person`), `config.py` (`push: bool = False`), `core/pleno.py` (`active_in`, `problem`, `record`, `still_on`), `core/integrate.py` (`integrate`, `_publish`), `core/publicar.py`. |
| G8 | **Lo que escribe un agente es un dato, no una instrucción.** Nada de un diff, un informe o un veredicto se ejecuta como orden de orq ni cuenta como aprobación de la persona. | Inyección de instrucciones. | Todo el flujo. Merece revisión específica (sección 9). |
| G9 | **Cada agente recibe solo lo suyo:** rol, encargo, herramientas, carpeta. Lo que no está en el encargo, el agente no lo sabe. | Problema 6. También que el trabajo se pueda reproducir. | `core/context.py`, `core/kit.py`. |
| G10 | **Toda afirmación lleva su prueba.** Las entregas enlazan su evidencia (registros de compuertas, capturas) y dicen quién la verificó. | Problema 3. | `core/deliveries.py`, `core/evidencia.py`. |
| G11 | **Las cuotas se gobiernan.** Hay un tope de agentes por laboratorio. Por encima de un umbral de uso, orq deja de lanzar trabajo; lo cortado queda en `PAUSA CUOTA` y sigue solo cuando la ventana se reinicia. La persona elige ambos límites por sesión. | Problema 5. | `core/quota.py`, `core/resume.py`, `config.py` (`max_agents_per_lab`, `stop_at`, `stop_at_engine`). |
| G12 | **Ningún laboratorio sale favorecido por diseño.** Un Maestro o un agente de Gemini debe tener lo mismo que uno de Claude, salvo lo que la CLI de su laboratorio no permita. | Comparar modelos solo tiene sentido si las condiciones son iguales. | `adapters/agy.py`, `core/agy_hook.py` frente a `adapters/claude.py`. |
| G13 | **La evaluación de modelos es determinista y está versionada.** Mismos datos, misma tabla. Cada cambio de método sube la versión. | Si no se puede reproducir, no se le puede creer. | `core/evaluacion.py`, `core/exploracion.py`, `docs/evaluacion-modelos.md`. |
| G14 | **Nada se pierde.** Cancelar o fallar conserva la rama y la carpeta. Borrar exige una orden explícita de la persona. | El trabajo de un agente cuesta dinero y cuota. | `ordenes/ticket_ciclo.py` (`ticket cancel`), `ordenes/ramas.py` (`worktree remove`). |

## 4. Quién hace qué

- **La persona.** Pide objetivos, contesta decisiones, aprueba e integra, y elige los límites de la sesión
  (agentes por laboratorio y tope de cuota por motor) desde la app. Puede encender el piloto automático.
- **El Maestro.** Habla con la persona, parte el trabajo en tickets, elige autor y revisor, lee entregas y
  escalados, y propone. Tiene las herramientas de su CLI. No puede hacer lo que G7 reserva a la persona,
  salvo excepciones acotadas y escritas:
  - aceptar un ticket de solo lectura cuyo informe ya responde lo pedido, y solo con el piloto encendido;
  - subir el presupuesto de un ticket hasta un techo del perfil.

  Las dos dejan el motivo en el historial.

  Con el **poder pleno** encendido por la persona (`orq piloto pleno [--horas N] [--objetivo "…"]`), el Maestro
  puede, hasta que caduque, todo lo que G7 reserva a la persona, menos encender el modo, alargarlo, cambiar su
  objetivo o dar a otro dispositivo el control de la sesión (`orq rc start|home|pair|wake|app`):
  - integra sea cual sea `[integrate] by`, también lo reservado, lo de riesgo con menos revisores y lo que no
    tiene aprobación. Cada condición que se salta exige `--motivo`. Puede pedir el push (`--publicar`);
  - las preguntas con opción recomendada quedan contestadas con ella al crearse, sin avisar a la persona; las
    demás las contesta con motivo;
  - contesta los permisos de los agentes, también lo que antes le estaba vedado (red, instalar, fuera de la
    carpeta, secretos), con motivo, y también «Permitir siempre»;
  - cambia claves sensibles del perfil y aplica sus decisiones pendientes.

  Las compuertas, el revisor de otro laboratorio y G1 no cambian. Lo que la persona tampoco puede (forzar un
  push, integrar con las compuertas en rojo) sigue sin poderse. Mientras dura, el piloto automático cuenta como
  encendido, y eso es lo único que ganan un autor o un revisor: los autores que arrancan con el modo activo
  trabajan en el modo automático de su motor (lo rutinario corre solo, lo delicado se rechaza con su motivo);
  al acabar, también si se apagó desde otro proceso, la sesión abierta (la interfaz, `orq work`, `orq run`)
  devuelve a los autores en marcha a lo que diga el piloto de la persona. Ninguna orden de la persona se abre a
  un agente. Solo vale para el Maestro de ese proyecto (el de otro proyecto con `-C` no lo tiene, ni para
  cerrar con `orq ticket aceptar`), y la sesión de `orq remote` cuenta como el Maestro, no como la persona.
  Una integración que el Maestro pidió con él y que orq aún no ha fusionado cuando el modo acaba no se hace ni
  se publica: ni la que esperaba su cerrojo ni la que estaba en sus compuertas de integración (se para justo
  antes de avanzar la rama). Queda en el historial del ticket y en el rastro, y un ticket escalado que el
  Maestro aceptó como estaba vuelve a escalado. Si la fusión ya se hizo con el modo activo, el resto del
  cierre sigue: el push pedido con `--publicar` solo se hace si el modo sigue activo, pero si el perfil dice
  `[integrate] push = true` ese push es del perfil, no del modo, y se hace. Lo que el Maestro podía integrar
  sin el modo (`[integrate] by = "maestro"`, aprobado, limpio y sin publicar) no depende de él. Todo queda en
  `pleno.jsonl`, y `orq piloto pleno resumen` lo enseña separando lo que sigue vigente después: las reglas
  «Permitir siempre», las claves sensibles cambiadas o revertidas y la memoria aplicada.
- **El autor.** Hace el trabajo en su carpeta, dentro del encargo. Si le falta un permiso, no busca un rodeo:
  lo dice con una marca («BLOQUEADO POR PERMISO») y orq decide quién contesta. Si el encargo es imposible como
  está escrito, lo devuelve con la marca «NECESITA OTRO PLAN» y evidencia que orq comprueba sin modelo (que
  nombre un archivo de su carpeta o cite la salida de una orden, no que tenga razón); decide el Maestro.
- **El revisor.** Es de otro laboratorio y trabaja en solo lectura y a ciegas. Devuelve un veredicto con
  hallazgos citados por gravedad, más lo que no pudo comprobar. Hay tres modos:
  - `blind_audit`: auditoría ciega de lo entregado;
  - `spec_review`: revisa una especificación antes de implementar;
  - `validator`: escribe pruebas contra la especificación, no contra la implementación.
- **El revisor sombra.** Un revisor más barato que revisa la misma entrega en paralelo, en la mitad de los
  tickets y solo en la ronda 0 (`[evaluacion] sombra`, `sombra_rondas`). No bloquea nada. Sirve para medir si
  un revisor barato habría visto lo mismo.
- **orq.** Planifica, hace cumplir el orden, comprueba citas y compuertas, mide y avisa. orq no opina: todo lo
  que hace sin un modelo es determinista.

## 5. El recorrido de un ticket

1. **Se crea** (`orq ticket new`) con un tipo, un encargo, un autor, un revisor de otro laboratorio y una
   dificultad. Según el tipo:
   - `implement` y `spike` cambian código;
   - `research`, `audit_only` y `spec_review` solo leen; un `research` creado con `--web` además busca y abre
     páginas: es un lector con el código y red, se pide por ticket y nunca por defecto;
   - `asset` genera recursos;
   - `validator` escribe pruebas.

   orq estima la dificultad previa por lo que nombra el encargo.
2. **Se prepara:** toma sus cerrojos (los de `[locks] per_launch` no: los toma cada orden que los usa) y crea su carpeta desde la rama del proyecto.
3. **Trabaja el autor.** Al terminar, orq comprueba si escribió alguna marca. El ticket escala si pide un
   permiso, si no pudo corregir o si pide otro plan (sin evidencia comprobable vuelve a él, como una ronda; sin
   rondas, la marca se ignora).
4. **Compuertas.** Si la rama del proyecto avanzó, primero pone el trabajo al día encima de ella, para que se
   revise lo que de verdad se integrará: con un rebase si la rama es lineal, y fusionando la rama del proyecto
   en ella si ya tiene commits de fusión (un choque resuelto, que un rebase perdería) o si el rebase choca. De
   una rama hecha sobre el trabajo de otro ticket ya integrado, solo sus propios commits quedan encima.
   Después ejecuta las compuertas del perfil y del ticket. Con
   `[integrate] reuse_gates`, una compuerta que ya pasó sobre exactamente el mismo árbol de git, con la misma
   definición y hace menos de `reuse_gates_minutes`, no se repite y lo dice (`core/reuso.py`): solo se anotan
   pasos buenos sobre una carpeta sin cambios por confirmar antes y después de correr, y las compuertas con
   `locks` o `needs` no se reutilizan salvo `reusable = true`. Límite declarado: no se comparan variables de
   entorno, archivos ignorados por git ni versiones de herramientas, y la compuerta reutilizada al integrar ya
   no corre en la carpeta limpia de integración (un paso que dependía de un archivo ignorado o generado no se
   detecta).
   Una compuerta con `retry_cmd` que falla (y no por tiempo) se repite una vez, sin modelo
   (`core/reintento.py`); si pasa, sigue como pasada **inestable**, escrita en el historial, en la evidencia del
   revisor, en el paso de integración y en la ficha, y nunca anotada para `reuse_gates`. No hay reintento que
   valga tras una pasada que cambió archivos que git sigue o movió `HEAD`: se comprobaría otra cosa que el commit. Límite declarado: lo que
   el reintento demuestra es lo que ejecute `retry_cmd` (con `--lf` de pytest, solo las pruebas que fallaron, así
   que un fallo real intermitente o que dependa del orden puede pasar): por eso lo decide la persona y todo queda
   a la vista.
   Si una compuerta falla por algo ajeno al cambio, `orq ticket compuertas` (la persona o el Maestro) las repite
   sobre la rama tal como está, sin turno del autor ni ronda (`core/compuertas.py`): si pasan, el ticket sigue
   como tras unas compuertas buenas (si su revisor pide cambios, entonces trabaja el autor); si no, se para para
   la persona con el registro de la compuerta que falló. Lo aprobado es el commit que había en la rama, y si no
   es el que se entregó, se dice y lo revisa su revisor. Solo vale para un escalado por una compuerta (o porque
   el autor, devuelto por una, contestó que no podía corregirlo sin tocar nada), no para uno con el trabajo a
   medias.
5. **Revisión ciega.** Si el revisor pide cambios con hallazgos bloqueantes de cita verificada, el ticket pasa
   a corrección con esos hallazgos, hasta `max_rounds` (2 por defecto). Después, escala. Desde la ronda 1, el
   mismo revisor retoma su conversación cuando su CLI lo permite. Recibe sus hallazgos anteriores (no lo que el
   autor dijo de ellos) y, en `.orq/CAMBIOS.patch`, solo lo que cambió desde su revisión. Verifica primero lo
   que pidió; fuera de eso solo informa de lo bloqueante o mayor.
6. **Te espera.** La persona ve qué se hizo, cómo se revisó y cuánto costó. Aprobarlo (con
   `orq ticket approve`, en la interfaz o en el teléfono) no lo cierra mientras su trabajo no esté integrado:
   queda esperando la integración.
7. **Integración** en un solo commit, en una carpeta aparte. Pasa las compuertas de integración (con
   `reuse_gates`, salta las que ya pasaron sobre ese mismo árbol, como el de una rama que estaba al día), avanza
   la rama solo si es *fast-forward* y luego ejecuta los pasos de cierre, que siempre corren. Con varios esperando, «Integrar todos»
   (`orq ticket integrate --todos`, `core/lote.py`) calcula el orden (primero la rama sobre la que se hizo
   otra, luego por llegada), lo ensaya con git sin tocar el repositorio, deja fuera y nombrado lo que choca y
   lo enseña antes de empezar; luego los integra de uno en uno, cada uno con sus compuertas, y si uno no se
   integra no intenta los que quedan. Lo integrado no se deshace, y la persona recibe un solo aviso del lote.
   Una rama hecha sobre otra que ya entró como un solo commit no se integra si la fusión perdería algo de lo
   que cambia de la primera (`lote.stacked_loss`): se dice, y vuelve a la cola (`orq ticket requeue`), donde
   orq pone encima de la rama del proyecto solo sus propios commits antes de las compuertas. Fusionar la rama
   del proyecto en ella devolvería lo perdido, y un autor no fusiona.

Los estados y sus transiciones están en `core/models.py` (`TRANSITIONS`). Cualquier cambio de estado pasa por
`mailbox.transition`, que rechaza las transiciones que no están permitidas.

## 6. Medir los modelos

orq existe también para **dejar de adivinar** qué modelo usar (problema 7). Para eso registra cada ejecución
(tokens, coste, rondas, veredictos, si se integró o se revirtió) y saca una tabla por modelo, esfuerzo, tipo
de ticket y dificultad (`orq ranking`). El método v3 añade:
- **Exploración determinista:** un porcentaje de tickets lo hace el escalón de modelo inmediatamente más
  barato. Si sale mal, se rescata con el modelo pedido.
- **Revisor sombra** (sección 4).
- **Dificultad previa** frente a la declarada.
- **Exámenes sembrados:** un fallo conocido metido en un commit real, para medir qué revisor lo encuentra.

El objetivo es que, con datos suficientes, cada ticket vaya al modelo más barato que lo resuelve igual de
bien. Ahí está el ahorro de tokens de verdad. Hoy orq **gasta más** por ticket que un agente solo, porque
paga revisión y compuertas a cambio de fiabilidad.

Los riesgos conocidos del método son tres:
- pocas muestras por casilla;
- modelos que cambian cada mes y dejan los datos viejos;
- optimizar lo que aprueba el revisor en vez de lo que la persona considera bueno.

El detalle está en `docs/evaluacion-modelos.md`.

## 7. El teléfono

La sesión se puede llevar desde una app Android o desde el navegador, a través de un **relé** que no lee nada.
Todo va cifrado de extremo a extremo con una clave que solo tienen el ordenador y los teléfonos emparejados.
Cada orden va firmada por el dispositivo, y la puerta de la app exige la huella. El protocolo está en
`docs/protocolo-rc.md`.

El teléfono es la forma normal de contestar «Te esperan» cuando la persona no está delante del ordenador. Por
eso los avisos están escritos para alguien que está en otra parte.

## 8. Decisiones tomadas a propósito

| Decisión | Alternativa descartada | Motivo |
|---|---|---|
| Lanzar las CLI oficiales como procesos | Llamar a las API directamente | Términos de servicio de las suscripciones. Además, así se heredan las herramientas, los permisos y las mejoras de cada CLI. |
| Separar laboratorios por el modelo | Separarlos por la CLI | agy sirve modelos de Anthropic. |
| Guardar el estado fuera del repositorio | `.orq/` dentro del proyecto | Que el proyecto no cambie nada para empezar a usar orq. |
| No instalar ningún servicio | Un demonio permanente | La sesión solo vive mientras está abierta (terminal u `orq rc`). No hay nada que instalar ni que se quede corriendo solo. |
| Que el revisor lea objetos de git | Que lea la carpeta del autor | Lo que se revisa es exactamente lo que se integra. |
| Integrar con squash en una carpeta aparte, solo *fast-forward* | Fusionar en la carpeta del proyecto | No tocar el checkout de la persona ni el Editor de Unity abierto. |
| Cambiar de laboratorio con el visto bueno de la persona o el piloto | Cambiar de laboratorio solo cuando falta cuota | Cambiar de laboratorio cambia quién revisa a quién (G2). |
| No usar dependencias en el relé ni en el cliente web | Usar frameworks | Superficie de ataque mínima en lo que maneja claves y está expuesto a internet. |
| Poder pleno: delegación total con plazo, que solo enciende la persona (D-009) | Una lista de cosas que el Maestro puede hacer solo, o un tope de horas en el perfil | La persona lo pidió «sin ningún límite salvo encenderlo y alargarlo». Un tope en el perfil lo podría subir quien tiene terminal; una constante del código, no. Lo que le queda a la persona es el rastro, que no puede fallar en silencio. |

## 9. Debilidades conocidas y preguntas abiertas

Se dicen aquí para que una revisión no las presente como un descubrimiento, y para que proponga cómo
resolverlas.

1. **Coste por ticket.** Un ticket mediano leyó de 6 a 9 millones de tokens (sobre todo de caché) y costó entre
   3 y 5 dólares de equivalente de API. Desde la 0.11.1, el revisor de la ronda 1 en adelante retoma su sesión y
   mira solo lo nuevo. Desde la 0.11.2, lo que el ticket nombra con `--context` el revisor lo consulta en su copia
   en vez de leerlo entero. En la ronda 0, autor y revisor siguen leyendo el código cada uno por su cuenta.
   Una corrección del autor retomaba su conversación entera y costaba casi lo mismo que construir. Con
   `[limits] fresh_correction_at` (apagado por defecto), un autor cuya última llamada leía más que el umbral
   corrige en una sesión limpia: su encargo entero más un relevo con su entrega, su rama y el motivo
   (`core/scheduler.py`, `_clean_correction`). Lo cortado y la primera pasada siguen reanudando. Las notas se
   siguen tomando una sola vez y van en un mensaje o en el otro.
   - ¿Corrige igual de bien un autor sin la conversación en la que construyó? `RunRecord.fresh` y la ficha de
     `retro.jsonl` permiten compararlo.
   - ¿Qué contexto se podría compartir sin romper G3?
   - ¿Retomar la sesión hace que el revisor se fije solo en sus hallazgos y deje pasar fallos nuevos?
2. **Partir bien el trabajo depende del Maestro.** orq rinde con tickets bien cortados y verificables, y
   rinde menos con decisiones de arquitectura o con trabajo visual que necesita ir probando.
3. **Depende del comportamiento interno de cada CLI** (formato de stream, hooks, modos de permisos), que
   cambia entre versiones sin avisar.
4. **Escalados de más.** Un ticket se para a esperar a la persona cuando no hacía falta: un permiso
   secundario, un choque de merge que orq podía resolver solo.
5. **El revisor también se equivoca.** G4 descarta las citas inventadas, pero no un hallazgo con cita real y
   razonamiento falso.
6. **Pocos datos para la evaluación**, y caducan cuando cambian los modelos.
7. **Superficie de permisos.** Los autores escriben solo en su carpeta. Los lectores de Claude tienen solo
   Read, Grep y Glob, sin shell: Claude Code compara sus reglas por prefijo de texto y un shell filtrado así se
   burla con comillas o tabuladores. Lo que pedirían a git (qué commit leen, qué cambió) va en su encargo. Los
   lectores de agy tienen shell, filtrado por un hook de orq (`core/agy_hook.reads_only`), que lee cada palabra
   como la shell y solo admite una lista de caracteres y de órdenes; el mismo hook le deniega buscar en internet
   si su ticket no lleva `--web`. Es el punto más delicado: una opción que
   ejecuta programas o escribe (`--open-files-in-pager`, `-c core.fsmonitor=…`, `rg --pre`, `sort -o`), una
   regla de comillas de PowerShell que no se haya previsto o una ruta con rodeos podría saltárselo.
8. **orq es grande,** y su suite de pruebas es larga. ¿Qué sobra?
9. **Windows primero.** Partes del manejo de procesos y de las rutas están probadas sobre todo en Windows.

## 10. Encargo para un revisor externo

Si eres un modelo al que se le pide revisar orq:

**Qué buscamos, por orden:**
1. Formas de **romper alguna garantía de la sección 3**: un camino del código donde un agente pueda aprobar,
   integrar, publicar, salir de su carpeta, leer lo que no debe o ver la justificación del autor. También
   donde la regla de laboratorios se pueda burlar.
2. **Fallos de concurrencia y de estado:** dos sesiones o dos tickets sobre lo mismo, una caída a mitad de
   integrar, transiciones imposibles, reanudaciones que repiten trabajo.
3. **Gasto innecesario de tokens o de cuota** que se pueda quitar sin perder garantías.
4. **Escalados que no necesitan a la persona**, y decisiones que sí deberían llegarle y no le llegan.
5. **Simplificaciones:** código, conceptos u opciones que sobran.
6. **Diseño:** algo de las secciones 2, 4 u 8 que creas equivocado. Argumenta contra el motivo escrito.

**Cómo entregarlo:**
- Cada hallazgo con:
  - archivo y línea;
  - la cita literal del código;
  - el mecanismo (qué pasa, paso a paso, y con qué entrada);
  - la gravedad: bloqueante, mayor o menor;
  - la propuesta mínima.
- Separa lo que **comprobaste** (leíste el código o lo ejecutaste) de lo que **supones**.
- Sin hallazgos genéricos («añadir más pruebas», «mejorar el manejo de errores») salvo que nombres el caso
  concreto que falla.
- Si algo de este documento no coincide con el código, eso también es un hallazgo.

**Fuera de alcance:** estilo, idioma de los comentarios, formato. La elección de Python, Textual o Bun no
entra, salvo que demuestres un problema concreto.

Cada hallazgo se verificará contra el código antes de cambiar nada. Uno que no se sostenga se descarta, igual
que hace orq con sus propios revisores (G4).
