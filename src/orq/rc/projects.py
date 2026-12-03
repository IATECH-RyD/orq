"""Projects a phone may open on this computer, and the session that is always there to open them from.

``orq rc home`` runs a session in a folder of orq's own («Inicio»): it is what opens when Windows starts
(``orq rc wake on``), so a phone that switched the computer on always finds someone to talk to. From any
session, a phone may list the projects of this computer, open ``orq rc`` in one of them, or make a new
one, empty, with its git repository.

Which folders count as projects is the person's: the folders under ``[rc] projects`` of orq's own
configuration (never a project's ``orq.toml``) that hold a repository or an ``orq.toml``, and the projects
of orq's registry. A phone names a project by an id from that list; a path it sends is never opened.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .. import paths
from ..config import RcSpec, known_projects
from ..core.lock import InstanceLock

HOME_NAME = "Inicio"
#: a new project's folder name: letters, digits, spaces, dots, dashes; nothing a shell or a path reads apart
RE_NEW = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}$")
MAX_LISTED = 200


@dataclass
class Project:
    id: str
    name: str
    root: Path
    where: str          # the folder it is in, for telling two of the same name apart
    open: bool
    used: float         # when orq last kept something for it; 0: never


def home() -> Path:
    path = paths.data_dir() / HOME_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_home(root: Path) -> bool:
    try:
        return root.resolve() == (paths.data_dir() / HOME_NAME).resolve()
    except OSError:
        return False


def project_id(root: Path) -> str:
    return hashlib.sha1(str(root.resolve()).lower().encode("utf-8")).hexdigest()[:12]


def is_open(root: Path) -> bool:
    return InstanceLock(paths.state_dir(root) / "orq.lock").holder() is not None


def _used(root: Path) -> float:
    state = paths.state_dir(root)
    best = 0.0
    for name in ("session.json", "conversations", "mailbox"):
        try:
            best = max(best, (state / name).stat().st_mtime)
        except OSError:
            pass
    return best


def roots(spec: RcSpec) -> list[Path]:
    """Where new projects go and old ones are looked for: ``[rc] projects``, or else the folders that
    hold the projects orq already knows."""
    out: list[Path] = []
    for raw in spec.projects:
        path = Path(os.path.expandvars(os.path.expanduser(str(raw))))
        if path.is_dir() and path.resolve() not in out:
            out.append(path.resolve())
    if not out:
        for _name, root, _source in known_projects():
            parent = root.parent
            if parent.is_dir() and parent.resolve() not in out:
                out.append(parent.resolve())
    return out


def _looks_like_project(folder: Path) -> bool:
    return (folder / ".git").exists() or (folder / "orq.toml").is_file()


def listing(spec: RcSpec) -> list[Project]:
    seen: dict[str, Project] = {}

    def add(root: Path, name: str | None = None) -> None:
        try:
            root = root.resolve()
        except OSError:
            return
        if not root.is_dir() or is_home(root):
            return
        key = project_id(root)
        if key not in seen:
            seen[key] = Project(key, name or root.name, root, root.parent.name, is_open(root), _used(root))

    for name, root, _source in known_projects():
        add(root, name)
    for base in roots(spec):
        try:
            children = sorted(base.iterdir())
        except OSError:
            continue
        for child in children:
            if len(seen) >= MAX_LISTED:
                break
            if child.is_dir() and not child.name.startswith(".") and _looks_like_project(child):
                add(child)
    return sorted(seen.values(), key=lambda p: (not p.open, -p.used, p.name.lower()))


def find(spec: RcSpec, wanted: str) -> Project | None:
    return next((p for p in listing(spec) if p.id == wanted), None)


def create(base: Path, name: str) -> Path:
    """A new, empty project: its folder and a git repository in it."""
    name = name.strip()
    if not RE_NEW.match(name) or name.endswith((".", " ")) or ".." in name:
        raise ValueError("El nombre solo puede llevar letras, números, espacios, puntos y guiones (hasta 60).")
    folder = base / name
    if folder.exists():
        raise ValueError(f"Ya existe una carpeta {name} en {base}.")
    folder.mkdir(parents=True)
    git = shutil.which("git")
    if git:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        subprocess.run([git, "init", "-q"], cwd=folder, capture_output=True, timeout=30, creationflags=flags)
    return folder


def orq_command(*args: str) -> list[str]:
    orq = shutil.which("orq")
    return [orq, *args] if orq else [sys.executable, "-m", "orq.cli", *args]


def log_file(root: Path) -> Path:
    """Where a session with no window writes what it would have shown (one file per project, appended)."""
    return paths.data_dir() / "logs" / f"rc-{paths.project_key(root)}.log"


def background(root: Path, args: list[str]) -> int:
    """``orq rc <args>`` in ``root`` with no window, on its own: it outlives whoever opened it and writes to
    ``log_file(root)``. Returns its process id. (So that nobody needs a console open.)

    On Windows it is a console program run without a console window (CREATE_NO_WINDOW): the agents it
    launches share that hidden console, so none of them opens a window either."""
    log = log_file(root)
    log.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    with log.open("ab") as out:
        out.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} orq rc {' '.join(args)}\n".encode("utf-8"))
        out.flush()
        common = dict(cwd=root, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env, close_fds=True)
        command = orq_command("rc", *args)
        if sys.platform == "win32":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            try:
                return subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **common).pid
            except OSError:                                     # a job that does not let children go
                return subprocess.Popen(command, creationflags=flags, **common).pid
        return subprocess.Popen(command, start_new_session=True, **common).pid


def launch(root: Path) -> None:
    """``orq rc`` in ``root``, opened from the phone: with no window, like every session now."""
    background(root, [])


def running() -> list[tuple[str, int, Path]]:
    """The sessions open on this computer: ``(name, process id, state folder)``; Inicio is named so."""
    from ..core.lock import InstanceLock

    out = []
    base = paths.data_dir() / "state"
    for folder in sorted(base.iterdir()) if base.is_dir() else []:
        holder = InstanceLock(folder / "orq.lock").holder() if (folder / "orq.lock").exists() else None
        if holder:
            name = folder.name.rsplit("-", 1)[0] if "-" in folder.name else folder.name
            out.append((name, holder, folder))
    return out


def stop(pid: int, wait: float = 10.0) -> bool:
    """Close a session and the agents it launched. Its tickets are marked interrupted when it opens again."""
    import psutil

    try:
        proc = psutil.Process(pid)
        family = [*proc.children(recursive=True), proc]
    except psutil.Error:
        return False
    for p in family:
        try:
            p.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(family, timeout=wait)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    return True


def wait_open(root: Path, seconds: float = 20.0) -> bool:
    """Whether the session took the project's lock within ``seconds``."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if is_open(root):
            return True
        time.sleep(0.5)
    return is_open(root)
