# Manual de la app de orq

Cómo se usa orq desde el teléfono (la app de Android o el navegador), qué puede hacer y qué no.
El detalle técnico está en `docs/protocolo-rc.md` (el contrato) y en `relay/README.md` (el relé).

## 1. La idea en un minuto

orq corre **en tu ordenador**: ahí están el Maestro, los tickets, los agentes y el código. El teléfono
no ejecuta nada de eso: es una ventana a esa sesión, con la que ves lo que pasa y das órdenes.

Entre los dos hay un **relé**: un servidor pequeño que levantas tú (en casa o en la nube; está en
`relay/`), con una dirección como `https://orq.tu-dominio.example`. El ordenador y el teléfono se
conectan los dos hacia él; en el ordenador no se abre ningún puerto. Todo lo que pasa por el relé va
cifrado de extremo a extremo: el relé reparte sobres cerrados y no puede leerlos ni dar órdenes.

```
teléfono  ⇄  relé (tu servidor)  ⇄  orq en tu PC  →  Maestro y agentes (Claude, Gemini, Codex, local)
```

## 2. Qué hace falta para que funcione

| Pieza | Tiene que estar |
| --- | --- |
| Tu ordenador | **Encendido, sin suspender, y con orq abierto**: la sesión Inicio (`orq rc home`) o un proyecto (`orq rc`, `orq --rc`) |
| Tu servidor | Encendido, con el relé arriba (y `orq-voz` si quieres dictar) |
| El teléfono | Emparejado una vez, con internet |

**Con orq cerrado no hay Maestro al que hablarle.** La app abre igual y enseña lo último que supo (lo
dice: «sin conexión con el ordenador»). Si el ordenador está **apagado**, se puede encender desde el
teléfono, una vez preparado (ver «Encender el ordenador desde el teléfono», más abajo).

Para trabajar lejos del ordenador basta con dejar abierta la sesión **Inicio**:

```
orq rc home               la sesión Inicio: desde ella el teléfono abre cualquier proyecto, o crea uno
orq rc home --background  lo mismo, sin ventana: escribe en su registro y la terminal queda libre
orq rc status             el relé y las sesiones abiertas en este ordenador, con su registro
orq rc stop home          cierra la sesión Inicio (orq rc stop: la del proyecto; orq rc stop all: todas)
```

Con `orq rc wake on` se abre sola, sin ninguna ventana, cada vez que Windows arranca (ver más abajo). Si prefieres dejar un
proyecto concreto, `orq rc` dentro de su carpeta, o `orq --rc` para tener además la interfaz de siempre
en la pantalla. Desactiva la suspensión de Windows mientras tanto: un ordenador suspendido es, para el
teléfono, un ordenador apagado.

### Abrir o empezar un proyecto desde el teléfono

En «Sesiones» → **«Abrir un proyecto»** salen los proyectos del ordenador: las carpetas con un
repositorio git (o un `orq.toml`) dentro de las carpetas que le digas a orq, y los proyectos que orq ya
conoce. Tocas uno y el ordenador abre `orq rc` en él, sin ventana; a los pocos segundos
aparece en «Sesiones» y cambias a él. **«Proyecto nuevo»** crea una carpeta vacía con su repositorio y
la abre igual: después le cuentas al Maestro qué quieres construir.

Dónde están tus proyectos se dice una vez, en la configuración de orq (`orq rc wake status` dice dónde
está ese archivo y qué carpetas ve):

```
[rc]
projects = ["C:/Users/tu-usuario/proyectos"]
```

El teléfono nombra un proyecto por un identificador de esa lista: nunca manda una ruta, y no puede abrir
nada fuera de esas carpetas.

## 3. Primera vez

1. **Instala la app.** En el teléfono abre `https://<tu relé>/app/orq.apk` y acepta
   instalarla (Android pedirá permiso para instalar desde el navegador). También puedes usar solo el
   navegador, sin instalar nada; la app es más segura porque su programa va dentro del APK firmado y no
   se descarga del relé cada vez.
2. **Empareja.** En el ordenador: `orq rc pair --name "Mi teléfono"`. Sale un QR. Escanéalo con la cámara del
   teléfono y elige **«Abrir en la app»**. El código vale una vez y caduca a los 10 minutos.
3. **Guarda tu llave.** La primera vez la app pide tu huella o tu cara: crea una llave dentro del
   teléfono que no se puede copiar. Desde entonces, para entrar hace falta esa huella.
4. **Enciende los avisos** en «Sesiones» → «Avisos».

Quitar un teléfono (perdido, vendido): `orq rc revoke "Mi teléfono"` en el ordenador. Cambia la clave de la
casa en el acto y ese teléfono deja de poder leer nada.

### Encender el ordenador desde el teléfono

Si el relé está en un servidor de la misma red de casa que el ordenador, puede mandarle el «paquete
mágico» de Wake-on-LAN. Al arrancar Windows se abre sola la sesión Inicio, y en uno o dos minutos
aparece en el teléfono; desde ahí abres el proyecto que quieras. Se prepara una vez:

1. **BIOS** (tuyo): Wake on LAN (a veces «Power On By PCI-E» o «Resume by LAN») activado, y ErP /
   Deep Sleep apagado; si no, la tarjeta de red queda sin corriente al apagar.
2. **Windows** (tuyo): entrar sin contraseña al encender, para que la sesión arranque sola. Conviene
   desactivar en la tarjeta «Modo de energía ultrabaja» (Administrador de dispositivos → la tarjeta →
   Opciones avanzadas): en las Intel I219 puede impedir despertar desde apagado.
3. **En el ordenador:** `orq rc wake on`. Le dice al relé la MAC de la tarjeta de cable y deja la
   sesión Inicio (`orq rc home`) arrancando sola al iniciar Windows. `orq rc wake status` dice cómo está
   todo; `orq rc wake off` lo deshace.
4. **En el servidor del relé:** `ORQ_RELAY_WAKE=on` y el servicio `wake` del compose arriba
   (`relay/README.md`).

Después, con el ordenador apagado, aparece **«Encender el ordenador»** en el aviso de arriba, en la
pantalla de «El ordenador no está conectado» y en «Sesiones». Va por cable: por Wi-Fi casi ningún equipo
despierta. Desde suspensión también funciona, y ahí orq ya estaba abierto.

## 4. Lo que ves en la app

- **Esquema.** El Maestro arriba y una columna por ticket abierto, con quién trabaja en cada uno, su
  modelo y lo que hace ahora. Un ticket que no avanza dice por qué y desde cuándo (plaza, tarjeta
  gráfica, cuota, sitio en disco, cerrojo, su turno en un lote u otro ticket). Un agente que repite la
  misma llamada sale como «DA VUELTAS», y su detalle dice cuál y cuántas veces seguidas; orq lo corta solo
  si insiste.
- **Espacio.** La misma información como un sistema: el Maestro en el centro, los tickets orbitando y
  los agentes como lunas. Se cambia con el botón de vista. La leyenda (botón ⓘ) va arriba; la tarjeta de
  lo que tocas sale abajo, sin taparla.
- **Conversación.** Hablas con el Maestro, escribiendo o dictando. En el chat solo está la conversación:
  lo que tú le dices, lo que él te dice a ti, lo que publica para que leas y, si un turno falla, por qué.
  Si has subido a leer, lo nuevo no mueve la pantalla: la flecha de abajo dice cuántos mensajes hay (tócala
  para ir al último), y al cambiar de pestaña y volver sigues donde estabas.
  - **Actividad** (en el menú «…» de la tarjeta del Maestro): todo lo demás, en orden. Las órdenes que
    ejecutó (tócalas para ver el resultado), los avisos que orq le dio, los mensajes de otras sesiones, las
    notas de orq y el registro del Maestro, con la ficha de cada ticket que aparece. La tarjeta enseña
    cuántas entradas nuevas hay desde la última vez que la abriste; no llega ningún aviso al teléfono.
  - **El Maestro escribe menos.** Te escribe cuando debes saber, decidir o aprobar algo, cuando termina lo
    que pediste o cuando preguntas. Si un aviso de orq no trae nada para ti, deja una línea que empieza por
    «[registro]»: va a Actividad y no suena. En el ordenador esa línea se ve atenuada.
- **Te esperan.** Lo que necesita tu decisión: aprobar, devolver, cancelar o integrar un ticket, y las
  preguntas que te dejó el Maestro. Los **permisos pendientes** van arriba del todo, cada uno con lo que le
  queda («caduca en N min»); la lista no se redibuja mientras tienes un dedo encima. La ficha del ticket
  dice por qué espera y desde cuándo. Un ticket con hallazgos graves sin cita verificada no sale como listo
  para integrar, sino en «Fallos y atascos». **Devolver al autor** vuelve a poner el ticket en la cola con tu nota
  para el mismo agente; **Pasar al Maestro** le cuenta al Maestro qué falló o qué quieres (escrito o
  dictado) y él decide cómo seguir: devolverlo con una nota, rehacerlo en tickets nuevos o lo que pidas.
  Lo ves en la conversación. Al pedir **Integrar**, el ticket sale de aquí y queda «POR INTEGRAR»
  hasta que orq lo fusiona (puede esperar su turno o el cerrojo de Unity); mientras tanto no se puede
  aprobar, porque eso lo cerraría sin integrar.
  «Aprobar sin integrar» cierra lo que no tiene nada que integrar (un informe, algo ya integrado). Con
  trabajo sin integrar, el ticket queda aprobado pero sigue aquí, y orq te dice cómo integrarlo; si está
  escalado, no lo aprueba: se integra tal como está o se cancela (su rama se conserva).
  - **Te toca**, arriba, solo por debajo de los permisos pendientes: lo que el Maestro te dejó por hacer a ti (probar algo en el móvil,
    contestar una pregunta, mirar un ticket), con una casilla por paso. Tocas la fila entera para marcarlo
    hecho y otra vez para deshacerlo; el Maestro lo ve al momento. Si el Maestro cambió la lista mientras
    la mirabas, no se marca nada y ves la nueva. Poner o borrar la lista es cosa suya (`orq pendientes`).
  - **Poder pleno**, junto al piloto automático: durante unas horas (de 1 a 24) el Maestro puede con orq
    lo que puedes tú, menos encenderlo o alargarlo, para cumplir un objetivo que escribes tú. La tarjeta
    dice si está encendido, cuánto le queda, el objetivo y quién lo encendió. **Encender…** y
    **Alargar…** piden primero tu huella (o el bloqueo del teléfono); **Apagar** solo pide confirmar.
    **Resumen** cuenta qué hizo el Maestro con él y qué sigue vigente después (y desde qué teléfono se
    encendió o alargó). Encenderlo desde el teléfono viene **apagado** en cada proyecto: hasta que lo
    permites tú en el ordenador (`orq perfil cambiar pleno.phone_on true --por "<motivo>"`), la tarjeta lo
    enseña, lo apaga y lee su resumen, y «Encender…» te explica eso mismo con la orden. El Maestro no
    puede cambiar ese permiso, ni con el poder pleno. Alargar cuenta las horas **desde ahora**, como en la
    terminal, y nunca lo acorta: si pides menos de lo que le queda, te dice cuántas hacen falta (para que
    acabe antes, apágalo). Cada vez que se enciende o se alarga desde un teléfono te llega un aviso.
  - **Integrar todos**, sobre «Listos para integrar» cuando hay dos o más: orq calcula el orden y te lo
    enseña antes de pedir nada (por qué va cada uno donde va, y cuáles se quedan fuera y por qué; por
    ejemplo, porque chocan con otro, o porque su revisor pide cambios con hallazgos graves sin cita
    verificada), y si después de cada uno se publica la rama o no, como lo dice la
    terminal. Si al confirmar el plan ya no es el que viste (llegó otro ticket, alguno cambió), no se pide
    nada y ves el nuevo. Si otro orq pide uno de esos tickets justo en ese instante, el lote se pide hasta
    ahí y te lo dice. Mientras el lote avanza, cada ticket dice si se
    integra ahora o espera su turno; si uno no entra, los que quedan no se intentan y una tarjeta te dice
    dónde se paró y por qué, hasta que tocas «Entendido».
  - **Auditoría NO independiente.** Si una auditoría la hizo un modelo del mismo laboratorio que el
    autor (los dos de Anthropic, por ejemplo), su visto bueno no cuenta como aprobación: el ticket, su
    revisión y el informe del revisor lo dicen en amarillo («Auditoría NO independiente (mismo
    laboratorio): no cuenta como aprobación»). Sin veredicto todavía, la marca va aparte, sin tapar lo
    que espera el ticket. Revísalo tú o pide otra revisión.

  Con un orq antiguo en el ordenador, «Te toca», el poder pleno e «Integrar todos» no aparecen.
- **Cuotas.** Cuánto llevas gastado de cada cuenta, cuándo se restablece, qué está en pausa por cuota y
  el interruptor de reanudación automática. También el coste por ticket.
- **Artefactos.** Todo lo que se te dejó para leer o mirar, en un solo sitio: los informes, capturas y
  vídeos de los tickets y los documentos que te publica el Maestro (`orq artefacto add`). Lo más reciente
  primero, agrupado por día; cada tarjeta dice qué es, de dónde viene (el Maestro, tú o un ticket), la
  hora, el tamaño, la versión y si es **nuevo** (no lo has abierto en este teléfono). El buscador encuentra
  por nombre, título, número de ticket o título del ticket, sin importar acentos, mayúsculas ni guiones
  («plan implementacion» encuentra «Plan de implementación v01»). Los filtros separan lo del Maestro de lo
  de los tickets y documentos, imágenes, vídeo y audio u otros. Con cientos, salen de 60 en 60 («Ver
  más»). Sin conexión se ve la última lista y se abre lo que ya abriste; olvidar el teléfono, o quitar una
  sesión de la lista, borra esa lista guardada y las marcas de «nuevo». Una pregunta del Maestro en Te esperan ofrece «Ver …» para leer antes de
  contestar, y su aviso en la conversación se toca para abrirlo.
- **El visor.** Un documento se lee a un ancho cómodo con su índice (plegado arriba en el teléfono, fijo
  al lado en una pantalla ancha); las tablas anchas se desplazan solas; el código lleva colores y
  «Copiar»; las imágenes del mismo artefacto salen dentro del texto (nunca se descarga nada de internet).
  Un enlace a una sección del mismo documento («ver [Riesgos](#riesgos)») salta a ella. Una página HTML se
  enseña aislada (sin scripts, sin red, los enlaces no se abren) o como código. JSON se pliega y CSV se ve
  como tabla; una muy grande enseña su principio (60 columnas y unas 20 000 celdas como mucho), lo dice, y
  entera está en «Texto». Si hay varias versiones de un título, se salta entre ellas arriba.
  - **Imágenes y vídeos** ocupan la pantalla entera, también con el teléfono en horizontal. En una imagen:
    pellizca o toca dos veces para acercar, arrastra para moverla y toca una vez para dejar solo la imagen
    (otra vez, y vuelve la barra). El vídeo lleva los controles del teléfono. La **ⓘ** enseña la nota, la
    versión y de dónde viene. En la app de Android, el botón de pantalla completa del vídeo lo pone sobre
    toda la ventana, sin las barras del sistema (deslizando desde un borde salen un momento); se sale con el
    mismo botón o con el atrás del teléfono, que entonces no cierra el visor, y también al pasar la app a
    segundo plano.
  - **Pasar de uno a otro** sin volver a la lista: desliza a los lados, o usa las flechas de la pantalla o
    del teclado. Va en el orden de la lista, con la búsqueda y los filtros que tenías; si lo abriste desde
    un ticket o la conversación, por los archivos de ese ticket o artefacto.
  - **Cerrar**: la ✕ (o «Volver»), el gesto o botón atrás del teléfono, o Escape. La lista sigue donde
    estaba, por muchos que hayas pasado.
- **Entregas** (desde la ficha de un ticket). Los informes y archivos de ese ticket, con el mismo visor.
  Todo se descifra en el teléfono.
- **Sesiones.** Los proyectos abiertos, «Abrir un proyecto», este teléfono, los avisos, el tema y la
  versión de la app, y «Cómo se usa»: una guía de tarjetas animadas (se abre sola la primera vez).

En un teléfono estrecho la barra de abajo lleva seis pestañas; «Conversación» se lee «Chat» para que
quepan todas.

La nova de la cabecera dice el estado de un vistazo: pulso lento en reposo, más rápido y brillante
cuando hay agentes trabajando, y cambia de color cuando algo espera tu decisión o algo falló.

## 5. Sesiones: cuántas y cómo

- Una sesión de orq es **un proyecto abierto en el ordenador**. Por proyecto hay una sola a la vez (si
  abres orq dos veces en la misma carpeta, la segunda avisa que ya hay una).
- Puedes tener **varios proyectos abiertos a la vez**, cada uno con su `orq rc` (abiertos en el
  ordenador o desde «Abrir un proyecto»). El teléfono los lista en «Sesiones» y cambias de uno a otro.
- **Inicio** (`orq rc home`) es una sesión más, en una carpeta propia de orq: sirve para abrir las
  otras y también puedes hablar con su Maestro, pero no es un proyecto.
- Dentro de un proyecto hay **un Maestro** y, colgando de él, tantos tickets como quieras. Cada ticket
  lleva su autor y sus revisores. Por defecto trabajan hasta 2 agentes por laboratorio a la vez y 1
  modelo local (`[limits]` en el perfil); el resto espera en cola.
- Las **conversaciones** se guardan todas. Desde el teléfono puedes empezar una nueva, abrir una
  anterior o compactar la actual.
- Varios teléfonos pueden estar emparejados a la vez; todos ven lo mismo.

## 6. Elegir el modelo del Maestro

Sí: cualquier modelo de cualquiera de los motores que tengas con sesión iniciada en el ordenador.

- **Anthropic** por Claude Code (`claude:fable`, `claude:opus`, `claude:sonnet`, `claude:haiku`).
- **Google** por Antigravity (`agy:gemini-…`), que además da acceso a modelos de Claude y GPT con la
  cuota de esa cuenta.
- **OpenAI** por Codex (`codex:…`).
- **Locales** por Ollama (`ollama:…`), sin cuota pero usando la tarjeta gráfica (quien la reserve con
  `orq gpu reserve`, por ejemplo un motor de juego o ComfyUI, tiene prioridad).

Al arrancar: `orq rc --maestro agy:gemini-4-neon@high`. Sin `--maestro` sigue con el último que usó el
proyecto. **Desde el teléfono**, en la vista del Maestro, «Cambiar de Maestro» lista los disponibles con su
esfuerzo; el cambio conserva la conversación: el nuevo Maestro recibe un resumen de lo hablado.

Los agentes de cada ticket se eligen aparte (los propone el Maestro o los fijas tú): el Maestro puede
ser de Gemini y los autores de Claude, o al revés. `orq models` lista todo lo disponible.

**`/plan` y `/goal`**, como en Claude Code y agy. Se escriben al principio del mensaje, en la app o en
la interfaz del ordenador:

- `/plan <tarea>`: el Maestro investiga y propone un plan **sin cambiar nada**. Con Claude, el plan te
  llega a «Te esperan» como pregunta: «Aprobar el plan» lo deja seguir; «Seguir planificando» o una
  respuesta tuya («quita el paso 2») lo devuelve a planificar. Con agy, el plan sale en la conversación
  y le dices si sigue.
- `/goal <condición>`: el Maestro sigue trabajando, turno tras turno, hasta que se cumpla («los tests
  de combate pasan y el APK compila»). `/goal` solo dice el objetivo en curso; `/goal clear` lo quita.

Con otros motores (Codex, modelos locales) orq se lo pide con palabras.

## 7. La voz

1. Tocas el micrófono y hablas (hasta 2 minutos por grabación). Tocas otra vez para parar. Está en la
   conversación y junto a cada campo donde se escribe: la nota al devolver un ticket, «Pasar al Maestro»,
   las notas de un ticket, «Otra respuesta» y el nombre de una sesión.
2. **En la app de Android (0.5.0 o posterior)** el texto lo pone el reconocimiento de voz del propio
   teléfono, el mismo del dictado de Gboard: vas viendo las palabras mientras hablas y, en Android con reconocimiento sin conexión, el
   audio no sale del teléfono. Necesita el español descargado para usarlo sin conexión (Ajustes ›
   Sistema › Idiomas › Reconocimiento de voz). Termina cuando tocas otra vez o tras 10 segundos de
   silencio.
3. **En el navegador**, el audio viaja al relé, que lo pasa a texto con **Whisper** (whisper.cpp, modelo large-v3-turbo) en
   la tarjeta gráfica del servidor del relé. Como orientación, en una placa ARM con GPU NVIDIA y 8 GB compartidos, una frase de 10 segundos
   tarda alrededor de 1 segundo con el modelo ya cargado, y unos 3 si llevaba más de 10 minutos sin usarse (se descarga solo
   para liberar memoria).
4. El texto **cae en la caja de mensaje, no se envía solo**. Lo revisas, corriges si hace falta y
   envías.

Si el servicio de voz del relé está caído, el navegador usa su propio dictado cuando lo tiene.

**Qué tan fiable es.** Whisper large-v3-turbo es de lo mejor que hay en español para habla clara: en
frases normales acierta casi todo, con puntuación incluida. Donde falla:

- **Nombres técnicos y siglas** (nombres de archivos, ramas, clases, «T-012», palabras en inglés en
  medio del español). El relé le pasa un vocabulario de ayuda (orq, Maestro, ticket, nombres
  de modelos…), ampliable con `ORQ_VOICE_PROMPT`, pero no es infalible.
- **Ruido, viento, hablar lejos del micrófono** o varias voces a la vez.
- **Silencios largos**: a veces rellena con una frase inventada. Si grabas sin decir nada, borra lo que
  salga.

Por eso el texto nunca se envía sin que lo veas. No se ha medido una tasa de error propia con tu voz;
la regla práctica es leer antes de enviar, sobre todo cuando la orden nombra archivos o tickets.

**Privacidad de la voz.** En el navegador es la única excepción al cifrado de extremo a extremo: el
relé (tu servidor) ve el audio mientras lo transcribe. No lo guarda, y no sale de ese servidor. En la
app, con el reconocimiento en el teléfono, el audio no sale del teléfono.

## 8. Avisos en el teléfono

Con los avisos encendidos, el teléfono te avisa aunque la app esté cerrada:

| Aviso | Cuándo |
| --- | --- |
| Un ticket te espera | Terminó y pasó sus revisiones: falta que lo aceptes o lo integres |
| Se escaló | Los revisores no se pusieron de acuerdo o hay algo que solo tú puedes decidir |
| Falló | Un ticket no pudo terminar |
| Terminó | Un ticket se cerró solo (un informe, una integración) |
| Pregunta | El Maestro te dejó una decisión |
| El Maestro contestó | Respondió a algo que le dijiste desde el teléfono cuando ya no mirabas |
| Cuota agotada | Una cuenta llegó a su límite: dice a qué hora vuelve y qué quedó en pausa |
| Cuota disponible | La cuenta volvió y el trabajo se reanudó solo |

Con el teléfono bloqueado el aviso solo dice «orq: algo te espera»; el detalle aparece al
desbloquear. Al tocarlo te lleva al ticket, a la conversación o a las cuotas, según el caso.

**Contestar sin abrir la app** (app de Android 0.4.0 o posterior). Un permiso trae los botones
«Permitir» y «Rechazar»; una pregunta del Maestro trae «Responder», donde escribes o eliges una de sus
opciones. Solo funcionan con el teléfono desbloqueado. Usan la misma huella que la app: si hace más
de 12 horas que no entras, el aviso te pide abrir la app y pasar la huella. «Permitir siempre» solo
está en la app, donde se ve la regla que quedaría guardada.

Con la app abierta, los avisos salen como una franja abajo. En «Sesiones» → «Avisos con la app
abierta» eliges cuánto duran: de 0 (no salen) a 5 segundos. Por defecto, 2,5.

En la app de Android los avisos los recibe un servicio propio (verás «orq · escuchando avisos» fijo en
la barra); no dependen de Google. Para que Android no lo duerma, quítale a orq la optimización de
batería.

**Piloto automático** (por proyecto, apagado por defecto). Para dejar trabajar a los agentes sin
contestar permisos, por ejemplo de noche. Se enciende en «Te esperan» → «Piloto automático», o con
`orq piloto on` (`off` lo apaga; sin nada, dice cómo está). Encendido:

- los autores de Claude trabajan en el modo automático de Claude Code, como el Maestro: lo rutinario
  (tests, compilar, leer y escribir en su carpeta) corre solo, y lo que su clasificador ve delicado se
  rechaza con su motivo; el agente entrega lo que tenga y dice qué le faltó. Solo pueden escribir
  archivos dentro de su carpeta de trabajo;
- el Maestro de agy deja de preguntarte y decide la revisión del propio agy;
- los autores de agy ya trabajaban así (el modo automático de agy) y no cambian; con o sin piloto, no
  pueden escribir archivos fuera de su carpeta de trabajo;
- el Maestro puede cerrar un ticket de solo lectura (research, audit_only, spec_review) que se paró porque
  a su agente le faltó un permiso, si el informe ya responde lo que se pidió y lo bloqueado era secundario
  (`orq ticket aceptar`). Deja el motivo en el historial del ticket («cerrado por el Maestro: …») y te
  llega como cualquier cambio de estado. Con el piloto apagado ese ticket te espera en «Te esperan» →
  «Fallos y atascos»: lo cierras con «⋯» → «Aprobar sin integrar», o le pasas el permiso;
- aprobar, integrar, borrar, hacer push y encender el piloto siguen siendo solo tuyos.

Un informe que se entrega pero deja algo secundario sin comprobar ya no se para: queda HECHO y su ficha
dice «quedó sin verificar: …» (la sección «## Sin verificar» del informe). Un implement o un spike sin
revisor lo dice en su línea de tiempo («creado sin revisión»).

Desde el teléfono cambia también a los autores de Claude que ya están trabajando; con `orq piloto` en
el ordenador, solo a los que arranquen después. Lo que ya estaba preguntado sigue en «Te esperan».

**El Maestro contesta los permisos** (por proyecto, apagado por defecto): `answer_permissions = true`
en la sección `[maestro]` del `orq.toml`. Cada permiso que pide un agente le llega también al Maestro, que
puede permitirlo (una vez, nunca «siempre») o rechazarlo con `orq permiso answer`. orq no le deja
permitir la red, instalar paquetes, `git push`/`fetch`, rutas fuera de la carpeta del ticket, los ajustes de
Claude Code o agy, `ProjectSettings/`, el perfil de orq, `.env` y claves, ni `adb` sin el cerrojo `phone`:
eso queda para ti. Lo que contesta aparece en la actividad como «permitido por el Maestro» o «rechazado por
el Maestro». Las preguntas de producto (`orq decision ask`) siguen siendo tuyas. Si no te gusta cómo
contesta, quita la línea del perfil.

«Permitir siempre» guarda una regla con lo que el comando ejecuta: `& .\tools\x.ps1`,
`python -m pytest`, `npm test`. Para `powershell -Command …`, `python -c …` y parecidos no hay regla
(se permiten una vez), porque cubriría cualquier código. Las reglas que cubrían un programa entero
(`powershell.exe`, `git` a secas) dejaron de usarse el 2026-11-30.

## 9. Cuotas y reanudación automática

Cada cuenta (Anthropic, Gemini, etc.) tiene ventanas de uso. orq las vigila y:

- **Deja de lanzar trabajo nuevo** en una cuenta cuando pasa del 85 % de su ventana (`[limits]
  stop_at`), para no quedarse a medias.
- **Si un agente se corta por cuota**, su ticket queda en «pausa por cuota» con todo lo hecho guardado
  en su carpeta de trabajo. No se pierde ni se marca como fallo.
- **Cuando la ventana se restablece, lo reanuda solo**: el ticket vuelve a la cola y el agente retoma
  su misma sesión donde iba. Si quien se cortó fue el Maestro a mitad de un turno, orq le dice que
  continúe.
- Te avisa las dos veces: al cortarse (con la hora de vuelta) y al reanudar.

Está **encendido por defecto**. Se apaga y se enciende:

- en el teléfono: «Cuotas» → «Reanudar solo al volver la cuota»;
- en el ordenador: `orq quota --resume off` / `on` (por proyecto);
- para todos los proyectos por defecto: `[limits] resume_after_quota = false` en el perfil.

Apagado, lo cortado se queda en pausa hasta que tú lo devuelvas a la cola.

**Cuánto trabaja y gasta cada sesión.** En «Sesiones» → «Esta sesión» eliges, solo para el proyecto
abierto:

- «Agentes a la vez por laboratorio», de 1 a 8 (el perfil dice 2: `[limits] max_agents_per_lab`). Más
  agentes terminan antes, pero gastan la cuota más rápido. Si lo bajas, los que ya trabajan terminan lo suyo.
- por cada motor que el ordenador tiene instalado (Claude Code, Antigravity, Codex), hasta qué parte de su
  cuota gasta, del 50 % al 100 % (el perfil dice 85 %: `stop_at` y `stop_at_engine`). En 100 % no hay
  límite: puede gastarla entera.

Lo que eliges ahí manda sobre el perfil en ese proyecto; lo que no tocas sigue al perfil. `orq status` lo
enseña en el ordenador. Con un orq antiguo en el ordenador, el bloque no aparece.

Condiciones: el ordenador tiene que seguir encendido con orq abierto durante la espera (es orq quien
reanuda). Si el CLI no dice cuándo vuelve la cuota, orq prueba a los 15 minutos y va doblando la espera
hasta una hora. Con Claude, orq no lanza nada mientras la cuenta pueda estar cobrando uso extra.

Esto, junto con `by = "maestro"` en `[integrate]`, es lo que permite dejarlo trabajando una noche
entera: los tickets avanzan, se pausan si se acaba la cuota, siguen cuando vuelve, y por la mañana
tienes los avisos de lo que te espera.

## 10. Seguridad, en corto

- **Cifrado de extremo a extremo** (AES-256-GCM). El relé solo ve sobres cerrados.
- **Cada orden va firmada** por tu teléfono y el ordenador comprueba la firma: ni el relé ni quien lo
  ataque puede dar órdenes.
- **La puerta.** Tener el teléfono no basta: para entrar hace falta tu huella o tu cara, que
  desbloquean una llave guardada en el hardware del teléfono. El pase dura 12 horas.
- **La huella para el poder pleno.** Encenderlo o alargarlo desde el teléfono vuelve a pedir la huella,
  con la misma llave. Esa comprobación la hace el propio teléfono: evita un toque sin querer o que otra
  persona lo encienda con tu teléfono desbloqueado, pero el ordenador no puede comprobarla. Por eso
  encenderlo desde el teléfono viene apagado y solo lo permites tú, en el ordenador
  (`orq perfil cambiar pleno.phone_on true --por "<motivo>"`); apagarlo siempre se puede. Lo que sí
  queda en el ordenador es qué teléfono lo encendió o alargó: en su rastro, en el resumen y en un aviso.
- **Límites.** El relé y el gateway frenan a quien pruebe credenciales o inunde de peticiones; un
  teléfono con credencial válida nunca queda fuera por lo que hagan otros desde su misma red.
- **Lo que un teléfono puede pedir** es una lista cerrada (hablar con el Maestro, actuar sobre tickets,
  leer entregas, abrir o crear un proyecto dentro de tus carpetas de proyectos). No existe ninguna orden
  que ejecute un comando ni que lea un archivo cualquiera del ordenador.
- **Tus obligaciones:** no compartas el QR de emparejar; revoca el teléfono si lo pierdes; guarda una
  copia de la clave de firma de la app (abajo).

## 11. La clave de firma de la app

Android solo acepta una actualización de la app si viene firmada con la misma clave que la instalada.
Esa clave está solo en tu ordenador:

```
%LOCALAPPDATA%\orq\android\orq-release.jks            la clave
%LOCALAPPDATA%\orq\android\orq-release.properties     su contraseña
```

Si se pierden, no se puede publicar ninguna actualización: habría que desinstalar la app en cada
teléfono, instalar una firmada con clave nueva y emparejar otra vez. Guarda una copia de los dos
archivos fuera del ordenador (gestor de contraseñas o un USB cifrado). No van al repositorio ni a un
chat.

Publicar una versión nueva: `android\build.ps1` y luego `orq rc app android\build\orq.apk`. Los teléfonos
ven «Hay una versión nueva» en «Sesiones».

## 12. Lo que no hace (todavía)

- **No apaga ni reinicia el ordenador**, y encenderlo necesita el cable y la preparación de arriba.
- **iPhone:** no hay app nativa; orq se instala como app web en la pantalla de inicio. Pasos, límites y qué aporta un Mac en `docs/iphone.md`.
- **No edita código desde el teléfono**: se le pide al Maestro.
- **No pone ni borra la lista «Te toca»**: solo marca y desmarca sus pasos.
- **No busca dentro del contenido** de los artefactos, ni se comentan o editan desde el teléfono: el
  buscador mira nombres y títulos.

## 13. Si algo no va

| Qué ves | Qué mirar |
| --- | --- |
| «Sin conexión con el ordenador» | ¿El PC está encendido, sin suspender y con `orq rc home` (u `orq rc`) abierto? `orq rc status` lo dice |
| «Abrir un proyecto» no lista nada | Falta `projects = [...]` en `[rc]` de la configuración de orq |
| No pasa de la puerta | La huella se canceló: toca «Entrar». Si cambiaste de navegador a app (o al revés), empareja de nuevo |
| «Este teléfono ya no está emparejado» | Se revocó o caducó: `orq rc pair` |
| El micrófono no transcribe | En la app: el mensaje dice la causa (permiso, micrófono ocupado o bloqueado, falta el español sin conexión). En el navegador: el servicio `orq-voz` del servidor. Mientras tanto, el dictado del teclado |
| Las capturas o grabaciones de la app salen en negro | Es a propósito: «Sesiones» → «Permitir capturas de pantalla». Apágalo al terminar |
| No llegan avisos | Avisos encendidos en «Sesiones»; permiso de notificaciones; sin optimización de batería |
| Un ticket lleva mucho en «pausa por cuota» | «Cuotas» dice hasta cuándo; si la reanudación está apagada, devuélvelo a la cola |
