"""What the Maestro hears without asking, and messages between sessions.

Before, a Maestro acted only when someone told it something: to know whether the CI had finished it had to
poll in the background, and it could not write to another project's session, so the person carried the
messages. Now:

- **Buzón.** Each project has an inbox (``state/<proyecto>/buzon``). ``orq say --to <sesión> "…"`` leaves a
  message there, and so does ``orq say`` when that project's session is already open (it used to refuse). The
  session hands each message to its Maestro.
- **Eventos.** The session watches what a Maestro used to poll for and tells it in one message: a lock someone
  else held (the CI takes ``unity``) is free again, if this project cares about that lock; a permission request
  has waited more than 10 minutes.
"""

from __future__ import annotations

import itertools
import json
import time
import uuid
from pathlib import Path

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
    waits to be integrated."""
    from . import locks
    from .models import TERMINAL_STATES

    names = list(profile.locks)
    for gate in profile.gates.values():
        names += gate.locks
    for ticket in tickets:
        if ticket.state not in TERMINAL_STATES:
            names += locks_needed(ticket)
    return {locks.norm(n) for n in names if n.strip()}


class Watcher:
    """What changed since it last looked: locks freed, permissions waiting too long."""

    def __init__(self, project: str) -> None:
        self.project = project
        self.holds: dict[str, dict] | None = None
        self.told_permissions: set[str] = set()

    def events(self, state_dir: Path, now: float | None = None, *, wanted: set[str]) -> list[str]:
        """``wanted``: the locks this project cares about (``relevant_locks``); other releases are not told."""
        from . import locks
        from .mailbox import DecisionStore

        now = now or time.time()
        out: list[str] = []
        holds = {k: dict(v) for k, v in (locks._load().get("holds") or {}).items()}
        if self.holds is not None:
            for name, before in self.holds.items():
                holder = str(before.get("holder") or "")
                if name in holds or name not in wanted or holder.startswith(f"orq {self.project} "):
                    continue                # still held, nothing to this project, or one of its own tickets had it
                since = time.strftime("%H:%M", time.localtime(float(before.get("since") or now)))
                out.append(f"el cerrojo «{name}» quedó libre (lo tenía {holder} desde las {since}"
                           + (f", para {before.get('purpose')}" if before.get("purpose") else "") + ")")
        self.holds = holds
        try:
            pending = DecisionStore(Path(state_dir) / "decisions").pending()
        except Exception:
            pending = []
        for decision in pending:
            if decision.kind != "permiso" or decision.id in self.told_permissions:
                continue
            if now - float(decision.created or now) >= PERMISSION_STALE_S:
                self.told_permissions.add(decision.id)
                out.append(f"{decision.id} lleva {int((now - decision.created) / 60)} min sin respuesta: "
                           f"{decision.question.splitlines()[0][:160]}")
        return out


def message(events: list[str], letters: list[dict]) -> str:
    """One message for the Maestro with everything new, so that it costs one turn."""
    parts = []
    for letter in letters:
        parts.append(f"[mensaje de {letter.get('from') or 'otra sesión'}] {letter.get('text') or ''}".strip())
    if events:
        parts.append("[aviso de orq] " + ("; ".join(events) if len(events) > 1 else events[0]) + ".")
    return "\n\n".join(parts)
