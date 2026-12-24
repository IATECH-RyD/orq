"""Deterministic exploration with rescue (evaluation method v3, phase 3.1; ``docs/evaluacion-modelos.md``).

The evaluation (core/evaluacion.py) can only compare what is used, and the Maestro chooses almost always the
dearest configuration. So orq gives a share of the tickets to the next rung down of the same laboratory, chosen
by a hash of the project and the ticket (the same ticket, the same answer: no one's judgement picks them), and
gives the ticket back to what the Maestro asked for if the cheaper one fails. Everything is written in the
ticket (``Ticket.explored``):

- ``{"bucket", "from", "to"}``: explored, ``to`` does it instead of ``from``;
- ``{"bucket", "from", "to": None, "skipped": "maestro"}``: it would have been explored and the Maestro took it
  out (``--no-explorar``); counted, so a habit of taking them out shows;
- ``"rescued": {"at", "why", "round", "branch", "worktree"}``: the explored attempt failed and the ticket went back
  to ``from``. The failure counts against ``to``; the second attempt is not exploration and is not scored.

The reviewer is never touched: the explored author is of the same laboratory, so the rule of the other
laboratory still holds.
"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path

from . import models as M

#: buckets of the hash: a share of 0.25 explores buckets 0..2499
BUCKETS = 10_000
#: kinds that may be explored: those that write code with a reviewer behind
KINDS = frozenset({"implement", "validator"})
#: declared difficulties that may be explored (an L is not the place to try a cheaper model)
DIFFICULTIES = frozenset({"S", "M"})
#: why an explored ticket goes back to what the Maestro asked for: escalations of the author's own doing. Not
#: «presupuesto»: the budget is the ticket's, and the rescue would stop on it again at once
RESCUE_ESCALATIONS = frozenset({"sin_acuerdo", "no_corrige", "sin_cambios"})
#: corrections (core/evaluacion.rework_count) that take an explored ticket back: two is already not clean
RESCUE_REWORK = 2

_CLAUDE_FULL = re.compile(r"^claude-(fable|opus|sonnet|haiku)(-\d+(-\d+)*)?$")
_PATHISH = re.compile(r"(?<![\w/\\.-])((?:[\w.-]+[/\\])+[\w.*-]+|[\w-]+\.[A-Za-z]\w{0,7})(?![\w/\\])")


def bucket(project: str, ticket_id: str) -> int:
    """Stable bucket of a ticket: sha256 of the project's name and the ticket's id."""
    digest = hashlib.sha256(f"{project}|{ticket_id.upper()}".encode("utf-8")).hexdigest()
    return int(digest[:12], 16) % BUCKETS


def _norm(engine: str, model: str) -> str:
    model = model.strip().lower()
    if engine == "claude":
        m = _CLAUDE_FULL.match(model)
        if m:
            return m.group(1)
    if engine == "agy":
        from .evaluacion import family
        return family(model)
    return model


def _key(label: str) -> tuple[str, str, str | None] | None:
    from ..config import MaestroSpec

    try:
        spec = MaestroSpec.parse(label)
    except ValueError:
        return None
    if spec is None:
        return None
    effort = spec.effort
    if effort is None:
        # agy names a concrete model with its effort (``gemini-4-neon-high``): read it from there
        m = re.search(r"-(low|medium|high|xhigh|max)$", spec.model.strip().lower())
        effort = m.group(1) if m else None
    return spec.engine, _norm(spec.engine, spec.model), effort


def next_rung(ladders: list[list[str]], label: str) -> str | None:
    """The rung below ``label`` in its laboratory's ladder; None when it is not on one, has no effort or is the
    last one."""
    wanted = _key(label)
    if wanted is None or wanted[2] is None:
        return None
    for ladder in ladders:
        keys = [_key(x) for x in ladder]
        for i, key in enumerate(keys):
            if key == wanted:
                return ladder[i + 1] if i + 1 < len(ladder) else None
    return None


def below_top(ladders: list[list[str]], label: str) -> str | None:
    """For a ``label`` that uses the model of a ladder's first rung, at any effort: the first rung of that ladder
    with another model. None when it heads no ladder or the whole ladder is that model."""
    wanted = _key(label)
    if wanted is None:
        return None
    for ladder in ladders:
        top = _key(ladder[0]) if ladder else None
        if top is not None and top[:2] == wanted[:2]:
            return next((x for x in ladder[1:] if (key := _key(x)) is not None and key[:2] != top[:2]), None)
    return None


def cited_paths(text: str) -> list[str]:
    """Paths a brief names (``src/a/b.py``, ``Assets/**``, ``README.md``), in a form globs can be matched with."""
    out = []
    for m in _PATHISH.finditer(text or ""):
        path = m.group(1).replace("\\", "/").removeprefix("./").rstrip(".")
        if path and path not in out and not path.replace(".", "").isdigit():
            out.append(path)
    return out


def _fixed(text: str) -> str:
    return re.split(r"[*?\[]", text, 1)[0].rstrip("/")


def _touches(path: str, patterns: list[str]) -> str | None:
    """The pattern that ``path`` (a path, a folder or a glob) may fall in, if any. Two globs touch when the fixed
    part of the pattern lies under the glob's (``src/**`` and ``src/nucleo/**``), or the glob's lies inside the
    pattern; one with no fixed part touches everything: when in doubt, the ticket is not explored."""
    from .review import _glob

    path = path.replace("\\", "/").removeprefix("./")
    is_glob = any(c in path for c in "*?[")
    fp = _fixed(path)
    for pattern in patterns:
        pattern = pattern.replace("\\", "/")
        fq = _fixed(pattern)
        if not is_glob:
            if _glob(path, pattern) or (fq and fq.startswith(path.rstrip("/") + "/")):
                return pattern
        elif not fp or not fq or fp == fq or fq.startswith(fp + "/"):
            return pattern                  # the glob reaches over the pattern's ground, or no one can tell
        elif fp.startswith(fq + "/") and (_glob(fp, pattern) or _glob(fp + "/x", pattern)):
            return pattern                  # the glob lies inside it (not so ``Assets/_P/**`` in ``Assets/[!_]*/**``)
    return None


def excluded(path: str, profile) -> str | None:
    """The pattern of ``nunca``, ``reserved`` or ``risky`` that ``path`` (or a glob) may fall in; None when none."""
    spec = profile.evaluacion
    return _touches(path, list(spec.nunca) + list(profile.integrate.reserved) + list(profile.integrate.risky))


def forbidden_by(ticket: M.Ticket, profile) -> str | None:
    """Why the ticket may not be explored for where it works: the first path that touches ``nunca``, ``reserved``
    or ``risky``; None when none does."""
    from .context import split_part

    text = "\n".join([ticket.title, ticket.brief or "", *ticket.acceptance_criteria])
    context = [split_part(profile.root, name, ticket.base)[0] for name in ticket.context_files]
    for path in [*context, *ticket.scope.allowed_write_globs, *cited_paths(text)]:
        hit = excluded(path, profile)
        if hit:
            return f"{path} cae en {hit}"
    return None


def open_explored(tickets: list[M.Ticket]) -> list[str]:
    """Explored tickets still at work: not closed, not waiting for the person, not rescued."""
    return [t.id for t in tickets if t.explored and t.explored.get("to") and not t.explored.get("rescued")
            and t.state not in M.TERMINAL_STATES and t.state != M.AWAITING_HUMAN]


def decide(ticket: M.Ticket, profile, open_tickets: list[M.Ticket]) -> tuple[dict | None, str]:
    """Whether a ticket about to be created is explored: (the ``explored`` record or None, why). Deterministic
    given the ticket, the profile and the explored tickets at work."""
    spec = profile.evaluacion
    if spec.explorar <= 0:
        return None, "exploración apagada"
    if ticket.kind not in KINDS or ticket.author is None:
        return None, f"un {ticket.kind} no se explora"
    n = bucket(profile.name, ticket.id)
    if n >= spec.explorar * BUCKETS:
        return None, f"no le toca (cubeta {n})"
    if ticket.difficulty not in DIFFICULTIES:
        return None, "solo S y M" if ticket.difficulty else "sin dificultad declarada"
    if (ticket.prior or {}).get("band") not in (None, *DIFFICULTIES):
        return None, f"parece grande antes de empezar (dificultad previa {ticket.prior['band']})"
    asked = ticket.author.label()
    to = next_rung(spec.escalones, asked)
    if to is None:
        return None, f"{asked} no tiene escalón por debajo"
    where = forbidden_by(ticket, profile)
    if where:
        return None, f"toca una ruta que no se explora ({where})"
    busy = open_explored(open_tickets)
    if len(busy) >= spec.max_abiertos:
        return None, f"ya hay {len(busy)} explorados en marcha ({', '.join(busy)})"
    return {"bucket": n, "from": asked, "to": to}, f"cubeta {n}"


#: kinds whose delivery a reviewer judges round by round: the ones a shadow reviewer can follow
SHADOW_KINDS = frozenset({"implement", "validator", "spike"})


def decide_shadow(ticket: M.Ticket, profile) -> tuple[dict | None, str]:
    """Whether a ticket about to be created gets a shadow reviewer (phase 3.2): the next rung down of its first
    reviewer's ladder, by a hash of its own (not the exploration's), so the two do not go together."""
    from .review import lab_rule_violation

    share = profile.evaluacion.sombra
    if share <= 0:
        return None, "sombra apagada"
    if ticket.kind not in SHADOW_KINDS or not ticket.reviews or ticket.author is None:
        return None, "sin revisión de código"
    n = bucket(profile.name, f"{ticket.id}|sombra")
    if n >= share * BUCKETS:
        return None, f"no le toca (cubeta {n})"
    real = ticket.reviews[0]
    shadow = next_rung(profile.evaluacion.escalones, real.label())
    if shadow is None:
        return None, f"{real.label()} no tiene escalón por debajo"
    from ..config import MaestroSpec
    if lab_rule_violation(ticket.author.model, MaestroSpec.parse(shadow).model):
        return None, "la sombra sería del laboratorio del autor"
    return {"bucket": n, "of": real.label(), "reviewer": shadow}, f"cubeta {n}"


def shadow_req(ticket: M.Ticket):
    """The shadow reviewer as an agent request: the real one's limits, a role of its own."""
    from ..config import MaestroSpec
    from .models import ReviewReq

    spec = MaestroSpec.parse(ticket.shadow["reviewer"])
    real = next((r for r in ticket.reviews if r.label() == ticket.shadow["of"]), ticket.reviews[0])
    return ReviewReq(**{**real.model_dump(), "engine": spec.engine, "model": spec.model, "effort": spec.effort,
                        "role": SHADOW_ROLE, "native_agent": None,
                        "timeout_min": min(real.timeout_min or 30, 30)})


#: the role a shadow reviewer's runs are recorded with
SHADOW_ROLE = "sombra"


def apply(ticket: M.Ticket, explored: dict) -> None:
    """Put the explored configuration in place of the author, keeping its role and limits."""
    from ..config import MaestroSpec

    spec = MaestroSpec.parse(explored["to"])
    ticket.author = ticket.author.model_copy(update={"engine": spec.engine, "model": spec.model, "effort": spec.effort})
    ticket.explored = dict(explored)


def why_line(explored: dict) -> str:
    """The line the Maestro reads: what orq changed and why."""
    if explored.get("skipped"):
        return (f"exploración: le tocaba {explored.get('would')} en lugar de {explored['from']}, "
                f"pero lo sacaste con --no-explorar (queda contado)")
    line = (f"exploración: lo hace {explored['to']} en lugar de {explored['from']} (cubeta {explored['bucket']}). "
            f"orq prueba así configuraciones más baratas para orq ranking; si falla, vuelve solo a {explored['from']}")
    rescued = explored.get("rescued")
    if rescued:
        line += (f". RESCATADO ({rescued['why']}): ahora lo hace {explored['from']}; el intento explorado está en la "
                 f"rama {rescued.get('branch') or '-'}")
    return line


def rescue_cause(ticket: M.Ticket) -> str | None:
    """Why an explored ticket must go back to what the Maestro asked for now, from what it just did; None when
    it need not (or was already rescued, or is not explored)."""
    from . import evaluacion

    explored = ticket.explored or {}
    if not explored.get("to") or explored.get("rescued"):
        return None
    if ticket.state == M.ESCALATED:
        last = next((h for h in reversed(ticket.events) if h.state == M.ESCALATED), None)
        if last is not None and (last.note or "").startswith(M.GATES_AGAIN_NOTE):
            return None     # its gates repeated by the person or the Maestro failed again: theirs to decide, not a rescue
        causes = evaluacion.escalation_causes(ticket)
        if causes and causes[-1] in RESCUE_ESCALATIONS:
            return causes[-1]
        return None
    if ticket.state == M.REWORK:
        if evaluacion.rework_count(ticket, evaluacion.verdict_facts(ticket)) >= RESCUE_REWORK:
            return "dos_correcciones"
    return None


def rescue(box, ticket_id: str, why: str, state_dir: Path, by: str = "orq") -> M.Ticket:
    """Give an explored ticket back to the configuration the Maestro asked for, in a new work folder and branch
    (the explored attempt stays in its own, untouched), and put it back in the queue."""
    from ..config import MaestroSpec
    from . import worktrees

    ticket = box.get(ticket_id)
    explored = dict(ticket.explored or {})
    spec = MaestroSpec.parse(explored["from"])
    old_branch = ticket.scope.branch or f"orq/{ticket.id.lower()}"
    explored["rescued"] = {"at": time.time(), "why": why, "round": ticket.round, "state": ticket.state,
                           "branch": old_branch if ticket.worktree else None, "worktree": ticket.worktree}
    ticket.explored = explored
    ticket.author = ticket.author.model_copy(update={"engine": spec.engine, "model": spec.model, "effort": spec.effort})
    for v in [*ticket.verdicts, *ticket.shadow_verdicts]:
        v.setdefault("attempt", "explorado")
    if ticket.worktree:
        # whoever rescues gives the state folder, not the profile: found from the explored attempt's own folder
        profile = worktrees.profile_of(state_dir, worktrees.main_checkout(Path(ticket.worktree)), ".")
        base = worktrees.base_dir(profile) if profile is not None else state_dir / "worktrees"
        ticket.worktree = str(base / f"{ticket.id}-rescate")
        ticket.scope.branch = f"{old_branch}-rescate"
    ticket.round = 0
    ticket.delivered_commit = None
    ticket.diff = None
    ticket.evidence, ticket.evidence_skipped = [], []
    ticket.merge_requested = False
    ticket.fresh_pending = None             # what the explored attempt had to correct is of the branch it leaves
    box.save(ticket)
    note = (f"rescate ({why}): {explored['to']} no lo sacó adelante y vuelve a la cola con {explored['from']}, "
            f"lo que pidió el Maestro" + (f"; su intento queda en la rama {old_branch}" if explored["rescued"]["branch"] else ""))
    return box.transition(ticket_id, M.QUEUED, note, by=by)
