"""The interface, driven headless with Textual's pilot and scripted CLIs."""

from __future__ import annotations

import time

import pytest
from conftest import fake_argv
from textual.widgets import DataTable, Input, RichLog

from orq.config import MaestroSpec, load_profile
from orq.core import fleet as F, models as M
from orq.core.catalog import claude_choices
from orq.core.hub import Hub
from orq.core.maestro import MAESTRO_ID
from orq.core.models import AgentReq, Decision, Ticket
from orq.tui.app import OrqApp
from orq.tui.screens import ConfirmScreen, DecisionScreen, InboxScreen, MaestroPicker, TicketScreen

SIZE = (150, 44)


@pytest.fixture(autouse=True)
def no_real_quota_calls(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)
    monkeypatch.setattr("orq.tui.app.local_server_up", lambda: False)


def make_app(repo, scenarios=None, **kwargs) -> OrqApp:
    profile = load_profile(repo)
    hub = Hub(profile)
    hub.argv_factory = fake_argv(scenarios or {"*": "ok"})
    kwargs.setdefault("choices", claude_choices())
    kwargs.setdefault("view", "table")
    return OrqApp(profile, hub=hub, **kwargs)


async def until(pilot, condition, timeout: float = 20.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return
        await pilot.pause(0.1)
    raise AssertionError("la condición no se cumplió a tiempo")


def log_text(app: OrqApp, key: str = MAESTRO_ID) -> str:
    return "\n".join(getattr(item, "plain", getattr(item, "markup", str(item))) for item in app.logs.get(key, ()))


async def test_starts_without_maestro_and_shows_an_empty_fleet(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.2)
        assert app.maestro is None and app.query_one("#fleet", DataTable).row_count == 0
        assert isinstance(app.focused, Input)
        assert "Sin Maestro" in log_text(app)


async def test_message_reaches_the_maestro_and_the_answer_is_shown(repo):
    app = make_app(repo, maestro=MaestroSpec.parse("claude:opus@high"))
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press(*"hola")
        await pilot.press("enter")
        await until(pilot, lambda: MAESTRO_ID in app.hub.fleet.agents and app.hub.fleet.agents[MAESTRO_ID].state == F.IDLE)
        await pilot.pause(1.2)      # one refresh of the fleet table
        table = app.query_one("#fleet", DataTable)
        assert table.row_count == 1 and str(table.get_row_at(0)[0]) == "M"
        text = log_text(app)
        assert "tú> hola" in text and "respuesta 1" in text
        assert len(app.query_one("#log", RichLog).lines) > 0
        # A second message goes to the same live process.
        await pilot.press(*"otra")
        await pilot.press("enter")
        await until(pilot, lambda: "respuesta 2" in log_text(app))
        await pilot.press("ctrl+q")
    assert app.return_code == 0


async def test_first_start_asks_who_the_maestro_is(repo):
    app = make_app(repo)
    async with app.run_test(size=SIZE) as pilot:
        await until(pilot, lambda: isinstance(app.screen, MaestroPicker))
        await pilot.press("down")            # fable -> opus
        await pilot.press("right")           # over to the effort list
        await pilot.press("down")            # high -> xhigh
        await pilot.press("enter")
        await until(pilot, lambda: app.maestro_spec is not None)
        assert app.maestro_spec.label() == "claude:opus@xhigh"
        assert app.profile.load_session()["maestro"]["label"] == "claude:opus@xhigh"
    # The choice is remembered: the next start does not ask again.
    again = make_app(repo)
    async with again.run_test(size=SIZE) as pilot:
        await pilot.pause(0.3)
        assert not isinstance(again.screen, MaestroPicker) and again.maestro_spec.label() == "claude:opus@xhigh"


async def test_models_that_may_bill_ask_for_confirmation(repo):
    app = make_app(repo)
    async with app.run_test(size=SIZE) as pilot:
        await until(pilot, lambda: isinstance(app.screen, MaestroPicker))
        await pilot.press("enter")                          # fable: the focus moves on to its effort
        await pilot.pause(0.2)
        assert isinstance(app.screen, MaestroPicker)        # choosing the model must not close the dialog
        assert app.screen.query_one("#efforts").has_focus
        await pilot.press("enter")                          # "high" is preselected
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("enter")                          # "No" comes first
        await pilot.pause(0.2)
        assert app.maestro_spec is None
        await pilot.press("f2")
        await until(pilot, lambda: isinstance(app.screen, MaestroPicker))
        await pilot.press("enter")
        await pilot.pause(0.2)
        await pilot.press("down")                           # high -> xhigh
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("down", "enter")
        await until(pilot, lambda: app.maestro_spec is not None)
        assert app.maestro_spec.label() == "claude:fable@xhigh"


async def test_queued_ticket_runs_and_shows_in_both_tables(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        app.hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar algo",
                                      author=AgentReq(model="opus", role="investigador")))
        await until(pilot, lambda: app.hub.mailbox.get("T-001").state == M.DONE)
        await pilot.pause(2.5)
        tickets = app.query_one("#tickets", DataTable)
        assert tickets.row_count == 1 and str(tickets.get_row_at(0)[1]) == "HECHO"
        fleet = app.query_one("#fleet", DataTable)
        assert fleet.row_count == 1 and str(fleet.get_row_at(0)[6]) == F.DELIVERED
        # Tab to the fleet: the detail pane follows the highlighted agent.
        await pilot.press("tab")
        await pilot.pause(0.3)
        assert app.selected != MAESTRO_ID and "respuesta 1" in log_text(app, app.selected)
        await pilot.press("escape")
        assert isinstance(app.focused, Input)


async def test_decision_is_answered_from_the_inbox(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        app.hub.decisions.save(Decision(id="D-001", question="¿Rodar o esquivar?", options=["rodar", "esquivar"], recommended="rodar"))
        await pilot.press("f3")
        await until(pilot, lambda: isinstance(app.screen, InboxScreen))
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, DecisionScreen))
        await pilot.press("down", "enter")
        await until(pilot, lambda: app.hub.decisions.get("D-001").state == "answered")
        assert app.hub.decisions.get("D-001").answer == "esquivar"


async def test_waiting_ticket_can_be_approved(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        ticket = Ticket(id="T-001", kind="research", title="listo", author=AgentReq(model="opus"), state=M.AWAITING_HUMAN)
        app.hub.mailbox.create(ticket)
        await pilot.press("f3")
        await until(pilot, lambda: isinstance(app.screen, InboxScreen))
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, TicketScreen))
        await pilot.press("enter")           # first action: approve
        await until(pilot, lambda: app.hub.mailbox.get("T-001").state == M.DONE)


async def test_quit_asks_first_when_agents_are_working(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SLEEP", "30")
    app = make_app(repo, {"*": "slow"}, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        app.hub.mailbox.create(Ticket(id="T-001", kind="research", title="lento", author=AgentReq(model="opus")))
        await until(pilot, lambda: len(app.hub.fleet.live()) == 1)
        await pilot.press("ctrl+q")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("down", "enter")
        await until(pilot, lambda: app._quitting, timeout=5)
        await until(pilot, lambda: not app.hub.runs, timeout=30)
    assert not app.hub.fleet.live()
    # Reopening finds the ticket and marks it interrupted, ready to resume.
    again = make_app(repo, no_maestro=True)
    async with again.run_test(size=SIZE) as pilot:
        await pilot.pause(0.3)
        assert again.hub.mailbox.get("T-001").state == M.INTERRUPTED
