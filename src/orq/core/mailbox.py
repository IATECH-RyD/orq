"""The mailbox: tickets and decisions as JSON files, written atomically.

Files on disk are the API between processes: the interface, the Maestro (through
the ``orq`` command) and a person editing by hand all meet here, so no daemon is
needed and nothing is lost when the terminal closes.
"""

from __future__ import annotations

import os
import pickle
import re
import time
from pathlib import Path

from pydantic import BaseModel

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


#: a file changed less than this long before it was read is not remembered: another write could still leave the
#: very same date (coarse clocks and file systems; FAT counts in steps of 2 s). After it, any write has another date
SETTLED_S = 2.0

#: what each folder's files said when last read, for every store of this process: (class, folder) -> id ->
#: (``_stamp`` of the file, the item pickled). Pickled, so that each reader gets its own copy (and cheaper than
#: a deep copy). Only a shortcut: an entry counts while the file on disk still has its stamp
_seen: dict[tuple[str, str], dict[str, tuple[tuple[int, ...], bytes]]] = {}


def _stamp(path: Path) -> tuple[int, ...] | None:
    """What tells one version of a file from the next; None when it cannot be told. The date and the size are not
    enough: ``atomic_write_text`` puts a new file in place of the old one, so its number (``st_ino``) changes even
    within one tick of the clock. ``Path.stat``, not ``os.scandir``: on Windows that one brings no number and may
    lag behind."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns)


class _JsonStore:
    model: type[BaseModel]
    missing = "no existe {}"
    #: a concurrent writer replaces the file atomically, but an editor may not: how many times to read it
    tries = 1

    def __init__(self, directory: Path) -> None:
        self.dir = directory
        directory.mkdir(parents=True, exist_ok=True)
        self._cache = _seen.setdefault((type(self).__name__, str(directory.absolute())), {})

    def _read(self, item_id: str):
        """The item as it is on disk now, opening its file only if it changed since this process last read it.
        Always a copy of its own. A file that cannot be read is never remembered."""
        path = self._path(item_id)
        for attempt in range(self.tries):
            now = time.time()
            stamp = _stamp(path)
            known = self._cache.get(item_id)
            if known is not None and known[0] == stamp:
                return pickle.loads(known[1])
            self._cache.pop(item_id, None)
            if stamp is None and not path.exists():
                raise MailboxError(self.missing.format(item_id))
            try:
                item = self.model.model_validate_json(path.read_text(encoding="utf-8"))
            except ValueError:
                if attempt == self.tries - 1:
                    raise
                time.sleep(0.05)
                continue
            # the stamp is from before reading: a file replaced meanwhile no longer has it, and is read again
            if stamp is not None and now - stamp[0] / 1e9 >= SETTLED_S:
                self._cache[item_id] = (stamp, pickle.dumps(item, pickle.HIGHEST_PROTOCOL))
            return item
        raise MailboxError(f"no se pudo leer {item_id}")  # pragma: no cover

    def _write(self, item_id: str, item: BaseModel) -> None:
        atomic_write_text(self._path(item_id), item.model_dump_json(indent=2))
        self._cache.pop(item_id, None)

    def _all(self) -> list:
        """Every item that can be read: an unreadable file must not hide the rest."""
        ids = self.ids()
        for gone in set(self._cache.copy()).difference(ids):
            self._cache.pop(gone, None)
        items = []
        for item_id in ids:
            try:
                items.append(self.get(item_id))
            except Exception:
                continue
        items.sort(key=lambda item: item.created)
        return items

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

    model = Ticket
    missing = "no existe el ticket {}"
    tries = 3

    def save(self, ticket: Ticket) -> Ticket:
        ticket.updated = time.time()
        from .retro import on_save

        on_save(self.dir.parent, ticket)        # a ticket that just closed leaves its card (core/retro.py)
        self._write(ticket.id, ticket)
        return ticket

    def create(self, ticket: Ticket) -> Ticket:
        if self._path(ticket.id).exists():
            raise MailboxError(f"ya existe el ticket {ticket.id}")
        if not ticket.history:
            ticket.history.append(HistoryItem(state=ticket.state, by=ticket.created_by, note="creado"))
        return self.save(ticket)

    def get(self, ticket_id: str) -> Ticket:
        return self._read(ticket_id)

    def list(self) -> list[Ticket]:
        return self._all()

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

    model = Decision
    missing = "no existe la decisión {}"

    def save(self, decision: Decision) -> Decision:
        decision.updated = time.time()
        self._write(decision.id, decision)
        return decision

    def get(self, decision_id: str) -> Decision:
        return self._read(decision_id)

    def list(self) -> list[Decision]:
        return self._all()

    def pending(self) -> list[Decision]:
        return [d for d in self.list() if d.state == "asked"]
