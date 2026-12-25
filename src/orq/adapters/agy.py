"""Antigravity CLI in print mode with streaming JSON in both directions.

Shapes verified against agy 1.5.12; samples live in ``tests/fixtures``.

Two things agy does differently from Claude Code, both measured:
- it has no turn or budget caps, only ``--print-timeout``; orq enforces the rest;
- in print mode it writes files without asking, so a read-only reviewer must run
  on an exported snapshot, never on a live checkout.
"""

from __future__ import annotations

import json
import os
import shutil

from ..core import events as E
from ..core.catalog import agy_env, resolve_model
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
    is_shell_tool,
    is_subagent_tool,
)

from ..core.kit import agy_command_rule  # noqa: E402

# Per-session permission rules, never saved to the user's settings. Measured on agy 1.5.13:
# - in print mode agy runs shell commands and writes files without asking, also outside its folder,
#   and --sandbox does not stop it on Windows;
# - a deny rule with a wildcard, "command(*)" or "write_file(*)", does stop it;
# - deny wins over allow, and narrower patterns such as "command(git *)" did not match,
#   so commands can be all on or all off, nothing in between.
READONLY_SETTINGS = {"permissions": {"deny": ["command(*)", "write_file(*)"]}}
#: what closes, approves, integrates or deletes is the person's: an author or a reviewer never runs it
ORQ_DENY = [agy_command_rule(f"orq {command}*") for command in (*PERSON_ONLY, *AGENT_NEVER)]
# Since 1.5.20 a PreToolUse hook can refuse case by case: a reader with orq's read-only hook
# (core/agy_hook.install_reader) runs what only reads (dir, rg, git log...) like a Claude reviewer's Grep
# and Glob. The hook refuses everything else; these rules are a second line for what must never run.
READONLY_HOOK_SETTINGS = {"permissions": {"deny": ["write_file(*)", "edit_file(*)"] + [
    agy_command_rule(c) for c in ("git push*", "git commit*", "git reset*", "git checkout*", "rm *", "del *",
                                  "Remove-Item*", "curl*", "Invoke-WebRequest*", "npm*", "pip*", "uv *")] + ORQ_DENY}}
# Measured on agy 1.5.14 for an author in an orq worktree:
# - with --mode accept-edits every command needs an allow rule, and on Windows a command that runs in
#   PowerShell only matches a rule written exactly like it: "command(git *)" does not let `git status` run;
# - adding the main repository's git folder with --add-dir makes agy work inside that folder;
# - in its default Auto mode, with no --mode and no --add-dir, the agent ran git status, wrote a file,
#   git add and git commit, in the worktree; commands run in agy's terminal sandbox, and agy itself
#   reviews those that would leave it;
# - a deny rule did NOT stop `git push`: so pushing is blocked in git itself (core/runner.py), for
#   every author, and these rules are only a first line.
# Measured on agy 1.5.20: that was the syntax. "command(git push*)" and "command(git push)" stop
# nothing (the * is literal, there is no prefix match); "command(regex:^git push.*)" stops it, and wins over a
# PreToolUse hook that allows. So every narrow rule is written as a regex (core/kit.py agy_command_rule).

# Measured on agy 1.6.3, print mode, Gemini Neon: ``search_web`` runs for a reader with the settings above and
# without this rule; a ``search_web(*)`` deny does not stop it; ``read_url_content`` is not handed to the model.
# The rule is there for when agy does hand it over; it opens neither commands nor writes.
# What closes both tools for a reader whose ticket has no --web is orq's hook (core/agy_hook.decide_reader).
WEB_ALLOW = ("read_url(*)",)

AUTHOR_GIT_DENY = ("git push*", "git merge*", "git rebase*", "git reset --hard*")
MAESTRO_GIT_DENY = ("git push*", "git reset --hard*")
AUTHOR_DENY = [agy_command_rule(c) for c in AUTHOR_GIT_DENY] + ORQ_DENY
#: the Maestro must be able to run `orq`, so its commands cannot be closed; only file writes are
MAESTRO_SETTINGS = {"permissions": {"deny": ["write_file(*)"]}}
#: a Maestro whose tools orq gates through its PreToolUse hook (core/agy_hook.py): writes and commands are
#: asked to the person there; only what is never the Maestro's own stays closed here
MAESTRO_ASK_SETTINGS = {"permissions": {"deny": [agy_command_rule(c) for c in MAESTRO_GIT_DENY]}}


class AgyAdapter:
    engine = "agy"

    def executable(self) -> str | None:
        return shutil.which("agy")

    def environment(self, base: dict[str, str]) -> dict[str, str]:
        return agy_env(base)        # agy's own updater would flash a window: see core/catalog

    def build_argv(self, spec: RunSpec) -> list[str]:
        argv = [
            self.executable() or "agy",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--model", resolve_model("agy", spec.model, spec.effort),
        ]
        if spec.mode == MODE_AUTHOR:
            # Auto mode (agy's default): sandboxed commands run, the rest are reviewed by agy.
            from ..core.kit import command_rules
            allow = command_rules(spec.allowed_tools)
            deny = command_rules(spec.denied_tools) + [d for d in AUTHOR_DENY]
            argv += ["--settings", json.dumps({"permissions": {"allow": allow, "deny": list(dict.fromkeys(deny))}})]
        elif spec.mode == MODE_READONLY:
            closed = READONLY_HOOK_SETTINGS if spec.read_hook else READONLY_SETTINGS
            if spec.web_tools():
                closed = {"permissions": {"allow": list(WEB_ALLOW), **closed["permissions"]}}
            argv += ["--settings", json.dumps(closed)]
        elif spec.mode == MODE_MAESTRO:
            argv += ["--settings", json.dumps(MAESTRO_ASK_SETTINGS if spec.ask_host else MAESTRO_SETTINGS)]
        if spec.native_agent:
            argv += ["--agent", spec.native_agent]
        if spec.resume:
            argv += ["--conversation", spec.resume]
        if spec.timeout_s:
            argv += ["--print-timeout", f"{int(spec.timeout_s)}s"]
        if spec.json_schema:
            argv += ["--json-schema", json.dumps(spec.json_schema, ensure_ascii=False)]
        for extra in spec.add_dirs:
            argv += ["--add-dir", os.fspath(extra)]
        return argv

    def user_message(self, text: str) -> str:
        return json.dumps({"event": "user", "message": {"role": "user", "content": text}}, ensure_ascii=False)

    def parser(self, spec: RunSpec) -> "AgyParser":
        return AgyParser(spec)


def run_tokens(totals: tuple[int, ...], before: tuple[int, ...]) -> tuple[int, ...]:
    """What one run used, from the conversation's totals agy reports (read, written, read from cache, thinking)
    and what it had reported before.

    Totals below what was seen before are a conversation that started over: all of it is this run's."""
    before = tuple(before) + (0,) * (len(totals) - len(before))
    if all(t >= b for t, b in zip(totals, before)):
        return tuple(t - b for t, b in zip(totals, before))
    return tuple(totals)


class AgyParser:
    """Turns agy's ``stream-json`` lines into normalized events."""

    def __init__(self, spec: RunSpec) -> None:
        self.cwd = spec.cwd
        self.tokens_before = tuple(getattr(spec, "tokens_before", ()) or ())
        self._text: dict[int, str] = {}
        self._started: set[int] = set()
        self._names: dict[int, tuple[str, str]] = {}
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
        event = obj.get("event")
        if event == "init":
            return self._init(obj)
        if event == "step_update":
            return self._step(obj.get("step_update") or {})
        if event == "result":
            return self._result(obj.get("result") or {})
        self.unknown += 1
        return []

    def _init(self, obj: dict) -> list[Ev]:
        init = obj.get("init") or {}
        cid = obj.get("conversation_id")
        return [Ev(E.INIT, f"conversación {str(cid or '')[:8]}", {
            "session_id": cid,
            "model": init.get("model"),
            "permission_mode": init.get("permission_mode"),
            "cwd": init.get("cwd"),
            "tools": len(init.get("tools") or []),
        })]

    def _step(self, step: dict) -> list[Ev]:
        index = int(step.get("step_index") or 0)
        state = step.get("state")
        kind = step.get("step_type")
        out: list[Ev] = []
        if kind == "agent_response":
            delta = step.get("text_delta")
            if delta:
                self._text[index] = self._text.get(index, "") + delta
                out.append(Ev(E.TEXT_DELTA, "", {"text": delta}))
            if state == "DONE":
                text = self._text.pop(index, "").strip()
                if text:
                    out.append(Ev(E.TEXT, shorten(text, 100), {"text": text}))
                out.extend(self._usage(step.get("usage")))
        elif kind == "tool":
            info = step.get("tool_info") or {}
            name = step.get("tool_name") or info.get("name") or "?"
            tid = f"step-{index}"
            if state == "ACTIVE":
                if index not in self._started:
                    self._started.add(index)
                    params = info.get("parameters") or {}
                    desc = describe_tool(name, params, self.cwd)
                    self._names[index] = (name, desc)
                    out.append(Ev(E.TOOL_START, desc, {
                        "id": tid, "name": name, "shell": is_shell_tool(name), "input": params,
                        **classify_tool(name, params, self.cwd),
                    }))
                    if is_subagent_tool(name):
                        out.append(Ev(E.SUBAGENT_START, desc, {
                            "id": tid, "role": params.get("SubagentName") or params.get("name") or "subagente",
                            "description": shorten(params.get("Task") or params.get("description") or "", 80),
                        }))
            else:
                name, desc = self._names.pop(index, (name, describe_tool(name, info.get("parameters") or {}, self.cwd)))
                self._started.discard(index)
                is_error = state != "DONE" or bool(info.get("error"))
                out.append(Ev(E.TOOL_END, ("error: " if is_error else "") + desc, {
                    "id": tid, "name": name, "is_error": is_error,
                    "output": shorten(info.get("output") or info.get("error") or "", 240),
                }))
                if is_subagent_tool(name):
                    out.append(Ev(E.SUBAGENT_END, "completed", {"id": tid, "status": "failed" if is_error else "completed"}))
        elif kind in ("user_input", "system_message"):
            pass
        elif kind:
            if state == "ACTIVE" and index not in self._started:
                self._started.add(index)
                out.append(Ev(E.STATUS, str(kind), {"status": kind}))
            elif state != "ACTIVE":
                self._started.discard(index)
        return out

    def _usage(self, usage: object) -> list[Ev]:
        if not isinstance(usage, dict):
            return []
        read, produced = int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
        # agy reports each model call once, so the whole figure is new.
        return [Ev(E.USAGE, "", {
            "context_tokens": read, "output_tokens": produced, "input_delta": read, "output_delta": produced,
        })]

    def _result(self, result: dict) -> list[Ev]:
        status = result.get("status")
        ok = status == "SUCCESS"
        usage = result.get("usage") or {}
        totals = tuple(int(usage.get(key) or 0) for key in ("input_tokens", "output_tokens", "cache_read_tokens",
                                                             "thinking_tokens"))
        read, written, cached, thought = run_tokens(totals, self.tokens_before)
        data = {
            "ok": ok,
            "subtype": status,
            "end_reason": status,
            "text": (result.get("response") or "").strip(),
            "structured": result.get("structured_output"),
            "session_id": result.get("conversation_id"),
            "turns": int(result.get("num_turns") or 0),
            "cost_usd": 0.0,   # agy reports tokens, never money
            # the conversation's totals, and this run's share of them (see RunSpec.tokens_before)
            "input_tokens": read,
            "output_tokens": written,
            "thinking_tokens": thought,
            "cache_read_tokens": cached,
            # agy's input_tokens leaves out what it read from cache (most of what an agent reads comes from it),
            # unlike Claude's, which includes it
            "input_total": totals[0], "output_total": totals[1], "cache_total": totals[2], "thinking_total": totals[3],
            "context_window": 0,
            "denials": [],
            "duration_s": float(result.get("duration_seconds") or 0.0),
            "error": result.get("error") or "",
        }
        summary = f"turno terminado ({data['turns']} turnos)" if ok else f"terminó con error: {status}"
        return [Ev(E.RESULT, summary, data)]
