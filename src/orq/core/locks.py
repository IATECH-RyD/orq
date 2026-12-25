"""Named locks shared by every orq session and by people: ``unity``, ``adb``, ``phone``, ``main``...

The graphics card has its own arbiter (core/gpu.py); these are for the other things two agents must not
use at once: a Unity Editor on the project, the phone connected over adb, the main branch while someone
merges. A ticket that names locks (``--lock unity``) waits until they are free, takes them while it runs
and gives them back when it ends. Another session or a person takes one with ``orq lock reserve --by
<who> --name unity [--wait]`` and gives it back with ``orq lock release``.

**Of the computer or of a project.** ``unity`` is one for the whole computer. ``main`` guards the branch of one
repository, so each project has its own: its *key* is ``main@proyecto:<repository>`` (``key``; which names are like that
says ``config.Profile.own_locks``), and everything here goes by keys. ``main`` alone is that of every project: a
reservation that does not say whose it is. The two exclude each other (``clash``), and the keys of two repositories do
not. The repository of a key is where it is (``config.repository_key``), not what its profile is called: that name is
kept apart (``Key.shown``), only to say the key to people. A name with any other ``@`` (``sim@host``) is a name like
the rest, of the computer.

**The queue.** Whoever waits is an entry in ``locks.json``: who, project, ticket, class, since when, process and
what for. Only the first entry that wants a lock takes it when it is free. The order is one for every lock: the
effective class, then arrival. Classes, first to last: ``CLOSING`` (the steps of an integration, and what a person
asks for by hand), ``GATE``, ``AGENT`` (a ticket's author or another of its agents), ``OTHER``. An entry goes up one
class after ``[locks] aging_min`` minutes (the person's own configuration) and another after twice that, and no more;
from then on only arrival counts for it, so nobody who came later passes it, whatever its class (``_ordered``).

An entry may want several locks: it takes all of them or none, and since the order is the same everywhere two such
entries never wait for each other. While one of them is taken by someone else it does not keep the others, which are
free, from whoever comes behind, until it has waited more than ``aging_min`` (``_keeps``). One case needs care:
whoever already holds a lock and asks for another (a gate of an integration that holds ``main``) does not wait behind
an entry that cannot move until it lets go (``_ahead``).

**By launch** (``orq lock run --name unity -- <command>``, ``ordenes.cerrojos._lock_run``). A lock of ``[locks] per_launch`` is not
taken by the ticket that names it but by each command that needs it, for as long as it runs. Every ``lock run`` is a
holder of its own (``run``, tied to its process): two of the same ticket go one after the other like any others. What
its ticket already has, or a ``lock run`` it runs inside of, it neither takes nor gives back (``inside``).

**Tied to a process.** An entry or a hold whose process is gone is dropped by whoever reads next. One without a
process ends when its time is up; an entry without one is forgotten after ``REQUEST_TTL``. An entry whose process
lives and no longer asks (``seen``) keeps its arrival and holds nobody back. The ``unity`` lock also
counts as taken while a Unity Editor runs without anyone holding it.

**Whose it is.** A name is somebody only within its project: the Maestros of two projects both ask as «maestro»
(``same_holder``). Where the project is not known (a file or a call that does not say it), the name alone decides.

**Other versions of orq** read and write the same file. In ``holds`` goes only what orq has always written there: an
orq up to 0.13 cannot read a hold with any other field. The rest is apart, in ``detalles``. What is not known is
ignored, and kept. That orq does not see the queue: it takes a free lock without looking at who waits here. Nor does
it know the keys of a project: those go in ``proyectos``, and while one is held ``holds`` also says ``main`` with that
same holder (``_mirrored``), for that orq to wait as it always did. Who reads it here leaves that out, and what that orq
takes as ``main`` is of every project. That copy is chosen again whenever the file is written, not when time passes or
a process dies: it is the one that lasts longest, but if that one is tied to a process that is killed while another
project's is still held, that older orq sees ``main`` free until any orq of now changes the file.

Every change is made under a lock of the operating system on ``locks.lock``, which a dead process cannot keep.
"""

from __future__ import annotations

import json
import os
import re
import signal
import sys
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

from .. import paths

#: requests without a process older than this are forgotten (a session that asked and then died)
REQUEST_TTL = 2 * 3600
#: how long a change waits for another process to finish its own (each takes milliseconds)
FILE_WAIT_S = 5.0
#: who waits asks again every 20 s at most (``ORQ_LOCK_POLL``): an entry not seen in this long holds nobody back...
SILENT_S = 90.0
#: ...and what is written of its last look may be this old: not every look changes the file
BEAT_S = 10.0
#: how long what was seen outside orq (a Unity Editor) is good for: looking means going over every process
OUTSIDE_S = 8.0

CLOSING, GATE, AGENT, OTHER = range(4)
#: how each class is called in ``--prioridad``, in ``orq lock status`` and in its JSON
CLASS_NAMES = ("cierre", "compuertas", "agente", "otro")


#: the fields of a hold every version of orq can read
_ALWAYS = ("holder", "purpose", "since", "until", "pid")


#: what separates the name of a lock from its repository in a key: a name of its own may have an ``@``
_OF = "@proyecto:"
_KEY = re.compile(re.escape(_OF), re.IGNORECASE)


class Key(str):
    """The key of a lock of a project, compared as the text it is; ``shown`` is how its project is called."""

    shown: str

    def __new__(cls, value: str, shown: str = "") -> Key:
        self = super().__new__(cls, value)
        self.shown = shown
        return self


def key(name: str, repository: str, shown: str = "") -> str:
    """The key of ``name`` for that repository; without one, the name alone, which is that of every project."""
    of = repository.strip()
    return Key(f"{name.strip().lower()}{_OF}{of.casefold()}", shown or of) if of else name.strip().lower()


def norm(name: str) -> str:
    """The name of a lock as it is compared: ``main``, or the key of one of a project, in any case of letters."""
    if isinstance(name, Key):
        return name
    base, *of = _KEY.split(name.strip(), maxsplit=1)
    return base.strip().lower() + (_OF + of[0].strip().casefold() if of and of[0].strip() else "")


def label(name: str) -> str:
    """The name of a lock without its project."""
    return norm(name).partition(_OF)[0]


def scope(name: str) -> str:
    """The repository a lock is of; "" for one of the computer, or a ``main`` of every project."""
    return norm(name).partition(_OF)[2]


def project_name(name: str) -> str:
    """How the project of a key is called; "" for a lock that is of none."""
    return getattr(name, "shown", "") or scope(name)


def dump_keys(keys: Iterable[str]) -> str:
    """The keys, with their projects' names, for the environment of a process (``ORQ_LOCK_OWN``)."""
    return json.dumps({k: project_name(k) for k in keys})


def load_keys(text: str) -> list[str]:
    """What ``dump_keys`` wrote; nothing when it is not that."""
    try:
        data = json.loads(text)
    except ValueError:
        return []
    return [Key(norm(k), str(shown)) for k, shown in data.items() if scope(k)] if isinstance(data, dict) else []


def scoped(names: Iterable[str], own: Iterable[str]) -> list[str]:
    """The keys of ``names`` for whoever has ``own`` (the keys of its project's locks); the rest as they are."""
    mine = {label(k): norm(k) for k in own}
    return list(dict.fromkeys(mine.get(norm(n), norm(n)) for n in names if n.strip()))


def clash(one: str, other: str) -> bool:
    """Whether two locks exclude each other: the same, or that of a project and the one of every project."""
    return one == other or (label(one) == label(other) and not (scope(one) and scope(other)))


def locks_file() -> Path:
    return paths.data_dir() / "locks.json"


def _alive(pid: int | None, started: float | None) -> bool:
    """Whether the process that wrote it is still there (not another one that got its number)."""
    from .lock import pid_alive, pid_started

    if pid is None:
        return True
    if not pid_alive(pid):
        return False
    now = pid_started(pid) if started is not None else None
    return now is None or abs(now - started) < 1


def same_holder(item: Hold | Entry, holder: str, project: str) -> bool:
    """Whether ``item`` is of that name in that project; where one of the two does not say it, the name decides."""
    return item.holder == holder and (not item.project or not project or item.project == project)


def _whose(item: Hold | Entry) -> str:
    """« (proyecto x)», when the name does not say it already."""
    return f" (proyecto {item.project})" if item.project and item.project not in item.holder else ""


def _known(cls, raw: dict) -> dict:
    """The fields ``cls`` has: a file written by another version of orq may carry more, or fewer."""
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in raw.items() if k in names}


@dataclass
class Hold:
    holder: str
    purpose: str = ""
    since: float = field(default_factory=time.time)
    until: float | None = None
    pid: int | None = None
    #: the project it was taken for, and its ticket if there is one
    project: str = ""
    ticket: str = ""
    clase: int | None = None
    #: when that process started: a process id is given again to another process
    pid_start: float | None = None
    #: the agent of the ticket that took it by hand (``ORQ_AGENT``): it does not outlive its turn (``end_turn``)
    agent: str = ""
    #: taken by an ``orq lock run``, only for its command
    run: bool = False
    #: how the project the lock is of is called (``Key.shown``); "" for one that is of none
    shown: str = ""

    @property
    def expired(self) -> bool:
        if self.until is not None and time.time() > self.until:
            return True
        return not _alive(self.pid, self.pid_start)

    def describe(self, whose: bool = True) -> str:
        when = time.strftime("%H:%M", time.localtime(self.since))
        until = f" hasta las {time.strftime('%H:%M', time.localtime(self.until))}" if self.until else ""
        why = f" para {self.purpose}" if self.purpose else ""
        return f"{self.holder}{why}, desde las {when}{until}{_whose(self) if whose else ''}"


@dataclass
class Entry:
    """One wait: every lock in ``names`` or none."""

    names: list[str]
    holder: str
    purpose: str = ""
    since: float = field(default_factory=time.time)
    pid: int | None = None
    project: str = ""
    ticket: str = ""
    #: the agent of the ticket that waits (``ORQ_AGENT``): the clock of its turn stops meanwhile (core/runner.py)
    agent: str = ""
    clase: int = OTHER
    pid_start: float | None = None
    #: when it last asked (``BEAT_S``); ``None`` in what an older orq wrote
    seen: float | None = None
    #: how the project of its locks that are of one is called (``Key.shown``)
    shown: str = ""

    @property
    def silent(self) -> bool:
        """Its process may be alive, but it does not ask any more."""
        return self.seen is not None and time.time() - self.seen > SILENT_S

    @property
    def gone(self) -> bool:
        if self.pid is None:
            return time.time() - self.since >= REQUEST_TTL
        return not _alive(self.pid, self.pid_start)

    def minutes(self, now: float | None = None) -> int:
        return max(0, int(((now or time.time()) - self.since) / 60))


@dataclass
class Turn:
    """What came out of asking: taken (or free to take), or why not and which place in the queue."""

    ok: bool
    why: str = ""
    place: int = 0
    #: waiting would not help: another process already has it under this same name
    refused: bool = False
    #: the locks it did not have before asking and has now: what whoever asked must give back
    taken: list[str] = field(default_factory=list)


@dataclass
class Wait:
    """An entry as it is shown: the lock it is held up by, and its place in that queue."""

    entry: Entry
    name: str
    place: int

    @property
    def text(self) -> str:
        return f"espera cerrojo {label(self.name)} ({self.entry.minutes()} min, {self.place}.º)"


# -- the file ------------------------------------------------------------------------------------------------------


def _read() -> dict:
    """What the file says. ``OSError`` when it is there and cannot be read (on Windows, while another process
    replaces it), after a few tries: that is not an empty file. ``ValueError`` when it is not JSON."""
    for attempt in range(6):
        try:
            data = json.loads(locks_file().read_text(encoding="utf-8"))
            break
        except FileNotFoundError:
            return {}
        except OSError:
            if attempt == 5:
                raise
            time.sleep(0.03 * (attempt + 1))
    if not isinstance(data, dict):
        raise ValueError("locks.json no es un objeto")
    return data


def _whole(data: dict) -> dict:
    """The data as it is used: each hold with its ``detalles``, if they are of that same hold (an older orq changes
    the hold and leaves them)."""
    extra = data.pop("detalles", None) or {}
    data["holds"] = {
        name: {**(more if (more := extra.get(name) or {}).get("holder") == raw.get("holder")
                  and more.get("since") == raw.get("since") else {}), **raw}
        for name, raw in (data.get("holds") or {}).items()}
    data["holds"].update(data.pop("proyectos", None) or {})
    for name in [n for n, raw in data["holds"].items() if not scope(n) and any(
            scope(k) and clash(k, n) and (r.get("holder"), r.get("since")) == (raw.get("holder"), raw.get("since"))
            for k, r in data["holds"].items())]:
        del data["holds"][name]         # what ``_mirrored`` wrote, not a hold
    return data


def _lasts(raw: dict) -> tuple:
    """To put first the hold that will last longest: one that ends only when it is given back, then the later its time
    is up (one that only its process ends has none), and of two alike the one tied to no process and the oldest."""
    until, tied = raw.get("until"), raw.get("pid") is not None
    return until is not None or tied, -float("inf" if until is None else until), tied, float(raw.get("since") or 0)


def _mirrored(holds: dict) -> dict:
    """``holds`` with, for the keys of each name, a ``main`` an older orq waits for: the one that lasts longest, or that
    orq would see it free while another is still held (nobody writes the file when a time is up)."""
    out = dict(holds)
    for name in sorted((k for k in holds if scope(k)), key=lambda k: _lasts(holds[k])):
        out.setdefault(label(name), holds[name])
    return out


def _apart(data: dict) -> dict:
    """The data as it is written: ``holds`` with what every orq can read, the rest of them in ``detalles``, and the
    locks of a project in ``proyectos``."""
    every = _mirrored(data.get("holds") or {})
    holds, own = {n: raw for n, raw in every.items() if not scope(n)}, {n: raw for n, raw in every.items() if scope(n)}
    extra = {name: {k: v for k, v in raw.items() if k not in _ALWAYS or k in ("holder", "since")}
             for name, raw in holds.items() if set(raw) - set(_ALWAYS)}
    return {**data, "holds": {name: {k: v for k, v in raw.items() if k in _ALWAYS} for name, raw in holds.items()},
            "detalles": extra, **({"proyectos": own} if own else {})}


def _clean(data: dict) -> dict:
    """The data as it is used, without what ended: holds and entries whose time is up or whose process is gone."""
    _whole(data)
    data["queue"] = [raw for raw in data.get("queue") or [] if not Entry(**_known(Entry, raw)).gone]
    for name in [n for n, raw in data["holds"].items() if Hold(**_known(Hold, raw)).expired]:
        del data["holds"][name]
    # requests of an orq older than the queue, by lock and holder: they have no process
    now = time.time()
    asks = {name: {who: r for who, r in found.items() if now - float(r.get("since", 0)) < REQUEST_TTL}
            for name, found in (data.get("requests") or {}).items()}
    data["requests"] = {name: found for name, found in asks.items() if found}
    return data


def _look() -> dict:
    """What is held and asked for now, to say it to someone. ``OSError`` when it cannot be known."""
    try:
        return _clean(_read())
    except ValueError as exc:
        raise OSError(f"{locks_file()} no se entiende") from exc


def _load() -> dict:
    """The same, for who looks again soon: what cannot be read counts as empty. Nobody may change anything by it."""
    try:
        return _look()
    except OSError:
        return _clean({})


def _save(data: dict) -> None:
    from .mailbox import atomic_write_text

    atomic_write_text(locks_file(), json.dumps(_apart(data), indent=2, ensure_ascii=False))


@contextmanager
def _alone() -> Iterator[None]:
    """One process at a time changes the file. ``OSError`` when it is not free in ``FILE_WAIT_S``."""
    path = paths.data_dir() / "locks.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + FILE_WAIT_S
    with path.open("a+b") as fh:
        while True:
            try:
                fh.seek(0)
                if sys.platform == "win32":
                    import msvcrt

                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise OSError("otro proceso está cambiando los cerrojos y no termina") from exc
                time.sleep(0.02)
        try:
            yield
        finally:
            fh.seek(0)
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


@contextmanager
def _change() -> Iterator[dict]:
    """The data, to change it: what is left in it is saved."""
    with _alone():
        try:
            data = _read()
        except ValueError:
            # never written like that by orq: kept aside, and the locks start again
            locks_file().replace(locks_file().with_name(f"locks.ilegible-{int(time.time())}.json"))
            data = {}
        before = json.dumps(data, sort_keys=True)
        _clean(data)
        yield data
        if json.dumps(_apart(data), sort_keys=True) != before:
            _save(data)


def _names(names: list[str]) -> list[str]:
    return list(dict.fromkeys(norm(n) for n in names if n.strip()))


def _holds(data: dict) -> dict[str, Hold]:
    return {name: Hold(**_known(Hold, raw)) for name, raw in data["holds"].items()}


def _against(holds: dict[str, Hold], name: str) -> list[Hold]:
    """The holds that exclude ``name``, its own first."""
    return [holds[k] for k in sorted((k for k in holds if clash(k, name)), key=lambda k: (k != name, holds[k].since))]


def _mine(holds: dict[str, Hold], name: str, holder: str, project: str) -> str | None:
    """The lock by which ``holder`` already has ``name``: itself, or the one of every project."""
    return next((k for k in (name, label(name)) if k in holds and same_holder(holds[k], holder, project)), None)


def covered(name: str, held: Iterable[str]) -> bool:
    """Whether having ``held`` is having ``name``."""
    return bool({name, label(name)} & set(held))


def _wants(entry: Entry, names: Iterable[str]) -> bool:
    return any(clash(n, wanted) for n in names for wanted in entry.names)


def _entries(data: dict) -> list[Entry]:
    old = [Entry(names=[name], holder=who, purpose=str(r.get("purpose") or ""), since=float(r.get("since", 0)))
           for name, asks in data["requests"].items() for who, r in asks.items()]
    return [Entry(**_known(Entry, raw)) for raw in data["queue"]] + old


# -- the order -----------------------------------------------------------------------------------------------------


def aging_min() -> float:
    """``[locks] aging_min`` of the person's own configuration: every project shares the queue, so none sets it."""
    from ..config import locks_aging_min

    return locks_aging_min()


def effective_class(entry: Entry, now: float | None = None, aging: float | None = None) -> int:
    """Its class, one up after ``aging`` minutes waiting and another after twice that."""
    aging = aging_min() if aging is None else aging
    waited = ((now or time.time()) - entry.since) / 60
    risen = min(2, int(max(0.0, waited) // aging)) if aging > 0 else 0
    return max(CLOSING, entry.clase - risen)


def _ordered(entries: list[Entry]) -> list[Entry]:
    """By effective class and arrival. Whoever has gone up all it can goes by arrival alone, before any class: with its
    class still behind another's, one that came later would pass it each time the lock is free."""
    now, aging = time.time(), aging_min() if entries else 0

    def key(e: Entry) -> tuple[int, float]:
        spent = aging > 0 and now - e.since >= 2 * aging * 60
        return CLOSING if spent else effective_class(e, now, aging), e.since
    return sorted(entries, key=key)


def _keeps(entry: Entry, holds: dict[str, Hold], outside: dict[str, str | None], aging: float) -> bool:
    """Whether an entry keeps the locks it waits for from those behind it. Not when it no longer asks, nor while
    another of its locks is taken by someone else: it could not use them. After ``aging`` minutes it does, or an entry
    that wants several would never find them all free."""
    if entry.silent:
        return False
    if aging > 0 and time.time() - entry.since > aging * 60:
        return True
    for name in entry.names:
        found = _against(holds, name)
        if any(not same_holder(h, entry.holder, entry.project) for h in found) or (not found and outside.get(name)):
            return False
    return True


def _ahead(entry: Entry, order: list[Entry], holds: dict[str, Hold], names: list[str],
           outside: dict[str, str | None], within: Iterable[str] = ()) -> list[Entry]:
    """The entries before ``entry`` that keep one of ``names`` from it, without those that cannot move until its holder
    lets go of what it already has (``within``: also what is held for it under another name, ``inside``): waiting
    behind them would be for ever."""
    at = next(i for i, e in enumerate(order) if e is entry)
    before = [e for e in order[:at] if _wants(e, names)]
    if before:
        aging = aging_min()
        before = [e for e in before if _keeps(e, holds, outside, aging)]
    mine = {n for n, h in holds.items() if same_holder(h, entry.holder, entry.project)} | (set(within) & set(holds))
    if not before or not mine:
        return before
    stuck: list[Entry] = []

    def waits_on_me(index: int, e: Entry) -> bool:
        if _wants(e, mine) or any(y in stuck and _wants(e, y.names) for y in order[:index]):
            return True
        return any(same_holder(h, y.holder, y.project) for n in e.names for h in _against(holds, n) for y in stuck)

    grown = True
    while grown:
        fresh = [e for i, e in enumerate(order) if e is not entry and e not in stuck and waits_on_me(i, e)]
        stuck += fresh
        grown = bool(fresh)
    return [e for e in before if e not in stuck]


def _outside_holder(name: str) -> str | None:
    """Something on the machine using the resource without a reservation. Every ticket in the queue asks every couple of
    seconds: what is found is kept for ``OUTSIDE_S``."""
    if label(name) != "unity":
        return None
    from . import gpu

    def look() -> str | None:
        editor = next((b for b in gpu.find_blockers() if b.name == "Unity"), None)
        return editor.describe() + " sin reserva" if editor else None
    return gpu._cached("cerrojo unity", OUTSIDE_S, look)


def _place(entry: Entry, name: str, order: list[Entry]) -> int:
    return 1 + next(i for i, e in enumerate([e for e in order if _wants(e, [name])]) if e is entry)


def _judge(entry: Entry, entries: list[Entry], holds: dict[str, Hold], outside: dict[str, str | None],
           within: Iterable[str] = ()) -> Turn:
    """Whether ``entry`` (one of ``entries``) may take all it wants now."""
    order = _ordered(entries)
    for name in entry.names:
        hold = next((h for h in _against(holds, name) if not same_holder(h, entry.holder, entry.project)), None)
        if hold is not None:
            every = scope(name) and holds.get(name) is not hold
            return Turn(False, f"cerrojo {label(name)} tomado por {hold.describe()}"
                               + (", que vale para todos los proyectos" if every else ""), _place(entry, name, order))
    for name in entry.names:
        ahead = _ahead(entry, order, holds, [name], outside, within)
        if ahead:
            return Turn(False, f"{ahead[0].holder}{_whose(ahead[0])} va delante en la cola del cerrojo {label(name)}",
                        _place(entry, name, order))
    for name in entry.names:
        if name not in holds and outside.get(name):
            return Turn(False, f"cerrojo {label(name)}: {outside[name]}", _place(entry, name, order))
    return Turn(True)


# -- asking, taking and giving back --------------------------------------------------------------------------------


def holder_of(name: str) -> Hold | None:
    """Who has it, or what excludes it: for ``main``, whoever has that of any project."""
    return next(iter(_against(_holds(_load()), norm(name))), None)


def can_take(name: str, holder: str, clase: int = OTHER, project: str = "") -> tuple[bool, str]:
    """Whether ``holder`` would get it asking now. It neither joins the queue nor takes anything."""
    data = _load()
    holds, entries = _holds(data), _entries(data)
    if _mine(holds, norm(name), holder, project):
        return True, ""
    entry = next((e for e in entries if same_holder(e, holder, project) and norm(name) in e.names), None)
    if entry is None:
        entry = Entry([norm(name)], holder, clase=clase, project=project)
        entries.append(entry)
    turn = _judge(replace_names(entry, entries, [norm(name)]), entries, holds, {norm(name): _outside_holder(name)})
    return turn.ok, turn.why


def replace_names(entry: Entry, entries: list[Entry], names: list[str]) -> Entry:
    """``entry`` asking only for ``names``, in its same place."""
    changed = replace(entry, names=names)
    entries[next(i for i, e in enumerate(entries) if e is entry)] = changed
    return changed


def ask(names: list[str], holder: str, purpose: str = "", *, pid: int | None = None, hold_pid: int | None = -1,
        project: str = "", ticket: str = "", agent: str = "", clase: int = OTHER, since: float | None = None,
        minutes: float | None = None, join: bool = True, take: bool = True, run: bool = False,
        within: Iterable[str] = ()) -> Turn:
    """Ask for every lock in ``names`` or none, and take them if it is its turn.

    ``join``: when it is not, wait in the queue as ``pid``'s entry (one per holder and process: asking again keeps its
    place; ``withdraw`` leaves). ``take=False`` only looks whether it could, and stays in the queue at its place until
    it does. ``hold_pid``: the process the hold is tied to, ``pid`` unless said (``None``: to none, for a command that
    ends and leaves the lock taken). ``since``: an earlier arrival it already had. ``run``: for an ``orq lock run``;
    ``within``: the locks it already has through its ticket or an outer one (``inside``)."""
    names = _names(names)
    hold_pid = pid if hold_pid == -1 else hold_pid
    if not names:
        return Turn(True)
    seen = _load()
    wanted = {*names, *(n for raw in seen["queue"] for n in raw.get("names") or [])}
    outside = {n: _outside_holder(n) for n in wanted - set(seen["holds"])}  # slow: never while others wait for the file
    from .lock import pid_started

    try:
        with _change() as data:
            holds = _holds(data)
            queue = [Entry(**_known(Entry, raw)) for raw in data["queue"]]
            raws = {id(e): raw for e, raw in zip(queue, data["queue"])}      # with what this orq does not know
            entry = next((e for e in queue if e.pid == pid and same_holder(e, holder, project)), None)
            others = [e for e in queue if e is not entry]

            def keep(entries: list[Entry]) -> None:
                data["queue"] = [{**raws.get(id(e), {}), **asdict(e)} for e in entries]

            need = []
            for name in names:
                key = _mine(holds, name, holder, project)
                hold = holds[key] if key else None
                if hold is None:
                    need.append(name)
                elif hold_pid is None or hold.pid != hold_pid:
                    keep(others)
                    when = time.strftime("%H:%M", time.localtime(hold.since))
                    return Turn(False, f"{holder} ya tiene el cerrojo {label(name)} desde las {when}, "
                                       f"tomado por otro proceso; "
                                       f"si es tuyo, alárgalo con --renew o devuélvelo con orq lock release", refused=True)
            if not need:
                keep(others)
                return Turn(True)
            if entry is None or entry.names != need:
                fresh = Entry(need, holder, pid=pid, pid_start=pid_started(pid) if pid is not None else None)
                fresh.since = min(fresh.since, since) if since else fresh.since
                known, entry = entry is not None, fresh
            else:
                known = True
            entry.purpose, entry.project, entry.ticket = purpose, project, ticket
            entry.agent, entry.clase = agent, clase
            entry.shown = next((project_name(n) for n in need if scope(n)), "")
            if entry.seen is None or not 0 <= time.time() - entry.seen < BEAT_S:
                entry.seen = time.time()
            old = [e for e in _entries({**data, "queue": []}) if e.holder != holder]
            turn = _judge(entry, [*others, entry, *old], holds, outside, within)
            if turn.ok and take:
                keep(others)
                for name in need:
                    data["holds"][name] = asdict(Hold(
                        holder=holder, purpose=purpose, until=time.time() + minutes * 60 if minutes else None,
                        pid=hold_pid, project=project, ticket=ticket, clase=clase, agent=agent, run=run,
                        shown=project_name(name),
                        pid_start=pid_started(hold_pid) if hold_pid is not None else None))
                turn.taken = need
            elif join or known:
                keep([*others, entry])
            return turn
    except OSError as exc:
        return Turn(False, f"no se pudo cambiar locks.json ({exc})")


def reserve(name: str, holder: str, purpose: str = "", minutes: float | None = None, *, pid: int | None = None,
            force: bool = False, within: str = "", project: str = "", ticket: str = "",
            clase: int = OTHER, agent: str = "") -> tuple[bool, str]:
    """Take one now or say why not, without waiting. ``force`` takes it from whoever has it; with ``within``, only if
    that is of this project: one whose project nobody wrote may be of any."""
    if force:
        from .lock import pid_started

        hold = Hold(holder=holder, purpose=purpose, until=time.time() + minutes * 60 if minutes else None, pid=pid,
                    project=project, ticket=ticket, clase=clase, agent=agent, shown=project_name(norm(name)),
                    pid_start=pid_started(pid) if pid is not None else None)
        with _change() as data:
            holds, key = _holds(data), norm(name)
            now = next((h for h in _against(holds, key) if h.project != within), None)
            if within and now is not None:
                return False, (f"el cerrojo {label(name)} lo tiene {now.describe()}"
                               + ("" if now.project else ", que no dice de qué proyecto es")
                               + f": no es del proyecto {within}, y uno de otro proyecto solo lo quita la persona")
            for other in [k for k in holds if clash(k, key)]:
                del data["holds"][other]
            data["holds"][key] = asdict(hold)
    else:
        turn = ask([name], holder, purpose, pid=pid, project=project, ticket=ticket, clase=clase, minutes=minutes,
                   agent=agent, join=False)
        if not turn.ok:
            return False, turn.why
    return True, taken_text(name)


def taken_text(name: str) -> str:
    hold = holder_of(name)
    return f"cerrojo {label(name)} tomado" + (f" por {hold.describe()}" if hold else "")


def renew(name: str, holder: str, minutes: float, project: str = "") -> tuple[bool, str]:
    """More time for a lock ``holder`` already has; never less, and nothing else about it changes."""
    with _change() as data:
        holds = _holds(data)
        key = _mine(holds, norm(name), holder, project)
        if key is None:
            hold = next(iter(_against(holds, norm(name))), None)
            now = f"lo tiene {hold.holder}{_whose(hold)}" if hold else "no lo tiene nadie"
            return False, f"{holder} no tiene el cerrojo {label(name)} ({now}): no hay nada que alargar"
        raw = data["holds"][key]
        if raw.get("until") is not None:
            raw["until"] = max(float(raw["until"]), time.time() + minutes * 60)
    return True, taken_text(name)


def release(name: str, holder: str | None = None, project: str = "") -> bool:
    """Give it back. False when nobody has it, or not ``holder`` of ``project`` (without a ``holder``, anyone's of that
    project; without either, whoever's). For that of a project, also the one of every project, if that is what it has."""
    with _change() as data:
        holds = _holds(data)
        key = next((k for k in (norm(name), label(name))
                    if k in holds and same_holder(holds[k], holder or holds[k].holder, project)), None)
        if key is None:
            return False
        del data["holds"][key]
    return True


def withdraw(holder: str, pid: int | None = None) -> None:
    """Leave the queue: the entry of ``holder`` in that process. ``OSError`` when it could not: it is still there."""
    with _change() as data:
        data["queue"] = [raw for raw in data["queue"] if raw.get("holder") != holder or raw.get("pid") != pid]


def take_all(names: list[str], holder: str, purpose: str, pid: int | None = None, *, project: str = "",
             ticket: str = "", clase: int = OTHER) -> tuple[bool, str]:
    """All of them or none, now: a ticket never sits holding one lock while it waits for another."""
    turn = ask(names, holder, purpose, pid=pid, project=project, ticket=ticket, clase=clase, join=False)
    return turn.ok, turn.why


def release_all(names: list[str], holder: str) -> list[str]:
    """Give them all back, each on its own. Returns those that could not be (the file was busy or could not be written,
    twice): they are still taken, and whoever asked tries again later."""
    left = []
    for name in names:
        for attempt in range(2):
            try:
                release(name, holder)
                break
            except OSError:
                if attempt:
                    left.append(name)
    return left


def inside(project: str, ticket: str = "", runs: Iterable[int] = (), holder: str = "") -> set[str]:
    """The locks an ``orq lock run`` already has, that it neither takes nor gives back: those of the ``lock run`` it
    runs inside of (``runs``, their processes) and those its ticket has in this project; without a ticket, those
    ``holder`` reserved. Never those of another ``lock run`` of the same ticket: they would run at once."""
    outer = set(runs)

    def has(hold: Hold) -> bool:
        if hold.run:
            return hold.pid in outer
        if ticket:
            return (hold.ticket, hold.project) == (ticket, project)
        return bool(holder) and same_holder(hold, holder, project)
    return {name for name, hold in _holds(_load()).items() if has(hold)}


# -- what is shown -------------------------------------------------------------------------------------------------


def waits(project: str | None = None) -> list[Wait]:
    """Every entry (of one project), in the order they go."""
    return _waits(_load(), project)


def _waits(data: dict, project: str | None) -> list[Wait]:
    holds, order = _holds(data), _ordered(_entries(data))
    out = []
    for entry in order:
        if project is not None and entry.project != project:
            continue
        name = next((n for n in entry.names if any(not same_holder(h, entry.holder, entry.project)
                                                   for h in _against(holds, n))), None) or next(
            (n for n in entry.names if _place(entry, n, order) > 1), entry.names[0])
        out.append(Wait(entry, name, _place(entry, name, order)))
    return out


def ticket_waits(project: str) -> dict[str, Wait]:
    """The wait of each ticket of a project that has one."""
    out: dict[str, Wait] = {}
    for wait in waits(project):
        if wait.entry.ticket:
            out.setdefault(wait.entry.ticket, wait)
    return out


def agent_wait(project: str, ticket: str, agent: str = "", declared: Iterable[str] = ()) -> tuple[Wait | None, bool]:
    """The wait of an agent of a ticket, that it asked for itself with ``orq lock reserve --wait`` (never the
    scheduler's own, which is this process), and whether it stops the clock of its turn: only for one of the
    ``declared`` locks and while someone else has it. An agent can ask for any name, and can have it itself under
    another ``--by``: what its own ticket holds does not count."""
    data, known = _load(), {label(n) for n in declared}
    holds = _holds(data)
    found = [w for w in _waits(data, project) if w.entry.ticket == ticket and w.entry.agent in ("", agent)
             and w.entry.pid not in (None, os.getpid())]

    def elsewhere(name: str, entry: Entry) -> bool:
        found = _against(holds, name)
        if not found:
            return bool(_outside_holder(name))
        return any(not same_holder(h, entry.holder, entry.project) and (h.ticket, h.project) != (ticket, project)
                   for h in found)

    stops = next((w for w in found if any(label(n) in known and elsewhere(n, w.entry) for n in w.entry.names)), None)
    return stops or (found[0] if found else None), stops is not None


def end_waits(project: str, ticket: str, agent: str) -> None:
    """The agent's turn is over: end each ``orq lock reserve --wait`` it left behind (one whose parent had ended is not
    in its process tree). It would take the lock with nobody left to give it back."""
    for wait in waits(project):
        entry = wait.entry
        if agent and (entry.ticket, entry.agent) == (ticket, agent) and entry.pid not in (None, os.getpid()):
            try:
                os.kill(entry.pid, signal.SIGTERM)
            except OSError:
                pass                    # it ended by itself


def end_turn(project: str, ticket: str, agent: str) -> list[str]:
    """The agent's turn is over: give back what it took by hand (``orq lock reserve``) and did not return. Not what an
    ``orq lock run`` has: that one is its process's. Returns the locks given back."""
    if not agent:
        return []

    def left(hold: Hold) -> bool:
        return not hold.run and (hold.agent, hold.ticket, hold.project) == (agent, ticket, project)

    if not any(left(hold) for hold in _holds(_load()).values()):
        return []                       # nearly always: nothing to write
    with _change() as data:
        names = [name for name, hold in _holds(data).items() if left(hold)]
        for name in names:
            del data["holds"][name]
    return [label(name) for name in names]


def _projects(keys: Iterable[str], holds: dict[str, Hold], entries: list[Entry]) -> dict[str, str]:
    """How the project of each key is called, by its repository: as whoever took it or asks for it wrote it."""
    out = {scope(k): project_name(k) for k in keys if scope(k)}
    out.update({scope(n): e.shown for e in entries if e.shown for n in e.names if scope(n)})
    out.update({scope(n): h.shown for n, h in holds.items() if h.shown and scope(n)})
    return out


def status(names: list[str] | None = None, own: Iterable[str] = ()) -> list[str]:
    """One line per lock that is known, held or asked for, each followed by its queue in order. ``own``: the keys of
    this project's locks. ``OSError`` when the file cannot be read: nothing is known then, not that everything is free."""
    data = _look()
    holds, order = _holds(data), _ordered(_entries(data))
    used = set(holds) | {n for e in order for n in e.names}
    known = sorted(used | {n for n in _names(names or []) if n in used or not _against(holds, n)})
    of_projects = {label(n) for n in [*known, *own] if scope(n)}
    called = _projects([*known, *own], holds, order)
    out = []
    for name in known:
        title = f"{name} (todos los proyectos)" if name in of_projects else (
            f"{label(name)} (proyecto {called.get(scope(name)) or scope(name)})" if scope(name) else name)
        hold, others = holds.get(name), _against(holds, name)
        if hold:
            line = f"{title}: tomado por {hold.describe(whose=not scope(name) or hold.project != called.get(scope(name)))}"
        elif others:                    # that of every project keeps it, or those of some keep the one of all
            line = f"{title}: espera a {'; '.join(h.describe() for h in others)}"
        else:
            outside = _outside_holder(name)
            line = f"{title}: ocupado, {outside}" if outside else f"{title}: libre"
        out.append(line)
        for entry in (e for e in order if name in e.names):
            place = _place(entry, name, order)
            up = effective_class(entry)
            clase = CLASS_NAMES[entry.clase] + (f", sube a {CLASS_NAMES[up]}" if up != entry.clase else "")
            where = " ".join(part for part in (entry.project, entry.ticket) if part and part not in entry.holder)
            out.append(f"  {place}.º {entry.holder}" + (f" ({where})" if where else "") + f" [{clase}]"
                       + (f" para {entry.purpose}" if entry.purpose else "") + f", espera {entry.minutes()} min"
                       + (" (ya no pregunta: no retiene a nadie)" if entry.silent else ""))
    return out


def snapshot(names: list[str] | None = None) -> dict:
    """``orq lock status --json``: ``{"version", "ahora", "tomados", "cola", "sin_reserva"}``. Every row of the first
    two has the same fields (README, «Cerrojos»): ``proyecto`` is that of who has it or waits, ``nombre`` is the lock
    without its own, which goes in ``proyecto_cerrojo`` (``null`` for one of the computer or of every project); times are
    seconds since 1970, and what is not known is ``null``.
    ``OSError`` when the file cannot be read."""
    data = _look()
    holds, order = _holds(data), _ordered(_entries(data))

    def row(name: str, item: Hold | Entry, place: int, clase: int | None) -> dict:
        return {"nombre": label(name), "quien": item.holder, "proyecto": item.project or None,
                "proyecto_cerrojo": (item.shown or scope(name) or None) if scope(name) else None,
                "ticket": item.ticket or None,
                "clase": CLASS_NAMES[item.clase] if item.clase is not None else None,
                "clase_efectiva": CLASS_NAMES[clase] if clase is not None else None,
                "para": item.purpose or None, "desde": item.since, "hasta": getattr(item, "until", None),
                "pid": item.pid, "puesto": place}

    wanted = sorted({n for e in order for n in e.names})
    free = [n for n in sorted(set(_names(names or [])) | set(wanted)) if not _against(holds, n)]
    outside = [(label(n), _outside_holder(n)) for n in free]
    return {
        "version": 1, "ahora": time.time(),
        "tomados": [row(n, holds[n], 0, holds[n].clase) for n in sorted(holds)],
        "cola": [row(n, e, _place(e, n, order), effective_class(e)) for n in wanted for e in order if n in e.names],
        "sin_reserva": [{"nombre": n, "que": what} for n, what in outside if what],
    }
