"""The few git operations orq needs, always by absolute path and never through a shell."""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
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


async def changed_files(root: Path, base: str, head: str = "HEAD") -> list[str] | None:
    """The files ``base..head`` changes. None when git cannot tell, which is not «none»: whoever asks must not take it
    for a change that touches nothing."""
    code, out, _ = await git(root, "diff", "--name-only", f"{base}..{head}", timeout=120)
    return [line.strip() for line in out.splitlines() if line.strip()] if code == 0 else None


def patch_files(patch: str) -> list[str]:
    """The files a patch names, old and new name of each one."""
    names = (name for pair in re.findall(r"^diff --git a/(.+) b/(.+)$", patch, re.M) for name in pair)
    return list(dict.fromkeys(names))


async def uncommitted(root: Path) -> list[str] | None:
    """The lines of ``git status --porcelain``; None when git cannot tell, which is not a clean folder."""
    code, out, _ = await git(root, "status", "--porcelain", timeout=60)
    return [line for line in out.splitlines() if line.strip()] if code == 0 else None


async def status_porcelain(root: Path) -> list[str]:
    """``uncommitted`` for a text that only shows them: nothing when git cannot tell. Never to decide on it."""
    return await uncommitted(root) or []


async def common_dir(path: Path) -> Path | None:
    """The repository's main git folder, which a worktree's commits write to."""
    code, out, _ = await git(path, "rev-parse", "--git-common-dir")
    if code != 0 or not out.strip():
        return None
    found = Path(out.strip())
    return (found if found.is_absolute() else (Path(path) / found)).resolve()


async def add_worktree(root: Path, dest: Path, branch: str, base: str, new: bool = False) -> None:
    """A worktree on ``branch``, made on ``base`` if it does not exist. ``new``: whoever asks has just seen that it does
    not, so git is not asked; if it came meanwhile, git refuses instead of taking it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    add = ["-c", "core.longpaths=true", "worktree", "add"] if sys.platform == "win32" else ["worktree", "add"]
    if not new and await rev_parse(root, f"refs/heads/{branch}"):
        code, _, err = await git(root, *add, os.fspath(dest), branch, timeout=600)
    else:
        code, _, err = await git(root, *add, os.fspath(dest), "-b", branch, base, timeout=600)
    if code != 0:
        raise GitError(f"git worktree add: {err.strip() or code}")
    if sys.platform == "win32":
        await _long_paths(root, dest)


async def _long_paths(root: Path, worktree: Path) -> None:
    """``core.longpaths=true`` for that worktree alone, so that whoever works in it gets past 260 characters. It takes
    ``extensions.worktreeConfig`` in the repository, which is left alone where git says to move settings first
    (``core.worktree``, ``core.bare``). Best effort: never fails the ticket."""
    # the four settings in one question; exit code 1 is that none is there
    code, out, _ = await git(worktree, "config", "--show-scope", "-z", "--get-regexp",
                             r"^(core\.(longpaths|worktree|bare)|extensions\.worktreeconfig)$", timeout=20)
    if code not in (0, 1):
        return
    any_scope, local = _settings(out)
    if _is_true(any_scope, "core.longpaths") or "core.worktree" in local or _is_true(local, "core.bare"):
        return
    on = _is_true(any_scope, "extensions.worktreeconfig")
    code = 0 if on else (await git(root, "config", "extensions.worktreeConfig", "true", timeout=20))[0]
    if code == 0:
        await git(worktree, "config", "--worktree", "core.longpaths", "true", timeout=20)


def _settings(out: str) -> tuple[dict[str, str | None], dict[str, str | None]]:
    """``git config --show-scope -z --get-regexp`` as ``(what counts, what the repository itself says)``, by key in
    lower case; the last one wins, as in git. None is a key written without a value."""
    fields = out.split("\0")
    any_scope: dict[str, str | None] = {}
    local: dict[str, str | None] = {}
    for scope, item in zip(fields[::2], fields[1::2]):
        key, has_value, value = item.partition("\n")
        any_scope[key] = value if has_value else None
        if scope == "local":
            local[key] = any_scope[key]
    return any_scope, local


def _is_true(settings: dict[str, str | None], key: str) -> bool:
    """A yes or no setting as git reads it: without a value it is a yes, and so is any number but 0."""
    if key not in settings:
        return False
    value = settings[key]
    return value is None or value.lower() in ("true", "yes", "on") or bool(re.fullmatch(r"[+-]?0*[1-9]\d*[kmgKMG]?", value))


async def checked_out(root: Path, ref: str = "") -> tuple[str, str, str] | None:
    """``(current_branch, commit, tree)`` in one process, all of the same instant; the last two of ``ref``, or of what is
    checked out. None when any of them is missing: whoever asks then goes one by one, to say which."""
    at = ref or "HEAD"
    code, out, _ = await git(root, "rev-parse", f"{at}^{{commit}}", f"{at}^{{tree}}", "--abbrev-ref", "HEAD", timeout=20)
    lines = out.split()
    return (lines[2], lines[0], lines[1]) if code == 0 and len(lines) == 3 else None


async def current_branch(root: Path) -> str:
    _, out, _ = await git(root, "rev-parse", "--abbrev-ref", "HEAD", timeout=20)
    return out.strip()


async def branch_ref(root: Path) -> str:
    """The branch a folder is on (``refs/heads/…``), "" when its HEAD is loose."""
    code, out, _ = await git(root, "symbolic-ref", "--quiet", "HEAD", timeout=20)
    return out.strip() if code == 0 else ""


async def undo(root: Path, what: str, head: str, ref: str) -> bool:
    """``git <what> --abort`` (a rebase, a merge). Whether the folder is really as it was: on ``ref`` at ``head``, with
    nothing half done. Its exit code does not tell: one that never started has nothing to abort."""
    await git(root, what, "--abort", timeout=300)
    code, out, _ = await git(root, "rev-parse", "--git-path", "rebase-merge", "--git-path", "rebase-apply",
                             "--git-path", "MERGE_HEAD", timeout=20)
    if code != 0 or any((Path(root) / line.strip()).exists() for line in out.splitlines() if line.strip()):
        return False
    return await rev_parse(root, "HEAD") == head and await branch_ref(root) == ref and await uncommitted(root) == []


async def merged_tree(root: Path, ours: str, theirs: str, went_in: list[str] | None = None) -> tuple[str, list[str]]:
    """What merging ``theirs`` onto ``ours`` would leave, in objects only: ``(tree, [])``, or ``("", files)`` when it
    clashes. ``went_in``: commits of ``theirs`` whose work is already in ``ours`` under another commit (a branch
    integrated as a single one). The merge is made as if ``ours`` descended from them too, so that git compares with
    what they left and not with what was there before them. Needs git 2.38 (``merge-tree --write-tree``)."""
    if went_in:
        parents = [part for commit in [ours, *went_in] for part in ("-p", commit)]
        code, out, err = await git(root, "-c", "user.name=orq", "-c", "user.email=orq@localhost", "commit-tree",
                                   "--no-gpg-sign", f"{ours}^{{tree}}", *parents, "-m", "base de una rama apilada")
        if code != 0:
            raise GitError(f"git commit-tree: {err.strip() or code}")
        ours = out.strip()
    code, out, err = await git(root, "merge-tree", "--write-tree", "--name-only", "--no-messages", ours, theirs, timeout=300)
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    if code == 0 and lines:
        return lines[0], []
    if code == 1 and lines:
        return "", lines[1:] or ["(no se pudo saber cuáles)"]
    raise GitError(f"git merge-tree: {(err or out).strip()[:200] or code}")


async def rewrite_on(root: Path, onto: str, tree: str, own: list[str], title: str) -> str:
    """The commits ``own`` selects (as ``git log`` takes them), written again on top of ``onto``: the first one takes the
    whole change (``tree``) and the others keep only their message, author and signatures. Merges are not repeated,
    but whoever signed one is kept. Returns the last one; no branch is moved."""
    if await _tree_of(root, onto) == tree:
        return onto                         # nothing of it is left to add
    commits: list[tuple[dict[str, str], str]] = []
    merges: list[str] = []
    for _, parents, author, message in await _log(root, own):
        if len(parents) > 1:
            merges += [line.strip() for line in _SIGNED.findall(message)]
        else:
            commits.append((author, message))
    known = "\n".join(message for _, message in commits)
    signed = [line for line in dict.fromkeys(merges) if line not in known]
    if signed or not commits:
        commits.append(({}, title + ("\n\n" + "\n".join(signed) if signed else "")))
    last = onto
    for author, message in commits:
        last = await _commit_tree(root, tree, last, author, message)
    return last


async def replay_on(root: Path, onto: str, own: list[str]) -> tuple[str, list[str]]:
    """The commits ``own`` selects, merges aside, put one by one on top of ``onto`` as a rebase would, in objects only:
    ``(the last one, [])``, or ``("", files)`` at the first that clashes. One that adds nothing there is dropped.
    No branch is moved. Needs git 2.40 (``merge-tree --merge-base``)."""
    last = onto
    for commit, parents, author, message in await _log(root, own):
        if len(parents) != 1:
            continue
        code, out, err = await git(root, "merge-tree", "--write-tree", "--name-only", "--no-messages",
                                   f"--merge-base={parents[0]}", last, commit, timeout=300)
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        if code == 1 and lines:
            return "", lines[1:] or ["(no se pudo saber cuáles)"]
        if code != 0 or not lines:
            raise GitError(f"git merge-tree: {(err or out).strip()[:200] or code}")
        if lines[0] != await _tree_of(root, last):
            last = await _commit_tree(root, lines[0], last, author, message)
    return last, []


async def merges_with_work(root: Path, own: list[str]) -> list[str]:
    """The merge commits among ``own`` that hold something of their author: how a clash was solved, or a change made
    in the merge itself. One git cannot look into (before 2.35) counts: it is not known to be empty."""
    code, out, err = await git(root, "rev-list", "--merges", *own)
    if code != 0:
        raise GitError(f"git rev-list: {err.strip()[:200] or code}")
    found = []
    for commit in out.split():
        code, diff, _ = await git(root, "show", "--remerge-diff", "--no-color", "--format=", commit, timeout=300)
        if code != 0 or diff.strip():
            found.append(commit)
    return found


async def _log(root: Path, own: list[str]) -> list[tuple[str, list[str], dict[str, str], str]]:
    """``(commit, parents, its author as git's environment, message)`` of what ``own`` selects, oldest first."""
    code, out, err = await git(root, "log", "--reverse", "--topo-order",
                               "--format=%H%x00%P%x00%an%x00%ae%x00%aI%x00%B%x1e", *own)
    if code != 0:
        raise GitError(f"git log: {err.strip() or code}")
    found = []
    for item in out.split("\x1e"):
        fields = item.lstrip("\n").split("\x00", 5)
        if len(fields) == 6:
            commit, parents, name, email, date, message = fields
            found.append((commit, parents.split(), {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email,
                                                    "GIT_AUTHOR_DATE": date}, message.strip()))
    return found


async def _commit_tree(root: Path, tree: str, parent: str, author: dict[str, str], message: str) -> str:
    with tempfile.TemporaryDirectory() as folder:
        note = Path(folder) / "mensaje.txt"
        note.write_text(message + "\n", encoding="utf-8", newline="\n")
        code, out, err = await git(root, "commit-tree", tree, "-p", parent, "-F", os.fspath(note),
                                   env={**os.environ, **author})
    if code != 0:
        raise GitError(f"git commit-tree: {err.strip() or code}")
    return out.strip()


_SIGNED = re.compile(r"^Co-Authored-By:\s*.+$", re.I | re.M)


async def _tree_of(root: Path, commit: str) -> str:
    code, out, _ = await git(root, "rev-parse", "--verify", "--quiet", f"{commit}^{{tree}}", timeout=20)
    return out.strip() if code == 0 else ""


async def is_ancestor(root: Path, older: str, newer: str) -> bool:
    return (await git(root, "merge-base", "--is-ancestor", older, newer))[0] == 0


async def went_in_as(root: Path, commit: str, squashed: str) -> bool:
    """Whether ``squashed`` is exactly what integrating ``commit`` leaves: that merge onto the commit before it. False
    when git cannot tell."""
    want = await _tree_of(root, squashed)
    try:
        return bool(want) and (await merged_tree(root, f"{squashed}~1", commit))[0] == want
    except GitError:
        return False
