"""Local models served by Ollama, driven through Claude Code.

Ollama speaks the Anthropic API, so the unmodified ``claude`` binary can run a local model as
its brain: the model gets Claude Code's tools (read, edit, search, shell) and orq gets the same
event stream it already understands. Nothing leaves the machine and nothing is billed.

With Ollama 0.40 and ``qwen3.8:27b``, a 24 GB card is enough (an orientative figure): the model loads fully on the GPU
with a 32k context, uses tools correctly, and Claude Code's bare mode keeps the fixed prompt
under a thousand tokens. Bare mode also means no project hooks, plugins or CLAUDE.md are loaded:
what the agent must know has to be in its brief.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request

from ..core.events import Ev
from .base import MODE_MAESTRO, MODE_READONLY, READ_TOOLS, WRITE_TOOLS, RunSpec
from .claude import _SCRUB, LOCK_RUN, MAESTRO_ALLOWED, ClaudeAdapter, ClaudeParser, refuse_settings, unasked_rules

DEFAULT_URL = "http://localhost:11434"
#: a local model has a small window and no use for subagents: the Maestro gets the plain list
LOCAL_MAESTRO_TOOLS = ("Read", "Grep", "Glob", "Bash", "PowerShell")

#: how a model that orq derived to carry a larger context is named: ``qwen3.8:27b-orq64k``
_DERIVED = re.compile(r"-orq(\d+)k$")

_context_cache: dict[str, int] = {}
_context_missed: dict[str, float] = {}
_derived_ready: set[str] = set()


def server_url() -> str:
    """Where Ollama listens. ``OLLAMA_HOST`` may be a bare host:port."""
    host = os.environ.get("ORQ_OLLAMA_URL") or os.environ.get("OLLAMA_HOST") or DEFAULT_URL
    if "://" not in host:
        host = "http://" + host
    return host.rstrip("/").replace("://0.0.0.0", "://localhost")


def get_json(path: str, timeout: float = 2.0, payload: dict | None = None) -> dict | None:
    """A small request to the local server. ``None`` when it does not answer."""
    try:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(server_url() + path, data=data,
                                         headers={"Content-Type": "application/json"} if data else {})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return None


def loaded_context(model: str) -> int:
    """Context size the server gave the model when it loaded it, or 0 when unknown."""
    if model not in _context_cache:
        # Asked on the path that reads an agent's output: a server that is not answering must not
        # be asked again on every line.
        if time.monotonic() - _context_missed.get(model, -1e9) < 20:
            return 0
        for entry in (get_json("/api/ps", timeout=0.8) or {}).get("models") or []:
            if entry.get("name") == model and entry.get("context_length"):
                _context_cache[model] = int(entry["context_length"])
        if model not in _context_cache:
            _context_missed[model] = time.monotonic()
    return _context_cache.get(model, 0)


def is_derived(name: str) -> bool:
    return bool(_DERIVED.search(name))


def derived_name(model: str, context: int) -> str:
    """Name of the copy of ``model`` that loads with ``context`` tokens of window."""
    return f"{_DERIVED.sub('', model)}-orq{max(1, round(context / 1024))}k"


def ensure_context(model: str, context: int | None) -> tuple[str, str]:
    """Name to ask the server for so that ``model`` loads with ``context`` tokens, and a note if it could not.

    Ollama picks the window from the graphics card's memory (32k on 24 GB) and offers no way to
    ask for another one per request through the Anthropic protocol. A derived model does it: the
    same weights, shared on disk, with ``num_ctx`` set. It is created once and reused.
    """
    if not context or is_derived(model):
        return model, ""
    name = derived_name(model, context)
    if name in _derived_ready:
        return name, ""
    installed = {m.get("name") for m in (get_json("/api/tags", timeout=3) or {}).get("models") or []}
    if not installed:
        return model, "el servidor local no responde; el modelo se carga con su contexto por defecto"
    if name not in installed:
        made = get_json("/api/create", timeout=120, payload={
            "model": name, "from": model, "parameters": {"num_ctx": int(context)}, "stream": False})
        if not made or made.get("status") != "success":
            return model, (f"no se pudo preparar {name} ({(made or {}).get('error') or 'sin respuesta'}); "
                           f"{model} se carga con su contexto por defecto")
    _derived_ready.add(name)
    return name, ""


class OllamaAdapter(ClaudeAdapter):
    engine = "ollama"

    def environment(self, base: dict[str, str]) -> dict[str, str]:
        env = dict(base)
        for key in _SCRUB:
            env.pop(key, None)
        env["ANTHROPIC_BASE_URL"] = server_url()
        # Bare mode only accepts a key, and the local server accepts any.
        env["ANTHROPIC_API_KEY"] = "ollama"
        env["ANTHROPIC_AUTH_TOKEN"] = "ollama"
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        return env

    def build_argv(self, spec: RunSpec) -> list[str]:
        argv = [
            self.executable() or "claude", "-p", "--bare",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--permission-prompts", "none",
            "--model", spec.served_model or spec.model,
            "-n", spec.display_name(),
        ]
        if spec.effort:
            argv += ["--effort", spec.effort]
        if spec.resume:
            argv += ["--resume", spec.resume]
        elif spec.session_id:
            argv += ["--session-id", spec.session_id]

        # Every tool definition is prompt the model must read on each call, and a local model has a
        # small context: each role gets only the tools it can use, whatever the profile allows others.
        if spec.mode == MODE_READONLY:
            argv += ["--permission-mode", "dontAsk", "--tools", ",".join(READ_TOOLS)]
            if spec.allowed_tools:
                argv += ["--allowedTools", *spec.allowed_tools]
        elif spec.mode == MODE_MAESTRO:
            argv += ["--permission-mode", "dontAsk", "--tools", ",".join(LOCAL_MAESTRO_TOOLS)]
            argv += ["--allowedTools", *unasked_rules([*MAESTRO_ALLOWED, *spec.allowed_tools]), "--disallowedTools", *LOCK_RUN]
            argv += refuse_settings([*MAESTRO_ALLOWED, *spec.allowed_tools])
        else:
            argv += ["--permission-mode", "acceptEdits", "--tools", ",".join(WRITE_TOOLS)]
            if spec.allowed_tools:
                argv += ["--allowedTools", *unasked_rules(spec.allowed_tools)]
            argv += refuse_settings(spec.allowed_tools)             # nobody answers here: what writes a file is refused

        if spec.max_turns:
            argv += ["--max-turns", str(spec.max_turns)]
        if spec.json_schema:
            argv += ["--json-schema", json.dumps(spec.json_schema, ensure_ascii=False)]
        if spec.system_append:
            argv += ["--append-system-prompt", spec.system_append]
        for extra in spec.add_dirs:
            argv += ["--add-dir", os.fspath(extra)]
        return argv

    def parser(self, spec: RunSpec) -> "OllamaParser":
        return OllamaParser(spec)


class OllamaParser(ClaudeParser):
    """Claude Code's stream, corrected for a model that is neither Anthropic's nor billed."""

    def __init__(self, spec: RunSpec) -> None:
        super().__init__(spec)
        self.model = spec.served_model or spec.model

    def _usage(self, message_id: str, usage: dict, parent: str | None) -> list[Ev]:
        events = super()._usage(message_id, usage, parent)
        # Nothing compacts a local model's conversation, so its window has to be known while the
        # turn is still running, not only when it ends.
        window = loaded_context(self.model)
        if window:
            for ev in events:
                ev.data["context_window"] = window
        return events

    def _on_result(self, obj: dict) -> list[Ev]:
        events = super()._on_result(obj)
        for ev in events:
            # Claude Code prices an unknown model at a list rate and assumes a huge context.
            ev.data["cost_usd"] = 0.0
            ev.data["context_window"] = loaded_context(self.model)
            if ev.data.get("ok"):
                ev.summary = f"turno terminado ({ev.data.get('turns', 0)} turnos, local)"
        return events
