# Novedades de orq

Lo que cambia para un Maestro en cada versión, de la más nueva a la más antigua. orq se lo cuenta una vez al
Maestro que ya estaba trabajando cuando se actualizó. Cada entrada dice qué puede hacer ahora y con qué orden,
qué dejó de pasar y qué costumbre sobra.

## 0.17.0 (2026-12-25)
- **Al actualizar.** Reinicia las sesiones de orq abiertas. La app y el relé no cambian.
- **El autor puede devolver un encargo.** Si es imposible sin cambiar lo pedido o las rutas permitidas, lo dice con
  `NECESITA OTRO PLAN:` y evidencia comprobable (un archivo que existe en su carpeta o una salida citada): el
  ticket escala sin gastar compuertas ni revisión y te llega el motivo con la evidencia. Sin evidencia vuelve a
  su autor y cuenta como ronda. Comprueba la evidencia y no lo relances igual: cambia el alcance
  (`orq ticket alcance`), los criterios o el plan.
- **agy no arranca sin su gancho.** Si orq no puede ponerlo, el autor no se lanza y el ticket escala con el
  archivo que falló; tampoco arrancan el Maestro de agy ni `orq ask`. Arregla `.agents/hooks.json` y vuelve a
  encolar.
- **Leer con git.** `git difftool`, `git blame --contents`, `git grep -f`, `git diff -O` y `git ls-files -X` ya no
  cuentan como lectura, y `orq lock run` lo comprueba igual. `git grep -n TODO` y `git branch --merged main` pasan
  donde nadie contesta.
- **Si git no contesta.** Con el ordenador muy cargado, orq vuelve a preguntar y, si sigue sin poder leer, se para
  y lo dice: al integrar ya no avisa de que la rama «cambió mientras tanto», al entregar no se salta el alcance ni
  las compuertas ni gasta una ronda del autor (repite con `orq ticket compuertas`), y no publica una rama sin
  saber en qué commit está.
- **Menos procesos.** Integrar, aprobar y «Integrar todos» lanzan bastantes menos procesos de git, algo que en
  Windows se nota.

## 0.16.0 (2026-12-25)
- **Al actualizar.** Reinicia las sesiones de orq abiertas. Lo de la app llega con el APK 0.10.0 y el relé
  desplegado.
- **Teléfono.** `orq telefono <estado|captura|toca|desliza|escribe|tecla|instala|abre|registro|grabar>` prueba una
  app en un Android por USB, de uno en uno con el cerrojo `phone`. Un autor lo usa si su ticket lleva
  `--lock phone`; a ti orq te pregunta a la persona salvo que una regla permita adb. Una compuerta lo usa si la
  lanzó la sesión de la persona, no un `orq run` tuyo. **Costumbre que sobra:** pedir adb a mano con `orq lock run`.
- **Investigar con internet.** `orq ticket new --kind research --web`: el agente también busca y abre páginas
  (con agy, de momento solo busca). Solo al crear el ticket; no se añade después. **Costumbre que sobra:** un
  `spike` solo para poder buscar.
- **Compuertas pesadas.** Como mucho `[limits] max_heavy_gates` (2) a la vez en todo el ordenador, entre todos los
  proyectos, con prioridad baja (`gate_low_priority`); es pesada la que se marca con `[gates.<nombre>] heavy = true`
  o dura más de `heavy_gate_min` minutos. La que espera dice por qué. Las compuertas usan el git real, sin tapar
  lo que va antes en el PATH.
- **Cada autor lee su parte.** El perfil admite `ruta#sección` en sus listas de lectura y `[context] maps`: del
  mapa de arquitectura, cada autor recibe solo las filas de los archivos que su ticket nombra.
- **Reparto del trabajo.** Un autor por defecto. Se reparte entre varios solo con zonas distintas: primero un
  ticket con el contrato, luego los autores en paralelo y al final un ticket de documentación. `orq rsi` y la
  ficha de cada ticket dicen cuántos tickets chocaron al integrarse. **Costumbre que sobra:** pedir a cada autor
  que toque README y novedades.
- **Te despiertas menos.** Lo que no te pide nada ya no abre un turno mientras haya tickets en marcha, y las
  buenas noticias viajan juntas. Tu conversación se compacta sola al pasar de 120.000 tokens
  (`[maestro] compact_tokens = 0` lo apaga), y `orq status` cuenta la caché a su tarifa real.
- **Cuota del revisor.** Un ticket pausado porque su revisor se quedó sin cuota retoma la revisión donde estaba,
  sin repetir el turno del autor ni las compuertas, si la rama no cambió.
- **`orq rsi`.** Mira cada informe una vez, propone como mucho 3 lecciones por informe y no parte una regla por un
  punto y coma.
- **Permisos más estrictos.** Una regla de lectura de git ya no cubre lo que escribe o muta: `git status > x.txt`,
  `--output` y sus formas abreviadas, borrar o crear ramas con `git branch`, `--no-index`, `--ext-diff`,
  `--textconv`, ni una orden con variables, llaves o comodines que la consola vaya a expandir. Dar valor a una
  variable `GIT_…`, a `IFS` o a las que cargan código deja de contar como inofensivo. En PowerShell, `> /dev/null`
  es un archivo. Lo que antes pasaba solo ahora se pregunta: escribe las órdenes de git con sus valores a la vista.
- **Lectores de Gemini.** Un lector de agy solo tiene herramientas de lectura (lista cerrada: lo desconocido se
  deniega), sin `--web` no busca en internet, y si orq no puede instalarle su gancho no arranca: el ticket escala
  diciendo qué archivo falló.
- **Deja de pasar.** Una rama con tildes, eñes o corchetes en sus archivos ya no puede darse por integrada sin
  estarlo; un fallo de git al preguntarlo ya no parece trabajo sin integrar; una compuerta pesada con cerrojos ya
  no espera sin límite; reasignar conserva los minutos por turno.
- **Menos consumo.** orq en reposo trabaja menos, el buzón se lee una vez por tic y no rehace los tickets
  cerrados, y el gancho de los agentes de Gemini gasta un tercio de la CPU por llamada.
- **App y web.** El motivo de espera sale también en Actividad y Espacio, el agente que da vueltas va marcado, y
  se avisa de una línea recolocada, de un plan caducado y de una orden que tarda.
- **Por dentro.** Cada familia de órdenes vive en su archivo de `src/orq/ordenes/` (`cli.py` solo arranca), y las
  pruebas lanzan menos procesos de git.

## 0.15.0 (2026-12-24)
- **Al actualizar.** Reinicia las sesiones de orq abiertas. Para ver lo nuevo en el teléfono hacen falta el relé
  desplegado y un APK nuevo.
- **Por qué espera un ticket.** Cada ticket parado dice el motivo y desde cuándo (plaza, tarjeta, cuota, disco,
  cerrojo, lote, otro ticket), también cuando es su revisor el que no arranca: en `orq status`, `orq ticket show`,
  la terminal, la web y la app. **Costumbre que sobra:** deducirlo mirando cerrojos y cuotas.
- **Tiempo por turno.** `orq ticket tiempo <id> --min <N> --motivo '<por qué>'` cambia los minutos por turno del
  autor y los revisores de un ticket ya creado (rige desde el siguiente turno), y `[limits] turn_timeout_min` fija
  los de los tickets nuevos. **Costumbre que sobra:** cancelar un ticket y crearlo otra vez para darle más tiempo.
- **El agente de cierre no espera plaza.** El agente de cierre de una integración arranca aunque su laboratorio
  tenga todas las plazas ocupadas; si no puede (cuota, tarjeta), a los 30 segundos lo sabéis la persona y tú.
- **Agente que da vueltas.** A las 5 llamadas idénticas seguidas se marca `DA VUELTAS` y te llega un aviso; a las
  12 orq corta el turno y retoma su sesión diciéndole qué repite; si reincide, escala
  (`[limits] loop_warn_at`, `loop_cut_at`).
- **Compuertas de una vez.** Tras fallar una compuerta corren también las cortas (`timeout_min` hasta
  `[limits] gate_after_fail_max_min`, sin cerrojos ni `needs`): el autor recibe todos los fallos en una sola
  corrección.
- **Solapes.** `orq ticket new` avisa si el ticket toca los mismos archivos que otro abierto y sugiere
  `--despues-de`. «Integrar todos» deja fuera al ticket con hallazgos graves cuya cita no se pudo verificar.
- **Citas de los revisores.** Una línea mal contada ya no pierde el hallazgo si el texto citado aparece una sola
  vez en el archivo; el que no se puede comprobar sale como «cita sin verificar».
- **Leer solo una parte.** `--context` admite `ruta#sección` y `ruta:inicio-fin`: el agente recibe solo ese texto.
  La lista de lectura dice cuánto pesa cada archivo y `orq ticket new` avisa si pasa de `[context] warn_tokens`.
- **Te despiertas menos.** Un `implement` aprobado limpio que integra la persona, o un integrado que nadie
  espera, viajan con el siguiente aviso en vez de abrirte un turno. Con `[maestro] compact_reread_tokens` la
  conversación se compacta por lo releído, y la compactación automática ya no espera a que no haya tickets en
  marcha. `orq status` reparte tu coste y tus tokens entre turnos de la persona, de avisos y otros.
- **Cambiar de modelo o esfuerzo** ya no hace esperar al siguiente mensaje: el proceso nuevo se abre por
  adelantado.
- **Instrucciones de `asset`** solo en proyectos que generan recursos (`[comfy]` con alguna clave o un ticket
  asset previo). La prohibición de arrancar ComfyUI u Ollama vale siempre.
- **Seguridad.** Un agente de un ticket no puede lanzar `orq self-update` ni `orq ticket tiempo`; `orq publicar`
  empuja exactamente el commit que comprobó y vuelve a validar el poder pleno; lo que escribe un agente llega
  citado en tus avisos; tras revocar un teléfono no sale nada cifrado con la clave anterior. Una parte de
  `--context` solo sale de la carpeta del proyecto o de las entregas de orq, nunca de `.git`. En la terminal,
  decidir sobre un ticket o contestar una decisión solo lo puede hacer la persona.
- **Cuota.** Un ticket de agy ya no arranca con una lectura vieja de la cuota: espera en la cola sin ocupar
  cerrojos. Si un agente se queda sin cuota justo al arrancar, su ticket pasa a PAUSA CUOTA y los suelta. Las
  notas y correcciones al autor no se pierden si su turno se corta al reanudar.
- **Sesión perdida.** Recuperas una conversación que tu CLI perdió aunque te despierte un aviso de orq, y tras un
  corte por cuota un `/plan` o `/goal` ya no deja avisos retenidos.
- **Terminal.** La ficha de un ticket permite nota, presupuesto, reasignar, resolver hallazgos y repetir
  compuertas; la caja de mensaje admite varias líneas (Ctrl+J), historial y borrador; F3 abre lo siguiente que
  espera.
- **App y web.** Visor de artefactos a pantalla completa con zoom y anterior/siguiente, «atrás» que vuelve a
  donde estabas, conversación ancha en pantallas grandes, permisos primero y con su plazo (si contestas uno ya
  caducado, te lo dice), y vídeo a pantalla completa en Android.
- **Menos consumo.** Un solo sondeo de cuota de agy compartido, la tarjeta se mira cada minuto si nada local
  trabaja, el buzón relee solo lo que cambió, los registros crudos no guardan mensajes parciales y se comprimen a
  los 7 días, y `orq status` contesta en segundos con carpetas enormes (enseña la última medida y su antigüedad, o
  «al menos»).

## 0.14.0 (2026-12-23)
- **Al actualizar.** Reinicia todas las sesiones de orq abiertas: las antiguas no ven la cola de cerrojos. La
  primera sesión limpia también las carpetas de los tickets ya cerrados (con el trabajo integrado, carpeta y rama;
  sin integrar y cerrados hace más de `[worktrees] keep_days`, solo la carpeta: la rama se conserva).
- **Cerrojos: una cola justa.** Los cerrojos (unity, adb, main…) son una cola: primero los cierres de integración
  y lo que pide la persona, luego las compuertas y luego los autores, por orden de llegada; quien lleva mucho
  esperando sube hasta que nadie posterior lo adelanta. Cada espera va atada a su proceso (si muere, su sitio se
  suelta) y dos `--wait` a la vez ya no se bloquean. `orq lock` enseña la cola (`orq lock status --json` para
  scripts), `--renew` alarga un cerrojo, el mismo `--by` no reserva dos veces y `--force` es solo de la persona (tú,
  solo con el poder pleno y en tu proyecto). Lo que un autor espera por un cerrojo declarado no se descuenta de su
  turno (tope `lock_wait_max_min`) ni cuenta en `orq ranking`.
- **Cerrojos por lanzamiento.** Con `[locks] per_launch = ["unity"]`, un ticket con `--lock unity` ya no lo retiene
  entero: varios trabajan a la vez y el cerrojo solo se toma mientras corre cada
  `orq lock run --name unity -- <orden>` (orq se lo explica al autor; la integración solo lo toma en las compuertas
  que lo declaran y corren). A un agente, `orq lock run` solo le ejecuta lo que permiten sus reglas o lo que se
  aprobó para esa orden exacta; si no, sale con 126. Un Unity con `-batchmode -nographics` no hace esperar a la
  tarjeta gráfica.
- **El cerrojo de integración es de cada repositorio.** La integración de un proyecto ya no espera a la de otro;
  `unity`, `adb` y `phone` siguen siendo uno para todo el ordenador y `[locks] per_project` declara más cerrojos
  propios. `orq lock status --json` añade `proyecto_cerrojo`.
- **Carpetas de trabajo.** Pueden ir a otro disco (`[worktrees] dir`, decisión de la persona), se limpian solas al
  cerrar un ticket sin perder trabajo sin integrar, se borran aunque tengan rutas muy largas y
  `[worktrees] min_free_gb` hace esperar a los tickets antes de llenar el disco (la persona recibe el aviso).
  `orq status` dice cuánto ocupan. **Costumbre que sobra:** pedir `orq worktree prune` tras cada tanda.
- **Se comprueba al pedir, no al llegar el turno.** `orq ticket integrate` comprueba en el acto el mensaje del
  commit (hook `commit-msg` del proyecto y `[integrate] subject_max`) y si la rama choca. `orq ticket new` rechaza
  rutas de `--context` que no existen y sugiere la más parecida.
- **Corregir los criterios.** `orq ticket criterios <id>` cambia los criterios de un ticket ya creado; el revisor
  juzga contra los vigentes. **Costumbre que sobra:** recortar el alcance solo con una nota.
- **Tickets en orden.** `orq ticket new … --despues-de T-NNN` deja un ticket en cola hasta que el otro esté
  integrado (o hecho, si es de solo lectura); `orq ticket despues` ve y cambia esas esperas, y si el otro se
  cancela o falla orq avisa en vez de arrancarlo.
- **Ponerse al día sin perder lo resuelto.** Una rama con un choque ya resuelto en una fusión se pone al día sola,
  sin volver a chocar; hecha sobre otro ticket ya integrado, lleva solo sus propios commits. **Costumbre que
  sobra:** pedir al autor que deje la rama lineal en un único commit tras fusionar.
- **Aprobar no deja trabajo huérfano.** Aprobar (orden, interfaz o teléfono) un trabajo sin integrar ya no lo
  cierra: queda aprobado y dice cómo integrarlo; `orq ticket integrate` recupera un HECHO con trabajo pendiente.
  Sin el poder pleno no apruebas lo que está en revisión, no reabres lo que cerró la persona y solo integras el
  commit que aprobaron todos los revisores. `orq ticket compuertas` vale también cuando el autor contestó que el
  fallo no era suyo sin tocar nada.
- **Te despiertas menos.** Un Maestro sin nada que hacer ya no se despierta en bucle: la salud solo avisa de los
  cerrojos que afectan a tu proyecto, lo ya resuelto se descarta y, tras un corte de cuota, no se te reanuda si
  solo te había abierto un aviso ni más de 2 veces seguidas.
- **Perfil.** Cambiar una sección entera o `orq perfil revertir` también pasan por la persona si tocan una clave
  sensible, y una aprobación se aplica una sola vez. El aviso de «había otro laboratorio» mira su cuota.
- **Permisos.** Una regla de prefijo (`git status*`) ya no cubre lo que la consola ejecuta antes o después de la
  orden: paréntesis, bloques y asignaciones en PowerShell; heredoc con delimitador partido, `$'…'`, `<(…)`, un `&`
  suelto o un salto de línea en Bash. Esas órdenes se preguntan.
- **Lo que orq no pudo comprobar no lo da por hecho.** Un git que falla o se cuelga (se corta solo a su límite) ya
  no se toma por «la rama no existe»: orq no borra, no cierra ni da por resuelta una espera, y lo dice. Una
  compuerta que agota su tiempo conserva en su registro lo que había escrito.
- **Varios.** `orq models` rotula cada alias de Claude con la versión que de verdad responde. `orq rsi` no repite
  lecciones ya vistas ni las de los manuales (`[rsi] manuals`; `orq rsi descartar --lecciones` las cierra todas).
  Codex tiene su propia cuota: una de Gemini agotada ya no lo frena. Un agente de ticket no puede usar
  `orq ticket despues` ni `orq ticket criterios`.

## 0.13.0 (2026-12-12)
- **Escribe solo cuando hace falta.** Escribe a la persona cuando deba saber, decidir o aprobar algo, cuando
  termines lo que pidió o cuando pregunte. En un turno que abrió un aviso de orq y sin nada para ella, contesta
  con una sola línea que empiece por `[registro] `: queda en «Actividad», fuera del chat y sin notificarla.
  **Costumbre que sobra:** contar cada cambio de estado de un ticket y repetir lo que sigue pendiente.
- **Chat limpio en la app y la web.** El chat es solo la conversación; órdenes, avisos de orq y registro están en
  «Actividad» (menú de la tarjeta del Maestro). La vista ya no salta al llegar mensajes y al abrir la app están
  los últimos 60 mensajes aunque haya cientos de órdenes en medio.
- **Te despiertas menos.** Los avisos de orq te llegan juntos: los que no piden actuar esperan (hasta 15 min, al
  siguiente urgente o al mensaje de la persona) y no se te cuenta lo que tú mismo cancelas, cierras o apruebas.
  Lo urgente entra en el turno en curso con Claude o un modelo local (los permisos, también con agy). Cuando ya
  lees más de 100.000 tokens por llamada, se juntan durante 60 s.
- **El aviso trae el resultado.** El aviso de un ticket trae veredictos, hallazgos que bloquean, compuertas, coste
  y dónde está la entrega. **Costumbre que sobra:** pedir `orq ticket show` solo para eso.
- **Ampliar el alcance.** `orq ticket alcance <id> --allow <glob> --motivo "…"` añade rutas a lo que puede
  modificar un ticket ya creado (no lo reservado; se rechaza mientras un orq lo está trabajando).
- **Publicar sin ticket.** `orq publicar` hace el push (nunca forzado) de la rama del proyecto; tú, solo con el
  poder pleno y `--motivo`. Ya no hace falta dejar una integración para el final solo por el push.
- **`self-update` te despierta.** Si la lanzas tú, termina tu turno: al reabrirse te llegan el resultado
  (también si no se completó) y las novedades.
- **Reintento de compuertas.** Una compuerta puede declarar `retry_cmd`: si falla, orq la reintenta una vez sin
  modelo antes de devolver el ticket a su autor, salvo que la primera pasada haya cambiado archivos. Lo que pasa
  así queda marcado como inestable y `orq rsi` avisa de lo que se repite. Cambiar `retry_cmd` lo decide la persona.
- **Coste.** En `implement` y `validator` S o M, fuera de rutas reservadas o de riesgo, empieza por el primer
  escalón de un modelo más barato que el más capaz de ese laboratorio (`orq ticket new` te lo recuerda con el
  coste por éxito de ambos, si `orq ranking` lo sabe); lo mismo en research y en auditorías de cambios pequeños.
  Junta en un ticket los cambios pequeños y relacionados y comprueba con consultas acotadas en vez de volcar
  diffs o registros. El encargo de los autores ya pide salidas breves y una entrega corta con apartados fijos.
- **Correcciones más baratas** (`[limits] fresh_correction_at`, apagado por defecto; p. ej. 200000): si la
  conversación del autor ya lee más que eso por llamada, corrige en una sesión limpia con su encargo y un relevo
  (su entrega, su rama y el motivo) en vez de arrastrar todo lo que leyó al construir.
- **El Maestro se mide y se compacta por tamaño.** `orq status` dice cuántos turnos llevas, cuántos por avisos,
  cuánto lees por llamada y cuánto has costado (el coste, solo con Claude). Con `[maestro] compact_tokens`
  (apagado por defecto; `orq rsi` propone un valor, nunca menos de 250000) te compactas en una pausa al superar
  esa lectura. Todo relevo lleva además tus tickets abiertos, las decisiones y los pendientes, con un resumen
  más largo.
- **Cifras para proyectos grandes.** Por defecto: compuertas 60 min, `self-update --esperar` 120, esperas de
  cerrojo y de tarjeta gráfica 90, `orq ask` 1 h, `context.warn_tokens` 25000. El índice de memoria conserva lo
  último (12000 caracteres), no lo primero.
- **Dejó de pasar:**
  - un autor o un revisor podía ejecutar `orq ticket alcance` u `orq publicar` haciéndose pasar por la persona:
    ahora también lo niegan las reglas de su motor;
  - un teléfono recién emparejado o revocado podía quedar sin verse cuando dos guardados caían en el mismo
    instante del reloj de archivos (`orq rc`);
  - un fallo pasajero al leer la lista de teléfonos emparejados o la clave de la casa podía borrarla o cambiarla
    por otra: ahora `orq rc` reintenta, no escribe encima y aparta un archivo dañado como `<nombre>.roto-<fecha>`;
    mientras no puede leer un cambio, no acepta órdenes ni manda nada (podría ser una revocación).

## 0.12.0 (2026-12-11)
- **Poder pleno.** La persona te da, por unas horas y con un objetivo, todo lo que puede ella con orq
  (`orq piloto pleno --horas 8 --objetivo "…"`; solo ella lo enciende y lo alarga, como mucho 24 h). Mientras
  dura integras sea cual sea `by` (también lo reservado y lo que no tiene aprobación), puedes pedir el push
  (`--publicar`), contestas decisiones y permisos y cambias claves sensibles del perfil. Cada condición que te
  saltas lleva su `--motivo`, las compuertas siguen mandando y todo queda en `orq piloto pleno resumen`.
  Apágalo con `orq piloto pleno off` cuando des el objetivo por cumplido. `orq status` dice si está activo.
  La sesión de `orq remote` cuenta como el Maestro, no como la persona.
- **Integrar todos.** `orq ticket integrate --todos` (`--plan` para verlo antes) calcula el orden de los tickets
  que esperan, lo enseña y los integra de uno en uno; si una integración falla, el lote para ahí y lo dice.
- **`orq pendientes`.** La lista de lo que le toca hacer a la persona vive en orq:
  `orq pendientes poner "<paso 1>" "<paso 2>" …` la fija arriba en `orq status`, en la interfaz y en el teléfono,
  y la persona marca cada paso. Ya no hace falta repetirla al final de cada respuesta.
- **Artefactos.** `orq artefacto add <ruta> --titulo "…"` deja una copia de un documento (un plan, una preview)
  para que la persona lo lea en la pestaña Artefactos de la app y la web, junto a lo que entregan los tickets,
  con buscador. El mismo título otra vez es v02, v03… Quitar uno es solo de la persona.
- **Auditoría del mismo laboratorio.** Cuando no queda otro laboratorio, `--mismo-laboratorio` en un
  `audit_only` o un `spec_review` ejecuta la auditoría igualmente, marcada para siempre como NO independiente:
  nunca cuenta como aprobación ni puntúa en `orq ranking`. Sin esa marca, la regla de otro laboratorio no cambia.
- **Compuertas.** `orq ticket compuertas <id>` repite solo las compuertas de un ticket, sin turno del autor:
  úsalo cuando falló por algo ajeno al cambio (una prueba inestable, la máquina cargada). Y con
  `[integrate] reuse_gates = true` (apagado por defecto; se activa por proyecto) una compuerta que ya pasó sobre
  ese mismo contenido no se repite al integrar.
- **Reglas fijas para todo autor.** El encargo de cada autor ya trae, en cualquier proyecto: no dejar nada en
  segundo plano, qué compuertas pasará orq al entregar (con su orden y lo que suelen tardar) y que corra solo las
  pruebas de lo que tocó, que orq pone su rama al día, los archivos reservados a la persona, no copiar valores
  privados y actualizar la documentación que su cambio altere. **Costumbre que sobra:** escribir eso en cada
  encargo o en `author_rules`, y pedirle al autor la batería completa o poner su rama al día.
- **El teléfono al día.** En la app y la web: una tarjeta del poder pleno (verlo, apagarlo y leer su resumen;
  encenderlo desde el teléfono solo si la persona activó `pleno.phone_on`, y pide la huella), «Integrar todos»
  y la lista «Te toca». Una auditoría del mismo laboratorio se ve aparte, nunca como aprobación.
- **Dejó de pasar:**
  - un autor que ponía su rama al día a mano escalaba por «archivos fuera del alcance» (orq no movía la base);
  - al reanudar a un agente, el resultado vacío del aviso de una tarea en segundo plano se tomaba como su entrega;
  - el aviso de un cerrojo liberado llegaba a proyectos a los que no les importaba;
  - la interfaz lanzaba un error de temporizador al cerrarse;
  - un motor sin sesión iniciada fallaba sin decir cuál era: ahora orq lo nombra.
- `orq self-update` lanzado por un Maestro reabre las sesiones igual, pero la app nueva queda pendiente para que
  la publique la persona (`orq rc app`); `orq self-update --estado` lo dice.

## 0.11.3 (2026-12-05)
- **Ya no se abre una ventana de terminal cada cierto tiempo en Windows.** La abría la actualización automática
  de agy: cada ~15 minutos, al consultar `/quota`, agy lanzaba su actualizador aparte y este abría una consola
  propia. orq la apaga en todo agy que lanza (cuota, `agy models` y agentes) y actualiza agy él mismo:
  `orq rc home` corre `agy update` una vez al día cuando no hay ningún agy trabajando, y `orq agy-update` lo hace
  en el momento. Solo te avisa si agy cambió de versión o si la actualización falló.

## 0.11.2 (2026-12-04)
- **Los archivos que nombras con `--context` ya no se le dan a leer enteros al revisor**: los tiene en su copia y
  el encargo se los muestra como «para consultar si lo necesitas». El autor sigue leyéndolos primero, y lo que
  el perfil manda leer a los revisores (`[context] reviewer`, `always`, `paths`) no cambia. Si quieres que un
  revisor lea algo siempre, ponlo en el perfil.

## 0.11.1 (2026-12-04)
- **Revisiones más baratas desde la ronda 1.** Un revisor que ya revisó el ticket retoma su propia conversación
  (claude, agy y codex) y recibe sus hallazgos anteriores, con lo que se dio por resuelto, y en
  `.orq/CAMBIOS.patch` solo lo que cambió desde su revisión. Verifica primero lo que pidió, después lo nuevo, y
  fuera de eso solo avisa de lo `blocker` o `major`. Si no puede retomar, revisa desde cero como antes.
- **El revisor sombra sigue solo la ronda 0** (`[evaluacion] sombra_rondas = 1`; 0 vuelve a seguirlas todas).

## 0.11.0 (2026-12-03)
- **Presupuesto por dificultad.** Un ticket puede gastar el presupuesto del perfil por un factor según su
  dificultad (declarada o la previa de orq): S × 1, M × 2, L × 3 (`[limits] budget_factor`). **Tú puedes subirlo**
  con `orq ticket budget T-NNN --usd N --motivo "…"`, solo hacia arriba y hasta un techo (`maestro_budget_max`,
  3 × el de por defecto); el motivo queda en su historial. Más que eso, pídeselo a la persona. Al 80 % orq te avisa
  con la orden exacta. `orq rsi` propone subir el presupuesto base cuando ve que un tipo de ticket lo agota a menudo.
- **Reasignar.** `orq ticket reasignar T-NNN --agent <motor:modelo[@esfuerzo]>` y/o `--review …` cambia quién
  trabaja o quién revisa un ticket que no terminó, conservando su rama, y respeta la regla de laboratorios
  (también con quien ya escribió commits en ella). Con el piloto encendido, si un ticket lleva días parado por
  cuota, orq te propone a qué motor pasarlo.
- **`orq ticket aceptar T-NNN --motivo "…"`** (con el piloto encendido): cierras tú un ticket de solo lectura
  cuyo informe ya responde lo pedido, aunque haya escalado por un permiso secundario. Los informes tienen ahora
  una sección «Sin verificar» para lo secundario que no se pudo comprobar, que ya no escala por sí sola.
- **Un `implement` sin `--review` lleva revisor de otro laboratorio por defecto.**
- **Lectores.** Un revisor o investigador de Claude no tiene shell: su encargo dice en qué commit lee y qué
  archivos difieren de él, así que no necesita git. Uno de agy tiene shell solo para leer, con una gramática
  estricta: cada argumento sin comillas (rutas con `/`) o entero entre comillas simples, sin variables, barras
  invertidas ni comodines salvo para listar; su copia no tiene `.git`.
- **`orq ticket approve`** ya no cierra un ticket escalado cuya rama no se integró: para aceptarlo tal cual,
  `orq ticket integrate`; para cerrarlo sin integrar, `orq ticket close`.
- **Copia pública:** `tools/publico/exportar.py --publicar <clon> --mensaje "…" [--push]` exporta, comprueba y
  publica en un paso.

## 0.10.0 (2026-12-03)
- **Límites de la sesión, elegidos por la persona desde la app** (Sesiones › «Esta sesión»): cuántos agentes
  trabaja orq a la vez por laboratorio y hasta qué parte de la cuota de cada motor instalado (Claude, Gemini…)
  puede gastar antes de pausar tickets, hasta el 100 %. Valen solo para esta sesión y orq los obedece al momento.
  No los cambies tú: si la cuota o el paralelismo frenan el trabajo,
  díselo a la persona y que decida.
- **Copia pública.** `tools/publico/exportar.py` exporta el código desde un commit con lista blanca, gitleaks,
  términos prohibidos (lista fuera del repositorio) y pruebas; `tools/publico/sanear_fixtures.py` deja las
  capturas de sesiones sin datos de nadie. Un ticket que toque fixtures, capturas o textos que salen en la copia
  debe mantenerlos genéricos: sin rutas, nombres, hardware ni cifras de una cuenta.
- **ComfyUI** se busca por defecto en `~/ComfyUI`; si está en otra carpeta, `[comfy] path` en
  `config.toml`. `docs/generadores.md` cuenta cómo usar otro generador de imágenes en su lugar.
- **App:** la vista espacial ya no une la Nova con cada ticket en marcha con una línea; queda el efecto de lo que
  cae.

## 0.9.0 (2026-12-02)
- **Revisor sombra.** En la mitad de los tickets con revisión de código, elegidos por un hash, un revisor más
  barato (el escalón siguiente del que pediste: Neon alto → Neon medio, Opus alto → Opus medio...) revisa la
  misma entrega a ciegas, en paralelo. **No bloquea nada**, no gasta el presupuesto del ticket y, si falla, el
  ticket sigue igual. Su veredicto se ve en `orq ticket show` y en la app, pero el que decide es el del revisor
  real. Sirve para saber si un revisor barato habría visto lo mismo.
- **Dificultad previa.** Al crear un ticket, orq estima su dificultad por los archivos y rutas que nombra, los
  módulos que toca, lo largo del encargo y si toca rutas de riesgo. Se ve junto a la que declaras; un ticket que
  parece L no se explora aunque lo declares S o M.
- **`orq examen`: exámenes para revisores.** `sembrar` mete un fallo conocido (una comparación, una condición
  invertida, un `+ 1` de menos, un booleano) en una línea de un commit real del proyecto, sin mover ninguna rama;
  `lanzar --revisor X` lo da como auditoría ciega normal, una vez por revisor; se corrige solo y sale en
  `orq ranking`. Úsalo cuando la persona lo pida o sobre cuota.
- **`orq worktree prune`** borra también el intento explorado de un ticket rescatado una vez cerrado, y
  `orq worktree remove T-NNN` quita las dos carpetas.
- **App:** el detalle de un ticket dice si se exploró, si lo rescataron, quién es su sombra y qué dijo, y su
  dificultad. El ajuste de cuánto duran los avisos con la app abierta ya no se ve apretado.

## 0.8.0 (2026-12-02)
- **orq explora modelos más baratos en una parte de tus tickets.** En los `implement` y `validator` de
  dificultad S o M que le tocan por un hash del ticket (una cuarta parte), orq pone el escalón siguiente del mismo
  laboratorio en lugar del que pediste: Opus alto → Opus medio → Sonnet alto → Sonnet medio → Haiku medio, y
  Carbon alto → Neon alto → Neon medio → Hydrogen alto → Hydrogen medio. Lo ves al crearlo y en
  `orq ticket show`. El revisor no cambia, nunca toca rutas reservadas o de riesgo, y hay como mucho dos a la vez.
- **Si sale mal, vuelve solo a lo que pediste.** Si escala por algo del autor, acumula dos correcciones o lo
  cancelas con `--reason calidad`, orq lo devuelve a la cola con tu elección en una rama nueva (`orq/t-nnn-rescate`;
  el intento explorado queda en la suya). No hace falta que hagas nada.
- **`--difficulty` es obligatorio en `implement` y `validator`.** Sin él, orq no sabe si el ticket se puede explorar.
- **`--no-explorar`** al crearlo, u **`orq ticket no-explorar T-NNN`** antes de que empiece, si un encargo concreto
  no admite otro modelo. Queda contado. No compenses eligiendo un modelo más caro: la exploración solo sirve si
  eliges como siempre.
- **`orq ranking` usa el método v3:** columna «expl.» y una línea con cuántos se exploraron y rescataron. Un
  intento rescatado cuenta como fracaso del modelo explorado. Hydrogen ya tiene precio.

## 0.7.1 (2026-12-01)
- **Declara la dificultad de cada ticket: `--difficulty S|M|L`.** Hazlo antes de elegir el modelo y júzgala por
  lo que pide el encargo. orq la guarda aparte, mide la dificultad real al entregarse y compara las dos. Lo que
  declaras no cambia la medida de nadie.
- **`--fixes T-NNN`** al crear un ticket que corrige lo que entregó otro ya cerrado, y **`--reason`** al
  cancelar (`calidad`, `alcance`, `proceso`, `duplicado`), que ahora es obligatorio para ti. Solo `calidad`
  cuenta contra el autor.
- **`orq ranking`: cómo les fue a cada modelo y esfuerzo** en cada dificultad, con un método fijo y versionado
  (éxito limpio con su intervalo, calidad, correcciones, minutos, coste por éxito). Solo juzga tickets cerrados
  hace 14 días o más y, con pocos, lo dice. Es un dato para tu elección, no una orden. `--resumen` junta las
  dificultades, sin veredictos.
- **App 0.6.1.** Desde el teléfono, `/clear` abre una conversación nueva contigo (antes te llegaba como mensaje).
  La persona puede cerrar una sesión y quitar de la lista las que no tienen conexión. La vista espacial va fluida:
  la web, a cada refresco de pantalla; el teléfono, a 60 cuadros por segundo con el cargador puesto y a 30 con la
  batería (antes, de 10 a 30 en todas partes), y cada cuadro cuesta la mitad. Se elige en Sesiones › Animación.
- **Los tokens de Gemini ya no se cuentan de más.** agy informa el total de la conversación al retomarla, y orq
  lo sumaba en cada ronda. Ahora cada ejecución lleva lo suyo, y el presupuesto en tokens de un ticket de agy
  dura lo que debe.

## 0.7.0 (2026-12-01)
- **Los hooks de Claude Code del proyecto valen también para Gemini.** Los `PreToolUse` de
  `.claude/settings.json` y los del rol con `--as` frenan ahora a un autor, un revisor o un Maestro de agy, con
  los mismos scripts y sus mismos motivos, como a uno de Claude. Puedes dar a Gemini los mismos tickets y roles
  sin preocuparte de que se salte una regla del proyecto.
- **El teléfono dice por qué espera cada ticket.** El botón principal es la acción que lo mueve: Integrar,
  Aprobar, Pasar al Maestro (si se atascó) o Subir presupuesto. Si un ticket te llega desde el teléfono con
  «Pasar al Maestro», es que la persona quiere que decidas tú cómo sigue.
- **La persona puede dar por resuelto un hallazgo desde el teléfono**, con su motivo, igual que tú con
  `orq ticket resolve`. Lo verás en el historial del ticket.
- **App 0.6.0**, con la línea de tiempo de cada ticket y el aviso de versión nueva.

## 0.6.0 (2026-12-01)
- **`orq rsi`: lo que orq aprendió de este proyecto, como propuestas con sus cifras.** Órdenes que la persona
  permitió una a una 3 veces o más (como regla estrecha), frases que repites en los encargos (para
  `author_rules`), un presupuesto por ticket y las lecciones de los informes de autor (para la memoria). Las que
  solo ajustan el flujo puedes aplicarlas tú: `orq rsi aplicar P-…`. Las que amplían permisos las decide la
  persona y, cuando conteste, las aplicas igual. `orq rsi descartar P-…` hace que no vuelva. orq mira solo cada
  5 tickets cerrados y te avisa.
- **Tipo `validator`.** `orq ticket new --kind validator --for T-NNN …` escribe pruebas contra la especificación
  y no pasa las compuertas por defecto (aún no compila, a propósito). Su `implement` trae sus commits solo, al
  empezar y antes de cada pasada de compuertas. Ya no hace falta pedir al autor que haga cherry-pick.
- **Cola de integración en orden.** Varias integraciones pedidas van en el orden en que se pidieron, una a la
  vez, y cada ticket en cola sabe su puesto.

## 0.5.0 (2026-12-01)
- **Ya no hace falta vigilar con bucles.** orq te avisa en un solo mensaje cuando un cerrojo que tenía otro
  (la CI toma `unity`) queda libre, y cuando un permiso lleva 10 min sin respuesta. Para escribir al Maestro de
  otra sesión abierta: `orq say --to <sesión> "<mensaje>"` (`home` es Inicio). `orq say` con la sesión del
  proyecto abierta también llega: va a su buzón.
- **El revisor ve las pruebas.** Recibe en `.orq/PRUEBAS.md` lo que comprobaron las compuertas sobre el mismo
  commit: si pasaron, totales de pruebas (de la salida y de los XML de NUnit/JUnit), qué falló. Sigue sin ver
  el informe del autor. Espera menos criterios NOT_CHECKED.
- **Ramas al día solas.** Antes de las compuertas, si la rama del proyecto avanzó, orq pone la rama del ticket
  encima (solo si no choca). Si choca, el ticket se para con los archivos en conflicto. Ya no hace falta que
  simules la fusión a mano.
- **orq se vigila.** Cada minuto busca cerrojos tomados sin uso, integraciones que tardan más del doble de lo
  normal, agentes vivos mucho después de entregar y un Maestro «ocupado» que espera. Te lo dice una vez.
  `orq doctor --vivo` lo enseña desde fuera.
- **Fichas de ticket.** Cada ticket cerrado deja su ficha en `retro.jsonl` (rondas, hallazgos, coste, esperas,
  compuertas); será la base de `orq rsi`.
- **Gemini.** Si el entorno aislado de agy no deja confirmar a su autor, orq confirma sus cambios en la rama del
  ticket antes de las compuertas; ya no tienes que hacerlo tú.
- **Tu contexto.** Con `[maestro] compact_at = 0.3` (ponlo con `orq perfil` si lo ves útil), cuando pases de esa
  parte de tu ventana y no haya nada en marcha, sigues en una sesión limpia con un resumen y cada llamada lee
  mucho menos.

## 0.4.0 (2026-12-01)
- **`orq perfil`: el perfil del proyecto lo ajustas tú.** `orq perfil ver [clave]`;
  `orq perfil cambiar|añadir|quitar <clave> [valor] --por "<motivo>"`; `orq perfil historial`;
  `orq perfil revertir <n>`. Se valida antes de escribir, se guarda copia, se conservan los comentarios, queda
  registrado, la persona lo ve y la sesión lo toma sin reiniciarse. Lo que toca la seguridad o la revisión
  (quién integra, lo reservado, permisos) queda como decisión de la persona; cuando conteste «Aplicar»:
  `orq perfil aplicar D-NNN`. Si habías propuesto cambios al perfil (quitar una compuerta que otra ya cubre,
  pasar reglas repetidas a `author_rules`, mover `unity` de `[integrate] locks` a las compuertas que abren el
  editor), ya puedes hacerlos tú.
- **Freno de convergencia.** Si en dos rondas seguidas no bajan los blocker y major de la revisión, el ticket
  se escala con la cuenta en vez de pagar otra ronda.
- **Presupuesto por ticket.** `orq ticket new --budget <$>` o `--budget-tokens <n>` (para Gemini, que no da
  coste), `[limits] ticket_budget_usd`/`ticket_budget_tokens`, y `orq ticket budget T-NNN`. Agotado, el ticket
  espera a la persona.
- **Comprobaciones al crear un ticket.** Un modelo que no existe se rechaza con el que probablemente querías.
  Un `--allow` fuera de lo que el hook de un rol deja escribir (`--as`) también se rechaza. Una nota que nombra
  archivos fuera del `--allow` del ticket se señala.
- **`--skip-gate <nombre>`** quita una compuerta por defecto a un ticket (un validador que aún no compila).
  **`orq ticket note --note-file <archivo>`** evita que PowerShell parta las comillas. **Cancelar** conserva la
  rama y su carpeta, y lo dice.
- **Gemini con lo mismo que Claude.** Lo que un autor de Claude pide a mitad de turno, uno de Gemini también:
  orq pregunta a la persona con las mismas reglas cuando el piloto automático está apagado. Sus denegaciones
  cuentan para escalar. Un revisor o investigador de Gemini puede listar y buscar con órdenes de solo lectura
  (`dir`, `Get-ChildItem`, `rg`, `Select-String`, `git log`), dentro de su copia. Un autor de Gemini recibe los
  archivos de contexto de fuera del proyecto en `.orq/contexto/`. El Maestro de Gemini lee el `CLAUDE.md` que
  Claude carga solo, escribe en el proyecto sin preguntar lo que el de Claude escribe en modo auto, y se
  releva antes de llenar su ventana (`[limits] context_windows`, o `context_compact_tokens`). Con modelos de
  Gemini puedes repartir los mismos puestos que con los de Claude.

## 0.3.0 (2026-12-01)
- **Menos permisos que esperan a la persona.** Un `cd "<su carpeta>" && …` o un `git -C <su carpeta> …` ya no
  impide que encaje una regla: orq lee cada orden de la cadena y la permite si todas tienen regla. Los filtros
  tras un `|` (`head`, `Select-String`…) y las asignaciones (`$r = …`) no cuentan. Las reglas de
  `author_allowed_tools` del perfil cuentan también aquí, y admiten un `*` en medio
  (`powershell*tools/reservas/importar.ps1*`). Aun así, en los encargos sigue siendo mejor una orden por llamada.
- **Escalados por lo que se denegó.** «BLOQUEADO POR PERMISO: nada» (o «ninguno», «-») ya no escala. El motivo
  de un escalado de verdad dice qué se denegó.
- **Hallazgos con gravedad.** `orq ticket show` numera los hallazgos de cada ronda. Para integrar tú, solo frena
  un blocker o un major abierto. Un minor que no hace falta arreglar lo das por resuelto con
  `orq ticket resolve T-NNN <n> --why "<motivo comprobable>"`. Los major y los blocker los resuelve la persona.
- **Cerrojos por compuerta.** `[gates.X] locks = ["unity"]` hace que esa compuerta tome el cerrojo solo
  mientras corre, y solo si corre. Con eso, `[integrate] locks` puede quedarse en `["main"]`, y un ticket de
  documentos ya no tiene la CI esperando. Si tu proyecto tiene `unity` en `[integrate] locks`, propón a la persona
  moverlo a las compuertas que abren el editor.
- **Agente de cierre a la medida.** `[integrate] agent_when = [rutas]` lo omite si el cambio no toca esas
  rutas, y `agent_small = "claude:haiku"` lo usa para un cambio pequeño (`small_files`, `small_lines`).

## 0.2.0 (2026-12-01)
- **El coste de los tickets ya es el real.** Al retomar la sesión de un autor, orq contaba otra vez todo lo
  gastado antes en esa sesión. Ahora cada ejecución cuenta solo su parte: un ticket que retomó varias veces la
  sesión de su autor llegaba a mostrar más del doble de lo que costó. Las cifras antiguas que hayas anotado (en
  la memoria o en informes) estaban infladas.
  `orq ticket show` y `orq usage` ya enseñan lo corregido.
- **Novedades como esta.** Cuando orq se actualice mientras trabajas, te llegará un mensaje como este con lo
  que cambia. `orq novedades` las enseña todas.
- **`orq self-update`.** Pone al día orq desde su repositorio. Espera a que no haya ningún agente ni ninguna
  integración en marcha, cierra las sesiones, reinstala, las vuelve a abrir con su Maestro y su conversación,
  y publica la app si hay una versión nueva construida. Lo puede pedir la persona o el Maestro de orq; si lo
  lanzas tú, tu sesión se cerrará y se reabrirá sola.
