"""What the Maestro hears without asking, and messages between sessions.

Before, a Maestro acted only when someone told it something: to know whether the CI had finished it had to
poll in the background, and it could not write to another project's session, so the person carried the
messages. Now:

- **Buzón.** Each project has an inbox (``state/<proyecto>/buzon``). ``orq say --to <sesión> "…"`` leaves a
  message there, and so does ``orq say`` when that project's session is already open (it used to refuse). The
  session hands each message to its Maestro.
- **Eventos.** The session watches what a Maestro used to poll for: a lock someone else held (the CI takes
  ``unity``) is free again, if this project cares about that lock; a permission request has waited more than
  10 minutes.

Both reach the Maestro through ``core/avisos.py``, grouped with the rest of orq's notices.
"""

from __future__ import annotations

import itertools
import json
import time
import uuid
from pathlib import Path

from .resultado import CITED, _line, quoted

_SEQ = itertools.count()

#: a permission request unanswered this long is worth telling the Maestro
PERMISSION_STALE_S = 10 * 60


def inbox(state_dir: Path) -> Path:
    return Path(state_dir) / "buzon"


def post(state_dir: Path, text: str, sender: str) -> Path:
    folder = inbox(state_dir)
    folder.mkdir(parents=True, exist_ok=True)
    # ordered by name: the time, then this process's own count (Windows' clock can give two the same instant)
    path = folder / f"{time.time_ns():020d}-{next(_SEQ):06d}-{uuid.uuid4().hex[:6]}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"ts": time.time(), "from": sender, "text": text}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return path


def take(state_dir: Path) -> list[dict]:
    """The messages waiting, oldest first; each is taken once."""
    folder = inbox(state_dir)
    out = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
            path.unlink()
        except (OSError, ValueError):
            continue
    return out


def relevant_locks(profile, tickets, locks_needed) -> set[str]:
    """The locks whose release is worth a turn of this project's Maestro: locks are shared by every project on
    the computer. Those the project declares (its own and its gates') and those an open ticket needs.
    ``locks_needed`` is ``Scheduler.locks_needed``: the ticket's own, plus those of ``[integrate]`` only while it
    waits to be integrated. As core/locks.py knows them: its ``main`` is not that of another project."""
    from .models import TERMINAL_STATES

    names = list(profile.locks)
    for gate in profile.gates.values():
        names += gate.locks
    for ticket in tickets:
        if ticket.state not in TERMINAL_STATES:
            names += locks_needed(ticket)
    return set(profile.lock_keys(names))


class Watcher:
    """What changed since it last looked: locks freed, permissions waiting too long."""

    def __init__(self, project: str) -> None:
        self.project = project
        self.holds: dict[str, dict] | None = None
        self.told_permissions: set[str] = set()

    def events(self, state_dir: Path, now: float | None = None, *, wanted: set[str]) -> list[str]:
        """Both kinds: locks freed, then permissions waiting."""
        return self.freed_locks(wanted, now) + self.stale_permissions(state_dir, now)

    def freed_locks(self, wanted: set[str], now: float | None = None) -> list[str]:
        """``wanted``: the locks this project cares about (``relevant_locks``); other releases are not told."""
        from . import locks

        now = now or time.time()
        out: list[str] = []
        try:
            holds = {k: dict(v) for k, v in (locks._look().get("holds") or {}).items()}
        except OSError:
            return []       # not known is not free: what was held is kept, and the next look compares with it
        if self.holds is not None:
            for name, before in self.holds.items():
                holder = str(before.get("holder") or "")
                ours = [n for n in wanted if locks.clash(n, name)]
                free = any(all(not locks.clash(n, held) for held in holds) for n in ours)
                if not free or holder.startswith(f"orq {self.project} "):
                    continue                # nothing to this project, still held, or one of its own tickets had it
                since = time.strftime("%H:%M", time.localtime(float(before.get("since") or now)))
                # who takes a lock names itself and says what for: its words
                out.append(f"el cerrojo «{locks.label(name)}» quedó libre (lo tenía {_line(holder, 80)} desde las "
                           f"{since})."
                           + (f" Era para:\n{quoted(before['purpose'])}\n{CITED}" if before.get("purpose") else ""))
        self.holds = holds
        return out

    def stale_permissions(self, state_dir: Path, now: float | None = None) -> list[str]:
        from .mailbox import DecisionStore

        now = now or time.time()
        out: list[str] = []
        try:
            pending = DecisionStore(Path(state_dir) / "decisions").pending()
        except Exception:
            pending = []
        for decision in pending:
            if decision.kind != "permiso" or decision.id in self.told_permissions:
                continue
            if now - float(decision.created or now) >= PERMISSION_STALE_S:
                self.told_permissions.add(decision.id)
                first = next((line for line in decision.question.splitlines() if line.strip()), "")
                out.append(f"{decision.id} lleva {int((now - decision.created) / 60)} min sin respuesta:\n"
                           f"{quoted(first)}\n{CITED}")
        return out


def letter_text(letter: dict) -> str:
    """A message from another session, as the Maestro reads it."""
    return f"[mensaje de {letter.get('from') or 'otra sesión'}] {letter.get('text') or ''}".strip()
