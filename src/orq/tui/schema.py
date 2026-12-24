"""The schema view: the Maestro on top, one column per open ticket below, one card per agent.

It shows the same data as the table view, arranged by who works on what. Everything here is a
summary; the detail of an agent opens when its card is chosen.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import PurePosixPath

from rich.align import Align
from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import HorizontalScroll, Vertical, VerticalScroll
from textual.widgets import RichLog, Static

from ..config import EFFORTS, MaestroSpec
from ..core import fleet as F, models as M
from ..core.catalog import model_tag
from ..core.events import shorten
from ..core.fleet import AgentView, Fleet, fmt_age, fmt_tokens
from ..core.labs import lab_color, lab_of
from ..core.models import AgentReq, Ticket
from . import brand, render

COLUMN_MIN = 46
COLUMN_MAX = 64
COLUMN_GAP = 2


def column_width(available: int, columns: int) -> int:
    """How wide each ticket column should be so that whole columns fill the terminal.

    If every column fits, they share the width (up to a comfortable maximum). If not, as many as
    fit at the minimum width are shown whole and the rest are reached by scrolling.
    """
    room = available - 4          # the container's own padding and a little air, so nothing scrolls needlessly
    fit = max(1, room // (COLUMN_MIN + COLUMN_GAP))
    shown = max(1, min(columns, fit))
    return max(COLUMN_MIN, min(COLUMN_MAX, room // shown - COLUMN_GAP))

EFFORT_LEVEL = {"low": 1, "medium": 2, "high": 3, "xhigh": 4, "max": 5}

STATE_COLOR = {
    F.STARTING: "grey62",
    F.THINKING: "white",
    F.TOOL: "#5fd7ff",
    F.WAIT_PROCESS: "#ffd75f",
    F.WAIT_LOCK: "#ffd75f",
    F.SUBAGENT: "plum1",
    F.RETRY: "#ffd75f",
    F.QUOTA: "#ffaf00",
    F.SILENT: "#ff5f5f",
    F.IDLE: "#5fd787",
    F.DELIVERED: "#5fd787",
    F.FAILED: "#ff5f5f",
    F.STOPPED: "grey50",
}

KIND_LABEL = {
    "implement": "implementación",
    "spike": "spike",
    "research": "investigación",
    "audit_only": "auditoría ciega",
    "spec_review": "revisión de especificación",
    "validate_only": "validación",
    "asset": "recurso generado",
}


# -- small pieces ----------------------------------------------------------

def effort_meter(effort: str | None, color: str) -> Text:
    """Five cells, filled up to the effort level: low is one, max is all five."""
    level = EFFORT_LEVEL.get(effort or "", 0)
    text = Text()
    if level:
        text.append("█" * level, style=color)
        text.append("░" * (5 - level), style="grey35")
    return text


def split_effort(model: str, effort: str | None) -> tuple[str, str | None]:
    tag = model_tag(model, effort)
    name, _, last = tag.rpartition(" ")
    return (name, last) if name and last in EFFORTS else (tag, None)


def model_text(model: str, effort: str | None, dim: bool = False) -> Text:
    """Model name in its lab's colour, then the effort as a meter and a word."""
    color = "grey50" if dim else lab_color(lab_of(model))
    name, level = split_effort(model, effort)
    text = Text(name, style=f"bold {color}")
    if level:
        text.append(" ")
        text.append_text(effort_meter(level, color))
        text.append(f" {level}", style=color)
    return text


def _names(paths: list[str], limit: int = 3) -> str:
    recent = [PurePosixPath(p.replace("\\", "/")).name for p in paths[-limit:]][::-1]
    more = len(paths) - len(recent)
    return ", ".join(recent) + (f" y {more} más" if more > 0 else "")


def agent_card(view: AgentView, children: list[AgentView], now: float, stall_s: float, inner: int = 40) -> Text:
    """What one agent is, and what it is doing, in a handful of lines. ``inner`` is the text width."""
    state = view.shown_state(now, stall_s)
    done = state in F.DONE_STATES
    color = STATE_COLOR.get(state, "white")
    dim = "grey50" if done else ""
    text = Text()
    text.append(f"{view.number} ", style="bold")
    text.append(shorten(view.role, inner - 4), style=f"bold {dim}".strip())
    if view.engine != "-":
        text.append("\n")
        text.append_text(model_text(view.model, view.effort, dim=done))
        text.append(f"  vía {view.engine}", style="grey50")
    age = (view.ended or now) - view.started if done else now - view.state_since
    text.append("\n")
    text.append("● ", style=color)
    text.append(state, style=f"bold {color}")
    text.append(f"  {fmt_age(age)}", style="grey62")
    activity = view.shown_activity
    if view.looping():
        activity = "repite la misma llamada: " + activity
    if activity:
        text.append("\n")
        text.append(shorten(activity, inner), style=dim or "white")
    facts = []
    if view.input_tokens or view.output_tokens:
        facts.append(f"{fmt_tokens(view.input_tokens)}/{fmt_tokens(view.output_tokens)} tok")
    if view.context_pct is not None:
        facts.append(f"ctx {view.context_pct:.0%}")
    if view.tool_calls and view.engine != "-":
        facts.append(f"{view.tool_calls} herr.")
    if view.denials:
        facts.append(f"{view.denials} denegados")
    if facts:
        text.append("\n")
        text.append(" · ".join(facts), style="grey62")
    if view.skills:
        text.append("\n")
        text.append("skill ", style="grey50")
        text.append(shorten(", ".join(view.skills[-2:][::-1]), inner - 6), style="#d7afff")
    for child in children:
        child_state = child.shown_state(now, stall_s)
        text.append("\n")
        text.append("└ ", style="grey50")
        text.append(f"{child.number} {shorten(child.role, 12)} ", style="bold grey70")
        text.append("● ", style=STATE_COLOR.get(child_state, "white"))
        text.append(shorten(child.activity or child_state, inner - 22), style="grey62")
    return text


def pending_lines(requests: list[AgentReq]) -> Text:
    """Agents the ticket will need that have not started yet."""
    text = Text()
    for index, req in enumerate(requests):
        if index:
            text.append("\n")
        text.append("○ ", style="grey50")
        text.append(f"{shorten(req.role, 14)}  ", style="grey70")
        text.append_text(model_text(req.model, req.effort, dim=True))
        text.append("  espera su turno", style="grey42")
    return text


def maestro_summary(view: AgentView | None, spec: MaestroSpec | None, typing: str, now: float, stall_s: float,
                    width: int, expanded: bool, conversation: str = "") -> Text:
    text = Text()
    if spec is None:
        text.append("Sin Maestro", style="bold")
        text.append("  ·  F2 para elegir uno, o crea tickets con `orq ticket new`", style="grey62")
        return text
    text.append("M maestro  ", style="bold")
    text.append_text(model_text(spec.model, spec.effort))
    text.append(f"  vía {spec.engine}", style="grey50")
    if conversation:
        text.append(f"   {conversation}", style="grey62")
    if view is None:
        text.append("    ○ esperando tu primer mensaje", style="grey62")
        return text
    state = view.shown_state(now, stall_s)
    color = STATE_COLOR.get(state, "white")
    text.append("    ● ", style=color)
    text.append(state, style=f"bold {color}")
    text.append(f" {fmt_age(now - view.state_since)}", style="grey62")
    facts = []
    if view.input_tokens or view.output_tokens:
        facts.append(f"{fmt_tokens(view.input_tokens)}/{fmt_tokens(view.output_tokens)} tok")
    if view.cost_usd:
        facts.append(f"${view.cost_usd:.2f}")
    if view.skills:
        facts.append("skill " + view.skills[-1])
    if facts:
        text.append("    " + " · ".join(facts), style="grey62")
    usage = render.context_text(view.context_tokens, view.context_window)
    if usage.plain:
        text.append("    " if not facts else " · ", style="grey62")
        text.append_text(usage)
    if not expanded:
        room = max(40, width - 12)
        text.append("\n")
        if typing.strip() and view.live:
            text.append("escribe: ", style="grey50")
            text.append(shorten(typing[-room:], room), style="italic grey70")
        elif view.live and view.activity:
            text.append("ahora: ", style="grey50")
            text.append(shorten(view.activity, room))
        elif view.last_text:
            text.append("dijo: ", style="grey50")
            text.append(shorten(plain_words(view.last_text), room * 2), style="grey82")
        text.append("\n")
        text.append("F4 o Enter amplían la conversación", style="grey42")
    return text


def plain_words(markdown: str) -> str:
    """Markdown reduced to its words, for a one-glance excerpt."""
    text = re.sub(r"[*_`#>]+", "", markdown)
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.MULTILINE)
    return " ".join(text.split())


def column_state_class(ticket: Ticket) -> str:
    if ticket.state in (M.FAILED, M.INTERRUPTED):
        return "st-fail"
    if ticket.state in (M.AWAITING_HUMAN, M.ESCALATED, M.PAUSED_QUOTA):
        return "st-wait"
    if ticket.state == M.DONE:
        return "st-done"
    if ticket.state in M.ACTIVE_STATES:
        return "st-live"
    return "st-idle"


STATE_CLASS_COLOR = {"st-fail": "#ff5f5f", "st-wait": "#ffd75f", "st-done": "#5fd787", "st-live": "#8fb8ff", "st-idle": "grey50"}


def column_head(ticket: Ticket, width: int = 50) -> Text:
    text = Text(shorten(ticket.title, (width - 4) * 2), style="bold")
    text.append("\n")
    text.append(KIND_LABEL.get(ticket.kind, ticket.kind), style="grey62")
    if ticket.kind in ("audit_only", "spec_review") and ticket.target:
        text.append(f" de {shorten(ticket.target, 24)}", style="grey62")
    if ticket.same_lab_audit:
        text.append(" · NO independiente", style="bold #ffd75f")
    if ticket.round:
        text.append(f" · ronda {ticket.round} de {ticket.max_rounds}", style="#ffd75f")
    return text


def column_foot(ticket: Ticket, views: list[AgentView], all_views: list[AgentView], width: int = 50) -> Text:
    """Files, deliverables and where the ticket stands, under its agents."""
    room = width - 16
    written: list[str] = []
    read: list[str] = []
    for view in all_views:
        for path in view.files_written:
            if path not in written:
                written.append(path)
        for path in view.files_read:
            if path not in read and path not in written:
                read.append(path)
    rows: list[tuple[str, Text]] = []
    if written:
        rows.append(("editados", Text(f"{len(written)}: {shorten(_names(written), room - 4)}", style="white")))
    if read:
        rows.append(("leídos", Text(f"{len(read)}: {shorten(_names(read, 2), room - 4)}", style="grey70")))
    if ticket.scope.branch and ticket.kind in ("implement", "spike"):
        rows.append(("rama", Text(ticket.scope.branch, style="grey82")))
    if ticket.gates:
        rows.append(("compuertas", Text(", ".join(ticket.gates), style="grey70")))
    for verdict in ticket.verdicts[-2:]:
        # a same-lab audit's approval is no approval: never green, and said on its own line
        good = verdict.get("verdict") == "APPROVE" and not ticket.same_lab_audit
        line = Text(str(verdict.get("verdict")), style="bold " + ("#5fd787" if good else "#ffd75f"))
        if ticket.same_lab_audit:
            line.append(" NO independiente", style="bold #ffd75f")
        line.append(f"  {verdict.get('verified')}/{verdict.get('findings')} citas ok", style="grey70")
        rows.append(("veredicto", line))
    if ticket.delivery:
        rows.append(("entrega", Text(shorten(PurePosixPath(ticket.delivery.replace("\\", "/")).name, room), style="#5fd7ff")))
    cost = sum(run.cost_usd or 0 for run in ticket.runs)
    if cost >= 0.005:
        rows.append(("coste", Text(f"${cost:.2f} (equiv. API)", style="grey70")))
    if ticket.merge_requested:
        rows.append(("integrar", Text("pedido: espera turno o cerrojos", style="#ffd75f")))
    elif ticket.merged_commit:
        rows.append(("integrado", Text(ticket.merged_commit[:10], style="#5fd787")))
    # Runs from before this session have no card; they are listed so the column tells the whole story.
    shown = {view.agent_id for view in views}
    for run in [r for r in ticket.runs if r.agent_id not in shown][-3:]:
        label = "hecho" if run.ok else ("cortado" if run.ok is None else "falló")
        line = Text(f"{shorten(run.role, room - 24)} ", style="grey70")
        line.append(model_tag(run.model, run.effort), style=lab_color(lab_of(run.model)))
        line.append(f" {fmt_tokens(run.tokens_in)}/{fmt_tokens(run.tokens_out)}", style="grey62")
        rows.append((label, line))
    held = ticket.standing_line()
    if held:            # why it does not move on and since when, or what it waits for the person for
        rows.append(("espera", Text(held.removeprefix("espera "), style="#ffd75f")) if held.startswith("espera ")
                    else ("situación", Text(held, style="#ffd75f")))
    note = ticket.last_note
    if note and ticket.state not in M.ACTIVE_STATES:
        rows.append(("nota", Text(shorten(note, room * 2), style="grey70")))
    text = Text()
    for index, (label, value) in enumerate(rows):
        if index:
            text.append("\n")
        text.append(f"{label:<11}", style="grey50")
        text.append_text(value)
    return text


HEAVY = {"│": "┃", "─": "━", "┬": "┳", "┴": "┻", "┌": "┏", "┐": "┓", "└": "┗", "┘": "┛", "┼": "╋"}
PULSE_STEP = 2       # cells a pulse advances per frame
PULSE_TAIL = 7       # cells lit behind its head
PULSE_GAP = 12       # dark cells before the next pulse sets off


@dataclass
class Drop:
    """Where a ticket column hangs from the rail, and what is travelling along its line."""

    x: int
    color: str
    #: +1 when work is being reported up to the Maestro, -1 when it is being handed down, 0 when quiet
    flow: int = 0
    #: colour of the light that travels: the lab of whoever is working
    pulse: str = "white"


def links(width: int, anchor: int, drops: list[Drop], more_left: bool, more_right: bool,
          frame: int | None = None) -> Text:
    """The lines from the Maestro down to each ticket column.

    With a ``frame`` number, every column whose agents are working gets a pulse of light running
    along its line: up to the Maestro while an agent works, down from it when work has just been
    handed out. It is the same idea as the star twinkling, said with the wiring.
    """
    width = max(width, 3)
    anchor = min(max(anchor, 0), width - 1)
    visible = [drop for drop in drops if 0 <= drop.x < width]
    if not visible:
        return Text("")
    lo = min(anchor, visible[0].x)
    hi = max(anchor, visible[-1].x)
    if more_left:
        lo = 0
    if more_right:
        hi = width - 1
    by_x = {drop.x: drop for drop in visible}
    rows: list[list[tuple[str, str]]] = [[(" ", "")] * width for _ in range(3)]
    for x in range(width):
        if x == anchor:
            rows[0][x] = ("│", "grey62")
        if x in by_x:
            glyph = "┼" if x == anchor else ("┌" if x == lo else ("┐" if x == hi else "┬"))
            rows[1][x] = (glyph, by_x[x].color)
            rows[2][x] = ("│", by_x[x].color)
            continue
        if x == anchor:
            glyph = "┴" if lo < x < hi else ("└" if x == lo else "┘")
        elif lo < x < hi or (x == lo and more_left) or (x == hi and more_right):
            glyph = "─"
        else:
            glyph = " "
        if x == 0 and more_left:
            glyph = "◂"
        if x == width - 1 and more_right:
            glyph = "▸"
        rows[1][x] = (glyph, "grey50")

    if frame is not None:
        for index, drop in enumerate(visible):
            if not drop.flow:
                continue
            direction = 1 if anchor > drop.x else -1
            along = list(range(drop.x, anchor, direction)) + [anchor]
            path = [(2, drop.x)] + [(1, x) for x in along] + [(0, anchor)]      # from the column up to the Maestro
            if drop.flow < 0:
                path.reverse()
            head = (frame * PULSE_STEP + index * 9) % (len(path) + PULSE_GAP)
            for back in range(PULSE_TAIL):
                at = head - back
                if 0 <= at < len(path):
                    row, x = path[at]
                    glyph = rows[row][x][0]
                    rows[row][x] = (HEAVY.get(glyph, glyph), f"bold {drop.pulse}" if back < 3 else drop.pulse)

    out = Text()
    for index, row in enumerate(rows):
        if index:
            out.append("\n")
        for glyph, style in row:
            out.append(glyph, style=style)
    return out


WELCOME_KEYS = [
    ("Enter", "envía tu mensaje al Maestro; Ctrl+J pone otra línea"),
    ("F2", "elige el Maestro: motor, modelo y esfuerzo"),
    ("F3", "lo que te espera: decisiones y entregas por aprobar"),
    ("F4", "amplía la conversación con el Maestro"),
    ("F6", "cambia entre esta vista de esquema y la tabla"),
    ("F7", "«Te toca»: lo que tienes que hacer; marca lo hecho"),
    ("Tab y flechas", "recorren tickets y agentes; Enter abre su detalle"),
    ("Ctrl+K", "detiene el agente seleccionado"),
    ("F5", "vuelve a medir las cuotas"),
    ("F1", "ayuda completa"),
    ("Ctrl+Q", "salir; al volver, todo sigue donde quedó"),
    ("/nuevo", "conversación nueva, con el contexto limpio"),
    ("/sesiones", "vuelve a una conversación anterior"),
    ("/compactar", "resume la conversación y libera contexto"),
    ("/memoria", "lo que orq recuerda del proyecto; /init la llena"),
    ("/parar", "corta el turno del Maestro"),
    ("/plan …", "el Maestro planifica sin cambiar nada y te pide aprobar el plan"),
    ("/goal …", "el Maestro sigue hasta que se cumpla la condición (/goal clear lo quita)"),
]

WELCOME_COMMANDS = [
    ("orq", "abre esta pantalla y sigue la última conversación"),
    ("orq --new  ·  orq --resume", "empieza una conversación o elige una anterior"),
    ("orq --maestro claude:opus@high", "elige el Maestro al arrancar"),
    ("orq status", "agentes, tickets, decisiones y cuotas"),
    ("orq models", "modelos disponibles y su laboratorio"),
    ("orq usage", "tokens y coste de cada ejecución"),
    ("orq ticket new …", "crea un encargo a mano"),
    ("orq ticket show <id>", "estado, entregas y sesiones de un ticket"),
    ("orq run <id>", "ejecuta un ticket sin esta pantalla"),
    ('orq say "…"', "un mensaje al Maestro sin abrirla"),
    ("orq wait <id>", "espera a que un ticket termine"),
    ("orq doctor", "comprueba motores, rutas y cuotas"),
    ("orq init", "crea el perfil del proyecto (orq.toml)"),
]


def _guide(title: str, rows: list[tuple[str, str]]) -> Table:
    table = Table.grid(padding=(0, 2))
    table.add_column(no_wrap=True)
    table.add_column()
    table.add_row(Text(title, style=f"bold {brand.TEAL}"), Text(""))
    for key, what in rows:
        table.add_row(Text(key, style="bold #5fd7ff"), Text(what, style="grey82"))
    return table


def welcome(width: int, height: int) -> RenderableType:
    """What orq shows when nothing is open: the Nova star, what orq is, and how to drive it."""
    size = 30 if height >= 44 else (22 if height >= 36 else 14)
    star = Text()
    for index, line in enumerate(brand.star_art(size)):
        if index:
            star.append("\n")
        star.append_text(line)
    title = brand.wordmark()
    title.append("   ·   ", style="grey50")
    title.append("orq", style="bold white")
    summary = Text(justify="center")
    summary.append("Orquestador de agentes de IA, hecho por Nova IA.\n", style="bold")
    summary.append(
        "Tú le hablas al Maestro y él reparte el trabajo en tickets. Los ejecutan agentes de Claude, de Gemini\n"
        "o de un modelo local, y lo que escribe un laboratorio lo revisa otro. Aquí ves quién hace qué,\n"
        "con qué modelo y esfuerzo, y cuánto lleva gastado.\n", style="grey82")
    summary.append("Para empezar, escribe abajo lo que necesitas y pulsa Enter.", style="bold #5fd7ff")
    left, right = _guide("En esta pantalla", WELCOME_KEYS), _guide("Desde otra terminal", WELCOME_COMMANDS)
    if width >= 140:
        guide = Table.grid(padding=(0, 6))
        guide.add_row(left, right)
        parts = [Align.center(guide)]
    else:
        parts = [Align.center(left), Text(""), Align.center(right)]
    return Group(Align.center(star), Text(""), Align.center(title), Text(""), Align.center(summary), Text(""), *parts)


def _safe_id(prefix: str, raw: str) -> str:
    return prefix + re.sub(r"[^A-Za-z0-9_-]", "_", raw)


# -- widgets ---------------------------------------------------------------

class _Pick(Static):
    """Something in the schema that can be reached with the keyboard and opened."""

    can_focus = True
    BINDINGS = [
        Binding("enter", "open", "Abrir", show=False),
        Binding("left", "side(-1)", "Columna anterior", show=False),
        Binding("right", "side(1)", "Columna siguiente", show=False),
        Binding("up", "app.focus_previous", "Anterior", show=False),
        Binding("down", "app.focus_next", "Siguiente", show=False),
    ]

    def action_open(self) -> None:  # pragma: no cover - overridden
        pass

    def action_side(self, delta: int) -> None:
        schema = next((node for node in self.ancestors if isinstance(node, SchemaView)), None)
        if schema is not None:
            schema.move_column(self, delta)


class AgentCard(_Pick):
    def __init__(self, agent_key: str) -> None:
        super().__init__("", id=_safe_id("card-", agent_key), classes="card")
        self.agent_key = agent_key

    def action_open(self) -> None:
        self.app.open_agent(self.agent_key)  # type: ignore[attr-defined]


class TicketHead(_Pick):
    def __init__(self, ticket_key: str) -> None:
        super().__init__("", classes="col-head")
        self.ticket_key = ticket_key

    def action_open(self) -> None:
        self.app.open_ticket(self.ticket_key)  # type: ignore[attr-defined]


class MaestroSummary(_Pick):
    def action_open(self) -> None:
        self.app.action_zoom()  # type: ignore[attr-defined]


class TicketColumn(Vertical):
    def __init__(self, ticket_key: str) -> None:
        super().__init__(id=_safe_id("col-", ticket_key), classes="column")
        self.ticket_key = ticket_key
        self.head_w = TicketHead(ticket_key)
        self.todo_w = Static("", classes="col-todo")
        self.foot_w = Static("", classes="col-foot")
        self.card_map: dict[str, AgentCard] = {}
        self._state_class = ""

    def compose(self) -> ComposeResult:
        yield self.head_w
        yield self.todo_w
        yield self.foot_w

    def sync(self, ticket: Ticket, fleet: Fleet, now: float, stall_s: float, width: int = 50) -> None:
        self.styles.width = width
        inner = width - 8          # the column's border and padding, then the card's
        self.border_title = f" {ticket.id} · {ticket.state_label()} "
        state_class = column_state_class(ticket)
        if state_class != self._state_class:
            if self._state_class:
                self.remove_class(self._state_class)
            self.add_class(state_class)
            self._state_class = state_class
        self.head_w.update(column_head(ticket, width))

        mine = [v for v in fleet.ordered() if v.ticket_id == ticket.id]
        tops = [v for v in mine if not v.parent_id]
        if self.is_mounted:
            for view in tops:
                card = self.card_map.get(view.agent_id)
                if card is None:
                    card = AgentCard(view.agent_id)
                    self.card_map[view.agent_id] = card
                    self.mount(card, before=self.todo_w)
                children = [v for v in mine if v.parent_id == view.agent_id]
                card.update(agent_card(view, children, now, stall_s, inner))
                lab_class = "lab-none" if view.engine == "-" else f"lab-{view.lab}"
                done = view.shown_state(now, stall_s) in F.DONE_STATES
                card.set_classes(" ".join(["card", "done" if done else lab_class]))
            for agent_id in [a for a in self.card_map if a not in {v.agent_id for v in tops}]:
                self.card_map.pop(agent_id).remove()

        started = {v.role for v in tops} | {r.role for r in ticket.runs}
        waiting = []
        if ticket.state not in M.TERMINAL_STATES and ticket.state not in (M.AWAITING_HUMAN, M.ESCALATED):
            requests = ([ticket.author] if ticket.author else []) + list(ticket.reviews)
            waiting = [req for req in requests if req.role not in started]
        self.todo_w.update(pending_lines(waiting))
        self.todo_w.display = bool(waiting)
        foot = column_foot(ticket, tops, mine, width)
        self.foot_w.update(foot)
        self.foot_w.display = bool(foot.plain)


class SchemaView(Vertical):
    DEFAULT_CSS = """
    SchemaView { height: 1fr; }
    #maestro-box { height: auto; border: round #808080; margin: 0 2; padding: 0 1; }
    #maestro-box.lab-anthropic { border: round #e0825c; }
    #maestro-box.lab-google { border: round #5b9dff; }
    #maestro-box.lab-openai { border: round #19c39a; }
    #maestro-box.lab-alibaba { border: round #b48cf2; }
    #maestro-summary { height: auto; }
    #maestro-summary:focus { background: $boost; }
    #maestro-log { display: none; height: 18; margin-top: 1; }
    #maestro-box.expanded #maestro-log { display: block; }
    #links { height: 3; }
    #columns { height: 1fr; overflow-y: auto; padding: 0 1; }
    #schema-empty { display: none; height: 1fr; }
    #welcome { height: auto; padding: 1 2; }
    SchemaView.empty #columns { display: none; }
    SchemaView.empty #links { display: none; }
    SchemaView.empty #schema-empty { display: block; }
    TicketColumn { width: 48; height: auto; border: round #808080; margin-right: 2; padding: 0 1; }
    TicketColumn.st-live { border: round #8fb8ff; }
    TicketColumn.st-wait { border: round #ffd75f; }
    TicketColumn.st-fail { border: round #ff5f5f; }
    TicketColumn.st-done { border: round #5fd787; }
    TicketColumn .col-head { height: auto; margin-bottom: 1; }
    TicketColumn .col-head:focus { background: $boost; }
    TicketColumn .col-todo { height: auto; margin-bottom: 1; }
    TicketColumn .col-foot { height: auto; border-top: solid #585858; }
    AgentCard { height: auto; border: round #6c6c6c; padding: 0 1; }
    AgentCard.lab-anthropic { border: round #e0825c; }
    AgentCard.lab-google { border: round #5b9dff; }
    AgentCard.lab-openai { border: round #19c39a; }
    AgentCard.lab-alibaba { border: round #b48cf2; }
    AgentCard.lab-meta { border: round #f2c14e; }
    AgentCard.lab-mistral { border: round #ff8fa3; }
    AgentCard.lab-deepseek { border: round #7c8cff; }
    AgentCard.done { border: round #4e4e4e; }
    AgentCard:focus { border: heavy white; background: $boost; }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.col_map: dict[str, TicketColumn] = {}
        self.expanded = False
        self._frame = 0
        #: what the links were last drawn from, kept so they can be redrawn between syncs
        self._wiring: tuple | None = None
        self._welcome_size: tuple[int, int] | None = None

    def compose(self) -> ComposeResult:
        box = Vertical(id="maestro-box")
        box.border_title = " MAESTRO "
        with box:
            yield MaestroSummary("", id="maestro-summary")
            yield RichLog(id="maestro-log", wrap=True, markup=False, max_lines=3000)
        yield Static("", id="links")
        columns = HorizontalScroll(id="columns")
        columns.can_focus = False        # Tab should land on tickets and agents, not on the strip that holds them
        yield columns
        with VerticalScroll(id="schema-empty", can_focus=False):
            yield Static("", id="welcome")

    # -- behaviour -------------------------------------------------------

    def toggle_maestro(self) -> bool:
        self.expanded = not self.expanded
        self.query_one("#maestro-box").set_class(self.expanded, "expanded")
        return self.expanded

    def move_column(self, origin: Static, delta: int) -> None:
        """Move the focus to the ticket column next to the one that holds ``origin``."""
        order = list(self.col_map.values())
        if not order:
            return
        holder = next((node for node in origin.ancestors_with_self if isinstance(node, TicketColumn)), None)
        index = order.index(holder) if holder in order else (-1 if delta > 0 else len(order))
        target = order[max(0, min(len(order) - 1, index + delta))]
        target.head_w.focus()
        target.scroll_visible()

    def focused_agent(self) -> str | None:
        focused = self.app.focused
        return focused.agent_key if isinstance(focused, AgentCard) else None

    def sync(self, *, tickets: list[Ticket], fleet: Fleet, spec: MaestroSpec | None, maestro_id: str,
             typing: str, stall_s: float, conversation: str = "") -> None:
        now = time.time()
        width = self.size.width or 120
        box = self.query_one("#maestro-box")
        view = fleet.agents.get(maestro_id)
        self.query_one("#maestro-summary", MaestroSummary).update(
            maestro_summary(view, spec, typing, now, stall_s, width, self.expanded, conversation))
        lab_class = f"lab-{spec.lab}" if spec is not None else ""
        for name in ("lab-anthropic", "lab-google", "lab-openai", "lab-alibaba"):
            box.set_class(name == lab_class, name)

        shown = [t for t in tickets if t.state not in (M.DONE, M.CANCELLED) or (t.state == M.DONE and now - t.updated < 180)]
        shown.sort(key=lambda t: t.created)
        wanted = {t.id for t in shown}
        for ticket_id in [key for key in self.col_map if key not in wanted]:
            self.col_map.pop(ticket_id).remove()
        columns = self.query_one("#columns", HorizontalScroll)
        each = column_width(width, len(shown))
        for ticket in shown:
            column = self.col_map.get(ticket.id)
            if column is None:
                column = TicketColumn(ticket.id)
                self.col_map[ticket.id] = column
                columns.mount(column)
            column.sync(ticket, fleet, now, stall_s, each)
        self.set_class(not shown, "empty")
        if not shown:
            size = (width, self.size.height or 40)
            if size != self._welcome_size:
                self._welcome_size = size
                self.query_one("#welcome", Static).update(welcome(*size))

        step = each + COLUMN_GAP
        offset = int(columns.scroll_x)
        drops = []
        for index, ticket in enumerate(shown):
            x = 1 + index * step + each // 2 - offset
            working = [v for v in fleet.agents.values() if v.ticket_id == ticket.id and not v.parent_id and v.live]
            flow, pulse = 0, "white"
            if working:
                newest = max(working, key=lambda v: v.started)
                # Just launched: the work is going down to it. After that, it is reporting back up.
                flow = -1 if now - newest.started < 6 else 1
                pulse = lab_color(newest.lab) if newest.engine != "-" else "#d0d0d0"
            drops.append(Drop(x, STATE_CLASS_COLOR[column_state_class(ticket)], flow, pulse))
        more_left = any(drop.x < 0 for drop in drops)
        more_right = any(drop.x >= width for drop in drops)
        self._wiring = (width, width // 2, drops, more_left, more_right)
        self._draw_links()

    def _draw_links(self) -> None:
        if self._wiring is not None:
            self.query_one("#links", Static).update(links(*self._wiring, frame=self._frame))

    def animate_links(self) -> bool:
        """Advance the pulses one frame. Returns False when nothing is moving, so the caller can rest."""
        if self._wiring is None or not any(drop.flow for drop in self._wiring[2]):
            return False
        self._frame += 1
        self._draw_links()
        return True
