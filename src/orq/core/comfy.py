"""ComfyUI as a local engine: started when there is work, stopped when it ends.

orq never installs it as a service. It runs the copy the profile points to (``[comfy] path``) as a
child process listening only on 127.0.0.1, after checking that the graphics card is free, and holds
the card's reservation while the server is up. Stopping it frees the card's memory at once.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .. import paths
from . import gpu

HOLDER = "orq comfyui"
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


@dataclass
class ComfyInfo:
    path: Path
    port: int = 8188

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def python(self) -> Path:
        venv = self.path / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        embedded = self.path.parent / "python_embeded" / "python.exe"        # the portable build
        return venv if venv.exists() else embedded


def _pid_file() -> Path:
    return paths.data_dir() / "comfyui.pid"


def install_nodes(info: ComfyInfo) -> list[str]:
    """Copy orq's own ComfyUI nodes (seamless textures) into ``custom_nodes`` when missing or outdated."""
    from ..assets import NODES

    copied = []
    for package in NODES.iterdir():
        if not package.is_dir() or package.name.startswith("__"):
            continue
        target = info.path / "custom_nodes" / package.name
        for source in package.glob("*.py"):
            dest = target / source.name
            if not dest.exists() or dest.read_bytes() != source.read_bytes():
                target.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest)
                copied.append(f"{package.name}/{source.name}")
    return copied


def find_blender() -> str | None:
    """Blender's executable, for exporting FBX and rendering previews. ``None`` when it is not installed."""
    found = shutil.which("blender")
    if found:
        return found
    roots = [Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Blender Foundation"]
    for root in roots:
        if root.exists():
            for candidate in sorted(root.glob("Blender*/blender.exe"), reverse=True):
                return str(candidate)
    return None


def other_requests_waiting(mailbox, except_id: str, profile=None, *, made: bool = False,
                           blocked_too: bool = False) -> bool:
    """Whether another asset ticket still has to generate, so it is worth leaving the server up.

    A ticket under review does not count: its review runs in the cloud and needs no card. Nor does one in the queue that
    cannot generate yet because it waits for another ticket: the concept it starts from (``--image ticket:T-NNN``) or
    what it goes after (``--despues-de``, looked at with ``profile``). ``made``: ``except_id`` has just generated, so
    what starts from it can go on at once if nobody reviews it. ``blocked_too``: count the ones that wait as well.
    """
    from . import models as M

    generating = (M.QUEUED, M.PREPARING, M.AUTHORING)
    for ticket in mailbox.list():
        if ticket.id != except_id and ticket.kind == "asset" and ticket.state in generating:
            if blocked_too or ticket.state != M.QUEUED or not _waits(mailbox, ticket, profile, except_id, made):
                return True
    return False


def _waits(mailbox, ticket, profile, except_id: str, made: bool) -> bool:
    """Whether a queued asset ticket cannot generate yet, as the scheduler would see it (it changes nothing)."""
    from . import despues, models as M
    from .mailbox import MailboxError

    source_id = ticket.asset.source_ticket if ticket.asset else None
    if source_id:
        try:
            source = mailbox.get(source_id)
        except MailboxError:
            return True
        if not (made and source_id == except_id and not source.reviews):
            verdicts = [v for v in source.verdicts if v.get("mode") == "asset"]
            if source.state not in (M.AWAITING_HUMAN, M.DONE) or (verdicts and verdicts[-1].get("verdict") != "APPROVE"):
                return True
    if ticket.after and profile is not None:
        try:
            return bool(despues.pending(profile, mailbox, ticket))
        except OSError:                 # no git to ask: not known, it counts
            return False
    return False


def answering(info: ComfyInfo, timeout: float = 1.5) -> dict | None:
    try:
        with urllib.request.urlopen(info.url + "/system_stats", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError):
        return None


def start(info: ComfyInfo, *, unity_agreed: bool = False, wait_s: float = 180) -> tuple[bool, str]:
    """Start the server if it is not running. Refuses while the card is busy."""
    if answering(info):
        return True, f"ComfyUI ya responde en {info.url}"
    if not (info.path / "main.py").exists():
        return False, f"no encuentro ComfyUI en {info.path} (ajústalo en [comfy] path)"
    if not info.python.exists():
        return False, f"no encuentro el Python de ComfyUI en {info.python}"
    current = gpu.read_lease()
    agreed = unity_agreed or (current is not None and current.holder == HOLDER and current.unity_agreed)
    if not agreed:
        free, why = gpu.can_use(HOLDER)
        if not free:
            return False, why
    else:
        lease_ok = current is None or current.holder == HOLDER
        if not lease_ok:
            return False, "la tarjeta está reservada por " + current.describe()
    install_nodes(info)
    log = paths.data_dir() / "logs" / "comfyui.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [str(info.python), "main.py", "--listen", "127.0.0.1", "--port", str(info.port), "--disable-auto-launch"],
        cwd=str(info.path), stdout=log.open("ab"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        creationflags=_NO_WINDOW | (subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0))
    _pid_file().write_text(str(proc.pid), encoding="utf-8")
    gpu.reserve(HOLDER, "servidor de ComfyUI", unity_agreed=agreed, pid=proc.pid, force=False)
    deadline = time.time() + wait_s
    while time.time() < deadline:
        if answering(info):
            return True, f"ComfyUI en marcha en {info.url} (proceso {proc.pid}); registro en {log}"
        if proc.poll() is not None:
            gpu.release(HOLDER)
            return False, f"ComfyUI terminó al arrancar (código {proc.returncode}); mira {log}"
        time.sleep(1)
    return False, f"ComfyUI no respondió en {wait_s:.0f} s; mira {log}"


def stop(info: ComfyInfo) -> str:
    """Stop the server orq started and give the card back."""
    try:
        pid = int(_pid_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pid = None
    stopped = False
    if pid is not None and gpu._pid_alive(pid):
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=_NO_WINDOW)
        else:
            os.kill(pid, 15)
        stopped = True
    _pid_file().unlink(missing_ok=True)
    gpu.release(HOLDER)
    if stopped:
        return f"ComfyUI detenido (proceso {pid}); la tarjeta queda libre"
    if answering(info):
        return "ComfyUI responde, pero no lo arrancó orq: ciérralo desde donde se abrió"
    return "ComfyUI no estaba en marcha"
