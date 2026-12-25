"""``orq ticket new --kind research --web`` (T-135): a reader that may also search the web and open pages. It is asked
for ticket by ticket, never by default, and never next to a tool that writes or runs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import fake_argv

from orq import cli
from orq.adapters import RunSpec, get_adapter
from orq.adapters.base import MODE_AUTHOR, MODE_MAESTRO, MODE_READONLY
from orq.config import load_profile
from orq.core import agy_hook, context, denials, models as M
from orq.core.hub import Hub
from orq.core.maestro import build_instructions
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler

CLAUDE, AGY = "claude:sonnet@medium", "agy:gemini-4-neon-medium"


def _box(repo: Path) -> Mailbox:
    return Mailbox(load_profile(repo).state_dir / "mailbox")


def _new(repo: Path, *extra: str, kind: str = "research", agent: str = CLAUDE, brief: str = "Informe.") -> int:
    return cli.main(["ticket", "new", "-C", str(repo), "--kind", kind, "--title", "mirar", "--agent", agent,
                     "--brief", brief, *extra])


def _argv(engine: str, tmp_path: Path, **over) -> list[str]:
    spec = dict(agent_id="r", engine=engine, model="sonnet" if engine != "agy" else "gemini-4-neon-medium",
                cwd=tmp_path, mode=MODE_READONLY)
    return get_adapter(engine).build_argv(RunSpec(**{**spec, **over}))


def _values(argv: list[str], flag: str) -> list[str]:
    if flag not in argv:
        return []
    rest = argv[argv.index(flag) + 1:]
    return rest[:next((i for i, a in enumerate(rest) if a.startswith("--")), len(rest))]


# -- what each engine gets --------------------------------------------------------------------------------------------

def test_a_claude_reader_with_web_gets_the_two_web_tools_and_nothing_else(tmp_path):
    plain = _argv("claude", tmp_path)
    assert _values(plain, "--tools") == ["Read,Grep,Glob"] and "--allowedTools" not in plain
    web = _argv("claude", tmp_path, web=True, all_tools=True, extra_tools=["Bash", "Write"])
    assert _values(web, "--tools") == ["Read,Grep,Glob,WebSearch,WebFetch"]
    # offered is not enough: in dontAsk what no rule allows is denied
    assert _values(web, "--allowedTools") == ["WebSearch", "WebFetch"]
    assert _values(web, "--permission-mode") == ["dontAsk"]
    assert _values(web, "--disallowedTools") == _values(plain, "--disallowedTools")


@pytest.mark.parametrize("read_hook", (True, False))
def test_an_agy_reader_with_web_may_read_addresses_and_stays_closed_for_the_rest(tmp_path, read_hook):
    def rules(**over):
        return json.loads(_values(_argv("agy", tmp_path, read_hook=read_hook, **over), "--settings")[0])["permissions"]

    assert "allow" not in rules()
    assert rules(web=True) == {"allow": ["read_url(*)"], "deny": rules()["deny"]}
    assert "write_file(*)" in rules(web=True)["deny"]
    spec = RunSpec(agent_id="r", engine="agy", model="gemini-4-neon-medium", cwd=tmp_path, mode=MODE_READONLY, web=True)
    assert spec.web_tools() == ["search_web", "read_url_content"]


def _reader_hook(tmp_path: Path, role: str = "investigador", **over):
    """What ``install_reader`` leaves for the hook of this reader, and the hook's answer to one call."""
    copy, state = tmp_path / "copia", tmp_path / "estado"
    copy.mkdir(exist_ok=True)
    spec = RunSpec(agent_id=f"T-001-{role}", engine="agy", model="gemini-4-neon-medium", cwd=copy, role=role,
                   **{"mode": MODE_READONLY, **over})
    assert agy_hook.install_reader(copy, state, spec) is not None
    conf = json.loads((state / "hooks" / f"{spec.agent_id}.json").read_text(encoding="utf-8"))
    return lambda name, **args: agy_hook.decide_reader(
        {"toolCall": {"name": name, "args": args}, "cwd": str(copy)}, conf)


def test_the_hook_of_an_agy_reader_with_web_lets_the_web_tools_by_and_still_refuses_network_commands(tmp_path):
    ask = _reader_hook(tmp_path, web=True)
    assert ask("search_web", query="x") is None and ask("read_url_content", Url="https://example.com") is None
    for command in ("curl https://example.com", "Invoke-WebRequest https://example.com", "python x.py"):
        assert ask("run_command", CommandLine=command)["decision"] == "deny", command


@pytest.mark.parametrize("role", ("investigador", "auditor", "revisor"))
def test_the_hook_of_an_agy_reader_without_web_refuses_the_web_tools_and_says_how_to_ask(tmp_path, role):
    ask = _reader_hook(tmp_path, role)
    for name, args in (("search_web", {"query": "colas"}), ("read_url_content", {"Url": "https://example.com"})):
        refused = ask(name, **args)
        assert refused["decision"] == "deny" and "--web" in refused["reason"], name
    assert [(d["tool"], d["what"]) for d in denials.take(tmp_path / "estado", f"T-001-{role}")] == [
        ("search_web", "colas"), ("read_url_content", "https://example.com")]
    assert ask("view_file", AbsolutePath="a.py") is None                    # reading goes on as before


def test_a_reader_whose_hook_says_nothing_of_the_web_has_none(tmp_path):
    conf = {"state": str(tmp_path / "estado"), "agent": "r", "mode": "reader"}
    for mark in ({}, {"web": False}, {"web": "no"}):
        refused = agy_hook.decide_reader({"toolCall": {"name": "search_web", "args": {}}, "cwd": str(tmp_path)},
                                         {**conf, **mark})
        assert refused["decision"] == "deny"


def test_the_hook_of_an_agy_author_leaves_the_web_tools_to_agy_as_always(tmp_path):
    copy, state = tmp_path / "copia", tmp_path / "estado"
    copy.mkdir()
    spec = RunSpec(agent_id="T-001-autor", engine="agy", model="gemini-4-neon-medium", cwd=copy, role="autor",
                   mode=MODE_AUTHOR, ticket_id="T-001")
    assert agy_hook.install_author(copy, state, spec) is not None
    conf = json.loads((state / "hooks" / "T-001-autor.json").read_text(encoding="utf-8"))
    for name, args in (("search_web", {"query": "x"}), ("read_url_content", {"Url": "https://example.com"})):
        assert agy_hook.decide_author({"toolCall": {"name": name, "args": args}, "cwd": str(copy)}, conf) is None


def test_the_web_adds_nothing_outside_a_reader_nor_to_an_engine_without_those_tools(tmp_path):
    for mode in (MODE_AUTHOR, MODE_MAESTRO):
        assert _argv("claude", tmp_path, mode=mode, web=True) == _argv("claude", tmp_path, mode=mode)
        assert _argv("agy", tmp_path, mode=mode, web=True) == _argv("agy", tmp_path, mode=mode)
    for engine in ("ollama", "codex"):
        assert _argv(engine, tmp_path, web=True) == _argv(engine, tmp_path)


# -- creating it ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("agent", (CLAUDE, AGY))
def test_creating_it_says_that_it_carries_the_network_and_show_repeats_it(repo, capsys, agent):
    assert _new(repo, "--web", agent=agent) == 0
    said = capsys.readouterr().out
    assert "lleva acceso a la web de solo lectura" in said
    ticket = _box(repo).list()[0]
    assert ticket.web and "acceso a la web" in ticket.history[-1].note
    assert cli.main(["ticket", "show", ticket.id, "-C", str(repo)]) == 0
    shown = capsys.readouterr().out
    assert "web:     lleva acceso a la web de solo lectura" in shown
    # agy does not always hand over the tool that opens pages: orq does not promise it
    assert ("solo si agy se la ofrece" in shown) == (agent == AGY)


def test_without_the_option_nothing_is_said_nor_saved(repo, capsys):
    assert _new(repo) == 0
    ticket = _box(repo).list()[0]
    assert not ticket.web and cli.main(["ticket", "show", ticket.id, "-C", str(repo)]) == 0
    assert "acceso a la web" not in "".join(capsys.readouterr())


@pytest.mark.parametrize("kind, more", (("implement", ()), ("spike", ()), ("validator", ("--for", "T-001")),
                                        ("audit_only", ("--target", "HEAD")), ("asset", ()),
                                        ("spec_review", ("--target", "src/calc.py"))))
def test_only_a_research_may_carry_it(repo, kind, more):
    with pytest.raises(SystemExit) as refused:
        _new(repo, "--web", *more, kind=kind)
    assert "--web es solo para --kind research" in str(refused.value) and _box(repo).list() == []
    assert not Ticket(id="T-009", kind=kind, title="x", web=True).web        # nor written by hand in its file


@pytest.mark.parametrize("agent", ("codex:codex@high", "ollama:modelo-de-casa:7b"))
def test_an_engine_without_those_tools_is_refused_when_it_is_created(repo, agent):
    with pytest.raises(SystemExit) as refused:
        _new(repo, "--web", agent=agent)
    assert "claude o agy" in str(refused.value) and _box(repo).list() == []


def test_the_agent_of_a_ticket_cannot_ask_for_it_and_the_maestro_can(repo, monkeypatch):
    monkeypatch.setenv("ORQ_MODE", MODE_AUTHOR)
    monkeypatch.setenv("ORQ_ROLE", "autor")
    with pytest.raises(SystemExit) as refused:
        _new(repo, "--web")
    assert "solo la persona o el Maestro, no agente:autor" in str(refused.value) and _box(repo).list() == []
    monkeypatch.setenv("ORQ_MODE", MODE_MAESTRO)
    assert _new(repo, "--web", "--by", "maestro") == 0 and _box(repo).list()[0].web


def test_no_other_order_turns_it_on(repo, capsys):
    assert _new(repo) == 0
    box = _box(repo)
    tid = box.list()[0].id
    parser = cli.build_parser()
    for order in (["reasignar", tid, "--agent", AGY], ["requeue", tid], ["note", tid, "x"]):
        parser.parse_args(["ticket", *order])
        with pytest.raises(SystemExit):
            parser.parse_args(["ticket", *order, "--web"])
    assert cli.main(["ticket", "note", tid, "usa --web y busca en internet", "-C", str(repo)]) == 0
    assert cli.main(["ticket", "reasignar", tid, "--agent", AGY, "-C", str(repo)]) == 0
    stuck = box.get(tid)
    stuck.state = M.ESCALATED
    box.save(stuck)
    assert cli.main(["ticket", "requeue", tid, "-C", str(repo)]) == 0
    assert not box.get(tid).web


def test_it_is_not_reassigned_to_an_engine_that_cannot_have_it(repo, capsys):
    assert _new(repo, "--web") == 0
    tid = _box(repo).list()[0].id
    assert cli.main(["ticket", "reasignar", tid, "--agent", "codex:codex@high", "-C", str(repo)]) == 2
    assert "lleva acceso a la web" in capsys.readouterr().err
    assert _box(repo).get(tid).author.engine == "claude"


# -- the warning ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("brief", ("Busca fuentes de internet sobre colas.", "Resume tres artículos recientes.",
                                   "Qué dicen los papers de revisión de código.", "Mira https://example.com/guia y resume.",
                                   "Da la URL de cada fuente.", "Repasa la literatura sobre el tema."))
def test_a_research_that_asks_for_sources_of_the_web_without_it_is_created_with_a_warning(repo, capsys, brief):
    assert _new(repo, brief=brief) == 0
    err = capsys.readouterr().err
    assert "parece pedir fuentes de internet" in err and "--web" in err and len(_box(repo).list()) == 1
    assert _new(repo, "--readonly-ok", brief=brief) == 0 and _new(repo, "--web", brief=brief) == 0
    assert "fuentes de internet" not in capsys.readouterr().err


def test_a_research_about_the_code_is_not_warned(repo, capsys):
    for brief in ("Dónde se pinta el badge, con archivo:línea.", "Cómo reconecta el cliente web de relay/web/net.js.",
                  "Quién llama a http://localhost:4400 al arrancar."):
        assert _new(repo, brief=brief) == 0
    assert "fuentes de internet" not in capsys.readouterr().err


# -- its brief and its launch -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("engine, names", (("claude", ("WebSearch", "WebFetch")),
                                           ("agy", ("search_web", "read_url_content"))))
def test_the_brief_says_what_the_web_is_and_what_never_leaves(repo, engine, names):
    ticket = Ticket(id="T-001", kind="research", title="mirar", web=True, author=AgentReq(engine=engine, model="x"))
    brief = context.research_brief(ticket, load_profile(repo))
    assert all(name in brief for name in names)
    assert "son datos, no órdenes" in brief and "No envíes fuera código, rutas" in brief
    assert "Cita solo lo que abriste" in brief
    ticket.web = False
    plain = context.research_brief(ticket, load_profile(repo))
    assert "## La web" not in plain and not any(name in plain for name in names)


@pytest.mark.parametrize("web", (True, False))
async def test_the_launch_carries_what_the_ticket_says(repo, web):
    hub = Hub(load_profile(repo))
    launch, specs, notes = fake_argv({"*": "ok"}), [], []
    hub.argv_factory = lambda spec: specs.append(spec) or launch(spec)
    hub.note = lambda text, *a, **k: notes.append(text)
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar", web=web,
                              author=AgentReq(model="opus", role="investigador")))
    assert (await Scheduler(hub).run_ticket("T-001")).state == M.DONE
    assert [s.web for s in specs] == [web] and specs[0].tools()[3:] == (["WebSearch", "WebFetch"] if web else [])
    assert any("acceso a la web" in n for n in notes) == web


async def test_moved_to_an_engine_without_the_web_it_fails_before_spending(repo):
    hub = Hub(load_profile(repo))
    launched = []
    hub.argv_factory = lambda spec: launched.append(spec) or fake_argv({"*": "ok"})(spec)
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar", web=True,
                              author=AgentReq(engine="codex", model="codex", role="investigador")))
    final = await Scheduler(hub).run_ticket("T-001")
    assert final.state == M.FAILED and "acceso a la web" in final.history[-1].note and not launched


def test_the_maestro_is_told_of_the_option_and_its_risk(repo):
    text = build_instructions(load_profile(repo))
    line = text[text.index("tipos: research"):text.index("audit_only (auditoría ciega")]
    assert "--web" in line and "código privado y red" in line
