"""What changed in orq, told once to every Maestro that was already working when orq was updated.

``src/orq/NOVEDADES.md`` has one section per version, newest first, written for a Maestro: what it can do
now and with which command, what no longer happens, what habit it can drop. Each project remembers the
last version its Maestro heard about (``state/<proyecto>/maestro.json``); the first message after an
update carries only what is newer, whatever the engine.

A Maestro that starts a new conversation needs no news: its instructions are already the current ones.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .. import __version__
from .mailbox import atomic_write_text

FILE = Path(__file__).resolve().parent.parent / "NOVEDADES.md"
#: what a project that never heard any news is assumed to know: the version before NOVEDADES existed
BEFORE_NEWS = "0.1.0"
_HEAD = re.compile(r"^##\s+(\d+(?:\.\d+)*)\s*(?:\((.*?)\))?\s*$")


@dataclass
class Entry:
    version: str
    date: str
    text: str


def key(version: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in version.strip().split("."))
    except ValueError:
        return (0,)


def entries(text: str | None = None) -> list[Entry]:
    """Every version's section, newest first."""
    if text is None:
        try:
            text = FILE.read_text(encoding="utf-8")
        except OSError:
            return []
    out: list[Entry] = []
    current: Entry | None = None
    lines: list[str] = []
    for line in text.splitlines():
        found = _HEAD.match(line)
        if found:
            if current is not None:
                current.text = "\n".join(lines).strip()
                out.append(current)
            current, lines = Entry(found[1], found[2] or "", ""), []
        elif current is not None:
            lines.append(line)
    if current is not None:
        current.text = "\n".join(lines).strip()
        out.append(current)
    out.sort(key=lambda e: key(e.version), reverse=True)
    return out


def since(seen: str, upto: str = __version__, text: str | None = None) -> list[Entry]:
    """What is newer than ``seen`` and not newer than the installed version, newest first."""
    return [e for e in entries(text) if key(seen) < key(e.version) <= key(upto)]


def _state(state_dir: Path) -> Path:
    return state_dir / "maestro.json"


def seen(state_dir: Path) -> str:
    try:
        return str(json.loads(_state(state_dir).read_text(encoding="utf-8")).get("seen_version") or BEFORE_NEWS)
    except (OSError, ValueError, AttributeError):
        return BEFORE_NEWS


def mark_seen(state_dir: Path, version: str = __version__) -> None:
    path = _state(state_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data["seen_version"] = version
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))


def pending(state_dir: Path) -> list[Entry]:
    return since(seen(state_dir))


def render(found: list[Entry], heard: str) -> str:
    """The block a Maestro reads before the person's message."""
    versions = f"{heard} → {found[0].version}" if found else __version__
    parts = [f"[novedades de orq] orq se actualizó mientras trabajabas ({versions}). Lo que cambia para ti, "
             f"de lo más nuevo a lo más antiguo; tus instrucciones ya lo recogen:"]
    for entry in found:
        parts.append(f"## {entry.version}" + (f" ({entry.date})" if entry.date else "") + "\n" + entry.text)
    parts.append("Si quieres releerlas: `orq novedades`.")
    return "\n\n".join(parts)
