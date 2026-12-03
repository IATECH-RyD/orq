# Arquitectura de orq: qué vive dónde

Mapa del repositorio para quien vaya a tocar orq (una persona o un agente). Dice qué hace cada pieza,
dónde está y cómo se conectan, para no tener que buscarlo otra vez. El *porqué* de las decisiones está en
la especificación interna del proyecto, que no se publica; el contrato entre el ordenador, el relé y el
teléfono, en `docs/protocolo-rc.md`;
el uso de la app, en `docs/manual-app.md`. Actualizado el 2026-12-01.

## La idea en una línea

orq es la entrada única a un proyecto: un **Maestro** (una conversación larga con el modelo y la CLI que
elijas: Claude Code, agy/Gemini, Codex, Ollama) reparte **tickets** a **agentes** de cualquier laboratorio,
los hace revisar por otro laboratorio y pasar compuertas, y la persona decide desde la terminal o desde el
teléfono. Cada trabajador recibe solo lo suyo (rol, encargo, herramientas, carpeta), para gastar pocos tokens.

```
           persona                                     persona (teléfono)
              │                                               │
     ┌────────┴────────┐                     ┌────────────────┴───────────────┐
     │  TUI (src/orq/  │                     │  app Android (android/) =      │
     │  tui/)          │                     │  cliente web (relay/web/) +    │
     └────────┬────────┘                     │  envoltura nativa               │
              │                              └────────────────┬───────────────┘
              │                                               │ WebSocket, cifrado extremo a extremo
              │                              ┌────────────────┴───────────────┐
              │                              │  relé (relay/src/, Bun)        │
              │                              │  no lee nada de la sesión      │
              │                              └────────────────┬───────────────┘
              │                                               │ HTTP largo (link.py)
     ┌────────┴───────────────────────────────────────────────┴───────────────┐
     │  un proceso orq por proyecto: Hub (core/hub.py)                         │
     │    Maestro (core/maestro.py) ── Scheduler (core/scheduler.py) ── rc/bridge.py
     │         │                          │                                    │
     │   adaptadores (adapters/*.py): procesos de Claude Code, agy, Codex, Ollama
     └─────────────────────────────────────────────────────────────────────────┘
              │
     estado en disco: %LOCALAPPDATA%\orq\  (paths.py; nada dentro del repositorio del proyecto)
```

Dos formas de abrir la misma sesión, que comparten todo lo de `core/`:

- `orq` (o `orq --maestro claude:opus@high`): la interfaz de terminal, `tui/app.py`.
- `orq rc`: sin terminal, para el teléfono, `rc/session.py`. `orq rc` sin proyecto abre la sesión «Inicio»,
  desde la que el teléfono abre los demás (`rc/projects.py`).

## Python: `src/orq/`

### Entrada y configuración

| Archivo | Qué hace |
|---|---|
| `cli.py` | El comando `orq` entero: `ticket new/show/integrate/note/requeue/cancel/approve`, `decision`, `lock`, `worktree`, `memory`, `doctor`, `rc` (pair, app, revoke…), `say`, `conversations`. Cada subcomando es una función `_cmd_*` o una rama de `main()`. |
| `config.py` | El perfil del proyecto (`Profile`): `[limits]`, `[gates.*]`, `[integrate]`, `[roles.*]`, `author_rules`, `author_allowed_tools`, `[maestro]`. Se lee de `orq.toml` en el proyecto o de `%LOCALAPPDATA%\orq\projects\<nombre>.toml`. `MaestroSpec.parse("claude:opus@high")`. |
| `paths.py` | Dónde guarda orq sus cosas: `data_dir()`, `state_dir(root)` (= `state/<carpeta>-<hash>`), `registry_dir()`. |

### `core/`: el motor

**El centro**

| Archivo | Qué hace |
|---|---|
| `hub.py` | Todo lo que un proceso sabe de un proyecto: perfil, buzón, flota, decisiones, cuotas, conversaciones, permisos. `emit(ev)` reparte cada evento a los suscriptores (TUI, puente del teléfono, registros). |
| `events.py` | La única forma de evento (`Ev`: kind, summary, data, agent_id, parent) y sus tipos: `text_delta`, `text`, `tool_start`, `tool_end`, `result`, `user`, `status`, `exit`… |
| `models.py` | Los registros duraderos: `Ticket` (estado, autor, revisores, rondas, veredictos, `runs`, `history`, `merge_requested`, `merge_steps`), `Decision`, `AgentReq`, la máquina de estados (`TRANSITIONS`) y `STATE_LABEL`. |
| `mailbox.py` | Tickets y decisiones como JSON en disco, escritos de forma atómica. `transition()` hace cumplir las transiciones. |
| `scheduler.py` | Recorre la cola cada segundo (`tick`): toma cerrojos, lanza `_guard → run_ticket`. Ahí viven los flujos de cada tipo de ticket (`_implement`, `_research`, `_review_only`, `_asset`), las compuertas (`_gates`, `_run_gate`), las rondas de revisión y los escalados. `waiting[id]` dice por qué espera un ticket (un cerrojo). |
| `fleet.py` | Qué hace cada agente ahora, deducido de los eventos: estado, actividad, coste, tokens, contexto. |
| `runner.py` | Un agente en marcha: el proceso, el parser del adaptador, los límites (tiempo, presupuesto) y el resultado. `busy` dice si hay un turno en curso: un `result` cierra todos los mensajes enviados, porque Claude Code junta en un turno los que llegan mientras trabaja. |

**El Maestro**

| Archivo | Qué hace |
|---|---|
| `maestro.py` | La conversación larga con el modelo elegido: turnos, cambio de modelo o de CLI (cada CLI es un «tramo» de la misma conversación), compactar, avisos internos (`_aside`). |
| `conversations.py` | Las conversaciones en disco (`conversations/C-NNN.json` + `.jsonl`): qué se dijo y quién llevó cada tramo. |
| `memory.py` | La memoria del proyecto (`MEMORIA.md` del estado o `memory_file` del perfil) que el Maestro lee antes de su primera respuesta. |
| `slash.py` | `/plan` y `/goal` para el Maestro. |
| `maestro_permits.py` | El Maestro contesta los permisos de los agentes cuando el perfil lo deja (`[maestro] answer_permissions`). |

**Agentes, encargos y revisión**

| Archivo | Qué hace |
|---|---|
| `context.py` | El encargo (*brief*) de cada agente: `author_brief`, `review_brief`, las reglas del autor. Lo que no está ahí, el agente no lo sabe. |
| `kit.py` | Lo que el proyecto ya usa para sus agentes (roles de `.claude/agents`, skills, MCP, hooks) y cómo se le da a cada motor. |
| `review.py` | La revisión cruzada: regla de independencia (otro laboratorio), forma del veredicto (`VERDICT_SCHEMA`, hallazgos con gravedad y cita) y comprobación de las citas. |
| `deliveries.py` | Lo que un ticket entrega a la persona: informes, veredictos y adjuntos (capturas, GIF, tablas). |
| `labs.py` | De qué laboratorio es un modelo (letra y color, iguales en la TUI y la app). |
| `catalog.py` | Qué modelos puede usar cada CLI, descubiertos en tiempo de ejecución cuando se puede. |
| `evaluacion.py` | `orq ranking`: cómo les fue a cada modelo y esfuerzo, por un método determinista y versionado (hechos, métricas, tabla). El método, en `docs/evaluacion-modelos.md`. |
| `exploracion.py` | Exploración determinista (método v3): al crear un ticket, decide por hash si lo hace el escalón más barato siguiente; el rescate lo devuelve a lo pedido si sale mal (lo llaman `cli.py` y `Scheduler._move`). También elige el revisor sombra (`decide_shadow`), que corre en `Scheduler._start_shadow` junto al real. |
| `examenes.py` | Exámenes sembrados para revisores: un fallo conocido en un commit real (`refs/orq/examenes/E-NNN`), su ficha en el estado de orq, el reparto como auditoría ciega y la nota (`orq examen`). |

**Integrar, ramas y cerrojos**

| Archivo | Qué hace |
|---|---|
| `integrate.py` | Integrar un ticket aprobado: `request()` lo marca (`merge_requested`); `integrate()` lo fusiona en un solo commit en una carpeta aparte, pasa `[integrate] gates`, avanza la rama con *fast-forward* y ejecuta los pasos de cierre (`after`), el agente de cierre, la limpieza y el push. `Steps` guarda cada paso en `ticket.merge_steps` (la app lo enseña en vivo). |
| `worktrees.py` | Preparar y quitar las carpetas de trabajo de cada ticket (`state/worktrees/T-NNN`). |
| `gitops.py` | Las pocas órdenes de git que usa orq, siempre con rutas absolutas y sin shell. |
| `locks.py` | Cerrojos con nombre compartidos por todas las sesiones y personas (`unity`, `main`, `adb`…), en `%LOCALAPPDATA%\orq\locks.json`. |
| `lock.py` | Una sola interfaz de orq por proyecto (`orq.lock`). |
| `write_guard.py` | Hook PreToolUse que no deja a un autor escribir fuera de su carpeta (Claude Code y agy). |

**Permisos, cuota y avisos**

| Archivo | Qué hace |
|---|---|
| `permissions.py` | Los permisos que piden los agentes mientras trabajan: reglas («Permitir siempre» en `permisos.json`), la pregunta a la persona como decisión y la espera (`WAIT_S`). |
| `agy_hook.py` | Lo mismo para agy, a través de su hook PreToolUse. |
| `caller.py` | Quién ejecuta una orden `orq`: la persona, el Maestro o un agente. Así no se deja a un agente aprobar ni integrar. |
| `autopilot.py` | Piloto automático: los agentes deciden solos lo rutinario. |
| `quota.py` | Ventanas de uso de cada cuenta y si conviene lanzar más trabajo. |
| `resume.py` | Lo que se paró por cuota sigue solo cuando la ventana se reinicia. |
| `usage.py` | `usage.sqlite`: coste de cada ejecución, por rol y por etapa. |
| `notices.py` | El texto de cada aviso del teléfono, escrito para una persona que está en otra parte. |
| `notify.py` | Avisar a la persona en el escritorio. |
| `historial.py` | `orq doctor --historial`: dónde se frenó a los agentes y dónde se perdió trabajo, a partir de los registros. |

**Recursos de juego**: `comfy.py` (ComfyUI como motor local), `gpu.py` (quién usa la tarjeta gráfica) y `assets/` (`comfy_job.py`, `blender_glb.py`: generar y convertir recursos).

### `adapters/`: una CLI por archivo

Todos cumplen `base.py`: construyen la línea de órdenes y normalizan su salida a `Ev`.

- `claude.py`: Claude Code, con `--output-format stream-json` en las dos direcciones.
- `agy.py`: Antigravity (Gemini).
- `codex.py`: `codex exec`.
- `ollama.py`: modelos locales a través de Claude Code.
- `process.py`: procesos hijos que se portan bien en Windows (árbol de procesos y señales).

Para añadir un laboratorio nuevo se escribe un adaptador aquí y se añade a `get_adapter()` en `adapters/__init__.py`.

### `tui/`: la interfaz de terminal (Textual)

- `app.py`: la aplicación (flota, tickets, actividad, Maestro).
- `schema.py`: la vista de esquema.
- `screens.py`: los diálogos.
- `render.py`: todo el texto que se pinta.
- `brand.py`: la estrella de Nova IA.

### `rc/`: la sesión vista desde el teléfono

| Archivo | Qué hace |
|---|---|
| `session.py` | `orq rc`: la sesión sin terminal. Es su bucle (`run`, un tic por segundo), cablea el Maestro, el planificador y el puente. |
| `bridge.py` | Traduce la sesión para el teléfono y cumple sus órdenes. `snapshot()` / `tick()` mandan el estado cada 2 s (solo las partes que cambiaron) y los eventos agrupados cada 100 ms, y solo mientras algún teléfono mira (`watchers`). `ticket_summary`, `ticket_full` y `merge_view` dan la forma de un ticket; `review_rounds` da cada revisión por rondas (criterios, hallazgos y lo no comprobado), leída del JSON que deja el planificador junto a cada informe (`deliveries/T-NNN-<rol>-rN.json`). `event_view` / `slim` recortan textos largos; lo que se dice (`user`, `text`, `result`) va entero hasta 60 000 caracteres. Las órdenes son los métodos `_op_*`. |
| `link.py` | El cable hacia el relé, solo con la biblioteca estándar. Incluye `put_app` (publicar el APK). |
| `seal.py` | El cifrado de extremo a extremo con la clave de la casa. |
| `devices.py` | Qué teléfonos pueden dar órdenes y cómo se comprueba cada orden firmada. |
| `projects.py` | Los proyectos que el teléfono puede abrir. |
| `wake.py` | Encender el ordenador desde el teléfono (Wake-on-LAN). |
| `qr.py` | El QR del emparejamiento en la terminal. |

## El relé: `relay/src/` (TypeScript con Bun, sin dependencias)

Lleva mensajes que no puede leer y guarda el último *snapshot* cifrado de cada sesión.

| Archivo | Qué hace |
|---|---|
| `server.ts` | El proceso. |
| `http.ts` | Todas las rutas. |
| `core.ts` | Sesiones, quién mira cada una (`watchers`, se avisa al ordenador con `{"t":"watchers"}`), reparto de órdenes y de `snapshot`. |
| `store.ts` | SQLite. |
| `door.ts` | La puerta con huella. |
| `push.ts` | Web Push. |
| `files.ts` | Las entregas. |
| `apk.ts` | Sirve la app. |
| `limits.ts` | Límites de abuso. |
| `wake.ts` | Wake-on-LAN. |
| `home.ts`, `ip.ts` | De dónde viene una petición. |

Pruebas en `relay/test/` (`bun test`). Se despliega con `relay/Dockerfile` y `docker-compose.yml`.

## El cliente del teléfono: `relay/web/` (JavaScript sin compilar)

El mismo cliente sirve en el navegador y, empaquetado, dentro de la app Android.

**Infraestructura**

| Archivo | Qué hace |
|---|---|
| `app.js` | Entrada, rutas (`#view=…`), barra y avisos. |
| `state.js` | El almacén único. Selectores: `waitingBySection`, `integrating`, `mergeNow`, `permissionTickets`… |
| `net.js` | WebSocket, órdenes firmadas, sobres cifrados. Cierra el socket tras 30 s en segundo plano (`REST_MS`, para ahorrar batería) y reconecta al volver. |
| `seal.js`, `keys.js`, `door.js` | Cifrado, claves del dispositivo y puerta. |
| `native.js` | El puente con la app Android. |
| `push.js`, `sw.js` | Avisos y *service worker*: solo en el navegador; la app tiene su propio servicio. |
| `voice.js` | Dictado: en la app usa `Dictation.java`; en el navegador, el micrófono más el Whisper del relé. |
| `nova.js` | El halo vivo de la nova. |
| `dom.js`, `ui.js`, `md.js`, `labs.js`, `prefs.js` | Utilidades, piezas compartidas, Markdown seguro, laboratorios y preferencias. `prefs.read` es el tamaño del texto de lectura (variable CSS `--read`), que se elige en Sesiones. |
| `demo.js` | `?demo`: una sesión simulada para ver cada pantalla sin relé. Sirve `relay/web` con `python -m http.server` y abre `/?demo`. |
| `guia.js` | La guía. |
| `selftest.js` | Pruebas de cifrado. |

**Pantallas (`views/`)**

| Archivo | Qué muestra |
|---|---|
| `inicio.js` | Elige entre esquema y espacio. |
| `esquema.js` | Las tarjetas colgando de un riel. Un ticket que se integra enseña sus pasos (`mergeSteps`). |
| `espacio.js` | El sistema planetario en canvas 2D. El ritmo de dibujo depende de lo que se mueve (`pace()`: 10, 20 o 30 fps, todos solo con el dedo encima). Un ticket que se integra cae en espiral a la nova (`body.falling`, `drawStream`, `drawAccretion`). |
| `esperan.js` | Te esperan: permisos, preguntas, listos, fallos, y aparte «Integrándose». |
| `ticket.js` | La ficha del ticket, con `standing()` (el estado en una frase) y `mergeSteps()` (la integración paso a paso). |
| `revision.js` | La pestaña Revisión: una ficha por ronda (criterios, hallazgos por gravedad que se despliegan, lo no comprobado, informes del revisor y del autor) y «Comparar» (evolución, hallazgos resueltos, que siguen y nuevos, y criterios que cambiaron). |
| `conversacion.js` | La conversación con el Maestro. La cabecera es una sola línea (modelo, contexto usado y conversación). Mientras el Maestro trabaja, una línea fina dice qué hace y la flecha de enviar pasa a ser «Detener». En el teléfono, la tecla Enter hace un salto de línea. |
| `agente.js` | El detalle de un agente. |
| `entregas.js` | Las entregas. Un informe Markdown se ve sin cajas y a todo el ancho (`reportView`): el título con el color del veredicto, sus datos como ficha, cada sección `##` con un título que pliega, criterios y hallazgos con etiquetas, y una franja que salta entre secciones y marca la actual (en pantalla ancha, un índice a la izquierda). |
| `cuotas.js` | Las cuotas. |
| `sesiones.js`, `proyectos.js`, `maestro.js`, `estado.js` | Sesiones, proyectos, el Maestro y las pantallas de estado. |

## La app Android: `android/` (Java contra el framework, sin Gradle)

`android/README.md` explica la clave de firma, la construcción y la publicación.

| Archivo | Qué hace |
|---|---|
| `MainActivity.java` | La WebView con el cliente de `assets/web/`, los bordes y el ciclo de vida. |
| `Bridge.java` | Lo que el JavaScript puede pedir a la app. |
| `Dictation.java` | Dictado con el reconocimiento del teléfono. En Android 13 o superior pregunta qué idiomas tiene instalados el modelo del teléfono y usa cualquier español; si el modelo del teléfono falla, recurre al reconocimiento normal. |
| `NoticeService.java` | Los avisos en segundo plano: una petición larga `GET /notices`, sin servicios de terceros. |
| `Notify.java`, `AnswerReceiver.java` | Los avisos con botones de respuesta. |
| `Door.java` | La huella y la llave en el hardware. |
| `Store.java` | El almacenamiento cifrado. |
| `Saver.java`, `FilesProvider.java` | Guardar entregas. |
| `BootReceiver.java` | Arranque al encender el teléfono. |

`api-guarded.txt` contiene las API posteriores a Android 9 que alguien revisó; `tools/ApiCheck.java` hace fallar la construcción si aparece una sin revisar.

- **Construir:** `.\android\build.ps1` (incluye las pruebas).
- **Versión:** subir `code` y `name` en `version.properties`.
- **Publicar en el relé:** `orq rc app android\build\orq.apk`.

## El estado en disco

`%LOCALAPPDATA%\orq\` (o `ORQ_HOME`):

```
config.toml                 configuración global
projects/<nombre>.toml      perfiles de proyectos sin orq.toml propio
locks.json                  cerrojos con nombre (core/locks.py)
quota.json, usage.sqlite    cuotas y coste de cada ejecución
android/                    clave de firma de la app (¡copia de seguridad!)
rc/                         emparejamiento, dispositivos, claves de la casa
logs/                       registros de orq rc por proyecto
state/<proyecto>-<hash>/    todo lo de un proyecto:
  mailbox/T-NNN.json          los tickets
  decisions/D-NNN.json        decisiones y permisos pedidos
  conversations/C-NNN.*       conversaciones con el Maestro (+ «actual»)
  deliveries/                 informes, veredictos y adjuntos
  notes/                      notas para los autores (entregadas o no)
  worktrees/T-NNN[-integra]   carpetas de trabajo (y de integración)
  logs/runs, logs/gates       salida de cada ejecución y de cada compuerta
  logs/events.jsonl           todos los eventos
  permisos.json               reglas «Permitir siempre»
  MEMORIA.md                  memoria del proyecto para el Maestro
  session.json                Maestro, conversación abierta, piloto automático
  fleet.json, orq.lock        la flota para otras sesiones, y quién tiene la interfaz
```

## Recorrido de un ticket

1. **Creación:** el Maestro o la persona crea el ticket con `orq ticket new` (`cli.py`). Queda en `QUEUED`.
2. **Preparación:** `Scheduler.tick` → `_guard`, que toma sus cerrojos → `run_ticket` → `_implement`: prepara la carpeta (`worktrees.py`).
3. **Autor:** el autor trabaja con su encargo (`context.author_brief`), lanzado por `runner.py` con su adaptador. Estado `AUTHORING`.
4. **Compuertas:** `_gates` ejecuta las del perfil y las del ticket. Estado `GATE`.
5. **Revisión:** revisa otro laboratorio (`review.py`). Estado `REVIEW`. Si pide cambios, `REWORK` y otra ronda, hasta `max_rounds`; después, `ESCALATED`.
6. **Decisión:** el ticket llega a `AWAITING_HUMAN` («te espera»). El teléfono lo enseña en Te esperan › Listos.
7. **Integración:** la persona pulsa «Integrar» (o el Maestro, si `[integrate] by = "maestro"`). El ticket pasa a «POR INTEGRAR» (`merge_requested`) y espera los cerrojos de `[integrate] locks`; luego va a `MERGING` (`integrate.py`) y termina en `DONE`. Si algo falla, vuelve a `AWAITING_HUMAN` con el motivo y el paso que falló marcado en `merge_steps`.

## Al cambiar algo, recuerda

- **El cliente web viaja dentro del APK.** Un cambio en `relay/web/` exige subir `version.properties`, construir y publicar con `orq rc app`. El navegador lo recibe del relé al desplegarlo.
- **Pruebas:**
  - Python: `uv run pytest -q` (las de integración están en `tests/test_integrate.py` y las del teléfono en `tests/test_rc.py`).
  - Relé: `bun test` en `relay/`.
  - App: `android\test.ps1`.
- **Comprobación rápida del cliente:** `node --check relay/web/<archivo>.js`.
- **Avisos de batería del cliente:**
  - No añadas bucles `requestAnimationFrame` sin ritmo; usa `pace()` en `espacio.js` o pausa con `document.hidden`.
  - No añadas *intervals* que sigan vivos en segundo plano.
  - El socket se cierra solo en segundo plano: lo que el teléfono deba saber entonces va por avisos (`notices.py` y `bridge._tell`).
