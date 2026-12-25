"""The session of orq, told to a phone, and the phone's orders carried out.

A bridge is one more listener of the hub, like the terminal interface, and it acts through the same
doors: the mailbox, the Maestro's session, ``integrate.request``. It knows nothing about HTTP: what it
has to say goes to ``send`` and what arrives comes through ``on_line``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..config import MaestroSpec
from ..core import acciones, artefactos, deliveries, despues, events as E, locks, models as M, notices, worktrees
from ..core.acciones import actions as ticket_actions
from ..core.conversations import ConversationStore
from ..core.events import Ev
from ..core.hub import Hub, LaunchRefused
from ..core.labs import lab_name, lab_of
from ..core.mailbox import MailboxError
from ..core.maestro import MAESTRO_ID, MaestroSession, split_registro
from ..core.quota import POOL_LABEL
from . import VERSION
from .devices import BookError, Device, Gate, Refused, take_notices

#: events that are noise on a phone, or that carry account details
QUIET = frozenset({E.USAGE, E.STDERR, E.RATE_LIMIT})
#: a single text inside an event is cut at this many characters on the wire
LONG = 4000
#: what someone says (the person, the Maestro, an agent's answer) goes whole, up to this: it is what the
#: phone is there to read (a reply of the Maestro's cut at 4000 characters left no way to see the rest)
SAID = 60_000
#: the events whose ``text`` is something said
SAYING = frozenset({E.USER, E.TEXT, E.RESULT})
#: the whole snapshot stays under this many bytes (``fit_conversation`` says what goes first)
SNAPSHOT_BYTES = 400_000
#: a picture of the conversation brings its last events (what «Actividad» reads) and, however far back they are, its
#: last messages (what the chat shows): after hours of orders the events alone would hold two or three of them
EVENTS_KEPT = 120
MESSAGES_KEPT = 60
#: states that mean "this waits for you"
NEEDS_HUMAN = (M.AWAITING_HUMAN, M.ESCALATED, M.INTERRUPTED, M.FAILED)
#: ticket states that are told to a phone that is not looking, and as what
NOTICES = {M.AWAITING_HUMAN: ("awaiting", "te espera"), M.ESCALATED: ("escalated", "se escaló"), M.FAILED: ("failed", "falló"),
           M.DONE: ("done", "terminó")}

FILE_TYPES = {
    ".png": ("image", "image/png"), ".jpg": ("image", "image/jpeg"), ".jpeg": ("image", "image/jpeg"),
    ".gif": ("image", "image/gif"), ".webp": ("image", "image/webp"),
    ".mp4": ("video", "video/mp4"), ".webm": ("video", "video/webm"),
    ".mp3": ("audio", "audio/mpeg"), ".wav": ("audio", "audio/wav"), ".ogg": ("audio", "audio/ogg"),
    ".pdf": ("pdf", "application/pdf"),
}
#: ``artifact.list``: rows per page, and the most the index holds (the most recent ones; ``total`` says how many
#: there are). 2000 files are four pages of a few dozen kB each, asked one after the other by the phone.
INDEX_PAGE = 500
INDEX_MAX = 5000
#: how long the index built for one page serves the next ones
INDEX_KEEP_S = 8.0
#: ``pleno.on``: whole hours, from 1 to the code's own maximum (core/pleno.py MAX_HOURS)
PLENO_MIN_HOURS = 1
#: the goal of full power, as the phone may write it (core/pleno.py keeps up to 1000 characters)
PLENO_GOAL_CHARS = 1000
#: ``batch.run``: the plan the phone saw, at most this many tickets
BATCH_MAX = 60
#: ``batch.run``: the most tickets of a plan the phone may send back (the plan itself is never cut: B4 of T-049)
BATCH_SHOWN_MAX = 1000
#: ``pleno.summary``: how much of the summary travels; what stays in force after it is always kept whole
PLENO_SUMMARY_CHARS = 20000
#: a batch's end is shown on the phone for this long after it ended
BATCH_END_S = 24 * 3600


def _id_number(artefact_id: str) -> int:
    """``A-1000`` → 1000: ids compare by their number (``A-999`` < ``A-1000``)."""
    digits = artefact_id[2:]
    return int(digits) if digits.isdigit() else -1
#: sent as plain text whatever they are: a page or a drawing an agent left is never served as such
TEXT_SUFFIXES = deliveries.TEXT_SUFFIXES + (".diff", ".patch", ".html", ".htm", ".svg", ".xml", ".py", ".cs", ".js", ".ts",
                                            ".css", ".sh", ".ps1", ".ini", ".cfg", ".shader", ".tsv")


class Host(Protocol):
    """What a bridge needs from whoever runs the session: the terminal interface, or ``orq rc`` without one."""

    hub: Hub

    @property
    def maestro(self) -> MaestroSession | None: ...

    async def say(self, text: str) -> None: ...

    async def switch(self, spec: MaestroSpec) -> str: ...

    def open_conversation(self, conversation: str | None) -> None: ...     # None: a new one


class Stop(Exception):
    """An order cannot be carried out; the message is what the phone shows."""


# -- what the session looks like ------------------------------------------------------------------

def who(model: str | None, engine: str = "", effort: str | None = None) -> dict | None:
    if not model:
        return None
    lab = lab_of(model)
    label = (f"{engine}:" if engine else "") + model + (f"@{effort}" if effort else "")
    return {"label": label, "model": model, "effort": effort, "lab": lab, "lab_name": lab_name(lab)}


def slim(value, limit: int = LONG):
    """The same structure with long texts cut: a file an agent wrote does not travel inside an event."""
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f"… (+{len(value) - limit} caracteres)"
    if isinstance(value, dict):
        return {k: slim(v, limit) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [slim(v, limit) for v in value[:200]]
    return value


def event_view(ev: Ev) -> dict:
    data = ev.to_dict()
    data["summary"] = slim(data["summary"], 600)
    said = data["data"].get("text") if ev.kind in SAYING and isinstance(data["data"], dict) else None
    data["data"] = slim(data["data"])
    if isinstance(said, str):
        data["data"]["text"] = slim(said, SAID)
    return data


#: the order a line of the transcript is left out in when a picture does not fit: first what answers orq's own
#: requests (a hand-over summary, the «Listo.» to an opening), which goes before the request that explains it
ANSWER, ACTIVITY, MESSAGE = 0, 1, 2
#: kinds that are what the Maestro ran, never something said (``STEPS`` in relay/web/actividad.js)
STEPS = frozenset({E.TOOL_START, E.TOOL_END, E.SUBAGENT_START, E.SUBAGENT_PROGRESS, E.SUBAGENT_END,
                   E.PERMISSION_DENIED})
_ARTIFACT_ID = re.compile(r"A-[0-9]{3,}")
_READY = re.compile(r"\s*listo\.?\s*", re.IGNORECASE)


class Sorter:
    """The reading of ``createSorter`` (relay/web/actividad.js) of one conversation, fed its events in order: what
    the chat shows is a ``MESSAGE``. Both are held to the same cases (tests/rango_casos.json). ``summarising`` and
    ``opening`` are the ``mark`` of orq's request still in force, or ``None``."""

    def __init__(self) -> None:
        self.summarising: object = None
        self.opening: object = None

    def rank(self, ev: Ev, mark: object = True) -> int:
        data = ev.data
        if ev.kind in STEPS or ev.parent:
            return ACTIVITY
        if ev.kind == E.USER:
            internal = data.get("internal")
            if not internal:
                self.summarising = None
                return MESSAGE
            if internal == "relevo":
                self.summarising = mark
            elif internal == "apertura":
                self.opening = mark
        elif ev.kind == E.TEXT:
            text = str(data.get("text") or "")
            if not text.strip():
                return ACTIVITY
            if self.summarising is not None:
                return ANSWER
            if self.opening is not None and _READY.fullmatch(text):
                self.opening = None
                return ANSWER
            return MESSAGE if split_registro(text)[0] else ACTIVITY
        elif ev.kind == E.STATUS:
            art = data.get("artifact")
            if (data.get("orq") and isinstance(art, dict) and _ARTIFACT_ID.fullmatch(str(art.get("id") or ""))
                    and art.get("name")):
                return MESSAGE
        elif ev.kind == E.ERROR:
            return MESSAGE
        elif ev.kind in (E.RESULT, E.EXIT):
            self.summarising = self.opening = None
            if data.get("ok") is False:
                return MESSAGE
        return ACTIVITY


def ranks(events: list[Ev]) -> list[int]:
    sorter = Sorter()
    return [sorter.rank(ev) for ev in events]


class Window:
    """What a picture needs of a transcript, fed one event at a time and bounded however long it is, so that
    catching up with a conversation costs only what is new in it."""

    def __init__(self) -> None:
        self.sorter = Sorter()
        self.count = 0
        #: the last events: ``(place, event, rank, orq's requests in force before it)``
        self.tail: deque = deque(maxlen=EVENTS_KEPT)
        #: the last messages: ``(place, event)``
        self.messages: deque = deque(maxlen=MESSAGES_KEPT)

    def copy(self) -> Window:
        """One to go on feeding while this one is still being read."""
        other = Window()
        other.sorter.summarising, other.sorter.opening = self.sorter.summarising, self.sorter.opening
        other.count = self.count
        other.tail.extend(self.tail)
        other.messages.extend(self.messages)
        return other

    def feed(self, ev: Ev) -> None:
        if ev.kind in QUIET or ev.kind == E.TEXT_DELTA:
            return
        before = (self.sorter.summarising, self.sorter.opening)
        rank = self.sorter.rank(ev, (self.count, ev))
        self.tail.append((self.count, ev, rank, before))
        if rank == MESSAGE:
            self.messages.append((self.count, ev))
        self.count += 1

    def picture(self) -> tuple[list[Ev], list[int]]:
        """The events in the order they happened, and the rank of each: the last ``EVENTS_KEPT`` and, before them,
        what is missing of the last ``MESSAGES_KEPT`` messages."""
        if not self.tail:
            return [], []
        start, before = self.tail[0][0], self.tail[0][3]
        older = {place: (ev, MESSAGE) for place, ev in self.messages if place < start}
        # the last events may begin inside a hand-over or an opening: without the request the phone would take
        # its answer for a message of the Maestro's
        older.update({request[0]: (request[1], ACTIVITY) for request in before if request is not None})
        chosen = [older[place] for place in sorted(older)] + [(ev, rank) for _, ev, rank, _ in self.tail]
        return [ev for ev, _ in chosen], [rank for _, rank in chosen]


def conversation_window(transcript: list[Ev]) -> tuple[list[Ev], list[int]]:
    """What a picture of this whole transcript brings (``Window.picture``)."""
    window = Window()
    for ev in transcript:
        window.feed(ev)
    return window.picture()


#: more of a transcript than this to read is not read in the session's loop
BIG_READ = 500_000


@dataclass(frozen=True)
class Kept:
    """The window of one conversation and how far into its transcript it was read."""

    talk: str
    stamp: tuple[int, int]      # the file as it was when read: (mtime_ns, size)
    offset: int
    window: Window


def _stamp(store: ConversationStore, talk: str) -> tuple[int, int]:
    try:
        found = store.transcript_path(talk).stat()
    except OSError:
        return (0, 0)
    return (found.st_mtime_ns, found.st_size)


def _follows(kept: Kept | None, talk: str, stamp: tuple[int, int]) -> bool:
    """Whether ``stamp`` is ``kept``'s transcript with more at its end, so only that has to be read."""
    return kept is not None and kept.talk == talk and stamp[1] > kept.stamp[1]


def to_read(kept: Kept | None, store: ConversationStore, talk: str) -> int:
    """The bytes ``caught_up`` would read now."""
    stamp = _stamp(store, talk)
    if kept is not None and kept.talk == talk and kept.stamp == stamp:
        return 0
    return stamp[1] - kept.offset if _follows(kept, talk, stamp) else stamp[1]


def caught_up(kept: Kept | None, store: ConversationStore, talk: str) -> Kept:
    """``kept`` brought up to date with the transcript of ``talk``: the same one while the file does not change.
    It does not touch ``kept``, so it may run off the loop."""
    stamp = _stamp(store, talk)
    if kept is not None and kept.talk == talk and kept.stamp == stamp:
        return kept
    if _follows(kept, talk, stamp):
        window, offset = kept.window.copy(), kept.offset
    else:
        window, offset = Window(), 0
    if stamp != (0, 0):
        offset = store.read_from(talk, offset, window.feed)
    return Kept(talk, stamp, offset, window)


def fit_conversation(events: list[dict], rank: list[int], room: int) -> list[dict]:
    """``events`` within ``room`` bytes of JSON. What is not the conversation goes first (a hand-over summary before
    its request), the oldest first; messages only when nothing else is left."""
    sizes = [len(json.dumps(ev, ensure_ascii=False).encode("utf-8")) + 2 for ev in events]     # 2: ", "
    over = sum(sizes) - room
    drop = set()
    for i in sorted(range(len(events)), key=lambda i: (rank[i], i)):
        if over <= 0:
            break
        drop.add(i)
        over -= sizes[i]
    return [ev for i, ev in enumerate(events) if i not in drop]


def agent_view(view, now: float, stall_s: float) -> dict:
    lab = view.lab
    return {
        "id": view.agent_id, "number": view.number, "role": view.role, "engine": view.engine, "model": view.model,
        "effort": view.effort, "lab": lab, "lab_name": lab_name(lab), "ticket": view.ticket_id, "parent": view.parent_id,
        "state": view.shown_state(now, stall_s), "activity": slim(view.activity, 200), "live": view.live,
        "conversation": view.conversation, "started": round(view.started, 1),
        "ended": round(view.ended, 1) if view.ended else None, "turns": view.turns, "cost": round(view.cost_usd, 4),
        "tokens_in": view.input_tokens, "tokens_out": view.output_tokens,
        "context": round(view.context_pct, 3) if view.context_pct is not None else None,
        "tools": view.tool_calls, "error": slim(view.error, 300),
        # the same call again and again: how many times in a row and which one; null when it is not
        "loop": {"times": view.same_calls, "call": slim(view.same_call, 200)} if view.looping() and view.live else None,
    }


#: what opens a new conversation or compacts it, as in the terminal's interface (tui/app.py)
NEW_CONVERSATION = {"clear", "nuevo", "nueva", "new", "limpiar", "reset"}
COMPACT = {"compactar", "compact", "resumir"}


def merge_view(ticket: M.Ticket, waiting: str = "") -> dict | None:
    """The integration of a ticket as the phone shows it: asked for and waiting (for what), or running
    (which step, since when), or how the last one ended. None when it was never asked for."""
    integrating = ticket.state == M.MERGING
    if not integrating and not ticket.merge_requested and not ticket.merge_steps:
        return None
    phase = "running" if integrating else "queued" if ticket.merge_requested else "ended"
    steps = [{"key": str(s.get("key", "")), "label": slim(str(s.get("label", "")), 80), "state": s.get("state", "todo"),
              "start": s.get("start"), "end": s.get("end"), "detail": slim(str(s.get("detail") or ""), 300)}
             for s in ticket.merge_steps[:30]] if phase != "queued" else []
    return {"phase": phase, "steps": steps, "waiting": slim(waiting, 240) if phase == "queued" else ""}


def wait_view(ticket: M.Ticket, queued: locks.Wait | None = None) -> dict | None:
    """What holds the ticket, in words, and since when (``models.Ticket.wait``): ``{"kind", "text", "since"}``, also
    for the states whose ``waiting_for`` says nothing (paused by quota). ``queued``: one of its agents in the queue
    of a lock (``orq lock reserve --wait``), which the ticket itself does not say. None when nothing holds it."""
    wait = ticket.wait
    if ticket.waits_on:                 # looked at now (core/despues.py); the hour, only if the scheduler wrote it
        kind, text = "after", "Espera a " + ", ".join(ticket.waits_on)
        since = wait.since if wait is not None and wait.kind == "after" else None
    elif wait is not None:
        words = M.WAIT_WORDS.get(wait.kind, "espera")
        kind, since = wait.kind, wait.since
        text = words[0].upper() + words[1:]
        if kind == "after":
            text += f" {wait.why}"
        else:
            text += (f" para lanzar {wait.role}" if wait.role else "") + (f": {wait.why}" if wait.why else "")
    elif queued is not None and ticket.state not in M.TERMINAL_STATES:
        kind, since = "lock", queued.entry.since
        text = f"Espera el cerrojo {locks.label(queued.name)} ({queued.place}.º en su cola)"
    else:
        return None
    return {"kind": kind, "text": slim(text, 300), "since": round(since, 1) if since else None}


def ticket_summary(ticket: M.Ticket, state_dir: Path, files: int | None = None, waiting: str = "",
                   position: int = 0, quota_alt: dict | None = None, queued: locks.Wait | None = None) -> dict:
    author = ticket.author
    merge = merge_view(ticket, waiting)
    return {
        "id": ticket.id, "kind": ticket.kind, "title": slim(ticket.title, 200), "state": ticket.state,
        "label": ticket.state_label(),
        "needs_human": (ticket.state in NEEDS_HUMAN and not ticket.merge_requested) or (quota_alt is not None),
        "active": ticket.state in M.ACTIVE_STATES, "closed": ticket.state in M.TERMINAL_STATES, "round": ticket.round,
        "author": who(author.model, author.engine, author.effort) if author else who(ticket.reviewed_model),
        "reviewers": [who(r.model, r.engine, r.effort) for r in ticket.reviews],
        # an audit by the author's own laboratory (--mismo-laboratorio): never independent, never an approval
        "same_lab_audit": ticket.same_lab_audit,
        "cost": round(sum(r.cost_usd for r in ticket.runs), 4),
        "files": len(deliveries.files_of(state_dir, ticket.id)) if files is None else files,
        "merged": ticket.merged_commit[:7] if ticket.merged_commit else None,
        "merge_requested": ticket.merge_requested,
        # the summary carries an integration only while it is asked for or running; the full ticket, always
        "merge": merge if merge and merge["phase"] != "ended" else None,
        # one that goes after another says so where the note goes (core/despues.py)
        "note": slim(despues.line(ticket.waits_on) or ticket.last_note, 240),
        # why it waits and the one action that moves it on (models.Ticket.waiting_for)
        "waiting_for": ticket.waiting_for(waiting, position) or quota_alt,
        # what holds it and since when; always sent, so that one that ended does not linger in a ticket already asked for
        "wait": wait_view(ticket, queued),
        "updated": round(ticket.updated, 1),
    }


def file_name(path: Path, state_dir: Path) -> str:
    try:
        return path.relative_to(deliveries.folder(state_dir)).as_posix()
    except ValueError:
        return path.name


def file_kind(path: Path) -> tuple[str, str]:
    """``(type for the phone, content type on the wire)``. Anything that is text goes as plain text."""
    suffix = path.suffix.lower()
    if suffix in FILE_TYPES:
        return FILE_TYPES[suffix]
    if suffix in TEXT_SUFFIXES:
        return "text", "text/plain; charset=utf-8"
    return "other", "application/octet-stream"


def file_view(path: Path, state_dir: Path) -> dict:
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    return {"name": file_name(path, state_dir), "type": file_kind(path)[0], "bytes": size,
            "attachment": path.parent != deliveries.folder(state_dir)}


def artifact_ref(artefact: artefactos.Artefact) -> dict:
    """An artefact of the Maestro's as a decision or a notice names it: enough to open its main file."""
    return {"id": artefact.id, "title": slim(artefact.title, 200), "version": artefact.version, "name": artefact.main}


def _text(value, limit: int) -> str:
    return slim(str(value or "").strip(), limit)


def review_rounds(ticket: M.Ticket, state_dir: Path) -> list[dict]:
    """Every review of a ticket, structured as the phone shows it: per round, the verdict and its summary,
    each acceptance criterion with its evidence, each finding (severity, where, what, the quote, the fix
    and whether the citation held) and what could not be checked. Read from the JSON the scheduler keeps
    next to each report (``deliveries/T-NNN-<rol>-rN.json``); a review without it gives what the ticket has.
    The author's report of the same round is named, to open it next to what was said of it."""
    out: list[dict] = []
    reports = {p.name for p in deliveries.files_of(state_dir, ticket.id) if p.suffix == ".md"}
    taken = {Path(str(v.get("report") or "")).name for v in ticket.verdicts}
    for v in ticket.verdicts[-12:]:
        report = Path(str(v.get("report") or ""))
        item = {"round": v.get("round"), "reviewer": str(v.get("reviewer") or ""), "mode": str(v.get("mode") or ""),
                "verdict": str(v.get("verdict") or ""), "summary": _text(v.get("summary"), 3000),
                "report": report.name if report.name in reports else "", "criteria": [], "findings": [],
                "not_checked": [], "independence": _text(v.get("independence"), 300)}
        round_no = v.get("round")
        authored = sorted(name for name in reports if name not in taken and name.endswith(f"-r{round_no}.md")
                          and "-integrador" not in name)
        item["author_report"] = authored[-1] if authored else ""
        try:
            data = json.loads(report.with_suffix(".json").read_text(encoding="utf-8")) if report.name else {}
        except (OSError, ValueError):
            data = {}
        verdict = data.get("verdict") if isinstance(data.get("verdict"), dict) else {}
        if verdict.get("summary"):
            item["summary"] = _text(verdict["summary"], 6000)
        for c in (verdict.get("criteria") or [])[:40]:
            if isinstance(c, dict):
                item["criteria"].append({"criterion": _text(c.get("criterion"), 600), "status": str(c.get("status") or ""),
                                         "evidence": _text(c.get("evidence"), 1500)})
        by_orq = isinstance(data.get("checked"), list)     # only there is ``line_given`` orq's note, not the reviewer's
        found = data["checked"] if by_orq else verdict.get("findings") or []
        kept = [i for i in v.get("items") or [] if isinstance(i, dict)]
        for k, f in enumerate(found[:60]):
            if isinstance(f, dict):
                mine = kept[k] if k < len(kept) else {}
                done = mine.get("resolved") if isinstance(mine.get("resolved"), dict) else None
                item["findings"].append({"severity": str(f.get("severity") or ""), "file": _text(f.get("file"), 300),
                                         "line": f.get("line"), "problem": _text(f.get("problem"), 3000),
                                         "quote": _text(f.get("quote"), 1500), "fix": _text(f.get("fix"), 3000),
                                         "citation": str(f.get("citation") or ""), "n": mine.get("n"),
                                         "resolved": ({"why": _text(done.get("why"), 600), "by": str(done.get("by") or "")}
                                                      if done else None),
                                         # orq moved the citation to where the quote is: the line the reviewer gave
                                         **({"line_given": f["line_given"]} if by_orq and "line_given" in f else {})})
        item["not_checked"] = [_text(n, 800) for n in (verdict.get("not_checked") or [])[:20]]
        out.append(item)
    return out


def ticket_full(ticket: M.Ticket, state_dir: Path, waiting: str = "", quota_alt: dict | None = None,
                queued: locks.Wait | None = None) -> dict:
    out = ticket_summary(ticket, state_dir, waiting=waiting, quota_alt=quota_alt, queued=queued)
    out.update({
        "merge": merge_view(ticket, waiting),
        "reviews": review_rounds(ticket, state_dir),
        "brief": slim(ticket.brief, 20000), "criteria": [slim(c, 600) for c in ticket.acceptance_criteria],
        "gates": list(ticket.gates), "locks": list(ticket.locks),
        "history": [{"ts": round(h.ts, 1), "state": h.state, "label": M.STATE_LABEL.get(h.state, h.state), "by": h.by,
                     "note": slim(h.note, 600)} for h in ticket.history[-40:]],
        "verdicts": slim(ticket.verdicts, 3000),
        "summary": slim(ticket.result_summary, 6000),
        "runs": [{"role": r.role, "model": r.model, "lab": lab_of(r.model), "lab_name": lab_name(lab_of(r.model)),
                  "turns": r.turns, "cost": round(r.cost_usd, 4), "started": round(r.started, 1),
                  "ended": round(r.ended, 1) if r.ended else None, "ok": r.ok} for r in ticket.runs[-20:]],
        "files": [file_view(p, state_dir) for p in deliveries.files_of(state_dir, ticket.id)],
        "actions": ticket_actions(ticket),
        # what the last pass of its gates proved (core/evidencia.py), for the timeline
        "evidence": [{"gate": str(e.get("gate") or ""), "ok": bool(e.get("ok")), "seconds": e.get("seconds"),
                      "totals": e.get("totals") or {}, "xml": e.get("xml") or [], "failed": [slim(f, 200) for f in (e.get("failed") or [])[:10]]}
                     for e in ticket.evidence[:20]],
        "evidence_skipped": list(ticket.evidence_skipped),
        "budget_usd": ticket.budget_usd,
        "evaluation": evaluation_view(ticket),
    })
    return out


def evaluation_view(ticket: M.Ticket) -> dict | None:
    """What the model evaluation did with this ticket (method v3): explored, its shadow reviewer, its difficulty.
    None when there is nothing to say."""
    explored = ticket.explored or {}
    rescued = explored.get("rescued") or {}
    out = {
        "explored": ({"from": explored.get("from"), "to": explored.get("to"), "skipped": bool(explored.get("skipped")),
                      "would": explored.get("would"),
                      "rescued": {"why": rescued.get("why"), "branch": rescued.get("branch")} if rescued else None}
                     if explored else None),
        "shadow": ({"reviewer": ticket.shadow.get("reviewer"), "of": ticket.shadow.get("of"),
                    "verdicts": [{"round": v.get("round"), "verdict": v.get("verdict"), "findings": v.get("findings"),
                                  "verified": v.get("verified"), "attempt": v.get("attempt") or ""}
                                 for v in ticket.shadow_verdicts[-10:]]}
                   if ticket.shadow else None),
        "difficulty": ticket.difficulty, "prior": (ticket.prior or {}).get("band"),
        "exam": bool(ticket.exam),
    }
    return out if (out["explored"] or out["shadow"] or out["difficulty"] or out["prior"] or out["exam"]) else None


def pleno_view(state_dir: Path, now: float | None = None, may_on: bool = False) -> dict:
    """Full power as the phone shows it (core/pleno.py ``view``), without what changes every second: the phone counts
    down from ``until``. ``may_on``: whether this project lets a phone switch it on (``[pleno] phone_on``, off by
    default); ``trail``: whether it was ever switched on here (there is a summary to read)."""
    from ..core import pleno

    seen = pleno.view(state_dir, now)
    out = {"active": bool(seen.get("active")), "may_on": bool(may_on), "max_hours": pleno.MAX_HOURS,
           "trail": pleno.trail_file(state_dir).exists()}
    if out["active"]:
        out.update({"id": str(seen.get("id") or ""), "by": str(seen.get("by") or ""), "start": seen.get("start"),
                    "until": seen.get("until"), "objective": slim(str(seen.get("objective") or ""), PLENO_GOAL_CHARS)})
    return out


def todo_view(lista) -> dict:
    """The list «Te toca» (core/pendientes.py) as the phone shows it: every step, done or not, and its revision."""
    return {"rev": lista.rev, "updated": round(lista.updated, 1), "note": slim(lista.note, 300),
            "steps": [{"n": s.n, "text": s.text, "done": s.done, "done_by": s.done_by,
                       "done_at": round(s.done_at, 1) if s.done_at else None} for s in lista.steps]}


def plan_view(plan, publishes: bool = False) -> dict:
    """The plan of «Integrar todos» (core/lote.py ``Plan``) as the phone shows it before asking for it. ``commit`` is
    what ``batch.run`` gives back to say which plan the person saw: ``places`` is never cut, or it could never be
    confirmed. ``publishes``: the branch is pushed after each one (``[integrate] push``), as the terminal says it.
    ``left_total``: how many are left out, of which ``left`` lists at most BATCH_MAX."""
    return {"target": plan.target, "problem": slim(plan.problem, 600), "rehearsed": plan.rehearsed,
            "publishes": bool(publishes), "ahead": list(plan.ahead)[:BATCH_MAX],
            "places": [{"id": p.id, "title": slim(p.title, 200), "reason": slim(p.reason, 400), "commit": p.commit}
                       for p in plan.places],
            "left": [{"id": item.id, "title": slim(item.title, 200), "reason": slim(item.reason, 600),
                      "files": [slim(f, 200) for f in item.files[:10]], "clashes_with": list(item.clashes_with)[:10]}
                     for item in plan.left[:BATCH_MAX]],
            "left_total": len(plan.left)}


def fit_summary(text: str, limit: int = PLENO_SUMMARY_CHARS) -> str:
    """The summary of full power within ``limit``: its head and what stays in force after it are kept whole, and what is
    cut is the middle (the list of actions), said where it was cut (M4 of T-049)."""
    if len(text) <= limit:
        return text
    mark = "\nSigue vigente después de apagarse"
    at = text.find(mark)
    tail = text[at:] if at >= 0 else ""
    if len(tail) > limit // 2:
        tail = tail[:limit // 2].rstrip() + "\n  … (sigue en orq piloto pleno resumen)\n"
    body = text[:at] if at >= 0 else text
    room = max(0, limit - len(tail) - 80)
    cut = len(body) - room
    return body[:room].rstrip() + f"\n  … ({cut} caracteres de acciones más: orq piloto pleno resumen)\n" + tail


def batch_candidates(tickets: list[M.Ticket]) -> int:
    """How many tickets «Integrar todos» would look at, without git (core/lote.py ``candidates`` reads the branches):
    the phone offers the button from two on, and the plan says the rest."""
    return sum(1 for t in tickets if t.kind == "implement" and t.state == M.AWAITING_HUMAN and not t.merge_requested
               and t.delivered_commit)


def quota_view(board) -> list[dict]:
    out = []
    for key, pool in board.pools.items():
        windows = [{"key": name, "used": round(w.used, 4), "resets_at": w.resets_at, "status": w.status}
                   for name, w in sorted(pool.windows.items())]
        if windows:
            out.append({"name": POOL_LABEL.get(key, pool.name or key), "windows": windows})
    return out


# -- the bridge -----------------------------------------------------------------------------------

class Bridge:
    def __init__(self, host: Host, sid: str, *, send: Callable[[str, dict], None],
                 put_file: Callable[[str, Path], str] | None = None,
                 redeclare: Callable[[], dict] | None = None) -> None:
        self.host = host
        self.hub = host.hub
        self.sid = sid
        self.gate = Gate(sid)
        self._send = send
        #: ``(key, path, content type, name)``: makes sure the relay has the file. Blocking; run off the loop.
        self._put_file = put_file
        #: tells the relay the device list again and returns its answer. Blocking.
        self._redeclare_now = redeclare
        #: tickets as last read from disk, by id: (file time, ticket, how many files it delivered)
        self._tickets_seen: dict[str, tuple[float, M.Ticket, int]] = {}
        #: the phone said something and may have stopped looking: tell it when the Maestro answers
        self._owes_reply = False
        #: the last thing the Maestro said to the person in the turn under way (its log lines apart)
        self._turn_said = ""
        #: the turn under way was opened by orq for itself: a hand-over summary or a compaction, not for the person
        self._turn_own = False
        #: orq opened the session on its own and the Maestro has not said its «Listo.» yet
        self._turn_opening = False
        #: what the last pictures read of the conversation (``caught_up``), and the big read under way, if any
        self._kept: Kept | None = None
        self._reading: asyncio.Task | None = None
        #: what waits for that read: a picture to these (``"*"``, a device) and ``"conversation"``
        self._owed_pictures: set[str] = set()
        self.online = False
        self.watchers: set[str] = set()
        self.logs: dict[str, deque] = {}
        self._notice = ""
        self._pending: list[dict] = []
        self._flush: asyncio.TimerHandle | None = None
        self._sent: dict[str, str] = {}
        self._snapshot_at = 0.0
        self._state_at = 0.0
        self._dirty = True
        self._conversation = ""
        self._ticket_states: dict[str, str] = {}
        self._decisions: set[str] = set()
        self._artifacts: set[str] = set()
        self._index_kept: tuple[tuple, float, list[dict]] | None = None      # (_index_rows)
        self._todo_kept: tuple[object, dict] | None = None                    # (_todo)
        self._pleno_kept: tuple[object, dict] | None = None                   # (_pleno)
        self._batch_kept: tuple[int, dict | None] | None = None               # (_batch)
        self._spend: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._jobs: set[asyncio.Task] = set()
        self._baseline()
        self.hub.subscribe(self._on_event)

    def close(self) -> None:
        self.hub.unsubscribe(self._on_event)
        if self._flush is not None:
            self._flush.cancel()
        for job in list(self._jobs):
            job.cancel()

    # -- from the hub ----------------------------------------------------------

    def _on_event(self, ev: Ev) -> None:
        if ev.kind == E.STATUS and ev.data.get("orq") and ev.summary:
            self._notice = time.strftime("%H:%M", time.localtime(ev.ts)) + "  " + ev.summary
            if ev.data.get("moment") in ("quota", "resumed"):
                # quota stopped the work, or it went on by itself: told to the phone wherever it is
                pool = str(ev.data.get("pool") or "")
                self._tell(notices.for_quota(ev.data["moment"], str(ev.data.get("title") or ""),
                                             str(ev.data.get("text") or ""), pool), stamp=f"{pool}-{int(ev.ts)}")
        if ev.kind in QUIET:
            return
        key = ev.agent_id or "orq"
        if ev.kind != E.TEXT_DELTA:
            self.logs.setdefault(key, deque(maxlen=200)).append(event_view(ev))
        if ev.agent_id == MAESTRO_ID and not ev.parent:
            if ev.kind == E.USER:
                self._opened_by(ev)
            elif ev.kind == E.TEXT:
                self._turn_said = self._for_the_person(ev) or self._turn_said
            elif ev.kind == E.RESULT:
                self._answered(ev)
            elif ev.kind == E.EXIT:
                # a turn cut short: what it said, and what it was, is not the next one's
                self._turn_said, self._turn_own, self._turn_opening = "", False, False
        if not self.watchers or not self.online:
            return
        if ev.kind == E.TEXT_DELTA and self._pending:
            last = self._pending[-1]["ev"]
            if last["kind"] == E.TEXT_DELTA and last["agent_id"] == ev.agent_id and last["parent"] == ev.parent:
                last["data"]["text"] = last["data"].get("text", "") + ev.data.get("text", "")
                return
        item = {**ev.to_dict(), "data": dict(ev.data)} if ev.kind == E.TEXT_DELTA else event_view(ev)
        self._pending.append({"t": "ev", "ev": item})
        if self._flush is None:
            self._flush = asyncio.get_running_loop().call_later(0.1, self._flush_events)

    def _opened_by(self, ev: Ev) -> None:
        """Who a turn is for, by the message that opens it (``internal``: the ones orq writes on its own)."""
        internal = ev.data.get("internal")
        if not internal:
            self._turn_own = False
        elif internal in ("relevo", "compactar"):
            self._turn_own = True
        elif internal == "apertura":
            self._turn_opening = True

    def _for_the_person(self, ev: Ev) -> str:
        """What a text of the Maestro's, or the text of a result, says to the person: nothing of its log, of a turn
        of orq's own, or the «Listo.» that answers an opening."""
        text = str(ev.data.get("text") or "")
        if self._turn_own or (self._turn_opening and _READY.fullmatch(text)):
            return ""
        return split_registro(text)[0].strip()

    def _answered(self, ev: Ev) -> None:
        """A turn of the Maestro's ended: if the phone waits for an answer and nobody looks, it is told. A turn with
        nothing for the person (only its log, the «Listo.» of an opening, a hand-over) answered nothing: no notice,
        and the answer is still owed. A turn that failed is told even so."""
        said = self._for_the_person(ev) or self._turn_said
        own, self._turn_said, self._turn_own, self._turn_opening = self._turn_own, "", False, False
        failed = ev.data.get("ok") is False
        if own or not self._owes_reply or not (said or failed):
            return
        self._owes_reply = False
        if not self.watchers:
            self._tell(notices.for_reply(said or "El turno terminó con error."), stamp=str(int(ev.ts)))

    def _flush_events(self) -> None:
        self._flush = None
        pending, self._pending = self._pending, []
        for message in pending:
            self._send("*", message)

    # -- what there is to show ---------------------------------------------------

    def _maestro(self, now: float) -> dict | None:
        session = self.host.maestro
        if session is None:
            return None
        spec = session.spec
        view = self.hub.fleet.agents.get(MAESTRO_ID)
        tokens, window = session.context()
        lab = spec.lab
        return {"label": spec.label(), "engine": spec.engine, "model": spec.model, "effort": spec.effort, "lab": lab,
                "lab_name": lab_name(lab),
                "state": view.shown_state(now, self.hub.profile.limits.stall_minutes * 60) if view else "LISTO",
                "activity": slim(view.activity, 200) if view else "", "busy": session.busy,
                "context": {"tokens": tokens, "window": window}}

    def _all_tickets(self) -> list[tuple[M.Ticket, int]]:
        """Every ticket with how many files it delivered, reading from disk only what changed."""
        box = self.hub.mailbox
        seen = {}
        for ticket_id, stamp in box.mtimes().items():
            known = self._tickets_seen.get(ticket_id)
            if known is not None and known[0] == stamp and known[1].state in M.TERMINAL_STATES:
                seen[ticket_id] = known
                continue
            try:
                ticket = known[1] if known is not None and known[0] == stamp else box.get(ticket_id)
            except MailboxError:
                continue
            # an open ticket may receive files without its own file changing: count them at every look
            seen[ticket_id] = (stamp, ticket, len(deliveries.files_of(self.hub.state_dir, ticket_id)))
        self._tickets_seen = seen
        return [(ticket, files) for _, ticket, files in seen.values()]

    def _tickets(self) -> list[dict]:
        tickets = sorted(self._all_tickets(), key=lambda pair: pair[0].id)
        despues.annotate(self.hub.profile, self.hub.mailbox, [t for t, _ in tickets])
        closed =sorted((p for p in tickets if p[0].state in M.TERMINAL_STATES), key=lambda p: p[0].updated)[-20:]
        shown = [p for p in tickets if p[0].state not in M.TERMINAL_STATES] + closed
        waits = self._waits()
        queued = self._lock_queue()
        queue = [t.id for t, _ in sorted((p for p in tickets if p[0].state == M.AWAITING_HUMAN and p[0].merge_requested),
                                         key=lambda p: p[0].merge_requested_at or p[0].updated)]
        out = [ticket_summary(ticket, self.hub.state_dir, files, waits.get(ticket.id, ""),
                              queue.index(ticket.id) + 1 if ticket.id in queue else 0,
                              quota_alt=self._quota_alt(ticket), queued=queued.get(ticket.id))
               for ticket, files in shown]
        self._batch_places(out, [t for t, _ in shown], [t for t, _ in tickets])
        return out

    def _busy(self) -> set[str]:
        """The tickets some orq works on now: this session's scheduler and any other orq of the project."""
        from ..core.scheduler import claimed_elsewhere

        active = getattr(getattr(self.host, "scheduler", None), "active", None)
        return set(active or ()) | claimed_elsewhere(self.hub.state_dir)

    def _batch_places(self, summaries: list[dict], shown: list[M.Ticket], everything: list[M.Ticket]) -> None:
        """A ticket of a batch of «Integrar todos» says so (``batch``): its place, and whether it integrates now or
        waits its turn (core/lote.py ``turn_wait``). Only those of a batch carry the key."""
        from ..core import lote

        if not any(t.merge_batch for t in shown):
            return
        busy = self._busy()
        totals: dict[str, int] = {}
        for t in everything:
            if t.merge_batch:
                totals[t.merge_batch] = max(totals.get(t.merge_batch, 0), t.merge_batch_pos)
        for summary, ticket in zip(summaries, shown):
            if not ticket.merge_batch:
                continue
            running = ticket.state == M.MERGING or (ticket.id in busy and ticket.merge_requested)
            wait = "" if running or not ticket.merge_requested else lote.turn_wait(ticket, everything, busy)
            summary["batch"] = {"id": ticket.merge_batch, "pos": ticket.merge_batch_pos,
                                "total": totals.get(ticket.merge_batch, ticket.merge_batch_pos),
                                "running": running, "wait": slim(wait, 240)}

    def _quota_alt(self, ticket: M.Ticket) -> dict | None:
        """With autopilot off, a PAUSED_QUOTA ticket waiting days with margin in another lab goes to Te esperan."""
        from ..core.autopilot import autopilot
        from ..core.reassign import quota_suggestion

        if ticket.state != M.PAUSED_QUOTA or autopilot(self.hub):
            return None
        sug = quota_suggestion(ticket, self.hub.profile, self.hub.quota)
        return sug.waiting_for() if sug is not None else None

    def _waits(self) -> dict[str, str]:
        """Why tickets that could start do not (a lock someone holds), as the scheduler last saw it."""
        waiting = getattr(getattr(self.host, "scheduler", None), "waiting", None)
        return dict(waiting) if isinstance(waiting, dict) else {}

    def _lock_queue(self) -> dict[str, locks.Wait]:
        """The tickets with an agent in the queue of a lock (``orq lock reserve --wait``)."""
        try:
            return locks.ticket_waits(self.hub.profile.name)
        except (OSError, ValueError):
            return {}

    def _fleet(self, now: float) -> list[dict]:
        stall = self.hub.profile.limits.stall_minutes * 60
        return [agent_view(v, now, stall) for v in self.hub.fleet.ordered()]

    def _pending_decisions(self) -> list[dict]:
        # kind tells a permission (an agent is stopped until it is answered) from a question of the Maestro's;
        # created, how long it has been waiting; artifacts, what to read before answering (orq decision ask --artefacto)
        out = []
        for d in self.hub.decisions.pending():
            item = {"id": d.id, "kind": d.kind, "question": slim(d.question, 1000), "options": [slim(o, 300) for o in d.options],
                    "recommended": d.recommended, "interim": d.interim, "tickets": list(d.tickets),
                    "artifacts": [artifact_ref(a) for a in (artefactos.get(self.hub.state_dir, i) for i in d.artifacts[:8]) if a],
                    "created": round(d.created, 1)}
            if d.kind == "permiso":     # its agent gives up then (core/permissions.py, which starts counting as it asks)
                item["expires"] = round(d.created + self.hub.permissions.wait_s, 1)
            out.append(item)
        return out

    def _artifacts_mark(self) -> dict:
        """What says the index changed, so that a phone looking at it asks again: how many files the tickets
        delivered plus how many publications there are, and the latest of these."""
        files = sum(seen[2] for seen in self._tickets_seen.values())      # as `_tickets` just counted them
        ids = self._published_ids()
        return {"count": files + len(ids), "last": max(ids, key=_id_number, default="")}

    def _spent(self, now: float) -> dict:
        if now - self._spend[0] > 30:
            week = now - 7 * 86400
            try:
                self._spend = (now, self.hub.usage.spent(week, self.hub.profile.name), self.hub.usage.spent(week))
            except Exception:
                self._spend = (now, self._spend[1], self._spend[2])
        return {"project": round(self._spend[1], 2), "all": round(self._spend[2], 2)}

    def _conversation_view(self) -> tuple[dict, list[int]] | None:
        """The picture of the conversation, not yet cut to size, and the rank of each of its events."""
        session = self.host.maestro
        if session is None:
            return None
        talk = session.conversation
        try:
            # how far back the last messages are depends on how much was run in between: the window follows the
            # whole transcript, and only reads what is new in it
            self._kept = caught_up(self._kept, self.hub.conversations, talk.id)
            events, rank = self._kept.window.picture()
        except Exception:
            events, rank = [], []
        return {"id": talk.id, "title": slim(talk.title, 200), "events": [event_view(ev) for ev in events]}, rank

    def _big_read(self) -> bool:
        session = self.host.maestro
        if session is None:
            return False
        try:
            return to_read(self._kept, self.hub.conversations, session.conversation.id) > BIG_READ
        except Exception:
            return False

    def _after_reading(self, owed: str) -> bool:
        """Whether a picture has to wait: with much of the transcript to read, it is read off the loop (it would stop
        the interface, the scheduler and the Maestro) and ``owed`` is sent when it is done."""
        if not self._big_read():
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False        # no loop to keep free
        self._owed_pictures.add(owed)
        if self._reading is None or self._reading.done():
            self._reading = loop.create_task(self._catch_up())
            self._jobs.add(self._reading)
            self._reading.add_done_callback(self._jobs.discard)
        return True

    async def _catch_up(self) -> None:
        store: ConversationStore = self.hub.conversations
        while self._big_read():         # again if another conversation was opened meanwhile
            try:
                self._kept = await asyncio.to_thread(caught_up, self._kept, store, self.host.maestro.conversation.id)
            except Exception:
                break           # the picture goes with what can be read: `_conversation_view` says the rest
        self._reading = None
        owed, self._owed_pictures = self._owed_pictures, set()
        if "*" in owed:
            owed.discard("conversation")        # the picture to everyone brings it
        for to in sorted(owed):
            if to == "conversation":
                self._send_conversation()
            else:
                self._send_snapshot(to, time.time())

    def _send_conversation(self) -> None:
        view = self._conversation_view()
        if view is None:
            return
        talk, rank = view
        talk["events"] = fit_conversation(talk["events"], rank, SNAPSHOT_BYTES)
        self._send("*", {"t": "conversation", **talk})

    def parts(self, now: float | None = None) -> dict:
        """Everything but the conversation, as the phone holds it."""
        now = now or time.time()
        return {"maestro": self._maestro(now), "tickets": self._tickets(), "fleet": self._fleet(now),
                "decisions": self._pending_decisions(), "quota": quota_view(self.hub.quota), "spend": self._spent(now),
                "notice": slim(self._notice, 300), "auto": self._auto(now), "artifacts": self._artifacts_mark(),
                "pleno": self._pleno(now), "todo": self._todo(), "batch": self._batch(now)}

    def _pleno(self, now: float) -> dict:
        """Full power, read again only when its files changed or its deadline passed (M6 of T-049: with it on, its
        whole trail would be read on every tick)."""
        from ..core import pleno

        def stat(path: Path) -> tuple[int, int]:
            try:
                found = path.stat()
            except OSError:
                return (0, 0)
            return (found.st_mtime_ns, found.st_size)

        may_on = bool(self.hub.profile.pleno.phone_on)
        stamp = (stat(self.hub.state_dir / "session.json"), stat(pleno.trail_file(self.hub.state_dir)), may_on)
        kept = self._pleno_kept
        if kept is None or kept[0] != stamp or (kept[1]["active"] and now >= float(kept[1].get("until") or 0)):
            self._pleno_kept = kept = (stamp, pleno_view(self.hub.state_dir, now, may_on))
        return kept[1]

    def _todo(self) -> dict:
        """«Te toca», read again only when its file changed (core/pendientes.py ``stamp``)."""
        from ..core import pendientes

        stamp = pendientes.stamp(self.hub.state_dir)
        if self._todo_kept is None or self._todo_kept[0] != stamp:
            self._todo_kept = (stamp, todo_view(pendientes.load(self.hub.state_dir)))
        return self._todo_kept[1]

    def _batch(self, now: float) -> dict:
        """What the phone needs for «Integrar todos» besides the tickets: how many could go in (``candidates``) and how
        the last batch ended, for a day (``last``: core/lote.py ``last_end``, re-read only when the folder changed)."""
        from ..core import lote

        folder = self.hub.state_dir / "lotes"
        try:
            stamp = folder.stat().st_mtime_ns
        except OSError:
            stamp = 0
        if self._batch_kept is None or self._batch_kept[0] != stamp:
            self._batch_kept = (stamp, lote.last_end(self.hub.state_dir) if stamp else None)
        ended = self._batch_kept[1]
        last = None
        if ended is not None and now - ended["at"] < BATCH_END_S:
            last = {**ended, "text": slim(ended["text"], 2000), "at": round(ended["at"], 1)}
        tickets = [ticket for _, ticket, _ in self._tickets_seen.values()]       # as `_tickets` just read them
        return {"candidates": batch_candidates(tickets), "last": last}

    def _auto(self, now: float) -> dict:
        """What orq does by itself about quota: whether it resumes, and what is held now and until when."""
        from ..core.resume import auto_resume
        held = []
        watch = getattr(getattr(self.host, "scheduler", None), "watch", None)
        for pool, item in (watch.down.items() if watch is not None else ()):
            engine, model = item["who"]
            if self.hub.quota.can_dispatch(engine, model, self.hub.profile.stop_for(engine))[0]:
                continue
            until = self.hub.quota.blocked_until(engine, model, self.hub.profile.stop_for(engine), now)
            held.append({"name": POOL_LABEL.get(pool, pool), "until": until, "tickets": sorted(item["tickets"]),
                         "maestro": bool(item["maestro"])})
        from ..core.autopilot import person_autopilot
        # full power counts as the autopilot on (core/autopilot.py): read from the kept view, not the trail every tick
        pilot = person_autopilot(self.hub.profile) or bool(self._pleno(now)["active"])
        return {"resume": auto_resume(self.hub), "held": held, "pilot": pilot, "limits": self._limits()}

    def _limits(self) -> dict:
        """How much this session works at a time and how far it spends each quota, as orq obeys it now; only the
        engines this computer has (``limits.set`` changes them)."""
        from ..config import ENGINE_LABEL
        from ..core.catalog import installed_quota_engines

        profile = self.hub.profile
        chosen = profile.session_limits()
        shares = chosen.get("stop_at_engine", {})
        return {"agents": profile.agents_per_lab(), "agents_chosen": "max_agents_per_lab" in chosen,
                "engines": [{"id": engine, "name": ENGINE_LABEL[engine], "stop": round(profile.stop_for(engine), 2),
                             "chosen": engine in shares} for engine in installed_quota_engines()]}

    def snapshot(self, now: float | None = None) -> dict:
        now = now or time.time()
        parts = self.parts(now)
        view = self._conversation_view()
        talk, rank = view if view else (None, [])
        from .session import session_title

        shot = {"t": "snapshot", "v": VERSION, "at": round(now, 1),
                "project": {"name": self.hub.profile.name, "title": session_title(self.hub.profile)}, **parts,
                "conversation": talk}
        if talk:
            events, talk["events"] = talk["events"], []
            room = SNAPSHOT_BYTES - len(json.dumps(shot, ensure_ascii=False).encode("utf-8"))
            talk["events"] = fit_conversation(events, rank, room)
        return shot

    # -- the clock ---------------------------------------------------------------

    def _baseline(self) -> None:
        """What is already waiting when the session opens is not news."""
        self._ticket_states = {t.id: t.state for t in self.hub.mailbox.list()}
        self._decisions = {d.id for d in self.hub.decisions.pending()}
        self._artifacts = self._published_ids()

    def _published_ids(self) -> set[str]:
        """The ids of the Maestro's artefacts, read from the names of their records only (it runs every tick)."""
        base = artefactos.folder(self.hub.state_dir)
        return {p.stem for p in base.glob("A-*.json")} if base.is_dir() else set()

    def _tell(self, notice: notices.Notice, stamp: str = "") -> None:
        """One notice to every phone. ``group`` is what it replaces there (a ticket has one notice, which
        changes) and ``level`` whether it sounds; the texts come written for a person (core/notices.py)."""
        message = {"t": "notice", "id": f"{notice.event}-{notice.ticket or 'x'}-{stamp or int(time.time())}",
                   "event": notice.event, "title": notice.title, "text": notice.text, "ticket": notice.ticket,
                   "group": notice.group, "level": notice.level}
        if notice.decision:
            # the app puts buttons on it; the answer comes back as an ordinary signed `decision.answer`
            message.update(decision=notice.decision, answers=list(notice.answers), free=notice.free)
        if notice.artifact:
            # touching it opens the artefact, picked by its id and the name the index gives its main file
            message.update(artifact=notice.artifact, name=notice.artifact_name)
        self._send("*", message)

    def _news(self) -> None:
        """Tell the phone, wherever it is, what started waiting for the person since the last look."""
        states = {}
        for ticket, _ in self._all_tickets():
            states[ticket.id] = ticket.state
            if self._ticket_states.get(ticket.id) != ticket.state and ticket.state in NOTICES:
                note = ticket.last_note
                notice = notices.for_ticket(ticket, note)
                if notice is not None:
                    self._tell(notice, stamp=str(int(ticket.updated)))
        self._ticket_states = states
        pending = {d.id: d for d in self.hub.decisions.pending()}
        for decision_id in pending.keys() - self._decisions:
            self._tell(notices.for_decision(pending[decision_id], int(self.hub.permissions.wait_s // 60)), stamp=decision_id)
        self._decisions = set(pending)
        published = self._published_ids()
        for artefact_id in sorted(published - self._artifacts):
            artefact = artefactos.get(self.hub.state_dir, artefact_id)
            if artefact is None:
                continue
            self._tell(notices.for_artifact(artefact), stamp=artefact.id)
            if artefact.conversation:
                # live in the conversation, as `orq artefacto add` already wrote it in its transcript
                self.hub.emit(Ev(E.STATUS, f"Artefacto publicado: «{artefact.label}» ({artefact.id})",
                                 {"orq": True, "artifact": artifact_ref(artefact)}, agent_id="orq"))
        self._artifacts = published

    def tick(self, now: float | None = None) -> None:
        """Called about once a second by whoever runs the session."""
        now = now or time.time()
        for said in take_notices():
            self.hub.note(said)
        # asked only while there is a relay to tell: a change made without one stays owed
        if self.online and self.gate.changed():
            self._spawn(self._redeclare())
        if not self.online:
            return
        if now - self._state_at < 2.0:
            return
        self._state_at = now
        self._news()
        session = self.host.maestro
        talk = session.conversation.id if session is not None else ""
        if talk != self._conversation:
            self._conversation = talk
            self._dirty, self._snapshot_at = True, 0.0
            if self.watchers and not self._after_reading("conversation"):
                self._send_conversation()
        parts = self.parts(now)
        changed = {}
        for key, value in parts.items():
            text = json.dumps(value, ensure_ascii=False, sort_keys=True)
            if self._sent.get(key) != text:
                self._sent[key] = text
                changed[key] = value
        if changed:
            self._dirty = True
            if self.watchers:
                self._send("*", {"t": "state", **changed})
        if self._dirty and now - self._snapshot_at > 60:
            self.send_snapshot("*", now)        # so that the relay always has a recent one to show

    def send_snapshot(self, to: str = "*", now: float | None = None) -> None:
        """A whole picture to ``to``, at once or as soon as a big transcript has been read (``_after_reading``)."""
        if not self._after_reading(to):
            self._send_snapshot(to, now or time.time())

    def _send_snapshot(self, to: str, now: float) -> None:
        shot = self.snapshot(now)
        self._send(to, shot)
        if to != "*":
            return          # one phone caught up; what the others have not been told yet is still owed to them
        self._sent = {key: json.dumps(shot[key], ensure_ascii=False, sort_keys=True)
                      for key in ("maestro", "tickets", "fleet", "decisions", "quota", "spend", "notice", "auto", "artifacts",
                                  "pleno", "todo", "batch")}
        self._conversation = shot["conversation"]["id"] if shot["conversation"] else ""
        self._snapshot_at, self._dirty = now, False

    # -- from the relay ----------------------------------------------------------

    def on_state(self, online: bool, why: str = "") -> None:
        if online == self.online:
            return
        self.online = online
        if not online:
            self.watchers.clear()
            self._pending.clear()

    def on_line(self, item: dict) -> None:
        kind = item.get("t")
        if kind == "opened":
            self.online = True
            self.send_snapshot("*")
        elif kind == "watchers":
            self.watchers = {str(d) for d in item.get("devs") or []}
        elif kind == "want" and item.get("what") == "snapshot":
            dev = str(item.get("dev") or "")
            if dev:
                self.watchers.add(dev)
                self.send_snapshot(dev)
        elif kind in ("paired", "paired_list"):
            paired = item.get("paired") if kind == "paired_list" else [item]
            done = self.gate.promote(paired or [])
            for device in done:
                self.hub.note(f"Teléfono emparejado: {device.name} ({device.id}). `orq rc devices` los lista.")
            if done:
                self._spawn(self._redeclare())
        elif kind == "order":
            self._spawn(self._order(item))

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)

    async def _redeclare(self) -> None:
        if self._redeclare_now is None or not self.online:
            return
        try:
            answer = await asyncio.to_thread(self._redeclare_now)
        except BookError:
            self.gate.announce_again()          # the device file was busy: the relay has not been told
            return
        except Exception:
            return
        done = self.gate.promote((answer or {}).get("paired") or [])
        for device in done:
            self.hub.note(f"Teléfono emparejado: {device.name} ({device.id}).")

    # -- orders --------------------------------------------------------------------

    async def _order(self, item: dict) -> None:
        dev, n = str(item.get("dev") or ""), item.get("n")
        try:
            device, order = self.gate.check(dev, n, item.get("body"), item.get("sig"))
        except Refused as exc:
            if dev:
                self._send(dev, {"t": "result", "n": n if isinstance(n, int) else 0, "ok": False, "error": str(exc)})
            return
        op = order["op"]
        handler = getattr(self, "_op_" + op.replace(".", "_"), None) if op.replace(".", "").replace("_", "").isalnum() else None
        result: dict = {"t": "result", "n": n, "ok": True}
        try:
            if handler is None:
                raise Stop(f"Este orq no conoce la orden «{slim(op, 40)}». Actualízalo con orq update.")
            self._record(device, order)
            extra = await handler(order, device)
            if extra:
                result.update(extra)
        except (Stop, MailboxError, LaunchRefused) as exc:
            result.update(ok=False, error=str(exc))
        except asyncio.CancelledError:
            raise
        except Exception as exc:                # a bad order must never take the session down
            result.update(ok=False, error=f"No se pudo: {exc}")
        self._send(dev, result)
        self._state_at = 0.0                    # whatever changed is told at the next tick, not two seconds later

    def _record(self, device: Device, order: dict) -> None:
        """Every order that changes something leaves a line in the project's log, with who gave it."""
        op = order["op"]
        if op in READS:
            return
        detail = order.get("id") or order.get("label") or ""
        self.hub.log.append(Ev(E.STATUS, f"orden remota de {device.name}: {op} {detail}".strip(),
                               {"rc": True, "device": device.id, "op": op}, agent_id="orq"))

    @staticmethod
    def _text(order: dict, key: str, limit: int = 20000, required: bool = True) -> str:
        value = order.get(key)
        if value is None and not required:
            return ""
        if not isinstance(value, str) or (required and not value.strip()):
            raise Stop("A la orden le falta un dato.")
        if len(value) > limit:
            raise Stop("El texto es demasiado largo.")
        return value.strip()

    def _ticket(self, order: dict) -> M.Ticket:
        return self.hub.mailbox.get(self._text(order, "id", 40).upper())

    def _session(self) -> MaestroSession:
        session = self.host.maestro
        if session is None:
            raise Stop("Esta sesión no tiene Maestro.")
        return session

    # the Maestro

    async def _op_say(self, order: dict, device: Device) -> dict | None:
        text = self._text(order, "text")
        # what the terminal's interface takes as its own command, the phone too (sent on, «/clear» would reach
        # Claude Code, which emptied its context while orq went on with the same conversation and without its
        # opening: the project's memory and state)
        command = re.fullmatch(r"\s*/(\w+)\s*", text)
        name = command[1].lower() if command else ""
        if name in NEW_CONVERSATION:
            self._free()
            self.host.open_conversation(None)
            return {"text": "Conversación nueva: el Maestro empieza de cero, con la memoria y el estado del proyecto. "
                            "La anterior sigue en Conversaciones."}
        if name in COMPACT:
            self._free()
            return {"text": await self._session().compact()}
        self._session()
        await self.host.say(text)
        self._owes_reply = True

    async def _op_session_close(self, order: dict, device: Device) -> dict | None:
        """Close this session on the computer, as `orq rc stop` does. It stays in the list, offline, and opens again
        from «Abrir un proyecto»."""
        stop = getattr(self.host, "stop", None)
        if not callable(stop):
            raise Stop("Esta sesión no se puede cerrar desde el teléfono.")
        self.hub.note(f"Sesión cerrada desde {device.name}.")
        asyncio.get_running_loop().call_later(1.5, stop)       # the answer goes first
        return {"text": "Se cierra en un momento. Los agentes que trabajaban se detienen y sus tickets siguen al reabrirla."}

    async def _op_maestro_stop(self, order: dict, device: Device) -> dict | None:
        await self._session().interrupt()
        self.hub.note(f"Turno del Maestro detenido desde {device.name}.")

    async def _op_maestro_choices(self, order: dict, device: Device) -> dict | None:
        from ..core.catalog import all_choices

        confirm = set(self.hub.profile.confirm_models)
        choices = []
        for choice in await all_choices():
            lab = lab_of(choice.model)
            # label is what maestro.switch takes back (engine:model, plus @effort); name is for the eye
            choices.append({"engine": choice.engine, "model": choice.model,
                            "label": f"{choice.engine}:{choice.model}", "name": choice.label,
                            "efforts": list(choice.efforts), "lab": lab, "lab_name": lab_name(lab),
                            "confirm": choice.model in confirm})
        return {"choices": choices}

    async def _op_maestro_switch(self, order: dict, device: Device) -> dict | None:
        try:
            spec = MaestroSpec.parse(self._text(order, "label", 120))
        except ValueError as exc:
            raise Stop(str(exc)) from exc
        if spec is None:
            raise Stop("Desde el teléfono no se puede dejar la sesión sin Maestro.")
        if spec.model in self.hub.profile.confirm_models and order.get("confirm") is not True:
            return {"ok": False, "needs_confirm": True,
                    "error": f"{spec.model} puede facturar créditos de uso en modo no interactivo, según el plan."}
        how = await self.host.switch(spec)
        return {"text": how}

    # conversations

    async def _op_conversation_new(self, order: dict, device: Device) -> dict | None:
        self._free()
        self.host.open_conversation(None)

    async def _op_conversation_open(self, order: dict, device: Device) -> dict | None:
        self._free()
        wanted = self._text(order, "id", 40).upper()
        if wanted not in self.hub.conversations.ids():
            raise Stop(f"No existe la conversación {wanted}.")
        self.host.open_conversation(wanted)

    async def _op_conversation_compact(self, order: dict, device: Device) -> dict | None:
        self._free()
        return {"text": await self._session().compact()}

    async def _op_conversation_list(self, order: dict, device: Device) -> dict | None:
        current = self.host.maestro.conversation.id if self.host.maestro else ""
        return {"conversations": [{"id": c.id, "title": slim(c.shown_title(), 120), "maestro": c.label(),
                                   "messages": c.messages, "updated": round(c.updated, 1), "current": c.id == current}
                                  for c in self.hub.conversations.list()[:40]]}

    def _free(self) -> None:
        session = self.host.maestro
        if session is not None and session.busy:
            raise Stop("El Maestro está trabajando. Espera a que termine el turno o detenlo.")

    # tickets

    async def _op_ticket_get(self, order: dict, device: Device) -> dict | None:
        ticket = self._ticket(order)
        despues.annotate(self.hub.profile, self.hub.mailbox, [ticket])
        full = ticket_full(ticket, self.hub.state_dir, self._waits().get(ticket.id, ""),
                           quota_alt=self._quota_alt(ticket), queued=self._lock_queue().get(ticket.id))
        # what it may spend and where that comes from («4 $ × 3 por L»): core/presupuesto.py
        from ..core import presupuesto

        full["budget"] = presupuesto.view(ticket, self.hub.profile.limits)
        return {"ticket": full}

    def _allowed(self, ticket: M.Ticket, action: str) -> None:
        if action not in ticket_actions(ticket):
            raise Stop(f"{ticket.id} está {ticket.state_label()}: eso no se puede hacer ahora.")

    async def _op_ticket_approve(self, order: dict, device: Device) -> dict | None:
        """The same as ``orq ticket approve``: work not integrated yet is not closed, and the answer says so."""
        from ..core import aprobar

        ticket = self._ticket(order)
        self._allowed(ticket, "approve")
        try:
            left_out = await asyncio.to_thread(aprobar.unintegrated, self.hub.profile, ticket)
            done = aprobar.approve(self.hub.profile, self.hub.mailbox, ticket.id,
                                   f"aprobado por la persona desde {device.name}", by="humano", left_out=left_out)
        except aprobar.Refused as exc:
            raise Stop(str(exc)) from exc
        return None if done.closed else {"text": done.text}

    async def _op_ticket_resolve(self, order: dict, device: Device) -> dict | None:
        """The person sets aside a finding of the last round, whatever its severity, with a reason."""
        ticket = self._ticket(order)
        try:
            n = int(order.get("n"))
        except (TypeError, ValueError):
            raise Stop("Di qué hallazgo: su número.") from None
        acciones.resolve(self.hub.mailbox, ticket.id, n, self._text(order, "why", 600), where=device.name)

    async def _op_ticket_budget(self, order: dict, device: Device) -> dict | None:
        """The person raises the budget of a ticket that spent it, and it goes back to the queue."""
        ticket = self._ticket(order)
        self._allowed(ticket, "budget")
        usd = acciones.new_budget(ticket, order.get("usd"))
        from ..core import presupuesto

        before = presupuesto.of(ticket, self.hub.profile.limits)
        ticket.budget_usd = usd
        ticket.history.append(M.HistoryItem(state=ticket.state, by="humano", note=f"presupuesto subido a {usd:g} $ desde {device.name}"))
        self.hub.mailbox.save(ticket)
        # orq rsi learns from every raise (core/presupuesto.py)
        presupuesto.record_raise(self.hub.state_dir, ticket, before, presupuesto.of(ticket, self.hub.profile.limits), "humano")
        self.hub.mailbox.transition(ticket.id, M.QUEUED, f"vuelve a la cola con {usd:g} $ de presupuesto", by="humano")

    async def _op_ticket_cancel(self, order: dict, device: Device) -> dict | None:
        ticket = self._ticket(order)
        self._allowed(ticket, "cancel")
        self.hub.mailbox.transition(ticket.id, M.CANCELLED, f"cancelado por la persona desde {device.name}", by="humano")

    async def _op_ticket_requeue(self, order: dict, device: Device) -> dict | None:
        from ..core.scheduler import leave_note

        ticket = self._ticket(order)
        self._allowed(ticket, "requeue")
        note = self._text(order, "note", 6000, required=False)
        if note:
            leave_note(self.hub.state_dir, ticket.id, note, by="humano")
        self.hub.mailbox.transition(ticket.id, M.QUEUED, "devuelto a la cola" + (" con una nota" if note else ""), by="humano")

    async def _op_ticket_reassign(self, order: dict, device: Device) -> dict | None:
        from ..core import reassign as R

        ticket = self._ticket(order)
        agent = self._text(order, "agent", 120, required=False) or None
        motivo = self._text(order, "motivo", 400, required=False)
        raw_review = order.get("review")
        if isinstance(raw_review, str):
            reviews = [raw_review.strip()] if raw_review.strip() else None
        elif isinstance(raw_review, list):
            reviews = [str(r).strip() for r in raw_review if isinstance(r, str) and r.strip()] or None
        elif raw_review is None:
            reviews = None
        else:
            raise Stop("El revisor llega en un formato que no entiendo.")
        try:
            done = R.reassign(
                self.hub.profile, self.hub.mailbox, ticket.id, agent,
                reviews=reviews, motivo=motivo or f"desde {device.name or 'un teléfono'}",
                by="humano", hub=self.hub, scheduler=getattr(self.host, "scheduler", None),
            )
        except R.ReassignError as exc:
            raise Stop(str(exc)) from exc
        msg = done.summary + (f" {done.warning}" if done.warning else "")
        self.hub.note(msg)
        return {"text": msg}

    async def _op_ticket_note(self, order: dict, device: Device) -> dict | None:
        from ..core.scheduler import leave_note

        ticket = self._ticket(order)
        refused = acciones.note_refusal(ticket)
        if refused:
            raise Stop(refused)
        leave_note(self.hub.state_dir, ticket.id, self._text(order, "text", 6000), by="humano")

    async def _op_ticket_integrate(self, order: dict, device: Device) -> dict | None:
        from ..core import aprobar, integrate

        ticket = self._ticket(order)
        try:
            # its early look may run the project's commit-msg hook: out of the session's loop
            target = await asyncio.to_thread(integrate.request, self.hub.profile, aprobar.Unmoved(self.hub.mailbox),
                                             ticket.id, by="humano", accept_changes=order.get("accept_changes") is True)
        except integrate.Stop as exc:
            raise Stop(str(exc)) from exc
        self.hub.note(f"{ticket.id}: integración pedida desde {device.name}; orq fusiona en {target}, pasa las compuertas "
                      f"y no hace push.")
        return {"text": f"Integración pedida en {target}."}

    # decisions

    async def _op_decision_answer(self, order: dict, device: Device) -> dict | None:
        decision = self.hub.decisions.get(self._text(order, "id", 40).upper())
        if decision.state != "asked":
            # a permission or a plan nobody answered in time (core/permissions.py gave up on it)
            gave_up = {"permiso": "El permiso", "plan": "El plan"}.get(decision.kind)
            if gave_up and decision.answer == "sin respuesta":
                raise Stop(f"{gave_up} {decision.id} caducó antes de recibir tu respuesta.")
            raise Stop(f"La decisión {decision.id} ya estaba contestada.")
        answer = self._text(order, "answer", 4000)
        decision.answer, decision.state = answer, "answered"
        self.hub.decisions.save(decision)
        self.hub.note(f"Decisión {decision.id} contestada desde {device.name}: {slim(answer, 200)}")
        self.hub.avisos.decision_answered(decision, answer)

    # agents

    def _agent(self, order: dict):
        view = self.hub.fleet.agents.get(self._text(order, "id", 200))
        if view is None:
            raise Stop("Ese agente ya no está en la lista.")
        return view

    async def _op_agent_get(self, order: dict, device: Device) -> dict | None:
        view = self._agent(order)
        now = time.time()
        log = self.logs.get(view.agent_id) or ()
        return {"agent": {**agent_view(view, now, self.hub.profile.limits.stall_minutes * 60),
                          "files_read": [slim(f, 200) for f in view.files_read[-30:]],
                          "files_written": [slim(f, 200) for f in view.files_written[-30:]],
                          "skills": list(view.skills[-20:]), "last_text": slim(view.last_text, 3000)},
                "events": list(log)[-80:]}

    async def _op_agent_stop(self, order: dict, device: Device) -> dict | None:
        view = self._agent(order)
        if not view.live:
            raise Stop("Ese agente no está en marcha.")
        if view.agent_id == MAESTRO_ID:
            await self._session().interrupt()
        elif not await self.hub.stop(view.agent_id):
            raise Stop("Ese agente no está en marcha.")
        self.hub.note(f"Detenido {view.number} {view.role} desde {device.name}.")

    # files

    async def _op_file_get(self, order: dict, device: Device) -> dict | None:
        name = self._text(order, "name", 400)
        if order.get("artifact") is not None:
            # an artefact of the Maestro's: by its id, and the file by name from its own list
            artefact = artefactos.get(self.hub.state_dir, self._text(order, "artifact", 40))
            if artefact is None:
                raise Stop("Ese artefacto ya no está: puede que la persona lo quitara.")
            origin, listed, where = artefact.id, artefactos.files_of(self.hub.state_dir, artefact), "del artefacto"
        else:
            ticket = self._ticket({"id": order.get("ticket")})
            origin, listed, where = ticket.id, deliveries.files_of(self.hub.state_dir, ticket.id), "entre las entregas del ticket"
        # only what was delivered, picked by name from that list: nothing the phone says becomes a path
        found = next((p for p in listed if file_name(p, self.hub.state_dir) == name), None)
        base = deliveries.folder(self.hub.state_dir).resolve()
        if found is None or worktrees.is_link(found) or base not in found.resolve().parents:
            raise Stop(f"Ese archivo no está {where}.")
        try:
            stat = found.stat()
        except OSError as exc:
            raise Stop(f"No se pudo leer el archivo: {exc}") from exc
        kind, content_type = file_kind(found)
        key = hashlib.sha256(f"{origin}\n{name}\n{stat.st_size}\n{stat.st_mtime_ns}".encode("utf-8")).hexdigest()
        if self._put_file is None:
            raise Stop("Esta sesión no puede enviar archivos.")
        try:
            key = await asyncio.to_thread(self._put_file, key, found)
        except Exception as exc:
            raise Stop(f"No se pudo enviar el archivo: {exc}") from exc
        return {"file": {"key": key, "name": name, "type": kind, "mime": content_type, "bytes": stat.st_size}}

    async def _index_rows(self) -> list[dict]:
        """The whole index, built once for the pages that follow: kept ``INDEX_KEEP_S`` seconds while nothing
        changed (the mark, and the deliveries folder), so that ten pages are one walk over the disk."""
        mark = self._artifacts_mark()
        try:
            stamp = deliveries.folder(self.hub.state_dir).stat().st_mtime_ns
        except OSError:
            stamp = 0
        key = (mark["count"], mark["last"], stamp)
        kept = self._index_kept
        if kept is not None and kept[0] == key and time.monotonic() - kept[1] < INDEX_KEEP_S:
            return kept[2]
        tickets = self.hub.mailbox.list()
        rows = await asyncio.to_thread(artefactos.index, self.hub.state_dir, tickets)
        self._index_kept = (key, time.monotonic(), rows)
        return rows

    async def _op_artifact_list(self, order: dict, device: Device) -> dict | None:
        """The index of everything left for the person (core/artefactos.py ``index``), a page at a time."""
        offset, limit = order.get("offset", 0), order.get("limit", INDEX_PAGE)
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise Stop("A la orden le falta un dato.")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise Stop("A la orden le falta un dato.")
        limit = min(limit, INDEX_PAGE)
        rows = await self._index_rows()
        total = len(rows)
        rows = rows[:INDEX_MAX]
        page = [{**row, "title": slim(row["title"], 200)} for row in rows[offset:offset + limit]]
        more = offset + limit < len(rows)
        return {"artifacts": page, "total": total, "capped": total > INDEX_MAX,
                "next": offset + limit if more else None, "mark": self._artifacts_mark()}

    # the rest

    async def _op_quota_refresh(self, order: dict, device: Device) -> dict | None:
        await self.hub.refresh_agy_quota()

    async def _op_auto_resume(self, order: dict, device: Device) -> dict | None:
        from ..core.resume import set_auto_resume
        on = order.get("on")
        if not isinstance(on, bool):
            raise Stop("Falta decir si se enciende o se apaga.")
        set_auto_resume(self.hub, on)
        text = ("Lo que la cuota corte se reanudará solo." if on
                else "Lo que la cuota corte quedará en pausa hasta que lo devuelvas a la cola.")
        self.hub.note(f"Reanudación automática {'encendida' if on else 'apagada'} desde {device.name or 'un teléfono'}.")
        return {"text": text}

    async def _op_limits_set(self, order: dict, device: Device) -> dict | None:
        """This session's agents per lab and how far it spends each engine's quota; what the profile says
        stays for the projects that chose nothing."""
        from ..config import AGENTS_PER_LAB_RANGE, ENGINE_LABEL, QUOTA_ENGINES, STOP_AT_RANGE

        agents, stop = order.get("agents"), order.get("stop")
        if agents is None and not stop:
            raise Stop("Falta decir qué cambia: los agentes por laboratorio o la parte de una cuota.")
        low, high = AGENTS_PER_LAB_RANGE
        if agents is not None and (isinstance(agents, bool) or not isinstance(agents, int) or not low <= agents <= high):
            raise Stop(f"Los agentes a la vez por laboratorio van de {low} a {high}.")
        if stop is not None and not isinstance(stop, dict):
            raise Stop("La parte de la cuota llega en un formato que no entiendo.")
        for engine, share in (stop or {}).items():
            if engine not in QUOTA_ENGINES:
                raise Stop(f"No conozco el motor «{slim(str(engine), 20)}».")
            if (isinstance(share, bool) or not isinstance(share, (int, float))
                    or not STOP_AT_RANGE[0] - 1e-9 <= share <= STOP_AT_RANGE[1] + 1e-9):
                raise Stop(f"La parte de la cuota de {ENGINE_LABEL[engine]} va de "
                           f"{STOP_AT_RANGE[0]:.0%} a {STOP_AT_RANGE[1]:.0%}.".replace("%", " %"))
        before = self.hub.profile.agents_per_lab()
        try:
            self.hub.profile.save_session_limits(agents=agents, stop_at=stop or None)
        except ValueError as exc:
            raise Stop(str(exc)) from exc
        who = device.name or "un teléfono"
        said = []
        if agents is not None:
            self.hub.note(f"Agentes por laboratorio: {agents}, desde {who}.")
            said.append(f"Hasta {agents} agente{'s' if agents != 1 else ''} a la vez por laboratorio en esta sesión."
                        + (" Los que ya trabajan terminan lo suyo." if agents < before else ""))
        for engine, share in (stop or {}).items():
            whole = share >= 1 - 1e-9
            how = "sin límite (puede gastarla entera)" if whole else f"hasta el {round(share * 100)} %"
            self.hub.note(f"Cuota de {ENGINE_LABEL[engine]}: {how}, desde {who}.")
            said.append(f"{ENGINE_LABEL[engine]}: " + ("sin límite, puede gastar su cuota entera." if whole
                                                       else f"hasta el {round(share * 100)} % de su cuota."))
        self._state_at = 0.0
        return {"text": " ".join(said)}

    async def _op_auto_pilot(self, order: dict, device: Device) -> dict | None:
        from ..core.autopilot import set_autopilot
        on = order.get("on")
        if not isinstance(on, bool):
            raise Stop("Falta decir si se enciende o se apaga.")
        from ..core.autopilot import apply_to_running
        set_autopilot(self.hub, on)
        switched = await apply_to_running(self.hub, on)
        also = f" También los {switched} que ya trabajaban." if switched > 1 else (" También el que ya trabajaba." if switched else "")
        text = ("Piloto automático encendido: los agentes deciden solos lo rutinario y rechazan lo delicado." + also if on else
                "Piloto automático apagado: los agentes te preguntarán los permisos." + also)
        self.hub.note(f"Piloto automático {'encendido' if on else 'apagado'} desde {device.name or 'un teléfono'}.")
        return {"text": text}

    # full power (core/pleno.py): the person sees it, reads what was done with it, switches it off and, when the
    # project allows it (``[pleno] phone_on``, off by default and the person's alone), switches it on or extends it.
    # Who gives the order is the person: the phone is hers. Its name goes on the trail, and she is told.

    def _pleno_settled(self) -> None:
        """A full power past its deadline is closed first, and told, as `orq piloto pleno` does."""
        from ..core import pleno

        ended = pleno.settle(self.hub.state_dir)
        if ended is not None:
            pleno.announce_end(self.hub.profile, ended, wait=False)

    def _pleno_now(self) -> dict:
        self._pleno_kept = None
        return self._pleno(time.time())

    async def _op_pleno_on(self, order: dict, device: Device) -> dict | None:
        """Switch full power on (``hours`` and ``objective``) or, when it is on, extend it ``hours`` from now
        (``objective`` optional: without it the goal stays). Extending never brings its end closer."""
        from ..core import notices as N, pendientes, pleno

        if not self.hub.profile.pleno.phone_on:
            raise Stop("Este proyecto no deja encender el poder pleno desde el teléfono. Para permitirlo, en el ordenador: "
                       "orq perfil cambiar pleno.phone_on true --por \"<motivo>\" (solo tú puedes). O enciéndelo allí con "
                       "orq piloto pleno.")
        hours = order.get("hours")
        if isinstance(hours, bool) or not isinstance(hours, int) or not PLENO_MIN_HOURS <= hours <= pleno.MAX_HOURS:
            raise Stop(f"Las horas del poder pleno son un número entero de {PLENO_MIN_HOURS} a {pleno.MAX_HOURS}.")
        raw = order.get("objective")
        if raw is not None and not isinstance(raw, str):
            raise Stop("El objetivo llega en un formato que no entiendo.")
        if isinstance(raw, str) and len(raw) > PLENO_GOAL_CHARS:
            raise Stop(f"El objetivo es demasiado largo: como mucho {PLENO_GOAL_CHARS} caracteres.")
        goal = pendientes.clean(raw or "")     # the same filter as a step of «Te toca»: nothing a terminal would act on
        self._pleno_settled()
        named = {"id": device.id, "name": device.name or ""}
        try:
            # whether it needs a goal, and whether it would end sooner, is decided where it is switched on (B1, M1)
            seen = pleno.set_pleno(self.hub, True, by="humano", hours=hours, objective=goal or None, device=named,
                                   goal_required=True, no_shorter=True)
        except pleno.PlenoError as exc:
            raise Stop(str(exc)) from exc
        except pleno.TrailError as exc:
            raise Stop(f"{exc}: el poder pleno no se enciende sin su rastro.") from exc
        on = seen.get("done") == "alargado"
        until = pleno.when(seen.get("until"))
        who = device.name or "un teléfono"
        self.hub.note(f"Poder pleno {'alargado' if on else 'encendido'} desde {who} hasta el {until}"
                      + (f". Objetivo: {slim(seen.get('objective') or '', 300)}" if seen.get("objective") else "") + ".")
        self._tell(N.for_pleno("alargado" if on else "encendido", who, until, str(seen.get("objective") or "")),
                   stamp=str(int(time.time())))
        self._state_at = 0.0
        return {"text": (f"Poder pleno alargado hasta el {until} (alargar cuenta desde ahora)." if on
                         else f"Poder pleno encendido hasta el {until}.")
                + " El Maestro puede con orq lo que puedes tú, menos encenderlo o alargarlo. Todo queda en su resumen.",
                "pleno": self._pleno_now()}

    async def _op_pleno_off(self, order: dict, device: Device) -> dict | None:
        from ..core import pleno

        self._pleno_settled()
        if pleno.active_in(self.hub.state_dir) is None:
            return {"text": "El poder pleno ya estaba apagado.", "pleno": self._pleno_now()}
        seen = pleno.set_pleno(self.hub, False, by="humano")
        self.hub.note(f"Poder pleno apagado desde {device.name or 'un teléfono'}.")
        self._state_at = 0.0
        text = "Poder pleno apagado: el Maestro vuelve a dejarte lo que es tuyo. Su resumen dice qué hizo con él."
        if seen.get("sin_rastro"):
            # as the terminal says it (ordenes/permisos.py, `orq piloto pleno off`): switching off never waits for the trail
            text += f" Aviso: {seen['sin_rastro']}. Se apaga igualmente."
        return {"text": text, "pleno": self._pleno_now()}

    async def _op_pleno_summary(self, order: dict, device: Device) -> dict | None:
        """What the Maestro did with the last full power (``orq piloto pleno resumen``), also after it ended; when long,
        what is cut is the middle, never what stays in force after it."""
        from ..core import pleno

        return {"text": fit_summary(pleno.summary(self.hub.state_dir))}

    # «Integrar todos» (core/lote.py), as the terminal does it: the plan first, then the batch only if the plan is
    # still the one the person saw. A batch that already stopped is settled first, on the loop's own thread (it
    # writes tickets and notes, and reads what the scheduler runs): only git runs in a worker thread.

    def _settle_batches(self, device: Device) -> None:
        from ..core import lote

        closed = lote.settle(self.hub, self._busy())
        if closed:
            self.hub.note(f"Antes de calcular el plan pedido desde {device.name or 'un teléfono'}, se cerró lo que quedaba "
                          f"de un lote ya parado ({len(closed)}).")

    def _plan_now(self, tickets: list[M.Ticket]):
        from ..core import lote

        return lote.plan(self.hub.profile, tickets, caller="humano")

    def _plan_view(self, plan) -> dict:
        return plan_view(plan, publishes=bool(self.hub.profile.integrate.push))

    async def _op_batch_plan(self, order: dict, device: Device) -> dict | None:
        self._settle_batches(device)
        return {"plan": self._plan_view(await asyncio.to_thread(self._plan_now, self.hub.mailbox.list()))}

    async def _op_batch_run(self, order: dict, device: Device) -> dict | None:
        from ..core import integrate, lote

        shown = order.get("shown")
        if not isinstance(shown, list) or not shown or len(shown) > BATCH_SHOWN_MAX:
            raise Stop("Falta el plan que viste: pídelo otra vez.")
        places = []
        for item in shown:
            if (not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("commit"), str)
                    or not re.fullmatch(r"[A-Za-z]{1,8}-\d{1,6}", item["id"]) or not re.fullmatch(r"[0-9a-f]{0,64}", item["commit"])):
                raise Stop("El plan que viste llega en un formato que no entiendo: pídelo otra vez.")
            places.append(lote.Place(item["id"].upper(), "", "", item["commit"]))
        self._settle_batches(device)
        tickets = self.hub.mailbox.list()

        def check_and_ask():
            # the plan of now and the request in one step of the same worker (B3 of T-049): nothing of this process
            # runs in between; another orq process still could (the manual says what then)
            now = self._plan_now(tickets)
            if now.problem or not lote.same_plan(lote.Plan(target=now.target, places=places), now):
                return now, None
            return now, lote.request_all(self.hub.profile, self.hub.mailbox, now, by="humano", caller="humano")

        try:
            now, asked_for = await asyncio.to_thread(check_and_ask)
        except integrate.Stop as exc:
            raise Stop(str(exc)) from exc
        if now.problem:
            raise Stop(f"No hay plan: {now.problem}")
        if asked_for is None:
            return {"ok": False, "changed": True, "plan": self._plan_view(now),
                    "error": "El plan cambió mientras lo mirabas: no se pidió nada. Mira el nuevo."}
        batch, asked, stopped = asked_for
        who = device.name or "un teléfono"
        if asked:
            self.hub.note(f"{batch}: integración pedida desde {who} de {', '.join(asked)}, en ese orden y de una en una; "
                          f"si una no se integra, las que quedan no se intentan.")
        self._state_at = 0.0
        text = (f"Integración pedida de {', '.join(asked)}, en ese orden y de una en una. Si una no se integra, las que "
                f"quedan no se intentan y te llega un aviso." if asked else "No se pidió nada.")
        if stopped:
            text += f" No se pidió el resto: {stopped}"
        return {"text": text, "batch": batch if asked else "", "asked": asked, "stopped": slim(stopped, 600)}

    # «Te toca» (core/pendientes.py): the person marks a step done or takes it back; putting and clearing the list is
    # the Maestro's, and no order of the phone does it

    async def _op_todo_mark(self, order: dict, device: Device) -> dict | None:
        from ..core import pendientes

        n, done, rev = order.get("n"), order.get("done"), order.get("rev")
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= pendientes.MAX_STEPS:
            raise Stop(f"Di qué paso: un número de 1 a {pendientes.MAX_STEPS}.")
        if not isinstance(done, bool):
            raise Stop("Falta decir si el paso está hecho o se deshace.")
        if not isinstance(rev, str) or not re.fullmatch(r"[0-9a-f]{1,40}", rev):
            raise Stop("Falta la versión de la lista que viste: vuelve a abrirla.")
        try:
            changed = pendientes.mark(self.hub.state_dir, [n], by="humano", done=done, rev=rev)
        except pendientes.PendientesError as exc:
            self._todo_kept = None
            msg = re.sub(r"\s*\(?`orq [^`]*`\)?", "", str(exc)).strip()       # a command is for the terminal
            return {"ok": False, "changed": "cambió" in msg, "error": msg[:1].upper() + msg[1:],
                    "todo": todo_view(pendientes.load(self.hub.state_dir))}
        self._todo_kept = None
        self._state_at = 0.0
        step = changed[0] if changed else None
        if step is not None:
            self.hub.note(f"Te toca: paso {step.n} {'hecho' if done else 'por hacer otra vez'}, desde {device.name or 'un teléfono'}.")
        lista = pendientes.load(self.hub.state_dir)
        return {"text": (f"Paso {n} hecho." if done else f"Paso {n} otra vez por hacer.") if step else "Ya estaba así.",
                "todo": todo_view(lista)}

    async def _op_snapshot(self, order: dict, device: Device) -> dict | None:
        self.send_snapshot(device.id)

    # other projects of this computer (rc/projects.py)

    async def _op_project_list(self, order: dict, device: Device) -> dict | None:
        from ..config import load_rc
        from . import projects

        spec = load_rc()
        found = await asyncio.to_thread(projects.listing, spec)
        bases = projects.roots(spec)
        here = self.hub.profile.root.resolve()
        return {"projects": [{"id": p.id, "name": p.name, "where": p.where, "open": p.open, "here": p.root == here,
                              "used": round(p.used, 1) if p.used else None} for p in found],
                "roots": [{"id": str(i), "name": b.name, "path": str(b)} for i, b in enumerate(bases)]}

    async def _op_project_open(self, order: dict, device: Device) -> dict | None:
        from ..config import load_rc
        from . import projects

        project = await asyncio.to_thread(projects.find, load_rc(), self._text(order, "id", 40))
        if project is None:
            raise Stop("Ese proyecto ya no está en la lista de este ordenador.")
        return await self._launch(project.root, project.name, device)

    async def _op_session_rename(self, order: dict, device: Device) -> dict | None:
        """The person names this session from the phone; an empty name gives it back the project's."""
        name = " ".join(self._text(order, "name", 60, required=False).split())
        if any(ord(c) < 32 for c in name):
            raise Stop("Ese nombre lleva caracteres que no se pueden mostrar.")
        self.hub.profile.save_session(title=name)
        self.hub.note(f"Sesión renombrada desde {device.name}: {name}" if name else f"La sesión vuelve a llamarse como el proyecto ({device.name})")
        self._spawn(self._redeclare())          # the card every phone lists carries the name
        self._state_at = 0.0                    # and the next snapshot too
        return {"text": f"La sesión se llama «{name}»." if name else "La sesión vuelve a llamarse como el proyecto.", "title": name}

    async def _op_project_new(self, order: dict, device: Device) -> dict | None:
        from ..config import load_rc
        from . import projects

        bases = projects.roots(load_rc())
        if not bases:
            raise Stop("Este ordenador no dice dónde van los proyectos: añade projects = [\"…\"] en [rc] de la configuración de orq.")
        which = self._text(order, "root", 4, required=False) or "0"
        if not which.isdigit() or int(which) >= len(bases):
            raise Stop("Esa carpeta de proyectos no existe.")
        try:
            folder = await asyncio.to_thread(projects.create, bases[int(which)], self._text(order, "name", 80))
        except ValueError as exc:
            raise Stop(str(exc)) from exc
        except OSError as exc:
            raise Stop(f"No se pudo crear la carpeta: {exc}") from exc
        self.hub.note(f"Proyecto nuevo desde {device.name or 'un teléfono'}: {folder}.")
        return await self._launch(folder, folder.name, device)

    async def _launch(self, root: Path, name: str, device: Device) -> dict:
        from . import projects

        if projects.is_open(root):
            return {"text": f"{name} ya está abierto: búscalo en Sesiones.", "opened": False}
        try:
            await asyncio.to_thread(projects.launch, root)
        except OSError as exc:
            raise Stop(f"No se pudo abrir orq rc en {name}: {exc}") from exc
        self.hub.note(f"orq rc abierto en {root} desde {device.name or 'un teléfono'}.")
        started = await asyncio.to_thread(projects.wait_open, root, 20.0)
        return {"text": f"{name} abierto: aparece en Sesiones en unos segundos." if started
                else f"Se pidió abrir {name}; si no aparece en un minuto, mira el ordenador.", "opened": True}


#: orders that only read: they are not written to the project's log
READS = frozenset({"maestro.choices", "conversation.list", "ticket.get", "agent.get", "file.get", "snapshot", "quota.refresh",
                   "project.list", "artifact.list", "pleno.summary"})
