"""The schema view: boxes by ticket, colours by lab, files and skills per agent, the Nova star."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from conftest import fake_argv, fixture_cwd, fixture_lines

from orq.adapters import RunSpec, get_adapter
from orq.adapters.base import classify_tool
from orq.config import MaestroSpec, load_profile
from orq.core import events as E, fleet as F, models as M
from orq.core.catalog import claude_choices
from orq.core.events import Ev
from orq.core.fleet import Fleet
from orq.core.hub import Hub
from orq.core.labs import lab_color
from orq.core.maestro import MAESTRO_ID
from orq.core.models import AgentReq, ReviewReq, RunRecord, Scope, Ticket
from orq.tui import brand, render, schema
from orq.tui.app import OrqApp
from orq.tui.prompt import PromptBox
from orq.tui.schema import AgentCard, SchemaView, TicketColumn
from orq.tui.screens import AgentDetailScreen, TicketScreen

SIZE = (200, 54)


@pytest.fixture(autouse=True)
def no_real_quota_calls(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)
    monkeypatch.setattr("orq.tui.app.local_server_up", lambda: False)


async def until(pilot, condition, timeout: float = 20.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return
        await pilot.pause(0.1)
    raise AssertionError("la condición no se cumplió a tiempo")


def make_app(repo, scenarios=None, **kwargs) -> OrqApp:
    profile = load_profile(repo)
    hub = Hub(profile)
    hub.argv_factory = fake_argv(scenarios or {"*": "ok"})
    kwargs.setdefault("choices", claude_choices())
    return OrqApp(profile, hub=hub, **kwargs)


# -- what each agent touched -------------------------------------------------

def test_tool_calls_are_classified_by_what_they_touch(tmp_path):
    inside = str(tmp_path / "src" / "a.py")
    assert classify_tool("Read", {"file_path": inside}, tmp_path) == {"op": "read", "file": "src/a.py"}
    assert classify_tool("Edit", {"file_path": inside}, tmp_path) == {"op": "write", "file": "src/a.py"}
    assert classify_tool("write_file", {"Path": inside}, tmp_path) == {"op": "write", "file": "src/a.py"}
    assert classify_tool("Skill", {"skill": "/unity-test"}) == {"op": "skill", "skill": "unity-test"}
    manual = str(tmp_path / ".claude" / "skills" / "playbook-combat" / "SKILL.md")
    assert classify_tool("Read", {"file_path": manual}, tmp_path)["skill"] == "playbook-combat"
    assert classify_tool("Bash", {"command": "ls"})["op"] == "shell"
    assert classify_tool("Agent", {"subagent_type": "Explore"})["op"] == "subagent"
    assert classify_tool("AlgoNuevo", {"x": 1}) == {"op": "other"}


def test_fleet_keeps_files_and_skills_per_agent():
    name = "claude_tools_partials.ndjson"
    fleet = Fleet()
    fleet.register("a1", role="autor", engine="claude", model="opus")
    parser = get_adapter("claude").parser(RunSpec(agent_id="a1", engine="claude", model="m", cwd=fixture_cwd(name)))
    for line in fixture_lines(name):
        for ev in parser.feed(line):
            ev.agent_id = "a1"
            fleet.apply(ev)
    view = fleet.agents["a1"]
    assert view.files_read == ["nota.txt"] and view.files_written == ["salida.txt"] and view.skills == []
    # A file read twice is listed once, most recent last; a skill counts when its manual is read.
    for path in ("b.py", "a.py", "b.py"):
        fleet.apply(Ev(E.TOOL_START, "Read", {"id": path, "op": "read", "file": path}, agent_id="a1"))
    fleet.apply(Ev(E.TOOL_START, "Read", {"id": "s", "op": "read", "file": "skills/x/SKILL.md", "skill": "x"}, agent_id="a1"))
    fleet.apply(Ev(E.TOOL_START, "Skill", {"id": "k", "op": "skill", "skill": "unity-test"}, agent_id="a1"))
    assert view.files_read[-3:] == ["a.py", "b.py", "skills/x/SKILL.md"] and view.skills == ["x", "unity-test"]


# -- drawing -----------------------------------------------------------------

def test_effort_is_a_meter_and_the_model_wears_its_labs_colour():
    assert [schema.effort_meter(e, "red").plain for e in ("low", "medium", "high", "xhigh", "max")] == [
        "█░░░░", "██░░░", "███░░", "████░", "█████"]
    assert schema.effort_meter(None, "red").plain == ""
    opus = schema.model_text("opus", "high")
    assert opus.plain == "opus ███░░ high" and lab_color("anthropic") in str(opus.spans[0].style)
    neon = schema.model_text("gemini-4-neon-xhigh", None)
    assert neon.plain == "neon ████░ xhigh" and lab_color("google") in str(neon.spans[0].style)
    assert schema.model_text("gemini-pro-orchestrator-neon", None).plain == "orchestrator-neon"
    assert lab_color("anthropic") != lab_color("google")


def test_columns_share_the_terminal_or_scroll():
    assert schema.column_width(200, 3) == 63            # three columns fill a wide terminal
    assert schema.column_width(200, 4) == 47            # four still fit whole
    assert schema.column_width(200, 9) == 47            # nine do not: four whole ones, the rest scroll
    assert schema.column_width(300, 1) == schema.COLUMN_MAX
    assert schema.column_width(60, 5) == 54             # a narrow terminal shows one whole column
    assert schema.column_width(40, 5) == schema.COLUMN_MIN


def test_card_summarises_an_agent_in_a_few_lines():
    fleet = Fleet()
    view = fleet.register("a1", role="ingeniero de gameplay", engine="claude", model="opus", effort="high", ticket_id="T-1")
    now = time.time()
    for ev in (
        Ev(E.INIT, "", {"session_id": "s"}, agent_id="a1", ts=now - 60),
        Ev(E.TOOL_START, "Skill /unity-test", {"id": "k", "op": "skill", "skill": "unity-test"}, agent_id="a1", ts=now - 50),
        Ev(E.TOOL_END, "", {"id": "k"}, agent_id="a1", ts=now - 49),
        Ev(E.USAGE, "", {"context_tokens": 68000, "output_tokens": 9000}, agent_id="a1", ts=now - 40),
        Ev(E.TOOL_START, "Subagente Explore: buscar", {"id": "toolu_x1", "op": "subagent"}, agent_id="a1", ts=now - 30),
        Ev(E.SUBAGENT_START, "", {"id": "toolu_x1", "role": "Explore", "description": "buscar usos"}, agent_id="a1", ts=now - 30),
        Ev(E.TOOL_START, 'Grep "CancelKind"', {"id": "g", "op": "search"}, parent="toolu_x1", agent_id="a1", ts=now - 5),
    ):
        fleet.apply(ev)
    view.context_window = 200000
    child = [v for v in fleet.agents.values() if v.parent_id == "a1"]
    lines = schema.agent_card(view, child, now, 600, inner=40).plain.splitlines()
    assert lines[0] == "1 ingeniero de gameplay"
    assert lines[1] == "opus ███░░ high  vía claude"
    assert lines[2].startswith("● SUBAGENTE")
    assert "68k/9k tok" in lines[4] and "ctx 34%" in lines[4]
    assert lines[5] == "skill unity-test"
    assert lines[6].startswith("└ 1a Explore") and "Grep" in lines[6]
    assert all(len(line) <= 44 for line in lines)


def test_column_foot_lists_files_deliverables_and_earlier_runs():
    fleet = Fleet()
    view = fleet.register("a1", role="autor", engine="claude", model="opus", ticket_id="T-1")
    view.files_written += ["src/a.py", "src/deep/b.py"]
    view.files_read += ["docs/adr.md", "src/a.py"]
    ticket = Ticket(id="T-1", kind="implement", title="x", author=AgentReq(model="opus"), state=M.AWAITING_HUMAN,
                    scope=Scope(branch="orq/t-1"), gates=["tests"], delivery="C:/x/T-1-auditor-r0.md",
                    verdicts=[{"verdict": "APPROVE", "findings": 2, "verified": 2}],
                    runs=[RunRecord(agent_id="antes", role="auditor", engine="agy", model="gemini-4-neon-high", ok=True,
                                    tokens_in=18000, tokens_out=567)])
    text = schema.column_foot(ticket, [view], [view], 50).plain
    assert "editados   2: b.py, a.py" in text
    assert "leídos     1: adr.md" in text                 # a file that was also edited is listed once
    assert "rama       orq/t-1" in text and "compuertas tests" in text
    assert "veredicto  APPROVE  2/2 citas ok" in text and "entrega    T-1-auditor-r0.md" in text
    assert "hecho      auditor neon high 18k/567" in text


def test_links_join_the_maestro_to_each_column():
    Drop = schema.Drop
    drawn = schema.links(41, 20, [Drop(5, "red"), Drop(20, "red"), Drop(35, "red")], False, False).plain.splitlines()
    assert drawn[0][20] == "│" and drawn[0].count("│") == 1
    assert drawn[1][5] == "┌" and drawn[1][20] == "┼" and drawn[1][35] == "┐" and set(drawn[1][6:20]) == {"─"}
    assert [drawn[2][x] for x in (5, 20, 35)] == ["│", "│", "│"]
    more = schema.links(41, 20, [Drop(5, "red"), Drop(60, "red")], False, True).plain.splitlines()
    assert more[1][-1] == "▸" and more[1][20] == "┴"      # a column off the right edge is announced, not drawn
    assert schema.links(41, 20, [], False, False).plain == ""


def test_light_runs_along_the_line_of_a_working_column():
    Drop = schema.Drop
    heavy = set(schema.HEAVY.values())

    def lit(frame, flow):
        text = schema.links(41, 20, [Drop(5, "red", flow, "#e0825c"), Drop(35, "red")], False, False, frame=frame)
        cells, row, col = [], 0, 0
        for char in text.plain:
            if char == "\n":
                row, col = row + 1, 0
                continue
            if char in heavy:
                cells.append((row, col))
            col += 1
        return cells

    # Reporting up: the light starts under the rail at the column and moves towards the Maestro.
    assert lit(0, 1) == [(2, 5)]
    later = lit(5, 1)
    assert later and all(row == 1 for row, _ in later) and max(col for _, col in later) > 5
    assert max(col for _, col in lit(8, 1)) > max(col for _, col in later)
    # Handing down: the same path, the other way.
    assert lit(0, -1) == [(0, 20)]
    assert min(col for _, col in lit(8, -1)) < 20
    # A quiet column carries no light, and without a frame nothing moves at all.
    assert lit(5, 0) == []
    still = schema.links(41, 20, [Drop(5, "red", 1, "#e0825c")], False, False)
    assert not set(still.plain) & heavy
    # The light has the colour of the lab that is working.
    moving = schema.links(41, 20, [Drop(5, "red", 1, "#e0825c")], False, False, frame=4)
    assert any("#e0825c" in str(span.style) for span in moving.spans)


def test_welcome_explains_orq_and_lists_keys_and_commands():
    from rich.console import Console

    def text_of(width, height):
        console = Console(width=width, record=True, color_system=None)
        console.print(schema.welcome(width, height))
        return console.export_text()

    wide = text_of(180, 50)
    assert "NOVA IA" in wide and "hecho por Nova IA" in wide and "reparte el trabajo en tickets" in wide
    for needle in ("F2", "elige el Maestro: motor, modelo y esfuerzo", "F6", "Ctrl+Q", "/nuevo",
                   "orq status", "orq usage", "orq ticket new", "orq doctor", "En esta pantalla", "Desde otra terminal"):
        assert needle in wide, needle
    assert any("En esta pantalla" in line and "Desde otra terminal" in line for line in wide.splitlines())   # side by side
    narrow = text_of(110, 30)
    assert not any("En esta pantalla" in line and "Desde otra terminal" in line for line in narrow.splitlines())
    assert "orq doctor" in narrow
    # The star shrinks with the terminal so the guide still fits.
    assert len(brand.star_art(30)) == 15 and wide.count("▀") > narrow.count("▀")


def test_excerpt_drops_markdown_marks():
    assert schema.plain_words("Creé **T-1**.\n\n- `opus` por *esto*\n- y eso") == "Creé T-1. opus por esto y eso"


def test_the_star_has_a_body_and_twinkles():
    # The header's star: nine pixels across, symmetric, with points one pixel wide and a small body.
    star = brand.MARK[:9]
    assert len(brand.MARK) == 10 and {len(row) for row in brand.MARK} == {9} and set(brand.MARK[9]) == {"."}
    assert all(row == row[::-1] for row in star) and list(star) == list(star)[::-1]
    assert "." not in star[4] and star[4][4] == "W"            # the waist spans the whole width
    assert [row[4] for row in star] == ["+", "#", "#", "#", "W", "#", "#", "#", "+"]
    assert sum(1 for cell in star[1] if cell != ".") == 1      # a point is a single pixel wide
    assert sum(1 for cell in star[3] if cell == "#") == 3 and "t" in star[2]
    mark = brand.mark_lines()
    assert len(mark) == brand.MARK_ROWS == 5 and {line.cell_len for line in mark} == {9}

    # The large one comes from the same geometry, sampled finer.
    grid = brand.star_grid(34)
    assert len(grid) == 34 and all(row == row[::-1] for row in grid) and list(grid) == list(grid)[::-1]
    assert "t" in "".join(grid) and "W" in grid[17] and set(grid[0]) <= {".", ":", "+"}
    art = brand.star_art()
    assert len(art) == 17 and {line.cell_len for line in art} == {34}
    # Slimmer than a plain astroid: a few pixels from the centre the body is already narrow.
    assert sum(1 for cell in grid[9] if cell in "#W") <= 4

    # It twinkles while agents work: same shape, brighter colours every other second.
    styles = lambda lines: [str(span.style) for line in lines for span in line.spans]      # noqa: E731
    resting, glint = brand.mark_lines(None), brand.mark_lines(1)
    assert [line.plain for line in resting] == [line.plain for line in glint]
    assert styles(resting) != styles(glint) and styles(brand.mark_lines(2)) == styles(resting)

    header = render.header_text("demo", MaestroSpec.parse("claude:opus@high"), _board(), live=0, open_tickets=0,
                                waiting=0, clock="00:00:00", tick=7, notice="12:00  T-1: HECHO")
    lines = header.plain.splitlines()
    assert len(lines) == 5 and "orq  NOVA IA   demo" in lines[0] and "opus high" in lines[0]
    assert "Nada te espera" in lines[3] and lines[4].endswith("12:00 T-1: HECHO")
    working = render.header_text("demo", None, _board(), live=2, open_tickets=1, waiting=0, clock="x", tick=1)
    assert [str(s.style) for s in working.spans][:6] != [str(s.style) for s in header.spans][:6]


def _board():
    from orq.core.quota import QuotaBoard

    return QuotaBoard(persist=False)


# -- the view itself ---------------------------------------------------------

async def test_schema_is_the_default_and_starts_with_the_star(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(1.3)
        assert app.orq_view == "schema" and app.screen.has_class("mode-schema")
        view = app.query_one(SchemaView)
        assert view.has_class("empty") and not view.col_map
        assert isinstance(app.focused, PromptBox)


async def test_ticket_gets_a_column_with_a_card_per_agent(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", '{"verdict": "APPROVE", "summary": "bien", "findings": []}')
    app = make_app(repo, {"autor": "author", "auditor": "verdict"}, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        app.hub.mailbox.create(Ticket(id="T-001", kind="implement", title="Añadir archivo",
                                      author=AgentReq(model="opus", effort="high", role="autor"),
                                      reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")]))
        await until(pilot, lambda: app.hub.mailbox.get("T-001").state == M.AWAITING_HUMAN, timeout=40)
        view = app.query_one(SchemaView)

        def drawn() -> bool:
            # the schema redraws on its own clock: wait for that redraw, not a fixed time (failed once, 2026-12-01,
            # under the load of the whole suite)
            column = view.col_map.get("T-001")
            return (column is not None and "TE ESPERA" in str(column.border_title) and len(column.card_map) == 2
                    and "APPROVE" in str(column.foot_w.render()))

        await until(pilot, drawn, timeout=30)
        assert list(view.col_map) == ["T-001"] and not view.has_class("empty")
        column = view.col_map["T-001"]
        assert "T-001 · TE ESPERA" in str(column.border_title) and column.has_class("st-wait")
        roles = [app.hub.fleet.agents[key].role for key in column.card_map]
        assert roles == ["autor", "auditor"]
        author, auditor = (app.query_one(f"#{card.id}", AgentCard) for card in column.card_map.values())
        assert author.has_class("done") and auditor.has_class("done")
        foot = column.foot_w.render()
        assert "nuevo_1.txt" in str(foot) and "APPROVE" in str(foot) and "orq/t-001" in str(foot)

        # Tab reaches the ticket and then its agents; Enter opens what is focused.
        await pilot.press("tab")
        await pilot.press("tab")
        assert app.focused is column.head_w
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, TicketScreen))
        await pilot.press("escape")
        await pilot.press("tab")
        assert isinstance(app.focused, AgentCard) and app.focused.agent_key == list(column.card_map)[0]
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, AgentDetailScreen))
        await until(pilot, lambda: "nuevo_1.txt" in str(app.screen.query_one("#agent-facts").render())
                    and len(app.screen.query_one("#agent-log").lines) > 0)
        facts = str(app.screen.query_one("#agent-facts").render())
        assert "claude --resume" in facts and "nuevo_1.txt" in facts
        assert len(app.screen.query_one("#agent-log").lines) > 0
        await pilot.press("escape")


async def test_agents_show_while_they_work(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SLEEP", "6")
    app = make_app(repo, {"*": "slow"}, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        app.hub.mailbox.create(Ticket(id="T-001", kind="research", title="lento",
                                      author=AgentReq(engine="agy", model="gemini-4-neon-high", role="investigador")))
        view = app.query_one(SchemaView)
        await until(pilot, lambda: "T-001" in view.col_map and view.col_map["T-001"].card_map)
        column = view.col_map["T-001"]
        card = next(iter(column.card_map.values()))
        await until(pilot, lambda: card.has_class("lab-google") and column.has_class("st-live")
                    and "investigador" in str(card.render()) and "neon" in str(card.render()), timeout=5)
        assert card.has_class("lab-google") and not card.has_class("done") and column.has_class("st-live")
        assert "investigador" in str(card.render()) and "neon" in str(card.render())
        await until(pilot, lambda: app.hub.mailbox.get("T-001").state == M.DONE, timeout=30)
        # the columns repaint every 2 s: wait for the repaint instead of racing it
        await until(pilot, lambda: card.has_class("done") and column.has_class("st-done"), timeout=10)


async def test_maestro_box_expands_and_the_view_choice_is_remembered(repo):
    app = make_app(repo, maestro=MaestroSpec.parse("claude:opus@high"))
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press(*"hola")
        await pilot.press("enter")
        await until(pilot, lambda: MAESTRO_ID in app.hub.fleet.agents and app.hub.fleet.agents[MAESTRO_ID].state == F.IDLE)
        view = app.query_one(SchemaView)
        box = app.query_one("#maestro-box")
        await until(pilot, lambda: all(word in str(app.query_one("#maestro-summary").render())
                                       for word in ("opus", "LISTO", "respuesta 1")))
        summary = str(app.query_one("#maestro-summary").render())
        assert "opus" in summary and "LISTO" in summary and "respuesta 1" in summary
        assert box.has_class("lab-anthropic") and not view.expanded
        await pilot.press("f4")
        assert view.expanded and box.has_class("expanded")
        assert len(app.query_one("#maestro-log").lines) > 0
        await pilot.press("f4")
        assert not view.expanded

        await pilot.press("f6")
        assert app.orq_view == "table" and app.screen.has_class("mode-table") and not app.screen.has_class("mode-schema")
        assert app.profile.load_session()["view"] == "table"
        await pilot.press("ctrl+q")
    again = make_app(repo)
    async with again.run_test(size=SIZE) as pilot:
        await pilot.pause(0.3)
        assert again.orq_view == "table"
