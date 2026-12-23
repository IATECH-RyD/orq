"""The three doors to approve and to ask for an integration (the command, the interface, the phone) do the same, and
the early look of an integration never holds the event loop of the last two (core/aprobar.py)."""

from __future__ import annotations

import asyncio
import threading

import pytest
from conftest import git
from test_lote import _asked, _branch, _setup, _waiting
from test_rama_dudosa import _failing
from test_rc import bridge_for, give, paired_phone
from test_tui import SIZE, make_app, until
from textual.widgets import OptionList

from orq import cli
from orq.core import integrate, models as M
from orq.core.models import AgentReq, Ticket
from orq.tui.screens import ConfirmScreen, TicketScreen


@pytest.fixture(autouse=True)
def nothing_from_outside(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)
    monkeypatch.setattr("orq.tui.app.local_server_up", lambda: False)


async def _choose(app, pilot, ticket_id: str, action: str) -> None:
    app.open_ticket(ticket_id)
    await until(pilot, lambda: isinstance(app.screen, TicketScreen) and bool(app.screen.query(OptionList)))
    listed = app.screen.query_one(OptionList)
    options = [str(listed.get_option_at_index(i).id) for i in range(listed.option_count)]
    await pilot.press(*["down"] * options.index(action), "enter")


def _escalate(box, ticket_id: str) -> None:
    ticket = box.get(ticket_id)
    ticket.state = M.ESCALATED
    ticket.history.append(M.HistoryItem(state=M.ESCALATED, note="tras 2 rondas de corrección sigue fallando"))
    box.save(ticket)


def _said_by_the_command(repo, capsys, ticket_id: str) -> str:
    capsys.readouterr()
    cli.main(["ticket", "approve", ticket_id, "-C", str(repo)])
    out = capsys.readouterr()
    return (out.out + out.err).strip().removeprefix("Error: ")


@pytest.fixture
def told(monkeypatch):
    """What the interface told the person."""
    from orq.tui.app import OrqApp

    said: list[str] = []
    real = OrqApp.notify

    def notify(self, message, **kwargs):
        said.append(str(message))
        return real(self, message, **kwargs)

    monkeypatch.setattr(OrqApp, "notify", notify)
    return said


@pytest.mark.parametrize("escalated", [False, True])
async def test_approving_from_the_phone_does_not_close_work_left_out_and_says_what_the_command_says(repo, capsys, escalated):
    _setup(repo)
    tip = _branch(repo, "T-001", {"a.txt": "a\n"})
    bridge, wire, _ = bridge_for(repo)
    box = bridge.hub.mailbox
    _waiting(bridge.hub, repo, "T-001", 100)
    if escalated:
        _escalate(box, "T-001")
    dev, key, _ = paired_phone()
    result = await give(bridge, wire, dev, key, {"op": "ticket.approve", "id": "T-001"})
    after = box.get("T-001")
    assert after.state == (M.ESCALATED if escalated else M.AWAITING_HUMAN) and not after.merge_requested
    said = result["error"] if escalated else result["text"]         # both are what today's app shows as they come
    assert result["ok"] is not escalated and "orq ticket integrate T-001" in said and "«Integrar»" in said
    if not escalated:
        assert after.delivered_commit == tip and after.history[-1].by == "humano"
        assert "Teléfono de prueba" in after.history[-1].note and "sin integrar" in after.history[-1].note
    assert _said_by_the_command(repo, capsys, "T-001") == said


@pytest.mark.parametrize("escalated", [False, True])
async def test_approving_from_the_interface_does_not_close_work_left_out_and_says_how_to_integrate_it(
        repo, capsys, told, escalated):
    _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        _waiting(app.hub, repo, "T-001", 100)
        if escalated:
            _escalate(app.hub.mailbox, "T-001")
        await _choose(app, pilot, "T-001", "approve")
        await until(pilot, lambda: any("orq ticket integrate T-001" in t for t in told)
                    or app.hub.mailbox.get("T-001").state == M.DONE)
        after = app.hub.mailbox.get("T-001")
        assert after.state == (M.ESCALATED if escalated else M.AWAITING_HUMAN) and not after.merge_requested
        [said] = [t for t in told if "orq ticket integrate T-001" in t]
    assert _said_by_the_command(repo, capsys, "T-001") == said


UNCHECKED = "no se pudo comprobar la rama orq/t-001: repite la orden"


async def test_approving_from_the_phone_a_branch_git_cannot_check_says_so_and_touches_nothing(repo, monkeypatch):
    _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    bridge, wire, _ = bridge_for(repo)
    box = bridge.hub.mailbox
    _waiting(bridge.hub, repo, "T-001", 100)
    before = len(box.get("T-001").history)
    dev, key, _ = paired_phone()
    _failing(monkeypatch, "rev-parse")
    result = await give(bridge, wire, dev, key, {"op": "ticket.approve", "id": "T-001"})
    assert not result["ok"] and result["error"] == UNCHECKED
    after = box.get("T-001")
    assert after.state == M.AWAITING_HUMAN and len(after.history) == before


async def test_approving_from_the_interface_a_branch_git_cannot_check_says_so_and_touches_nothing(
        repo, monkeypatch, told):
    _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        _waiting(app.hub, repo, "T-001", 100)
        before = len(app.hub.mailbox.get("T-001").history)
        _failing(monkeypatch, "rev-parse")
        await _choose(app, pilot, "T-001", "approve")
        await until(pilot, lambda: any("T-001" in t or UNCHECKED in t for t in told)
                    or app.hub.mailbox.get("T-001").state != M.AWAITING_HUMAN)
        after = app.hub.mailbox.get("T-001")
        assert after.state == M.AWAITING_HUMAN and len(after.history) == before
    assert UNCHECKED in told and not any("sin integrar" in t for t in told)


@pytest.mark.parametrize("case", ["research", "integrado", "sin rama"])
@pytest.mark.parametrize("door", ["interfaz", "teléfono"])
async def test_what_leaves_nothing_behind_is_closed_from_both(repo, case, door):
    _setup(repo)
    kind = "research" if case == "research" else "implement"
    if case != "sin rama":
        _branch(repo, "T-001", {"a.txt": "a\n"})        # a research's branch is nothing to integrate
    if case == "integrado":
        git(repo, "merge", "-q", "--squash", "orq/t-001")
        git(repo, "commit", "-q", "-m", "entra T-001")
    ticket = Ticket(id="T-001", kind=kind, title="x", author=AgentReq(model="opus"), state=M.AWAITING_HUMAN)
    if door == "teléfono":
        bridge, wire, _ = bridge_for(repo)
        bridge.hub.mailbox.create(ticket)
        dev, key, _ = paired_phone()
        assert (await give(bridge, wire, dev, key, {"op": "ticket.approve", "id": "T-001"}))["ok"]
        final = bridge.hub.mailbox.get("T-001")
        assert final.state == M.DONE and "Teléfono de prueba" in final.history[-1].note
        return
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        app.hub.mailbox.create(ticket)
        await _choose(app, pilot, "T-001", "approve")
        await until(pilot, lambda: app.hub.mailbox.get("T-001").state == M.DONE)


# -- the early look of an integration, out of the event loop -----------------------------------------------------------


@pytest.fixture
def looks(monkeypatch):
    """A slow early look: the threads it ran in, and an event that lets it go on (it waits 10 s at most)."""
    threads: list[int] = []
    go = threading.Event()

    def slow(*args, **kwargs) -> str:
        threads.append(threading.get_ident())
        if threads[-1] != threading.main_thread().ident:        # in the loop nobody could let it go
            go.wait(10)
        return ""

    monkeypatch.setattr(integrate, "precheck", slow)
    yield threads, go
    go.set()


async def _until(condition) -> None:
    for _ in range(200):
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("la condición no se cumplió a tiempo")


@pytest.mark.parametrize("meanwhile", ["nada", "cancelado"])
async def test_the_phone_asks_for_an_integration_without_holding_the_session(repo, looks, meanwhile):
    threads, go = looks
    _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    bridge, wire, _ = bridge_for(repo)
    box = bridge.hub.mailbox
    _waiting(bridge.hub, repo, "T-001", 100)
    dev, key, _ = paired_phone()
    asked = asyncio.create_task(give(bridge, wire, dev, key, {"op": "ticket.integrate", "id": "T-001"}))
    await _until(lambda: threads)
    assert threads == [threads[0]] and threads[0] != threading.main_thread().ident and not asked.done()
    if meanwhile == "cancelado":            # now that the session goes on, the ticket may move while it is looked at
        box.transition("T-001", M.CANCELLED, "ya no", by="humano")
    go.set()
    result = await asked
    after = box.get("T-001")
    if meanwhile == "cancelado":
        assert after.state == M.CANCELLED and not after.merge_requested
        assert not result["ok"] and "cambió mientras" in result["error"]
    else:
        assert result["ok"] and "Integración pedida" in result["text"] and after.merge_requested


@pytest.mark.parametrize("meanwhile", ["nada", "cancelado"])
async def test_the_interface_asks_for_an_integration_without_freezing(repo, looks, told, monkeypatch, meanwhile):
    threads, go = looks
    monkeypatch.setattr("orq.core.scheduler.Scheduler.tick", lambda self: None)       # only asked for, not integrated
    _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        box = app.hub.mailbox
        _waiting(app.hub, repo, "T-001", 100)
        await _choose(app, pilot, "T-001", "integrate")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("down", "enter")
        await until(pilot, lambda: bool(threads))
        assert threads[0] != threading.main_thread().ident and not box.get("T-001").merge_requested
        if meanwhile == "cancelado":
            box.transition("T-001", M.CANCELLED, "ya no", by="humano")
        go.set()
        if meanwhile == "cancelado":
            await until(pilot, lambda: any("cambió mientras" in t for t in told))
            assert box.get("T-001").state == M.CANCELLED and not box.get("T-001").merge_requested
        else:
            await until(pilot, lambda: box.get("T-001").merge_requested)


async def test_the_interface_asks_for_a_whole_batch_without_freezing(repo, looks, monkeypatch):
    threads, go = looks
    monkeypatch.setattr("orq.core.scheduler.Scheduler.tick", lambda self: None)
    _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"})
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        _waiting(app.hub, repo, "T-001", 100)
        _waiting(app.hub, repo, "T-002", 200)
        await _choose(app, pilot, "T-001", "integrate_all")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("down", "enter")
        await until(pilot, lambda: bool(threads))
        go.set()
        await until(pilot, lambda: bool(_asked(app.hub, "T-002")))
        assert len(threads) == 2 and threading.main_thread().ident not in threads
