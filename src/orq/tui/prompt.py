"""The message box: several lines, what was sent before, a draft that survives, and suggestions while writing.

Enter sends, as it always did; Ctrl+J (and Shift+Enter, in the terminals that tell it apart from Enter) breaks the
line, and pasted text keeps its line breaks without sending anything. The arrows leave the text only from its first or
last line. Every other key of the interface (Esc, Tab, F1 to F12, Ctrl+K, Ctrl+Q) goes on to it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.message import Message
from textual.widgets import Static, TextArea

from ..core.events import shorten
from ..core.mailbox import atomic_write_text

#: how many sent messages are kept for the arrows
HISTORY = 50
#: how long after the last key the draft is written
DRAFT_S = 0.5
#: how many suggestions are shown at once
SHOWN = 6

#: the orders of the message line (tui/app.py ``_command``): name, what it does, and its other names
ORDERS: list[tuple[str, str, tuple[str, ...]]] = [
    ("nuevo", "conversación nueva, con el contexto limpio", ("new", "clear", "limpiar")),
    ("sesiones", "abre otra conversación del proyecto", ("retomar", "resume", "historial", "continuar")),
    ("compactar", "resume la conversación y sigue en una sesión limpia", ("compact", "resumir")),
    ("contexto", "cuánto contexto lleva usado el Maestro", ("context", "ctx")),
    ("memoria", "lo que orq recuerda del proyecto; con un hecho detrás, lo añade", ("memory", "recordar")),
    ("plan", "el Maestro planifica sin cambiar nada y te pide aprobar el plan", ("planificar",)),
    ("goal", "el Maestro sigue hasta que se cumpla la condición", ("objetivo", "meta")),
    ("parar", "corta el turno del Maestro", ("stop",)),
    ("maestro", "elige el Maestro (F2)", ("model", "modelo")),
    ("init", "el Maestro explora el proyecto y llena la memoria", ()),
    ("renombrar", "cambia el título de la conversación", ("rename", "titulo", "título")),
    ("cuota", "vuelve a medir las cuotas (F5)", ("quota",)),
    ("rc", "control desde el teléfono", ("remoto", "telefono", "teléfono")),
    ("ayuda", "esta ayuda (F1)", ("help",)),
    ("salir", "cierra orq", ("quit", "exit")),
]

_ORDER = re.compile(r"/(\w*)$")
_TICKET = re.compile(r"(?:^|[^\w-])([Tt]-\d*)$")


def suggestions(before: str, first_line: bool, tickets: list[tuple[str, str]]) -> tuple[str, list[tuple[str, str]]]:
    """What the word being written may be: ``(that word, [(what replaces it, what it is)])``. ``before``: its line up to
    the cursor. An order only opens a message; nothing is suggested for one already written whole."""
    order = _ORDER.fullmatch(before) if first_line else None
    if order:
        typed = order[1].lower()
        if any(typed == name for name, _, _ in ORDERS):
            return before, []
        named = [(f"/{name}", what) for name, what, _ in ORDERS if name.startswith(typed)]
        other = [(f"/{name}", what) for name, what, more in ORDERS
                 if typed and not name.startswith(typed) and any(m.startswith(typed) for m in more)]
        return before, named + other
    ticket = _TICKET.search(before)
    if ticket:
        typed = ticket[1].upper()
        return ticket[1], [(tid, title) for tid, title in tickets if tid.startswith(typed) and tid != typed]
    return "", []


class LineArea(TextArea, inherit_bindings=False):
    """A text area where Enter sends. Without the keys of Textual's own that orq uses for something else."""

    BINDINGS = [
        *(b for b in TextArea.BINDINGS if b.key not in ("f6", "f7")),
        Binding("ctrl+j,shift+enter", "newline", "Otra línea", show=False),
    ]
    DEFAULT_CSS = """
    LineArea { height: auto; min-height: 3; max-height: 8; }
    LineArea:focus { background-tint: $foreground 5%; }
    """

    class Submitted(Message):
        def __init__(self, area: "LineArea", value: str) -> None:
            super().__init__()
            self.area, self.value = area, value

        @property
        def control(self) -> "LineArea":
            return self.area

    def __init__(self, text: str = "", **kwargs) -> None:
        super().__init__(text, highlight_cursor_line=False, **kwargs)

    @property
    def value(self) -> str:
        return self.text

    @value.setter
    def value(self, text: str) -> None:
        self.load_text(text)
        self.move_cursor(self.document.end)

    def action_newline(self) -> None:
        self._replace_via_keyboard("\n", *self.selection)

    def _submit(self) -> None:
        self.post_message(self.Submitted(self, self.text))

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self._submit()

    async def _on_paste(self, event: events.Paste) -> None:
        """Pasted line breaks are text, whatever the system that copied them ended its lines with."""
        event.stop()
        event.prevent_default()
        text = event.text.replace("\r\n", "\n").replace("\r", "\n")
        if done := self._replace_via_keyboard(text, *self.selection):
            self.move_cursor(done.end_location)


class Suggestions(Static):
    """The list over the message box, there only while there is something to suggest."""

    DEFAULT_CSS = """
    Suggestions { display: none; height: auto; background: $boost; padding: 0 2; }
    """

    def show(self, items: list[tuple[str, str]], at: int | None) -> None:
        self.display = bool(items)
        if not items:
            return
        first = max(0, (at or 0) - SHOWN + 1)
        out = Text(no_wrap=True, overflow="ellipsis")
        for index, (name, what) in enumerate(items[first:first + SHOWN], start=first):
            out.append(("› " if index == at else "  ") + f"{name:<12}", style="bold reverse" if index == at else "bold #5fd7ff")
            out.append(f" {shorten(what, 90)}\n", style="grey62")
        left = len(items) - SHOWN
        out.append("Tab completa · flechas eligen · Esc cierra" + (f" · {left} más" if left > 0 else ""), style="grey50")
        self.update(out)


class PromptBox(LineArea):
    """The line to the Maestro. ``store``: the file with the draft and what was sent; ``tickets``: the ones to
    suggest, as ``(id, title)``; ``panel``: where the suggestions are drawn."""

    def __init__(self, store: Path, tickets: Callable[[], list[tuple[str, str]]], panel: Suggestions, **kwargs) -> None:
        super().__init__(**kwargs)
        self._store, self._tickets, self._panel = store, tickets, panel
        #: what was sent, oldest first; ``_at`` is the one on screen, None while writing something of one's own
        self.sent: list[str] = []
        self._at: int | None = None
        self._own = ""                      # what was being written when the arrows left it
        self._word = ""
        self._items: list[tuple[str, str]] = []
        self._pick: int | None = None       # None until an arrow chooses: Enter sends what is written
        self._closed_on: str | None = None  # the text whose suggestions the person closed
        self._saved: tuple[str, list[str]] | None = None
        self._timer = None

    # -- draft and history ---------------------------------------------------------------------------------

    def on_mount(self) -> None:
        try:
            data = json.loads(self._store.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        sent, draft = data.get("sent"), data.get("draft")
        self.sent = [s for s in sent if isinstance(s, str)][-HISTORY:] if isinstance(sent, list) else []
        if isinstance(draft, str) and draft and not self.text:
            self._put(draft)
        self._saved = (self.draft, list(self.sent))

    @property
    def draft(self) -> str:
        """What is being written, also while the arrows show something sent before."""
        self._look()
        return self.text if self._at is None else self._own

    def save(self) -> None:
        now = (self.draft, list(self.sent))
        if now == self._saved:
            return
        try:
            atomic_write_text(self._store, json.dumps({"draft": now[0], "sent": now[1]}, ensure_ascii=False))
            self._saved = now
        except OSError:
            pass                            # a draft that cannot be kept never stops anyone from writing

    def on_text_area_changed(self) -> None:
        self._look()
        self._suggest()
        if self._timer is not None:
            self._timer.stop()
        self._timer = self.set_timer(DRAFT_S, self.save)

    def on_blur(self) -> None:
        self.save()

    def on_unmount(self) -> None:
        self.save()

    def _put(self, text: str) -> None:
        self._closed_on = text              # nobody is writing it: nothing to suggest
        self.value = text

    def _look(self) -> None:
        """Something sent before that was edited is one's own text from then on."""
        if self._at is not None and self.text != self.sent[self._at]:
            self._at = None

    def _submit(self) -> None:
        text = self.text.strip()
        if text and (not self.sent or self.sent[-1] != text):
            self.sent = [*self.sent, text][-HISTORY:]
        self._at, self._own = None, ""
        super()._submit()
        self.value = ""
        self._suggest()
        self.save()

    def _older(self) -> bool:
        if not self.sent or self._at == 0 or not self.navigator.is_first_wrapped_line(self.cursor_location):
            return False
        if self._at is None:
            self._own, self._at = self.text, len(self.sent)
        self._at -= 1
        self._put(self.sent[self._at])
        return True

    def _newer(self) -> bool:
        if self._at is None or not self.navigator.is_last_wrapped_line(self.cursor_location):
            return False
        if self._at + 1 < len(self.sent):
            self._at += 1
            self._put(self.sent[self._at])
        else:
            self._at = None
            self._put(self._own)
        return True

    # -- suggestions ---------------------------------------------------------------------------------------

    def _suggest(self) -> None:
        row, column = self.cursor_location
        word, items = "", []
        if self._at is None and self.text and self.text != self._closed_on and self.selection.is_empty:
            word, items = suggestions(self.document.get_line(row)[:column], row == 0, self._tickets())
        if items != self._items:
            self._pick = None
        self._word, self._items = word, items
        self._panel.show(items, self._pick)

    def on_text_area_selection_changed(self) -> None:
        self._suggest()

    def _complete(self) -> None:
        name = self._items[self._pick or 0][0]
        row, column = self.cursor_location
        self._replace_via_keyboard(name + " ", (row, column - len(self._word)), (row, column))
        self._suggest()

    async def _on_key(self, event: events.Key) -> None:
        # two keys may arrive before the text's own notice of the first: look at the text as it is now
        self._look()
        if event.key in ("tab", "up", "down", "enter", "escape"):
            self._suggest()
        used = False
        if event.key == "escape" and self._items:
            self._closed_on = self.text
            self._suggest()                 # and Esc goes on to do what it always does
        elif event.key == "tab" and self._items or event.key == "enter" and self._items and self._pick is not None:
            self._complete()
            used = True
        elif event.key in ("up", "down") and self._items:
            step = 1 if event.key == "down" else -1
            start = self._pick if self._pick is not None else (-1 if step == 1 else 0)
            self._pick = (start + step) % len(self._items)
            self._panel.show(self._items, self._pick)
            used = True
        elif event.key == "up":
            used = self._older()
        elif event.key == "down":
            used = self._newer()
        if used:
            event.stop()
            event.prevent_default()
