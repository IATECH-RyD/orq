"""OpenAI Codex CLI (``codex exec``): one turn per process, events as JSON lines.

Built against codex-cli 0.171.0 (``codex exec --help``): ``--json`` prints one event per line;
``-s read-only|workspace-write`` picks the sandbox; ``-a never`` never stops to ask (a failed command
goes back to the model); ``--add-dir`` adds writable folders; ``--output-schema <file>`` shapes the final
answer; ``codex exec resume <id>`` continues a session. The prompt is read from stdin when it is ``-``,
and the run starts when stdin closes, so the adapter asks the runner to close it after the first message.

Events (OpenAI's documentation for non-interactive mode): ``thread.started`` (``thread_id``, the id to
resume), ``turn.started``, ``item.started`` / ``item.updated`` / ``item.completed`` (an ``item`` with an
``id`` and a ``type``: ``agent_message``, ``reasoning``, ``command_execution``, ``file_change``,
``mcp_tool_call``, ``web_search``, ``todo_list``, ``error``), ``turn.completed`` (``usage``) and
``turn.failed`` / ``error``. Unknown fields are ignored, so a newer CLI degrades to fewer details.

Sign-in is the person's ChatGPT account (``codex login``), like Claude's subscription: an API key in the
environment is removed unless ``ORQ_USE_API_KEY=1``.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from .. import paths
from ..core import events as E
from ..core.events import Ev, shorten
from .base import MODE_AUTHOR, MODE_MAESTRO, MODE_READONLY, RunSpec


class CodexAdapter:
    engine = "codex"
    #: the prompt goes through stdin, and Codex starts working when stdin closes
    closes_input_after_prompt = True

    def executable(self) -> str | None:
        return shutil.which("codex")

    def command(self) -> list[str]:
        """How to start Codex. npm installs a ``codex.cmd`` shim on Windows; a .cmd goes through cmd.exe,
        which mangles the quotes of ``-c key="value"``, so the shim's own target is run instead:
        ``node <package>/bin/codex.js``."""
        found = self.executable()
        if found and found.lower().endswith((".cmd", ".bat")):
            script = Path(found).parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
            node = shutil.which("node")
            if script.is_file() and node:
                return [node, os.fspath(script)]
        return [found or "codex"]

    def login_argv(self, env: dict[str, str]) -> list[str] | None:
        """The command that says whether Codex has a session, without touching the network. None when its answer
        would not mean much: an API key left in the environment (ORQ_USE_API_KEY=1) works without a session."""
        if env.get("CODEX_API_KEY") or env.get("OPENAI_API_KEY"):
            return None
        return [*self.command(), "login", "status"]

    @staticmethod
    def signed_in(code: int, said: str) -> bool | None:
        """What ``codex login status`` answered: True, False, or None when it said something else."""
        if code == 0:
            return True
        return False if "not logged in" in said.lower() else None

    def environment(self, base: dict[str, str]) -> dict[str, str]:
        env = dict(base)
        if env.get("ORQ_USE_API_KEY") != "1":
            env.pop("OPENAI_API_KEY", None)
            env.pop("CODEX_API_KEY", None)
        return env

    def build_argv(self, spec: RunSpec) -> list[str]:
        if spec.mode == MODE_MAESTRO:
            raise ValueError("Codex todavía no puede ser Maestro en orq (una conversación necesita un proceso que siga abierto)")
        settings = ["-c", f'approval_policy="never"',
                    "-c", f'sandbox_mode="{"read-only" if spec.mode == MODE_READONLY else "workspace-write"}"']
        if spec.effort:
            settings += ["-c", f'model_reasoning_effort="{_effort(spec.effort)}"']
        if spec.model and spec.model not in ("default", "codex"):
            settings += ["-c", f'model="{spec.model}"']
        argv = [*self.command(), "exec"]
        if spec.resume:
            argv += ["resume"]
        argv += ["--json", "--color", "never", "--skip-git-repo-check", *settings]
        if not spec.resume:
            argv += ["-C", os.fspath(spec.cwd)]
            if spec.mode == MODE_AUTHOR:
                for extra in spec.add_dirs:
                    argv += ["--add-dir", os.fspath(extra)]
            if spec.json_schema:
                argv += ["--output-schema", os.fspath(_schema_file(spec))]
        if spec.resume:
            argv += [spec.resume]
        argv += ["-"]
        return argv

    def user_message(self, text: str) -> str:
        return text

    def parser(self, spec: RunSpec) -> "CodexParser":
        return CodexParser(spec)


def _effort(effort: str) -> str:
    # Codex takes minimal, low, medium, high and xhigh; orq's "max" is the highest it has
    return {"max": "xhigh"}.get(effort, effort)


def _schema_file(spec: RunSpec) -> Path:
    folder = paths.data_dir() / "tmp"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{spec.agent_id}-esquema.json"
    path.write_text(json.dumps(spec.json_schema, ensure_ascii=False), encoding="utf-8")
    return path


class CodexParser:
    """Turns ``codex exec --json`` lines into normalized events."""

    def __init__(self, spec: RunSpec) -> None:
        self.spec = spec
        self.thread: str | None = spec.resume
        self.last_text = ""
        self.tools: dict[str, str] = {}
        self.turns = 0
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
        kind = obj.get("type") or obj.get("event") or ""
        if kind in ("thread.started", "session.created", "session.started"):
            self.thread = obj.get("thread_id") or obj.get("session_id") or obj.get("id") or self.thread
            return [Ev(E.INIT, f"sesión {str(self.thread or '')[:8]}", {
                "session_id": self.thread, "model": self.spec.model, "permission_mode": self.spec.mode,
            })]
        if kind == "turn.started":
            self.turns += 1
            return []
        if kind in ("item.started", "item.updated", "item.completed"):
            return self._item(obj.get("item") or {}, kind.split(".")[1])
        if kind == "turn.completed":
            return self._done(obj.get("usage") or {}, ok=True)
        if kind == "turn.failed":
            error = obj.get("error") or {}
            return self._done({}, ok=False, error=str(error.get("message") if isinstance(error, dict) else error))
        if kind == "error":
            message = obj.get("message") or obj.get("error") or line
            return [Ev(E.ERROR, shorten(str(message), 200), {"text": str(message)})]
        self.unknown += 1
        return []

    def _item(self, item: dict, phase: str) -> list[Ev]:
        kind = item.get("type") or item.get("item_type") or ""
        iid = str(item.get("id") or "")
        if kind == "agent_message":
            if phase != "completed":
                return []
            text = str(item.get("text") or "").strip()
            if text:
                self.last_text = text
                return [Ev(E.TEXT, shorten(text, 100), {"text": text})]
            return []
        if kind == "reasoning":
            return [Ev(E.THINKING, "", {})] if phase == "completed" else []
        if kind == "command_execution":
            command = str(item.get("command") or "")
            desc = shorten(command, 80)
            if phase == "started":
                self.tools[iid] = desc
                return [Ev(E.TOOL_START, desc, {"id": iid, "name": "Bash", "shell": True, "input": {"command": command}})]
            if phase == "completed":
                code = item.get("exit_code")
                failed = item.get("status") in ("failed", "declined") or (code not in (None, 0))
                self.tools.pop(iid, None)
                out = [Ev(E.TOOL_END, ("error: " if failed else "") + desc, {
                    "id": iid, "name": "Bash", "is_error": failed,
                    "output": shorten(str(item.get("aggregated_output") or ""), 240)})]
                if item.get("status") == "declined":
                    out.append(Ev(E.PERMISSION_DENIED, desc, {"tool": "Bash", "input": command, "id": iid}))
                return out
            return []
        if kind == "file_change":
            if phase != "completed":
                return []
            changes = item.get("changes") or []
            files = ", ".join(str(c.get("path", "")) for c in changes if isinstance(c, dict))[:120]
            desc = f"edita {files}" if files else "edita archivos"
            failed = item.get("status") == "failed"
            return [Ev(E.TOOL_START, desc, {"id": iid, "name": "Edit", "shell": False, "input": {"changes": changes}}),
                    Ev(E.TOOL_END, ("error: " if failed else "") + desc, {"id": iid, "name": "Edit", "is_error": failed, "output": ""})]
        if kind in ("mcp_tool_call", "web_search"):
            name = f"{item.get('server', '')}:{item.get('tool', '')}" if kind == "mcp_tool_call" else "WebSearch"
            desc = shorten(str(item.get("query") or name), 80)
            if phase == "started":
                return [Ev(E.TOOL_START, desc, {"id": iid, "name": name, "shell": False, "input": {}})]
            if phase == "completed":
                failed = item.get("status") == "failed"
                return [Ev(E.TOOL_END, ("error: " if failed else "") + desc, {"id": iid, "name": name, "is_error": failed, "output": ""})]
            return []
        if kind == "error":
            message = str(item.get("message") or "")
            return [Ev(E.ERROR, shorten(message, 200), {"text": message})]
        return []

    def _done(self, usage: dict, ok: bool, error: str = "") -> list[Ev]:
        read = int(usage.get("input_tokens") or 0)
        cached = int(usage.get("cached_input_tokens") or 0)
        produced = int(usage.get("output_tokens") or 0)
        thinking = int(usage.get("reasoning_output_tokens") or 0)
        structured = None
        if ok and self.spec.json_schema and self.last_text:
            try:
                structured = json.loads(self.last_text)
            except ValueError:
                structured = None
        out = []
        if read or produced:
            out.append(Ev(E.USAGE, "", {"context_tokens": read, "output_tokens": produced,
                                        "input_delta": read, "output_delta": produced}))
        data = {
            "ok": ok, "subtype": "success" if ok else "error", "end_reason": "success" if ok else "error",
            "text": self.last_text, "structured": structured, "session_id": self.thread,
            "turns": max(self.turns, 1), "cost_usd": 0.0,        # ChatGPT sign-in: no per-call price
            "input_tokens": read, "output_tokens": produced, "thinking_tokens": thinking,
            "cache_read_tokens": cached, "context_window": 0, "denials": [], "duration_s": 0.0, "error": error,
        }
        out.append(Ev(E.RESULT, "turno terminado" if ok else f"terminó con error: {shorten(error, 120)}", data))
        return out
