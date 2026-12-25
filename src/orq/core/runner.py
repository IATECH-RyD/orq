"""One running agent: process, parser, limits and the outcome of the run."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from ..adapters import RunSpec, get_adapter
from ..adapters.base import MODE_AUTHOR
from . import caller, lanzamiento
from ..adapters.process import AgentProcess
from . import events as E
from .events import Ev, shorten

Sink = Callable[[Ev], None]

#: URL beginnings a push could go to; each one is rewritten to a helper that does not exist
_PUSH_PREFIXES = ("https://", "http://", "git@", "ssh://", "git://", "file://", "/", "C:", "D:", "E:", "\\\\")


def no_push_env(env: dict[str, str]) -> dict[str, str]:
    """Git settings for one process tree that make every push fail and leave fetch alone.

    An author works in its own branch and never pushes (the person merges). agy's deny rules did not
    stop a push on Windows, so this is enforced in git itself, for every engine, through the
    GIT_CONFIG_* variables: nothing is written to the repository's configuration."""
    start = int(env.get("GIT_CONFIG_COUNT", "0") or 0)
    out = {}
    for i, prefix in enumerate(_PUSH_PREFIXES):
        out[f"GIT_CONFIG_KEY_{start + i}"] = "url.orq-push-prohibido://.pushInsteadOf"
        out[f"GIT_CONFIG_VALUE_{start + i}"] = prefix
    out["GIT_CONFIG_COUNT"] = str(start + len(_PUSH_PREFIXES))
    return out


#: ``origin`` of a result that answers a background task's notice, not a message (adapters/claude.py)
TASK_NOTICE = "task-notification"
#: how the reason of a turn ended by ``[limits] lock_wait_max_min`` starts: it is not «tiempo agotado»
LOCK_WAIT_REASON = "esperó un cerrojo más de"
#: how often the clock of a turn looks whether its agent waits for a lock (ORQ_LOCK_LOOK_S in tests)
LOCK_LOOK_S = 5.0
#: what a turn may spend in queues when ``[limits] lock_wait_max_min`` is 0: never without end
LOCK_WAIT_FIXED_MIN = 240.0
#: events that only come while a turn is running: one arriving with nothing pending opens a turn orq did not count
TURN_WORK = frozenset({E.TEXT_DELTA, E.TEXT, E.THINKING, E.TOOL_START, E.SUBAGENT_START})


@dataclass
class TicketSpec(RunSpec):
    """The run of an agent of a ticket: the clock of its turn stops while it is in the queue of a lock."""

    #: the project its ticket is of, as the queue names it (``[project] name``)
    lock_project: str = ""
    #: the locks its project, its ticket and its gates declare: waiting for any other does not stop the clock
    lock_names: list[str] = field(default_factory=list)
    #: the keys of the locks that are its project's alone (``Profile.own_lock_keys``), for its agent's `orq lock`
    lock_own: list[str] = field(default_factory=list)
    #: how long it may spend in queues in all ([limits] lock_wait_max_min; 0: ``LOCK_WAIT_FIXED_MIN``)
    lock_wait_max_min: float = 0.0
    #: the time of its turn, when ``timeout_s`` (what its CLI is told) is longer
    turn_s: float | None = None


@dataclass
class Outcome:
    ok: bool = False
    exit_code: int | None = None
    text: str = ""
    structured: object | None = None
    session_id: str | None = None
    turns: int = 0
    cost_usd: float = 0.0
    #: the session's whole cost as its CLI reported it (Claude); 0 when the engine gives no total
    cost_total_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    #: the conversation's whole tokens as its CLI reported them (agy); 0 when the engine reports each run's own
    input_total: int = 0
    output_total: int = 0
    cache_total: int = 0
    thinking_total: int = 0
    thinking_tokens: int = 0
    cache_read_tokens: int = 0
    #: of the agent itself (not one of its CLI's subagents): ``context_tokens`` of its last usage report, and how
    #: many model calls reported a new reading (``input_delta``). What they mean depends on the engine: the scheduler
    #: reads them (``scheduler.end_context``), never a screen
    last_context: int = 0
    calls: int = 0
    end_reason: str = ""
    error: str = ""
    denials: list[dict] = field(default_factory=list)
    started: float = field(default_factory=time.time)
    ended: float | None = None
    results: int = 0
    #: seconds its agent spent in the queue of a lock: they did not count against the time of the turn
    lock_wait_s: float = 0.0

    @property
    def lock_wait_exceeded(self) -> bool:
        return self.end_reason.startswith(LOCK_WAIT_REASON)

    @property
    def duration_s(self) -> float:
        return (self.ended or time.time()) - self.started


class AgentRun:
    """Launches a CLI for a ``RunSpec`` and reports normalized events to a sink."""

    def __init__(self, spec: RunSpec, sink: Sink, raw_log: Path | None = None,
                 argv_override: list[str] | None = None, permissions=None) -> None:
        self.spec = spec
        #: ``async (spec, request) -> answer`` for what the agent asks mid-turn (core/permissions.py)
        self.permissions = permissions
        self.sink = sink
        self.adapter = get_adapter(spec.engine)
        self.parser = self.adapter.parser(spec)
        self.outcome = Outcome()
        self.raw_log = raw_log
        self._argv_override = argv_override
        self._proc: AgentProcess | None = None
        self._turn_done = asyncio.Event()
        self._finished = asyncio.Event()
        self._watchdog: asyncio.Task | None = None
        self._waiter: asyncio.Task | None = None
        self._pending = 0          # messages sent whose turn has not ended yet
        self._stop_reason = ""
        #: closed by orq after its last result, because its process did not end by itself
        self._reaped = False
        self._linger: asyncio.Task | None = None
        #: how long a CLI may stay alive after its last result before it is ended (ORQ_LINGER_S in tests)
        self.linger_s = float(os.environ.get("ORQ_LINGER_S", "20"))
        self._raw_fh = None
        #: whose waits for a lock stop the clock (``TicketSpec``), and the time and the top that apply
        self._lock_project = getattr(spec, "lock_project", "") if spec.ticket_id else ""
        self._lock_names = list(getattr(spec, "lock_names", None) or [])
        self._lock_max_s = (getattr(spec, "lock_wait_max_min", 0.0) or LOCK_WAIT_FIXED_MIN) * 60
        self._limit_s = getattr(spec, "turn_s", None) or spec.timeout_s
        #: the wait for a lock its agent is in now (core/locks.Wait), for whoever shows it
        self.lock_wait = None
        #: whether that wait stops the clock (``locks.agent_wait``)
        self._paused = False

    # -- lifecycle -------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.running

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc else None

    @property
    def busy(self) -> bool:
        """True while a turn is in progress."""
        return self.running and self._pending > 0

    async def start(self, first_message: str | None = None) -> None:
        argv = self._argv_override or self.adapter.build_argv(self.spec)
        if not self._argv_override and not self.adapter.executable():
            raise FileNotFoundError(f"no encuentro el ejecutable de {self.spec.engine} en el PATH")
        env = self.adapter.environment(dict(os.environ))
        env.update(caller.stamp(self.spec))         # so that `orq` knows when it is an agent who runs it
        if self._lock_project:
            from . import locks
            env["ORQ_LOCK_PROJECT"] = self._lock_project        # its folder is a copy: `orq lock` cannot tell from it
            env["ORQ_LOCK_OWN"] = locks.dump_keys(self.spec.lock_own)
        env[lanzamiento.RULES_ENV] = lanzamiento.rules_env(self.spec)       # what its `orq lock run` never runs
        if self.spec.mode == MODE_AUTHOR:
            env.update(no_push_env(env))
        if self.raw_log is not None:
            self.raw_log.parent.mkdir(parents=True, exist_ok=True)
            self._raw_fh = self.raw_log.open("a", encoding="utf-8")
        self._proc = AgentProcess(argv, self.spec.cwd, env)
        await self._proc.start(self._on_stdout, self._on_stderr)
        self._waiter = asyncio.create_task(self._wait_exit())
        if self._limit_s or self._lock_project:
            self._watchdog = asyncio.create_task(self._watch())
        if first_message is not None:
            await self.send(first_message)

    async def send(self, text: str, *, shown: str | None = None, internal: str | None = None) -> bool:
        """Send a user message. Returns False when the process can no longer take it.

        ``shown`` is what the person actually wrote when ``text`` carries more than that (the
        opening of a session comes wrapped in what orq must tell the agent first). ``internal``
        marks a message orq wrote on its own: a notice, or the request for a handover summary.
        """
        if self._proc is None:
            return False
        ok = await self._proc.send_line(self.adapter.user_message(text))
        if ok and getattr(self.adapter, "closes_input_after_prompt", False):
            await self._proc.close_stdin()      # one turn per process: the CLI starts when its input ends
        if ok:
            self._pending += 1
            self._turn_done.clear()
            said = text if shown is None else shown
            data: dict = {"text": said}
            if shown is not None and len(text) > len(shown):
                data["preamble_chars"] = len(text) - len(shown)
            if internal:
                data["internal"] = internal
            self._emit(Ev(E.USER, shorten(said, 100), data))
        return ok

    async def set_mode(self, mode: str) -> bool:
        """Changes the agent's permission mode mid-session, where its CLI can (Claude Code). False if not."""
        request = getattr(self.adapter, "mode_request", None)
        if self._proc is None or request is None:
            return False
        self._modes = getattr(self, "_modes", 0) + 1
        return await self._proc.send_line(request(f"orq-modo-{self._modes}", mode))

    async def close_input(self) -> None:
        if self._proc is not None:
            await self._proc.close_stdin()

    async def wait_turn(self) -> None:
        """Wait until the current turn ends or the process exits."""
        turn = asyncio.create_task(self._turn_done.wait())
        end = asyncio.create_task(self._finished.wait())
        try:
            await asyncio.wait({turn, end}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            turn.cancel()
            end.cancel()

    async def wait(self) -> Outcome:
        await self._finished.wait()
        return self.outcome

    async def stop(self, reason: str = "detenido") -> None:
        self._stop_reason = reason
        if self._proc is not None:
            await self._proc.kill_tree()
            self._end_waits()
        if self._waiter is not None:
            await asyncio.wait({self._waiter}, timeout=15)

    # -- internals -------------------------------------------------------

    def _emit(self, ev: Ev) -> None:
        ev.agent_id = self.spec.agent_id
        ev.run = self
        try:
            self.sink(ev)
        except Exception:
            pass  # a faulty listener must not break the run

    def _on_stdout(self, line: str) -> None:
        partial = getattr(self.adapter, "partial_line", None)
        if self._raw_fh is not None and not (partial and partial(line)):
            try:
                self._raw_fh.write(line + "\n")
            except OSError:
                pass
        for ev in self.parser.feed(line):
            if ev.kind == E.PERMISSION_ASK:
                asyncio.get_running_loop().create_task(self._answer_permission(ev.data))
            if ev.kind == E.INIT and ev.data.get("session_id"):
                self.outcome.session_id = ev.data["session_id"]
            elif ev.kind == E.RESULT:
                if (ev.data.get("origin") == TASK_NOTICE and not int(ev.data.get("turns") or 0)
                        and not ev.data.get("text") and self._pending > 0):
                    # Claude Code, on --resume, answers the notice of a background command the last session
                    # left unfinished with an empty result (no turn) BEFORE it reads orq's message. That is
                    # not the answer: the turn is still to come. Shown as a note, so that nothing downstream
                    # (the phone's reply, the card) takes it for one. A notice's result WITH turns or text is
                    # a real turn (the model worked on a task that ended) and ends like any other.
                    self._emit(Ev(E.STATUS, "aviso de una tarea en segundo plano; sigue el turno",
                                  {"origin": TASK_NOTICE, "text": ev.data.get("text") or ""}, parent=ev.parent))
                    continue
                self._on_result(ev)
            elif ev.kind == E.USAGE and not ev.parent:
                self.outcome.last_context = int(ev.data.get("context_tokens") or 0) or self.outcome.last_context
                if int(ev.data.get("input_delta") or 0) > 0:
                    self.outcome.calls += 1
            elif ev.kind in TURN_WORK and self._pending == 0 and self.running:
                # a turn orq did not count (one more for messages that arrived while the last was running)
                self._pending = 1
                self._turn_done.clear()
            self._emit(ev)

    async def _answer_permission(self, data: dict) -> None:
        request_id = str(data.get("request_id") or "")
        answer: dict = {"behavior": "deny", "message": "Nadie puede aprobar permisos en esta sesión."}
        if self.permissions is not None:
            try:
                answer = await self.permissions(self.spec, data.get("request") or {})
            except Exception as exc:     # a faulty answer must still answer, or the agent waits forever
                answer = {"behavior": "deny", "message": f"orq no pudo resolver el permiso: {exc}"}
        respond = getattr(self.adapter, "permission_response", None)
        if self._proc is not None and respond is not None and request_id:
            await self._proc.send_line(respond(request_id, answer))
        if answer.get("behavior") != "allow":
            self.outcome.denials.append({"tool": data.get("tool"), "reason": answer.get("message", "")})
            self._emit(Ev(E.PERMISSION_DENIED, f"permiso rechazado: {data.get('tool')}",
                          {"tool": data.get("tool"), "id": request_id}))

    def _on_result(self, ev: Ev) -> None:
        d = ev.data
        o = self.outcome
        o.results += 1
        self.result_at = time.time()            # core/salud.py: a process that outlives its result
        o.ok = bool(d.get("ok"))
        o.text = d.get("text") or ""
        o.structured = d.get("structured")
        o.session_id = d.get("session_id") or o.session_id
        o.turns = max(o.turns, int(d.get("turns") or 0))
        o.cost_usd = max(o.cost_usd, float(d.get("cost_usd") or 0.0))
        o.cost_total_usd = max(o.cost_total_usd, float(d.get("cost_total_usd") or 0.0))
        o.input_tokens = max(o.input_tokens, int(d.get("input_tokens") or 0))
        o.output_tokens = max(o.output_tokens, int(d.get("output_tokens") or 0))
        o.input_total = max(o.input_total, int(d.get("input_total") or 0))
        o.output_total = max(o.output_total, int(d.get("output_total") or 0))
        o.cache_total = max(o.cache_total, int(d.get("cache_total") or 0))
        o.thinking_total = max(o.thinking_total, int(d.get("thinking_total") or 0))
        o.thinking_tokens = max(o.thinking_tokens, int(d.get("thinking_tokens") or 0))
        o.cache_read_tokens = max(o.cache_read_tokens, int(d.get("cache_read_tokens") or 0))
        o.end_reason = d.get("end_reason") or ""
        o.denials.extend(d.get("denials") or [])
        if not o.ok:
            o.error = d.get("error") or o.end_reason or "error"
        # A result ends every message sent so far: a CLI that gets a message while a turn runs (Claude Code)
        # folds it into that turn and answers all of them with one result. Counting one result per message
        # left the Maestro «busy» for good (more messages than results, and the phone kept offering «Detener»
        # under «LISTO · espera tu mensaje»). If the CLI does open another turn for
        # them, its first activity marks it busy again (TURN_WORK in _on_stdout).
        self._pending = 0
        if self._pending == 0:
            self._turn_done.set()
            if not self.spec.keep_open and self._proc is not None:
                # Nothing else to say: closing stdin lets the CLI exit on its own; if it does not, it is reaped.
                self._linger = asyncio.get_running_loop().create_task(self._reap_after_result())

    def _on_stderr(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        if self._raw_fh is not None:
            try:
                self._raw_fh.write("STDERR " + text + "\n")
            except OSError:
                pass
        low = text.lower()
        if low.startswith("error"):
            self.outcome.error = text
            self._emit(Ev(E.ERROR, shorten(text, 160), {"text": text}))
        else:
            self._emit(Ev(E.STDERR, shorten(text, 160), {"text": text}))

    async def _wait_exit(self) -> None:
        assert self._proc is not None
        code = await self._proc.wait()
        self._end_waits()
        if self._watchdog is not None:
            self._watchdog.cancel()
        o = self.outcome
        o.exit_code = code
        o.ended = time.time()
        if self._stop_reason:
            o.ok = False
            o.end_reason = self._stop_reason
            o.error = o.error or self._stop_reason
        elif o.results == 0:
            o.ok = False
            o.end_reason = o.end_reason or "sin resultado"
            o.error = o.error or f"el proceso terminó con código {code} sin entregar resultado"
        elif code not in (0, None) and o.ok and not self.spec.keep_open and not self._reaped:
            o.ok = False
            o.error = o.error or f"código de salida {code}"
        if self._raw_fh is not None:
            try:
                self._raw_fh.close()
            except OSError:
                pass
            self._raw_fh = None
        self._emit(Ev(E.EXIT, f"proceso terminado (código {code})", {
            "code": code, "ok": o.ok, "reason": o.end_reason, "error": o.error,
        }))
        self._turn_done.set()
        self._finished.set()

    async def _reap_after_result(self) -> None:
        """The run delivered its last result and was told there is nothing more: give its CLI a moment to
        exit, then end it and what it left running. (A closing agent can answer while a `find /` it ran in the
        background keeps its CLI alive, and the integration would hold its locks until the timeout.) The run
        counts as ended well: its result is in."""
        if self._proc is None:
            return
        await self._proc.close_stdin()
        try:
            await asyncio.wait_for(asyncio.shield(self._finished.wait()), self.linger_s)
            return
        except asyncio.TimeoutError:
            pass
        if self._finished.is_set() or not self.running:
            return
        self._reaped = True
        self._emit(Ev(E.STATUS, f"el agente entregó su resultado pero su proceso seguía vivo a los {self.linger_s:.0f} s: se cierra",
                      {"reaped": True}))
        await self._proc.kill_tree()

    def _end_waits(self) -> None:
        """No `orq lock reserve --wait` of its agent outlives its turn, nor a lock it reserved and did not give back."""
        if not self._lock_project:
            return
        from . import locks

        try:
            locks.end_waits(self._lock_project, self.spec.ticket_id, self.spec.agent_id)
        except Exception:
            pass                        # a run always ends
        try:
            left = locks.end_turn(self._lock_project, self.spec.ticket_id, self.spec.agent_id)
        except Exception:
            return                      # it ends by its own time (ordenes.cerrojos.AGENT_LOCK_MIN)
        if left:
            self._emit(Ev(E.STATUS, f"el agente acabó sin devolver {', '.join(left)}: orq lo devuelve", {"locks": left}))

    def _look_at_locks(self) -> None:
        """Whether its agent waits for a lock now, and whether that stops its clock. A file that cannot be read says
        no: the clock runs."""
        if not self._lock_project:
            return
        from . import locks

        try:
            self.lock_wait, self._paused = locks.agent_wait(self._lock_project, self.spec.ticket_id, self.spec.agent_id,
                                                            self._lock_names)
        except Exception:
            self.lock_wait, self._paused = None, False

    async def _watch(self) -> None:
        """End the turn when its time is up. The time in the queue of a lock is counted apart, with its own top."""
        look = float(os.environ.get("ORQ_LOCK_LOOK_S", LOCK_LOOK_S))
        worked, last = 0.0, time.monotonic()
        while True:
            left = max(0.0, self._limit_s - worked) if self._limit_s and not self._paused else look
            try:
                await asyncio.sleep(min(left, look) if self._lock_project else left)
            except asyncio.CancelledError:
                return
            now = time.monotonic()
            waited = self._paused
            self._look_at_locks()
            # a stretch counts as waiting when it was waiting at either end: a turn is never cut for a wait
            if waited or self._paused:
                self.outcome.lock_wait_s += now - last
            else:
                worked += now - last
            last = now
            if not self.running:
                return
            if self.outcome.lock_wait_s >= self._lock_max_s:
                reason = f"{LOCK_WAIT_REASON} {self._lock_max_s / 60:g} min"
                self._emit(Ev(E.ERROR, reason, {"lock_wait": True}))
                await self.stop(reason)
                return
            if self._limit_s and not self._paused and worked >= self._limit_s:
                self._emit(Ev(E.ERROR, f"tiempo máximo superado ({self._limit_s:.0f} s)", {"timeout": True}))
                await self.stop("tiempo agotado")
                return
