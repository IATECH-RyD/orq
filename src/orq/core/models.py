"""Tickets, runs and decisions: the durable records kept in the mailbox."""

from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .labs import lab_of

Engine = Literal["claude", "agy", "codex", "ollama"]

Kind = Literal["implement", "spec_review", "audit_only", "validate_only", "research", "spike", "asset", "validator"]

#: why a ticket was cancelled (``orq ticket cancel --reason``); only "calidad" counts against its author
CANCEL_REASONS = ("calidad", "alcance", "proceso", "duplicado")

#: kinds that never write to the project
READ_ONLY_KINDS = frozenset({"spec_review", "audit_only", "research", "asset"})

DRAFT = "DRAFT"
QUEUED = "QUEUED"
PREPARING = "PREPARING"
AUTHORING = "AUTHORING"
GATE = "GATE"
REVIEW = "REVIEW"
REWORK = "REWORK"
AWAITING_HUMAN = "AWAITING_HUMAN"
MERGING = "MERGING"
DONE = "DONE"
PAUSED_QUOTA = "PAUSED_QUOTA"
WAITING_LOCK = "WAITING_LOCK"
INTERRUPTED = "INTERRUPTED"
ESCALATED = "ESCALATED"
FAILED = "FAILED"
CANCELLED = "CANCELLED"

ACTIVE_STATES = frozenset({PREPARING, AUTHORING, GATE, REVIEW, REWORK, MERGING})
TERMINAL_STATES = frozenset({DONE, FAILED, CANCELLED})

_ANY_ACTIVE = {PAUSED_QUOTA, WAITING_LOCK, INTERRUPTED, FAILED, CANCELLED}

#: how every history line of «orq ticket compuertas» starts (core/compuertas.py): the evaluation of models and the
#: rescue of explored tickets skip those lines, which are no turn and no correction of its author
GATES_AGAIN_NOTE = "Repetir compuertas"

#: allowed moves; anything else is a programming error or a corrupted ticket
TRANSITIONS: dict[str, set[str]] = {
    DRAFT: {QUEUED, CANCELLED},
    # GATE: «orq ticket compuertas» (core/compuertas.py) starts at its gates, on the branch as it is, without its author
    QUEUED: {PREPARING, AUTHORING, GATE, REVIEW, PAUSED_QUOTA, WAITING_LOCK, CANCELLED, FAILED},
    PREPARING: {AUTHORING, REVIEW} | _ANY_ACTIVE,
    AUTHORING: {GATE, REVIEW, AWAITING_HUMAN, DONE, ESCALATED} | _ANY_ACTIVE,   # ESCALATED: it asks for a permission
    GATE: {REVIEW, REWORK, AWAITING_HUMAN, ESCALATED} | _ANY_ACTIVE,
    REVIEW: {AWAITING_HUMAN, REWORK, ESCALATED, DONE, QUEUED} | _ANY_ACTIVE,
    REWORK: {AUTHORING, ESCALATED, QUEUED} | _ANY_ACTIVE,         # QUEUED: an explored ticket is rescued
    AWAITING_HUMAN: {MERGING, REWORK, DONE, CANCELLED, QUEUED},
    ESCALATED: {REWORK, AWAITING_HUMAN, DONE, CANCELLED, QUEUED},
    MERGING: {DONE, AWAITING_HUMAN, FAILED},
    PAUSED_QUOTA: {QUEUED, AUTHORING, REVIEW, CANCELLED},
    WAITING_LOCK: {QUEUED, CANCELLED},
    INTERRUPTED: {QUEUED, CANCELLED, FAILED, REVIEW},
    FAILED: {QUEUED, CANCELLED},
    DONE: set(),
    CANCELLED: set(),
}

STATE_LABEL = {
    DRAFT: "BORRADOR",
    QUEUED: "EN COLA",
    PREPARING: "PREPARANDO",
    AUTHORING: "AUTOR",
    GATE: "COMPUERTAS",
    REVIEW: "REVISION",
    REWORK: "CORRECCION",
    AWAITING_HUMAN: "TE ESPERA",
    MERGING: "INTEGRANDO",
    DONE: "HECHO",
    PAUSED_QUOTA: "PAUSA CUOTA",
    WAITING_LOCK: "ESPERA CERROJO",
    INTERRUPTED: "INTERRUMPIDO",
    ESCALATED: "ESCALADO",
    FAILED: "FALLO",
    CANCELLED: "CANCELADO",
}


class AgentReq(BaseModel):
    """Who should do a piece of work: CLI, model, effort and limits."""

    engine: Engine = "claude"
    model: str
    effort: str | None = None
    role: str = "agente"
    #: name of an agent definition the CLI already knows (``--agent``)
    native_agent: str | None = None
    max_turns: int | None = None
    max_budget_usd: float | None = None
    timeout_min: float = 120

    @property
    def lab(self) -> str:
        return lab_of(self.model)

    def label(self) -> str:
        return f"{self.engine}:{self.model}" + (f"@{self.effort}" if self.effort else "")


class AssetSpec(BaseModel):
    """What an asset ticket asks ComfyUI for. orq picks the workflow; the Maestro only describes the result."""

    #: concept (images to choose from), texture (tileable material with its maps), trim (strip that repeats
    #: along its length: skirting, cornice), prop (3D object for the engine)
    type: Literal["concept", "texture", "trim", "decal", "prop"]
    #: base file name, following the project's naming rules (SM_..., T_...)
    name: str
    prompt: str = ""
    #: what the texture must not have, besides what orq already excludes
    negative: str = ""
    #: image to build a prop from (a chosen concept); without it, a concept is generated first
    image: str | None = None
    variants: int = 3
    #: texture size in pixels for textures and for a prop's maps
    size: int = 1024
    #: triangle budget of a prop
    faces: int = 4000
    #: height to scale a prop to, in metres
    height_m: float | None = None
    #: colour grading: "frio" (cold and muted) or "apagado" (muted)
    grade: str | None = None
    #: keep the metallic map the 3D model estimates (it is wrong on stone and wood)
    metal: bool = False
    #: mean linear luminance a material is set to, and the darkest its joints may be (black characters must read on it)
    luminance: float | None = None
    floor: float | None = None
    #: also deliver a texture at twice the size, enlarged without breaking the tiling
    upscale: bool = False
    #: how a prop's UVs are cut: "pec" (fast) or "adaptive" (fewer, larger islands, slower)
    segmenter: str = "pec"
    #: keep bright spots the generator baked into a prop's colour
    keep_highlights: bool = False
    #: texture: lay the stone out by rule (courses, light joints) with a surface SDXL draws (ashlar, ashlar-alt, slab)
    layout: Literal["ashlar", "ashlar-alt", "slab", "plinth", "plaster"] | None = None
    #: decal: a stain that runs downwards (water runoff, soot drips)
    vertical: bool = False
    #: prop: triangles of the mesh that reaches the project; a retry gives the generator more but keeps this
    budget: int | None = None
    #: rebuild the prop's mesh in Blender with few UV islands and bake the maps onto it
    rebake: bool = True
    #: how many times to generate again, with another seed, when the reviewer rejects it
    retries: int = 1
    seed: int = 7

    @property
    def source_ticket(self) -> str | None:
        """The ticket whose chosen concept a prop is built from (``--image ticket:T-001``)."""
        if self.image and self.image.lower().startswith("ticket:"):
            return self.image.split(":", 1)[1].strip().upper()
        return None

    @property
    def generator(self) -> str:
        """Model that makes it, for the cross-lab review rule."""
        return {"concept": "z-image-turbo", "texture": "sdxl-base-1.0", "trim": "sdxl-base-1.0", "decal": "sdxl-base-1.0",
                "prop": "trellis-2"}[self.type]


class ReviewReq(AgentReq):
    mode: Literal["blind_audit", "spec_review", "adversarial_validate"] = "blind_audit"
    role: str = "revisor"


class Scope(BaseModel):
    branch: str | None = None
    allowed_write_globs: list[str] = Field(default_factory=list)
    forbidden_paths: list[str] = Field(default_factory=list)


class RunRecord(BaseModel):
    agent_id: str
    role: str
    engine: str
    model: str
    effort: str | None = None
    session_id: str | None = None
    started: float = Field(default_factory=time.time)
    ended: float | None = None
    exit_code: int | None = None
    ok: bool | None = None
    turns: int = 0
    #: what this run cost (since orq 0.2: Claude's session total minus what the session had cost before)
    cost_usd: float = 0.0
    #: the session total the CLI reported, kept to audit ``cost_usd``; 0 for engines without one
    cost_total_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    #: the conversation's totals the CLI reported (agy counts the whole conversation, so ``tokens_in`` and
    #: ``tokens_out`` are these minus the previous run's); 0 for runs written before orq 0.7.1 or by other engines
    tokens_total_in: int = 0
    tokens_total_out: int = 0
    #: of what it read, how much came from the cache (Claude counts it inside ``tokens_in``; agy does not), and
    #: what it spent thinking; with agy's conversation totals next to them. 0 before orq 0.7.1
    cache_read_tokens: int = 0
    thinking_tokens: int = 0
    tokens_total_cache: int = 0
    tokens_total_thinking: int = 0
    #: the ticket's round when the run started (0 is the first delivery); None before orq 0.7.1
    round: int | None = None
    #: estimated size of what orq handed the agent: its brief plus the files it was told to read
    brief_tokens: int = 0
    #: what the run's last model call read, cache included: the context its session had when it ended. Claude and
    #: agy report it; 0 when the engine does not (codex) or the run is older than this field. ``[limits] fresh_correction_at``
    context_tokens: int = 0
    #: an author's correction that started in a clean session with a handoff instead of resuming its conversation,
    #: because that conversation had grown past ``[limits] fresh_correction_at`` (core/scheduler.py)
    fresh: bool = False
    #: seconds of it spent in the queue of a lock (``orq lock reserve --wait``), which do not count against its time
    lock_wait_s: float = 0.0
    note: str = ""


class HistoryItem(BaseModel):
    ts: float = Field(default_factory=time.time)
    state: str
    by: str = "orq"
    note: str = ""
    #: a remark added to the history that is neither a move nor something that happened in that state (a widened
    #: scope, ``orq ticket alcance``): whoever reads the history to know why the ticket is where it is skips it
    #: (``Ticket.events``), so it never hides the escalation or the failed gate before it
    aside: bool = False


#: why a ticket does not move on (``Wait.kind``) and how it is said: a seat for one more agent, the graphics card,
#: quota, room on the disk, a named lock, its turn in a batch of integrations, another ticket (``--despues-de``)
WAIT_WORDS = {"seat": "espera plaza", "card": "espera la tarjeta gráfica", "quota": "espera cuota",
              "disk": "espera sitio en disco", "lock": "espera un cerrojo", "batch": "espera su turno en el lote",
              "after": "espera a"}


def clock(ts: float) -> str:
    """``14:05`` today, ``03/12 14:05`` any other day."""
    then = time.localtime(ts)
    return time.strftime("%H:%M" if then[:3] == time.localtime()[:3] else "%d/%m %H:%M", then)


class Wait(BaseModel):
    """The one reason a ticket does not move on by itself now, and since when. Written by the scheduler
    (``Scheduler._hold``), which takes it away as soon as the ticket starts or goes on."""

    #: a key of ``WAIT_WORDS``
    kind: str
    #: the detail, in words: who has it, how many there are... For ``after``, the tickets
    why: str = ""
    since: float = Field(default_factory=time.time)
    #: a ticket at work that waits to launch one of its agents: the role of that agent (its reviewer...)
    role: str = ""

    def text(self) -> str:
        """``espera plaza desde 14:05: ya hay 2 agentes…``"""
        words, since = WAIT_WORDS.get(self.kind, "espera"), f" desde {clock(self.since)}"
        if self.kind == "after":
            return f"{words} {self.why}{since}"
        return words + (f" para lanzar {self.role}" if self.role else "") + since + (f": {self.why}" if self.why else "")


class Ticket(BaseModel):
    id: str
    kind: Kind = "research"
    title: str
    brief: str = ""
    state: str = QUEUED
    #: commit the work starts from (implement) or is compared against (audit)
    base: str | None = None
    #: what a read-only ticket looks at: a commit, a range ``a..b`` or a path at ``base``
    target: str | None = None
    author: AgentReq | None = None
    reviews: list[ReviewReq] = Field(default_factory=list)
    scope: Scope = Field(default_factory=Scope)
    gates: list[str] = Field(default_factory=list)
    context_files: list[str] = Field(default_factory=list)
    #: named locks the ticket holds while it runs (unity, adb, phone...): it waits until they are free
    locks: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    #: each change of the criteria after the ticket was created (orq ticket criterios): at, by, motivo
    criteria_changes: list[dict] = Field(default_factory=list)
    #: model that wrote the thing under review, when it is not ``author``
    reviewed_model: str | None = None
    #: an audit_only or spec_review created with ``--mismo-laboratorio`` (no other lab was available): it runs with
    #: the blind audit's harness but the cross-lab rule is not applied, so it is NEVER independent. It is never
    #: taken off (not even by a reassignment), never counts as an approval and never scores (core/evaluacion.py)
    same_lab_audit: bool = False
    #: a research whose agent may also search the web and open pages (``--web``), still without writing or running
    #: anything. Set only when it is created, by the person or the Maestro; on any other kind it is dropped
    web: bool = False
    max_rounds: int = 2
    #: a validator: the implement ticket whose tests it writes against the specification
    validates: str | None = None
    #: an implement ticket: the validators whose commits are already in its branch
    brought: list[str] = Field(default_factory=list)
    #: when its integration was asked for: the queue goes in that order
    merge_requested_at: float = 0.0
    #: when its card went to retro.jsonl (core/retro.py); 0 while it is open
    retro_at: float = 0.0
    #: how hard whoever created it said it was, before anyone worked on it: S, M or L (``--difficulty``). It is
    #: kept apart from the difficulty orq measures, never used in its place: core/evaluacion.py compares them
    difficulty: Literal["S", "M", "L"] | None = None
    #: the model of the Maestro that created it (``motor:modelo@esfuerzo``), when orq launched that Maestro
    created_by_model: str | None = None
    #: closed tickets whose delivered work this one corrects (``--fixes``): the evaluation counts that work as
    #: not right after all, for its author and for whoever approved it
    fixes: list[str] = Field(default_factory=list)
    #: orq gave it to a cheaper configuration than the one asked for, by a hash of the ticket (core/exploracion.py):
    #: ``{"bucket", "from", "to"}``, ``"skipped"`` when the Maestro took it out, ``"rescued"`` when it went back
    explored: dict | None = None
    #: a second, cheaper reviewer that reviews the same delivery blind and never blocks (method v3, phase 3.2):
    #: ``{"bucket", "of": real reviewer, "reviewer": shadow}``; its verdicts go to ``shadow_verdicts``, never to
    #: ``verdicts``, so nothing that decides the ticket reads them
    shadow: dict | None = None
    shadow_verdicts: list[dict] = Field(default_factory=list)
    #: difficulty orq estimates when the ticket is created, before anyone works on it, from its context files,
    #: the paths its brief names and whether they are risky (phase 3.3): ``{"band", "points", ...}``
    prior: dict | None = None
    #: a seeded exam for a reviewer (core/examenes.py, phase 3.4): the exam's id. Graded apart, never in the table
    exam: str | None = None
    #: why it was cancelled (``orq ticket cancel --reason``): calidad (the work was not good enough), alcance
    #: (the plan changed), proceso (orq, permissions or the machine got in the way), duplicado; "" unknown
    cancel_reason: str = ""
    #: size of what was delivered, measured when it went to the person: ``{"files", "added", "deleted",
    #: "paths"}`` (core/evaluacion.py); None before orq 0.7.1 or when nothing was delivered
    diff: dict | None = None
    #: what the last gate pass proved, per gate (core/evidencia.py), for the reviewer
    evidence: list[dict] = Field(default_factory=list)
    evidence_skipped: list[str] = Field(default_factory=list)
    #: every gate of this ticket that failed and passed when run again (``retry_cmd``, core/reintento.py): gate,
    #: tests that failed, where (the ticket's gates or the integration's) and when. Kept across passes
    unstable: list[dict] = Field(default_factory=list)
    #: every time its branch clashed with the project's (core/retro.py ``clash``): a clash of text when it was put up
    #: to date or integrated, or an integration gate that passed on the branch and failed once joined. ``[]``: orq
    #: joined them and nothing clashed; None: not measured (tickets from before this field, or never joined)
    clashes: list[dict] | None = None
    #: default gates this ticket does not run (a validator that writes tests before the code)
    skip_gates: list[str] = Field(default_factory=list)
    #: what the ticket may spend in all, in dollars (0: the profile's [limits] ticket_budget_usd)
    budget_usd: float = 0.0
    #: the same in tokens read and written, for engines that report no money (agy); 0: the profile's
    budget_tokens: int = 0
    round: int = 0
    worktree: str | None = None
    delivery: str | None = None          # path of the main output file
    verdicts: list[dict] = Field(default_factory=list)
    result_summary: str = ""
    depends_on_decisions: list[str] = Field(default_factory=list)
    #: tickets that must be resolved before this one starts (``--despues-de``, core/despues.py)
    after: list[str] = Field(default_factory=list)
    #: what was already said about those that will not get there: ``T-NNN`` (the person), ``maestro:T-NNN``
    after_told: list[str] = Field(default_factory=list)
    #: of ``after``, what it still waits for, as whoever shows it found it (core/despues.annotate); never saved
    waits_on: list[str] = Field(default_factory=list, exclude=True)
    #: why it does not move on by itself now, whatever its state, and since when; None when nothing holds it. It goes
    #: away with any change of state (``__setattr__``)
    wait: Wait | None = None
    runs: list[RunRecord] = Field(default_factory=list)
    #: what an asset ticket generates
    asset: AssetSpec | None = None
    #: the person asked to take this approved work into the project's branch (orq ticket integrate)
    merge_requested: bool = False
    #: message for the single commit it becomes there; empty: the one of the branch's first commit
    merge_message: str = ""
    #: push the target branch after integrating, even if the profile says ``push = false`` (``--publicar``)
    merge_publish: bool = False
    #: the full power (core/pleno.py) the Maestro asked for this integration with, if it did: its push is written there
    merge_pleno: str | None = None
    #: the batch it was asked for in (``orq ticket integrate --todos``, core/lote.py) and its place there, from 1:
    #: the batch goes strictly one by one in that order, and stops if one does not end integrated. "" alone
    merge_batch: str = ""
    merge_batch_pos: int = 0
    #: its next pass runs only its gates, on its branch as it is, without a turn of its author nor a round
    #: (``orq ticket compuertas``, core/compuertas.py); the scheduler clears it when it takes the ticket
    gates_again: bool = False
    #: what its author has to be told (a failed gate, findings, notes) and has not reached it yet: ``{"why", "read",
    #: "at"}``, with ``read`` > 0 for a correction in a clean session (``[limits] fresh_correction_at``) and ``resume``
    #: for what goes on its conversation whatever that reads (notes after a cut). Saved before the notes are taken for
    #: good and before any wait; cleared once the message got to a session (``Scheduler._run_agent``). If orq closes, or
    #: the launch fails, in between, the next author turn still gets ``why``
    fresh_pending: dict | None = None
    #: the review it left when the reviewer about to start had no quota (``Scheduler._wait_slot``), to go on from there:
    #: ``{"commit", "base", "round", "author", "again", "gates", "verdicts", "at"}``, the commit its gates passed on,
    #: with what they were, and how many verdicts there were before that review. The next pass takes it, and only
    #: uses it if it all still holds (``Scheduler._review_void``)
    review_left: dict | None = None
    #: the commit it became, once integrated
    merged_commit: str | None = None
    #: the steps of the integration running now (or the last one), for whoever watches it:
    #: ``{"key", "label", "state": todo|run|ok|fail|skip, "start", "end", "detail"}``
    merge_steps: list[dict] = Field(default_factory=list)
    #: tip of the ticket's branch when it was handed to the person: what was reviewed, and what is integrated
    delivered_commit: str | None = None
    #: last reassignment to another engine or model (core/reassign.py): ``{"at", "from", "to", "motivo", "by"}``
    reassigned: dict | None = None
    history: list[HistoryItem] = Field(default_factory=list)
    created_by: str = "humano"
    created: float = Field(default_factory=time.time)
    updated: float = Field(default_factory=time.time)

    def __setattr__(self, name: str, value) -> None:
        # a reason to wait is of the state it was seen in: whoever moves the ticket, it does not outlive the move
        if name == "state" and value != self.state:
            super().__setattr__("wait", None)
        super().__setattr__(name, value)

    @model_validator(mode="after")
    def _same_lab_only_on_audits(self) -> "Ticket":
        """The same-lab mark means something only on an audit_only or a spec_review: on any other kind (a JSON
        written by hand, a bug) it is dropped when the ticket is read, so it never takes a ticket out of the ranking."""
        if self.same_lab_audit and self.kind not in ("audit_only", "spec_review"):
            self.same_lab_audit = False
        return self

    @model_validator(mode="after")
    def _web_only_on_research(self) -> "Ticket":
        """The web goes only to a research: never to a blind audit, nor next to tools that write or run."""
        if self.web and self.kind != "research":
            self.web = False
        return self

    @property
    def events(self) -> list[HistoryItem]:
        """The history without the remarks set aside (``HistoryItem.aside``): what happened to the ticket."""
        return [h for h in self.history if not h.aside]

    @property
    def last_note(self) -> str:
        """The note of the last thing that happened to it, "" with no history."""
        events = self.events
        return (events[-1].note or "") if events else ""

    def wait_line(self, lock_wait: str = "") -> str:
        """What holds the ticket and since when, in one line («espera plaza desde 14:05: …»); "" when nothing does.
        ``lock_wait``: its place in the queue of a lock as that queue says it now (``locks.Wait.text``), also when it
        is one of its agents that waits."""
        if self.waits_on:               # looked at now, by whoever shows it
            since = f" desde {clock(self.wait.since)}" if self.wait is not None and self.wait.kind == "after" else ""
            return f"espera a {', '.join(self.waits_on)}{since}"
        if self.wait is None:
            return lock_wait
        if lock_wait and self.wait.kind == "lock":
            return f"{lock_wait} desde {clock(self.wait.since)}" + (f": {self.wait.why}" if self.wait.why else "")
        return self.wait.text()

    def standing_line(self, lock_wait: str = "") -> str:
        """``wait_line`` or, when it is the person it waits for, what for («Listo para integrar»): what goes next to
        its state in a list."""
        return self.wait_line(lock_wait) or (str((self.waiting_for() or {}).get("label") or "")
                                             if self.state in (AWAITING_HUMAN, ESCALATED) and not self.merge_requested
                                             else "")

    def _unverified_changes(self) -> bool:
        """Whether a reviewer's last word on this round asks for changes with a blocker or a major still open and none
        of them with a citation orq could verify: it did not go back to its author, and nobody approved it."""
        from .review import blocking, round_verdicts

        final = {str(v.get("reviewer")): v for v in round_verdicts(self.verdicts, self.round)}
        for verdict in final.values():
            grave = blocking(verdict) if verdict.get("verdict") == "REQUEST_CHANGES" else []
            if grave and not any(i.get("citation") == "ok" for i in grave):
                return True
        return False

    def waiting_for(self, lock_wait: str = "", position: int = 0) -> dict | None:
        """Why the ticket waits, in plain words («Te espera» alone meant too many things), and the one action
        that moves it on: ``{"kind", "label", "action"}``; None when nothing waits. When it is held by something
        (``wait``), also ``reason`` (a key of ``WAIT_WORDS``), ``why`` and ``since``. Not for one paused by quota: its
        state says so, and whoever shows it may have another laboratory to offer (core/reassign.py); its ``wait`` has it.
        ``lock_wait`` is what the scheduler says it waits for, for a ticket that does not say it itself."""
        said = self._waiting_for(lock_wait, position)
        if said is not None and self.wait is not None and said["kind"] in ("integrating", "queued", self.wait.kind):
            said |= {"reason": self.wait.kind, "why": self.wait.why, "since": self.wait.since}
        return said

    def _waiting_for(self, lock_wait: str, position: int) -> dict | None:
        last, wait = self.last_note, self.wait
        # what the ticket itself says goes first: it knows whether it is a lock, a seat...
        held = (f"esperando {wait.why}" if wait.kind == "lock" else
                f"{WAIT_WORDS.get(wait.kind, 'espera')}: {wait.why}") if wait is not None else \
            f"esperando {lock_wait}" if lock_wait else ""
        if self.waits_on:
            return {"kind": "after", "label": "Espera a " + ", ".join(self.waits_on), "action": ""}
        if self.state == MERGING:
            return {"kind": "integrating", "label": "Integrando" + (f" ({held})" if held else ""), "action": ""}
        if wait is not None and (self.state in (QUEUED, WAITING_LOCK) or self.state in ACTIVE_STATES):
            words = WAIT_WORDS.get(wait.kind, "espera")
            words = words[0].upper() + words[1:]
            label = f"{words} {wait.why}" if wait.kind == "after" else \
                words + (f" para lanzar {wait.role}" if wait.role else "") + (f": {wait.why}" if wait.why else "")
            return {"kind": wait.kind, "label": label, "action": ""}
        if self.state == AWAITING_HUMAN:
            if self.merge_requested:
                where = f" ({position}.º)" if position > 1 else ""
                return {"kind": "queued", "label": "En cola para integrar" + where + (f", {held}" if held else ""),
                        "action": "", "position": position}
            if self.kind in ("implement", "spike", "validator") and self._unverified_changes():
                return {"kind": "unverified", "label": "El revisor pide cambios: cita sin verificar", "action": "decide"}
            if self.kind in ("implement", "spike") and self.delivered_commit:
                return {"kind": "ready", "label": "Listo para integrar", "action": "integrate"}
            return {"kind": "review", "label": "Listo para que lo revises", "action": "approve"}
        if self.state == ESCALATED:
            low = last.lower()
            if "pide permiso" in low:
                return {"kind": "permission", "label": "Parado: pide permiso", "action": "decide"}
            if "no converge" in low or "rondas de corrección" in low:
                return {"kind": "no_agreement", "label": f"Parado: sin acuerdo tras {self.round} revisiones", "action": "decide"}
            if "presupuesto" in low:
                return {"kind": "budget", "label": "Parado: presupuesto agotado", "action": "budget"}
            if "choca" in low:
                return {"kind": "conflict", "label": "Parado: choca con la rama del proyecto", "action": "decide"}
            return {"kind": "escalated", "label": "Parado: necesita que decidas", "action": "decide"}
        if self.state == FAILED and self.merged_commit:
            return {"kind": "closing_failed", "label": "Integrado, falló el cierre", "action": "integrate"}
        return None

    def state_label(self) -> str:
        if self.state == AWAITING_HUMAN and self.merge_requested:
            return "POR INTEGRAR"           # asked for: it waits for its turn or a lock, not for the person
        return STATE_LABEL.get(self.state, self.state)

    def labs_line(self) -> str:
        """``[A] > [G]``: author lab, then reviewer labs."""
        from .labs import badge

        parts = []
        if self.author:
            parts.append(badge(self.author.lab))
        elif self.reviewed_model:
            parts.append(badge(lab_of(self.reviewed_model)))
        if self.reviews:
            parts.append(" ".join(badge(r.lab) for r in self.reviews))
        return " > ".join(parts)


class Decision(BaseModel):
    """A question for the user, with a default that is used meanwhile."""

    id: str
    question: str
    options: list[str] = Field(default_factory=list)
    recommended: str | None = None
    #: value in force until the user answers
    interim: str | None = None
    answer: str | None = None
    state: Literal["asked", "answered", "applied"] = "asked"
    asked_by: str = "maestro"
    #: "decision" (the Maestro asks), or "permiso" (an agent waits, mid-turn, for a tool it is not allowed)
    kind: str = "decision"
    tickets: list[str] = Field(default_factory=list)
    #: the artefacts the question is about (``A-NNN``, core/artefactos.py): the person reads them before answering
    artifacts: list[str] = Field(default_factory=list)
    #: a ``permiso``: what was asked, for whoever answers it (``{"tool", "input", "cwd", "ticket"}``)
    request: dict | None = None
    #: who answered: "" (the person, as always) or "maestro" (core/maestro_permits.py), and why
    answered_by: str = ""
    answer_note: str = ""
    created: float = Field(default_factory=time.time)
    updated: float = Field(default_factory=time.time)
