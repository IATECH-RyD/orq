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
| `cli.py` | El comando `orq` entero: `ticket new/show/integrate/note/requeue/cancel/approve`, `decision`, `artefacto`, `lock`, `worktree`, `memory`, `doctor`, `rc` (pair, app, revoke…), `say`, `conversations`. Cada subcomando es una función `_cmd_*` o una rama de `main()`. |
| `config.py` | El perfil del proyecto (`Profile`): `[limits]`, `[gates.*]`, `[integrate]`, `[roles.*]`, `author_rules`, `author_allowed_tools`, `[maestro]`, `[pleno]` (`PlenoSpec.phone_on`: si el teléfono puede encender el poder pleno; su valor por defecto, apagado, vive solo ahí). Se lee de `orq.toml` en el proyecto o de `%LOCALAPPDATA%\orq\projects\<nombre>.toml`. `MaestroSpec.parse("claude:opus@high")`. |
| `paths.py` | Dónde guarda orq sus cosas: `data_dir()`, `state_dir(root)` (= `state/<carpeta>-<hash>`), `registry_dir()`. |

### `core/`: el motor

**El centro**

| Archivo | Qué hace |
|---|---|
| `hub.py` | Todo lo que un proceso sabe de un proyecto: perfil, buzón, flota, decisiones, cuotas, conversaciones, permisos. `emit(ev)` reparte cada evento a los suscriptores (TUI, puente del teléfono, registros). |
| `events.py` | La única forma de evento (`Ev`: kind, summary, data, agent_id, parent) y sus tipos: `text_delta`, `text`, `tool_start`, `tool_end`, `result`, `user`, `status`, `exit`… |
| `models.py` | Los registros duraderos: `Ticket` (estado, autor, revisores, rondas, veredictos, `runs`, `history`, `merge_requested`, `merge_steps`), `Decision`, `AgentReq`, la máquina de estados (`TRANSITIONS`) y `STATE_LABEL`. |
| `mailbox.py` | Tickets y decisiones como JSON en disco, escritos de forma atómica. `transition()` hace cumplir las transiciones. |
| `scheduler.py` | Recorre la cola cada segundo (`tick`): toma cerrojos, lanza `_guard → run_ticket`. Ahí viven los flujos de cada tipo de ticket (`_implement`, `_research`, `_review_only`, `_asset`), las compuertas (`_gates`, `_run_gate`), las rondas de revisión y los escalados. `waiting[id]` dice por qué espera un ticket (un cerrojo). Antes de cada compuerta, `_reusable` mira si ya pasó sobre el mismo árbol (`reuso.py`) y `_said_reused` lo deja en el historial. |
| `reuso.py` | No repetir una compuerta sobre el mismo contenido (`[integrate] reuse_gates`). `fingerprint` (la orden tal como corre, con `{base}` puesto, y `ok_exit`), `clean_tree` (`HEAD^{tree}` solo si `status --porcelain -uno` está vacío), `find` y `remember`: un archivo JSON por (compuerta, huella, árbol) en `compuertas-pasadas/`, escrito de forma atómica; lo ilegible, de otra versión (`v`), con `at` no finito o con evidencia de otra forma, ajeno, viejo o del futuro no cuenta y la compuerta corre; un registro sin evidencia no sustituye a uno con ella; `_prune` borra los registros viejos y los `.tmp` de más de una hora. `Scheduler._remember_pass` vuelve a mirar el árbol y la limpieza al acabar y solo anota si coinciden. `GateSpec.may_reuse`: sí salvo que declare `locks` o `needs`, o lo que diga `reusable`. La huella no incluye entorno, archivos ignorados ni versiones de herramientas, y reutilizar al integrar quita la pasada en carpeta limpia. Lo usan `Scheduler._gates` y `integrate._run_gates` (no los pasos `after`). |
| `fleet.py` | Qué hace cada agente ahora, deducido de los eventos: estado, actividad, coste, tokens, contexto. |
| `runner.py` | Un agente en marcha: el proceso, el parser del adaptador, los límites (tiempo, presupuesto) y el resultado. `busy` dice si hay un turno en curso: un `result` cierra todos los mensajes enviados, porque Claude Code junta en un turno los que llegan mientras trabaja. La excepción es un `result` cuyo origen es el aviso de una tarea en segundo plano (`origin.kind` = `task-notification`): al reanudar con `--resume` una sesión que dejó una orden sin terminar, Claude Code lo emite vacío antes de leer el mensaje de orq. Solo ese resultado vacío (0 turnos, sin texto), con un mensaje pendiente, deja de ser su respuesta: no toca la entrega ni el coste, no cierra el turno y se emite como `status`. Un resultado de aviso con turnos o texto es un turno real (el modelo atendió una tarea que terminó) y cierra como cualquiera; sin mensaje pendiente, también el vacío. |

**El Maestro**

| Archivo | Qué hace |
|---|---|
| `maestro.py` | La conversación larga con el modelo elegido: turnos, cambio de modelo o de CLI (cada CLI es un «tramo» de la misma conversación), compactar, avisos internos (`_aside`). |
| `conversations.py` | Las conversaciones en disco (`conversations/C-NNN.json` + `.jsonl`): qué se dijo y quién llevó cada tramo. |
| `memory.py` | La memoria del proyecto (`MEMORIA.md` del estado o `memory_file` del perfil) que el Maestro lee antes de su primera respuesta. |
| `slash.py` | `/plan` y `/goal` para el Maestro. |
| `pendientes.py` | «Te toca»: la lista de lo que la persona tiene que hacer, en `pendientes.json` del estado (JSON atómico, como el buzón). `put()` reemplaza la lista entera (12 pasos de 300 caracteres como mucho; el texto es plano: los saltos de línea y los caracteres de control quedan en espacios y nada se interpreta), `mark()` marca o desmarca (comprueba todos los números antes de tocar nada, y con `rev` no marca en una lista que el Maestro reemplazó mientras la persona miraba la vieja). `load()` nunca falla: un archivo ilegible, a medias o con forma ajena es una lista vacía con `note`, y leer no reescribe. `lines()` es lo que `orq status` pone arriba del todo (solo con pasos sin hacer, con su número de la lista); `stamp()` es lo que la TUI mira cada segundo para releer solo si cambió; `named_in()` saca los `T-NNN`/`D-NNN` que un paso nombra. Quién puede qué, en `caller.pendientes_refusal`. |
| `maestro_permits.py` | El Maestro contesta los permisos de los agentes cuando el perfil lo deja (`[maestro] answer_permissions`) o con el poder pleno (entonces también lo que `refusal` rechaza, con motivo, y «Permitir siempre»). |

**Agentes, encargos y revisión**

| Archivo | Qué hace |
|---|---|
| `context.py` | El encargo (*brief*) de cada agente: `author_brief`, `review_brief`, las reglas del autor (unas fijas que orq arma para todo proyecto, y después las `author_rules` del perfil). Lo que no está ahí, el agente no lo sabe. |
| `kit.py` | Lo que el proyecto ya usa para sus agentes (roles de `.claude/agents`, skills, MCP, hooks) y cómo se le da a cada motor. |
| `review.py` | La revisión cruzada: regla de independencia (otro laboratorio), forma del veredicto (`VERDICT_SCHEMA`, hallazgos con gravedad y cita) y comprobación de las citas. La única excepción a la regla es la auditoría del mismo laboratorio (`audit_only` o `spec_review` con `--mismo-laboratorio`, campo `Ticket.same_lab_audit`): `audit_independence` no la rechaza al crearla (`cli.py`), al ejecutarla (`Scheduler._review_only`) ni al reasignarla (`reassign.py`), y su línea de independencia dice siempre que NO es independiente (`same_lab_independence`; «del mismo laboratorio» solo cuando orq lo sabe); la piden solo la persona o el Maestro, sin `--fixes`, y la marca solo vale en esos dos tipos (`Ticket._same_lab_only_on_audits` la quita al leer cualquier otro); nunca cuenta como aprobación (integrar solo lee los veredictos del propio `implement` o `spike`) y `evaluacion.py` la cuenta aparte, sin puntuar a nadie. |
| `deliveries.py` | Lo que un ticket entrega a la persona: informes, veredictos y adjuntos (capturas, GIF, tablas). |
| `artefactos.py` | Lo que el Maestro (o la persona) deja a la persona para leer: `orq artefacto add` copia los archivos a `deliveries/maestro/A-NNN/` con su registro `A-NNN.json` (título, nota, quién, cuándo, conversación, versión), escrito al final. El mismo título otra vez es otra versión con su id. Rechaza lo de `never_read`, lo de fuera del proyecto y del estado y lo que pasa de `MAX_BYTES` (100 MB) o `MAX_FILES` (200). `index()` es la lista única de todo lo entregado (tickets y Maestro, un archivo por fila, lo más reciente primero) que usan `orq artefacto lista` y el teléfono; `fold`/`matches` buscan sin acentos ni mayúsculas. |
| `labs.py` | De qué laboratorio es un modelo (letra y color, iguales en la TUI y la app). |
| `catalog.py` | Qué modelos puede usar cada CLI, descubiertos en tiempo de ejecución cuando se puede, y qué motores no tienen sesión (`signed_out`, para `orq models`, `orq ticket new` y `orq ticket reasignar`; agy no lo sabe decir sin ir a la red). |
| `evaluacion.py` | `orq ranking`: cómo les fue a cada modelo y esfuerzo, por un método determinista y versionado (hechos, métricas, tabla). El método, en `docs/evaluacion-modelos.md`. |
| `exploracion.py` | Exploración determinista (método v3): al crear un ticket, decide por hash si lo hace el escalón más barato siguiente; el rescate lo devuelve a lo pedido si sale mal (lo llaman `cli.py` y `Scheduler._move`). También elige el revisor sombra (`decide_shadow`), que corre en `Scheduler._start_shadow` junto al real. |
| `examenes.py` | Exámenes sembrados para revisores: un fallo conocido en un commit real (`refs/orq/examenes/E-NNN`), su ficha en el estado de orq, el reparto como auditoría ciega y la nota (`orq examen`). |

**Integrar, ramas y cerrojos**

| Archivo | Qué hace |
|---|---|
| `integrate.py` | Integrar un ticket aprobado: `request()` lo marca (`merge_requested`); `integrate()` lo fusiona en un solo commit en una carpeta aparte, pasa `[integrate] gates`, avanza la rama con *fast-forward* y ejecuta los pasos de cierre (`after`), el agente de cierre, la limpieza y el push. `Steps` guarda cada paso en `ticket.merge_steps` (la app lo enseña en vivo). |
| `lote.py` | «Integrar todos» (`orq ticket integrate --todos [--plan]`, la acción de la ficha): `plan()` toma los candidatos (`candidates`, con las mismas negativas que `request()`), los ordena por dependencia de ramas y llegada (`arrange`, pura) y los ensaya con `git merge-tree --write-tree` sobre objetos sueltos (`Rehearsal`), sin tocar carpeta, índice ni referencias. Las dependencias salen de `rev-list <commit> ^<rama>` (un git por ticket; si falla, el plan y la integración se paran y lo dicen) y de `Ticket.base`: una rama va sobre otra si tiene su commit, o si comparten trabajo propio (sin contar el commit entregado de un tercero) y la base de una está en la otra y no al revés; dos hermanas no dependen entre sí y una rama recién empezada sin commits propios no retiene a nadie. Lo ya pedido fuera del plan se ensaya primero, y una rama hecha sobre algo ya pedido queda fuera diciéndolo. `request_all()` los pide con `request(batch=…)`, que anota `merge_batch` y `merge_batch_pos`; `request()` suelto se niega con uno aún pedido en un lote, integrándose o integrado, o con otro de su lote integrándose, y cierra el lote de uno que no se integró solo después de todas sus comprobaciones. `request_all()` deja en `lotes/<lote>.json` quién lo formaba, para echar en falta una ficha borrada; antes del plan, la CLI y la TUI asientan los lotes ya parados (`settle_box`). El planificador y `orq run` integran un lote de uno en uno y en su orden (`turn_wait`: todos los anteriores integrados y ninguna integración en marcha; `batch_integrating` para las sueltas), y en cada pasada `settle()` cierra (`close()`) el lote sin nada integrándose en que uno no terminó integrado: los no empezados dejan de estar pedidos y lo dicen, el rastro del poder pleno anota lo no hecho, y sale un solo aviso con el resumen (evento `awaiting`; la marca `lotes/<lote>.avisado`, creada en exclusiva, evita el segundo aunque haya dos `orq` o un guardado falle). `stacked_loss()`/`stacked_losses()` detectan la pérdida de las ramas apiladas, en el plan y en `integrate()` (no con una rama que ya contiene el commit en que entró la otra); el remedio es `orq ticket requeue`, y `Scheduler._catch_up` pone encima de la rama del proyecto solo los commits propios de una rama hecha sobre el commit entregado (o uno anterior) de un ticket ya integrado (`rebase --onto <punta> <base>`), y en ningún otro caso de base ajena. `warnings_for()` es el aviso al integrar uno suelto. Todo git del plan corre con límite de tiempo y, en la TUI, fuera de su hilo. `close()` deja además cómo acabó el lote en `lotes/<id>.fin.json` (`last_end()` lo lee), para que el teléfono lo vea aunque lo cerrara otro `orq`. |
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
| `compuertas.py` | `orq ticket compuertas <id>`: repetir solo las compuertas de un `implement` o `spike` (te espera, escalado, o en corrección por una compuerta fallida sin nadie trabajándolo; `REWORK`, o `INTERRUPTED` desde ahí). `refusal()` dice por qué no (otro tipo, escalado por otra cosa que una compuerta, un `orq` lo trabaja según `claims/`, integrándose, pedido para integrar suelto o en un lote, carpeta sucia o desaparecida; acepta un `INTERRUPTED` a mitad de una de estas pasadas); `request()`, con el cerrojo del ticket de `reassign._ticket_lock`, lo pasa a `QUEUED` con `Mailbox.transition(..., gates_again=True)`, avisando si la rama cambió desde `delivered_commit`. Cualquier otra vuelta a `QUEUED` borra la bandera (salvo desde `PAUSED_QUOTA` o `WAITING_LOCK`), y `reassign` también; `_implement` la conserva hasta que acaba la pasada (`_end_gates_again`), y la borra antes de un turno del autor si el revisor pidió cambios. Las notas de su historial empiezan por `models.GATES_AGAIN_NOTE`, que `evaluacion.rework_count`, `escalation_causes` y `exploracion.rescue_cause` no cuentan; la de fallo no lleva salida, solo el registro de la compuerta que falló (`_gate_failed`, `_gate_logs`). `Scheduler._tick` lo lanza sin mirar la cuota del autor y `_implement` empieza en `GATE` (`QUEUED → GATE`), sin autor, sin `_bring_validators` ni `_catch_up` (`_gates(catch_up=False)`); si fallan, `ESCALATED` con el registro (`_gates_again_failed`), sin ronda; si pasan, sigue el flujo normal, saltando al revisor que ya aprobó ese mismo commit (`_approved_on`). |
| `caller.py` | Quién ejecuta una orden `orq`: la persona, el Maestro o un agente. Así no se deja a un agente aprobar ni integrar, ni publicar un artefacto (`artefacto add` está en `MAESTRO_ONLY`); quitar uno (`artefacto quitar`) queda de la persona también con el poder pleno (`PLENO_KEPT`). `refusal(..., pleno=True)` abre al Maestro lo de la persona salvo `kept_by_person`. `orq pendientes` no está en `PERSON_ONLY` porque el Maestro ejecuta parte (`pendientes_refusal`: poner, limpiar y ver son de la persona y del Maestro; hecho y deshacer, solo de la persona, también con el poder pleno; un agente de un ticket, ninguno), y `adapters/base.py` `AGENT_NEVER` lo cierra además a los agentes en las reglas de cada motor. La sesión de `orq remote` lleva `ORQ_MODE=maestro` (su relé, `relay`) y las compuertas que lanza un proceso con identidad, `ORQ_MODE=gate` (`scheduler.gate_environment`): ninguna de las dos cuenta como la persona ni hereda la del Maestro. Al revés, `selfupdate.reopen` reabre las sesiones sin identidad (reabrir lo que estaba abierto no es una decisión nueva), y si la actualización la pidió el Maestro deja la app sin publicar. |
| `autopilot.py` | Piloto automático: los agentes deciden solos lo rutinario. Cuenta como encendido mientras dure el poder pleno. |
| `pleno.py` | Poder pleno: durante como mucho 24 horas (`MAX_HOURS`) el Maestro puede lo que la persona, menos encenderlo, alargarlo o cambiar su objetivo. Desde el teléfono, `set_pleno(..., device=…, goal_required=True, no_shorter=True)` anota el teléfono, exige objetivo al encender y no deja acortar. Estado en `session.json`, rastro en `pleno.jsonl`. `active_in`/`active_of` lo comprueban en cada uso; `view` y `set_pleno` son para el teléfono y la TUI. |
| `quota.py` | Ventanas de uso de cada cuenta y si conviene lanzar más trabajo. |
| `resume.py` | Lo que se paró por cuota sigue solo cuando la ventana se reinicia. |
| `usage.py` | `usage.sqlite`: coste de cada ejecución, por rol y por etapa. |
| `notices.py` | El texto de cada aviso del teléfono, escrito para una persona que está en otra parte. |
| `notify.py` | Avisar a la persona en el escritorio. |
| `historial.py` | `orq doctor --historial`: dónde se frenó a los agentes y dónde se perdió trabajo, a partir de los registros. |

**Recursos de juego**: `comfy.py` (ComfyUI como motor local), `gpu.py` (quién usa la tarjeta gráfica) y `assets/` (`comfy_job.py`, `blender_glb.py`: generar y convertir recursos).

### `adapters/`: una CLI por archivo

Todos cumplen `base.py`: construyen la línea de órdenes y normalizan su salida a `Ev`.

- `claude.py`: Claude Code, con `--output-format stream-json` en las dos direcciones. El `result` lleva su `origin`; si el de un aviso de tarea vacío (0 turnos, sin texto) trae un total por debajo de lo que la sesión llevaba, ese total pasa a ser el punto de partida del coste de la ejecución (`run_cost`).
- `agy.py`: Antigravity (Gemini).
- `codex.py`: `codex exec`.
- `ollama.py`: modelos locales a través de Claude Code.
- `process.py`: procesos hijos que se portan bien en Windows (árbol de procesos y señales).

Para añadir un laboratorio nuevo se escribe un adaptador aquí y se añade a `get_adapter()` en `adapters/__init__.py`.

### `tui/`: la interfaz de terminal (Textual)

- `app.py`: la aplicación (flota, tickets, actividad, Maestro). El panel «Te toca» (`#pendientes`) es un `Static` fijo entre la cabecera y las dos vistas: fuera del registro de la conversación y de las dos vistas, ningún aviso ni mensaje lo tapa ni lo mueve, y no quita sitio a lo que hay salvo mientras haya pasos por hacer (hasta 10 líneas). `_refresh_pendientes` es un temporizador `@drawing` de un segundo que relee el archivo solo si cambió (`pendientes.stamp`); F7 abre `PendientesScreen`.
- `schema.py`: la vista de esquema.
- `screens.py`: los diálogos (`PendientesScreen`: marcar pasos y abrir el ticket o la decisión que nombran).
- `render.py`: todo el texto que se pinta.
- `brand.py`: la estrella de Nova IA.

### `rc/`: la sesión vista desde el teléfono

| Archivo | Qué hace |
|---|---|
| `session.py` | `orq rc`: la sesión sin terminal. Es su bucle (`run`, un tic por segundo), cablea el Maestro, el planificador y el puente. |
| `bridge.py` | Traduce la sesión para el teléfono y cumple sus órdenes. `snapshot()` / `tick()` mandan el estado cada 2 s (solo las partes que cambiaron) y los eventos agrupados cada 100 ms, y solo mientras algún teléfono mira (`watchers`). `ticket_summary`, `ticket_full` y `merge_view` dan la forma de un ticket; `review_rounds` da cada revisión por rondas (criterios, hallazgos y lo no comprobado), leída del JSON que deja el planificador junto a cada informe (`deliveries/T-NNN-<rol>-rN.json`). `event_view` / `slim` recortan textos largos; lo que se dice (`user`, `text`, `result`) va entero hasta 60 000 caracteres. Las órdenes son los métodos `_op_*`. `artifact.list` da el índice de todo lo entregado (`core/artefactos.index`) por páginas de 500 y `file.get` sirve también los artefactos del Maestro, siempre elegidos de su lista; `_news` avisa de cada artefacto nuevo y lo pone en la conversación. El estado lleva también `pleno` (`pleno_view`), `todo` (`todo_view`) y `batch` (`batch_candidates` y el final del último lote); `pleno.*`, `batch.*` y `todo.mark` los cambian como `humano`; `[pleno] phone_on` del perfil decide si el teléfono puede encender o alargar el poder pleno, y el teléfono que lo hizo queda en el rastro (`device`) y en un aviso. `_pleno` guarda la vista del poder pleno mientras no cambien `session.json` ni `pleno.jsonl` (ni venza el plazo); `fit_summary` recorta el resumen por el medio; `batch.plan` asienta los lotes parados en el hilo del bucle y luego planea fuera de él, y `batch.run` comprueba y pide en un mismo paso. |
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
| `seal.js`, `keys.js`, `door.js` | Cifrado, claves del dispositivo y puerta. `door.presence` pide la huella con la llave de la puerta antes de una orden delicada (encender el poder pleno); la comprueba solo el teléfono. |
| `native.js` | El puente con la app Android. |
| `push.js`, `sw.js` | Avisos y *service worker*: solo en el navegador; la app tiene su propio servicio. |
| `voice.js` | Dictado: en la app usa `Dictation.java`; en el navegador, el micrófono más el Whisper del relé. |
| `nova.js` | El halo vivo de la nova. |
| `audit.js` | Una auditoría del mismo laboratorio (`same_lab_audit`): su `APPROVE` no se enseña como aprobación en ninguna vista (`verdictLabel`, `approvalDoesNotCount`). |
| `dom.js`, `ui.js`, `md.js`, `labs.js`, `prefs.js` | Utilidades, piezas compartidas, Markdown seguro, laboratorios y preferencias. `prefs.read` es el tamaño del texto de lectura (variable CSS `--read`), que se elige en Sesiones. `md.js` nunca interpreta HTML: avisos `> [!NOTE]`, tablas con su propio desplazamiento, listas de tareas, código con `codeBlock` (colores y «Copiar»); una imagen solo se enseña si quien llama la da como archivo del mismo artefacto o ticket (`image`), nunca de la red; `soft` une las líneas partidas de un documento. |
| `code.js` | Colores del código por familias de lenguaje (`highlight`, nodos de texto, nunca HTML) y copiar al portapapeles. Ninguna regla mira sin límite hacia delante (palabras, números y claves de 64 como mucho; tras una clave o selector CSS, 400): tiempo lineal aunque el texto sea hostil. |
| `tabla.js` | Un CSV como tabla, sin DOM: separador, celdas entre comillas y cuánto se dibuja (60 columnas y 20 000 celdas como mucho, y lo dice). Probada en `relay/test/web-auditoria.test.ts`. |
| `artefactos.js` | La lógica de la pestaña Artefactos, sin DOM: buscar sin acentos ni mayúsculas (`fold`, `matches`), filtros, tarjetas (una publicación es una tarjeta), días, versiones, rutas relativas de un documento (`resolveSibling`) y la marca «nuevo». Probada en `relay/test/web-artefactos.test.ts`. |
| `preview.js` | Una página HTML pintada aislada: `iframe sandbox="allow-same-origin"` sin scripts, documento inerte de `DOMParser`, limpieza de etiquetas y direcciones (`clean`: también SMIL, `url()` en atributos SVG salvo `url(#id)`, `name` y las marcas `data-orq-*` del propio pintor), estilos por CSSOM sin `url()` de red ni barras invertidas (`cssValueKept`, en una pasada), CSP propia más estricta (`KEEP_POLICY`: `style-src 'none'`, sin conexiones, marcos, objetos ni formularios). Segunda capa: la página entera lleva `frame-src 'none'` (relay/src/http.ts y la app), así que el marco no navega aunque algo se colara. Si el navegador no lo permite, se enseña el código. |
| `demo.js`, `demo-artefactos.js` | `?demo`: una sesión simulada para ver cada pantalla sin relé (con artefactos de ejemplo: un plan largo, una vista previa HTML, imágenes, CSV, JSON, dos versiones). Sirve `relay/web` con `python -m http.server` y abre `/?demo`. |
| `guia.js` | La guía. |
| `selftest.js` | Pruebas de cifrado. |

**Pantallas (`views/`)**

| Archivo | Qué muestra |
|---|---|
| `inicio.js` | Elige entre esquema y espacio. |
| `esquema.js` | Las tarjetas colgando de un riel. Un ticket que se integra enseña sus pasos (`mergeSteps`). |
| `espacio.js` | El sistema planetario en canvas 2D. El ritmo de dibujo depende de lo que se mueve (`pace()`: 10, 20 o 30 fps, todos solo con el dedo encima). Un ticket que se integra cae en espiral a la nova (`body.falling`, `drawStream`, `drawAccretion`). |
| `esperan.js` | Te esperan: «Te toca» fijada arriba, el piloto y el poder pleno, permisos, preguntas, listos (con «Integrar todos»), fallos, y aparte «Integrándose». |
| `tetoca.js`, `pleno.js`, `lote.js` | Las piezas de Te esperan para `pendientes`, `pleno` y `lote`: la lista con sus casillas (`todo.mark`), la tarjeta del poder pleno con su formulario tras la huella, y el plan de «Integrar todos» antes de confirmar, el turno de cada ticket del lote y cómo acabó. |
| `ticket.js` | La ficha del ticket, con `standing()` (el estado en una frase) y `mergeSteps()` (la integración paso a paso). |
| `revision.js` | La pestaña Revisión: una ficha por ronda (criterios, hallazgos por gravedad que se despliegan, lo no comprobado, informes del revisor y del autor) y «Comparar» (evolución, hallazgos resueltos, que siguen y nuevos, y criterios que cambiaron). |
| `conversacion.js` | La conversación con el Maestro. La cabecera es una sola línea (modelo, contexto usado y conversación). Mientras el Maestro trabaja, una línea fina dice qué hace y la flecha de enviar pasa a ser «Detener». En el teléfono, la tecla Enter hace un salto de línea. |
| `agente.js` | El detalle de un agente. |
| `entregas.js` | Las entregas de un ticket y el visor de cualquier archivo, de ticket (`T-…`) o artefacto (`A-…`). Un informe Markdown se ve sin cajas y a todo el ancho (`reportView`): el título con el color del veredicto, sus datos como ficha, cada sección `##` con un título que pliega, criterios y hallazgos con etiquetas, y una franja que salta entre secciones y marca la actual (en pantalla ancha, un índice a la izquierda). Otro Markdown es un documento (`docView`): ancho de lectura e índice (plegado arriba en el teléfono, fijo al lado en pantalla ancha). JSON plegable (`jsonView`), CSV como tabla (`csvView`), HTML aislado con conmutador a su código (`htmlView`). Un artefacto lleva cabecera con título, versión y nota, y salta entre versiones. |
| `artefactos.js` | La pestaña Artefactos: buscador (espera a que se pare de escribir), filtros por origen y tipo, tarjetas por día de 60 en 60 («Ver más»); el índice se guarda en IndexedDB (`artefactos:<sesión>`) para verlo sin conexión, y lo abierto en `localStorage` (`orq.vistos.<sesión>`): ambos se borran al olvidar el teléfono o quitar la sesión de la lista (`keys.forget`, `keys.forgetSession`). |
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
    maestro/A-NNN.json, A-NNN/  artefactos del Maestro: registro y copia (core/artefactos.py)
  notes/                      notas para los autores (entregadas o no)
  worktrees/T-NNN[-integra]   carpetas de trabajo (y de integración)
  logs/runs, logs/gates       salida de cada ejecución y de cada compuerta
  compuertas-pasadas/         pasos buenos de compuertas por árbol, con [integrate] reuse_gates (core/reuso.py)
  logs/events.jsonl           todos los eventos
  permisos.json               reglas «Permitir siempre»
  MEMORIA.md                  memoria del proyecto para el Maestro
  session.json                Maestro, conversación abierta, piloto automático, poder pleno
  pleno.jsonl                 rastro del poder pleno (core/pleno.py)
  pendientes.json             lo que le toca a la persona, «Te toca» (core/pendientes.py)
  fleet.json, orq.lock        la flota para otras sesiones, y quién tiene la interfaz
```

## Recorrido de un ticket

1. **Creación:** el Maestro o la persona crea el ticket con `orq ticket new` (`cli.py`). Queda en `QUEUED`.
2. **Preparación:** `Scheduler.tick` → `_guard`, que toma sus cerrojos → `run_ticket` → `_implement`: prepara la carpeta (`worktrees.py`).
3. **Autor:** el autor trabaja con su encargo (`context.author_brief`), lanzado por `runner.py` con su adaptador. Estado `AUTHORING`.
4. **Compuertas:** `_gates` ejecuta las del perfil y las del ticket. Estado `GATE`. Con `reuse_gates`, una que ya pasó sobre el mismo árbol no se repite (`reuso.py`); su evidencia para el revisor es la de aquella pasada.
   `orq ticket compuertas` (`compuertas.py`) repite solo este paso, sin autor ni ronda: `QUEUED → GATE` y después, como siempre.
5. **Revisión:** revisa otro laboratorio (`review.py`). Estado `REVIEW`. Si pide cambios, `REWORK` y otra ronda, hasta `max_rounds`; después, `ESCALATED`.
6. **Decisión:** el ticket llega a `AWAITING_HUMAN` («te espera»). El teléfono lo enseña en Te esperan › Listos.
7. **Integración:** la persona pulsa «Integrar» (o el Maestro, si `[integrate] by = "maestro"`, o con el poder pleno, con `--motivo` para cada condición que se salte). El ticket pasa a «POR INTEGRAR» (`merge_requested`) y espera los cerrojos de `[integrate] locks`; luego va a `MERGING` (`integrate.py`) y termina en `DONE`. Si algo falla, vuelve a `AWAITING_HUMAN` con el motivo y el paso que falló marcado en `merge_steps`. Si la pidió el Maestro con el poder pleno (`merge_pleno`) y el modo acaba antes de avanzar la rama, no se fusiona ni se publica (`integrate._pleno_over`), y un escalado que él aceptó como estaba vuelve a `ESCALATED`. Con «Integrar todos» (`lote.py`) cada ticket se pide igual, pero marcado con su lote y su puesto: `Scheduler._tick` llama primero a `lote.settle` y solo lanza al siguiente de cada lote cuando los anteriores están integrados y no hay otra integración en marcha; si uno acaba sin integrar (también si `reconcile` lo devuelve porque orq se cerró a mitad, o vuelve a su autor), los que quedan dejan de estar pedidos. `orq work` asienta los lotes antes de salir. De los tickets de un lote solo se callan los resultados de su integración (`_tell_person`): el lote manda un aviso con el resumen.

## Al cambiar algo, recuerda

- **El cliente web viaja dentro del APK.** Un cambio en `relay/web/` exige subir `version.properties`, construir y publicar con `orq rc app`. El navegador lo recibe del relé al desplegarlo.
- **Pruebas:**
  - Python: `uv run pytest -q` (las de integración están en `tests/test_integrate.py` y las del teléfono en `tests/test_rc.py`).
  - Relé: `bun test` en `relay/`.
  - Cliente web y relé con Node: `node --test relay/test/` (incluye `web-artefactos`, `web-md` y `web-auditoria`, sobre un DOM mínimo de prueba, `fake-dom.ts`); el recorrido de la app en Chrome con la CSP real: `node relay/test/e2e/recorrido.mjs` (`ORQ_CAPTURAS=<carpeta>` guarda capturas; `ORQ_RECORRIDO_SEGUIR=1` sigue tras un paso que falla y los dice todos).
  - App: `android\test.ps1`.
- **Comprobación rápida del cliente:** `node --check relay/web/<archivo>.js`.
- **Avisos de batería del cliente:**
  - No añadas bucles `requestAnimationFrame` sin ritmo; usa `pace()` en `espacio.js` o pausa con `document.hidden`.
  - No añadas *intervals* que sigan vivos en segundo plano.
  - El socket se cierra solo en segundo plano: lo que el teléfono deba saber entonces va por avisos (`notices.py` y `bridge._tell`).
