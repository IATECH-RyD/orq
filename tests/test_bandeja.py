"""F3 as a list to go through: after each item, the next one (tui/app.py ``_show_inbox``)."""

from __future__ import annotations

from textual.widgets import OptionList

from orq.core import deliveries, models as M
from orq.core.models import AgentReq, Decision, Ticket
from orq.tui import render
from orq.tui.screens import ConfirmScreen, DecisionScreen, DeliveriesScreen, InboxScreen, TicketScreen
from test_tui import SIZE, make_app, until


def _ticket(app, ticket_id: str, **kw) -> None:
    app.hub.mailbox.create(Ticket(**{"id": ticket_id, "kind": "research", "title": "listo", "author": AgentReq(model="opus"),
                                     "state": M.AWAITING_HUMAN, **kw}))


async def _on(pilot, app, key: str) -> None:
    """The inbox is open, with the cursor on ``key``."""
    def there() -> bool:
        if not isinstance(app.screen, InboxScreen) or not app.screen.query(OptionList):
            return False
        listed = app.screen.query_one(OptionList)
        return listed.has_focus and listed.highlighted is not None \
            and listed.get_option_at_index(listed.highlighted).id == key
    await until(pilot, there)


async def _dialog(pilot, app, kind) -> None:
    await until(pilot, lambda: isinstance(app.screen, kind) and bool(app.screen.query(OptionList))
                and app.screen.query_one(OptionList).has_focus)


async def _choose(pilot, app, action: str) -> None:
    await _dialog(pilot, app, TicketScreen)
    listed = app.screen.query_one(OptionList)
    listed.highlighted = listed.get_option_index(action)
    await pilot.press("enter")


async def test_each_answer_and_approval_goes_back_to_the_next_item(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        for n in (1, 2):
            app.hub.decisions.save(Decision(id=f"D-00{n}", question="¿Cuál?", options=["a", "b"]))
        for n in (1, 2, 3):
            _ticket(app, f"T-00{n}")
        await pilot.press("f3")
        await _on(pilot, app, "decision:D-001")
        await pilot.press("enter")
        await _dialog(pilot, app, DecisionScreen)
        await pilot.press("enter")
        await _on(pilot, app, "decision:D-002")             # the next one, not the first ticket nor nothing
        await pilot.press("down", "enter")                  # T-001
        await _choose(pilot, app, "approve")
        await _on(pilot, app, "ticket:T-002")
        assert app.hub.mailbox.get("T-001").state == M.DONE
        await pilot.press("down", "enter")                  # T-003, the last: back to the one before it
        await _choose(pilot, app, "cancel")
        await _on(pilot, app, "ticket:T-002")
        await pilot.press("enter")
        await _dialog(pilot, app, TicketScreen)
        await pilot.press("escape")                         # Esc leaves, wherever it is
        await until(pilot, lambda: len(app.screen_stack) == 1)
        await pilot.press("f3")
        await _on(pilot, app, "decision:D-002")
        await pilot.press("escape")
        await until(pilot, lambda: len(app.screen_stack) == 1)


async def test_the_last_one_leaves_no_empty_list_behind(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        _ticket(app, "T-001")
        await pilot.press("f3")
        await _on(pilot, app, "ticket:T-001")
        await pilot.press("enter")
        await _choose(pilot, app, "approve")
        await until(pilot, lambda: app.hub.mailbox.get("T-001").state == M.DONE and len(app.screen_stack) == 1)
        await pilot.pause(0.3)
        assert len(app.screen_stack) == 1


async def test_after_reading_the_deliveries_the_ticket_is_there_to_be_approved(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        folder = deliveries.folder(app.hub.state_dir)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "T-001-autor-r0.md").write_text("# Informe\n", encoding="utf-8")
        _ticket(app, "T-001")
        _ticket(app, "T-002")
        await pilot.press("f3")
        await _on(pilot, app, "ticket:T-001")
        await pilot.press("enter")
        await _choose(pilot, app, "deliveries")
        await _dialog(pilot, app, DeliveriesScreen)
        await pilot.press("escape")
        await _choose(pilot, app, "approve")                # without F3 again
        await _on(pilot, app, "ticket:T-002")
        assert app.hub.mailbox.get("T-001").state == M.DONE


async def test_saying_no_to_an_integration_stays_on_it(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        _ticket(app, "T-001")
        _ticket(app, "T-002", kind="implement")
        _ticket(app, "T-003")
        await pilot.press("f3")
        await _on(pilot, app, "ticket:T-001")
        await pilot.press("down", "enter")
        await _choose(pilot, app, "integrate")
        await _dialog(pilot, app, ConfirmScreen)
        await pilot.press("enter")                          # a reflex Enter says no
        await _on(pilot, app, "ticket:T-002")
        assert not app.hub.mailbox.get("T-002").merge_requested


async def test_what_was_asked_to_be_integrated_is_neither_listed_nor_counted(repo, monkeypatch):
    app = make_app(repo, no_maestro=True)
    monkeypatch.setattr(app.scheduler, "tick", lambda: None)            # it stays asked for
    counted: list[int] = []
    real = render.header_text
    monkeypatch.setattr(render, "header_text", lambda *a, **kw: counted.append(kw["waiting"]) or real(*a, **kw))
    async with app.run_test(size=SIZE) as pilot:
        _ticket(app, "T-001", kind="implement", merge_requested=True)
        _ticket(app, "T-002")
        await until(pilot, lambda: len(app._tickets) == 2)
        await until(pilot, lambda: counted[-1] == 1)
        await pilot.press("f3")
        await _on(pilot, app, "ticket:T-002")
        assert app.screen.keys() == ["ticket:T-002"]
        for ticket in app.hub.mailbox.list():               # the phone's own rule says the same
            from orq.rc.bridge import ticket_summary
            assert ticket_summary(ticket, app.hub.state_dir)["needs_human"] == render.needs_person(ticket)
