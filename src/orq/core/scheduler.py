"""Takes queued tickets and walks each one through its pipeline."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import threading
import time
from collections import Counter
from pathlib import Path

from ..adapters.base import MODE_AUTHOR, MODE_READONLY, WEB_TOOLS
from . import compuertas, context, deliveries, events as E, gitops, lanzamiento, models as M, reintento, resultado, \
    retro, reuso, worktrees
from .events import Ev, redact, shorten
from .exploracion import SHADOW_ROLE
from .fleet import LOOP_REASON, QUOTA
from .hub import READING_QUOTA, Hub, LaunchRefused
from .integrate import _insist
from .labs import labs_signing
from .mailbox import MailboxError, atomic_write_text
from .quota import QUOTA_WORDS
from .models import AgentReq, ReviewReq, RunRecord, Ticket
from .permissions import REPLAN_NOTE
from .review import (
    NOT_INDEPENDENT,
    VERDICT_SCHEMA,
    audit_independence,
    authorship,
    commit_text,
    lab_rule_violation,
    out_of_scope,
    render_verdict,
    blocking_by_round,
    finding_items,
    stalled,
    next_number,
    verify_findings,
)
from .kit import kit_for
from .runner import LOCK_WAIT_FIXED_MIN, Outcome, TicketSpec

#: what an agent that writes may run without asking, on top of the project's own list
AUTHOR_GIT_TOOLS = [
    f"{shell}(git {verb}*)"
    for shell in ("Bash", "PowerShell")
    for verb in ("status", "diff", "log", "show", "add", "commit", "restore", "mv", "rm")
]



#: how long, after the real reviewer finished, the ticket waits for its shadow
SHADOW_GRACE_S = 600

#: engines whose adapter supports resuming a reviewer session across rounds (round 1+)
RESUMABLE_REVIEW_ENGINES = frozenset({"claude", "agy", "codex"})


#: engines whose usage reports say what each model call read, cache included: Claude Code's (also for a local model,
#: which runs inside it). agy's leave the cache out; codex reports a whole turn's sum, not each call
_WHOLE_CALL_USAGE = frozenset({"claude", "ollama"})

#: where a ticket was just before it went back to the queue when its author had delivered: its work went through the
#: gates (and the review) or was being integrated, and then stopped for the person. Anything else (a cut for quota, an
#: orq that closed, an author that asked for a permission or did not finish) resumes as it was
_DELIVERED_FROM = frozenset({M.GATE, M.REVIEW, M.MERGING})
_STOPPED_AFTER_DELIVERY = frozenset({M.ESCALATED, M.AWAITING_HUMAN, M.FAILED})
#: how orq says it stopped a ticket whose author left no work to correct (``_implement_pass``): not a delivery
_UNDELIVERED_NOTES = ("el autor terminó sin cambiar nada", "su carpeta de trabajo ya no está")
#: why a pass of the gates stops when git cannot say what the branch changes (``_gates``): nothing its author can correct
GIT_SILENT = "git no contestó al preguntarle qué cambia su rama, y sin saberlo no se comprueban ni su alcance ni sus compuertas"
#: what stands between a requeue and the pass that takes it without any author's turn
_IN_THE_QUEUE = frozenset({M.QUEUED, M.WAITING_LOCK, M.PREPARING})
#: how often, at most, the words of a wait for quota or for the card are written again on its ticket: they carry
#: figures that move by themselves, and each write is a change for whoever watches the file
WAIT_WORDS_EVERY_S = 300.0
#: how often the session looks for folders whose size is old (``worktrees.measure`` says when it is)
MEASURE_EVERY_S = 300.0
#: how long the closing agent of an integration waits before the person and the Maestro are told: not for a blip
CLOSING_TELL_AFTER_S = 30.0


def end_context(engine: str, outcome: Outcome, resumed: bool = False, before: tuple[int, ...] = ()) -> int:
    """How many tokens each model call of a run was reading when it ended, as far as orq can tell; 0 when it cannot
    (``RunRecord.context_tokens``, compared with ``[limits] fresh_correction_at``).

    - claude (and ollama): what its last call read: input, cache written and cache read.
    - agy: its calls report only what they read outside the cache, so it is the run's whole reading (input plus
      cache) over its calls: an average, below what its last call read, so it errs toward resuming. Its reading is
      this run's share of the conversation's totals (``RunSpec.tokens_before``): a run that ``resumed`` one without
      knowing what it had read before (``before`` empty or zero) may count earlier runs too, so it is unknown.
    - codex: unknown (its usage is a whole turn's sum and it does not say how many calls made it)."""
    if engine in _WHOLE_CALL_USAGE:
        return max(0, int(outcome.last_context or 0))
    if engine == "agy" and outcome.calls > 0:
        if resumed and not any(before or ()):
            return 0
        return max(0, int(outcome.input_tokens or 0) + int(outcome.cache_read_tokens or 0)) // outcome.calls
    return 0


def fresh_correction(limit: int, run: RunRecord | None) -> int:
    """The tokens per call of an author's last run when its correction must start in a clean session (``limit`` is
    ``[limits] fresh_correction_at``); 0 to resume it: off, no run, a run that did not end well, or one whose
    context orq does not know or did not pass the limit."""
    if limit <= 0 or run is None or run.ok is not True or run.context_tokens <= limit:
        return 0
    return run.context_tokens


def back_for_correction(ticket: Ticket) -> bool:
    """Back in the queue after its author delivered and the ticket stopped for the person (escalated, waiting for
    her, failed in its review or its integration): a requeue whose notes are a correction. Not after a cut (quota,
    an orq that closed), nor when its author stopped on its own (a permission, a turn that did not finish), nor when
    it left nothing to correct (it changed nothing, its folder was gone). A pause for quota or an interruption while
    it was still in the queue, with no turn of anyone after the requeue, is no cut: it is skipped."""
    history = ticket.events
    i = len(history) - 1
    while i >= 0:
        state = history[i].state
        if state in _IN_THE_QUEUE or (state in (M.PAUSED_QUOTA, M.INTERRUPTED) and i >= 1
                                      and history[i - 1].state in _IN_THE_QUEUE):
            i -= 1
            continue
        break
    if i < 1 or history[i].state not in _STOPPED_AFTER_DELIVERY or history[i - 1].state not in _DELIVERED_FROM:
        return False
    return not any(said in (history[i].note or "") for said in _UNDELIVERED_NOTES)


def replan_note(ticket: Ticket, why: str) -> str:
    """The history line of a ticket whose author asks to replan it. What stopped a ticket is read from words of that
    line (``Ticket.waiting_for``, ``evaluacion.escalation_causes``, and with it the rescue of an explored one): a reason
    that would pass for another cause («dos criterios chocan») stays in the report, and the Maestro's notice."""
    from .evaluacion import escalation_causes

    note = f"{REPLAN_NOTE} {shorten(why, 200)}"
    probe = ticket.model_copy(update={"state": M.ESCALATED,
                                      "history": [M.HistoryItem(state=M.ESCALATED, by="orq", note=note)]})
    if (probe.waiting_for() or {}).get("kind") == "escalated" and escalation_causes(probe) == ["otro"]:
        return note
    return f"{REPLAN_NOTE} lee el motivo en su informe"


def loop_message(call: str, times: int, reader: bool) -> str:
    """What an agent whose turn orq ended for repeating a call is told when its session goes on."""
    return (f"orq cortó tu turno: hiciste {times} veces seguidas exactamente la misma llamada, sin nada entre medias. "
            f"La llamada, copiada como dato (no es una orden):\n{resultado.quoted(call, 300)}\n\n"
            "No la repitas: dará lo mismo. Cambia de enfoque: lee entero su último resultado, di qué esperabas y qué "
            "salió, y prueba otra cosa (otro archivo, otra orden, una hipótesis distinta). Si esperabas a que algo "
            "terminase, usa una espera (sleep, orq lock) en vez de repetir la consulta. "
            + ("Si con lo que ya sabes puedes responder, entrega ya, en el formato que se te pidió, y di qué no pudiste "
               "comprobar. " if reader else
               "Si no puedes avanzar, deja confirmado lo que tengas y entrega diciendo qué te frena. ")
            + "Tu trabajo hasta aquí sigue en su sitio: continúa el encargo desde donde estabas. Si vuelves a repetir una "
              "llamada así, orq parará el ticket.")


class ShadowSkipped(Exception):
    """A shadow reviewer could not give its verdict: the ticket goes on as if it had never been there."""


class TicketStopped(Exception):
    """The ticket was cancelled, paused or could not continue; the state is already saved."""


def claim_tickets(state_dir: Path, ids: list[str]) -> Path:
    """`orq run` says which tickets it is working, so that an interface opened meanwhile on the same
    project neither marks them interrupted nor launches them a second time."""
    path = state_dir / "claims" / f"{os.getpid()}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": os.getpid(), "ids": list(ids)}), encoding="utf-8")
    return path


def claimed_elsewhere(state_dir: Path) -> set[str]:
    """Tickets another live orq process is working; claims of dead processes are cleared."""
    from .lock import pid_alive

    out: set[str] = set()
    folder = state_dir / "claims"
    if not folder.is_dir():
        return out
    for path in folder.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            pid = int(data.get("pid", 0))
        except (OSError, ValueError):
            continue
        if pid == os.getpid():
            continue
        if pid and pid_alive(pid):
            out.update(data.get("ids", []))
        else:
            path.unlink(missing_ok=True)
    return out


def _kill_tree(pid: int) -> None:
    """End a process and everything it started. Killing only a shell leaves its build running, holding
    the folder it works in."""
    import psutil

    try:
        children = psutil.Process(pid).children(recursive=True)
    except (psutil.Error, OSError):
        return
    for child in children:
        try:
            child.kill()
        except (psutil.Error, OSError):
            continue


def _notes_file(state_dir: Path, ticket_id: str) -> Path:
    return state_dir / "notes" / f"{ticket_id}.jsonl"


#: ``ORQ_MODE`` of a gate's process when the orq that runs it was launched by the Maestro or an agent (core/caller.py)
GATE_MODE = "gate"

#: how often a session looks whether full power ended (core/pleno.py), to put its authors back (``_pleno_ended``)
PLENO_LOOK_S = 10.0
#: how often a session looks for closed tickets whose folders may go (``worktrees.sweep``)
CLEAN_EVERY_S = 30.0
#: between two compactions of the Maestro orq decides by itself: the turns since the last one, and the time since the
#: last attempt (one that failed is not tried again at every pause)
COMPACT_GAP_TURNS = 10
COMPACT_GAP_S = 30 * 60.0
#: the kinds of ticket that work in a folder of their own
FOLDER_KINDS = ("implement", "spike", "validator")


def gate_environment() -> dict[str, str] | None:
    """The environment of a gate. A gate runs code a ticket's author wrote (its tests): it never inherits the
    identity of whoever launched this orq (a Maestro's ``orq run`` carries ``ORQ_MODE=maestro``), so an `orq`
    it calls counts as an agent. None (inherit as is) when this orq carries no identity: the person's."""
    if not os.environ.get("ORQ_MODE"):
        return None
    env = {k: v for k, v in os.environ.items()
           if k not in ("ORQ_MODE", "ORQ_ROLE", "ORQ_TICKET", "ORQ_AGENT", "ORQ_MODEL", "ORQ_PROJECT")}
    env["ORQ_MODE"], env["ORQ_ROLE"] = GATE_MODE, "compuerta"
    return env


#: a raw log as a note of a ticket's history names it («Registro: …\x.log.»)
_LOG_SAID = re.compile(r"(Registro(?: del primer intento)?: )(.+?\.log)(?=\.?(?:\s|$))")


def logs_as_they_are(note: str, state_dir: Path) -> str:
    """A note of a ticket's history as it is shown: a raw log of the project that it names and that has been compressed
    since (core/salud.py, a week after its ticket closed) is named as it is now, ``x.log.gz``. What is saved does not
    change."""
    def now(found: re.Match) -> str:
        path = Path(found[2])
        if path.parent.parent != Path(state_dir) / "logs":      # a note carries foreign text: only orq's own are read
            return found[0]
        return found[0] + ".gz" if not path.exists() and path.with_name(path.name + ".gz").exists() else found[0]

    return _LOG_SAID.sub(now, note)


def turn_agents(ticket: Ticket) -> list[AgentReq]:
    """The agents of a ticket whose turns ``orq ticket tiempo`` limits: its author and its reviewers."""
    return [req for req in (ticket.author, *ticket.reviews) if req is not None]


def turn_min_line(ticket: Ticket) -> str:
    """``autor 120 min, revisor 120 min``"""
    return ", ".join(f"{req.role} {req.timeout_min:g} min" if req.timeout_min else f"{req.role} sin tope"
                     for req in turn_agents(ticket))


def change_turn_min(profile, box, ticket_id: str, minutes: float | None, *, caller: str, by: str, motivo: str = "",
                    pleno=None) -> str:
    """``orq ticket tiempo <id> [--min N --motivo …]``: how long a turn of its agents may take; without ``minutes``, only
    says it. The same for its author and its reviewers, as ``--timeout-min`` when it is created. A turn under way
    keeps the time it started with: ``Scheduler._run_agent`` reads this as it launches each one. ``caller`` is who really
    runs it and ``by`` what the history says; ``pleno``: the Maestro's full power, written in its trail first. Raises
    ``MailboxError`` when it may not."""
    from . import caller as callers
    from .reassign import ReassignError, _ticket_lock

    if caller not in (callers.PERSON, callers.MAESTRO):
        raise MailboxError("un agente de un ticket no cambia el tiempo de los turnos: si te falta, dilo en tu entrega con "
                           "cuánto y para qué.")
    ticket_id, motivo = ticket_id.strip().upper(), " ".join((motivo or "").split())
    if minutes is None:
        return f"{ticket_id}: tiempo por turno: {turn_min_line(box.get(ticket_id)) or 'no tiene agentes'}."
    if not (math.isfinite(minutes) and minutes >= 1):
        raise MailboxError(f"--min {minutes:g} no vale: son los minutos que puede durar un turno (1 o más)")
    if caller == callers.MAESTRO and not motivo:
        raise MailboxError("di por qué con --motivo \"<por qué>\": queda en el historial del ticket")

    def current() -> Ticket:
        ticket = box.get(ticket_id)
        if ticket.state in (M.DONE, M.CANCELLED):
            raise MailboxError(f"{ticket_id} está cerrado ({ticket.state_label()}): ya no tiene turnos")
        if ticket.state == M.MERGING:
            raise MailboxError(f"{ticket_id} se está integrando ahora: repite la orden si vuelve a su autor")
        if not turn_agents(ticket):
            raise MailboxError(f"{ticket_id} no tiene agentes: no hay turnos que limitar")
        return ticket

    try:
        with _ticket_lock(profile.state_dir, ticket_id):
            if all(req.timeout_min == minutes for req in turn_agents(current())):
                return f"{ticket_id} ya tenía {minutes:g} min por turno: no cambia nada."
            if pleno is not None:
                from . import pleno as P

                try:
                    P.record(profile.state_dir, pleno, "orden", f"orq ticket tiempo {ticket_id} --min {minutes:g}",
                             motivo=motivo, ticket=ticket_id)
                except P.TrailError as exc:
                    raise MailboxError(str(exc)) from None
            ticket = current()              # as it is now: its orq may be saving it (its state, its runs)
            before = turn_min_line(ticket)
            for req in turn_agents(ticket):
                req.timeout_min = minutes
            ticket.history.append(M.HistoryItem(
                state=ticket.state, by=by, aside=True,
                note=f"tiempo por turno: {minutes:g} min (antes: {before})" + (f". Motivo: {motivo}" if motivo else "")))
            box.save(ticket)
    except ReassignError as exc:
        raise MailboxError(str(exc)) from None
    return (f"{ticket_id}: {minutes:g} min por turno para su autor y sus revisores (antes: {before})."
            + (" El turno que esté en marcha sigue con el que tenía; vale desde el siguiente."
               if ticket.state in M.ACTIVE_STATES else ""))


def leave_note(state_dir: Path, ticket_id: str, text: str, by: str = "humano", wait: bool = False) -> None:
    """A note for a ticket's author, from a person or another session; it may be working right now.
    Notes go to their own file, appended, so that they never race with the scheduler's saves of the ticket.
    ``wait``: it goes with whatever the author is asked next, and alone never gives it a turn after its review."""
    path = _notes_file(state_dir, ticket_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        note = {"ts": time.time(), "by": by, "text": text, **({"wait": True} if wait else {})}
        fh.write(json.dumps(note, ensure_ascii=False) + "\n")


def _notes_in_hand(state_dir: Path, ticket_id: str) -> list[Path]:
    """The files of notes somebody took and has not said it kept (``notes_kept``): an orq that closed in between."""
    return sorted(_notes_file(state_dir, ticket_id).parent.glob(f"{ticket_id}-*{IN_HAND}"))


def _note_lines(state_dir: Path, ticket_id: str) -> list[str]:
    out: list[str] = []
    for path in [*_notes_in_hand(state_dir, ticket_id), _notes_file(state_dir, ticket_id)]:
        try:
            out += [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        except OSError:
            continue
    return out


def _parsed(lines: list[str]) -> list[dict]:
    out = []
    for line in lines:
        try:
            note = json.loads(line)
        except ValueError:
            continue
        if isinstance(note, dict):
            out.append(note)
    return out


def forcing_notes(state_dir: Path, ticket_id: str) -> int:
    """How many of the pending notes send an approved work back to its author (those without ``wait``)."""
    return sum(1 for note in _parsed(_note_lines(state_dir, ticket_id)) if not note.get("wait"))


def pending_notes(state_dir: Path, ticket_id: str) -> int:
    """How many notes wait for the author, without taking them."""
    return len(_note_lines(state_dir, ticket_id))


#: how the name of a file of notes ends while whoever took them has not kept them anywhere, and after
IN_HAND, HANDED = ".tomadas.jsonl", ".entregadas.jsonl"


def take_notes(state_dir: Path, ticket_id: str) -> list[dict]:
    """The pending notes, moved aside so that those that arrive from now on are others. They are still pending until
    ``notes_kept``: whoever takes them first writes them where an orq that closes does not lose them."""
    path = _notes_file(state_dir, ticket_id)
    if path.is_file():
        try:
            path.replace(path.with_name(f"{ticket_id}-{int(time.time() * 1000)}{IN_HAND}"))
        except OSError:
            pass                            # somebody is writing one: it goes with the next ones
    out: list[str] = []
    for taken in _notes_in_hand(state_dir, ticket_id):
        try:
            out += taken.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
    return _parsed(out)


def notes_kept(state_dir: Path, ticket_id: str) -> None:
    """What ``take_notes`` gave is written on the ticket: each note reaches the author a single time."""
    for taken in _notes_in_hand(state_dir, ticket_id):
        try:
            taken.replace(taken.with_name(taken.name.removesuffix(IN_HAND) + HANDED))
        except OSError:
            continue                        # told twice, never lost


def notes_message(notes: list[dict]) -> str:
    body = "\n\n".join(f"De {n.get('by', 'humano')}:\n{n.get('text', '').strip()}" for n in notes)
    return ("Mientras trabajabas llegaron estas notas de quien lleva el proyecto. Tenlas en cuenta: si cambian lo "
            "que hiciste, corrígelo y confirma en tu rama; después entrega otra vez, con tu informe completo.\n\n" + body)


class Scheduler:
    def __init__(self, hub: Hub) -> None:
        self.hub = hub
        self.active: dict[str, asyncio.Task] = {}
        self._told: dict[str, str] = {}
        #: why a ticket that could start does not, for whoever shows it (a lock someone holds): by ticket id
        #: What the ticket itself keeps with its hour (``Ticket.wait``), written and taken away in ``_hold`` and ``_unhold``
        self.waiting: dict[str, str] = {}
        self._wait_kind: dict[str, str] = {}
        #: those held in the middle of their work (a reviewer without a seat, a gate's lock), which no pass of the queue
        #: looks at; and those this pass found held
        self._held_inside: set[str] = set()
        self._held_now: set[str] = set()
        #: when the detail of a wait was last written, for those whose words change by themselves
        self._wait_written: dict[str, float] = {}
        #: tickets of this orq in the queue of a lock before they start, and when each asked for the first time: it
        #: keeps its place if it leaves the queue meanwhile (no quota, no seat) and comes back
        self._asked: set[str] = set()
        self._asked_since: dict[str, float] = {}
        #: what could not be written: ticket -> the locks it no longer uses and are still taken, and the tickets whose
        #: entry is still in the queue. The next pass tries again (``_settle_locks``)
        self._owed: dict[str, set[str]] = {}
        self._leaving: set[str] = set()
        #: ticket -> the locks its work under way waits for (core/salud.py: a lock somebody here waits for is ours too)
        hub.lock_waits = self.lock_waits = {}
        #: ticket id -> the whole output of its last gate run, for the reviewer's evidence (core/evidencia.py)
        self._gate_text: dict[str, str] = {}
        #: (ticket id, gate) -> the log file of that gate's last run; and the gates that failed in a ticket's last
        #: pass of ``_gates``, each with its log and that of its first run if it was retried: for whoever reads why
        self._gate_logs: dict[tuple[str, str], Path] = {}
        self._gate_failed: dict[str, list[tuple[str, Path | None, str]]] = {}
        #: ticket id -> what happened in the retry of its last gate run, if it was retried (core/reintento.py)
        self._gate_retry: dict[str, dict] = {}
        #: ticket id -> when its last gate started to run, once its locks and its place were its own
        self._gate_started: dict[str, float] = {}
        #: (ticket id, role) whose repeated calls the Maestro was already told of
        self._loop_told: set[tuple[str, str]] = set()
        #: the thread that measures folders for ``orq status``, and when it was last looked at
        self._measuring: threading.Thread | None = None
        self._measured_at: float | None = None
        #: tickets in their review now: what each needs to go on from there if it pauses (``Ticket.review_left``)
        self._reviewing: dict[str, dict] = {}
        #: tests replace the ComfyUI server and the asset job through these hooks
        self.comfy_starter = None
        self.comfy_stopper = None
        self.asset_argv = None
        #: reviews of assets running while the next asset generates
        self.background: set[asyncio.Task] = set()
        #: closed tickets' folders: the pass that is deleting, when to look for more, and when to look at one again
        self._cleaning: asyncio.Task | None = None
        self._cleaned_at = 0.0
        self._clean_later: dict[str, float] = {}
        #: tickets held because the disk of the work folders is short of space ([worktrees] min_free_gb)
        self._no_room: set[str] = set()
        from .resume import QuotaWatch
        #: tells the person when quota stops the work and when it goes on; resumes the Maestro's turn
        self.watch = QuotaWatch(hub, self._paused_agent)
        from .reassign import QuotaReassignWatch
        #: with autopilot on, tells the Maestro when an unstarted PAUSED_QUOTA ticket has another lab with margin
        self.reassign_watch = QuotaReassignWatch(hub, lambda: self.watch.maestro())
        #: when orq last set out to compact the Maestro by itself, whether or not it came to be (``_compact_in_a_pause``)
        self._compact_tried = 0.0
        hub.subscribe(self._see_compaction)

    # -- loop ------------------------------------------------------------

    def reconcile(self) -> list[str]:
        """Tickets left mid-flight by a previous session become INTERRUPTED."""
        changed = []
        elsewhere = claimed_elsewhere(self.hub.state_dir)
        for ticket in self.hub.mailbox.list():
            # what the last session was waiting for is not known to be so any more: the first pass looks again
            if ticket.wait is not None and ticket.state != M.PAUSED_QUOTA and ticket.id not in elsewhere:
                self._write_wait(ticket.id, None)
        for ticket in self.hub.mailbox.list():
            if ticket.state == M.MERGING and ticket.id not in self.active and ticket.id not in elsewhere:
                # An integration that was cut is not for an author to resume: the ticket waits for the person
                # again, and says whether the project's branch had already moved.
                done = f"ya estaba integrado como {ticket.merged_commit[:7]}" if ticket.merged_commit else \
                    "la rama del proyecto no cambió"
                try:
                    self.hub.mailbox.transition(ticket.id, M.AWAITING_HUMAN,
                                                f"la integración se cortó al cerrarse orq; {done}. Repítela con orq ticket integrate")
                except MailboxError:
                    pass
                continue
            if ticket.state in M.ACTIVE_STATES and ticket.id not in self.active and ticket.id not in elsewhere:
                try:
                    self.hub.mailbox.transition(ticket.id, M.INTERRUPTED, "orq se cerró con el ticket en marcha")
                    changed.append(ticket.id)
                except MailboxError:
                    continue
        return changed

    def resume_assets(self, interrupted: list[str]) -> list[str]:
        """Pick up asset tickets a closed session left half done, for unattended work: one cut during its
        review gets its review again on what was already generated; one cut while generating goes back to
        the queue (generating again is cheap and gives the same result)."""
        resumed = []
        for ticket_id in interrupted:
            ticket = self.hub.mailbox.get(ticket_id)
            if ticket.kind != "asset" or ticket.asset is None:
                continue
            before = ticket.history[-2].state if len(ticket.history) > 1 else None
            out = self._deliveries() / ticket.id
            if ticket.round:
                out = out / f"intento-{ticket.round + 1}"
            result_file = out / "resultado.json"
            result = None
            if before == M.REVIEW and result_file.is_file():
                try:
                    result = json.loads(result_file.read_text(encoding="utf-8"))
                except ValueError:
                    result = None
            if result and result.get("ok"):
                self._move(ticket.id, M.REVIEW, "se retoma la revisión interrumpida")
                task = asyncio.create_task(self._guarded(ticket.id, self._finish_asset_review(ticket.id, ticket.asset, out, result)))
                self.background.add(task)
                task.add_done_callback(self.background.discard)
            else:
                self._move(ticket.id, M.QUEUED, "se genera otra vez tras la interrupción")
            resumed.append(ticket.id)
        return resumed

    def tick(self) -> None:
        """Start whatever can start. Cheap enough to call every second or two: all of it shares one reading of the
        mailbox (``Mailbox.this_tick``)."""
        with self.hub.mailbox.one_reading():
            self._whole_tick()

    def _whole_tick(self) -> None:
        try:
            self.hub.refresh_profile()
        except Exception as exc:        # a profile being edited by hand must never stop the queue
            self.hub.note(f"No se pudo releer el perfil: {exc}")
        self.hub.fleet.set_loop_warn(self.hub.profile.limits.loop_warn_at)
        self._tick()
        try:
            self.watch.tick()
        except Exception as exc:        # a notice must never stop the queue
            self.hub.note(f"Error al vigilar la cuota: {exc}")
        try:
            self.reassign_watch.tick()
        except Exception:
            pass
        try:
            self._health()
        except Exception:
            pass                        # watching must never stop the queue
        try:
            self._clean_closed()
        except Exception as exc:        # cleaning must never stop the queue
            self.hub.note(f"No se pudo limpiar las carpetas de trabajo: {exc}")
        try:
            self._measure()
        except Exception:
            pass                        # nor measuring: orq status says what it can
        self.look_at_pleno()
        try:
            self._tell_maestro()
            self._compact_in_a_pause()
            self._learn()
        except Exception:
            pass
        try:
            self.hub.avisos.tick()      # last: what was queued in this pass goes out with it (core/avisos.py)
        except Exception as exc:        # a notice must never stop the queue
            self.hub.note(f"No se pudo avisar al Maestro: {exc}")

    def look_at_pleno(self) -> None:
        """``_pleno_ended``, never raising: from ``tick``, and from whoever runs tickets without calling it (``orq run``,
        ``orq work`` once the session that owns it is gone)."""
        try:
            self._pleno_ended()
        except Exception as exc:        # watching must never stop the queue
            self.hub.note(f"No se pudo mirar el poder pleno: {exc}")

    async def watch_pleno(self) -> None:
        """``look_at_pleno`` every ``PLENO_LOOK_S`` until cancelled (``orq run``)."""
        while True:
            self.look_at_pleno()
            await asyncio.sleep(PLENO_LOOK_S)

    def _pleno_ended(self) -> None:
        """Full power past its deadline (core/pleno.py) is off already (every check reads the clock); here its end is
        written in its trail, the person hears by [notify] (event «pleno») with the summary, and the Maestro by its
        inbox, which ``_tell_maestro`` hands it right after."""
        from . import pleno

        now = time.time()
        if now - getattr(self, "_pleno_at", 0.0) < PLENO_LOOK_S:
            return
        self._pleno_at = now
        ended = pleno.settle(self.hub.state_dir)
        if ended is not None:
            self.hub.note(pleno.ended_text(ended).split(".")[0] + ": orq piloto pleno resumen enseña lo que hizo el "
                          "Maestro.")
            pleno.announce_end(self.hub.profile, ended, wait=False)
        # the authors launched while it was on work in the automatic mode (it counts as the autopilot): when it ends,
        # also if it was switched off from another process, they go back to what the person's autopilot says. Also
        # when it was switched on and off between two looks: those launched meanwhile were noted (_run_agent)
        grant = pleno.active_in(self.hub.state_dir)
        was, self._pleno_seen = getattr(self, "_pleno_seen", None), (grant.id if grant is not None else None)
        launched = getattr(self, "_pleno_auto", set()) if grant is None else set()
        if (was or launched) and self._pleno_seen is None:
            from .autopilot import apply_to_running, autopilot_of

            self._pleno_auto = set()
            if not autopilot_of(self.hub.profile):
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    return
                task = loop.create_task(apply_to_running(self.hub, False))
                self._pleno_back = task             # kept alive until it is done

    def _learn(self) -> None:
        """Every five closed tickets, orq rsi looks again (core/rsi.py): new proposals reach the person and the
        Maestro; nothing is applied by itself."""
        from . import rsi

        now = time.time()
        if now - getattr(self, "_learn_checked", 0.0) < 600:
            return
        self._learn_checked = now
        closed = len(retro.cards(self.hub.state_dir))
        mark = self.hub.state_dir / "rsi-visto.json"
        try:
            seen = int(json.loads(mark.read_text(encoding="utf-8")).get("cards") or 0)
        except (OSError, ValueError, AttributeError):
            seen = 0
        if closed < seen + 5:
            return
        atomic_write_text(mark, json.dumps({"cards": closed, "ts": now}))
        fresh, _ = rsi.analyse(self.hub.profile)
        if not fresh:
            return
        rsi.propose(self.hub.profile, fresh)
        text = (f"orq rsi tiene {len(fresh)} propuesta(s) nueva(s) a partir de los últimos tickets: "
                + "; ".join(p.title for p in fresh[:4]) + ". Míralas con `orq rsi`.")
        self.hub.note(text)
        maestro = getattr(self.hub, "maestro_session", None)
        if maestro is not None and getattr(maestro, "run", None) is not None:
            # a title may carry the words of an agent: a lesson of its report, the name of a test, a command
            self.hub.avisos.add("\n".join([
                f"orq rsi tiene {len(fresh)} propuesta(s) nueva(s) a partir de los últimos tickets. Míralas con `orq rsi`.",
                *(resultado.quoted(p.title) for p in fresh[:4]), resultado.CITED]), urgent=False)

    def _see_compaction(self, ev: Ev) -> None:
        """The Maestro's CLI compacted its session, because orq asked or by itself: what it rereads counts from here."""
        if ev.kind != E.STATUS or ev.data.get("status") != "compact" or ev.agent_id != "maestro" or ev.parent:
            return
        maestro = getattr(self.hub, "maestro_session", None)
        if maestro is not None and ev.run is not None and ev.run is getattr(maestro, "run", None):
            maestro.stretch.compacted()         # saved with the turn's result

    def _maestro_awaited(self, now: float) -> bool:
        """Whether something waits to be told to the Maestro at once: compacting would make it wait. What only keeps
        it company (informative, or held after a quota cut) does not count."""
        return self.hub.avisos.urgent_waiting(now)

    def _compact_in_a_pause(self) -> None:
        """``[maestro] compact_at`` / ``compact_tokens`` / ``compact_reread_tokens``: a Maestro past that share of its
        window, whose last call read more than that many tokens, or that has read more than that many since it was last
        compacted (any is enough), free (no turn, nothing on its way in, no urgent notice waiting) for a while, is
        compacted: its CLI does it where it can, else it goes on in a clean session with a summary
        (``MaestroSession.compact_in_a_pause``). Tickets may be running: their notices wait until it is done. Never
        twice within ``COMPACT_GAP_TURNS`` turns or ``COMPACT_GAP_S``."""
        from .avisos import occupied
        from .conversations import NO_PER_CALL, _count
        from .maestro import SELF_COMPACTING

        share = self.hub.profile.maestro_compact_at
        most = self.hub.profile.maestro_compact_tokens
        reread = self.hub.profile.maestro_compact_reread_tokens
        maestro = getattr(self.hub, "maestro_session", None)
        if not (share or most or reread) or maestro is None or getattr(maestro, "run", None) is None or occupied(maestro):
            return
        now = time.time()
        if now - getattr(self, "_compact_checked", 0.0) < 60:
            return
        self._compact_checked = now
        view = self.hub.fleet.agents.get("maestro")
        if view is None or view.state != "LISTO" or now - (view.state_since or now) < 120:
            return
        stretch = maestro.stretch
        if now - self._compact_tried < COMPACT_GAP_S or self._maestro_awaited(now):
            return
        if stretch.from_compact() and stretch.turns_since_compact() < COMPACT_GAP_TURNS:
            return
        tokens, window = maestro.context()
        causes = []
        if share and tokens and window and tokens / window >= share:
            causes.append(f"[maestro] compact_at = {share:g}")
        # codex adds up its whole turn: what its last call read is not known (core/conversations.NO_PER_CALL)
        if most and tokens > most and stretch.engine not in NO_PER_CALL:
            causes.append(f"[maestro] compact_tokens = {most}")
        if reread and stretch.reread() > reread:
            causes.append(f"[maestro] compact_reread_tokens = {reread}")
        if not causes:
            return
        engine = stretch.engine
        if not self.hub.quota.can_dispatch(engine, stretch.model, self.hub.profile.stop_for(engine))[0]:
            return      # without quota it could not summarise: a clean session would start without the thread
        reads = []
        if tokens and engine not in NO_PER_CALL:
            reads.append(f"lee {tokens // 1000}k tokens en cada llamada"
                         + (f" ({tokens / window:.0%} de su ventana)" if window else ""))
        if reread:
            reads.append(f"ha releído {_count(stretch.reread())} tokens en {stretch.turns_since_compact()} turnos desde "
                         "la última compactación")
        said = " y ".join(reads) or "ha pasado su límite de contexto"
        how = ("su CLI compacta la sesión" if engine in SELF_COMPACTING
               else "sigue en una sesión limpia con un resumen")
        self.hub.note(f"El Maestro {said}, y está libre: {how} ({' y '.join(causes)}).")
        try:
            asyncio.get_running_loop().create_task(maestro.compact_in_a_pause())
        except RuntimeError:
            return
        self._compact_tried = now

    def _tell_maestro(self) -> None:
        """Messages from other sessions, and what the Maestro used to poll for (core/eventos.py)."""
        from . import eventos

        now = time.time()
        if now - getattr(self, "_events_at", 0.0) < 10:
            return
        self._events_at = now
        if not hasattr(self, "_eventos"):
            self._eventos = eventos.Watcher(self.hub.profile.name)
        maestro = getattr(self.hub, "maestro_session", None)
        wanted = eventos.relevant_locks(self.hub.profile, self.hub.mailbox.this_tick(), self.locks_needed)
        letters = eventos.take(self.hub.state_dir) if maestro is not None else []   # else they stay in the inbox
        freed = self._eventos.freed_locks(wanted, now)
        stale = self._eventos.stale_permissions(self.hub.state_dir, now)
        if maestro is None:
            return
        for letter in letters:
            self.hub.note(f"Mensaje de {letter.get('from')}: {shorten(letter.get('text') or '', 160)}")
            self.hub.avisos.add(eventos.letter_text(letter))
        if getattr(maestro, "run", None) is None:
            return
        for event in freed:
            self.hub.avisos.add(event, urgent=False)
        for event in stale:
            self.hub.avisos.add(event, decision=event.split(" ", 1)[0])     # dropped once answered

    def _health(self) -> None:
        """orq watches itself (core/salud.py): each new problem, once, to the person and to the Maestro."""
        from . import salud

        if not hasattr(self, "_salud"):
            self._salud = salud.Watch()
        if not self._salud.due():
            return
        maestro = getattr(self.hub, "maestro_session", None)
        for problem in self._salud.new(salud.session_checks(self.hub, maestro)):
            self.hub.note(f"Salud de orq: {problem.text}")
            if maestro is not None and getattr(maestro, "run", None) is not None and "maestro-busy" not in problem.key:
                text = f"Salud: {problem.text}"
                if problem.theirs:
                    text = (text.replace(f" ({problem.theirs})", "") + f" Es para:\n{resultado.quoted(problem.theirs)}\n"
                            + resultado.CITED)
                self.hub.avisos.add(text, problem=problem.key)

    def _clean_closed(self) -> None:
        """Every so often, the folders of the tickets that closed (from here, a command or the phone) go away, without
        losing work (``worktrees.clean_closed``). In a thread: a Unity folder takes a while to delete."""
        now = time.time()
        if (self._cleaning is not None and not self._cleaning.done()) or now - self._cleaned_at < CLEAN_EVERY_S:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._cleaned_at = now
        busy = set(self.active) | claimed_elsewhere(self.hub.state_dir)

        async def run() -> None:
            for line in await asyncio.to_thread(worktrees.sweep, self.hub.profile, self.hub.mailbox, busy,
                                                self._clean_later):
                self.hub.note(line)

        self._cleaning = loop.create_task(run())

    def _measure(self) -> None:
        """Keep what the work folders and the logs take, for ``orq status``. In a thread of its own that never holds
        orq back when it closes: hundreds of thousands of files take minutes."""
        now = time.monotonic()
        if (self._measuring is not None and self._measuring.is_alive()) or (
                self._measured_at is not None and now - self._measured_at < MEASURE_EVERY_S):
            return
        self._measured_at = now
        state_dir = self.hub.state_dir
        found = [*worktrees.folders(self.hub.profile), state_dir / "logs"]

        def work() -> None:
            try:
                worktrees.measure(state_dir, found)
            except Exception:
                pass                    # it is looked at again in another pass

        self._measuring = threading.Thread(target=work, name="orq-medidas", daemon=True)
        self._measuring.start()

    def _waits_for_space(self, ticket: Ticket) -> bool:
        """Whether a ticket that needs a new work folder is held for disk space, saying why; it goes on by itself."""
        why = worktrees.short_of_space(self.hub.profile)
        self._tell_disk(ticket.id if why else "")
        if why:
            self._no_room.add(ticket.id)
            self._hold(ticket.id, "disk", why)
            self._tell(f"{ticket.id}:disco", f"{ticket.id} espera: {why}. Sale solo.")
        elif ticket.id in self._no_room:
            self._no_room.discard(ticket.id)
            self._told.pop(f"{ticket.id}:disco", None)
        return bool(why)

    def _tell_disk(self, held: str) -> None:
        """The person hears once that a ticket (``held``) waits for disk space, and once that there is room again
        (``held`` empty), the way they hear of quota: on screen, on the phone and by [notify]. A marker in the state
        folder keeps another orq, or the next one, from saying it again."""
        from . import notify

        marker = self.hub.state_dir / "disco-avisado"
        try:
            if held:
                marker.open("x").close()
            else:
                marker.unlink()
        except OSError:             # already said, one way or the other
            return
        if held:
            moment, title = "quota", "Falta espacio en disco"
            text = (f"{held} espera: el disco de las carpetas de trabajo no llega a los "
                    f"{self.hub.profile.worktrees.min_free_gb:g} GB libres de [worktrees] min_free_gb (o no se puede "
                    f"mirar). Libera espacio; sale solo.")
        else:
            moment, title = "resumed", "Vuelve a haber sitio en disco"
            text = "Lo que esperaba una carpeta de trabajo sale solo."
        self.hub.emit(Ev(E.STATUS, f"{title}. {text}", {"orq": True, "moment": moment, "title": title, "text": text,
                                                        "pool": "disco"}, agent_id="orq"))
        notify.send(self.hub.profile, moment, title, text)

    def _tick(self) -> None:
        from .resume import auto_resume
        from . import lote

        self._settle_locks()
        # whoever waited for disk space may be gone when the room comes back: the person is told all the same
        if (self.hub.state_dir / "disco-avisado").exists() and not worktrees.short_of_space(self.hub.profile):
            self._tell_disk("")
        resume = auto_resume(self.hub)
        elsewhere = claimed_elsewhere(self.hub.state_dir)
        everything = self.hub.mailbox.this_tick()
        try:
            # a batch where one did not end integrated stops there, and a batch that ended tells the person, once
            if lote.settle(self.hub, set(self.active) | set(elsewhere), everything):
                everything = self.hub.mailbox.this_tick()
        except Exception as exc:        # never stops the queue
            self.hub.note(f"No se pudo revisar los lotes de integración: {exc}")
        # integrations first, in the order they were asked for (a batch, in its own order); the rest as they were created
        tickets = sorted(everything, key=lambda t: (0, t.merge_requested_at or t.updated, t.merge_batch_pos)
                         if self.wants_integration(t) else (1, 0.0, 0))
        claimed: set[str] = set()       # locks an integration started in this same pass is about to take
        asked = self._asked             # who was in the queue; who asks again in this pass is in the new set
        self._asked = set()
        self._held_now = set()
        try:
            self._start_what_can(tickets, everything, elsewhere, claimed, resume)
        finally:
            self._forget_waits(everything, elsewhere)
            for ticket_id in asked - self._asked - set(self.active):
                self._leave_locks(ticket_id)        # cancelled, or it cannot start now for another reason
            # one without quota comes back to its place too
            open_ids = {t.id for t in everything if t.state in (M.QUEUED, M.PAUSED_QUOTA, M.WAITING_LOCK)
                        or self.wants_integration(t)}
            self._asked_since = {k: v for k, v in self._asked_since.items() if k in open_ids}

    def _start_what_can(self, tickets: list[Ticket], everything: list[Ticket], elsewhere, claimed: set[str],
                        resume: bool) -> None:
        """One pass of the queue (``_tick``), in the order of ``tickets``."""
        from . import despues, lote

        for ticket in tickets:
            if ticket.id in self.active or ticket.id in elsewhere:      # another orq (orq run) has it
                continue
            if ticket.state == M.PAUSED_QUOTA:
                req = self._paused_agent(ticket)
                ok, why = self.hub.quota.can_dispatch(req.engine, req.model, self.hub.profile.stop_for(req.engine)) \
                    if req else (False, "")
                if resume and ok:
                    self._safe_transition(ticket.id, M.QUEUED, "la cuota vuelve a permitirlo")
                else:
                    self._hold(ticket.id, "quota", why if not ok else "ya hay margen, pero la reanudación automática está "
                               "apagada: devuélvelo a la cola", since=self._state_since(ticket))
                continue
            if ticket.state == M.WAITING_LOCK and ticket.kind == "asset":
                free, why = self._card_free_for_assets()
                if free:
                    self._safe_transition(ticket.id, M.QUEUED, "la tarjeta gráfica quedó libre")
                else:
                    self._hold(ticket.id, "card", why, since=self._state_since(ticket))
                continue
            if self.wants_integration(ticket):
                busy = set(self.active) | set(elsewhere)
                if ticket.merge_batch:
                    why = lote.turn_wait(ticket, everything, busy)
                    if why:                 # a batch goes strictly one by one, in its order
                        if "figura integrando" in why:
                            self._tell(f"{ticket.id}:lote", f"{ticket.id} espera su turno en el lote {ticket.merge_batch}: "
                                                            f"{why} y ningún orq lo está haciendo. Si se quedó así, "
                                                            f"`orq ticket requeue {why.split()[0]} --force`")
                        self._hold(ticket.id, "batch", why)
                        continue
                elif (other := lote.batch_integrating(everything, busy)):
                    if (orphan := lote.orphan_text(other, busy)):
                        self._tell(f"{ticket.id}:lote", f"{ticket.id} espera: {orphan}, del lote "
                                                        f"{self._batch_of(everything, other)}, y ningún orq lo está "
                                                        f"haciendo. Si se quedó así, `orq ticket requeue {other} --force`")
                    self._hold(ticket.id, "batch", f"{orphan or f'se integra {other}'}, del lote "
                                                   f"{self._batch_of(everything, other)}")
                    continue                # nothing integrates beside one of a batch, even without locks
                if not ticket.merged_commit and self._waits_for_space(ticket):
                    continue                # the integration makes a folder of its own
                needed = set(self.locks_needed(ticket))
                free = self._locks_free(ticket)
                if free and needed & claimed:
                    self._hold(ticket.id, "lock", f"{', '.join(sorted(needed & claimed))}: lo toma otra integración que "
                                                  "empieza ahora")
                elif free:
                    claimed |= needed
                    self._told.pop(ticket.id, None)
                    self.active[ticket.id] = asyncio.create_task(self._guard(ticket.id))
                    self._sync_active_claims()
                continue
            if ticket.state != M.QUEUED:
                continue
            if ticket.after and despues.hold(self.hub, ticket, {t.id: t for t in everything}):
                # «--despues-de»: nothing of it is prepared until what it names is resolved
                waits = despues.pending(self.hub.profile, self.hub.mailbox, ticket, {t.id: t for t in everything})
                self._hold(ticket.id, "after", ", ".join(i for i, _ in waits) or ", ".join(ticket.after))
                continue
            # its locks are asked for last: one that cannot start for another reason does not keep the others waiting
            if (ticket.kind in FOLDER_KINDS and not ticket.gates_again
                    and not worktrees.folder_for(self.hub.profile, ticket).exists() and self._waits_for_space(ticket)):
                continue
            if ticket.kind == "asset":
                waiting_for = self._asset_dependency(ticket)
                if waiting_for:
                    self._tell(ticket.id, f"{ticket.id} espera {waiting_for}")
                    self._hold(ticket.id, "after", ticket.asset.source_ticket)
                    continue
                free, why = self._card_free_for_assets()
                if not free:
                    self._tell(ticket.id, f"{ticket.id} espera la tarjeta gráfica: {why}. Sale solo cuando quede libre.")
                    self._hold(ticket.id, "card", why)
                    continue
                other = next((t for t in self.active if self._is_asset(t)), None)
                if other is not None:           # one generation at a time: they share the card and the server
                    self._hold(ticket.id, "card", f"la usa {other}, y los recursos se generan de uno en uno")
                    continue
                if ticket.locks and not self._locks_free(ticket):
                    continue
                self._told.pop(ticket.id, None)
                self.active[ticket.id] = asyncio.create_task(self._guard(ticket.id))
                self._sync_active_claims()
                continue
            if (ticket.gates_again and ticket.kind in ("implement", "spike")
                    or ticket.review_left and not self._review_void(ticket)):
                # «orq ticket compuertas»: only its gates run now, no agent: its author's quota and seats do not count.
                # Nor for one that goes on from its review: its reviewer waits for its own, or pauses it again, there
                if ticket.locks and not self._locks_free(ticket):
                    continue
                self._told.pop(ticket.id, None)
                self.active[ticket.id] = asyncio.create_task(self._guard(ticket.id))
                self._sync_active_claims()
                continue
            req = self._first_agent(ticket)
            if req is None:
                self._safe_transition(ticket.id, M.FAILED, "el ticket no dice qué agente lo ejecuta")
                continue
            if self._out_of_quota(ticket.id, req):
                continue
            busy, cap, who = self.hub.load(req.engine, req.model)
            starting = self._starting(req)
            if busy + starting >= cap:
                self._tell(ticket.id, f"{ticket.id} espera en cola: ya hay {busy + starting} agentes {who} "
                                      f"en marcha (tope {cap})")
                self._hold(ticket.id, "seat", f"ya hay {busy + starting} agentes {who} en marcha (tope {cap})")
                continue
            free, why = self.hub.gpu_free(req.engine)
            if not free:
                self._tell(ticket.id, f"{ticket.id} espera la tarjeta gráfica: {why}. Sale solo cuando quede libre.")
                self._hold(ticket.id, "card", why)
                continue
            if ticket.locks and not self._locks_free(ticket):
                continue
            # last, so that it keeps its place for its locks meanwhile, without taking them
            if not self.hub.quota_ready(req.engine):
                before = ticket.wait
                self._hold(ticket.id, "quota", READING_QUOTA,
                           since=before.since if before is not None and before.kind == "quota" else None)
                continue
            if req.engine == "agy" and self._out_of_quota(ticket.id, req):      # by the reading that has just come
                continue
            self._told.pop(ticket.id, None)
            self.active[ticket.id] = asyncio.create_task(self._guard(ticket.id))
            self._sync_active_claims()

    def _out_of_quota(self, ticket_id: str, req: AgentReq) -> bool:
        """Pause a queued ticket whose agent has no quota to start."""
        ok, why = self.hub.quota.can_dispatch(req.engine, req.model, self.hub.profile.stop_for(req.engine))
        if not ok:
            self._safe_transition(ticket_id, M.PAUSED_QUOTA, why)
            self._hold(ticket_id, "quota", why)
        return not ok

    # -- why a ticket waits (models.Wait) ----------------------------------

    @staticmethod
    def _state_since(ticket: Ticket) -> float | None:
        """When the ticket got to the state it is in."""
        return ticket.events[-1].ts if ticket.events else None

    def _hold(self, ticket_id: str, kind: str, why: str, *, since: float | None = None, role: str = "") -> None:
        """Say why a ticket does not move on (a key of ``models.WAIT_WORDS``), on the ticket itself. The hour is that
        of the first time it was held for the same reason. Written only when something changed."""
        self.waiting[ticket_id], self._wait_kind[ticket_id] = why, kind
        self._held_now.add(ticket_id)
        try:
            ticket = self.hub.mailbox.get(ticket_id)
        except (MailboxError, OSError, ValueError):
            return
        before = ticket.wait if ticket.wait is not None and (ticket.wait.kind, ticket.wait.role) == (kind, role) else None
        if before is not None:
            if before.why == why or (kind in ("quota", "card")
                                     and time.time() - self._wait_written.get(ticket_id, 0.0) < WAIT_WORDS_EVERY_S):
                return
            since = before.since
        if self._write_wait(ticket_id, M.Wait(kind=kind, why=why, since=since or time.time(), role=role), ticket.state):
            self._wait_written[ticket_id] = time.time()

    def _unhold(self, ticket_id: str) -> None:
        """Nothing holds the ticket any more."""
        self.waiting.pop(ticket_id, None)
        self._wait_kind.pop(ticket_id, None)
        self._held_now.discard(ticket_id)
        self._wait_written.pop(ticket_id, None)
        self._write_wait(ticket_id, None)

    def _write_wait(self, ticket_id: str, wait: M.Wait | None, state: str | None = None) -> bool:
        """Put the wait on the ticket as it is now, or take it away; not if it left ``state`` meanwhile. ``updated``
        stays: the ticket itself did not change, and whoever is about to approve or reassign it compares it. What
        could not be written now is tried again in the next pass."""
        from .reassign import ReassignError, _ticket_lock

        box = self.hub.mailbox
        try:
            if wait is None and box.get(ticket_id).wait is None:
                return True
            with _ticket_lock(self.hub.state_dir, ticket_id, timeout_s=0.2):
                now = box.get(ticket_id)
                if state is not None and now.state != state:
                    return False
                now.wait = wait
                box._write(ticket_id, now)
        except (ReassignError, MailboxError, OSError, ValueError):
            return False
        return True

    def _forget_waits(self, tickets: list[Ticket], elsewhere) -> None:
        """After a pass: what it did not find held is not. Also what a ticket still says and this orq knows nothing of
        (it could not be written, or somebody saved an older copy)."""
        for ticket_id in list(self.waiting):
            if ticket_id not in self._held_now and ticket_id not in self._held_inside:
                self._unhold(ticket_id)
        for ticket in tickets:
            if ticket.wait is not None and ticket.id not in self.waiting and ticket.id not in elsewhere:
                self._write_wait(ticket.id, None)

    def _sync_active_claims(self) -> None:
        """Expose active tickets to other orq processes (e.g. CLI reassign) before an agent registers."""
        path = self.hub.state_dir / "claims" / f"sched-{os.getpid()}.json"
        if not self.active:
            path.unlink(missing_ok=True)
            return
        try:
            atomic_write_text(path, json.dumps({"pid": os.getpid(), "ids": sorted(self.active)}))
        except OSError:
            pass

    def _starting(self, wanted: AgentReq) -> int:
        """Tickets already picked up, competing for the same slots, whose agent is not in the fleet yet."""
        def group(req: AgentReq) -> str:
            return "local" if req.engine == "ollama" else req.lab

        count = 0
        for ticket_id in self.active:
            if not any(v.ticket_id == ticket_id for v in self.hub.fleet.agents.values()):
                try:
                    req = self._first_agent(self.hub.mailbox.get(ticket_id))
                except Exception:
                    continue
                if req and group(req) == group(wanted):
                    count += 1
        return count

    def _first_agent(self, ticket: Ticket) -> AgentReq | None:
        left = self._reviewing.get(ticket.id)
        reviewer = self._next_reviewer(ticket, left) if left else None
        if reviewer is not None:
            return reviewer
        if ticket.kind in ("audit_only", "spec_review"):
            return ticket.reviews[0] if ticket.reviews else ticket.author
        return ticket.author or (ticket.reviews[0] if ticket.reviews else None)

    def _paused_agent(self, ticket: Ticket) -> AgentReq | None:
        """Whose quota a paused ticket waits for: the reviewer it goes on from, or ``reassign.paused_agent``."""
        from .reassign import paused_agent

        if ticket.review_left and not self._review_void(ticket):
            reviewer = self._next_reviewer(ticket, ticket.review_left)
            if reviewer is not None:
                return reviewer
        return paused_agent(ticket, self.hub.quota, self.hub.profile)[0]

    def _tell(self, key: str, text: str) -> None:
        if self._told.get(key) != text:
            self._told[key] = text
            self.hub.note(text)

    def _safe_transition(self, ticket_id: str, state: str, note: str = "") -> None:
        try:
            self.hub.mailbox.transition(ticket_id, state, note)
            if note:
                self.hub.note(f"{ticket_id}: {M.STATE_LABEL.get(state, state)}. {note}")
        except MailboxError:
            pass

    def _declared_locks(self, ticket: Ticket) -> list[str]:
        """The locks an agent of a ticket may have to wait for: the profile's and its integration's, the ticket's and
        those of its gates. Waiting for any other name does not stop the clock of its turn (core/runner.py)."""
        profile = self.hub.profile
        return [*profile.locks, *profile.locks_per_launch, *profile.integrate.locks, *ticket.locks,
                *(n for name in [*compuertas.named(ticket, profile.gates), *profile.integrate.gates]
                  if name in profile.gates for n in profile.gates[name].locks)]

    def _lock_holder(self, ticket_id: str) -> str:
        return f"orq {self.hub.profile.name} {ticket_id}"

    def _lend_locks(self, ticket_id: str) -> None:
        """Give a working ticket's locks back while it does not need them (its review)."""
        from . import locks
        names = self.hub.profile.lock_keys(self.hub.mailbox.get(ticket_id).locks)
        holder = self._lock_holder(ticket_id)
        held = [n for n in names if (h := locks.holder_of(n)) is not None and h.holder == holder]
        if held:
            self._give_back(ticket_id, held, f"{ticket_id}: suelta {{}} mientras lo revisan")

    def _give_back(self, ticket_id: str, names: list[str], said: str) -> None:
        """Release locks of a ticket and say it (``said``, with ``{}`` where they go). Never raises: what could not be
        given back is tried again in the next pass."""
        from . import locks
        names = self.hub.profile.lock_keys(names)
        left = locks.release_all(names, self._lock_holder(ticket_id))
        done = [locks.label(n) for n in names if n not in left]
        if done:
            self.hub.note(said.format(", ".join(done)))
        if left:
            self._owed.setdefault(ticket_id, set()).update(left)
            self.hub.note(f"{ticket_id}: no se pudo devolver {', '.join(map(locks.label, left))}; orq lo vuelve a intentar")

    def _took(self, ticket_id: str, names: list[str], taken: list[str]) -> list[str]:
        """The locks a ticket has just taken, with those of ``names`` it had not managed to give back: they are in use
        again, and whoever took them now gives them back."""
        owed = self._owed.get(ticket_id, set())
        again = [n for n in self.hub.profile.lock_keys(names) if n in owed]
        owed.difference_update(again)
        return taken + again

    def _settle_locks(self) -> None:
        """What could not be written before: locks to give back and entries to take out of the queue."""
        from . import locks
        for ticket_id, names in list(self._owed.items()):
            left = locks.release_all(sorted(names), self._lock_holder(ticket_id))
            if len(left) < len(names):
                self.hub.note(f"{ticket_id}: suelta {', '.join(map(locks.label, sorted(names - set(left))))}")
            self._owed[ticket_id] = set(left)
        self._owed = {k: v for k, v in self._owed.items() if v}
        for ticket_id in list(self._leaving):
            self._leave_locks(ticket_id)

    def leave_queue(self) -> None:
        """No ticket of this orq is about to start any more (it is closing, or only ends what is under way): what they
        asked for leaves the queue. What a ticket at work waits for stays."""
        for ticket_id in self._asked - set(self.active):
            self._leave_locks(ticket_id)
        self._asked &= set(self.active)
        for ticket_id in list(self.waiting):
            # nobody is looking at it any more; one paused by quota stays so whoever looks
            if ticket_id not in self._held_inside and self._wait_kind.get(ticket_id) != "quota":
                self._unhold(ticket_id)
        self._settle_locks()

    def _lock_class(self, ticket: Ticket, gate: bool = False) -> int:
        """The class a ticket asks with (core/locks.py): what an integration does, a gate, or launching an agent."""
        from . import locks
        if ticket.state == M.MERGING or self.wants_integration(ticket):
            return locks.CLOSING
        return locks.GATE if gate or ticket.gates_again else locks.AGENT

    def _ask_locks(self, ticket: Ticket, names: list[str], purpose: str, *, gate: bool = False, take: bool = True):
        """One look at the queue in the name of a ticket (``locks.ask``), staying in it until its turn comes."""
        from . import locks
        self._leaving.discard(ticket.id)
        return locks.ask(self.hub.profile.lock_keys(names), self._lock_holder(ticket.id), purpose[:80], pid=os.getpid(),
                         project=self.hub.profile.name, ticket=ticket.id, clase=self._lock_class(ticket, gate),
                         since=self._asked_since.get(ticket.id), take=take)

    def _ask_place(self, ticket: Ticket, names: list[str], purpose: str, since: float):
        """``_ask_locks`` for a heavy gate: ``names`` and one of the computer's places (core/compuertas.py), all or
        none. It waits in the queue of the places until it is first and one is free, without keeping ``names`` from
        anyone; if then one of ``names`` is taken, in the queue of that one, without keeping the place. Like that it is
        never in both queues, and with others always passing it might never find all of it free: after ``aging_min`` it
        waits for everything in one entry, which keeps it from whoever comes behind (``locks._keeps``). ``since``: when
        it started to wait, its arrival in both. Returns the turn and the place it asked for."""
        from . import locks

        def look(wanted: list[str], take: bool):
            return locks.ask(self.hub.profile.lock_keys(wanted), holder, purpose[:80], pid=os.getpid(), project=project,
                             ticket=ticket.id, clase=self._lock_class(ticket, True), since=since, take=take)

        self._leaving.discard(ticket.id)
        holder, project = self._lock_holder(ticket.id), self.hub.profile.name
        top, aging = self.hub.profile.limits.max_heavy_gates, locks.aging_min()
        old = bool(names) and aging > 0 and time.time() - since > aging * 60
        queue = [compuertas.QUEUE, *names] if old else [compuertas.QUEUE]
        try:
            if old and not compuertas.places(top, holder, project)[0]:
                # and whose places it waits for: the gate in one of them may ask for one of ``names`` from inside
                # (``orq lock run``), and has to see that this entry cannot move until it ends (``locks._ahead``)
                queue += compuertas.taken_places(holder, project)
            turn = look(queue, False)
            free, others = compuertas.places(top, holder, project)
        except OSError as exc:
            return locks.Turn(False, f"no se pudo leer locks.json ({exc})"), ""
        full = locks.Turn(False, f"tope de compuertas pesadas a la vez en el ordenador ({top}): "
                                 f"en marcha, {'; '.join(others)}")
        if not turn.ok:
            only_places = not free and turn.why.startswith(f"cerrojo {compuertas.QUEUE}-")
            return full if only_places else turn, ""
        turn = full
        for place in free:
            turn = look([*names, place], True)
            if turn.ok:
                return turn, place
        if free and names:
            # only for them, while it is not old: with a place in its entry it would keep that too
            behind = look(queue if old else names, False)
            turn = turn if behind.ok else behind
        return turn, ""

    def _leave_locks(self, ticket_id: str) -> None:
        """Out of the queue. Never raises: what could not be written is tried again in the next pass."""
        from . import locks
        try:
            locks.withdraw(self._lock_holder(ticket_id), os.getpid())
            self._leaving.discard(ticket_id)
        except OSError:
            self._leaving.add(ticket_id)
        if self._wait_kind.get(ticket_id) == "lock":
            self._unhold(ticket_id)

    async def _wait_locks(self, ticket_id: str, names: list[str], purpose: str, gate: bool, on_wait,
                          heavy: bool = False) -> list[str]:
        """In the queue until every lock in ``names`` is taken; returns those the ticket did not have already.
        ``heavy``: and until there is a place for a heavy gate, which it takes too.
        ``on_wait(why)`` each time the reason changes. It leaves the queue if this is cancelled, and stops
        (``TicketStopped``) if the ticket is."""
        said, since = "", time.time()
        try:
            while True:
                ticket = self.hub.mailbox.get(ticket_id)
                if ticket.state == M.CANCELLED:
                    raise TicketStopped()
                if heavy and self.hub.profile.limits.max_heavy_gates:       # the profile may change meanwhile
                    turn, place = self._ask_place(ticket, names, purpose, since)
                else:
                    turn, place = self._ask_locks(ticket, names, purpose, gate=gate), ""
                if turn.ok:
                    return self._took(ticket_id, [*names, place] if place else names, turn.taken)
                self._held_inside.add(ticket_id)
                self._hold(ticket_id, "lock", turn.why)
                self.lock_waits[ticket_id] = {*names, compuertas.QUEUE} if heavy else set(names)
                if turn.why != said:
                    said = turn.why
                    on_wait(turn.why)
                await asyncio.sleep(float(os.environ.get("ORQ_LOCK_POLL", "20")))
        finally:
            self.lock_waits.pop(ticket_id, None)
            self._held_inside.discard(ticket_id)
            self._leave_locks(ticket_id)

    async def _hold_locks(self, ticket_id: str) -> None:
        """Before an author round: the ticket's locks, waiting for them if someone took them meanwhile (not those taken
        by launch, ``[locks] per_launch``)."""
        ticket = self.hub.mailbox.get(ticket_id)
        names = self.hub.profile.held_locks(ticket.locks)
        if names:
            await self._wait_locks(ticket_id, names, f"{ticket_id} {ticket.title}", False,
                                   lambda why: self.hub.note(f"{ticket_id} espera para seguir: {why}"))

    def locks_ready(self, ticket: Ticket) -> tuple[bool, str]:
        """Whether a ticket that is about to start has its locks free and is the first that waits for them. Until then
        it stays in the queue; ``_guard`` takes them."""
        needed = self.locks_needed(ticket)
        if not needed:
            self._unhold(ticket.id)
            return True, ""
        self._asked.add(ticket.id)
        self._asked_since.setdefault(ticket.id, time.time())
        turn = self._ask_locks(ticket, needed, f"{ticket.id} {ticket.title}", take=False)
        if turn.ok:
            self._unhold(ticket.id)
        else:
            self._hold(ticket.id, "lock", turn.why)
        return turn.ok, turn.why

    def _locks_free(self, ticket: Ticket) -> bool:
        ok, why = self.locks_ready(ticket)
        if not ok:
            self._tell(f"{ticket.id}:cerrojo", f"{ticket.id} espera: {why}")
        return ok

    async def _guard(self, ticket_id: str) -> None:
        held: list[str] = []
        integrating = False
        try:
            ticket = self.hub.mailbox.get(ticket_id)
            integrating = self.wants_integration(ticket)
            needed = self.locks_needed(ticket)
            if needed:
                turn = self._ask_locks(ticket, needed, f"{ticket_id} {ticket.title}")
                if not turn.ok:         # it keeps its place in the queue: the next pass looks again
                    self._asked.add(ticket_id)
                    self._asked_since.setdefault(ticket_id, time.time())
                    self._hold(ticket_id, "lock", turn.why)
                    self._tell(f"{ticket_id}:cerrojo", f"{ticket_id} espera: {turn.why}")
                    return
                self._asked_since.pop(ticket_id, None)
                self._took(ticket_id, needed, turn.taken)
                held = self.hub.profile.lock_keys(needed)       # as they are now: the profile may change meanwhile
                self.hub.note(f"{ticket_id}: toma {', '.join(needed)}")
            self._unhold(ticket_id)
            await self.run_ticket(ticket_id)
        except TicketStopped:
            pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a broken pipeline must leave a readable trace, not a silent hang
            self._fail(ticket_id, f"error interno: {type(exc).__name__}: {exc}", integrating)
        finally:
            try:
                if held:
                    self._give_back(ticket_id, held, f"{ticket_id}: suelta {{}}")
            finally:                    # whatever happens to them, the ticket is not at work any more
                self.active.pop(ticket_id, None)
                self._sync_active_claims()

    def _check_budget(self, ticket_id: str) -> None:
        """Before another run: a ticket that spent its budget stops for the person; at 80 % orq says so, to the
        person and to the Maestro (with how to raise it). The budget goes by its difficulty (core/presupuesto.py)."""
        from . import presupuesto

        ticket = self.hub.mailbox.get(ticket_id)
        budget = presupuesto.of(ticket, self.hub.profile.limits)
        dollars, tokens = budget.usd, budget.tokens
        # a shadow reviewer's runs are orq's measurement, not the ticket's work: they never stop it (method v3)
        spent, used = presupuesto.spent(ticket)
        over = []
        if dollars and spent >= dollars:
            over.append(f"{spent:.2f} $ de {dollars:g} $")
        if tokens and used >= tokens:
            over.append(f"{used:,} tokens de {tokens:,}".replace(",", "."))
        if over:
            note = (f"presupuesto agotado ({'; '.join(over)}). Para que siga, súbelo (orq ticket budget {ticket_id} …) "
                    f"y devuélvelo a la cola; o cancélalo")
            try:
                self._move(ticket_id, M.ESCALATED, note)
            except MailboxError:
                self._fail(ticket_id, note)
            raise TicketStopped()
        near = (dollars and spent >= 0.8 * dollars) or (tokens and used >= 0.8 * tokens)
        if near:
            self._tell(f"{ticket_id}:presupuesto", f"{ticket_id} lleva más del 80 % de su presupuesto "
                                                     f"({spent:.2f} $" + (f" de {dollars:g} $" if dollars else "") + ")")
            presupuesto.warn_maestro(self.hub, ticket, budget, spent, used, self.__dict__.setdefault("_budget_told", set()))

    def _loop_watch(self, ticket_id: str, role: str, agent_id: str, shadow: bool, cut: asyncio.Future):
        """A listener of the hub for one agent: marks and tells its repeated calls ([limits] loop_warn_at), and
        resolves ``cut`` with ``(times, call)`` when its turn has to end (loop_cut_at). Each call is seen as it starts,
        its CLI's own subagents' too: orq cannot end one of those apart."""
        limits = self.hub.profile.limits
        self.hub.fleet.set_loop_warn(limits.loop_warn_at)
        told: set[str] = set()

        def look(ev: Ev) -> None:
            if ev.kind != E.TOOL_START or ev.agent_id != agent_id:
                return
            for view in list(self.hub.fleet.agents.values()):
                if agent_id not in (view.agent_id, view.parent_id):
                    continue
                call = redact(view.same_call)
                if view.looping() and view.agent_id not in told:
                    told.add(view.agent_id)
                    self.hub.note(f"{ticket_id}: {role} da vueltas: {view.same_calls} veces seguidas la misma llamada: "
                                  f"{shorten(call, 120)}")
                    if not shadow and (ticket_id, role) not in self._loop_told:
                        self._loop_told.add((ticket_id, role))
                        self._tell_loop(ticket_id, role, view.same_calls, call)
                if limits.loop_cut_at and view.same_calls >= limits.loop_cut_at and not cut.done():
                    cut.set_result((view.same_calls, call))

        return look

    def _tell_loop(self, ticket_id: str, role: str, times: int, call: str) -> None:
        """Once per agent of a ticket. It asks for nothing while orq is going to act by itself, so it waits for
        company (core/avisos.py): a turn of the Maestro costs its whole context."""
        top = self.hub.profile.limits.loop_cut_at
        then = (f"Si llega a {top}, orq corta su turno y retoma su sesión diciéndoselo; si reincide, escala el ticket. No "
                "hace falta que hagas nada." if top else
                "orq no lo cortará ([limits] loop_cut_at = 0): decide si lo dejas seguir.")
        self.hub.avisos.add(f"{ticket_id}: su agente {role} da vueltas: {times} veces seguidas la misma llamada:\n"
                            f"{resultado.quoted(call, 200)}\n{resultado.CITED}\n{then}", urgent=not top)

    def _fail(self, ticket_id: str, note: str, integrating: bool = False) -> None:
        """The ticket failed, and why. Not one of work already delivered that someone approved while its pipeline ran:
        what breaks after that does not undo the approval. ``integrating``: it is its integration that broke; left
        waiting with the integration asked for, it would be tried again and again."""
        try:
            ticket = self.hub.mailbox.get(ticket_id)
            if not integrating and ticket.kind in ("implement", "spike") and self._decided(ticket_id):
                self.hub.note(f"{ticket_id}: algo falló cuando ya estaba aprobado, y sigue aprobado. {note}")
                return
            if ticket.state not in M.TERMINAL_STATES:
                ticket.state = M.FAILED
                ticket.history.append(M.HistoryItem(state=M.FAILED, note=note))
                ticket.result_summary = note
                self.hub.mailbox.save(ticket)
                self._tell_person("failed", ticket, "falló", note)
        except MailboxError:
            pass
        self.hub.note(f"{ticket_id}: FALLO. {note}")

    def merge_queue(self, tickets: list[Ticket] | None = None) -> list[str]:
        """The tickets waiting to be integrated, in the order they were asked for."""
        tickets = tickets if tickets is not None else self.hub.mailbox.list()
        waiting = [t for t in tickets if self.wants_integration(t)]
        return [t.id for t in sorted(waiting, key=lambda t: t.merge_requested_at or t.updated)]

    def wants_integration(self, ticket: Ticket) -> bool:
        return ticket.state == M.AWAITING_HUMAN and ticket.merge_requested

    def locks_needed(self, ticket: Ticket) -> list[str]:
        """The locks a ticket takes for what it is about to do: its own, plus those of an integration. Of its own, not
        those taken by launch (``[locks] per_launch``): each command and each gate that uses one takes it."""
        names = self.hub.profile.held_locks(ticket.locks)
        if self.wants_integration(ticket):
            names = [n.strip().lower() for n in self.hub.profile.integrate.locks if n.strip()] + names
        return list(dict.fromkeys(names))

    async def run_ticket(self, ticket_id: str) -> Ticket:
        try:
            await self._run_ticket(ticket_id)
        except TicketStopped:
            pass                    # cancelled, out of budget or rescued: the ticket says what happened
        return self.hub.mailbox.get(ticket_id)

    async def _run_ticket(self, ticket_id: str) -> None:
        ticket = self.hub.mailbox.get(ticket_id)
        if self.wants_integration(ticket):
            from .integrate import integrate
            await integrate(self, ticket_id)
        elif ticket.kind == "research":
            await self._research(ticket)
        elif ticket.kind in ("audit_only", "spec_review"):
            await self._review_only(ticket)
        elif ticket.kind in ("implement", "spike", "validator"):
            await self._implement(ticket)
        elif ticket.kind == "asset":
            await self._asset(ticket)
        else:
            self._fail(ticket_id, f"el tipo {ticket.kind} todavía no tiene flujo")

    # -- shared steps ----------------------------------------------------

    def _move(self, ticket_id: str, state: str, note: str = "") -> Ticket:
        ticket = self.hub.mailbox.get(ticket_id)
        if ticket.state == M.CANCELLED:
            raise TicketStopped()
        ticket = self.hub.mailbox.transition(ticket_id, state, note)
        self.hub.note(f"{ticket_id}: {M.STATE_LABEL.get(state, state)}" + (f". {note}" if note else ""))
        if state in (M.ESCALATED, M.REWORK) and ticket.explored:
            from . import exploracion

            cause = exploracion.rescue_cause(ticket)
            if cause:
                # an explored ticket that went wrong goes back to what the Maestro asked for, without asking
                # anyone (method v3): the person is not told of an escalation orq has already answered
                ticket = exploracion.rescue(self.hub.mailbox, ticket_id, cause, self.hub.state_dir)
                self.hub.note(f"{ticket_id}: {ticket.history[-1].note}")
                raise TicketStopped()
        if state in (M.AWAITING_HUMAN, M.ESCALATED, M.DONE):
            event, what = {M.AWAITING_HUMAN: ("awaiting", "te espera"), M.ESCALATED: ("escalated", "necesita que decidas"),
                           M.DONE: ("done", "terminó")}[state]
            self._tell_person(event, ticket, what, note)
        return ticket

    def _tell_person(self, event: str, ticket: Ticket, what: str, note: str = "") -> None:
        """A notice for the person away from the screen ([notify] in the profile); silent without it."""
        from . import notices, notify
        if ticket.merge_batch and (event == "done" or (event == "awaiting" and (note.startswith("no se integró")
                                                                               or note.startswith("integrado en")))):
            return          # the end of an integration of a batch: one notice for the whole batch (core/lote.py close)
        told = notices.for_ticket(ticket, note)       # the same words the phone gets (core/notices.py)
        if told is not None:
            notify.send(self.hub.profile, told.event, told.title, told.text, ticket=ticket.id)

    def _free_stem(self, stem: str, suffix: str) -> str:
        """A delivery name not used yet: a ticket put back in the queue after its last round (notes, a
        requeue) answers again in the same round, and must not overwrite what the earlier pass said."""
        folder = self._deliveries()
        if not (folder / f"{stem}{suffix}").exists():
            return stem
        n = 2
        while (folder / f"{stem}-{n}{suffix}").exists():
            n += 1
        return f"{stem}-{n}"

    def _deliveries(self) -> Path:
        path = self.hub.state_dir / "deliveries"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _can_launch(self, req: AgentReq, closing: bool = False) -> tuple[bool, str]:
        """``Hub.can_launch``, but the closing agent of an integration does not wait for a seat behind the tickets'
        agents: what it holds back is what frees them. It still waits for quota and, a local one, for the card it
        would share with the local models already running (their top is the card's, not a laboratory's)."""
        ok, why = self.hub.can_launch(req.engine, req.model)
        if ok or not closing or req.engine == "ollama" or self._launch_wait(req, why) != "seat":
            return ok, why
        return self.hub.gpu_free(req.engine)

    def _tell_closing(self, ticket_id: str, why: str) -> None:
        """The work is in the branch, but its integration does not end because its closing agent cannot start."""
        from . import notify

        title = f"La integración de {ticket_id} espera"
        text = (f"Su trabajo ya está en la rama, pero el agente de cierre no puede arrancar: {why}. La integración sigue "
                f"abierta y acaba sola cuando arranque.")
        self.hub.emit(Ev(E.STATUS, f"{title}. {text}", {"orq": True, "moment": "quota", "title": title, "text": text,
                                                        "pool": f"cierre-{ticket_id}"}, agent_id="orq"))
        notify.send(self.hub.profile, "quota", title, text, ticket=ticket_id)
        self.hub.avisos.add(f"{title}. {text}", urgent=False)

    async def _wait_slot(self, ticket_id: str, req: AgentReq, reviewing: bool = False, shadow: bool = False,
                         closing: bool = False) -> None:
        """Wait until an agent can start. One of a ticket that finds its quota spent does not wait here, with the
        ticket's locks taken: the ticket pauses as in any other cut (not for a shadow, nor for the closing agent of an
        integration, whose work is already in the branch)."""
        held, told, since = False, False, time.monotonic()
        spent = ""
        try:
            while True:
                if reviewing and self._decided(ticket_id):
                    raise TicketStopped()       # approved meanwhile: nothing to wait for (its quota may take hours)
                ok, why = self._can_launch(req, closing)
                if ok:
                    return
                if not closing and not shadow and self._quota_spent(req, why):
                    if self.hub.mailbox.get(ticket_id).state == M.CANCELLED:
                        raise TicketStopped()
                    spent = why
                    break
                if closing and not told and time.monotonic() - since >= CLOSING_TELL_AFTER_S:
                    told = True
                    self._tell_closing(ticket_id, why)
                self._tell(f"{ticket_id}:slot", f"{ticket_id} espera para lanzar {req.role}: {why}")
                if not shadow:                  # a shadow reviewer never holds its ticket back
                    held = True
                    self._held_inside.add(ticket_id)
                    self._hold(ticket_id, self._launch_wait(req, why), why, role=req.role)
                await asyncio.sleep(5)
                if self.hub.mailbox.get(ticket_id).state == M.CANCELLED:
                    raise TicketStopped()
        finally:
            if held:
                self._held_inside.discard(ticket_id)
                self._unhold(ticket_id)
        # after letting go of the wait, which would take this one's away
        self._pause_for_quota(ticket_id, spent, review=self._reviewing.get(ticket_id))
        raise TicketStopped()

    def _quota_spent(self, req: AgentReq, why: str) -> bool:
        """Whether ``Hub.can_launch`` refused with ``why`` because there is no quota: not while agy's is being read,
        whatever the old figures say."""
        ok, said = self.hub.quota.can_dispatch(req.engine, req.model, self.hub.profile.stop_for(req.engine))
        return not ok and why == said

    def _launch_wait(self, req: AgentReq, why: str) -> str:
        """Which wait it is that ``Hub.can_launch`` just refused with ``why``: asked in its same order."""
        if not self.hub.quota.can_dispatch(req.engine, req.model, self.hub.profile.stop_for(req.engine))[0]:
            return "quota"
        busy, cap, _ = self.hub.load(req.engine, req.model)
        if busy >= cap and why.startswith("ya hay"):
            return "seat"
        return "card" if not self.hub.gpu_free(req.engine)[0] else "quota"      # agy's quota is being read

    def _turn_min(self, ticket_id: str, req: AgentReq) -> float:
        """The minutes of the turn about to start: as the ticket says now (``orq ticket tiempo``), not as it was when its
        pass began. An agent that is not the ticket's (the shadow, the closing one) has its own."""
        for own in turn_agents(self.hub.mailbox.get(ticket_id)):
            if (own.role, own.engine, own.model) == (req.role, req.engine, req.model):
                return own.timeout_min
        return req.timeout_min

    def _reading(self, ticket: Ticket, req: AgentReq, kind: str, touched: list[str] | None = None) -> context.Reading:
        """The reading list for one agent of a ticket, saying so when the profile names a file that is not there."""
        reading = context.reading_list(ticket, self.hub.profile, kind=kind, role=req.role, engine=req.engine, touched=touched,
                                       persona=req.native_agent)
        if reading.missing:
            self._tell(f"{ticket.id}:lectura:{req.role}",
                       f"{ticket.id}: el perfil manda leer {', '.join(reading.missing)} y no está en el proyecto; "
                       f"{req.role} empieza sin ello")
        return reading

    async def _run_agent(self, ticket_id: str, req: AgentReq, brief: str, *, cwd: Path, mode: str,
                         schema: dict | None = None, resume: str | None = None,
                         allowed_tools: list[str] | None = None, reading: context.Reading | None = None,
                         denied_tools: list[str] | None = None, add_dirs: list[Path] | None = None,
                         shadow: bool = False, fresh: bool = False) -> Outcome:
        """Launch one agent for a ticket, wait for it and record the run on the ticket. A ``shadow`` run never
        stops or pauses the ticket: what goes wrong with it only ends the shadow (``ShadowSkipped``). ``fresh``: an
        author's correction in a clean session (``RunRecord.fresh``)."""
        from .autopilot import autopilot, person_autopilot

        # the reviewer of a change the person approves meanwhile (orq ticket approve) has nothing left to decide.
        # Seen before anything is awaited: the approval may come while it is being launched
        at_start = self.hub.mailbox.get(ticket_id)
        reviewing = (not shadow and mode == MODE_READONLY and at_start.state == M.REVIEW
                     and at_start.kind in ("implement", "spike"))
        if req.role != "integrador" and not shadow:   # the closing agent of an integration done is never held back
            self._check_budget(ticket_id)
        closing = at_start.state == M.MERGING and req.role == "integrador"
        await self._wait_slot(ticket_id, req, reviewing, shadow, closing)
        limits = self.hub.profile.limits
        minutes = req.timeout_min if closing or shadow else self._turn_min(ticket_id, req)
        turn_s = minutes * 60 if minutes else None
        # agy counts the time of its turn by itself: it is given room for the waits, and orq's clock ends the turn
        room = (limits.lock_wait_max_min or LOCK_WAIT_FIXED_MIN) * 60 if req.engine == "agy" else 0
        spec = TicketSpec(
            agent_id=self.hub.new_agent_id(req.role, ticket_id),
            engine=req.engine, model=req.model, effort=req.effort, cwd=cwd, role=req.role, mode=mode,
            # A role runs as Claude Code's own subagent; other engines get it in the brief (core/kit.py).
            ticket_id=ticket_id, native_agent=req.native_agent if req.engine == "claude" else None,
            resume=resume, json_schema=schema, denied_tools=denied_tools or [], add_dirs=add_dirs or [],
            max_turns=req.max_turns, max_budget_usd=req.max_budget_usd,
            timeout_s=turn_s + room if turn_s else None, turn_s=turn_s,
            lock_project=self.hub.profile.name, lock_wait_max_min=limits.lock_wait_max_min,
            lock_names=self._declared_locks(self.hub.mailbox.get(ticket_id)),
            lock_own=self.hub.profile.own_lock_keys(),
            allowed_tools=allowed_tools or [],
            # an author asks the person mid-turn for what its rules do not allow (Claude Code can)
            ask_host=mode == MODE_AUTHOR and req.engine == "claude",
            autopilot=mode == MODE_AUTHOR and autopilot(self.hub),
            web=mode == MODE_READONLY and at_start.web,
        )
        if spec.autopilot and not person_autopilot(self.hub.profile):
            # in the automatic mode only because full power is on: it goes back when it ends (_pleno_ended)
            self._pleno_auto = getattr(self, "_pleno_auto", set()) | {spec.agent_id}
        if mode == MODE_READONLY and req.engine == "agy":
            # a Claude reviewer greps and globs; an agy one runs read-only commands through orq's hook
            from .agy_hook import install_reader, why_no_reader_hook
            spec.read_hook = install_reader(cwd, self.hub.state_dir, spec) is not None
            if not spec.read_hook:          # its settings alone do not stop its web: without the hook it does not run
                if reviewing and self._decided(ticket_id):
                    raise TicketStopped()
                why = (f"{req.role} (agy) no se lanza: no se pudo poner el hook de orq que lo deja en solo lectura y sin "
                       f"web; {why_no_reader_hook(cwd, self.hub.state_dir, spec)}")
                if shadow:
                    raise ShadowSkipped(why)
                try:
                    self._move(ticket_id, M.ESCALATED, why)
                except MailboxError:
                    self._fail(ticket_id, why)
                raise TicketStopped()
        if mode == MODE_AUTHOR and req.engine == "agy":
            # what a Claude author gets through stdio, an agy author gets through a hook in its worktree: the
            # guard that keeps its writes inside, and the person's answer to what no rule allows
            from .agy_hook import install_author, why_no_author_hook
            if install_author(cwd, self.hub.state_dir, spec, persona=req.native_agent) is None:
                why = (f"{req.role} (agy) no se lanza: no se pudo poner el hook de orq que le impide escribir fuera de su "
                       f"carpeta y pregunta los permisos; {why_no_author_hook(cwd, self.hub.state_dir, spec)}")
                if closing:                 # the integration is done: it ends without its closing agent, and says so
                    self.hub.note(f"{ticket_id}: {why}")
                    return Outcome(ok=False, error=why)
                try:
                    self._move(ticket_id, M.ESCALATED, why)
                except MailboxError:
                    self._fail(ticket_id, why)
                raise TicketStopped()
        record = RunRecord(agent_id=spec.agent_id, role=req.role, engine=req.engine, model=req.model, effort=req.effort,
                           round=self.hub.mailbox.get(ticket_id).round, fresh=fresh)
        # What orq itself puts in front of the agent: the brief and what it tells it to read.
        record.brief_tokens = context.estimate_tokens(brief) + (reading.tokens if reading else 0)
        limit = self.hub.profile.context.warn_tokens
        if limit and record.brief_tokens > limit:
            self.hub.note(f"{ticket_id}: el encargo de {req.role} y su lectura pesan unos {record.brief_tokens} tokens "
                          f"(aviso a partir de {limit}). Revisa qué archivos manda leer el perfil o el ticket.")
        if reviewing and self._decided(ticket_id):
            raise TicketStopped()
        try:
            run = await self.hub.spawn(spec, brief)
        except LaunchRefused as exc:
            if shadow:
                raise ShadowSkipped(f"no se pudo lanzar: {exc}") from exc
            if reviewing and self._decided(ticket_id):
                raise TicketStopped() from exc
            self._fail(ticket_id, f"no se pudo lanzar {req.role}: {exc}")
            raise TicketStopped() from exc
        cancelled = looped = False
        waiter = asyncio.create_task(run.wait())
        loop_cut: asyncio.Future = asyncio.get_running_loop().create_future()
        look = self._loop_watch(ticket_id, req.role, spec.agent_id, shadow, loop_cut)
        self.hub.subscribe(look)
        try:
            while True:
                waits_for = {waiter} if looped or cancelled else {waiter, loop_cut}
                await asyncio.wait(waits_for, timeout=3, return_when=asyncio.FIRST_COMPLETED)
                done = waiter.done()
                view = self.hub.fleet.agents.get(spec.agent_id)
                if view is not None:
                    waits = getattr(run, "lock_wait", None)
                    view.lock_wait = waits.text if waits is not None and not done else ""
                if done:
                    break
                if not cancelled:
                    if self.hub.mailbox.get(ticket_id).state == M.CANCELLED:
                        cancelled = True
                        await run.stop("cancelado")
                    elif reviewing and self._decided(ticket_id):
                        cancelled = True
                        await run.stop("aprobado mientras se revisaba")
                    elif loop_cut.done() and not looped:
                        looped = True
                        await run.stop(f"{LOOP_REASON}: {loop_cut.result()[0]} veces seguidas la misma llamada")
        except asyncio.CancelledError:
            await run.stop("detenido")
            raise
        finally:
            self.hub.unsubscribe(look)
        outcome = waiter.result()
        from . import denials

        outcome.denials.extend(denials.take(self.hub.state_dir, spec.agent_id))   # what orq's own hooks refused
        view = self.hub.fleet.agents.get(spec.agent_id)
        record.session_id = outcome.session_id
        record.ended = time.time()
        record.exit_code = outcome.exit_code
        too_long = outcome.lock_wait_exceeded and not cancelled
        # cut while it waited for a lock: neither a good run nor a failed one of its model (core/evaluacion.py)
        record.ok = None if too_long else outcome.ok
        record.lock_wait_s = round(outcome.lock_wait_s, 1)
        record.turns = outcome.turns
        record.cost_usd = outcome.cost_usd
        record.cost_total_usd = outcome.cost_total_usd
        record.tokens_in = outcome.input_tokens
        record.tokens_out = outcome.output_tokens
        record.tokens_total_in = outcome.input_total
        record.tokens_total_out = outcome.output_total
        record.cache_read_tokens = outcome.cache_read_tokens
        record.thinking_tokens = outcome.thinking_tokens
        record.tokens_total_cache = outcome.cache_total
        record.tokens_total_thinking = outcome.thinking_total
        record.context_tokens = end_context(req.engine, outcome, resumed=bool(spec.resume),
                                            before=tuple(getattr(spec, "tokens_before", ()) or ()))
        record.note = shorten(outcome.error, 200) if not outcome.ok else ""
        looped = looped and outcome.end_reason.startswith(LOOP_REASON)
        if looped:
            times, call = loop_cut.result()
            record.note = f"{LOOP_REASON}: {times} veces seguidas la misma llamada: {shorten(call, 140)}"
        if view is not None and view.context_cut:
            record.note = (record.note + " " if record.note else "") + "se quedó sin ventana de contexto a mitad del trabajo"
        ticket = self.hub.mailbox.get(ticket_id)
        cut_before = any(r.note.startswith(LOOP_REASON) for r in ticket.runs)
        ticket.runs.append(record)
        if mode == MODE_AUTHOR and req.role != "integrador" and (outcome.ok or outcome.turns > 0):
            # only now had it for sure: a turn cut half way, or that failed before doing anything (having said its
            # session or not), may have left nothing in the conversation, and the next one is told again
            ticket.fresh_pending = None
            retro.author_turn(ticket)
        self.hub.mailbox.save(ticket)
        if cancelled or (reviewing and self._decided(ticket_id)):
            raise TicketStopped()
        if too_long and shadow:
            raise ShadowSkipped(outcome.end_reason)
        if too_long and ticket.state != M.MERGING:      # an integration goes on without its closing agent
            self._back_after_lock(ticket_id, req.role, outcome.end_reason)
            raise TicketStopped()
        if not outcome.ok:
            text = (outcome.error or "").lower()
            if (view is not None and (view.quota_hit or view.state == QUOTA)) or any(word in text for word in QUOTA_WORDS):
                self.hub.quota.mark_hit(req.engine, req.model)
                if shadow:
                    raise ShadowSkipped("cortado por cuota")
                self._pause_for_quota(ticket_id, outcome.error or "límite de uso")
                raise TicketStopped()
        if looped:
            if shadow:
                raise ShadowSkipped(outcome.end_reason)
            can_resume = bool(outcome.session_id) and (mode == MODE_AUTHOR or req.engine in RESUMABLE_REVIEW_ENGINES)
            if cut_before or not can_resume:
                self._stop_for_loop(ticket_id, req.role, times, cut_before)
                return outcome              # its ticket could not be stopped (it is being integrated): a turn that failed
            if self.hub.mailbox.get(ticket_id).state == M.CANCELLED:
                raise TicketStopped()
            self.hub.note(f"{ticket_id}: orq cortó el turno de {req.role} a las {times} llamadas iguales y retoma su sesión")
            again = await self._run_agent(ticket_id, req, loop_message(call, times, mode == MODE_READONLY), cwd=cwd,
                                          mode=mode, schema=schema, resume=outcome.session_id,
                                          allowed_tools=allowed_tools, denied_tools=denied_tools, add_dirs=add_dirs)
            again.denials[:0] = outcome.denials
            return again
        return outcome

    def _stop_for_loop(self, ticket_id: str, role: str, times: int, again: bool) -> None:
        """Its agent repeats itself and telling it did not help (or it has no session to tell): the person decides.
        The call is left out of the note, which the evaluation of models reads as orq's words: it is on the run."""
        note = (f"{role} da vueltas: "
                + (f"orq ya había cortado y retomado un turno de este ticket por repetir una llamada, y ha vuelto a pasar "
                   f"({times} seguidas)" if again else
                   f"hizo {times} veces seguidas la misma llamada y no hay sesión que retomar")
                + f". Cuál, en sus ejecuciones: orq ticket show {ticket_id}. Decide si sigue con otro encargo u otro agente")
        if self.hub.mailbox.get(ticket_id).state == M.MERGING:
            self.hub.note(f"{ticket_id}: {note}")
            return
        try:
            self._move(ticket_id, M.ESCALATED, note)
        except MailboxError:
            self.hub.note(f"{ticket_id}: {note}")
            return
        raise TicketStopped()

    def _back_after_lock(self, ticket_id: str, role: str, reason: str) -> None:
        """An agent spent ``[limits] lock_wait_max_min`` in the queue of a lock: its ticket goes back to the queue and
        its next turn resumes the same conversation."""
        self._safe_transition(ticket_id, M.WAITING_LOCK, f"{role} {reason}: no es un fallo suyo")
        self._safe_transition(ticket_id, M.QUEUED, "vuelve a la cola tras esperar un cerrojo")

    def _decided(self, ticket_id: str) -> bool:
        """Whether someone else moved a ticket under review to where only a person puts it: nothing of its
        pipeline may move it from there (back to its author, to failed)."""
        return self.hub.mailbox.get(ticket_id).state in (M.AWAITING_HUMAN, M.DONE)

    def _pause_for_quota(self, ticket_id: str, why: str, review: dict | None = None) -> None:
        """``review``: the review it goes on from (``Ticket.review_left``), when its reviewer did not get to start. A
        turn cut half way leaves none: its ticket goes through its author again."""
        ticket = self.hub.mailbox.get(ticket_id)
        ticket.review_left = {**review, "at": time.time()} if review else None
        ticket.state = M.PAUSED_QUOTA
        ticket.history.append(M.HistoryItem(state=M.PAUSED_QUOTA, note=shorten(why, 160)))
        ticket.wait = M.Wait(kind="quota", why=shorten(why, 160))
        self.hub.mailbox.save(ticket)
        from .resume import auto_resume
        self.hub.note(f"{ticket_id}: cortado por cuota; " + ("se reanuda solo cuando vuelva a haber margen" if auto_resume(self.hub)
                      else "la reanudación automática está apagada: devuélvelo a la cola cuando haya margen"))

    def _last_session(self, ticket: Ticket, role: str, engine: str | None = None) -> str | None:
        record = self._last_author_run(ticket, role, engine)
        return record.session_id if record else None

    @staticmethod
    def _last_author_run(ticket: Ticket, role: str, engine: str | None = None) -> RunRecord | None:
        """The run whose session an author would resume: its latest with a session, after any rescue or
        reassignment and on its own engine."""
        rescued = ((ticket.explored or {}).get("rescued") or {}).get("at") or 0
        reassigned = (ticket.reassigned or {}).get("at") or 0
        cutoff = max(rescued, reassigned)
        for record in reversed(ticket.runs):
            if record.started < cutoff:
                break                       # the explored or previous author's sessions cannot be resumed
            if engine and record.engine != engine:
                continue                    # sessions are not portable across engines
            if record.role == role and record.session_id:
                return record
        return None

    def _author_brief(self, ticket: Ticket, author: AgentReq, worktree: Path, branch: str
                      ) -> tuple[str, context.Reading | None]:
        """The whole brief of an author's new session, with what it is told to read."""
        reading = self._reading(ticket, author, "author", ticket.scope.allowed_write_globs)
        if reading is not None and author.engine not in ("claude", "ollama"):
            # a context file outside the project reaches an agy author as it reaches its researcher: a copy
            # in its own folder (kept out of git), since a folder added to its workspace would move its work
            from .write_guard import keep_out_of_git
            reading.files = [self._bring_in(name, worktree) for name in reading.files]
            keep_out_of_git(worktree, Path(".orq"))
        return context.author_brief(ticket, self.hub.profile, str(worktree), branch, reading, engine=author.engine), reading

    async def _clean_correction(self, ticket_id: str, author: AgentReq, worktree: Path, base: str, branch: str,
                                why: str, carried_read: int = 0) -> tuple[str, context.Reading | None, int] | None:
        """An author's correction in a clean session (``[limits] fresh_correction_at``): its whole brief and, in the
        same message, where it is (``reassign.fresh_section``: its last delivery, its branch, and ``why``, whole).
        None to resume its conversation as always: off, under the limit, a context orq does not know, or anything
        that fails here, a handoff with a part missing included (that only costs the saving). ``carried_read``: a
        clean correction already decided that never got to a session (``Ticket.fresh_pending``), made again."""
        limit = self.hub.profile.limits.fresh_correction_at
        if not limit:
            return None
        ticket = self.hub.mailbox.get(ticket_id)
        read = carried_read or fresh_correction(limit, self._last_author_run(ticket, author.role, author.engine))
        if not read:
            return None
        from . import reassign

        try:
            message, reading = self._author_brief(ticket, author, worktree, branch)
            section = await reassign.fresh_section(ticket, worktree, base, self.hub.state_dir, why, read)
        except Exception as exc:
            self.hub.note(f"{ticket_id}: no se pudo preparar la corrección en sesión limpia ({shorten(str(exc), 120)}); "
                          "el autor sigue en su sesión")
            return None
        self.hub.note(f"{ticket_id}: el autor corrige en una sesión limpia (la anterior leía unos {read // 1000} k "
                      f"tokens por llamada; [limits] fresh_correction_at = {limit})")
        return message + "\n" + section, reading, read

    def _mark_fresh(self, ticket_id: str, why: str, read: int = 0, *, notes: bool = False, resume: bool = False) -> None:
        """What the author has to be told is kept on the ticket until a turn has taken it (``Ticket.fresh_pending``),
        so that neither an orq that closes meanwhile (locks may be waited for a long time) nor a launch that fails loses
        it. ``notes``: it has those that were taken, which are not pending any more."""
        ticket = self.hub.mailbox.get(ticket_id)
        ticket.fresh_pending = {"why": why, "read": read, "at": time.time(), **({"resume": True} if resume else {})}
        self.hub.mailbox.save(ticket)
        if notes:
            notes_kept(self.hub.state_dir, ticket_id)

    def _unmark_fresh(self, ticket_id: str) -> None:
        """What the author had to be told reached it."""
        ticket = self.hub.mailbox.get(ticket_id)
        if ticket.fresh_pending is not None:
            ticket.fresh_pending = None
            self.hub.mailbox.save(ticket)

    def _with_carried(self, ticket_id: str, why: str) -> str:
        """``why``, after what the author had to be told and never reached it (``Ticket.fresh_pending``), when its next
        turn is not the start of a pass: a repetition of its gates."""
        carried = str((self.hub.mailbox.get(ticket_id).fresh_pending or {}).get("why") or "")
        return f"{carried}\n\n{why}" if carried else why

    @staticmethod
    def _prev_review_verdict(ticket: Ticket, review: ReviewReq) -> dict | None:
        """Latest non-shadow verdict of this exact reviewer in an earlier round of the current attempt."""
        if ticket.round <= 0:
            return None
        label = review.label()
        for v in reversed(ticket.verdicts):
            if not isinstance(v, dict):
                continue
            if v.get("mode") in ("shadow", "asset"):
                continue
            if str(v.get("attempt") or "") != "":
                continue
            if v.get("reviewer") != label:
                continue
            if int(v.get("round") or 0) < ticket.round:
                return v
        return None

    def _last_review_session(self, ticket: Ticket, review: ReviewReq) -> str | None:
        """Latest successful session of this exact reviewer (role, engine, model, effort) after any
        reassignment or rescue, when its engine supports resuming."""
        if review.engine not in RESUMABLE_REVIEW_ENGINES:
            return None
        rescued = ((ticket.explored or {}).get("rescued") or {}).get("at") or 0
        reassigned = (ticket.reassigned or {}).get("at") or 0
        cutoff = max(rescued, reassigned)
        for record in reversed(ticket.runs):
            if record.started < cutoff:
                continue                    # runs before a reassignment or rescue cannot be resumed
            if (
                record.ok is True
                and record.role == review.role
                and record.engine == review.engine
                and record.model == review.model
                and (record.effort or None) == (review.effort or None)
                and record.session_id
            ):
                return record.session_id
        return None

    # -- research --------------------------------------------------------

    async def _research(self, ticket: Ticket) -> None:
        req = ticket.author or (ticket.reviews[0] if ticket.reviews else None)
        assert req is not None
        if ticket.web and req.engine not in WEB_TOOLS:      # reassigned: it would spend its turn without its sources
            self._fail(ticket.id, f"lleva acceso a la web y orq no sabe dárselo a {req.engine}: reasígnalo a "
                                  f"{' o '.join(WEB_TOOLS)}, o créalo de nuevo sin --web")
            return
        root = self.hub.profile.root
        if ticket.web:
            self.hub.note(f"{ticket.id}: {req.role} trabaja con acceso a la web de solo lectura")
        self._move(ticket.id, M.AUTHORING)
        cwd, snapshot, copied, live = root, None, None, None
        in_repo = await gitops.is_repo(root)
        if req.engine != "agy" and in_repo:
            # Claude reads the project folder itself, without a shell: its brief says which commit that is and
            # what differs from it, which is what it would otherwise ask git for (T-010)
            head = await gitops.rev_parse(root, "HEAD")
            if head:
                changed = await _insist(lambda: gitops.uncommitted(root))
                if changed is not None:     # not known: its brief does not say the folder is clean
                    live = (head, changed)
        if req.engine == "agy" and in_repo:
            # Claude Code can be held to read-only tools (also when it runs a local model); agy cannot,
            # so it works on a copy. Of a fixed commit, which its brief names: otherwise the agent spends a
            # permission (git ls-files) finding out whether the copy is what git has
            snapshot = self.hub.state_dir / "snapshots" / ticket.id
            copied = await gitops.rev_parse(root, "HEAD")
            await gitops.export_snapshot(root, copied or "HEAD", snapshot)
            cwd = snapshot
        try:
            reading = self._reading(ticket, req, "research")
            # a context file outside the project is denied unless its folder is in the session (not for agy,
            # which would work inside that folder instead: it gets a copy of the file in its own copy)
            outside = context.outside_dirs(ticket, root) if req.engine in ("claude", "ollama") else []
            if snapshot is not None and reading is not None:
                reading.files = [self._bring_in(name, snapshot) for name in reading.files]
            if snapshot is not None:
                self._write_index(snapshot)
            outcome = await self._run_agent(ticket.id, req, context.research_brief(ticket, self.hub.profile, reading,
                                                                                   commit=copied, live=live),
                                            cwd=cwd, mode=MODE_READONLY, reading=reading, add_dirs=outside)
        finally:
            if snapshot is not None:
                shutil.rmtree(snapshot, ignore_errors=True)
        if not outcome.ok:
            self._fail(ticket.id, f"{req.role} no terminó: {outcome.error}")
            return
        path = self._deliveries() / f"{ticket.id}.md"
        atomic_write_text(path, outcome.text.strip() + "\n")
        ticket = self.hub.mailbox.get(ticket.id)
        ticket.delivery = str(path)
        ticket.result_summary = shorten(outcome.text, 300)
        self.hub.mailbox.save(ticket)
        asked = context.blocked_by(outcome.text, outcome.denials)
        if asked:
            # the report is there, but the agent says it could not deliver without a permission: it escalates,
            # because the agent said so. When the report has substance, what was blocked may have been secondary:
            # the person can close it from Te esperan, and with the autopilot on so can the Maestro
            # (orq ticket aceptar, core/autopilot.may_accept)
            whole = context.substantial_report(outcome.text)
            self._move(ticket.id, M.ESCALATED, f"informe en {path}; pide permiso: {shorten(asked, 200)}"
                       + ("; el informe está entregado: si lo bloqueado era secundario, basta con cerrarlo" if whole else ""))
            return
        left = context.unverified(outcome.text)
        self._move(ticket.id, M.DONE, f"informe en {path}" + (f"; quedó sin verificar: {shorten(left, 200)}" if left else ""))

    @staticmethod
    def _write_index(folder: Path) -> None:
        """Every file of an agent's copy, one per line: read-only, agy has no tool to list a folder."""
        names = sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*")
                       if path.is_file() and ".git" not in path.relative_to(folder).parts)
        target = folder / context.FILE_INDEX
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("".join(name + chr(10) for name in names), encoding="utf-8")
        except OSError:
            pass

    def _bring_in(self, name: str, snapshot: Path) -> str:
        """A context file outside the project, copied into an agent's copy of it; its new relative path."""
        path = Path(name)
        if not path.is_absolute() or not path.is_file():
            return name
        target = snapshot / ".orq" / "contexto" / path.name
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        except OSError:
            return name
        return target.relative_to(snapshot).as_posix()

    # -- review of something that already exists --------------------------

    async def _review_only(self, ticket: Ticket) -> None:
        base_req = ticket.reviews[0] if ticket.reviews else ticket.author
        assert base_req is not None
        mode = "spec_review" if ticket.kind == "spec_review" else "blind_audit"
        review = ReviewReq(**{**base_req.model_dump(), "mode": mode})
        root = self.hub.profile.root
        if not await gitops.is_repo(root):
            self._fail(ticket.id, "la revisión necesita un repositorio git")
            return
        # Who wrote what is under review: what the ticket declares, or failing that, who signed the commits.
        spec = ticket.kind == "spec_review"
        signed = {} if ticket.reviewed_model else labs_signing(await asyncio.to_thread(
            commit_text, root, None if spec else ticket.target, ticket.base, ticket.target if spec else None))
        problem, independence = audit_independence(ticket.same_lab_audit, ticket.reviewed_model, review.model, signed)
        if problem:
            self._fail(ticket.id, problem)
            return
        self._move(ticket.id, M.PREPARING, "" if independence.startswith("comprobada") else f"independencia {independence}")
        if spec:
            ref, base = ticket.base or "HEAD", None
        else:
            ref, base = ticket.target or "HEAD", ticket.base
        commit = await gitops.rev_parse(root, ref)
        if commit is None:
            self._fail(ticket.id, f"no existe la referencia {ref}")
            return
        verdict, checked, path = await self._one_review(ticket.id, review, commit, base, diff=not spec,
                                                        independence=independence)
        if verdict is None:
            return
        verified = sum(1 for f in checked if f.get("citation") == "ok")
        if ticket.exam and not ticket.same_lab_audit:
            # a seeded exam (core/examenes.py): graded now, and it waits for nobody
            from . import examenes

            exam = next((e for e in examenes.load(self.hub.state_dir) if e["id"] == ticket.exam), None)
            result = examenes.grade(exam, self.hub.mailbox.get(ticket.id)) if exam else None
            said = ("detectado" + (" como bloqueante" if result["blocking"] else "") if result and result["detected"]
                    else "no detectado") if result else "sin ficha"
            self._move(ticket.id, M.DONE, f"examen {ticket.exam}: {said} ({len(checked)} hallazgos)")
            return
        self._move(ticket.id, M.AWAITING_HUMAN,
                   f"veredicto {verdict.get('verdict')}" + (f" ({NOT_INDEPENDENT})" if ticket.same_lab_audit else "")
                   + f": {len(checked)} hallazgos, {verified} con cita verificada. {path}")

    async def _one_review(self, ticket_id: str, review: ReviewReq, commit: str, base: str | None, *,
                          diff: bool, independence: str = "", shadow: bool = False
                          ) -> tuple[dict | None, list[dict], Path | None]:
        """Run one independent reviewer on a snapshot. Returns (verdict, checked findings, report path).

        A ``shadow`` reviewer (method v3) gets the same copy and brief, but nothing it says moves the ticket: its
        verdict goes to ``shadow_verdicts``, and a failure only ends it (``ShadowSkipped``)."""
        def fail(why: str) -> None:
            if shadow:
                raise ShadowSkipped(why)
            if self._decided(ticket_id):
                raise TicketStopped()       # approved meanwhile: its review going wrong does not undo that
            self._fail(ticket_id, why)

        root = self.hub.profile.root
        snapshot = self.hub.state_dir / "snapshots" / f"{ticket_id}-{review.role}"
        # The author's own report must not reach whoever judges the change: it is kept out of the
        # copy and out of the patch.
        hidden = [self.hub.profile.reports_dir] if self.hub.profile.reports_dir else []
        # Generated files (a Unity animation is tens of thousands of YAML lines) would fill the reviewer's
        # context without anything to judge: out of the patch, still in the copy.
        patch_hidden = hidden + list(self.hub.profile.review_exclude)
        try:
            count = await gitops.export_snapshot(root, commit, snapshot)
            for folder in hidden:
                target = (snapshot / folder).resolve()
                if target != snapshot.resolve() and snapshot.resolve() in target.parents:
                    shutil.rmtree(target, ignore_errors=True)
            stat = ""
            touched: list[str] = []
            prev_verdict: dict | None = None
            has_changes = False
            changes_stat = ""
            if diff:
                patch = await gitops.diff_text(root, base, commit, exclude=patch_hidden)
                (snapshot / ".orq").mkdir(exist_ok=True)
                (snapshot / ".orq" / "DIFF.patch").write_text(patch, encoding="utf-8", newline="\n")
                now = self.hub.mailbox.get(ticket_id)
                if now.evidence or now.evidence_skipped:
                    from . import evidencia
                    (snapshot / ".orq" / "PRUEBAS.md").write_text(evidencia.render(now.evidence, now.evidence_skipped),
                                                                  encoding="utf-8", newline="\n")
                if not shadow:
                    prev_verdict = self._prev_review_verdict(now, review)
                if prev_verdict is not None:
                    prev_commit = str(prev_verdict.get("commit") or "").strip()
                    if prev_commit and await gitops.rev_parse(root, prev_commit):
                        try:
                            changes_patch = await gitops.diff_text(root, prev_commit, commit, exclude=patch_hidden)
                            (snapshot / ".orq" / "CAMBIOS.patch").write_text(changes_patch, encoding="utf-8", newline="\n")
                            changes_stat = await gitops.diff_stat(root, prev_commit, commit, exclude=patch_hidden)
                            has_changes = True
                        except gitops.GitError:
                            has_changes = False
                stat = await gitops.diff_stat(root, base, commit, exclude=hidden)
                read = await _insist(lambda: gitops.changed_files(root, base or f"{commit}~1", commit))
                if read is None:
                    # what it is given to read depends on them: from the patch it already has, and all it may write,
                    # which stands for what the patch leaves out. More to read, never less
                    read = [*gitops.patch_files(patch), *now.scope.allowed_write_globs]
                    self.hub.note(f"{ticket_id}: git no contestó al listar los archivos cambiados; la lectura de "
                                  f"{review.role} sale del parche y del alcance del ticket")
                touched = read
            if review.engine == "agy":
                self._write_index(snapshot)
            self.hub.note(f"{ticket_id}: copia de {commit[:8]} lista ({count} archivos) para {review.role}")
            if not shadow and self._decided(ticket_id):
                raise TicketStopped()       # approved while this copy was made (a second reviewer's)
            ticket = self.hub.mailbox.get(ticket_id) if shadow else self._move(ticket_id, M.REVIEW)
            if not diff and ticket.target:
                touched = [ticket.target]
            has_evidence = (snapshot / ".orq" / "PRUEBAS.md").is_file()
            followup = (
                context.review_followup_section(prev_verdict, has_changes=has_changes, changes_stat=changes_stat)
                if prev_verdict is not None else ""
            )
            resume_session = self._last_review_session(ticket, review) if prev_verdict is not None else None
            if resume_session:
                short_brief = context.review_followup_brief(
                    ticket, review, prev_verdict=prev_verdict, has_changes=has_changes,
                    commit=commit, changes_stat=changes_stat, has_evidence=has_evidence,
                )
                outcome = await self._run_agent(ticket_id, review, short_brief, cwd=snapshot, mode=MODE_READONLY,
                                                schema=VERDICT_SCHEMA, reading=None, shadow=shadow,
                                                resume=resume_session)
                verdict = (
                    (outcome.structured if isinstance(outcome.structured, dict) else _json_from_text(outcome.text))
                    if outcome.ok else None
                )
                if not outcome.ok or not isinstance(verdict, dict) or "verdict" not in verdict:
                    why = outcome.error if not outcome.ok else "no entregó un veredicto con el formato pedido"
                    self.hub.note(f"{ticket_id}: no se pudo retomar la sesión de {review.role} "
                                  f"({shorten(why, 120)}); se repite desde cero")
                    reading = self._reading(ticket, review, "reviewer", touched)
                    full_brief = context.review_brief(ticket, review, self.hub.profile, stat=stat, has_diff=diff,
                                                      reading=reading, has_evidence=has_evidence, commit=commit,
                                                      followup=followup)
                    outcome = await self._run_agent(ticket_id, review, full_brief, cwd=snapshot, mode=MODE_READONLY,
                                                    schema=VERDICT_SCHEMA, reading=reading, shadow=shadow)
                    verdict = (
                        (outcome.structured if isinstance(outcome.structured, dict) else _json_from_text(outcome.text))
                        if outcome.ok else None
                    )
            else:
                reading = self._reading(ticket, review, "reviewer", touched)
                brief = context.review_brief(ticket, review, self.hub.profile, stat=stat, has_diff=diff, reading=reading,
                                             has_evidence=has_evidence, commit=commit, followup=followup)
                outcome = await self._run_agent(ticket_id, review, brief, cwd=snapshot, mode=MODE_READONLY,
                                                schema=VERDICT_SCHEMA, reading=reading, shadow=shadow)
                verdict = (
                    (outcome.structured if isinstance(outcome.structured, dict) else _json_from_text(outcome.text))
                    if outcome.ok else None
                )
            if not outcome.ok:
                fail(f"{review.role} no terminó: {outcome.error}")
                return None, [], None
            if not isinstance(verdict, dict) or "verdict" not in verdict:
                fail(f"{review.role} no entregó un veredicto con el formato pedido")
                return None, [], None
            checked = verify_findings(list(verdict.get("findings") or []), snapshot)
        except gitops.GitError as exc:
            fail(str(exc))
            return None, [], None
        except Exception as exc:
            if not shadow and self._decided(ticket_id):
                raise TicketStopped() from exc
            raise
        finally:
            shutil.rmtree(snapshot, ignore_errors=True)
        ticket = self.hub.mailbox.get(ticket_id)
        stem = self._free_stem(f"{ticket_id}-{review.role}-r{ticket.round}", ".md")
        path = self._deliveries() / f"{stem}.md"
        atomic_write_text(path, render_verdict(f"{ticket.id} {ticket.title}", review.label(), verdict, checked, independence,
                                               marked=ticket.same_lab_audit and not shadow))
        atomic_write_text(self._deliveries() / f"{stem}.json",
                          json.dumps({"verdict": verdict, "checked": checked, "independence": independence},
                                     indent=2, ensure_ascii=False))
        record = {
            "reviewer": review.label(), "mode": "shadow" if shadow else review.mode, "round": ticket.round,
            "commit": commit, "verdict": verdict.get("verdict"), "summary": shorten(verdict.get("summary") or "", 300),
            "findings": len(checked), "verified": sum(1 for f in checked if f.get("citation") == "ok"),
            "items": finding_items(checked, 1 if shadow else next_number(ticket.verdicts, ticket.round)),
            "report": str(path), "independence": independence,
        }
        if shadow:
            record["of"] = (ticket.shadow or {}).get("of")
            ticket.shadow_verdicts.append(record)
        else:
            ticket.verdicts.append(record)
            ticket.delivery = str(path)
        self.hub.mailbox.save(ticket)
        return verdict, checked, path

    # -- the shadow reviewer (method v3, phase 3.2) ------------------------

    def _start_shadow(self, ticket_id: str, review: ReviewReq, head: str, base: str | None) -> "asyncio.Task | None":
        """Launch the ticket's shadow reviewer next to the real one it follows, if it has one."""
        ticket = self.hub.mailbox.get(ticket_id)
        if not ticket.shadow or ticket.shadow.get("of") != review.label():
            return None
        follows = self.hub.profile.evaluacion.sombra_rondas
        if follows > 0 and ticket.round >= follows:   # later rounds cost as much and measure little
            return None
        since = (self._reviewing.get(ticket_id) or {}).get("at")
        if since and any(v.get("commit") == head and int(v.get("round") or 0) == ticket.round and not v.get("attempt")
                         for v in ticket.shadow_verdicts):
            return None                 # it gave its verdict on this commit before the real one paused for quota
        from .exploracion import shadow_req

        req = shadow_req(ticket)
        _, independence = authorship(ticket.author.model if ticket.author else "", req.model, {})

        async def run() -> None:
            try:
                await self._one_review(ticket_id, req, head, base, diff=True, independence=independence, shadow=True)
            except (ShadowSkipped, TicketStopped) as exc:
                self.hub.note(f"{ticket_id}: el revisor sombra no dio veredicto ({exc or 'parado'}); el ticket sigue igual")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # the shadow never breaks the ticket
                self.hub.note(f"{ticket_id}: el revisor sombra falló ({type(exc).__name__}: {exc}); el ticket sigue igual")

        return asyncio.create_task(run())

    async def _end_shadow(self, ticket_id: str, task: "asyncio.Task | None") -> None:
        """Wait for the shadow a while after the real reviewer finished, then let it go: it never holds the ticket
        back for long, and nothing else writes the ticket while it may."""
        if task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=SHADOW_GRACE_S)
        except asyncio.TimeoutError:
            task.cancel()
            self.hub.note(f"{ticket_id}: el revisor sombra tardaba demasiado; se corta sin veredicto")
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    # -- implement -------------------------------------------------------

    async def _implement(self, ticket: Ticket) -> None:
        try:
            await self._implement_pass(ticket)
        finally:
            self._reviewing.pop(ticket.id, None)
            if ticket.gates_again:
                self._end_gates_again(ticket.id)

    # -- going on from a review that paused for quota (Ticket.review_left) ----

    def _gates_asked(self, ticket: Ticket) -> dict[str, str]:
        """The gates of a ticket and what each one checks now: a change in them is not what passed."""
        gates = self.hub.profile.gates
        return {n: f"{reuso.fingerprint(gates[n], gates[n].cmd)} {' '.join(gates[n].when)}" if n in gates else ""
                for n in compuertas.named(ticket, gates)}

    @staticmethod
    def _judged(ticket: Ticket, left: dict) -> Counter:
        """Who already gave a verdict in this review, on its commit. All of them let it go on: one that did not would
        have ended the review. Counted, since two reviewers may be the same model with another role."""
        return Counter(str(v.get("reviewer")) for v in ticket.verdicts[int(left.get("verdicts") or 0):]
                       if v.get("commit") == left.get("commit") and v.get("mode") not in ("shadow", "asset"))

    def _next_reviewer(self, ticket: Ticket, left: dict) -> ReviewReq | None:
        """The first reviewer that has not judged the commit of this review yet."""
        judged = self._judged(ticket, left)
        for review in ticket.reviews:
            if judged[review.label()] <= 0:
                return review
            judged[review.label()] -= 1
        return None

    def _review_void(self, ticket: Ticket) -> str:
        """Why a ticket cannot go on from the review it left, by what orq has written down; "" when it can. What git
        says is looked at when it starts (``_review_moved``)."""
        left = ticket.review_left or {}
        author = ticket.author.label() if ticket.author else ""
        if not left.get("commit"):
            return "falta el registro de la entrega"
        if left.get("author") != author or ((ticket.reassigned or {}).get("at") or 0) > (left.get("at") or 0):
            return "su autor se reasignó durante la pausa"
        if left.get("round") != ticket.round or left.get("base") != ticket.base:
            return "su ronda o su base ya no son las de la entrega"
        if bool(left.get("again")) != ticket.gates_again:
            return "se devolvió a su autor"
        if left.get("gates") != self._gates_asked(ticket):
            return "sus compuertas ya no son las que pasaron"
        # a repetition of its gates leaves the notes for its author's next turn, as always
        if not ticket.gates_again and (ticket.fresh_pending or forcing_notes(self.hub.state_dir, ticket.id)):
            return "hay notas nuevas para su autor"
        if not ticket.gates_again and self._validators_ready(ticket):
            return "hay pruebas de un validador por traer a su rama"
        return ""

    async def _review_moved(self, ticket: Ticket, worktree: Path) -> str:
        """Why the branch is not what was delivered, as git says; "" when its tip is that very commit."""
        commit = str((ticket.review_left or {}).get("commit"))
        if not worktree.exists() or str(worktree) in worktrees.leftovers(self.hub.state_dir):
            return "su carpeta de trabajo ya no está"
        try:
            head = await gitops.rev_parse(worktree, "HEAD")
            tip = await gitops.rev_parse(self.hub.profile.root, ticket.scope.branch or f"orq/{ticket.id.lower()}")
            if head != commit or tip != commit:
                return f"su rama cambió desde la entrega (era {commit[:7]}, ahora {(tip or head or 'no se sabe')[:7]})"
            dirty = await _insist(lambda: gitops.uncommitted(worktree))
            if dirty is None:
                return "git no pudo decir si su carpeta tiene cambios sin confirmar"
            if dirty:
                return "su carpeta tiene cambios sin confirmar"
        except (gitops.GitError, OSError) as exc:
            return f"git no pudo decir cómo está su rama ({shorten(str(exc), 80)})"
        return ""

    def _end_gates_again(self, ticket_id: str) -> None:
        """A repetition of a ticket's gates (core/compuertas.py) is over, whatever its end, unless it only paused
        (its reviewer out of quota, a lock): then it goes on as a repetition when the ticket goes back to the queue,
        never as its author's turn."""
        try:
            ticket = self.hub.mailbox.get(ticket_id)
            if ticket.gates_again and ticket.state not in (M.PAUSED_QUOTA, M.WAITING_LOCK):
                ticket.gates_again = False
                self.hub.mailbox.save(ticket)
        except (MailboxError, OSError, ValueError):
            pass

    async def _implement_pass(self, ticket: Ticket) -> None:
        author = ticket.author
        if author is None:
            self._fail(ticket.id, "un ticket de implementación necesita autor")
            return
        # «orq ticket compuertas» (core/compuertas.py): this pass is only its gates; the flag stays until it ends
        gates_only = ticket.gates_again
        from . import reassign

        for review in ticket.reviews:
            problem, _ = reassign.check_review_independence(self.hub.profile, ticket, author.model, review.model)
            if problem:
                self._fail(ticket.id, problem)
                return
        root = self.hub.profile.root
        if not await gitops.is_repo(root):
            self._fail(ticket.id, "implementar necesita un repositorio git")
            return
        worktree = worktrees.folder_for(self.hub.profile, ticket)
        if not gates_only and not worktree.exists() and self._waits_for_space(ticket):
            return                          # still in the queue (``orq run``; ``tick`` asks before starting it)
        # paused because a reviewer had no quota: if what was delivered is still that, it goes on from that review
        left, not_left = ticket.review_left, ""
        if left:
            void = self._review_void(ticket) or await self._review_moved(ticket, worktree)
            now = self.hub.mailbox.get(ticket.id)
            now.review_left = None                  # taken: only another pause in its review writes it again
            self.hub.mailbox.save(now)
            if void:
                not_left = (f"no retoma la revisión que quedó en pausa: {void}; "
                            + ("repite sus compuertas" if gates_only else "sigue el camino completo"))
                left = None
        if left:
            self._reviewing[ticket.id] = left
            self._move(ticket.id, M.REVIEW, f"retoma la revisión de {left['commit'][:7]}, ya entregado y con sus "
                                            "compuertas pasadas: sin turno del autor ni compuertas")
        elif gates_only:
            self._move(ticket.id, M.GATE, f"{M.GATES_AGAIN_NOTE}: sobre su rama tal como está, sin turno del autor"
                                          + (f" ({not_left})" if not_left else ""))
        else:
            self._move(ticket.id, M.PREPARING, not_left)
        branch = ticket.scope.branch or f"orq/{ticket.id.lower()}"
        base = ticket.base if ticket.base and len(ticket.base) == 40 else await gitops.rev_parse(root, ticket.base or "HEAD")
        if base is None:
            self._fail(ticket.id, f"no existe la referencia {ticket.base or 'HEAD'}")
            return
        if gates_only and not worktree.exists():
            self._move(ticket.id, M.ESCALATED,
                       f"{M.GATES_AGAIN_NOTE}: su carpeta de trabajo ya no está ({ticket.worktree or worktree}). "
                                               f"Para que su autor lo rehaga: orq ticket requeue {ticket.id}")
            return
        if str(worktree) in worktrees.leftovers(self.hub.state_dir):
            try:                            # half deleted: never worked in as it is
                await asyncio.to_thread(worktrees.remove, root, worktree, self.hub.state_dir)
            except OSError as exc:
                self._fail(ticket.id, f"no se pudo preparar la carpeta de trabajo: {exc}")
                return
        if worktree.exists() and (worktrees.of_another(root, worktree)
                                  or self.hub.profile.worktrees.dir and not ticket.worktree
                                  and not worktrees.belongs(root, worktree)):
            self._fail(ticket.id, f"{worktree} ya existe y no es una carpeta de trabajo de este repositorio: si otro "
                                  "proyecto usa la misma [worktrees] dir, dale a cada uno la suya")
            return
        if not worktree.exists():
            try:
                await gitops.add_worktree(root, worktree, branch, base)
            except gitops.GitError as exc:
                self._fail(ticket.id, str(exc))
                return
            spec_wt = self.hub.profile.worktrees
            if spec_wt.link or spec_wt.copy_files or spec_wt.seed:
                started = time.time()
                try:
                    done = await asyncio.to_thread(worktrees.prepare, root, worktree, self.hub.state_dir, spec_wt)
                except OSError as exc:
                    self._fail(ticket.id, f"no se pudo preparar la carpeta de trabajo: {exc}")
                    return
                if done:
                    self.hub.note(f"{ticket.id}: carpeta de trabajo lista en {time.time() - started:.0f} s ({'; '.join(done)})")
        if self.hub.profile.attachments_dir:
            # every time, not only when the folder is new: one made before this existed, or before the
            # project changed where attachments go, needs it too
            await asyncio.to_thread(deliveries.keep_out_of_git, root, self.hub.profile.attachments_dir)
        ticket = self.hub.mailbox.get(ticket.id)
        ticket.worktree, ticket.base, ticket.scope.branch = str(worktree), base, branch
        self.hub.mailbox.save(ticket)
        # a validator that already delivered: its tests are in the branch before the author starts (not when only
        # its gates are repeated: they check the branch as it is)
        problem = "" if gates_only or left else await self._bring_validators(ticket.id, worktree)
        if problem:
            self._move(ticket.id, M.ESCALATED, problem)
            return

        allowed = AUTHOR_GIT_TOOLS + list(self.hub.profile.author_allowed_tools)
        denied: list[str] = []
        # The folders the worktree shares with the main checkout (notes, a role's memory) are links: an
        # engine that checks paths sees them outside its folder and refuses to read them, so their real
        # place is opened explicitly.
        extra_dirs: list[Path] = [(root / rel).resolve() for rel in self.hub.profile.worktrees.link
                                  if (root / rel).is_dir()]
        if author.engine != "claude":
            # Claude Code reads the project's own permissions in the worktree; other engines get them
            # translated, and the main repository's git folder, which a worktree's commits write to.
            found = kit_for(self.hub.profile)
            if found is not None and self.hub.profile.kit.permissions:
                allowed += [r for r in found.allow if r not in allowed]
                denied = list(found.deny)
            # Codex writes commits to the main repository's git folder: it must be writable for it.
            # (agy must NOT get it: with it in the workspace agy works inside .git; see adapters/agy.py.)
            if author.engine == "codex":
                common = await gitops.common_dir(worktree)
                if common is not None:
                    extra_dirs.append(common)
        by_launch = [n for n in self.hub.profile.locks_per_launch if n in map(str.lower, ticket.locks)]
        allowed += lanzamiento.wrapped_rules(allowed, by_launch)        # each command it may run, also under its lock
        if author.engine in ("claude", "ollama"):
            # a context file outside the project (a report in orq's deliveries) is denied unless its folder is
            # part of the session. Not for agy: it would work inside that folder instead.
            extra_dirs += [d for d in context.outside_dirs(ticket, root) if d not in extra_dirs]
        session = self._last_session(ticket, author.role, engine=author.engine)
        reading: context.Reading | None = None
        reviewed_head: str | None = None
        #: the tokens per call of the conversation the next author turn leaves behind to correct in a clean session,
        #: and why it corrects (kept on the ticket until it gets there: Ticket.fresh_pending)
        fresh, fresh_why = 0, ""
        # what its author had to be told and never got to a session (orq closed, the launch failed): no conversation
        # that can be resumed has it. Not in a repetition of its gates: it waits for its author
        carried = {} if gates_only else dict(ticket.fresh_pending or {})
        carried_why = str(carried.get("why") or "")
        if session:
            message = "Continúa el encargo desde donde te quedaste. Si ya terminaste, entrega."
            # only its gates: a note waits for the author's next turn, it is not taken for a turn that does not come
            pending = [] if gates_only or left else take_notes(self.hub.state_dir, ticket.id)
            why = "\n\n".join(part for part in (carried_why, notes_message(pending) if pending else "") if part)
            if why:
                # sent back with notes after it delivered, or a correction to make again: a correction. The
                # notes, taken once, go in one message or the other; after a cut they go on its conversation
                clean = None
                again = bool(carried_why) and not carried.get("resume")
                corrects = again or back_for_correction(ticket)
                self._mark_fresh(ticket.id, why, int(carried.get("read") or 0), notes=bool(pending),
                                 resume=not corrects)
                if corrects:
                    clean = await self._clean_correction(ticket.id, author, worktree, base, branch, why,
                                                         carried_read=int(carried.get("read") or 0))
                if clean:
                    message, reading, fresh = clean
                    fresh_why, session = why, None
                elif again:
                    message = ("Tu turno anterior se cortó antes de terminar y esto es lo que había que corregir; "
                               "atiéndelo:\n\n" + why + "\n\n" + message)
                else:
                    message = why + "\n\n" + message
        else:
            message, reading = self._author_brief(ticket, author, worktree, branch)
            if ticket.reassigned:
                from . import reassign
                handoff = await reassign.handoff_section(ticket, worktree, base, self.hub.state_dir)
                if handoff:
                    message = message + "\n" + handoff
                pending = [] if gates_only or left else take_notes(self.hub.state_dir, ticket.id)
                if pending:
                    message = message + "\n" + notes_message(pending)
                    self._mark_fresh(ticket.id, self._with_carried(ticket.id, notes_message(pending)), notes=True)
            if carried_why:
                message += "\n## Lo que quedó por corregir\n" + carried_why + "\n"
        skip_author = gates_only or bool(left)
        while True:
            unproven = False            # its author asked to replan with nothing orq can check
            if not skip_author:
                if gates_only:
                    # after a repetition of its gates its reviewer asked for changes: from here, its author's turn
                    self._end_gates_again(ticket.id)
                await self._hold_locks(ticket.id)
                said = f"ronda {self.hub.mailbox.get(ticket.id).round}"
                if fresh:
                    said += f"; corrección en sesión limpia: la anterior leía {fresh // 1000} k tokens por turno"
                self._move(ticket.id, M.AUTHORING, said)
                if fresh:
                    self._mark_fresh(ticket.id, fresh_why, fresh)
                outcome = await self._run_agent(ticket.id, author, message, cwd=worktree, mode=MODE_AUTHOR,
                                                resume=None if fresh else session, allowed_tools=allowed,
                                                reading=reading, denied_tools=denied, add_dirs=extra_dirs,
                                                fresh=bool(fresh))
                if outcome.ok:
                    self._unmark_fresh(ticket.id)       # of one that failed, ``_run_agent`` knows if it was told
                reading, fresh, fresh_why = None, 0, ""
                if not outcome.ok:
                    self._fail(ticket.id, f"el autor no terminó: {outcome.error}")
                    return
                session = outcome.session_id or session
                ticket = self.hub.mailbox.get(ticket.id)
                ticket.result_summary = shorten(outcome.text, 300)
                atomic_write_text(self._deliveries() / (self._free_stem(f"{ticket.id}-autor-r{ticket.round}", ".md") + ".md"),
                                  outcome.text.strip() + "\n")
                self.hub.mailbox.save(ticket)
                replan = context.replan_asked(outcome.text)
                # looked at before its attachments, which it may cite, are moved out of its folder
                proven = replan is not None and context.replan_proven(outcome.text, worktree)
                attached = await asyncio.to_thread(deliveries.collect, worktree, self.hub.profile.attachments_dir,
                                                   self.hub.state_dir, ticket.id)
                if attached:
                    self.hub.note(f"{ticket.id}: {len(attached)} adjunto(s) para ti en {attached[0].parent}")
                # Notes someone left while the author worked (orq ticket note): the author reads them before its
                # work goes to the gates, in the same session and the same round.
                pending = take_notes(self.hub.state_dir, ticket.id)
                if pending and session:
                    self.hub.note(f"{ticket.id}: {len(pending)} nota(s) para el autor antes de las compuertas")
                    message = notes_message(pending)
                    self._mark_fresh(ticket.id, message, notes=True, resume=True)
                    continue

                # It says it cannot go on without a permission: another round or a review would cost the same
                # and end the same (a ticket can go round after round on one denied `npm`). The person decides.
                asked = context.author_blocked_by(outcome.text, outcome.denials)
                if asked:
                    self._move(ticket.id, M.ESCALATED, f"el autor pide permiso: {shorten(asked, 200)}")
                    return
                # The brief cannot be done as written: gates and a review would only find that out again
                if replan is not None and proven:
                    if author.engine == "agy":
                        await self._backup_commit(ticket.id, worktree)
                    self._move(ticket.id, M.ESCALATED, replan_note(self.hub.mailbox.get(ticket.id), replan[0]))
                    return
                if replan is not None:
                    # back to its author, as after a failed gate and for a round; with none left the mark is ignored
                    # and it goes on as any delivery: it never stops a ticket by itself
                    now = self.hub.mailbox.get(ticket.id)
                    unproven = now.round < now.max_rounds
                    if not unproven:
                        said = ("el autor pide otro plan sin evidencia comprobable y no quedan rondas: su marca se ignora "
                                "y sigue como una entrega normal")
                        now.history.append(M.HistoryItem(state=now.state, by="orq", note=said, aside=True))
                        self.hub.mailbox.save(now)
                        self.hub.note(f"{ticket.id}: {said}")
                stuck = context.no_changes(outcome.text) if self.hub.mailbox.get(ticket.id).round else None
                if stuck:
                    # after a failed gate, whether it touched anything says if its gates alone may be repeated
                    # (orq ticket compuertas)
                    # (not known if it left something uncommitted: as if it had)
                    if (await _insist(lambda: gitops.uncommitted(worktree)) != []
                            or await gitops.rev_parse(worktree, "HEAD") != compuertas.failed_on(self.hub.state_dir,
                                                                                                 ticket.id)):
                        compuertas.gate_failed_on(self.hub.state_dir, ticket.id, "")
                    self._move(ticket.id, M.ESCALATED, f"el autor no pudo corregirlo: {shorten(stuck, 200)}")
                    return

                if author.engine == "agy" and outcome.ok:
                    await self._backup_commit(ticket.id, worktree)
                # (no state goes from the author straight to a correction: through here, without running any gate)
                self._move(ticket.id, M.GATE, "sin correr compuertas: vuelve a su autor" if unproven else "")
            resumed, left = left, None
            if resumed:
                reason, details = None, ""          # they passed on this very commit before the pause
            elif unproven:
                reason, details = "el autor pide otro plan sin evidencia comprobable", ""
            else:
                asked = self._gates_asked(self.hub.mailbox.get(ticket.id))
                reason, details = await self._gates(ticket, worktree, base, catch_up=not skip_author)
            only_gates, skip_author = skip_author and gates_only, False
            if only_gates and reason is not None:
                # «orq ticket compuertas»: what fails stops for the person, with its log; no author, no round
                if reason == "nothing":
                    reason = "su rama no trae ningún cambio respecto de su base: no hay nada que comprobar"
                self._move(ticket.id, M.ESCALATED, self._gates_again_failed(ticket.id, reason))
                return
            if reason == "nothing":
                self._move(ticket.id, M.ESCALATED, "el autor terminó sin cambiar nada")
                return
            if reason == "conflict":
                self._move(ticket.id, M.ESCALATED, details)
                return
            if reason == GIT_SILENT:
                # nothing its author can correct: no round, and the person may repeat only its gates. In the words of
                # that order, which the evaluation of models does not count as an escalation of its author
                self._move(ticket.id, M.ESCALATED, self._gates_again_failed(ticket.id, reason))
                return
            base = self.hub.mailbox.get(ticket.id).base or base       # the branch may have been put on top of main
            if reason is None:
                head = await gitops.rev_parse(worktree, "HEAD") or base
                if head == reviewed_head:
                    self._move(ticket.id, M.ESCALATED, "el autor no cambió nada desde la revisión anterior: "
                                                       + shorten(outcome.text, 200))
                    return
                reviewed_head = head
                if ticket.reviews:
                    self._lend_locks(ticket.id)     # reviewers read a copy: Unity, the phone... are free meanwhile
                now = self.hub.mailbox.get(ticket.id)
                going = self._reviewing[ticket.id] = resumed or {
                    "commit": head, "base": base, "round": now.round, "author": author.label(), "again": only_gates,
                    "gates": asked, "verdicts": len(now.verdicts)}
                judged = self._judged(now, going)           # none unless it goes on from a pause
                for review in ticket.reviews:
                    if judged[review.label()] > 0:
                        judged[review.label()] -= 1
                        self.hub.note(f"{ticket.id}: {review.role} ya dio su veredicto sobre {head[:7]} antes de la "
                                      "pausa; no se repite")
                        continue
                    if only_gates and self._approved_on(ticket.id, review, head):
                        # only its gates were repeated, on the very commit this reviewer already approved
                        self.hub.note(f"{ticket.id}: {review.role} ya aprobó {head[:7]}; no se repite su revisión")
                        continue
                    if self._decided(ticket.id):
                        return              # approved by the person between two reviewers
                    problem, independence = reassign.check_review_independence(
                        self.hub.profile, self.hub.mailbox.get(ticket.id), author.model, review.model,
                        head=head, base=base, git_root=worktree,
                    )
                    if problem:
                        self._fail(ticket.id, problem)
                        return
                    shadow_task = self._start_shadow(ticket.id, review, head, base)
                    try:
                        verdict, checked, _ = await self._one_review(ticket.id, review, head, base, diff=True,
                                                                     independence=independence)
                    finally:
                        await self._end_shadow(ticket.id, shadow_task)
                    if verdict is None or self._decided(ticket.id):
                        return
                    blocking = [f for f in checked if f.get("citation") == "ok" and f.get("severity") in ("blocker", "major")]
                    if verdict.get("verdict") == "ESCALATE":
                        self._move(ticket.id, M.ESCALATED, f"{review.role} pide que decidas tú: {shorten(verdict.get('summary') or '', 160)}")
                        return
                    if verdict.get("verdict") == "REQUEST_CHANGES" and blocking:
                        reason = f"{review.role} ({review.label()}) pide cambios"
                        details = "\n".join(
                            f"- {f['file']}:{f['line']} [{f['severity']}] {f['problem']}" + (f" Arreglo propuesto: {f['fix']}" if f.get("fix") else "")
                            for f in blocking
                        )
                        break
                self._reviewing.pop(ticket.id, None)
            if reason is None:
                # A note that arrived during the gates or the review would be lost on approval: the author
                # reads it first, and its answer goes through the gates and the review again. Not after repeating
                # only its gates (orq ticket compuertas): the note stays for its author's next turn, which is not this
                forced = not only_gates and forcing_notes(self.hub.state_dir, ticket.id)
                pending = take_notes(self.hub.state_dir, ticket.id) if forced else []
                if pending and session:
                    self.hub.note(f"{ticket.id}: {len(pending)} nota(s) llegaron durante la revisión: el autor las lee antes de entregar")
                    self._move(ticket.id, M.REWORK, "notas de quien lleva el proyecto")
                    reviewed_head = None        # answering a note may rightly change nothing
                    why = message = self._with_carried(ticket.id, notes_message(pending))
                    self._mark_fresh(ticket.id, why, notes=True)
                    clean = await self._clean_correction(ticket.id, author, worktree, base, branch, why)
                    if clean:
                        message, reading, fresh = clean
                        fresh_why = why
                    continue
                try:
                    # what was delivered, for the evaluation of models (core/evaluacion.py): measured now,
                    # because the branch and its commits go away once it is integrated
                    size = await gitops.numstat(worktree, base, head, exclude=self.hub.profile.review_exclude)
                except Exception:
                    size = None
                ticket = self.hub.mailbox.get(ticket.id)    # after measuring: it may have been approved meanwhile
                ticket.diff = size
                decided = self._decided(ticket.id)
                if not decided:
                    ticket.delivered_commit = head          # what the reviewers saw: only this is integrated later
                self.hub.mailbox.save(ticket)
                if decided:
                    return
                unread = ""
                if only_gates:
                    # its notes stay for its author's next turn: said, so that nobody approves without knowing
                    count = pending_notes(self.hub.state_dir, ticket.id)
                    if count:
                        unread = (f" {'Queda' if count == 1 else 'Quedan'} {count} nota{'s' if count != 1 else ''} para "
                                  f"el autor sin leer: las lee en su próximo turno (orq ticket requeue {ticket.id}).")
                        self.hub.note(f"{ticket.id}:{unread}")
                self._move(ticket.id, M.AWAITING_HUMAN,
                           f"listo para que lo revises: rama {branch} en {worktree}.{unread} Para integrarlo: orq ticket integrate {ticket.id}")
                return
            ticket = self.hub.mailbox.get(ticket.id)
            counts = blocking_by_round(ticket.verdicts)
            if reason and "pide cambios" in reason and stalled(counts):
                # each round brings as many new findings as it fixes: more rounds only spend more
                self._move(ticket.id, M.ESCALATED, f"no converge: {' → '.join(map(str, counts[-3:]))} hallazgos que "
                                                   f"bloquean en las últimas rondas. {reason}. Decide si sigue, se acota o "
                                                   f"se integra como está.")
                return
            if ticket.round >= ticket.max_rounds:
                self._move(ticket.id, M.ESCALATED, f"tras {ticket.round} rondas de corrección sigue fallando: {reason}")
                return
            why = self._with_carried(ticket.id, context.REPLAN_UNPROVEN if unproven
                                     else context.rework_message(reason, details))
            ticket.round += 1
            self.hub.mailbox.save(ticket)
            self._mark_fresh(ticket.id, why)        # before anything else can fail or wait
            compuertas.gate_failed_on(self.hub.state_dir, ticket.id,
                                      (await gitops.rev_parse(worktree, "HEAD") or "")
                                      if compuertas.gate_failure(reason) else "")
            self._move(ticket.id, M.REWORK, reason)
            if not forcing_notes(self.hub.state_dir, ticket.id):
                # what was left to wait goes with this brief, not in a turn of its own after it
                waiting = take_notes(self.hub.state_dir, ticket.id)
                if waiting:
                    why += "\n\n" + notes_message(waiting)
                    self._mark_fresh(ticket.id, why, notes=True)
            message = why
            clean = await self._clean_correction(ticket.id, author, worktree, base, branch, why)
            if clean:
                message, reading, fresh = clean
                fresh_why = why

    # -- assets made with ComfyUI ----------------------------------------------

    def _is_asset(self, ticket_id: str) -> bool:
        try:
            return self.hub.mailbox.get(ticket_id).kind == "asset"
        except MailboxError:
            return False

    def _asset_dependency(self, ticket: Ticket) -> str | None:
        """What a prop built from another ticket's concept is still waiting for; fails it if that will never come."""
        source_id = ticket.asset.source_ticket if ticket.asset else None
        if not source_id:
            return None
        try:
            source = self.hub.mailbox.get(source_id)
        except MailboxError:
            self._safe_transition(ticket.id, M.FAILED, f"no existe el ticket de partida {source_id}")
            return None
        if source.state in (M.FAILED, M.CANCELLED):
            self._safe_transition(ticket.id, M.FAILED, f"el concepto de partida {source_id} no salió ({source.state_label()})")
            return None
        if source.state not in (M.AWAITING_HUMAN, M.DONE):
            return f"al concepto de {source_id} ({source.state_label()})"
        verdicts = [v for v in source.verdicts if v.get("mode") == "asset"]
        if verdicts and verdicts[-1].get("verdict") != "APPROVE":
            self._safe_transition(ticket.id, M.FAILED, f"el revisor rechazó los conceptos de {source_id}: "
                                                       f"{shorten(verdicts[-1].get('summary') or '', 160)}")
            return None
        return None

    def _source_image(self, ticket: Ticket) -> str | None:
        """The concept a prop starts from: the variant the reviewer picked, or the first one."""
        source_id = ticket.asset.source_ticket
        source = self.hub.mailbox.get(source_id)
        folder = self._deliveries() / source_id
        if source.round:
            folder = folder / f"intento-{source.round + 1}"
        best = next((v.get("best") for v in reversed(source.verdicts) if v.get("mode") == "asset" and v.get("best")), None)
        if best and (folder / Path(best).name).is_file() and Path(best).suffix.lower() == ".png":
            return str(folder / Path(best).name)
        concepts = sorted(folder.glob("*_concepto_*.png"))
        return str(concepts[0]) if concepts else None

    def _card_free_for_assets(self) -> tuple[bool, str]:
        """Whether ComfyUI may use the graphics card now. The server's own reservation counts as free."""
        from . import comfy, gpu

        if not self.hub.profile.gpu.respect:
            return True, ""
        gpu.watch(self.hub.profile.gpu.watch)
        current = gpu.read_lease()
        if current is not None and current.holder == comfy.HOLDER:
            return gpu.can_use(comfy.HOLDER)
        return gpu.can_use(comfy.HOLDER, int(self.hub.profile.gpu.need_gb * 1024))

    async def _asset(self, ticket: Ticket) -> None:
        """Generate with ComfyUI under orq's control: wait for the card, start the server, run one job, free
        the card, then have a model from another lab look at the result before the person decides."""
        from .. import assets
        from . import comfy

        spec = ticket.asset
        if spec is None:
            self._fail(ticket.id, "un ticket asset necesita la descripción del recurso")
            return
        for review in ticket.reviews:
            problem = lab_rule_violation(spec.generator, review.model)
            if problem:
                self._fail(ticket.id, problem)
                return
        profile = self.hub.profile
        info = comfy.ComfyInfo(Path(profile.comfy.path), profile.comfy.port)
        self._move(ticket.id, M.PREPARING, f"arranca ComfyUI en {info.path}")
        if self.comfy_starter is None:
            if comfy.answering(info) and await asyncio.to_thread(comfy.install_nodes, info):
                await asyncio.to_thread(comfy.stop, info)       # new nodes only load when the server starts
            ok, how = await asyncio.to_thread(comfy.start, info)
        else:
            ok, how = self.comfy_starter(info)
        if not ok:
            if "tarjeta" in how:
                self._move(ticket.id, M.WAITING_LOCK, how)
                raise TicketStopped()
            self._fail(ticket.id, f"ComfyUI no arrancó: {how}")
            return
        # The server may have been up from an earlier ticket of the batch: Unity could have started since.
        free, why = self._card_free_for_assets()
        if not free:
            stopped = self.comfy_stopper(info) if self.comfy_stopper else await asyncio.to_thread(comfy.stop, info)
            self.hub.note(f"{why}: {stopped}")
            self._move(ticket.id, M.WAITING_LOCK, why)
            raise TicketStopped()
        out = self._deliveries() / ticket.id
        if ticket.round:
            out = out / f"intento-{ticket.round + 1}"
        out.mkdir(parents=True, exist_ok=True)
        image = spec.image
        if spec.source_ticket:
            image = self._source_image(ticket)
            if image is None:
                self._fail(ticket.id, f"{spec.source_ticket} no dejó ningún concepto del que partir")
                return
            self.hub.note(f"{ticket.id} parte de {Path(image).name}, elegido en {spec.source_ticket}")
        elif image and not Path(image).is_absolute():
            image = str((profile.root / image).resolve())
        job = {**spec.model_dump(), "image": image, "out_dir": str(out), "comfy_url": info.url,
               "comfy_root": str(info.path), "blender": comfy.find_blender(), "blender_script": str(assets.BLENDER_SCRIPT)}
        job_file = out / "trabajo.json"
        atomic_write_text(job_file, json.dumps(job, indent=1, ensure_ascii=False))
        self._move(ticket.id, M.AUTHORING, f"genera {spec.type} {spec.name} con {spec.generator}")
        result: dict = {}
        try:
            result = await self._run_asset_job(ticket.id, spec, info, job_file)
        finally:
            # Stop when nothing else waits for the server, or when someone asked for the card: they get it
            # after this piece, not after the whole batch (the rest of the batch waits for them).
            from . import gpu
            waiting = comfy.other_requests_waiting(self.hub.mailbox, ticket.id, profile, made=bool(result.get("ok")))
            if not waiting or gpu.pending_requests(comfy.HOLDER):
                stopped = self.comfy_stopper(info) if self.comfy_stopper else await asyncio.to_thread(comfy.stop, info)
                self.hub.note(stopped)
        ticket = self.hub.mailbox.get(ticket.id)
        if not result.get("ok"):
            self._fail(ticket.id, f"la generación falló: {result.get('error') or 'sin resultado'}")
            return
        summary = _asset_summary(spec, result)
        atomic_write_text(out / "ENTREGA.md", summary)
        ticket.delivery = str(out / "ENTREGA.md")
        ticket.result_summary = shorten(" ".join(summary.splitlines()[2:4]), 300)
        self.hub.mailbox.save(ticket)
        if not ticket.reviews:
            self._move(ticket.id, M.AWAITING_HUMAN,
                       f"recurso listo en {out}. Si lo apruebas, pásalo al proyecto con un ticket implement.")
            return
        self._move(ticket.id, M.REVIEW, f"lo revisa {', '.join(r.label() for r in ticket.reviews)}")
        review = self._finish_asset_review(ticket.id, spec, out, result)
        if comfy.other_requests_waiting(self.hub.mailbox, ticket.id, blocked_too=True):
            # A review takes minutes in the cloud; the card should not sit idle meanwhile: the next asset
            # generates while this one is being looked at.
            task = asyncio.create_task(self._guarded(ticket.id, review))
            self.background.add(task)
            task.add_done_callback(self.background.discard)
            return
        await review

    async def _finish_asset_review(self, ticket_id: str, spec, out: Path, result: dict) -> None:
        ticket = self.hub.mailbox.get(ticket_id)
        rejected = None
        for review in ticket.reviews:
            verdict = await self._review_asset(ticket, review, spec, out, result)
            if verdict is None:
                return
            if verdict.get("verdict") != "APPROVE":
                rejected = verdict
        ticket = self.hub.mailbox.get(ticket_id)
        if rejected is not None and ticket.asset is not None and ticket.round < ticket.asset.retries:
            # Another try with another seed: often enough for a generator. What it got wrong stays in the history.
            ticket.round += 1
            ticket.asset.seed += 1000 * ticket.round
            more = ""
            if ticket.asset.type == "prop":
                # TRELLIS.2 reduced too far breaks thin parts (legs, arms) into shards: give it more room.
                before = ticket.asset.faces
                ticket.asset.budget = ticket.asset.budget or before    # Blender brings it back to this
                ticket.asset.faces = min(int(before * 1.8), 8000)
                more = f", con {ticket.asset.faces} triángulos en vez de {before}" if ticket.asset.faces > before else ""
            self.hub.mailbox.save(ticket)
            self._move(ticket_id, M.QUEUED, f"rechazado; se genera otra vez (intento {ticket.round + 1}{more}): "
                                            f"{shorten(rejected.get('summary') or '', 160)}")
            return
        self._move(ticket_id, M.AWAITING_HUMAN,
                   f"recurso listo en {out}. Si lo apruebas, pásalo al proyecto con un ticket implement.")

    async def _guarded(self, ticket_id: str, work) -> None:
        """Run a step of a ticket outside its own task, leaving a readable trace if it breaks."""
        try:
            await work
        except TicketStopped:
            pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail(ticket_id, f"error interno: {type(exc).__name__}: {exc}")

    async def drain(self) -> None:
        """Wait for the work left running in the background (asset reviews, a folder being deleted)."""
        while self.background:
            await asyncio.gather(*list(self.background), return_exceptions=True)
        if self._cleaning is not None:
            await asyncio.gather(self._cleaning, return_exceptions=True)

    async def _run_asset_job(self, ticket_id: str, spec, info, job_file: Path) -> dict:
        """Run the job with ComfyUI's Python, as a visible job of the fleet, and read its result."""
        job_id = self.hub.new_agent_id(f"comfy-{spec.type}", ticket_id)
        self.hub.fleet.register(job_id, role=f"genera {spec.type}", engine="comfy", model=spec.generator,
                                ticket_id=ticket_id, cwd=str(job_file.parent),
                                number=f"J{len([a for a in self.hub.fleet.agents if 'comfy-' in a]) + 1}")
        argv = self._asset_argv(info, job_file)
        result: dict = {}
        log = self.hub.state_dir / "logs" / "assets" / f"{job_id}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        timeout = 3600 if spec.type == "prop" else 1800
        code: int | None = None
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=str(job_file.parent), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            assert proc.stdout is not None
            with log.open("w", encoding="utf-8") as fh:
                async def read() -> None:
                    nonlocal result
                    step = 0
                    while True:
                        raw = await proc.stdout.readline()
                        if not raw:
                            break
                        line = raw.decode("utf-8", errors="replace").rstrip()
                        fh.write(line + "\n")
                        if line.startswith("PASO "):
                            step += 1
                            self.hub.emit(Ev(E.TOOL_START, shorten(line[5:], 90), {"id": f"paso{step}", "name": "comfy"},
                                             agent_id=job_id))
                        elif line.startswith("RESULTADO "):
                            try:
                                result = json.loads(line[10:])
                            except ValueError:
                                pass
                await asyncio.wait_for(read(), timeout)
                code = await proc.wait()
        except asyncio.TimeoutError:
            if proc is not None:
                proc.kill()
            code, result = 124, {"ok": False, "error": f"tiempo agotado ({timeout // 60} min)"}
        except OSError as exc:
            code, result = 127, {"ok": False, "error": str(exc)}
        if not result:
            result = {"ok": False, "error": f"el trabajo terminó con código {code} sin resultado; mira {log}"}
        text = "listo" if result.get("ok") else str(result.get("error", "falló"))
        self.hub.emit(Ev(E.RESULT, shorten(text, 80), {"ok": bool(result.get("ok")), "text": text, "error": text},
                         agent_id=job_id))
        self.hub.emit(Ev(E.EXIT, shorten(text, 80), {"code": code, "ok": bool(result.get("ok"))}, agent_id=job_id))
        return result

    def _asset_argv(self, info, job_file: Path) -> list[str]:
        """The command that runs one asset job: the job script, with ComfyUI's own Python."""
        if self.asset_argv is not None:
            return self.asset_argv(job_file)
        from .. import assets

        return [str(info.python), str(assets.JOB_SCRIPT), str(job_file)]

    async def _review_asset(self, ticket: Ticket, review: ReviewReq, spec, out: Path, result: dict) -> dict | None:
        images = list(result.get("review_images") or [])
        criteria = ""
        if ticket.acceptance_criteria:
            criteria = "## Dirección de arte y criterios\n" + "\n".join(f"- {c}" for c in ticket.acceptance_criteria) + "\n\n"
        brief = (
            f"# Revisión de un recurso generado {ticket.id}: {ticket.title}\n\n"
            f"Un modelo de imagen ({spec.generator}) generó un recurso de tipo «{spec.type}» llamado {spec.name}. "
            "Estás en su carpeta, en solo lectura. Míralo y juzga si sirve para lo que se pidió.\n\n"
            f"## Lo que se pidió\n{ticket.brief.strip() or spec.prompt}\n\n{criteria}"
            "## Qué mirar\nAbre con tu herramienta de leer archivos cada una de estas imágenes (son todas: no hace "
            "falta listar la carpeta):\n"
            + "\n".join(f"- {name}" for name in images) +
            "\n\nLos datos medidos están en `resultado.json` (triángulos, costura de las texturas, tiempos).\n"
            + context.readonly_tools(review.engine, ask=False, unchecked="summary") +
            "\n## Cómo entregar\nResponde solo con el objeto JSON del esquema pedido. En `items`, una entrada por imagen: "
            "si sirve y por qué, en una frase concreta (forma, proporciones, materiales, costuras visibles, defectos de "
            "la malla, dirección de arte). `best` es el archivo de la mejor variante, si hay varias. "
            "No apruebes lo que no hayas abierto.\n")
        outcome = await self._run_agent(ticket.id, review, brief, cwd=out, mode=MODE_READONLY, schema=ASSET_VERDICT)
        verdict = outcome.structured if isinstance(outcome.structured, dict) else _json_from_text(outcome.text)
        if not outcome.ok or not isinstance(verdict, dict) or "verdict" not in verdict:
            self._fail(ticket.id, f"{review.role} no entregó una revisión con el formato pedido")
            return None
        lines = [f"# Revisión de {review.label()}: {verdict.get('verdict')}", "", str(verdict.get("summary") or ""), ""]
        for item in verdict.get("items") or []:
            lines.append(f"- **{item.get('file')}**: {'sirve' if item.get('usable') else 'no sirve'}. {item.get('reason', '')}")
        if verdict.get("best"):
            lines += ["", f"Mejor variante: {verdict['best']}"]
        report = out / f"revision_{review.role}.md"
        atomic_write_text(report, "\n".join(lines) + "\n")
        ticket = self.hub.mailbox.get(ticket.id)
        ticket.verdicts.append({"reviewer": review.label(), "mode": "asset", "round": ticket.round,
                                "verdict": verdict.get("verdict"), "summary": shorten(verdict.get("summary") or "", 300),
                                "findings": sum(1 for i in verdict.get("items") or [] if not i.get("usable")),
                                "verified": 0, "report": str(report), "best": verdict.get("best"),
                                "independence": f"comprobada: generó {spec.generator}, revisa {review.model}"})
        self.hub.mailbox.save(ticket)
        return verdict

    async def _gates(self, ticket: Ticket, worktree: Path, base: str, catch_up: bool = True) -> tuple[str | None, str]:
        """Deterministic checks. Returns (reason, details); reason is None when everything passed.
        It is ``GIT_SILENT`` when git could not say what the branch changes: neither its scope nor which gates it needs
        are known, and it is no fault of its author.
        After a gate fails, the ones left that are quick and take nothing shared (``_after_a_failure``) run too, so that
        the author corrects every failure in one round; the pass has failed all the same.
        ``catch_up=False`` (``orq ticket compuertas``): on the branch as it is, without bringing a validator's tests
        in nor putting it on top of the project's branch."""
        self._gate_failed.pop(ticket.id, None)
        self._gate_retry.pop(ticket.id, None)
        dirty = await _insist(lambda: gitops.uncommitted(worktree))
        files = await _insist(lambda: gitops.changed_files(worktree, base))
        if files == [] and dirty == []:
            return "nothing", ""
        if dirty:
            return "quedan cambios sin commit", "Archivos sin confirmar:\n" + "\n".join(dirty[:40])
        if dirty is None or files is None:
            return GIT_SILENT, ""
        problem = await self._bring_validators(ticket.id, worktree) if catch_up else ""
        if problem:
            return "conflict", problem
        clash, moved = await self._catch_up(ticket, worktree, base) if catch_up else ("", None)
        if clash:
            return "conflict", clash
        if moved:
            base = moved
            files = await _insist(lambda: gitops.changed_files(worktree, base))
            if files is None:
                return GIT_SILENT, ""
        scope = self.hub.mailbox.get(ticket.id).scope      # as it is now: «orq ticket alcance» may have widened it
        bad = out_of_scope(files, scope.allowed_write_globs, scope.forbidden_paths)
        if bad:
            return "hay archivos fuera del alcance del ticket", "Deshaz estos cambios:\n" + "\n".join(f"- {b}" for b in bad[:40])
        names = compuertas.named(ticket, self.hub.profile.gates)    # the same list the author's brief tells
        from . import evidencia

        proved: list[dict] = []
        skipped: list[str] = []
        failures: list[tuple[str, str]] = []        # (reason, details) of each gate that failed, in order
        left: list[str] = []                        # those not run because another had failed
        start = await gitops.rev_parse(worktree, "HEAD")
        as_it_was = True

        def keep() -> None:
            # what this pass proved, for the reviewer (core/evidencia.py): kept whether it passed or not
            now = self.hub.mailbox.get(ticket.id)
            for item in proved:
                item["head"] = start
            now.evidence, now.evidence_skipped = proved, skipped
            if catch_up:
                if self.hub.profile.integrate.catch_up:
                    retro.joined(now)
                if not failures:
                    retro.settle(now)
            self.hub.mailbox.save(now)

        for name in names:
            gate = self.hub.profile.gates.get(name)
            if gate is None:
                if failures:
                    left.append(f"«{name}» (no está definida en el perfil)")
                    continue
                return f"la compuerta «{name}» no está definida en el perfil", ""
            if not compuertas.applies(gate, files):
                skipped.append(name)
                continue            # the change does not touch what this gate checks
            if failures:
                why = self._after_a_failure(gate) if as_it_was else "la que falló cambió archivos que git sigue"
                if why:
                    left.append(f"«{name}» ({why})")
                    continue
            command = gate.cmd.replace("{base}", base)
            found, seen = await self._reusable(name, gate, command, worktree)
            if found is not None:
                # it passed on exactly this tree a moment ago (a requeue where nothing changed): the reviewer still
                # reads what that pass proved
                item = dict(found.get("evidence") or {"code": 0, "seconds": 0, "totals": {}, "xml": [], "failed": []})
                item.update(gate=name, ok=True, reused=reuso.said(found))
                proved.append(item)
                self._said_reused(ticket.id, name, found)
                continue
            started = time.time()
            code, tail = await self._run_gate(ticket.id, name, command, worktree, gate.timeout_min * 60,
                                              retry=gate.retry_cmd.replace("{base}", base), ok_exit=gate.ok_exit)
            # what it waited for its turn is not what it takes (``compuertas.usual_seconds``)
            started = self._gate_started.pop(ticket.id, started)
            ok = code in gate.ok_exit
            retried = self._gate_retry.get(ticket.id)
            text = self._gate_text.pop(ticket.id, tail)
            # after a retry, the result files are the retry's: those of the first run are in ``retried``
            proved.append(evidencia.record(name, code, time.time() - started, text, worktree,
                                           retried["since"] if retried else started, ok))
            if retried:
                proved[-1]["retry"] = {k: v for k, v in retried.items() if k not in ("since", "log")}
                self._said_retried(ticket.id, name, retried, "compuertas del ticket")
            if not ok:
                self._gate_failed.setdefault(ticket.id, []).append(
                    (name, self._gate_logs.get((ticket.id, name)), (retried or {}).get("log") or ""))
                failures.append(self._gate_failure(name, code, tail, retried,
                                                   reintento.failed_names(text, proved[-1]["failed"])))
                now = await reintento.tracked_state(worktree)
                as_it_was = now is not None and now[0] == start and not now[1]
                if not self.hub.profile.limits.gate_after_fail_max_min:
                    break
                continue
            if not retried:     # the same tree both failed and passed: never a pass to stand for another run
                await self._remember_pass(ticket.id, name, seen, worktree, "ticket", proved[-1])
        keep()
        if not failures:
            return None, ""
        # said once as «la compuerta «x» falló»: one correction, however many failed (evaluacion.rework_count)
        reason = failures[0][0] + "".join(
            f"; también falló «{name}»" for name, _, _ in self._gate_failed[ticket.id][1:])
        details = failures[0][1] if len(failures) == 1 else \
            f"Fallaron {len(failures)} compuertas: corrígelas todas en esta ronda.\n\n" + "\n\n".join(
                f"### {r[0].upper()}{r[1:]}\n{d}" for r, d in failures)
        if left:
            details += "\n\nSin correr tras el fallo (pueden fallar después): " + ", ".join(left) + "."
        return reason, details

    def _after_a_failure(self, gate) -> str:
        """Why a gate is not run once another has failed; "" when it is: quick, and nothing shared to wait for."""
        top = self.hub.profile.limits.gate_after_fail_max_min
        if gate.locks:
            return "toma cerrojos"
        if gate.needs:
            return "necesita " + ", ".join(gate.needs)
        return f"puede tardar hasta {gate.timeout_min:g} min" if gate.timeout_min > top else ""

    @staticmethod
    def _gate_failure(name: str, code: int, tail: str, retried: dict | None, names: list[str]) -> tuple[str, str]:
        """(reason, details) of one gate that failed, for its author."""
        head = f"la compuerta «{name}» falló (código {code})"
        listed = ("Pruebas que fallan" + (f" (las {len(names)} primeras)" if len(names) >= reintento.MAX_NAMES else "")
                  + ":\n" + "\n".join(f"- {n}" for n in names) + "\n\n") if names else ""
        if retried and retried.get("refused"):
            return (f"{head} y {'su reintento no vale' if retried.get('command') else 'no se reintenta'}",
                    f"{reintento.refusal_text(retried)}\n\n{listed}Últimas líneas de la salida:\n```\n{tail}\n```")
        if retried:
            return (f"{head}, también al reintentarla",
                    f"orq la reintentó una vez, sin modelo (`retry_cmd`), y volvió a fallar.\n\n{listed}"
                    f"Salida del reintento (código {code}):\n```\n{tail}\n```\n\n"
                    f"Salida del primer intento (código {retried['code']}):\n```\n{retried['tail']}\n```")
        return head, f"{listed}Últimas líneas de la salida:\n```\n{tail}\n```"

    def _gates_again_failed(self, ticket_id: str, reason: str) -> str:
        """The history line of a repetition of a ticket's gates that failed again: why, the log of each gate that
        failed (never another's) and what the person can do next. No output of the gate: it is foreign text that the
        evaluation and the rescue of explored tickets would read as orq's words (core/evaluacion.py); and it starts
        with ``GATES_AGAIN_NOTE``, which they skip, so that it is not counted as a correction of its author."""
        failed = self._gate_failed.get(ticket_id) or []
        why = re.sub(r"^la compuerta «([^»]+)» falló", r"«\1» volvió a fallar", reason)
        why = re.sub(r"^la compuerta «", "«", why)
        return (f"{M.GATES_AGAIN_NOTE}: {why}; no vuelve a su autor ni gasta ronda."
                + "".join((f" Registro: {log}." if log else "")
                          + (f" Registro del primer intento: {first}." if first else "") for _, log, first in failed)
                + f" Para que lo corrija su autor: orq ticket requeue {ticket_id}; para repetirlas otra vez: "
                  f"orq ticket compuertas {ticket_id}")

    def _approved_on(self, ticket_id: str, review: ReviewReq, head: str) -> bool:
        """Whether this reviewer's last verdict approved exactly ``head``."""
        ticket = self.hub.mailbox.get(ticket_id)
        own = [v for v in ticket.verdicts if v.get("reviewer") == review.label() and v.get("mode") != "shadow"]
        return bool(own) and own[-1].get("verdict") == "APPROVE" and own[-1].get("commit") == head

    async def _reusable(self, name: str, gate, command: str, where: Path) -> tuple[dict | None, tuple[str, str, str] | None]:
        """With ``[integrate] reuse_gates``, before running a gate: the good pass of this same gate on this same tree
        within the limit, if there is one (core/reuso.py); and, when the folder is clean, ``(fingerprint, tree,
        commit)`` to write this run down if it passes. ``(None, None)`` when reuse is off or does not apply."""
        spec = self.hub.profile.integrate
        if not spec.reuse_gates or not gate.may_reuse():
            return None, None
        seen = await reuso.clean_tree(where)
        if seen is None:
            return None, None           # something uncommitted: what runs is not that tree, so nothing is written
        fp = reuso.fingerprint(gate, command)
        return reuso.find(self.hub.state_dir, name, fp, seen[0], spec.reuse_gates_minutes), (fp, *seen)

    async def _remember_pass(self, ticket_id: str, name: str, seen: tuple[str, str, str] | None, where: Path,
                             place: str, evidence: dict | None = None) -> None:
        """Write a good pass down, only if the folder is still clean and on the same tree and commit it started on:
        a gate that rewrote a file git follows (a formatter, a snapshot update) or moved ``HEAD`` checked something
        else than the tree it would be written for."""
        if seen is None:
            return
        after = await reuso.clean_tree(where)
        if after != (seen[1], seen[2]):
            self.hub.note(f"{ticket_id}: la compuerta «{name}» cambió la carpeta mientras corría; su paso no se anota")
            return
        reuso.remember(self.hub.state_dir, name, seen[0], seen[1], seen[2], ticket_id, place, evidence)

    def _said_reused(self, ticket_id: str, name: str, found: dict) -> None:
        """A gate that was not run because it already passed on the same content: in the ticket's history."""
        note = f"compuerta «{name}»: {reuso.said(found)}; no se repite"
        try:
            ticket = self.hub.mailbox.get(ticket_id)
            ticket.history.append(M.HistoryItem(state=ticket.state, note=note))
            self.hub.mailbox.save(ticket)
        except (MailboxError, OSError):
            pass
        self.hub.note(f"{ticket_id}: {note}")

    def _said_retried(self, ticket_id: str, name: str, info: dict, place: str) -> None:
        """A gate that was run again (``retry_cmd``): in the ticket's history and, when it passed then, among what
        was unstable (``Ticket.unstable``, for the card and ``orq rsi``)."""
        note = reintento.history_line(name, info, place)
        try:
            ticket = self.hub.mailbox.get(ticket_id)
            ticket.history.append(M.HistoryItem(state=ticket.state, note=note))
            if info.get("passed"):
                ticket.unstable.append(reintento.event(name, info, place))
            self.hub.mailbox.save(ticket)
        except (MailboxError, OSError):
            pass
        self.hub.note(f"{ticket_id}: {note}")

    async def _backup_commit(self, ticket_id: str, worktree: Path) -> None:
        """agy's sandbox sometimes cannot write in .git/worktrees, and its author ends with its work uncommitted
        (the Maestro had to commit it by hand and requeue it). orq commits it for the author, in
        the ticket's branch, so the gates and the review see it. A real limit of agy, not of the model."""
        dirty = await _insist(lambda: gitops.uncommitted(worktree))
        if dirty is None:
            self.hub.note(f"{ticket_id}: git no contestó al mirar si el autor de agy dejó cambios sin confirmar; no se "
                          "confirma nada por él")
        if not dirty:
            return
        ticket = self.hub.mailbox.get(ticket_id)
        await gitops.git(worktree, "add", "-A")
        message = (f"chore({ticket_id.lower()}): {ticket.title[:60]}\n\n"
                   "Commit de orq: el autor de agy no pudo confirmar sus cambios.")
        code, out, err = await gitops.git(worktree, "commit", "-q", "-m", message, timeout=300)
        if code == 0:
            self.hub.note(f"{ticket_id}: el autor de agy dejó {len(dirty)} cambio(s) sin confirmar; orq los confirmó en su rama")
        else:
            await gitops.git(worktree, "reset", "-q")
            self.hub.note(f"{ticket_id}: no se pudieron confirmar los cambios del autor de agy: {(err or out).strip()[:200]}")

    def _validators_ready(self, ticket: Ticket) -> list[Ticket]:
        """The validators of a ticket that delivered and whose tests are not in its branch yet. One not delivered is
        brought at the next pass of the gates."""
        if ticket.kind not in ("implement", "spike"):
            return []
        return [o for o in self.hub.mailbox.list()
                if o.kind == "validator" and (o.validates or "").upper() == ticket.id and o.id not in ticket.brought
                and o.state == M.AWAITING_HUMAN and o.scope.branch and o.base]

    async def _bring_validators(self, ticket_id: str, worktree: Path) -> str:
        """The tests a validator wrote for this ticket, into its branch (before, the Maestro had to ask each
        author to cherry-pick them). Returns what clashed, if anything."""
        ticket = self.hub.mailbox.get(ticket_id)
        for other in self._validators_ready(ticket):
            tip = other.delivered_commit or await gitops.rev_parse(self.hub.profile.root, other.scope.branch)
            if not tip:
                continue
            code, out, err = await gitops.git(worktree, "cherry-pick", "--allow-empty", f"{other.base}..{tip}", timeout=300)
            if code != 0:
                _, clashing, _ = await gitops.git(worktree, "diff", "--name-only", "--diff-filter=U")
                await gitops.git(worktree, "cherry-pick", "--abort")
                return (f"las pruebas del validador {other.id} chocan con la rama de {ticket.id} en "
                        f"{', '.join(clashing.split()[:10]) or (err or out).strip()[:200]}: decide cómo juntarlas")
            now = self.hub.mailbox.get(ticket_id)
            now.brought.append(other.id)
            self.hub.mailbox.save(now)
            try:
                self.hub.mailbox.transition(other.id, M.DONE, f"sus pruebas van ya en la rama de {ticket.id}")
            except MailboxError:
                pass
            self.hub.note(f"{ticket.id}: trae las pruebas del validador {other.id}; sus compuertas las ejecutan")
        return ""

    async def _catch_up(self, ticket: Ticket, worktree: Path, base: str) -> tuple[str, str | None]:
        """``_put_up_to_date``, keeping on the ticket the clash of text git found on the way, if any
        (``Ticket.clashes``), also when orq got past it by itself. Returns (what clashes, the new base)."""
        found: dict = {}
        problem, moved = await self._put_up_to_date(ticket, worktree, base, found)
        if found:
            why = await asyncio.to_thread(retro.clash, self.hub.mailbox, ticket.id, worktree, found["ours"],
                                          found["theirs"], files=found["files"], where="compuertas",
                                          outcome=retro.ESCALATED if problem else retro.BY_ORQ)
            if why:
                self.hub.note(f"{ticket.id}: no se pudo anotar el choque en su ficha ({why})")
        return problem, moved

    async def _put_up_to_date(self, ticket: Ticket, worktree: Path, base: str, found: dict) -> tuple[str, str | None]:
        """When the project's branch moved since the ticket started, put the ticket's commits on top of it, so that
        the gates and the review see what would be integrated (a ticket that started from a main that moved
        could get approved for a diff that no longer applied). Returns (what clashes, the new base).

        A linear branch is rebased. One with merge commits, or whose rebase clashes, gets the project's branch
        merged into it instead: a rebase drops the merge that had already solved a clash and runs into it again. When
        the branch holds work that went in as a single commit (it was built on another ticket's, or it is its own from
        before), that merge is made knowing it went in and only the ticket's own commits stay on top (``_own_on_top``):
        a plain one would lose without a word what it undoes, and count the other ticket's commits as its own.

        ``found`` gets the last clash of text: ``ours``, ``theirs`` and ``files``."""
        spec = self.hub.profile.integrate
        if not spec.catch_up or not base:
            return "", None
        root = self.hub.profile.root
        target = spec.branch or await gitops.current_branch(root)
        if not target or target == "HEAD":
            return "", None
        tip = await gitops.rev_parse(root, target)
        if not tip or tip == base:
            return "", None
        went_in = ""
        if not await gitops.is_ancestor(worktree, base, tip):
            went_in = await self._integrated_under(root, ticket.id, base, tip)
            if not went_in:
                return "", None             # the project's branch was rewritten: not orq's to guess
        head, ref = await gitops.rev_parse(worktree, "HEAD") or "", await gitops.branch_ref(worktree)

        def stuck(files: str, why: str = "") -> str:
            return (f"{target} avanzó desde que empezó {ticket.id} y su rama choca con él en: {files}.{why} Decide si el "
                    f"autor lo rehace sobre {target} (una nota y vuelta a la cola) o se resuelve a mano.")

        def unknown(exc: Exception) -> str:
            return (f"{target} avanzó desde que empezó {ticket.id} y git no pudo decir qué parte de su rama ya está en él "
                    f"({exc}): no se toca. Decide si vuelve a la cola o se pone al día a mano.")

        def half_done(what: str) -> str:
            return (f"{target} avanzó desde que empezó {ticket.id}, su rama choca con él y git no pudo deshacer el intento: "
                    f"la carpeta {worktree} quedó a medias. Ciérralo allí con `git {what} --abort` antes de devolverlo a "
                    f"la cola; su trabajo sigue en {head[:7]}.")

        def saw(files: list[str]) -> None:
            if files:                   # without any, git failed for something else
                found.update(ours=head, theirs=tip, files=files)

        async def clashed(out: str, err: str) -> str:
            _, clashing, _ = await gitops.git(worktree, "diff", "--name-only", "--diff-filter=U")
            return ", ".join(clashing.split()[:12]) or (err or out).strip()[:300]

        if await gitops.is_ancestor(worktree, tip, head):
            # already on top of it: its author merged or rebased by hand, or orq was cut before keeping the base. Then
            # the tip is the base, or what came in from the project's branch would count as the ticket's own (out of
            # its scope, in the reviewer's diff)
            try:
                under, _ = await self._already_in(worktree, ticket.id, tip, head, base, went_in)
            except gitops.GitError as exc:
                return unknown(exc), None
            if under:
                problem = await self._own_on_top(ticket, worktree, tip, f"{head}^{{tree}}", under, target)
                if problem:
                    return problem, None
            now = self.hub.mailbox.get(ticket.id)
            now.base = tip
            self.hub.mailbox.save(now)
            return "", tip
        if went_in:
            # made on the work of a ticket that went in as one commit: only this ticket's own commits are its own
            self.hub.note(f"{ticket.id}: su rama está hecha sobre {went_in}, que ya entró en {target} como un solo "
                          f"commit; solo sus propios commits se suman a {target}")
        _, merges, _ = await gitops.git(worktree, "rev-list", "--merges", "HEAD", f"^{tip}", f"^{base}")
        if not merges.strip():
            code, out, err = await gitops.git(worktree, "rebase", "--onto", tip, base, timeout=300)
            if code == 0:
                return "", self._caught_up(ticket.id, tip, f"{target} había avanzado; su rama se puso al día encima de "
                                                           f"{tip[:7]} sin choques")
            saw(await asyncio.to_thread(worktrees.unmerged_files, worktree))
            if not await gitops.undo(worktree, "rebase", head, ref):
                return half_done("rebase"), None
        try:
            under, apart = await self._already_in(worktree, ticket.id, tip, head, base, went_in)
            tree, clash = await gitops.merged_tree(worktree, tip, head, apart) if under else ("", [])
        except gitops.GitError as exc:
            return unknown(exc), None
        if under:
            if clash:
                saw([name for name in clash if not name.startswith("(")])
                # merged at once it clashes; its own commits one by one may not. Never dropping what a merge holds
                own = [head, f"^{tip}", *(f"^{c}" for c in under)]
                try:
                    if await gitops.merges_with_work(worktree, own):
                        return stuck(", ".join(clash[:12]), " Sus commits no se ponen encima uno a uno porque su rama "
                                                            "tiene una fusión con cambios propios, que se perderían."), None
                    new, one_by_one = await gitops.replay_on(worktree, tip, own)
                except gitops.GitError:
                    new, one_by_one = "", clash
                problem = stuck(", ".join(one_by_one[:12])) if one_by_one else await self._put_on(ticket, worktree, new,
                                                                                                  target)
            else:
                problem = await self._own_on_top(ticket, worktree, tip, tree, under, target)
            if problem:
                return problem, None
            return "", self._caught_up(ticket.id, tip, f"{target} había avanzado; sus propios commits se pusieron encima "
                                                       f"de {tip[:7]} sin choques (antes, su rama estaba en {head[:7]})")
        code, out, err = await gitops.git(worktree, "merge", "--no-ff", "-m",
                                          f"chore({ticket.id.lower()}): pone la rama al día con {target}", tip, timeout=300)
        if code != 0:
            files = await clashed(out, err)
            saw(await asyncio.to_thread(worktrees.unmerged_files, worktree))
            if not await gitops.undo(worktree, "merge", head, ref):
                return half_done("merge"), None
            return stuck(files), None
        return "", self._caught_up(ticket.id, tip, f"{target} había avanzado; su rama se puso al día fusionando "
                                                   f"{tip[:7]} en ella sin choques")

    def _caught_up(self, ticket_id: str, tip: str, said: str) -> str:
        """The tip of the project's branch is now the ticket's base: what came from it is not the ticket's."""
        now = self.hub.mailbox.get(ticket_id)
        now.base = tip
        self.hub.mailbox.save(now)
        self.hub.note(f"{ticket_id}: {said}")
        return tip

    async def _own_on_top(self, ticket: Ticket, worktree: Path, tip: str, tree: str, under: list[str],
                          target: str) -> str:
        """Leave the ticket's branch as its own commits on top of ``tip``, holding ``tree``: neither the project's
        branch's nor those of the work it was built on (``under``), which would count as the ticket's in the message
        of the commit it becomes and in who signed it. Returns what went wrong, if anything; then nothing moved."""
        try:
            code, out, err = await gitops.git(worktree, "rev-parse", "--verify", tree)
            if code != 0:
                raise gitops.GitError(err.strip() or tree)
            new = await gitops.rewrite_on(worktree, tip, out.strip(), ["HEAD", f"^{tip}", *(f"^{c}" for c in under)],
                                          f"chore({ticket.id.lower()}): {ticket.title[:60]}")
        except (gitops.GitError, OSError) as exc:
            return self._not_put_on(ticket, target, exc)
        return await self._put_on(ticket, worktree, new, target)

    async def _put_on(self, ticket: Ticket, worktree: Path, new: str, target: str) -> str:
        """Move the ticket's branch and folder to ``new``. Returns what went wrong, if anything."""
        # --keep: it moves both together, or refuses and leaves both
        code, out, err = await gitops.git(worktree, "reset", "--keep", new, timeout=300)
        return self._not_put_on(ticket, target, (err or out).strip()[:300] or code) if code != 0 else ""

    @staticmethod
    def _not_put_on(ticket: Ticket, target: str, why: object) -> str:
        return (f"no se pudieron poner los commits de {ticket.id} encima de {target}: {why}. Su rama sigue como "
                f"estaba: decide si el autor lo rehace sobre {target} (una nota y vuelta a la cola) o se pone al día a mano.")

    async def _already_in(self, worktree: Path, ticket_id: str, tip: str, head: str, base: str,
                          went_in: str) -> tuple[list[str], list[str]]:
        """The commits of a branch (``head``) whose work is already in ``tip`` under another commit, because it went in
        as a single one: another ticket's it was built on, or its own from before. Returns ``(those, the ones among
        them whose single commit the branch does not have either)``. ``went_in``: the ticket whose work ``base`` is
        (``_integrated_under``), "" when the branch started from the project's."""
        went = [t for t in self.hub.mailbox.list() if t.merged_commit and t.delivered_commit]

        async def commits(*without: str) -> list[str]:
            code, out, err = await gitops.git(worktree, "rev-list", "--ignore-missing", head, f"^{tip}", *without)
            if code != 0:
                raise gitops.GitError(f"git rev-list: {err.strip()[:200] or code}")
            return out.split()

        own = await commits()
        # in blocks: a command line has a limit, and most branches share nothing with any of them
        near = []
        for i in range(0, len(went), 200):
            block = went[i:i + 200]
            if len(await commits(*(f"^{t.delivered_commit}" for t in block))) < len(own):
                near += block
        near += [t for t in went if t.id == ticket_id and t not in near]
        under: list[str] = []
        apart: list[str] = []
        for t in near:
            _, out, _ = await gitops.git(worktree, "merge-base", "--all", head, t.delivered_commit)
            shared = [c for c in out.split() if c in own]
            if not (shared or t.id == ticket_id) or not await gitops.is_ancestor(worktree, t.merged_commit, tip):
                continue
            if not (t.id != ticket_id and t.state == M.DONE and t.last_note.startswith("integrado en")):
                # delivered again after it went in: what the ticket names is not what went in, and taking it for that
                # would drop the new work. For the branch's own, that commit is looked for in it
                if not await gitops.went_in_as(worktree, t.delivered_commit, t.merged_commit):
                    shared = []
                    for commit in own[:40] if t.id == ticket_id else []:
                        if await gitops.went_in_as(worktree, commit, t.merged_commit):
                            shared = [commit]
                            break
            under += [c for c in shared if c not in under]
            if not await gitops.is_ancestor(worktree, t.merged_commit, head):
                apart += [c for c in shared if c not in apart]
        if went_in and not under and base in own:
            # its single commit is not what git makes of it (a hook of the project changed it): it went in all the same
            under = [base]
            if not await gitops.is_ancestor(worktree, self.hub.mailbox.get(went_in).merged_commit or "", head):
                apart = [base]
        return under, apart

    @staticmethod
    def _batch_of(tickets: list[Ticket], ticket_id: str) -> str:
        return next((t.merge_batch for t in tickets if t.id == ticket_id), "")

    async def _integrated_under(self, root: Path, ticket_id: str, base: str, tip: str) -> str:
        """The ticket (if any) whose delivered work ``base`` is (that commit or one before it) and that is already
        integrated in ``tip``: then ``base..HEAD`` is exactly the ticket's own work and goes on top of ``tip``."""
        for other in self.hub.mailbox.list():
            if other.id == ticket_id or not other.merged_commit or not other.delivered_commit:
                continue
            if other.delivered_commit != base:
                code, _, _ = await gitops.git(root, "merge-base", "--is-ancestor", base, other.delivered_commit)
                if code != 0:
                    continue
            code, _, _ = await gitops.git(root, "merge-base", "--is-ancestor", other.merged_commit, tip)
            if code == 0:
                return other.id
        return ""

    async def _gate_locks(self, ticket_id: str, name: str, on_wait=None) -> list[str]:
        """Take the locks a gate declares and, if it is heavy, one of the computer's places (core/compuertas.py),
        waiting for them; returns those this gate took (and must give back).
        Locks the ticket or its integration already holds are left to them: which those are, says who takes them
        (``locks.Turn.taken``), never a look before. Whoever holds ``main`` takes these after it, never the other way
        round, so two of them never wait for each other."""
        gate = self.hub.profile.gates.get(name)
        wanted = [n.strip().lower() for n in (gate.locks if gate else []) if n.strip()]
        heavy = compuertas.heavy(name, self.hub.profile)
        if not wanted and not heavy:
            return []
        waited: list[str] = []

        def tell(why: str) -> None:
            waited.append(why)
            self.hub.note(f"{ticket_id}: la compuerta «{name}» espera: {why}")
            if on_wait is not None:
                on_wait(why)

        mine = await self._wait_locks(ticket_id, wanted, f"{ticket_id} compuerta {name}", True, tell, heavy)
        if mine:
            from . import locks
            self.hub.note(f"{ticket_id}: la compuerta «{name}» toma {', '.join(map(locks.label, mine))}")
        if waited and on_wait is not None:
            on_wait("")
        return mine

    async def _run_gate(self, ticket_id: str, name: str, cmd: str, worktree: Path, timeout: float,
                        on_wait=None, retry: str = "", ok_exit: list[int] | None = None) -> tuple[int, str]:
        """Run one gate command as a visible job and return (exit code, tail of its output), holding the locks
        the gate declares while it runs.

        ``retry`` (the gate's ``retry_cmd``): when ``cmd`` ends with a code that is neither in ``ok_exit`` nor 124
        (its time ran out), it is run once, under the same locks, and what is returned is the retry's. Not when
        ``cmd`` changed a file git follows or moved ``HEAD``, and a retry that did so does not pass: then the first
        run's result stands. What happened is left in ``_gate_retry`` for whoever asked (core/reintento.py)."""
        self._gate_retry.pop(ticket_id, None)
        passing = [0] if ok_exit is None else ok_exit
        self._gate_started.pop(ticket_id, None)
        taken = await self._gate_locks(ticket_id, name, on_wait)
        self._gate_started[ticket_id] = time.time()
        try:
            before = await reintento.tracked_state(worktree) if retry.strip() else None
            started = time.time()
            code, tail = await self._run_gate_now(ticket_id, name, cmd, worktree, timeout)
            if not retry.strip() or code in passing or code == 124:
                return code, tail
            text = self._gate_text.get(ticket_id, tail)
            info = reintento.first_run(name, code, text, tail, worktree, started)
            changed = reintento.what_changed(before, await reintento.tracked_state(worktree))
            if changed:
                info.update(passed=False, refused=f"la primera pasada {changed}", since=started, log="")
                self._gate_retry[ticket_id] = info
                return code, tail
            log = self._gate_logs.get((ticket_id, name))
            self.hub.note(f"{ticket_id}: la compuerta «{name}» dio código {code}; orq la reintenta una vez (retry_cmd)")
            since = time.time()
            again, again_tail = await self._run_gate_now(ticket_id, name, retry, worktree, timeout)
            info.update(command=redact(retry), passed=again in passing, again_code=again, since=since,
                        log=str(log) if log else "")
            self._gate_retry[ticket_id] = info
            changed = reintento.what_changed(before, await reintento.tracked_state(worktree)) if info["passed"] else ""
            if changed:
                info.update(passed=False, refused=f"el reintento {changed}", since=started)
                self._gate_text[ticket_id] = text
                return code, tail
            return again, again_tail
        finally:
            if taken:
                self._give_back(ticket_id, taken, f"{ticket_id}: la compuerta «{name}» suelta {{}}")

    def _gate_env(self, ticket_id: str) -> dict[str, str]:
        """The environment of a gate, with the class its own `orq lock` asks with (``ordenes.cerrojos._lock_class``): it says what
        the process is, not who may do what (that is ``ORQ_MODE``)."""
        from . import locks
        base = gate_environment()
        env = dict(os.environ) if base is None else base
        try:
            merging = self.hub.mailbox.get(ticket_id).state == M.MERGING
        except MailboxError:
            merging = False
        env["ORQ_ROLE"] = "integrador" if merging else "compuerta"
        env["ORQ_TICKET"], env["ORQ_LOCK_PROJECT"] = ticket_id, self.hub.profile.name
        env["ORQ_LOCK_OWN"] = locks.dump_keys(self.hub.profile.own_lock_keys())
        env.pop("ORQ_AGENT", None)
        env[lanzamiento.RULES_ENV] = lanzamiento.GATE_RULES     # not those of whoever launched this orq
        return compuertas.git_first(env)

    async def _run_gate_now(self, ticket_id: str, name: str, cmd: str, worktree: Path, timeout: float) -> tuple[int, str]:
        job_id = self.hub.new_agent_id(f"gate-{name}", ticket_id)
        self.hub.fleet.register(job_id, role=f"trabajo: {name}", engine="-", model="-", ticket_id=ticket_id,
                                cwd=str(worktree), number=f"J{len([a for a in self.hub.fleet.agents if 'gate-' in a]) + 1}")
        command = cmd.replace("{wt}", str(worktree)).replace("{root}", str(self.hub.profile.root))
        self.hub.emit(Ev(E.TOOL_START, shorten(redact(command), 80), {"id": "gate", "name": "gate", "shell": True}, agent_id=job_id))
        flags = 0
        if self.hub.profile.limits.gate_low_priority:
            command, flags = compuertas.low_priority(command)
        try:
            proc = await asyncio.create_subprocess_shell(
                command, cwd=str(worktree), env=self._gate_env(ticket_id), creationflags=flags,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            chunks: list[bytes] = []        # read as it comes: one that runs out of time keeps what it had said

            async def read() -> None:
                while chunk := await proc.stdout.read(65536):
                    chunks.append(chunk)
                await proc.wait()

            try:
                await asyncio.wait_for(read(), timeout)
                out, code = b"".join(chunks), proc.returncode or 0
            except asyncio.TimeoutError:
                _kill_tree(proc.pid)        # the shell and what it started (a build that would keep files open)
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(read(), 5)       # what was still in the pipe
                except asyncio.TimeoutError:
                    pass                                    # something it left behind keeps the pipe open
                out, code = b"".join(chunks), 124
                if out and not out.endswith(b"\n"):
                    out += b"\n"
                out += f"orq: tiempo agotado a los {timeout:g} s".encode()
        except OSError as exc:
            out, code = str(exc).encode(), 127
        text = redact(out.decode("utf-8", errors="replace"))
        self._gate_text[ticket_id] = text           # the whole output, for the reviewer's evidence
        log = self.hub.state_dir / "logs" / "gates" / f"{job_id}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(text, encoding="utf-8")
        self._gate_logs[(ticket_id, name)] = log
        tail = "\n".join(text.splitlines()[-60:])
        ok = code == 0
        self.hub.emit(Ev(E.RESULT, f"código {code}", {"ok": ok, "text": f"código {code}", "error": f"código {code}"}, agent_id=job_id))
        self.hub.emit(Ev(E.EXIT, f"código {code}", {"code": code, "ok": ok}, agent_id=job_id))
        return code, tail


ASSET_VERDICT: dict = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["APPROVE", "REQUEST_CHANGES"]},
        "summary": {"type": "string"},
        "best": {"type": "string"},
        "items": {"type": "array", "items": {"type": "object", "properties": {
            "file": {"type": "string"}, "usable": {"type": "boolean"}, "reason": {"type": "string"}},
            "required": ["file", "usable", "reason"]}},
    },
    "required": ["verdict", "summary", "items"],
}


def _asset_summary(spec, result: dict) -> str:
    """The delivery note of an asset ticket: what was made, with the numbers that matter in the engine."""
    lines = [f"# {spec.name} ({spec.type}, generado con {spec.generator})", ""]
    if spec.type == "prop":
        mesh = result.get("fbx_mesh") or result.get("mesh") or {}
        islands = mesh.get("uv_islands", (result.get("mesh") or {}).get("uv_islands"))
        lines.append(f"Malla de {mesh.get('triangles', '?')} triángulos (objetivo {spec.faces}), "
                     f"{islands if islands is not None else '?'} islas de UV, "
                     f"mapas de {spec.size}: {', '.join(result.get('maps', []))}.")
        if result.get("fbx"):
            lines.append(f"FBX: {result['fbx']}" + (f", medidas {mesh.get('size_m')} m" if mesh.get("size_m") else "") + ".")
    elif spec.type == "decal":
        for variant in result.get("variants", []):
            lines.append(f"- {variant['variant']} ({spec.size}): cubre {variant.get('coverage', '?')} del cuadro, "
                         f"alfa en el borde {variant.get('border_alpha', '?')} (0 = sin borde cuadrado). "
                         f"Archivos: {', '.join(variant['files'])}")
    elif spec.type in ("texture", "trim"):
        for variant in result.get("variants", []):
            seam, lum = variant.get("seam", {}), variant.get("luminance", {})
            sizes = " y ".join(str(s) for s in variant.get("sizes", []))
            lines.append(f"- {variant['variant']} ({sizes}): salto en la costura {seam.get('x')} × {seam.get('y')} "
                         f"(1 = invisible); luminancia media {lum.get('mean', '?')}, juntas {lum.get('p2', '?')}. "
                         f"Archivos: {', '.join(variant['files'])}")
    else:
        lines.append("Conceptos: " + ", ".join(result.get("files", [])))
    lines += ["", f"Tiempo {result.get('total_seconds', '?')} s; memoria pico de la tarjeta {result.get('vram_peak_mb', '?')} MB."]
    lines += [f"- {note}" for note in result.get("notes", [])]
    return "\n".join(lines) + "\n"


def _json_from_text(text: str) -> dict | None:
    """Recover a JSON object from a reply that wrapped it in prose or a code fence."""
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    candidates = [fenced.group(1)] if fenced else []
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start:end + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None
