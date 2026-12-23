"""Reassign a ticket to another engine or model, keeping its branch and respecting cross-lab review.

Origin: a ticket sat in PAUSED_QUOTA while another installed lab had margin; cancelling and recreating
it lost its id and history. Reassignment moves the ticket directly:

- allowed in every state except DONE, CANCELLED, MERGING, active states (PREPARING, AUTHORING, GATE,
  REVIEW, REWORK), AWAITING_HUMAN with merge_requested, or FAILED already merged, and only when no
  agent is working on it;
- accepts ``--agent``, ``--review``, or both (at least one); with only ``--review``, keeps the author
  and validates the cross-lab rule against it and any labs that already wrote on the branch;
- if the ticket already has a branch with prior work, the new author continues on that branch with a
  handoff section (commits on the branch, uncommitted changes, last delivery) because sessions cannot
  be resumed across engines;
- respects the cross-lab review rule against the new author AND every lab that already wrote on the
  ticket (previous author runs and commit signatures on the branch), auto-switching from the installed
  ladders when possible or refusing and asking for ``--review``;
- clears active exploration (``ticket.explored``) when the author changes so rescue cannot undo the
  reassignment and ranking does not blame the explored model;
- guards against races with the scheduler via a per-ticket lock and compare-and-swap on state/updated;
- when a ticket has been waiting in PAUSED_QUOTA for several days (started or not) and another
  installed lab has margin below its session stop limit, orq notifies the Maestro when autopilot is on,
  or offers «Reasignar a Y» to the person in «Te esperan» when autopilot is off.
"""

from __future__ import annotations

from collections import Counter
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from ..config import QUOTA_ENGINES, MaestroSpec, Profile
from . import catalog, deliveries, fleet, gitops, models as M
from .labs import GOOGLE, UNKNOWN, lab_name, lab_of, labs_signing
from .lock import pid_alive
from .mailbox import Mailbox
from .models import AgentReq, ReviewReq, Ticket
from .quota import POOL_ANTHROPIC, POOL_GEMINI, POOL_LABEL, QuotaBoard, pool_for
from .review import NOT_INDEPENDENT, audit_independence, authorship, commit_text, lab_rule_violation

#: states in which a ticket may be reassigned (everything except DONE, CANCELLED, MERGING and ACTIVE_STATES)
ALLOWED_STATES = frozenset({
    M.DRAFT,
    M.QUEUED,
    M.PAUSED_QUOTA,
    M.WAITING_LOCK,
    M.ESCALATED,
    M.INTERRUPTED,
    M.FAILED,
    M.AWAITING_HUMAN,
})

#: engines with a quota not listed in default ladders, tried last (matches cli.FALLBACK_REVIEWERS)
FALLBACK_REVIEWERS = ("codex:codex@high",)

#: minimum time a ticket must sit in PAUSED_QUOTA before suggesting reassignment to another lab (days)
PAUSED_QUOTA_MIN_DAYS = 2.0

#: roles in ``ticket.runs`` that do not count as authoring code on the branch
_NON_AUTHOR_ROLES = frozenset({"revisor", "auditor", "sombra", "integrador"})


class ReassignError(Exception):
    """The ticket cannot be reassigned as requested; the message is for the person or Maestro."""


@dataclass
class ReassignResult:
    ticket: Ticket
    before: str
    after: str
    reviews_changed: bool = False
    auto_review: str | None = None
    warning: str = ""
    summary: str = ""


@dataclass
class QuotaSuggestion:
    """A PAUSED_QUOTA ticket waiting for days that another installed lab can take right now."""

    ticket_id: str
    from_label: str
    to_label: str
    agent: str
    engine: str
    model: str
    effort: str | None
    lab: str
    target: str = "author"
    started: bool = False
    paused_days: float = 0.0

    def notice_text(self) -> str:
        if self.target == "review":
            return f"{self.ticket_id} espera cuota de {self.from_label} (revisor); {self.to_label} tiene margen: puedes reasignar su revisor"
        base = f"{self.ticket_id} espera cuota de {self.from_label}; {self.to_label} tiene margen: puedes reasignarlo"
        if self.started:
            return f"{base} (seguirá sobre su rama con el relevo de lo hecho)"
        return base

    def maestro_text(self) -> str:
        flag = "--review" if self.target == "review" else "--agent"
        return (f"[aviso de orq] {self.notice_text()} "
                f"(`orq ticket reasignar {self.ticket_id} {flag} {self.agent} "
                f'--motivo "espera cuota de {self.from_label}"`).')

    def waiting_for(self) -> dict:
        label = (f"Espera cuota de {self.from_label} (revisor); {self.to_label} tiene margen"
                 if self.target == "review"
                 else f"Espera cuota de {self.from_label}; {self.to_label} tiene margen")
        return {
            "kind": "quota_reassign",
            "label": label,
            "action": "reassign_suggested",
            "from_label": self.from_label,
            "to_label": self.to_label,
            "agent": self.agent,
            "target": self.target,
            "started": self.started,
            "days": round(self.paused_days, 1),
        }


# -- helpers ------------------------------------------------------------------


def first_agent(ticket: Ticket) -> AgentReq | None:
    if ticket.kind in ("audit_only", "spec_review"):
        return ticket.reviews[0] if ticket.reviews else ticket.author
    return ticket.author or (ticket.reviews[0] if ticket.reviews else None)


def quota_label(engine: str, model: str) -> str:
    """Readable name of the quota/lab for notices: Anthropic, Gemini, Codex, or the lab name."""
    if engine == "claude":
        return POOL_LABEL[POOL_ANTHROPIC]
    if engine == "codex":
        return "Codex"
    if engine == "agy" and lab_of(model) == GOOGLE:
        return POOL_LABEL[POOL_GEMINI]
    return POOL_LABEL.get(pool_for(engine, model), lab_name(lab_of(model)))


def _installed_engines(installed: set[str] | list[str] | None = None) -> set[str]:
    if installed is not None:
        return set(installed)
    return set(catalog.installed_quota_engines())


@contextmanager
def _ticket_lock(state_dir: Path, ticket_id: str, timeout_s: float = 2.0) -> Iterator[None]:
    """Cross-process exclusive lock for mutating one ticket safely."""
    lock_dir = Path(state_dir) / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    path = lock_dir / f"ticket-{ticket_id}.lock"
    deadline = time.monotonic() + timeout_s
    acquired = False
    while True:
        try:
            fd = os.open(os.fspath(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            finally:
                os.close(fd)
            acquired = True
            break
        except FileExistsError:
            stale = False
            try:
                stat = path.stat()
                text = path.read_text(encoding="utf-8", errors="replace").strip()
                holder = int(text) if text.isdigit() else 0
                if holder and holder != os.getpid() and not pid_alive(holder):
                    stale = True
                elif time.time() - stat.st_mtime > 30:
                    stale = True
            except OSError:
                continue
            if stale:
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            if time.monotonic() >= deadline:
                raise ReassignError(f"{ticket_id}: otro proceso está cambiando este ticket ahora; vuelve a intentarlo.")
            time.sleep(0.02)
    try:
        yield
    finally:
        if acquired:
            try:
                path.unlink()
            except OSError:
                pass


def working_now(ticket: Ticket, state_dir: Path, *, hub=None, scheduler=None) -> str | None:
    """Why an agent is currently working on ``ticket``, or None when none is."""
    from .scheduler import claimed_elsewhere

    if scheduler is not None and ticket.id in getattr(scheduler, "active", {}):
        return "hay un agente trabajando en él ahora"
    if hub is not None:
        for view in hub.fleet.agents.values():
            if view.ticket_id == ticket.id and view.live:
                return f"hay un agente trabajando en él ahora ({view.role})"
    if ticket.id in claimed_elsewhere(state_dir):
        return "otro proceso de orq lo está trabajando ahora"
    fleet_file = Path(state_dir) / "fleet.json"
    try:
        data = json.loads(fleet_file.read_text(encoding="utf-8"))
        if time.time() - float(data.get("ts") or 0) < 15:
            for agent in data.get("agents") or []:
                if agent.get("ticket") == ticket.id and agent.get("state") in fleet.LIVE_STATES:
                    return f"hay un agente trabajando en él ahora ({agent.get('role') or 'agente'})"
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def _parse_agent(text: str, role: str, *, base: AgentReq | None = None) -> AgentReq:
    try:
        spec = MaestroSpec.parse(text)
    except ValueError as exc:
        raise ReassignError(str(exc)) from exc
    if spec is None:
        raise ReassignError("falta el agente: usa motor:modelo[@esfuerzo]")
    problem = catalog.model_problem(spec.engine, spec.model)
    if problem:
        raise ReassignError(problem)
    extra: dict = {}
    if base is not None:
        extra = {
            "native_agent": base.native_agent,
            "max_turns": base.max_turns,
            "max_budget_usd": base.max_budget_usd,
            "timeout_min": base.timeout_min,
        }
    return AgentReq(engine=spec.engine, model=spec.model, effort=spec.effort, role=role, **extra)


# -- cross-lab review independence across author handoffs ---------------------


def prior_author_models(ticket: Ticket) -> list[str]:
    """Distinct models that already worked as author on ``ticket`` (from ``ticket.runs``)."""
    if ticket.kind in ("audit_only", "spec_review"):
        return []
    review_roles = {r.role for r in ticket.reviews} | _NON_AUTHOR_ROLES
    author_role = ticket.author.role if ticket.author else "autor"
    review_roles.discard(author_role)
    review_roles.discard("autor")
    seen: list[str] = []
    for run in ticket.runs:
        if run.role in review_roles or not run.model:
            continue
        if run.model not in seen:
            seen.append(run.model)
    return seen


def _commit_bodies(root: Path, target: str, base: str, limit: int = 40) -> list[str]:
    """Individual commit messages in ``base..target``, newest first. Empty when git cannot say."""
    exe = shutil.which("git")
    if not exe:
        return []
    argv = [exe, "-C", str(root), "log", f"-{limit}", "--format=%B%x00", f"{base}..{target}"]
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if done.returncode != 0:
        return []
    return [chunk.strip() for chunk in done.stdout.split("\x00") if chunk.strip()]


def branch_signed_labs(
    root: Path,
    ticket: Ticket,
    *,
    head: str | None = None,
    base: str | None = None,
    state_dir: Path | None = None,
) -> dict[str, str]:
    """Labs signing the ticket's own commits on its branch (``base..head``), excluding brought validators."""
    base_ref = base or ticket.base
    target = head or ticket.scope.branch or (f"orq/{ticket.id.lower()}" if ticket.worktree else None)
    if not base_ref or not target:
        return {}
    if not ticket.brought:
        return labs_signing(commit_text(root, target, base_ref))
    own = _commit_bodies(root, target, base_ref)
    if not own:
        return {}
    if state_dir is not None:
        box = Mailbox(Path(state_dir) / "mailbox")
        skip: Counter[str] = Counter()
        for vid in ticket.brought:
            try:
                other = box.get(vid)
            except Exception:
                continue
            v_target = other.delivered_commit or other.scope.branch
            if other.base and v_target:
                skip.update(_commit_bodies(root, v_target, other.base))
        if skip:
            filtered: list[str] = []
            for body in own:
                if skip[body] > 0:
                    skip[body] -= 1
                else:
                    filtered.append(body)
            own = filtered
    return labs_signing("\n\n".join(own))


def review_lab_conflict(
    author_model: str | None,
    reviewer_model: str,
    prior_models: list[str] | None = None,
    signed: dict[str, str] | None = None,
) -> str | None:
    """Why ``reviewer_model`` cannot independently review work by ``author_model``, ``prior_models`` or ``signed``."""
    if author_model:
        problem, _ = authorship(author_model, reviewer_model, {})
        if problem:
            return problem
    else:
        problem, _ = authorship(None, reviewer_model, {})
        if problem:
            return problem
    if signed:
        problem, _ = authorship(None, reviewer_model, signed)
        if problem:
            return problem
    rev_lab = lab_of(reviewer_model)
    for prev in prior_models or []:
        if prev == author_model:
            continue
        prev_lab = lab_of(prev)
        if prev_lab == UNKNOWN:
            problem = lab_rule_violation(prev, reviewer_model)
            if problem:
                return problem
        elif prev_lab == rev_lab:
            return (
                f"el revisor ({reviewer_model}) es del mismo laboratorio que un autor anterior del ticket "
                f"({prev}): {lab_name(rev_lab)}. Elige un modelo de otro laboratorio."
            )
    return None


def check_review_independence(
    profile: Profile,
    ticket: Ticket,
    author_model: str,
    reviewer_model: str,
    *,
    head: str | None = None,
    base: str | None = None,
    git_root: Path | None = None,
) -> tuple[str | None, str]:
    """Check cross-lab independence for a review of ``ticket`` including prior authors and branch commits."""
    prior = prior_author_models(ticket)
    signed = branch_signed_labs(git_root or profile.root, ticket, head=head, base=base, state_dir=profile.state_dir)
    problem = review_lab_conflict(author_model, reviewer_model, prior, signed)
    if problem:
        return problem, "sin comprobar"
    _, independence = authorship(author_model, reviewer_model, {})
    author_lab = lab_of(author_model)
    extra_labs = [
        lab_name(lab)
        for lab in dict.fromkeys([*(lab_of(m) for m in prior), *signed.keys()])
        if lab != UNKNOWN and lab != author_lab
    ]
    if extra_labs:
        independence = (
            f"comprobada: escribió {author_model} ({lab_name(author_lab)}) "
            f"y antes {', '.join(extra_labs)}, revisa {reviewer_model} ({lab_name(lab_of(reviewer_model))})"
        )
    return None, independence


def default_cross_reviewer(
    profile: Profile,
    author_model: str,
    *,
    prior_models: list[str] | None = None,
    signed: dict[str, str] | None = None,
    installed_engines: set[str] | list[str] | None = None,
) -> str | None:
    """First installed reviewer independent of ``author_model``, ``prior_models`` and ``signed``."""
    installed = _installed_engines(installed_engines)
    for ladder in [*profile.evaluacion.escalones, list(FALLBACK_REVIEWERS)]:
        for label in ladder:
            try:
                spec = MaestroSpec.parse(label)
            except ValueError:
                continue
            if spec is None:
                continue
            if review_lab_conflict(author_model, spec.model, prior_models, signed):
                continue
            if spec.engine in installed and catalog.model_problem(spec.engine, spec.model) is None:
                return label
    return None


# -- reassign -----------------------------------------------------------------


def reassign(
    profile: Profile,
    box: Mailbox,
    ticket_id: str,
    agent: str | None = None,
    *,
    reviews: list[str] | None = None,
    motivo: str = "",
    by: str = "humano",
    hub=None,
    scheduler=None,
    auto_review: bool = True,
    installed_engines: set[str] | list[str] | None = None,
) -> ReassignResult:
    """Reassign ``ticket_id``'s author and/or reviewer(s), persisting and queuing it safely."""
    agent_text = (agent or "").strip()
    reviews_in = [str(r).strip() for r in (reviews or []) if r and str(r).strip()]
    if not agent_text and not reviews_in:
        raise ReassignError("Indica al menos --agent <motor:modelo[@esfuerzo]> o --review <motor:modelo[@esfuerzo]>.")

    tid = ticket_id.strip().upper()
    ticket = box.get(tid)
    seen_state = ticket.state
    seen_updated = ticket.updated

    if ticket.kind == "asset":
        raise ReassignError(f"{ticket.id} es un ticket asset (lo genera ComfyUI): no tiene agente que reasignar.")
    if ticket.state not in ALLOWED_STATES:
        raise ReassignError(
            f"{ticket.id} está {ticket.state_label()}: solo se puede reasignar si no está cerrado, integrándose ni en marcha."
        )
    if ticket.merge_requested:
        raise ReassignError(f"{ticket.id} tiene la integración pedida: no se puede reasignar.")
    if ticket.merged_commit:
        raise ReassignError(f"{ticket.id} ya fue integrado: no se puede reasignar.")
    busy = working_now(ticket, profile.state_dir, hub=hub, scheduler=scheduler)
    if busy:
        raise ReassignError(f"{ticket.id}: no se puede reasignar porque {busy}.")

    reviews_changed = False
    author_changed = False
    auto_review_label: str | None = None
    warning = ""
    drop_shadow = False
    drop_explored = False
    new_author = ticket.author
    new_reviews = list(ticket.reviews)

    if ticket.kind in ("audit_only", "spec_review"):
        if agent_text and reviews_in:
            raise ReassignError(f"{ticket.id} es {ticket.kind}: indica solo --agent o --review, no ambos.")
        if not agent_text and len(reviews_in) > 1:
            raise ReassignError(f"{ticket.id} es {ticket.kind}: admite un único revisor.")
        target_spec = agent_text or reviews_in[0]
        current = ticket.reviews[0] if ticket.reviews else ticket.author
        before = current.label() if current else "nadie"
        role = current.role if current else ("revisor" if ticket.kind == "spec_review" else "auditor")
        new_req = _parse_agent(target_spec, role, base=current)
        spec_kind = ticket.kind == "spec_review"
        signed = {} if ticket.reviewed_model else labs_signing(commit_text(
            profile.root, None if spec_kind else ticket.target, ticket.base, ticket.target if spec_kind else None))
        # a same-lab audit stays one (its mark is never taken off): any lab may audit it; an independent audit is
        # another ticket
        problem, _ = audit_independence(ticket.same_lab_audit, ticket.reviewed_model, new_req.model, signed)
        if problem:
            raise ReassignError(problem)
        after = new_req.label()
        if after == before:
            raise ReassignError(f"{ticket.id} ya está asignado a {after}.")
        mode = "spec_review" if spec_kind else "blind_audit"
        new_reviews = [ReviewReq(**{**new_req.model_dump(), "mode": mode})]
        reviews_changed = True
    else:
        current = ticket.author
        prior_models = prior_author_models(ticket)
        signed = branch_signed_labs(profile.root, ticket, state_dir=profile.state_dir)

        if agent_text:
            role = current.role if current else ("investigador" if ticket.kind == "research" else "autor")
            new_author = _parse_agent(agent_text, role, base=current)
            author_changed = new_author.label() != (current.label() if current else "")
        else:
            new_author = current
            author_changed = False

        author_model = new_author.model if new_author else None

        if reviews_in:
            built: list[ReviewReq] = []
            default_mode = ticket.reviews[0].mode if ticket.reviews else "blind_audit"
            default_role = ticket.reviews[0].role if ticket.reviews else "auditor"
            for text in reviews_in:
                rev_req = _parse_agent(text, default_role)
                problem = review_lab_conflict(author_model, rev_req.model, prior_models, signed)
                if problem:
                    raise ReassignError(problem)
                built.append(ReviewReq(**{**rev_req.model_dump(), "mode": default_mode}))
            new_reviews = built
            reviews_changed = [r.label() for r in new_reviews] != [r.label() for r in ticket.reviews]
        elif ticket.reviews and agent_text:
            conflict = next(
                (c for r in ticket.reviews if (c := review_lab_conflict(author_model, r.model, prior_models, signed))),
                None,
            )
            if conflict:
                chosen = (
                    default_cross_reviewer(
                        profile, author_model,
                        prior_models=prior_models, signed=signed, installed_engines=installed_engines,
                    )
                    if (auto_review and author_model) else None
                )
                if chosen is None:
                    raise ReassignError(
                        f"{conflict} Indica un revisor de otro laboratorio con --review <motor:modelo@esfuerzo>."
                    )
                rev_req = _parse_agent(chosen, ticket.reviews[0].role or "auditor")
                new_reviews = [ReviewReq(**{**rev_req.model_dump(), "mode": ticket.reviews[0].mode})]
                reviews_changed = True
                auto_review_label = chosen
                warning = (f"Aviso: el revisor anterior era del mismo laboratorio que {new_author.label()}; "
                           f"se cambió a {chosen} (otro laboratorio). Puedes indicar otro con --review.")

        if not author_changed and not reviews_changed:
            if agent_text:
                raise ReassignError(f"{ticket.id} ya está asignado a {new_author.label() if new_author else agent_text}.")
            raise ReassignError(
                f"{ticket.id} ya tiene asignado ese revisor ({', '.join(r.label() for r in ticket.reviews)})."
            )

        if ticket.shadow:
            try:
                shadow_spec = MaestroSpec.parse(str(ticket.shadow.get("reviewer") or ""))
            except ValueError:
                shadow_spec = None
            if (
                reviews_changed
                or shadow_spec is None
                or review_lab_conflict(author_model, shadow_spec.model, prior_models, signed)
            ):
                drop_shadow = True

        if author_changed and ticket.explored and ticket.explored.get("to") and not ticket.explored.get("rescued"):
            drop_explored = True

        if author_changed:
            before = current.label() if current else "nadie"
            after = new_author.label() if new_author else "nadie"
        else:
            before = ", ".join(r.label() for r in ticket.reviews) or "ninguno"
            after = ", ".join(r.label() for r in new_reviews)

    clean_motivo = " ".join((motivo or "").split())[:400]
    if ticket.kind in ("audit_only", "spec_review") or author_changed:
        note = f"reasignado de {before} a {after}: {clean_motivo}" if clean_motivo else f"reasignado de {before} a {after}"
        if ticket.same_lab_audit:
            note += f" (sigue siendo una auditoría {NOT_INDEPENDENT})"
        if ticket.kind not in ("audit_only", "spec_review") and reviews_changed and new_reviews:
            note += f" (revisor: {', '.join(r.label() for r in new_reviews)})"
        summary = f"{ticket.id} reasignado de {before} a {after}" + (
            f" (revisor: {', '.join(r.label() for r in new_reviews)})"
            if ticket.kind not in ("audit_only", "spec_review") and reviews_changed and new_reviews
            else ""
        ) + "."
    else:
        note = (
            f"revisor reasignado de {before} a {after}: {clean_motivo}"
            if clean_motivo else f"revisor reasignado de {before} a {after}"
        )
        summary = f"{ticket.id}: revisor reasignado de {before} a {after}."

    with _ticket_lock(profile.state_dir, tid):
        fresh = box.get(tid)
        if fresh.state != seen_state or fresh.updated != seen_updated:
            raise ReassignError(
                f"{fresh.id} cambió mientras se reasignaba (ahora está {fresh.state_label()}): "
                "vuelve a intentarlo si todavía hace falta."
            )
        busy = working_now(fresh, profile.state_dir, hub=hub, scheduler=scheduler)
        if busy:
            raise ReassignError(f"{fresh.id}: no se puede reasignar porque {busy}.")
        target_state = M.DRAFT if fresh.state == M.DRAFT else M.QUEUED
        if target_state != fresh.state and target_state not in M.TRANSITIONS.get(fresh.state, set()):
            raise ReassignError(f"{fresh.id}: no se puede pasar de {fresh.state} a {target_state}.")

        if fresh.kind in ("audit_only", "spec_review"):
            fresh.reviews = new_reviews
            fresh.reassigned = {
                "at": time.time(),
                "from": before,
                "to": after,
                "motivo": clean_motivo,
                "by": by,
            }
        else:
            fresh.author = new_author
            fresh.reviews = new_reviews
            if drop_shadow:
                fresh.shadow = None
            if author_changed:
                record: dict = {
                    "at": time.time(),
                    "from": before,
                    "to": after,
                    "motivo": clean_motivo,
                    "by": by,
                }
                if drop_explored and fresh.explored:
                    record["dropped_explored"] = dict(fresh.explored)
                    fresh.explored = None
                fresh.reassigned = record

        if fresh.state == M.AWAITING_HUMAN:
            fresh.merge_requested = False
            fresh.delivered_commit = None
        fresh.state = target_state
        fresh.gates_again = False       # a ticket queued to repeat only its gates: the new agent gets its turn
        fresh.history.append(M.HistoryItem(state=target_state, by=by, note=note))
        saved = box.save(fresh)

    return ReassignResult(
        ticket=saved,
        before=before,
        after=after,
        reviews_changed=reviews_changed,
        auto_review=auto_review_label,
        warning=warning,
        summary=summary,
    )


# -- branch handoff for a reassigned author -----------------------------------


def _latest_author_delivery(state_dir: Path, ticket: Ticket) -> tuple[str, str]:
    """(filename, text) of the previous author's latest delivery, or ("", "") if none."""
    folder = deliveries.folder(state_dir)
    candidates: list[Path] = []
    if folder.is_dir():
        candidates = sorted(
            folder.glob(f"{ticket.id}-autor-r*.md"),
            key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
        )
    if candidates:
        last = candidates[-1]
        try:
            return last.name, last.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            pass
    if ticket.delivery:
        path = Path(ticket.delivery)
        if path.is_file() and "-revisor-" not in path.name and "-auditor-" not in path.name:
            try:
                return path.name, path.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                pass
    if ticket.result_summary:
        return "resumen anterior", ticket.result_summary.strip()
    return "", ""


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + "\n… (truncado)"


class HandoffError(Exception):
    """The handoff of a correction in a clean session would be missing a part: the correction resumes instead."""


async def _git_out(worktree: Path, *args: str, keep_indent: bool = False, strict: bool = False) -> str:
    code, out, err = await gitops.git(worktree, *args, timeout=30)
    if code != 0:
        if strict:
            raise HandoffError(f"git {args[0]} terminó con código {code}: {(err or out or '').strip()[:160]}")
        return ""
    return out.rstrip().lstrip("\n") if keep_indent else out.strip()


async def _branch_view(worktree: Path, base: str | None, *log_args: str) -> tuple[str, str]:
    """(git log of the branch over ``base`` with ``log_args``, uncommitted changes in the folder); what a new session
    of an author sees of the work already on its branch: the handoff of a reassignment and that of a clean correction."""
    log_text = status_text = ""
    if worktree.exists():
        if base:
            log_text = await _git_out(worktree, "log", "--no-color", *log_args, f"{base}..HEAD")
        lines = await gitops.status_porcelain(worktree)
        status_text = "\n".join(lines[:50]).strip()
    return log_text, status_text


async def handoff_section(ticket: Ticket, worktree: Path, base: str | None, state_dir: Path) -> str:
    """Context of prior work on the ticket's branch when a reassigned author takes over.

    Empty when the ticket was not reassigned or had no previous commits, changes or deliveries.
    """
    info = ticket.reassigned
    if not info:
        return ""
    log_text, status_text = await _branch_view(worktree, base, "-n", "20", "--format=%h %s", "--stat")
    delivery_name, delivery_text = _latest_author_delivery(state_dir, ticket)
    last_verdict = ticket.verdicts[-1] if ticket.verdicts else None
    has_verdict = isinstance(last_verdict, dict) and last_verdict.get("verdict") == "REQUEST_CHANGES"
    if not (log_text or status_text or delivery_text or has_verdict or ticket.runs):
        return ""

    prev = info.get("from") or "el autor anterior"
    curr = info.get("to") or (ticket.author.label() if ticket.author else "este agente")
    motivo = info.get("motivo") or ""
    branch = ticket.scope.branch or f"orq/{ticket.id.lower()}"
    parts = [
        "## Trabajo previo en esta rama (ticket reasignado)",
        (f"Este ticket fue reasignado de `{prev}` a `{curr}`"
         + (f" ({motivo})" if motivo else "")
         + f". Sigues sobre la misma rama `{branch}` sin retomar la sesión del autor anterior: "
           "revisa lo que ya está hecho y completa o corrige lo que falte sin empezar de cero."),
    ]
    if log_text:
        parts.append(f"### Commits en la rama\n```\n{_clip(log_text, 3500)}\n```")
    if status_text:
        parts.append(f"### Cambios sin confirmar en la carpeta\n```\n{_clip(status_text, 1500)}\n```")
    if delivery_text:
        parts.append(f"### Última entrega del autor anterior ({delivery_name})\n{_clip(delivery_text, 3000)}")
    if has_verdict:
        summary = str(last_verdict.get("summary") or "").strip()
        findings = [i for i in (last_verdict.get("items") or []) if isinstance(i, dict) and not i.get("resolved")]
        lines = [f"Último veredicto ({last_verdict.get('reviewer', 'revisor')}): REQUEST_CHANGES. {summary}".strip()]
        for item in findings[:10]:
            where = f"{item.get('file')}:{item.get('line')}" if item.get("line") else item.get("file") or ""
            lines.append(f"- [{item.get('severity', '?')}] {where} {item.get('problem', '')}".strip())
        parts.append("### Última revisión pendiente\n" + "\n".join(lines))
    return "\n\n".join(parts) + "\n"


#: the heading of the handoff of a correction in a clean session (``fresh_section``)
FRESH_HEADING = "## Dónde estás (corrección en sesión limpia)"


async def fresh_section(ticket: Ticket, worktree: Path, base: str | None, state_dir: Path, why: str,
                        read_tokens: int) -> str:
    """The handoff of an author's correction in a clean session (``[limits] fresh_correction_at``): its own last
    delivery as it is in deliveries, the commits and the summary of changes of its branch over ``base``, what is
    uncommitted, and ``why`` it corrects (the gate that failed, the reviewer's findings or the notes, whole). It goes
    after its full brief, in the same message. The same parts as a reassignment's handoff, said to the same author.

    Raises ``HandoffError`` when a part would be missing, so that the correction resumes its conversation instead
    of starting clean on a handoff that says less than it seems: no folder or base, a git command that fails, a
    branch without commits of its own over its base (nothing delivered), or no delivery file of its author."""
    if not base or not worktree.exists():
        raise HandoffError("no está su carpeta de trabajo o su base")
    log_text = await _git_out(worktree, "log", "--no-color", "--oneline", "-n", "40", f"{base}..HEAD", strict=True)
    if not log_text:
        raise HandoffError("su rama no trae commits sobre su base: no entregó trabajo que corregir")
    stat_text = await _git_out(worktree, "diff", "--no-color", "--stat", base, "HEAD", keep_indent=True, strict=True)
    status_text = "\n".join((await gitops.status_porcelain(worktree))[:50]).strip()
    delivery_name, delivery_text = _latest_author_delivery(state_dir, ticket)
    if not delivery_text or delivery_name == "resumen anterior":
        raise HandoffError("no está el archivo de su última entrega")
    branch = ticket.scope.branch or f"orq/{ticket.id.lower()}"
    parts = [
        FRESH_HEADING,
        (f"Ya trabajaste en este ticket y entregaste: tu trabajo está en la rama `{branch}`, en esta misma carpeta. "
         f"Tu conversación anterior ya era grande (leía unos {read_tokens // 1000} k tokens por llamada), así que "
         "orq no la retoma: sigues en una sesión limpia con el encargo de arriba y este relevo. No empieces de cero: "
         "lo que ya está en la rama es tuyo. Lee solo lo que necesites para corregir lo que se pide al final."),
    ]
    if delivery_text:
        parts.append(f"### Tu última entrega ({delivery_name})\n{_clip(delivery_text, 12000)}")
    if log_text:
        parts.append(f"### Commits en tu rama\n```\n{_clip(log_text, 3500)}\n```")
    if stat_text:
        parts.append(f"### Cambios de tu rama sobre su base\n```\n{_clip(stat_text, 3500)}\n```")
    if status_text:
        parts.append(f"### Cambios sin confirmar en la carpeta\n```\n{_clip(status_text, 1500)}\n```")
    parts.append("### Qué hay que corregir\n" + why.strip())
    return "\n\n".join(parts) + "\n"


# -- quota margin suggestions & autopilot watch -------------------------------


def paused_since(ticket: Ticket) -> float | None:
    """Timestamp when ``ticket`` entered its current PAUSED_QUOTA pause, or None."""
    if ticket.state != M.PAUSED_QUOTA:
        return None
    since: float | None = None
    for item in reversed(ticket.history):
        if item.state == M.PAUSED_QUOTA:
            since = item.ts
        elif since is not None:
            break
    return since if since is not None else ticket.updated


def has_margin(board: QuotaBoard, profile: Profile, engine: str, model: str, *, now: float | None = None) -> bool:
    """True when ``engine:model`` is below this session's stop limit and not blocked."""
    if engine == "ollama":
        return True
    stop = profile.stop_for(engine)
    if engine == "codex":
        pool = board.pools.get("codex")
        if pool is None:
            return True
        if pool.retry_at > (now or time.time()):
            return False
        worst = pool.worst()
        if worst is None:
            return True
        _, window = worst
        return window.status in ("allowed", "allowed_warning") and window.used < 1.0 and window.used < stop
    ok, _ = board.can_dispatch(engine, model, stop)
    return ok


def _state_before_pause(ticket: Ticket) -> str | None:
    """History state immediately preceding the trailing PAUSED_QUOTA stretch, or None."""
    seen_pause = False
    for item in reversed(ticket.history):
        if item.state == M.PAUSED_QUOTA:
            seen_pause = True
        elif seen_pause:
            return item.state
    return None


def paused_agent(ticket: Ticket) -> tuple[AgentReq | None, str]:
    """``(agent, target)`` that caused ``ticket``'s current PAUSED_QUOTA, where ``target`` is ``author`` or ``review``."""
    if ticket.kind in ("audit_only", "spec_review"):
        return (ticket.reviews[0] if ticket.reviews else ticket.author), "review"
    review_roles = {r.role for r in ticket.reviews} | {"revisor", "auditor"}
    author_role = ticket.author.role if ticket.author else "autor"
    review_roles.discard(author_role)
    review_roles.discard("autor")
    own_runs = [r for r in ticket.runs if r.role not in ("sombra", "integrador")]
    if own_runs and own_runs[-1].ok is False:
        last = own_runs[-1]
        if last.role in review_roles:
            matched = next(
                (r for r in ticket.reviews if r.engine == last.engine and r.model == last.model),
                next((r for r in ticket.reviews if r.role == last.role), None),
            )
            if matched is None:
                matched = AgentReq(engine=last.engine, model=last.model, effort=last.effort, role=last.role)
            return matched, "review"
        return (
            ticket.author or AgentReq(engine=last.engine, model=last.model, effort=last.effort, role=last.role),
            "author",
        )
    if _state_before_pause(ticket) == M.REVIEW and ticket.reviews:
        return ticket.reviews[0], "review"
    return first_agent(ticket), "author"


def _reviewable_after(profile: Profile, ticket: Ticket, new_author: str, prior: list[str], signed: dict[str, str],
                      installed_engines) -> bool:
    """Whether, with ``new_author`` writing the ticket, its reviewers (or a default one) are still of another lab
    than everyone who wrote it: what ``reassign()`` will demand."""
    reviews = [r for r in ticket.reviews if r.model]
    if reviews and all(not review_lab_conflict(new_author, r.model, prior, signed) for r in reviews):
        return True
    return default_cross_reviewer(profile, new_author, prior_models=prior, signed=signed,
                                  installed_engines=installed_engines) is not None


def quota_suggestion(
    ticket: Ticket,
    profile: Profile,
    board: QuotaBoard,
    *,
    installed_engines: set[str] | list[str] | None = None,
    now: float | None = None,
    min_days: float = PAUSED_QUOTA_MIN_DAYS,
) -> QuotaSuggestion | None:
    """When a ticket has waited in PAUSED_QUOTA for ``min_days``, its paused lab still has no margin,
    and another installed lab has margin, suggest reassigning that role (author or reviewer)."""
    if ticket.state != M.PAUSED_QUOTA or ticket.kind == "asset":
        return None
    now_ts = time.time() if now is None else now
    since = paused_since(ticket)
    if since is None or (now_ts - since) < min_days * 86400:
        return None
    req, target = paused_agent(ticket)
    if req is None:
        return None
    # With auto-resume off, a ticket can stay in PAUSED_QUOTA after its own lab's window has reset: no need to reassign.
    if has_margin(board, profile, req.engine, req.model, now=now_ts):
        return None
    current_lab = req.lab
    installed = _installed_engines(installed_engines) & set(QUOTA_ENGINES)
    if not installed:
        return None

    started = bool(ticket.runs)
    paused_days = max(0.0, (now_ts - since) / 86400.0)
    review_kind = ticket.kind in ("audit_only", "spec_review")
    prior_models = prior_author_models(ticket)
    signed = {} if review_kind else branch_signed_labs(profile.root, ticket, state_dir=profile.state_dir)
    author_model = ticket.author.model if ticket.author else None
    # who already wrote it (its runs) stays among its authors after a move: the reviewer must differ from them all
    after_move = prior_models
    for ladder in [*profile.evaluacion.escalones, list(FALLBACK_REVIEWERS)]:
        for label in ladder:
            try:
                spec = MaestroSpec.parse(label)
            except ValueError:
                continue
            if spec is None or spec.engine not in installed:
                continue
            if spec.lab == UNKNOWN or spec.lab == current_lab:
                continue
            if ticket.kind in ("audit_only", "spec_review"):
                if (ticket.reviewed_model and not ticket.same_lab_audit
                        and lab_rule_violation(ticket.reviewed_model, spec.model)):
                    continue
            elif target == "review":
                if review_lab_conflict(author_model, spec.model, prior_models, signed):
                    continue
            elif not review_kind and not _reviewable_after(profile, ticket, spec.model, after_move, signed, installed_engines):
                continue                    # moving the author there would leave no reviewer of another lab (T-024)
            if catalog.model_problem(spec.engine, spec.model) is not None:
                continue
            if not has_margin(board, profile, spec.engine, spec.model, now=now_ts):
                continue
            return QuotaSuggestion(
                ticket_id=ticket.id,
                from_label=quota_label(req.engine, req.model),
                to_label=quota_label(spec.engine, spec.model),
                agent=spec.label(),
                engine=spec.engine,
                model=spec.model,
                effort=spec.effort,
                lab=spec.lab,
                target=target,
                started=started,
                paused_days=paused_days,
            )
    return None


class QuotaReassignWatch:
    """With autopilot on, tells the Maestro once when a PAUSED_QUOTA ticket has waited days and another lab has margin."""

    def __init__(self, hub, maestro: Callable[[], object | None] | None = None,
                 *, min_days: float = PAUSED_QUOTA_MIN_DAYS) -> None:
        self.hub = hub
        self._maestro = maestro
        self.min_days = min_days
        self.told: dict[str, tuple[str, str]] = {}

    def _target_maestro(self):
        session = getattr(self.hub, "maestro_session", None)
        if session is None and self._maestro is not None:
            session = self._maestro()
        if session is None or not callable(getattr(session, "send", None)):
            return None
        if hasattr(session, "run") and getattr(session, "run", None) is None:
            return None
        return session

    def tick(self, *, installed_engines: set[str] | list[str] | None = None, now: float | None = None) -> list[QuotaSuggestion]:
        from .autopilot import autopilot

        tickets = self.hub.mailbox.list()
        paused_ids = {t.id for t in tickets if t.state == M.PAUSED_QUOTA}
        for tid in list(self.told):
            if tid not in paused_ids:
                del self.told[tid]
        if not autopilot(self.hub):
            # the app shows it in «Te esperan» (bridge._quota_alt); the TUI and the log get a note, once
            for ticket in tickets:
                sug = quota_suggestion(ticket, self.hub.profile, self.hub.quota,
                                       installed_engines=installed_engines, now=now, min_days=self.min_days)
                if sug is None:
                    continue
                key = (sug.target, sug.from_label, sug.to_label)
                if self.told.get(ticket.id) != key:
                    self.told[ticket.id] = key
                    self.hub.note(sug.notice_text())
            return []
        maestro = self._target_maestro()
        sent: list[QuotaSuggestion] = []
        for ticket in tickets:
            sug = quota_suggestion(
                ticket, self.hub.profile, self.hub.quota,
                installed_engines=installed_engines, now=now, min_days=self.min_days,
            )
            if sug is None:
                continue
            key = (sug.target, sug.from_label, sug.to_label)
            if self.told.get(ticket.id) == key:
                continue
            if maestro is None:
                continue
            self.told[ticket.id] = key
            self.hub.note(sug.notice_text())
            # days have passed already: it can travel with the next notice (core/avisos.py)
            self.hub.avisos.add(sug.maestro_text(), urgent=False)
            sent.append(sug)
        return sent
