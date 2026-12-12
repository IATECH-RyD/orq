"""What the person has to do: the list «Te toca», kept where every orq looks at it.

The Maestro ends its answers with an ordered list of what the person must do («1. Ahora: …  2. Cuando te
avise: …»), and that list gets lost: ticket notices and locks cover it and the conversation moves on. Here it
lives apart from the conversation, as one JSON file in the session's state folder (``pendientes.json``, written
atomically like the mailbox), and ``orq status`` and the interface show it pinned:

- the Maestro publishes it with ``orq pendientes poner "<paso>" …`` (every call replaces the whole list: what no
  longer applies is not repeated) and empties it with ``orq pendientes limpiar``;
- the person marks what she did (``orq pendientes hecho <n>``, or the interface's F7), and may take it back;
- who may do what is decided in ``core/caller.py`` (``pendientes_refusal``).

The text of a step is plain text: nothing in it is interpreted (no markup, no commands, no control characters
that could move a terminal). A file that cannot be read (half-written by hand, corrupt) is an empty list plus a
note: it never breaks ``orq status`` or the interface, and the next ``poner`` writes a good one.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .mailbox import atomic_write_text

FILE = "pendientes.json"
#: at most this many steps, and this many characters in each
MAX_STEPS = 12
MAX_CHARS = 300

#: a ticket or a decision a step names, to open it from the interface
_NAMED = re.compile(r"(?<![A-Za-z0-9])([TD])-(\d{1,6})(?![A-Za-z0-9])")


class PendientesError(ValueError):
    """The request cannot be done: said to the caller as it is."""


@dataclass
class Step:
    n: int
    text: str
    by: str = ""
    at: float = 0.0
    done: bool = False
    done_by: str = ""
    done_at: float = 0.0

    def to_json(self) -> dict:
        return {"n": self.n, "text": self.text, "by": self.by, "at": self.at, "done": self.done,
                "done_by": self.done_by, "done_at": self.done_at}


@dataclass
class Lista:
    """The list as read. ``rev`` changes with every ``poner``/``limpiar``, so that a mark made on a screen that
    showed an older list is not applied to the steps of a new one (step 2 is not the same step any more)."""

    steps: list[Step] = field(default_factory=list)
    rev: str = ""
    updated: float = 0.0
    #: why the file could not be read (an empty list then); empty when it was fine or did not exist
    note: str = ""

    def pending(self) -> list[Step]:
        return [s for s in self.steps if not s.done]

    def done_count(self) -> int:
        return sum(1 for s in self.steps if s.done)


def path_of(state_dir: Path) -> Path:
    return Path(state_dir) / FILE


def stamp(state_dir: Path) -> tuple[int, int] | None:
    """(modified, size) of the file, or None when there is none: what the interface compares to see a change made
    from outside without reading the file every second."""
    try:
        info = path_of(state_dir).stat()
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size)


def clean(text: object) -> str:
    """One step's text: whitespace and control characters (a line break, a tab, an escape sequence) collapse to
    single spaces. It is never interpreted afterwards; this only keeps it on one line and harmless to a terminal."""
    kept = "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") or c.isspace() else c for c in str(text))
    return " ".join(kept.split())


def check_steps(texts: list[str]) -> list[str]:
    """The texts of a new list, cleaned and checked against the limits; ``PendientesError`` with what is wrong."""
    if len(texts) > MAX_STEPS:
        raise PendientesError(f"demasiados pasos: {len(texts)}; el máximo son {MAX_STEPS}. Junta o quita los que no "
                              f"sean imprescindibles: la lista es lo que la persona tiene que hacer ahora.")
    out = []
    for number, raw in enumerate(texts, start=1):
        text = clean(raw)
        if not text:
            raise PendientesError(f"el paso {number} está vacío: escribe qué tiene que hacer la persona.")
        if len(text) > MAX_CHARS:
            raise PendientesError(f"el paso {number} tiene {len(text)} caracteres; el máximo son {MAX_CHARS}. "
                                  f"Acórtalo: un paso es una acción corta.")
        out.append(text)
    return out


def _parse(raw: object) -> Lista:
    """The list a file holds; ``ValueError`` when it is not one."""
    if not isinstance(raw, dict) or not isinstance(raw.get("steps"), list):
        raise ValueError("no es una lista de pasos")
    steps = []
    for index, item in enumerate(raw["steps"], start=1):
        if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not clean(item["text"]):
            raise ValueError(f"el paso {index} no tiene texto")
        if not isinstance(item.get("done", False), bool):
            raise ValueError(f"el paso {index} no dice si está hecho")
        steps.append(Step(n=index, text=clean(item["text"])[:MAX_CHARS], by=str(item.get("by") or ""),
                          at=_number(item.get("at")), done=bool(item.get("done", False)),
                          done_by=str(item.get("done_by") or ""), done_at=_number(item.get("done_at"))))
    if len(steps) > MAX_STEPS:
        raise ValueError(f"tiene {len(steps)} pasos")
    return Lista(steps=steps, rev=str(raw.get("rev") or ""), updated=_number(raw.get("updated")))


def _number(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def load(state_dir: Path) -> Lista:
    """The list in the state folder. No file is an empty list; a file that cannot be read is an empty list with
    ``note`` saying so (it is not repaired here: reading never writes)."""
    path = path_of(state_dir)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Lista()
    except (OSError, UnicodeDecodeError) as exc:
        return Lista(note=f"no se pudo leer la lista de pendientes ({path.name}: {type(exc).__name__}); se ignora")
    if not text.strip():
        return Lista(note=f"la lista de pendientes ({path.name}) está vacía o a medias; se ignora")
    try:
        return _parse(json.loads(text))
    except ValueError as exc:       # JSONDecodeError is one
        return Lista(note=f"la lista de pendientes ({path.name}) está corrupta ({exc}); se ignora. "
                          f"`orq pendientes poner` o `limpiar` la reescribe")


def _save(state_dir: Path, lista: Lista) -> Lista:
    lista.updated = time.time()
    body = {"version": 1, "rev": lista.rev, "updated": lista.updated, "steps": [s.to_json() for s in lista.steps]}
    atomic_write_text(path_of(state_dir), json.dumps(body, ensure_ascii=False, indent=2))
    return lista


def put(state_dir: Path, texts: list[str], by: str) -> Lista:
    """Replace the whole list by these steps, in this order, all of them still to do. No steps empties it.
    Raises ``PendientesError`` (and writes nothing) if one is empty or past the limits."""
    steps = check_steps(list(texts))
    now = time.time()
    return _save(state_dir, Lista(steps=[Step(n=i, text=t, by=by, at=now) for i, t in enumerate(steps, start=1)],
                                  rev=uuid.uuid4().hex[:12]))


def clear(state_dir: Path, by: str) -> Lista:
    return put(state_dir, [], by)


def _readable(state_dir: Path) -> Lista:
    lista = load(state_dir)
    if lista.note:
        raise PendientesError(lista.note + ". No se puede marcar nada en ella.")
    return lista


def _numbers(lista: Lista, numbers: list[int]) -> list[int]:
    if not numbers:
        raise PendientesError("di qué paso: orq pendientes hecho <n> [<n>…]")
    if not lista.steps:
        raise PendientesError("no hay lista de pendientes: no hay nada que marcar.")
    for number in numbers:
        if not 1 <= number <= len(lista.steps):
            raise PendientesError(f"no hay un paso {number}: la lista tiene {len(lista.steps)} (`orq pendientes ver`).")
    return sorted(set(numbers))


def mark(state_dir: Path, numbers: list[int], by: str, done: bool = True, rev: str | None = None) -> list[Step]:
    """Mark steps as done (or take it back). Every number is checked first: one that does not exist marks none.
    With ``rev``, only if the list is still the one that was shown (the Maestro may have put a new one meanwhile).
    Returns the steps that changed; marking one already in that state changes nothing."""
    lista = _readable(state_dir)
    if rev is not None and rev != lista.rev:
        raise PendientesError("la lista cambió mientras la mirabas: no se marcó nada. Mira la nueva.")
    changed = []
    now = time.time()
    for number in _numbers(lista, numbers):
        step = lista.steps[number - 1]
        if step.done == done:
            continue
        step.done, step.done_by, step.done_at = done, (by if done else ""), (now if done else 0.0)
        changed.append(step)
    if changed:
        _save(state_dir, lista)
    return changed


def named_in(text: str) -> list[str]:
    """The tickets (T-NNN) and decisions (D-NNN) a step names, in the order it names them, once each."""
    seen: list[str] = []
    for letter, digits in _NAMED.findall(text):
        item = f"{letter}-{int(digits):03d}"
        if item not in seen:
            seen.append(item)
    return seen


def lines(lista: Lista, header: str = "Te toca:", indent: str = "  ") -> list[str]:
    """What ``orq status`` shows: the steps still to do with their number in the list (what ``hecho <n>`` takes),
    and how many are already done. Nothing when none is left to do."""
    pending = lista.pending()
    if not pending:
        return []
    out = [header]
    out += [f"{indent}{s.n}. {s.text}" for s in pending]
    if lista.done_count():
        out.append(f"{indent}({lista.done_count()} ya hecho{'s' if lista.done_count() > 1 else ''}: orq pendientes ver)")
    return out


def listing(lista: Lista) -> list[str]:
    """What ``orq pendientes ver`` prints: every step numbered, the done ones marked."""
    if not lista.steps:
        return ["No hay nada pendiente para la persona."]
    width = len(str(len(lista.steps)))
    return [f"{s.n:>{width}}. [{'x' if s.done else ' '}] {s.text}" for s in lista.steps]
