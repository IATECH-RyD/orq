"""The hub: everything one orq process knows about one project.

It owns the fleet, the quota board, the logs and the mailbox, launches agents
and fans their events out to whoever is listening (the interface or the CLI).
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable

from .. import paths
from ..adapters import RunSpec
from ..adapters.base import MODE_AUTHOR
from ..config import Profile
from . import events as E, gpu, models as M, salud
from .conversations import ConversationStore
from .events import Ev, EventLog
from .fleet import Fleet, fmt_tokens
from .mailbox import DecisionStore, Mailbox
from .quota import AGY_FRESH_S, AGY_SLACK_S, QuotaBoard, fetch_agy_quota
from .runner import AgentRun, Outcome
from .usage import UsageDB

Listener = Callable[[Ev], None]

#: share of its window at which orq warns that an agent is about to run out of context
OVERFLOW_AT = 0.90

#: states of a ticket with an agent running or still to run
PENDING_STATES = frozenset({M.QUEUED, M.PAUSED_QUOTA, M.WAITING_LOCK, *M.ACTIVE_STATES})


#: why an agy agent does not start while its quota is being read
READING_QUOTA = "se está leyendo la cuota de agy"


class LaunchRefused(Exception):
    """A run was not started, and the message says why."""


class Hub:
    def __init__(self, profile: Profile) -> None:
        self.profile = profile
        state = paths.ensure(profile.state_dir)
        self.state_dir = state
        self.mailbox = Mailbox(state / "mailbox")
        self.decisions = DecisionStore(state / "decisions")
        from .permissions import Permissions

        #: what an agent asks mid-turn and its rules do not allow: the person answers (core/permissions.py)
        self.permissions = Permissions(state, self.decisions)
        self.conversations = ConversationStore(state / "conversations")
        self.log = EventLog(state / "logs" / "events.jsonl")
        self.usage = UsageDB()
        #: the conversation with the Maestro, when a session has one (core/salud.py looks at it)
        self.maestro_session = None
        from .avisos import Avisos

        #: the one way orq's notices reach that Maestro (core/avisos.py)
        self.avisos = Avisos(self)
        #: session id -> the last total its CLI reported (Claude counts the whole session on every result)
        self.session_totals: dict[str, float] = {}
        #: session id -> the tokens read, written, read from cache and spent thinking its CLI last reported (agy
        #: counts the whole conversation)
        self.session_tokens: dict[str, tuple[int, ...]] = {}
        self.quota = QuotaBoard()
        self.fleet = Fleet()
        self.runs: dict[str, AgentRun] = {}
        self.listeners: list[Listener] = []
        self._seq = 0
        self._tasks: set[asyncio.Task] = set()
        #: local runs of this orq that hold the graphics card
        self._gpu_runs: set[str] = set()
        self._gpu_told = ""
        #: (the ticket files as last seen, the tickets among them with an agent running or to run)
        self._pending: tuple[dict[str, float] | None, list] = (None, [])
        #: when an interface last asked for agy's quota, and the reading a launch is waiting for
        self._quota_asked = float("-inf")
        self._quota_reading: asyncio.Task | None = None
        #: tests replace the real CLIs with scripted ones through this hook
        self.argv_factory: Callable[[RunSpec], list[str]] | None = None

    # -- events ----------------------------------------------------------

    def subscribe(self, listener: Listener) -> None:
        self.listeners.append(listener)

    def unsubscribe(self, listener: Listener) -> None:
        if listener in self.listeners:
            self.listeners.remove(listener)

    def emit(self, ev: Ev) -> None:
        if ev.kind == E.RATE_LIMIT and ev.data.get("provider") == "claude":
            self.quota.update_claude(ev.data.get("info") or {})
        if ev.kind == E.RESULT and ev.data.get("session_id") and ev.data.get("cost_total_usd"):
            # known at once, before the run is written to usage.sqlite: a session resumed right away counts from here
            self.session_totals[str(ev.data["session_id"])] = float(ev.data["cost_total_usd"])
        if ev.kind == E.RESULT and ev.data.get("session_id") and (ev.data.get("input_total") or ev.data.get("output_total")):
            self.session_tokens[str(ev.data["session_id"])] = tuple(
                int(ev.data.get(key) or 0) for key in ("input_total", "output_total", "cache_total", "thinking_total"))
        view = self.fleet.apply(ev)
        self.log.append(ev)
        for listener in list(self.listeners):
            try:
                listener(ev)
            except Exception:
                continue
        if ev.kind == E.USAGE and view is not None:
            # Nothing stops a model at the edge of its window: the server drops the oldest text and
            # the agent goes on without the start of its task. The least orq can do is say so.
            if view.context_cut and not view.cut_told:
                view.cut_told = True
                before, after = view.context_cut
                self.note(f"{view.number} {view.role} se quedó sin ventana de contexto: el servidor local recortó lo que lee "
                          f"de {fmt_tokens(before)} a {fmt_tokens(after)} tokens. Ha perdido el principio de lo que se le "
                          f"pidió: revisa su entrega con cuidado, o repite la tarea más acotada o con más contexto.")
            elif not view.overflow_told and (view.context_pct or 0) >= OVERFLOW_AT:
                view.overflow_told = True
                self.note(f"{view.number} {view.role} lleva el {view.context_pct:.0%} de su ventana de contexto "
                          f"({fmt_tokens(view.context_window)} tokens). Si la llena, perderá el principio de lo que se le pidió.")

    def note(self, text: str, agent_id: str = "orq") -> None:
        """A message from orq itself, shown in the activity log."""
        self.emit(Ev(E.STATUS, text, {"orq": True}, agent_id=agent_id))

    # -- launching -------------------------------------------------------

    def new_agent_id(self, role: str, ticket_id: str | None = None) -> str:
        self._seq += 1
        safe_role = re.sub(r"[^A-Za-z0-9_-]+", "-", role).strip("-") or "agente"
        stamp = time.strftime("%H%M%S")
        return f"{ticket_id or 'x'}-{safe_role}-{stamp}-{self._seq}"

    def can_launch(self, engine: str, model: str) -> tuple[bool, str]:
        if not self.quota_ready(engine):
            return False, READING_QUOTA
        ok, why = self.quota.can_dispatch(engine, model, self.profile.stop_for(engine))
        if not ok:
            return False, why
        busy, cap, who = self.load(engine, model)
        if busy >= cap:
            return False, f"ya hay {busy} agentes {who} en marcha (tope {cap})"
        return self.gpu_free(engine)

    # -- the graphics card -------------------------------------------------

    @property
    def gpu_holder(self) -> str:
        """How this orq signs its reservations of the card."""
        return f"{gpu.ORQ} {self.profile.name}"

    def gpu_free(self, engine: str) -> tuple[bool, str]:
        """Whether local work may start on the card now. Cloud engines never need it."""
        spec = self.profile.gpu
        if engine not in gpu.GPU_ENGINES or not spec.respect:
            return True, ""
        gpu.watch(spec.watch)
        # A local run of ours already holds the card: the next one shares it under the same reservation.
        need = 0 if self._gpu_runs else int(spec.need_gb * 1024)
        return gpu.can_use(self.gpu_holder, need)

    def _gpu_take(self, spec: RunSpec) -> None:
        if spec.engine not in gpu.GPU_ENGINES or not self.profile.gpu.respect:
            return
        self._gpu_runs.add(spec.agent_id)
        current = gpu.read_lease()
        agreed = current is not None and current.holder == self.gpu_holder and current.unity_agreed
        gpu.reserve(self.gpu_holder, f"{spec.role} con {spec.model}", unity_agreed=agreed, pid=gpu.own_pid())

    def _gpu_give_back(self, agent_id: str) -> None:
        if agent_id not in self._gpu_runs:
            return
        self._gpu_runs.discard(agent_id)
        if self._gpu_runs:
            return
        gpu.release(self.gpu_holder)
        if self.profile.gpu.unload_after:
            freed = gpu.unload_local_models()
            if freed:
                self.note("Tarjeta liberada: " + ", ".join(freed) + " descargado de la memoria.")

    def gpu_watch(self) -> None:
        """Called every few seconds: say so when something else takes the card while ours works, and tell
        ``gpu.state`` whether anything here wants the card (with nothing, it is read far less often)."""
        gpu.set_idle(not self._gpu_runs and not self.engines_wanted() & set(gpu.GPU_ENGINES))
        if not self._gpu_runs or not self.profile.gpu.respect:
            self._gpu_told = ""
            return
        current = gpu.state()
        lease = current.lease
        agreed = lease is not None and lease.holder == self.gpu_holder and lease.unity_agreed
        others = [b.describe() for b in current.blockers if not (agreed and b.name == "Unity")]
        text = ", ".join(others)
        if text and text != self._gpu_told:
            self.note(f"Ojo: {text} empezó a usar la tarjeta mientras trabaja un modelo local. "
                      f"Irán lentos los dos; Ctrl+K detiene el agente local.")
        self._gpu_told = text

    def engines_wanted(self) -> set[str]:
        """The engines with an agent working or waiting here: runs, the Maestro and the tickets still to do."""
        engines = {run.spec.engine for run in list(self.runs.values())}
        maestro = getattr(self.maestro_session, "spec", None)
        if maestro is not None:
            engines.add(maestro.engine)
        stamp, pending = self._pending
        now = self.mailbox.mtimes()
        if now != stamp:        # the ticket files are only parsed again when one changed
            pending = [t for t in self.mailbox.list() if t.state in PENDING_STATES or t.merge_requested
                       and t.state == M.AWAITING_HUMAN]
            self._pending = (now, pending)
        for ticket in pending:
            engines.update(agent.engine for agent in (ticket.author, *ticket.reviews) if agent is not None)
            if ticket.kind == "asset":
                engines.add("comfy")
        return engines

    def load(self, engine: str, model: str) -> tuple[int, int, str]:
        """(agents running, how many may run, what they share) for the group a new run would join.

        Cloud models are capped per lab, because they share that lab's usage window. Local models
        are capped together, whatever lab trained them, because they share the graphics card.
        """
        from .labs import lab_name, lab_of

        working = [v for v in self.fleet.live() if not v.conversation]
        if engine == "ollama":
            return (sum(1 for v in working if v.engine == "ollama"), self.profile.limits.max_local_agents, "locales")
        lab = lab_of(model)
        busy = sum(1 for v in working if v.lab == lab and v.engine != "ollama")
        return busy, self.profile.agents_per_lab(), f"de {lab_name(lab)}"

    async def _apply_profile(self, spec: RunSpec) -> None:
        """What the project's profile decides for every launch: tools, MCP servers and local context."""
        profile = self.profile
        spec.extra_tools = list(dict.fromkeys([*spec.extra_tools, *profile.extra_tools]))
        spec.all_tools = spec.all_tools or profile.all_tools
        # Only an agent that writes may need the project's servers; the Maestro and the readers get none.
        spec.mcp = profile.mcp if spec.mode == MODE_AUTHOR else "none"
        if spec.engine == "ollama" and profile.local.context and self.argv_factory is None:
            from ..adapters import ollama

            served, problem = await asyncio.to_thread(ollama.ensure_context, spec.model, profile.local.context)
            spec.served_model = served if served != spec.model else None
            if problem:
                self.note(f"Contexto local: {problem}.")

    def refresh_profile(self) -> bool:
        """Take the profile's file again when it changed (``orq perfil``, or by hand), updating the same object
        the scheduler and the sessions hold; and tell the person what the Maestro changed and why."""
        from . import perfil

        if getattr(self, "_profile_told", None) is None:
            self._profile_told = len(perfil.history(self.profile))
        fresh, self._profile_mtime = perfil.refreshed(self.profile, getattr(self, "_profile_mtime", 0.0))
        if fresh is None:
            return False
        for name in type(self.profile).model_fields:
            if name not in ("root", "name"):
                setattr(self.profile, name, getattr(fresh, name))
        seen = self._profile_told
        records = perfil.history(self.profile)
        for record in records[seen:]:
            if str(record.get("by") or "").startswith("maestro"):        # also «maestro (poder pleno)»
                self.note(f"El Maestro cambió el perfil: {perfil.describe(record).split('  ', 1)[-1].strip()}. "
                          f"Para deshacerlo: orq perfil revertir {record.get('n')}")
        self._profile_told = len(records)
        return True

    def session_total(self, session_id: str | None) -> float:
        """What a session has cost so far, as its CLI last reported it."""
        if not session_id:
            return 0.0
        known = self.session_totals.get(session_id)
        return known if known is not None else self.usage.session_total(session_id)

    def session_token_totals(self, session_id: str | None) -> tuple[int, ...]:
        """The tokens a conversation has read, written, read from cache and spent thinking so far, as its CLI
        last reported them (agy)."""
        if not session_id:
            return (0, 0, 0, 0)
        known = self.session_tokens.get(session_id)
        return known if known is not None else self.usage.session_tokens(session_id)

    async def spawn(self, spec: RunSpec, first_message: str | None = None, *,
                    number: str | None = None, conversation: bool = False) -> AgentRun:
        await self._apply_profile(spec)
        if spec.engine == "claude" and spec.resume:
            spec.cost_before = self.session_total(spec.resume)
        if spec.engine == "agy" and spec.resume:
            spec.tokens_before = self.session_token_totals(spec.resume)
        if spec.engine == "agy":
            try:
                await self.refresh_agy_quota(before_launch=True)
            except Exception:
                pass        # a quota that cannot be read never stops a launch
        if spec.engine in gpu.GPU_ENGINES and spec.agent_id not in self._gpu_runs:
            free, why = self.gpu_free(spec.engine)
            if not free:
                raise LaunchRefused(why)
        existing = self.fleet.agents.get(spec.agent_id)
        if existing is None:
            view = self.fleet.register(
                spec.agent_id, role=spec.role, engine=spec.engine, model=spec.model, effort=spec.effort,
                ticket_id=spec.ticket_id, cwd=str(spec.cwd), conversation=conversation, number=number,
            )
        else:
            view = existing
            view.model, view.effort, view.engine = spec.model, spec.effort, spec.engine
            view.set_state("ARRANCANDO", "reanudando")
            view.ended = None
            view.error = ""
            view.quota_hit = False
        raw_log = self.state_dir / "logs" / "runs" / f"{spec.agent_id}.ndjson"
        previous = self.runs.get(spec.agent_id)
        if spec.agent_id == "maestro" and not (previous and previous.running):
            salud.rotate_log(raw_log)       # its log is of no ticket: it is kept small by size, between processes
        override = self.argv_factory(spec) if self.argv_factory else None
        run = AgentRun(spec, self.emit, raw_log=raw_log, argv_override=override,
                       permissions=lambda s, request: self.permissions.ask(s, request, note=self.note))
        self._gpu_take(spec)
        try:
            await run.start(first_message)
        except (OSError, FileNotFoundError) as exc:
            self._gpu_give_back(spec.agent_id)
            self.emit(Ev(E.ERROR, str(exc), {"text": str(exc)}, agent_id=spec.agent_id))
            self.emit(Ev(E.EXIT, "no arrancó", {"code": None, "ok": False, "error": str(exc)}, agent_id=spec.agent_id))
            raise LaunchRefused(str(exc)) from exc
        view.pid = run.pid
        self.runs[spec.agent_id] = run
        task = asyncio.create_task(self._account(run))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return run

    async def _account(self, run: AgentRun) -> None:
        outcome: Outcome = await run.wait()
        spec = run.spec
        self.usage.record(
            project=self.profile.name, ticket=spec.ticket_id, agent_id=spec.agent_id, role=spec.role,
            engine=spec.engine, lab=spec.lab, model=spec.model, effort=spec.effort,
            session_id=outcome.session_id, turns=outcome.turns,
            input_tokens=outcome.input_tokens, output_tokens=outcome.output_tokens,
            thinking_tokens=outcome.thinking_tokens, cache_read_tokens=outcome.cache_read_tokens,
            duration_s=round(outcome.duration_s, 1), cost_usd=outcome.cost_usd,
            cost_total=outcome.cost_total_usd or None,
            input_total=outcome.input_total or None, output_total=outcome.output_total or None,
            cache_total=outcome.cache_total or None, thinking_total=outcome.thinking_total or None,
            ok=int(outcome.ok), end_reason=outcome.end_reason,
        )
        if self.runs.get(spec.agent_id) is run:
            self.runs.pop(spec.agent_id, None)
        try:
            await asyncio.to_thread(self._gpu_give_back, spec.agent_id)
        except Exception:
            pass        # giving the card back must never break the accounting of a run

    async def stop(self, agent_id: str, reason: str = "detenido") -> bool:
        run = self.runs.get(agent_id)
        if run is None:
            return False
        await run.stop(reason)
        return True

    async def stop_all(self, reason: str = "detenido") -> None:
        await asyncio.gather(*(run.stop(reason) for run in list(self.runs.values())), return_exceptions=True)
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=10)

    # -- quota -----------------------------------------------------------

    async def refresh_agy_quota(self, before_launch: bool = False) -> bool:
        """The interfaces call this every ``AGY_FRESH_S``; whether agy is asked at all is decided here and in
        ``QuotaBoard.refresh_agy``. A call that comes sooner than that is a person asking for the figures."""
        now_wanted = before_launch
        if not before_launch:
            now = time.monotonic()
            now_wanted = now - self._quota_asked < AGY_FRESH_S - AGY_SLACK_S
            self._quota_asked = now
        return await self.quota.refresh_agy(fetch_agy_quota, now_wanted=now_wanted,
                                            busy="agy" in self.engines_wanted())

    def quota_ready(self, engine: str) -> bool:
        """Whether what is known of an engine's quota is recent enough to start an agent on it; if not, it is being
        read."""
        return engine != "agy" or self._agy_quota_ready()

    def _agy_quota_ready(self) -> bool:
        """False while an old reading of agy is being renewed for an agent about to start, by this orq or by another.
        One try per ``AGY_FRESH_S``: if agy does not answer, the launch goes on with what is known."""
        if self._quota_reading is not None and not self._quota_reading.done():
            return False
        if not self.quota.agy_outdated():
            return True
        if self.quota.agy_being_read():
            return False
        if self.quota.agy_just_failed():
            return True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return True
        self._quota_reading = loop.create_task(self.refresh_agy_quota(before_launch=True))
        return False
