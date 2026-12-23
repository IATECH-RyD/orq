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
| `scheduler.py` | Recorre la cola cada segundo (`tick`): toma cerrojos, lanza `_guard → run_ticket`. Ahí viven los flujos de cada tipo de ticket (`_implement`, `_research`, `_review_only`, `_asset`), las compuertas (`_gates`, `_run_gate`), las rondas de revisión y los escalados. `waiting[id]` dice por qué espera un ticket (un cerrojo). Un ticket pide sus cerrojos lo último: si no puede empezar por otra cosa (cuota, plazas, tarjeta) sale de la cola y al volver conserva su llegada (`_asked_since`). Antes de cada compuerta, `_reusable` mira si ya pasó sobre el mismo árbol (`reuso.py`) y `_said_reused` lo deja en el historial. Corrección en sesión limpia (`[limits] fresh_correction_at`): antes de un turno de corrección del autor (compuerta fallida, hallazgos, notas durante la revisión, o un `requeue` con notas tras entregar, que dice `back_for_correction` por el historial), `_clean_correction` mira `RunRecord.context_tokens` de la ejecución que retomaría (`_last_author_run`, con los mismos cortes por rescate o reasignación que `_last_session`) y, si pasa el umbral (`fresh_correction`), da el encargo entero (`_author_brief`, con su lectura) más `reassign.fresh_section` en un solo mensaje y sin `resume`; si algo falla al prepararlo (también un relevo incompleto: `fresh_section` lanza `HandoffError` si git falla, la rama no trae commits sobre su base o falta el archivo de la entrega), reanuda y lo dice. Antes de lanzar la pasada limpia guarda su motivo en `Ticket.fresh_pending` (`_mark_fresh`), que se borra cuando su ejecución queda registrada con su sesión; si `orq` se cerró entre medias, el siguiente turno del autor rehace el relevo con ese motivo (`carried_read`) o, con la clave apagada, se lo da a la conversación que reanuda. `end_context` dice qué mide cada motor: en Claude, la última llamada del agente (`Outcome.last_context`); en agy, la media de sus llamadas (`calls`), salvo si retomó una conversación sin `tokens_before`; en Codex, nada. La pasada lleva `RunRecord.fresh`, y la nota de `AUTHORING` lo dice. |
| `reintento.py` | El reintento de una compuerta fallida (`[gates.<nombre>] retry_cmd`): `Scheduler._run_gate`, el camino común de las compuertas del ticket, las de integración y `orq ticket compuertas`, ejecuta `retry_cmd` una vez, bajo los mismos cerrojos, si `cmd` no acabó en `ok_exit` ni en 124; nunca en los pasos de cierre. Ningún reintento cuenta tras una pasada que cambió archivos que git sigue o movió `HEAD` (`tracked_state`, `what_changed`). Aquí está lo que se dice de él: los nombres de lo que falló (XML NUnit/JUnit y líneas de pytest y bun, leídos antes de que el reintento reescriba el XML, recortados y sin «» para que no pasen por palabras de orq), la línea del historial y el detalle del paso. Si pasa, se anota en `Ticket.unstable` (ficha: `gates[].unstable`; `orq rsi`) y nunca para `reuse_gates`. Cambiar un `retry_cmd` es sensible en `perfil.py` (`touches_retry` compara el de cada compuerta antes y después). |
| `reuso.py` | No repetir una compuerta sobre el mismo contenido (`[integrate] reuse_gates`). `fingerprint` (la orden tal como corre, con `{base}` puesto, y `ok_exit`), `clean_tree` (`HEAD^{tree}` solo si `status --porcelain -uno` está vacío), `find` y `remember`: un archivo JSON por (compuerta, huella, árbol) en `compuertas-pasadas/`, escrito de forma atómica; lo ilegible, de otra versión (`v`), con `at` no finito o con evidencia de otra forma, ajeno, viejo o del futuro no cuenta y la compuerta corre; un registro sin evidencia no sustituye a uno con ella; `_prune` borra los registros viejos y los `.tmp` de más de una hora. `Scheduler._remember_pass` vuelve a mirar el árbol y la limpieza al acabar y solo anota si coinciden. `GateSpec.may_reuse`: sí salvo que declare `locks` o `needs`, o lo que diga `reusable`. La huella no incluye entorno, archivos ignorados ni versiones de herramientas, y reutilizar al integrar quita la pasada en carpeta limpia. Lo usan `Scheduler._gates` y `integrate._run_gates` (no los pasos `after`). |
| `fleet.py` | Qué hace cada agente ahora, deducido de los eventos: estado, actividad, coste, tokens, contexto. |
| `runner.py` | Un agente en marcha: el proceso, el parser del adaptador, los límites (tiempo, presupuesto) y el resultado. El reloj de un turno (`_watch`) se para mientras su agente está en la cola de un cerrojo (`TicketSpec.lock_project`, `locks.agent_wait`) si es de los declarados (`TicketSpec.lock_names`) y lo tiene otro, con su propio tope (`[limits] lock_wait_max_min`; con 0, `LOCK_WAIT_FIXED_MIN`); al acabar cierra las esperas que dejó su agente (`locks.end_waits`) y devuelve lo que reservó y no devolvió (`locks.end_turn`). Pasado el tope, `Outcome.lock_wait_exceeded`, la ejecución queda sin juzgar (`RunRecord.ok = None`) y el ticket vuelve a la cola (`Scheduler._back_after_lock`). De los eventos de uso del propio agente (no de un subagente de su CLI) guarda el contexto de la última llamada (`Outcome.last_context`) y cuántas llamadas leyeron algo nuevo (`calls`). `busy` dice si hay un turno en curso: un `result` cierra todos los mensajes enviados, porque Claude Code junta en un turno los que llegan mientras trabaja. La excepción es un `result` cuyo origen es el aviso de una tarea en segundo plano (`origin.kind` = `task-notification`): al reanudar con `--resume` una sesión que dejó una orden sin terminar, Claude Code lo emite vacío antes de leer el mensaje de orq. Solo ese resultado vacío (0 turnos, sin texto), con un mensaje pendiente, deja de ser su respuesta: no toca la entrega ni el coste, no cierra el turno y se emite como `status`. Un resultado de aviso con turnos o texto es un turno real (el modelo atendió una tarea que terminó) y cierra como cualquiera; sin mensaje pendiente, también el vacío. |

**El Maestro**

| Archivo | Qué hace |
|---|---|
| `maestro.py` | La conversación larga con el modelo elegido: turnos, cambio de modelo o de CLI (cada CLI es un «tramo» de la misma conversación), compactar. `send` lleva con el mensaje de la persona los avisos que esperaban (`avisos.py`) y al acabar cada turno los da por entregados. Un relevo lleva además del resumen (hasta 1.200 palabras) el final literal de la conversación (`TAIL_CHARS`) y lo que orq sabe solo (`_opening`: `project_state` completo y los pendientes). Una conversación nueva abre con todas las decisiones sin contestar y tickets hasta `STATE_LINES` líneas, diciendo cuántos faltan; el índice de la memoria de Claude Code conserva las últimas líneas (`INDEX_CHARS`). Los párrafos de exploración y sombra de las instrucciones salen de `[evaluacion]` (`evaluation_rules`). `compact()` (`/compactar`) es siempre un relevo; `compact_in_a_pause()` (las claves `compact_at` y `compact_tokens`) pide a un CLI que se compacta solo (`SELF_COMPACTING`) que compacte su sesión con `/compact` (`OWN_COMPACT`, medido en Claude Code 2.1.346). Solo `compact_boundary` prueba que lo hizo (un «no hay bastante» también acaba sin error): entonces pone a cero el contexto, porque ese `result` no trae uso y orq volvería a compactar en cada pausa; si contesta sin él, releva; si el turno acaba en error, no toca nada. |
| `avisos.py` | El único camino de los avisos de orq al Maestro (`hub.avisos`): nadie más le envía un `internal="aviso"`. Cada aviso es un turno, así que se juntan. **Urgente** (por defecto: un ticket suyo que te espera, escalado, fallido o hecho; decisión contestada; permiso; presupuesto al 80 %; salud; mensaje de otra sesión; cuota restablecida): con el Maestro en reposo sale tras `WINDOW_S` (3 s), o tras `LONG_WINDOW_S` (60 s) si su última llamada (`MaestroSession.context`) leyó más de `LONG_WINDOW_FROM` (100.000 tokens). **Informativo** (`urgent=False`: propuestas de `orq rsi`, cerrojo liberado, ticket en pausa por cuota, sugerencia de reasignar): no provoca una entrega, tampoco al acabar un turno; viaja con el siguiente urgente o mensaje de la persona, o solo a los `MAX_WAIT_S` (15 min). **Mientras trabaja** depende del CLI: si mete el mensaje en el turno en curso (`maestro.FOLDS_MID_TURN`: Claude Code y lo local), lo urgente entra tras la ventana, con todo lo que espere; si abriría otro turno (agy), se acumula y llega en un mensaje al acabar, salvo una petición de permiso (`at_once`, también sin ventana: hay un agente parado); Codex no admite mensajes a mitad de turno. `tick` entrega (desde `Scheduler.tick`: TUI y `orq rc`), y nada mientras el Maestro esté cortado por cuota. Un permiso ya contestado (o caducado) sale de la cola. «Retoma lo que hacías» (`unless_person`) va sin ventana y se descarta si la persona habla antes. Lo pendiente está en `avisos.json` del estado hasta que **el proceso que lo llevó** acaba bien su turno: un resultado con error, una cancelación, un proceso que muere o un cambio de conversación lo devuelven a la cola, y los eventos de otro proceso no lo tocan. Al cerrar la sesión, al reabrirla o si el Maestro no arranca, sale en las notas, y un fallo no se reintenta antes de 15 min salvo que llegue algo urgente o hable la persona. `ticket_settled` no cuenta lo que provocó una orden del propio Maestro (quién, en el historial del ticket). Un aviso de salud lleva la clave de su problema (`problem`) y se descarta al ir a entregarlo si `salud.session_checks` ya no la encuentra. Lo que llevaba un turno cortado por cuota que `resume.py` no va a reanudar queda **retenido** (`hold`): no despierta a nadie y viaja con el siguiente mensaje de la persona o con el siguiente aviso urgente. |
| `resultado.py` | Con qué acabó un ticket, común a `orq ticket show` y al aviso de `avisos.ticket_settled`: veredicto de cada revisor con hasta 3 hallazgos que bloquean, compuertas (las de la integración si es lo que acaba de pasar, si no las del último pase), coste frente a presupuesto y rutas, en `LIMIT` (1500) caracteres; el coste y las rutas no se recortan. Lo escrito por un agente va en una línea propia que empieza por `QUOTE`, sin sus saltos de línea. |
| `eventos.py` | El buzón entre sesiones (`orq say --to`) y lo que se vigila por el Maestro (cerrojos liberados, permisos sin respuesta); `scheduler._tell_maestro` los pasa a `avisos.py`. También deja ahí su resultado un `orq self-update` que lanzó un Maestro (`selfupdate.wake_maestro`), para despertarlo al reabrirse su sesión. |
| `conversations.py` | Las conversaciones en disco (`conversations/C-NNN.json` + `.jsonl`): qué se dijo y quién llevó cada tramo. Cada tramo (`Stretch`) lleva lo medido del Maestro, que `maestro.py` suma en cada `RESULT` (`Stretch.measure`): turnos, cuántos abrió un aviso (`internal="aviso"`) y cuántos la persona (los de relevo o apertura solo cuentan en el total), tokens leídos y de caché, coste (solo Claude lo da) y turnos pesados: su última llamada leyó más que `Stretch.heavy_threshold()`, el doble de lo que leyeron los primeros turnos del tramo (`first_reads`, se toma el menor de los tres primeros) y no menos de `HEAVY_FLOOR` (250.000). `heavy_at` distingue lo contado así de lo que contaron versiones con el umbral fijo, que no se suma. El coste de Claude y los tokens de agy llegan acumulados por sesión: se suma lo que crecen. En agy `context_tokens` no cuenta la caché y en codex es la suma del turno entero (no se usa como «por llamada»). `measured_line` es la línea de `orq status`. La compactación por `[maestro] compact_at` o `compact_tokens` la decide `Scheduler._compact_in_a_pause`; `rsi.compact_proposals` propone `compact_tokens` en el umbral del último tramo medido, una sola vez por proyecto. |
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
| `catalog.py` | Qué modelos puede usar cada CLI, descubiertos en tiempo de ejecución cuando se puede, y qué motores no tienen sesión (`signed_out`, para `orq models`, `orq ticket new` y `orq ticket reasignar`; agy no lo sabe decir sin ir a la red). La versión que se rotula en un alias de Claude es la del último modelo visto respondiéndole (`served_claude_models`: registro de uso y evento `init` de cada ejecución, el del Maestro al momento), guardada en `cache/claude-models.json`; ningún número está escrito a mano. |
| `evaluacion.py` | `orq ranking`: cómo les fue a cada modelo y esfuerzo, por un método determinista y versionado (hechos, métricas, tabla). El método, en `docs/evaluacion-modelos.md`. |
| `exploracion.py` | Exploración determinista (método v3): al crear un ticket, decide por hash si lo hace el escalón más barato siguiente; el rescate lo devuelve a lo pedido si sale mal (lo llaman `cli.py` y `Scheduler._move`). También elige el revisor sombra (`decide_shadow`), que corre en `Scheduler._start_shadow` junto al real. |
| `examenes.py` | Exámenes sembrados para revisores: un fallo conocido en un commit real (`refs/orq/examenes/E-NNN`), su ficha en el estado de orq, el reparto como auditoría ciega y la nota (`orq examen`). |

**Integrar, ramas y cerrojos**

| Archivo | Qué hace |
|---|---|
| `integrate.py` | Integrar un ticket aprobado: `request()` lo marca (`merge_requested`); `integrate()` lo fusiona en un solo commit en una carpeta aparte, pasa `[integrate] gates`, avanza la rama con *fast-forward* y ejecuta los pasos de cierre (`after`), el agente de cierre, la limpieza y el push. `Steps` guarda cada paso en `ticket.merge_steps` (la app lo enseña en vivo). `request()` adelanta los fallos baratos (`precheck`: asunto y hook `commit-msg`, ensayo de la fusión) sin escribir nada. |
| `publicar.py` | `orq publicar`: el push de `integrate._publish` sin ticket, con las comprobaciones de la carpeta del proyecto de una integración y ningún ticket en `MERGING`. Antes hace `ls-remote` de la URL de push: sin commits no hace nada y si el remoto va por delante lo dice. La persona; el Maestro solo con el poder pleno y `--motivo` (`caller.publicar_refusal`), anotado en el rastro como `publicar` antes del `push`. |
| `lote.py` | «Integrar todos» (`orq ticket integrate --todos [--plan]`, la acción de la ficha): `plan()` toma los candidatos (`candidates`, con las mismas negativas que `request()`), los ordena por dependencia de ramas y llegada (`arrange`, pura) y los ensaya con `git merge-tree --write-tree` sobre objetos sueltos (`Rehearsal`), sin tocar carpeta, índice ni referencias. Las dependencias salen de `rev-list <commit> ^<rama>` (un git por ticket; si falla, el plan y la integración se paran y lo dicen) y de `Ticket.base`: una rama va sobre otra si tiene su commit, o si comparten trabajo propio (sin contar el commit entregado de un tercero) y la base de una está en la otra y no al revés; dos hermanas no dependen entre sí y una rama recién empezada sin commits propios no retiene a nadie. Lo ya pedido fuera del plan se ensaya primero, y una rama hecha sobre algo ya pedido queda fuera diciéndolo. `request_all()` los pide con `request(batch=…)`, que anota `merge_batch` y `merge_batch_pos`; `request()` suelto se niega con uno aún pedido en un lote, integrándose o integrado, o con otro de su lote integrándose, y cierra el lote de uno que no se integró solo después de todas sus comprobaciones. `request_all()` deja en `lotes/<lote>.json` quién lo formaba, para echar en falta una ficha borrada; antes del plan, la CLI y la TUI asientan los lotes ya parados (`settle_box`). El planificador y `orq run` integran un lote de uno en uno y en su orden (`turn_wait`: todos los anteriores integrados y ninguna integración en marcha; `batch_integrating` para las sueltas), y en cada pasada `settle()` cierra (`close()`) el lote sin nada integrándose en que uno no terminó integrado: los no empezados dejan de estar pedidos y lo dicen, el rastro del poder pleno anota lo no hecho, y sale un solo aviso con el resumen (evento `awaiting`; la marca `lotes/<lote>.avisado`, creada en exclusiva, evita el segundo aunque haya dos `orq` o un guardado falle). `stacked_loss()`/`stacked_losses()` detectan la pérdida de las ramas apiladas, en el plan y en `integrate()` (no con una rama que ya contiene el commit en que entró la otra); el remedio es `orq ticket requeue`, y `Scheduler._catch_up` pone encima de la rama del proyecto solo los commits propios de una rama hecha sobre el commit entregado (o uno anterior) de un ticket ya integrado (`rebase --onto <punta> <base>`), y en ningún otro caso de base ajena. `_catch_up` hace ese rebase con una rama lineal; con commits de fusión, o si el rebase choca, fusiona la punta en la rama (`merge --no-ff`). Si la rama tiene trabajo que ya entró como un solo commit (`_already_in`: de otro ticket, o suyo de antes), en vez de eso `gitops.merged_tree(went_in=…)` calcula la fusión como si la punta descendiera también de ese trabajo, y `_own_on_top` (`gitops.rewrite_on`) reescribe encima de la punta solo los commits propios, para que ni `squash_message` ni `branch_signed_labs` cuenten los ajenos; si esa fusión choca, `gitops.replay_on` los prueba uno a uno, salvo que `merges_with_work` vea una fusión con cambios propios. Una rama integrada sin pasar por ahí excluye del mensaje los ajenos con `integrate.built_on`. `gitops.undo` comprueba que un `--abort` dejó la carpeta como estaba. Aprobar no cierra un `implement`/`spike` con trabajo sin integrar (`aprobar.py`), y `integrate.request` reabre uno `HECHO` así (`Mailbox.reopen`, fuera de la tabla de transiciones). `warnings_for()` es el aviso al integrar uno suelto. Todo git del plan corre con límite de tiempo y, en la TUI, fuera de su hilo. `close()` deja además cómo acabó el lote en `lotes/<id>.fin.json` (`last_end()` lo lee), para que el teléfono lo vea aunque lo cerrara otro `orq`. |
| `worktrees.py` | Las carpetas de trabajo de cada ticket: dónde van (`base_dir`: `[worktrees] dir` o `state/worktrees`; `bases` son los dos sitios, `folder_for` da la de un ticket y `profile_of` encuentra el perfil a quien solo tiene la carpeta de estado), prepararlas, quitarlas sin seguir enlaces y con rutas largas (`remove`; lo que no se deja va a `worktree-restos.json` y `retry_leftovers`), limpiar las de los tickets cerrados (`clean_closed`, `sweep`), lo que ocupan (`disk_line`) y la guarda de espacio (`short_of_space`). |
| `gitops.py` | Las pocas órdenes de git que usa orq, siempre con rutas absolutas y sin shell. |
| `locks.py` | Cerrojos con nombre compartidos por todas las sesiones y personas (`unity`, `main`, `adb`…), y su cola, en `%LOCALAPPDATA%\orq\locks.json` (`holds`, `detalles`, `queue`; `requests` es de un orq anterior a la cola y solo se lee). Lo leen a la vez versiones distintas de orq: en `holds` va solo lo que siempre hubo (la 0.13 y las anteriores no leen un cerrojo con un campo de más), el resto (`project`, `ticket`, `clase`…) en `detalles`, y lo que no se conoce se ignora y se conserva. Un orq sin cola no la respeta. Un cerrojo del proyecto (`Profile.own_locks`: los de `[integrate] locks` que no son recursos del ordenador, y `[locks] per_project`) se guarda por su clave, `main@proyecto:<repositorio>` (`locks.key`): la pone quien pide (`Profile.lock_keys`, `cli._lock_asked`; a un agente o a una compuerta se la dice orq en `ORQ_LOCK_OWN`, y sin ella, que es lo que lanza una sesión anterior, `main` va a secas porque es lo que esa sesión devuelve), y `label()`/`scope()` la separan. El repositorio de la clave es la carpeta común de git (`config.repository_key`, por su ruta y sin distinguir mayúsculas): todos los worktrees y los perfiles de sus subcarpetas dan la misma, se llamen como se llamen. El nombre del proyecto va aparte (`Key.shown`, y `shown` en cada titular y cada espera), solo para enseñarlo. Un nombre con otra arroba (`sim@host`) no es una clave: se compara entero y es del ordenador. `main` a secas es el de todos los proyectos, y `clash()` dice qué se excluye: iguales, o uno a secas y otro con proyecto; todo lo que compara nombres (`_judge`, `_ahead`, `_keeps`, `_place`, `salud.py`, `eventos.py`) pasa por ella. En el archivo, las claves van en `proyectos`, que un orq anterior conserva sin mirarlo, y mientras hay una tomada `holds` lleva además un `main` con ese titular (`_mirrored`; con varias, la que más dura: `_lasts`) para que ese orq espere como siempre; al leer se descarta. Se elige al escribir: si es de un proceso que muere y otro proyecto sigue con el suyo, ese orq ve `main` libre hasta la siguiente escritura. Titular es nombre más proyecto (`same_holder`; sin proyecto conocido, el nombre). Cada espera es una `Entry` (quién, proyecto, ticket, agente, clase, desde cuándo, proceso), con todos los cerrojos que quiere: los toma juntos o ninguno. `ask()` es el único camino para esperar y tomar: se apunta, mira si es su turno y toma; repetirlo conserva el puesto y `withdraw()` lo deja. El orden es uno para todos los cerrojos (clase efectiva con `[locks] aging_min`, y llegada), así que dos peticiones múltiples no se esperan entre sí; `_ahead` salta a quien no puede moverse hasta que uno suelte lo que ya tiene (una integración con `main` cuya compuerta pide `unity`). Lo que es de un proceso muerto se quita al leer; un pid reutilizado se nota por la hora de arranque del proceso. Todo cambio va bajo un cerrojo del sistema operativo (`locks.lock`). Quien espera: `Scheduler._locks_free` (antes de lanzar, sin tomar: toma `_guard`), `_hold_locks`, `_gate_locks`, `publicar.py` y `cmd_lock`, que deduce la clase (`cli._lock_class`). Quien ya subió dos clases va solo por llegada (`_ordered`). `_keeps` dice si una espera retiene sus cerrojos frente a los de detrás: no si otro tiene uno de los que quiere (hasta `aging_min`) ni si dejó de preguntar (`Entry.seen`, `SILENT_S`). `Turn.taken` dice qué tomó esa llamada: es lo que hay que devolver, nunca lo que se deduzca de una lectura anterior. Leer para enseñar (`_look`: `status`, `snapshot`) propaga el error; `_load` lo cuenta como vacío y nadie cambia nada por ella. Lo que no se pudo devolver o retirar lo reintenta el planificador en cada pasada (`_give_back`, `_settle_locks`), y quien ya no lanza nada deja la cola (`leave_queue`). `reserve --force` pasa por `cli._lock_force`. Un cerrojo de `[locks] per_launch` no lo toma el ticket (`Profile.held_locks`: `locks_needed`, `_hold_locks`), sino cada `orq lock run` (`cli._lock_run`) y cada compuerta que lo declara. Cada `lock run` es un titular propio (`Hold.run`, atado a su proceso, con el ticket al final del nombre), así que dos del mismo ticket hacen cola entre sí; lo que ya tiene su ticket u otro `lock run` que lo envuelve (`ORQ_LOCK_RUN`) lo dice `inside()`, y `ask(within=…)` evita esperar detrás de quien espera eso mismo. `Hold.agent` es quien lo reservó a mano: `end_turn()`, al acabar su turno, devuelve lo que dejó. |
| `lanzamiento.py` | Lo que ejecuta `orq lock run` y cómo se juzga: como si fuera sola. La garantía es el propio `orq lock run`, cerrado por defecto (`refused`): a quien no es la persona solo le ejecuta un argv que permite una regla de `ORQ_RUN_RULES` (`rules_env`; la ponen `runner.py` y `cli.remote_env` para todos los motores, y las compuertas llevan `GATE_RULES`) y ninguna deniega, o que tiene un visto bueno. Este lo deja `Permissions.ask` al permitir (`vouch`, un archivo por lanzamiento en `vistos-buenos/` de la carpeta de datos, con el agente, las palabras exactas y si lo dio alguien o una regla) y lo gasta `redeem` al borrarlo; caduca a los 10 min. Lo que una consola volvería a leer como otra orden (`reads_again`: `cmd`, `powershell -Command`) no lo permite ninguna regla, ni el visto bueno que deje: se pregunta. Sin ninguno de los dos, 126. Leer el texto es la segunda línea, para preguntar a tiempo: `order_of` quita el envoltorio (lo usan `permissions.plain_commands`, `Permissions.allowed` y `barred`, el hook de agy y `maestro_permits.py`) y da `Unreadable` si se llama a `orq` y sus palabras no se leen limpias, o si se llega a él por una ruta, `python -m orq.cli` o `uv run orq`; `argv_of` da las palabras que entregará la consola. Lo que no se puede leer se deniega sin preguntar. `LOCK_RUN` (`adapters/claude.py`) hace que Claude Code pregunte por la forma normal de escribirlo (también con el piloto automático); no es más ancha para no atrapar el texto libre de un `orq ticket new`, y las demás grafías acaban en 126. También el hook de agy pregunta por un `orq lock run` aunque decida su modo automático. En Windows, `script_refused` no deja a un agente pasar a un `.cmd` lo que cmd volvería a interpretar. `find` busca el programa solo en el `PATH`, nunca en la carpeta actual. Reglas y vistos buenos no frenan a un agente con permiso para ejecutar código propio, como el resto de `caller.py`. |
| `lock.py` | Una sola interfaz de orq por proyecto (`orq.lock`); y si un proceso vive (`pid_alive`) y cuándo empezó (`pid_started`). |
| `write_guard.py` | Hook PreToolUse que no deja a un autor escribir fuera de su carpeta (Claude Code y agy). |

**Permisos, cuota y avisos**

| Archivo | Qué hace |
|---|---|
| `permissions.py` | Los permisos que piden los agentes mientras trabajan: reglas («Permitir siempre» en `permisos.json`), la pregunta a la persona como decisión y la espera (`WAIT_S`). `_read_chain` separa las órdenes de una cadena como la consola que las ejecuta (Bash y PowerShell cierran las comillas en sitios distintos: sin saber cuál, han de coincidir): también por un `&` suelto o un salto de línea; una comilla detrás de `\` o `^` fuera de comillas no se lee, y no la cubre ninguna regla. Tampoco, en PowerShell o sin saber la consola, un paréntesis o una llave fuera de comillas ni un `$(…)` entre comillas dobles: PowerShell los ejecuta antes que la orden (`git status (calc)`). `computed=True` lo lee igualmente, para quien busca qué denegar (`lanzamiento.py`, `barred`), nunca para permitir. `tests/test_permisos_powershell.py` compara el lector con el analizador real de PowerShell; con otra semilla y más órdenes, `python tests/test_permisos_powershell.py <semilla> <órdenes>`. |
| `agy_hook.py` | Lo mismo para agy, a través de su hook PreToolUse. |
| `compuertas.py` | `orq ticket compuertas <id>`: repetir solo las compuertas de un `implement` o `spike` (te espera, escalado, o en corrección por una compuerta fallida sin nadie trabajándolo; `REWORK`, o `INTERRUPTED` desde ahí; o escalado porque el autor, devuelto por una compuerta, no pudo corregirlo sin tocar nada: `gate-failed/<id>.txt` guarda el commit en que falló). `refusal()` dice por qué no (otro tipo, escalado por otra cosa que una compuerta, un `orq` lo trabaja según `claims/`, integrándose, pedido para integrar suelto o en un lote, carpeta sucia o desaparecida; acepta un `INTERRUPTED` a mitad de una de estas pasadas); `request()`, con el cerrojo del ticket de `reassign._ticket_lock`, lo pasa a `QUEUED` con `Mailbox.transition(..., gates_again=True)`, avisando si la rama cambió desde `delivered_commit`. Cualquier otra vuelta a `QUEUED` borra la bandera (salvo desde `PAUSED_QUOTA` o `WAITING_LOCK`), y `reassign` también; `_implement` la conserva hasta que acaba la pasada (`_end_gates_again`), y la borra antes de un turno del autor si el revisor pidió cambios. Las notas de su historial empiezan por `models.GATES_AGAIN_NOTE`, que `evaluacion.rework_count`, `escalation_causes` y `exploracion.rescue_cause` no cuentan; la de fallo no lleva salida, solo el registro de la compuerta que falló (`_gate_failed`, `_gate_logs`). `Scheduler._tick` lo lanza sin mirar la cuota del autor y `_implement` empieza en `GATE` (`QUEUED → GATE`), sin autor, sin `_bring_validators` ni `_catch_up` (`_gates(catch_up=False)`); si fallan, `ESCALATED` con el registro (`_gates_again_failed`), sin ronda; si pasan, sigue el flujo normal, saltando al revisor que ya aprobó ese mismo commit (`_approved_on`). |
| `criterios.py` | `orq ticket criterios <id> [--quitar n] [--poner c]`: corrige los criterios de aceptación de un ticket ya creado, con motivo (persona o Maestro). Guarda cada cambio en `Ticket.criteria_changes`, que `context._criteria` usa para decir en el encargo de autor y revisor (también el de seguimiento) que cambiaron y por qué. Línea de historial `aside`, nota `wait` al autor que ya empezó. |
| `aprobar.py` | Aprobar un ticket, igual desde la orden, la interfaz y el teléfono: `approve()` lo cierra, o lo deja aprobado y esperando si su rama tiene trabajo sin integrar (`unintegrated`), o se niega (`Refused`) si además está escalado; los tres enseñan el mismo texto. `Unmoved` es el buzón con que la interfaz y el teléfono piden una integración en otro hilo: si el ticket cambió mientras corría la comprobación previa, no guarda encima. |
| `alcance.py` | `orq ticket alcance <id> --allow <glob>`: añade rutas a `scope.allowed_write_globs` de un ticket ya creado (solo suma; nada reservado ni prohibido; ni cerrado, integrándose o pedido para integrar), bajo el cerrojo del ticket. Su línea del historial es `HistoryItem.aside`: no es un movimiento, y quien lee el historial para saber por qué el ticket está donde está usa `Ticket.events`/`last_note` (compuertas, evaluación, corrección, avisos). Deja una nota (`scheduler.leave_note`) al autor que ya empezó, y `_gates` relee el alcance. |
| `caller.py` | Quién ejecuta una orden `orq`: la persona, el Maestro o un agente. Sin `ORQ_MODE`, estar dentro de una carpeta de ticket (`worktrees.bases`, la que el ticket tenga anotada o cualquier `state/*/worktrees`, aunque el perfil no se pueda leer) es ser un agente. Así no se deja a un agente aprobar ni integrar, ni publicar un artefacto (`artefacto add` está en `MAESTRO_ONLY`); quitar uno (`artefacto quitar`) queda de la persona también con el poder pleno (`PLENO_KEPT`). `refusal(..., pleno=True)` abre al Maestro lo de la persona salvo `kept_by_person`. `orq pendientes` no está en `PERSON_ONLY` porque el Maestro ejecuta parte (`pendientes_refusal`: poner, limpiar y ver son de la persona y del Maestro; hecho y deshacer, solo de la persona, también con el poder pleno; un agente de un ticket, ninguno), y `adapters/base.py` `AGENT_NEVER` lo cierra además a los agentes en las reglas de cada motor. `orq ticket alcance` (`alcance_refusal`: la persona y el Maestro) y `orq publicar` (`publicar_refusal`: la persona; el Maestro solo con el poder pleno) tampoco están en `PERSON_ONLY`: los rechaza orq al ejecutarlos y, como `ticket criterios` y `ticket despues`, los cierra también `AGENT_NEVER`. La sesión de `orq remote` lleva `ORQ_MODE=maestro` (su relé, `relay`) y las compuertas que lanza un proceso con identidad, `ORQ_MODE=gate` (`scheduler.gate_environment`): ninguna de las dos cuenta como la persona ni hereda la del Maestro. Al revés, `selfupdate.reopen` reabre las sesiones sin identidad (reabrir lo que estaba abierto no es una decisión nueva), y si la actualización la pidió el Maestro deja la app sin publicar. |
| `autopilot.py` | Piloto automático: los agentes deciden solos lo rutinario. Cuenta como encendido mientras dure el poder pleno. |
| `pleno.py` | Poder pleno: durante como mucho 24 horas (`MAX_HOURS`) el Maestro puede lo que la persona, menos encenderlo, alargarlo o cambiar su objetivo. Desde el teléfono, `set_pleno(..., device=…, goal_required=True, no_shorter=True)` anota el teléfono, exige objetivo al encender y no deja acortar. Estado en `session.json`, rastro en `pleno.jsonl`. `active_in`/`active_of` lo comprueban en cada uso; `view` y `set_pleno` son para el teléfono y la TUI. |
| `quota.py` | Ventanas de uso de cada cuenta y si conviene lanzar más trabajo. `pool_for` dice de qué fondo gasta cada agente; el de Codex (`POOL_OPENAI`) no tiene ventanas medidas, así que solo se para tras un corte (`mark_hit`). |
| `salud.py` | orq se vigila sin modelos: cerrojos ociosos o tomados de más, integraciones atascadas, procesos que sobreviven a su resultado. Un cerrojo solo cuenta aquí si lo tiene este proyecto (un ticket suyo o su Maestro), si un ticket suyo lo espera o si algo de este proyecto está en su cola (`locks.waits`); el `main` de otro proyecto, no (`locks.clash`). |
| `resume.py` | Lo que se paró por cuota sigue solo cuando la ventana se reinicia. Al Maestro, con límites (`stays_down`): no si el turno cortado lo abrió solo `orq`, no había usado herramientas y el proyecto no tiene tickets abiertos ni decisiones; y tras `MAX_RESUMES` (2) reanudaciones seguidas cortadas, se deja de intentar y se le dice una vez a la persona. |
| `usage.py` | `usage.sqlite`: coste de cada ejecución, por rol y por etapa. |
| `notices.py` | El texto de cada aviso del teléfono, escrito para una persona que está en otra parte. |
| `notify.py` | Avisar a la persona en el escritorio. |
| `historial.py` | `orq doctor --historial`: dónde se frenó a los agentes y dónde se perdió trabajo, a partir de los registros. |

**Recursos de juego**: `comfy.py` (ComfyUI como motor local), `gpu.py` (quién usa la tarjeta gráfica; un Unity con `-batchmode -nographics` se enseña aparte, `GpuState.idle`, y no hace esperar a nadie, pero cuenta para el cerrojo `unity`) y `assets/` (`comfy_job.py`, `blender_glb.py`: generar y convertir recursos).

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
locks.json, locks.lock      cerrojos con nombre y su cola (core/locks.py), y el cerrojo del archivo mientras se cambia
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
  worktrees/T-NNN[-integra]   carpetas de trabajo (y de integración); con [worktrees] dir, las nuevas van allí
  worktree-links/T-NNN.json   qué enlazó orq en cada carpeta
  worktree-restos.json        carpetas que no se pudieron borrar enteras (se reintentan)
  worktree-sizes.json         lo que ocupa cada carpeta, para `orq status`
  logs/runs, logs/gates       salida de cada ejecución y de cada compuerta
  compuertas-pasadas/         pasos buenos de compuertas por árbol, con [integrate] reuse_gates (core/reuso.py)
  logs/events.jsonl           todos los eventos
  permisos.json               reglas «Permitir siempre»
  MEMORIA.md                  memoria del proyecto para el Maestro
  session.json                Maestro, conversación abierta, piloto automático, poder pleno
  pleno.jsonl                 rastro del poder pleno (core/pleno.py)
  pendientes.json             lo que le toca a la persona, «Te toca» (core/pendientes.py)
  fleet.json, orq.lock        la flota para otras sesiones, y quién tiene la interfaz
  avisos.json                 avisos de orq que el Maestro aún no recibió (core/avisos.py)
```

## Recorrido de un ticket

1. **Creación:** el Maestro o la persona crea el ticket con `orq ticket new` (`cli.py`). Queda en `QUEUED`.
   Con `--despues-de` (`core/despues.py`, campo `after`) el planificador, `orq run` y `orq work` no lo preparan ni lo
   arrancan hasta que lo nombrado esté resuelto (un implement o spike integrado; los demás, `DONE`). Lo que aún
   espera (`Ticket.waits_on`) no se guarda: cada vista lo calcula con `despues.annotate`. Si lo nombrado no va a
   llegar (cancelado, fallido, cerrado sin integrar), se avisa una vez y queda apuntado en `after_told`.
2. **Preparación:** `Scheduler.tick` → `_guard`, que toma sus cerrojos → `run_ticket` → `_implement`: prepara la carpeta (`worktrees.py`).
3. **Autor:** el autor trabaja con su encargo (`context.author_brief`), lanzado por `runner.py` con su adaptador. Estado `AUTHORING`.
4. **Compuertas:** `_gates` ejecuta las del perfil y las del ticket. Estado `GATE`. Con `reuse_gates`, una que ya pasó sobre el mismo árbol no se repite (`reuso.py`); su evidencia para el revisor es la de aquella pasada. Una que falla y tiene `retry_cmd` se repite una vez (`reintento.py`).
   `orq ticket compuertas` (`compuertas.py`) repite solo este paso, sin autor ni ronda: `QUEUED → GATE` y después, como siempre.
5. **Revisión:** revisa otro laboratorio (`review.py`). Estado `REVIEW`. Si pide cambios, `REWORK` y otra ronda, hasta `max_rounds`; después, `ESCALATED`.
6. **Decisión:** el ticket llega a `AWAITING_HUMAN` («te espera»). El teléfono lo enseña en Te esperan › Listos.
7. **Integración:** la persona pulsa «Integrar» (o el Maestro, si `[integrate] by = "maestro"`, o con el poder pleno, con `--motivo` para cada condición que se salte). El ticket pasa a «POR INTEGRAR» (`merge_requested`) y espera los cerrojos de `[integrate] locks`; luego va a `MERGING` (`integrate.py`) y termina en `DONE`. Si algo falla, vuelve a `AWAITING_HUMAN` con el motivo y el paso que falló marcado en `merge_steps`. Si la pidió el Maestro con el poder pleno (`merge_pleno`) y el modo acaba antes de avanzar la rama, no se fusiona ni se publica (`integrate._pleno_over`), y un escalado que él aceptó como estaba vuelve a `ESCALATED`. Con «Integrar todos» (`lote.py`) cada ticket se pide igual, pero marcado con su lote y su puesto: `Scheduler._tick` llama primero a `lote.settle` y solo lanza al siguiente de cada lote cuando los anteriores están integrados y no hay otra integración en marcha; si uno acaba sin integrar (también si `reconcile` lo devuelve porque orq se cerró a mitad, o vuelve a su autor), los que quedan dejan de estar pedidos. `orq work` asienta los lotes antes de salir. De los tickets de un lote solo se callan los resultados de su integración (`_tell_person`): el lote manda un aviso con el resumen.

## Las carpetas de trabajo en un proyecto grande

Con un motor de juego u otra caché pesada, cada carpeta ocupa varios GB. Un perfil para ese caso:

```toml
[worktrees]
dir = "D:/orq-worktrees/mi-proyecto"   # fuera del disco del sistema y del repositorio
keep_days = 3                          # lo cerrado sin integrar pierde antes su carpeta (nunca la rama)
min_free_gb = 40                       # no preparar otra si quedan menos (lo que necesite la CI, y de sobra)
link = [".claude/relevo"]              # carpetas que comparten con el checkout principal
seed = ["cache/de-paquetes"]           # copiada una vez para que el motor no la rehaga

[integrate]
cleanup = true                         # al integrar se van la carpeta y la rama
```

- La limpieza de lo cerrado la hacen las sesiones (`Scheduler._clean_closed`, cada 30 s, en un hilo) y, si la
  interfaz no está abierta, la propia orden que cierra el ticket (`cli._clean_closed`). Solo `DONE` y `CANCELLED`:
  un `FAILED` puede volver a la cola.
- La guarda la miran `Scheduler._tick` (antes de lanzar un ticket o una integración), `_implement_pass` y la espera
  de `orq run`; el aviso es un problema de salud (`salud.disk_checks`).

## Al cambiar algo, recuerda

- **El cliente web viaja dentro del APK.** Un cambio en `relay/web/` exige subir `version.properties`, construir y publicar con `orq rc app`. El navegador lo recibe del relé al desplegarlo.
- **Pruebas:**
  - Python: `uv run pytest -q -n 8` (en paralelo; sin `-n`, en serie). Las de integración están en `tests/test_integrate.py` y las del teléfono en `tests/test_rc.py`. El recorrido en Chrome tiene el marcador `recorrido` y no entra salvo con `--recorrido`.
  - Relé: `bun test` en `relay/`.
  - Cliente web y relé con Node: `node --test relay/test/` (incluye `web-artefactos`, `web-md` y `web-auditoria`, sobre un DOM mínimo de prueba, `fake-dom.ts`); el recorrido de la app en Chrome con la CSP real: `node relay/test/e2e/recorrido.mjs` (`ORQ_CAPTURAS=<carpeta>` guarda capturas; `ORQ_RECORRIDO_SEGUIR=1` sigue tras un paso que falla y los dice todos).
  - App: `android\test.ps1`.
- **Comprobación rápida del cliente:** `node --check relay/web/<archivo>.js`.
- **Avisos de batería del cliente:**
  - No añadas bucles `requestAnimationFrame` sin ritmo; usa `pace()` en `espacio.js` o pausa con `document.hidden`.
  - No añadas *intervals* que sigan vivos en segundo plano.
  - El socket se cierra solo en segundo plano: lo que el teléfono deba saber entonces va por avisos (`notices.py` y `bridge._tell`).
