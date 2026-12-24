"""What every agent is doing right now, derived from the event stream.

Pure bookkeeping with no I/O, so the same logic backs the interface, the
``orq status`` command and the tests.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

from . import events as E
from .events import Ev, shorten
from .labs import lab_of

STARTING = "ARRANCANDO"
THINKING = "PENSANDO"
TOOL = "HERRAMIENTA"
WAIT_PROCESS = "ESPERA PROCESO"
WAIT_LOCK = "ESPERA CERROJO"    # in the queue of a lock (core/locks.py): its clock is stopped
SUBAGENT = "SUBAGENTE"
RETRY = "REINTENTO"
QUOTA = "CORTADO POR CUOTA"
SILENT = "SILENCIO"
LOOPING = "DA VUELTAS"         # the same call again and again: only shown, ``state`` stays what it was
IDLE = "LISTO"                 # a conversation waiting for the next message
DELIVERED = "ENTREGO"
FAILED = "FALLO"
STOPPED = "DETENIDO"

LIVE_STATES = frozenset({STARTING, THINKING, TOOL, WAIT_PROCESS, WAIT_LOCK, SUBAGENT, RETRY})
DONE_STATES = frozenset({DELIVERED, FAILED, STOPPED})

#: a shell command still running after this long is "waiting on a process", not "using a tool"
PROCESS_AFTER_S = 20.0

#: how the reason starts when orq ends a turn for repeating one call (core/scheduler.py): not a crash
LOOP_REASON = "da vueltas"
#: identical calls in a row at which an agent is marked, unless the profile says another ([limits] loop_warn_at)
LOOP_WARN_AT = 5

# -- the same call again ---------------------------------------------------------------------------------------------

#: tools that only look at something under way
_WAIT_TOOLS = frozenset({"bashoutput", "taskoutput", "agentoutputtool", "monitor", "wait", "schedulewakeup",
                         "command_status", "send_command_input", "write_stdin"})
#: where a command starts inside a shell line
_STEP = r"(?:^|[;&|\n({]|\b(?:do|then|until|while)\s)\s*(?:\w+=\S*\s+)*"
#: commands that wait, or ask how a process, a gate or a lock is going
_WAITS = re.compile(
    _STEP + r"(?:(?:sleep|start-sleep|wait|wait-process|wait-job|receive-job|get-job|jobs|tasklist|get-process|gps|"
    r"pgrep|pidof|ps)(?:\.exe)?(?![\w-])|timeout(?:\.exe)?\s+/t|kill\s+-0|gh\s+run\s+(?:watch|view|list)|"
    r"gh\s+pr\s+checks|docker\s+(?:ps|logs|inspect|wait)|(?:uv\s+run\s+)?(?:python\S*\s+-m\s+)?orq(?:\.exe)?\s+"
    r"(?:lock|status|wait|ticket\s+(?:show|list)))(?![\w-])|\btime\.sleep\(", re.IGNORECASE)
#: an agent that leaves something running in the background
_LAUNCHES = re.compile(r"(?<!&)&\s*$|\bnohup\s|\bstart-(?:process|job)\b", re.IGNORECASE)
#: ... and from then on, a look at what it writes or serves
_LOOKS = re.compile(_STEP + r"(?:tail|head|cat|type|gc|get-content|wc|ls|dir|test-path|stat|get-item|grep|select-string|"
                    r"curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod|netstat|test-netconnection)(?:\.exe)?(?![\w-])",
                    re.IGNORECASE)
_LIVE_PLACE = re.compile(r"\.(?:log|out|output|err|txt)\b|[\\/]tasks[\\/]|localhost|127\.0\.0\.1|\bnetstat\b", re.IGNORECASE)


def _command(data: dict) -> str:
    args = data.get("input")
    if not data.get("shell") or not isinstance(args, dict):
        return ""
    return str(next((args[k] for k in ("command", "CommandLine", "Command") if args.get(k)), ""))


def _cut(value: object) -> bool:
    """Whether an adapter shortened this input to log it (adapters/claude.py ``_trim``: 400 characters, 12 items)."""
    if isinstance(value, dict):
        return len(value) >= 12 or any(map(_cut, value.values()))
    if isinstance(value, list):
        return len(value) >= 12 or any(map(_cut, value))
    return isinstance(value, str) and len(value) > 400 and value.endswith("…")


def call_key(data: dict, summary: str) -> str | None:
    """What makes two calls the same one: the tool and its whole input (of a command, the command: its description
    is the model's words). None when that cannot be told: what is seen of it was cut, or its tool says no input."""
    args = data.get("input")
    if _cut(args) or (not args and (summary == data.get("name") or summary.endswith("…"))):
        return None
    what = _command(data) or (json.dumps(args, sort_keys=True, ensure_ascii=False, default=str) if args else summary)
    return f"{data.get('name') or ''}\n{what}"


def waits(data: dict, background: bool = False) -> bool:
    """Whether a call is a wait, which is repeated on purpose: ``orq lock``, or asking how a process or a gate is going.
    ``background``: its agent left something running, so reading a log or asking a local server is one too."""
    if str(data.get("name") or "").lower() in _WAIT_TOOLS:
        return True
    command = _command(data)
    if _WAITS.search(command):
        return True
    if not background:
        return False
    if command:
        return bool(_LOOKS.search(command) and _LIVE_PLACE.search(command))
    return data.get("op") == "read" and bool(_LIVE_PLACE.search(str(data.get("file") or "")))


@dataclass
class AgentView:
    agent_id: str
    role: str
    engine: str
    model: str
    effort: str | None = None
    ticket_id: str | None = None
    parent_id: str | None = None        # set for a CLI's own subagents
    number: str = ""                    # short handle shown in the table: M, 1, 2, 1a...
    cwd: str = ""
    pid: int | None = None
    conversation: bool = False          # stays alive between turns (the Maestro)

    state: str = STARTING
    state_since: float = field(default_factory=time.time)
    activity: str = ""
    started: float = field(default_factory=time.time)
    last_event: float = field(default_factory=time.time)
    ended: float | None = None

    session_id: str | None = None
    turns: int = 0
    cost_usd: float = 0.0
    context_tokens: int = 0          # what the last model call read
    context_window: int = 0
    input_tokens: int = 0            # everything read so far, cached or not
    output_tokens: int = 0           # everything written so far
    tool_calls: int = 0
    denials: int = 0
    last_text: str = ""
    error: str = ""
    #: the provider reported a tripped usage limit during this run
    quota_hit: bool = False
    #: orq already said that this agent is about to fill its context window
    overflow_told: bool = False
    #: (tokens before, tokens after) when the server was seen dropping part of the context
    context_cut: tuple[int, int] | None = None
    cut_told: bool = False
    shell_running: bool = False
    #: «espera cerrojo unity (N min, 2.º)» while it is in the queue of a lock (core/scheduler.py keeps it)
    lock_wait: str = ""
    open_tools: dict[str, str] = field(default_factory=dict)
    #: the call it is repeating: how many times in a row, in words, and what makes it the same (``call_key``)
    same_calls: int = 0
    same_call: str = ""
    call_key: str | None = None
    #: from how many it is marked ([limits] loop_warn_at); 0: never
    loop_warn: int = LOOP_WARN_AT
    #: it left something running in the background
    background: bool = False
    #: files touched and skills followed, most recent last
    files_read: list[str] = field(default_factory=list)
    files_written: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)

    @property
    def lab(self) -> str:
        return lab_of(self.model)

    @property
    def live(self) -> bool:
        return self.state in LIVE_STATES

    @property
    def context_pct(self) -> float | None:
        if not self.context_window or not self.context_tokens:
            return None
        return min(1.0, self.context_tokens / self.context_window)

    def set_state(self, state: str, activity: str | None = None, now: float | None = None) -> None:
        if state != self.state:
            self.state = state
            self.state_since = now or time.time()
        if activity is not None:
            self.activity = activity

    def shown_state(self, now: float | None = None, stall_s: float = 600.0) -> str:
        """State as displayed: adds what only the clock can tell."""
        now = now or time.time()
        if self.lock_wait and self.state in LIVE_STATES:
            return WAIT_LOCK
        if self.looping() and self.state in (TOOL, THINKING) and now - self.last_event < stall_s:
            return LOOPING
        if self.state == TOOL and self.shell_running and now - self.state_since >= PROCESS_AFTER_S:
            return WAIT_PROCESS
        if self.state == THINKING and now - self.last_event >= stall_s:
            return SILENT
        return self.state

    @property
    def shown_activity(self) -> str:
        """What it is doing, as displayed: the lock it waits for, before the command that waits."""
        return self.lock_wait if self.lock_wait and self.state in LIVE_STATES else self.activity

    def looping(self) -> bool:
        """Whether it makes the same call again and again. A legitimate wait never counts (``waits``)."""
        return bool(self.loop_warn) and self.same_calls >= self.loop_warn

    def called(self, data: dict, summary: str) -> None:
        """Count a call that starts. A wait, or one that cannot be compared, ends the streak: a repetition is only
        what is known to be one."""
        key = None if waits(data, self.background) else call_key(data, summary)
        args = data.get("input")
        if (isinstance(args, dict) and args.get("run_in_background")) or _LAUNCHES.search(_command(data)):
            self.background = True
        self.same_calls = 0 if key is None else self.same_calls + 1 if key == self.call_key else 1
        self.call_key, self.same_call = key, summary if key is not None else ""

    def forget_calls(self) -> None:
        self.same_calls, self.same_call, self.call_key = 0, "", None


class Fleet:
    def __init__(self) -> None:
        self.agents: dict[str, AgentView] = {}
        self._order: list[str] = []
        self._counter = 0
        self._loop_warn = LOOP_WARN_AT
        #: (agent_id, native tool id) -> child agent id
        self._children: dict[tuple[str, str], str] = {}

    # -- registration ----------------------------------------------------

    def register(self, agent_id: str, *, role: str, engine: str, model: str, effort: str | None = None,
                 ticket_id: str | None = None, cwd: str = "", conversation: bool = False,
                 number: str | None = None) -> AgentView:
        if number is None:
            self._counter += 1
            number = str(self._counter)
        view = AgentView(agent_id=agent_id, role=role, engine=engine, model=model, effort=effort,
                         ticket_id=ticket_id, cwd=cwd, conversation=conversation, number=number,
                         loop_warn=self._loop_warn)
        self.agents[agent_id] = view
        if agent_id not in self._order:
            self._order.append(agent_id)
        return view

    def set_loop_warn(self, repeats: int) -> None:
        """From how many identical calls in a row an agent is marked (the profile may change meanwhile)."""
        if repeats != self._loop_warn:
            self._loop_warn = repeats
            for view in self.agents.values():
                view.loop_warn = repeats

    def ordered(self) -> list[AgentView]:
        """Top-level agents in launch order, each followed by its subagents."""
        out: list[AgentView] = []
        for agent_id in self._order:
            view = self.agents.get(agent_id)
            if view is None or view.parent_id:
                continue
            out.append(view)
            out.extend(v for v in self.agents.values() if v.parent_id == agent_id)
        return out

    def live(self) -> list[AgentView]:
        return [v for v in self.agents.values() if v.live and not v.parent_id]

    def by_number(self, number: str) -> AgentView | None:
        for view in self.agents.values():
            if view.number == number:
                return view
        return None

    def prune(self, keep_done: int = 12) -> None:
        """Forget the oldest finished agents so the table stays readable."""
        done = [v for v in self.ordered() if v.state in DONE_STATES and not v.parent_id]
        for view in done[:-keep_done] if len(done) > keep_done else []:
            self.forget(view.agent_id)

    def forget(self, agent_id: str) -> None:
        for child in [v.agent_id for v in self.agents.values() if v.parent_id == agent_id]:
            self.agents.pop(child, None)
        self.agents.pop(agent_id, None)
        if agent_id in self._order:
            self._order.remove(agent_id)

    # -- events ----------------------------------------------------------

    def apply(self, ev: Ev) -> AgentView | None:
        """Update the view the event belongs to and return it."""
        owner = self.agents.get(ev.agent_id)
        if owner is None:
            return None
        view = owner
        if ev.parent:
            child_id = self._children.get((ev.agent_id, ev.parent))
            if child_id and child_id in self.agents:
                view = self.agents[child_id]
        now = ev.ts
        view.last_event = now
        owner.last_event = now
        kind = ev.kind

        if kind == E.INIT:
            view.session_id = ev.data.get("session_id") or view.session_id
            view.set_state(THINKING, "arrancó", now)
        elif kind == E.USER:
            view.forget_calls()
            view.set_state(THINKING, "leyó el mensaje", now)
        elif kind == E.STATUS:
            if view.state not in (TOOL, SUBAGENT):
                view.set_state(THINKING, ev.summary or view.activity, now)
        elif kind in (E.THINKING, E.TEXT_DELTA):
            if view.state not in (TOOL, SUBAGENT):
                view.set_state(THINKING, "piensa" if kind == E.THINKING else "escribe", now)
        elif kind == E.TEXT:
            view.last_text = ev.data.get("text", "")
            if view.state not in (TOOL, SUBAGENT):
                view.set_state(THINKING, "dice: " + shorten(view.last_text, 70), now)
        elif kind == E.TOOL_START:
            view.tool_calls += 1
            view.called(ev.data, ev.summary)
            view.open_tools[ev.data.get("id", "")] = ev.summary
            view.shell_running = bool(ev.data.get("shell"))
            if ev.data.get("file"):
                _touch(view.files_written if ev.data.get("op") == "write" else view.files_read, ev.data["file"])
            if ev.data.get("skill"):
                _touch(view.skills, ev.data["skill"])
            view.set_state(TOOL, ev.summary, now)
            view.state_since = now
        elif kind == E.TOOL_END:
            view.open_tools.pop(ev.data.get("id", ""), None)
            if not view.open_tools:
                view.shell_running = False
                if view.state == TOOL:
                    view.set_state(THINKING, "revisa el resultado", now)
        elif kind == E.SUBAGENT_START:
            self._start_child(view, ev)
        elif kind == E.SUBAGENT_PROGRESS:
            child = self._child(ev.agent_id, ev.data.get("id"))
            if child is not None:
                child.last_event = now
                child.set_state(TOOL if child.state != THINKING else THINKING, ev.summary, now)
        elif kind == E.SUBAGENT_END:
            child = self._child(ev.agent_id, ev.data.get("id"))
            if child is not None:
                child.ended = now
                child.set_state(DELIVERED if ev.data.get("status") == "completed" else FAILED, "", now)
                parent = self.agents.get(child.parent_id or "")
                if parent is not None and parent.state == SUBAGENT:
                    if not any(v.live for v in self.agents.values() if v.parent_id == parent.agent_id):
                        parent.set_state(THINKING, "recibió el subagente", now)
        elif kind == E.PERMISSION_DENIED:
            view.denials += 1
        elif kind == E.RETRY:
            view.set_state(RETRY, ev.summary, now)
        elif kind == E.RATE_LIMIT:
            info = ev.data.get("info") or {}
            if info.get("status") not in (None, "allowed", "allowed_warning"):
                owner.quota_hit = True
                view.set_state(QUOTA, "límite de uso alcanzado", now)
        elif kind == E.USAGE:
            d = ev.data
            before = view.context_tokens
            view.context_tokens = int(d.get("context_tokens") or view.context_tokens)
            view.context_window = int(d.get("context_window") or view.context_window)
            # A conversation only grows. When a local model suddenly reads much less than on its last
            # call, the server ran out of window and dropped the oldest text (measured on Ollama 0.40:
            # 40k tokens sent to a 32k window came back as 16k read, with no error).
            if view.engine == "ollama" and before > 4000 and view.context_tokens < 0.75 * before:
                view.context_cut = (before, view.context_tokens)
            view.input_tokens += int(d.get("input_delta", d.get("context_tokens")) or 0)
            view.output_tokens += int(d.get("output_delta", d.get("output_tokens")) or 0)
        elif kind == E.RESULT:
            d = ev.data
            view.turns = max(view.turns, int(d.get("turns") or 0))
            # the card shows the session's total (what Claude reports); a ticket counts each run's share
            view.cost_usd = max(view.cost_usd, float(d.get("cost_total_usd", d.get("cost_usd")) or 0.0))
            view.context_window = int(d.get("context_window") or view.context_window)
            view.session_id = d.get("session_id") or view.session_id
            # The CLI's own total wins when it is larger than what was seen on the way.
            view.input_tokens = max(view.input_tokens, int(d.get("input_tokens") or 0))
            view.output_tokens = max(view.output_tokens, int(d.get("output_tokens") or 0))
            view.open_tools.clear()
            view.shell_running = False
            view.forget_calls()
            if d.get("ok"):
                view.quota_hit = False      # a turn that ended well: an older cut says nothing about the next failure
                if view.conversation:
                    view.set_state(IDLE, "espera tu mensaje", now)
                else:
                    view.set_state(DELIVERED, shorten(d.get("text") or "terminó", 70), now)
            else:
                view.error = d.get("error") or d.get("end_reason") or "error"
                if view.quota_hit:
                    view.set_state(QUOTA, "límite de uso alcanzado", now)
                else:
                    view.set_state(FAILED, shorten(view.error, 70), now)
        elif kind == E.ERROR:
            view.error = ev.summary
        elif kind == E.EXIT:
            view.ended = now
            view.lock_wait = ""
            view.forget_calls()
            view.open_tools.clear()
            view.shell_running = False
            for child in self.agents.values():
                if child.parent_id == view.agent_id and child.live:
                    child.set_state(STOPPED, "", now)
            if view.quota_hit and view.state in LIVE_STATES:
                view.set_state(QUOTA, "límite de uso alcanzado", now)
            elif view.state in LIVE_STATES or (view.conversation and view.state == IDLE):
                reason = ev.data.get("reason") or ""
                if view.conversation and ev.data.get("ok", True) and not ev.data.get("error"):
                    view.set_state(STOPPED, "sesión cerrada", now)
                elif reason in ("detenido", "tiempo agotado") or reason.startswith(("esperó un cerrojo", LOOP_REASON)):
                    view.set_state(STOPPED, reason, now)
                else:
                    view.error = ev.data.get("error") or view.error or reason
                    view.set_state(FAILED, shorten(view.error or "terminó sin resultado", 70), now)
        return view

    def _child(self, agent_id: str, tool_id: str | None) -> AgentView | None:
        if not tool_id:
            return None
        child_id = self._children.get((agent_id, tool_id))
        return self.agents.get(child_id) if child_id else None

    def _start_child(self, parent: AgentView, ev: Ev) -> None:
        tool_id = ev.data.get("id") or ""
        if not tool_id or (parent.agent_id, tool_id) in self._children:
            return
        siblings = sum(1 for v in self.agents.values() if v.parent_id == parent.agent_id)
        child_id = f"{parent.agent_id}/{tool_id[-6:]}"
        letter = chr(ord("a") + siblings % 26)
        child = AgentView(
            agent_id=child_id,
            role=str(ev.data.get("role") or "subagente"),
            engine=parent.engine,
            model=str(ev.data.get("model") or parent.model),
            ticket_id=parent.ticket_id,
            parent_id=parent.agent_id,
            number=f"{parent.number}{letter}",
            cwd=parent.cwd,
            loop_warn=parent.loop_warn,
            state=THINKING,
            activity=shorten(ev.data.get("description") or ev.summary, 70),
            started=ev.ts, state_since=ev.ts, last_event=ev.ts,
        )
        self.agents[child_id] = child
        self._children[(parent.agent_id, tool_id)] = child_id
        parent.set_state(SUBAGENT, ev.summary or parent.activity, ev.ts)


def _touch(items: list[str], item: str, cap: int = 200) -> None:
    """Move ``item`` to the end of ``items``, keeping the list free of repeats and bounded."""
    if item in items:
        items.remove(item)
    items.append(item)
    del items[:-cap]


def fmt_age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 3600:
        return f"{seconds // 60}:{seconds % 60:02d}"
    return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}"


def fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}k"
    return str(n)
