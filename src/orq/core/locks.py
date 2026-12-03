"""Named locks shared by every orq session and by people: ``unity``, ``adb``, ``phone``, ``main``...

The graphics card has its own arbiter (core/gpu.py); these are for the other things two agents must not
use at once: a Unity Editor on the project, the phone connected over adb, the main branch while someone
merges. A ticket that names locks (``--lock unity``) waits until they are free, takes them while it runs
and gives them back when it ends. Another session or a person takes one with ``orq lock reserve --by
<who> --name unity [--wait]`` and gives it back with ``orq lock release``.

A reservation ends by itself when its time is up or when the process that took it is gone. A request
(``--wait``) makes everyone else wait and asks whoever holds the lock to let go after its current piece
of work. The ``unity`` lock also counts as taken while a Unity Editor runs without anyone holding it.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .. import paths

#: requests older than this are forgotten (a session that asked and then died)
REQUEST_TTL = 2 * 3600


def locks_file() -> Path:
    return paths.data_dir() / "locks.json"


@dataclass
class Hold:
    holder: str
    purpose: str = ""
    since: float = field(default_factory=time.time)
    until: float | None = None
    pid: int | None = None

    @property
    def expired(self) -> bool:
        if self.until is not None and time.time() > self.until:
            return True
        if self.pid is not None:
            from .lock import pid_alive
            return not pid_alive(self.pid)
        return False

    def describe(self) -> str:
        when = time.strftime("%H:%M", time.localtime(self.since))
        until = f" hasta las {time.strftime('%H:%M', time.localtime(self.until))}" if self.until else ""
        why = f" para {self.purpose}" if self.purpose else ""
        return f"{self.holder}{why}, desde las {when}{until}"


def _load() -> dict:
    try:
        data = json.loads(locks_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data.setdefault("holds", {})
    data.setdefault("requests", {})
    return data


def _save(data: dict) -> None:
    from .mailbox import atomic_write_text

    locks_file().parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(locks_file(), json.dumps(data, indent=2, ensure_ascii=False))


def norm(name: str) -> str:
    return name.strip().lower()


def holder_of(name: str) -> Hold | None:
    data = _load()
    raw = data["holds"].get(norm(name))
    if not raw:
        return None
    hold = Hold(**raw)
    if hold.expired:
        del data["holds"][norm(name)]
        _save(data)
        return None
    return hold


def pending(name: str, except_holder: str | None = None) -> dict[str, dict]:
    data = _load()
    now = time.time()
    asks = data["requests"].get(norm(name), {})
    return {who: r for who, r in asks.items() if who != except_holder and now - float(r.get("since", 0)) < REQUEST_TTL}


def _outside_holder(name: str) -> str | None:
    """Something on the machine using the resource without a reservation."""
    if norm(name) == "unity":
        from . import gpu
        found = [b for b in gpu.find_blockers() if b.name == "Unity"]
        if found:
            return found[0].describe() + " sin reserva"
    return None


def can_take(name: str, holder: str) -> tuple[bool, str]:
    hold = holder_of(name)
    if hold is not None and hold.holder != holder:
        return False, f"cerrojo {norm(name)} tomado por {hold.describe()}"
    asks = pending(name, except_holder=holder)
    if asks and (hold is None or hold.holder != holder):
        who = next(iter(asks))
        return False, f"{who} pidió el cerrojo {norm(name)}"
    if hold is None:
        outside = _outside_holder(name)
        if outside:
            return False, f"cerrojo {norm(name)}: {outside}"
    return True, ""


def reserve(name: str, holder: str, purpose: str = "", minutes: float | None = None, *,
            pid: int | None = None, force: bool = False) -> tuple[bool, str]:
    if not force:
        ok, why = can_take(name, holder)
        if not ok:
            return False, why
    data = _load()
    hold = Hold(holder=holder, purpose=purpose, until=time.time() + minutes * 60 if minutes else None, pid=pid)
    data["holds"][norm(name)] = asdict(hold)
    _save(data)
    return True, f"cerrojo {norm(name)} tomado por {hold.describe()}"


def release(name: str, holder: str | None = None) -> bool:
    data = _load()
    raw = data["holds"].get(norm(name))
    if not raw or (holder and raw.get("holder") != holder):
        return False
    del data["holds"][norm(name)]
    _save(data)
    return True


def request(name: str, holder: str, purpose: str = "") -> None:
    data = _load()
    data["requests"].setdefault(norm(name), {})[holder] = {"purpose": purpose, "since": time.time()}
    _save(data)


def withdraw(name: str, holder: str) -> None:
    data = _load()
    asks = data["requests"].get(norm(name), {})
    if asks.pop(holder, None) is not None:
        if not asks:
            data["requests"].pop(norm(name), None)
        _save(data)


def take_all(names: list[str], holder: str, purpose: str, pid: int | None = None) -> tuple[bool, str]:
    """All of them or none: a ticket never sits holding one lock while it waits for another."""
    for name in names:
        ok, why = can_take(name, holder)
        if not ok:
            return False, why
    taken = []
    for name in names:
        ok, why = reserve(name, holder, purpose, pid=pid)
        if not ok:
            for done in taken:
                release(done, holder)
            return False, why
        taken.append(name)
    return True, ""


def release_all(names: list[str], holder: str) -> None:
    for name in names:
        release(name, holder)


def status(names: list[str] | None = None) -> list[str]:
    """One line per lock that is known, held or asked for."""
    data = _load()
    known = sorted(set(names or []) | set(data["holds"]) | set(data["requests"]))
    out = []
    for name in known:
        hold = holder_of(name)
        line = f"{name}: " + (f"tomado por {hold.describe()}" if hold else "libre")
        if hold is None:
            outside = _outside_holder(name)
            if outside:
                line = f"{name}: ocupado, {outside}"
        asks = pending(name)
        if asks:
            line += "; pedido por " + ", ".join(asks)
        out.append(line)
    return out
