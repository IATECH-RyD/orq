"""What an adapter must provide, and helpers both adapters share."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..core.events import Ev, shorten
from ..core.labs import lab_of

#: how much freedom a run gets
MODE_AUTHOR = "author"        # may edit files in its working folder
MODE_READONLY = "readonly"    # may only read
MODE_MAESTRO = "maestro"      # reads the project and drives orq; never edits

#: ``orq`` subcommands that close, approve, integrate or delete: the person's. Every engine is told that an
#: agent working a ticket never runs them, and ``orq`` itself refuses them from one (core.caller)
#: ``orq`` subcommands the Maestro may run but an author or a reviewer never: closing a read-only ticket whose
#: report is enough, with the autopilot on (core/autopilot.py ``may_accept``). They go into PERSON_ONLY so that
#: every engine's deny rules for agents (built from it) close them too; ``cli._person_only`` lets the Maestro by.
#: Raising a ticket's budget too, within its ceiling and with a reason (core/presupuesto.py), and moving a ticket
#: to another engine (core/reassign.py), and repeating only a ticket's gates without its author (core/compuertas.py)
#: Publishing an artefact for the person (core/artefactos.py): an agent's things go to its ticket's attachments
MAESTRO_ONLY = ("ticket aceptar", "ticket budget", "ticket reasignar", "artefacto add", "ticket compuertas")

PERSON_ONLY = ("ticket approve", "ticket close", "ticket cancel", "ticket integrate", "worktree remove",
               "worktree prune", "decision answer", "rc",
               # switching the autopilot on would widen an agent's own permissions (core/autopilot.py)
               "piloto",
               # what was left for the person to read is the person's to take away (core/artefactos.py)
               "artefacto quitar", *MAESTRO_ONLY)

#: ``orq`` subcommands an agent of a ticket never runs, but that are not in PERSON_ONLY because the Maestro and the
#: person run some of them (core/caller.py ``pendientes_refusal``): the list of what the person has to do.
#: ``ticket alcance``, ``ticket criterios``, ``ticket despues``, ``ticket tiempo`` and ``publicar`` too: ``orq`` tells
#: who calls by ORQ_MODE and the folder, which an agent can change, so the engines' rules close them as well. The same for reinstalling orq
#: (``self-update``, and ``update``, which replaces only its package), answering a permission, setting a finding aside,
#: and ``perfil`` and ``rsi`` whole: no agent is told to read them, and a rule by prefix that closed only what changes
#: something would let ``orq perfil -C . cambiar`` by. (``permiso agy-hook`` stays open: agy itself calls it.)
AGENT_NEVER = ("pendientes", "ticket alcance", "ticket criterios", "ticket despues", "ticket tiempo", "publicar",
               "self-update", "update", "perfil", "permiso answer", "ticket resolve", "rsi")

#: the lock of the phone connected over adb. An author that may have to wait for it runs ``orq telefono``
#: (core/telefono.py) without asking: which tickets declared it, ``orq telefono`` itself looks at
PHONE_LOCK = "phone"
PHONE_RULES = ("Bash(orq telefono*)", "PowerShell(orq telefono*)")

#: built-in tools by what the agent is for (names as Claude Code spells them)
READ_TOOLS = ("Read", "Grep", "Glob")
#: what a research ticket created with ``--web`` adds to its reader: searching and opening pages, by engine and as
#: each one names them. An engine that is not here has none that orq knows how to give: ``orq ticket new`` says so.
#: agy 1.6.3 lists ``read_url_content`` when it starts but does not hand it to Gemini Neon in print mode (measured:
#: only ``search_web``), so what is said of agy never promises that it opens pages
WEB_TOOLS = {"claude": ("WebSearch", "WebFetch"), "agy": ("search_web", "read_url_content")}
WRITE_TOOLS = ("Read", "Edit", "Write", "Grep", "Glob", "Bash", "PowerShell")
#: the Maestro may hand a search to a native subagent so the reading does not fill its own context
MAESTRO_TOOLS = ("Read", "Grep", "Glob", "Bash", "PowerShell", "Task", "TaskStop")
#: a Maestro whose permissions orq answers has the tools of a Claude Code session; what its rules do not
#: allow, orq asks the person (core/permissions.py)
MAESTRO_FULL_TOOLS = (*MAESTRO_TOOLS, "Edit", "Write", "WebFetch", "WebSearch", "TodoWrite")


@dataclass
class RunSpec:
    """Everything needed to launch one agent process."""

    agent_id: str
    engine: str
    model: str
    cwd: Path
    effort: str | None = None
    role: str = "agente"
    mode: str = MODE_AUTHOR
    ticket_id: str | None = None
    native_agent: str | None = None
    #: resume this session/conversation instead of starting a new one
    resume: str | None = None
    #: what the resumed session had already cost: Claude reports the whole session's total on every
    #: result (measured on 2.1.333), so this run's cost is that total minus this
    #: (filled by ``Hub.spawn``)
    cost_before: float = 0.0
    #: tokens read, written, read from cache and spent thinking that the resumed conversation had already
    #: reported: agy's ``usage`` counts the whole conversation across ``--resume`` (each turn reports what all
    #: the turns before it read, plus its own), so this run's are its totals minus these (filled by ``Hub.spawn``)
    tokens_before: tuple[int, ...] = ()
    #: id to give a new session (Claude only), so it is known before the first event
    session_id: str | None = None
    system_append: str | None = None
    json_schema: dict | None = None
    max_turns: int | None = None
    max_budget_usd: float | None = None
    timeout_s: float | None = None
    #: extra tool permissions in Claude Code's syntax (``Bash(git status*)``); other engines translate them
    allowed_tools: list[str] = field(default_factory=list)
    #: commands the agent must never run, same syntax
    denied_tools: list[str] = field(default_factory=list)
    add_dirs: list[Path] = field(default_factory=list)
    #: keep the process alive after a turn ends, for conversations
    keep_open: bool = False
    #: an agy reader whose commands orq's hook filters to read-only ones (core/agy_hook.install_reader):
    #: its settings then do not close every command
    read_hook: bool = False
    #: what its rules do not allow is asked to orq mid-turn (core/permissions.py) instead of being denied;
    #: only engines that can hand a permission prompt to their host (Claude Code)
    ask_host: bool = False
    #: the project's autopilot (core/autopilot.py): an author works in its engine's automatic mode
    autopilot: bool = False
    #: built-in tools to add to the short list this kind of agent gets
    extra_tools: list[str] = field(default_factory=list)
    #: a reader that may also search the web and open pages (``orq ticket new --web``); nothing in any other mode
    web: bool = False
    #: offer every built-in tool of the CLI instead of the short list (never for an agent that only reads)
    all_tools: bool = False
    #: MCP servers to load: "none", "project" (the working folder's .mcp.json) or "all" (the user's own too)
    mcp: str = "none"
    #: name the engine knows the model by when it differs from ``model``: a local model loaded with
    #: a larger context is a derived model with its own name
    served_model: str | None = None

    def __post_init__(self) -> None:
        # ``lock_names``: only the run of a ticket has it (core/runner.py ``TicketSpec``)
        names = {str(name).strip().lower() for name in getattr(self, "lock_names", None) or []}
        if self.mode == MODE_AUTHOR and self.ticket_id and PHONE_LOCK in names:
            self.allowed_tools = list(dict.fromkeys([*self.allowed_tools, *PHONE_RULES]))

    @property
    def lab(self) -> str:
        return lab_of(self.model)

    def web_tools(self) -> list[str]:
        """The engine's tools for the web, only for a reader whose ticket carries it."""
        return list(WEB_TOOLS.get(self.engine, ())) if self.web and self.mode == MODE_READONLY else []

    def tools(self) -> list[str] | None:
        """Built-in tools for this run, or ``None`` for everything the CLI has.

        An agent sees only what its job needs. Every tool definition is prompt it rereads on each
        call (the full set costs about 17 000 tokens on Claude Code 2.1), and several of the tools
        left out, such as creating worktrees, scheduling jobs or launching agent workflows, would
        let it act behind the orchestrator's back.
        """
        if self.mode == MODE_READONLY:
            return [*READ_TOOLS, *self.web_tools()]
        if self.all_tools:
            return None
        if self.mode == MODE_MAESTRO:
            base = MAESTRO_FULL_TOOLS if self.ask_host else MAESTRO_TOOLS
        else:
            base = WRITE_TOOLS
        return list(dict.fromkeys([*base, *self.extra_tools]))

    def display_name(self) -> str:
        return f"{self.ticket_id}/{self.role}" if self.ticket_id else self.role


class Parser(Protocol):
    def feed(self, line: str) -> list[Ev]: ...


class Adapter(Protocol):
    engine: str

    def executable(self) -> str | None: ...
    def build_argv(self, spec: RunSpec) -> list[str]: ...
    def environment(self, base: dict[str, str]) -> dict[str, str]: ...
    def user_message(self, text: str) -> str: ...
    def parser(self, spec: RunSpec) -> Parser: ...


# -- one-line descriptions of tool calls ---------------------------------

_READ = {"read", "read_file", "view_file", "view_file_outline", "view_code_item", "notebookread"}
_EDIT = {
    "edit", "write", "multiedit", "notebookedit", "notebook_edit",
    "write_file", "write_to_file", "replace_file_content", "multi_replace_file_content", "sed_file",
}
_SHELL = {"bash", "powershell", "run_command", "command_status", "send_command_input"}
_SEARCH = {"grep", "grep_search", "glob", "find_by_name", "list_dir", "ls"}
_SUBAGENT = {"agent", "task", "invoke_subagent", "browser_subagent"}

_PATH_KEYS = ("file_path", "path", "Path", "AbsolutePath", "TargetFile", "notebook_path", "DirectoryPath", "SearchDirectory")
_CMD_KEYS = ("command", "CommandLine", "Command", "Input")
_PATTERN_KEYS = ("pattern", "Query", "Pattern", "query")


def is_shell_tool(name: str) -> bool:
    return name.lower() in _SHELL


def is_subagent_tool(name: str) -> bool:
    return name.lower() in _SUBAGENT


def rel_path(path: object, cwd: Path | None) -> str:
    """Path relative to the working folder when it is inside it; short otherwise."""
    text = str(path)
    if cwd is not None:
        try:
            return Path(os.path.relpath(text, cwd)).as_posix() if _inside(text, cwd) else _tail(text)
        except ValueError:
            pass
    return _tail(text)


def _inside(path: str, cwd: Path) -> bool:
    try:
        a = os.path.normcase(os.path.abspath(path))
        b = os.path.normcase(os.path.abspath(str(cwd)))
        return a == b or a.startswith(b.rstrip("\\/") + os.sep)
    except (OSError, ValueError):
        return False


def _tail(path: str, parts: int = 3) -> str:
    pieces = path.replace("\\", "/").split("/")
    return "/".join(pieces[-parts:]) if len(pieces) > parts else "/".join(pieces)


def _first(d: dict, keys: tuple[str, ...]) -> object | None:
    for key in keys:
        if key in d and d[key] not in (None, ""):
            return d[key]
    return None


def describe_tool(name: str, tool_input: object, cwd: Path | None = None) -> str:
    """What a tool call is doing, in one line, built by rule (no model involved)."""
    args = tool_input if isinstance(tool_input, dict) else {}
    low = name.lower()
    path = _first(args, _PATH_KEYS)
    if low in _READ:
        return f"Read {rel_path(path, cwd)}" if path else "Read"
    if low in _EDIT:
        verb = "Write" if low in {"write", "write_file", "write_to_file"} else "Edit"
        return f"{verb} {rel_path(path, cwd)}" if path else verb
    if low in _SHELL:
        cmd = _first(args, _CMD_KEYS)
        label = "Bash" if low == "bash" else ("PowerShell" if low == "powershell" else "Cmd")
        return f"{label}: {shorten(cmd, 70)}" if cmd else label
    if low in _SEARCH:
        pattern = _first(args, _PATTERN_KEYS)
        where = f" en {rel_path(path, cwd)}" if path else ""
        verb = {"grep_search": "Grep", "find_by_name": "Glob", "list_dir": "Ls"}.get(low, name)
        return f'{verb} "{shorten(pattern, 40)}"{where}' if pattern else f"{verb}{where}"
    if low in _SUBAGENT:
        kind = args.get("subagent_type") or args.get("SubagentName") or args.get("name") or ""
        desc = args.get("description") or args.get("Task") or args.get("prompt") or ""
        return shorten(f"Subagente {kind}: {desc}".rstrip(": "), 80)
    if low == "skill":
        return f"Skill /{args.get('skill', '?')}"
    if low in {"webfetch", "read_url_content"}:
        return f"Web {shorten(args.get('url') or args.get('Url') or '', 60)}"
    if low in {"websearch", "search_web"}:
        return f'Buscar "{shorten(args.get("query") or args.get("Query") or "", 50)}"'
    if low.startswith("mcp__"):
        parts = name.split("__")
        return f"MCP {'.'.join(parts[1:])}"
    for value in args.values():
        if isinstance(value, (str, int, float)) and str(value):
            return f"{name} {shorten(value, 60)}"
    return name


_SKILL_FILE = re.compile(r"(?:^|/)skills/([^/]+)/SKILL\.md$", re.IGNORECASE)


def classify_tool(name: str, tool_input: object, cwd: Path | None = None) -> dict:
    """What a tool call touches: a file it reads or writes, a skill it loads.

    The interface keeps these per agent, so "which files is it using" and "which skill is it
    following" can be answered without reading its whole log.
    """
    args = tool_input if isinstance(tool_input, dict) else {}
    low = name.lower()
    path = _first(args, _PATH_KEYS)
    if low == "skill":
        return {"op": "skill", "skill": str(args.get("skill") or "?").lstrip("/")}
    if low in _READ and path:
        out = {"op": "read", "file": rel_path(path, cwd)}
        # Reading a skill's manual is how an agent "uses" it when no skill tool is involved.
        found = _SKILL_FILE.search(str(path).replace("\\", "/"))
        if found:
            out["skill"] = found.group(1)
        return out
    if low in _EDIT and path:
        return {"op": "write", "file": rel_path(path, cwd)}
    if low in _SHELL:
        return {"op": "shell"}
    if low in _SEARCH:
        return {"op": "search"}
    if low in _SUBAGENT:
        return {"op": "subagent"}
    return {"op": "other"}


def flatten_content(content: object, limit: int = 240) -> str:
    """Text of a tool result, whatever shape the CLI gave it."""
    if content is None:
        return ""
    if isinstance(content, str):
        return shorten(content, limit)
    if isinstance(content, list):
        texts = []
        for block in content:
            if isinstance(block, dict):
                texts.append(str(block.get("text") or block.get("content") or ""))
            else:
                texts.append(str(block))
        return shorten(" ".join(t for t in texts if t), limit)
    return shorten(content, limit)
