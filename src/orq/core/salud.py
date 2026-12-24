"""orq watches itself.

Two failures (the Maestro «busy» forever; a closing agent whose process outlived its answer with its
integration's locks held) went unnoticed for a long time, and the Maestro had to find them with a
stopwatch. These checks look for that kind of thing, without any model. Locks are shared by every project on the
computer, so only one that this project holds (a ticket of its own, its Maestro) or waits for is looked at:

- a lock held by a ticket of this project that is not doing anything that needs it;
- a lock held much longer than usual (a working ticket of this project: than its gates may take, and 2 h more);
- an integration step running past what it can take (a gate: its ``timeout_min`` plus a margin; another
  step: what that step usually takes here);
  one that is in the queue of a lock is waiting, not stuck, and its time starts when it gets it;
- an agent process still alive long after it delivered its result;
- a Maestro whose turn counter says «busy» while its process says it is waiting;
- the disk of the work folders below ``[worktrees] min_free_gb``: no new folder is prepared until it has room.

In a session they run every minute and each new problem is said once (to the person and to the Maestro);
``orq doctor --vivo`` runs the ones that can be seen from outside.

That same pass keeps the raw logs small (``keep_logs``, at the end of this file): nothing is deleted without
having been compressed first, and whoever reads them goes through ``run_logs`` and ``log_lines``.
"""

from __future__ import annotations

import contextlib
import glob
import gzip
import itertools
import os
import re
import shutil
import threading
import time
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from . import models as M

#: a lock held longer than this is pointed out, whoever holds it...
LOCK_LONG_S = 90 * 60
#: ... except a working ticket of this project: the sum of its gates' ``timeout_min`` plus this
LOCK_WORK_S = 120 * 60
#: an integration without history to compare with: this long is too long
MERGE_DEFAULT_S = 45 * 60
#: an agent alive this long after its final result is stuck (orq reaps one at 20 s)
AFTER_RESULT_S = 120
#: a gate is cut by orq at its ``timeout_min``: past it by this much, something did not cut it
GATE_MARGIN_S = 5 * 60
#: a step that is not a gate is never pointed out before this, however fast it usually is
STEP_FLOOR_S = 10 * 60


@dataclass
class Problem:
    key: str
    text: str
    #: of ``text``, the part between parentheses that somebody else wrote (what a lock was taken for): the notice to the
    #: Maestro quotes it apart
    theirs: str = ""


def _usual_step_s(state_dir: Path) -> dict[str, float]:
    """Per step key: twice the median of the seconds that step took in the integrations this project
    finished (at least 3 samples, never under ``STEP_FLOOR_S``). Steps without enough history are absent."""
    from .retro import cards

    samples: dict[str, list[float]] = {}
    for card in cards(state_dir):
        if not card.get("merged"):
            continue
        for step in card.get("merge_steps") or []:
            if step.get("seconds") and step.get("step") and step.get("state") == "ok":
                samples.setdefault(str(step["step"]), []).append(float(step["seconds"]))
    usual = {}
    for key, times in samples.items():
        if len(times) >= 3:
            times.sort()
            usual[key] = max(2 * times[len(times) // 2], STEP_FLOOR_S)
    return usual


def _step_limit(key: str, usual: dict[str, float], gates: dict | None) -> tuple[float, str]:
    """How long a running integration step may last before it is pointed out, and what that comes from."""
    name = key.split(":", 1)[1] if key.startswith(("gate:", "after:")) else None
    gate = (gates or {}).get(name) if name else None
    if gate is not None:
        # an integration gate with retry_cmd may run twice, each with the whole limit (never a closing step)
        runs = 2 if gate.retry_cmd and key.startswith("gate:") else 1
        limit = gate.timeout_min * 60 * runs + GATE_MARGIN_S
        said = f"el límite de la compuerta, {gate.timeout_min:g} min" + (", dos veces por su reintento" if runs == 2 else "")
        return limit, f"{said}, más {GATE_MARGIN_S // 60} min de margen"
    if key in usual:
        return usual[key], "el doble de lo que suele tardar este paso aquí"
    return MERGE_DEFAULT_S, "el valor por defecto, sin historial de este paso"


def _lock_limit(ticket: M.Ticket | None, gates: dict, integrate_gates: list[str]) -> float:
    """How long a lock may be held before it is pointed out. ``ticket``: the working one of this project that holds
    it, or ``None``."""
    if ticket is None:
        return LOCK_LONG_S
    from .compuertas import named

    names = set(named(ticket, gates))
    if ticket.state == M.MERGING:
        names |= set(integrate_gates)
    return sum(gates[n].timeout_min for n in names if n in gates) * 60 + LOCK_WORK_S


def _waited(tickets: dict[str, M.Ticket], integrate_locks: list[str], waiting: dict[str, set[str]],
            per_launch: list[str]) -> list[str]:
    """The locks a ticket of this project waits for: one in the queue (or to be integrated) by what it needs, as the
    files say; a working one (its round, its gate) by what the scheduler says in ``waiting``."""
    from . import locks

    names: list[str] = []
    for ticket in tickets.values():
        if ticket.state in (M.QUEUED, M.WAITING_LOCK):
            names += [n for n in ticket.locks if locks.norm(n) not in per_launch]       # those it does not wait for
        elif ticket.state == M.AWAITING_HUMAN and ticket.merge_requested:
            names += [*(n for n in ticket.locks if locks.norm(n) not in per_launch), *integrate_locks]
        elif ticket.state in M.ACTIVE_STATES:
            names += waiting.get(ticket.id) or ()
    return names


def outside_checks(state_dir: Path, project: str, now: float | None = None, gates: dict | None = None,
                   integrate_gates: list[str] | None = None, integrate_locks: list[str] | None = None,
                   waiting: dict[str, set[str]] | None = None, per_launch: list[str] | None = None,
                   keys: Callable[[list[str]], list[str]] | None = None) -> list[Problem]:
    """What can be seen from the files: locks and integrations. ``gates`` are the profile's (name -> GateSpec):
    a gate step is judged by its own ``timeout_min``; without them every step is judged by its history.
    ``integrate_gates``, ``integrate_locks``: those of ``[integrate]``. ``waiting``: ticket -> the locks its work
    under way waits for. ``per_launch``: the locks no ticket holds while it works (``[locks] per_launch``).
    ``keys``: ``Profile.lock_keys``, which of those names are this project's own; without it, those of every project."""
    from . import locks
    from .mailbox import Mailbox
    from .resultado import _line

    now = now or time.time()
    out: list[Problem] = []
    try:
        tickets = {t.id: t for t in Mailbox(state_dir / "mailbox").list()}
    except Exception:
        tickets = {}
    data = locks._load()
    # and what is in the queue in its name: an agent of it, or a person, with ``orq lock reserve --wait``
    waited = _waited(tickets, integrate_locks or [], waiting or {}, per_launch or [])
    waited = {*(keys or locks._names)(waited),
              *(name for wait in locks.waits(project) for name in wait.entry.names)}
    for key, raw in (data.get("holds") or {}).items():
        name = locks.label(key)
        holder = str(raw.get("holder") or "")
        since = float(raw.get("since") or now)
        mine = holder.startswith(f"orq {project} ")
        owner = str(raw.get("project") or "")
        if not mine and owner != project and not any(locks.clash(key, n) for n in waited):
            continue                    # another project's, and nothing here waits for it
        ticket = tickets.get(holder.rsplit(" ", 1)[-1]) if mine else None
        # what an ``orq lock run`` has is in use as long as its process lives (``locks._load`` drops the rest): a closing step
        # runs with its ticket already done
        if mine and ticket is not None and ticket.state not in M.ACTIVE_STATES and ticket.state != M.WAITING_LOCK \
                and not raw.get("run"):
            out.append(Problem(f"lock-idle:{name}:{holder}",
                               f"El cerrojo «{name}» lo tiene {ticket.id}, que está {ticket.state_label()}: no hace nada "
                               f"que lo necesite. Si sigue así, suéltalo con orq lock release --name {name}."))
        elif now - since > _lock_limit(ticket, gates or {}, integrate_gates or []):
            # the holder is free text of whoever took the lock: in one line and no longer than a name needs
            out.append(Problem(f"lock-long:{name}:{holder}:{int(since)}",
                               f"El cerrojo «{name}» lleva {int((now - since) / 60)} min tomado por {_line(holder, 80)}"
                               + (f", del proyecto {owner}" if owner and not holder.startswith(f"orq {owner} ") else "")
                               + (f" ({raw.get('purpose')})" if raw.get("purpose") else "") + ".",
                               str(raw.get("purpose") or "")))
    usual = None
    waiting = locks.ticket_waits(project)
    for ticket in tickets.values():
        if ticket.state != M.MERGING or ticket.id in waiting:
            continue
        started = next((h.ts for h in reversed(ticket.history) if h.state == M.MERGING), now)
        step = next((s for s in ticket.merge_steps if s.get("state") == "run"), None)
        if step is None:
            limit, why, since, label, tag = MERGE_DEFAULT_S, "el valor por defecto, sin un paso en curso", started, "?", ""
        else:
            usual = _usual_step_s(state_dir) if usual is None else usual
            limit, why = _step_limit(str(step.get("key") or ""), usual, gates)
            since = float(step.get("start") or started)
            label, tag = step.get("label") or step.get("key") or "?", f":{step.get('key')}"
        if now - since > limit:
            out.append(Problem(f"merge-long:{ticket.id}:{int(started)}{tag}",
                               f"{ticket.id} lleva {int((now - since) / 60)} min en el paso «{label}» de su integración "
                               f"(cota: {int(limit / 60)} min, {why})."))
    return out


#: the key of a problem that may come back: it is said again if it went away and returned
DISK_LOW = "disk-low"


def disk_checks(profile) -> list[Problem]:
    from .worktrees import short_of_space

    why = short_of_space(profile)
    return [Problem(DISK_LOW, f"{why[0].upper()}{why[1:]}. Los tickets que necesitan una esperan en la cola y salen "
                              "solos cuando vuelva a haber sitio.")] if why else []


def session_checks(hub, maestro=None, now: float | None = None) -> list[Problem]:
    """What only the session can see: its own processes and its Maestro. It also looks after the raw logs."""
    try:
        keep_logs(hub)
    except Exception:
        pass                            # tidying up must never stop the checks
    now = now or time.time()
    out = outside_checks(hub.state_dir, hub.profile.name, now, hub.profile.gates, hub.profile.integrate.gates,
                         hub.profile.integrate.locks, getattr(hub, "lock_waits", None), hub.profile.locks_per_launch,
                         hub.profile.lock_keys)
    out += disk_checks(hub.profile)
    for agent_id, run in list(hub.runs.items()):
        outcome = getattr(run, "outcome", None)
        if outcome is None or not outcome.results or not getattr(run, "running", False):
            continue
        if getattr(run.spec, "keep_open", False):
            continue                    # a conversation stays open on purpose
        last = getattr(run, "result_at", 0.0) or 0.0
        if last and now - last > AFTER_RESULT_S:
            out.append(Problem(f"alive:{agent_id}:{int(last)}",
                               f"{agent_id} entregó su resultado hace {int((now - last) / 60)} min y su proceso sigue vivo."))
    if maestro is not None and getattr(maestro, "run", None) is not None:
        view = hub.fleet.agents.get("maestro")
        if maestro.busy and view is not None and view.state == "LISTO" and view.state_since and now - view.state_since > 180:
            out.append(Problem(f"maestro-busy:{int(view.state_since)}",
                               "El Maestro figura ocupado, pero su proceso lleva más de 3 min esperando un mensaje: "
                               "orq y la CLI no coinciden en sus turnos."))
    return out


class Watch:
    """Says each new problem once, every ``every`` seconds at most."""

    def __init__(self, every: float = 60.0) -> None:
        self.every = every
        self.last = 0.0
        self.told: set[str] = set()

    def due(self, now: float | None = None) -> bool:
        now = now or time.time()
        if now - self.last < self.every:
            return False
        self.last = now
        return True

    def new(self, problems: list[Problem]) -> list[Problem]:
        fresh = [p for p in problems if p.key not in self.told]
        if not any(p.key == DISK_LOW for p in problems):
            self.told.discard(DISK_LOW)
        self.told |= {p.key for p in problems}
        return fresh


def render(problems: list[Problem]) -> str:
    if not problems:
        return "Nada raro: ningún cerrojo ocioso ni de más, ninguna integración atascada.\n"
    return "".join(f"- {p.text}\n" for p in problems)



# -- raw logs -----------------------------------------------------------------
#
# ``state/<project>/logs``: ``runs`` (each agent's raw stream), ``gates`` and ``assets`` (each job's output).
# A closed ticket's are compressed (``x.ndjson`` -> ``x.ndjson.gz``) and the Maestro's, which belongs to no
# ticket, is set aside by size and compressed. Whatever reads them must take both forms.

#: the folders of ``logs`` whose files are compressed (events.jsonl, next to them, rotates by itself)
LOG_DIRS = ("runs", "gates", "assets")
#: a closed ticket's logs are compressed this long after it closed and after their last write: a week in which
#: they can still be opened as they are
COMPRESS_AFTER_S = 7 * 24 * 3600
#: the Maestro's raw log is set aside when its next process finds it past this size (that of events.jsonl)
ROTATE_BYTES = 20 * 1024 * 1024
#: how often a session looks for logs to compress
COMPRESS_EVERY_S = 3600
#: a look stops after reading this much (a few seconds of work); the next pass goes on
PASS_BYTES = 256 * 1024 * 1024

#: the Maestro's raw log set aside by ``rotate_log``: nobody writes it any more
_ROTATED = re.compile(r"^maestro-\d{8}-\d{6}(-\d+)?$")
#: a job or an agent of a ticket: <ticket>-<role>-<time>-<n>
_OF_TICKET = re.compile(r"^([A-Z]+-\d+)-")


def run_logs(folder: Path) -> dict[str, list[Path]]:
    """The raw logs of a ``logs/runs`` folder by run, compressed or not, each run's files from the oldest. The
    pieces set aside of the Maestro's are part of its run."""
    found: dict[str, list[tuple[tuple, Path]]] = {}
    for path in folder.glob("*.ndjson*") if folder.is_dir() else []:
        name = path.name.removesuffix(".gz")
        if not name.endswith(".ndjson"):
            continue
        stem = name.removesuffix(".ndjson")
        aside = bool(_ROTATED.match(stem))
        # set aside first, then what was compressed of the current name, then what is being written
        found.setdefault("maestro" if aside else stem, []).append(((not aside, stem, path.name == name), path))
    return {run: [path for _, path in sorted(found[run])] for run in sorted(found)}


def log_patterns(agent_id: str) -> list[str]:
    """The glob patterns, inside ``logs/runs``, of every file that holds the raw log of ``agent_id``."""
    names = [f"{glob.escape(agent_id)}.ndjson"]
    if agent_id == "maestro":
        names.append("maestro-*.ndjson")
    return [pattern for name in names for pattern in (name, f"{name}.gz")]


def log_lines(path: Path) -> Iterator[str]:
    """The lines of a log, compressed or not. They end where the file cannot be read."""
    opener = gzip.open if path.suffix == ".gz" else open
    try:
        with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
            yield from fh
    except (OSError, EOFError, zlib.error):
        return


def rotate_log(path: Path, max_bytes: int = ROTATE_BYTES) -> Path | None:
    """Set ``path`` aside when it is past ``max_bytes`` (the next pass compresses it). Only with no process
    writing it. Returns its new name, or None when it stays."""
    try:
        if path.stat().st_size <= max_bytes:
            return None
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for n in itertools.count(1):
            aside = path.with_name(f"{path.stem}-{stamp}{f'-{n}' if n > 1 else ''}{path.suffix}")
            if not aside.exists() and not aside.with_name(aside.name + ".gz").exists():
                break
        os.rename(path, aside)          # fails on Windows while a process has it open: it stays
        return aside
    except OSError:
        return None


def compress_log(path: Path) -> bool:
    """Put ``path`` into ``path.gz``, after what that already held (an agent's id can come back another day),
    keeping its time. The original goes only once its content is in place; False when it stays as it was."""
    target, part, temp = (path.with_name(path.name + end) for end in (".gz", ".part", ".gz.tmp"))
    try:
        info = path.stat()
        with temp.open("wb") as out:
            if target.exists():
                with target.open("rb") as old:
                    shutil.copyfileobj(old, out)
            with path.open("rb") as source:
                with gzip.GzipFile(filename="", fileobj=out, mode="wb", compresslevel=6) as packed:
                    shutil.copyfileobj(source, packed)
                read = source.tell()
        os.utime(temp, (info.st_atime, info.st_mtime))
        os.rename(path, part)           # fails on Windows while a process has it open
        if part.stat().st_size != read:             # written to meanwhile
            raise OSError("cambió mientras se comprimía")
        os.replace(temp, target)
    except OSError:
        try:
            if part.exists() and not path.exists():
                os.rename(part, path)
            temp.unlink(missing_ok=True)
        except OSError:
            pass                        # the next pass puts it back
        return False
    try:
        part.unlink()
    except OSError:
        pass
    return True


def _may_compress(path: Path, closed: dict[str, float], running: set[str], now: float) -> bool:
    name = path.stem
    if name in running:
        return False
    if _ROTATED.match(name):
        return True
    ticket = _OF_TICKET.match(name)
    if ticket:
        if ticket[1] not in closed:
            return False
        since = closed[ticket[1]]
    elif name.startswith("x-"):         # of no ticket (`orq ask`): by its last write alone
        since = 0.0
    else:
        return False                    # the Maestro's current one, and whatever orq did not name
    try:
        return now - max(since, path.stat().st_mtime) >= COMPRESS_AFTER_S
    except OSError:
        return False


def compress_closed(state_dir: Path, tickets: list[M.Ticket], running: set[str], now: float | None = None,
                    budget: int = PASS_BYTES) -> bool:
    """Compress the raw logs whose time has come: those of tickets closed (and last written) ``COMPRESS_AFTER_S``
    ago, and the pieces of the Maestro's set aside. ``running``: the agents whose log is not to be touched. True
    when it stopped at ``budget`` with more to do."""
    from .worktrees import _cleaning

    now = now or time.time()
    closed = {t.id: next((h.ts for h in reversed(t.events) if h.state == t.state), t.updated)
              for t in tickets if t.state in M.TERMINAL_STATES}
    folders = [folder for folder in (state_dir / "logs" / name for name in LOG_DIRS) if folder.is_dir()]
    if not folders:
        return False
    with _cleaning(state_dir, "registros") as mine:         # one compressor per project at a time
        if not mine:
            return False
        spent = 0
        for folder in folders:
            for left in folder.glob("*.part"):              # a pass that was cut: back to its name, to be done again
                original = left.with_suffix("")
                with contextlib.suppress(OSError):          # one file must not stop the rest
                    if not original.exists():
                        os.rename(left, original)
            for left in folder.glob("*.gz.tmp"):
                with contextlib.suppress(OSError):
                    left.unlink(missing_ok=True)
            for path in sorted(folder.iterdir()):
                if path.suffix not in (".ndjson", ".log") or not _may_compress(path, closed, running, now):
                    continue
                if spent >= budget:
                    return True
                with contextlib.suppress(OSError):
                    size = path.stat().st_size
                    if compress_log(path):
                        spent += size
    return False


def keep_logs(hub) -> threading.Thread | None:
    """In a session, every ``COMPRESS_EVERY_S`` (at the next pass while there is more to do), compress what is
    due, in a thread of its own: the interface does not wait for it. Returns the thread it started."""
    thread = getattr(hub, "_logs_thread", None)
    now = time.monotonic()
    last = getattr(hub, "_logs_looked", None)
    if (thread is not None and thread.is_alive()) or (last is not None and now - last < COMPRESS_EVERY_S):
        return None
    hub._logs_looked = now
    running = set(hub.runs)

    def work() -> None:
        try:
            if compress_closed(hub.state_dir, hub.mailbox.list(), running):
                hub._logs_looked = None
        except Exception:
            pass                        # it is looked at again in another pass

    hub._logs_thread = threading.Thread(target=work, name="orq-registros")
    hub._logs_thread.start()
    return hub._logs_thread


#: what ``orq status`` may spend measuring the logs folder when the size kept is old (``worktrees.sizes``)
LOGS_SECONDS = 0.75


def logs_line(state_dir: Path) -> str:
    """One line for ``orq status``: what the project's logs folder takes, as the work folders are measured."""
    from .worktrees import sizes

    folder = state_dir / "logs"
    return f"Registros: {sizes(state_dir, [folder], LOGS_SECONDS).text()} en {folder}."
