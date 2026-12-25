"""The one way orq's notices reach the Maestro.

Every message to the Maestro that opens a turn makes it read its whole context again, so notices are grouped and
the ones that ask for nothing wait. Whoever has something to tell it calls ``hub.avisos.add``; nobody else
sends it an ``internal="aviso"`` message.

- **Urgent** (the default): a ticket the Maestro created waits for the person, escalated, failed or is done; the
  person answered a decision; a permission request; a ticket near its budget; orq's health; a message from
  another session; quota is back. An idle Maestro gets it after ``WINDOW_S``, which gathers what arrives together
  (``LONG_WINDOW_S`` once its last call read more than ``LONG_WINDOW_FROM`` tokens). The news of a ticket that went
  well (``_can_gather``) waits longer while tickets are at work, for the next ones to join it (``gather_window``).
- **Informative**: new proposals of ``orq rsi``, a lock set free, a ticket paused for quota, a suggestion to
  reassign one, and the two states of a ticket that leave the Maestro nothing to do: approved with no finding open
  when integrating it is the person's (no full power either), and integrated with no other ticket waiting for it.
  Anything not known for sure is urgent. It goes with the next urgent notice or the person's next message, and never
  opens a turn while a ticket is at work (``_working``). With none, it goes by itself once it is
  ``[maestro] notice_max_wait_min`` old (``MAX_WAIT_S`` by default), so that nothing is forgotten.

While the Maestro works it depends on its CLI. One that takes a message into the turn under way (Claude Code)
gets the urgent ones inside it, with whatever else waits: no extra turn. One that would open a turn for each
(agy) gets everything in one message when its turn ends, except a permission request, which has an agent
waiting and goes at once. Nothing goes to a Maestro cut for quota.

``tick`` (from ``Scheduler.tick``) delivers; ``MaestroSession.send`` takes what waits along with the person's
message. A notice stays in ``avisos.json`` of the project's state until the turn that carried it ends well (with a CLI
that opens a turn for each message, its own and not one of those before it), so closing the session or a Maestro that
does not start loses none, and the person is told in the session's notes. A notice about a permission already answered,
or about a problem of orq's health that is over, is dropped instead of delivered stale.

When a turn is cut for quota and orq is not going to resume it (core/resume.py), what that turn carried is
**held**: it wakes nobody, and goes with the person's next message or the next urgent notice.
"""

from __future__ import annotations

import asyncio
import json
import time

from ..config import NOTICE_MAX_WAIT_MIN
from . import models as M, pleno, resultado, review
from .events import shorten
from .permissions import REPLAN_NOTE

PREFIX = "[aviso de orq]"
#: how a message from another session starts (core/eventos.py): it keeps its own tag
LETTER = "[mensaje de "
#: an urgent notice waits this long, so that those arriving together make one message
WINDOW_S = 3.0
#: and this long for a Maestro whose last call read more than ``LONG_WINDOW_FROM`` tokens: every turn a notice opens
#: costs that much again, so it is worth gathering for longer
LONG_WINDOW_S = 60.0
LONG_WINDOW_FROM = 100_000
#: what each ticket at work adds to the window of a notice that gathers, and the longest that window gets
GATHER_STEP_S = 60.0
GATHER_MAX_S = 5 * 60.0
#: the longest an informative notice waits for company with no ticket at work, unless the profile says another
MAX_WAIT_S = NOTICE_MAX_WAIT_MIN * 60
#: how long a failed delivery waits to be tried again; also the least an informative notice waits once orq is reopened
RETRY_S = 15 * 60
#: what the note of an integration (core/integrate.py) says when something of it is still to be done by someone
LEFT_TO_DO = ("NO se publicó", "NO se pudo publicar", "el agente de cierre no", ". Aviso: ")
#: how much of an author's evidence for replanning goes in the notice: lines, and characters of each
EVIDENCE_LINES, EVIDENCE_WIDTH = 8, 160
FILE = "avisos.json"
#: what of a notice is written to disk
KEPT = ("ts", "text", "urgent", "gathers", "at_once", "unless_person", "decision", "problem", "held", "resume", "owed")


def compose(texts: list[str]) -> str:
    """One message with every notice, in order, each on its own line (a long one set apart by blank lines)."""
    if len(texts) == 1:
        return texts[0] if texts[0].startswith(LETTER) else f"{PREFIX} {texts[0]}"
    out, long_before = PREFIX, False
    for text in texts:
        long = "\n" in text
        out += ("\n\n" if long or long_before else "\n") + text
        long_before = long
    return out


def by_maestro(ticket: M.Ticket) -> bool:
    """Whether an order of the Maestro's own put the ticket in the state it is in: it knows already. The history
    says who made each change (``maestro``, or ``maestro (poder pleno)``); later notes keep the same state."""
    by = ""
    for item in reversed(ticket.history):
        if item.state != ticket.state:
            break
        by = item.by
    return by.startswith("maestro")


def occupied(session) -> bool:
    """Whether the Maestro is working, or a message of orq's or the person's is on its way in."""
    return bool(getattr(session, "occupied", getattr(session, "busy", False)))


def gather_window(base: float, working: int) -> float:
    """How long the news of a ticket that went well waits for others, with ``working`` tickets that may bring them."""
    return max(base, min(base + GATHER_STEP_S * working, GATHER_MAX_S))


def _came_from(ticket: M.Ticket) -> str:
    """The state the ticket was in before the one it is in."""
    return next((h.state for h in reversed(ticket.events) if h.state != ticket.state), "")


def _can_gather(ticket: M.Ticket) -> bool:
    """Whether an urgent news of this ticket may wait some minutes for the next ones: it went well, and nobody is
    stopped until the Maestro reads it. Not one that escalated or failed, nor an integration that did not go in or
    left something to do."""
    if ticket.state == M.AWAITING_HUMAN:
        return _came_from(ticket) in (M.AUTHORING, M.GATE, M.REVIEW)
    return ticket.state == M.DONE and not any(said in ticket.last_note for said in LEFT_TO_DO)


def _approved_clean(ticket: M.Ticket) -> bool:
    """Whether the ticket has just been approved by each of its reviewers, this round and on the commit handed over,
    with no finding left open. An integration that failed or was cut leaves it waiting too, and is not this."""
    if ticket.kind != "implement" or ticket.merged_commit or ticket.merge_requested or not ticket.delivered_commit:
        return False
    if _came_from(ticket) not in (M.REVIEW, M.GATE):     # GATE: only its gates were repeated (orq ticket compuertas)
        return False
    final = {str(v.get("reviewer")): v for v in resultado.last_verdicts(ticket)}
    wanted = {r.label() for r in ticket.reviews} | set(final)
    return bool(final) and all(
        (v := final.get(r) or {}).get("verdict") == "APPROVE" and v.get("round") == ticket.round
        and v.get("commit") == ticket.delivered_commit and not review.open_items(v) for r in wanted)


def _replan_lines(ticket: M.Ticket, state_dir) -> list[str]:
    """What the notice of a ticket adds when its author asked to replan it: what it is, how many times it has asked and
    its evidence, from its last report. Empty for any other."""
    if ticket.state != M.ESCALATED or not ticket.last_note.startswith(REPLAN_NOTE):
        return []
    from . import context, deliveries

    times = sum(h.state == M.ESCALATED and (h.note or "").startswith(REPLAN_NOTE) for h in ticket.events)
    out = ["Es para replantear el encargo, no un permiso: relanzado igual, acabaría igual."
           + (f" Es la {times}.ª vez que su autor lo pide." if times > 1 else "")]
    reports = [p for p in deliveries.folder(state_dir).glob(f"{ticket.id}-autor*.md") if p.is_file()]
    text = context.delivered_report(str(max(reports, key=lambda p: p.stat().st_mtime))) if reports else ""
    asked = context.replan_asked(text)
    if asked is None:
        return out
    why, evidence = asked
    if shorten(why, 200) not in ticket.last_note:       # the history does not always repeat it (scheduler.replan_note)
        out += ["Motivo:", resultado.quoted(why, 280)]
    if evidence:
        out += ["Evidencia del autor (orq no juzga si tiene razón):",
                *(resultado.quoted(line, EVIDENCE_WIDTH) for line in evidence[:EVIDENCE_LINES])]
    if len(evidence) > EVIDENCE_LINES:
        out.append(f"  … y {len(evidence) - EVIDENCE_LINES} línea(s) más en su informe")
    return out


class Avisos:
    """The notices waiting for one project's Maestro, whoever holds the conversation."""

    def __init__(self, hub) -> None:
        self.hub = hub
        #: oldest first; read from disk the first time it is needed. ``state``: None waits, "sending" is going
        #: out now, "sent" went to the process ``run`` and its turn has not ended. ``ahead``: how many turns of ``run``
        #: end before the one that carries it
        self._items: list[dict] | None = None
        #: what ``_deliver`` is sending, for the session to mark as it writes it (``leaving``)
        self.outgoing: list[dict] = []
        self._task: asyncio.Task | None = None
        self._closed = False

    # -- what comes in -------------------------------------------------------

    def add(self, text: str, *, urgent: bool = True, at_once: bool = False, unless_person: bool = False,
            decision: str = "", problem: str = "", resume: int = 0, owed: bool = False,
            gathers: bool = False, now: float | None = None) -> None:
        """Queue a notice for the Maestro. Without a Maestro nobody is waiting for it: nothing is kept.

        ``at_once``: no window, and it does not wait for the turn to end (a permission request). ``unless_person``:
        no window, and dropped if the person speaks before it goes. ``decision``: dropped once that one is answered.
        ``problem``: the key of a ``salud.Problem``, dropped once orq no longer finds it. ``resume``, ``owed``: of a
        resumption after a quota cut, which attempt it is and whether it resumes work owed to someone. ``gathers``: an
        urgent one that can wait some minutes for others while tickets are at work (``gather_window``).
        """
        if getattr(self.hub, "maestro_session", None) is None:
            return
        now = now or time.time()
        items = self._load(now)
        text = text.removeprefix(PREFIX).strip()
        if unless_person:           # saying it again does not say it twice
            items[:] = [i for i in items if not (i["unless_person"] and i["state"] is None and i["text"] == text)]
        items.append(_notice(text, now, now, urgent=urgent, at_once=at_once, unless_person=unless_person,
                             decision=decision, window=self._window(), longest=self._longest(), problem=problem,
                             resume=resume, owed=owed, gathers=gathers))
        self._save()

    def _longest(self) -> float:
        """How long an informative notice may wait with no ticket at work, in seconds."""
        minutes = getattr(getattr(self.hub, "profile", None), "maestro_notice_max_wait_min", NOTICE_MAX_WAIT_MIN)
        return minutes * 60

    def _working(self) -> int:
        """How many tickets are at work. One between two agents (its gates run, its reviewer is about to start) counts:
        what it brings next is worth waiting for. An agent of a ticket counts too, whatever its ticket says."""
        try:
            tickets = {t.id for t in self.hub.mailbox.list() if t.state in M.ACTIVE_STATES}
            agents = [v for v in self.hub.fleet.agents.values() if v.live and v.ticket_id and not v.parent_id]
        except Exception:
            return 0                        # not known: better a turn too many than a notice forgotten
        return max(len(tickets), len(agents))

    def _window(self) -> float:
        """How long an urgent notice gathers company, by what the Maestro's last call read (unknown: short)."""
        context = getattr(getattr(self.hub, "maestro_session", None), "context", None)
        read = context()[0] if context else 0
        return LONG_WINDOW_S if read > LONG_WINDOW_FROM else WINDOW_S

    def ticket_settled(self, ticket: M.Ticket) -> None:
        """A ticket reached a state worth telling its creator, when that is the Maestro."""
        if ticket.created_by != "maestro" or by_maestro(ticket):
            return
        head = f"El ticket {ticket.id} («{shorten(ticket.title, 90)}») pasó a {ticket.state_label()}."
        if ticket.state == M.PAUSED_QUOTA:
            # it asks for nothing (orq puts it back in the queue by itself), and its note is the CLI's: one line
            text = f"{head} {shorten(ticket.last_note, 280)}".strip()
        else:
            try:
                text = resultado.notice(ticket, self.hub.profile.limits, self.hub.state_dir, taken=len(PREFIX) + 1)
                replan = _replan_lines(ticket, self.hub.state_dir)
                if replan:          # after its head and its note, on top of ``resultado.LIMIT``: it is what it acts on
                    lines = text.split("\n")
                    text = "\n".join(lines[:2] + replan + lines[2:])
            except Exception:       # a ticket written by hand, a file gone: told in short, never lost
                note = [resultado.quoted(ticket.last_note, 280), resultado.CITED] if ticket.last_note else []
                text = "\n".join([head, *note, f"Consulta el detalle con `orq ticket show {ticket.id}`."])
        self.add(text, urgent=ticket.state != M.PAUSED_QUOTA and not self._asks_nothing(ticket),
                 gathers=_can_gather(ticket))

    def _asks_nothing(self, ticket: M.Ticket) -> bool:
        """Whether the news of this ticket leaves the Maestro nothing to do, so that it can wait for company. When that
        cannot be told for sure it is not so: better a turn too many than a Maestro late for what is its own."""
        try:
            if ticket.state == M.AWAITING_HUMAN:
                from .scheduler import pending_notes

                profile = self.hub.profile
                return (profile.integrate.by == "person" and pleno.active_of(profile) is None
                        and _approved_clean(ticket) and not pending_notes(self.hub.state_dir, ticket.id))
            if ticket.state != M.DONE or not ticket.merged_commit:
                return False
            note = ticket.last_note
            if not note.startswith("integrado en") or any(said in note for said in LEFT_TO_DO):
                return False
            # every file is read: one that cannot be may be of a ticket that waits for this one
            box = self.hub.mailbox
            return not any(ticket.id in other.after and other.state not in M.TERMINAL_STATES
                           for other in map(box.get, box.ids()))
        except Exception:
            return False

    def decision_answered(self, decision: M.Decision, answer: str) -> None:
        """The person answered a decision. A permission is answered to the agent that waits, not told here."""
        if decision.kind != "permiso":
            # an agent may have asked it, or orq rsi with the words of one: only the answer is the person's
            self.add(f"La persona contestó la decisión {decision.id}: {answer}\nLa pregunta era:\n"
                     f"{resultado.quoted(decision.question, 400)}\n{resultado.CITED}")

    def person_spoke(self) -> None:
        """What only made sense while the person was silent («carry on where you were») is dropped, and what was held
        (``hold``) no longer is: a /command of theirs does not take the notices along, and they must not stay held."""
        items = self._load(time.time())
        kept = [i for i in items if not (i["unless_person"] and i["state"] is None)]
        held = [i for i in kept if i["held"]]
        for item in held:
            item["held"] = False
        if held or len(kept) != len(items):
            self._items = kept
            self._save()

    def urgent_waiting(self, now: float | None = None) -> bool:
        """Whether a notice that asks to act waits to go out. One on its way, an informative one and one held after a
        quota cut do not count."""
        return any(i["state"] is None and i["urgent"] and not i["held"] for i in self._load(now or time.time()))

    # -- what goes out -------------------------------------------------------

    def tick(self, now: float | None = None) -> None:
        """Deliver when something is due and the Maestro can take it. Cheap enough to call every second."""
        session = getattr(self.hub, "maestro_session", None)
        if self._closed or session is None or (self._task is not None and not self._task.done()):
            return
        now = now or time.time()
        self._load(now)
        self._drop_answered()
        if not self._due(session, now):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._task = loop.create_task(self._deliver(session, now))

    def _due(self, session, now: float) -> bool:
        if getattr(session, "quota_cut", False):
            return False                    # it would fail at once: resume.py or the person brings it back
        waiting = [i for i in self._items or [] if i["state"] is None]
        ready = [i for i in waiting if not i["held"] and i["due"] <= now]
        if not occupied(session):
            ready = self._worth_a_turn(ready, now)
            if any(i["held"] for i in waiting):     # only what asks to act wakes it, and takes the held ones along
                return any(i["urgent"] for i in ready)
            return bool(ready)
        if not getattr(session, "mid_turn", False):
            return False                    # starting, handing over: nothing goes in until that is done
        if getattr(session, "folds_mid_turn", False):
            return bool(ready)              # it costs no turn (an informative one is ready only after its wait)
        return any(i["at_once"] for i in ready)

    def _worth_a_turn(self, ready: list[dict], now: float) -> list[dict]:
        """Of what is due, what may open a turn by itself now: while tickets are at work, nothing informative, and the
        news that can gather only past their longer window. What stays goes with the first one that does."""
        working = self._working() if ready else 0
        if not working:
            return ready
        window = gather_window(self._window(), working)
        return [i for i in ready if i["urgent"] and (not i["gathers"] or i["since"] + window <= now)]

    async def _deliver(self, session, now: float) -> None:
        # looked at again: the person may have spoken, or changed the Maestro, since ``tick``
        if session is not getattr(self.hub, "maestro_session", None):
            return
        self._drop_over()           # before asking what is due: what is over must not open a turn
        if not self._due(session, now):
            return
        batch = self.outgoing = self.take()
        if not batch:
            return
        try:
            # it may start, resume or hand over the session first: only it knows, as it writes the message, which
            # process takes it and how many turns that one has before (``leaving``)
            await session.send(compose([i["text"] for i in batch]), internal="aviso")
        except asyncio.CancelledError:
            self.give_back(self._unsent(batch))
            raise
        except Exception as exc:
            self.failed(self._unsent(batch), str(exc))
        else:
            self.sent(batch, getattr(session, "run", None))
            if session is not getattr(self.hub, "maestro_session", None):
                self.give_back(batch)       # another took its place meanwhile: that one has not heard them
        finally:
            self.outgoing = []

    def take(self) -> list[dict]:
        """Everything waiting, oldest first, to go out in one message. Follow with ``sent``, ``failed`` or
        ``give_back``."""
        self._load(time.time())
        self._drop_answered()
        self._drop_over()
        batch = [i for i in self._items or [] if i["state"] is None]
        for item in batch:
            item["state"], item["run"], item["ahead"] = "sending", None, 0
        return batch

    def leaving(self, batch: list[dict], run, ahead: int) -> None:
        """The message is about to be written to the process ``run``, which has ``ahead`` turns to end before it. Said
        before writing, under the session's lock: a turn or a process that ends while it is written counts."""
        for item in batch:
            item["state"], item["run"], item["ahead"] = "sending", run, ahead

    def sent(self, batch: list[dict], run=None, *, folded: bool = False) -> None:
        """The message was written: kept until its turn ends. ``run`` is for what was not ``leaving``. What its process
        already answered, or lost by ending, stays as that left it. ``folded``: its CLI reads it inside the turn under
        way, so there is none ahead."""
        for item in batch:
            if item["state"] != "sending":
                continue
            item["state"], item["run"] = "sent", item["run"] if item["run"] is not None else run
            if folded:
                item["ahead"] = 0

    def _unsent(self, batch: list[dict]) -> list[dict]:
        """Of a delivery that failed, what did not go out: not what was written before the failure."""
        return [i for i in batch if i["state"] != "sent" and any(i is item for item in self._items or [])]

    def undelivered(self, batch: list[dict], why: str | None = None) -> None:
        """A message of the person's could not be sent, or was cancelled (``why`` None): the notices that went with it
        wait again."""
        if why is None:
            self.give_back(self._unsent(batch))
        else:
            self.failed(self._unsent(batch), why)

    def give_back(self, batch: list[dict]) -> None:
        """The message did not go out, through no fault of the Maestro's: it waits as it did."""
        for item in batch:
            item["state"], item["run"], item["ahead"] = None, None, 0

    def failed(self, batch: list[dict], why: str) -> None:
        """The message did not reach the Maestro: it waits, and the person reads in the notes what it has not."""
        if not batch:
            return
        self.give_back(batch)
        untold = [i for i in batch if not i["told"]]
        self._postpone(batch)
        if untold:
            for item in untold:
                item["told"] = True
            self.hub.note(f"No se pudo avisar al Maestro ({why}). Sigue pendiente para él: {_listed(untold)}")

    # -- how the turn that carried them ended --------------------------------

    def _carried(self, run) -> list[dict]:
        return [i for i in self._items or [] if i["run"] is run
                and (i["state"] == "sent" or (i["state"] == "sending" and run is not None))]

    def _turn_over(self, run) -> list[dict]:
        """A turn of ``run`` ended. Returns what it carried; what is behind it has one turn less ahead."""
        batch = self._carried(run)
        over = [i for i in batch if not i["ahead"]]
        for item in batch:
            item["ahead"] = max(0, item["ahead"] - 1)
        return over

    def confirmed(self, run=None) -> None:
        """A turn of ``run`` ended well: what it carried is delivered."""
        done = self._turn_over(run)
        if done:
            self._items = [i for i in self._items or [] if not any(i is d for d in done)]
            self._save()

    def turn_failed(self, run=None, *, cut: bool = False) -> list[dict]:
        """A turn of ``run`` ended in error (no quota, the API): nothing it carried counts as heard. ``cut``: for
        quota (``hold`` may then keep it from waking anyone). Returns what it carried."""
        batch = self._turn_over(run)
        for item in batch:
            item["cut"] = item["cut"] or cut
        self.failed(batch, "su turno acabó con error")
        return batch

    def hold(self) -> None:
        """Nobody is going to resume the turn cut for quota: what it carried waits without urgency for the person's
        next message or a notice that does ask to act, and nothing says «carry on»."""
        items = self._load(time.time())
        self._items = [i for i in items if not (i["unless_person"] and i["state"] is None)]
        for item in self._items:
            if item["cut"] and item["state"] is None:
                item["held"] = True
        self._save()

    def lost(self, run=None) -> None:
        """The process ``run`` ended without answering what it still had."""
        self.failed(self._carried(run), "su proceso terminó sin contestar")

    def retry(self) -> None:
        """What kept the Maestro from hearing them is solved (a session that was gone, replaced by a new one): the
        notices whose delivery failed go now, not after ``RETRY_S``."""
        now = time.time()
        for item in self._items or []:
            if item["state"] is None and item["told"]:
                item["due"] = now

    def release(self, run=None, *, queued_only: bool = False) -> None:
        """Nobody will hear how ``run`` ends (another Maestro took its place, or none): what it carried waits
        again for whoever comes next."""
        self.give_back([i for i in self._carried(run) if i["ahead"] or not queued_only])

    def stopped(self, run=None) -> None:
        """The turn was cut on purpose: by the person (what it was reading is delivered, what waited behind it is
        not) or because the session closes (it all waits for the next one)."""
        if not self._closed:
            self.release(run, queued_only=True)
            self.confirmed(run)

    def close(self) -> None:
        """The session closes: say in its notes what the Maestro has not heard. It is on disk already."""
        self._closed = True
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._drop_answered()
        if self._items:
            self.hub.note(f"Se cierra la sesión con {len(self._items)} aviso(s) sin entregar al Maestro o sin "
                          f"contestar; le llegan al reabrirla: {_listed(self._items)}")

    # -- the queue -----------------------------------------------------------

    def _drop_answered(self) -> None:
        """A permission already answered is not asked about: the notice would arrive stale."""
        items = self._items or []
        kept = [i for i in items if not (i["state"] is None and i["decision"] and self._answered(i["decision"]))]
        if len(kept) != len(items):
            self._items = kept
            self._save()

    def _drop_over(self) -> None:
        """A problem of orq's health that is over (the lock was let go, the integration ended) is not told."""
        items = self._items or []
        if not any(i["state"] is None and i["problem"] for i in items):
            return
        try:
            from . import salud

            found = {p.key for p in salud.session_checks(self.hub)}
        except Exception:
            return                          # not known: better told than lost
        kept = [i for i in items if not (i["state"] is None and i["problem"] and i["problem"] not in found)]
        if len(kept) != len(items):
            self._items = kept
            self._save()

    def _answered(self, decision_id: str) -> bool:
        try:
            return self.hub.decisions.get(decision_id).state != "asked"
        except Exception:
            return False                    # not known: better told than lost

    def _postpone(self, batch: list[dict]) -> None:
        """A delivery that just failed is not tried again at once, or a Maestro that cannot start would be
        launched every second: a new urgent notice or the person's message brings it forward."""
        later = time.time() + RETRY_S
        for item in self._items or []:
            if not item["urgent"] or any(item is failed for failed in batch):
                item["due"] = max(item["due"], later)

    def _load(self, now: float) -> list[dict]:
        if self._items is not None:
            return self._items
        self._items = []
        try:
            saved = json.loads((self.hub.state_dir / FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._items
        for entry in saved if isinstance(saved, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("text"), str):
                if entry.get("unless_person"):      # saved twice (one was on its way): still said once
                    self._items = [i for i in self._items
                                   if not (i["unless_person"] and i["text"] == entry["text"])]
                ts = entry.get("ts")
                ts = min(ts, now) if isinstance(ts, (int, float)) and ts else now
                self._items.append(_notice(
                    entry["text"], ts, now, urgent=bool(entry.get("urgent", True)),
                    at_once=bool(entry.get("at_once")), unless_person=bool(entry.get("unless_person")),
                    decision=str(entry.get("decision") or ""), window=self._window(),
                    longest=self._longest(), gathers=bool(entry.get("gathers")),
                    problem=str(entry.get("problem") or ""), held=bool(entry.get("held")),
                    resume=int(entry.get("resume") or 0), owed=bool(entry.get("owed"))))
        if self._items:
            self.hub.note(f"Quedaron {len(self._items)} aviso(s) sin entregar al Maestro: {_listed(self._items)}")
        return self._items

    def _save(self) -> None:
        from .mailbox import atomic_write_text

        path = self.hub.state_dir / FILE
        try:
            if not self._items:
                path.unlink(missing_ok=True)
                return
            kept = [{key: i[key] for key in KEPT} for i in self._items]
            atomic_write_text(path, json.dumps(kept, ensure_ascii=False))
        except OSError:
            pass                        # a disk that fails must not stop the queue; it stays in memory


def _notice(text: str, ts: float, now: float, *, urgent: bool, at_once: bool, unless_person: bool,
            decision: str, window: float, longest: float, problem: str = "", held: bool = False, resume: int = 0,
            owed: bool = False, gathers: bool = False) -> dict:
    """``ts``: when it was said; ``now``: when this orq queued it, or read it from disk."""
    if at_once or unless_person:
        due = now
    elif urgent:
        due = now + window
    else:           # reopening orq does not start its wait again, but leaves the person time to speak first
        due = max(ts + longest, now + min(RETRY_S, longest))
    return {"ts": ts, "text": text, "urgent": urgent, "at_once": at_once, "unless_person": unless_person,
            "decision": decision, "problem": problem, "held": held, "resume": resume, "owed": owed, "cut": False,
            "gathers": gathers, "since": now, "due": due, "state": None, "told": False, "run": None, "ahead": 0}


def _listed(items: list[dict]) -> str:
    """The notices, short, for a note to the person."""
    shown = " · ".join(shorten(i["text"], 140) for i in items[:6])
    return shown + (f" · y {len(items) - 6} más" if len(items) > 6 else "")
