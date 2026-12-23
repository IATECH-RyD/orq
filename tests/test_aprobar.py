"""Approving or closing a ticket never leaves its work behind without saying so, and what was left behind can still
be integrated (``orq ticket approve`` / ``close`` / ``integrate``)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq import cli
from orq.config import load_profile
from orq.core import gitops, models as M
from orq.core.hub import Hub
from orq.core.models import AgentReq, ReviewReq, Ticket
from orq.core.scheduler import Scheduler


async def _delivered(repo: Path, extra_toml: str = "", ticket_id: str = "T-001") -> tuple[Hub, Scheduler]:
    if extra_toml:
        (repo / "orq.toml").write_text(extra_toml, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "perfil")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id=ticket_id, kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"), max_rounds=0))
    final = await scheduler.run_ticket(ticket_id)
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    return hub, scheduler


def _run(repo: Path, *args: str) -> int:
    try:
        return cli.main([*args, "-C", str(repo)])
    except SystemExit as exc:
        print(exc)
        return 1


async def _integrate(hub: Hub, scheduler: Scheduler, repo: Path) -> Ticket:
    assert _run(repo, "ticket", "integrate", "T-001") == 0
    await scheduler._guard("T-001")
    return hub.mailbox.get("T-001")


async def test_approving_with_work_not_integrated_leaves_it_waiting_and_integrate_takes_it(repo, capsys):
    hub, scheduler = await _delivered(repo)
    capsys.readouterr()
    assert _run(repo, "ticket", "approve", "T-001", "--note", "me vale") == 0
    said = capsys.readouterr().out
    assert "orq ticket integrate T-001" in said and "orq/t-001" in said and "no se cierra" in said
    approved = hub.mailbox.get("T-001")
    assert approved.state == M.AWAITING_HUMAN and not approved.merge_requested
    assert approved.history[-1].by == "humano" and approved.history[-1].note.startswith("me vale")
    final = await _integrate(hub, scheduler, repo)
    assert final.state == M.DONE, final.history[-1].note
    assert (repo / "nuevo_1.txt").is_file()


async def test_approving_during_the_review_stops_the_reviewer_and_is_not_undone(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SLEEP", "90")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "auditor": "slow"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"),
                              reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")]))
    task = asyncio.create_task(scheduler._guard("T-001"))
    for _ in range(600):
        await asyncio.sleep(0.05)
        if hub.mailbox.get("T-001").state == M.REVIEW and any(a.role == "auditor" for a in hub.fleet.agents.values()):
            break
    assert hub.mailbox.get("T-001").state == M.REVIEW
    assert _run(repo, "ticket", "approve", "T-001") == 0
    await asyncio.wait_for(task, 60)
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert final.delivered_commit == git(repo, "rev-parse", "orq/t-001")
    final = await _integrate(hub, scheduler, repo)
    assert final.state == M.DONE, final.history[-1].note


async def test_closing_it_closes_and_warns_where_the_work_stays_and_it_can_still_be_integrated(repo, capsys):
    hub, scheduler = await _delivered(repo)
    capsys.readouterr()
    assert _run(repo, "ticket", "close", "T-001") == 0
    said = capsys.readouterr().out
    assert "Aviso" in said and "sin integrar" in said and "orq/t-001" in said
    assert hub.mailbox.get("T-001").state == M.DONE
    final = await _integrate(hub, scheduler, repo)
    assert final.state == M.DONE, final.history[-1].note
    assert (repo / "nuevo_1.txt").is_file() and final.merged_commit == git(repo, "rev-parse", "HEAD")
    assert any("se reabre para integrarlo" in h.note for h in final.history)
    # once in, there is nothing left to integrate
    assert _run(repo, "ticket", "integrate", "T-001") == 1
    assert hub.mailbox.get("T-001").state == M.DONE


async def test_a_closed_one_whose_folder_was_cleaned_is_still_integrated_from_its_branch(repo):
    """``worktrees.clean_closed`` takes only the folder of a closed ticket with work left out, days after closing."""
    from orq.core import worktrees

    hub, scheduler = await _delivered(repo)
    folder = Path(hub.mailbox.get("T-001").worktree)
    assert _run(repo, "ticket", "close", "T-001") == 0
    assert folder.is_dir()                                      # not at once: only its branch would be left
    later = hub.mailbox.get("T-001").history[-1].ts + (hub.profile.worktrees.keep_days + 1) * 86400
    said = worktrees.clean_closed(hub.profile, hub.mailbox, "T-001", now=later)
    assert any("se conserva" in line for line in said) and not folder.exists()
    assert hub.mailbox.get("T-001").worktree is None
    final = await _integrate(hub, scheduler, repo)
    assert final.state == M.DONE and final.merged_commit, final.history[-1].note
    assert (repo / "nuevo_1.txt").is_file()
    assert git(repo, "branch", "--list", "orq/t-001") == ""


async def test_a_closed_one_that_clashes_ends_where_it_can_go_back_to_its_author(repo, capsys):
    """The way out of a clash is ``orq ticket requeue``, which a closed ticket does not take: refusing it in the early
    look, still closed, would leave its work with no way back."""
    hub, scheduler = await _delivered(repo)
    assert _run(repo, "ticket", "close", "T-001") == 0
    (repo / "nuevo_1.txt").write_text("otra cosa\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "main hace lo mismo de otra forma")
    tip = git(repo, "rev-parse", "HEAD")
    final = await _integrate(hub, scheduler, repo)
    assert final.state == M.AWAITING_HUMAN and "choca" in final.history[-1].note
    assert git(repo, "rev-parse", "HEAD") == tip
    assert _run(repo, "ticket", "requeue", "T-001") == 0
    assert hub.mailbox.get("T-001").state == M.QUEUED


async def test_a_done_ticket_with_nothing_pending_stays_done(repo, capsys):
    hub, scheduler = await _delivered(repo)
    hub.mailbox.transition("T-001", M.DONE, "cerrado")
    git(repo, "worktree", "remove", "--force", hub.mailbox.get("T-001").worktree)
    git(repo, "branch", "-q", "-D", "orq/t-001")
    assert _run(repo, "ticket", "integrate", "T-001") == 1
    assert "no tiene trabajo sin integrar" in capsys.readouterr().out
    assert hub.mailbox.get("T-001").state == M.DONE


async def test_a_refused_request_does_not_reopen_a_done_ticket(repo, capsys):
    hub, scheduler = await _delivered(repo)
    hub.mailbox.transition("T-001", M.DONE, "cerrado")
    folder = Path(hub.mailbox.get("T-001").worktree)
    (folder / "colado.txt").write_text("después\n", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "después de entregar")
    assert _run(repo, "ticket", "integrate", "T-001") == 1
    assert "cambió después" in capsys.readouterr().out
    assert hub.mailbox.get("T-001").state == M.DONE
    assert _run(repo, "ticket", "integrate", "T-001", "--accept-changes") == 0


@pytest.mark.parametrize("closed_from", [M.AWAITING_HUMAN, M.ESCALATED])
async def test_the_maestro_reopens_a_done_one_only_under_its_own_rules(repo, monkeypatch, capsys, closed_from):
    hub, scheduler = await _delivered(repo, "[integrate]\nby = 'maestro'\n")
    ticket = hub.mailbox.get("T-001")
    ticket.verdicts = [{"reviewer": "agy:gemini-4-neon", "mode": "blind", "round": ticket.round, "verdict": "APPROVE",
                        "commit": ticket.delivered_commit, "findings": 0, "items": []}]
    if closed_from == M.ESCALATED:
        ticket.state = M.ESCALATED
        ticket.history.append(M.HistoryItem(state=M.ESCALATED, note="tras 2 rondas de corrección sigue fallando"))
    hub.mailbox.save(ticket)
    hub.mailbox.transition("T-001", M.DONE, "cerrado")
    monkeypatch.setenv("ORQ_MODE", "maestro")
    capsys.readouterr()
    code = _run(repo, "ticket", "integrate", "T-001")
    said = capsys.readouterr().out
    if closed_from == M.AWAITING_HUMAN:
        assert code == 0 and hub.mailbox.get("T-001").merge_requested, said
    else:
        assert code == 1 and "no aprobado por su revisor" in said
        assert hub.mailbox.get("T-001").state == M.DONE


@pytest.mark.parametrize("kind", ["research", "implement"])
def test_what_has_no_work_to_integrate_closes_when_approved(repo, kind):
    hub = Hub(load_profile(repo))
    hub.mailbox.create(Ticket(id="T-001", kind=kind, title="mirar", state=M.AWAITING_HUMAN,
                              author=AgentReq(model="opus")))
    if kind == "research":
        git(repo, "branch", "orq/t-001")
    assert _run(repo, "ticket", "approve", "T-001") == 0
    assert hub.mailbox.get("T-001").state == M.DONE


# -- approving while it is reviewed, wherever the review is ------------------------------------------------------------

APPROVE = json.dumps({"verdict": "APPROVE", "summary": "bien", "findings": []})


def _with_two_reviewers(repo: Path, monkeypatch) -> tuple[Hub, Scheduler]:
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "auditor": "verdict", "segundo": "verdict"})
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo", author=AgentReq(model="opus", role="autor"),
                              reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor"),
                                       ReviewReq(engine="agy", model="gemini-4-argon-high", role="segundo")]))
    return hub, Scheduler(hub)


@pytest.mark.parametrize("breaks", [False, True])
async def test_approving_while_the_second_reviewers_copy_is_made_is_not_a_failure(repo, monkeypatch, breaks):
    hub, scheduler = _with_two_reviewers(repo, monkeypatch)
    real = gitops.export_snapshot

    async def approved_meanwhile(root, ref, dest):
        count = await real(root, ref, dest)
        if dest.name.endswith("segundo"):
            assert _run(repo, "ticket", "approve", "T-001") == 0
            if breaks:
                raise gitops.GitError("git archive: disco lleno")
        return count

    monkeypatch.setattr(gitops, "export_snapshot", approved_meanwhile)
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert not any(r.role == "segundo" for r in final.runs)
    final = await _integrate(hub, scheduler, repo)
    assert final.state == M.DONE, final.history[-1].note


async def test_approving_while_the_reviewer_waits_for_its_quota_lets_the_ticket_go(repo, monkeypatch):
    hub, scheduler = _with_two_reviewers(repo, monkeypatch)
    real, asked = hub.can_launch, []

    def no_quota(engine, model):
        if engine != "agy":
            return real(engine, model)
        if not asked:
            assert _run(repo, "ticket", "approve", "T-001") == 0
        asked.append(model)
        return False, "sin cuota"

    monkeypatch.setattr(hub, "can_launch", no_quota)
    await asyncio.wait_for(scheduler._guard("T-001"), 40)
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert len(asked) == 1 and not any(r.engine == "agy" for r in final.runs)


async def test_an_approval_that_comes_as_the_review_ends_is_not_overwritten(repo, monkeypatch):
    hub, scheduler = _with_two_reviewers(repo, monkeypatch)
    real = gitops.numstat

    async def approved_meanwhile(*args, **kw):
        assert _run(repo, "ticket", "approve", "T-001", "--note", "me vale") == 0
        return await real(*args, **kw)

    monkeypatch.setattr(gitops, "numstat", approved_meanwhile)
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert final.history[-1].by == "humano" and final.history[-1].note.startswith("me vale")
    assert final.diff and final.delivered_commit == git(repo, "rev-parse", "orq/t-001")


# -- the Maestro on its own integrates only the commit its reviewers approved, and not what the person closed ----------

@pytest.mark.parametrize("case", ["older commit", "second reviewer missing", "all approved it"])
async def test_the_maestro_integrates_only_the_commit_every_reviewer_approved(repo, monkeypatch, capsys, case):
    hub, scheduler = await _delivered(repo, "[integrate]\nby = 'maestro'\n")
    ticket = hub.mailbox.get("T-001")
    ticket.reviews = [ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor"),
                      ReviewReq(engine="agy", model="gemini-4-argon-high", role="segundo")]
    labels = [r.label() for r in ticket.reviews][:1 if case == "second reviewer missing" else 2]
    commit = git(repo, "rev-parse", "main") if case == "older commit" else ticket.delivered_commit
    ticket.verdicts = [{"reviewer": label, "mode": "blind", "round": ticket.round, "verdict": "APPROVE", "commit": commit,
                        "findings": 0, "items": []} for label in labels]
    ticket.state = M.REVIEW
    hub.mailbox.save(ticket)
    assert _run(repo, "ticket", "approve", "T-001") == 0
    monkeypatch.setenv("ORQ_MODE", "maestro")
    capsys.readouterr()
    code = _run(repo, "ticket", "integrate", "T-001")
    said = capsys.readouterr().out
    asked = hub.mailbox.get("T-001").merge_requested
    if case == "all approved it":
        assert code == 0 and asked, said
    else:
        assert code == 1 and not asked and "no lo aprobó" in said
        monkeypatch.delenv("ORQ_MODE")
        assert _run(repo, "ticket", "integrate", "T-001") == 0      # the person decides it


async def test_the_maestro_does_not_approve_what_is_being_reviewed_without_full_power(repo, monkeypatch, capsys):
    hub, scheduler = await _delivered(repo)
    ticket = hub.mailbox.get("T-001")
    ticket.state = M.REVIEW
    hub.mailbox.save(ticket)
    monkeypatch.setenv("ORQ_MODE", "maestro")
    capsys.readouterr()
    assert _run(repo, "ticket", "approve", "T-001") != 0
    said = "".join(capsys.readouterr())
    assert "se está revisando" in said and "poder pleno" in said and hub.mailbox.get("T-001").state == M.REVIEW
    monkeypatch.delenv("ORQ_MODE")
    assert _run(repo, "piloto", "pleno") == 0
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert _run(repo, "ticket", "approve", "T-001") == 0
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN


async def test_a_failure_of_the_pipeline_does_not_undo_an_approval_but_one_of_the_integration_is_said(repo, monkeypatch):
    hub, scheduler = await _delivered(repo)
    assert _run(repo, "ticket", "approve", "T-001") == 0
    scheduler._fail("T-001", "el revisor se cayó")
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN
    # an integration that breaks before it starts is not tried again and again
    assert _run(repo, "ticket", "integrate", "T-001") == 0

    async def broken(sched, ticket_id):
        raise RuntimeError("roto")

    monkeypatch.setattr("orq.core.integrate.integrate", broken)
    await scheduler._guard("T-001")
    assert hub.mailbox.get("T-001").state == M.FAILED


@pytest.mark.parametrize("by", ["person", "maestro"])
async def test_only_the_person_or_full_power_with_a_reason_reopens_what_the_person_closed(repo, monkeypatch, capsys, by):
    hub, scheduler = await _delivered(repo, f"[integrate]\nby = '{by}'\n")
    assert _run(repo, "ticket", "close", "T-001") == 0
    monkeypatch.setenv("ORQ_MODE", "maestro")
    capsys.readouterr()
    assert _run(repo, "ticket", "integrate", "T-001") == 1
    assert "lo cerró la persona" in capsys.readouterr().out and hub.mailbox.get("T-001").state == M.DONE
    monkeypatch.delenv("ORQ_MODE")
    assert _run(repo, "piloto", "pleno") == 0
    monkeypatch.setenv("ORQ_MODE", "maestro")
    capsys.readouterr()
    assert _run(repo, "ticket", "integrate", "T-001") == 1
    assert "--motivo" in capsys.readouterr().out and hub.mailbox.get("T-001").state == M.DONE
    assert _run(repo, "ticket", "integrate", "T-001", "--motivo", "hace falta para la 0.14") == 0
    assert hub.mailbox.get("T-001").merge_requested


async def test_the_maestro_does_not_reopen_on_its_own_what_the_person_closed(repo, monkeypatch, capsys):
    hub, scheduler = await _delivered(repo, "[integrate]\nby = 'maestro'\n")
    ticket = hub.mailbox.get("T-001")
    ticket.verdicts = [{"reviewer": "agy:gemini-4-neon", "mode": "blind", "round": ticket.round, "verdict": "APPROVE",
                        "commit": ticket.delivered_commit, "findings": 0, "items": []}]
    hub.mailbox.save(ticket)
    assert _run(repo, "ticket", "close", "T-001") == 0
    capsys.readouterr()
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert _run(repo, "ticket", "integrate", "T-001") == 1
    assert "lo cerró la persona" in capsys.readouterr().out and hub.mailbox.get("T-001").state == M.DONE
    monkeypatch.delenv("ORQ_MODE")
    assert _run(repo, "ticket", "integrate", "T-001") == 0
