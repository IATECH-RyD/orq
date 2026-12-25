"""Claude Code in print mode with streaming JSON in both directions.

Shapes verified against Claude Code 2.1.329; samples live in ``tests/fixtures``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import sys
import tempfile
from fnmatch import fnmatchcase
from pathlib import Path

from ..core import events as E
from ..core.events import Ev, shorten
from .base import (
    AGENT_NEVER,
    MODE_AUTHOR,
    MODE_MAESTRO,
    MODE_READONLY,
    PERSON_ONLY,
    RunSpec,
    classify_tool,
    describe_tool,
    flatten_content,
    is_shell_tool,
    is_subagent_tool,
)

#: what the Maestro may run: orq itself and read-only git, in either shell
MAESTRO_ALLOWED = [
    "Bash(orq *)", "PowerShell(orq *)",
    "Bash(git status*)", "Bash(git log*)", "Bash(git diff*)", "Bash(git show*)", "Bash(git branch*)",
    "PowerShell(git status*)", "PowerShell(git log*)", "PowerShell(git diff*)", "PowerShell(git show*)",
    "PowerShell(git branch*)",
]
MAESTRO_DENIED = ["Edit", "Write", "NotebookEdit"]
#: what runs any command under a lock (core/lanzamiento.py): asked for, or denied to whom nobody answers. Only as it is
#: written: `orq*lock*run*` would also catch an `orq ticket new --lock unity "… run …"`, and `orq lock run` closes itself
LOCK_RUN = [f"{shell}({name} lock run*)" for shell in ("Bash", "PowerShell") for name in ("orq", "orq.exe")]
#: what closes, approves, integrates or deletes is the person's: an author or a reviewer never runs it
AGENT_DENIED = [f"{shell}(orq {command}*)" for command in (*PERSON_ONLY, *AGENT_NEVER) for shell in ("Bash", "PowerShell")]

#: variables a parent Claude Code session leaves behind; a child must not inherit them, or it
#: takes itself for part of that session (seen in a shell opened by Claude Code 2.1.329)
_SCRUB = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT", "CLAUDE_CODE_CHILD_SESSION",
          "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
          "CLAUDE_CODE_BRIDGE_SESSION_ID", "CLAUDE_CODE_CHILD_NOTES_DIR", "CLAUDE_CODE_SESSION_ATTENDED")


def _settings_file(data: dict) -> Path:
    """A file for ``--settings``, one per content."""
    text = json.dumps(data, ensure_ascii=False)
    folder = Path(tempfile.gettempdir()) / "orq"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"piloto-{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}.json"
    if not target.is_file() or target.read_text(encoding="utf-8") != text:
        target.write_text(text, encoding="utf-8")
    return target


#: what `git branch` may be called with where nobody answers, word for word: with a «*» behind, a rule would also let
#: `-qD x` by, and no rule tells a `-D` in a cluster from a name
_BRANCH_READS = ("", " --list", " -l", " -a", " --all", " -r", " --remotes", " -v", " -vv", " -av", " -avv", " -rv", " -rvv",
                 " -a -v", " -a -vv", " --show-current", " --merged", " --no-merged",
                 *(f" --{option} {branch}" for option in ("merged", "no-merged")
                   for branch in ("main", "master", "HEAD", "origin/main", "origin/master")))
#: what the shell makes of these may be an option (`$x`, `{a,b}`, `{1..3}`)
_MADE = ("$", "`", "{*,", "{*..*}")


def write_rules(rules: list[str], refuse: bool = False) -> list[str]:
    """For each rule that lets something be read, the same command with a redirection or git's ``--output`` (any prefix
    git takes for it, as ``permissions._git_output`` knows): Claude Code compares a rule with the start of the text, and
    ``git status > x.txt`` starts as ``git status``. Asked for, it comes to orq, whose reader (core/permissions.py
    ``writes``) lets ``2>&1``, the null device and a ``>`` in a text through.

    And for git, what does more than read (``permissions.git_more``), also in quotes, after a tab, with a quote in the
    middle or made by the shell. Anything after ``git branch`` is asked for (a bare name makes a branch), and orq lets
    what lists through without asking. ``refuse``: nobody is there to tell them apart, so they are refused, but those a
    rule of the profile names (``git diff --no-index*``); ``git branch`` is then narrowed by ``unasked_rules``."""
    from ..core.permissions import git_clusters, git_more, git_quoted, reading_branch_rule, reading_head, rule_quotes

    out = []
    for rule in rules:
        head = reading_head(rule)
        if head:
            shell = rule.strip().split("(", 1)[0]
            out += [f"{shell}({head}*>*)"] + ([f"{shell}({head}*--ou*)"] if head.startswith("git ") else [])
            sub = head.split()[1].lower() if head.startswith("git ") else ""
            if reading_branch_rule(rule):
                out += [] if refuse else [f"{shell}({head}{after}*)" for after in " \t\"'\\$`{"]
                continue
            options, quotes = git_more(sub) if sub else (), rule_quotes(shell)
            more = [f"{shell}({head}*{option}*)" for option in (*options, *(_MADE if sub else ()))]
            # `--no"-index"`, `-\-ext-diff`: a quote before the prefix ends (`--"` has the `-"` of the first one)
            starts = dict.fromkeys(option[:end] for option in (git_quoted(sub) if sub else ()) for end in range(1, len(option)) if end != 2)
            more += [f"{shell}({head}*{start}{quote}*)" for start in starts for quote in quotes]
            more += [f"{shell}({head}{cluster}*)" for cluster in git_clusters(sub, refuse, shell)]
            if sub == "diff":               # `git diff*` is also how `git difftool` starts, which runs a program
                more += [f"{shell}({head}{tool}*)" for tool in ("to", *(start + quote for start in ("t", "") for quote in quotes))]
            out += [one for one in more if not any(fnmatchcase(rule.strip(), one) for rule in rules)] if refuse else more
    return list(dict.fromkeys(out))


def unasked_rules(rules: list[str]) -> list[str]:
    """The rules to allow where nobody answers: one for reading branches becomes the ways to list them (``_BRANCH_READS``)."""
    from ..core.permissions import reading_branch_rule

    out = []
    for rule in rules:
        shell = rule.strip().split("(", 1)[0]
        out += [f"{shell}(git branch{words})" for words in _BRANCH_READS] if reading_branch_rule(rule) else [rule]
    return list(dict.fromkeys(out))


def lock_run_settings(rules: list[str] | None = None) -> Path:
    """Ask for every ``orq lock run`` (core/lanzamiento.py): ``MAESTRO_ALLOWED`` lets any `orq` through, and Claude Code
    puts a rule to ask before one that allows. And for what writes a file under a rule for reading (``write_rules``)."""
    return _settings_file({"permissions": {"ask": [*LOCK_RUN, *write_rules([*MAESTRO_ALLOWED, *(rules or [])])]}})


def refuse_settings(rules: list[str]) -> list[str]:
    """The line that refuses, where nobody answers, what ``write_rules`` finds for these rules: in a file, because they
    are many and with a Maestro's instructions they would not fit in a command of Windows (32,767 letters)."""
    refused = write_rules(rules, refuse=True)
    return ["--settings", os.fspath(_settings_file({"permissions": {"deny": refused}}))] if refused else []


def guard_settings(extra: list[Path], ask: bool = False, rules: list[str] | None = None) -> Path:
    """A settings file with the PreToolUse hook of core/write_guard.py, for ``--settings``.

    Measured on 2.1.332 under Windows: hooks given as inline JSON were never registered, and
    Claude Code runs a hook's command through bash, which eats backslashes («C:UsersusuarioDocuments…»:
    status 127, and a failing hook lets the call through). So: a file, forward slashes, POSIX quoting.
    ``ask``: with the rules that make it ask for every ``orq lock run`` (core/lanzamiento.py) and for what writes a file
    under one of its ``rules`` for reading (``write_rules``)."""
    def posix(path: str) -> str:
        return path.replace("\\", "/")

    command = shlex.join([posix(sys.executable), "-m", "orq.core.write_guard", *(posix(os.fspath(d)) for d in extra)])
    data: dict = {"hooks": {"PreToolUse": [
        {"matcher": "Edit|Write|MultiEdit|NotebookEdit", "hooks": [{"type": "command", "command": command}]}]}}
    if ask:
        data["permissions"] = {"ask": [*LOCK_RUN, *write_rules(rules or [])]}
    return _settings_file(data)


class ClaudeAdapter:
    engine = "claude"

    def executable(self) -> str | None:
        return shutil.which("claude")

    def environment(self, base: dict[str, str]) -> dict[str, str]:
        env = dict(base)
        for key in _SCRUB:
            env.pop(key, None)
        # Subscription login is the default; an API key in the environment would silently
        # switch the run to paid API usage.
        if env.get("ORQ_USE_API_KEY") != "1":
            env.pop("ANTHROPIC_API_KEY", None)
        return env

    def build_argv(self, spec: RunSpec) -> list[str]:
        argv = [
            self.executable() or "claude", "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--forward-subagent-text",
            # who answers what the rules do not allow: orq (mid-turn, core/permissions.py) or nobody
            *(["--permission-prompt-tool", "stdio"] if spec.ask_host else ["--permission-prompts", "none"]),
            "--model", spec.model,
            "-n", spec.display_name(),
        ]
        if spec.effort:
            argv += ["--effort", spec.effort]
        if spec.native_agent:
            argv += ["--agent", spec.native_agent]
        if spec.resume:
            argv += ["--resume", spec.resume]
        elif spec.session_id:
            argv += ["--session-id", spec.session_id]

        tools = spec.tools()
        if tools is not None:
            argv += ["--tools", ",".join(tools)]
        if spec.mode == MODE_READONLY:
            # A reader keeps Read, Grep and Glob (base.READ_TOOLS), without a shell, on purpose: Claude Code matches
            # --allowedTools by text prefix, so a shell narrowed to read-only git by rules can be talked past (an
            # option in quotes, after a tab, built by the shell). What a reader needs from git comes in its brief:
            # its copy is exactly one commit (core/context.py). agy readers have a shell because orq's own hook
            # reads each word as the shell would (core/agy_hook.reads_only).
            argv += ["--permission-mode", "dontAsk"]
            allowed = [*spec.allowed_tools, *spec.web_tools()]      # offered is not allowed: dontAsk denies the rest
            if allowed:
                argv += ["--allowedTools", *allowed]
            argv += ["--disallowedTools", *AGENT_DENIED]
        elif spec.mode == MODE_MAESTRO and spec.ask_host:
            # All the tools of a Claude Code session, in its automatic mode, as the person works with Claude
            # Code itself (measured on 2.1.332 in print mode): what is harmless runs without
            # asking, what its classifier finds delicate is refused with the reason (never sent to stdio),
            # and the deny rules still win. What is left to ask comes to orq, which asks the person.
            argv += ["--permission-mode", "auto"]
            argv += ["--allowedTools", *MAESTRO_ALLOWED, *spec.allowed_tools]
            argv += ["--settings", os.fspath(lock_run_settings(spec.allowed_tools))]
        elif spec.mode == MODE_MAESTRO:
            argv += ["--permission-mode", "dontAsk"]
            argv += ["--allowedTools", *unasked_rules([*MAESTRO_ALLOWED, *spec.allowed_tools])]
            # nobody answers here what an `orq lock run` runs, and the rule for `orq` would let anything through
            argv += ["--disallowedTools", *MAESTRO_DENIED, *LOCK_RUN]
            argv += refuse_settings([*MAESTRO_ALLOWED, *spec.allowed_tools])
        else:
            # An author: acceptEdits, or with the autopilot (core/autopilot.py) Claude Code's automatic mode,
            # which decides what is not routine as for the Maestro; the deny rules still win. Either way a
            # hook keeps its file writes inside the worktree, so that the autopilot can also be switched on
            # for an author already working (``set_permission_mode``), as safely as for a new one.
            argv += ["--permission-mode", "auto" if spec.autopilot else "acceptEdits"]
            if spec.allowed_tools:
                argv += ["--allowedTools", *spec.allowed_tools]
            argv += ["--disallowedTools", *AGENT_DENIED]
            # with the autopilot too: `orq lock run` runs only what a rule allows or what was approved through orq
            argv += ["--settings", os.fspath(guard_settings([Path(d) for d in spec.add_dirs], ask=True,
                                                         rules=spec.allowed_tools))]
        # The user's own MCP servers (a browser, a debugger) are theirs, not an agent's: unless the
        # profile says otherwise, an agent sees at most the servers the project itself declares.
        if spec.mcp != "all":
            argv += ["--strict-mcp-config"]
            declared = spec.cwd / ".mcp.json"
            if spec.mcp == "project" and declared.is_file():
                argv += ["--mcp-config", os.fspath(declared)]

        if spec.max_turns:
            argv += ["--max-turns", str(spec.max_turns)]
        if spec.max_budget_usd:
            argv += ["--max-budget-usd", f"{spec.max_budget_usd:g}"]
        if spec.json_schema:
            argv += ["--json-schema", json.dumps(spec.json_schema, ensure_ascii=False)]
        if spec.system_append:
            argv += ["--append-system-prompt", spec.system_append]
        for extra in spec.add_dirs:
            argv += ["--add-dir", os.fspath(extra)]
        return argv

    def partial_line(self, line: str) -> bool:
        """Whether a line of the stream is a piece of a message still being written
        (``--include-partial-messages``): orq shows it live and does not keep it in the raw log, where the whole
        message comes after it."""
        if '"stream_event"' not in line:
            return False
        try:
            obj = json.loads(line)
        except ValueError:
            return False
        return isinstance(obj, dict) and obj.get("type") == "stream_event"

    def user_message(self, text: str) -> str:
        return json.dumps({"type": "user", "message": {"role": "user", "content": text}}, ensure_ascii=False)

    def parser(self, spec: RunSpec) -> "ClaudeParser":
        return ClaudeParser(spec)

    def mode_request(self, request_id: str, mode: str) -> str:
        """Changes the permission mode mid-session (``plan``, ``auto``…), as Shift+Tab does by hand. Measured on
        2.1.332: ``plan`` holds every change until the agent calls ExitPlanMode, which comes to
        the host as a ``can_use_tool`` request with the plan; allowing it goes back to the previous mode."""
        return json.dumps({"type": "control_request", "request_id": request_id,
                           "request": {"subtype": "set_permission_mode", "mode": mode}})

    def permission_response(self, request_id: str, answer: dict) -> str:
        """orq's answer to a ``can_use_tool`` request (``--permission-prompt-tool stdio``)."""
        return json.dumps({"type": "control_response", "response": {
            "subtype": "success", "request_id": request_id, "response": answer}}, ensure_ascii=False)


#: ``origin.kind`` of a result that answers the notice of a background task, not a message from orq
TASK_NOTIFICATION = "task-notification"


def run_cost(total: float, before: float) -> float:
    """What one run cost, from the session total Claude reports and what the session had cost before it.

    Claude Code's ``total_cost_usd`` (and ``modelUsage``) count the whole session, across ``--resume``
    and across the turns of one process; ``usage`` is only the last turn (measured on 2.1.333: three equal
    turns of one session reported a growing total). A total below what
    was seen before is a session that started over: all of it is this run's."""
    if total >= before:
        return round(total - before, 8)
    return total


class ClaudeParser:
    """Turns Claude Code's ``stream-json`` lines into normalized events."""

    def __init__(self, spec: RunSpec) -> None:
        self.cwd = spec.cwd
        self.cost_before = float(getattr(spec, "cost_before", 0.0) or 0.0)
        #: tool_use id -> (name, one-line description)
        self._tools: dict[str, tuple[str, str]] = {}
        #: tool_use id -> the subagent that made the call (None for the main agent)
        self._tool_parent: dict[str, str | None] = {}
        self._open_subagents: set[str] = set()
        #: API message id -> output tokens already counted for it
        self._counted: dict[str, int] = {}
        self.unknown = 0

    def feed(self, line: str) -> list[Ev]:
        line = line.strip()
        if not line:
            return []
        try:
            obj = json.loads(line)
        except ValueError:
            return [Ev(E.STDERR, shorten(line, 200), {"text": line})]
        if not isinstance(obj, dict):
            return []
        kind = obj.get("type")
        handler = getattr(self, f"_on_{kind}", None)
        if handler is None:
            self.unknown += 1
            return []
        return handler(obj)

    # -- system ----------------------------------------------------------

    def _on_system(self, obj: dict) -> list[Ev]:
        sub = obj.get("subtype")
        if sub == "init":
            return [Ev(E.INIT, f"sesión {str(obj.get('session_id', ''))[:8]}", {
                "session_id": obj.get("session_id"),
                "model": obj.get("model"),
                "permission_mode": obj.get("permissionMode"),
                "cwd": obj.get("cwd"),
                "tools": len(obj.get("tools") or []),
                "api_key_source": obj.get("apiKeySource"),
            })]
        if sub == "status":
            status = obj.get("status")
            text = "pidiendo al modelo" if status == "requesting" else str(status)
            return [Ev(E.STATUS, text, {"status": status})]
        if sub == "thinking_tokens":
            return [Ev(E.THINKING, "", {"tokens": obj.get("estimated_tokens")})]
        if sub == "task_progress":
            tid = obj.get("tool_use_id")
            return [Ev(E.SUBAGENT_PROGRESS, shorten(obj.get("description", ""), 80), {"id": tid})]
        if sub == "task_notification":
            return self._end_subagent(obj.get("tool_use_id"), obj.get("status") or "completed")
        if sub == "permission_denied":
            # The event names the tool call but not who made it; the tool call does.
            tid = obj.get("tool_use_id")
            name, desc = self._tools.get(tid, ("?", "?"))
            parent = self._tool_parent.get(tid) or obj.get("parent_tool_use_id")
            return [Ev(E.PERMISSION_DENIED, f"denegado: {desc}", {"id": tid, "tool": name, "what": desc}, parent=parent)]
        if sub == "api_retry":
            attempt = obj.get("attempt")
            return [Ev(E.RETRY, f"reintento {attempt}: {obj.get('error', '')}", {
                "attempt": attempt, "error": obj.get("error"), "delay_ms": obj.get("retry_delay_ms"),
            })]
        if sub == "compact_boundary":
            return [Ev(E.STATUS, "contexto compactado", {"status": "compact"})]
        return []

    # -- model output ----------------------------------------------------

    def _on_stream_event(self, obj: dict) -> list[Ev]:
        inner = obj.get("event") or {}
        if inner.get("type") == "message_delta" and isinstance(inner.get("usage"), dict):
            # The closing event of a reply carries its final token count.
            return self._usage(obj.get("api_message_id") or "", inner["usage"], obj.get("parent_tool_use_id"))
        if inner.get("type") != "content_block_delta":
            return []
        delta = inner.get("delta") or {}
        if delta.get("type") == "text_delta" and delta.get("text"):
            return [Ev(E.TEXT_DELTA, "", {"text": delta["text"]}, parent=obj.get("parent_tool_use_id"))]
        return []

    def _on_assistant(self, obj: dict) -> list[Ev]:
        parent = obj.get("parent_tool_use_id")
        message = obj.get("message") or {}
        out: list[Ev] = []
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text" and block.get("text"):
                out.append(Ev(E.TEXT, shorten(block["text"], 100), {"text": block["text"]}, parent=parent))
            elif btype == "thinking":
                out.append(Ev(E.THINKING, "", {}, parent=parent))
            elif btype == "tool_use":
                out.extend(self._tool_use(block, parent))
        if isinstance(message.get("usage"), dict):
            out.extend(self._usage(message.get("id") or "", message["usage"], parent))
        return out

    def _usage(self, message_id: str, usage: dict, parent: str | None) -> list[Ev]:
        """Token usage of one API reply, as deltas.

        A reply is reported several times (once per content block and once when it closes), each
        time with its usage so far. Only what is new since the last report is passed on, so that
        whoever adds the deltas up gets the real total.
        """
        context = sum(int(usage.get(k) or 0) for k in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        produced = int(usage.get("output_tokens") or 0)
        before = self._counted.get(message_id)
        self._counted[message_id] = max(produced, before or 0)
        return [Ev(E.USAGE, "", {
            "context_tokens": context,
            "output_tokens": produced,
            "input_delta": context if before is None else 0,
            "output_delta": max(0, produced - (before or 0)),
        }, parent=parent)]

    def _tool_use(self, block: dict, parent: str | None) -> list[Ev]:
        tid = block.get("id") or ""
        name = block.get("name") or "?"
        tool_input = block.get("input") or {}
        desc = describe_tool(name, tool_input, self.cwd)
        self._tools[tid] = (name, desc)
        self._tool_parent[tid] = parent
        out = [Ev(E.TOOL_START, desc, {
            "id": tid, "name": name, "shell": is_shell_tool(name), "input": _trim(tool_input),
            **classify_tool(name, tool_input, self.cwd),
        }, parent=parent)]
        if is_subagent_tool(name):
            self._open_subagents.add(tid)
            out.append(Ev(E.SUBAGENT_START, desc, {
                "id": tid,
                "role": tool_input.get("subagent_type") or "subagente",
                "description": tool_input.get("description") or "",
                "model": tool_input.get("model"),
            }, parent=parent))
        return out

    def _on_user(self, obj: dict) -> list[Ev]:
        parent = obj.get("parent_tool_use_id")
        content = (obj.get("message") or {}).get("content")
        if not isinstance(content, list):
            return []
        out: list[Ev] = []
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            tid = block.get("tool_use_id") or ""
            name, desc = self._tools.get(tid, ("?", ""))
            is_error = bool(block.get("is_error"))
            out.append(Ev(E.TOOL_END, ("error: " if is_error else "") + desc, {
                "id": tid, "name": name, "is_error": is_error,
                "output": flatten_content(block.get("content")),
            }, parent=parent))
            if tid in self._open_subagents:
                out.extend(self._end_subagent(tid, "failed" if is_error else "completed"))
        return out

    def _end_subagent(self, tid: str | None, status: str) -> list[Ev]:
        if not tid or tid not in self._open_subagents:
            return []
        self._open_subagents.discard(tid)
        return [Ev(E.SUBAGENT_END, status, {"id": tid, "status": status})]

    # -- permissions asked to orq (--permission-prompt-tool stdio) --------

    def _on_control_request(self, obj: dict) -> list[Ev]:
        request = obj.get("request") or {}
        if request.get("subtype") != "can_use_tool":
            return []
        tool = str(request.get("tool_name") or "?")
        return [Ev(E.PERMISSION_ASK, f"pide permiso: {tool}",
                   {"request_id": obj.get("request_id"), "request": request, "tool": tool})]

    # -- accounting ------------------------------------------------------

    def _on_rate_limit_event(self, obj: dict) -> list[Ev]:
        info = obj.get("rate_limit_info") or {}
        status = info.get("status", "?")
        return [Ev(E.RATE_LIMIT, f"cuota: {status}", {"provider": "claude", "info": info})]

    def _on_result(self, obj: dict) -> list[Ev]:
        ok = not obj.get("is_error") and obj.get("subtype") == "success"
        origin = str((obj.get("origin") or {}).get("kind") or "") if isinstance(obj.get("origin"), dict) else ""
        total = float(obj.get("total_cost_usd") or 0.0)
        if (origin == TASK_NOTIFICATION and not obj.get("num_turns") and not obj.get("result")
                and total < self.cost_before):
            # On --resume, the notice of a background command left unfinished comes first, with no turn and
            # no API time (measured on 2.1.341): its total is where this process's counter starts, and it can
            # be below what orq saw the session cost before. The run's real result counts from there.
            self.cost_before = total
        usage = obj.get("usage") or {}
        window = 0
        for stats in (obj.get("modelUsage") or {}).values():
            if isinstance(stats, dict):
                window = max(window, int(stats.get("contextWindow") or 0))
        denials = [
            {"tool": d.get("tool_name"), "what": describe_tool(d.get("tool_name") or "?", d.get("tool_input"), self.cwd)}
            for d in obj.get("permission_denials") or [] if isinstance(d, dict)
        ]
        data = {
            "ok": ok,
            "subtype": obj.get("subtype"),
            "end_reason": obj.get("terminal_reason") or obj.get("subtype"),
            "text": obj.get("result") or "",
            "structured": obj.get("structured_output"),
            "session_id": obj.get("session_id"),
            "turns": int(obj.get("num_turns") or 0),
            "cost_usd": run_cost(total, self.cost_before),
            "cost_total_usd": total,
            "origin": origin,
            #: why the CLI did not even start the turn («resume_target_not_found»), "" when it did
            "startup_failure": str(obj.get("startup_failure_reason") or ""),
            "input_tokens": sum(int(usage.get(k) or 0) for k in (
                "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
            "output_tokens": int(usage.get("output_tokens") or 0),
            "thinking_tokens": int((usage.get("output_tokens_details") or {}).get("thinking_tokens") or 0),
            "cache_read_tokens": int(usage.get("cache_read_input_tokens") or 0),
            "context_window": window,
            "denials": denials,
            "duration_s": (obj.get("duration_ms") or 0) / 1000,
        }
        if ok:
            summary = f"turno terminado ({data['turns']} turnos, ${data['cost_usd']:.3f})"
        else:
            summary = f"terminó con error: {data['end_reason']}"
        return [Ev(E.RESULT, summary, data)]


def _trim(value: object, limit: int = 400) -> object:
    """Keep tool inputs small enough to log and to show."""
    if isinstance(value, dict):
        return {k: _trim(v, limit) for k, v in list(value.items())[:12]}
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + "…"
    if isinstance(value, list):
        return [_trim(v, limit) for v in value[:12]]
    return value
