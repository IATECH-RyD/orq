"""The project's own Claude Code hooks, for an agy agent too.

A project's hooks (``.claude/settings.json``, ``.claude/settings.local.json`` and a role's own ``hooks:`` in
``.claude/agents/<rol>.md``) are written for Claude Code: they read ``{"tool_name", "tool_input", "cwd",
"hook_event_name"}`` on stdin and answer with exit code 2 and a reason on stderr, or with
``{"hookSpecificOutput": {"permissionDecision": "deny"|"allow"|"ask", "permissionDecisionReason"}}``
(or the older ``{"decision": "block"|"approve", "reason"}``) on stdout. agy runs PreToolUse hooks too, but
hands them ``{"toolCall": {"name", "args"}, "cwd"}`` and expects ``{"decision": "deny", "reason"}``.

Rather than a second copy of each hook for agy, which would drift, orq's own hook for an agy agent
(core/agy_hook.py) runs the project's hooks as they are: it turns agy's call into Claude Code's
(``write_file`` -> ``Write`` with ``file_path``, ``run_command`` -> ``Bash``/``PowerShell`` with ``command``...),
runs the script with ``CLAUDE_PROJECT_DIR`` set, and turns its answer into agy's. So the same rules hold for
the agents of both labs. Only ``PreToolUse`` is carried over: it is what agy runs before a tool.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

#: agy's tool -> Claude Code's, for what a hook's matcher names
_WRITES = re.compile(r"^(write_file|create_file)$", re.IGNORECASE)
_EDITS = re.compile(r"^(edit_file|replace|replace_file_content|multi_replace\w*|apply_patch|delete_file|move_file|rename_file)$",
                    re.IGNORECASE)
_READS = re.compile(r"^(read_file|view_file|view_code_item)$", re.IGNORECASE)
_PATHS = ("TargetFile", "Path", "AbsolutePath", "FilePath", "file_path", "path", "Destination")
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


@dataclass
class ProjectHook:
    matcher: str
    argv: list[str] = field(default_factory=list)    # a command with its own args (settings.json)
    shell: str = ""                                  # or one command line (a role's frontmatter)
    timeout: float = 60
    source: str = ""

    def matches(self, tool: str) -> bool:
        if not self.matcher or self.matcher == "*":
            return True
        try:
            return re.fullmatch(self.matcher, tool) is not None
        except re.error:
            return self.matcher == tool


def _from_settings(path: Path) -> list[ProjectHook]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for entry in (data.get("hooks") or {}).get("PreToolUse") or []:
        if not isinstance(entry, dict):
            continue
        for hook in entry.get("hooks") or []:
            if not isinstance(hook, dict) or hook.get("type", "command") != "command" or not hook.get("command"):
                continue
            argv = [str(hook["command"]), *(str(a) for a in hook.get("args") or [])]
            out.append(ProjectHook(str(entry.get("matcher") or ""), argv=argv if hook.get("args") else [],
                                   shell="" if hook.get("args") else str(hook["command"]),
                                   timeout=float(hook.get("timeout") or 60), source=path.name))
    return out


_EVENTS = {"PreToolUse", "PostToolUse", "PostToolUseFailure", "Stop", "SubagentStop", "UserPromptSubmit", "Notification",
           "SessionStart", "SessionEnd", "PreCompact", "PermissionRequest"}
_ROLE_ENTRY = re.compile(r"-\s*matcher:\s*(?P<q>[\"']?)(?P<matcher>.*?)(?P=q)\s*$")
_ROLE_COMMAND = re.compile(r"command:\s*(?P<q>[\"']?)(?P<command>.*)(?P=q)\s*$")


def _from_role(path: Path) -> list[ProjectHook]:
    """A role's ``hooks: PreToolUse:`` in its frontmatter (a small YAML: matcher, then its commands)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    if not text.startswith("---"):
        return []
    head = text[3:text.find("\n---", 3)] if "\n---" in text[3:] else ""
    out, event, matcher, inside = [], "", "", False
    for line in head.splitlines():
        if re.match(r"^hooks:\s*$", line):
            inside = True
            continue
        if inside and line and not line.startswith((" ", "\t")):
            break                               # the next key of the frontmatter
        if not inside:
            continue
        stripped = line.strip()
        if stripped.rstrip(":") in _EVENTS and stripped.endswith(":"):
            event = stripped[:-1]
            continue
        found = _ROLE_ENTRY.match(stripped)
        if found:
            matcher = found["matcher"]
            continue
        found = _ROLE_COMMAND.match(stripped)
        if found and event == "PreToolUse":
            command = found["command"].replace('\\"', '"') if found["q"] == '"' else found["command"]
            out.append(ProjectHook(matcher, shell=command, source=path.name))
    return out


def project_hooks(root: Path, role: str | None = None) -> list[ProjectHook]:
    root = Path(root)
    hooks = _from_settings(root / ".claude" / "settings.json") + _from_settings(root / ".claude" / "settings.local.json")
    if role:
        hooks += _from_role(root / ".claude" / "agents" / f"{role}.md")
    return hooks


def claude_call(name: str, args: dict, shell: str = "") -> tuple[str, dict] | None:
    """agy's tool call as Claude Code's (name, input); None when Claude Code has nothing like it."""
    path = next((str(args[k]) for k in _PATHS if isinstance(args.get(k), str) and args.get(k)), "")
    if name == "run_command":
        return shell or ("PowerShell" if sys.platform == "win32" else "Bash"), {"command": str(args.get("CommandLine") or args.get("command") or "")}
    if _WRITES.match(name):
        return "Write", {"file_path": path, "content": str(args.get("CodeContent") or args.get("content") or "")}
    if _EDITS.match(name):
        return "Edit", {"file_path": path}
    if _READS.match(name):
        return "Read", {"file_path": path}
    return None


@dataclass
class Verdict:
    decision: str = ""          # deny | allow | ask | "" (no opinion)
    reason: str = ""
    source: str = ""


def _answer(code: int, out: str, err: str) -> Verdict:
    if code == 2:
        return Verdict("deny", (err or out).strip()[:800] or "el hook del proyecto lo rechazó")
    if code != 0:
        return Verdict()                        # a hook that breaks says nothing, as in Claude Code
    try:
        data = json.loads(out.strip() or "{}")
    except ValueError:
        return Verdict()
    if not isinstance(data, dict):
        return Verdict()
    specific = data.get("hookSpecificOutput") if isinstance(data.get("hookSpecificOutput"), dict) else {}
    decision = str(specific.get("permissionDecision") or "").lower()
    reason = str(specific.get("permissionDecisionReason") or data.get("reason") or "")
    if not decision:
        decision = {"block": "deny", "deny": "deny", "approve": "allow", "allow": "allow"}.get(str(data.get("decision") or "").lower(), "")
    if data.get("continue") is False and not decision:
        decision, reason = "deny", str(data.get("stopReason") or reason)
    return Verdict(decision if decision in ("deny", "allow", "ask") else "", reason[:800])


def run(hooks: list[ProjectHook], name: str, args: dict, cwd: Path) -> Verdict:
    """Every hook whose matcher names the call, in order: the first «deny» wins; then «ask»; then «allow»."""
    cwd = Path(cwd)
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(cwd))
    found = Verdict()
    for hook in hooks:
        call = None
        for shell in ("Bash", "PowerShell"):
            if name == "run_command" and hook.matches(shell):
                call = claude_call(name, args, shell)
                break
        if call is None and name != "run_command":
            call = claude_call(name, args)
            if call is not None and not hook.matches(call[0]) and not (call[0] == "Edit" and hook.matches("MultiEdit")):
                call = None
        if call is None:
            continue
        tool, tool_input = call
        payload = json.dumps({"session_id": "orq-agy", "hook_event_name": "PreToolUse", "tool_name": tool,
                              "tool_input": tool_input, "cwd": str(cwd)}, ensure_ascii=False)
        expand = lambda s: s.replace("${CLAUDE_PROJECT_DIR}", str(cwd)).replace("$CLAUDE_PROJECT_DIR", str(cwd))  # noqa: E731
        try:
            if hook.argv:
                done = subprocess.run([expand(a) for a in hook.argv], input=payload.encode("utf-8"), capture_output=True,
                                      cwd=cwd, env=env, timeout=hook.timeout, creationflags=_NO_WINDOW)
            else:
                done = subprocess.run(expand(hook.shell), input=payload.encode("utf-8"), capture_output=True, shell=True,  # noqa: S602
                                      cwd=cwd, env=env, timeout=hook.timeout, creationflags=_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            continue
        verdict = _answer(done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace"))
        verdict.source = hook.source
        if verdict.decision == "deny":
            return verdict
        if verdict.decision == "ask" or (verdict.decision == "allow" and not found.decision):
            found = verdict
    return found
