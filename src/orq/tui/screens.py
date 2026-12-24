"""Dialogs: choosing the Maestro, the things waiting for the user, tickets and decisions."""

from __future__ import annotations

from pathlib import Path

from rich.markdown import Markdown
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from ..config import MaestroSpec
from ..core import acciones, deliveries, models as M, pendientes
from ..core.catalog import ModelChoice, model_tag
from ..core.conversations import Conversation
from ..core.events import shorten
from ..core.labs import lab_color, lab_of
from ..core.models import Decision, Ticket
from ..core.quota import QuotaBoard
from . import render
from .prompt import LineArea

NO_MAESTRO = "none"


class _Dialog(ModalScreen):
    DEFAULT_CSS = """
    _Dialog { align: center middle; }
    _Dialog > Vertical { width: 104; max-width: 96%; height: auto; max-height: 90%;
                         border: round $accent; background: $surface; padding: 1 2; }
    _Dialog .title { text-style: bold; margin-bottom: 1; }
    _Dialog .hint { color: $text-muted; margin-top: 1; }
    _Dialog OptionList { height: auto; max-height: 16; border: none; background: $surface; }
    _Dialog RichLog { height: 18; border: round $panel; }
    """
    BINDINGS = [("escape", "cancel", "Cerrar")]

    def action_cancel(self) -> None:
        self.dismiss(None)


class MaestroPicker(_Dialog):
    """Pick the Maestro's CLI, model and effort. Returns a ``MaestroSpec``, ``"none"`` or ``None``."""

    DEFAULT_CSS = """
    MaestroPicker #models { width: 2fr; }
    MaestroPicker #efforts { width: 1fr; margin-left: 2; }
    MaestroPicker Horizontal { height: auto; max-height: 20; }
    MaestroPicker OptionList { border: round #585858; }
    MaestroPicker OptionList:focus { border: round #1b98ac; }
    MaestroPicker #pick-step { color: #5fd7ff; margin-bottom: 1; }
    """
    BINDINGS = [("escape", "cancel", "Cerrar"), ("right", "to_efforts", "Esfuerzo"), ("left", "to_models", "Modelo")]

    TITLE = "Elige el Maestro"
    #: the option of choosing nobody; "" when somebody has to be chosen
    NOBODY = "Sin Maestro: crear los tickets a mano"
    STEP_MODEL = "Paso 1 de 2 · elige el motor y el modelo, y pulsa Enter"
    STEP_EFFORT = "Paso 2 de 2 · elige el esfuerzo de {model} y pulsa Enter"

    def __init__(self, choices: list[ModelChoice], board: QuotaBoard, current: MaestroSpec | None,
                 confirm_models: list[str]) -> None:
        super().__init__()
        self.choices = choices
        self.board = board
        self.current = current
        self.confirm_models = confirm_models
        self._choice: ModelChoice | None = None

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.TITLE, classes="title", markup=False)
            yield Static(self.STEP_MODEL, id="pick-step")
            with Horizontal():
                yield OptionList(id="models")
                yield OptionList(id="efforts")
            yield Static("", id="pick-hint", classes="hint")
            yield Static("Arriba y abajo eligen · Enter confirma · flechas izquierda y derecha cambian de lista · "
                         "Esc cancela", classes="hint")

    def on_mount(self) -> None:
        models = self.query_one("#models", OptionList)
        selected = 0
        for index, choice in enumerate(self.choices):
            label = Text()
            label.append_text(render.lab_badge(choice.lab))
            label.append(f" {choice.engine:<6} {choice.model:<30} ", style="bold")
            label.append(choice.label, style="grey62")
            models.add_option(Option(label, id=str(index)))
            if self.current and (choice.engine, choice.model) == (self.current.engine, self.current.model):
                selected = index
        if self.NOBODY:
            models.add_option(Option(Text(self.NOBODY, style="italic"), id=NO_MAESTRO))
        models.highlighted = selected
        models.focus()

    def _show(self, choice: ModelChoice | None) -> None:
        self._choice = choice
        efforts = self.query_one("#efforts", OptionList)
        efforts.clear_options()
        hint = self.query_one("#pick-hint", Static)
        if choice is None:
            hint.update("Sin Maestro, orq solo ejecuta los tickets que tú crees con `orq ticket new`.")
            return
        levels = choice.efforts or [""]
        for level in levels:
            efforts.add_option(Option(level or "(sin niveles)", id=level or "-"))
        wanted = self.current.effort if self.current and self.current.model == choice.model else None
        wanted = wanted if wanted in levels else ("high" if "high" in levels else levels[0])
        efforts.highlighted = levels.index(wanted)
        note = render.lab_line(choice.model) + "   " + render.pool_hint(self.board, choice.engine, choice.resolve(wanted))
        if choice.model in self.confirm_models:
            note += "\nEste modelo puede facturar créditos en modo no interactivo según el plan: orq vigila el excedente."
        hint.update(note)

    @on(OptionList.OptionHighlighted, "#models")
    def _model_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        option_id = event.option.id
        self._show(None if option_id == NO_MAESTRO else self.choices[int(option_id)])

    @on(OptionList.OptionSelected, "#models")
    def _model_selected(self, event: OptionList.OptionSelected) -> None:
        """Choosing a model moves on to its effort; only a model with no levels is accepted at once."""
        if event.option.id == NO_MAESTRO:
            self.dismiss(NO_MAESTRO)
            return
        choice = self.choices[int(event.option.id)]
        if choice is not self._choice:
            self._show(choice)
        if not choice.efforts:
            self._accept(None)
            return
        self.action_to_efforts()

    @on(OptionList.OptionSelected, "#efforts")
    def _effort_selected(self, event: OptionList.OptionSelected) -> None:
        self._accept(event.option.id)

    def _accept(self, effort_id: str | None) -> None:
        if self._choice is None:
            return
        effort = None if effort_id in (None, "-") else effort_id
        self.dismiss(MaestroSpec(engine=self._choice.engine, model=self._choice.model, effort=effort))

    def action_to_efforts(self) -> None:
        if self._choice is None or not self._choice.efforts:
            return
        self.query_one("#efforts", OptionList).focus()
        self.query_one("#pick-step", Static).update(self.STEP_EFFORT.format(model=self._choice.model))

    def action_to_models(self) -> None:
        self.query_one("#models", OptionList).focus()
        self.query_one("#pick-step", Static).update(self.STEP_MODEL)


class AgentPicker(MaestroPicker):
    """The same picker for a ticket's author or reviewer. Returns a ``MaestroSpec`` or ``None``."""

    NOBODY = ""

    def __init__(self, title: str, *args) -> None:
        super().__init__(*args)
        self.TITLE = title


NEW_CONVERSATION = "nueva"


class SessionPicker(_Dialog):
    """The project's conversations. Returns the id of the one to open, ``"nueva"`` or ``None``."""

    DEFAULT_CSS = """
    SessionPicker > Vertical { width: 132; }
    SessionPicker OptionList { max-height: 22; }
    """

    def __init__(self, conversations: list[Conversation], current: str | None) -> None:
        super().__init__()
        self.conversations = conversations
        self.current = current

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("Conversaciones de este proyecto", classes="title")
            options = [Option(Text("+ Empezar una conversación nueva", style="bold #5fd7ff"), id=NEW_CONVERSATION)]
            for conversation in self.conversations:
                line = Text()
                here = conversation.id == self.current
                line.append("● " if here else "  ", style="#5fd787")
                line.append(f"{conversation.id}  ", style="bold")
                line.append(f"{render.ago(conversation.updated):<11}", style="grey62")
                line.append(f"{conversation.messages:>3} msj  ", style="grey62")
                holder = conversation.current
                if holder is not None:
                    line.append(f"{model_tag(holder.model, holder.effort):<18}", style=lab_color(lab_of(holder.model)))
                relays = sum(1 for s in conversation.stretches if s.origin == "relevo")
                line.append(shorten(conversation.shown_title(), 58))
                if relays:
                    line.append(f"  ({relays} relevo{'s' if relays > 1 else ''})", style="grey50")
                options.append(Option(line, id=conversation.id))
            yield OptionList(*options)
            yield Static("Enter abre la conversación con el Maestro que la llevaba · Esc cierra · "
                         "el punto verde es la que tienes abierta", classes="hint")

    def on_mount(self) -> None:
        picker = self.query_one(OptionList)
        picker.focus()
        # Start on the first conversation that is not the one already open: that is what one came for.
        others = [index for index, talk in enumerate(self.conversations, start=1) if talk.id != self.current]
        if others:
            picker.highlighted = others[0]
        elif self.conversations:
            picker.highlighted = 1

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)


class TextScreen(_Dialog):
    """A page of text to read: the project's memory, the state of the context."""

    def __init__(self, title: str, body: str, hint: str = "Esc cierra") -> None:
        super().__init__()
        self._title, self._body, self._hint = title, body, hint

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self._title, classes="title", markup=False)
            log = RichLog(wrap=True, markup=False)
            log.styles.height = 24
            yield log
            yield Static(self._hint, classes="hint")

    def on_mount(self) -> None:
        log = self.query_one(RichLog)
        log.write(Markdown(self._body))
        log.focus()


class AdoptScreen(_Dialog):
    """What the project already had for other agent tools, and how orq would use it.
    Returns ``"all"``, ``"later"`` or ``"never"``."""

    def __init__(self, name: str, found: list[str], plan: list[str]) -> None:
        super().__init__()
        self._name, self._found, self._plan = name, found, plan

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(f"{self._name} ya trabajó con otras herramientas de agentes. ¿Uso sus ajustes y preferencias?",
                         classes="title")
            log = RichLog(wrap=True, markup=False)
            log.styles.height = 18
            yield log
            yield OptionList(Option("Sí, úsalo todo", id="all"), Option("Ahora no (te lo vuelvo a preguntar)", id="later"),
                             Option("No, y no vuelvas a preguntar en este proyecto", id="never"))
            yield Static("Se guarda en el perfil de orq, fuera del proyecto. Por partes: orq adopt en una terminal.",
                         classes="hint")

    def on_mount(self) -> None:
        log = self.query_one(RichLog)
        log.write(Markdown("**Lo que encontré**\n\n" + "\n".join(f"- {line}" for line in self._found) +
                           "\n\n**Cómo lo usaría orq**\n\n" + "\n".join(f"- {line}" for line in self._plan)))
        self.query_one(OptionList).focus()

    def action_cancel(self) -> None:
        self.dismiss("later")

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)


class ConfirmScreen(_Dialog):
    """A yes/no question. Returns ``True`` only on an explicit yes. A long question (the plan of «Integrar todos»)
    scrolls, and the answers always stay on screen."""

    DEFAULT_CSS = """
    ConfirmScreen VerticalScroll { height: auto; max-height: 60vh; }
    """

    def __init__(self, question: str, yes: str = "Sí", no: str = "No") -> None:
        super().__init__()
        self.question, self.yes, self.no = question, yes, no

    def compose(self) -> ComposeResult:
        with Vertical():
            with VerticalScroll():
                yield Static(self.question, classes="title", markup=False)
            yield OptionList(Option(self.no, id="no"), Option(self.yes, id="yes"))

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id == "yes")


class InboxScreen(_Dialog):
    """Everything waiting for the user. Returns ``("decision"|"ticket", id)`` or ``None``. ``at``: the item the
    cursor starts on, as ``kind:id``. ``labels``: ticket id -> why it is there, when the ticket does not say it."""

    def __init__(self, decisions: list[Decision], tickets: list[Ticket], at: str = "",
                 labels: dict[str, str] | None = None) -> None:
        super().__init__()
        self.decisions, self.tickets, self.at, self.labels = decisions, tickets, at, labels or {}

    def keys(self) -> list[str]:
        return [f"decision:{d.id}" for d in self.decisions] + [f"ticket:{t.id}" for t in self.tickets]

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("Te esperan", classes="title")
            if not self.decisions and not self.tickets:
                yield Static("Nada pendiente.")
            options = [Option(render.decision_line(d), id=f"decision:{d.id}") for d in self.decisions]
            options += [Option(Text(render.ticket_inbox_line(t, self.labels.get(t.id, ""))), id=f"ticket:{t.id}")
                        for t in self.tickets]
            yield OptionList(*options)
            yield Static("Enter abre · Esc cierra", classes="hint")

    def on_mount(self) -> None:
        listed = self.query_one(OptionList)
        if self.at in self.keys():
            listed.highlighted = self.keys().index(self.at)
        listed.focus()

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        kind, _, item_id = str(event.option.id).partition(":")
        self.dismiss((kind, item_id))


class PendientesScreen(_Dialog):
    """«Te toca» (core/pendientes.py): every step of the list, to mark as done (Enter) or take back, and to open the
    ticket or the decision it names (O). It stays open while the person marks steps; it returns
    ``("abrir", "T-001")`` / ``("abrir", "D-001")`` or ``None``."""

    BINDINGS = [("escape", "cancel", "Cerrar"), ("o", "open_named", "Abrir")]

    def __init__(self, state_dir: Path) -> None:
        super().__init__()
        self.state_dir = state_dir
        self._list = pendientes.Lista()

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("Te toca", classes="title")
            yield Static("", id="pend-note", classes="hint")
            yield OptionList(id="pend-steps")
            yield Static("Enter marca el paso como hecho (otra vez, lo deshace) · O abre el ticket o la decisión que "
                         "nombra · Esc cierra", classes="hint")

    def on_mount(self) -> None:
        self._fill()
        self.query_one(OptionList).focus()

    def _fill(self, keep: int | None = None) -> None:
        self._list = pendientes.load(self.state_dir)
        steps = self.query_one(OptionList)
        steps.clear_options()
        for step in self._list.steps:
            steps.add_option(Option(render.pendientes_option(step), id=str(step.n)))
        note = self.query_one("#pend-note", Static)
        note.update(Text(self._list.note or ("" if self._list.steps else "Nada pendiente."), style="italic"))
        if self._list.steps:
            if keep is None:
                keep = next((s.n - 1 for s in self._list.steps if not s.done), 0)
            steps.highlighted = min(keep, len(self._list.steps) - 1)

    def _current(self) -> pendientes.Step | None:
        index = self.query_one(OptionList).highlighted
        if index is None or not 0 <= index < len(self._list.steps):
            return None
        return self._list.steps[index]

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        step = self._list.steps[event.option_index] if event.option_index < len(self._list.steps) else None
        if step is None:
            return
        try:
            # by the list that was on screen: if the Maestro put a new one meanwhile nothing is marked (the person
            # would be marking a step she did not read)
            pendientes.mark(self.state_dir, [step.n], by="humano", done=not step.done, rev=self._list.rev)
        except pendientes.PendientesError as exc:
            self.app.notify(str(exc), severity="warning", markup=False, timeout=8)
        self._fill(keep=step.n - 1)
        changed = getattr(self.app, "pendientes_changed", None)
        if changed is not None:
            changed()

    def action_open_named(self) -> None:
        step = self._current()
        named = pendientes.named_in(step.text) if step is not None else []
        if not named:
            self.app.notify("Este paso no nombra ningún ticket (T-NNN) ni decisión (D-NNN).", markup=False, timeout=5)
            return
        self.dismiss(("abrir", named[0]))


class DecisionScreen(_Dialog):
    """Answer one decision. Returns the answer text or ``None``."""

    def __init__(self, decision: Decision) -> None:
        super().__init__()
        self.decision = decision

    def compose(self) -> ComposeResult:
        d = self.decision
        with Vertical():
            yield Static(f"Decisión {d.id} (pregunta {d.asked_by})", classes="title")
            yield Static(d.question)
            if d.tickets:
                yield Static("Afecta a: " + ", ".join(d.tickets), classes="hint")
            if d.interim:
                yield Static(f"Mientras no contestes se usa: {d.interim}", classes="hint")
            options = []
            for index, option in enumerate(d.options):
                mark = "  (recomendada)" if option == d.recommended else ""
                options.append(Option(option + mark, id=str(index)))
            yield OptionList(*options)
            yield Input(placeholder="…o escribe otra respuesta y pulsa Enter", id="free")

    def on_mount(self) -> None:
        (self.query_one(OptionList) if self.decision.options else self.query_one(Input)).focus()

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.decision.options[int(event.option.id)])

    @on(Input.Submitted)
    def _typed(self, event: Input.Submitted) -> None:
        if event.value.strip():
            self.dismiss(event.value.strip())


class AskScreen(_Dialog):
    """One thing to write: a note (``lines``: several lines), an amount, a reason. Returns the text or ``None``;
    ``optional``: also ``""``."""

    def __init__(self, title: str, detail: str = "", placeholder: str = "", *, lines: bool = False,
                 optional: bool = False) -> None:
        super().__init__()
        self._title, self._detail, self._placeholder = title, detail, placeholder
        self._lines, self._optional = lines, optional

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self._title, classes="title", markup=False)
            if self._detail:
                yield Static(self._detail, markup=False)
            if self._lines:
                yield LineArea(id="ask", placeholder=self._placeholder)
            else:
                yield Input(id="ask", placeholder=self._placeholder)
            yield Static("Enter lo envía" + (" · Ctrl+J: otra línea" if self._lines else "") + " · Esc cancela",
                         classes="hint")

    def on_mount(self) -> None:
        self.query_one("#ask").focus()

    @on(Input.Submitted)
    @on(LineArea.Submitted)
    def _typed(self, event: Input.Submitted | LineArea.Submitted) -> None:
        event.stop()
        text = event.value.strip()
        if text or self._optional:
            self.dismiss(text)


class ChooseScreen(_Dialog):
    """One of a few things. Returns the id of the chosen one or ``None``."""

    def __init__(self, title: str, options: list[tuple[str, str]]) -> None:
        super().__init__()
        self._title, self._options = title, options

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self._title, classes="title", markup=False)
            yield OptionList(*[Option(Text(label), id=key) for key, label in self._options])
            yield Static("Enter elige · Esc cancela", classes="hint")

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)


class TicketScreen(_Dialog):
    """A ticket with its delivery and what can be done with it. Returns an action id or ``None``."""

    ACTIONS = {
        "deliveries": "Ver entregas y adjuntos",
        "integrate": "Integrar en la rama del proyecto (un commit, compuertas, sin push)",
        "integrate_all": "Integrar todos",
        "approve": "Aprobar (se cierra si no le queda trabajo sin integrar)",
        "requeue": "Devolver a la cola (se reanuda donde quedó)",
        "reassign": "Reasignar a otro motor (autor o revisor)",
        "budget": "Subir el presupuesto (vuelve a la cola)",
        acciones.NOTE: "Dejar una nota a su autor",
        acciones.RESOLVE: "Dar por resuelto un hallazgo",
        acciones.GATES: "Repetir solo sus compuertas (sin turno del autor)",
        "cancel": "Cancelar el ticket",
        "close": "Cerrar esta ventana",
    }

    def __init__(self, ticket: Ticket, delivered: int = 0, waiting: int = 0) -> None:
        super().__init__()
        self.ticket = ticket
        #: how many reports and attachments it has: they open from here
        self.delivered = delivered
        #: how many tickets «Integrar todos» would look at (core/lote.py ``count``): offered from two on
        self.waiting = waiting

    def offered(self) -> list[str]:
        """What this ticket's dialog offers, in order: the rules are the phone's too (core/acciones.py)."""
        out = ["deliveries"] if self.delivered else []
        more = acciones.more_actions(self.ticket)
        for action in acciones.actions(self.ticket):
            if action == "cancel":              # the one that ends it, last
                out += more
                more = []
            out.append(action)
            if action == "integrate" and self.waiting >= 2:
                out.append("integrate_all")
        return out + more + ["close"]

    def compose(self) -> ComposeResult:
        t = self.ticket
        with Vertical():
            yield Static(f"{t.id} · {t.state_label()}", classes="title")
            yield RichLog(wrap=True, markup=False, id="ticket-body")
            counts = {"deliveries": self.delivered, "integrate_all": self.waiting,
                      acciones.RESOLVE: len(acciones.open_findings(t))}
            yield OptionList(*[Option(self.ACTIONS[a] + (f" ({counts[a]})" if a in counts else ""), id=a)
                               for a in self.offered()])

    def on_resize(self) -> None:
        """The actions always stay on screen: on a short terminal it is the ticket's text that gives way."""
        room = int(self.size.height * 0.9) - len(self.offered()) - 8    # the frames, the padding and the title
        self.query_one("#ticket-body", RichLog).styles.height = max(3, min(18, room))

    def on_mount(self) -> None:
        body = self.query_one("#ticket-body", RichLog)
        for item in render.ticket_card(self.ticket):
            body.write(item)
        if self.ticket.delivery:
            try:
                text = Path(self.ticket.delivery).read_text(encoding="utf-8")
            except OSError:
                text = ""
            if text:
                body.write(Text("\n— entrega —", style="grey62"))
                body.write(Markdown(text[:12000]))
        body.scroll_home(animate=False)
        self.query_one(OptionList).focus()

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(None if event.option.id == "close" else event.option.id)


class DeliveriesScreen(_Dialog):
    """What a ticket handed over: reports and verdicts are read here; images, GIFs and the rest open with
    whatever the system uses for them."""

    def __init__(self, ticket_id: str, state_dir: Path) -> None:
        super().__init__()
        self.ticket_id, self.state_dir = ticket_id, state_dir
        self.files = deliveries.files_of(state_dir, ticket_id)

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(f"Entregas y adjuntos de {self.ticket_id}", classes="title")
            options = [Option(Text(deliveries.describe(path, self.state_dir)), id=f"f{index}")
                       for index, path in enumerate(self.files)]
            options.append(Option("Abrir la carpeta en el explorador de archivos", id="folder"))
            yield OptionList(*options)
            yield Static("Enter: los informes se leen aquí; imágenes, vídeo y PDF se abren con su programa; "
                         "lo demás se señala en su carpeta, sin abrirlo · Esc cierra", classes="hint")

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id == "folder":
            own = deliveries.attachments_dir(self.state_dir, self.ticket_id)
            error = deliveries.open_with_system(own if own.is_dir() else deliveries.folder(self.state_dir))
        else:
            path = self.files[int(str(event.option.id)[1:])]
            if path.suffix.lower() in deliveries.TEXT_SUFFIXES:
                try:
                    text = deliveries.read_text(path)
                except OSError as exc:
                    self.app.notify(str(exc), severity="error", markup=False)
                    return
                body = text if path.suffix.lower() == ".md" else "```\n" + text + "\n```"
                self.app.push_screen(TextScreen(path.name, body, hint="Esc vuelve a la lista"))
                return
            if deliveries.opens_by_itself(path):
                error = deliveries.open_with_system(path)
            else:
                # a script, a program, a shortcut, a web page: whatever an agent left is shown, never started
                error = deliveries.reveal(path)
                if not error:
                    self.app.notify("No se abre desde orq: lo señalo en su carpeta.", markup=False)
        if error:
            self.app.notify(f"No se pudo abrir: {error}", severity="error", markup=False)


HELP = """\
# orq

Escribe abajo y pulsa **Enter** para hablar con el Maestro. Él reparte el trabajo en tickets.

**Vista de esquema** (la de inicio): arriba el Maestro; debajo, una columna por ticket abierto y,
dentro, una tarjeta por agente con su rol, modelo, esfuerzo, estado, lo que hace, tokens y skill.
Al pie de cada columna, los archivos que tocaron y lo entregado. **Vista de tabla**: los mismos
datos en filas, más densa. **F6** cambia entre las dos.

| Tecla | Qué hace |
| --- | --- |
| **F2** | Elegir el Maestro: primero motor y modelo, Enter, y después el esfuerzo |
| **F3** | Lo que te espera: decisiones, entregas por aprobar, tickets parados |
| **F4** | Ampliar o reducir la conversación con el Maestro (en la tabla, el registro) |
| **F5** | Volver a medir las cuotas |
| **F6** | Cambiar entre esquema y tabla |
| **F7** | «Te toca»: lo que el Maestro dice que tienes que hacer. Enter marca un paso como hecho; O abre el ticket o la decisión que nombra |
| **Tab** | Recorrer el Maestro, los tickets y sus agentes |
| **Flechas** | Izquierda y derecha cambian de columna; arriba y abajo, de tarjeta |
| **Enter** | En la línea de mensaje: enviarlo. Sobre un agente: su detalle (actividad, archivos, cómo retomarlo). Sobre un ticket: ver sus entregas y adjuntos (informes, capturas, GIF), integrarlo en la rama del proyecto, aprobarlo, devolverlo a la cola, reasignarlo, subirle el presupuesto, dejarle una nota, dar por resuelto un hallazgo, repetir sus compuertas o cancelarlo |
| **Ctrl+K** | Detener el agente seleccionado |
| **Esc** | Volver a la línea de mensaje |
| **Ctrl+Q** | Salir |

**Al escribir un mensaje**

| Tecla | Qué hace |
| --- | --- |
| **Ctrl+J** | Otra línea, sin enviar (también Mayús+Enter, si tu terminal lo distingue de Enter). El texto pegado conserva sus saltos |
| **Arriba / Abajo** | Desde la primera línea, lo que enviaste antes; desde la última, de vuelta a lo que escribías |
| **Tab** | Con sugerencias a la vista (al escribir `/` o `T-`), completa. Las flechas eligen otra y entonces Enter también la completa; Esc las cierra |

Lo que dejas a medias se guarda y sigue ahí al volver a abrir orq.

**Órdenes en la línea de mensaje**

| Orden | Qué hace |
| --- | --- |
| `/nuevo` | Conversación nueva, con el contexto limpio. La anterior queda guardada |
| `/sesiones` | Lista las conversaciones del proyecto y abre la que elijas, con el Maestro que la llevaba |
| `/compactar` | El Maestro resume la conversación y sigue en una sesión limpia: libera contexto sin perder el hilo |
| `/contexto` | Cuánto contexto lleva usado el Maestro y qué tramos tiene la conversación |
| `/memoria` | Lo que orq recuerda del proyecto entre conversaciones. `/memoria <hecho>` añade uno |
| `/init` | Pide al Maestro que explore el proyecto y llene la memoria |
| `/renombrar <título>` | Cambia el título de la conversación |
| `/maestro` | Elegir el Maestro (igual que F2) |
| `/parar` | Corta el turno del Maestro |
| `/cuota`, `/ayuda`, `/salir` | Medir cuotas, esta ayuda, salir |

**Cambiar de Maestro a mitad de una conversación.** Dentro del mismo motor (de Opus a Fable, o de un
esfuerzo a otro) la sesión continúa tal cual. Entre motores (de Claude a Gemini o a un modelo local)
el que sale escribe un resumen y el que entra empieza con ese resumen, los últimos mensajes literales
y el estado de los tickets.

**Colores.** Naranja es un modelo de Anthropic, azul uno de Google, verde uno de OpenAI y violeta
uno de Qwen (los locales, que corren en este ordenador: sin cuota y sin que el código salga). La barra
junto al modelo es el esfuerzo, de una a cinco celdas. La estrella de la cabecera titila mientras
hay agentes trabajando, y por la línea de cada columna corre una luz: baja cuando el trabajo se acaba
de repartir y sube mientras el agente informa.

**Columnas de la tabla.** *Lab*: quién entrenó el modelo, [A] Anthropic, [G] Google, [O] OpenAI.
*Vía*: el CLI que lo ejecuta. *Estado*: PENSANDO, HERRAMIENTA, ESPERA PROCESO (un comando largo
sigue en marcha), SUBAGENTE, SILENCIO (sin señales desde hace rato), CORTADO POR CUOTA, ENTREGO,
FALLO. *Ctx*: cuánto de su ventana de contexto lleva usado.

Desde otra terminal: `orq status`, `orq ticket new ...`, `orq run <id>`, `orq models`.
"""


class HelpScreen(_Dialog):
    def compose(self) -> ComposeResult:
        with Vertical():
            log = RichLog(wrap=True, markup=False)
            log.styles.height = 30
            yield log
            yield Static("Esc cierra", classes="hint")

    def on_mount(self) -> None:
        self.query_one(RichLog).write(Markdown(HELP))


class AgentDetailScreen(_Dialog):
    """Everything about one agent: who it is, what it touched and its activity, kept up to date."""

    DEFAULT_CSS = """
    AgentDetailScreen > Vertical { width: 94%; max-width: 94%; height: 92%; max-height: 92%; }
    AgentDetailScreen #agent-facts { height: auto; max-height: 12; margin-bottom: 1; }
    AgentDetailScreen RichLog { height: 1fr; border: round $panel; }
    """

    def __init__(self, fleet, logs: dict, agent_key: str) -> None:
        super().__init__()
        self._fleet = fleet
        self._logs = logs
        self.agent_key = agent_key
        self._written = 0

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("", id="agent-title", classes="title")
            yield Static("", id="agent-facts")
            yield RichLog(wrap=True, markup=False, max_lines=5000, id="agent-log")
            yield Static("Esc cierra · se actualiza solo", classes="hint")

    def on_mount(self) -> None:
        self._refresh()
        self.set_interval(1.0, self._refresh)
        self.query_one("#agent-log", RichLog).focus()

    def _refresh(self) -> None:
        import time as _time

        view = self._fleet.agents.get(self.agent_key)
        self.query_one("#agent-title", Static).update(render.agent_title(view, _time.time()))
        self.query_one("#agent-facts", Static).update(render.agent_facts(view))
        buffer = list(self._logs.get(self.agent_key, ()))
        log = self.query_one("#agent-log", RichLog)
        if len(buffer) < self._written:          # the buffer dropped old lines: start over
            log.clear()
            self._written = 0
        for item in buffer[self._written:]:
            log.write(item)
        self._written = len(buffer)

