"""How each model and effort did on the tickets: a deterministic, versioned method (``orq ranking``).

Three layers, so that the same data always gives the same table and a better method can be run on the old data:

1. **Facts** (``ticket_facts``): what happened, taken from the mailbox, the usage database and git, never judged.
2. **Metrics** (``author_outcome``, ``reviewer_outcomes``, ``measured_band``, ``run_cost``): formulas over the
   facts, with every threshold in ``PARAMS`` and every price in ``PRICES``. The method has a version and a
   fingerprint of its numbers; both are printed with the table. Changing a formula is a new version.
3. **Table** (``evaluate``, ``judge``): per role, kind of work and difficulty band, each ``motor:modelo@esfuerzo``
   with its numbers and a verdict against the reference of its cell, given only when exact small-sample tests
   allow it, and only on tickets old enough for a later correction to have shown up.

The same facts, the same cut-off date (``corte``) and the same fingerprint give the same table. Nothing here asks a
model anything, and nothing here decides who does a ticket. The difficulty the Maestro declares
(``--difficulty``) is a fact of its own, compared with the one orq measures and never used in its place.

v2 follows a blind proposal and an adversarial review of v1 by Gemini 4 Neon. v3 adds
the tickets orq explores (core/exploracion.py): an explored attempt that was rescued is a failure of the explored
configuration, and the rescue is not scored. What changed and why is in ``docs/evaluacion-modelos.md``. Keep both
in step.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import models as M

METHOD = "v3"

#: every number the metrics use. Changing one is a change of method: the fingerprint changes with it.
PARAMS: dict = {
    # quality points of an author's ticket by its corrections: 0, 1, 2 or more
    "quality_by_rework": [1.0, 0.75, 0.5],
    # accepted, but a later ticket corrected it (--fixes) or it was reverted
    "quality_fixed_later": 0.25,
    # the most an accepted ticket scores after escalating for something its author did (no agreement, budget...)
    "quality_escalated_cap": 0.5,
    # a clean success: accepted, not corrected later, no escalation of the author's own and at most this many
    # corrections. It is what the verdicts compare: plain acceptance was 100 % for everyone in v1
    "clean_max_rework": 1,
    # measured difficulty: points by changed lines of code (upper bounds) and by files of code, and for risky paths
    "lines_steps": [40, 200, 800],
    "files_steps": [3, 10],
    "risky_points": 1,
    # files that are not code: they neither make a ticket harder nor count as code (a long ADR is not hard code)
    "doc_globs": ["*.md", "*.txt", "*.rst", "docs/**", "**/docs/**"],
    # band by points: up to S, up to M, beyond: L
    "band_s_max": 1,
    "band_m_max": 3,
    # days after it closed before a ticket counts for the verdicts: a correction needs time to show up
    "maturity_days": 14,
    # a configuration with fewer mature tickets than this is listed as «pocos datos»
    "min_n": 3,
    # the reference of a cell needs this many mature tickets (v1 let a 5-of-5 take the place of a 16-of-20)
    "min_n_reference": 8,
    # «peor»: one-sided exact Fisher test under this p, a drop of at least this much, with this many tickets
    "min_n_worse": 5,
    "worse_p": 0.05,
    "worse_drop": 0.15,
    # «igual de bueno y más barato»: this many tickets, the posterior probability (uniform Beta prior, exact grid)
    # that its clean rate is at least the reference's minus the margin, and no worse quality or corrections
    "min_n_cheaper": 10,
    "ni_margin": 0.12,
    "ni_probability": 0.75,
    "quality_margin": 0.15,
    "rework_margin": 0.5,
    # cheaper means saving this much on cost per clean success at the worst edge of both price bands (a real cost
    # has no band), and not taking more than this times the minutes
    "saving": 0.20,
    "latency_ratio": 1.5,
    # the minutes of a run leave out what it waited in the queue of a lock: that is not its model's doing
    "minutes_without_lock_wait": True,
    # Wilson interval at 90 %
    "z": 1.645,
    # a reviewer whose dismissed blocking findings are at least this share of its blocking ones raised a false alarm
    "false_alarm_share": 0.5,
    # weighted tokens, a measure that needs no prices: uncached read + this × cache read + this × written
    "wt_cache": 0.15,
    "wt_written": 5.0,
    # points of the grid the posterior is integrated on
    "grid": 1000,
    # difficulty before anyone works (phase 3.3), from what the ticket names: code paths or globs (context, --allow,
    # the brief), the folders they fall in (two levels), a long brief, many criteria, and risky paths
    "prior_files_steps": [3, 8],
    "prior_modules_steps": [2, 4],
    "prior_brief_chars": 4000,
    "prior_criteria": 6,
    "prior_risky_points": 1,
}

#: list price in dollars per million tokens (read without cache, written, read from cache), the relative band of
#: doubt, and the source, for the models whose CLI reports no money (agy). Read in public sources on 2026-12-01.
#: Thinking is charged as written (an assumption: agy reports it apart). A model missing here has no upper bound.
PRICES: dict[str, tuple[float, float, float, float, str]] = {
    "gemini-4-neon": (3.0, 15.0, 0.15, 0.15, "varias fuentes, 2026-12"),
    "gemini-3.8-flash": (0.75, 3.75, 0.075, 0.15, "varias fuentes, tarifa de lanzamiento"),
    "gemini-4-carbon": (4.0, 20.0, 0.40, 0.30, "una sola fuente; caché supuesta al 10 %"),
    "gemini-4-argon": (4.0, 20.0, 0.40, 0.30, "una sola fuente; caché supuesta al 10 %"),
    "gemini-4-hydrogen": (1.50, 7.50, 0.15, 0.30, "blog de Google, 2026-12; caché supuesta al 10 %"),
}

#: severities that block a delivery (core/review.py)
BLOCKING = ("blocker", "major")

#: why a ticket escalated, and which of those are its author's doing
AUTHOR_ESCALATIONS = frozenset({"sin_acuerdo", "presupuesto", "no_corrige", "sin_cambios"})

_EFFORT_TAIL = re.compile(r"-(low|medium|high|xhigh|max)$")
_GATE_FAIL = re.compile(r"la compuerta «([^»]+)» falló")
_REVERT = re.compile(r"This reverts commit ([0-9a-f]{7,40})")

AUTHOR, REVIEWER, CLOSER, OTHER = "autor", "revisor", "cierre", "otro"
#: a shadow reviewer (phase 3.2): measured against the real one, never part of the ticket's cost or outcome
SHADOW = "sombra"
#: kinds of work, as the table groups them
GROUP_BY_KIND = {"implement": "codigo", "spike": "codigo", "validator": "pruebas", "research": "investigacion",
                 "audit_only": "auditoria", "spec_review": "revision-doc", "asset": "arte"}
#: groups whose reviewers can be found wrong (an approval corrected later, a peer's block): only there they get
#: verdicts. An audit or a document review has no later truth to hold it against
JUDGED_REVIEW_GROUPS = frozenset({"revision"})
BANDS = ("S", "M", "L")
#: who the prior difficulty is, in the calibration table
PRIOR_WHO = "orq (dificultad previa)"

DIFF_CACHE_VERSION = 2


def fingerprint() -> str:
    """Short hash of the method, its parameters and its prices."""
    text = json.dumps({"method": METHOD, "params": PARAMS, "prices": PRICES}, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


# -- costs ---------------------------------------------------------------------------------------------------------


@dataclass
class Cost:
    """What something cost, as an interval: ``low`` is certain, ``high`` is None when there is no upper bound
    (a run whose CLI did not say, a model with no price)."""

    low: float = 0.0
    high: float | None = 0.0
    kinds: set[str] = field(default_factory=set)

    def __add__(self, other: "Cost") -> "Cost":
        high = None if self.high is None or other.high is None else self.high + other.high
        return Cost(self.low + other.low, high, self.kinds | other.kinds)

    @property
    def real(self) -> bool:
        return self.kinds <= {"real", "local"} and self.high is not None

    def as_list(self) -> list:
        return [round(self.low, 4), None if self.high is None else round(self.high, 4)]


def family(model: str) -> str:
    """``gemini-4-neon-high`` -> ``gemini-4-neon``."""
    return _EFFORT_TAIL.sub("", model)


def run_cost(engine: str, model: str, cost_usd: float, ok: bool | None, uncached: int, written: int, cache: int,
             thinking: int) -> Cost:
    """Cost of one run: what the CLI reported, a list-price estimate with its band, or only a lower bound."""
    if engine == "ollama":
        return Cost(0.0, 0.0, {"local"})
    if engine == "claude":
        if cost_usd and cost_usd > 0:
            return Cost(float(cost_usd), float(cost_usd), {"real"})
        # a run that died (a timeout), or was cut while it waited for a lock (``ok`` None), reports nothing, though it
        # spent: v1 counted it as 0 $ real
        return Cost(0.0, 0.0, {"real"}) if ok else Cost(0.0, None, {"incompleto"})
    price = PRICES.get(family(model))
    if engine == "agy" and price:
        estimate = (uncached * price[0] + (written + thinking) * price[1] + cache * price[2]) / 1_000_000
        return Cost(estimate * (1 - price[3]), estimate * (1 + price[3]), {"estimado"})
    return Cost(0.0, None, {"sin precio"})


# -- facts ---------------------------------------------------------------------------------------------------------


@dataclass
class RunFact:
    kind: str                   # autor, revisor, cierre, otro
    label: str                  # motor:modelo@esfuerzo
    engine: str
    model: str
    effort: str | None
    role: str
    agent_id: str
    minutes: float              # without what it waited for a lock
    uncached: int               # read, without what came from the cache
    cache: int
    written: int
    thinking: int
    weighted: float             # weighted tokens (PARAMS wt_*)
    cost: list                  # [low, high]
    cost_kinds: list[str]
    ok: bool | None
    round: int | None
    started: float


def label_of(engine: str, model: str, effort: str | None) -> str:
    return f"{engine}:{model}" + (f"@{effort}" if effort else "")


def _run_kind(ticket: M.Ticket, run: M.RunRecord) -> str:
    """Whose run it was, by the role orq gave it: an author that changed model keeps the author's role, so the
    change shows (v1 compared with the final author's model and lost the earlier runs)."""
    if run.role == "integrador":
        return CLOSER
    if run.role == SHADOW:
        return SHADOW
    author_role = ticket.author.role if ticket.author else None
    review_roles = {r.role for r in ticket.reviews}
    if author_role and run.role == author_role and run.role not in review_roles:
        return AUTHOR
    if run.role in review_roles and run.role != author_role:
        return REVIEWER
    if any(run.model == r.model and run.engine == r.engine for r in ticket.reviews):
        return REVIEWER
    if ticket.author and (run.role == author_role or run.model == ticket.author.model):
        return AUTHOR
    return OTHER


def run_facts(ticket: M.Ticket, usage: dict[str, dict] | None = None) -> list[RunFact]:
    """Each run of a ticket, with its own tokens and cost.

    agy runs written before orq 0.7.1 hold their conversation's totals: their share is the difference with the run
    before in the same conversation. What the mailbox did not keep of old runs (cache, thinking) comes from the
    usage database by agent id, read the same way."""
    from ..adapters.agy import run_tokens

    usage = usage or {}
    p = PARAMS
    seen: dict[str, tuple[int, ...]] = {}
    out = []
    for run in sorted(ticket.runs, key=lambda r: (r.started, r.agent_id)):
        row = usage.get(run.agent_id) or {}
        tokens_in, written = run.tokens_in or 0, run.tokens_out or 0
        cache = run.cache_read_tokens or int(row.get("cache_read_tokens") or 0)
        thinking = run.thinking_tokens or int(row.get("thinking_tokens") or 0)
        if run.engine == "agy":
            if run.tokens_total_in or run.tokens_total_out:
                totals = (run.tokens_total_in, run.tokens_total_out, run.tokens_total_cache, run.tokens_total_thinking)
            else:                                   # legacy: what was recorded is the conversation's total
                totals = (tokens_in, written, int(row.get("cache_read_tokens") or 0), int(row.get("thinking_tokens") or 0))
                tokens_in, written, cache, thinking = run_tokens(totals, seen.get(run.session_id or "", ()))
            if run.session_id:
                seen[run.session_id] = totals
            uncached = tokens_in                    # agy's input leaves the cache out
        else:
            uncached = max(0, tokens_in - cache)    # Claude's input includes it
            if run.engine == "claude":
                thinking = 0                        # already inside Claude's output
        cost = run_cost(run.engine, run.model, run.cost_usd, run.ok, uncached, written, cache, thinking)
        weighted = uncached + p["wt_cache"] * cache + p["wt_written"] * (written + thinking)
        waited = run.lock_wait_s if p["minutes_without_lock_wait"] else 0.0
        minutes = round(max(0.0, (run.ended or run.started) - run.started - waited) / 60, 2)
        out.append(RunFact(kind=_run_kind(ticket, run), label=label_of(run.engine, run.model, run.effort),
                           engine=run.engine, model=run.model, effort=run.effort, role=run.role, agent_id=run.agent_id,
                           minutes=minutes, uncached=uncached, cache=cache, written=written, thinking=thinking,
                           weighted=round(weighted), cost=cost.as_list(), cost_kinds=sorted(cost.kinds), ok=run.ok,
                           round=run.round, started=run.started))
    return out


def escalation_causes(ticket: M.Ticket) -> list[str]:
    """Why it stopped each time it escalated, from orq's own messages (core/scheduler.py)."""
    out = []
    for item in ticket.events:
        if item.state != M.ESCALATED or (item.note or "").startswith(M.GATES_AGAIN_NOTE):
            continue        # a repetition of its gates that failed again stopped for the person, not for its author
        low = (item.note or "").lower()
        if "pide permiso" in low:
            out.append("permiso")
        elif "no converge" in low or "rondas de corrección" in low:
            out.append("sin_acuerdo")
        elif "presupuesto" in low:
            out.append("presupuesto")
        elif "no pudo corregirlo" in low:
            out.append("no_corrige")
        elif "sin cambiar nada" in low or "no cambió nada" in low:
            out.append("sin_cambios")
        elif "choca" in low:
            out.append("conflicto")
        elif "pide que decidas" in low:
            out.append("revisor_pide_decidir")
        else:
            out.append("otro")
    return out


def verdict_facts(ticket: M.Ticket, verdicts: list[dict] | None = None) -> list[dict]:
    """Each review verdict. Blocking findings are blockers and majors whose citation orq verified; a verdict
    saved without its findings (before they were kept one by one) can only say how many were verified, so it
    counts them as blocking when it asked for changes and as none when it approved (v1 counted minors too)."""
    out = []
    for v in ticket.verdicts if verdicts is None else verdicts:
        if v.get("mode") == "asset":
            continue
        verdict = str(v.get("verdict") or "")
        items = v.get("items")
        if isinstance(items, list):
            blocking = sum(1 for i in items if i.get("severity") in BLOCKING and i.get("citation") == "ok")
            dismissed = sum(1 for i in items if i.get("severity") in BLOCKING and i.get("citation") == "ok"
                            and i.get("resolved"))
        else:
            blocking = int(v.get("verified") or 0) if verdict == "REQUEST_CHANGES" else 0
            dismissed = 0
        findings, verified = int(v.get("findings") or 0), int(v.get("verified") or 0)
        out.append({"reviewer": str(v.get("reviewer") or ""), "mode": v.get("mode"), "round": int(v.get("round") or 0),
                    "attempt": str(v.get("attempt") or ""),
                    "verdict": verdict, "findings": findings, "verified": verified,
                    "unverified": max(0, findings - verified), "blocking": blocking, "dismissed": dismissed,
                    "itemised": isinstance(items, list)})
    return out


def rework_count(ticket: M.Ticket, verdicts: list[dict]) -> int:
    """Corrections the author had to make: each verdict that asked for changes with blocking findings left after
    what the person dismissed, plus each gate that failed. (v1 counted round numbers, so a round reviewed twice
    counted once, and it held dismissed false alarms against the author.)"""
    asked = sum(1 for v in verdicts if v["verdict"] == "REQUEST_CHANGES" and v["blocking"] - v["dismissed"] > 0)
    # a repetition of its gates (orq ticket compuertas) is no turn of its author: not a correction
    gates = sum(len(_GATE_FAIL.findall(h.note or "")) for h in ticket.events
                if not (h.note or "").startswith(M.GATES_AGAIN_NOTE))
    return asked + gates


def ticket_facts(ticket: M.Ticket, diff: dict | None = None, usage: dict[str, dict] | None = None) -> dict:
    """Everything the metrics read about one ticket. ``diff`` stands in for ``ticket.diff`` when that was not
    recorded (tickets from before orq 0.7.1, measured afterwards from git)."""
    verdicts = verdict_facts(ticket)
    closed = ticket.events[-1].ts if ticket.events else ticket.updated
    return {
        "ticket": ticket.id, "kind": ticket.kind, "group": GROUP_BY_KIND.get(ticket.kind, ticket.kind),
        "state": ticket.state, "created": ticket.created, "closed": closed,
        "author": ticket.author.label() if ticket.author else None,
        "reviewers": [r.label() for r in ticket.reviews],
        "declared": ticket.difficulty, "created_by": ticket.created_by, "created_by_model": ticket.created_by_model,
        "prior": (ticket.prior or {}).get("band"),
        "criteria": len(ticket.acceptance_criteria), "brief_chars": len(ticket.brief or ""),
        "context_files": len(ticket.context_files),
        "diff": ticket.diff or diff,
        "rounds": ticket.round, "rework": rework_count(ticket, verdicts),
        "escalations": escalation_causes(ticket),
        "cancel_reason": ticket.cancel_reason, "merged": bool(ticket.merged_commit),
        "explored": dict(ticket.explored) if ticket.explored else None,
        "merged_commit": ticket.merged_commit, "fixes": list(ticket.fixes),
        "runs": [asdict(r) for r in run_facts(ticket, usage)],
        "verdicts": verdicts,
        "shadow": dict(ticket.shadow) if ticket.shadow else None,
        "shadow_verdicts": verdict_facts(ticket, ticket.shadow_verdicts),
    }


# -- metrics -------------------------------------------------------------------------------------------------------


def _is_doc(path: str) -> bool:
    from .review import _glob

    return any(_glob(path, pattern) for pattern in PARAMS["doc_globs"])


def code_size(diff: dict | None) -> tuple[int, int, int] | None:
    """(files of code, lines of code, files of documents) of a delivery; None with no diff."""
    if not diff:
        return None
    per_file = diff.get("lines")
    if isinstance(per_file, list) and per_file:
        code = [(p, a, d) for p, a, d in per_file if not _is_doc(p)]
        docs = len(per_file) - len(code)
        return len(code), sum(a + d for _, a, d in code), docs
    docs = sum(1 for p in diff.get("paths") or [] if _is_doc(p))
    return max(0, int(diff.get("files") or 0) - docs), int(diff.get("added") or 0) + int(diff.get("deleted") or 0), docs


def measured_band(facts: dict, risky: list[str] | None = None) -> tuple[str | None, int | None]:
    """Difficulty orq measures from the code that was delivered: (S/M/L, points), or (None, None) with no diff.
    The acceptance criteria are left out: the Maestro writes them (v1 gave them a point)."""
    from .review import _glob

    size = code_size(facts.get("diff"))
    if size is None:
        return None, None
    files, lines, docs = size
    if files == 0 and docs:
        lines = sum(a + d for _, a, d in (facts["diff"].get("lines") or [])) or lines
        files = docs                            # a delivery of documents only: measured as documents
    p = PARAMS
    points = sum(1 for step in p["lines_steps"] if lines > step) + sum(1 for step in p["files_steps"] if files > step)
    if risky and any(_glob(path, glob) for path in (facts["diff"].get("paths") or []) for glob in risky):
        points += p["risky_points"]
    band = "S" if points <= p["band_s_max"] else "M" if points <= p["band_m_max"] else "L"
    return band, points


def prior_band(ticket: M.Ticket, risky: list[str] | None = None, *, root: Path) -> dict:
    """Difficulty orq estimates when a ticket is created, without any diff (phase 3.3): ``{"band", "points",
    "paths", "modules", "risky"}``. It goes next to the declared one and the measured one, never in their place.
    ``root``: the project, to tell a path of ``--context`` from the part asked of it."""
    from .context import split_part
    from .exploracion import _touches, cited_paths

    p = PARAMS
    text = "\n".join([ticket.title, ticket.brief or "", *ticket.acceptance_criteria])
    context = [split_part(root, name, ticket.base)[0] for name in ticket.context_files]
    named: list[str] = []
    for path in [*context, *ticket.scope.allowed_write_globs, *cited_paths(text)]:
        path = path.replace("\\", "/").removeprefix("./")
        if path and path not in named and not _is_doc(path):
            named.append(path)
    modules = {"/".join(x.split("/")[:2]) if "/" in x else "." for x in named}
    points = (sum(1 for step in p["prior_files_steps"] if len(named) > step)
              + sum(1 for step in p["prior_modules_steps"] if len(modules) > step)
              + int(len(ticket.brief or "") > p["prior_brief_chars"])
              + int(len(ticket.acceptance_criteria) > p["prior_criteria"]))
    hit = next((x for x in named if risky and _touches(x, risky)), None)
    if hit:
        points += p["prior_risky_points"]
    band = "S" if points <= p["band_s_max"] else "M" if points <= p["band_m_max"] else "L"
    return {"band": band, "points": points, "paths": len(named), "modules": len(modules), "risky": hit}


def group_of(facts: dict) -> str:
    """Kind of work for the table; a code ticket that only delivered documents is «documentos»."""
    group = facts["group"]
    size = code_size(facts.get("diff"))
    if group in ("codigo", "pruebas") and size and size[0] == 0 and size[2] > 0:
        return "documentos"
    return group


def author_outcome(facts: dict, fixed_later: bool) -> dict:
    """How the author's work ended: ``{"scored", "success", "clean", "quality", "why"}``. Unscored tickets say why."""
    author_runs = [r for r in facts["runs"] if r["kind"] == AUTHOR]
    if not facts["author"] or not author_runs:
        return {"scored": False, "why": "sin autor"}
    rescued = rescued_of(facts)
    if rescued:
        # the explored attempt failed and orq gave the ticket back (v3): a failure of the explored configuration,
        # known when it was rescued; the second attempt is the Maestro's choice again and is not scored
        return {"scored": True, "success": False, "clean": False, "quality": 0.0, "why": "rescatado",
                "label": facts["explored"]["to"], "until": rescued["at"]}
    if len({r["label"] for r in author_runs}) > 1:
        return {"scored": False, "why": "cambió de modelo"}
    state = facts["state"]
    if state not in M.TERMINAL_STATES:
        return {"scored": False, "why": "abierto"}
    if state == M.CANCELLED and facts["cancel_reason"] != "calidad":
        return {"scored": False, "why": f"cancelado ({facts['cancel_reason'] or 'sin motivo'})"}
    if state == M.FAILED and not facts["merged"]:
        return {"scored": False, "why": "falló el proceso"}
    if state == M.CANCELLED:
        return {"scored": True, "success": False, "clean": False, "quality": 0.0, "why": "descartado por calidad"}
    if fixed_later:
        return {"scored": True, "success": False, "clean": False, "quality": PARAMS["quality_fixed_later"],
                "why": "corregido después"}
    p = PARAMS
    steps = p["quality_by_rework"]
    quality = steps[min(facts["rework"], len(steps) - 1)]
    own = [e for e in facts["escalations"] if e in AUTHOR_ESCALATIONS]
    if own:
        quality = min(quality, p["quality_escalated_cap"])
    clean = not own and facts["rework"] <= p["clean_max_rework"]
    return {"scored": True, "success": True, "clean": clean, "quality": quality,
            "why": "aceptado limpio" if clean else "aceptado con " + ("escalado" if own else "correcciones")}


def rescued_of(facts: dict) -> dict | None:
    """The rescue of an explored ticket (core/exploracion.py), if it was rescued."""
    explored = facts.get("explored") or {}
    rescued = explored.get("rescued")
    return rescued if explored.get("to") and rescued else None


def reviewer_outcomes(facts: dict, fixed_later: bool) -> list[dict]:
    """One per reviewer and ticket (v1 counted each round as a separate trial: one ticket's five rounds were n = 5).

    Wrong, as far as orq can tell, is: ending on an approval of what a later ticket corrected, what was reverted
    or what the person discarded for its quality; approving
    while another reviewer of the same round asked for changes with verified blocking findings; having at least
    half of its blocking findings dismissed (a false alarm); or asking for changes without a single verified
    citation (an unfounded alarm)."""
    verdicts = facts["verdicts"]
    p = PARAMS
    turned_out_bad = fixed_later or (facts["state"] == M.CANCELLED and facts["cancel_reason"] == "calidad")
    rescued = rescued_of(facts)
    # an explored attempt the Maestro discarded for its quality was bad too, for whoever approved it (v3)
    explored_bad = bool(rescued and rescued.get("why") == "calidad")
    out = []
    for reviewer in sorted({v["reviewer"] for v in verdicts}):
        mine = [v for v in verdicts if v["reviewer"] == reviewer]
        approvals = [v for v in mine if v["verdict"] == "APPROVE"]
        missed = any(w["reviewer"] != reviewer and w["round"] == v["round"] and w.get("attempt", "") == v.get("attempt", "")
                     and w["verdict"] == "REQUEST_CHANGES" and w["blocking"] - w["dismissed"] > 0
                     for v in approvals for w in verdicts)
        blocking = sum(v["blocking"] for v in mine)
        dismissed = sum(v["dismissed"] for v in mine)
        false_alarm = blocking > 0 and dismissed >= p["false_alarm_share"] * blocking
        unfounded = any(v["verdict"] == "REQUEST_CHANGES" and v["findings"] > 0 and v["verified"] == 0 for v in mine)
        false_approval = False
        for attempt, bad in (("explorado", explored_bad), ("", turned_out_bad)):
            in_attempt = [v for v in mine if v.get("attempt", "") == attempt]
            if in_attempt and bad and max(in_attempt, key=lambda v: v["round"])["verdict"] == "APPROVE":
                false_approval = True
        runs = [r for r in facts["runs"] if r["kind"] == REVIEWER and r["label"] == reviewer]
        out.append({"reviewer": reviewer, "verdicts": len(mine), "approve": bool(approvals),
                    "blocking": blocking, "dismissed": dismissed,
                    "findings": sum(v["findings"] for v in mine), "verified": sum(v["verified"] for v in mine),
                    "missed_vs_peer": missed, "false_approval": false_approval, "false_alarm": false_alarm,
                    "unfounded_alarm": unfounded,
                    "right": not (missed or false_approval or false_alarm or unfounded),
                    "minutes": round(sum(r["minutes"] for r in runs), 2), "runs": len(runs),
                    "failed_runs": sum(1 for r in runs if r["ok"] is False)})
    return out


def shadow_outcome(facts: dict, fixed_later: bool) -> dict | None:
    """How a shadow reviewer did on one ticket, against the real reviewer it followed, round by round (phase 3.2).

    An **omission** is approving a round where the real one asked for changes with verified blocking findings the
    person did not dismiss; an **extra alarm**, asking for changes with verified blocking findings where the real
    one approved (the real one is no oracle: it is shown, not held against it); **caught later**, blocking the
    last round the real one approved of work that was corrected or discarded afterwards. Right: no omission."""
    shadow = facts.get("shadow") or {}
    mine = facts.get("shadow_verdicts") or []
    if not shadow or not mine:
        return None
    real = [v for v in facts["verdicts"] if v["reviewer"] == shadow.get("of")]
    pairs = []
    for v in mine:
        twin = [w for w in real if w["round"] == v["round"] and w["attempt"] == v["attempt"]]
        if twin:
            pairs.append((v, twin[-1]))
    if not pairs:
        return None

    def blocks(v: dict) -> bool:
        return v["verdict"] == "REQUEST_CHANGES" and v["blocking"] - v["dismissed"] > 0

    omissions = sum(1 for v, w in pairs if v["verdict"] == "APPROVE" and blocks(w))
    extra = sum(1 for v, w in pairs if blocks(v) and w["verdict"] == "APPROVE")
    agree = sum(1 for v, w in pairs if v["verdict"] == w["verdict"])
    bad = fixed_later or (facts["state"] == M.CANCELLED and facts["cancel_reason"] == "calidad")
    last_v, last_w = max(pairs, key=lambda x: (x[0]["attempt"] == "", x[0]["round"]))
    runs = [r for r in facts["runs"] if r["kind"] == SHADOW]
    return {"reviewer": shadow["reviewer"], "of": shadow.get("of"), "rounds": len(pairs), "agree": agree,
            "omissions": omissions, "extra_alarms": extra,
            "caught_later": bool(bad and blocks(last_v) and last_w["verdict"] == "APPROVE"),
            "right": omissions == 0, "minutes": round(sum(r["minutes"] for r in runs), 2), "runs": len(runs),
            "failed_runs": sum(1 for r in runs if r["ok"] is False),
            "cost": [r["cost"] for r in runs], "cost_kinds": [r["cost_kinds"] for r in runs]}


def ticket_cost(facts: dict, until: float | None = None) -> tuple[Cost, float, float]:
    """What the author's work cost: its own runs plus the reviewers' runs after the first round, the price of
    each correction (v1 left those out). With the minutes and weighted tokens of the author's runs. ``until``
    keeps only the runs started before it (the explored attempt of a rescued ticket)."""
    total = Cost()
    seen_reviewer: set[str] = set()
    runs = [r for r in facts["runs"] if until is None or r["started"] < until]
    for r in sorted(runs, key=lambda x: x["started"]):
        extra_review = False
        if r["kind"] == REVIEWER:
            extra_review = (r["round"] or 0) > 0 if r["round"] is not None else r["label"] in seen_reviewer
            seen_reviewer.add(r["label"])
        if r["kind"] == AUTHOR or extra_review:
            total = total + Cost(r["cost"][0], r["cost"][1], set(r["cost_kinds"]))
    authors = [r for r in runs if r["kind"] == AUTHOR]
    return total, round(sum(r["minutes"] for r in authors), 2), sum(r["weighted"] for r in authors)


def wilson(successes: int, n: int, z: float | None = None) -> tuple[float, float]:
    """Wilson score interval of a rate: honest with few tickets, where a plain average is not."""
    if n == 0:
        return 0.0, 1.0
    z = PARAMS["z"] if z is None else z
    p = successes / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3)


def fisher_worse(k_ref: int, n_ref: int, k: int, n: int) -> float:
    """One-sided exact Fisher test: the probability of seeing the reference this far ahead (or more) if both
    had the same rate. Small means the candidate is really worse."""
    total, good = n_ref + n, k_ref + k
    denominator = math.comb(total, n_ref)
    tail = sum(math.comb(good, x) * math.comb(total - good, n_ref - x) for x in range(k_ref, min(good, n_ref) + 1))
    return tail / denominator


def _posterior(k: int, n: int, grid: list[float]) -> list[float]:
    logs = [k * math.log(c) + (n - k) * math.log(1 - c) for c in grid]
    top = max(logs)
    weights = [math.exp(x - top) for x in logs]
    total = sum(weights)
    return [w / total for w in weights]


def non_inferiority(k_ref: int, n_ref: int, k: int, n: int, margin: float | None = None) -> float:
    """P(candidate's rate ≥ reference's − margin), with uniform Beta priors, integrated on a fixed grid: exact
    and the same every time (no sampling)."""
    margin = PARAMS["ni_margin"] if margin is None else margin
    size = PARAMS["grid"]
    grid = [(i + 0.5) / size for i in range(size)]
    ref, cand = _posterior(k_ref, n_ref, grid), _posterior(k, n, grid)
    cumulative, running = [], 0.0
    for w in ref:
        running += w
        cumulative.append(running)
    probability = 0.0
    for i, w in enumerate(cand):
        # reference's rate at most the candidate's + margin: grid points j with grid[j] <= grid[i] + margin
        j = min(size - 1, int(math.floor((grid[i] + margin) * size - 0.5 + 1e-9)))
        if j >= 0:
            probability += w * cumulative[j]
    return round(probability, 4)


# -- the table -----------------------------------------------------------------------------------------------------


@dataclass
class Row:
    """One configuration in one cell of the table."""

    label: str
    papel: str
    n: int = 0                  # scored tickets
    mature: int = 0             # of those, old enough for a correction to have shown up
    clean_mature: int = 0
    successes: int = 0
    clean: int = 0
    quality: list[float] = field(default_factory=list)
    rework: list[int] = field(default_factory=list)
    minutes: list[float] = field(default_factory=list)
    weighted: list[float] = field(default_factory=list)
    cost: Cost = field(default_factory=Cost)
    runs: int = 0
    failed_runs: int = 0
    extra: dict = field(default_factory=dict)
    verdict: str = ""

    @property
    def rate(self) -> float:
        return round(self.clean_mature / self.mature, 3) if self.mature else 0.0

    @property
    def interval(self) -> tuple[float, float]:
        return wilson(self.clean_mature, self.mature)

    @property
    def quality_mean(self) -> float | None:
        return round(statistics.mean(self.quality), 3) if self.quality else None

    @property
    def rework_mean(self) -> float | None:
        return round(statistics.mean(self.rework), 2) if self.rework else None

    @property
    def minutes_median(self) -> float | None:
        return round(statistics.median(self.minutes), 1) if self.minutes else None

    def per_success(self) -> tuple[float | None, float | None]:
        """Cost per clean success: all it spent, failures included, over what came out clean."""
        if not self.clean:
            return None, None
        return (round(self.cost.low / self.clean, 4),
                None if self.cost.high is None else round(self.cost.high / self.clean, 4))

    def as_dict(self) -> dict:
        lo, hi = self.interval
        cps = self.per_success()
        kinds = self.cost.kinds
        if not kinds:
            cost_kind = None
        elif self.cost.real:
            cost_kind = "real"
        else:
            cost_kind = "incompleto" if self.cost.high is None else "estimado"
        return {"label": self.label, "n": self.n, "mature": self.mature, "clean_mature": self.clean_mature,
                "successes": self.successes, "clean": self.clean, "rate": self.rate, "interval": [lo, hi],
                "quality": self.quality_mean, "rework": self.rework_mean, "minutes": self.minutes_median,
                "weighted_k": round(statistics.median(self.weighted) / 1000) if self.weighted else None,
                "cost": self.cost.as_list(), "cost_per_success": list(cps),
                "cost_kind": cost_kind,
                "runs": self.runs, "failed_runs": self.failed_runs, "verdict": self.verdict, **self.extra}


def cheaper(c: Row, b: Row) -> tuple[bool, str]:
    """Whether ``c`` saves enough on cost per clean success over ``b``, at the worst edge of both bands, and is not
    much slower. Without an upper bound for ``c`` (no price, a run that did not say) it is never cheaper."""
    p = PARAMS
    c_low, c_high = c.per_success()
    b_low, _ = b.per_success()
    if c_high is None or b_low is None:
        return False, "coste sin cota"
    both_real = c.cost.real and b.cost.real
    if c_high > (1 - p["saving"]) * b_low:
        return False, "no ahorra lo bastante"
    if c.minutes_median and b.minutes_median and c.minutes_median > p["latency_ratio"] * b.minutes_median:
        return False, "demasiado lento"
    return True, "coste real" if both_real else "coste estimado"


def judge(rows: list[Row], judged: bool = True) -> None:
    """Each row's verdict against the reference of its cell, on mature tickets only. It only speaks when the
    exact tests allow it."""
    p = PARAMS
    for r in rows:
        if r.mature < p["min_n"]:
            r.verdict = f"pocos datos ({r.mature} maduros de {p['min_n']})"
    if not judged:
        for r in rows:
            if r.mature >= p["min_n"]:
                r.verdict = "solo descriptivo"
        return
    eligible = [r for r in rows if r.mature >= p["min_n"]]
    if not eligible:
        return
    if all(r.clean_mature == r.mature for r in eligible):
        for r in eligible:
            r.verdict = "nadie falla aquí: aún no distingue"
        return
    candidates = [r for r in eligible if r.mature >= p["min_n_reference"]]
    if not candidates:
        for r in eligible:
            r.verdict = f"sin referencia aún (nadie con {p['min_n_reference']} maduros)"
        return
    best = max(candidates, key=lambda r: (r.interval[0], r.mature, r.label))
    best.verdict = "referencia"
    for r in eligible:
        if r is best:
            continue
        drop = best.rate - r.rate
        if (r.mature >= p["min_n_worse"] and drop >= p["worse_drop"]
                and fisher_worse(best.clean_mature, best.mature, r.clean_mature, r.mature) < p["worse_p"]):
            r.verdict = "peor que la referencia"
            continue
        if r.mature >= p["min_n_cheaper"]:
            probability = non_inferiority(best.clean_mature, best.mature, r.clean_mature, r.mature)
            good = (probability >= p["ni_probability"]
                    and (r.quality_mean or 0) >= (best.quality_mean or 0) - p["quality_margin"]
                    and (r.rework_mean or 0) <= (best.rework_mean or 0) + p["rework_margin"])
            if good:
                saves, basis = cheaper(r, best)
                if saves:
                    r.verdict = f"igual de bueno y más barato ({basis})"
                    continue
        r.verdict = "sin diferencia clara"


# -- the evaluation ------------------------------------------------------------------------------------------------


def _diff_cache(state_dir: Path) -> Path:
    return state_dir / "evaluacion" / "diffs.json"


def _read_cache(state_dir: Path) -> dict:
    try:
        data = json.loads(_diff_cache(state_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data.get("diffs", {}) if isinstance(data, dict) and data.get("version") == DIFF_CACHE_VERSION else {}


def measure_old_diff(ticket: M.Ticket, root: Path, exclude: list[str]) -> dict | None:
    """Size of what an old ticket delivered or audited, from git, while its commits still exist."""
    from .gitops import _pathspec, parse_numstat
    from .worktrees import _git

    if ticket.kind in ("implement", "spike", "validator"):
        if ticket.delivered_commit and ticket.base:
            args = ["diff", "--numstat", f"{ticket.base}..{ticket.delivered_commit}"]
        elif ticket.merged_commit:
            args = ["show", "--numstat", "--format=", ticket.merged_commit]
        else:
            return None
    elif ticket.kind == "audit_only" and ticket.target:
        if ".." in ticket.target:
            args = ["diff", "--numstat", ticket.target]
        elif ticket.base:
            args = ["diff", "--numstat", f"{ticket.base}..{ticket.target}"]
        else:
            args = ["show", "--numstat", "--format=", ticket.target]
    else:
        return None
    try:
        code, out = _git(root, *args, *_pathspec(exclude))
    except OSError:
        return None
    return parse_numstat(out) if code == 0 and out.strip() else None


def reverted_commits(root: Path) -> set[str]:
    """Commits the project's history says were reverted (``git revert`` writes it in the message)."""
    from .worktrees import _git

    try:
        code, out = _git(root, "log", "--all", "--format=%B", "-n", "3000")
    except OSError:
        return set()
    return set(_REVERT.findall(out)) if code == 0 else set()


def _same_commit(a: str, b: str) -> bool:
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


@dataclass
class Evaluation:
    method: str
    fingerprint: str
    cut_off: float
    projects: list[str]
    tickets: int
    scored_authors: int
    scored_reviews: int
    unscored: dict[str, int]
    cells: dict[str, list[dict]]
    calibration: dict
    facts: list[dict]
    #: what orq explored (v3): ``{"explored", "rescued", "skipped", "causes": {...}}``
    exploration: dict = field(default_factory=dict)
    #: seeded exams per reviewer (phase 3.4): ``{label: {"n", "detected", "blocking", "kinds", "cost"}}``
    exams: dict = field(default_factory=dict)
    #: audits by the author's own laboratory (``--mismo-laboratorio``): counted apart, never scored for anyone
    not_independent: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


def _exams_of(profile, tickets: list[M.Ticket], since: float, cut_off: float, usage: dict, out: dict) -> None:
    """Grade the seeded exams this project gave (phase 3.4), per reviewer, into ``out``. An exam's answer is
    certain, so it needs no maturity."""
    from . import examenes

    try:
        answers = {e["id"]: e for e in examenes.load(profile.state_dir)}
    except OSError:
        return
    for t in tickets:
        if not t.exam or t.same_lab_audit or t.created < since or t.created > cut_off or t.exam not in answers:
            continue
        result = examenes.grade(answers[t.exam], t)
        if result is None or not result["reviewer"]:
            continue
        entry = out.setdefault(result["reviewer"], {"n": 0, "detected": 0, "blocking": 0, "findings": 0,
                                                    "others": 0, "kinds": {}, "cost": [0.0, 0.0], "minutes": 0.0})
        entry["n"] += 1
        entry["detected"] += int(result["detected"])
        entry["blocking"] += int(result["blocking"])
        entry["findings"] += result["findings"]
        entry["others"] += result["others"]
        kind = entry["kinds"].setdefault(result["kind"], [0, 0])
        kind[0] += int(result["detected"])
        kind[1] += 1
        total = Cost(entry["cost"][0], entry["cost"][1], set())
        for r in run_facts(t, usage):
            total = total + Cost(r.cost[0], r.cost[1], set(r.cost_kinds))
            entry["minutes"] = round(entry["minutes"] + r.minutes, 2)
        entry["cost"] = total.as_list()
        entry["interval"] = list(wilson(entry["detected"], entry["n"]))


def _collect(profile) -> tuple[list[M.Ticket], dict[str, dict]]:
    """The project's tickets and the diffs measured for old ones (cached, so later runs agree)."""
    from .mailbox import Mailbox, atomic_write_text

    tickets = sorted(Mailbox(profile.state_dir / "mailbox").list(), key=lambda t: t.id)
    cache = _read_cache(profile.state_dir)
    changed = False
    for t in tickets:
        if t.kind == "asset" or t.diff is not None or t.id in cache or t.state not in M.TERMINAL_STATES:
            continue
        cache[t.id] = measure_old_diff(t, profile.root, profile.review_exclude)     # None too: not looked up again
        changed = True
    if changed:
        try:
            _diff_cache(profile.state_dir).parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(_diff_cache(profile.state_dir),
                              json.dumps({"version": DIFF_CACHE_VERSION, "diffs": cache}, ensure_ascii=False, sort_keys=True))
        except OSError:
            pass
    return tickets, cache


def evaluate(profiles: list, since: float = 0.0, cut_off: float | None = None, usage: dict[str, dict] | None = None) -> Evaluation:
    """The whole evaluation of one or several projects' tickets, as of ``cut_off`` (now by default): tickets
    closed after it are left out, and those closed less than ``maturity_days`` before it are shown but not judged."""
    if cut_off is None:
        cut_off = time.time()
    if usage is None:
        from .usage import UsageDB
        usage = UsageDB().by_agent()
    mature_before = cut_off - PARAMS["maturity_days"] * 86400
    cells: dict[str, dict[str, Row]] = {}
    calibration: dict[str, dict] = {}
    all_facts: list[dict] = []
    unscored: dict[str, int] = {}
    exploration: dict = {"explored": 0, "rescued": 0, "skipped": 0, "causes": {}}
    exams: dict = {}
    scored_authors = scored_reviews = total = not_independent = 0

    def row(cell: str, label: str, papel: str) -> Row:
        return cells.setdefault(cell, {}).setdefault(label, Row(label=label, papel=papel))

    for profile in profiles:
        tickets, cache = _collect(profile)
        reverted = reverted_commits(profile.root) if any(t.merged_commit for t in tickets) else set()
        fixed_by: dict[str, list[str]] = {}
        for t in tickets:
            if t.created <= cut_off and not t.same_lab_audit:      # not independent: it corrects nobody's score
                for target in t.fixes:
                    fixed_by.setdefault(target, []).append(t.id)
        risky = list(getattr(profile.integrate, "risky", []) or [])
        _exams_of(profile, tickets, since, cut_off, usage, exams)
        for t in tickets:
            if t.kind == "asset" or t.exam or t.created < since or t.created > cut_off:
                continue
            if t.same_lab_audit:
                # not independent: its verdict is no review, for or against its auditor or whoever it audited
                not_independent += 1
                continue
            total += 1
            facts = ticket_facts(t, cache.get(t.id), usage)
            facts["project"] = profile.name
            band, points = measured_band(facts, risky)
            facts["measured"], facts["points"] = band, points
            group = group_of(facts)
            facts["table_group"] = group
            fixed_later = bool(fixed_by.get(t.id)) or any(_same_commit(facts["merged_commit"] or "", c) for c in reverted)
            facts["fixed_by"] = fixed_by.get(t.id, [])
            rescued = rescued_of(facts)
            explored = facts["explored"] or {}
            if explored.get("to"):
                exploration["explored"] += 1
            elif explored.get("skipped"):
                exploration["skipped"] += 1
            if rescued:
                exploration["rescued"] += 1
                exploration["causes"][rescued["why"]] = exploration["causes"].get(rescued["why"], 0) + 1
            # a rescued attempt ended when it was rescued: its 14 days count from then, as a success's count
            # from when it closed
            mature = (rescued["at"] if rescued else facts["closed"]) <= mature_before
            facts["mature"] = mature
            outcome = author_outcome(facts, fixed_later)
            facts["author_outcome"] = outcome
            # what is left out for its author for reasons that are nobody's work (open, a change of plan, orq
            # failing) is left out for its reviewers too: v1 kept their verdicts and one ticket gave one five
            left_out = (t.state not in M.TERMINAL_STATES or (t.state == M.CANCELLED and t.cancel_reason != "calidad")
                        or (t.state == M.FAILED and not t.merged_commit))
            reviews = [] if left_out else reviewer_outcomes(facts, fixed_later)
            facts["reviewer_outcomes"] = reviews
            shadow = None if left_out else shadow_outcome(facts, fixed_later)
            facts["shadow_outcome"] = shadow
            all_facts.append(facts)

            guesses = [(facts["created_by_model"] or facts["created_by"] or "?", facts["declared"]),
                       (PRIOR_WHO, facts["prior"])]
            for who, guess in guesses:
                if not (guess and band):
                    continue
                entry = calibration.setdefault(who, {"pairs": 0, "agree": 0, "diff": 0, "matrix": {}})
                entry["pairs"] += 1
                entry["agree"] += int(guess == band)
                entry["diff"] += "SML".index(guess) - "SML".index(band)
                key = f"{guess}->{band}"
                entry["matrix"][key] = entry["matrix"].get(key, 0) + 1

            if outcome["scored"]:
                scored_authors += 1
                until = outcome.get("until")
                cost, minutes, weighted = ticket_cost(facts, until)
                runs = [r for r in facts["runs"] if r["kind"] == AUTHOR and (until is None or r["started"] < until)]
                for cell in (f"{AUTHOR}|{group}|{band or '?'}", f"{AUTHOR}|{group}|todas"):
                    r = row(cell, outcome.get("label") or facts["author"], AUTHOR)
                    r.n += 1
                    if explored.get("to"):
                        r.extra["explored"] = r.extra.get("explored", 0) + 1
                        r.extra["rescued"] = r.extra.get("rescued", 0) + int(bool(rescued))
                    r.successes += int(outcome["success"])
                    r.clean += int(outcome["clean"])
                    if mature:
                        r.mature += 1
                        r.clean_mature += int(outcome["clean"])
                    r.quality.append(outcome["quality"])
                    r.rework.append(facts["rework"])
                    r.minutes.append(minutes)
                    r.weighted.append(weighted)
                    r.cost = r.cost + cost
                    r.runs += len(runs)
                    r.failed_runs += sum(1 for x in runs if x["ok"] is False)
            else:
                unscored[outcome["why"]] = unscored.get(outcome["why"], 0) + 1

            review_group = "revision" if group in ("codigo", "pruebas") else group
            if shadow:
                for cell in (f"{SHADOW}|{review_group}|{band or '?'}", f"{SHADOW}|{review_group}|todas"):
                    r = row(cell, shadow["reviewer"], SHADOW)
                    r.n += 1
                    r.clean += int(shadow["right"])
                    r.successes += int(shadow["right"])
                    if mature:
                        r.mature += 1
                        r.clean_mature += int(shadow["right"])
                    for key in ("rounds", "agree", "omissions", "extra_alarms"):
                        r.extra[key] = r.extra.get(key, 0) + shadow[key]
                    r.extra["caught_later"] = r.extra.get("caught_later", 0) + int(shadow["caught_later"])
                    r.minutes.append(shadow["minutes"])
                    for cost, kinds in zip(shadow["cost"], shadow["cost_kinds"]):
                        r.cost = r.cost + Cost(cost[0], cost[1], set(kinds))
                    r.runs += shadow["runs"]
                    r.failed_runs += shadow["failed_runs"]
            for verdict in reviews:
                scored_reviews += 1
                spent = [x for x in facts["runs"] if x["kind"] == REVIEWER and x["label"] == verdict["reviewer"]]
                for cell in (f"{REVIEWER}|{review_group}|{band or '?'}", f"{REVIEWER}|{review_group}|todas"):
                    r = row(cell, verdict["reviewer"], REVIEWER)
                    r.n += 1
                    r.clean += int(verdict["right"])
                    r.successes += int(verdict["right"])
                    if mature:
                        r.mature += 1
                        r.clean_mature += int(verdict["right"])
                    for key in ("approve", "missed_vs_peer", "false_approval", "false_alarm", "unfounded_alarm"):
                        r.extra[key] = r.extra.get(key, 0) + int(verdict[key])
                    for key in ("blocking", "dismissed", "findings", "verified", "verdicts"):
                        r.extra[key] = r.extra.get(key, 0) + verdict[key]
                    r.minutes.append(verdict["minutes"])
                    r.weighted.append(sum(x["weighted"] for x in spent))
                    for x in spent:
                        r.cost = r.cost + Cost(x["cost"][0], x["cost"][1], set(x["cost_kinds"]))
                    r.runs += verdict["runs"]
                    r.failed_runs += verdict["failed_runs"]

    table: dict[str, list[dict]] = {}
    for cell in sorted(cells):
        papel, group, band = cell.split("|")
        rows = sorted(cells[cell].values(), key=lambda r: r.label)
        # a shadow is only described: the real reviewer it is measured against is no oracle
        judged = band in BANDS and papel != SHADOW and (papel == AUTHOR or group in JUDGED_REVIEW_GROUPS)
        judge(rows, judged=judged)
        if band == "todas":
            for r in rows:
                if r.mature >= PARAMS["min_n"]:
                    r.verdict = "resumen: los veredictos van por banda"
        table[cell] = [r.as_dict() for r in sorted(rows, key=lambda r: (-r.interval[0], -r.mature, r.label))]
    for entry in calibration.values():
        entry["agreement"] = round(entry["agree"] / entry["pairs"], 3) if entry["pairs"] else None
        entry["bias"] = round(entry["diff"] / entry["pairs"], 3) if entry["pairs"] else None
    return Evaluation(method=METHOD, fingerprint=fingerprint(), cut_off=cut_off, projects=[p.name for p in profiles],
                      tickets=total, scored_authors=scored_authors, scored_reviews=scored_reviews,
                      unscored=dict(sorted(unscored.items())), cells=table,
                      calibration=dict(sorted(calibration.items())), facts=all_facts, exploration=exploration,
                      exams=dict(sorted(exams.items())), not_independent=not_independent)


def cost_per_success(profile, kind: str, labels: list[str]) -> list[str] | None:
    """What ``orq ranking`` says each configuration cost per clean success writing this kind of ticket in this
    project (every difficulty together), as text; None unless it knows it for all of them."""
    group = GROUP_BY_KIND.get(kind, kind)
    rows = {r["label"]: r for r in evaluate([profile]).cells.get(f"{AUTHOR}|{group}|todas", [])}
    out = []
    for label in labels:
        row = rows.get(label)
        low, high = row["cost_per_success"] if row else (None, None)
        if low is None or (high is None and not low):     # no clean success, or nothing priced
            return None
        estimated = "" if row["cost_kind"] == "real" else ", estimado"
        out.append(f"{_money([low, high])} por éxito en {row['n']} ticket{'' if row['n'] == 1 else 's'}{estimated}")
    return out


# -- text ----------------------------------------------------------------------------------------------------------


def _money(pair: list) -> str:
    low, high = pair
    if low is None:
        return "—"
    if high is None:
        return f"≥${low:.2f}"
    if abs(high - low) < 0.005:
        return f"${low:.2f}"
    return f"${low:.2f}–{high:.2f}"


def _explored(row: dict) -> str:
    """``3`` explored, ``3r1`` with one of them rescued; ``—`` none."""
    n = row.get("explored", 0)
    if not n:
        return "—"
    return f"{n}r{row['rescued']}" if row.get("rescued") else str(n)


def render(ev: Evaluation, summary_only: bool = False) -> str:
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(ev.cut_off))
    lines = [f"Evaluación de modelos · método {ev.method} ({ev.fingerprint}) · corte {when} · {', '.join(ev.projects)}",
             f"{ev.tickets} tickets (sin recursos de arte): {ev.scored_authors} con autor evaluable, "
             f"{ev.scored_reviews} revisiones evaluables (una por revisor y ticket). Solo se juzgan los tickets "
             f"cerrados hace {PARAMS['maturity_days']} días o más."]
    if ev.unscored:
        lines.append("Sin evaluar como autor: " + ", ".join(f"{k} {v}" for k, v in ev.unscored.items()) + ".")
    if ev.not_independent:
        lines.append(f"Auditorías NO independientes (mismo laboratorio, --mismo-laboratorio): {ev.not_independent}; "
                     f"aparte, sin contar en los tickets ni puntuar a nadie.")
    x = ev.exploration or {}
    if x.get("explored") or x.get("skipped"):
        share = x["rescued"] / x["explored"] if x.get("explored") else 0.0
        causes = ", ".join(f"{k} {v}" for k, v in sorted(x.get("causes", {}).items()))
        lines.append(f"Exploración: {x['explored']} tickets explorados, {x['rescued']} rescatados ({share:.0%}"
                     + (f": {causes}" if causes else "") + f"), {x['skipped']} sacados por el Maestro."
                     + (" Más del 30 % rescatados: conviene bajar [evaluacion] explorar." if share > 0.30 and x["explored"] >= 5 else ""))
    for cell, rows in ev.cells.items():
        papel, group, band = cell.split("|")
        if summary_only and band != "todas":
            continue
        lines += ["", f"## {papel} · {group} · " + ("todas las dificultades (resumen)" if band == "todas"
                                                       else f"dificultad {band}")]
        if papel == AUTHOR:
            lines.append(f"  {'motor:modelo@esfuerzo':<28} {'n':>3} {'madur.':>6} {'limpio':>7} {'int. 90 %':>10} "
                         f"{'calid.':>6} {'correc.':>7} {'fallos':>6} {'min':>6} {'WT(k)':>6} {'coste/éxito':>13} {'expl.':>5}  veredicto")
            for r in rows:
                lo, hi = r["interval"]
                lines.append(f"  {r['label']:<28} {r['n']:>3} {r['mature']:>6} {r['clean_mature']:>3}/{r['mature']:<3} "
                             f"{f'{lo:.0%}–{hi:.0%}':>10} {(r['quality'] or 0):>6.2f} {(r['rework'] or 0):>7.1f} "
                             f"{r['failed_runs']:>6} {(r['minutes'] or 0):>6.1f} {(r['weighted_k'] or 0):>6} "
                             f"{_money(r['cost_per_success']):>13} {_explored(r):>5}  {r['verdict']}")
        elif papel == SHADOW:
            lines.append(f"  {'motor:modelo@esfuerzo':<28} {'n':>3} {'madur.':>6} {'sin omis.':>9} {'rondas':>6} "
                         f"{'coincide':>8} {'omis.':>5} {'alarmas+':>8} {'vio luego':>9} {'min':>6} {'coste':>13}  veredicto")
            for r in rows:
                lines.append(f"  {r['label']:<28} {r['n']:>3} {r['mature']:>6} {r['clean_mature']:>4}/{r['mature']:<4} "
                             f"{r.get('rounds', 0):>6} {r.get('agree', 0):>8} {r.get('omissions', 0):>5} "
                             f"{r.get('extra_alarms', 0):>8} {r.get('caught_later', 0):>9} {(r['minutes'] or 0):>6.1f} "
                             f"{_money(r['cost']):>13}  {r['verdict']}")
        else:
            lines.append(f"  {'motor:modelo@esfuerzo':<28} {'n':>3} {'madur.':>6} {'acierto':>7} {'int. 90 %':>10} "
                         f"{'aprob.':>6} {'bloq.':>5} {'desc.':>5} {'cita%':>5} {'errores':>7} {'min':>6} {'coste':>13}  veredicto")
            for r in rows:
                lo, hi = r["interval"]
                errors = sum(r.get(k, 0) for k in ("false_approval", "missed_vs_peer", "false_alarm", "unfounded_alarm"))
                cite = f"{r.get('verified', 0) / r['findings']:.0%}" if r.get("findings") else "—"
                lines.append(f"  {r['label']:<28} {r['n']:>3} {r['mature']:>6} {r['clean_mature']:>3}/{r['mature']:<3} "
                             f"{f'{lo:.0%}–{hi:.0%}':>10} {r.get('approve', 0):>6} {r.get('blocking', 0):>5} "
                             f"{r.get('dismissed', 0):>5} {cite:>5} {errors:>7} {(r['minutes'] or 0):>6.1f} "
                             f"{_money(r['cost']):>13}  {r['verdict']}")
    if ev.exams:
        lines += ["", "## Exámenes sembrados (revisores): un fallo conocido metido a propósito en un commit real",
                  f"  {'motor:modelo@esfuerzo':<28} {'n':>3} {'detecta':>7} {'int. 90 %':>10} {'bloq.':>5} "
                  f"{'otros hall.':>11} {'min':>6} {'coste':>13}  por tipo"]
        for label, e in ev.exams.items():
            lo, hi = e.get("interval", [0.0, 1.0])
            kinds = " ".join(f"{k}:{d}/{n}" for k, (d, n) in sorted(e["kinds"].items()))
            lines.append(f"  {label:<28} {e['n']:>3} {e['detected']:>3}/{e['n']:<3} {f'{lo:.0%}–{hi:.0%}':>10} "
                         f"{e['blocking']:>5} {e['others']:>11} {e['minutes']:>6.1f} {_money(e['cost']):>13}  {kinds}")
    if ev.calibration:
        lines += ["", "## Dificultad que declara quien crea el ticket (y la previa de orq), frente a la que mide orq"]
        for who, entry in ev.calibration.items():
            bias = entry["bias"] or 0
            lean = "la sobreestima" if bias > 0.25 else "la subestima" if bias < -0.25 else "sin sesgo claro"
            lines.append(f"  {who:<30} {entry['pairs']:>3} tickets, coincide en {entry['agreement']:.0%}, "
                         f"desvío medio {bias:+.2f} ({lean})  " + " ".join(f"{k}:{v}" for k, v in sorted(entry["matrix"].items())))
    else:
        lines += ["", "Aún no hay tickets con dificultad declarada (--difficulty) y medida a la vez."]
    lines += ["", "Limpio (autor): aceptado, sin corrección posterior, sin escalado suyo y con 1 corrección como mucho. "
                  "Acierto (revisor, por ticket): no aprobó lo que luego se corrigió ni lo que otro revisor de la misma "
                  "ronda bloqueó, no le descartaron la mitad de sus bloqueantes y no pidió cambios sin una cita "
                  "verificada. Coste/éxito: todo lo gastado (fallos y rondas extra del revisor incluidos) entre los "
                  "éxitos limpios; ~ estimado con su banda, ≥ sin cota superior. Expl.: tickets que orq le dio por hash en "
                  "lugar de lo que pidió el Maestro (r: rescatados, cuentan como fracaso suyo). Sombra: un revisor "
                  "barato que revisa lo mismo a ciegas y no bloquea; omisión, aprobar una ronda que el revisor real "
                  "bloqueó; alarmas+, bloquear donde el real aprobó; vio luego, bloquear lo que se corrigió después. "
                  "Método: docs/evaluacion-modelos.md."]
    return "\n".join(lines)
