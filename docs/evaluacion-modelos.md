# Evaluación de modelos y esfuerzos (`orq ranking`)

Método **v3**, desde orq 0.8.0 (v2 desde 0.7.1). El código está en `src/orq/core/evaluacion.py` y este documento debe decir lo
mismo que él. Cualquier cambio de fórmula, umbral o precio es una versión nueva, y cambia la huella.

## Para qué existe

El Maestro elige modelo y esfuerzo para cada ticket con su propio criterio, y ese criterio tiene dos sesgos
previsibles:

- tiende a su propio laboratorio, porque conoce mejor sus modelos;
- tiende al esfuerzo alto por prudencia.

Si solo se usa lo que ya funciona, nunca se sabe si algo más barato funcionaría igual. orq necesita medir cómo
le fue a cada `motor:modelo@esfuerzo` en tickets reales, con un método que:

1. **dé siempre el mismo resultado con los mismos datos.** No pregunta nada a ningún modelo ni usa azar;
2. **se pueda mejorar sin perder lo anterior.** Los hechos se guardan tal cual y el método se recalcula sobre ellos;
3. **no dependa del juicio del Maestro.** Lo que el Maestro opina se guarda aparte y se mide, no se usa como dato.

## Tres capas

| Capa | Qué es | Cambia |
|---|---|---|
| **Hechos** | Lo que pasó: ejecuciones, minutos, tokens, coste, veredictos, hallazgos, rondas, escaladas, cómo terminó el ticket, qué entregó, qué ticket posterior lo corrigió | Nunca. Se guardan en el buzón, en `usage.sqlite` y en `retro.jsonl` |
| **Métricas** | Fórmulas sobre los hechos, con todos sus números en `PARAMS` y `PRICES` | Solo con una versión nueva del método |
| **Tabla** | Agrupa por papel, tipo de trabajo y dificultad, y da un veredicto | Se recalcula cada vez con `orq ranking` |

La tabla imprime el método, su huella y la fecha de corte (`método v3 (<huella>) · corte <fecha> <hora>`). La
huella es un hash de las fórmulas, los umbrales y los precios. Con la misma huella, los mismos tickets y el
mismo corte, dos tablas son idénticas.

Cada ejecución guarda también cuánto leía su última llamada (`context_tokens`, cuando su motor lo dice) y si fue
una corrección del autor en sesión limpia (`fresh`, `[limits] fresh_correction_at`). La ficha de `retro.jsonl`
lo repite (`fresh_corrections` y cada ejecución). El método v3 aún no lo usa. Sirve para comparar después qué
cuesta y cómo sale corregir en limpio frente a reanudar.

La ambigüedad no desaparece; queda en un solo sitio y a la vista: en cómo un ticket se convierte en hechos. Por
eso cada hecho que antes era una interpretación ahora se pide explícitamente (motivo de cancelación, `--fixes`,
dificultad declarada).

## De v1 a v2

La v2 sale de una propuesta a ciegas y de una revisión adversaria de v1 que hizo Gemini 4 Neon (alto),
contrastada con el código y con los tickets de un proyecto piloto. Las pruebas de
`tests/test_evaluacion.py` llevan el nombre del fallo que cubren (F1…F9).

| Fallo de v1 | Ejemplo | v2 |
|---|---|---|
| F2 · Un revisor contaba una vez **por ronda** | Un revisor con n = 5, todo de un mismo ticket | Una vez **por ticket** |
| F2 · Las revisiones de un ticket cancelado sin motivo contaban | — | Si el autor queda fuera por algo ajeno, sus revisores también |
| F3 · Sin hallazgos guardados uno a uno, un *minor* verificado contaba como bloqueante | 6 aprobaciones con bloqueantes fantasma | Una aprobación así no bloquea nada |
| F3 · Una omisión no exigía que el otro revisor pidiera cambios | — | Lo exige |
| F3 · Pedir cambios sin una sola cita verificada era un acierto | — | Es un error (**alarma sin fundamento**) |
| F4 · «Éxito» = aceptado: 15 de 15 autores al 100 % | Varios de esos autores habían escalado | Lo que se compara es el **éxito limpio** |
| F4 · Un 5 de 5 le quitaba la referencia a un 16 de 20 | — | La referencia necesita **8** tickets |
| F4 · «Peor» exigía intervalos sin solape: 18/20 frente a 12/20 era «sin diferencia» | — | **Fisher exacto** unilateral, p < 0,05 |
| F4 · «Más barato» no miraba calidad ni correcciones | — | No inferioridad bayesiana, con calidad y correcciones |
| F4 · «Nadie falla» miraba también filas con pocos datos | — | Solo las elegibles |
| F1 · El coste de agy cobraba la caché como lectura normal y no tenía en cuenta el razonamiento | — | Caché y razonamiento por separado, con banda de precio |
| F1 · Un *timeout* de Claude contaba 0 $ reales | Un *timeout* tras dos horas | Coste **incompleto**, sin cota superior |
| F1 · Sin precio se comparaba por minutos, en silencio | — | Sin cota no hay «más barato» |
| F1 · El coste del autor no incluía las rondas extra del revisor | — | **Coste por éxito limpio**, con las rondas extra y los fracasos |
| F5 · Un autor que cambiaba de modelo perdía sus primeras ejecuciones | — | El papel lo da el rol de la ejecución, no el modelo final |
| F6 · Las correcciones contaban números de ronda | 3 en vez de 4 | Cuentan los veredictos que piden cambios |
| F6 · Una falsa alarma descartada contaba contra el autor | — | Descontada |
| F8 · La vista por defecto mezclaba dificultades (paradoja de Simpson) | — | Por banda; «todas» es un resumen sin veredictos |
| F8 · Un ADR de 493 líneas contaba como código | — | Los documentos no cuentan como código; un ticket que solo entrega documentos va en «documentos» |
| F8 · Los criterios de aceptación, que escribe el Maestro, sumaban dificultad | — | Fuera de la fórmula |
| F9 · Un revert con hash largo no casaba con uno corto | — | Casa en ambos sentidos |
| F9 · `fnmatch` en vez del `_glob` de revisión | — | El mismo `_glob` |
| F9 · Las ejecuciones fallidas no se veían | — | Columna «fallos» |
| F9 · En auditorías, el revisor siempre acertaba | — | Auditorías y revisiones de documentos: solo descriptivas |
| — · Una corrección tarda en aparecer | — | **Ventana de madurez** de 14 días |

Lo que v1 hacía mejor que la propuesta de Gemini, según la propia revisión de Gemini, se queda:

- contar **rondas con bloqueantes** y no puntuar cada hallazgo. Un revisor que trocea más (Opus sacó 33
  hallazgos en un solo ticket; Neon, 0–6 por ronda) no hunde al autor;
- la escala sencilla de calidad;
- la ruta `risky` como punto de dificultad;
- la caché inmutable de tamaños;
- la calibración por Maestro.

## Los hechos que se registran

Además de lo que orq ya guardaba (ejecuciones, veredictos, historial):

- **Dificultad declarada** (`--difficulty S|M|L`). La pone quien crea el ticket antes de elegir el modelo.
  También se guarda **qué Maestro** lo creó (`motor:modelo@esfuerzo`, desde la variable `ORQ_MODEL` con la que
  orq lanza a cada agente).
- **Tamaño de lo entregado, archivo por archivo.** Líneas añadidas y borradas de cada archivo, medidas con
  `git diff --numstat` al entregarse y sin lo que el revisor no lee (`[review] exclude`). En tickets antiguos se
  mide desde git mientras los commits existan, y se guarda en `state/<proyecto>/evaluacion/diffs.json` para que
  la medida no cambie.
- **Ronda de cada ejecución.**
- **Tokens de cada ejecución:** leídos sin caché, leídos de caché, escritos y de razonamiento. Claude incluye la
  caché dentro de lo leído; agy no (y en agy la caché suele ser la mayor parte de lo leído). orq lo tiene en
  cuenta al calcular.
- **Motivo de cancelación** (`orq ticket cancel --reason`): `calidad`, `alcance`, `proceso` o `duplicado`.
  **El Maestro está obligado a darlo.**
- **Correcciones posteriores** (`orq ticket new --fixes T-NNN`). También cuenta un `git revert` del commit
  integrado.
- **Tokens propios de cada ejecución de agy.** agy informa el total de toda la conversación al retomarla
  (comprobado con una sonda), también de la caché y del razonamiento. Desde 0.7.1, orq guarda la diferencia con la
  ejecución anterior. Las ejecuciones antiguas se corrigen al leerlas, por orden dentro de la misma
  conversación.

## De v2 a v3: exploración determinista con rescate

La v2 solo podía comparar lo que el Maestro elegía, y elegía casi siempre lo más caro (en el proyecto piloto, muchos
autores eran Opus alto). La v3 hace que orq reparta una parte de los tickets a la configuración siguiente más
barata, por un hash, y que lo deshaga solo si sale mal (fase 3.1). El código está en
`src/orq/core/exploracion.py`.

**Lo que pide el Maestro.** Desde T-052, en `implement` y `validator` S o M fuera de rutas reservadas o de
riesgo sus instrucciones le piden el primer escalón de un modelo más barato que el del primero de la escalera
(Sonnet alto, Neon alto); el modelo más capaz queda para L, esas rutas o un intento barato que falló.
`orq ticket new` se lo recuerda si pide ese modelo, con cualquier esfuerzo (con el coste por éxito de ambos cuando
la tabla los tiene), sin cambiar nada. La exploración sigue igual: parte de lo que se pidió y baja un escalón; el
rescate vuelve a lo pedido. Desde T-059, en `research` y en auditorías y revisiones de cambios pequeños fuera de rutas
de riesgo sus instrucciones le piden además el modelo más barato del laboratorio (sin recordatorio al crear).

**Cuándo se explora un ticket.** Al crearlo, si se cumple todo:

- `sha256("<proyecto>|<id>")` cae en la parte `explorar` de 10 000 cubetas (25 % por defecto; el mismo ticket da
  siempre lo mismo);
- es `implement` o `validator`, no viene de un rol del proyecto (`--as`) y su dificultad declarada es S o M
  (`--difficulty`, obligatorio para el Maestro en estos tipos);
- lo que pidió el Maestro está en una escalera y tiene un escalón por debajo;
- ni sus `--context`, ni sus `--allow`, ni las rutas que cita el encargo tocan `[evaluacion] nunca`,
  `[integrate] reserved` o `risky` (dos globs se tocan si la parte fija de uno está debajo de la del otro; en la
  duda, no se explora);
- no hay ya `max_abiertos` (2) tickets explorados en marcha (sin contar los que esperan a la persona).

**Escaleras por defecto**:

| Laboratorio | De arriba abajo |
|---|---|
| Anthropic | `claude:opus@high` → `opus@medium` → `sonnet@high` → `sonnet@medium` → `haiku@medium` |
| Google (agy) | `agy:gemini-4-carbon@high` → `neon@high` → `neon@medium` → `hydrogen@high` → `hydrogen@medium` |

Pedir Carbon explora Neon: es un 25 % más barato y, en código, por lo menos igual en la mayoría de pruebas
públicas. Argon y los esfuerzos que no están en una escalera no se exploran. El revisor no cambia: el autor
explorado es del mismo laboratorio y la regla del otro laboratorio se sigue cumpliendo.

**Rescate.** Un ticket explorado vuelve a la cola con lo que pidió el Maestro, en una rama y una carpeta nuevas
(`orq/t-nnn-rescate`; el intento explorado queda en la suya) si:

- escala por algo de su autor: sin acuerdo, no corrige o no cambió nada (no por presupuesto: el presupuesto es
  del ticket y el rescate se pararía en él otra vez);
- acumula dos correcciones (ya no sería un éxito limpio);
- el Maestro o la persona lo cancelan con `--reason calidad` fuera de marcha (un segundo `cancel` sí lo cancela).

**Cómo puntúa.** Un intento rescatado es un **fracaso** de la configuración explorada (calidad 0), con su coste
hasta el rescate, y madura 14 días después del rescate. El segundo intento no puntúa: es otra vez la elección
del Maestro y heredaría el trabajo y las revisiones del primero. Para el revisor, cada intento se mira aparte: si
aprobó el intento explorado que luego se descartó por calidad, es un falso aprobado. Un explorado que sale bien
puntúa como cualquier otro, a nombre de la configuración explorada.

**Lo que muestra la tabla.** La columna `expl.` dice cuántos tickets de la fila se asignaron por hash (`3r1`: tres,
uno rescatado). Una línea arriba resume los explorados, los rescatados con su causa y los que el Maestro sacó
(`--no-explorar` u `orq ticket no-explorar`): también se cuentan, para que se vea si los saca a menudo. Si los
rescates pasan del 30 % con al menos 5 explorados, la tabla lo dice: es la señal para bajar `explorar`.

**Quién lo cambia.** `[evaluacion]` es una sección delicada del perfil: el Maestro, que es a quien se mide,
puede proponer un cambio, pero lo aplica la persona.

**Precio nuevo.** Hydrogen: 1,50 $ / 7,50 $ por millón (blog de Google, 2026-12), caché supuesta al 10 %, banda
±30 %. Cambia la huella.

## Fases 3.2 a 3.4 (orq 0.9.0)

La huella cambia (parámetros de la dificultad previa); el método sigue siendo v3. En la 0.8.0 no llegó a cerrarse
ningún ticket explorado, así que nada se mide con dos huellas distintas.

### Revisor sombra

En una parte de los tickets con revisión de código (`[evaluacion] sombra`, 0,5 por defecto, por
`sha256("<proyecto>|<id>|sombra")`), un segundo revisor revisa la misma entrega que el real, ronda a ronda, en
paralelo y a ciegas. Es el escalón siguiente del revisor real en su escalera (Neon alto → Neon medio, Opus alto →
Opus medio): del mismo laboratorio que el real, así que la regla del otro laboratorio se cumple.

- **No decide nada.** Su veredicto va a `shadow_verdicts`, nunca a `verdicts`: ni las rondas, ni la integración,
  ni la tabla del revisor real lo leen. Sus ejecuciones no gastan el presupuesto del ticket. Si falla, se corta
  por cuota o tarda más de 10 minutos después del real, el ticket sigue igual.
- **Cómo se mide** (por ticket, emparejando rondas con el revisor real):
  - **omisión**: aprobó una ronda que el real bloqueó con bloqueantes verificados no descartados;
  - **alarma de más**: bloqueó con bloqueantes verificados donde el real aprobó;
  - **coincide**: el mismo veredicto;
  - **lo vio luego**: bloqueó la última ronda de algo que después se corrigió o se descartó, y el real lo aprobó.
- La fila es **descriptiva**: el revisor real no es un oráculo, así que no hay veredicto «igual de bueno». La tasa
  que se muestra es la de tickets sin omisión.

### Dificultad previa

Al crear el ticket, sin diff, con lo que nombra: rutas de código y globs de `--context`, `--allow` y el encargo
(los documentos no cuentan).

| Señal | Puntos |
|---|---|
| Rutas nombradas | +1 por encima de 3, +1 por encima de 8 |
| Módulos (dos primeros niveles de carpeta) | +1 por encima de 2, +1 por encima de 4 |
| Encargo de más de 4000 caracteres | +1 |
| Más de 6 criterios | +1 |
| Toca una ruta `risky` | +1 |

Banda: S hasta 1 punto, M hasta 3, L más. Se guarda en el ticket (`prior`) y entra en la calibración como
«orq (dificultad previa)», junto a la del Maestro. Un ticket con previa L no se explora.

### Exámenes sembrados

`orq examen sembrar` toma, por hash, un commit real (primero los integrados por tickets) y una línea de código que
ese commit añadió, y le aplica una mutación: una comparación (`<` ↔ `<=`, `>` ↔ `>=`), una condición invertida
(`==` ↔ `!=`, `&&` ↔ `||`, `and` ↔ `or`), un `+ 1` o `- 1` quitado, o un booleano cambiado. El examen es un commit
igual al original salvo esa línea, en `refs/orq/examenes/E-NNN`: no mueve ninguna rama ni se publica. Su ficha
(archivo, línea, antes y después) queda en el estado de orq, fuera del repositorio.

`orq examen lanzar --revisor X` lo da como un `audit_only` normal, con título neutro; cada revisor recibe cada
examen una vez. Al llegar el veredicto, el ticket se cierra solo: **detectado** si un hallazgo nombra el archivo y
una línea a 3 o menos de la sembrada, **como bloqueante** si además es blocker o major. Los exámenes no entran en
la tabla del trabajo real: tienen su sección, con la tasa de detección, su intervalo y el resultado por tipo de
fallo. Como la respuesta es cierta, no esperan a madurar.

Los fallos que una mutación no sabe hacer (un recurso sin liberar, una prueba que no prueba) se registran a mano
con `orq examen registrar`.

## Las métricas (v3)

### Coste

| Motor | Coste | Tipo |
|---|---|---|
| Claude | Lo que informa el CLI | `real` |
| Claude, ejecución fallida (o cortada esperando un cerrojo) sin coste informado | Al menos 0 $, sin cota superior | `incompleto` (se muestra `≥`) |
| agy | (lectura sin caché × precio + caché × precio de caché + (escrito + razonamiento) × precio de escritura), con su banda: ±15 % si el precio tiene varias fuentes, ±30 % si tiene una | `estimado` |
| agy, modelo sin precio | Sin cota superior | `sin precio` |
| Ollama | 0 | `local` |

El razonamiento se cobra como escritura (supuesto). El coste de un ticket para su autor es lo que gastaron sus
ejecuciones más las rondas del revisor después de la primera: cada corrección cuesta también una revisión.

**Coste por éxito limpio** = todo lo gastado en la casilla, fracasos incluidos, dividido entre los éxitos
limpios.

**Tokens ponderados (WT)**, una medida sin precios: lectura sin caché + 0,15 × caché + 5 × (escrito +
razonamiento). Se muestra en miles. No decide ningún veredicto.

### Dificultad medida

Se mide sobre **el código** entregado; los documentos (`*.md`, `*.txt`, `*.rst`, `docs/`) no cuentan.

| Puntos | Regla |
|---|---|
| +1 por cada escalón superado en líneas de código cambiadas | más de 40, 200 y 800 |
| +1 por cada escalón superado en archivos de código | más de 3 y 10 |
| +1 | toca alguna ruta `risky` del perfil |

Banda: **S** con 0–1 puntos, **M** con 2–3, **L** con 4 o más. Un ticket de código que solo entregó documentos
pasa al grupo **documentos** y se mide con sus documentos. Sin entrega medible (research, revisiones de
documentos, tickets antiguos sin commits), la banda es `?`.

Los criterios de aceptación ya no suman: los escribe el Maestro, y un Maestro que desglosa más los tickets que
piensa dar a Opus inflaría su dificultad.

### Resultado del autor

**Correcciones** = veredictos que pidieron cambios con algún bloqueante (blocker o major con cita verificada)
que la persona no descartó + compuertas que fallaron.

**Escalada suya** = orq escaló el ticket porque no hubo acuerdo con el revisor, no corrigió, terminó sin cambiar
nada o se pasó de presupuesto. Pedir permiso, un conflicto o que el revisor pida que decida la persona no
cuentan.

| Caso | ¿Cuenta? | Éxito | Limpio | Calidad |
|---|---|---|---|---|
| Aceptado, sin escalada suya, con 0 correcciones | sí | sí | sí | 1,00 |
| … con 1 corrección | sí | sí | sí | 0,75 |
| … con 2 o más | sí | sí | no | 0,50 |
| Aceptado tras una escalada suya | sí | sí | no | 0,50 como mucho |
| Aceptado y luego corregido (`--fixes`) o revertido | sí | no | no | 0,25 |
| Cancelado por `calidad` | sí | no | no | 0 |
| Intento explorado rescatado (v3), a nombre de la configuración explorada | sí | no | no | 0 |
| Cancelado por `alcance`, `proceso`, `duplicado` o sin motivo | no | — | — | — |
| Falló el proceso (sin integrar) | no | — | — | — |
| Sin autor, abierto, o el autor cambió de modelo a mitad (salvo un rescate) | no | — | — | — |

Lo que se compara en la tabla es la tasa de **éxito limpio**.

### Resultado del revisor (uno por revisor y ticket)

Es un **error** si se da alguno de estos casos:

- su último veredicto aprobó algo que luego se corrigió, se revirtió o la persona descartó por calidad
  (**falso aprobado**);
- aprobó mientras otro revisor de la misma ronda pedía cambios con bloqueantes verificados no descartados
  (**omisión**);
- la persona descartó con `orq ticket resolve` al menos la mitad de sus bloqueantes (**falsa alarma**);
- pidió cambios sin una sola cita verificada (**alarma sin fundamento**).

En cualquier otro caso es un **acierto**. Solo se juzgan las revisiones de código y de pruebas: en una auditoría
o en una revisión de documentos no hay una verdad posterior contra la que medir, así que esas casillas son
descriptivas.

Una **auditoría del mismo laboratorio** (`--mismo-laboratorio`, `Ticket.same_lab_audit`) no es una revisión
independiente: no entra en la tabla ni en el total de tickets, ni a favor ni en contra de su auditor o de quien
escribió lo auditado (tampoco por `--fixes`, que `orq ticket new` no acepta con ella), no lleva revisor sombra
y no cuenta como examen. La marca solo vale en `audit_only` y `spec_review`: en otro tipo se ignora al leer el
ticket, así que no saca a nadie de la tabla. `orq ranking` solo dice cuántas hubo, en
una línea aparte. No cambia nada para los tickets que ya había (ninguno lleva la marca), así que el método y su
huella siguen siendo los mismos.

### Madurez

Un ticket cuenta para los veredictos cuando lleva **14 días cerrado** a la fecha de corte. Hasta entonces aparece
en la tabla (columna `n`), pero no en `madur.` ni en los veredictos: una corrección posterior no ha tenido
tiempo de aparecer.

### Veredicto

Para cada configuración en su casilla (papel × tipo de trabajo × banda):

- **tasa de éxito limpio** sobre los tickets maduros, con su **intervalo de Wilson al 90 %**;
- calidad media, correcciones medias, ejecuciones fallidas, minutos, WT y coste por éxito limpio.

Los **minutos** de una ejecución no incluyen lo que esperó en la cola de un cerrojo (`RunRecord.lock_wait_s`):
esperar a Unity no es lentitud del modelo. Un turno cortado por esperar demasiado un cerrojo (`ok` sin valor) no
cuenta como fallo ni como éxito. Es un parámetro del método (`minutes_without_lock_wait`), así que cambia la huella.

Reglas:

1. Menos de **3** tickets maduros → «pocos datos».
2. Si ninguna configuración con datos suficientes falla → «nadie falla aquí: aún no distingue».
3. **Referencia** = la de extremo inferior del intervalo más alto **entre las que tienen al menos 8 tickets
   maduros**. Si ninguna los tiene → «sin referencia aún».
4. **Peor**: al menos 5 tickets, al menos 15 puntos por debajo de la referencia, y el **test exacto de Fisher**
   unilateral da p < 0,05.
5. **Igual de bueno y más barato**, si se cumple todo esto:
   - al menos **10** tickets;
   - probabilidad de al menos **0,75** de que su tasa sea la de la referencia menos 12 puntos o más. Es la
     probabilidad posterior con distribuciones Beta uniformes, integrada en una rejilla fija de 1000 puntos:
     exacta y sin azar;
   - calidad media no más de 0,15 por debajo de la referencia, y no más de 0,5 correcciones de más;
   - **más barato en el peor caso de las dos bandas**: su coste por éxito limpio más alto posible es al menos un
     20 % menor que el más bajo posible de la referencia (un coste real no tiene banda);
   - no tarda más de 1,5 veces lo que la referencia (mediana de minutos);
   - si no hay cota superior de coste (sin precio, coste incompleto), nunca es «más barato».
6. En cualquier otro caso → «sin diferencia clara».

La casilla «todas las dificultades» es un **resumen sin veredictos**. Mezclar bandas engaña: si un modelo barato
solo hace tickets S y uno caro solo L, el barato parecería igual de bueno.

### Calibración del Maestro

Para los tickets con dificultad declarada y medida a la vez, por cada Maestro:

- coincidencia: el porcentaje de tickets donde declarada = medida;
- desvío medio: (declarada − medida), con S = 0, M = 1 y L = 2. Positivo: sobreestima; negativo: subestima;
- la matriz declarada → medida.

Así el sesgo del Maestro es un dato más que se puede ver, y no entra en la tabla.

## Límites conocidos de v3

- **Las líneas cambiadas dependen también del autor.** Uno que escribe de más infla su propia dificultad. Medir
  la dificultad antes de empezar, desde el encargo, es trabajo pendiente.
- **«Sin acuerdo» depende también del revisor.** Un revisor más estricto hace escalar más al autor del otro
  laboratorio. Por eso cuenta lo mismo que dos correcciones, y no como un fracaso.
- **El coste de agy es estimado.** Los precios de Carbon, Argon e Hydrogen tienen una sola fuente, y el de la
  caché es un supuesto (10 %).
- **La exploración solo vale si el Maestro elige como siempre.** Si compensa pidiendo más caro, el escalón
  explorado es el que habría elegido. Las instrucciones se lo piden y los `--no-explorar` quedan contados.
- **La dificultad que permite explorar es la que declara el Maestro.** La dificultad previa medida (3.3) aún no
  existe.
- **Los revisores casi no tienen señal.** Hacen falta correcciones posteriores, descartes o revisores en
  paralelo.
- **Hay pocos datos, y además recientes.** Un ticket madura 14 días después de cerrarse: en un proyecto que
  empieza, la tabla solo describe hasta entonces.
- **El modelo detrás de un alias puede cambiar** (`orq models` dice qué versión respondió la última vez a cada uno). Para separar épocas: `--desde`.

## Por dónde seguiría (v3 y después)

1. ~~Exploración determinista~~ (hecha en v3). Para revisores, **modo sombra**: un segundo revisor barato que no
   bloquea, comparado con el real.
2. **Exámenes sembrados** para revisores: parches con un fallo conocido, para tener verdad sin esperar a que
   algo falle de verdad.
3. **Dificultad previa**, medida desde el encargo y los archivos de contexto.
4. **Habilidad frente a dificultad** (teoría de respuesta al ítem, como el Elo), con encogimiento por escalón y
   laboratorio, cuando haya cientos de tickets.
5. **Normalizar la severidad entre laboratorios.** Hoy los revisores de Claude sacan bastantes más hallazgos por
   ronda que los de Gemini (Opus, 33 en 4 rondas de un mismo ticket; Neon, de 0 a 6 por ronda).
