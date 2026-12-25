"""The orq interface: fleet on top, tickets and activity below, the Maestro one line away."""

from __future__ import annotations

import asyncio
import functools
import time
from collections import deque
from typing import Callable

from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.widgets import DataTable, Footer, RichLog, Static

from ..config import MaestroSpec, Profile
from ..core import acciones, despues, events as E, locks, memory, models as M, pendientes
from ..core.catalog import ModelChoice, all_choices
from ..core.events import Ev, shorten
from ..core.fleet import fmt_tokens
from ..core.hub import Hub, LaunchRefused
from ..core.labs import badge
from ..core.maestro import INIT_PROMPT, MAESTRO_ID, MaestroSession
from ..core.mailbox import MailboxError
from ..core.scheduler import Scheduler
from . import render
from .prompt import PromptBox, Suggestions
from .schema import AgentCard, SchemaView
from .screens import (
    NEW_CONVERSATION,
    NO_MAESTRO,
    AgentDetailScreen,
    AgentPicker,
    AskScreen,
    ChooseScreen,
    ConfirmScreen,
    DeliveriesScreen,
    DecisionScreen,
    HelpScreen,
    InboxScreen,
    AdoptScreen,
    MaestroPicker,
    PendientesScreen,
    SessionPicker,
    TextScreen,
    TicketScreen,
)

#: the light on the schema's lines is drawn every this many ms, four times a second
PULSE_MS = 250
#: how long one frame of the light lasts (``SchemaView.animate_links`` moves one): each drawing moves the frames that
#: fit since the last one, so that it travels as fast as when every frame was drawn
FRAME_MS = 90
#: value of ``resume`` that means "show me the list and let me choose"
PICK = "?"
#: goes back to F3 from what was opened there; True: on that same item, since nothing was done with it
Back = Callable[[bool], None]

def local_server_up() -> bool:
    """True when a local Ollama server answers; looked up through the module so tests can replace it."""
    from ..adapters import ollama

    return ollama.get_json("/api/version", timeout=1.0) is not None


#: log that collects orq's own notes; it is also the Maestro's conversation
GENERAL = MAESTRO_ID
#: ticket states worth interrupting the user (and telling the Maestro) about
SETTLED = (M.AWAITING_HUMAN, M.ESCALATED, M.FAILED, M.DONE, M.PAUSED_QUOTA)
#: the widgets of the main screen that the timers draw on
REFRESHED = ("#header", "#pendientes", "#fleet", "#tickets", "#detail-title", "#log", "#typing", SchemaView)


def drawing(work):
    """A timer that only draws: it does nothing when there is nothing to draw on (_can_draw). While orq stops its
    agents to leave it goes on drawing, so the person sees them stop. The scheduler's timer is not one of these."""
    @functools.wraps(work)
    def run(app: "OrqApp") -> None:
        if app._can_draw():
            work(app)
    return run


class OrqApp(App[int]):
    TITLE = "orq"
    CSS = """
    #header { height: 5; background: #0b1118; }
    #pendientes { display: none; height: auto; max-height: 10; background: #1c1606; padding: 0 1;
                  border-bottom: solid #d7a000; }
    #pendientes.pending { display: block; }
    #table-view { height: 1fr; }
    Screen.mode-schema #table-view { display: none; }
    Screen.mode-table #schema { display: none; }
    #fleet { height: 12; border-bottom: solid $panel; overflow-x: hidden; }
    #middle { height: 1fr; }
    #tickets { width: 72; border-right: solid $panel; overflow-x: hidden; }
    #detail { width: 1fr; }
    #detail-title { height: 1; background: $boost; }
    #log { height: 1fr; padding: 0 1; }
    #typing { height: 1; color: $text-muted; padding: 0 1; }
    #prompt { border: tall #1b98ac; }
    Screen.zoom #fleet { display: none; }
    Screen.zoom #tickets { display: none; }
    """
    BINDINGS = [
        Binding("f1", "help", "Ayuda"),
        Binding("f2", "pick_maestro", "Maestro"),
        Binding("f3", "inbox", "Te esperan"),
        Binding("f4", "zoom", "Ampliar"),
        Binding("f5", "refresh_quota", "Cuotas"),
        Binding("f6", "toggle_view", "Esquema/Tabla"),
        Binding("f7", "pendientes", "Te toca"),
        Binding("ctrl+k", "stop_agent", "Detener agente", priority=True),
        Binding("escape", "focus_prompt", "Mensaje", show=False),
        Binding("ctrl+q", "request_quit", "Salir", priority=True),
    ]

    def __init__(self, profile: Profile, maestro: MaestroSpec | None = None, no_maestro: bool = False,
                 fresh: bool = False, hub: Hub | None = None, choices: list[ModelChoice] | None = None,
                 view: str | None = None, resume: str | None = None, rc=None) -> None:
        super().__init__()
        self.profile = profile
        #: where the relay is, when this session is also driven from a phone (``orq --rc`` or ``/rc``)
        self._rc_spec = rc
        self.remote = None
        #: conversation to open at start: an id, ``PICK`` to choose from the list, or ``None`` for the last one
        self._resume = resume
        #: "schema" (boxes by ticket) or "table"; the last one used in the project is remembered
        self.orq_view = view or profile.load_session().get("view") or "schema"
        self._maestro_typing = ""
        self._last_notice = ""
        self.hub = hub or Hub(profile)
        self.scheduler = Scheduler(self.hub)
        self.scheduler.watch.maestro = lambda: self.maestro
        from ..core.maestro_permits import attach
        attach(self.hub, lambda: self.maestro)
        self.maestro_spec: MaestroSpec | None = maestro
        self.maestro: MaestroSession | None = None
        self._no_maestro = no_maestro
        self._fresh = fresh
        self._choices = choices
        self.logs: dict[str, deque] = {}
        self.selected = GENERAL
        self.detail_mode = "agent"
        self._shown_ticket: str | None = None
        self._fleet_keys: list[str] = []
        self._fleet_cells: dict[str, list[str]] = {}
        self._ticket_keys: list[str] = []
        self._ticket_stamp: object = None
        self._tickets: dict[str, M.Ticket] = {}
        self._states: dict[str, str] = {}
        self._first_ticket_pass = True
        self._typing = ""
        self._queued_text: str | None = None
        self._jobs: set[asyncio.Task] = set()
        self._quitting = False
        self._gpu_text = ""
        #: (when it was read, this project's week, every project's week), as the CLIs priced it
        self._spend_cache: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._gpu_ticks = 0
        self._gpu_reading = False
        #: ms of the light's movement not yet drawn (``_pulse_links``): a drawing is not a whole number of frames
        self._pulse_ms = 0
        #: «Te toca» (core/pendientes.py): the file as the timer last saw it, so that it is read again only when it
        #: changes, and the note it was last told about (a corrupt file is said once, not every second)
        self._pendientes_stamp: object = False
        self._pendientes: pendientes.Lista = pendientes.Lista()
        self._pendientes_note = ""

    # -- layout ----------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Static(id="header")
        # pinned under the header, outside both views and outside the conversation: no notice or message moves it
        yield Static(id="pendientes", markup=False)
        yield SchemaView(id="schema")
        with Vertical(id="table-view"):
            yield DataTable(id="fleet", cursor_type="row")
            with Horizontal(id="middle"):
                yield DataTable(id="tickets", cursor_type="row")
                with Vertical(id="detail"):
                    yield Static(id="detail-title")
                    yield RichLog(id="log", wrap=True, markup=False, max_lines=5000)
                    yield Static(id="typing")
        panel = Suggestions(id="suggest", markup=False)
        yield panel
        yield PromptBox(self.hub.state_dir / "mensaje.json", self._suggested_tickets, panel, id="prompt",
                        placeholder="Mensaje al Maestro y Enter (Ctrl+J: otra línea).  F1 ayuda · F2 elegir Maestro · F3 te esperan · F7 te toca")
        yield Footer()

    def _suggested_tickets(self) -> list[tuple[str, str]]:
        """The tickets for the message box, the open ones first and the newest of each before."""
        tickets = sorted(self._tickets.values(), key=lambda t: (t.state in M.TERMINAL_STATES, -t.created))
        return [(t.id, t.title) for t in tickets]

    def _main(self, selector, expect_type=None):
        """A widget of the main screen, even while a dialog (adopting a project, a decision) is on top:
        app.query_one looks only at the screen in front, and the periodic refresh would fail."""
        screen = self.screen_stack[0] if self.screen_stack else self.screen
        return screen.query_one(selector, expect_type) if expect_type is not None else screen.query_one(selector)

    def on_mount(self) -> None:
        fleet = self._main("#fleet", DataTable)
        for index, (label, width) in enumerate(render.FLEET_COLUMNS):
            fleet.add_column(label, width=width, key=f"c{index}")
        tickets = self._main("#tickets", DataTable)
        for index, (label, width) in enumerate([("Ticket", 8), ("Estado", 17), ("Qué es · quién lo hace", None)]):
            tickets.add_column(label, width=width, key=f"t{index}")
        self.hub.subscribe(self._on_event)
        self.screen.add_class(f"mode-{self.orq_view}")

        from ..core import kit as K
        if K.should_offer(self.profile):
            found = K.scan(self.profile.root)
            self.push_screen(AdoptScreen(self.profile.name, K.describe(found), K.plan(found, K.offered(found))),
                             self._adopt_answered)
        else:
            self._open_session()
        interrupted = self.scheduler.reconcile()
        if interrupted:
            self.hub.note("Tickets interrumpidos al cerrar la sesión anterior: " + ", ".join(interrupted)
                          + ". Ábrelos con F3 para reanudarlos.")

        if self._rc_spec is not None:
            self._start_remote()
        self.set_interval(1.0, self._refresh_fleet)
        self.set_interval(PULSE_MS / 1000, self._pulse_links)
        self.set_interval(2.0, self._refresh_tickets)
        self.set_interval(1.0, self._refresh_pendientes)
        self.set_interval(1.5, self._tick)
        self.set_interval(180.0, self.action_refresh_quota)
        self.action_refresh_quota()
        self._refresh_fleet()
        self._refresh_tickets()
        self._refresh_pendientes()
        self._show_agent(GENERAL)
        self._main("#prompt", PromptBox).focus()

    def _adopt_answered(self, answer: str | None) -> None:
        from ..config import load_profile
        from ..core import kit as K
        if answer == "all":
            where, detail = K.adopt(self.profile)
            if where == "orq.toml":
                self.push_screen(TextScreen("Añade esto a tu orq.toml", "```toml\n" + detail + "\n```"))
            else:
                fresh = load_profile(self.profile.root)
                # the hub and the scheduler hold this same profile object: update it in place
                for name in ("kit", "extra_tools", "mcp", "locks"):
                    setattr(self.profile, name, getattr(fresh, name))
                self.hub.note(f"Adoptado: orq usa ya los roles, skills, reglas, permisos y notas del proyecto ({detail}).")
        elif answer == "never":
            K.decline(self.profile)
            self.profile.kit.declined = True
            self.hub.note("No volveré a preguntarlo en este proyecto; orq adopt lo hace cuando quieras.")
        self._open_session()

    def _open_session(self) -> None:
        wanted = self._resume if self._resume not in (None, PICK) else None
        if wanted and self.maestro_spec is None and not self._no_maestro:
            self.maestro_spec = self._holder_of(wanted)     # a conversation comes back with the Maestro that held it
        if self.maestro_spec is None and not self._no_maestro:
            # The Maestro of the last session; the profile's default only decides the very first time.
            self.maestro_spec = self._last_maestro() or self.profile.maestro
        if self.maestro_spec is not None:
            self._open_conversation(self.maestro_spec, fresh=self._fresh, conversation=wanted)
            self._fresh = False
        elif self._no_maestro:
            self.hub.note("Sin Maestro. Crea tickets con `orq ticket new` desde otra terminal; aquí verás cómo se ejecutan.")
        else:
            self.call_later(self.action_pick_maestro)
        if self._resume == PICK:
            self.call_later(self.action_sessions)

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)

    def _last_maestro(self) -> MaestroSpec | None:
        label = (self.profile.load_session().get("maestro") or {}).get("label")
        try:
            return MaestroSpec.parse(label) if label else None
        except ValueError:
            return None

    def _holder_of(self, conversation_id: str) -> MaestroSpec | None:
        """The Maestro that last held a conversation."""
        try:
            holder = self.hub.conversations.get(conversation_id).current
        except MailboxError:
            return None
        if holder is None:
            return None
        try:
            return MaestroSpec(engine=holder.engine, model=holder.model, effort=holder.effort)
        except ValueError:
            return None

    # -- events from agents ----------------------------------------------

    def _on_event(self, ev: Ev) -> None:
        key = ev.agent_id if ev.agent_id in self.hub.fleet.agents else GENERAL
        child_number = None
        if ev.parent:
            child_id = self.hub.fleet._children.get((ev.agent_id, ev.parent))
            child = self.hub.fleet.agents.get(child_id) if child_id else None
            child_number = child.number if child else "sub"
        if ev.kind == E.STATUS and ev.data.get("orq") and ev.summary:
            self._last_notice = time.strftime("%H:%M", time.localtime(ev.ts)) + "  " + ev.summary
        if key == GENERAL and not ev.parent:
            if ev.kind == E.TEXT_DELTA:
                self._maestro_typing = (self._maestro_typing + ev.data.get("text", ""))[-600:]
            elif ev.kind in (E.TEXT, E.RESULT, E.TOOL_START, E.USER):
                self._maestro_typing = ""
        if ev.kind == E.TEXT_DELTA:
            if key == self.selected and not ev.parent and self.detail_mode == "agent":
                self._typing = (self._typing + ev.data.get("text", ""))[-400:]
                self._main("#typing", Static).update(Text("escribe: " + shorten(self._typing[-150:], 150), style="italic grey62"))
            return
        if ev.kind in (E.TEXT, E.RESULT, E.TOOL_START) and key == self.selected and not ev.parent and self._typing:
            self._typing = ""
            self._main("#typing", Static).update("")
        lines = render.event_lines(ev, child_number)
        if lines:
            self.logs.setdefault(key, deque(maxlen=1500)).extend(lines)
            if key == self.selected and self.detail_mode == "agent":
                log = self._main("#log", RichLog)
                for item in lines:
                    log.write(item)
            if key == GENERAL:
                conversation = self._main("#maestro-log", RichLog)
                for item in lines:
                    conversation.write(item)
        if ev.kind == E.ERROR and not ev.parent and ev.agent_id != "orq":
            view = self.hub.fleet.agents.get(ev.agent_id)
            self.notify(ev.summary, title=f"Error en {view.role if view else ev.agent_id}", severity="error", timeout=8)
        if ev.kind == E.PERMISSION_ASK:
            view = self.hub.fleet.agents.get(ev.agent_id)
            self.notify(f"{view.role if view else ev.agent_id} espera tu respuesta: {ev.data.get('tool')}. "
                        "F3 para contestar (también desde el teléfono).",
                        title="Permiso pedido", severity="warning", timeout=20)

    # -- periodic refresh ------------------------------------------------

    def _ended(self) -> bool:
        """The app has asked to exit, or no longer runs."""
        return self._exit or not self.is_running

    def _can_draw(self) -> bool:
        """False once the app has ended or the main screen has lost its widgets. A timer can still fire then,
        and a table's notice of its highlighted row still arrive: Textual takes the screens down before it stops the
        app's timers and empties its queue, and query_one raises NoMatches (or ScreenStackError, with no screen left)."""
        if self._ended() or not self.screen_stack:
            return False
        try:
            for selector in REFRESHED:
                self._main(selector)
        except NoMatches:
            return False
        return True

    def _start_remote(self) -> None:
        """Let a paired phone see and drive this same session, through the person's relay."""
        from ..config import load_rc
        from ..rc.link import LinkError
        from ..rc.session import Remote

        if self.remote is not None:
            self.hub.note(f"Control remoto: {self.remote.status()}. `orq rc pair` empareja un teléfono; "
                          f"`orq rc devices` los lista.")
            return
        spec = self._rc_spec or load_rc()
        if not spec.active:
            self.hub.note("Control remoto: falta [rc] url y token en la configuración de orq (ver `orq rc status`).")
            return
        try:
            self.remote = Remote(_RemoteHost(self), spec)
            self.remote.start()
        except LinkError as exc:
            self.remote = None
            self.hub.note(f"Control remoto: {exc}.")
            return
        self.hub.note(f"Control remoto activado hacia {spec.url}. `orq rc pair`, desde otra terminal, empareja un teléfono.")

    def _tick(self) -> None:
        # never by the widgets: this is what launches tickets and integrations
        if self._quitting or self._ended():
            return
        try:
            self.scheduler.tick()
        except Exception as exc:   # one bad ticket must not stop the queue
            self.hub.note(f"Error al planificar: {exc}")
        if self.remote is not None:
            try:
                self.remote.tick()
            except Exception as exc:
                self.hub.note(f"Control remoto: {exc}")
        self._gpu_ticks += 1
        if self._gpu_ticks % 4 == 1 and not self._gpu_reading:
            self._spawn(self._read_gpu())

    async def _read_gpu(self) -> None:
        """Who holds the graphics card, read off the main loop: nvidia-smi and the process list are slow."""
        self._gpu_reading = True
        try:
            from ..core import gpu

            def read() -> str:
                self.hub.gpu_watch()
                return render.gpu_summary(gpu.state(), self.hub.gpu_holder)
            self._gpu_text = await asyncio.to_thread(read)
        except Exception:
            self._gpu_text = ""
        finally:
            self._gpu_reading = False

    @drawing
    def _refresh_fleet(self) -> None:
        now = time.time()
        stall = self.profile.limits.stall_minutes * 60
        self.hub.fleet.prune()
        views = self.hub.fleet.ordered()
        keys = [v.agent_id for v in views]
        table = self._main("#fleet", DataTable)
        fixed = sum(width + 2 for _, width in render.FLEET_COLUMNS if width)
        room = max(24, self.size.width - fixed - 4)
        rows = {v.agent_id: render.fleet_row(v, now, stall, room) for v in views}
        if keys != self._fleet_keys:
            table.clear()
            for agent_id in keys:
                table.add_row(*rows[agent_id], key=agent_id)
            self._fleet_keys = keys
            if self.selected in keys and table.has_focus:
                table.move_cursor(row=keys.index(self.selected))
        else:
            last = len(render.FLEET_COLUMNS) - 1
            for agent_id in keys:
                old = self._fleet_cells.get(agent_id)
                for index, cell in enumerate(rows[agent_id]):
                    if old is None or old[index] != cell.plain + str(cell.style):
                        table.update_cell(agent_id, f"c{index}", cell, update_width=index == last)
        self._fleet_cells = {k: [c.plain + str(c.style) for c in cells] for k, cells in rows.items()}

        waiting = len(self.hub.decisions.pending()) + sum(
            1 for t in self._tickets.values() if render.needs_person(t) or self._other_lab(t))
        open_tickets = sum(1 for t in self._tickets.values() if t.state not in M.TERMINAL_STATES)
        self._main("#header", Static).update(render.header_text(
            self.profile.name, self.maestro_spec, self.hub.quota, live=len(self.hub.fleet.live()),
            open_tickets=open_tickets, waiting=waiting, clock=time.strftime("%H:%M:%S"), tick=int(now),
            notice=self._last_notice, gpu_text=self._gpu_text, spend=self._spend(now),
            conversation=self.maestro.conversation.id if self.maestro is not None else "",
            context=self.maestro.context() if self.maestro is not None else (0, 0)))
        self._watch_context()
        if self.detail_mode == "agent":
            self._main("#detail-title", Static).update(render.agent_title(self.hub.fleet.agents.get(self.selected), now))
        if self.orq_view == "schema":
            self._sync_schema()
        self._write_fleet_file(views, now, stall)

    @drawing
    def _pulse_links(self) -> None:
        """Move the light along the lines of the schema, only while it is on screen and an agent is at work."""
        if self.orq_view == "schema" and len(self.screen_stack) == 1 and self.hub.fleet.live():
            schema = self._main(SchemaView)
            frames, self._pulse_ms = divmod(self._pulse_ms + PULSE_MS, FRAME_MS)
            schema._frame += frames - 1             # the last one is moved, and drawn, by ``animate_links``
            schema.animate_links()

    def _sync_schema(self) -> None:
        talk = ""
        if self.maestro is not None:
            conversation = self.maestro.conversation
            talk = conversation.id + (f" «{shorten(conversation.title, 40)}»" if conversation.title else "")
        self._main(SchemaView).sync(
            tickets=list(self._tickets.values()), fleet=self.hub.fleet, spec=self.maestro_spec, maestro_id=MAESTRO_ID,
            typing=self._maestro_typing, stall_s=self.profile.limits.stall_minutes * 60, conversation=talk)

    def _spend(self, now: float) -> tuple[float, float]:
        """The last seven days of this project and of everything, read again every half minute."""
        if now - self._spend_cache[0] > 30:
            week = time.time() - 7 * 86400
            usage = self.hub.usage
            self._spend_cache = (now, usage.spent(week, self.profile.name), usage.spent(week))
        return self._spend_cache[1], self._spend_cache[2]

    def _watch_context(self) -> None:
        """Say so, once, when the Maestro's context is getting large."""
        if self.maestro is None:
            return
        notice = self.maestro.context_notice()
        if notice:
            self.hub.note(notice)
            self.notify(notice, title="Contexto del Maestro", severity="warning", timeout=12)

    def _write_fleet_file(self, views, now: float, stall: float) -> None:
        """Snapshot for ``orq status`` run from another terminal (or by the Maestro)."""
        if int(now) % 2:
            return
        agents = [{
            "number": v.number, "badge": badge(v.lab) if v.engine != "-" else " - ", "role": v.role,
            "model": v.model + (f" {v.effort}" if v.effort else ""), "ticket": v.ticket_id,
            "state": v.shown_state(now, stall), "activity": shorten(v.shown_activity, 80),
        } for v in views if v.live or (v.ended and now - v.ended < 300) or v.conversation]
        from ..rc.session import write_fleet
        write_fleet(self.hub.state_dir, agents, now)

    @drawing
    def _refresh_tickets(self) -> None:
        waits = {k: w.text for k, w in locks.ticket_waits(self.profile.name).items()}
        stamps = (self.hub.mailbox.mtimes(), waits)
        if stamps == self._ticket_stamp and not self._first_ticket_pass:
            return
        self._ticket_stamp = stamps
        tickets = despues.annotate(self.hub.profile, self.hub.mailbox, self.hub.mailbox.list())
        self._tickets = {t.id: t for t in tickets}
        shown = [t for t in tickets if t.state != M.CANCELLED]
        shown.sort(key=lambda t: (t.state in (M.DONE,), -t.created))
        keys = [t.id for t in shown]
        table = self._main("#tickets", DataTable)
        focused_key = self._shown_ticket
        table.clear()
        for ticket in shown:
            table.add_row(*render.ticket_row(ticket, waits.get(ticket.id, "")), key=ticket.id, height=2)
        self._ticket_keys = keys
        if table.has_focus and focused_key in keys:
            table.move_cursor(row=keys.index(focused_key))
        if self.detail_mode == "ticket" and self._shown_ticket in self._tickets:
            self._show_ticket(self._shown_ticket)
        for ticket in tickets:
            before = self._states.get(ticket.id)
            self._states[ticket.id] = ticket.state
            if self._first_ticket_pass or before == ticket.state:
                continue
            if ticket.state in SETTLED:
                self._ticket_settled(ticket)
        self._first_ticket_pass = False

    @drawing
    def _refresh_pendientes(self) -> None:
        """The panel «Te toca»: shown while the list has steps still to do. The file is looked at every second but
        read only when it changed, so what the Maestro puts from its terminal (or the person marks with
        ``orq pendientes``) appears without restarting. It only draws: nothing here launches work."""
        state = self.hub.state_dir
        stamp = pendientes.stamp(state)
        if stamp == self._pendientes_stamp:
            return
        self._pendientes_stamp = stamp
        lista = pendientes.load(state)
        self._pendientes = lista
        panel = self._main("#pendientes", Static)
        if lista.pending():
            panel.update(render.pendientes_panel(lista))
            panel.add_class("pending")
        else:
            panel.update("")
            panel.remove_class("pending")
        if lista.note != self._pendientes_note:
            self._pendientes_note = lista.note
            if lista.note:
                self.hub.note(lista.note[:1].upper() + lista.note[1:] + ".")

    def pendientes_changed(self) -> None:
        """Something marked a step from inside the interface: draw it now instead of at the next second."""
        self._pendientes_stamp = False
        self._refresh_pendientes()

    def action_pendientes(self) -> None:
        if not self._pendientes.steps and not self._pendientes.note:
            self.notify("No hay nada pendiente para ti.", timeout=4)
            return
        self.push_screen(PendientesScreen(self.hub.state_dir), self._pendientes_closed)

    def _pendientes_closed(self, result) -> None:
        """A step that names a ticket (T-NNN) or a decision (D-NNN) opens it, as F3 does."""
        if not result:
            return
        _, item = result
        if item.startswith("T-"):
            try:
                self.hub.mailbox.get(item)
            except MailboxError:
                self.notify(f"No existe el ticket {item}.", severity="warning", markup=False, timeout=6)
                return
            self._open_ticket(item)
            return
        try:
            decision = self.hub.decisions.get(item)
        except MailboxError:
            self.notify(f"No existe la decisión {item}.", severity="warning", markup=False, timeout=6)
            return
        if decision.state != "asked":
            self.notify(f"{item} ya está contestada: {decision.answer}", markup=False, timeout=6)
            return
        self._inbox_picked(("decision", item))

    def _ticket_settled(self, ticket: M.Ticket) -> None:
        note = ticket.last_note
        severity = "error" if ticket.state == M.FAILED else ("warning" if ticket.state != M.DONE else "information")
        self.notify(f"{ticket.title}\n{note}", title=f"{ticket.id}: {ticket.state_label()}", severity=severity, timeout=10)
        self.bell()
        self.hub.avisos.ticket_settled(ticket)

    # -- detail pane -----------------------------------------------------

    def _show_agent(self, agent_id: str) -> None:
        view = self.hub.fleet.agents.get(agent_id)
        if view is not None and view.parent_id:
            agent_id = view.parent_id      # a subagent's activity lives in its parent's log
        self.selected = agent_id
        self.detail_mode = "agent"
        self._shown_ticket = None
        self._typing = ""
        self._main("#typing", Static).update("")
        log = self._main("#log", RichLog)
        log.clear()
        for item in self.logs.get(agent_id, ()):
            log.write(item)
        self._main("#detail-title", Static).update(render.agent_title(self.hub.fleet.agents.get(agent_id), time.time()))

    def _show_ticket(self, ticket_id: str) -> None:
        ticket = self._tickets.get(ticket_id)
        if ticket is None:
            return
        self.detail_mode = "ticket"
        self._shown_ticket = ticket_id
        self._main("#typing", Static).update("")
        self._main("#detail-title", Static).update(Text(f" Ticket {ticket_id} · Enter para abrirlo", style="bold"))
        log = self._main("#log", RichLog)
        log.clear()
        for item in render.ticket_card(ticket):
            log.write(item)

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        """Moving into a table shows the row under its cursor, without waiting for an arrow key."""
        widget = event.widget
        if not isinstance(widget, DataTable) or not widget.row_count or not self._can_draw():
            return
        try:
            key = widget.coordinate_to_cell_key(widget.cursor_coordinate).row_key.value
        except Exception:
            return
        if not key:
            return
        if widget.id == "fleet":
            self._show_agent(key)
        elif widget.id == "tickets":
            self._show_ticket(key)

    @on(DataTable.RowHighlighted, "#fleet")
    def _fleet_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if self._can_draw() and self._main("#fleet", DataTable).has_focus and event.row_key and event.row_key.value:
            if event.row_key.value != self.selected or self.detail_mode != "agent":
                self._show_agent(event.row_key.value)

    @on(DataTable.RowHighlighted, "#tickets")
    def _ticket_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if self._can_draw() and self._main("#tickets", DataTable).has_focus and event.row_key and event.row_key.value:
            if event.row_key.value != self._shown_ticket:
                self._show_ticket(event.row_key.value)

    @on(DataTable.RowSelected, "#tickets")
    def _ticket_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key and event.row_key.value:
            self._open_ticket(event.row_key.value)

    # -- talking to the Maestro ------------------------------------------

    @on(PromptBox.Submitted, "#prompt")
    def _submitted(self, event: PromptBox.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return
        if text.startswith("/"):
            self._command(text)
            return
        if self.maestro is None:
            self._queued_text = text
            self.notify("Elige primero quién será el Maestro.", timeout=4)
            self.action_pick_maestro()
            return
        if self.selected != GENERAL or self.detail_mode != "agent":
            self._show_agent(GENERAL)
        self._spawn(self._send_to_maestro(text))

    async def _send_to_maestro(self, text: str) -> None:
        if self.maestro is None:
            return
        try:
            await self.maestro.send(text)
        except LaunchRefused as exc:
            self.notify(str(exc), title="El Maestro no arrancó", severity="error", timeout=10)
            self.hub.note(f"El Maestro no arrancó: {exc}")

    def _command(self, text: str) -> None:
        name = text[1:].split()[0].lower() if len(text) > 1 else ""
        rest = text[1 + len(name):].strip()
        from ..core import slash

        if slash.parse(text)[0] is not None:
            # /plan and /goal are the Maestro's (core/slash.py): they go to it as a message
            if self.maestro is None:
                self.notify("Elige primero quién será el Maestro.", timeout=4)
                self.action_pick_maestro()
                return
            if self.selected != GENERAL or self.detail_mode != "agent":
                self._show_agent(GENERAL)
            self._spawn(self._send_to_maestro(text))
        elif name in ("maestro", "m", "model", "modelo"):
            self.action_pick_maestro()
        elif name in ("nuevo", "nueva", "new", "clear", "limpiar"):
            self.action_new_conversation()
        elif name in ("sesiones", "sesion", "sesión", "retomar", "resume", "historial", "sessions", "continuar"):
            self.action_sessions()
        elif name in ("compactar", "compact", "resumir"):
            self.action_compact()
        elif name in ("contexto", "context", "ctx"):
            self.action_context()
        elif name in ("memoria", "memory", "recordar"):
            self.action_memory(rest)
        elif name == "init":
            if self.maestro is None:
                self.notify("Elige primero quién será el Maestro (F2).", timeout=4)
            else:
                self._show_agent(GENERAL)
                self._spawn(self._send_to_maestro(INIT_PROMPT))
        elif name in ("renombrar", "rename", "titulo", "título"):
            if self.maestro is not None and rest:
                self.maestro.conversation.title = shorten(rest, 80)
                self.hub.conversations.save(self.maestro.conversation)
                self.hub.note(f"{self.maestro.conversation.id} ahora se llama «{self.maestro.conversation.title}».")
            else:
                self.notify("Uso: /renombrar <título>", timeout=4)
        elif name in ("parar", "stop"):
            if self.maestro is not None:
                self._spawn(self.maestro.interrupt())
                self.hub.note("Turno del Maestro detenido. Tu próximo mensaje continúa la conversación.")
        elif name in ("cuota", "quota"):
            self.action_refresh_quota()
        elif name in ("rc", "remoto", "telefono", "teléfono"):
            self._start_remote()
        elif name in ("ayuda", "help", "?"):
            self.action_help()
        elif name in ("salir", "quit", "exit"):
            self.action_request_quit()
        else:
            self.notify(f"No conozco la orden {text}. Prueba /ayuda.", severity="warning")

    # -- conversations ---------------------------------------------------

    def _set_maestro(self, spec: MaestroSpec | None) -> None:
        """The person chose a Maestro: open the conversation with it, or hand the open one over to it."""
        if spec is None:
            old, self.maestro = self.maestro, None
            if old is not None:
                old.detach()
                self._spawn(old.close())
            self.maestro_spec = None
            self.hub.note("Sin Maestro.")
            return
        if self.maestro is None:
            self._open_conversation(spec, fresh=self._fresh)
            self._fresh = False
            return
        if spec.label() == self.maestro.spec.label():
            return
        self.maestro_spec = spec
        pending, self._queued_text = self._queued_text, None
        self._spawn(self._hand_to(spec, pending))

    async def _hand_to(self, spec: MaestroSpec, then: str | None = None) -> None:
        """Give the open conversation to another Maestro and, once that is done, deliver what was waiting."""
        session = self.maestro
        if session is None:
            return
        try:
            how = await session.switch(spec)
        except Exception as exc:        # the change must never leave the interface without a Maestro
            how = f"El cambio a {spec.label()} no se completó ({exc}); se hará con tu próximo mensaje"
        self.hub.emit(Ev(E.STATUS, how[:1].upper() + how[1:].rstrip(".") + ".",
                         {"orq": True, "maestro_label": spec.label(), "resumed": True}, agent_id="orq"))
        self._refresh_fleet()
        if then:
            self._show_agent(GENERAL)
            await self._send_to_maestro(then)

    def _open_conversation(self, spec: MaestroSpec, *, fresh: bool = False, conversation: str | None = None) -> None:
        """Put a conversation on screen: a new one, the project's last one, or one picked from the list."""
        old = self.maestro
        try:
            session = MaestroSession(self.hub, spec, resume=not fresh, conversation=conversation)
        except MailboxError as exc:
            self.notify(str(exc), title="No se pudo abrir la conversación", severity="error", timeout=8)
            return
        if old is not None:
            old.detach()
            self._spawn(old.close())
        self.maestro, self.maestro_spec = session, spec
        session.remember()
        talk = session.conversation
        self._show_conversation()
        name = talk.id + (f" «{shorten(talk.title, 50)}»" if talk.title else "")
        if not session.resumed:
            tail = f"conversación nueva ({talk.id})"
        elif talk.label() != spec.label():
            tail = f"continúa la conversación {name}, que llevaba {talk.label()}"
        else:
            tail = f"continúa la conversación {name}"
        # This line is also what tells an older orq where each conversation begins in the event log.
        self.hub.emit(Ev(E.STATUS, f"Maestro: {spec.label()} · {tail}. /sesiones lista las demás; /nuevo empieza otra.",
                         {"orq": True, "maestro_label": spec.label(), "resumed": session.resumed}, agent_id="orq"))
        self._refresh_fleet()

    def _show_conversation(self, limit: int = 80) -> None:
        """Clear the Maestro's log and write back what the open conversation already said."""
        buffer = self.logs.setdefault(GENERAL, deque(maxlen=1500))
        buffer.clear()
        self._maestro_typing = ""
        if self.maestro is not None:
            talk = self.maestro.conversation
            lines: list = []
            for ev in self.hub.conversations.events(talk.id, limit=limit):
                if ev.kind != E.STATUS:
                    ev.agent_id = MAESTRO_ID
                lines.extend(render.event_lines(ev))
            if lines:
                buffer.append(Text(f"— {talk.id}: lo anterior de esta conversación —", style="grey50"))
                buffer.extend(lines)
        conversation = self._main("#maestro-log", RichLog)
        conversation.clear()
        for item in buffer:
            conversation.write(item)
        if self.selected == GENERAL and self.detail_mode == "agent":
            log = self._main("#log", RichLog)
            log.clear()
            for item in buffer:
                log.write(item)

    def _maestro_is_free(self) -> bool:
        if self.maestro is not None and self.maestro.busy:
            self.notify("El Maestro está trabajando. Espera a que termine el turno o córtalo con /parar.", timeout=5)
            return False
        return True

    def action_new_conversation(self) -> None:
        if self.maestro_spec is None:
            self.action_pick_maestro()
            return
        if self._maestro_is_free():
            self._open_conversation(self.maestro_spec, fresh=True)

    def action_sessions(self) -> None:
        current = self.maestro.conversation.id if self.maestro is not None else None
        self.push_screen(SessionPicker(self.hub.conversations.list(), current), self._session_picked)

    def _session_picked(self, picked: str | None) -> None:
        if not picked or (self.maestro is not None and picked == self.maestro.conversation.id):
            return
        if picked == NEW_CONVERSATION:
            self.action_new_conversation()
            return
        if not self._maestro_is_free():
            return
        spec = self._holder_of(picked) or self.maestro_spec
        if spec is None:
            self.notify("Esa conversación no dice quién la llevaba. Elige un Maestro con F2 y vuelve a abrirla.", timeout=6)
            return
        self._open_conversation(spec, conversation=picked)

    def action_compact(self) -> None:
        session = self.maestro
        if session is None:
            self.notify("No hay ninguna conversación abierta.", timeout=4)
            return

        async def go() -> None:
            try:
                done = await session.compact()
            except Exception as exc:
                done = f"No se pudo compactar: {exc}"
            self.hub.note(done)

        self._spawn(go())

    def action_context(self) -> None:
        if self.maestro is None:
            self.notify("No hay ninguna conversación abierta.", timeout=4)
            return
        talk = self.maestro.conversation
        tokens, window = self.maestro.context()
        lines = [f"# {talk.id} · {talk.shown_title()}", ""]
        if tokens:
            share = (f", el {tokens / window:.0%} de su ventana de {fmt_tokens(window)}" if window
                     else " (este motor no informa del tamaño de su ventana)")
            lines.append(f"**Contexto ahora:** {fmt_tokens(tokens)} tokens en la última llamada{share}.")
        else:
            lines.append("**Contexto ahora:** sin medir todavía; se conoce tras la primera respuesta.")
        lines += ["", f"**Mensajes tuyos:** {talk.messages}", "", "**Tramos** (cada uno es una sesión del CLI):", ""]
        origin = {"nueva": "inicio", "relevo": "relevo desde otro motor", "compacta": "sesión limpia tras compactar"}
        for index, stretch in enumerate(talk.stretches, start=1):
            when = time.strftime("%d-%m %H:%M", time.localtime(stretch.started))
            lines.append(f"{index}. {when} · {stretch.label()} · {origin.get(stretch.origin, stretch.origin)}"
                         f" · sesión {(stretch.session_id or 'sin abrir')[:8]}")
        if talk.handoff:
            lines += ["", f"**Último resumen de relevo** (de {talk.handoff_from}):", "", talk.handoff]
        lines += ["", "`/compactar` resume y sigue en una sesión limpia · `/nuevo` empieza otra conversación · "
                      "`/sesiones` vuelve a una anterior."]
        self.push_screen(TextScreen("Contexto de la conversación", "\n".join(lines)))

    def action_memory(self, fact: str = "") -> None:
        if fact:
            number, new = memory.add(self.profile, fact)
            self.hub.note(f"Memoria del proyecto: hecho {number} {'guardado' if new else 'ya estaba'}. "
                          f"El Maestro lo verá al empezar la próxima conversación o tras /compactar.")
            return
        facts = memory.entries(self.profile)
        body = "\n".join(f"{index}. {item}" for index, item in enumerate(facts, start=1)) if facts else (
            "Todavía no hay nada guardado.\n\n`/init` pide al Maestro que explore el proyecto y la llene; "
            "`/memoria <hecho>` añade uno tú mismo.")
        self.push_screen(TextScreen(
            f"Memoria del proyecto {self.profile.name}", body,
            hint=f"{self.profile.memory_path()}  ·  /memoria <hecho> añade · orq memory rm <n> quita · Esc cierra"))

    # -- actions ---------------------------------------------------------

    def action_focus_prompt(self) -> None:
        self._main("#prompt", PromptBox).focus()
        if self.detail_mode == "ticket":
            self._show_agent(self.selected)

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_zoom(self) -> None:
        """Make the main text bigger: the Maestro's conversation in the schema, the log in the table."""
        if self.orq_view == "schema":
            schema = self._main(SchemaView)
            if schema.toggle_maestro():
                self._main("#maestro-log", RichLog).scroll_end(animate=False)
            self._sync_schema()
        else:
            self.screen.toggle_class("zoom")

    def action_toggle_view(self) -> None:
        self.screen.remove_class(f"mode-{self.orq_view}")
        self.orq_view = "table" if self.orq_view == "schema" else "schema"
        self.screen.add_class(f"mode-{self.orq_view}")
        self.profile.save_session(view=self.orq_view)
        self._main("#prompt", PromptBox).focus()
        if self.orq_view == "schema":
            self._sync_schema()
        else:
            self._show_agent(self.selected)

    def open_agent(self, agent_id: str) -> None:
        view = self.hub.fleet.agents.get(agent_id)
        if view is not None and view.parent_id:
            agent_id = view.parent_id
        self.push_screen(AgentDetailScreen(self.hub.fleet, self.logs, agent_id))

    def open_ticket(self, ticket_id: str) -> None:
        self._open_ticket(ticket_id)

    def action_refresh_quota(self) -> None:
        if self._ended():           # it draws on no widget of its own
            return

        async def go() -> None:
            await self.hub.refresh_agy_quota()
            if await asyncio.to_thread(local_server_up):
                self.hub.quota.has_local()
        self._spawn(go())

    def action_pick_maestro(self) -> None:
        async def go() -> None:
            choices = self._choices if self._choices is not None else await all_choices()
            self._choices = choices
            self.push_screen(MaestroPicker(choices, self.hub.quota, self.maestro_spec, self.profile.confirm_models),
                             self._maestro_picked)
        self._spawn(go())

    def _maestro_picked(self, result) -> None:
        if result is None:
            self._queued_text = None
            return
        if result == NO_MAESTRO:
            self._queued_text = None
            self._set_maestro(None)
            return
        spec: MaestroSpec = result

        def apply(confirmed: bool | None = True) -> None:
            if not confirmed:
                self._queued_text = None
                return
            # With a conversation open, this hands it over and delivers whatever was waiting once that is done.
            self._set_maestro(spec)
            pending, self._queued_text = self._queued_text, None
            if pending:
                self._show_agent(GENERAL)
                self._spawn(self._send_to_maestro(pending))

        if spec.model in self.profile.confirm_models:
            overage = self.hub.quota.overage.get("status") or "sin datos"
            self.push_screen(ConfirmScreen(
                f"{spec.model} puede facturar créditos de uso en modo no interactivo, según el plan.\n"
                f"Estado del excedente en tu cuenta: {overage}. orq detiene los lanzamientos si cambia.\n"
                f"¿Usar {spec.label()} como Maestro?", yes=f"Sí, usar {spec.model}", no="No, elegir otro"), apply)
        else:
            apply(True)

    def _other_lab(self, ticket: M.Ticket) -> str:
        """The phone's other reason to be waiting for the person (rc/bridge.py ``_quota_alt``): with the automatic mode
        off, a ticket paused for days that another laboratory could take. "" when it is not one."""
        from ..core.autopilot import autopilot
        from ..core.reassign import quota_suggestion

        if ticket.state != M.PAUSED_QUOTA or autopilot(self.hub):
            return ""
        found = quota_suggestion(ticket, self.profile, self.hub.quota)
        return str(found.waiting_for().get("label") or "") if found is not None else ""

    def action_inbox(self) -> None:
        self._show_inbox()

    def _show_inbox(self, at: str = "", after: list[str] | None = None) -> None:
        """F3. ``at``: the item to start on. ``after``: coming back from one, those that followed it when it was
        opened: it starts on the first that is still there, and with nothing left it does not open again."""
        labels: dict[str, str] = {}
        tickets = []
        for ticket in self.hub.mailbox.list():
            label = self._other_lab(ticket)
            if label:
                labels[ticket.id] = label
            if label or render.needs_person(ticket):
                tickets.append(ticket)
        screen = InboxScreen(self.hub.decisions.pending(), tickets, labels=labels)
        keys = screen.keys()
        if after is not None:
            if not keys:
                self.notify("No te espera nada más.", timeout=4)
                return
            at = next((k for k in after if k in keys), keys[-1])
        screen.at = at

        def picked(result) -> None:
            if not result:
                return
            here = ":".join(result)

            def back(stay: bool = False) -> None:
                """To the list again: on the next item, or on this same one (``stay``: nothing was done with it)."""
                if stay and here in keys:
                    self._show_inbox(after=[here, *keys[keys.index(here) + 1:]])
                else:
                    self._show_inbox(after=keys[keys.index(here) + 1:])

            self._inbox_picked(result, back)

        self.push_screen(screen, picked)

    def _back_later(self, back: Back | None, stay: bool = False) -> None:
        """``back`` once some work ended, unless the person opened something else meanwhile."""
        if back is not None and self._can_draw() and len(self.screen_stack) == 1:
            back(stay)

    def _inbox_picked(self, result, back: Back | None = None) -> None:
        """Open a decision or a ticket. ``back``: how to go back to the list it was picked from, if it was."""
        if not result:
            return
        kind, item_id = result
        if kind == "ticket":
            self._open_ticket(item_id, back)
            return
        try:
            decision = self.hub.decisions.get(item_id)
        except MailboxError:
            return

        def answered(answer: str | None) -> None:
            if not answer:
                return
            # as with a ticket's dialog: answering is the person's, whoever opened this interface
            refused = acciones.refused_to(acciones.caller_here(self.profile, self.hub.mailbox.list()))
            if refused:
                self._say(refused, severity="error")
                return
            decision.answer, decision.state = answer, "answered"
            self.hub.decisions.save(decision)
            self.hub.note(f"Decisión {decision.id} contestada: {answer}")
            self.hub.avisos.decision_answered(decision, answer)
            if back is not None:
                back(False)

        self.push_screen(DecisionScreen(decision), answered)

    def _open_ticket(self, ticket_id: str, back: Back | None = None) -> None:
        """A ticket's dialog. ``back``: how to go back to F3, when it was opened from there: after doing something
        with it, not on Esc, which leaves."""
        try:
            ticket = self.hub.mailbox.get(ticket_id)
        except MailboxError:
            return
        despues.annotate(self.profile, self.hub.mailbox, [ticket])

        def acted(action: str | None) -> None:
            if not action:
                return
            if action == "deliveries":
                # once read, the ticket again: what comes next is deciding on it
                self.push_screen(DeliveriesScreen(ticket_id, self.hub.state_dir),
                                 lambda _: self._open_ticket(ticket_id, back))
                return
            # everything from here on changes something: only the person may
            refused = acciones.refused_to(acciones.caller_here(self.profile, self.hub.mailbox.list()))
            if refused:
                self._say(refused, severity="error")
                return
            if action == "integrate_all":
                self._integrate_all(back)
                return
            if action == "integrate":
                def confirmed(yes: bool | None) -> None:
                    if yes:
                        self._spawn(self._request_integration(ticket_id, back))
                    elif yes is False and back is not None:
                        back(True)

                self._spawn(self._ask_integrate(ticket_id, confirmed))
                return
            if action == "approve":
                self._spawn(self._approve(ticket_id, back))
                return
            if action in ("reassign", "budget", acciones.NOTE, acciones.RESOLVE, acciones.GATES):
                self._ticket_more(action, ticket_id, back)
                return
            target = {"requeue": M.QUEUED, "cancel": M.CANCELLED}[action]
            try:
                self.hub.mailbox.transition(ticket_id, target, {"requeue": "devuelto a la cola",
                                                                "cancel": "cancelado por la persona"}[action], by="humano")
            except MailboxError as exc:
                self.notify(str(exc), severity="error", markup=False)
                if back is not None:
                    back(True)
                return
            self._person_moved(ticket_id, target)
            if back is not None:
                back(False)

        from ..core import deliveries, lote
        self.push_screen(TicketScreen(ticket, delivered=len(deliveries.files_of(self.hub.state_dir, ticket_id)),
                                      waiting=lote.count(self.profile, self.hub.mailbox.list())), acted)

    def _ticket_more(self, action: str, ticket_id: str, back: Back | None) -> None:
        """The dialog's actions that ask something first. Each does what its ``orq ticket`` command does, with its
        checks (core/acciones.py). Those that leave the ticket where it was, and Esc, go back to its dialog."""
        box = self.hub.mailbox
        try:
            ticket = box.get(ticket_id)
        except MailboxError as exc:
            self._say(str(exc), severity="error")
            return

        def again() -> None:
            self._open_ticket(ticket_id, back)

        def moved() -> None:
            self._person_moved(ticket_id, box.get(ticket_id).state)
            if back is not None:
                back(False)

        def attempt(work: Callable[[], str], then: Callable[[], None]) -> None:
            try:
                said = work()
            except MailboxError as exc:
                self._say(str(exc), severity="error")
                again()
                return
            if said:
                self._say(said, severity="information")
            then()

        if action == acciones.NOTE:
            def noted(text: str | None) -> None:
                if text is None:
                    again()
                    return

                def leave() -> str:
                    warning = acciones.leave_note(self.profile, box, ticket_id, text)
                    return f"Nota para {ticket_id}: su autor la lee al acabar su turno, o al volver a la cola. {warning}".strip()

                attempt(leave, again)

            self.push_screen(AskScreen(f"Nota para el autor de {ticket_id}", placeholder="Qué debe saber o cambiar",
                                       lines=True), noted)
        elif action == "budget":
            from ..core import presupuesto

            def raised(text: str | None) -> None:
                if text is None:
                    again()
                    return
                attempt(lambda: acciones.raise_budget(box, self.profile, ticket_id, text.replace("$", "").replace(",", ".")),
                        moved)

            self.push_screen(AskScreen(f"Subir el presupuesto de {ticket_id}",
                                       presupuesto.show(ticket, self.profile.limits), "Presupuesto nuevo, en dólares"),
                             raised)
        elif action == acciones.RESOLVE:
            self._resolve_finding(ticket, attempt, again)
        elif action == acciones.GATES:
            self._spawn(self._repeat_gates(ticket_id, back))
        else:
            self._ask_reassign(ticket, again, back)

    def _resolve_finding(self, ticket: M.Ticket, attempt, again) -> None:
        from ..core import review

        def why_for(n: int) -> None:
            def reasoned(why: str | None) -> None:
                if why is None:
                    again()
                    return

                def resolve() -> str:
                    item = acciones.resolve(self.hub.mailbox, ticket.id, n, why)
                    now = self.hub.mailbox.get(ticket.id)
                    left = [str(i.get("n")) for v in review.round_verdicts(now.verdicts) for i in review.blocking(v)]
                    return f"{ticket.id}: hallazgo {item['n']} dado por resuelto. " + (
                        f"Siguen bloqueando: {', '.join(left)}." if left else "Ya no queda ninguno que bloquee la integración.")

                attempt(resolve, again)

            self.push_screen(AskScreen(f"Dar por resuelto el hallazgo {n} de {ticket.id}", labels[str(n)],
                                       "Por qué no hace falta arreglarlo, con algo que otro pueda comprobar"), reasoned)

        labels = {str(i["n"]): f"{i['n']}. {i.get('severity')} · {i.get('file') or 'sin archivo'}"
                               + (f":{i['line']}" if i.get("line") else "") + f" · {i.get('problem') or ''}"
                  for i in acciones.open_findings(ticket)}
        self.push_screen(ChooseScreen(f"¿Qué hallazgo de {ticket.id} das por resuelto?", list(labels.items())),
                         lambda n: why_for(int(n)) if n else again())

    async def _repeat_gates(self, ticket_id: str, back: Back | None) -> None:
        """The same as `orq ticket compuertas` (core/compuertas.py). It asks git: out of the interface's thread."""
        from ..core import caller, compuertas
        from ..core.scheduler import claimed_elsewhere

        mine = set(self.scheduler.active)
        try:
            said = await asyncio.to_thread(lambda: compuertas.request(
                self.profile, self.hub.mailbox, ticket_id, caller=caller.PERSON, by=caller.PERSON,
                busy=mine | claimed_elsewhere(self.profile.state_dir)))
        except MailboxError as exc:
            self._say(str(exc), severity="error")
            self._back_later(back, stay=True)
            return
        self.hub.note(said)
        self._person_moved(ticket_id, self.hub.mailbox.get(ticket_id).state)
        self._back_later(back)

    def _ask_reassign(self, ticket: M.Ticket, again: Callable[[], None], back: Back | None) -> None:
        """Whose engine, which one and why; then `orq ticket reasignar` (core/reassign.py)."""
        reviewers = ", ".join(r.label() for r in ticket.reviews) or "ninguno"
        words = {"author": f"El autor (ahora: {ticket.author.label() if ticket.author else 'nadie'})",
                 "reviewer": f"El revisor (ahora: {reviewers})"
                             + ("; el que elijas sustituye a todos" if len(ticket.reviews) > 1 else "")}

        def pick(role: str | None) -> None:
            if role is None:
                again()
                return
            now = ticket.author if role == "author" else next(iter(ticket.reviews), None)
            spec = MaestroSpec(engine=now.engine, model=now.model, effort=now.effort) if now is not None else None
            what = "autor" if role == "author" else "revisor"

            def chosen(new: MaestroSpec | None) -> None:
                if new is None:
                    again()
                    return
                self.push_screen(
                    AskScreen(f"{ticket.id}: nuevo {what}, {new.label()}", placeholder="Motivo (opcional)", optional=True),
                    lambda why: again() if why is None else self._spawn(self._reassign(ticket.id, role, new, why, back)))

            async def show() -> None:
                if self._choices is None:
                    self._choices = await all_choices()
                self.push_screen(AgentPicker(f"Elige el {what} de {ticket.id}", self._choices, self.hub.quota, spec,
                                             self.profile.confirm_models), chosen)

            self._spawn(show())

        self.push_screen(ChooseScreen(f"Reasignar {ticket.id}: ¿a quién cambias?",
                                      [(role, words[role]) for role in acciones.reassign_roles(ticket)]), pick)

    async def _reassign(self, ticket_id: str, role: str, new: MaestroSpec, why: str, back: Back | None) -> None:
        from ..core import catalog, reassign as R

        def engines() -> tuple[set[str], set[str] | None]:
            # as the command: a reviewer orq picks by itself has to have a session on this computer
            out = catalog.signed_out(catalog.SIGN_IN)
            return out, (set(catalog.installed_quota_engines()) - out if out else None)

        no_session, usable = await asyncio.to_thread(engines)
        try:
            done = R.reassign(self.profile, self.hub.mailbox, ticket_id, new.label() if role == "author" else None,
                              reviews=[new.label()] if role == "reviewer" else None, motivo=why, by="humano",
                              hub=self.hub, scheduler=self.scheduler, installed_engines=usable)
        except (R.ReassignError, MailboxError) as exc:
            self._say(str(exc), severity="error")
            self._back_later(back, stay=True)
            return
        self.hub.note(done.summary + (f" {done.warning}" if done.warning else ""))
        if new.engine in no_session:
            self._say(f"{new.engine} está sin sesión en este ordenador y {ticket_id} fallará así: inicia sesión con "
                      f"{catalog.SIGN_IN[new.engine]}.")
        self._person_moved(ticket_id, done.ticket.state)
        self._back_later(back)

    def _person_moved(self, ticket_id: str, state: str) -> None:
        self._states[ticket_id] = state           # the user did this: no need to announce it back
        self._ticket_stamp = None
        self._refresh_tickets()

    def _say(self, text: str, severity: str = "warning") -> None:
        """A notice from work that waited for a thread: the app may have ended meanwhile."""
        if self._can_draw():
            self.notify(text, severity=severity, markup=False, timeout=12)

    async def _approve(self, ticket_id: str, back: Back | None = None) -> None:
        """The same as `orq ticket approve` (core/aprobar.py): work not integrated yet is not closed, and it says so.
        What git has to say is asked out of the interface's thread."""
        from ..core import aprobar

        box = self.hub.mailbox
        try:
            left_out = await asyncio.to_thread(aprobar.unintegrated, self.profile, box.get(ticket_id))
            done = aprobar.approve(self.profile, box, ticket_id, "aprobado por la persona", by="humano", left_out=left_out)
        except (aprobar.Refused, MailboxError) as exc:
            self._say(str(exc), severity="error")
            self._back_later(back, stay=True)
            return
        self._person_moved(ticket_id, box.get(ticket_id).state)
        if not done.closed:
            self._say(done.text)
        self._back_later(back)

    async def _request_integration(self, ticket_id: str, back: Back | None = None) -> None:
        """The same checks as `orq ticket integrate`, on the ticket as it is now: it may have moved while the dialogs
        were open. Out of the interface's thread: the early look may run the project's commit-msg hook."""
        from ..core import aprobar, integrate

        try:
            await asyncio.to_thread(integrate.request, self.profile, aprobar.Unmoved(self.hub.mailbox), ticket_id)
        except (integrate.Stop, MailboxError) as exc:
            self._say(str(exc))
            self._back_later(back, stay=True)
            return
        self.hub.note(f"{ticket_id}: integración pedida; orq fusiona, pasa las compuertas y no hace push.")
        self._back_later(back)

    async def _ask_integrate(self, ticket_id: str, confirmed) -> None:
        """The question before integrating one ticket, with what it should know first (core/lote.py): it never stops
        anything. Git runs out of the interface's thread."""
        from ..core import lote

        target = self.profile.integrate.branch or "la rama del proyecto"
        lines = await asyncio.to_thread(lote.warnings_for, self.profile, self.hub.mailbox.list(), ticket_id)
        warned = "".join(f"\nAviso: {line}." for line in lines)
        self.push_screen(ConfirmScreen(f"¿Integrar {ticket_id} en {target}? Un commit, sus compuertas y sin push."
                                       + warned, yes="Sí, integrar", no="No"), confirmed)

    def _integrate_all(self, back: Back | None = None) -> None:
        self._spawn(self._integrate_all_async(back))

    async def _integrate_all_async(self, back: Back | None = None) -> None:
        """«Integrar todos»: the plan in the question, and on a yes the batch asked for as `orq ticket integrate --todos`
        does (core/lote.py). If the plan changed while the question was open (another ticket, another order or another
        commit), nothing is asked for. The plan is worked out, and the batch asked for, out of the interface's thread."""
        from ..core import aprobar, integrate, lote
        from ..core.scheduler import claimed_elsewhere

        mine = set(self.scheduler.active)

        def settled_plan() -> lote.Plan:
            # a batch that already stopped lets go of its tickets first, as the scheduler's next look would
            lote.settle(self.hub, mine | claimed_elsewhere(self.profile.state_dir))
            return lote.plan(self.profile, self.hub.mailbox.list())

        shown = await asyncio.to_thread(settled_plan)
        text = "\n".join(shown.lines())
        if shown.problem or not shown.places:
            self.notify(text, severity="warning", markup=False, timeout=15)
            self._back_later(back, stay=True)
            return

        def check_and_ask() -> tuple[lote.Plan, tuple[str, list[str], str] | None]:
            # the plan of now and the request in one step of the same worker, as the phone does (rc/bridge.py)
            now = lote.plan(self.profile, self.hub.mailbox.list())
            if not lote.same_plan(shown, now):
                return now, None
            return now, lote.request_all(self.profile, aprobar.Unmoved(self.hub.mailbox), now)

        async def ask() -> None:
            try:
                now, asked_for = await asyncio.to_thread(check_and_ask)
            except (integrate.Stop, MailboxError) as exc:
                self._say(str(exc))
                return
            if asked_for is None:
                self._say("El plan cambió mientras lo leías: no se pidió nada. Ábrelo otra vez.\n" + "\n".join(now.lines()))
                return
            batch, asked, stopped = asked_for
            if asked:
                self.hub.note(f"{batch}: integración pedida de {', '.join(asked)}, en ese orden y de una en una; si una "
                              f"no se integra, las que quedan no se intentan.")
            if stopped:
                self._say(f"No se pidió el resto: {stopped}")

        async def ask_and_back() -> None:
            await ask()
            self._back_later(back, stay=True)   # on this one if it is still there

        def confirmed(yes: bool | None) -> None:
            if yes:
                self._spawn(ask_and_back())
            elif yes is False and back is not None:
                back(True)

        self.push_screen(ConfirmScreen(f"¿Integrar todos en este orden? Cada uno, un commit con sus compuertas; si uno "
                                       f"no se integra, los que quedan no se intentan.\n\n{text}",
                                       yes=f"Sí, integrar los {len(shown.places)}", no="No"), confirmed)

    def action_stop_agent(self) -> None:
        target = self.selected
        if self.orq_view == "schema":
            focused = self.focused
            target = focused.agent_key if isinstance(focused, AgentCard) else MAESTRO_ID
        view = self.hub.fleet.agents.get(target)
        if view is None or not view.live:
            self.notify("Ese agente no está en marcha. Elige uno con Tab y las flechas.", timeout=4)
            return

        def confirmed(yes: bool | None) -> None:
            if not yes:
                return
            if view.agent_id == MAESTRO_ID and self.maestro is not None:
                self._spawn(self.maestro.interrupt())
            else:
                self._spawn(self.hub.stop(view.agent_id))
            self.hub.note(f"Detenido {view.number} {view.role}.")

        self.push_screen(ConfirmScreen(f"¿Detener {view.number} {view.role} ({view.activity})?",
                                       yes="Sí, detener", no="No"), confirmed)

    def action_request_quit(self) -> None:
        working = [v for v in self.hub.fleet.live() if not v.conversation]
        if not working and not (self.maestro and self.maestro.busy):
            self._spawn(self._close_everything())
            return

        def confirmed(yes: bool | None) -> None:
            if yes:
                self._spawn(self._close_everything())

        count = len(working) + (1 if self.maestro and self.maestro.busy else 0)
        self.push_screen(ConfirmScreen(
            f"Hay {count} agente(s) trabajando. Al salir se detienen; sus tickets quedan interrumpidos y "
            f"se pueden reanudar al volver a abrir orq.\n¿Salir?", yes="Sí, salir", no="No, seguir"), confirmed)

    async def _close_everything(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        if self.remote is not None:
            try:
                await self.remote.stop()
            except Exception:
                pass
        for task in list(self.scheduler.active.values()):
            task.cancel()
        self.scheduler.leave_queue()    # nobody looks at the queue from here on: why each one waits is not kept
        self.hub.avisos.close()         # before the Maestro closes: what it has not heard goes to the notes
        if self.maestro is not None:
            try:
                await self.maestro.close()
            except Exception:
                pass
        try:
            await self.hub.stop_all()
        except Exception:
            pass
        try:
            (self.hub.state_dir / "fleet.json").unlink(missing_ok=True)
        except OSError:
            pass
        self.exit(0)


class _RemoteHost:
    """The interface as a phone's bridge sees it (``orq --rc``): the same Maestro, the same doors."""

    def __init__(self, app: "OrqApp") -> None:
        self.app = app
        self.hub = app.hub

    @property
    def maestro(self) -> MaestroSession | None:
        return self.app.maestro

    async def say(self, text: str) -> None:
        session = self.app.maestro
        if session is None:
            return
        try:
            await session.send(text)
        except LaunchRefused as exc:
            self.hub.note(f"El Maestro no arrancó: {exc}")
            raise

    async def switch(self, spec: MaestroSpec) -> str:
        app = self.app
        session = app.maestro
        if session is None:
            app._set_maestro(spec)
            return f"Maestro: {spec.label()}"
        if spec.label() == session.spec.label():
            return f"El Maestro ya es {spec.label()}"
        app.maestro_spec = spec
        try:
            how = await session.switch(spec)
        except Exception as exc:        # the change must never leave the interface without a Maestro
            how = f"El cambio a {spec.label()} no se completó ({exc}); se hará con tu próximo mensaje"
        text = how[:1].upper() + how[1:].rstrip(".") + "."
        self.hub.emit(Ev(E.STATUS, text, {"orq": True, "maestro_label": spec.label(), "resumed": True}, agent_id="orq"))
        app._refresh_fleet()
        return text

    def open_conversation(self, conversation: str | None) -> None:
        app = self.app
        spec = (app._holder_of(conversation) if conversation else None) or app.maestro_spec
        if spec is not None:
            app._open_conversation(spec, fresh=conversation is None, conversation=conversation)


def run_app(profile: Profile, maestro: MaestroSpec | None = None, no_maestro: bool = False, fresh: bool = False,
            resume: str | None = None, rc=None) -> int:
    app = OrqApp(profile, maestro=maestro, no_maestro=no_maestro, fresh=fresh, resume=resume, rc=rc)
    result = app.run()
    return result or 0
