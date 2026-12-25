"""The interface, driven headless with Textual's pilot and scripted CLIs."""

from __future__ import annotations

import time

import pytest
from conftest import fake_argv
from textual import events
from textual.widgets import DataTable, RichLog, Static

from orq.config import MaestroSpec, load_profile
from orq.core import fleet as F, models as M
from orq.core.catalog import claude_choices
from orq.core.hub import Hub
from orq.core.maestro import MAESTRO_ID
from orq.core.models import AgentReq, Decision, Ticket
from orq.tui.app import OrqApp
from orq.tui.prompt import PromptBox
from orq.tui.schema import Drop, SchemaView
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
        assert isinstance(app.focused, PromptBox)
        assert "Sin Maestro" in log_text(app)


async def test_message_reaches_the_maestro_and_the_answer_is_shown(repo):
    app = make_app(repo, maestro=MaestroSpec.parse("claude:opus@high"))
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press(*"hola")
        await pilot.press("enter")
        await until(pilot, lambda: MAESTRO_ID in app.hub.fleet.agents and app.hub.fleet.agents[MAESTRO_ID].state == F.IDLE)
        table = app.query_one("#fleet", DataTable)
        await until(pilot, lambda: table.row_count == 1)          # the fleet table refreshes on its own clock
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


#: what on_mount hands to set_interval, apart from the scheduler's _tick
DRAWING = ("_refresh_fleet", "_pulse_links", "_refresh_tickets", "_refresh_pendientes", "action_refresh_quota")


def record_work(app, monkeypatch) -> list[str]:
    """What the timers ask for: the scheduler's turn, the links' animation and what they spawn."""
    ran: list[str] = []
    monkeypatch.setattr(app.scheduler, "tick", lambda: ran.append("tick"))
    monkeypatch.setattr(SchemaView, "animate_links", lambda self: ran.append("links"))
    monkeypatch.setattr(app, "_spawn", lambda coro: (ran.append(coro.__name__), coro.close()))
    return ran


@pytest.mark.parametrize("leaving", ["the widgets are gone", "exit was asked for"])
async def test_a_late_timer_does_not_fail_while_the_app_closes(repo, monkeypatch, leaving):
    app = make_app(repo, no_maestro=True, view="schema")
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.2)
        ran = record_work(app, monkeypatch)
        if leaving == "the widgets are gone":
            await app.screen.remove_children()   # what Textual does on the way out, before it stops the timers
        else:
            app.exit()
        ran.clear()                              # no await from here on: only the calls below
        app._first_ticket_pass = True            # or _refresh_tickets returns before it touches the screen
        for name in DRAWING:
            getattr(app, name)()
        # the quota draws on no widget: it is only left out once the app has ended
        assert ran == (["go"] if leaving == "the widgets are gone" else [])
        if leaving == "exit was asked for":
            app._tick()
            assert ran == []


@pytest.mark.parametrize("table_id", ["tickets", "fleet"])
async def test_a_late_row_notice_does_not_fail_once_the_screens_are_gone(repo, table_id):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.2)
        table = app.query_one(f"#{table_id}", DataTable)
        table.add_row(*[""] * len(table.columns), key="T-001")
        notice = DataTable.RowHighlighted(table, 0, table.coordinate_to_cell_key((0, 0)).row_key)
        handler = app._ticket_highlighted if table_id == "tickets" else app._fleet_highlighted
        stack = app._screen_stack
        screens = list(stack)
        stack.clear()                            # no await until they are back: what is left while the app closes
        try:
            handler(notice)
            app.on_descendant_focus(events.DescendantFocus(table))
        finally:
            stack.extend(screens)


async def test_the_scheduler_does_not_depend_on_any_widget(repo, monkeypatch):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.2)
        ran = record_work(app, monkeypatch)
        await app.screen_stack[0].query_one("#header").remove()
        assert not app._can_draw()               # a widget the drawing needs is missing, and the app is alive
        ran.clear()
        app._tick()
        assert "tick" in ran


async def test_while_orq_stops_its_agents_the_screen_goes_on_drawing(repo, monkeypatch):
    app = make_app(repo, no_maestro=True, view="schema")
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.2)
        ran = record_work(app, monkeypatch)
        app._quitting = True                     # _close_everything is waiting for the agents
        app.hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar algo",
                                      author=AgentReq(model="opus", role="investigador")))
        app._last_notice = "deteniendo los agentes"
        app._refresh_fleet()
        assert "deteniendo los agentes" in str(app.query_one("#header", Static).render())
        app._refresh_tickets()
        assert app.query_one("#tickets", DataTable).row_count == 1
        app.hub.fleet.register("a", role="autor", engine="claude", model="opus", ticket_id="T-001")
        ran.clear()
        app._pulse_links()
        app.action_refresh_quota()
        app._tick()                              # leaving: nothing new is launched
        assert ran == ["links", "go"]


async def test_the_links_move_at_most_four_times_a_second_and_only_when_seen_with_an_agent_at_work(repo, monkeypatch):
    every: dict[str, float] = {}
    real = OrqApp.set_interval

    def set_interval(self, interval, callback=None, **kwargs):
        every[getattr(callback, "__name__", "")] = interval
        return real(self, interval, callback, **kwargs)

    monkeypatch.setattr(OrqApp, "set_interval", set_interval)
    app = make_app(repo, no_maestro=True, view="schema")
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.2)
        assert every["_pulse_links"] >= 0.25
        ran = record_work(app, monkeypatch)

        def pulsed() -> bool:
            ran.clear()                          # no await inside: the real timer cannot run into it
            app._pulse_links()
            return ran == ["links"]

        assert not pulsed()                      # no agent at work
        view = app.hub.fleet.register("a", role="autor", engine="claude", model="opus", ticket_id="T-001")
        assert pulsed()
        app.orq_view = "table"                   # the schema is not on screen
        assert not pulsed()
        app.orq_view = "schema"
        app.push_screen(ConfirmScreen("título", "pregunta"))
        await pilot.pause(0.2)
        assert not pulsed()                      # something covers it
        await app.pop_screen()
        view.state = F.DELIVERED
        assert not pulsed()


async def test_the_light_travels_as_fast_as_it_did_with_fewer_drawings(repo, monkeypatch):
    app = make_app(repo, no_maestro=True, view="schema")
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.2)
        app.hub.fleet.register("a", role="autor", engine="claude", model="opus", ticket_id="T-001")
        schema = app.query_one(SchemaView)
        drawn: list[int] = []
        monkeypatch.setattr(schema, "_draw_links", lambda: drawn.append(schema._frame))
        # no await from here on: neither the timers nor the next sync get in between
        schema._wiring = (80, 40, [Drop(10, "white", 1, "white")], False, False)
        start, app._pulse_ms = schema._frame, 0
        for _ in range(36):                      # nine seconds of drawings, one every 250 ms
            app._pulse_links()
        assert len(drawn) == 36                  # one drawing each time, not one per frame
        assert schema._frame - start == 100      # and the light where nine seconds of 90 ms frames took it
        assert {b - a for a, b in zip(drawn, drawn[1:])} == {2, 3}


async def test_a_timer_still_lets_other_errors_through(repo, monkeypatch):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.2)

        def broken():
            raise RuntimeError("otro fallo")

        with monkeypatch.context() as patch:     # no await inside: the real timer cannot run into it
            patch.setattr(app.hub.mailbox, "mtimes", broken)
            with pytest.raises(RuntimeError, match="otro fallo"):
                app._refresh_tickets()


async def test_queued_ticket_runs_and_shows_in_both_tables(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        app.hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar algo",
                                      author=AgentReq(model="opus", role="investigador")))
        await until(pilot, lambda: app.hub.mailbox.get("T-001").state == M.DONE)
        tickets = app.query_one("#tickets", DataTable)
        fleet = app.query_one("#fleet", DataTable)
        await until(pilot, lambda: tickets.row_count == 1 and str(tickets.get_row_at(0)[1]) == "HECHO"     # both repaint
                    and fleet.row_count == 1 and str(fleet.get_row_at(0)[6]) == F.DELIVERED)             # on a timer
        assert tickets.row_count == 1 and str(tickets.get_row_at(0)[1]) == "HECHO"
        assert fleet.row_count == 1 and str(fleet.get_row_at(0)[6]) == F.DELIVERED
        # Tab to the fleet: the detail pane follows the highlighted agent.
        await pilot.press("tab")
        await pilot.pause(0.3)
        assert app.selected != MAESTRO_ID and "respuesta 1" in log_text(app, app.selected)
        await pilot.press("escape")
        assert isinstance(app.focused, PromptBox)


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


# -- «Te toca» (core/pendientes.py): the list of what the person has to do, pinned on the main screen -------------

from orq.core import pendientes  # noqa: E402


def panel(app) -> Static:
    return app.query_one("#pendientes", Static)


def panel_text(app) -> str:
    return panel(app).render().plain if panel(app).display else ""


def put_steps(app, *steps: str, by: str = "maestro") -> None:
    """What the Maestro does from its terminal: another process writes the file."""
    pendientes.put(app.hub.state_dir, list(steps), by=by)


async def test_the_panel_is_hidden_without_steps_and_shows_them_numbered_when_there_are(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.3)
        assert not panel(app).display
        put_steps(app, "Ahora: instala el APK", "Cuando te avise: prueba el login con T-012")
        await until(pilot, lambda: panel(app).display, timeout=5)      # no restart: the timer saw the file change
        text = panel_text(app)
        assert "TE TOCA" in text and "2 por hacer" in text
        assert " 1. Ahora: instala el APK" in text and " 2. Cuando te avise: prueba el login con T-012" in text
        dump = screen_lines(app)                                       # the screen as text: under the header, over the tables
        assert dump.index(next(line for line in dump if "TE TOCA" in line)) < dump.index(
            next(line for line in dump if "Ticket" in line and "Estado" in line))


def screen_lines(app) -> list[str]:
    """What the screen shows, as text: the SVG a screenshot gives, back to lines."""
    import html
    import re

    svg = app.export_screenshot()
    rows: dict[float, list[tuple[float, str]]] = {}
    for x, y, body in re.findall(r'<text[^>]*?x="([\d.]+)" y="([\d.]+)"[^>]*>(.*?)</text>', svg):
        rows.setdefault(float(y), []).append((float(x), html.unescape(body).replace("\xa0", " ")))
    return ["".join(t for _, t in sorted(parts)).rstrip() for _, parts in sorted(rows.items())]


@pytest.mark.parametrize("view", ["table", "schema"])
async def test_notices_and_messages_do_not_cover_or_move_the_panel(repo, view):
    app = make_app(repo, {"*": "ok"}, maestro=MaestroSpec.parse("claude:opus@high"), view=view)
    # every wait is for what has to happen; the deadline only keeps a broken run from hanging
    hang = 120
    async with app.run_test(size=SIZE) as pilot:
        put_steps(app, "Ahora: aprueba T-001", "Luego: contesta D-001")
        # displayed comes before laid out: until the next layout its region is still empty
        await until(pilot, lambda: panel(app).display and panel(app).region.height > 0, timeout=hang)
        before = panel(app).region
        assert before.y >= 5 and before.height >= 3              # right under the header
        # notices of tickets and locks, and a conversation with the Maestro that fills its log
        for number in range(1, 6):
            app.hub.mailbox.create(Ticket(id=f"T-00{number}", kind="research", title=f"aviso {number}",
                                          author=AgentReq(model="opus", role="investigador"), state=M.AWAITING_HUMAN))
        for number in range(60):
            app.hub.note(f"cerrojo {number} liberado")
        await pilot.press(*"hola")
        await pilot.press("enter")
        await until(pilot, lambda: "respuesta 1" in log_text(app), timeout=hang)
        # the timer of the tickets has drawn the five, and so has given their notices
        await until(pilot, lambda: app.query_one("#tickets", DataTable).row_count == 5, timeout=hang)
        await pilot.pause()                                      # lay out what those notices changed
        assert panel(app).display and panel(app).region == before
        assert "Ahora: aprueba T-001" in panel_text(app) and "Luego: contesta D-001" in panel_text(app)
        assert any("Ahora: aprueba T-001" in line for line in screen_lines(app))
        conversation = "#log" if view == "table" else "#maestro-log"
        small = app.query_one(conversation).region.area
        await pilot.press("f4")                                  # zoom on the conversation: the panel stays
        await until(pilot, lambda: app.query_one(conversation).region.area > small, timeout=hang)
        assert panel(app).display and panel(app).region == before


async def test_marking_a_step_updates_the_panel_and_it_goes_away_with_the_last_one(repo):
    from orq.tui.screens import PendientesScreen

    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        put_steps(app, "uno", "dos", "tres")
        await until(pilot, lambda: panel(app).display, timeout=5)
        await pilot.press("f7")
        await until(pilot, lambda: isinstance(app.screen, PendientesScreen))
        await pilot.press("enter")                               # the first step still to do: «uno»
        await pilot.pause(0.3)
        steps = pendientes.load(app.hub.state_dir).steps
        assert [s.done for s in steps] == [True, False, False] and steps[0].done_by == "humano"
        assert isinstance(app.screen, PendientesScreen)          # stays open to mark the next
        text = panel_text(app)
        assert "2 por hacer" in text and "1 hecho" in text and " uno" not in text and " 2. dos" in text
        await pilot.press("down", "down", "enter")               # «tres» (the cursor kept the row it was on)
        await pilot.press("up", "enter")                         # «dos»
        await pilot.pause(0.3)
        assert all(s.done for s in pendientes.load(app.hub.state_dir).steps)
        assert not panel(app).display                            # nothing left to do: the panel is gone
        await pilot.press("enter")                               # on a done step Enter takes it back
        await pilot.pause(0.3)
        assert panel(app).display and "1 por hacer" in panel_text(app)
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, PendientesScreen))


async def test_a_change_made_from_outside_shows_without_restarting(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        put_steps(app, "primero")
        await until(pilot, lambda: "primero" in panel_text(app), timeout=5)
        put_steps(app, "segundo", "tercero")                     # replaced
        await until(pilot, lambda: "segundo" in panel_text(app) and "primero" not in panel_text(app), timeout=5)
        pendientes.mark(app.hub.state_dir, [1], by="humano")     # marked from `orq pendientes hecho 1`
        await until(pilot, lambda: "1 por hacer" in panel_text(app) and "segundo" not in panel_text(app), timeout=5)
        pendientes.clear(app.hub.state_dir, by="maestro")
        await until(pilot, lambda: not panel(app).display, timeout=5)


async def test_the_list_is_there_when_orq_opens(repo):
    pendientes.put(load_profile(repo).state_dir, ["de antes"], by="maestro")
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.3)
        assert panel(app).display and "de antes" in panel_text(app)


@pytest.mark.parametrize("content", ["", '{"steps": [{"text": "a", "do', "[1]", "\x00\x01"])
async def test_a_corrupt_file_does_not_break_the_interface(repo, content):
    path = load_profile(repo).state_dir / pendientes.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(2.5)                                   # several timer turns on the broken file
        assert not panel(app).display
        assert "lista de pendientes" in log_text(app) and log_text(app).count("lista de pendientes") == 1
        await pilot.press("f7")                                  # still opens, and says why there is nothing
        await pilot.pause(0.3)
        assert app.screen.query_one("#pend-note", Static).render().plain.startswith("la lista de pendientes")
        await pilot.press("escape")
        put_steps(app, "ya sí")                                  # a new list repairs it
        await until(pilot, lambda: panel(app).display and "ya sí" in panel_text(app), timeout=5)


async def test_a_step_that_names_a_ticket_or_a_decision_opens_it(repo):
    from orq.tui.screens import PendientesScreen

    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        app.hub.mailbox.create(Ticket(id="T-001", kind="research", title="listo", author=AgentReq(model="opus"),
                                      state=M.AWAITING_HUMAN))
        app.hub.decisions.save(Decision(id="D-001", question="¿Rodar o esquivar?", options=["rodar", "esquivar"]))
        put_steps(app, "Aprueba T-001", "Contesta D-001", "Sin ningún id", "Mira T-077")
        await until(pilot, lambda: panel(app).display, timeout=5)
        await pilot.press("f7")
        await until(pilot, lambda: isinstance(app.screen, PendientesScreen))
        await pilot.press("o")                                   # T-001
        await until(pilot, lambda: isinstance(app.screen, TicketScreen))
        await pilot.press("escape")
        await pilot.press("f7")
        await until(pilot, lambda: isinstance(app.screen, PendientesScreen))
        await pilot.press("down", "o")                           # D-001
        await until(pilot, lambda: isinstance(app.screen, DecisionScreen))
        await pilot.press("escape")
        await pilot.press("f7")
        await until(pilot, lambda: isinstance(app.screen, PendientesScreen))
        await pilot.press("down", "down", "o")                   # no id: says so and stays
        await pilot.pause(0.3)
        assert isinstance(app.screen, PendientesScreen)
        await pilot.press("down", "o")                           # T-077 does not exist: says so, opens nothing
        await pilot.pause(0.3)
        assert not isinstance(app.screen, (TicketScreen, DecisionScreen))


async def test_a_step_is_plain_text_in_the_panel(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        put_steps(app, "[bold red]hola[/] [link=http://x]pulsa[/link] [")
        await until(pilot, lambda: panel(app).display, timeout=5)
        assert "[bold red]hola[/] [link=http://x]pulsa[/link] [" in panel_text(app)
        await pilot.press("f7")
        await pilot.pause(0.3)
        assert "[bold red]hola[/]" in app.screen.query_one("#pend-steps").get_option_at_index(0).prompt.plain


async def test_f7_without_steps_opens_nothing(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(0.3)
        await pilot.press("f7")
        await pilot.pause(0.3)
        assert len(app.screen_stack) == 1 and not panel(app).display


async def test_a_mark_on_a_list_replaced_meanwhile_is_not_applied(repo):
    from orq.tui.screens import PendientesScreen

    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        put_steps(app, "viejo uno", "viejo dos")
        await until(pilot, lambda: panel(app).display, timeout=5)
        await pilot.press("f7")
        await until(pilot, lambda: isinstance(app.screen, PendientesScreen))
        put_steps(app, "nuevo uno", "nuevo dos")                 # the Maestro replaced it while the dialog was open
        await pilot.press("enter")
        await pilot.pause(0.3)
        assert not any(s.done for s in pendientes.load(app.hub.state_dir).steps)
        assert "nuevo uno" in app.screen.query_one("#pend-steps").get_option_at_index(0).prompt.plain
