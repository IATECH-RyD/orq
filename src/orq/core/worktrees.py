"""Getting an orq worktree ready for work, and removing it without touching anything it links to.

A git worktree only has what git tracks. A project keeps other things next to its code that agents
need: notes between sessions (``.claude/relevo``), each role's memory (``.claude/agent-memory``),
local settings, and caches that take an engine an hour to rebuild (Unity's ``Library/PackageCache``).
The ``[worktrees]`` section of the profile says what to do with each:

- ``link``: folders the worktree shares with the main checkout (a directory junction on Windows, a
  symbolic link elsewhere): what an agent writes there lands in the real folder;
- ``copy``: files copied once (local settings);
- ``seed``: folders copied once (robocopy on Windows) so the engine does not rebuild them.

DANGER, and why ``remove`` exists: deleting a worktree with something that follows links (PowerShell
5.1 ``Remove-Item -Recurse``, ``git worktree remove --force`` on some setups, old ``shutil.rmtree``)
can empty the real folders behind them. orq records the links it made, outside the worktree, and
``remove`` takes them away first (removing the link itself, never what it points to), checks that
nothing in the worktree still points out, and only then deletes the rest.

Where they go: ``state/<project>/worktrees``, or ``[worktrees] dir`` (``base_dir``). Folders made before that was
set stay where they are, so whoever walks them looks in both places (``bases``). A closed ticket's folder goes away
by itself without losing work (``clean_closed``), and ``[worktrees] min_free_gb`` keeps orq from preparing new ones
on a full disk (``short_of_space``).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass
from pathlib import Path

from . import models as M

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

#: how long ``_git`` waits for git before it cuts it; who deletes a whole work folder is given longer
GIT_TIMEOUT_S = 120.0
#: the same for the questions about a clash (``unmerged_files``, ``came_in``): only a measure, not worth a longer wait
CLASH_TIMEOUT_S = 20.0
#: how many commits of the project's branch are looked at to say with whom a branch clashed
CLASH_COMMITS = 100
#: how much of git's own error is told to the person
WHY_LIMIT = 200
#: the first git whose ``merge-tree`` writes the merged tree (``--write-tree``)
MERGE_TREE_SINCE = (2, 38)
GIT_FOLDER_TIMEOUT_S = 600.0

#: a ticket in one of these is closed: nothing works it again (a failed one may go back to the queue)
CLOSED = frozenset({M.DONE, M.CANCELLED})


class Leftovers(OSError):
    """A work folder that could not be deleted whole: ``paths`` says what is still there."""

    def __init__(self, folder: Path, paths: list[str]) -> None:
        shown = ", ".join(paths[:20]) + (f" y {len(paths) - 20} más" if len(paths) > 20 else "")
        super().__init__(f"quedan restos en {folder}" + (f" ({len(paths)}): {shown}" if paths else
                                                        " (la carpeta, vacía)")
                         + ". Se reintenta en la siguiente limpieza")
        self.folder, self.paths = folder, paths


def extended(path: Path | str) -> str:
    """``path`` as Windows takes it past 260 characters (``\\\\?\\``); as it is elsewhere."""
    if sys.platform != "win32":
        return os.fspath(path)
    text = os.path.abspath(path)
    if text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def _same(a: Path | str, b: Path | str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def base_dir(profile) -> Path:
    """Where this project's new work folders go."""
    return Path(profile.worktrees.dir) if profile.worktrees.dir else profile.state_dir / "worktrees"


def bases(profile) -> list[Path]:
    """Every place where this project may have work folders: the configured one, and orq's own of before."""
    new, old = base_dir(profile), profile.state_dir / "worktrees"
    return [new] if _same(new, old) else [new, old]


def profile_of(state_dir: Path, *starts: Path | str | None):
    """The profile of the project whose state is ``state_dir``, looked for from the folders in ``starts``, or None:
    for whoever was given the state folder only. No other project's is loaded, and an unreadable one is None."""
    from .. import paths
    from ..config import find_root, load_profile

    for start in starts:
        if not start:
            continue
        try:
            root = find_root(Path(start))
            if _same(paths.state_dir(root), state_dir):
                return load_profile(root)
        except Exception:       # a profile being edited, a disk that is gone: the caller goes on with the old folder
            continue
    return None


def main_checkout(folder: Path) -> Path | None:
    """The repository folder a worktree was made from, by its ``.git`` file; None when it does not say."""
    marker = _git_marker(folder)            # <repository>/.git/worktrees/<name>
    return marker.parents[2] if marker is not None and len(marker.parents) > 2 else None


def folder_for(profile, ticket: M.Ticket) -> Path:
    """The work folder of a ticket: the one it has, or where a new one goes."""
    if not ticket.worktree:
        return base_dir(profile) / ticket.id
    own = Path(ticket.worktree)
    # one it does not have yet (a rescue names it beforehand) or no longer has goes where the new ones go
    return own if own.exists() else base_dir(profile) / own.name


def _common_git_dir(root: Path) -> Path | None:
    code, out = _git(root, "rev-parse", "--git-common-dir")
    if code != 0 or not out:
        return None
    found = Path(out)
    return found if found.is_absolute() else root / found


def _git_marker(folder: Path) -> Path | None:
    """What a worktree's ``.git`` file points at (``<repository>/worktrees/<name>``), or None without one."""
    try:
        text = (folder / ".git").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not text.startswith("gitdir:"):
        return None
    found = Path(text[len("gitdir:"):].strip())
    return found if found.is_absolute() else folder / found


def _shared_git_dir(root: Path) -> Path | None:
    """``_common_git_dir``, without a process where the folder itself shows it."""
    own = root / ".git"
    return own if own.is_dir() else _common_git_dir(root)


def _stale_records(root: Path) -> bool:
    """Whether ``git worktree prune`` would have anything to take away, read where git keeps its record of each worktree:
    one whose folder is gone, that cannot be read, or two of the same folder. A locked one stays. Yes when in doubt."""
    common = _shared_git_dir(root)
    if common is None:
        return True
    seen: set[str] = set()
    try:
        records = list((common / "worktrees").iterdir())
    except FileNotFoundError:
        return False
    except OSError:
        return True
    for record in records:
        try:
            if (record / "locked").exists():
                continue
            said = (record / "gitdir").read_text(encoding="utf-8").strip()
            where = os.path.normcase(os.path.abspath(record / said))
            if not said or where in seen or not os.path.exists(extended(Path(where))):
                return True
        except (OSError, ValueError):
            return True
        seen.add(where)
    return False


def prune_records(root: Path) -> None:
    """``git worktree prune``, launched only when some record is stale."""
    if _stale_records(root):
        _git(root, "worktree", "prune")


def belongs(root: Path, folder: Path) -> bool:
    """Whether ``folder`` is a git worktree of this repository."""
    marker, common = _git_marker(folder), _common_git_dir(root)
    return marker is not None and common is not None and _same(marker.parent, common / "worktrees")


def of_another(root: Path, folder: Path) -> bool:
    """Whether ``folder`` says it is another repository's (two projects given the same ``[worktrees] dir``)."""
    return (folder / ".git").exists() and not belongs(root, folder)


def folders(profile) -> list[Path]:
    """This project's work folders, in both places. Another project's, in a shared one, are not counted."""
    found, common = [], None
    for base in bases(profile):
        try:
            children = sorted(p for p in base.iterdir() if p.is_dir())
        except OSError:
            continue
        for child in children:
            if is_link(child):
                continue
            if (child / ".git").exists():       # ``of_another``, asking for the repository's git folder only once
                if common is None:
                    common = _shared_git_dir(profile.root)
                marker = _git_marker(child)
                if marker is None or common is None or not _same(marker.parent, common / "worktrees"):
                    continue
            found.append(child)
    return found


def folder_of_branch(root: Path, branch: str) -> Path | None:
    """Where git has ``branch`` checked out as a worktree (never the project folder), wherever that is."""
    code, out = _git(root, "worktree", "list", "--porcelain")
    current = None
    for line in out.splitlines() if code == 0 else []:
        if line.startswith("worktree "):
            current = Path(line[len("worktree "):])
        elif line == f"branch refs/heads/{branch}" and current is not None:
            return None if _same(current, root) else current
    return None


# -- space ------------------------------------------------------------------------------------

def free_bytes(path: Path) -> int:
    """Free space on the disk where ``path`` is, or would be."""
    path = Path(os.path.abspath(path))
    for candidate in (path, *path.parents):
        if candidate.is_dir():
            return shutil.disk_usage(candidate).free
    raise OSError(f"no existe el disco de {path}")


def short_of_space(profile) -> str:
    """Why no new work folder may be prepared now ([worktrees] min_free_gb), or "" if one may. The text does not
    change with the free space, so that whoever says it says it once."""
    least = profile.worktrees.min_free_gb
    if not least:
        return ""
    base = base_dir(profile)
    try:
        if free_bytes(base) >= least * 1024 ** 3:
            return ""
    except OSError as exc:
        return f"no se puede mirar el disco de las carpetas de trabajo ({exc})"
    return (f"el disco de las carpetas de trabajo ({base}) tiene menos de {least:g} GB libres "
            f"([worktrees] min_free_gb): no se preparan carpetas nuevas hasta que haya sitio")


def size_bytes(folder: Path) -> int:
    """What a folder's own files take. Links are not followed: what they point at is not its own."""
    return size_within(folder)[0]


def size_within(folder: Path, deadline: float | None = None) -> tuple[int, bool]:
    """``size_bytes`` that stops at ``deadline`` (``time.monotonic``): what it had counted, and whether that is all."""
    total, seen, pending = 0, 0, [extended(folder)]
    while pending:
        if deadline is not None and time.monotonic() >= deadline:
            return total, False
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    seen += 1
                    if deadline is not None and seen % 256 == 0 and time.monotonic() >= deadline:
                        return total, False
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if entry.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        else:
                            total += info.st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total, True


def size_text(size: int) -> str:
    value = float(size)
    for unit in ("B", "kB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit in ("B", "kB") else f"{value:.1f} {unit}"
        value /= 1024
    return ""                               # pragma: no cover


#: a size kept is good for at least this long; then whoever may (the open session, ``measure``, whole and in a thread,
#: or ``orq status`` in the seconds it has) measures it again, but only if the folder had activity (``_to_measure``)
MEASURE_AGAIN_S = 30 * 60
#: what ``orq status`` may spend measuring the work folders: hundreds of thousands of files take minutes
STATUS_SECONDS = 1.5


@dataclass
class Sizes:
    """What some folders take, for whoever cannot walk them whole."""

    total: int = 0
    #: False: some folder was never measured whole, and ``total`` only has what there was time to count of it
    whole: bool = True
    #: when the oldest of the sizes kept that make up ``total`` was measured
    oldest: float | None = None

    def text(self, now: float | None = None) -> str:
        """``3.0 MB``, ``al menos 3.0 MB``, ``41.2 GB (medido hace 12 min)``."""
        said = ("" if self.whole else "al menos ") + size_text(self.total)
        minutes = int(((now or time.time()) - self.oldest) // 60) if self.oldest else 0
        if minutes < 1:
            return said
        return said + f" (medido hace {f'{minutes} min' if minutes < 120 else f'{minutes // 60} h'})"


def _sizes_file(state_dir: Path) -> Path:
    return state_dir / "worktree-sizes.json"


def _sizes_kept(state_dir: Path) -> dict[str, tuple[float, int]]:
    """folder -> (when it was measured whole, bytes)."""
    return {path: (float(entry[0]), int(entry[1])) for path, entry in _read_json(_sizes_file(state_dir)).items()
            if isinstance(entry, list) and len(entry) == 2 and all(isinstance(n, (int, float)) for n in entry)}


def _keep_sizes(state_dir: Path, measured: dict[str, tuple[float, int]]) -> None:
    """Add what was measured to what is kept, without the folders that are gone."""
    from .mailbox import atomic_write_text

    kept = {path: entry for path, entry in {**_sizes_kept(state_dir), **measured}.items() if os.path.isdir(path)}
    with suppress(OSError):
        atomic_write_text(_sizes_file(state_dir), json.dumps(kept))


def _claimed(state_dir: Path) -> set[str]:
    """The tickets a live orq is working now, this one included (``state/claims``). Nothing is cleared here."""
    from .lock import pid_alive

    out: set[str] = set()
    for path in (state_dir / "claims").glob("*.json"):
        data = _read_json(path)
        pid, ids = data.get("pid"), data.get("ids")
        if isinstance(pid, int) and isinstance(ids, list) and pid and pid_alive(pid):
            out.update(str(i) for i in ids)
    return out


def _to_measure(state_dir: Path, found: list[Path], kept: dict[str, tuple[float, int]], now: float) -> list[Path]:
    """The folders of ``found`` worth walking: those never measured, and of those whose size is older than
    ``MEASURE_AGAIN_S`` the ones that had activity since. The rest keep their size, with its age.

    Activity is told without walking: an agent or a gate is working in the folder's ticket (a claim), the ticket was
    saved since (every launch, gate and end of work saves it), or the folder's own modification time moved. A change
    deep inside a folder made by hand, outside any ticket, is not seen. What is no work folder (the logs, which grow
    inside their files) goes by age alone."""
    claimed: set[str] | None = None
    out = []
    for folder in found:
        entry = kept.get(str(folder))
        if entry is None:
            out.append(folder)
            continue
        at = entry[0]
        if now - at < MEASURE_AGAIN_S:
            continue
        if folder == state_dir / "logs":
            out.append(folder)
            continue
        # ``T-001``, and ``T-001-rescate`` or ``T-001-integra``, which are its ticket's too
        names = {folder.name, folder.name.rsplit("-", 1)[0]}
        if claimed is None:
            claimed = _claimed(state_dir)
        if names & claimed or any(_touched(path, at) for path in
                                  (folder, *(state_dir / "mailbox" / f"{name}.json" for name in names))):
            out.append(folder)
    return out


def _touched(path: Path, since: float) -> bool:
    try:
        return os.stat(extended(path)).st_mtime >= since
    except OSError:
        return False


def sizes(state_dir: Path, found: list[Path], seconds: float = STATUS_SECONDS) -> Sizes:
    """What ``found`` take, answered in about ``seconds``: from what is kept, measuring first what has no size yet and
    then what is old and had activity (``_to_measure``). What does not fit in that time keeps its old size (``oldest``
    says from when) or, without one, what was counted of it (``whole`` is False)."""
    deadline, now = time.monotonic() + seconds, time.time()
    kept, measured, out = _sizes_kept(state_dir), {}, Sizes()
    due = _to_measure(state_dir, found, kept, now)
    for folder in sorted(due, key=lambda f: kept.get(str(f), (0.0, 0))[0]):
        size, whole = size_within(folder, deadline)
        if whole:
            measured[str(folder)] = (now, size)
        elif str(folder) not in kept:
            out.total += size
            out.whole = False
    if measured:
        _keep_sizes(state_dir, measured)
    used = [entry for f in found if (entry := measured.get(str(f)) or kept.get(str(f)))]
    out.total += sum(size for _, size in used)
    out.oldest = min((at for at, _ in used), default=None)
    return out


def measure(state_dir: Path, found: list[Path]) -> None:
    """Measure whole the folders whose size is not known, or is old and had activity (``_to_measure``), one after
    another, and keep each as it ends: the open session does it in a thread (``Scheduler._measure``), so that
    ``orq status`` only has to read."""
    with _cleaning(state_dir, "medidas") as mine:           # one orq per project at a time
        for folder in _to_measure(state_dir, found, _sizes_kept(state_dir), time.time()) if mine else []:
            if folder.is_dir():
                started = time.time()       # what changes while it is walked is looked at again next time
                size = size_bytes(folder)
                _keep_sizes(state_dir, {str(folder): (started, size)})


def disk_line(profile) -> str:
    """One line for ``orq status``: what the work folders take (``sizes``: never a whole walk of them) and what is left
    on their disk, which is always looked at now."""
    found = folders(profile)
    try:
        free = f"quedan {size_text(free_bytes(base_dir(profile)))} libres en su disco"
    except OSError:
        free = "no se puede mirar su disco"
    count = f"{len(found)}, ocupan {sizes(profile.state_dir, found).text()}" if found else "ninguna"
    short = short_of_space(profile)
    return f"Carpetas de trabajo: {count}; {free} ({base_dir(profile)})." + (f" Ojo: {short}." if short else "")


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# -- links ------------------------------------------------------------------------------------

def _record_file(state_dir: Path, worktree: Path) -> Path:
    return state_dir / "worktree-links" / f"{worktree.name}.json"


def is_link(path: Path) -> bool:
    """A symbolic link or, on Windows, a directory junction."""
    try:
        if path.is_symlink():
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction is not None:
            return bool(isjunction(path))
        return bool(os.lstat(path).st_file_attributes & 0x400) if sys.platform == "win32" else False
    except OSError:
        return False


def _make_link(target: Path, link: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            return
        except (ImportError, OSError):
            done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True,
                                  text=True, creationflags=_NO_WINDOW)
            if done.returncode != 0:
                raise OSError(f"no se pudo enlazar {link}: {done.stdout.strip()} {done.stderr.strip()}")
            return
    os.symlink(target, link, target_is_directory=True)


def unlink(path: Path) -> None:
    """Remove a link itself, never what it points to."""
    if sys.platform == "win32":
        os.rmdir(path)              # on a junction or a directory symlink this removes only the link
    else:
        os.unlink(path)


def prepare(root: Path, worktree: Path, state_dir: Path, spec) -> list[str]:
    """Link, copy and seed what the profile names. Returns one line per thing done, for the log."""
    done: list[str] = []
    links: list[str] = []
    for rel in spec.link:
        source, dest = root / rel, worktree / rel
        if not source.exists():
            continue
        if dest.exists() or is_link(dest):
            if is_link(dest):
                links.append(rel)
            continue                # tracked by git, or already there: never replace it
        _make_link(source.resolve(), dest)
        links.append(rel)
        done.append(f"enlaza {rel}")
    for rel in spec.copy_files:
        source, dest = root / rel, worktree / rel
        if source.is_file() and not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
            done.append(f"copia {rel}")
    for rel in spec.seed:
        source, dest = root / rel, worktree / rel
        if source.is_dir() and not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32" and shutil.which("robocopy"):
                code = subprocess.run(["robocopy", str(source), str(dest), "/E", "/MT:8", "/NFL", "/NDL", "/NJH", "/NJS", "/NP"],
                                      capture_output=True, creationflags=_NO_WINDOW).returncode
                if code >= 8:       # robocopy: below 8 is success
                    raise OSError(f"robocopy no pudo sembrar {rel} (código {code})")
            else:
                shutil.copytree(source, dest)
            done.append(f"siembra {rel}")
    record = _record_file(state_dir, worktree)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"worktree": str(worktree), "links": links}, indent=2), encoding="utf-8")
    return done


def _links_inside(folder: Path) -> list[Path]:
    """Every link under ``folder``, without going through any of them."""
    found = []
    prefix = len(extended(folder))
    for current, dirs, files in os.walk(extended(folder), followlinks=False):
        base = Path(folder) / current[prefix:].lstrip("\\/")
        for name in list(dirs):
            if is_link(Path(extended(base / name))):
                found.append(base / name)
                dirs.remove(name)   # never descend into a link
        for name in files:
            if is_link(Path(extended(base / name))):
                found.append(base / name)
    return found


def remove(root: Path, worktree: Path, state_dir: Path, branch: str = "") -> list[str]:
    """Delete an orq worktree safely: its links first (only the links), then the folder, then git's record.

    What cannot be deleted raises ``Leftovers``, and is remembered to be tried again (``retry_leftovers``), with the
    ``branch`` that was to go once the folder was gone."""
    out = []
    record = _record_file(state_dir, worktree)
    recorded = _read_json(record).get("links", [])
    for rel in recorded:
        path = Path(extended(worktree / rel))
        if is_link(path):
            unlink(path)
            out.append(f"quita el enlace {rel}")
    for path in _links_inside(worktree) if worktree.exists() else []:
        unlink(Path(extended(path)))        # one orq did not record: still only the link
        out.append(f"quita el enlace {path.relative_to(worktree)}")
    if worktree.exists() and _links_inside(worktree):
        raise OSError(f"quedan enlaces en {worktree}; no borro nada")
    existed = worktree.exists()
    marker = _git_marker(worktree) if existed else None
    common = _shared_git_dir(root) if marker is not None else None
    if marker is not None and common is not None and _same(marker.parent, common / "worktrees"):       # ``belongs``
        # git first; what it cannot delete (a path too long for it) is deleted below
        _git(root, "worktree", "remove", "--force", str(worktree), timeout=GIT_FOLDER_TIMEOUT_S)
    if os.path.lexists(extended(worktree)):
        _delete_tree(worktree)
    prune_records(root)
    if os.path.lexists(extended(worktree)):
        paths = _remaining(worktree)
        _remember_leftover(state_dir, worktree, branch, paths)
        raise Leftovers(worktree, paths)
    if existed:
        out.append(f"borra {worktree}")
    record.unlink(missing_ok=True)
    _forget_leftover(state_dir, worktree)
    return out


def _delete_tree(folder: Path) -> None:
    """``rmtree`` that takes paths past 260 characters and read-only files. What it cannot delete stays."""
    top = extended(folder)

    def again(func, path, _exc) -> None:
        try:
            if not is_link(Path(path)):
                os.chmod(path, stat.S_IRWXU)
            parent = os.path.dirname(path)
            if sys.platform != "win32" and parent.startswith(top):
                os.chmod(parent, stat.S_IRWXU)
            func(path)
        except (OSError, TypeError):
            pass                            # said by whoever looks at what is left

    if sys.version_info >= (3, 12):
        shutil.rmtree(top, onexc=again)
    else:
        shutil.rmtree(top, onerror=again)


def _remaining(folder: Path) -> list[str]:
    """What is still under a folder that should be gone: its files, and its empty folders."""
    prefix, found = len(extended(folder)), []
    for current, dirs, files in os.walk(extended(folder), followlinks=False):
        rel = current[prefix:].lstrip("\\/")
        for name in files:
            found.append(os.path.join(rel, name))
        if rel and not dirs and not files:
            found.append(rel + os.sep)
    return sorted(found)


# -- what could not be deleted ----------------------------------------------------------------

def _leftovers_file(state_dir: Path) -> Path:
    return state_dir / "worktree-restos.json"


def leftovers(state_dir: Path) -> dict:
    """Folders orq tried to delete and could not: path -> ``{"branch": ..., "paths": [...]}``."""
    return _read_json(_leftovers_file(state_dir))


def _save_leftovers(state_dir: Path, data: dict) -> None:
    from .mailbox import atomic_write_text

    path = _leftovers_file(state_dir)
    if data:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False))
    else:
        path.unlink(missing_ok=True)


def _remember_leftover(state_dir: Path, folder: Path, branch: str, paths: list[str]) -> None:
    data = leftovers(state_dir)
    branch = branch or (data.get(str(folder)) or {}).get("branch", "")
    data[str(folder)] = {"branch": branch, "paths": paths}
    _save_leftovers(state_dir, data)


def _forget_leftover(state_dir: Path, folder: Path) -> None:
    data = leftovers(state_dir)
    if data.pop(str(folder), None) is not None:
        _save_leftovers(state_dir, data)


def retry_leftovers(root: Path, state_dir: Path) -> list[str]:
    """Try again what could not be deleted. One line per folder that is gone now."""
    done = []
    for text, entry in list(leftovers(state_dir).items()):
        folder, branch = Path(text), str((entry or {}).get("branch") or "")
        try:
            remove(root, folder, state_dir, branch=branch)
        except OSError:
            continue                        # still there, and still remembered
        kept = branch.startswith("orq/") and _git(root, "branch", "-D", branch)[0] != 0
        done.append(f"borrados los restos de {folder}" + (f" y la rama {branch}" if branch and not kept else ""))
    return done


# -- closed tickets ---------------------------------------------------------------------------

@contextmanager
def _cleaning(state_dir: Path, ticket_id: str) -> Iterator[bool]:
    """One cleaner per ticket at a time (the interface and a command may both try); yields False if another has it."""
    from .lock import pid_alive

    path = state_dir / "locks" / f"limpieza-{ticket_id}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    mine = False
    for _ in range(2):
        try:
            with path.open("x", encoding="ascii") as fh:
                fh.write(str(os.getpid()))
            mine = True
            break
        except FileExistsError:
            try:
                holder = path.read_text(encoding="ascii").strip()
                if not holder.isdigit() or pid_alive(int(holder)):
                    break
                path.unlink()               # left by a process that is gone
            except OSError:
                break
    try:
        yield mine
    finally:
        if mine:
            path.unlink(missing_ok=True)


def _said(box, ticket_id: str, text: str, changes=None) -> bool:
    """Leave ``text`` in the ticket's history, once. Returns whether it was new."""
    ticket = box.get(ticket_id)
    if changes is not None:
        changes(ticket)
    new = not any(h.aside and h.note == text for h in ticket.history)
    if new:
        ticket.history.append(M.HistoryItem(state=ticket.state, by="orq", note=text, aside=True))
    if new or changes is not None:
        box.save(ticket)
    return new


def closed_long_enough(profile, ticket: M.Ticket, now: float | None = None) -> bool:
    """Whether ``[worktrees] keep_days`` passed since the ticket closed (never, with 0)."""
    days = profile.worktrees.keep_days
    closed = next((h.ts for h in reversed(ticket.events) if h.state == ticket.state), ticket.updated)
    return bool(days) and (now or time.time()) - closed >= days * 86400


def _nothing_of_its_own(root: Path, branch: str, base: str | None) -> bool | None:
    """A branch without commits of its own, whose tip another ref keeps. None when git could not say."""
    if not base:
        return False
    code, count = _git(root, "rev-list", "--count", f"{base}..{branch}")
    if code != 0:
        return None
    if count != "0":
        return False
    code, refs = _git(root, "for-each-ref", "--contains", branch, "--format=%(refname)")
    return any(r != f"refs/heads/{branch}" for r in refs.splitlines()) if code == 0 else None


def _head_is_kept(root: Path, worktree: Path) -> bool | None:
    """Whether some ref keeps what the folder has checked out: a detached HEAD with commits of its own has none.
    None when git could not say."""
    code, head = _git(worktree, "rev-parse", "--verify", "--quiet", "HEAD")
    if code != 0 or not head:
        return False if code == 1 else None
    code, refs = _git(root, "for-each-ref", "--contains", head, "--format=%(refname)")
    return bool(refs) if code == 0 else None


def clean_closed(profile, box, ticket_id: str, now: float | None = None) -> list[str]:
    """What a closed ticket leaves behind, taken away without losing work. With its work already in the project's
    branch (or none of its own) and nothing uncommitted: its folder and its branch. With commits the project's branch
    does not have: only the folder, ``keep_days`` after closing. With uncommitted changes: nothing. An open ticket, or
    one that waits for the person, is never touched, nor a folder or branch git could not check (it is looked at again
    in another pass). Returns what it did or could not do, for whoever shows it."""
    root, state_dir = profile.root, profile.state_dir
    ticket = box.get(ticket_id)
    if ticket.state not in CLOSED or (ticket.merged_commit and not profile.integrate.cleanup):
        return []                           # ``[integrate] cleanup = false`` keeps what was integrated
    pairs = [(Path(ticket.worktree), ticket.scope.branch or f"orq/{ticket.id.lower()}")] if ticket.worktree else []
    rescued = (ticket.explored or {}).get("rescued") or {}
    if rescued.get("worktree"):
        pairs.append((Path(rescued["worktree"]), str(rescued.get("branch") or "")))
    pairs = [(folder, branch) for folder, branch in pairs
             if folder.is_dir() and str(folder) not in leftovers(state_dir)]
    if not pairs:
        return []
    out: list[str] = []

    def say(text: str, changes=None) -> None:
        if _said(box, ticket_id, text, changes):
            out.append(f"{ticket.id}: {text}")

    with _cleaning(state_dir, ticket.id) as mine:
        if not mine:
            return []
        target = profile.integrate.branch
        if not target:
            code, name = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
            if code not in (0, 1):          # 1: the project's folder is on no branch
                say("limpieza: no se pudo comprobar en qué rama está el proyecto; no se toca nada")
                return out
            target = name if code == 0 else None
        for folder, branch in pairs:
            if not folder.is_dir():
                continue
            unchecked = f"limpieza: no se pudo comprobar su carpeta; no se toca ({folder})"
            if not belongs(root, folder):
                say(unchecked if _common_git_dir(root) is None else
                    f"limpieza: {folder} no es una carpeta de trabajo de este repositorio; no se toca")
                continue
            code, changes = _git(folder, "status", "--porcelain")
            if code != 0:
                say(unchecked)
                continue
            if changes:
                say(f"limpieza: su carpeta tiene cambios sin confirmar; no se toca ({folder})")
                continue
            exists = branch_exists(root, branch) if branch else False
            if exists is None:
                say(f"limpieza: no se pudo comprobar la rama {branch}; no se toca")
                continue
            kept_by_a_ref = _head_is_kept(root, folder)
            if kept_by_a_ref is None:
                say(unchecked)
                continue
            if not kept_by_a_ref:
                say(f"limpieza: su carpeta tiene commits que no están en ninguna rama; no se toca ({folder})")
                continue
            code, head = _git(folder, "rev-parse", "HEAD")
            if code != 0 or not head:
                say(unchecked)
                continue
            merged = merged_state(root, head, target) if target else False
            if exists and merged:
                merged = merged_state(root, branch, target)
            if merged is False and exists:
                merged = _nothing_of_its_own(root, branch, ticket.base)
                if merged:
                    merged = _nothing_of_its_own(root, head, ticket.base)
            if merged is None:
                say(f"limpieza: no se pudo comprobar la rama {branch}; no se toca" if exists else unchecked)
                continue
            if not merged and not closed_long_enough(profile, ticket, now):
                continue
            main = bool(ticket.worktree) and _same(folder, ticket.worktree)

            def gone(t, main=main) -> None:
                if main:
                    t.worktree = None

            size = size_bytes(folder)
            drop_branch = branch if merged and exists and branch.startswith("orq/") else ""
            try:
                remove(root, folder, state_dir, branch=drop_branch)
            except OSError as exc:
                say(f"limpieza: {exc}")
                continue
            freed = f"liberados {size_text(size)}"
            if drop_branch:
                code, _ = _git(root, "branch", "-D", drop_branch)
                kept = "" if code == 0 else f" (la rama {drop_branch} no se pudo borrar)"
                what = f"borradas la carpeta {folder}" + ("" if kept else f" y la rama {drop_branch}")
                say(f"limpieza: {what}, su trabajo ya está en {target}; {freed}{kept}", gone)
            elif merged:
                say(f"limpieza: borrada la carpeta {folder}, sin nada que conservar; {freed}", gone)
            else:
                say(f"limpieza: borrada solo la carpeta {folder}, pasados {profile.worktrees.keep_days} días desde el "
                    f"cierre; " + (f"la rama {branch} se conserva (tiene commits que no están en {target or 'el proyecto'})"
                                   if exists else "no tenía rama") + f"; {freed}", gone)
    return out


def sweep(profile, box, busy: set[str], later: dict[str, float] | None = None, again_s: float = 600) -> list[str]:
    """``clean_closed`` over every closed ticket nobody is working, after what could not be deleted before.
    ``later``: ticket id -> when to look at it again, so that a folder that stays is not asked about on every pass."""
    out = retry_leftovers(profile.root, profile.state_dir)
    now = time.time()
    for ticket in box.list():
        if ticket.state not in CLOSED or ticket.id in busy or not (ticket.worktree or (ticket.explored or {}).get("rescued")):
            continue
        if later is not None:
            if later.get(ticket.id, 0.0) > now:
                continue
            later[ticket.id] = now + again_s
        try:
            out += clean_closed(profile, box, ticket.id)
        except Exception as exc:            # one ticket's folder must not stop the rest
            out.append(f"{ticket.id}: no se pudo limpiar su carpeta: {exc}")
    return out


def _git(root: Path, *args: str, timeout: float | None = None, errors: bool = False) -> tuple[int, str]:
    """git's exit code and what it printed. One that does not end within ``timeout`` seconds (``GIT_TIMEOUT_S``; a
    lock left behind, a network disk) is cut with what it started, and answers 124 and a text that says so.
    ``errors``: one that fails (any code but 0 and 1) answers its error output instead. With ``-z`` what it printed
    comes as it is: a blank at the start is part of the first name."""
    limit = timeout or GIT_TIMEOUT_S
    # to a file, not a pipe: a hook or a helper that outlived git would keep a pipe open past the limit
    with (tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as out,
          tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") if errors else nullcontext() as err):
        proc = subprocess.Popen(["git", *args], cwd=root, stdout=out, stderr=err or subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)    # never a question nobody sees
        try:
            code = proc.wait(limit)
        except subprocess.TimeoutExpired:
            _cut(proc)
            return 124, f"git {args[0]} no acabó en {limit:g} s: orq lo cortó"
        said = err if err is not None and code not in (0, 1) else out
        said.seek(0)
        text = said.read()
        return code, text if "-z" in args and said is out else text.strip()


def _cut(proc: subprocess.Popen) -> None:
    """End a git and what it started. It is not waited for long: one stuck on a disk that is gone may not die."""
    import psutil

    with suppress(psutil.Error, OSError):
        for child in psutil.Process(proc.pid).children(recursive=True):
            with suppress(psutil.Error, OSError):
                child.kill()
    proc.kill()
    with suppress(subprocess.TimeoutExpired):
        proc.wait(5)


def _asked(root: Path, *args: str) -> tuple[int, str, str]:
    """``_git``, and why it could not answer: empty with codes 0 and 1 (git's yes and no), else its error, cut short."""
    code, out = _git(root, *args, errors=True)
    if code in (0, 1):
        return code, out, ""
    said = " ".join(out.split())
    said = said if len(said) <= WHY_LIMIT else said[:WHY_LIMIT - 1] + "…"
    if code == 124 and said:
        return code, out, said                  # it already says which git was cut, and when
    return code, out, f"git {args[0]} salió con código {code}" + (f": {said}" if said else "")


def resolved(root: Path, *names: str) -> list[str] | None:
    """What ``git rev-parse`` says of each of ``names`` (options aside), in one process and so all of the same instant.
    None when git does not say all of them: whoever asks then goes one by one, to tell which is missing and why."""
    code, out = _git(root, "rev-parse", *names)
    lines = out.splitlines()
    return lines if code == 0 and len(lines) == sum(not n.startswith("-") for n in names) else None


def check_branch(root: Path, branch: str) -> tuple[bool | None, str]:
    """``branch_exists``, with why it is not known (empty when it is)."""
    code, _, why = _asked(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    return (True if code == 0 else False if code == 1 else None), why


def branch_exists(root: Path, branch: str) -> bool | None:
    """Whether the local branch exists. Only git's exit code 1 says it does not: with any other than 0 (a git cut at
    its limit, a lock left behind, the disk) it is None, not known, and the caller must not delete or close on it."""
    return check_branch(root, branch)[0]


def current_branch(root: Path) -> str | None:
    code, out = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    return out if code == 0 and out else None


def check_ancestor(root: Path, commit: str, target: str) -> tuple[bool | None, str]:
    """Whether ``target`` holds ``commit``; None, and why, when git could not say. A commit that is no longer in the
    repository is not in the branch either."""
    code, _, why = _asked(root, "merge-base", "--is-ancestor", commit, target)
    if code in (0, 1):
        return code == 0, ""
    return (False, "") if _git(root, "cat-file", "-e", commit)[0] == 1 else (None, why)


def unmerged_files(folder: Path) -> list[str]:
    """The files a merge or a rebase stopped half way left in conflict in ``folder``; empty if it cannot be known. It
    never raises: it is asked in the middle of putting a branch up to date."""
    try:
        code, out = _git(folder, "diff", "--name-only", "--diff-filter=U", "-z", timeout=CLASH_TIMEOUT_S)
    except OSError:
        return []
    return [name for name in out.split("\0") if name] if code == 0 else []


def unquoted(name: str) -> str:
    """A path as it is on disk from what git printed without ``-z``: one with accents comes between quotes with its
    bytes in octal (``"a\\303\\261o.md"``), or with its backslashes already turned round (``lote._names``)."""
    if len(name) < 2 or not (name[0] == name[-1] == '"'):
        return name
    raw = re.sub(rb"[\\/]([0-3][0-7]{2})", lambda m: bytes([int(m[1], 8)]), name[1:-1].encode("utf-8"))
    return raw.decode("utf-8", errors="replace")


def came_in(root: Path, ours: str, theirs: str, files: list[str]) -> list[tuple[str, str]]:
    """``(commit, subject)`` of what ``theirs`` has and ``ours`` does not, newest first; only what touches ``files``
    when there are any. Empty when git does not say in ``CLASH_TIMEOUT_S``."""
    code, out = _git(root, "--literal-pathspecs", "log", "-n", str(CLASH_COMMITS), "--format=%H %s", f"{ours}..{theirs}",
                     "--", *files, timeout=CLASH_TIMEOUT_S)
    found = (line.partition(" ") for line in out.splitlines()) if code == 0 else ()
    return [(sha, subject) for sha, _, subject in found if sha]


def is_merged(root: Path, branch: str, target: str) -> bool:
    """Whether merging ``branch`` into ``target`` would change nothing. True for a branch that was merged,
    fast-forwarded or squashed (a squash leaves no trace in the history: only the content tells).
    A no may be a doubt (a git that failed): whoever deletes, closes or says something on the answer asks
    ``merged_state`` or ``check_merged``, which keep the doubt apart."""
    return merged_state(root, branch, target) is True


def merged_state(root: Path, branch: str, target: str) -> bool | None:
    """``is_merged`` with the doubt apart: None when it cannot say yes only because git failed or was cut, for whoever
    would conclude something from a no."""
    return check_merged(root, branch, target)[0]


def check_merged(root: Path, branch: str, target: str, tree: str = "", rehearsed: dict | None = None
                 ) -> tuple[bool | None, str]:
    """``merged_state``, with why it is not known (empty when it is). ``tree``: the content of ``target``, from whoever
    has resolved both together (``target`` is then a commit, not a name that may move). ``rehearsed``: when the merge
    could be rehearsed, filled in with whether it ``clashes`` and in which ``files``."""
    def inside() -> bool:
        return _git(root, "merge-base", "--is-ancestor", branch, target)[0] == 0
    if not tree and inside():
        return True, ""
    code, out, doubt = _asked(root, "merge-tree", "--write-tree", "--name-only", "--no-messages", target, branch)
    if rehearsed is not None and code in (0, 1) and out:
        rehearsed.update(clashes=code == 1,
                         files=[line.strip().replace("\\", "/") for line in out.splitlines()[1:] if line.strip()])
    if code == 0 and out:
        if not tree:
            tree_code, tree, why = _asked(root, "rev-parse", f"{target}^{{tree}}")
            if tree_code != 0:
                return None, why or f"git rev-parse no dio el contenido de {target}"
        # merging what is already in the history changes nothing either: with ``tree`` this one answers for both
        return out.splitlines()[0].strip() == tree, ""
    if code == 1 and out:
        return False, ""            # it would conflict: it is not there (without a tree, git could not even try)
    if tree and inside():
        return True, ""
    # compare the files the branch touched. With a git that has no such merge-tree a difference is a no; after one
    # that failed or was cut only a yes counts: the files may differ just because the target changed them later
    sure = code != 124 and _before_merge_tree(root)
    doubt = doubt or "git merge-tree no dio ningún resultado"
    code, base, why = _asked(root, "merge-base", target, branch)
    if code == 1:
        return False, ""            # no history in common
    if code != 0 or not base:
        return None, why or "git merge-base no dio ningún resultado"
    files, why = _changed(root, base, branch)
    if files is None:
        return None, why
    if not files:
        return True, ""
    differ, why = _changed(root, target, branch)
    if differ is None:
        return None, why
    if not files & differ:
        return True, ""
    return (False, "") if sure else (None, doubt)


def _changed(root: Path, one: str, other: str) -> tuple[set[str] | None, str]:
    """The files that differ between two commits; None, and why, when git could not say. For comparing with another such
    list, never for giving the names back to git: there they would be patterns (``[a].md``), not fit in a command line
    or, badly read, match nothing, which git takes for «no difference». Both sides of a rename are in it."""
    code, names, why = _asked(root, "diff", "--name-only", "--no-renames", "-z", one, other)
    if code != 0:
        return None, why or "git diff no dio los archivos que cambia"
    return {name for name in names.split("\0") if name}, ""


def _before_merge_tree(root: Path) -> bool:
    """Whether this git is known to be older than ``merge-tree --write-tree``."""
    code, out = _git(root, "version")
    found = re.search(r"(\d+)\.(\d+)", out) if code == 0 else None
    return found is not None and (int(found[1]), int(found[2])) < MERGE_TREE_SINCE


def is_clean(worktree: Path) -> bool:
    code, out = _git(worktree, "status", "--porcelain")
    return code == 0 and not out


def proposals(root: Path, found) -> dict:
    """What an adopted project's worktrees need, from what the scan found: the git-ignored folders agents
    write to (notes, role memory), local settings, and an engine's package cache."""
    def ignored(rel: str) -> bool:
        return _git(root, "check-ignore", "-q", rel)[0] == 0
    link: list[str] = []
    for path, what in found.memories:
        p = Path(path)
        if p.is_absolute():
            continue                # outside the project (Claude Code's own memory): nothing to share
        # a file shares its folder; a folder (a role's memory) is shared on its own, so that a role whose
        # memory is partly in git keeps its tracked copy and the others get the real one
        folder = p.parent if p.suffix else p
        rel = folder.as_posix()
        if rel not in link and (root / rel).is_dir() and ignored(rel):
            link.append(rel)
    copy = [rel for rel in (".claude/settings.local.json", "CLAUDE.local.md") if (root / rel).is_file() and ignored(rel)]
    seed = []
    for kind, detail in found.resources:
        if kind == "Unity":
            project = detail.split(" (")[0]
            rel = (Path(project) / "Library" / "PackageCache").as_posix() if project != "." else "Library/PackageCache"
            if (root / rel).is_dir():
                seed.append(rel)
    return {k: v for k, v in (("link", link), ("copy", copy), ("seed", seed)) if v}
