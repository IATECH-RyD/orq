"""What a ticket hands to the person: reports, verdicts and attachments (screenshots, GIFs, tables).

Reports and verdicts are written by orq in ``deliveries/``. Attachments are files an author wants the
person to see and that must not enter git: it leaves them in a folder of its work folder
(``[project] attachments_dir``, ``.orq-adjuntos`` by default) and orq moves them next to the reports
when its turn ends, so they survive the work folder and the interface (or a phone) can show them.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

#: read inside the interface; anything else opens with the program the system has for it
TEXT_SUFFIXES = (".md", ".txt", ".json", ".log", ".csv", ".toml", ".yml", ".yaml")
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")
#: what the system may open on its own: things that are only looked at or listened to. An author is an
#: agent and what it leaves is not trusted: a script, a program, a shortcut or a web page is never
#: started from the interface; its folder is shown instead.
VIEW_SUFFIXES = IMAGE_SUFFIXES + (".mp4", ".webm", ".mov", ".mkv", ".avi", ".mp3", ".wav", ".ogg", ".pdf")


def folder(state_dir: Path) -> Path:
    return state_dir / "deliveries"


def attachments_dir(state_dir: Path, ticket_id: str) -> Path:
    return folder(state_dir) / f"{ticket_id}-adjuntos"


def files_of(state_dir: Path, ticket_id: str) -> list[Path]:
    """Everything a ticket delivered: reports and verdicts first (oldest first), then attachments and,
    for an asset ticket, what was generated."""
    base = folder(state_dir)
    if not base.is_dir():
        return []
    def age(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0
    reports = sorted((p for p in base.glob(f"{ticket_id}-*.md") if p.is_file()), key=age)
    extra: list[Path] = []
    for sub in (attachments_dir(state_dir, ticket_id), base / ticket_id):
        if sub.is_dir():
            extra += sorted(p for p in sub.rglob("*") if p.is_file())
    return reports + extra


def read_text(path: Path, limit: int = 60000) -> str:
    """The start of a delivered file as text, whatever its size or encoding."""
    with path.open("rb") as fh:
        return fh.read(limit).decode("utf-8", errors="replace")


def describe(path: Path, state_dir: Path) -> str:
    """``T-001-autor-r0.md  (informe, 4 kB)`` for a list."""
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    amount = f"{size / 1024:.0f} kB" if size >= 1024 else f"{size} B"
    try:
        name = path.relative_to(folder(state_dir)).as_posix()
    except ValueError:
        name = path.name
    suffix = path.suffix.lower()
    kind = ("veredicto" if "-auditor" in path.name or "-revisor" in path.name else "informe") if suffix == ".md" \
        else "imagen" if suffix in IMAGE_SUFFIXES else "archivo"
    return f"{name}  ({kind}, {amount})"


def collect(worktree: Path, rel: str, state_dir: Path, ticket_id: str) -> list[Path]:
    """Move what the author left in its attachments folder next to the ticket's reports.

    Only real files that live inside that folder are moved. A link in it (a symbolic link, a Windows
    junction) is never followed: an agent that linked, say, the person's documents there would otherwise
    have them moved away. Links are taken out (the link, not what it points to) and the folder is deleted
    only when nothing else is left in it."""
    from .worktrees import is_link, unlink

    rel = (rel or "").strip().strip("/\\")
    if not rel or ".." in Path(rel).parts or Path(rel).is_absolute():
        return []
    source = worktree / rel
    if is_link(source) or not source.is_dir():
        return []
    dest = attachments_dir(state_dir, ticket_id)
    moved: list[Path] = []
    links: list[Path] = []
    for current, dirs, files in os.walk(source, followlinks=False):
        base = Path(current)
        for name in sorted(dirs):
            if is_link(base / name):
                links.append(base / name)
                dirs.remove(name)               # never go through a link
        for name in sorted(files):
            path = base / name
            if is_link(path):
                links.append(path)
                continue
            target = dest / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                n = 2
                while target.with_name(f"{target.stem}-{n}{target.suffix}").exists():
                    n += 1
                target = target.with_name(f"{target.stem}-{n}{target.suffix}")
            try:
                shutil.move(os.fspath(path), os.fspath(target))
                moved.append(target)
            except OSError:
                continue
    for link in links:
        try:
            unlink(link) if link.is_dir() else os.unlink(link)
        except OSError:
            pass
    # Whatever could not be moved stays where it is; only empty folders are removed, bottom up.
    for current, dirs, files in os.walk(source, topdown=False, followlinks=False):
        if not files and not any((Path(current) / d).exists() for d in dirs):
            try:
                os.rmdir(current)
            except OSError:
                pass
    return moved


def keep_out_of_git(root: Path, rel: str) -> None:
    """Make sure git ignores the attachments folder, so an author's ``git add -A`` cannot commit it.
    A project that already ignores it (``Logs/``) is left alone; otherwise one line goes to the
    repository's local exclude file, which is not versioned."""
    rel = (rel or "").strip().strip("/\\").replace("\\", "/")
    if not rel or ".." in rel.split("/") or Path(rel).is_absolute():
        return
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    probe = subprocess.run(["git", "check-ignore", "-q", f"{rel}/x"], cwd=root, capture_output=True, creationflags=flags)
    if probe.returncode == 0:
        return
    found = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=root, capture_output=True, text=True,
                           creationflags=flags)
    if found.returncode != 0 or not found.stdout.strip():
        return
    common = Path(found.stdout.strip())
    common = common if common.is_absolute() else (root / common)
    exclude = common / "info" / "exclude"
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        # Bytes: the file is the person's and may be in any encoding; only a line is added at its end.
        data = exclude.read_bytes() if exclude.is_file() else b""
        if f"/{rel}/".encode() not in data:
            with exclude.open("ab") as fh:
                fh.write((b"" if data.endswith(b"\n") or not data else b"\n")
                         + f"# orq: adjuntos de los autores para la persona; nunca entran en git\n/{rel}/\n".encode())
    except OSError:
        pass


def opens_by_itself(path: Path) -> bool:
    """Whether a delivered file is of a kind that is safe to hand to the system's viewer."""
    return path.suffix.lower() in VIEW_SUFFIXES


def reveal(path: Path) -> str | None:
    """Show a file in the system's file manager, selected, without opening it."""
    try:
        if sys.platform == "win32":
            subprocess.Popen(["explorer", f"/select,{os.fspath(path)}"])
        else:
            return open_with_system(path.parent)
    except OSError as exc:
        return str(exc)
    return None


def open_with_system(path: Path) -> str | None:
    """Open a folder, or a file of a kind that is only viewed (see ``opens_by_itself``), with whatever
    the system uses for it. Returns an error text, or None."""
    if path.is_file() and not opens_by_itself(path):
        return "ese tipo de archivo no se abre desde orq"
    try:
        if sys.platform == "win32":
            os.startfile(os.fspath(path))  # noqa: S606 - a folder, or a file of a viewable kind
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", os.fspath(path)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        return str(exc)
    return None
