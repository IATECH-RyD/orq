"""Phase 2 for agy: its Maestro asks the person through a PreToolUse hook (core/permissions.py).

agy 1.5.20 cannot hand a permission prompt to its host over stdio (``control_response`` "is not supported
yet"), but it runs the hooks of a workspace's ``.agents/hooks.json`` before every tool, also in print mode,
and obeys their answer (measured on 1.5.20: ``{"decision": "deny", "reason": ...}`` blocks the call and the
agent reads the reason; ``allow`` lets it run). A ``deny`` rule written as ``command(regex:...)`` still wins
over a hook that allows, so the hard limits stay in the adapter's settings.

While orq's agy Maestro runs, orq writes that file in the project (kept out of git) with one hook, which
calls back ``orq permiso agy-hook``: what is routine for a Maestro runs; the rest becomes a ``permiso``
decision the person answers from the interface or the phone, exactly as for Claude Code. The file is removed
when the Maestro stops. A project that already has its own ``.agents/hooks.json`` is left alone, and its agy
Maestro keeps the old closed rules.
"""

from __future__ import annotations

import asyncio
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

from ..adapters.base import MODE_MAESTRO, RunSpec
from .permissions import WAIT_S, Permissions

HOOK_NAME = "orq-permisos"
RELATIVE = Path(".agents") / "hooks.json"

#: what a Maestro does all the time and never needs to ask: orq itself, and reading git
_ROUTINE = re.compile(r"^(orq(\.exe)?\s|git\s+(status|log|diff|show|branch)\b)", re.IGNORECASE)
_CHAIN = re.compile(r"&&|\|\||;|\||`|\$\(|>")
#: tools that only read or delegate; anything else (run_command, write_file, edit_file, browser...) is gated
_READING = re.compile(r"^(read|view|list|find|grep|search|invoke_subagent|manage_subagents)", re.IGNORECASE)


def _command(argv: list[str]) -> str:
    return subprocess.list2cmdline(argv) if sys.platform == "win32" else shlex.join(argv)


def install(folder: Path, state_dir: Path, *, agent_id: str, model: str) -> Path | None:
    """Write the hook for an agy Maestro working in ``folder``, next to the project's own hooks; the file to
    remove it from later, or None."""
    from .write_guard import put_hook

    argv = [sys.executable, "-m", "orq.cli", "permiso", "agy-hook", "--state", str(state_dir),
            "--agent", agent_id, "--model", model]
    return put_hook(Path(folder), HOOK_NAME, _command(argv), int(WAIT_S) + 60)


def uninstall(target: Path | None) -> None:
    from .write_guard import drop_hook

    drop_hook(target, HOOK_NAME)


# -- an agy author: what a Claude author gets -----------------------------------------------------------------
#
# A Claude author asks orq mid-turn for what its rules do not allow (--permission-prompt-tool stdio), and the
# person answers; with the project's autopilot it works in Claude Code's auto mode instead. An agy author gets
# the same through this hook: its write guard first, then, with the autopilot off, a command no rule covers
# becomes the same question to the person (core/permissions.py), with the same rules and the same answers.
# With the autopilot on, agy's own automatic mode decides, as Claude Code's does. What the hook refuses is
# written down (core/denials.py), because agy itself reports no denials.

AUTHOR_HOOK = "orq-autor"


def install_author(folder: Path, state_dir: Path, spec: RunSpec, persona: str | None = None) -> Path | None:
    """The author's hook in its worktree; its settings go to a file, the command line stays short."""
    from .write_guard import put_hook

    conf = Path(state_dir) / "hooks" / f"{spec.agent_id}.json"
    try:
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text(json.dumps({
            "state": str(state_dir), "agent": spec.agent_id, "model": spec.model, "ticket": spec.ticket_id,
            "role": spec.role, "persona": persona, "allowed": list(spec.allowed_tools), "denied": list(spec.denied_tools),
            "extra": [str(d) for d in spec.add_dirs]}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return None
    command = _command([sys.executable, "-m", "orq.core.agy_hook", "author", str(conf)])
    return put_hook(Path(folder), AUTHOR_HOOK, command, int(WAIT_S) + 60)


def decide_author(payload: dict, conf: dict) -> dict | None:
    """The hook's answer for one tool call of an agy author; None leaves it to agy."""
    from . import denials
    from .autopilot import autopilot_in
    from .write_guard import agy_verdict

    state_dir = Path(conf["state"])
    agent_id = str(conf.get("agent") or "autor")
    call = payload.get("toolCall") or {}
    name = str(call.get("name") or "")
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    outside = agy_verdict(payload, list(conf.get("extra") or []))
    if outside is not None:
        denials.record(state_dir, agent_id, name, str(args.get("TargetFile") or args.get("Path") or ""), outside)
        return {"decision": "deny", "reason": outside}
    # the project's own hooks, as a Claude author would meet them (core/hook_bridge.py)
    project = project_verdict(payload, conf.get("persona"))
    if project.decision == "deny":
        denials.record(state_dir, agent_id, name, _what(args), project.reason)
        return {"decision": "deny", "reason": project.reason}
    if project.decision == "allow":
        return {"decision": "allow"}
    if project.decision != "ask" and (name != "run_command" or autopilot_in(state_dir)):
        return None
    command = str(args.get("CommandLine") or "").strip()
    tool = "PowerShell" if sys.platform == "win32" else "Bash"
    from .mailbox import DecisionStore

    permissions = Permissions(state_dir, DecisionStore(state_dir / "decisions"))
    if name != "run_command":           # a project hook asked for the person on a file: the same question
        from .hook_bridge import claude_call

        tool, data = claude_call(name, args) or (name, args)
        request = {"tool_name": tool, "input": data, "description": project.reason}
        spec = RunSpec(agent_id=agent_id, engine="agy", model=str(conf.get("model") or ""), cwd=Path(payload.get("cwd") or "."),
                       role=str(conf.get("role") or "autor"), ticket_id=conf.get("ticket"))
        answer = asyncio.run(permissions.ask(spec, request))
        if answer.get("behavior") == "allow":
            return {"decision": "allow"}
        denials.record(state_dir, agent_id, tool, _what(args), answer.get("message") or "")
        return {"decision": "deny", "reason": answer.get("message") or "La persona no lo autorizó."}
    spec = RunSpec(agent_id=agent_id, engine="agy", model=str(conf.get("model") or ""),
                   cwd=Path(payload.get("cwd") or "."), role=str(conf.get("role") or "autor"),
                   ticket_id=conf.get("ticket"), allowed_tools=list(conf.get("allowed") or []),
                   denied_tools=list(conf.get("denied") or []))
    request = {"tool_name": tool, "input": {"command": command}, "description": args.get("toolSummary") or ""}
    answer = asyncio.run(permissions.ask(spec, request))
    if answer.get("behavior") == "allow":
        return {"decision": "allow"}
    reason = answer.get("message") or "La persona no lo autorizó."
    denials.record(state_dir, agent_id, tool, command, reason)
    return {"decision": "deny", "reason": reason}


# -- an agy reviewer or researcher: what a Claude one reads with Grep and Glob ---------------------------------

READER_HOOK = "orq-lectura"
#: commands that only read: a reviewer of Claude has Read, Grep and Glob; one of agy, these
_READ_HEADS = {"dir", "ls", "get-childitem", "gci", "tree", "rg", "grep", "findstr", "select-string", "sls",
               "get-content", "gc", "cat", "type", "head", "tail", "wc", "test-path", "measure-object",
               "resolve-path", "get-item", "sort-object", "select-object", "where-object", "format-table",
               "format-list", "out-string"}
_READ_GIT = {"log", "show", "diff", "grep", "status", "blame", "ls-files", "rev-parse", "branch"}


def install_reader(folder: Path, state_dir: Path, spec: RunSpec) -> Path | None:
    from .write_guard import put_hook

    conf = Path(state_dir) / "hooks" / f"{spec.agent_id}.json"
    try:
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text(json.dumps({"state": str(state_dir), "agent": spec.agent_id, "mode": "reader"}), encoding="utf-8")
    except OSError:
        return None
    return put_hook(Path(folder), READER_HOOK, _command([sys.executable, "-m", "orq.core.agy_hook", "reader", str(conf)]), 30)


def reads_only(command: str, cwd: Path) -> bool:
    """Whether every command of a chain only reads, inside the reader's folder."""
    from .maestro_permits import _ABS, _inside
    from .permissions import _REDIRECT, plain_commands

    plain = plain_commands(command, cwd, [cwd])
    if not plain:
        return False
    for part in plain:
        words = part.split()
        head = re.sub(r"\.exe$", "", words[0].lower())
        if _REDIRECT.search(part):
            return False
        if head == "git":
            if len(words) < 2 or words[1].lower() not in _READ_GIT:
                return False
        elif head not in _READ_HEADS:
            return False
        if any(not _inside(path, cwd) for path in _ABS.findall(part)):
            return False
    return True


def decide_reader(payload: dict, conf: dict) -> dict | None:
    from . import denials

    call = payload.get("toolCall") or {}
    project = project_verdict(payload)
    if project.decision == "deny":
        denials.record(Path(conf["state"]), str(conf.get("agent") or "lector"), str(call.get("name") or ""), "", project.reason)
        return {"decision": "deny", "reason": project.reason}
    if str(call.get("name") or "") != "run_command":
        return None                         # reading files is agy's own; writing, denied by its settings
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    command = str(args.get("CommandLine") or "").strip()
    if reads_only(command, Path(payload.get("cwd") or ".")):
        return {"decision": "allow"}
    reason = ("Solo puedes leer: órdenes como dir, Get-ChildItem, rg, Select-String, Get-Content o git log, de una en "
              "una y dentro de tu carpeta. Esta no se ejecuta; sigue sin ella y, si te falta, dilo en tu entrega.")
    denials.record(Path(conf["state"]), str(conf.get("agent") or "lector"), "run_command", command, reason)
    return {"decision": "deny", "reason": reason}


def _what(args: dict) -> str:
    return str(args.get("CommandLine") or args.get("TargetFile") or args.get("Path") or args.get("AbsolutePath") or "")[:300]


def project_verdict(payload: dict, persona: str | None = None, root: Path | None = None):
    """What the project's own Claude Code hooks say of this agy call (core/hook_bridge.py)."""
    from .hook_bridge import Verdict, project_hooks, run

    folder = Path(root or payload.get("cwd") or ".")
    hooks = project_hooks(folder, persona)
    if not hooks:
        return Verdict()
    call = payload.get("toolCall") or {}
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    try:
        return run(hooks, str(call.get("name") or ""), args, folder)
    except Exception:
        return Verdict()                # a hook that cannot run says nothing, as in Claude Code


def main(argv: list[str]) -> int:
    """``python -m orq.core.agy_hook author|reader <conf.json>``: agy's PreToolUse hook for an author or a reader."""
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        conf = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        decide_one = decide_reader if argv[0] == "reader" else decide_author
        answer = decide_one(payload if isinstance(payload, dict) else {}, conf)
    except Exception as exc:            # never leave agy without an answer: deny, and say why
        answer = {"decision": "deny", "reason": f"orq no pudo resolver el permiso: {exc}"}
    if answer is not None:
        sys.stdout.buffer.write(json.dumps(answer, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))


def _keep_out_of_git(folder: Path) -> None:
    exclude = folder / ".git" / "info" / "exclude"
    if not exclude.parent.is_dir():
        return
    line = RELATIVE.as_posix()
    try:
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if line not in text.splitlines():
            exclude.write_text(text + ("" if text.endswith("\n") or not text else "\n") + line + "\n", encoding="utf-8")
    except OSError:
        pass


def _plain_project_write(path: str, payload: dict) -> bool:
    """A write a Claude Maestro makes without asking (Claude Code's auto mode, as measured): a file of
    the project, not git's own, not the CLI's settings, the engine's ProjectSettings, orq's profile or state,
    nor a secret. agy works from orq's data folder, so the project is one of its other workspace folders."""
    from .. import paths
    from .maestro_permits import _COMPILED

    if not path:
        return False
    cwd = Path(payload.get("cwd") or ".")
    target = Path(path) if Path(path).is_absolute() else cwd / path
    try:
        target = target.resolve()
        data = paths.data_dir().resolve()
    except OSError:
        return False
    roots = []
    for folder in payload.get("workspacePaths") or []:
        if not isinstance(folder, str):
            continue
        try:
            root = Path(folder).resolve()
        except OSError:
            continue
        if root == data or data in root.parents or root in data.parents:
            continue                        # orq's own data, never the project
        roots.append(root)
    inside = next((r for r in roots if r == target or r in target.parents), None)
    if inside is None:
        return False
    relative = target.relative_to(inside).as_posix()
    if relative.split("/")[0] == ".git":
        return False
    return not any(pattern.search(relative) or pattern.search(str(target)) for _, pattern in _COMPILED[3:])


def decide(payload: dict, *, state_dir: Path, agent_id: str, model: str) -> dict | None:
    """The hook's answer for one tool call of the Maestro; None to say nothing and let agy decide.

    With the project's autopilot on (core/autopilot.py), agy's own automatic mode decides, as for the
    person working with agy by hand; the deny rules of the adapter's settings still win. Measured on
    1.5.20: a hook that prints nothing leaves the call to agy, while ``{}`` denies it."""
    from .autopilot import autopilot_in

    if autopilot_in(state_dir):
        return None
    call = payload.get("toolCall") or {}
    name = str(call.get("name") or "")
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    project_root = next((Path(w) for w in payload.get("workspacePaths") or []
                         if isinstance(w, str) and (Path(w) / ".claude").is_dir()), None)
    if project_root is not None:
        project = project_verdict(payload, root=project_root)
        if project.decision == "deny":
            from . import denials

            denials.record(state_dir, agent_id, name, _what(args), project.reason)
            return {"decision": "deny", "reason": project.reason}
    if _READING.match(name):
        return {"decision": "allow"}
    if name == "run_command":
        command = str(args.get("CommandLine") or "").strip()
        if _ROUTINE.match(command) and not _CHAIN.search(command):
            return {"decision": "allow"}
        request = {"tool_name": "PowerShell" if sys.platform == "win32" else "Bash",
                   "input": {"command": command}, "description": args.get("toolSummary") or ""}
    elif name in ("write_file", "edit_file"):
        path = args.get("TargetFile") or args.get("Path") or args.get("AbsolutePath") or ""
        if _plain_project_write(str(path), payload):
            return {"decision": "allow"}
        request = {"tool_name": "Write" if name == "write_file" else "Edit", "input": {"file_path": str(path)},
                   "description": args.get("toolSummary") or args.get("Description") or ""}
    else:
        request = {"tool_name": name, "input": {k: v for k, v in args.items() if k != "toolSummary"},
                   "description": args.get("toolSummary") or ""}
    from .mailbox import DecisionStore

    permissions = Permissions(state_dir, DecisionStore(state_dir / "decisions"))
    spec = RunSpec(agent_id=agent_id, engine="agy", model=model, cwd=Path(payload.get("cwd") or "."),
                   role="maestro", mode=MODE_MAESTRO)
    # agy works in orq's data folder (the last --add-dir): the project is among its workspace folders, so a
    # file is shown to the person relative to the project, not as a long path
    request["roots"] = [w for w in payload.get("workspacePaths") or [] if isinstance(w, str)]
    answer = asyncio.run(permissions.ask(spec, request))
    if answer.get("behavior") == "allow":
        return {"decision": "allow"}
    reason = answer.get("message") or "La persona no lo autorizó."
    from . import denials

    denials.record(state_dir, agent_id, str(request.get("tool_name") or name),
                   str((request.get("input") or {}).get("command") or (request.get("input") or {}).get("file_path") or ""),
                   reason)
    return {"decision": "deny", "reason": reason}
