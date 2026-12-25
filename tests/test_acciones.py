"""What can be done with a ticket (core/acciones.py): the same in the interface and in the phone, by the same doors."""

from __future__ import annotations

import subprocess

import pytest
from textual.widgets import Input, OptionList

from orq.config import MaestroSpec
from orq.core import acciones, models as M, presupuesto
from orq.core.mailbox import MailboxError
from orq.core.models import AgentReq, HistoryItem, ReviewReq, RunRecord, Ticket
from orq.core.scheduler import _note_lines
from orq.rc.bridge import ticket_actions, ticket_full
from orq.tui.prompt import LineArea
from orq.tui.screens import AgentPicker, AskScreen, ChooseScreen, TicketScreen
from test_bandeja import _choose, _dialog
from test_tui import SIZE, make_app, until

FINDINGS = [{"n": 1, "severity": "major", "file": "a.py", "line": 3, "problem": "no cierra", "citation": "ok"},
            {"n": 2, "severity": "minor", "file": "b.py", "line": 1, "problem": "nombre", "citation": "ok"}]


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)
    monkeypatch.setattr("orq.tui.app.local_server_up", lambda: False)
    monkeypatch.setattr("orq.core.catalog.signed_out", lambda engines: set())


def ticket(tid: str = "T-001", **kw) -> Ticket:
    return Ticket(**{"id": tid, "kind": "implement", "title": "x", "author": AgentReq(model="opus", effort="high"),
                     "state": M.AWAITING_HUMAN, **kw})


def spent(**kw) -> Ticket:
    return ticket(state=M.ESCALATED, budget_usd=5,
                  runs=[RunRecord(agent_id="a", role="autor", engine="claude", model="opus", cost_usd=6.2)],
                  history=[HistoryItem(state=M.ESCALATED, note="presupuesto agotado (6.20 $ de 5 $)")], **kw)


def reviewed(**kw) -> Ticket:
    return ticket(verdicts=[{"reviewer": "agy:x", "round": 0, "verdict": "REQUEST_CHANGES", "findings": 2,
                             "items": [dict(i) for i in FINDINGS]}], **kw)


def test_terminal_and_phone_offer_the_same_for_the_same_tickets(tmp_path):
    """In every state and kind. The phone gets ``actions``; a note and setting a finding aside it offers while the ticket
    is not closed (relay/web/views/ticket.js); repeating the gates has no order in its protocol."""
    seen = set()
    for state in M.STATE_LABEL:
        for kind in ("implement", "spike", "research", "audit_only", "spec_review", "validator", "asset"):
            for extra in ({}, {"merge_requested": True}, {"merged_commit": "a" * 40}):
                for made in (reviewed(state=state, kind=kind, **extra), ticket(state=state, kind=kind, **extra)):
                    phone = ticket_full(made, tmp_path)["actions"]
                    closed = state in M.TERMINAL_STATES
                    if not closed:
                        phone = phone + ["note"] + (["resolve"] if made.verdicts else [])
                    here = [a for a in TicketScreen(made).offered() if a not in ("close", "gates")]
                    assert sorted(here) == sorted(phone), (state, kind, extra)
                    seen.update(here)
    made = spent()
    assert "budget" in ticket_actions(made) and "budget" in TicketScreen(made).offered()
    assert seen == {"approve", "integrate", "requeue", "reassign", "cancel", "note", "resolve"}


def test_the_gates_are_offered_where_the_command_takes_them(tmp_path):
    def offered(**kw) -> bool:
        return acciones.GATES in acciones.more_actions(ticket(**{"worktree": str(tmp_path), **kw}))

    failed = "la compuerta «pytest» falló"
    assert offered()
    assert not offered(worktree=None) and not offered(worktree=str(tmp_path / "no")) and not offered(kind="research")
    assert not offered(merge_requested=True) and not offered(state=M.GATE) and not offered(state=M.DONE)
    assert offered(state=M.ESCALATED, history=[HistoryItem(state=M.ESCALATED, note=failed)])
    assert not offered(state=M.ESCALATED, history=[HistoryItem(state=M.ESCALATED, note="presupuesto agotado")])
    assert offered(state=M.REWORK, history=[HistoryItem(state=M.REWORK, note=failed)])
    assert not offered(state=M.REWORK, history=[HistoryItem(state=M.REWORK, note="el revisor pide cambios")])


def test_who_may(repo, monkeypatch):
    app = make_app(repo, no_maestro=True)
    here = lambda *tickets: acciones.refused_to(acciones.caller_here(app.profile, list(tickets)))  # noqa: E731
    assert here() == ""
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert "el Maestro" in here()
    monkeypatch.setenv("ORQ_MODE", "write")
    assert "un agente" in here()
    monkeypatch.delenv("ORQ_MODE")
    monkeypatch.chdir(repo)
    assert here() == "" and "un agente" in here(ticket(worktree=str(repo)))


def test_a_budget_that_would_stop_it_again_is_refused(repo):
    app = make_app(repo, no_maestro=True)
    box = app.hub.mailbox
    box.create(spent())
    for value in ("6", "nan", "inf", "mucho", None, "-3"):
        with pytest.raises(MailboxError):
            acciones.raise_budget(box, app.profile, "T-001", value)
    assert box.get("T-001").state == M.ESCALATED and box.get("T-001").budget_usd == 5
    box.create(ticket("T-002"))
    with pytest.raises(MailboxError):                   # it is not its budget that holds it
        acciones.raise_budget(box, app.profile, "T-002", "50")


async def _write(pilot, app, text: str) -> None:
    await until(pilot, lambda: isinstance(app.screen, AskScreen) and bool(app.screen.query("#ask"))
                and app.screen.query_one("#ask").has_focus)
    app.screen.query_one("#ask").value = text
    await pilot.press("enter")


async def test_note_budget_and_finding_from_the_dialog(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        box = app.hub.mailbox
        box.create(reviewed())
        app.open_ticket("T-001")
        await _choose(pilot, app, "note")
        await until(pilot, lambda: isinstance(app.screen, AskScreen) and bool(app.screen.query(LineArea)))
        await _write(pilot, app, "mira esto\ny esto")
        await _dialog(pilot, app, TicketScreen)                 # a note does not decide the ticket: back to it
        assert "mira esto\\ny esto" in _note_lines(app.hub.state_dir, "T-001")[0]

        await _choose(pilot, app, "resolve")
        await _dialog(pilot, app, ChooseScreen)
        await pilot.press("enter")                              # the first finding, a major
        await _write(pilot, app, "corto")                       # the command wants a reason somebody can check
        await _dialog(pilot, app, TicketScreen)
        assert not box.get("T-001").verdicts[0]["items"][0].get("resolved")
        await _choose(pilot, app, "resolve")
        await _dialog(pilot, app, ChooseScreen)
        await pilot.press("enter")
        await _write(pilot, app, "lo cubre la migración 0007")
        await _dialog(pilot, app, TicketScreen)
        assert box.get("T-001").verdicts[0]["items"][0]["resolved"]["by"] == "humano"
        assert box.get("T-001").last_note == "hallazgo 1 (major) resuelto: lo cubre la migración 0007"
        assert [i["n"] for i in acciones.open_findings(box.get("T-001"))] == [2]
        await pilot.press("escape")

        box.create(spent().model_copy(update={"id": "T-002"}))
        app.open_ticket("T-002")
        await _choose(pilot, app, "budget")
        await until(pilot, lambda: isinstance(app.screen, AskScreen) and bool(app.screen.query(Input)))
        await _write(pilot, app, "12,5 $")
        await until(pilot, lambda: box.get("T-002").budget_usd == 12.5)
        assert any(h.state == M.QUEUED for h in box.get("T-002").history)
        assert presupuesto.raises(app.hub.state_dir)[-1]["after_usd"] == 12.5    # orq rsi learns from it, as always


async def test_an_agent_that_opened_the_interface_does_nothing_with_them(repo, monkeypatch):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        app.hub.mailbox.create(ticket())
        app.open_ticket("T-001")
        await _dialog(pilot, app, TicketScreen)
        monkeypatch.setenv("ORQ_MODE", "write")
        told: list[str] = []
        app.notify = lambda text, **_: told.append(text)
        await _choose(pilot, app, "note")
        await until(pilot, lambda: any("son de la persona" in t for t in told))
        assert len(app.screen_stack) == 1
        assert not _note_lines(app.hub.state_dir, "T-001")


@pytest.mark.parametrize("action", ["approve", "integrate", "integrate_all", "requeue", "cancel"])
@pytest.mark.parametrize("opener", ["maestro", "write", "folder"])
async def test_only_the_person_decides_on_a_ticket_from_the_dialog(repo, monkeypatch, action, opener):
    monkeypatch.setattr("orq.core.lote.count", lambda *a, **k: 2)      # so that «Integrar todos» is offered
    app = make_app(repo, no_maestro=True)
    app.scheduler.tick = lambda: None
    # the list is read every 2 s and tells of the new ticket: on a loaded machine, among what is checked here
    app._ticket_settled = lambda ticket: None
    ran: list[str] = []
    app._approve = lambda *a: ran.append("approve")
    app._ask_integrate = lambda *a: ran.append("integrate")
    app._integrate_all = lambda *a: ran.append("integrate_all")
    async with app.run_test(size=SIZE) as pilot:
        box = app.hub.mailbox
        box.create(ticket(worktree=str(repo)) if opener == "folder" else ticket())
        app.open_ticket("T-001")
        await _dialog(pilot, app, TicketScreen)
        if opener == "folder":
            monkeypatch.chdir(repo)
        else:
            monkeypatch.setenv("ORQ_MODE", opener)
        told: list[str] = []
        app.notify = lambda text, **_: told.append(text)
        await _choose(pilot, app, action)
        await until(pilot, lambda: any("son de la persona" in t for t in told))
        # the interface may also announce, whenever its next look comes, the ticket this test has just made
        assert [t for t in told if t != "x\ncreado"] == [acciones.refused_to("maestro" if opener == "maestro" else "agente:autor")]
        assert not ran and len(app.screen_stack) == 1
        assert box.get("T-001").state == M.AWAITING_HUMAN and not box.get("T-001").merge_requested


@pytest.mark.parametrize("opener", ["maestro", "author"])
async def test_only_the_person_answers_a_decision_from_the_terminal(repo, monkeypatch, opener):
    from orq.core.models import Decision
    from orq.tui.screens import DecisionScreen
    app = make_app(repo, no_maestro=True)
    app.scheduler.tick = lambda: None
    async with app.run_test(size=SIZE) as pilot:
        app.hub.decisions.save(Decision(id="D-001", question="¿Cuál?", options=["a", "b"]))
        app._inbox_picked(("decision", "D-001"))
        await _dialog(pilot, app, DecisionScreen)
        monkeypatch.setenv("ORQ_MODE", opener)
        told: list[str] = []
        app.notify = lambda text, **_: told.append(text)
        await pilot.press("enter")
        await until(pilot, lambda: any("son de la persona" in t for t in told))
        assert told == [acciones.refused_to("maestro" if opener == "maestro" else "agente:autor")]
        assert app.hub.decisions.get("D-001").state == "asked"
        monkeypatch.delenv("ORQ_MODE")
        app._inbox_picked(("decision", "D-001"))
        await _dialog(pilot, app, DecisionScreen)
        await pilot.press("enter")
        await until(pilot, lambda: app.hub.decisions.get("D-001").state == "answered")


async def test_reassigning_the_reviewer_from_the_dialog(repo):
    app = make_app(repo, no_maestro=True)
    app.scheduler.tick = lambda: None
    async with app.run_test(size=SIZE) as pilot:
        box = app.hub.mailbox
        box.create(ticket(kind="audit_only", author=None, reviewed_model="gemini-4-neon-high", target="HEAD",
                          reviews=[ReviewReq(engine="claude", model="opus", effort="high", role="auditor")]))
        app.open_ticket("T-001")
        await _choose(pilot, app, "reassign")
        await _dialog(pilot, app, ChooseScreen)
        assert [o.id for o in app.screen.query_one(OptionList).options] == ["reviewer"]
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, AgentPicker) and bool(app.screen.query("#efforts")))
        models = app.screen.query_one("#models", OptionList)
        assert len(models.options) == len(app._choices)         # nobody («Sin Maestro») is not a reviewer
        app.screen.dismiss(MaestroSpec.parse("claude:sonnet@high"))
        await _write(pilot, app, "")                            # the reason may be left out
        await until(pilot, lambda: box.get("T-001").reviews[0].model == "sonnet")
        assert box.get("T-001").state == M.QUEUED and box.get("T-001").reassigned["by"] == "humano"


async def test_repeating_the_gates_from_the_dialog(repo):
    git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True)  # noqa: E731
    app = make_app(repo, no_maestro=True)
    app.scheduler.tick = lambda: None
    folder = app.hub.state_dir / "worktrees" / "T-001"
    git("worktree", "add", "-b", "orq/t-001", str(folder))
    async with app.run_test(size=SIZE) as pilot:
        box = app.hub.mailbox
        box.create(ticket(worktree=str(folder)))
        (folder / "suelto.txt").write_text("x", encoding="utf-8")
        told: list[str] = []
        app.notify = lambda text, **_: told.append(text)
        app.open_ticket("T-001")
        await _choose(pilot, app, "gates")
        await until(pilot, lambda: any("sin confirmar" in t for t in told))      # the command's own refusal
        assert box.get("T-001").state == M.AWAITING_HUMAN
        (folder / "suelto.txt").unlink()
        app.open_ticket("T-001")
        await _choose(pilot, app, "gates")
        await until(pilot, lambda: box.get("T-001").state == M.QUEUED)
        assert box.get("T-001").gates_again and box.get("T-001").last_note.startswith(M.GATES_AGAIN_NOTE)


async def test_the_actions_stay_on_screen_in_a_short_terminal(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=(100, 26)) as pilot:
        app.hub.mailbox.create(reviewed())
        app.open_ticket("T-001")
        await _dialog(pilot, app, TicketScreen)
        await pilot.pause()
        listed = app.screen.query_one(OptionList)
        assert listed.region.bottom < app.screen.query_one("Vertical").region.bottom
        assert listed.size.height >= len(listed.options)
