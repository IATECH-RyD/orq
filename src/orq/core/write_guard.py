"""A PreToolUse hook that keeps an author's file writes inside its worktree, for Claude Code and agy.

- Claude Code with the autopilot (core/autopilot.py): in ``acceptEdits`` a write outside the working
  folder is a permission prompt, which orq asks the person; in ``auto`` it goes to Claude Code's
  classifier instead, which let a write outside through (as measured). Refused with exit code 2
  and the reason on stderr.
- agy authors, always: in its automatic mode agy writes outside its folder without asking (measured on
  1.5.20: ``write_file`` with an absolute ``Path`` elsewhere went through). Refused with
  ``{"decision": "deny", "reason"}``; anything else prints nothing, which leaves the call to agy (``{}``
  would deny it). agy runs it from ``<worktree>/.agents/hooks.json`` (``install_agy``).

    python -m orq.core.write_guard <allowed folder>...   (the session's own folder is always allowed)
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

WRITES = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
#: agy's tools that change a file (write_file, edit_file measured; the rest by name, to be safe)
AGY_WRITES = re.compile(r"^(write|edit|replace|multi_replace|create|delete|move|rename|append)", re.IGNORECASE)
AGY_PATHS = ("Path", "TargetFile", "AbsolutePath", "FilePath", "file_path", "path", "Destination", "Source")

HOOK_NAME = "orq-escritura"
RELATIVE = Path(".agents") / "hooks.json"


def inside(path: str, roots: list[Path], cwd: Path) -> bool:
    target = Path(path)
    if not target.is_absolute():
        target = cwd / target
    try:
        target = target.resolve()
    except OSError:
        return False
    for root in roots:
        try:
            target.relative_to(root.resolve())
            return True
        except (OSError, ValueError):
            continue
    return False


def _refusal(cwd: Path, path: str) -> str:
    return (f"orq: solo puedes escribir dentro de tu carpeta de trabajo ({cwd}). {path} queda fuera. "
            f"No busques un rodeo: si lo necesitas, dilo en tu entrega.")


def verdict(payload: dict, extra: list[str]) -> str | None:
    """Claude Code: why the call is refused, or None to let it go on to the usual checks."""
    if payload.get("tool_name") not in WRITES:
        return None
    data = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    path = str(data.get("file_path") or data.get("notebook_path") or "")
    if not path:
        return None
    cwd = Path(payload.get("cwd") or ".")
    if inside(path, [cwd, *(Path(e) for e in extra)], cwd):
        return None
    return _refusal(cwd, path)


def agy_verdict(payload: dict, extra: list[str]) -> str | None:
    """agy: why the call is refused, or None to leave it to agy."""
    call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    if not AGY_WRITES.match(str(call.get("name") or "")):
        return None
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    cwd = Path(payload.get("cwd") or ".")
    roots = [cwd, *(Path(e) for e in extra)]
    for key in AGY_PATHS:
        path = args.get(key)
        if isinstance(path, str) and path and not inside(path, roots, cwd):
            return _refusal(cwd, path)
    return None


def main(argv: list[str]) -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        payload = {}
    if "toolCall" in payload:
        reason = agy_verdict(payload, argv)
        if reason is not None:
            sys.stdout.buffer.write(json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False).encode("utf-8"))
        return 0
    reason = verdict(payload, argv)
    if reason is None:
        return 0
    sys.stderr.buffer.write((reason + "\n").encode("utf-8"))
    sys.stderr.flush()
    return 2


# -- orq's hooks in a folder's .agents/hooks.json, next to the project's own -----------------------------
#
# agy reads one ``.agents/hooks.json`` per workspace, keyed by hook name. Earlier, orq gave up when the
# project had its own file, and its agy Maestro lost its hands and its authors the write guard. Now orq adds
# its key next to the project's and takes away only its own. The file is kept out of git only when orq made it.

def put_hook(folder: Path, name: str, command: str, timeout: int) -> Path | None:
    """Add (or replace) orq's hook ``name`` in ``<folder>/.agents/hooks.json``; the file, or None."""
    target = Path(folder) / RELATIVE
    try:
        current = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
        if not isinstance(current, dict):
            return None                     # not a file orq can read: left as it is
        made_here = not target.exists() or set(current) <= {name, "orq-permisos", "orq-escritura", "orq-autor"}
        current[name] = {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": command,
                                                                    "timeout": timeout}]}]}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")
    except (OSError, ValueError):
        return None
    if made_here:
        keep_out_of_git(Path(folder), RELATIVE)
    return target


def drop_hook(target: Path | None, name: str) -> None:
    """Take orq's hook ``name`` out of the file; remove the file (and its folder) if nothing else is left."""
    if target is None:
        return
    try:
        current = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(current, dict) or name not in current:
            return
        current.pop(name)
        if current:
            target.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")
            return
        target.unlink()
        if not any(target.parent.iterdir()):
            target.parent.rmdir()
    except (OSError, ValueError):
        pass


def install_agy(folder: Path, extra: list[Path] = ()) -> Path | None:
    """The write guard alone in an agy worktree (``<folder>/.agents/hooks.json``), next to any hooks the
    project has. Authors get core/agy_hook.install_author instead, which runs this same guard first."""
    command = subprocess.list2cmdline([sys.executable, "-m", "orq.core.write_guard", *(str(e) for e in extra)])
    return put_hook(Path(folder), HOOK_NAME, command, 30)


def keep_out_of_git(folder: Path, relative: Path) -> None:
    """Adds ``relative`` to the repository's ``info/exclude``: the shared one, for a worktree too."""
    try:
        found = subprocess.run(["git", "-C", str(folder), "rev-parse", "--git-common-dir"],
                               capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return
    if found.returncode != 0 or not found.stdout.strip():
        return
    common = Path(found.stdout.strip())
    if not common.is_absolute():
        common = Path(folder) / common
    exclude = common / "info" / "exclude"
    line = relative.as_posix()
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if line not in text.splitlines():
            exclude.write_text(text + ("" if text.endswith("\n") or not text else "\n") + line + "\n", encoding="utf-8")
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
