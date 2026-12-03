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
from pathlib import Path
from typing import Protocol

from ..config import MaestroSpec
from ..core import deliveries, events as E, models as M, notices, worktrees
from ..core.events import Ev
from ..core.hub import Hub, LaunchRefused
from ..core.labs import lab_name, lab_of
from ..core.mailbox import MailboxError
from ..core.maestro import MAESTRO_ID, MaestroSession
from ..core.quota import POOL_LABEL
from . import VERSION
from .devices import Device, Gate, Refused

#: events that are noise on a phone, or that carry account details
QUIET = frozenset({E.USAGE, E.STDERR, E.RATE_LIMIT})
#: a single text inside an event is cut at this many characters on the wire
LONG = 4000
#: what someone says (the person, the Maestro, an agent's answer) goes whole, up to this: it is what the
#: phone is there to read (a reply of the Maestro's cut at 4000 characters left no way to see the rest)
SAID = 60_000
#: the events whose ``text`` is something said
SAYING = frozenset({E.USER, E.TEXT, E.RESULT})
#: the whole snapshot stays under this many bytes, dropping the oldest of the conversation first
SNAPSHOT_BYTES = 400_000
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
    }


#: what opens a new conversation or compacts it, as in the terminal's interface (tui/app.py)
NEW_CONVERSATION = {"clear", "nuevo", "nueva", "new", "limpiar", "reset"}
COMPACT = {"compactar", "compact", "resumir"}


def ticket_actions(ticket: M.Ticket) -> list[str]:
    """What the person may do with a ticket now: the same rules as the terminal's ticket screen."""
    allowed = []
    if ticket.state in (M.AWAITING_HUMAN, M.ESCALATED) and not ticket.merge_requested:
        # with its integration asked for, it waits for orq, not for the person: approving would close it unmerged
        allowed.append("approve")
        if ticket.kind in ("implement", "spike"):
            allowed.append("integrate")
    if ticket.state in (M.AWAITING_HUMAN, M.ESCALATED, M.INTERRUPTED, M.FAILED, M.PAUSED_QUOTA, M.DRAFT):
        allowed.append("requeue")
    from ..core.reassign import ALLOWED_STATES as REASSIGN_STATES
    if ticket.state in REASSIGN_STATES and ticket.kind != "asset" and not ticket.merge_requested and not ticket.merged_commit:
        allowed.append("reassign")
    waiting = ticket.waiting_for() or {}
    if waiting.get("kind") == "budget":
        allowed.append("budget")            # raise it and send it back to the queue (ticket.budget)
    if ticket.state not in M.TERMINAL_STATES:
        allowed.append("cancel")
    return allowed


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


def ticket_summary(ticket: M.Ticket, state_dir: Path, files: int | None = None, waiting: str = "",
                   position: int = 0, quota_alt: dict | None = None) -> dict:
    author = ticket.author
    merge = merge_view(ticket, waiting)
    return {
        "id": ticket.id, "kind": ticket.kind, "title": slim(ticket.title, 200), "state": ticket.state,
        "label": ticket.state_label(),
        "needs_human": (ticket.state in NEEDS_HUMAN and not ticket.merge_requested) or (quota_alt is not None),
        "active": ticket.state in M.ACTIVE_STATES, "closed": ticket.state in M.TERMINAL_STATES, "round": ticket.round,
        "author": who(author.model, author.engine, author.effort) if author else who(ticket.reviewed_model),
        "reviewers": [who(r.model, r.engine, r.effort) for r in ticket.reviews],
        "cost": round(sum(r.cost_usd for r in ticket.runs), 4),
        "files": len(deliveries.files_of(state_dir, ticket.id)) if files is None else files,
        "merged": ticket.merged_commit[:7] if ticket.merged_commit else None,
        "merge_requested": ticket.merge_requested,
        # the summary carries an integration only while it is asked for or running; the full ticket, always
        "merge": merge if merge and merge["phase"] != "ended" else None,
        "note": slim(ticket.history[-1].note, 240) if ticket.history else "",
        # why it waits and the one action that moves it on (models.Ticket.waiting_for)
        "waiting_for": ticket.waiting_for(waiting, position) or quota_alt,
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
        found = data.get("checked") if isinstance(data.get("checked"), list) else verdict.get("findings") or []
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
                                                      if done else None)})
        item["not_checked"] = [_text(n, 800) for n in (verdict.get("not_checked") or [])[:20]]
        out.append(item)
    return out


def ticket_full(ticket: M.Ticket, state_dir: Path, waiting: str = "", quota_alt: dict | None = None) -> dict:
    out = ticket_summary(ticket, state_dir, waiting=waiting, quota_alt=quota_alt)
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
        if ev.kind == E.RESULT and ev.agent_id == MAESTRO_ID and not ev.parent and self._owes_reply:
            self._owes_reply = False
            if not self.watchers:
                self._tell(notices.for_reply(str(ev.data.get("text") or "")), stamp=str(int(ev.ts)))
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
        closed = sorted((p for p in tickets if p[0].state in M.TERMINAL_STATES), key=lambda p: p[0].updated)[-20:]
        shown = [p for p in tickets if p[0].state not in M.TERMINAL_STATES] + closed
        waits = self._waits()
        queue = [t.id for t, _ in sorted((p for p in tickets if p[0].state == M.AWAITING_HUMAN and p[0].merge_requested),
                                         key=lambda p: p[0].merge_requested_at or p[0].updated)]
        return [ticket_summary(ticket, self.hub.state_dir, files, waits.get(ticket.id, ""),
                               queue.index(ticket.id) + 1 if ticket.id in queue else 0,
                               quota_alt=self._quota_alt(ticket)) for ticket, files in shown]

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

    def _fleet(self, now: float) -> list[dict]:
        stall = self.hub.profile.limits.stall_minutes * 60
        return [agent_view(v, now, stall) for v in self.hub.fleet.ordered()]

    def _pending_decisions(self) -> list[dict]:
        # kind tells a permission (an agent is stopped until it is answered) from a question of the Maestro's;
        # created, how long it has been waiting
        return [{"id": d.id, "kind": d.kind, "question": slim(d.question, 1000), "options": [slim(o, 300) for o in d.options],
                 "recommended": d.recommended, "interim": d.interim, "tickets": list(d.tickets),
                 "created": round(d.created, 1)}
                for d in self.hub.decisions.pending()]

    def _spent(self, now: float) -> dict:
        if now - self._spend[0] > 30:
            week = now - 7 * 86400
            try:
                self._spend = (now, self.hub.usage.spent(week, self.hub.profile.name), self.hub.usage.spent(week))
            except Exception:
                self._spend = (now, self._spend[1], self._spend[2])
        return {"project": round(self._spend[1], 2), "all": round(self._spend[2], 2)}

    def _conversation_view(self) -> dict | None:
        session = self.host.maestro
        if session is None:
            return None
        talk = session.conversation
        try:
            past = self.hub.conversations.events(talk.id, limit=120)
        except Exception:
            past = []
        return {"id": talk.id, "title": slim(talk.title, 200),
                "events": [event_view(ev) for ev in past if ev.kind not in QUIET and ev.kind != E.TEXT_DELTA]}

    def parts(self, now: float | None = None) -> dict:
        """Everything but the conversation, as the phone holds it."""
        now = now or time.time()
        return {"maestro": self._maestro(now), "tickets": self._tickets(), "fleet": self._fleet(now),
                "decisions": self._pending_decisions(), "quota": quota_view(self.hub.quota), "spend": self._spent(now),
                "notice": slim(self._notice, 300), "auto": self._auto(now)}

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
        from ..core.autopilot import autopilot
        return {"resume": auto_resume(self.hub), "held": held, "pilot": autopilot(self.hub), "limits": self._limits()}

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
        talk = self._conversation_view()
        from .session import session_title

        shot = {"t": "snapshot", "v": VERSION, "at": round(now, 1),
                "project": {"name": self.hub.profile.name, "title": session_title(self.hub.profile)}, **parts,
                "conversation": talk}
        while talk and talk["events"] and len(json.dumps(shot, ensure_ascii=False).encode("utf-8")) > SNAPSHOT_BYTES:
            del talk["events"][: max(1, len(talk["events"]) // 4)]
        return shot

    # -- the clock ---------------------------------------------------------------

    def _baseline(self) -> None:
        """What is already waiting when the session opens is not news."""
        self._ticket_states = {t.id: t.state for t in self.hub.mailbox.list()}
        self._decisions = {d.id for d in self.hub.decisions.pending()}

    def _tell(self, notice: notices.Notice, stamp: str = "") -> None:
        """One notice to every phone. ``group`` is what it replaces there (a ticket has one notice, which
        changes) and ``level`` whether it sounds; the texts come written for a person (core/notices.py)."""
        message = {"t": "notice", "id": f"{notice.event}-{notice.ticket or 'x'}-{stamp or int(time.time())}",
                   "event": notice.event, "title": notice.title, "text": notice.text, "ticket": notice.ticket,
                   "group": notice.group, "level": notice.level}
        if notice.decision:
            # the app puts buttons on it; the answer comes back as an ordinary signed `decision.answer`
            message.update(decision=notice.decision, answers=list(notice.answers), free=notice.free)
        self._send("*", message)

    def _news(self) -> None:
        """Tell the phone, wherever it is, what started waiting for the person since the last look."""
        states = {}
        for ticket, _ in self._all_tickets():
            states[ticket.id] = ticket.state
            if self._ticket_states.get(ticket.id) != ticket.state and ticket.state in NOTICES:
                note = ticket.history[-1].note if ticket.history else ""
                notice = notices.for_ticket(ticket, note)
                if notice is not None:
                    self._tell(notice, stamp=str(int(ticket.updated)))
        self._ticket_states = states
        pending = {d.id: d for d in self.hub.decisions.pending()}
        for decision_id in pending.keys() - self._decisions:
            self._tell(notices.for_decision(pending[decision_id], int(self.hub.permissions.wait_s // 60)), stamp=decision_id)
        self._decisions = set(pending)

    def tick(self, now: float | None = None) -> None:
        """Called about once a second by whoever runs the session."""
        now = now or time.time()
        if self.gate.changed():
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
            view = self._conversation_view()
            if view is not None and self.watchers:
                self._send("*", {"t": "conversation", **view})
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
        now = now or time.time()
        shot = self.snapshot(now)
        self._send(to, shot)
        if to != "*":
            return          # one phone caught up; what the others have not been told yet is still owed to them
        self._sent = {key: json.dumps(shot[key], ensure_ascii=False, sort_keys=True)
                      for key in ("maestro", "tickets", "fleet", "decisions", "quota", "spend", "notice", "auto")}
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
            done = self.gate.book.promote(paired or [])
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
        except Exception:
            return
        done = self.gate.book.promote((answer or {}).get("paired") or [])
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
        full = ticket_full(ticket, self.hub.state_dir, self._waits().get(ticket.id, ""),
                           quota_alt=self._quota_alt(ticket))
        # what it may spend and where that comes from («4 $ × 3 por L»): core/presupuesto.py
        from ..core import presupuesto

        full["budget"] = presupuesto.view(ticket, self.hub.profile.limits)
        return {"ticket": full}

    def _allowed(self, ticket: M.Ticket, action: str) -> None:
        if action not in ticket_actions(ticket):
            raise Stop(f"{ticket.id} está {ticket.state_label()}: eso no se puede hacer ahora.")

    async def _op_ticket_approve(self, order: dict, device: Device) -> dict | None:
        ticket = self._ticket(order)
        self._allowed(ticket, "approve")
        self.hub.mailbox.transition(ticket.id, M.DONE, f"aprobado por la persona desde {device.name}", by="humano")

    async def _op_ticket_resolve(self, order: dict, device: Device) -> dict | None:
        """The person sets aside a finding of the last round, whatever its severity, with a reason."""
        from ..core import review

        ticket = self._ticket(order)
        try:
            n = int(order.get("n"))
        except (TypeError, ValueError):
            raise Stop("Di qué hallazgo: su número.") from None
        why = self._text(order, "why", 600)
        try:
            item = review.resolve(ticket.verdicts, n, why, by="humano", may_block=True)
        except review.ResolveError as exc:
            raise Stop(f"{ticket.id}: {exc}") from exc
        ticket.history.append(M.HistoryItem(state=ticket.state, by="humano",
                                            note=f"hallazgo {item['n']} ({item['severity']}) resuelto desde {device.name}: {why}"))
        self.hub.mailbox.save(ticket)

    async def _op_ticket_budget(self, order: dict, device: Device) -> dict | None:
        """The person raises the budget of a ticket that spent it, and it goes back to the queue."""
        ticket = self._ticket(order)
        self._allowed(ticket, "budget")
        try:
            usd = float(order.get("usd"))
        except (TypeError, ValueError):
            raise Stop("Di el presupuesto nuevo, en dólares.") from None
        spent = sum(r.cost_usd or 0 for r in ticket.runs)
        if usd <= spent:
            raise Stop(f"{ticket.id} ya gastó {spent:.2f} $: el presupuesto nuevo tiene que ser mayor.")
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
        if ticket.state in M.TERMINAL_STATES:
            raise Stop(f"{ticket.id} ya está cerrado: una nota no llegaría a nadie.")
        leave_note(self.hub.state_dir, ticket.id, self._text(order, "text", 6000), by="humano")

    async def _op_ticket_integrate(self, order: dict, device: Device) -> dict | None:
        from ..core import integrate

        ticket = self._ticket(order)
        try:
            target = integrate.request(self.hub.profile, self.hub.mailbox, ticket.id, by="humano",
                                       accept_changes=order.get("accept_changes") is True)
        except integrate.Stop as exc:
            raise Stop(str(exc)) from exc
        self.hub.note(f"{ticket.id}: integración pedida desde {device.name}; orq fusiona en {target}, pasa las compuertas "
                      f"y no hace push.")
        return {"text": f"Integración pedida en {target}."}

    # decisions

    async def _op_decision_answer(self, order: dict, device: Device) -> dict | None:
        decision = self.hub.decisions.get(self._text(order, "id", 40).upper())
        if decision.state != "asked":
            raise Stop(f"La decisión {decision.id} ya estaba contestada.")
        answer = self._text(order, "answer", 4000)
        decision.answer, decision.state = answer, "answered"
        self.hub.decisions.save(decision)
        self.hub.note(f"Decisión {decision.id} contestada desde {device.name}: {slim(answer, 200)}")
        if self.host.maestro is not None and decision.kind != "permiso":
            self._spawn(self._quietly(
                f"[aviso de orq] La persona contestó la decisión {decision.id} («{decision.question}»): {answer}"))

    async def _quietly(self, text: str) -> None:
        session = self.host.maestro
        if session is None:
            return
        try:
            await session.send(text, internal="aviso")
        except LaunchRefused as exc:
            self.hub.note(f"El Maestro no arrancó: {exc}")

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
        ticket = self._ticket({"id": order.get("ticket")})
        name = self._text(order, "name", 400)
        # only what the ticket delivered, picked by name from that list: nothing the phone says becomes a path
        found = next((p for p in deliveries.files_of(self.hub.state_dir, ticket.id)
                      if file_name(p, self.hub.state_dir) == name), None)
        base = deliveries.folder(self.hub.state_dir).resolve()
        if found is None or worktrees.is_link(found) or base not in found.resolve().parents:
            raise Stop("Ese archivo no está entre las entregas del ticket.")
        try:
            stat = found.stat()
        except OSError as exc:
            raise Stop(f"No se pudo leer el archivo: {exc}") from exc
        kind, content_type = file_kind(found)
        key = hashlib.sha256(f"{ticket.id}\n{name}\n{stat.st_size}\n{stat.st_mtime_ns}".encode("utf-8")).hexdigest()
        if self._put_file is None:
            raise Stop("Esta sesión no puede enviar archivos.")
        try:
            key = await asyncio.to_thread(self._put_file, key, found)
        except Exception as exc:
            raise Stop(f"No se pudo enviar el archivo: {exc}") from exc
        return {"file": {"key": key, "name": name, "type": kind, "mime": content_type, "bytes": stat.st_size}}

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
                   "project.list"})
