"""The few git operations orq needs, always by absolute path and never through a shell."""

from __future__ import annotations

import os
import shutil
import zipfile
from pathlib import Path

from ..adapters.process import run_capture


class GitError(Exception):
    pass


async def git(root: Path, *args: str, timeout: float = 120, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    exe = shutil.which("git")
    if not exe:
        return 127, "", "git no está en el PATH"
    return await run_capture([exe, "-C", os.fspath(root), *args], timeout=timeout, env=env)


async def is_repo(root: Path) -> bool:
    code, out, _ = await git(root, "rev-parse", "--is-inside-work-tree", timeout=20)
    return code == 0 and out.strip() == "true"


async def rev_parse(root: Path, ref: str) -> str | None:
    code, out, _ = await git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", timeout=20)
    return out.strip() if code == 0 and out.strip() else None


async def export_snapshot(root: Path, ref: str, dest: Path) -> int:
    """Export the tracked files of a commit into ``dest`` and return how many there are.

    A snapshot only contains what git tracks at that commit: untracked files such
    as logs or local secrets are not there to be read, and nothing an agent writes
    in it can reach the repository.
    """
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    archive = dest.parent / f"{dest.name}.zip"
    env = dict(os.environ)
    env["GIT_LFS_SKIP_SMUDGE"] = "1"   # keep large files as pointers; a reviewer reads text
    code, _, err = await git(root, "archive", "--format=zip", "-o", os.fspath(archive), ref, timeout=600, env=env)
    if code != 0:
        archive.unlink(missing_ok=True)
        raise GitError(f"git archive {ref}: {err.strip() or code}")
    try:
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)
            count = sum(1 for info in zf.infolist() if not info.is_dir())
    finally:
        archive.unlink(missing_ok=True)
    return count


def _pathspec(exclude: list[str] | None) -> list[str]:
    """Everything except the given folders or glob patterns (``**/*.anim``), as git pathspecs."""
    hidden = [p.strip().replace("\\", "/").strip("/") for p in (exclude or []) if p and p.strip()]
    return ["--", ".", *[f":(exclude,glob){p}" if any(c in p for c in "*?[") else f":(exclude){p}"
                         for p in hidden]] if hidden else []


async def diff_text(root: Path, base: str | None, target: str, exclude: list[str] | None = None) -> str:
    """Patch for ``base..target``, or the patch of a single commit when there is no base.

    Only the change itself: no commit message and no author line. A reviewer who reads why the
    author thinks the change is right is no longer judging the change on its own.
    """
    args = ["diff", "--no-color", f"{base}..{target}"] if base else ["show", "--no-color", "--format=", target]
    args += _pathspec(exclude)
    code, out, err = await git(root, *args, timeout=300)
    if code != 0:
        raise GitError(f"git {' '.join(args[:2])}: {err.strip() or code}")
    return out


async def diff_stat(root: Path, base: str | None, target: str, exclude: list[str] | None = None) -> str:
    args = ["diff", "--stat", f"{base}..{target}"] if base else ["show", "--stat", "--format=", target]
    _, out, _ = await git(root, *args, *_pathspec(exclude), timeout=120)
    return out.strip()


def parse_numstat(text: str, keep_paths: int = 300) -> dict:
    """``git diff --numstat`` as ``{"files", "added", "deleted", "paths", "lines"}``, where ``lines`` holds
    ``[path, added, deleted]`` per file (the first ``keep_paths``). A binary file counts as a file with no lines."""
    files, added, deleted, paths, lines = 0, 0, 0, [], []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        files += 1
        plus = int(parts[0]) if parts[0].isdigit() else 0
        minus = int(parts[1]) if parts[1].isdigit() else 0
        added += plus
        deleted += minus
        if len(paths) < keep_paths:
            path = parts[-1].replace("\\", "/")
            paths.append(path)
            lines.append([path, plus, minus])
    return {"files": files, "added": added, "deleted": deleted, "paths": paths, "lines": lines}


async def numstat(root: Path, base: str | None, target: str, exclude: list[str] | None = None) -> dict | None:
    """Size of ``base..target`` (or of the single commit ``target``), leaving out what a reviewer does not read.
    None when git cannot tell."""
    args = ["diff", "--numstat", f"{base}..{target}"] if base else ["show", "--numstat", "--format=", target]
    code, out, _ = await git(root, *args, *_pathspec(exclude), timeout=120)
    return parse_numstat(out) if code == 0 else None


async def changed_files(root: Path, base: str, head: str = "HEAD") -> list[str]:
    code, out, _ = await git(root, "diff", "--name-only", f"{base}..{head}", timeout=120)
    return [line.strip() for line in out.splitlines() if line.strip()] if code == 0 else []


async def status_porcelain(root: Path) -> list[str]:
    code, out, _ = await git(root, "status", "--porcelain", timeout=60)
    return [line for line in out.splitlines() if line.strip()] if code == 0 else []


async def common_dir(path: Path) -> Path | None:
    """The repository's main git folder, which a worktree's commits write to."""
    code, out, _ = await git(path, "rev-parse", "--git-common-dir")
    if code != 0 or not out.strip():
        return None
    found = Path(out.strip())
    return (found if found.is_absolute() else (Path(path) / found)).resolve()


async def add_worktree(root: Path, dest: Path, branch: str, base: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if await rev_parse(root, f"refs/heads/{branch}"):
        code, _, err = await git(root, "worktree", "add", os.fspath(dest), branch, timeout=600)
    else:
        code, _, err = await git(root, "worktree", "add", os.fspath(dest), "-b", branch, base, timeout=600)
    if code != 0:
        raise GitError(f"git worktree add: {err.strip() or code}")


async def current_branch(root: Path) -> str:
    _, out, _ = await git(root, "rev-parse", "--abbrev-ref", "HEAD", timeout=20)
    return out.strip()
