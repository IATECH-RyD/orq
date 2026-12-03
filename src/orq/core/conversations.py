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
from pathlib import Path

from pydantic import BaseModel, Field

from . import events as E
from .events import Ev, shorten
from .mailbox import MailboxError, atomic_write_text

#: what is worth keeping of a conversation: what was said and what the Maestro did
KEPT = (E.USER, E.TEXT, E.TOOL_START, E.RESULT)

_ID = re.compile(r"^C-(\d+)$")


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

    def label(self) -> str:
        return f"{self.engine}:{self.model}" + (f"@{self.effort}" if self.effort else "")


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
        out = []
        for line in raw.splitlines():
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            out.append(Ev(obj.get("kind") or "", obj.get("summary") or "", obj.get("data") or {},
                          agent_id=obj.get("agent_id") or "", ts=float(obj.get("ts") or 0)))
        return out[-limit:] if limit else out

    def text(self, conversation_id: str, *, chars: int | None = None, tools: bool = True) -> str:
        """The transcript as plain text. With ``chars``, the most recent part that fits, whole messages only."""
        lines = []
        summarising = False
        for ev in self.events(conversation_id):
            # The request for a handover summary and its answer are orq's plumbing, not dialogue:
            # the summary travels on its own, and repeating it here would hand it over twice.
            if ev.kind == E.USER:
                summarising = ev.data.get("internal") == "relevo"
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


def spoken(ev: Ev, tools: bool = True) -> str:
    """One transcript event as a line of dialogue, or ``""`` when it says nothing."""
    data = ev.data
    if ev.kind == E.USER:
        if data.get("internal") == "relevo":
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
