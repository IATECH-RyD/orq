"""The mailbox: tickets and decisions as JSON files, written atomically.

Files on disk are the API between processes: the interface, the Maestro (through
the ``orq`` command) and a person editing by hand all meet here, so no daemon is
needed and nothing is lost when the terminal closes.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from .models import TRANSITIONS, Decision, HistoryItem, Ticket


class MailboxError(Exception):
    pass


def atomic_write_text(path: Path, text: str) -> None:
    """Write through a temp file and rename, so a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    # On Windows the rename fails while another process holds the target open.
    for attempt in range(8):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 7:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.03 * (attempt + 1))


_ID_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]*)-(\d+)$")


class _JsonStore:
    def __init__(self, directory: Path) -> None:
        self.dir = directory
        directory.mkdir(parents=True, exist_ok=True)

    def _path(self, item_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", item_id):
            raise MailboxError(f"identificador no válido: {item_id!r}")
        return self.dir / f"{item_id}.json"

    def ids(self) -> list[str]:
        return sorted(p.stem for p in self.dir.glob("*.json"))

    def next_id(self, prefix: str) -> str:
        highest = 0
        for item_id in self.ids():
            m = _ID_RE.match(item_id)
            if m and m.group(1).upper() == prefix.upper():
                highest = max(highest, int(m.group(2)))
        return f"{prefix.upper()}-{highest + 1:03d}"

    def mtimes(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for p in self.dir.glob("*.json"):
            try:
                out[p.stem] = p.stat().st_mtime
            except OSError:
                continue
        return out


class Mailbox(_JsonStore):
    """Ticket store."""

    def save(self, ticket: Ticket) -> Ticket:
        ticket.updated = time.time()
        from .retro import on_save

        on_save(self.dir.parent, ticket)        # a ticket that just closed leaves its card (core/retro.py)
        atomic_write_text(self._path(ticket.id), ticket.model_dump_json(indent=2))
        return ticket

    def create(self, ticket: Ticket) -> Ticket:
        if self._path(ticket.id).exists():
            raise MailboxError(f"ya existe el ticket {ticket.id}")
        if not ticket.history:
            ticket.history.append(HistoryItem(state=ticket.state, by=ticket.created_by, note="creado"))
        return self.save(ticket)

    def get(self, ticket_id: str) -> Ticket:
        path = self._path(ticket_id)
        if not path.exists():
            raise MailboxError(f"no existe el ticket {ticket_id}")
        # A concurrent writer replaces the file atomically, but an editor may not.
        for attempt in range(3):
            try:
                return Ticket.model_validate_json(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, ValueError):
                if attempt == 2:
                    raise
                time.sleep(0.05)
        raise MailboxError(f"no se pudo leer {ticket_id}")  # pragma: no cover

    def list(self) -> list[Ticket]:
        tickets = []
        for ticket_id in self.ids():
            try:
                tickets.append(self.get(ticket_id))
            except Exception:
                continue  # an unreadable file must not hide the rest
        tickets.sort(key=lambda t: t.created)
        return tickets

    def transition(self, ticket_id: str, new_state: str, note: str = "", by: str = "orq",
                   gates_again: bool = False) -> Ticket:
        """Move a ticket by the transitions table. Back in the queue it is its author's turn (a requeue, a rescue,
        the phone...), unless ``gates_again`` (``orq ticket compuertas``, core/compuertas.py) or it only paused:
        a repetition of its gates cut by its reviewer's quota or a lock goes on as such."""
        ticket = self.get(ticket_id)
        if new_state == ticket.state:
            return ticket
        allowed = TRANSITIONS.get(ticket.state, set())
        if new_state not in allowed:
            raise MailboxError(f"{ticket_id}: no se puede pasar de {ticket.state} a {new_state}")
        if ticket.state == "AWAITING_HUMAN" and ticket.merge_requested and new_state == "DONE":
            # «Aprobar» on a ticket whose integration waits for a lock would close it unmerged
            raise MailboxError(f"{ticket_id}: ya pediste integrarlo y orq lo hará cuando le toque (espera su turno o un "
                               "cerrojo). Aprobarlo ahora lo cerraría sin integrar; si ya no lo quieres, devuélvelo a la "
                               "cola o cancélalo.")
        if ticket.state == "AWAITING_HUMAN" and new_state != "MERGING":
            # The person asked to integrate what they were shown. If the ticket goes anywhere else first
            # (back to its author, cancelled), that request is void: what comes back is other work.
            ticket.merge_requested = False
        if new_state == "QUEUED" and ticket.state not in ("PAUSED_QUOTA", "WAITING_LOCK"):
            ticket.gates_again = gates_again
        ticket.state = new_state
        ticket.history.append(HistoryItem(state=new_state, by=by, note=note))
        return self.save(ticket)

    def reopen(self, ticket_id: str, state: str, note: str, by: str = "orq") -> Ticket:
        """A ticket closed with its work not integrated goes back to where it waited, to be integrated
        (core/integrate.py ``request``). Not a move of the transitions table: ``DONE`` has none."""
        ticket = self.get(ticket_id)
        if ticket.state != "DONE" or state not in ("AWAITING_HUMAN", "ESCALATED"):
            raise MailboxError(f"{ticket_id}: no se puede reabrir de {ticket.state} a {state}")
        ticket.state = state
        ticket.history.append(HistoryItem(state=state, by=by, note=note))
        return self.save(ticket)


class DecisionStore(_JsonStore):
    """Questions waiting for the user."""

    def save(self, decision: Decision) -> Decision:
        decision.updated = time.time()
        atomic_write_text(self._path(decision.id), decision.model_dump_json(indent=2))
        return decision

    def get(self, decision_id: str) -> Decision:
        path = self._path(decision_id)
        if not path.exists():
            raise MailboxError(f"no existe la decisión {decision_id}")
        return Decision.model_validate_json(path.read_text(encoding="utf-8"))

    def list(self) -> list[Decision]:
        out = []
        for decision_id in self.ids():
            try:
                out.append(self.get(decision_id))
            except Exception:
                continue
        out.sort(key=lambda d: d.created)
        return out

    def pending(self) -> list[Decision]:
        return [d for d in self.list() if d.state == "asked"]
