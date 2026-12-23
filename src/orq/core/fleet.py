"""What every agent is doing right now, derived from the event stream.

Pure bookkeeping with no I/O, so the same logic backs the interface, the
``orq status`` command and the tests.
"""

from __future__ import annotations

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
IDLE = "LISTO"                 # a conversation waiting for the next message
DELIVERED = "ENTREGO"
FAILED = "FALLO"
STOPPED = "DETENIDO"

LIVE_STATES = frozenset({STARTING, THINKING, TOOL, WAIT_PROCESS, WAIT_LOCK, SUBAGENT, RETRY})
DONE_STATES = frozenset({DELIVERED, FAILED, STOPPED})

#: a shell command still running after this long is "waiting on a process", not "using a tool"
PROCESS_AFTER_S = 20.0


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
    recent_tools: list[str] = field(default_factory=list)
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
        if self.state == TOOL and self.shell_running and now - self.state_since >= PROCESS_AFTER_S:
            return WAIT_PROCESS
        if self.state == THINKING and now - self.last_event >= stall_s:
            return SILENT
        return self.state

    @property
    def shown_activity(self) -> str:
        """What it is doing, as displayed: the lock it waits for, before the command that waits."""
        return self.lock_wait if self.lock_wait and self.state in LIVE_STATES else self.activity

    def looping(self, repeats: int = 5) -> bool:
        """True when the last few tool calls are all the same."""
        tail = self.recent_tools[-repeats:]
        return len(tail) == repeats and len(set(tail)) == 1


class Fleet:
    def __init__(self) -> None:
        self.agents: dict[str, AgentView] = {}
        self._order: list[str] = []
        self._counter = 0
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
                         ticket_id=ticket_id, cwd=cwd, conversation=conversation, number=number)
        self.agents[agent_id] = view
        if agent_id not in self._order:
            self._order.append(agent_id)
        return view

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
            view.open_tools[ev.data.get("id", "")] = ev.summary
            view.shell_running = bool(ev.data.get("shell"))
            view.recent_tools.append(ev.summary)
            del view.recent_tools[:-8]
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
                elif reason in ("detenido", "tiempo agotado") or reason.startswith("esperó un cerrojo"):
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
