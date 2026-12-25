"""A ticket paused because a reviewer had no quota to start goes on from that review: no turn of its author, no gates
again, while its branch is still what was delivered (``Ticket.review_left``, core/scheduler.py)."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq.config import load_profile
from orq.core import models as M
from orq.core.hub import Hub
from orq.core.models import AgentReq, ReviewReq, Ticket
from orq.core.scheduler import Scheduler, leave_note

SPENT = "ventana de 5h agotada"
APPROVE = json.dumps({"verdict": "APPROVE", "summary": "bien", "findings": []})
CHANGES = json.dumps({"verdict": "REQUEST_CHANGES", "summary": "no", "findings": [
    {"file": "nuevo_1.txt", "line": 1, "quote": "contenido 1", "severity": "blocker", "problem": "mal"}]})
AUDITOR = ReviewReq(engine="agy", model="gemini-4-neon", effort="high", role="auditor")
SECOND = ReviewReq(engine="codex", model="codex", role="revisor")


class Case:
    def __init__(self, repo: Path, tmp_path: Path, monkeypatch, **ticket) -> None:
        self.repo, self.calls = repo, tmp_path / "corridas.txt"
        script = tmp_path / "compuerta.py"
        script.write_text(f"open(r'{self.calls}', 'a').write('x\\n')\n", encoding="utf-8")
        (repo / "orq.toml").write_text(f"[gates.t]\ncmd = '\"{Path(sys.executable).as_posix()}\" \"{script.as_posix()}\"'\n"
                                       "default = true\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "perfil")
        monkeypatch.setenv("FAKE_VERDICT", APPROVE)
        self.hub = Hub(load_profile(repo))
        self.hub.argv_factory = fake_argv({"autor": "author", "*": "verdict"})
        monkeypatch.setattr(self.hub, "_agy_quota_ready", lambda: True)
        #: engines without quota
        self.spent = {"agy"}
        monkeypatch.setattr(self.hub.quota, "can_dispatch",
                            lambda engine, *a: (False, SPENT) if engine in self.spent else (True, ""))
        self.scheduler = Scheduler(self.hub)
        self.hub.mailbox.create(Ticket(**{"id": "T-001", "kind": "implement", "title": "añadir archivo", "max_rounds": 2,
                                          "author": AgentReq(model="opus", role="autor"), "reviews": [AUDITOR], **ticket}))

    @property
    def ticket(self) -> Ticket:
        return self.hub.mailbox.get("T-001")

    async def go(self) -> Ticket:
        """The queue as the interface runs it, until the ticket stops."""
        for _ in range(4):
            self.scheduler.tick()
            if self.scheduler.active:
                await asyncio.wait_for(asyncio.gather(*self.scheduler.active.values()), 90)
        return self.ticket

    async def paused(self) -> Ticket:
        ticket = await self.go()
        assert [h.state for h in ticket.history][-2:] == [M.REVIEW, M.PAUSED_QUOTA], ticket.history
        assert ticket.review_left["commit"] == self.tip() and self.gates() == 1
        return ticket

    def tip(self) -> str:
        return git(self.repo, "rev-parse", "orq/t-001")

    def gates(self) -> int:
        return len(self.calls.read_text(encoding="utf-8").splitlines()) if self.calls.exists() else 0

    def roles(self) -> list[str]:
        return [r.role for r in self.ticket.runs]

    def commit(self) -> None:
        folder = Path(self.ticket.worktree)
        (folder / "otro.txt").write_text("otro\n", encoding="utf-8")
        git(folder, "add", "-A")
        git(folder, "commit", "-q", "-m", "otro")

    def why(self) -> str:
        """What the history says of a review that was not gone on from."""
        return next((h.note for h in self.ticket.history if "no retoma la revisión" in h.note), "")


@pytest.mark.parametrize("kind", ["implement", "spike", "validator"])
async def test_it_goes_on_from_its_review_on_the_same_commit(repo, tmp_path, monkeypatch, kind):
    case = Case(repo, tmp_path, monkeypatch, kind=kind, gates=["t"])
    await case.paused()
    delivered, before = case.tip(), len(case.ticket.history)
    case.spent = {"claude"}                     # its author's quota does not count: it has no turn
    final = await case.go()
    assert final.state == M.AWAITING_HUMAN, final.last_note
    assert case.roles() == ["autor", "auditor"] and case.gates() == 1 and final.round == 0
    assert final.verdicts[-1]["commit"] == final.delivered_commit == delivered == case.tip()
    assert [h.state for h in final.history[before:]] == [M.QUEUED, M.REVIEW, M.AWAITING_HUMAN]
    assert "retoma la revisión de " + delivered[:7] in final.history[before + 1].note
    assert final.review_left is None and not case.scheduler._reviewing


async def test_without_quota_again_it_pauses_again_and_keeps_its_place(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    await case.paused()
    for _ in range(2):                          # sent back by hand, with its reviewer still without quota
        case.hub.mailbox.transition("T-001", M.QUEUED, "vuelve a la cola", by="humano")
        await case.go()
        assert case.ticket.state == M.PAUSED_QUOTA and case.ticket.review_left
        assert [h.state for h in case.ticket.history][-3:] == [M.QUEUED, M.REVIEW, M.PAUSED_QUOTA]
    case.spent = set()
    final = await case.go()
    assert final.state == M.AWAITING_HUMAN and case.roles() == ["autor", "auditor"] and case.gates() == 1


async def test_another_orq_goes_on_from_it_too(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    await case.paused()
    case.spent = set()
    case.scheduler = Scheduler(case.hub)        # what it needs is on the ticket, not in the session
    case.scheduler.reconcile()
    assert (await case.go()).state == M.AWAITING_HUMAN and case.roles() == ["autor", "auditor"] and case.gates() == 1


async def test_changes_asked_after_going_on_are_a_round_as_always(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch, max_rounds=1)
    await case.paused()
    case.spent = set()
    monkeypatch.setenv("FAKE_VERDICT", CHANGES)
    final = await case.go()
    assert case.roles() == ["autor", "auditor", "autor", "auditor"] and case.gates() == 2
    assert final.state == M.ESCALATED and final.round == 1 and [v["round"] for v in final.verdicts] == [0, 1]


async def test_a_pause_in_a_later_round_goes_on_in_that_round(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    case.spent = set()
    monkeypatch.setenv("FAKE_VERDICT", CHANGES)
    real, seen = case.scheduler._one_review, []

    async def then_spent(*args, **kwargs):
        seen.append(1)
        case.spent = {"agy"} if len(seen) == 2 else set()
        return await real(*args, **kwargs)

    monkeypatch.setattr(case.scheduler, "_one_review", then_spent)
    paused = await case.scheduler.run_ticket("T-001")
    assert paused.state == M.PAUSED_QUOTA and paused.round == 1 and case.gates() == 2
    case.spent = set()
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    final = await case.go()
    assert final.state == M.AWAITING_HUMAN and final.round == 1 and case.gates() == 2
    assert case.roles() == ["autor", "auditor", "autor", "auditor"] and [v["round"] for v in final.verdicts] == [0, 1]


# -- what does not match: the whole way, and the history says it ------------------------------------------------------

async def _whole_way(case: Case, why: str) -> None:
    case.spent = set()
    final = await case.go()
    assert final.state == M.AWAITING_HUMAN, final.last_note
    assert case.roles() == ["autor", "autor", "auditor"] and case.gates() == 2 and final.round == 0
    assert why in case.why() and final.verdicts[-1]["commit"] == case.tip() and final.review_left is None


async def test_a_branch_with_another_commit_goes_the_whole_way(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    await case.paused()
    case.commit()
    await _whole_way(case, "su rama cambió desde la entrega")


async def test_a_branch_put_up_to_date_goes_the_whole_way(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    await case.paused()
    (repo / "main.txt").write_text("avanza\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "avanza")
    git(Path(case.ticket.worktree), "rebase", "-q", git(repo, "rev-parse", "HEAD"))
    await _whole_way(case, "su rama cambió desde la entrega")


async def test_uncommitted_changes_go_the_whole_way(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    await case.paused()
    (Path(case.ticket.worktree) / "suelto.txt").write_text("x\n", encoding="utf-8")
    await _whole_way(case, "cambios sin confirmar")


async def test_a_note_since_the_delivery_is_its_author_s_first(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    await case.paused()
    leave_note(case.hub.state_dir, "T-001", "renombra el archivo", by="maestro")
    await _whole_way(case, "hay notas nuevas")


async def test_a_note_that_may_wait_does_not_give_its_author_a_turn(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    await case.paused()
    leave_note(case.hub.state_dir, "T-001", "un detalle", by="maestro", wait=True)
    case.spent = set()
    assert (await case.go()).state == M.AWAITING_HUMAN and case.roles() == ["autor", "auditor"]


async def test_other_gates_than_those_that_passed_go_the_whole_way(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    await case.paused()
    case.hub.profile.gates["t"].cmd += " otra"
    await _whole_way(case, "sus compuertas ya no son")


async def test_a_pause_without_its_record_goes_the_whole_way(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    ticket = await case.paused()
    ticket.review_left = None                   # one paused by an orq from before
    case.hub.mailbox.save(ticket)
    case.spent = set()
    assert (await case.go()).state == M.AWAITING_HUMAN and case.roles() == ["autor", "autor", "auditor"]


async def test_a_reviewer_cut_half_way_leaves_the_path_of_always(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch, author=AgentReq(engine="codex", model="codex", role="autor"),
                reviews=[ReviewReq(model="opus", role="auditor")])
    case.hub.argv_factory = fake_argv({"autor": "author", "auditor": "quota"})
    monkeypatch.setattr(case.hub.quota, "mark_hit", lambda *a: case.spent.add("claude"))
    ticket = await case.go()
    assert ticket.state == M.PAUSED_QUOTA and case.roles() == ["autor", "auditor"] and ticket.review_left is None
    case.hub.argv_factory = fake_argv({"autor": "author", "auditor": "verdict"})
    case.spent = set()
    assert (await case.go()).state == M.AWAITING_HUMAN and case.roles() == ["autor", "auditor"] * 2 and case.gates() == 2


async def test_a_validator_that_delivered_meanwhile_goes_the_whole_way(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    await case.paused()
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "branch", "orq/t-002")
    case.hub.mailbox.create(Ticket(id="T-002", kind="validator", title="pruebas", validates="T-001", base=head,
                                   state=M.AWAITING_HUMAN, scope=M.Scope(branch="orq/t-002")))
    assert "validador" in case.scheduler._review_void(case.ticket)


# -- reassigned while it was paused ------------------------------------------------------------------------------------

async def test_another_author_gets_its_turn(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    await case.paused()
    ticket = case.ticket
    ticket.author = AgentReq(model="sonnet", role="autor")
    ticket.reassigned = {"at": time.time(), "from": "claude:opus", "to": "claude:sonnet", "motivo": "", "by": "humano"}
    case.hub.mailbox.save(ticket)
    await _whole_way(case, "su autor se reasignó")


async def test_another_reviewer_reviews_the_same_delivery(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    await case.paused()
    ticket = case.ticket
    ticket.reviews = [SECOND]
    ticket.state = M.QUEUED                     # as core/reassign.py leaves it
    case.hub.mailbox.save(ticket)
    final = await case.go()                     # agy still has no quota
    assert final.state == M.AWAITING_HUMAN and case.roles() == ["autor", "revisor"] and case.gates() == 1


# -- several reviewers, and a shadow ------------------------------------------------------------------------------------

@pytest.mark.parametrize("first", [SECOND, AUDITOR.model_copy(update={"role": "otro"})], ids=["otro", "misma-etiqueta"])
async def test_a_reviewer_that_gave_its_verdict_is_not_asked_again(repo, tmp_path, monkeypatch, first):
    case = Case(repo, tmp_path, monkeypatch, reviews=[first, AUDITOR])
    case.spent = set()
    real = case.scheduler._one_review

    async def spent_for_the_second(ticket_id, review, *args, **kwargs):
        if review.role == "auditor" and not case.ticket.review_left and len(case.roles()) == 2:
            case.spent = {"agy"}
        return await real(ticket_id, review, *args, **kwargs)

    monkeypatch.setattr(case.scheduler, "_one_review", spent_for_the_second)
    paused = await case.scheduler.run_ticket("T-001")
    assert paused.state == M.PAUSED_QUOTA and case.roles() == ["autor", first.role] and len(paused.verdicts) == 1
    monkeypatch.setattr(case.scheduler, "_one_review", real)
    case.spent = {"codex"}                      # nor is the quota of the one that is done waited for
    final = await case.go()
    assert final.state == M.AWAITING_HUMAN and case.roles() == ["autor", first.role, "auditor"] and case.gates() == 1
    assert {v["commit"] for v in final.verdicts} == {case.tip()} and len(final.verdicts) == 2


async def test_a_verdict_from_before_this_review_does_not_stand_for_it(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    ticket = await case.paused()
    ticket.verdicts = [{"reviewer": AUDITOR.label(), "commit": case.tip(), "round": 0, "verdict": "ESCALATE"}]
    ticket.review_left = {**ticket.review_left, "verdicts": 1}
    case.hub.mailbox.save(ticket)
    assert case.scheduler._next_reviewer(ticket, ticket.review_left) == AUDITOR


async def test_the_shadow_that_gave_its_verdict_is_not_repeated(repo, tmp_path, monkeypatch):
    shadow = {"bucket": 3, "of": AUDITOR.label(), "reviewer": "codex:codex"}
    case = Case(repo, tmp_path, monkeypatch, shadow=shadow)
    paused = await case.paused()
    assert case.roles() == ["autor", "sombra"] and len(paused.shadow_verdicts) == 1
    case.spent = set()
    final = await case.go()
    assert final.state == M.AWAITING_HUMAN and case.roles() == ["autor", "sombra", "auditor"]
    assert len(final.shadow_verdicts) == 1 and case.gates() == 1


# -- the rest of the pauses -------------------------------------------------------------------------------------------

async def test_a_pause_in_its_author_s_turn_resumes_as_before(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch)
    case.spent = {"claude"}
    case.hub.mailbox.transition("T-001", M.PREPARING)
    case.hub.mailbox.transition("T-001", M.AUTHORING)
    case.scheduler._pause_for_quota("T-001", SPENT)
    assert (await case.go()).state == M.PAUSED_QUOTA and not case.ticket.runs
    case.spent = set()
    final = await case.go()
    assert final.state == M.AWAITING_HUMAN and case.roles() == ["autor", "auditor"] and case.gates() == 1
    assert not case.why()


async def test_a_repetition_of_its_gates_paused_in_its_review_does_not_run_them_again(repo, tmp_path, monkeypatch):
    case = Case(repo, tmp_path, monkeypatch, reviews=[])
    await case.go()
    ticket = case.ticket
    ticket.reviews = [AUDITOR]                  # nobody approved that commit
    case.hub.mailbox.save(ticket)
    leave_note(case.hub.state_dir, "T-001", "para su próximo turno")
    case.hub.mailbox.transition("T-001", M.QUEUED, f"{M.GATES_AGAIN_NOTE}: x", gates_again=True)
    paused = await case.go()
    assert paused.state == M.PAUSED_QUOTA and paused.gates_again and case.gates() == 2
    case.spent = set()
    final = await case.go()
    assert final.state == M.AWAITING_HUMAN and not final.gates_again and case.roles() == ["autor", "auditor"]
    assert case.gates() == 2 and "sin leer" in final.last_note
