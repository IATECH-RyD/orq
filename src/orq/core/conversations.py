"""Conversations with the Maestro: what was said, who held each stretch, and how to pick one up.

A conversation belongs to the project, not to a model. It can pass from one Maestro to another
and still be the same conversation: each *stretch* is the part one CLI session held. Changing
model or effort inside the same CLI keeps the stretch, because the CLI's own session carries on;
moving to another CLI, or asking for a clean context, opens a new stretch that starts from a
summary of the one before.

On disk, under the project's state folder::

    conversations/
      actual            id of the conversation orq opens next time
      C-001.json        title, stretches, the summary waiting to be handed over
      C-001.jsonl       what was said, one event per line
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, Field

from ..adapters.agy import run_tokens
from ..adapters.claude import run_cost
from . import events as E
from .events import Ev, shorten
from .mailbox import MailboxError, atomic_write_text

#: what is worth keeping of a conversation: what was said and what the Maestro did
KEPT = (E.USER, E.TEXT, E.TOOL_START, E.RESULT)

_ID = re.compile(r"^C-(\d+)$")

#: a turn is heavy when its last model call read more than twice what the first turns of its stretch did, and more
#: than this (``Stretch.heavy_threshold``, core/rsi.py): a large project's Maestro starts out reading a lot
HEAVY_FLOOR = 250_000
#: how many turns of a stretch say what it reads on starting
FIRST_TURNS = 3
#: engines whose usage report does not say what one call read (codex adds up its whole turn's)
NO_PER_CALL = ("codex",)
#: who opened a turn, when it was the person (orq's own messages carry their ``internal``: "aviso", "relevo"...)
PERSON_TURN = "persona"
#: how the turns are shared out by who opened them (``Stretch.spent``), in the order and words they are shown;
#: "otros": orq's own messages that are not notices (a hand-over, a compaction) and turns no message opened
OPENERS = {PERSON_TURN: "persona", "aviso": "avisos", "otros": "otros"}


class Spent(BaseModel):
    """What the turns that one kind of opener started have used."""

    turns: int = 0
    #: only Claude Code says what it costs
    cost_usd: float = 0.0
    #: read over all the calls, what came from cache included; ``cache_tokens`` is that part
    input_tokens: int = 0
    cache_tokens: int = 0
    output_tokens: int = 0

    def add(self, other: "Spent") -> None:
        for name in type(self).model_fields:
            setattr(self, name, getattr(self, name) + getattr(other, name))


class Stretch(BaseModel):
    """The part of a conversation held by one CLI session."""

    engine: str
    model: str
    effort: str | None = None
    #: the CLI's own id for the session; ``None`` until its first message is answered
    session_id: str | None = None
    started: float = Field(default_factory=time.time)
    #: how it began: "nueva", "relevo" (another Maestro handed it over) or "compacta" (same Maestro, clean session)
    origin: str = "nueva"
    # What orq measured of this stretch, one turn (RESULT) at a time: see ``measure``
    turns: int = 0
    #: of those, the ones a notice of orq's opened (core/avisos.py), and the ones the person did
    notice_turns: int = 0
    person_turns: int = 0
    #: turns that ended well with their last call reading more than ``heavy_threshold()``, and the most one read
    heavy_turns: int = 0
    peak_tokens: int = 0
    #: what the last call read on each of the first ``FIRST_TURNS`` turns
    first_reads: list[int] = Field(default_factory=list)
    #: the threshold ``heavy_turns`` was last counted with; 0: not yet, or with the fixed one of earlier versions
    heavy_at: int = 0
    #: tokens read over all the calls, what came from cache included; ``cache_tokens`` is that part
    read_tokens: int = 0
    cache_tokens: int = 0
    #: only Claude Code says what it costs
    cost_usd: float = 0.0
    #: the session's totals as its CLI last reported them (Claude's cost, agy's input and cache tokens): each turn
    #: counts what they grew by
    seen_cost_usd: float | None = None
    seen_tokens: list[int] | None = None
    #: agy's output total, apart from those: a stretch saved before orq counted it has none
    seen_output: int | None = None
    #: the same use shared out by who opened each turn (``OPENERS``). Turns measured by an earlier version are in
    #: ``turns`` and in none of these
    spent: dict[str, Spent] = Field(default_factory=dict)
    #: ``read_tokens`` and ``turns`` when its CLI last compacted this session (``compacted``); 0: it has not, and the
    #: stretch counts from its start (a hand-over opens a new one)
    read_at_compact: int = 0
    turns_at_compact: int = 0

    def compacted(self) -> None:
        """Its CLI has just compacted the session: what is read from here on is counted anew."""
        self.read_at_compact, self.turns_at_compact = self.read_tokens, self.turns

    def reread(self) -> int:
        """Tokens read over all the calls, cache included, since the last compaction."""
        return self.read_tokens - self.read_at_compact

    def turns_since_compact(self) -> int:
        """Turns since the last compaction; the turn that did it, when orq asked for it, is one of them."""
        return self.turns - self.turns_at_compact

    def from_compact(self) -> bool:
        """Whether what it has now comes from a compaction, by its CLI or into a clean session."""
        return self.origin == "compacta" or self.turns_at_compact > 0

    def label(self) -> str:
        return f"{self.engine}:{self.model}" + (f"@{self.effort}" if self.effort else "")

    def heavy_threshold(self) -> int:
        """What a call of this stretch has to read more than for its turn to be a heavy one."""
        return max(HEAVY_FLOOR, 2 * min(self.first_reads, default=0))

    def measure(self, result: dict, *, opener: str | None, context: int) -> None:
        """Count one turn from its RESULT event. ``opener``: ``PERSON_TURN``, the ``internal`` of orq's message, or
        ``None`` when no message opened it. ``context``: what its last call read, 0 when unknown (for agy it leaves
        out what came from cache, so it is below the real figure)."""
        self.turns += 1
        self.notice_turns += opener == "aviso"
        self.person_turns += opener == PERSON_TURN
        if context and result.get("ok"):
            if self.turns <= FIRST_TURNS:
                self.first_reads.append(context)
            if not self.heavy_at:
                self.heavy_turns = 0        # counted with the old fixed threshold: it says nothing about this one
            self.heavy_at = self.heavy_threshold()
            self.heavy_turns += context > self.heavy_at
            self.peak_tokens = max(self.peak_tokens, context)
        read, cached = int(result.get("input_tokens") or 0), int(result.get("cache_read_tokens") or 0)
        written = int(result.get("output_tokens") or 0)
        if self.engine == "agy":
            # its RESULT counts from the start of the process, not of the turn, and leaves the cache out of the input
            totals = (int(result.get("input_total") or 0), int(result.get("cache_total") or 0))
            if not any(totals):
                read = cached = written = 0
            else:
                if self.seen_tokens is not None:
                    read, cached = run_tokens(totals, tuple(self.seen_tokens))
                self.seen_tokens = list(totals)
                # with nothing seen yet, what the RESULT says of the process is this turn's: it has just started
                output = int(result.get("output_total") or 0)
                if self.seen_output is not None:
                    written = run_tokens((output,), (self.seen_output,))[0]
                self.seen_output = output
            read += cached
        self.read_tokens += read
        self.cache_tokens += cached
        total = float(result.get("cost_total_usd") or 0.0)
        cost = 0.0
        if self.engine == "claude" and total:
            # likewise the whole session's: ``cost_usd`` is only right for the first turn of a process
            cost = (float(result.get("cost_usd") or 0.0) if self.seen_cost_usd is None
                    else run_cost(total, self.seen_cost_usd))
            self.seen_cost_usd = total
        self.cost_usd += cost
        who = opener if opener in OPENERS else "otros"
        self.spent.setdefault(who, Spent()).add(
            Spent(turns=1, cost_usd=cost, input_tokens=read, cache_tokens=cached, output_tokens=written))


class Conversation(BaseModel):
    id: str
    title: str = ""
    created: float = Field(default_factory=time.time)
    updated: float = Field(default_factory=time.time)
    stretches: list[Stretch] = Field(default_factory=list)
    #: messages the person wrote
    messages: int = 0
    context_tokens: int = 0
    context_window: int = 0
    #: summary the last Maestro left for whoever continues, and who wrote it
    handoff: str = ""
    handoff_from: str = ""

    @property
    def current(self) -> Stretch | None:
        return self.stretches[-1] if self.stretches else None

    def label(self) -> str:
        return self.current.label() if self.current else ""

    def shown_title(self) -> str:
        return self.title or "(sin mensajes todavía)"

    def measured_line(self) -> str:
        """What this conversation's Maestro has done and reads, in one line for ``orq status``; "" with no turns."""
        turns = sum(s.turns for s in self.stretches)
        if not turns:
            return ""
        notices = sum(s.notice_turns for s in self.stretches)
        parts = [f"Maestro: {turns} turno{'' if turns == 1 else 's'} ({notices} por avisos)"]
        engine = self.current.engine if self.current else ""
        if self.context_tokens and engine not in NO_PER_CALL:
            apart = " (sin contar la caché)" if engine == "agy" else ""
            parts.append(f"lee {round(self.context_tokens / 1000)} k por llamada{apart}")
        cost = sum(s.cost_usd for s in self.stretches)
        if cost >= 0.005:
            parts.append(_usd(cost))
        return f"{', '.join(parts)}; {self._shared_out()}"

    def _shared_out(self) -> str:
        """The use by who opened the turns, and how many turns say nothing of it (measured by an earlier version)."""
        out, measured = [], 0
        for key, name in OPENERS.items():
            use = Spent()
            for stretch in self.stretches:
                use.add(stretch.spent.get(key) or Spent())
            if not use.turns:
                continue
            measured += use.turns
            cost = f"{_usd(use.cost_usd)}, " if use.cost_usd >= 0.005 else ""
            out.append(f"{name} ({use.turns}): {cost}entrada {_count(use.input_tokens)} "
                       f"({_count(use.cache_tokens)} de caché), salida {_count(use.output_tokens)}")
        missing = sum(s.turns for s in self.stretches) - measured
        if not measured:
            return "por quién abrió el turno: sin medir"
        if missing > 0:
            out.append(f"{missing} turno{'' if missing == 1 else 's'} sin medir")
        return "por quién abrió el turno: " + " · ".join(out)


def _usd(value: float) -> str:
    return f"{value:.2f}".replace(".", ",") + " USD"


def _count(tokens: int) -> str:
    """Tokens, short: ``850``, ``12 k``, ``3,4 M``."""
    if tokens < 1000:
        return str(tokens)
    if tokens < 999_500:
        return f"{round(tokens / 1000)} k"
    return f"{tokens / 1_000_000:.1f}".replace(".", ",") + " M"


class ConversationStore:
    def __init__(self, directory: Path) -> None:
        self.dir = directory
        directory.mkdir(parents=True, exist_ok=True)

    # -- files -----------------------------------------------------------

    def _path(self, conversation_id: str) -> Path:
        if not _ID.match(conversation_id):
            raise MailboxError(f"identificador de conversación no válido: {conversation_id!r}")
        return self.dir / f"{conversation_id}.json"

    def transcript_path(self, conversation_id: str) -> Path:
        return self._path(conversation_id).with_suffix(".jsonl")

    def ids(self) -> list[str]:
        found = [p.stem for p in self.dir.glob("C-*.json") if _ID.match(p.stem)]
        return sorted(found, key=lambda item: int(_ID.match(item).group(1)))  # type: ignore[union-attr]

    def save(self, conversation: Conversation) -> Conversation:
        conversation.updated = time.time()
        atomic_write_text(self._path(conversation.id), conversation.model_dump_json(indent=2))
        return conversation

    def get(self, conversation_id: str) -> Conversation:
        path = self._path(conversation_id.upper())
        if not path.exists():
            raise MailboxError(f"no existe la conversación {conversation_id}")
        return Conversation.model_validate_json(path.read_text(encoding="utf-8"))

    def list(self) -> list[Conversation]:
        """Every conversation of the project, the most recently used first."""
        out = []
        for conversation_id in self.ids():
            try:
                out.append(self.get(conversation_id))
            except Exception:
                continue        # one unreadable file must not hide the rest
        out.sort(key=lambda c: c.updated, reverse=True)
        return out

    def new(self, engine: str, model: str, effort: str | None) -> Conversation:
        highest = max((int(_ID.match(i).group(1)) for i in self.ids()), default=0)  # type: ignore[union-attr]
        conversation = Conversation(id=f"C-{highest + 1:03d}", stretches=[Stretch(engine=engine, model=model, effort=effort)])
        return self.save(conversation)

    # -- which one is open -----------------------------------------------

    def current(self) -> Conversation | None:
        try:
            return self.get((self.dir / "actual").read_text(encoding="utf-8").strip())
        except (OSError, MailboxError, ValueError):
            return None

    def set_current(self, conversation_id: str) -> None:
        atomic_write_text(self.dir / "actual", conversation_id)

    # -- what was said ---------------------------------------------------

    def append(self, conversation_id: str, ev: Ev) -> None:
        if ev.kind not in KEPT:
            return
        try:
            with self.transcript_path(conversation_id).open("a", encoding="utf-8") as fh:
                fh.write(ev.to_json() + "\n")
        except OSError:
            pass        # a transcript that cannot be written must not stop the conversation

    def mark(self, conversation_id: str, text: str, **data: object) -> None:
        """A line of orq's own in the transcript: who took over, when the context was cleared."""
        try:
            with self.transcript_path(conversation_id).open("a", encoding="utf-8") as fh:
                fh.write(Ev(E.STATUS, text, {"orq": True, **data}, agent_id="orq").to_json() + "\n")
        except OSError:
            pass

    def events(self, conversation_id: str, limit: int | None = None) -> list[Ev]:
        """The transcript as events, oldest first; with ``limit``, only the last ones."""
        path = self.transcript_path(conversation_id)
        try:
            size = path.stat().st_size
            with path.open("rb") as fh:
                if limit is not None and size > 800_000:
                    fh.seek(size - 800_000)
                    fh.readline()       # the first line after a seek is half a line
                raw = fh.read().decode("utf-8", errors="replace")
        except OSError:
            return []
        out = [ev for ev in map(_event, raw.splitlines()) if ev is not None]
        return out[-limit:] if limit else out

    def read_from(self, conversation_id: str, offset: int, feed: Callable[[Ev], None]) -> int:
        """Hand ``feed`` the events of the complete lines from byte ``offset`` on, one at a time, and return where
        the next read starts: a transcript only grows, so whoever follows it reads each line once. A line still
        being written is left for the next read."""
        with self.transcript_path(conversation_id).open("rb") as fh:
            fh.seek(offset)
            for line in fh:
                if not line.endswith(b"\n"):
                    break
                offset += len(line)
                ev = _event(line.decode("utf-8", errors="replace"))
                if ev is not None:
                    feed(ev)
        return offset

    def text(self, conversation_id: str, *, chars: int | None = None, tools: bool = True) -> str:
        """The transcript as plain text. With ``chars``, the most recent part that fits, whole messages only."""
        lines = []
        summarising = False
        for ev in self.events(conversation_id):
            # The request for a handover summary and its answer are orq's plumbing, not dialogue:
            # the summary travels on its own, and repeating it here would hand it over twice.
            if ev.kind == E.USER:
                summarising = ev.data.get("internal") in ("relevo", "compactar")
            elif ev.kind == E.STATUS:
                summarising = False
            elif summarising:
                continue
            line = spoken(ev, tools=tools)
            if line:
                lines.append(line)
        if chars is None:
            return "\n".join(lines)
        kept: list[str] = []
        used = 0
        for line in reversed(lines):
            if used + len(line) > chars:
                if not kept:
                    kept.append("…" + line[-(chars - 1):])      # one message longer than the budget: its end
                break
            kept.append(line)
            used += len(line) + 1
        return "\n".join(reversed(kept))


def _event(line: str) -> Ev | None:
    """One line of a transcript as an event, or ``None`` when it is not one."""
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    return Ev(obj.get("kind") or "", obj.get("summary") or "", obj.get("data") or {},
              agent_id=obj.get("agent_id") or "", ts=float(obj.get("ts") or 0))


def spoken(ev: Ev, tools: bool = True) -> str:
    """One transcript event as a line of dialogue, or ``""`` when it says nothing."""
    data = ev.data
    if ev.kind == E.USER:
        if data.get("internal") in ("relevo", "compactar"):
            return ""
        who = "orq" if data.get("internal") else "persona"
        return f"{who}: {str(data.get('text') or '').strip()}"
    if ev.kind == E.TEXT:
        return f"maestro: {str(data.get('text') or '').strip()}"
    if ev.kind == E.TOOL_START and tools and data.get("shell"):
        command = str((data.get("input") or {}).get("command") or (data.get("input") or {}).get("CommandLine") or ev.summary)
        # Only what the Maestro did through orq is part of the story: the rest is reading.
        return f"(maestro ejecutó: {shorten(command, 300)})" if "orq " in command else ""
    if ev.kind == E.STATUS and data.get("orq"):
        return f"— {ev.summary} —"
    return ""


def adopt_legacy(store: ConversationStore, session: dict, event_log: Path) -> Conversation | None:
    """Turn what an older orq remembered (one session id per Maestro) into conversations.

    Runs once, when the project has no conversations yet. Returns the one that was open.
    """
    if store.ids():
        return None
    last = session.get("maestro") or {}
    sessions = dict(session.get("maestro_sessions") or {})
    if last.get("label") and last.get("session_id"):
        sessions.setdefault(last["label"], last["session_id"])
    if not sessions:
        return None
    said = _legacy_events(event_log)
    opened = None
    # The one that was open goes last, so it is the most recent in the list.
    for label in sorted(sessions, key=lambda item: item == last.get("label")):
        engine, _, rest = label.partition(":")
        model, _, effort = rest.rpartition("@") if "@" in rest else (rest, "", "")
        if not engine or not model:
            continue
        conversation = store.new(engine, model, effort or None)
        conversation.stretches[-1].session_id = sessions[label]
        mine = said.get(label, [])
        for ev in mine:
            store.append(conversation.id, ev)
        first = next((e for e in mine if e.kind == E.USER), None)
        conversation.title = shorten(first.data.get("text", ""), 60) if first else f"Conversación con {label}"
        conversation.messages = sum(1 for e in mine if e.kind == E.USER)
        store.save(conversation)
        if label == last.get("label"):
            opened = conversation
    if opened is not None:
        store.set_current(opened.id)
    return opened


def _legacy_events(event_log: Path, tail_bytes: int = 2_000_000) -> dict[str, list[Ev]]:
    """What each Maestro's last conversation said, read from the general event log of an older orq."""
    try:
        size = event_log.stat().st_size
        with event_log.open("rb") as fh:
            fh.seek(max(0, size - tail_bytes))
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return {}
    out: dict[str, list[Ev]] = {}
    current: str | None = None
    for line in raw.splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        data = obj.get("data") or {}
        if data.get("maestro_label"):
            current = data["maestro_label"]
            if not data.get("resumed"):
                out[current] = []           # a new conversation started here: the one before is gone
            continue
        if current is None or obj.get("agent_id") != "maestro" or obj.get("parent") or obj.get("kind") not in KEPT:
            continue
        out.setdefault(current, []).append(
            Ev(obj["kind"], obj.get("summary") or "", data, agent_id="maestro", ts=float(obj.get("ts") or 0)))
    return out
