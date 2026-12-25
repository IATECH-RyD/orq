"""The mailbox: tickets and decisions as JSON files, written atomically.

Files on disk are the API between processes: the interface, the Maestro (through
the ``orq`` command) and a person editing by hand all meet here, so no daemon is
needed and nothing is lost when the terminal closes.
"""

from __future__ import annotations

import copy
import os
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel

from .models import TERMINAL_STATES, TRANSITIONS, Decision, HistoryItem, Ticket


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
#: (``_stamp`` of the file, what makes a copy of the item: ``_copier``), so that each reader gets its own. Only a
#: shortcut: an entry counts while the file on disk still has its stamp
_seen: dict[tuple[str, str], dict[str, tuple[tuple[int, ...], Callable[[], BaseModel]]]] = {}

#: folder -> a mark that changes each time this process writes there (``Mailbox.this_tick``)
_writes: dict[str, object] = {}

_PLAIN = frozenset({str, int, float, bool, type(None)})


def _copier(value) -> Callable[[], object] | None:
    """What makes copies of ``value`` that share nothing that can change; None when it cannot change itself. It is
    worked out once, going through the whole of ``value``: a copy then only makes the containers again, cheaper than
    ``pickle.loads`` or a deep copy. ``value`` is kept as the mould: nobody else may hold it."""
    kind = type(value)
    if kind in _PLAIN:
        return None
    if kind is list or kind is dict:
        inner = [(k, c) for k, v in (enumerate(value) if kind is list else value.items()) if (c := _copier(v))]
        if not inner:
            return value.copy

        def container():
            new = value.copy()
            for key, make in inner:
                new[key] = make()
            return new

        return container
    if isinstance(value, BaseModel) and not value.__pydantic_extra__ and not value.__pydantic_private__:
        fields, given = value.__dict__, value.__pydantic_fields_set__
        extra, private = value.__pydantic_extra__, value.__pydantic_private__
        parts = [(k, c) for k, v in fields.items() if (c := _copier(v))]
        put = object.__setattr__        # past the model's own ``__setattr__``, as pydantic's ``__copy__`` does

        def model():
            new, values = kind.__new__(kind), fields.copy()
            for key, make in parts:
                values[key] = make()
            put(new, "__dict__", values)
            put(new, "__pydantic_fields_set__", given.copy())
            put(new, "__pydantic_extra__", None if extra is None else {})
            put(new, "__pydantic_private__", None if private is None else {})
            return new

        return model
    return lambda: copy.deepcopy(value)


def _refuse(self, *args, **kwargs):
    raise TypeError("este ticket se comparte entre quienes miran el buzón en el mismo tic y es de solo lectura: "
                    "para cambiarlo, léelo con Mailbox.get")


class _FixedList(list):
    """A list nobody can change. Its copies (``copy``, ``deepcopy``, ``pickle``) are plain lists."""

    __setitem__ = __delitem__ = __iadd__ = __imul__ = _refuse
    append = extend = insert = remove = pop = clear = sort = reverse = _refuse

    def __reduce_ex__(self, protocol):
        return list, (list(self),)


class _FixedDict(dict):
    """The same for a dict."""

    __setitem__ = __delitem__ = __ior__ = update = setdefault = pop = popitem = clear = _refuse

    def __reduce_ex__(self, protocol):
        return dict, (dict(self),)


#: model -> its read-only kind, made the first time a tick shares one
_fixed_kinds: dict[type, type] = {}


def _fixed(value):
    """``value`` made again so that nothing in it can be changed: assigning to it or to any list, dict or model inside
    is a ``TypeError``. Still an instance of its class, for whoever only looks; its copies are plain (``_loose``)."""
    if isinstance(value, list):
        return _FixedList(map(_fixed, value))
    if isinstance(value, dict):
        return _FixedDict((k, _fixed(v)) for k, v in value.items())
    if not isinstance(value, BaseModel):
        return value
    kind = type(value)
    fixed = _fixed_kinds.get(kind)
    if fixed is None:
        fixed = _fixed_kinds[kind] = type(kind)(kind.__name__, (kind,), {
            "__module__": __name__, "__doc__": kind.__doc__, "__setattr__": _refuse, "__delattr__": _refuse,
            "__copy__": _loose, "__deepcopy__": _loose,
            "__reduce_ex__": lambda self, protocol: (_itself, (_loose(self),)),
            "model_config": {"defer_build": True}})     # its validator is never needed
    new = fixed.__new__(fixed)
    for name, part in (("__dict__", {k: _fixed(v) for k, v in value.__dict__.items()}),
                       ("__pydantic_fields_set__", set(value.__pydantic_fields_set__)),
                       ("__pydantic_extra__", value.__pydantic_extra__),
                       ("__pydantic_private__", value.__pydantic_private__)):
        object.__setattr__(new, name, part)
    return new


def _loose(value, memo=None):
    """The way back from ``_fixed``: a copy of ``value`` that can be changed at every depth and shares nothing with it.
    It is every copy of a read-only model (``copy``, ``deepcopy``, ``model_copy``, ``pickle``): one of its own kind
    could not be changed, and a shallow one would still have read-only parts."""
    if isinstance(value, list):
        return [_loose(v) for v in value]
    if isinstance(value, dict):
        return {k: _loose(v) for k, v in value.items()}
    kind = type(value).__base__
    if _fixed_kinds.get(kind) is not type(value):
        return copy.deepcopy(value)
    new = kind.__new__(kind)
    for name in ("__dict__", "__pydantic_fields_set__", "__pydantic_extra__", "__pydantic_private__"):
        object.__setattr__(new, name, _loose(getattr(value, name)))
    return new


def _itself(value):
    """What ``pickle`` calls to make a read-only model again: the plain copy it wrote in its place."""
    return value


def _stamp(path: Path | str) -> tuple[int, ...] | None:
    """What tells one version of a file from the next; None when it cannot be told. The date and the size are not
    enough: ``atomic_write_text`` puts a new file in place of the old one, so its number (``st_ino``) changes even
    within one tick of the clock. ``os.stat``, not ``os.scandir``: on Windows that one brings no number and may
    lag behind."""
    try:
        st = os.stat(path)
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
        self._key = (type(self).__name__, str(directory.absolute()))
        self._cache = _seen.setdefault(self._key, {})

    def _read(self, item_id: str):
        """The item as it is on disk now, opening its file only if it changed since this process last read it.
        Always a copy of its own. A file that cannot be read is never remembered."""
        path = self._path(item_id)
        for attempt in range(self.tries):
            now = time.time()
            stamp = _stamp(path)
            known = self._cache.get(item_id)
            if known is not None and known[0] == stamp:
                return known[1]()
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
                make = _copier(item)
                self._cache[item_id] = (stamp, make)
                return make()           # not ``item``: it is the mould of the copies
            return item
        raise MailboxError(f"no se pudo leer {item_id}")  # pragma: no cover

    def _write(self, item_id: str, item: BaseModel) -> None:
        atomic_write_text(self._path(item_id), item.model_dump_json(indent=2))
        self._cache.pop(item_id, None)
        _writes[self._key[1]] = object()        # after writing: a reading begun before no longer counts

    def _all(self, shared: dict[str, tuple[tuple[int, ...], BaseModel]] | None = None) -> list:
        """Every item that can be read: an unreadable file must not hide the rest. All copies, unless ``shared`` (id ->
        stamp, read-only ticket) is given: a closed ticket whose file is the same comes from there (``this_tick``)."""
        ids = self.ids()
        for kept in (self._cache, shared or {}):
            for gone in set(kept.copy()).difference(ids):
                kept.pop(gone, None)
        items = []
        folder = str(self.dir)
        for item_id in ids:
            known = self._cache.get(item_id)
            if known is not None and known[0] == _stamp(os.path.join(folder, item_id + ".json")):
                # as ``_read`` does, without building a ``Path`` for each
                ours = shared.get(item_id) if shared is not None else None
                if ours is not None and ours[0] == known[0]:
                    items.append(ours[1])
                    continue
                item = known[1]()
                if shared is not None and item.state in TERMINAL_STATES:
                    item = _fixed(item)
                    shared[item_id] = (known[0], item)
                items.append(item)
                continue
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
        try:
            names = os.listdir(self.dir)
        except OSError:
            return []
        return sorted(n[:-5] for n in names if os.path.normcase(n).endswith(".json"))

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
    #: the reading shared in the tick under way, ``[mark of _writes, tickets]``; None outside a tick
    _tick: list | None = None

    def __init__(self, directory: Path) -> None:
        super().__init__(directory)
        self._closed: dict[str, tuple[tuple[int, ...], BaseModel]] = {}     # the read-only ones of ``this_tick``

    @contextmanager
    def one_reading(self) -> Iterator[None]:
        """A tick of the session: while it lasts, whoever asks with ``this_tick`` shares one reading of the folder. It
        lasts until the event loop gets its turn back, so what the session does right after the scheduler's pass is
        still in it and nothing that runs later is; without a loop, until the block ends."""
        tick = self._tick = [None, None]

        def over() -> None:
            if self._tick is tick:
                self._tick = None

        try:
            yield
        finally:
            import asyncio

            try:
                asyncio.get_running_loop().call_soon(over)
            except RuntimeError:
                over()

    def this_tick(self) -> list[Ticket]:
        """``list``, read once per tick (``one_reading``), and again only if this process wrote a ticket meanwhile. The
        tickets are shared by all who ask in the tick, to be looked at and not changed: the closed ones, which stay from
        one tick to the next while their file does not change, refuse it (``_fixed``); the open ones are copies made
        for this reading. Outside a tick, plain ``list``."""
        tick = self._tick
        if tick is None:
            return self.list()
        mark = _writes.get(self._key[1])
        if tick[1] is None or tick[0] is not mark:
            tick[:] = [mark, self._all(self._closed)]
        return tick[1].copy()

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
