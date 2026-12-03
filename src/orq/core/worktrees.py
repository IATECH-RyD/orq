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
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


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
    for current, dirs, files in os.walk(folder, followlinks=False):
        base = Path(current)
        for name in list(dirs):
            if is_link(base / name):
                found.append(base / name)
                dirs.remove(name)   # never descend into a link
        for name in files:
            if is_link(base / name):
                found.append(base / name)
    return found


def remove(root: Path, worktree: Path, state_dir: Path) -> list[str]:
    """Delete an orq worktree safely: its links first (only the links), then the folder, then git's record."""
    out = []
    record = _record_file(state_dir, worktree)
    recorded = []
    if record.is_file():
        try:
            recorded = json.loads(record.read_text(encoding="utf-8")).get("links", [])
        except ValueError:
            recorded = []
    for rel in recorded:
        path = worktree / rel
        if is_link(path):
            unlink(path)
            out.append(f"quita el enlace {rel}")
    for path in _links_inside(worktree) if worktree.exists() else []:
        unlink(path)                # one orq did not record: still only the link
        out.append(f"quita el enlace {path.relative_to(worktree)}")
    if worktree.exists() and _links_inside(worktree):
        raise OSError(f"quedan enlaces en {worktree}; no borro nada")
    if worktree.exists():
        def onerror(func, path, exc):
            os.chmod(path, 0o700)
            func(path)
        shutil.rmtree(worktree, onerror=onerror)
        out.append(f"borra {worktree}")
    subprocess.run(["git", "worktree", "prune"], cwd=root, capture_output=True, creationflags=_NO_WINDOW)
    record.unlink(missing_ok=True)
    return out


def _git(root: Path, *args: str) -> tuple[int, str]:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=_NO_WINDOW)
    return done.returncode, done.stdout.strip()


def current_branch(root: Path) -> str | None:
    code, out = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    return out if code == 0 and out else None


def is_merged(root: Path, branch: str, target: str) -> bool:
    """Whether merging ``branch`` into ``target`` would change nothing. True for a branch that was merged,
    fast-forwarded or squashed (a squash leaves no trace in the history: only the content tells).
    When in doubt (a conflict, an old git) it says no: the caller deletes on a yes."""
    if _git(root, "merge-base", "--is-ancestor", branch, target)[0] == 0:
        return True
    code, out = _git(root, "merge-tree", "--write-tree", target, branch)
    if code == 0 and out:
        tree_code, tree = _git(root, "rev-parse", f"{target}^{{tree}}")
        return tree_code == 0 and out.splitlines()[0].strip() == tree
    if code == 1:
        return False                # it would conflict: it is not there
    # git older than 2.38: compare the files the branch touched
    code, base = _git(root, "merge-base", target, branch)
    if code != 0 or not base:
        return False
    code, names = _git(root, "diff", "--name-only", base, branch)
    files = [n for n in names.splitlines() if n.strip()]
    if code != 0:
        return False
    if not files:
        return True
    return subprocess.run(["git", "diff", "--quiet", target, branch, "--", *files], cwd=root, capture_output=True,
                          creationflags=_NO_WINDOW).returncode == 0


def is_clean(worktree: Path) -> bool:
    code, out = _git(worktree, "status", "--porcelain")
    return code == 0 and not out


def proposals(root: Path, found) -> dict:
    """What an adopted project's worktrees need, from what the scan found: the git-ignored folders agents
    write to (notes, role memory), local settings, and an engine's package cache."""
    def ignored(rel: str) -> bool:
        return subprocess.run(["git", "check-ignore", "-q", rel], cwd=root, capture_output=True,
                              creationflags=_NO_WINDOW).returncode == 0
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
