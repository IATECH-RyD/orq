"""Reassigning a ticket to another engine or model (T-018 / T-024): CLI, optional --agent / --review,
allowed states, cross-lab review across prior authors/commits, branch handoff, exploration cleanup,
concurrency/CAS guard, PERSON_ONLY/MAESTRO_ONLY rules, quota-margin alerts and the phone bridge op."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import deliver_notices, git

from orq import cli
from orq.adapters import agy as agy_adapter, claude as claude_adapter
from orq.adapters.base import MAESTRO_ONLY, PERSON_ONLY
from orq.config import load_profile
from orq.core import avisos, catalog, deliveries,evaluacion, exploracion, gitops, maestro as maestro_mod, models as M, reassign as R
from orq.core.autopilot import set_autopilot
from orq.core.hub import Hub
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, HistoryItem, ReviewReq, RunRecord, Ticket
from orq.core.quota import POOL_ANTHROPIC, POOL_GEMINI, Pool, Window
from orq.core.scheduler import Scheduler, claim_tickets
from orq.rc.bridge import ticket_actions

from test_rc import bridge_for, give, paired_phone


def _box(repo: Path) -> Mailbox:
    return Mailbox(load_profile(repo).state_dir / "mailbox")


def _make_ticket(
    repo: Path,
    tid: str = "T-001",
    *,
    kind: str = "implement",
    state: str = M.PAUSED_QUOTA,
    author: AgentReq | None = None,
    reviews: list[ReviewReq] | None = None,
    runs: list[RunRecord] | None = None,
    history_ts: float | None = None,
    merge_requested: bool = False,
    merged_commit: str | None = None,
    delivered_commit: str | None = None,
    explored: dict | None = None,
) -> Ticket:
    box = _box(repo)
    if author is None and kind not in ("audit_only", "spec_review", "asset"):
        author = AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor")
    if reviews is None and kind == "implement":
        reviews = [ReviewReq(engine="claude", model="opus", effort="high", role="auditor")]
    ts = time.time() if history_ts is None else history_ts
    ticket = Ticket(
        id=tid,
        kind=kind,
        title="Cambiar flujo",
        brief="Implementar la mejora pedida.",
        state=state,
        author=author,
        reviews=reviews or [],
        runs=runs or [],
        merge_requested=merge_requested,
        merged_commit=merged_commit,
        delivered_commit=delivered_commit,
        explored=explored,
        history=[HistoryItem(ts=ts, state=state, note="inicio")],
    )
    return box.create(ticket)


@pytest.fixture
def both_installed(monkeypatch):
    monkeypatch.setattr(catalog, "installed_quota_engines", lambda max_age_s=300: ["claude", "agy"])
    monkeypatch.setattr(catalog, "model_problem", lambda engine, model: None)


# -- 1. CLI flags (--agent optional, --review, at least one) ------------------


def test_reassign_requires_agent_or_review_and_supports_review_only(repo, both_installed, monkeypatch, capsys):
    monkeypatch.delenv("ORQ_MODE", raising=False)
    _make_ticket(repo, "T-001", state=M.QUEUED)

    # Neither --agent nor --review -> rejected
    rc = cli.main(["ticket", "reasignar", "T-001", "-C", str(repo)])
    assert rc == 2
    assert "--agent" in capsys.readouterr().err

    # Only --review from same lab as kept author (agy / Google) -> rejected
    rc = cli.main(["ticket", "reasignar", "T-001", "--review", "agy:gemini-3.8-flash", "-C", str(repo)])
    assert rc == 2
    assert "mismo laboratorio" in capsys.readouterr().err

    # Only --review from another lab -> keeps author, updates reviewer, does not trigger author handoff
    rc = cli.main([
        "ticket", "reasignar", "T-001",
        "--review", "codex:codex@high",
        "--motivo", "revisor de Anthropic sin cuota",
        "-C", str(repo),
    ])
    assert rc == 0
    out = capsys.readouterr().out
    assert "revisor reasignado de claude:opus@high a codex:codex@high" in out
    updated = _box(repo).get("T-001")
    assert updated.state == M.QUEUED
    assert updated.author is not None and updated.author.label() == "agy:gemini-4-neon@high"
    assert [r.label() for r in updated.reviews] == ["codex:codex@high"]
    assert updated.reassigned is None
    assert "revisor reasignado de claude:opus@high a codex:codex@high: revisor de Anthropic sin cuota" in updated.history[-1].note


# -- 2. Allowed and rejected states & active-agent guard ----------------------


@pytest.mark.parametrize("state", [
    M.QUEUED, M.PAUSED_QUOTA, M.WAITING_LOCK,
    M.ESCALATED, M.INTERRUPTED, M.FAILED, M.AWAITING_HUMAN,
])
def test_allowed_states_reassign_and_queue_with_history(repo, both_installed, state, monkeypatch, capsys):
    monkeypatch.delenv("ORQ_MODE", raising=False)
    _make_ticket(
        repo, "T-001", state=state,
        reviews=[ReviewReq(engine="codex", model="codex", effort="high")],
        delivered_commit="abc1234" if state == M.AWAITING_HUMAN else None,
    )

    rc = cli.main([
        "ticket", "reasignar", "T-001",
        "--agent", "claude:opus@high",
        "--motivo", "Gemini al 86 %",
        "-C", str(repo),
    ])
    assert rc == 0
    out = capsys.readouterr().out
    assert "T-001 reasignado de agy:gemini-4-neon@high a claude:opus@high" in out

    ticket = _box(repo).get("T-001")
    assert ticket.state == M.QUEUED
    assert ticket.delivered_commit is None
    assert ticket.author is not None and ticket.author.label() == "claude:opus@high"
    assert ticket.history[-1].by == "humano"
    assert ticket.history[-1].note == "reasignado de agy:gemini-4-neon@high a claude:opus@high: Gemini al 86 %"


def test_draft_stays_draft_after_reassignment(repo, both_installed, monkeypatch, capsys):
    monkeypatch.delenv("ORQ_MODE", raising=False)
    _make_ticket(
        repo, "T-001", state=M.DRAFT,
        reviews=[ReviewReq(engine="codex", model="codex", effort="high")],
    )

    # Reassigning the author of a DRAFT keeps it in DRAFT (does not auto-queue it)
    rc = cli.main(["ticket", "reasignar", "T-001", "--agent", "claude:opus@high", "--motivo", "mejor Claude", "-C", str(repo)])
    assert rc == 0
    t = _box(repo).get("T-001")
    assert t.state == M.DRAFT
    assert t.author is not None and t.author.label() == "claude:opus@high"
    assert t.history[-1].state == M.DRAFT
    assert "reasignado de agy:gemini-4-neon@high a claude:opus@high: mejor Claude" in t.history[-1].note

    # Reassigning only --review on a DRAFT also keeps it in DRAFT
    rc = cli.main(["ticket", "reasignar", "T-001", "--review", "agy:gemini-4-neon@high", "-C", str(repo)])
    assert rc == 0
    t = _box(repo).get("T-001")
    assert t.state == M.DRAFT
    assert [r.label() for r in t.reviews] == ["agy:gemini-4-neon@high"]
    assert t.history[-1].state == M.DRAFT


@pytest.mark.parametrize("state", [
    M.PREPARING, M.AUTHORING, M.GATE, M.REVIEW, M.REWORK,
    M.MERGING, M.DONE, M.CANCELLED,
])
def test_rejected_states_cannot_be_reassigned(repo, both_installed, state, monkeypatch, capsys):
    monkeypatch.delenv("ORQ_MODE", raising=False)
    _make_ticket(repo, "T-001", state=state)

    rc = cli.main(["ticket", "reasignar", "T-001", "--agent", "claude:sonnet@medium", "-C", str(repo)])
    assert rc == 2
    err = capsys.readouterr().err
    assert "solo se puede reasignar" in err
    ticket = _box(repo).get("T-001")
    assert ticket.state == state
    assert ticket.author is not None and ticket.author.label() == "agy:gemini-4-neon@high"


def test_merge_requested_and_already_merged_are_rejected(repo, both_installed):
    profile = load_profile(repo)
    box = _box(repo)
    _make_ticket(repo, "T-001", state=M.AWAITING_HUMAN, merge_requested=True)
    with pytest.raises(R.ReassignError, match="integración pedida"):
        R.reassign(profile, box, "T-001", "claude:opus@high")

    _make_ticket(repo, "T-002", state=M.FAILED, merged_commit="deadbeef")
    with pytest.raises(R.ReassignError, match="ya fue integrado"):
        R.reassign(profile, box, "T-002", "claude:opus@high")


def test_working_agent_blocks_reassignment_even_in_allowed_state(repo, both_installed, monkeypatch):
    profile = load_profile(repo)
    _make_ticket(repo, "T-001", state=M.QUEUED)

    # 1. Live agent in Hub.fleet
    hub = Hub(profile)
    hub.fleet.register("a1", role="autor", engine="agy", model="gemini-4-neon", ticket_id="T-001")
    with pytest.raises(R.ReassignError, match="trabajando en él ahora"):
        R.reassign(profile, _box(repo), "T-001", "claude:opus@high", hub=hub)

    # 2. Fresh fleet.json from another process
    (profile.state_dir / "fleet.json").write_text(
        json.dumps({"ts": time.time(), "agents": [{"ticket": "T-001", "role": "autor", "state": "PENSANDO"}]}),
        encoding="utf-8",
    )
    with pytest.raises(R.ReassignError, match="trabajando en él ahora"):
        R.reassign(profile, _box(repo), "T-001", "claude:opus@high")
    (profile.state_dir / "fleet.json").unlink()

    # 3. Claimed by another live process (orq run or TUI scheduler's active claim)
    claim = claim_tickets(profile.state_dir, ["T-001"])
    try:
        claim.write_text(json.dumps({"pid": 1, "ids": ["T-001"]}), encoding="utf-8")
        monkeypatch.setattr("orq.core.lock.pid_alive", lambda pid: pid == 1)
        with pytest.raises(R.ReassignError, match="otro proceso"):
            R.reassign(profile, _box(repo), "T-001", "claude:opus@high")
    finally:
        claim.unlink(missing_ok=True)


def test_asset_ticket_and_noop_are_rejected(repo, both_installed):
    profile = load_profile(repo)
    box = _box(repo)
    _make_ticket(repo, "T-001", kind="asset", state=M.WAITING_LOCK, author=None, reviews=[])
    with pytest.raises(R.ReassignError, match="asset"):
        R.reassign(profile, box, "T-001", "claude:opus@high")

    _make_ticket(repo, "T-002", state=M.QUEUED)
    with pytest.raises(R.ReassignError, match="ya está asignado"):
        R.reassign(profile, box, "T-002", "agy:gemini-4-neon@high")


# -- 3. Cross-lab review rule (including prior authors & commit signatures) ---


def test_cross_lab_review_auto_switches_when_other_lab_installed(repo, both_installed, monkeypatch, capsys):
    monkeypatch.delenv("ORQ_MODE", raising=False)
    # Unstarted ticket: Author Google (agy), reviewer Anthropic (claude) -> reassign to Anthropic without --review
    ticket = _make_ticket(repo, "T-001", state=M.PAUSED_QUOTA)
    ticket.shadow = {"bucket": 1, "of": "claude:opus@high", "reviewer": "claude:sonnet@high"}
    _box(repo).save(ticket)

    rc = cli.main(["ticket", "reasignar", "T-001", "--agent", "claude:opus@high", "--motivo", "cuota", "-C", str(repo)])
    assert rc == 0
    captured = capsys.readouterr()
    assert "mismo laboratorio" in captured.err and "se cambió a agy:" in captured.err
    updated = _box(repo).get("T-001")
    assert updated.author.label() == "claude:opus@high"
    assert len(updated.reviews) == 1 and updated.reviews[0].lab == "google"
    assert updated.shadow is None
    assert "reasignado de agy:gemini-4-neon@high a claude:opus@high: cuota (revisor: agy:" in updated.history[-1].note


def test_cross_lab_review_refuses_when_no_other_lab_installed_or_explicit_same_lab(repo, monkeypatch, capsys):
    monkeypatch.delenv("ORQ_MODE", raising=False)
    monkeypatch.setattr(catalog, "installed_quota_engines", lambda max_age_s=300: ["claude"])
    monkeypatch.setattr(catalog, "model_problem", lambda engine, model: None)
    _make_ticket(repo, "T-001", state=M.PAUSED_QUOTA)

    # Without --review and no other lab installed: asks for --review
    rc = cli.main(["ticket", "reasignar", "T-001", "--agent", "claude:opus@high", "-C", str(repo)])
    assert rc == 2
    assert "--review" in capsys.readouterr().err

    # Explicit --review from the same lab: always rejected
    rc = cli.main([
        "ticket", "reasignar", "T-001",
        "--agent", "claude:opus@high",
        "--review", "claude:sonnet@high",
        "-C", str(repo),
    ])
    assert rc == 2
    assert "mismo laboratorio" in capsys.readouterr().err

    # Explicit --review from another lab: accepted
    rc = cli.main([
        "ticket", "reasignar", "T-001",
        "--agent", "claude:opus@high",
        "--review", "codex:codex@high",
        "--motivo", "cambio completo",
        "-C", str(repo),
    ])
    assert rc == 0
    updated = _box(repo).get("T-001")
    assert updated.author.label() == "claude:opus@high"
    assert [r.label() for r in updated.reviews] == ["codex:codex@high"]


async def test_branch_with_prior_work_refuses_prior_lab_reviewer_and_hands_off_with_third_lab(repo, both_installed, monkeypatch):
    profile = load_profile(repo)
    hub = Hub(profile)
    scheduler = Scheduler(hub)
    box = hub.mailbox

    base = git(repo, "rev-parse", "HEAD")
    worktree = profile.state_dir / "worktrees" / "T-001"
    branch = "orq/t-001"
    await gitops.add_worktree(repo, worktree, branch, base)
    (worktree / "src" / "calc.py").write_text(
        "def suma(a, b):\n    return a + b\n\n\ndef resta(a, b):\n    return a - b\n",
        encoding="utf-8",
    )
    git(worktree, "add", "src/calc.py")
    git(worktree, "commit", "-q", "-m", "feat: avance del autor anterior")
    prior_head = git(worktree, "rev-parse", "HEAD")

    deliv = deliveries.folder(profile.state_dir) / "T-001-autor-r0.md"
    deliv.parent.mkdir(parents=True, exist_ok=True)
    deliv.write_text("# Entrega parcial\n\nAñadí `resta()` en `src/calc.py`, falta añadir pruebas.", encoding="utf-8")

    ticket = Ticket(
        id="T-001",
        kind="implement",
        title="Añadir resta",
        brief="Implementar resta y sus pruebas.",
        state=M.ESCALATED,
        base=base,
        worktree=str(worktree),
        scope=M.Scope(branch=branch),
        author=AgentReq(engine="claude", model="opus", effort="high", role="autor"),
        reviews=[ReviewReq(engine="agy", model="gemini-4-neon", effort="high", role="auditor")],
        runs=[RunRecord(agent_id="a-old", role="autor", engine="claude", model="opus", effort="high",
                        session_id="claude-session-old", started=time.time() - 60, ended=time.time() - 10, ok=True)],
        history=[HistoryItem(state=M.ESCALATED, note="el autor pide permiso: ejecutar pytest")],
    )
    box.create(ticket)

    # Finding 3: Claude already wrote commits on this branch -> Claude CANNOT review it even after moving author to Gemini
    with pytest.raises(R.ReassignError, match="mismo laboratorio"):
        R.reassign(profile, box, "T-001", "agy:gemini-4-neon@high",
                   reviews=["claude:sonnet@high"], motivo="pasa a Gemini", by="maestro")

    # Auto-switch with only claude & agy installed must ALSO refuse (both labs authored on this branch)
    with pytest.raises(R.ReassignError, match="--review"):
        R.reassign(profile, box, "T-001", "agy:gemini-4-neon@high", motivo="pasa a Gemini", by="maestro")

    # With a 3rd lab installed (codex), auto-switch picks codex automatically
    monkeypatch.setattr(catalog, "installed_quota_engines", lambda max_age_s=300: ["claude", "agy", "codex"])
    res = R.reassign(profile, box, "T-001", "agy:gemini-4-neon@high", motivo="pasa a Gemini", by="maestro")
    assert res.auto_review == "codex:codex@high"
    assert [r.label() for r in box.get("T-001").reviews] == ["codex:codex@high"]

    # Review-only change back to Claude must STILL be refused (Claude wrote on this branch)
    with pytest.raises(R.ReassignError, match="mismo laboratorio"):
        R.reassign(profile, box, "T-001", reviews=["claude:sonnet@high"], by="maestro")

    seen: list[dict] = []

    async def fake_run(ticket_id, req, brief, **kwargs):
        seen.append({"req": req, "brief": brief, "resume": kwargs.get("resume"), "cwd": kwargs.get("cwd")})
        if req.role == "autor":
            (worktree / "src" / "test_resta.py").write_text("assert True\n", encoding="utf-8")
            git(worktree, "add", "src/test_resta.py")
            git(worktree, "commit", "-q", "-m", "test: pruebas de resta")
            return SimpleNamespace(ok=True, text="Pruebas añadidas.", denials=[], error="", session_id="agy-new")
        return SimpleNamespace(
            ok=True, text="{}", structured={"verdict": "APPROVE", "summary": "Todo bien", "findings": []},
            denials=[], error="", session_id="rev-1",
        )

    scheduler._run_agent = fake_run
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN
    author_call = seen[0]
    assert author_call["req"].label() == "agy:gemini-4-neon@high"
    assert author_call["resume"] is None                    # old Claude session was NOT resumed
    assert Path(author_call["cwd"]) == worktree
    assert git(worktree, "rev-parse", "--abbrev-ref", "HEAD") == branch
    assert prior_head[:7] in git(worktree, "log", "--oneline", f"{base}..HEAD")
    brief = author_call["brief"]
    assert "Trabajo previo en esta rama (ticket reasignado)" in brief
    assert "avance del autor anterior" in brief
    assert "Añadí `resta()`" in brief


async def test_commit_trailer_signature_blocks_same_lab_reviewer_even_without_runs(repo, both_installed):
    profile = load_profile(repo)
    hub = Hub(profile)
    scheduler = Scheduler(hub)
    box = hub.mailbox

    base = git(repo, "rev-parse", "HEAD")
    worktree = profile.state_dir / "worktrees" / "T-009"
    branch = "orq/t-009"
    await gitops.add_worktree(repo, worktree, branch, base)
    (worktree / "src" / "calc.py").write_text("def suma(a, b):\n    return a + b\n", encoding="utf-8")
    git(worktree, "add", "src/calc.py")
    git(worktree, "commit", "-q", "-m", "feat: cambio\n\nCo-Authored-By: Claude Opus <noreply@anthropic.com>")

    ticket = Ticket(
        id="T-009", kind="implement", title="Con firma", brief="Completar.",
        state=M.QUEUED, base=base, worktree=str(worktree), scope=M.Scope(branch=branch),
        author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
        reviews=[ReviewReq(engine="codex", model="codex", effort="high", role="auditor")],
        runs=[],
    )
    box.create(ticket)

    # Reassigning reviewer to Anthropic is refused because the branch commit carries Claude's signature
    with pytest.raises(R.ReassignError, match="firma"):
        R.reassign(profile, box, "T-009", reviews=["claude:sonnet@high"])

    # Scheduler also catches a bad reviewer if the mailbox file was edited directly
    bad = box.get("T-009")
    bad.reviews = [ReviewReq(engine="claude", model="sonnet", effort="high", role="auditor")]
    box.save(bad)
    final = await scheduler.run_ticket("T-009")
    assert final.state == M.FAILED
    assert "firma" in final.result_summary


async def test_brought_validator_from_reviewer_lab_does_not_fail_review(repo, both_installed):
    """A brought validator written by the reviewer's lab (Claude validator + Claude reviewer, Gemini author)
    must not trigger a false signature failure at review or during reassignment."""
    profile = load_profile(repo)
    hub = Hub(profile)
    scheduler = Scheduler(hub)
    box = hub.mailbox

    base = git(repo, "rev-parse", "HEAD")
    val_wt = profile.state_dir / "worktrees" / "T-VAL"
    val_branch = "orq/t-val"
    await gitops.add_worktree(repo, val_wt, val_branch, base)
    (val_wt / "src" / "test_spec.py").write_text("assert 1 + 1 == 2\n", encoding="utf-8")
    git(val_wt, "add", "src/test_spec.py")
    git(val_wt, "commit", "-q", "-m", "test: pruebas del validador\n\nCo-Authored-By: Claude Opus <noreply@anthropic.com>")
    val_tip = git(val_wt, "rev-parse", "HEAD")

    box.create(Ticket(
        id="T-VAL", kind="validator", title="Pruebas de resta", validates="T-001",
        state=M.AWAITING_HUMAN, base=base, worktree=str(val_wt), scope=M.Scope(branch=val_branch),
        delivered_commit=val_tip,
        author=AgentReq(engine="claude", model="opus", effort="high", role="validador"),
    ))
    box.create(Ticket(
        id="T-001", kind="implement", title="Implementar resta", brief="Añadir resta.",
        state=M.QUEUED, base=base,
        author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
        reviews=[ReviewReq(engine="claude", model="opus", effort="high", role="auditor")],
    ))

    seen: list[str] = []

    async def fake_run(ticket_id, req, brief, **kwargs):
        seen.append(req.role)
        if req.role == "autor":
            wt = Path(kwargs["cwd"])
            (wt / "src" / "resta.py").write_text("def resta(a, b):\n    return a - b\n", encoding="utf-8")
            git(wt, "add", "src/resta.py")
            git(wt, "commit", "-q", "-m", "feat: resta")
            return SimpleNamespace(ok=True, text="Hecho.", denials=[], error="", session_id="g1")
        return SimpleNamespace(
            ok=True, text="{}", structured={"verdict": "APPROVE", "summary": "Bien", "findings": []},
            denials=[], error="", session_id="c1",
        )

    scheduler._run_agent = fake_run
    final = await scheduler.run_ticket("T-001")
    assert "T-VAL" in final.brought
    assert seen == ["autor", "auditor"]
    assert final.state == M.AWAITING_HUMAN

    # Reassigning the reviewer to another Anthropic model also ignores the brought validator's Claude trailer
    res = R.reassign(profile, box, "T-001", reviews=["claude:sonnet@high"], motivo="otro modelo de Anthropic")
    assert [r.label() for r in res.ticket.reviews] == ["claude:sonnet@high"]


async def test_unstarted_reassigned_ticket_gets_no_handoff_section(repo, both_installed):
    profile = load_profile(repo)
    _make_ticket(repo, "T-001", state=M.PAUSED_QUOTA)
    R.reassign(profile, _box(repo), "T-001", "claude:opus@high", motivo="cuota")
    updated = _box(repo).get("T-001")
    section = await R.handoff_section(updated, profile.state_dir / "worktrees" / "T-001", git(repo, "rev-parse", "HEAD"), profile.state_dir)
    assert section == ""


# -- 4. Exploration cleared on author reassignment (Finding 5) ----------------


def test_reassigning_explored_ticket_clears_exploration_so_rescue_and_ranking_do_not_fire(repo, both_installed):
    profile = load_profile(repo)
    box = _box(repo)
    explored = {"bucket": 42, "from": "claude:opus@high", "to": "claude:sonnet@high"}
    _make_ticket(
        repo, "T-001", state=M.ESCALATED,
        author=AgentReq(engine="claude", model="sonnet", effort="high", role="autor"),
        reviews=[ReviewReq(engine="codex", model="codex", effort="high", role="auditor")],
        explored=explored,
    )

    # Review-only change keeps exploration intact
    R.reassign(profile, box, "T-001", reviews=["agy:gemini-4-neon@high"], motivo="otro revisor")
    assert box.get("T-001").explored == explored

    # Author reassignment clears exploration and records it in reassigned.dropped_explored
    R.reassign(profile, box, "T-001", "agy:gemini-4-neon@high", reviews=["codex:codex@high"], motivo="pasa a Gemini")
    updated = box.get("T-001")
    assert updated.explored is None
    assert updated.reassigned["dropped_explored"] == explored

    # Later escalation does NOT trigger exploracion.rescue (would have reverted to claude:opus@high)
    updated.state = M.ESCALATED
    updated.history.append(HistoryItem(state=M.ESCALATED, note="no converge: 2 -> 2 hallazgos"))
    box.save(updated)
    assert exploracion.rescue_cause(updated) is None

    # Ranking does not count it as explored, skipped, or rescued against claude:sonnet@high
    ev = evaluacion.evaluate([profile])
    assert ev.exploration["explored"] == 0
    assert ev.exploration["skipped"] == 0
    assert ev.exploration["rescued"] == 0


# -- 5. Concurrency & scheduler race guard (Finding 6) ------------------------


def test_reassign_rejects_concurrent_state_change_and_scheduler_active_claim(repo, both_installed, monkeypatch):
    profile = load_profile(repo)
    box = _box(repo)
    _make_ticket(repo, "T-001", state=M.QUEUED)

    # Simulate scheduler moving QUEUED -> PREPARING while reassign() is validating (between read and save)
    moved = {"done": False}
    real_branch_signed = R.branch_signed_labs

    def racing_branch_signed(root, ticket, **kwargs):
        if not moved["done"]:
            moved["done"] = True
            box.transition("T-001", M.PREPARING, "scheduler arrancó")
        return real_branch_signed(root, ticket, **kwargs)

    monkeypatch.setattr(R, "branch_signed_labs", racing_branch_signed)
    with pytest.raises(R.ReassignError, match="cambió mientras se reasignaba"):
        R.reassign(profile, box, "T-001", "claude:opus@high")
    # The scheduler's PREPARING state was NOT clobbered back to QUEUED
    current = box.get("T-001")
    assert current.state == M.PREPARING
    assert current.author.label() == "agy:gemini-4-neon@high"

    # Same for PAUSED_QUOTA auto-resuming to QUEUED mid-reassign
    _make_ticket(repo, "T-002", state=M.PAUSED_QUOTA)
    moved2 = {"done": False}

    def racing_resume(root, ticket, **kwargs):
        if not moved2["done"]:
            moved2["done"] = True
            box.transition("T-002", M.QUEUED, "la cuota vuelve a permitirlo")
        return real_branch_signed(root, ticket, **kwargs)

    monkeypatch.setattr(R, "branch_signed_labs", racing_resume)
    with pytest.raises(R.ReassignError, match="cambió mientras se reasignaba"):
        R.reassign(profile, box, "T-002", "claude:opus@high")
    assert box.get("T-002").state == M.QUEUED
    assert box.get("T-002").author.label() == "agy:gemini-4-neon@high"


async def test_scheduler_active_claim_blocks_reassign_from_another_process(repo, both_installed, monkeypatch):
    profile = load_profile(repo)
    hub = Hub(profile)
    scheduler = Scheduler(hub)
    _make_ticket(repo, "T-001", state=M.QUEUED)

    # Scheduler puts T-001 in active and syncs claim file (before PREPARING / before any agent registers)
    scheduler.active["T-001"] = asyncio.create_task(asyncio.sleep(0))
    scheduler._sync_active_claims()
    claim_files = list((profile.state_dir / "claims").glob("sched-*.json"))
    assert len(claim_files) == 1
    data = json.loads(claim_files[0].read_text(encoding="utf-8"))
    assert data["ids"] == ["T-001"]

    # From another process (simulated by rewriting the claim PID to 1 and marking PID 1 alive)
    claim_files[0].write_text(json.dumps({"pid": 1, "ids": ["T-001"]}), encoding="utf-8")
    monkeypatch.setattr("orq.core.lock.pid_alive", lambda pid: pid == 1)
    with pytest.raises(R.ReassignError, match="otro proceso"):
        R.reassign(profile, _box(repo), "T-001", "claude:opus@high")

    await scheduler.active.pop("T-001")
    scheduler._sync_active_claims()
    assert not claim_files[0].exists()


# -- 6. Maestro permissions, PERSON_ONLY / MAESTRO_ONLY & INSTRUCTIONS --------


def test_maestro_can_reassign_agent_cannot_and_deny_rules_include_it(repo, both_installed, monkeypatch, capsys):
    assert "ticket reasignar" in MAESTRO_ONLY
    assert "ticket reasignar" in PERSON_ONLY
    assert "Bash(orq ticket reasignar*)" in claude_adapter.AGENT_DENIED
    assert "PowerShell(orq ticket reasignar*)" in claude_adapter.AGENT_DENIED
    assert any("orq ticket reasignar" in rule for rule in agy_adapter.AUTHOR_DENY)
    assert "orq ticket reasignar" in maestro_mod.INSTRUCTIONS

    _make_ticket(repo, "T-001", state=M.PAUSED_QUOTA)
    monkeypatch.setenv("ORQ_MODE", "maestro")
    monkeypatch.setenv("ORQ_ROLE", "maestro")
    assert cli.main(["ticket", "reasignar", "T-001", "--agent", "claude:opus@high", "--motivo", "Gemini al 86 %", "-C", str(repo)]) == 0
    assert _box(repo).get("T-001").history[-1].by == "maestro"

    # A ticket's own agent is refused by cli._person_only (PERSON_ONLY)
    _make_ticket(repo, "T-002", state=M.QUEUED)
    monkeypatch.setenv("ORQ_MODE", "author")
    monkeypatch.setenv("ORQ_ROLE", "autor")
    assert cli.main(["ticket", "reasignar", "T-002", "--agent", "claude:opus@high", "-C", str(repo)]) == 2
    assert "es de la persona" in capsys.readouterr().err


# -- 7. Autopilot ON vs OFF quota-margin alert (duration threshold + started) -


class _FakeMaestro:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str | None]] = []

    async def send(self, text: str, internal: str | None = None) -> None:
        self.sent.append((text, internal))


async def test_autopilot_on_notifies_maestro_after_days_including_started_tickets(repo, both_installed):
    profile = load_profile(repo)
    hub = Hub(profile)
    scheduler = Scheduler(hub)
    maestro = _FakeMaestro()
    hub.maestro_session = maestro
    set_autopilot(hub, True)

    now = time.time()
    three_days_ago = now - 3 * 86400
    one_hour_ago = now - 3600

    # Gemini at 86 % (>= 85 %), Anthropic at 40 % (< 85 %)
    hub.quota.pools[POOL_GEMINI] = Pool(POOL_GEMINI, windows={"5h": Window(0.86, now + 3600, "allowed")})
    hub.quota.pools[POOL_ANTHROPIC] = Pool(POOL_ANTHROPIC, windows={"5h": Window(0.40, now + 3600, "allowed")})

    # T-001: unstarted, paused for 3 days -> MUST alert
    _make_ticket(repo, "T-001", state=M.PAUSED_QUOTA, runs=[], history_ts=three_days_ago)
    # T-002: ALREADY started by Gemini, paused for 3 days: moving its author to Claude would leave no reviewer of a
    # third lab (only claude and agy installed), so reassign() would refuse it -> no suggestion (T-024 review)
    _make_ticket(
        repo, "T-002", state=M.PAUSED_QUOTA,
        runs=[RunRecord(agent_id="a", role="autor", engine="agy", model="gemini-4-neon", ok=False)],
        history_ts=three_days_ago,
    )
    # T-003: just paused 1 hour ago (< PAUSED_QUOTA_MIN_DAYS) -> must NOT alert yet
    _make_ticket(repo, "T-003", state=M.PAUSED_QUOTA, runs=[], history_ts=one_hour_ago)

    scheduler.tick()
    scheduler.tick()                                # second tick must not duplicate
    await deliver_notices(hub, after=avisos.MAX_WAIT_S + 60)    # a suggestion is not urgent

    assert len(maestro.sent) == 1
    msgs = {msg.split()[3]: (msg, kind) for msg, kind in maestro.sent}
    assert set(msgs) == {"T-001"}
    assert msgs["T-001"][1] == "aviso"
    assert "T-001 espera cuota de Gemini; Anthropic tiene margen: puedes reasignarlo" in msgs["T-001"][0]
    assert R.quota_suggestion(hub.mailbox.get("T-002"), hub.profile, hub.quota) is None

    # If the session stop for Claude is below 60 % (e.g. 55 %), no suggestion is made
    hub.quota.pools[POOL_ANTHROPIC] = Pool(POOL_ANTHROPIC, windows={"5h": Window(0.60, now + 3600, "allowed")})
    hub.profile.save_session_limits(stop_at={"claude": 0.55})
    assert R.quota_suggestion(hub.mailbox.get("T-001"), hub.profile, hub.quota) is None

    # With autopilot on, bridge does NOT push either ticket to the person's «Te esperan»
    bridge, _, _ = bridge_for(repo)
    bridge.hub.quota.pools[POOL_GEMINI] = hub.quota.pools[POOL_GEMINI]
    bridge.hub.quota.pools[POOL_ANTHROPIC] = Pool(POOL_ANTHROPIC, windows={"5h": Window(0.40, now + 3600, "allowed")})
    t1 = next(t for t in bridge.snapshot()["tickets"] if t["id"] == "T-001")
    t2 = next(t for t in bridge.snapshot()["tickets"] if t["id"] == "T-002")
    assert t1["needs_human"] is False and t1["waiting_for"] is None
    assert t2["needs_human"] is False and t2["waiting_for"] is None


async def test_autopilot_off_puts_quota_reassign_in_te_esperan_after_days_without_notifying_maestro(repo, both_installed):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    scheduler = Scheduler(hub)
    maestro = _FakeMaestro()
    hub.maestro_session = maestro
    set_autopilot(hub, False)

    now = time.time()
    three_days_ago = now - 3 * 86400
    one_hour_ago = now - 3600

    hub.quota.pools[POOL_GEMINI] = Pool(POOL_GEMINI, windows={"5h": Window(0.86, now + 3600, "allowed")})
    hub.quota.pools[POOL_ANTHROPIC] = Pool(POOL_ANTHROPIC, windows={"5h": Window(0.30, now + 3600, "allowed")})

    _make_ticket(repo, "T-001", state=M.PAUSED_QUOTA, runs=[], history_ts=three_days_ago)
    _make_ticket(
        repo, "T-002", state=M.PAUSED_QUOTA,
        runs=[RunRecord(agent_id="a", role="autor", engine="agy", model="gemini-4-neon", ok=False)],
        history_ts=three_days_ago,
    )
    _make_ticket(repo, "T-003", state=M.PAUSED_QUOTA, runs=[], history_ts=one_hour_ago)

    scheduler.tick()
    await deliver_notices(hub, after=avisos.MAX_WAIT_S + 60)
    assert maestro.sent == []                       # autopilot off: Maestro is NOT alerted

    tickets = {t["id"]: t for t in bridge.snapshot()["tickets"]}
    t1, t2, t3 = tickets["T-001"], tickets["T-002"], tickets["T-003"]
    assert t1["needs_human"] is True
    assert t1["waiting_for"]["kind"] == "quota_reassign"
    assert t1["waiting_for"]["action"] == "reassign_suggested"
    assert t1["waiting_for"]["from_label"] == "Gemini"
    assert t1["waiting_for"]["to_label"] == "Anthropic"
    assert t1["waiting_for"]["agent"].startswith("claude:")
    assert t1["waiting_for"]["started"] is False

    # Already-started T-002 (written by Gemini) has no possible move: a Claude author would need a third-lab reviewer
    assert t2["needs_human"] is False and t2["waiting_for"] is None

    # Recently paused T-003 (< min_days) does NOT appear in Te esperan yet
    assert t3["needs_human"] is False and t3["waiting_for"] is None


async def test_quota_suggestion_for_reviewer_pause_and_when_original_lab_recovers(repo, monkeypatch):
    profile = load_profile(repo)
    hub = Hub(profile)
    now = time.time()
    three_days_ago = now - 3 * 86400

    # Author Gemini (has margin at 20 %), Reviewer Anthropic (exhausted at 95 %), Codex (has margin at 10 %)
    hub.quota.pools[POOL_GEMINI] = Pool(POOL_GEMINI, windows={"5h": Window(0.20, now + 3600, "allowed")})
    hub.quota.pools[POOL_ANTHROPIC] = Pool(POOL_ANTHROPIC, windows={"5h": Window(0.95, now + 3600, "allowed")})
    hub.quota.pools["codex"] = Pool("codex", windows={"5h": Window(0.10, now + 3600, "allowed")})

    ticket = Ticket(
        id="T-010", kind="implement", title="Pausado en revisión",
        state=M.PAUSED_QUOTA,
        author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
        reviews=[ReviewReq(engine="claude", model="opus", effort="high", role="auditor")],
        runs=[
            RunRecord(agent_id="a1", role="autor", engine="agy", model="gemini-4-neon", effort="high",
                      started=three_days_ago - 600, ended=three_days_ago - 100, ok=True),
            RunRecord(agent_id="r1", role="auditor", engine="claude", model="opus", effort="high",
                      started=three_days_ago - 60, ended=three_days_ago, ok=False, note="rate limit"),
        ],
        history=[
            HistoryItem(ts=three_days_ago - 600, state=M.AUTHORING, note="ronda 0"),
            HistoryItem(ts=three_days_ago - 60, state=M.REVIEW, note="revisión"),
            HistoryItem(ts=three_days_ago, state=M.PAUSED_QUOTA, note="límite de uso"),
        ],
    )
    hub.mailbox.create(ticket)

    monkeypatch.setattr(catalog, "model_problem", lambda engine, model: None)

    # With only claude & agy installed: no 3rd lab can review Google's code -> no suggestion (never suggests moving author)
    assert R.quota_suggestion(ticket, profile, hub.quota, installed_engines=["claude", "agy"], now=now) is None

    # With codex installed: suggests changing the REVIEWER (--review codex:codex@high), from Anthropic to Codex
    sug = R.quota_suggestion(ticket, profile, hub.quota, installed_engines=["claude", "agy", "codex"], now=now)
    assert sug is not None
    assert sug.target == "review"
    assert sug.from_label == "Anthropic"
    assert sug.to_label == "Codex"
    assert sug.agent == "codex:codex@high"
    assert "--review codex:codex@high" in sug.maestro_text()
    assert "--agent" not in sug.maestro_text()
    wf = sug.waiting_for()
    assert wf["target"] == "review" and wf["agent"] == "codex:codex@high"

    # Once Anthropic's quota recovers (e.g. window reset while auto-resume is off), no suggestion is made
    hub.quota.pools[POOL_ANTHROPIC] = Pool(POOL_ANTHROPIC, windows={"5h": Window(0.25, now + 3600, "allowed")})
    assert R.quota_suggestion(ticket, profile, hub.quota, installed_engines=["claude", "agy", "codex"], now=now) is None

    # Same for an author-paused ticket once its own lab's window expires
    author_paused = _make_ticket(repo, "T-011", state=M.PAUSED_QUOTA, runs=[], history_ts=three_days_ago)
    hub.quota.pools[POOL_GEMINI] = Pool(POOL_GEMINI, windows={"5h": Window(0.95, now - 60, "allowed")})
    assert R.quota_suggestion(author_paused, profile, hub.quota, installed_engines=["claude", "agy"], now=now) is None


# -- 8. Bridge op (ticket.reassign) -------------------------------------------


async def test_bridge_ticket_reassign_op_and_actions(repo, both_installed):
    bridge, wire, _ = bridge_for(repo)
    dev, key, _ = paired_phone()
    _make_ticket(repo, "T-001", state=M.PAUSED_QUOTA)
    _make_ticket(repo, "T-002", state=M.AUTHORING)
    _make_ticket(repo, "T-003", kind="asset", state=M.WAITING_LOCK, author=None, reviews=[])
    _make_ticket(repo, "T-004", state=M.FAILED)
    _make_ticket(repo, "T-005", state=M.AWAITING_HUMAN, merge_requested=True)

    box = bridge.hub.mailbox
    assert "reassign" in ticket_actions(box.get("T-001"))
    assert "reassign" not in ticket_actions(box.get("T-002"))
    assert "reassign" not in ticket_actions(box.get("T-003"))
    assert "reassign" in ticket_actions(box.get("T-004"))
    assert "reassign" not in ticket_actions(box.get("T-005"))

    n = int(time.time() * 1000)
    res = await give(bridge, wire, dev, key, {
        "op": "ticket.reassign", "id": "T-001", "agent": "claude:sonnet@medium", "motivo": "espera cuota",
    }, n)
    assert res["ok"] and "T-001 reasignado" in res["text"]
    updated = box.get("T-001")
    assert updated.state == M.QUEUED
    assert updated.author.label() == "claude:sonnet@medium"
    assert updated.reviews[0].lab == "google"       # auto-switched reviewer to another lab
    assert "reasignado de agy:gemini-4-neon@high a claude:sonnet@medium: espera cuota" in updated.history[-1].note

    # Review-only reassign through the bridge op
    rev_only = await give(bridge, wire, dev, key, {
        "op": "ticket.reassign", "id": "T-001", "review": "codex:codex@high", "motivo": "otro revisor",
    }, n + 1)
    assert rev_only["ok"] and "revisor reasignado" in rev_only["text"]
    assert box.get("T-001").author.label() == "claude:sonnet@medium"
    assert [r.label() for r in box.get("T-001").reviews] == ["codex:codex@high"]

    refused = await give(bridge, wire, dev, key, {
        "op": "ticket.reassign", "id": "T-002", "agent": "claude:sonnet@medium",
    }, n + 2)
    assert not refused["ok"] and "solo se puede reasignar" in refused["error"]


# -- 9. Minutes per turn and whose quota a paused ticket waits for --------------


def test_a_new_agent_keeps_the_tickets_minutes_per_turn(repo, both_installed):
    profile = load_profile(repo)
    box = _box(repo)

    def ticket(tid, reviews):
        _make_ticket(repo, tid, state=M.QUEUED, reviews=reviews,
                     author=AgentReq(engine="agy", model="gemini-4-neon", role="autor", timeout_min=300))

    def minutes(tid):
        now = box.get(tid)
        return [req.timeout_min for req in (now.author, *now.reviews)]

    old = [ReviewReq(engine="claude", model="opus", role="auditor", timeout_min=300)]
    ticket("T-001", old)                                            # --review: a new reviewer
    R.reassign(profile, box, "T-001", reviews=["codex:codex@high", "claude:sonnet"])
    assert minutes("T-001") == [300, 300, 300]
    ticket("T-002", old)                                            # --agent that brings another reviewer by itself
    done = R.reassign(profile, box, "T-002", "claude:opus@high", installed_engines=["claude", "agy"])
    assert done.auto_review and minutes("T-002") == [300, 300]
    ticket("T-003", [])                                             # a reviewer where there was none: the author's
    R.reassign(profile, box, "T-003", reviews=["claude:opus"])
    assert minutes("T-003") == [300, 300]
    ticket("T-004", old)                                            # only the author
    R.reassign(profile, box, "T-004", "codex:codex@high")
    assert minutes("T-004") == [300, 300]


async def test_the_scheduler_and_the_suggestion_name_the_reviewer_without_quota(repo, both_installed):
    profile = load_profile(repo)
    hub = Hub(profile)
    scheduler = Scheduler(hub)
    now = time.time()
    since = now - 3 * 86400
    hub.quota.pools[POOL_GEMINI] = Pool(POOL_GEMINI, windows={"5h": Window(0.10, now + 3600, "allowed")})
    hub.quota.pools[POOL_ANTHROPIC] = Pool(POOL_ANTHROPIC, windows={"5h": Window(0.10, now + 3600, "allowed")})
    hub.quota.pools["codex"] = Pool("codex", windows={"5h": Window(0.99, now + 3600, "allowed")})
    reviews = [ReviewReq(engine="claude", model="opus", role="auditor"),
               ReviewReq(engine="codex", model="codex", role="auditor")]

    def paused(tid, before, runs=()):
        hub.mailbox.create(Ticket(
            id=tid, kind="implement", title="x", state=M.PAUSED_QUOTA, reviews=reviews, runs=list(runs),
            author=AgentReq(engine="agy", model="gemini-4-neon", role="autor"),
            history=[HistoryItem(ts=since - 60, state=before, note="antes"),
                     HistoryItem(ts=since, state=M.PAUSED_QUOTA, note="límite de uso"),
                     HistoryItem(ts=since + 1, state=M.PAUSED_QUOTA, note="tiempo por turno", aside=True)]))
        return hub.mailbox.get(tid)

    in_review = paused("T-001", M.REVIEW)           # the first reviewer has quota: it is the second one's
    req, target = R.paused_agent(in_review, hub.quota, profile)
    assert (req.engine, target) == ("codex", "review") and scheduler._paused_agent(in_review) == req
    sug = R.quota_suggestion(in_review, profile, hub.quota, installed_engines=["claude", "agy", "codex"], now=now)
    assert sug is not None and sug.from_label == "Codex" and sug.target == "review"

    # it went back to the queue and stopped there for its author's: a failed review of before does not count
    queued = paused("T-002", M.QUEUED, [RunRecord(agent_id="r", role="auditor", engine="codex", model="codex", ok=False)])
    req, target = R.paused_agent(queued, hub.quota, profile)
    assert (req.engine, target) == ("agy", "author") and scheduler._paused_agent(queued) == req
