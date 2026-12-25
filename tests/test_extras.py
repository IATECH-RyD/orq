"""Tokens per agent, resuming a Maestro conversation, the one-interface lock and the helper commands."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import pytest
from conftest import fake_argv, fixture_cwd, fixture_lines
from textual.widgets import DataTable

from orq import cli
from orq.adapters import RunSpec, get_adapter
from orq.config import MaestroSpec, load_profile
from orq.core import events as E, fleet as F, models as M
from orq.core.catalog import claude_choices, model_tag
from orq.core.fleet import Fleet
from orq.core.hub import Hub
from orq.core.labs import lab_color
from orq.core.lock import InstanceLock, pid_alive
from orq.core.maestro import MAESTRO_ID, MaestroSession, build_instructions
from orq.core.models import AgentReq, ReviewReq, RunRecord, Ticket
from orq.core.scheduler import Scheduler
from orq.ordenes import comun, diagnostico, ticket_ver
from orq.tui import render
from orq.tui.app import OrqApp

SIZE = (170, 46)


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
    kwargs.setdefault("view", "table")
    return OrqApp(profile, hub=hub, **kwargs)


def plain(lines) -> str:
    return "\n".join(getattr(item, "plain", str(item)) for item in lines)


# -- tokens ----------------------------------------------------------------

def feed(engine: str, name: str) -> Fleet:
    fleet = Fleet()
    fleet.register("a1", role="autor", engine=engine, model="opus" if engine == "claude" else "gemini-4-neon-high")
    parser = get_adapter(engine).parser(RunSpec(agent_id="a1", engine=engine, model="m", cwd=fixture_cwd(name)))
    for line in fixture_lines(name):
        for ev in parser.feed(line):
            ev.agent_id = "a1"
            fleet.apply(ev)
    return fleet


def test_tokens_of_a_claude_run_match_what_claude_reports():
    # Claude repeats a reply's usage once per content block; counting each would triple the total.
    parser = get_adapter("claude").parser(RunSpec(agent_id="a", engine="claude", model="m",
                                                  cwd=fixture_cwd("claude_tools_partials.ndjson")))
    events = [ev for line in fixture_lines("claude_tools_partials.ndjson") for ev in parser.feed(line)]
    result = [e for e in events if e.kind == E.RESULT][-1].data
    written = sum(e.data["output_delta"] for e in events if e.kind == E.USAGE)
    read = sum(e.data["input_delta"] for e in events if e.kind == E.USAGE)
    assert written == result["output_tokens"] == 473
    assert read == result["input_tokens"]
    view = feed("claude", "claude_tools_partials.ndjson").agents["a1"]
    assert (view.input_tokens, view.output_tokens) == (result["input_tokens"], 473)
    assert render.tokens_cell(view) == "99k/473"


def test_each_native_subagent_has_its_own_token_count():
    fleet = feed("claude", "claude_subagent.ndjson")
    parent, child = fleet.ordered()
    assert child.parent_id == parent.agent_id and child.output_tokens > 0 and child.input_tokens > 0
    assert parent.output_tokens > 0
    row = render.fleet_row(child, time.time(), 600)
    assert "/" in row[9].plain and row[9].plain == render.tokens_cell(child)


def test_tokens_of_an_agy_run():
    view = feed("agy", "agy_tools.ndjson").agents["a1"]
    assert view.output_tokens == 192 and view.input_tokens >= 13560


# -- how a ticket is described ---------------------------------------------

def test_model_tags_are_short_and_keep_the_effort():
    assert model_tag("opus", "high") == "opus high"
    assert model_tag("gemini-4-neon-high") == "neon high"
    assert model_tag("gemini-3.8-flash", "low") == "flash low"
    assert model_tag("claude-opus-5-5-high") == "opus high"
    assert model_tag("claude-fable-5-2") == "fable"
    assert model_tag("gemini-pro-orchestrator-neon") == "orchestrator-neon"


def test_ticket_row_says_which_model_and_effort_does_what():
    implement = Ticket(id="T-1", kind="implement", title="Añadir resta", author=AgentReq(model="opus", effort="high"),
                       reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high")])
    assert render.ticket_row(implement)[2].plain == "Añadir resta\nescribe opus high  revisa neon high"
    audit = Ticket(id="T-2", kind="audit_only", title="Auditar", reviewed_model="opus",
                   reviews=[ReviewReq(engine="agy", model="gemini-4-argon", effort="medium")])
    assert render.ticket_row(audit)[2].plain == "Auditar\nrevisa argon medium lo de opus"
    research = Ticket(id="T-3", kind="research", title="Mirar", author=AgentReq(engine="agy", model="gemini-3.8-flash", effort="low"))
    assert render.ticket_row(research)[2].plain == "Mirar\nhace flash low"
    # The lab is still visible, as the colour of the model name.
    spans = {str(span.style) for span in render.who_text(implement).spans}
    assert {lab_color("anthropic"), lab_color("google")} <= spans


def test_ticket_card_lists_tokens_and_session_of_each_run():
    ticket = Ticket(id="T-1", kind="research", title="x", author=AgentReq(model="opus"),
                    runs=[RunRecord(agent_id="a", role="autor", engine="claude", model="opus", effort="high",
                                    session_id="abcd1234-ffff", ok=True, turns=7, tokens_in=412000, tokens_out=9100, cost_usd=1.5)])
    text = plain(render.ticket_card(ticket))
    assert "opus high" in text and "412k/9k" in text and "sesión abcd1234" in text


# -- resuming --------------------------------------------------------------

async def test_reopening_orq_shows_the_previous_conversation_and_continues_it(repo):
    first = make_app(repo, maestro=MaestroSpec.parse("claude:opus@high"))
    async with first.run_test(size=SIZE) as pilot:
        assert "conversación nueva" in plain(first.logs[MAESTRO_ID])
        await pilot.press(*"hola")
        await pilot.press("enter")
        await until(pilot, lambda: "respuesta 1" in plain(first.logs.get(MAESTRO_ID, ())))
        session = first.maestro.session_id
        await pilot.press("ctrl+q")
    assert session

    second = make_app(repo)          # no model given: the last one is used
    async with second.run_test(size=SIZE) as pilot:
        await pilot.pause(0.3)
        text = plain(second.logs[MAESTRO_ID])
        assert second.maestro_spec.label() == "claude:opus@high" and second.maestro.session_id == session
        assert "lo anterior de esta conversación" in text
        assert "tú> hola" in text and "respuesta 1" in text
        assert "continúa la conversación C-001 «hola»" in text
        await pilot.press(*"sigo")
        await pilot.press("enter")
        await until(pilot, lambda: second.maestro.run is not None and second.maestro.run.spec.resume == session)
        await pilot.press("ctrl+q")


async def test_ticket_table_shows_two_lines_per_ticket(repo):
    app = make_app(repo, no_maestro=True)
    app.scheduler.tick = lambda: None
    async with app.run_test(size=SIZE) as pilot:
        app.hub.mailbox.create(Ticket(id="T-001", kind="implement", title="Añadir resta", state=M.AWAITING_HUMAN,
                                      author=AgentReq(model="opus", effort="high"),
                                      reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high")]))
        table = app.query_one("#tickets", DataTable)
        await until(pilot, lambda: table.row_count == 1)          # the ticket table refreshes on its own clock
        row = table.get_row_at(0)
        assert str(row[1]) == "TE ESPERA" and "escribe opus high  revisa neon high" in row[2].plain


# -- one interface per project ---------------------------------------------

def test_lock_is_ignored_when_its_owner_is_gone(tmp_path):
    lock = InstanceLock(tmp_path / "orq.lock")
    assert lock.acquire() is None and lock.holder() is None        # our own lock does not block us
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert pid_alive(child.pid)
        (tmp_path / "orq.lock").write_text(str(child.pid), encoding="utf-8")
        assert lock.holder() == child.pid and lock.acquire() == child.pid
    finally:
        child.kill()
        child.wait()
    assert not pid_alive(child.pid)
    assert lock.holder() is None and lock.acquire() is None       # a dead owner never locks the project
    lock.release()
    assert not (tmp_path / "orq.lock").exists()


def test_run_refuses_and_say_goes_to_the_inbox_while_the_interface_is_open(repo, capsys):
    profile = load_profile(repo)
    Hub(profile).mailbox.create(Ticket(id="T-001", kind="research", title="x", author=AgentReq(model="opus")))
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        profile.state_dir.mkdir(parents=True, exist_ok=True)
        (profile.state_dir / "orq.lock").write_text(str(child.pid), encoding="utf-8")
        assert cli.main(["run", "T-001", "-C", str(repo)]) == 1
        assert "lanzará los tickets ella misma" in capsys.readouterr().err
        assert cli.main(["say", "hola", "--maestro", "claude:opus@high", "-C", str(repo)]) == 0
        assert "buzón" in capsys.readouterr().out          # its Maestro reads it there (core/eventos.py)
    finally:
        child.kill()
        child.wait()


# -- commands for a Maestro that lives outside the interface ----------------

def test_wait_returns_when_the_ticket_settles(repo, capsys):
    hub = Hub(load_profile(repo))
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="x", author=AgentReq(model="opus")))

    def finish():
        time.sleep(1.0)
        ticket = hub.mailbox.get("T-001")
        ticket.state, ticket.delivery = M.DONE, "informe.md"
        ticket.history.append(M.HistoryItem(state=M.DONE, note="informe listo"))
        hub.mailbox.save(ticket)

    threading.Thread(target=finish).start()
    started = time.time()
    assert cli.main(["wait", "T-001", "-C", str(repo)]) == 0
    captured = capsys.readouterr()
    assert time.time() - started >= 0.9
    assert "T-001: HECHO. informe listo Entrega: informe.md" in captured.out
    assert "nadie ejecutará" in captured.err                      # nothing was open to run it
    assert cli.main(["wait", "T-404", "-C", str(repo)]) == 1


def test_wait_gives_up_after_its_timeout(repo, capsys):
    Hub(load_profile(repo)).mailbox.create(Ticket(id="T-001", kind="research", title="x", author=AgentReq(model="opus")))
    assert cli.main(["wait", "T-001", "--timeout-min", "0.02", "-C", str(repo)]) == 2
    assert "T-001 (EN COLA)" in capsys.readouterr().out


async def test_usage_command_lists_each_run_with_its_tokens(repo, capsys):
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "ok"})
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="x", author=AgentReq(model="opus", effort="high", role="investigador")))
    await Scheduler(hub).run_ticket("T-001")
    await hub.stop_all()
    assert diagnostico.cmd_usage(cli.build_parser().parse_args(["usage", "-C", str(repo)])) == 0
    out = capsys.readouterr().out
    assert "T-001" in out and "investigador" in out and "opus high" in out and "120/20" in out
    assert "Por modelo:" in out
    assert ticket_ver.cmd_ticket_ver(cli.build_parser().parse_args(["ticket", "show", "T-001", "-C", str(repo)])) == 0
    shown = capsys.readouterr().out
    assert "ejecuciones" in shown and "120/20" in shown and "sesión " in shown


def test_instructions_for_an_outside_maestro(repo, capsys):
    assert cli.main(["instructions", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "orq ticket new" in out and "orq wait <id>" in out and "orq --maestro none" in out
    assert "orq wait" not in build_instructions(load_profile(repo))      # the built-in Maestro is told by orq


def test_the_project_is_the_same_wherever_the_maestro_runs_orq(repo, tmp_path, monkeypatch):
    # agy runs the Maestro's commands in orq's data folder (the last --add-dir): the project travels with it
    from orq.adapters.base import MODE_MAESTRO
    from orq.core import caller

    spec = RunSpec(agent_id="maestro", engine="agy", model="m", effort=None, cwd=repo, role="maestro", mode=MODE_MAESTRO)
    stamped = caller.stamp(spec)
    assert stamped["ORQ_PROJECT"] == str(repo)
    assert "ORQ_PROJECT" not in caller.stamp(RunSpec(agent_id="a", engine="agy", model="m", effort=None, cwd=repo))
    elsewhere = tmp_path / "otra"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("ORQ_PROJECT", stamped["ORQ_PROJECT"])
    assert comun._profile(cli.build_parser().parse_args(["status"])).root == repo.resolve()
    # -C wins over it, before or after the subcommand
    for argv in (["-C", str(elsewhere), "status"], ["status", "-C", str(elsewhere)]):
        assert comun._profile(cli.build_parser().parse_args(argv)).root == elsewhere.resolve()


def test_the_maestro_knows_a_preview_is_not_research(repo):
    # a research ticket once asked for an HTML preview and PNGs it had no tools to make
    text = build_instructions(load_profile(repo))
    assert "no escribe archivos ni ejecuta comandos" in text
    assert "una preview, capturas, un prototipo para aprobar" in text and "spike" in text
    assert "si el encargo pide archivos, imágenes, capturas o ejecutar algo, no es research" in text


def test_a_research_that_asks_for_captures_is_refused_until_it_says_so(repo, capsys):
    argv = ["ticket", "new", "-C", str(repo), "--kind", "research", "--title", "Preview de iconos",
            "--agent", "claude:sonnet@high", "--brief", "Entrega un HTML y capturas PNG con Edge headless."]
    assert cli.main(argv) == 1
    err = capsys.readouterr().err
    assert "--kind implement" in err and "capturas" in err and "png" in err
    assert not Hub(load_profile(repo)).mailbox.list()
    assert cli.main([*argv, "--readonly-ok"]) == 0
    assert cli.main(["ticket", "new", "-C", str(repo), "--kind", "research", "--title", "Dónde se pinta el badge",
                     "--agent", "claude:sonnet@high", "--brief", "Informe con archivo:línea."]) == 0


def test_each_agent_is_told_its_tools_and_how_to_ask_for_one(repo, tmp_path):
    from orq.core import context

    report = tmp_path / "entregas" / "T-001.md"
    report.parent.mkdir()
    report.write_text("informe\n", encoding="utf-8")
    inside = repo / "src" / "calc.py"
    ticket = Ticket(id="T-2", kind="implement", title="x", author=AgentReq(model="sonnet"),
                    context_files=[str(report), str(inside)])
    profile = load_profile(repo)
    reading = context.reading_list(ticket, profile, kind="author", role="autor")
    # the main checkout's absolute path is outside an author's worktree: it reads its own copy
    assert "src/calc.py" in reading.files and str(inside) not in reading.files
    assert context.outside_dirs(ticket, repo) == [report.parent.resolve()]
    brief = context.author_brief(ticket, profile, "wt", "orq/t-2", reading)
    # a Claude author asks orq mid-turn; an engine that cannot, says what it lacks in its answer
    assert "## Tus herramientas" in brief and "necesitas permiso" in brief and "orq se lo pregunta a la persona" in brief
    other = context.author_brief(ticket, profile, "wt", "orq/t-2", reading, engine="agy")
    assert "orq se lo pregunta a la persona" in other            # an agy author asks too (core/agy_hook.py)
    assert context.PERMISSION_MARK in brief
    assert "No escribes archivos ni ejecutas comandos" in context.research_brief(ticket, profile, reading)
    assert context.permission_asked("\n> **BLOQUEADO POR PERMISO:** usar `node` para X\nhecho.") == "usar `node` para X"
    # a report that only quotes the mark further down (an audit of orq itself) does not escalate
    assert context.permission_asked("# Informe\nLos agentes escriben `BLOQUEADO POR PERMISO:` cuando...") is None
    assert context.permission_asked("todo bien") is None


def test_a_permission_escalates_from_what_was_denied_not_from_the_word_nada():
    """A report starting «BLOQUEADO POR PERMISO: nada» must not escalate as a request."""
    from orq.core import context

    mark = context.PERMISSION_MARK
    for nothing in ("nada", "Nada.", "ninguno", "-", "no", "N/A", "no hay nada (todo compiló)", "sin bloqueos", ""):
        assert context.says_nothing(nothing), nothing
        assert context.blocked_by(f"{mark} {nothing}\nInforme...", []) is None, nothing
    for real in ("no puedo ejecutar npm", "ejecutar `npm pack`", "nadar"):
        assert not context.says_nothing(real), real
    assert context.blocked_by(f"{mark} ejecutar npm pack\n...", []) == "ejecutar npm pack"
    denied = [{"tool": "Bash", "what": "npm pack simple-icons"}]
    # what was really denied goes with the request, and makes even an empty mark a request
    assert context.blocked_by(f"{mark} ejecutar npm\n...", denied) == "ejecutar npm (denegado: Bash npm pack simple-icons)"
    assert context.blocked_by(f"{mark} nada\n...", denied) == "denegado: Bash npm pack simple-icons"
    # a denial the agent worked around, saying nothing, is not a request
    assert context.blocked_by("Hecho: usé otra vía.", denied) is None
