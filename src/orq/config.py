"""Global configuration and per-project profiles.

``orq`` works in any folder with no setup, like ``claude`` or ``agy``: without a
profile it builds one from defaults. A project can refine it with an ``orq.toml``
at its root, or with a file in orq's own registry when the repository must stay
untouched.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from . import paths
from .core import labs as lab_table
from .core.labs import lab_of

EFFORTS = ("low", "medium", "high", "xhigh", "max")
#: the CLIs orq can drive; "ollama" is a local model run through Claude Code
ENGINES = ("claude", "agy", "codex", "ollama")
#: the engines with a usage window orq watches (ollama runs here, without one), and how the person knows them
QUOTA_ENGINES = ("claude", "agy", "codex")
ENGINE_LABEL = {"claude": "Claude Code", "agy": "Antigravity (Gemini, y Claude/GPT por agy)", "codex": "Codex"}
#: what may be chosen for one session (from the phone): agents at a time per lab, and the share of a quota
AGENTS_PER_LAB_RANGE = (1, 8)
STOP_AT_RANGE = (0.50, 1.00)
#: a ticket's default budget is the profile's times this, by its difficulty (core/presupuesto.py)
BUDGET_FACTOR = {"S": 1.0, "M": 2.0, "L": 3.0}
#: the most the Maestro may raise a ticket's budget to, in times that default budget
MAESTRO_BUDGET_MAX = 3.0

DEFAULT_NEVER_READ = [
    "**/.env*",
    "**/*.keystore",
    "**/*.jks",
    "**/*.pem",
    "**/*.p12",
    "**/*.ulf",
    "**/credentials*.json",
]


class MaestroSpec(BaseModel):
    """Which CLI, model and effort to use. Written as ``claude:fable@high``."""

    engine: Literal["claude", "agy", "codex", "ollama"]
    model: str
    effort: str | None = None

    @classmethod
    def parse(cls, text: str) -> "MaestroSpec | None":
        text = text.strip()
        if not text or text.lower() in {"none", "ninguno", "no"}:
            return None
        if ":" not in text:
            raise ValueError(f"se esperaba motor:modelo[@esfuerzo], no {text!r}")
        engine, rest = text.split(":", 1)
        engine = engine.strip().lower()
        if engine not in ENGINES:
            raise ValueError(f"motor desconocido {engine!r}: usa {', '.join(ENGINES)}")
        model, _, effort = rest.partition("@")
        effort = effort.strip().lower() or None
        if effort and effort not in EFFORTS:
            raise ValueError(f"esfuerzo desconocido {effort!r}: usa uno de {', '.join(EFFORTS)}")
        if not model.strip():
            raise ValueError("falta el modelo")
        return cls(engine=engine, model=model.strip(), effort=effort)

    @property
    def lab(self) -> str:
        return lab_of(self.model)

    def label(self) -> str:
        return f"{self.engine}:{self.model}" + (f"@{self.effort}" if self.effort else "")

    def short(self) -> str:
        return f"{self.model} {self.effort}" if self.effort else self.model


class GateSpec(BaseModel):
    #: shell command, run in the worktree; {wt}, {root} and {base} (the ticket's starting commit) are replaced
    cmd: str
    #: orq cuts the gate here: several times what it takes on a loaded machine
    timeout_min: float = 60
    ok_exit: list[int] = Field(default_factory=lambda: [0])
    needs: list[str] = Field(default_factory=list)
    #: what orq runs once, with no model, when ``cmd`` fails (not when its time ran out): a whole command that
    #: repeats what failed, with {wt}, {root} and {base} as ``cmd``. If it passes, the gate counts as passed and is
    #: written down as unstable (core/reintento.py); empty: no retry. Changing it is the person's call
    #: (core/perfil.py): one that checks nothing would empty the gate
    retry_cmd: str = ""
    #: run on every implement ticket without being named (``--gate``)
    default: bool = False
    #: only when the change touches one of these globs (``**/*.cs``, ``tools/**``); empty: always
    when: list[str] = Field(default_factory=list)
    #: locks this gate takes while it runs, and only if it runs (``["unity"]`` for one that opens the Editor):
    #: an integration that does not run it never holds them (otherwise a ticket that only changes a document
    #: keeps the CI waiting for ``unity`` while it integrates)
    locks: list[str] = Field(default_factory=list)
    #: whether a pass of this gate may stand for another run on exactly the same content (``[integrate]
    #: reuse_gates``, core/reuso.py). Unset: yes, unless it declares ``locks`` or ``needs`` (a gate that needs Unity
    #: or a device depends on something outside the tree, which the same tree does not make the same)
    reusable: bool | None = None
    #: whether it counts for ``[limits] max_heavy_gates``. Unset: what it usually takes says it (core/compuertas.py
    #: ``heavy``); say it for one that only runs when integrating, whose time is not measured
    heavy: bool | None = None

    def may_reuse(self) -> bool:
        return self.reusable if self.reusable is not None else not (self.locks or self.needs)


#: ``[maestro] compact_tokens`` where the profile names none of the three keys that compact. Compacting costs one read
#: of the context, the summary, and writing to the cache what the session starts again with (at twice the input);
#: from here down to 30-50 k that is paid back in some 10-20 calls (core/rsi.py has the tariff). Lower, a session that
#: starts by reading a lot would be compacted again and again
COMPACT_TOKENS = 120_000
#: ``[limits] context_warn_tokens`` with that default on: past it, the Maestro should have been compacted and was not
WARN_TOKENS_COMPACTING = 150_000
#: ``[maestro] notice_max_wait_min``
NOTICE_MAX_WAIT_MIN = 120


class Limits(BaseModel):
    max_agents_per_lab: int = 2
    #: local models share one graphics card: more than one at a time only makes each slower
    max_local_agents: int = 1
    stall_minutes: float = 10
    warn_at: float = 0.70
    stop_at: float = 0.85
    #: the same per engine (claude, agy, codex...), for one whose window may be spent to the end; 1.0 = no limit
    stop_at_engine: dict[str, float] = Field(default_factory=dict)

    #: work cut or held for quota (tickets, and the Maestro's turn) goes on by itself when the window resets
    resume_after_quota: bool = True

    def stop_for(self, engine: str) -> float:
        """Share of its usage window at which an engine stops getting new work, as the profile says it.
        What orq obeys is ``Profile.stop_for``: the session may have chosen another."""
        return self.stop_at_engine.get(engine, self.stop_at)
    #: share of the Maestro's context window at which orq says so
    context_warn_at: float = 0.70
    #: share at which orq hands the conversation over to a clean session, where the CLI will not do it itself
    context_compact_at: float = 0.85
    #: the same warning by size, for models whose window is so large that a share says little; 0 turns it off. A profile
    #: that names neither this nor how to compact gets ``WARN_TOKENS_COMPACTING``
    context_warn_tokens: int = 200_000
    #: what one ticket may spend before the person decides whether it goes on: dollars and tokens; 0: no limit
    ticket_budget_usd: float = 0.0
    ticket_budget_tokens: int = 0
    #: those two are a ticket of difficulty S; one of M or L gets them times its factor (the declared difficulty,
    #: or orq's prior). ``{ S = 1, M = 2, L = 3 }``; what the profile leaves out keeps its default
    budget_factor: dict[str, float] = Field(default_factory=lambda: dict(BUDGET_FACTOR))
    #: the Maestro may raise a ticket's budget up to this many times its default; above that, the person
    maestro_budget_max: float = MAESTRO_BUDGET_MAX
    #: the window of models whose CLI does not say it (agy reports none): model id or its start -> tokens.
    #: ``{ "gemini-4-neon" = 1000000 }``
    context_windows: dict[str, int] = Field(default_factory=dict)
    #: where no window is known, the Maestro is handed over to a clean session at this many tokens read per
    #: call, so a Gemini Maestro is protected as a Claude one is; 0 turns it off
    context_compact_tokens: int = 500_000
    #: an author's correction (a gate that failed, a reviewer's findings, notes after it delivered) starts in a clean
    #: session with its brief and a handoff, instead of resuming its conversation, when the last call of its last run
    #: read more than this many tokens (``RunRecord.context_tokens``); 0 = never (every correction resumes)
    fresh_correction_at: int = 0
    #: the minutes an agent spends in the queue of a lock (``orq lock reserve --wait``) do not count against the time
    #: of its turn, up to these in all; past them the turn ends and its ticket goes back to the queue. 0 = the
    #: fixed top (core/runner.py ``LOCK_WAIT_FIXED_MIN``): no turn is without end
    lock_wait_max_min: float = Field(default=240, ge=0)
    #: an agent that makes the same call this many times in a row is marked everywhere and the Maestro is told once;
    #: at ``loop_cut_at`` orq ends its turn and resumes its session with a message that says so, and the second time
    #: in the same ticket it stops for the person (core/scheduler.py). 0 turns each one off
    loop_warn_at: int = 5
    loop_cut_at: int = 12
    #: after a gate fails, the ones left are run too, so that the author gets every failure at once, when they take no
    #: locks, have no ``needs`` and their ``timeout_min`` is not above these minutes; 0 = stop at the first failure
    gate_after_fail_max_min: float = Field(default=10, ge=0)
    #: heavy gates running at once on the computer, counting those of every session and project (core/compuertas.py);
    #: each project obeys its own number. 0 = no limit
    max_heavy_gates: int = Field(default=2, ge=0)
    #: a gate is heavy when it usually takes more than these minutes, unless its ``heavy`` says otherwise; 0 = only
    #: those that say it
    heavy_gate_min: float = Field(default=2, ge=0, allow_inf_nan=False)
    #: the processes of a gate run below the normal priority of the system, for the computer to stay usable
    gate_low_priority: bool = True

    #: the minutes a turn of an agent may take, for the agents of a new ticket (``--timeout-min`` wins); a ticket
    #: already created is changed with ``orq ticket tiempo``
    turn_timeout_min: float = Field(default=120, gt=0, allow_inf_nan=False)

    @field_validator("loop_warn_at", "loop_cut_at")
    @classmethod
    def _repeats_or_off(cls, value: int, info) -> int:
        if value < 0 or value == 1:
            raise ValueError(f"{info.field_name}: {value} no vale; son llamadas idénticas seguidas (2 o más), o 0 para "
                             "apagarlo")
        return value

    @model_validator(mode="after")
    def _warn_before_cut(self) -> "Limits":
        if self.loop_cut_at and self.loop_warn_at >= self.loop_cut_at:
            raise ValueError(f"loop_cut_at ({self.loop_cut_at}) tiene que ser mayor que loop_warn_at "
                             f"({self.loop_warn_at}): primero se avisa y luego se corta; 0 apaga cualquiera de los dos")
        return self

    @field_validator("fresh_correction_at")
    @classmethod
    def _tokens_or_off(cls, value: int) -> int:
        if value < 0:
            raise ValueError(f"fresh_correction_at: {value} no vale; son tokens de contexto por llamada (por ejemplo "
                             "200000, por encima de lo que lee una sesión nueva), o 0 para no usarlo nunca")
        return value

    @field_validator("budget_factor")
    @classmethod
    def _whole_factors(cls, value: dict[str, float]) -> dict[str, float]:
        given = {str(k).strip().upper(): float(v) for k, v in (value or {}).items()}
        bad = [k for k, v in given.items() if k not in BUDGET_FACTOR or v <= 0]
        if bad:
            raise ValueError(f"budget_factor: {', '.join(bad)} no vale (S, M o L, cada uno mayor que 0)")
        return {**BUDGET_FACTOR, **given}

    def window_for(self, model: str) -> int:
        """The declared window of a model: the longest key that is the model id or its start."""
        best = ""
        for key in self.context_windows:
            if (model == key or model.startswith(key + "-")) and len(key) > len(best):
                best = key
        return int(self.context_windows.get(best, 0)) if best else 0


class ContextSpec(BaseModel):
    """Files each kind of agent is told to read, so the Maestro does not have to remember them.

    Paths are relative to the project. Only what a ticket's agent needs reaches it: ``always`` goes
    to everyone, the rest by what the agent does, by its role name and by the files it works on.
    An entry may be a part of a file, as in ``--context``: ``ruta#sección`` or ``ruta:10-20``. What
    cannot be given is said when a ticket is created and when it is launched, not when the profile loads.
    """

    always: list[str] = Field(default_factory=list)
    author: list[str] = Field(default_factory=list)
    reviewer: list[str] = Field(default_factory=list)
    research: list[str] = Field(default_factory=list)
    #: role name -> files
    roles: dict[str, list[str]] = Field(default_factory=dict)
    #: glob of project files -> files to read when the ticket touches them
    paths: dict[str, list[str]] = Field(default_factory=dict)
    #: documents that map the project (a table row or a heading per file): an author gets, whether or not another list
    #: names them, their introduction and what names the files of its ticket, and the rest to consult; whole when
    #: nothing does. Reviewers and research get them as the other lists say, whole (core/context.py, ``map_for``)
    maps: list[str] = Field(default_factory=list)
    #: estimated size of a brief plus its reading list above which orq warns
    warn_tokens: int = 25_000


class LocalSpec(BaseModel):
    """How local models are loaded."""

    #: context window to load them with; ``None`` leaves what the server picks (for example, 32k on a 24 GB card)
    context: int | None = None


class ComfySpec(BaseModel):
    """Where ComfyUI lives on this machine. orq starts it when there is work and stops it after."""

    #: its folder; by default ``ComfyUI`` in the home folder of whoever runs orq
    path: str = Field(default_factory=lambda: str(Path.home() / "ComfyUI"))
    port: int = 8188


class GpuSpec(BaseModel):
    """When local work (Ollama, ComfyUI) may use the graphics card."""

    #: wait while Unity, another reservation or another program is using the card
    respect: bool = True
    #: more programs (executable names) that count as using the card, besides the Unity Editor
    watch: list[str] = Field(default_factory=list)
    #: free memory a local model needs to start, in GB
    need_gb: float = 18
    #: unload local models from the card as soon as their work ends, instead of keeping them for minutes
    unload_after: bool = True


class WorktreeSpec(BaseModel):
    """What a new worktree needs besides what git tracks (see core/worktrees.py)."""

    #: folders shared with the main checkout (junctions on Windows): notes, a role's memory
    link: list[str] = Field(default_factory=list)
    #: files copied once (local settings); written ``copy`` in the profile
    copy_files: list[str] = Field(default_factory=list)
    #: folders copied once so an engine does not rebuild them (Unity's Library/PackageCache)
    seed: list[str] = Field(default_factory=list)
    #: where new work folders go (an absolute path, checked on loading: ``_worktrees_dir``); empty: in orq's state.
    #: ``[worktrees] dir`` of the global configuration gives every project a subfolder of its own there
    dir: str = ""
    #: a closed ticket whose branch has commits the project's does not loses its folder (never the branch) this many
    #: days after closing; 0: never by itself
    keep_days: int = Field(default=7, ge=0)
    #: with less free space than this on the disk of the work folders, no new one is prepared; 0: off
    min_free_gb: float = Field(default=0, ge=0)


class KitSpec(BaseModel):
    """What orq takes from the setup a project already has for other agent tools (see core/kit.py).

    ``orq adopt`` fills it after showing what it found; each switch can be turned off by hand."""

    adopted: bool = False
    #: the person said not to ask again in this project
    declined: bool = False
    #: when the person said yes, for the record
    adopted_at: str | None = None
    #: rule files (.claude/rules, .cursor/rules...) in the reading list of engines that do not load them,
    #: only those whose paths match what the agent touches
    rules: bool = True
    #: named roles (.claude/agents...) usable with ``--as``; Claude runs them as its own subagent
    roles: bool = True
    #: skills: Claude gets the Skill tool; other engines a short index to open on demand
    skills: bool = True
    #: notes and memories left between sessions, pointed to the Maestro and to research
    memories: bool = True
    #: the project's command permissions, translated for agy and Codex
    permissions: bool = True


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)


def toml_text(data: dict, header: str = "") -> str:
    """A small TOML writer for orq's own profiles: scalars and lists at the top, then one table per dict
    (nested dicts become dotted tables). Enough for what orq writes; not a general TOML library."""
    lines = [header.rstrip()] if header else []
    scalars = {k: v for k, v in data.items() if not isinstance(v, dict)}
    for k, v in scalars.items():
        lines.append(f"{k} = {_toml_value(v)}")

    def tables(prefix: str, value: dict) -> None:
        flat = {k: v for k, v in value.items() if not isinstance(v, dict)}
        if flat or not value:
            lines.append("")
            lines.append(f"[{prefix}]")
            for k, v in flat.items():
                key = k if re.match(r"^[A-Za-z0-9_-]+$", k) else json.dumps(k)
                lines.append(f"{key} = {_toml_value(v)}")
        for k, v in value.items():
            if isinstance(v, dict):
                key = k if re.match(r"^[A-Za-z0-9_-]+$", k) else json.dumps(k)
                tables(f"{prefix}.{key}", v)

    for k, v in data.items():
        if isinstance(v, dict):
            tables(k, v)
    return "\n".join(lines).strip() + "\n"


def registry_file_for(root: Path) -> Path | None:
    """The registry profile that already describes this project, if any."""
    registry = paths.registry_dir()
    root = Path(root).resolve()
    for candidate in sorted(registry.glob("*.toml")) if registry.exists() else []:
        try:
            raw = _read_toml(candidate)
        except (OSError, tomllib.TOMLDecodeError):
            continue
        declared = raw.get("project", {}).get("root")
        if declared and Path(declared).resolve() == root:
            return candidate
    return None


def save_registry_profile(root: Path, changes: dict, header: str = "") -> Path:
    """Merge ``changes`` (section -> values) into this project's profile in orq's registry, outside the
    repository, creating it if needed. The project's own ``orq.toml`` is never touched."""
    from .core.mailbox import atomic_write_text

    root = Path(root).resolve()
    path = registry_file_for(root)
    raw = _read_toml(path) if path else {}
    if path and not header:
        # keep the comments someone wrote at the top of the file
        kept = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.startswith("#"):
                break
            kept.append(line)
        header = "\n".join(kept)
    raw.setdefault("project", {})["root"] = str(root).replace("\\", "/")
    for section, values in changes.items():
        if isinstance(values, dict):
            raw.setdefault(section, {}).update(values)
        else:
            raw[section] = values
    if path is None:
        paths.registry_dir().mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"[^A-Za-z0-9_-]+", "-", root.name).strip("-") or "proyecto"
        path = paths.registry_dir() / f"{stem}.toml"
        n = 2
        while path.exists():
            path = paths.registry_dir() / f"{stem}-{n}.toml"
            n += 1
    atomic_write_text(path, toml_text(raw, header))
    return path


class IntegrateSpec(BaseModel):
    """How approved work reaches the project's branch (``orq ticket integrate``). orq pushes only if told to."""

    #: who may ask for an integration: ``person`` (the Maestro only when told to) or ``maestro`` (the Maestro
    #: integrates on its own what a reviewer from another laboratory approved)
    by: Literal["person", "maestro"] = "person"
    #: publish the branch once the closing steps passed: ``git push <remote> <branch>``, never forced
    push: bool = False
    remote: str = "origin"
    #: paths the person keeps for themselves: a ticket that touches one is never integrated by the Maestro
    reserved: list[str] = Field(default_factory=list)
    #: paths where one approval is not enough for the Maestro to integrate: it takes ``risky_reviewers``
    risky: list[str] = Field(default_factory=list)
    risky_reviewers: int = 2
    #: branch that receives the work; empty: the one checked out in the project folder
    branch: str = ""
    #: the longest subject the integration commit may have, checked when the integration is asked for; 0: no limit
    subject_max: int = Field(default=0, ge=0)
    #: gates run on the squashed result, in a folder of its own, before the branch moves
    gates: list[str] = Field(default_factory=list)
    #: gates run in the project folder once the branch has moved (a closing pass, a build, installing it)
    after: list[str] = Field(default_factory=list)
    #: locks held during the whole integration, besides those of the ticket
    locks: list[str] = Field(default_factory=lambda: ["main"])
    #: remove the ticket's work folder and branch once it is integrated
    cleanup: bool = True
    #: an agent that closes the integration in the project folder (writes the handoff notes, reads a
    #: measurement...): ``motor:modelo@esfuerzo``; empty: nobody
    agent: str = ""
    #: what that agent is asked to do
    brief: str = ""
    #: only when the change touches one of these globs (``Assets/**``); empty: always. A ticket that only
    #: touched documents needs nobody to copy a report and write a line
    agent_when: list[str] = Field(default_factory=list)
    #: before its gates, a ticket's branch is brought up to date when the project's branch moved: a linear one is
    #: rebased on top of it; one that already has a merge, or whose rebase clashes, gets the project's branch merged
    #: into it. Only if that clashes too does the ticket stop, with the files that clash (``Scheduler._catch_up``)
    catch_up: bool = True
    #: a cheaper agent for a small change (``claude:haiku``); empty: always ``agent``
    agent_small: str = ""
    #: what counts as small: at most this many files and this many changed lines
    small_files: int = 3
    small_lines: int = 80
    #: a gate that already passed on exactly the same tree (same gate, same definition), within
    #: ``reuse_gates_minutes``, is not run again: the merged commit of a branch that was up to date has the tree the
    #: ticket's gates passed on minutes before (core/reuso.py). Also in the ticket's own flow. Off: as before.
    #: What a pass is compared by is the git tree and the gate's command and exit codes: NOT the environment
    #: variables, the files git ignores (generated, copied or linked into the folder) nor the tools' versions. And a
    #: gate reused at integration no longer runs in the integration's clean folder: one that passed in the ticket's
    #: folder thanks to an ignored or generated file is not caught there
    reuse_gates: bool = False
    reuse_gates_minutes: int = Field(default=240, ge=1, le=10080)


#: rungs of each laboratory, from the dearest down: an explored ticket goes one rung below what was asked
#: (Hydrogen below Neon; asking for Carbon explores Neon, cheaper and at least as good at code)
DEFAULT_LADDERS: list[list[str]] = [
    ["claude:opus@high", "claude:opus@medium", "claude:sonnet@high", "claude:sonnet@medium", "claude:haiku@medium"],
    ["agy:gemini-4-carbon@high", "agy:gemini-4-neon@high", "agy:gemini-4-neon@medium",
     "agy:gemini-4-hydrogen@high", "agy:gemini-4-hydrogen@medium"],
]


class EvaluacionSpec(BaseModel):
    """``[evaluacion]``: orq gives a share of the tickets to a cheaper configuration, by a hash of the ticket, so
    that the model evaluation (``orq ranking``) gets data the Maestro alone would never give it
    (core/exploracion.py, method v3)."""

    #: share of the tickets that may be explored (0 turns it off)
    explorar: float = 0.25
    #: paths never explored, besides ``[integrate] reserved`` and ``risky``
    nunca: list[str] = Field(default_factory=list)
    #: rungs of each laboratory, from the dearest down
    escalones: list[list[str]] = Field(default_factory=lambda: [list(x) for x in DEFAULT_LADDERS])
    #: explored tickets at work at the same time
    max_abiertos: int = 2
    #: share of the reviewed tickets that also get a shadow reviewer: the next rung down of the real reviewer's
    #: ladder, blind, in parallel and never blocking (0 turns it off). Costs some 10-20 % more per reviewed ticket
    sombra: float = 0.5
    #: rounds a shadow reviewer follows, from round 0 (0: every round). Most findings come in round 0; the
    #: later ones cost as much and add little to the measurement (in T-024, two thirds of the shadow's cost)
    sombra_rondas: int = 1


class RsiSpec(BaseModel):
    """``[rsi]``: what ``orq rsi`` reads besides what orq records."""

    #: globs of the project's manuals: a lesson one of them already says is not proposed (besides what the profile
    #: gives to read, CLAUDE.md and AGENTS.md)
    manuals: list[str] = Field(default_factory=list)


class NotifySpec(BaseModel):
    """Telling the person, wherever they are, that something waits for them. Nothing is sent anywhere
    unless one of these is set."""

    #: POST the notice here (ntfy style: the text as the body, the title in a ``Title`` header)
    url: str = ""
    #: extra headers for that request (``Authorization = "Bearer ..."``)
    headers: dict[str, str] = Field(default_factory=dict)
    #: or run this command, with ORQ_NOTIFY_TITLE, ORQ_NOTIFY_BODY, ORQ_NOTIFY_EVENT and ORQ_NOTIFY_TICKET set
    cmd: str = ""
    #: a Windows toast on this computer
    desktop: bool = False
    #: which moments are told: awaiting (a ticket waits for you), escalated, failed, decision (a question),
    #: quota (work stopped for quota, and when it comes back), resumed (it went on by itself)
    #: and, if you add it, done (a ticket ended on its own: a report, an integration)
    events: list[str] = Field(default_factory=lambda: ["awaiting", "escalated", "failed", "decision", "quota", "resumed"])

    @property
    def active(self) -> bool:
        return bool(self.url or self.cmd or self.desktop)


class PlenoSpec(BaseModel):
    """``[pleno]``: full power (core/pleno.py) as this project allows it."""

    #: whether a phone paired with ``orq rc`` may switch full power on or extend it (``pleno.on``, after the
    #: fingerprint the phone itself checks). Seeing it, reading its summary and switching it off never depend on it.
    #: Only the person changes it (core/perfil.py PERSON_ONLY). Its default lives here and nowhere else.
    phone_on: bool = False


class Profile(BaseModel):
    name: str
    root: Path
    #: where this profile came from: "orq.toml", "registro" or "por defecto"
    source: str = "por defecto"
    state_file: str | None = None
    reports_dir: str | None = None
    #: rules of this project added to every author's brief ([project] author_rules)
    author_rules: list[str] = Field(default_factory=list)
    #: folder of its work folder where an author leaves what the person should see and git must not
    #: (screenshots, GIFs); orq collects it. A project whose hooks limit where agents write points it
    #: to a folder they allow and git already ignores (``Logs/orq-adjuntos``). Empty turns it off.
    attachments_dir: str = ".orq-adjuntos"
    #: where the project's memory lives; by default, outside the repository with the rest of orq's state
    memory_file: str | None = None
    never_read: list[str] = Field(default_factory=lambda: list(DEFAULT_NEVER_READ))
    maestro: MaestroSpec | None = None
    maestro_must_read: list[str] = Field(default_factory=list)
    #: ``[maestro] compact_at``: share of its window past which the Maestro is compacted (by its CLI, or into a clean
    #: session with a summary), while it is free, tickets running or not (a long session re-reads its whole context on
    #: every call); 0: only when its CLI or orq's limit requires it
    maestro_compact_at: float = 0.0
    #: ``[maestro] compact_tokens``: the same, by size: once its last call read more than this many tokens; 0: off.
    #: The default is for a profile that names none of the three keys: one that does keeps what it chose
    maestro_compact_tokens: int = Field(default=COMPACT_TOKENS, ge=0, strict=True)
    #: ``[maestro] compact_reread_tokens``: the same, by what it has spent: once it has read more than this many tokens
    #: over all its calls (cache included) since it was last compacted. Any of the three is enough; 0: off
    maestro_compact_reread_tokens: int = Field(default=0, ge=0, strict=True)
    #: ``[maestro] notice_max_wait_min``: the longest a notice that asks nothing of the Maestro waits for company when no
    #: ticket is at work (core/avisos.py); never without end, or it could be forgotten
    maestro_notice_max_wait_min: float = Field(default=NOTICE_MAX_WAIT_MIN, ge=1, le=7 * 24 * 60)
    #: ``[maestro] answer_permissions``: the Maestro may answer the agents' permission requests (core/maestro_permits.py)
    maestro_answers_permissions: bool = False
    #: extra tool permissions for agents that write (Claude ``--allowedTools`` syntax)
    author_allowed_tools: list[str] = Field(default_factory=list)
    #: built-in tools to add to the short list each kind of agent gets
    extra_tools: list[str] = Field(default_factory=list)
    #: give agents every built-in tool of their CLI, as before; costs about 17 000 tokens per agent
    all_tools: bool = False
    #: MCP servers an agent that writes may see: the project's own (.mcp.json), all of the user's, or none
    mcp: Literal["project", "all", "none"] = "project"
    context: ContextSpec = Field(default_factory=ContextSpec)
    local: LocalSpec = Field(default_factory=LocalSpec)
    gpu: GpuSpec = Field(default_factory=GpuSpec)
    comfy: ComfySpec = Field(default_factory=ComfySpec)
    gates: dict[str, GateSpec] = Field(default_factory=dict)
    integrate: IntegrateSpec = Field(default_factory=IntegrateSpec)
    evaluacion: EvaluacionSpec = Field(default_factory=EvaluacionSpec)
    notify: NotifySpec = Field(default_factory=NotifySpec)
    rsi: RsiSpec = Field(default_factory=RsiSpec)
    pleno: PlenoSpec = Field(default_factory=PlenoSpec)
    limits: Limits = Field(default_factory=Limits)
    #: models that ask for a second confirmation before each launch
    confirm_models: list[str] = Field(default_factory=lambda: ["fable", "claude-fable-5-2"])
    #: model-name prefix -> laboratory, for models orq does not know
    labs: dict[str, str] = Field(default_factory=dict)
    #: what orq takes from the project's existing agent setup
    kit: KitSpec = Field(default_factory=KitSpec)
    #: named locks this project uses (unity, adb, phone, main...): a ticket that names one waits for it
    locks: list[str] = Field(default_factory=list)
    #: ``[locks] per_launch``: those of them a ticket does not hold while it works: each command that needs one takes it
    #: for as long as it runs (``orq lock run``, core/locks.py), and so does each gate that declares it
    locks_per_launch: list[str] = Field(default_factory=list)
    #: ``[locks] per_project``: more locks that are this project's alone, besides those of ``[integrate]`` (``own_locks``)
    locks_per_project: list[str] = Field(default_factory=list)
    #: paths left out of the patch a reviewer reads (generated or binary-like files, such as Unity's
    #: .anim or .meta); they stay in the reviewer's copy of the commit
    review_exclude: list[str] = Field(default_factory=list)
    worktrees: WorktreeSpec = Field(default_factory=WorktreeSpec)

    @field_validator("locks_per_launch", "locks_per_project")
    @classmethod
    def _lock_names(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(n.strip().lower() for n in value if n.strip()))

    def held_locks(self, names: list[str]) -> list[str]:
        """Of the locks a ticket names, those it holds while it works: not the ones taken by launch."""
        return [n for n in names if n.strip().lower() not in self.locks_per_launch]

    def own_locks(self) -> list[str]:
        """The locks another project does not wait for: those of ``[integrate]``, which guard this repository's branch,
        and ``[locks] per_project``. Not one that is a resource of the computer although the integration takes it too:
        a known one (``MACHINE_LOCKS``) or one of ``[project] locks`` or ``per_launch`` (``main`` is a branch anyway)."""
        shared = {*MACHINE_LOCKS, *(n.strip().lower() for n in [*self.locks, *self.locks_per_launch])} - {"main"}
        taken = [n.strip().lower() for n in self.integrate.locks if n.strip()]
        return list(dict.fromkeys([*self.locks_per_project, *(n for n in taken if n not in shared)]))

    def own_lock_keys(self) -> list[str]:
        """``own_locks`` as core/locks.py knows them: each with the repository it is of (``repository_key``)."""
        from .core import locks

        repository, shown = repository_key(self)
        return [locks.key(name, repository, shown) for name in self.own_locks()]

    def lock_keys(self, names: Iterable[str]) -> list[str]:
        """The locks ``names`` are when this project says them (core/locks.py ``scoped``)."""
        from .core import locks

        return locks.scoped(names, self.own_lock_keys())

    @property
    def state_dir(self) -> Path:
        return paths.state_dir(self.root)

    def memory_path(self) -> Path:
        if self.memory_file:
            return self.root / self.memory_file
        return self.state_dir / "MEMORIA.md"

    def session_file(self) -> Path:
        return self.state_dir / "session.json"

    def load_session(self) -> dict:
        try:
            return json.loads(self.session_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save_session(self, **changes: object) -> None:
        from .core.mailbox import atomic_write_text

        data = self.load_session()
        data.update(changes)
        atomic_write_text(self.session_file(), json.dumps(data, indent=2, ensure_ascii=False))

    # -- limits: what the session chose wins over the profile ----------------------------------------
    # Every place that decides whether to launch reads these, never ``limits.max_agents_per_lab`` or
    # ``limits.stop_for`` directly: the person changes them from the phone (``limits.set``) for this project.

    def session_limits(self) -> dict:
        """What the person chose for this project's session, only what is valid:
        ``{"max_agents_per_lab": 5, "stop_at_engine": {"claude": 1.0}}``, either key may be missing."""
        data = self.load_session()
        out: dict = {}
        agents = data.get("max_agents_per_lab")
        if _valid_agents(agents):
            out["max_agents_per_lab"] = agents
        shares = data.get("stop_at_engine")
        if isinstance(shares, dict):
            kept = {e: float(v) for e, v in shares.items() if e in QUOTA_ENGINES and _valid_share(v)}
            if kept:
                out["stop_at_engine"] = kept
        return out

    def agents_per_lab(self) -> int:
        """How many agents of one lab may work at a time in this project."""
        return self.session_limits().get("max_agents_per_lab", self.limits.max_agents_per_lab)

    def stop_for(self, engine: str) -> float:
        """Share of its usage window at which an engine stops getting new work in this project."""
        chosen = self.session_limits().get("stop_at_engine", {}).get(engine)
        return chosen if chosen is not None else self.limits.stop_for(engine)

    def save_session_limits(self, agents: object = None, stop_at: dict | None = None) -> None:
        """Keep the person's choice for this session. ``ValueError`` (in Spanish) when a value is out of range."""
        low, high = AGENTS_PER_LAB_RANGE
        if agents is not None and not _valid_agents(agents):
            raise ValueError(f"Los agentes por laboratorio van de {low} a {high}.")
        shares: dict[str, float] = {}
        for engine, value in (stop_at or {}).items():
            if engine not in QUOTA_ENGINES:
                raise ValueError(f"No conozco el motor «{str(engine)[:20]}».")
            if not _valid_share(value):
                raise ValueError(f"La parte de la cuota va de {STOP_AT_RANGE[0]:.0%} a {STOP_AT_RANGE[1]:.0%}.")
            shares[engine] = round(float(value), 2)
        changes: dict = {}
        if agents is not None:
            changes["max_agents_per_lab"] = int(agents)
        if shares:
            kept = self.load_session().get("stop_at_engine")
            changes["stop_at_engine"] = {**(kept if isinstance(kept, dict) else {}), **shares}
        if changes:
            self.save_session(**changes)


def _valid_agents(value: object) -> bool:
    low, high = AGENTS_PER_LAB_RANGE
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _valid_share(value: object) -> bool:
    low, high = STOP_AT_RANGE
    return (isinstance(value, (int, float)) and not isinstance(value, bool) and value == value
            and low - 1e-9 <= value <= high + 1e-9)


def find_root(start: Path | None = None) -> Path:
    """The enclosing git repository, or the folder itself when there is none."""
    here = (start or Path.cwd()).resolve()
    for candidate in (here, *here.parents):
        if (candidate / ".git").exists() or (candidate / "orq.toml").exists():
            return candidate
    return here


def _read_toml(path: Path) -> dict:
    # utf-8-sig: PowerShell 5.1 (Out-File, Set-Content -Encoding utf8) writes a byte-order mark that TOML rejects
    return tomllib.loads(path.read_text(encoding="utf-8-sig"))


def _global_raw() -> dict:
    # A sandboxed shell may be denied even a stat of the data folder: treat that as "no config".
    try:
        path = paths.global_config_file()
        if not path.exists():
            return {}
        return _read_toml(path)
    except (OSError, tomllib.TOMLDecodeError):
        return {}


#: locks that are never of a single project unless ``[locks] per_project`` says so: what they guard is one per computer
MACHINE_LOCKS = ("unity", "godot", "unreal", "adb", "phone", "gpu")


def repository(folder: Path) -> tuple[Path, Path | None] | None:
    """The git repository that contains ``folder``: its common folder, the same from every subfolder and every linked
    worktree (what ``git rev-parse --git-common-dir`` says), and its main checkout, if it has one. None outside git."""
    top = next((f for f in (folder, *folder.parents) if (f / ".git").exists()), None)
    if top is None:
        return None
    try:
        link = (top / ".git").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):       # a folder: this is the main checkout
        return top / ".git", top
    entry = Path(os.path.normpath(top / link.removeprefix("gitdir:").strip()))
    if entry.parent.name != "worktrees":        # a submodule: a repository of its own
        return entry, top
    common = entry.parent.parent
    return common, common.parent if common.name == ".git" and common.exists() else None


def repository_key(profile: Profile) -> tuple[str, str]:
    """The repository whose branch the locks of ``profile`` guard, and how its project is called. It goes by where the
    repository is, not by the name of the profile: a profile in a subfolder and one of a linked worktree share its
    branches, whatever they are called."""
    found = repository(profile.root)
    if found is None:
        return paths.project_key(profile.root), profile.name
    common, checkout = found
    key = paths.project_key((common.parent if common.name == ".git" else common).resolve())
    if checkout is None:                        # a bare one: named by its folder, or by the one that holds a ``.bare``
        return key, common.parent.name if common.name.startswith(".") else common.name
    if checkout == profile.root:
        return key, profile.name
    try:
        return key, load_profile(checkout).name
    except (OSError, ValueError):               # its orq.toml is half written: only the name is lost
        return key, checkout.name


#: minutes in the queue of a lock after which an entry goes up one class ([locks] aging_min, core/locks.py)
LOCKS_AGING_MIN = 45.0


def locks_aging_min() -> float:
    """``[locks] aging_min`` of the person's own configuration, never of a project's: the queue is one for every
    project on the computer. 0 turns it off."""
    raw = _global_raw().get("locks", {})
    value = raw.get("aging_min", LOCKS_AGING_MIN) if isinstance(raw, dict) else LOCKS_AGING_MIN
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0
    return float(value) if ok else LOCKS_AGING_MIN


def _inside(folder: Path, parent: Path) -> bool:
    a, b = os.path.normcase(os.path.realpath(folder)), os.path.normcase(os.path.realpath(parent))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def _worktrees_dir(value: str, root: Path) -> str:
    """``[worktrees] dir`` once checked: absolute, somewhere orq can make folders, outside the project's repository and
    outside any other work folder. ``ValueError`` (in Spanish) if not."""
    def no(why: str) -> ValueError:
        return ValueError(f"[worktrees] dir = {value!r}: {why}")

    folder = Path(value)
    if not folder.is_absolute():
        raise no("tiene que ser una ruta absoluta")
    if _inside(folder, root):
        raise no(f"está dentro del repositorio del proyecto ({root}); pon una carpeta de fuera")
    for part in (folder, *folder.parents):
        try:
            marker = (part / ".git").read_text(encoding="utf-8") if (part / ".git").is_file() else ""
        except (OSError, UnicodeDecodeError):
            marker = ""
        if marker.startswith("gitdir:") and "/worktrees/" in marker.replace("\\", "/"):
            raise no(f"está dentro de otra carpeta de trabajo ({part})")
    states = paths.data_dir() / "state"
    if _inside(folder, states):
        parts = Path(os.path.realpath(folder)).parts[len(Path(os.path.realpath(states)).parts):]
        if len(parts) > 2 and parts[1] == "worktrees":
            raise no("está dentro de otra carpeta de trabajo de orq")
    existing = next((p for p in (folder, *folder.parents) if p.exists()), None)
    if existing is None or not existing.is_dir():
        raise no("no se puede crear: " + ("no existe su disco" if existing is None else f"{existing} no es una carpeta"))
    if existing != folder:
        try:
            os.rmdir(tempfile.mkdtemp(prefix=".orq-", dir=existing))     # that something can be made there
        except OSError as exc:
            raise no(f"no se puede crear ({exc.strerror or exc})") from None
    return str(folder)


def _worktrees_raw(raw: dict, root: Path, base: dict) -> dict:
    """``[worktrees]`` of a profile, with the global configuration's ``dir``, ``keep_days`` and ``min_free_gb``."""
    own, shared = raw.get("worktrees", {}), base.get("worktrees", {})
    out = {**{k: shared[k] for k in ("keep_days", "min_free_gb") if k in shared},
           **{k: v for k, v in own.items() if k != "copy"}, "copy_files": own.get("copy", [])}
    where = str(own.get("dir") or "").strip()
    if not where and str(shared.get("dir") or "").strip():
        # one folder for every project, each in a subfolder named as its state is
        where = str(shared["dir"]).strip()
        if not Path(where).is_absolute():
            raise ValueError(f"[worktrees] dir = {where!r} (configuración global): tiene que ser una ruta absoluta")
        where = str(Path(where) / paths.project_key(root))
    out["dir"] = _worktrees_dir(where, root) if where else ""
    return out


def _profile_from_raw(raw: dict, root: Path, source: str, base: dict) -> Profile:
    project = raw.get("project", {})
    maestro = {**base.get("maestro", {}), **raw.get("maestro", {})}
    agents = {**base.get("agents", {}), **raw.get("agents", {})}
    limits = {**base.get("limits", {}), **raw.get("limits", {})}
    models = {**base.get("models", {}), **raw.get("models", {})}
    context = {**base.get("context", {}), **raw.get("context", {})}
    local = {**base.get("local", {}), **raw.get("local", {})}
    gpu = {**base.get("gpu", {}), **raw.get("gpu", {})}
    comfy = {**base.get("comfy", {}), **raw.get("comfy", {})}
    declared = {**base.get("labs", {}), **raw.get("labs", {})}
    shared_notify, own_notify = base.get("notify", {}), raw.get("notify", {})
    notify = {**shared_notify, **own_notify}
    if own_notify.get("url") and own_notify.get("url") != shared_notify.get("url"):
        # a project that sends its notices somewhere of its own does not get the headers (a token) the
        # person set for their server
        notify["headers"] = dict(own_notify.get("headers", {}))
    data: dict = {
        "name": project.get("name") or root.name,
        "root": root,
        "source": source,
        "state_file": project.get("state_file"),
        "reports_dir": project.get("reports_dir"),
        "author_rules": list(project.get("author_rules", [])),
        "attachments_dir": str(project.get("attachments_dir", ".orq-adjuntos")),
        "memory_file": project.get("memory_file"),
        "maestro_must_read": maestro.get("must_read", []),
        "maestro_answers_permissions": bool(maestro.get("answer_permissions", False)),
        "maestro_compact_at": float(maestro.get("compact_at", 0.0) or 0.0),
        "maestro_compact_reread_tokens": maestro.get("compact_reread_tokens", 0),
        "author_allowed_tools": agents.get("author_allowed_tools", []),
        "extra_tools": agents.get("extra_tools", []),
        "all_tools": bool(agents.get("all_tools", False)),
        "mcp": agents.get("mcp", "project"),
        "context": context,
        "local": local,
        "gpu": gpu,
        "comfy": comfy,
        "gates": raw.get("gates", {}),
        "integrate": raw.get("integrate", {}),
        "evaluacion": {**base.get("evaluacion", {}), **raw.get("evaluacion", {})},
        "pleno": {**base.get("pleno", {}), **raw.get("pleno", {})},
        "rsi": {**base.get("rsi", {}), **raw.get("rsi", {})},
        "notify": notify,
        "limits": limits,
        "labs": {str(k): str(v) for k, v in declared.items()},
        "kit": raw.get("kit", {}),
        "review_exclude": list(raw.get("review", {}).get("exclude", [])),
        "worktrees": _worktrees_raw(raw, root, base),
        "locks": list(raw.get("project", {}).get("locks", []) or raw.get("locks", {}).get("names", [])),
        "locks_per_launch": raw.get("locks", {}).get("per_launch", []),
        "locks_per_project": raw.get("locks", {}).get("per_project", []),
    }
    if isinstance(data["locks_per_launch"], list):      # one of the project's locks too, without saying it twice
        known = {str(n).strip().lower() for n in data["locks"]}
        data["locks"] += [n for n in data["locks_per_launch"] if str(n).strip().lower() not in known]
    if any(key in maestro for key in ("compact_at", "compact_tokens", "compact_reread_tokens")):
        data["maestro_compact_tokens"] = maestro.get("compact_tokens", 0)
    else:                                   # orq's default compacts it: the warning by size goes with it
        limits.setdefault("context_warn_tokens", WARN_TOKENS_COMPACTING)
    if "notice_max_wait_min" in maestro:
        data["maestro_notice_max_wait_min"] = maestro["notice_max_wait_min"]
    lab_table.declare(data["labs"])
    if "never_read" in project:
        data["never_read"] = list(DEFAULT_NEVER_READ) + [p for p in project["never_read"] if p not in DEFAULT_NEVER_READ]
    if "confirm" in models:
        data["confirm_models"] = models["confirm"]
    default = maestro.get("default")
    if default:
        data["maestro"] = MaestroSpec.parse(default)
    return Profile.model_validate(data)


def load_profile(start: Path | None = None) -> Profile:
    """Profile for the project that contains ``start`` (default: the current folder)."""
    root = find_root(start)
    base = _global_raw()
    own = root / "orq.toml"
    if own.exists():
        return _profile_from_raw(_read_toml(own), root, "orq.toml", base)
    registry = paths.registry_dir()
    try:
        candidates = sorted(registry.glob("*.toml")) if registry.exists() else []
    except OSError:
        candidates = []
    for candidate in candidates:
        try:
            raw = _read_toml(candidate)
        except (OSError, tomllib.TOMLDecodeError):
            continue
        declared = raw.get("project", {}).get("root")
        if declared and Path(declared).resolve() == root:
            return _profile_from_raw(raw, root, f"registro ({candidate.name})", base)
    return _profile_from_raw({}, root, "por defecto", base)


class RcSpec(BaseModel):
    """Where the relay of ``orq rc`` is, and how this computer identifies itself to it."""

    url: str = ""
    token: str = ""
    #: how this computer is called on the phone
    name: str = ""
    #: folders whose subfolders are projects a phone may open, and where it makes new ones
    projects: list[str] = Field(default_factory=list)

    @property
    def active(self) -> bool:
        return bool(self.url and self.token)


def load_rc() -> RcSpec:
    """``[rc]`` of the person's own configuration, never of a project's ``orq.toml``: a repository must
    not be able to send the session, and the phone's orders, through a relay of its choosing."""
    raw = _global_raw().get("rc", {})
    spec = RcSpec.model_validate({k: v for k, v in raw.items() if k in RcSpec.model_fields} if isinstance(raw, dict) else {})
    spec.url = os.environ.get("ORQ_RC_URL", spec.url)
    spec.token = os.environ.get("ORQ_RC_TOKEN", spec.token)
    if not spec.name:
        import socket

        spec.name = socket.gethostname()
    return spec


def known_projects() -> list[tuple[str, Path, str]]:
    """(name, root, source) for every project in the registry."""
    out = []
    registry = paths.registry_dir()
    if registry.exists():
        for candidate in sorted(registry.glob("*.toml")):
            try:
                raw = _read_toml(candidate)
            except (OSError, tomllib.TOMLDecodeError):
                continue
            project = raw.get("project", {})
            if project.get("root"):
                out.append((project.get("name") or candidate.stem, Path(project["root"]), candidate.name))
    return out


PROFILE_TEMPLATE = """\
# Perfil de orq para este proyecto. Todo es opcional.

[project]
name = "{name}"
# state_file  = "docs/ESTADO.md"     # archivo de estado del proyecto; el Maestro lo lee al empezar cada conversacion
# reports_dir = "docs/informes"      # donde los agentes dejan su informe (el revisor nunca lo ve)
# memory_file = "docs/ORQ.md"        # memoria del proyecto dentro del repositorio; sin esto, vive fuera, con el estado de orq
# never_read  = ["Logs/**"]          # rutas que ningun agente debe leer (se suman a las de por defecto)
# locks = ["unity", "phone"]         # recursos que no se comparten: un ticket con --lock los espera y los toma
#                                    # (salvo los de [locks] per_launch, mas abajo)
# author_rules = ["..."]             # reglas de este proyecto que van en el encargo de todo autor
# attachments_dir = ".orq-adjuntos"  # donde un autor deja capturas y GIF para ti; orq los recoge y no entran en git

[maestro]
# default   = "claude:opus@high"     # motor:modelo@esfuerzo para la primera vez; despues orq recuerda el ultimo que usaste
# must_read = ["CONTRIBUTING.md"]    # lo que el Maestro lee antes de empezar; admite "ruta#seccion" y "ruta:10-20"
# compact_at = 0.3                   # pasado este trozo de su ventana, y con el Maestro libre, se compacta: Claude Code
#                                    # su propia sesión; los demás siguen en una limpia con un resumen
# compact_tokens = 120000            # lo mismo por tamaño: cuando su última llamada leyó más que estos tokens (mejor que
#                                    # compact_at con ventanas enormes). Encendido con este valor si no pones ninguna de
#                                    # las tres claves de compactar; si pones otra, esta queda apagada salvo que la
#                                    # escribas también, y entonces basta una. 0 = apagado. Cada llamada relee todo el
#                                    # contexto, y compactar se paga en unas 10-20 llamadas. Ponlo en al menos el doble
#                                    # de lo que lee al empezar una sesión: si no, compacta una y otra vez
# compact_reread_tokens = 10000000   # lo mismo por gasto: cuando lo releído en todas sus llamadas (con caché) desde la
#                                    # última compactación pasa de estos tokens; 0 = apagado. Al compactar pierde
#                                    # detalle: ponlo en lo que lee en unos 60 turnos (orq rsi lo propone con tus cifras)
# notice_max_wait_min = 120          # lo que no le pide nada (un cerrojo libre, propuestas de orq rsi, un ticket integrado que
#                                    # nadie espera) no le abre un turno mientras haya tickets en marcha: viaja con el
#                                    # siguiente aviso urgente o tu mensaje. Sin nadie trabajando, sale a estos minutos
# answer_permissions = true          # el Maestro puede contestar los permisos que piden los agentes (nunca la red,
#                                    # instalar, push, fuera de la carpeta del ticket, ajustes ni claves)

[agents]
# Permisos extra para los agentes que escriben (sintaxis de --allowedTools de Claude Code).
# author_allowed_tools = ["Bash(npm test*)", "Bash(git add*)", "Bash(git commit*)"]
# Cada agente recibe solo las herramientas de su papel. Para anadir alguna: extra_tools = ["WebSearch", "Task"]
# all_tools = true                   # todas las del CLI, como antes (unos 17 000 tokens mas por agente)
# mcp = "project"                    # servidores MCP de un autor: "project" (.mcp.json), "all" (los tuyos) o "none"

# Que lee cada agente antes de empezar. Rutas relativas al proyecto; solo llega lo que toca. Cada entrada puede ser una
# parte de un archivo: "docs/guia.md#Instalar" (el texto de un encabezado) o "docs/guia.md:10-20" (lineas).
[context]
# always   = ["AGENTS.md"]                    # todos
# author   = ["docs/como-compilar.md"]        # quien escribe
# reviewer = ["docs/criterios-revision.md"]   # quien revisa
# research = []
# maps     = ["docs/arquitectura.md"]         # mapa del proyecto (una fila de tabla o un encabezado por archivo): cada
#                                             # autor recibe solo lo que nombra los archivos de su ticket, y el resto
#                                             # para consultar; si nada coincide, entero
# warn_tokens = 25000                         # aviso si el encargo y su lectura pesan mas que esto
# [context.roles]
# auditor = ["docs/seguridad.md"]             # por nombre de rol
# [context.paths]
# "src/tui/**" = ["docs/textual.md"]          # segun los archivos que el ticket toca

[local]
# context = 65536                    # ventana con la que se cargan los modelos locales (Ollama da 32768 por defecto)

# La tarjeta grafica: los modelos locales solo se lanzan cuando nadie mas la usa (Unity, otra reserva, otro programa).
[gpu]
# respect = true                     # false: lanzar aunque la tarjeta este ocupada
# watch = ["blender.exe"]            # mas programas que cuentan como usarla, ademas del Editor de Unity
# need_gb = 18                       # memoria libre que necesita un modelo local para arrancar
# unload_after = true                # vaciar la tarjeta en cuanto termina el trabajo local

[comfy]
# path = "C:/ComfyUI"                # donde esta ComfyUI (por defecto, la carpeta ComfyUI de tu usuario); orq lo arranca
#                                    # cuando hay trabajo y lo para despues. Ruta completa: aqui no se expande ~
# port = 8188

# [labs]                             # laboratorio de un modelo que orq no conoce: prefijo del nombre = laboratorio
# "mi-modelo" = "mi-empresa"

[limits]
max_agents_per_lab = 2
stall_minutes = 10
# stop_at = 0.85                     # deja de lanzar a un laboratorio al llegar a esta parte de su cuota
# stop_at_engine = {{ claude = 1.0 }}  # ... salvo a este motor, que puede gastarla entera
# context_warn_at = 0.70             # aviso cuando el Maestro llena esta parte de su contexto
# context_warn_tokens = 150000       # lo mismo por tamaño, en tokens por llamada; 0 = apagado. Sin ponerlo: 150000 con la
#                                    # compactación por defecto, y 200000 si eliges tú cómo compactar
# context_compact_at = 0.85          # relevo automatico a una sesion limpia (modelos que no compactan solos)
# context_windows = {{ "gemini-4-neon" = 1000000 }}   # ventana de los modelos cuya CLI no la dice (agy)
# context_compact_tokens = 500000    # sin ventana conocida: relevo al leer tantos tokens por llamada
# fresh_correction_at = 200000       # un autor que ya entregó corrige en una sesión limpia (su encargo y un relevo de
#                                    # lo que hay en su rama) si su ultima llamada leia mas que esto; 0: siempre reanuda.
#                                    # Ponlo por encima de lo que lee una sesión nueva
# lock_wait_max_min = 240            # lo que un agente espera en la cola de un cerrojo no cuenta en el tiempo de su turno,
#                                    # hasta estos minutos; pasados, el turno acaba y el ticket vuelve a la cola. 0: 240, el
#                                    # maximo fijo. Solo por cerrojos declarados (del perfil, del ticket o sus compuertas)
#                                    # ([locks] aging_min, cuanto se espera antes de subir de clase, va en el config.toml
#                                    # de orq: la cola es la misma para todos los proyectos)
# loop_warn_at = 5                   # llamadas identicas seguidas de un agente para marcarlo y avisar al Maestro; 0: nunca
# loop_cut_at = 12                   # ... y para cortar su turno y retomar su sesion diciendoselo; si reincide en el mismo
#                                    # ticket, se para para ti. No cuentan las esperas (orq lock, un proceso). 0: nunca
# gate_after_fail_max_min = 10       # tras fallar una compuerta corren tambien las que quedan con timeout_min hasta estos
#                                    # minutos, sin locks ni needs: el autor recibe todos los fallos juntos. 0: para en la
#                                    # primera. Ojo: sin timeout_min una compuerta tiene 60, y no correria
# max_heavy_gates = 2                # compuertas pesadas a la vez en todo el ordenador, entre todas las sesiones y
#                                    # proyectos; las demas esperan turno, y las de integracion van antes. 0: sin tope
# heavy_gate_min = 2                 # pesada: la que suele tardar mas de estos minutos, o la que pone heavy = true.
#                                    # 0: solo las que lo ponen
# gate_low_priority = true           # las compuertas corren con prioridad baja, para que el ordenador siga respondiendo
# turn_timeout_min = 120             # minutos que puede durar un turno de cada agente (autor y revisores) de un ticket
#                                    # nuevo; --timeout-min al crearlo manda, y orq ticket tiempo cambia uno ya creado
# ticket_budget_usd = 15             # lo que puede gastar un ticket antes de que decidas si sigue (--budget)
# ticket_budget_tokens = 50000000    # lo mismo en tokens, para los motores que no dan coste (agy). La suma de todas las
#                                    # llamadas incluye la caché (en Claude; agy no la cuenta): crece muy deprisa
# budget_factor = {{ S = 1, M = 2, L = 3 }}   # esos dos, por la dificultad del ticket (declarada o la previa de orq)
# maestro_budget_max = 3             # el Maestro sube un presupuesto hasta tantas veces el del ticket; mas, tu

# Compuertas: comandos sin modelo que deben pasar antes de pedir una revision.
# {{wt}} es la carpeta de trabajo del ticket.
# {{base}} es el commit de partida del ticket.
# [gates.tests]
# cmd = "npm test"
# retry_cmd = "npm test"             # si cmd falla (no por tiempo), orq lo ejecuta una vez antes de devolver el ticket
#                                    # a su autor; si pasa, sigue y queda marcada como inestable. Orden entera, la que
#                                    # repita lo fallido (o todo). Cambiarla la decide la persona
#                                    # pytest: cmd = "pytest --cache-clear"  retry_cmd = "pytest --lf"
#                                    # (con --lf, cmd sin -x ni --maxfail: si corta al primer fallo, lo que no
#                                    # llego a correr no se prueba; en ese caso repite la orden entera)
# timeout_min = 60                   # 60 por defecto; pon varias veces lo que tarda con la máquina cargada
# default = true                     # corre en todo ticket implement sin nombrarla con --gate
# when = ["src/**"]                  # solo si el cambio toca estas rutas
# locks = ["unity"]                  # cerrojos que toma mientras corre, y solo si corre (una que abre el editor)
# reusable = false                   # con [integrate] reuse_gates: si su paso vale por otro sobre el mismo contenido
#                                    # (por defecto si, salvo las que declaran locks o needs)
# heavy = true                       # cuenta para [limits] max_heavy_gates. Sin ponerlo lo dice lo que suele tardar en
#                                    # los tickets; ponlo en una que solo corre al integrar. false: nunca cuenta

# Cerrojos por lanzamiento: el ticket que los nombra con --lock no los retiene mientras trabaja. Los toma cada orden que
# los usa, solo mientras corre: el autor la envuelve en «orq lock run --name unity -- <orden>», y una compuerta o un paso
# de cierre los declara en su locks. Quien no este en la lista se retiene durante todo el ticket, como siempre.
# [locks]
# per_launch = ["unity"]
# per_project = ["entrega"]          # cerrojos solo de este proyecto: el mismo nombre en otro no hace esperar. Los de
#                                    # [integrate] locks ya lo son, salvo los recursos del ordenador (unity, adb, phone...
#                                    # y los de [project] locks)

# Integrar un ticket aprobado en la rama del proyecto (orq ticket integrate).
# [integrate]
# by = "maestro"                     # el Maestro integra solo lo que aprobo un revisor de otro laboratorio (por defecto: "person")
# reserved = ["ProjectSettings/**"]  # con by = "maestro": lo que toque esto lo integras tu, no el Maestro
# risky = ["src/nucleo/**"]          # con by = "maestro": aqui hacen falta dos revisores que aprueben (risky_reviewers)
# push = true                        # publica la rama cuando los pasos de cierre pasan (git push, nunca forzado)
# gates = ["tests"]                  # sobre el commit fusionado, en una carpeta aparte, antes de mover la rama
# subject_max = 72                   # largo maximo del asunto del commit; se comprueba al pedir la integracion (0: sin tope)
# after = ["build"]                  # en la carpeta del proyecto, con la rama ya movida
# locks = ["main"]                   # durante toda la integracion, tambien si es por lanzamiento; los de cada
#                                    # compuerta, en [gates.X] locks. main es de este proyecto: el de otro no lo espera
# agent = "claude:sonnet@medium"     # agente de cierre en la carpeta del proyecto (brief = "...")
# agent_when = ["Assets/**"]         # sin agente si el cambio no toca estas rutas
# agent_small = "claude:haiku"       # para un cambio pequeno (small_files = 3, small_lines = 80)
# reuse_gates = true                 # no repite una compuerta que ya paso sobre el mismo arbol (rama al dia).
#                                    # Compara el arbol de git y la orden: NO las variables de entorno, los archivos
#                                    # que git ignora (generados, copiados) ni las versiones de las herramientas; y la
#                                    # compuerta reutilizada al integrar ya no corre en la carpeta limpia de integracion
# reuse_gates_minutes = 240          # hasta cuanto vale ese paso

# Evaluacion de modelos (orq ranking): orq da una parte de los tickets a una configuracion mas barata, por un hash
# del ticket, y lo devuelve a la de antes si sale mal. Va encendida por defecto en todos los proyectos.
# [evaluacion]
# explorar = 0.25                    # parte de los tickets implement y validator, de dificultad S o M (0: apagada)
# nunca = ["ProjectSettings/**"]     # rutas que nunca se exploran, ademas de reserved y risky de [integrate]
# max_abiertos = 2                   # tickets explorados en marcha a la vez
# sombra = 0.5                       # parte de los tickets revisados que tienen ademas un revisor sombra: el escalon
#                                    # siguiente del revisor real, a ciegas, en paralelo y sin bloquear (0: apagado)
# sombra_rondas = 1                  # rondas que sigue la sombra desde la 0 (0: todas)
# escalones = [                      # de arriba abajo; se explora el escalon siguiente al que pidio el Maestro
#   ["claude:opus@high", "claude:opus@medium", "claude:sonnet@high", "claude:sonnet@medium", "claude:haiku@medium"],
#   ["agy:gemini-4-carbon@high", "agy:gemini-4-neon@high", "agy:gemini-4-neon@medium", "agy:gemini-4-hydrogen@high", "agy:gemini-4-hydrogen@medium"],
# ]

# Lecciones de los autores (orq rsi): no propone la que ya este en la memoria, en lo que el perfil manda leer,
# en CLAUDE.md o AGENTS.md, ni en estos manuales.
# [rsi]
# manuals = ["docs/manual/**/*.md"]

# Avisos fuera de la pantalla cuando algo te espera. Nada se envia si no pones adonde.
# [notify]
# url = "https://ntfy.mi-servidor.example/orq"   # un POST al estilo ntfy
# desktop = true                                 # o un aviso de Windows en este ordenador
# events = ["awaiting", "escalated", "failed", "decision"]

# Carpetas de trabajo de los autores: lo que git no versiona y los agentes necesitan.
# [worktrees]
# link = [".claude/relevo"]          # carpetas compartidas con el checkout principal
# seed = ["Library/PackageCache"]    # carpetas copiadas una vez para que el motor no las rehaga
# dir = "D:/orq-worktrees/mi-proyecto"  # donde van las carpetas nuevas (ruta absoluta, fuera del repositorio); sin esto,
#                                    # con el estado de orq. Las que ya existen no se mueven
# keep_days = 7                      # al cerrar un ticket con commits sin integrar, su carpeta (la rama no) se borra
#                                    # pasados estos dias; 0: nunca sola
# min_free_gb = 20                   # con menos espacio libre que esto no se preparan carpetas nuevas (0: apagado)

# [review]
# exclude = ["**/*.meta"]            # archivos generados que no van en el parche que lee un revisor
"""
