"""Who is using the graphics card, and whether a local model may use it now.

Local models (Ollama, ComfyUI) share one card with whatever else runs on the machine, and the
one that matters is Unity: a local model loaded while Unity compiles, tests or renders makes
both slow, and can push one of them out of memory. orq therefore launches local work only when
the card is free, and says why it is waiting.

Three things decide it:

- **A reservation** (``gpu.json`` in orq's data folder): whoever holds it has the card, whoever
  does not waits. orq takes one while a local agent runs and gives it back when it ends. A person,
  or an agent working on another project, takes one with ``orq gpu reserve`` and gives it back
  with ``orq gpu release``. A reservation names its holder and expires.
- **Processes that use the card on their own**: by default, the Unity Editor (also in batch mode:
  compiling and testing load the engine), unless it runs with ``-batchmode -nographics``, which never opens
  the card: it is shown, and nobody waits for it. A reservation made with ``unity_agreed`` means the
  person running Unity said it would stay idle, and lets local work in anyway.
- **Free memory**: if other programs hold so much of the card that a local model would not fit.

Reading the machine launches ``nvidia-smi`` and walks the process list. While nothing local runs, holds the card or
waits for it (``set_idle``), ``state()`` answers with what it read in the last ``IDLE_EVERY_S``; whoever is about
to use the card goes through ``can_use``, which always reads it again.

Nothing here kills anything or waits: callers decide.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import paths

#: engines that run on this machine's graphics card
GPU_ENGINES = ("ollama", "comfy")
#: holder name orq uses for its own local runs
ORQ = "orq"
#: how often the card is read while nothing local wants it
IDLE_EVERY_S = 60.0

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_cache: dict[str, tuple[float, object]] = {}
_idle = False


def lease_file() -> Path:
    return paths.data_dir() / "gpu.json"


@dataclass
class Lease:
    holder: str
    purpose: str = ""
    since: float = field(default_factory=time.time)
    until: float | None = None
    #: the person or agent running Unity agreed to leave it idle during this reservation
    unity_agreed: bool = False
    pid: int | None = None

    @property
    def expired(self) -> bool:
        if self.until is not None and time.time() > self.until:
            return True
        # A reservation taken by a process that is gone is worthless (orq crashed mid-run).
        return self.pid is not None and not _pid_alive(self.pid)

    def describe(self) -> str:
        when = time.strftime("%H:%M", time.localtime(self.since))
        until = f" hasta las {time.strftime('%H:%M', time.localtime(self.until))}" if self.until else ""
        why = f" para {self.purpose}" if self.purpose else ""
        return f"{self.holder}{why}, desde las {when}{until}"


@dataclass
class Blocker:
    """A process that uses the card on its own, or a Unity that does not (``graphics``)."""

    name: str
    pid: int
    detail: str = ""
    #: False for a Unity started with ``-batchmode -nographics``: open (for the ``unity`` lock), but not on the card
    graphics: bool = True

    def describe(self) -> str:
        return self.name + (f" ({self.detail})" if self.detail else "")


@dataclass
class GpuState:
    lease: Lease | None = None
    #: what uses the card
    blockers: list[Blocker] = field(default_factory=list)
    #: a Unity open without graphics: shown, and nobody waits for it
    idle: list[Blocker] = field(default_factory=list)
    used_mb: int | None = None
    total_mb: int | None = None
    utilization: int | None = None
    #: local models Ollama has in memory right now: (name, MB)
    loaded: list[tuple[str, int]] = field(default_factory=list)

    @property
    def free_mb(self) -> int | None:
        if self.used_mb is None or self.total_mb is None:
            return None
        return self.total_mb - self.used_mb

    def lines(self) -> list[str]:
        out = []
        if self.used_mb is not None and self.total_mb is not None:
            out.append(f"memoria {self.used_mb / 1024:.1f} de {self.total_mb / 1024:.1f} GB en uso, "
                       f"uso del chip {self.utilization if self.utilization is not None else '?'} %")
        else:
            out.append("no se pudo leer la tarjeta (nvidia-smi no responde)")
        out.append("reservada por " + self.lease.describe() if self.lease else "sin reserva")
        for name, req in pending_requests().items():
            out.append(f"pedida por {name}" + (f" para {req.get('purpose')}" if req.get("purpose") else "")
                       + f", desde las {time.strftime('%H:%M', time.localtime(float(req.get('since', 0))))}")
        for blocker in self.blockers:
            out.append("en uso por " + blocker.describe())
        for blocker in self.idle:
            out.append(f"{blocker.describe()}: sin gráficos, no usa la tarjeta")
        for name, mb in self.loaded:
            out.append(f"modelo local cargado: {name} ({mb / 1024:.1f} GB)")
        return out


# -- reading the machine -------------------------------------------------------

def _pid_alive(pid: int) -> bool:
    from .lock import pid_alive

    return pid_alive(pid)


def _cached(key: str, ttl: float, compute):
    hit = _cache.get(key)
    if hit is not None and time.monotonic() - hit[0] < ttl:
        return hit[1]
    value = compute()
    _cache[key] = (time.monotonic(), value)
    return value


def clear_cache() -> None:
    _cache.clear()


def set_idle(idle: bool) -> None:
    """Said by whoever knows the queue (``Hub.gpu_watch``): nothing local runs or waits for the card here. A
    reservation or a request for the card, from anyone, is seen by ``state`` itself."""
    global _idle
    _idle = idle


def read_card() -> tuple[int | None, int | None, int | None]:
    """(MB used, MB total, % utilisation) of the first NVIDIA card, or Nones."""
    def compute():
        exe = shutil.which("nvidia-smi")
        if not exe:
            return None, None, None
        try:
            done = subprocess.run([exe, "--query-gpu=memory.used,memory.total,utilization.gpu",
                                   "--format=csv,noheader,nounits"], capture_output=True, text=True,
                                  timeout=8, creationflags=_NO_WINDOW)
            used, total, util = (int(x.strip()) for x in done.stdout.splitlines()[0].split(","))
            return used, total, util
        except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
            return None, None, None
    return _cached("card", 3.0, compute)


def _processes() -> list[tuple[int, str, str]]:
    """(pid, executable path, command line) of every process, best effort."""
    try:
        import psutil
    except ImportError:
        return []
    out = []
    # only the names of all of them: path and arguments are asked of the few that matter, they cost much more
    for proc in psutil.process_iter(["name"]):
        called = proc.info.get("name") or ""
        name = called.lower()
        if not name.startswith("unity") and name not in _watched_names():
            continue
        try:
            info = proc.as_dict(["exe", "cmdline"])
        except psutil.NoSuchProcess:
            continue
        out.append((proc.pid, info.get("exe") or called, " ".join(info.get("cmdline") or [])))
    return out


_extra_watched: list[str] = []


def _watched_names() -> set[str]:
    return {name.lower() for name in _extra_watched}


def watch(names: list[str]) -> None:
    """Other programs (by executable name) that should also count as using the card."""
    _extra_watched[:] = [n for n in names if n]


def find_blockers() -> list[Blocker]:
    """Every Unity Editor open and every program watched, also a Unity that does not use the card (``graphics``)."""
    def compute():
        found = []
        for pid, exe, cmdline in _processes():
            low = exe.replace("\\", "/").lower()
            if low.endswith("/editor/unity.exe") or (low.endswith("unity") and "/editor/" in low):
                project = _arg(cmdline, "-projectPath") or _arg(cmdline, "-projectpath")
                mode = "en batch" if "-batchmode" in cmdline else "Editor abierto"
                what = ""
                if "-runTests" in cmdline or "-runtests" in cmdline:
                    what = ", ejecutando tests"
                elif "-executeMethod" in cmdline:
                    what = ", ejecutando " + (_arg(cmdline, "-executeMethod") or "un método")
                detail = f"{mode}{what}" + (f", proyecto {Path(project).name}" if project else "")
                # only in batch mode does Unity do without the card: an Editor with its window uses it all the same
                without = {"-nographics", "-batchmode"} <= set(cmdline.lower().split())
                found.append(Blocker("Unity", pid, detail, graphics=not without))
            elif Path(exe).name.lower() in _watched_names():
                found.append(Blocker(Path(exe).name, pid))
        return found
    return _cached("blockers", 2.0, compute)


def _arg(cmdline: str, flag: str) -> str | None:
    parts = cmdline.split()
    for index, part in enumerate(parts):
        if part.strip('"') == flag and index + 1 < len(parts):
            return parts[index + 1].strip('"')
    return None


def loaded_local_models() -> list[tuple[str, int]]:
    def compute():
        from ..adapters.ollama import get_json

        models = (get_json("/api/ps", timeout=0.8) or {}).get("models") or []
        return [(m.get("name") or "?", int((m.get("size_vram") or m.get("size") or 0) / 2 ** 20)) for m in models]
    return _cached("ollama", 3.0, compute)


# -- the reservation -----------------------------------------------------------

def read_lease() -> Lease | None:
    try:
        data = json.loads(lease_file().read_text(encoding="utf-8"))
        lease = Lease(**{k: v for k, v in data.items() if k in Lease.__dataclass_fields__})
    except (OSError, ValueError, TypeError):
        return None
    return None if lease.expired else lease


def reserve(holder: str, purpose: str = "", minutes: float | None = None, *, unity_agreed: bool = False,
            pid: int | None = None, force: bool = False) -> tuple[bool, str]:
    """Take the card. Fails when someone else holds it, unless ``force``."""
    from .mailbox import atomic_write_text

    current = read_lease()
    if current is not None and current.holder != holder and not force:
        return False, "la tarjeta ya está reservada por " + current.describe()
    lease = Lease(holder=holder, purpose=purpose, until=time.time() + minutes * 60 if minutes else None,
                  unity_agreed=unity_agreed, pid=pid)
    atomic_write_text(lease_file(), json.dumps(lease.__dict__, ensure_ascii=False, indent=2))
    clear_cache()
    return True, "reservada por " + lease.describe()


def release(holder: str | None = None) -> bool:
    """Give the card back. With a holder, only that holder's reservation is removed."""
    current = read_lease()
    if current is None:
        lease_file().unlink(missing_ok=True)
        return False
    if holder is not None and current.holder != holder:
        return False
    lease_file().unlink(missing_ok=True)
    clear_cache()
    return True


# -- asking for the card ---------------------------------------------------------

def requests_file() -> Path:
    return paths.data_dir() / "gpu-peticiones.json"


def _read_requests() -> dict[str, dict]:
    try:
        data = json.loads(requests_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    now = time.time()
    # A request nobody renewed in two hours is forgotten: whoever made it is gone.
    return {k: v for k, v in data.items() if isinstance(v, dict) and now - float(v.get("since", 0)) < 7200}


def request(holder: str, purpose: str = "") -> None:
    """Say that ``holder`` wants the card: whoever has it finishes its current piece of work and lets go."""
    from .mailbox import atomic_write_text

    data = _read_requests()
    data[holder] = {"purpose": purpose, "since": time.time()}
    atomic_write_text(requests_file(), json.dumps(data, ensure_ascii=False, indent=2))
    clear_cache()


def withdraw(holder: str) -> None:
    from .mailbox import atomic_write_text

    data = _read_requests()
    if data.pop(holder, None) is not None:
        atomic_write_text(requests_file(), json.dumps(data, ensure_ascii=False, indent=2))


def pending_requests(except_holder: str | None = None) -> dict[str, dict]:
    return {k: v for k, v in _read_requests().items() if k != except_holder}


# -- the decision --------------------------------------------------------------

def _measure() -> tuple:
    return read_card(), find_blockers(), loaded_local_models()


def state(fresh: bool = False) -> GpuState:
    """Who has the card. ``fresh``: read it now, also while idle (``set_idle``). The reservation is always read."""
    lease = read_lease()
    if fresh or not _idle or lease is not None or pending_requests():
        reading = _measure()
        _cache["state"] = (time.monotonic(), reading)
    else:
        reading = _cached("state", IDLE_EVERY_S, _measure)
    (used, total, util), found, loaded = reading
    return GpuState(lease=lease, blockers=[b for b in found if b.graphics],
                    idle=[b for b in found if not b.graphics], used_mb=used, total_mb=total,
                    utilization=util, loaded=loaded)


def can_use(holder: str = ORQ, need_mb: int = 0, current: GpuState | None = None) -> tuple[bool, str]:
    """Whether ``holder`` may start local work on the card now, and if not, why not."""
    s = current or state(fresh=True)
    lease = s.lease
    if lease is not None and lease.holder != holder:
        return False, "la tarjeta está reservada por " + lease.describe()
    asking = pending_requests(except_holder=holder)
    if asking:
        who = ", ".join(f"{name}" + (f" (para {v.get('purpose')})" if v.get("purpose") else "") for name, v in asking.items())
        return False, f"{who} pidió la tarjeta"
    agreed = lease is not None and lease.holder == holder and lease.unity_agreed
    blockers = [b for b in s.blockers if b.graphics and not (agreed and b.name == "Unity")]
    if blockers:
        return False, "la tarjeta está en uso por " + ", ".join(b.describe() for b in blockers)
    if need_mb and s.free_mb is not None:
        ours = sum(mb for _, mb in s.loaded)          # what our own local models hold comes back to us
        if s.free_mb + ours < need_mb:
            return False, (f"otra aplicación ocupa la tarjeta: quedan {(s.free_mb + ours) / 1024:.1f} GB libres "
                           f"y hacen falta unos {need_mb / 1024:.0f} GB")
    return True, ""


def unload_local_models() -> list[str]:
    """Ask Ollama to free the card now instead of keeping its models loaded for minutes."""
    from ..adapters.ollama import get_json

    freed = []
    for name, _ in loaded_local_models():
        get_json("/api/generate", timeout=20, payload={"model": name, "keep_alive": 0})
        freed.append(name)
    clear_cache()
    return freed


def own_pid() -> int:
    return os.getpid()
