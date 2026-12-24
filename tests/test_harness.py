"""What keeps agents honest and light: the independence rule, what each agent is given to read,
the tools it gets, and what orq says when a model runs out of context."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq import cli
from orq.adapters import RunSpec, get_adapter, ollama
from orq.adapters.base import MODE_AUTHOR, MODE_MAESTRO, MODE_READONLY
from orq.config import load_profile
from orq.core import context, events as E, gitops, models as M
from orq.core.catalog import ollama_choices
from orq.core.fleet import Fleet
from orq.core.hub import Hub
from orq.core.labs import ALIBABA, ANTHROPIC, GOOGLE, MICROSOFT, OPENAI, UNKNOWN, lab_name, lab_of, labs_signing
from orq.core.models import AgentReq, ReviewReq, Scope, Ticket
from orq.core.review import authorship, lab_rule_violation
from orq.core.scheduler import Scheduler

APPROVE = json.dumps({"verdict": "APPROVE", "summary": "bien", "findings": []})


def scripted(repo: Path, scenarios: dict[str, str] | None = None) -> tuple[Hub, Scheduler, list[str]]:
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv(scenarios or {"*": "ok"})
    notes: list[str] = []
    hub.subscribe(lambda ev: notes.append(ev.summary) if ev.kind == E.STATUS and ev.data.get("orq") else None)
    return hub, Scheduler(hub), notes


def heard(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def commit(repo: Path, message: str, **files: str) -> str:
    for name, body in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


# -- which lab trained a model -------------------------------------------------

def test_labs_of_models_however_they_are_named():
    assert lab_of("hf.co/bartowski/Qwen3-Coder-GGUF:Q4_K_M") == ALIBABA       # a registry and an owner in front
    assert lab_of("library/gemma3:27b") == GOOGLE
    assert lab_of("qwen3.8:27b-orq64k") == ALIBABA                            # orq's own copy with more context
    assert lab_of("phi4:14b") == MICROSOFT and lab_of("gpt-oss-120b-medium") == OPENAI
    assert lab_of("modelo-de-casa:7b") == UNKNOWN


def test_a_reviewer_of_unknown_lab_is_refused_until_it_is_declared(repo):
    problem = lab_rule_violation("opus", "modelo-de-casa:7b")
    assert problem and "no sé qué laboratorio entrenó al revisor" in problem and "[labs]" in problem
    assert "autor" in lab_rule_violation("modelo-de-casa:7b", "opus")
    (repo / "orq.toml").write_text('[labs]\n"modelo-de-casa" = "miempresa"\n"otro-claude" = "anthropic"\n', encoding="utf-8")
    load_profile(repo)
    assert lab_of("modelo-de-casa:7b") == "miempresa" and lab_name("miempresa") == "Miempresa"
    assert lab_rule_violation("opus", "modelo-de-casa:7b") is None
    assert "mismo laboratorio" in lab_rule_violation("opus", "otro-claude-v2")
    (repo / "orq.toml").unlink()
    load_profile(repo)                                                       # what one project declares does not leak
    assert lab_of("modelo-de-casa:7b") == UNKNOWN


def test_who_signed_a_commit():
    text = ("fix: la suma\n\nClaude no es quien escribió esto, solo se menciona.\n\n"
            "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>\nCo-authored-by: Ana <ana@example.com>\n")
    assert labs_signing(text) == {ANTHROPIC: "Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>"}
    assert labs_signing("feat: usa gemini para resumir\n") == {}             # a commit about a model is not by it
    assert set(labs_signing("x\n\nCo-Authored-By: Gemini <a@b>\nCo-Authored-By: Codex <c@openai.com>\n")) == {GOOGLE, OPENAI}


def test_independence_when_nobody_says_who_wrote_it():
    signed = {ANTHROPIC: "Co-Authored-By: Claude <noreply@anthropic.com>"}
    problem, _ = authorship(None, "claude-opus-5-5-high", signed)
    assert problem and "lleva la firma de un modelo de Anthropic" in problem and "--reviewed-model" in problem
    assert authorship(None, "gemini-4-neon-high", signed) == (
        None, "deducida de la firma de los commits (Anthropic); revisa gemini-4-neon-high (Google)")
    problem, how = authorship(None, "gemini-4-neon-high", {})
    assert problem is None and how.startswith("SIN COMPROBAR")
    assert authorship("gemini-4-neon-high", "opus", signed)[0] is None       # what the ticket declares comes first
    assert authorship("opus", "gemini-4-neon-high", {})[1].startswith("comprobada")


async def test_an_audit_of_a_commit_signed_by_the_reviewers_lab_is_refused(repo, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    commit(repo, "feat: resta\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>",
           **{"src/resta.py": "def resta(a, b):\n    return a - b\n"})
    hub, scheduler, _ = scripted(repo, {"*": "verdict"})
    hub.mailbox.create(Ticket(id="T-001", kind="audit_only", title="auditar", target="HEAD",
                              reviews=[ReviewReq(engine="agy", model="claude-sonnet-5-5-high", role="auditor")]))
    refused = await scheduler.run_ticket("T-001")
    assert refused.state == M.FAILED and "firma de un modelo de Anthropic" in refused.result_summary
    assert hub.fleet.agents == {}                                            # nothing was launched

    hub.mailbox.create(Ticket(id="T-002", kind="audit_only", title="auditar", target="HEAD",
                              reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")]))
    done = await scheduler.run_ticket("T-002")
    assert done.state == M.AWAITING_HUMAN
    assert done.verdicts[0]["independence"].startswith("deducida de la firma de los commits (Anthropic)")
    assert "Independencia entre laboratorios: deducida" in Path(done.verdicts[0]["report"]).read_text(encoding="utf-8")
    await hub.stop_all()

    # The Maestro hears it when it creates the ticket, not minutes later.
    with pytest.raises(SystemExit) as refusal:
        cli.main(["ticket", "new", "--kind", "audit_only", "--title", "x", "--target", "HEAD",
                  "--agent", "claude:opus@high", "-C", str(repo)])
    assert "Ticket rechazado" in str(refusal.value) and "firma" in str(refusal.value)
    assert cli.main(["ticket", "new", "--kind", "audit_only", "--title", "x", "--target", "HEAD~1",
                     "--agent", "claude:opus@high", "-C", str(repo)]) == 0
    assert "SIN COMPROBAR" in capsys.readouterr().err                        # an unsigned commit: allowed, and said


async def test_the_reviewer_never_sees_the_authors_report_nor_the_commit_message(repo, tmp_path, monkeypatch):
    log = tmp_path / "visto.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_LS", "1")
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    (repo / "orq.toml").write_text('[project]\nreports_dir = "docs/informes"\n', encoding="utf-8")
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, "feat: resta\n\nLO-HICE-ASI-PORQUE el autor lo explica aquí", **{
        "src/resta.py": "def resta(a, b):\n    return a - b\n",
        "docs/informes/T-001.md": "# Informe del autor\nJUSTIFICACION-DEL-AUTOR: todo está bien.\n",
        "orq.toml": '[project]\nreports_dir = "docs/informes"\n'})
    hub, scheduler, _ = scripted(repo, {"*": "verdict"})
    hub.mailbox.create(Ticket(id="T-001", kind="audit_only", title="auditar", target="HEAD", base=base, reviewed_model="opus",
                              reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")]))
    assert (await scheduler.run_ticket("T-001")).state == M.AWAITING_HUMAN
    seen = heard(log)[-1]
    assert "src/resta.py" in seen["files"] and not any(name.startswith("docs/informes") for name in seen["files"])
    assert "return a - b" in seen["patch"] and "JUSTIFICACION-DEL-AUTOR" not in seen["patch"]
    assert "docs/informes" not in seen["text"]                               # nor in the summary of the change
    await hub.stop_all()

    # A single commit, audited with no base: only the change, never the message that argues for it.
    patch = await gitops.diff_text(repo, None, "HEAD")
    assert "return a - b" in patch and "LO-HICE-ASI-PORQUE" not in patch and "Author:" not in patch
    assert "LO-HICE-ASI-PORQUE" not in await gitops.diff_stat(repo, None, "HEAD")


# -- what each agent is told to read --------------------------------------------

PROFILE = '''
[context]
always = ["AGENTS.md"]
author = ["docs/compilar.md"]
reviewer = ["docs/revision.md"]
warn_tokens = 50
[context.roles]
auditor = ["docs/seguridad.md"]
[context.paths]
"src/tui/**" = ["docs/textual.md"]
"src/core/**" = ["docs/nucleo.md", "docs/no-existe.md"]
'''


@pytest.fixture
def layered(repo) -> Path:
    files = {"AGENTS.md": "reglas " * 40, "docs/compilar.md": "x" * 400, "docs/revision.md": "x" * 400,
             "docs/seguridad.md": "x" * 400, "docs/textual.md": "x" * 400, "docs/nucleo.md": "x" * 400,
             "docs/extra.md": "x" * 400, ".env.local": "SECRETO=1"}
    commit(repo, "docs", **files)
    (repo / "orq.toml").write_text(PROFILE, encoding="utf-8")
    return repo


def test_reading_list_gives_each_agent_only_what_it_needs(layered):
    profile = load_profile(layered)
    ticket = Ticket(id="T-1", title="x", context_files=["docs/extra.md", ".env.local", "docs/por-crear.md"],
                    scope=Scope(allowed_write_globs=["src/tui/**"]))
    author = context.reading_list(ticket, profile, kind="author", role="autor", touched=["src/tui/**"])
    assert author.files == ["AGENTS.md", "docs/compilar.md", "docs/textual.md", "docs/extra.md", "docs/por-crear.md"]
    assert ".env.local" not in author.files                                  # never_read wins over everything
    assert author.tokens == (len("reglas " * 40) + 400 * 3) // 4 and author.missing == []
    reviewer = context.reading_list(ticket, profile, kind="reviewer", role="auditor", touched=["src/core/hub.py"])
    assert reviewer.files == ["AGENTS.md", "docs/revision.md", "docs/seguridad.md", "docs/nucleo.md"]
    # what only the ticket names, a reviewer consults in its copy when it needs it: it does not weigh on its brief
    assert reviewer.consult == ["docs/extra.md", "docs/por-crear.md"]
    plain = context.reading_list(Ticket(id="T-1", title="x"), profile, kind="reviewer", role="auditor",
                                 touched=["src/core/hub.py"])
    assert reviewer.tokens == plain.tokens                                   # the ticket's files add nothing to read
    review = context.review_brief(ticket, M.ReviewReq(model="opus", role="auditor"), profile, stat="", has_diff=True,
                                  reading=reviewer)
    assert "## Lee antes de empezar\n- AGENTS.md (~70 tokens)\n- docs/revision.md (~100 tokens)" in review
    assert "## Para consultar si lo necesitas\n" in review and "- docs/extra.md (~100 tokens)\n- docs/por-crear.md\n" in review
    assert author.consult == []                                              # an author still reads them first
    assert reviewer.missing == ["docs/no-existe.md"]                         # named by the profile and not there
    research = context.reading_list(Ticket(id="T-2", title="x"), profile, kind="research", role="investigador")
    assert research.files == ["AGENTS.md"]
    brief = context.author_brief(ticket, profile, "C:/wt", "orq/t-1", author)
    assert "## Lee antes de empezar\n- AGENTS.md (~70 tokens)\n- docs/compilar.md (~100 tokens)\n- docs/textual.md" in brief


def test_an_engine_that_does_not_load_the_projects_rules_is_pointed_at_them(repo):
    profile = load_profile(repo)
    ticket = Ticket(id="T-1", title="x")

    def first(engine: str) -> list[str]:
        return context.reading_list(ticket, profile, kind="author", role="autor", engine=engine).files

    assert first("claude") == first("agy") == first("ollama") == []          # the project has no rules file
    (repo / "CLAUDE.md").write_text("reglas", encoding="utf-8")
    assert first("claude") == [] and first("ollama") == ["CLAUDE.md"] and first("agy") == ["CLAUDE.md"]
    (repo / "AGENTS.md").write_text("reglas", encoding="utf-8")
    # Each CLI loads its own file; a local model runs bare and loads neither.
    assert first("claude") == [] and first("agy") == [] and first("ollama") == ["AGENTS.md"]


async def test_the_brief_carries_the_reading_list_and_its_weight_is_recorded(layered, tmp_path, monkeypatch):
    log = tmp_path / "visto.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    hub, scheduler, notes = scripted(layered)
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar", context_files=["docs/extra.md"],
                              author=AgentReq(model="opus", role="investigador")))
    final = await scheduler.run_ticket("T-001")
    brief = heard(log)[-1]["text"]
    assert "## Lee antes de empezar\n- AGENTS.md (~70 tokens)\n- docs/extra.md (~100 tokens)\n" in brief and "docs/revision.md" not in brief
    assert final.runs[0].brief_tokens > 150
    assert any("pesan unos" in note and "aviso a partir de 50" in note for note in notes)
    assert cli.main(["ticket", "show", "T-001", "-C", str(layered)]) == 0
    await hub.stop_all()


# -- the tools each agent gets ---------------------------------------------------

def test_each_kind_of_agent_gets_the_tools_of_its_job(tmp_path):
    adapter = get_adapter("claude")
    base = dict(agent_id="a", engine="claude", model="opus", cwd=tmp_path)

    def tools(argv: list[str]) -> str | None:
        return argv[argv.index("--tools") + 1] if "--tools" in argv else None

    author = adapter.build_argv(RunSpec(**base, mode=MODE_AUTHOR))
    assert tools(author) == "Read,Edit,Write,Grep,Glob,Bash,PowerShell" and "--strict-mcp-config" in author
    assert "--mcp-config" not in author
    maestro = adapter.build_argv(RunSpec(**base, mode=MODE_MAESTRO))
    assert tools(maestro) == "Read,Grep,Glob,Bash,PowerShell,Task,TaskStop"   # no Edit: it does not write
    extra = adapter.build_argv(RunSpec(**base, mode=MODE_AUTHOR, extra_tools=["WebSearch", "Read"]))
    assert tools(extra) == "Read,Edit,Write,Grep,Glob,Bash,PowerShell,WebSearch"
    everything = adapter.build_argv(RunSpec(**base, mode=MODE_AUTHOR, all_tools=True, mcp="all"))
    assert tools(everything) is None and "--strict-mcp-config" not in everything
    reader = adapter.build_argv(RunSpec(**base, mode=MODE_READONLY, all_tools=True, extra_tools=["Bash"]))
    assert tools(reader) == "Read,Grep,Glob"                                  # a reviewer reads, whatever the profile says
    (tmp_path / ".mcp.json").write_text("{}", encoding="utf-8")
    project = adapter.build_argv(RunSpec(**base, mode=MODE_AUTHOR, mcp="project"))
    assert project[project.index("--mcp-config") + 1] == str(tmp_path / ".mcp.json") and "--strict-mcp-config" in project
    assert "--mcp-config" not in adapter.build_argv(RunSpec(**base, mode=MODE_AUTHOR, mcp="none"))


async def test_the_profile_decides_tools_and_servers_for_every_launch(repo):
    (repo / "orq.toml").write_text('[agents]\nextra_tools = ["WebSearch"]\nmcp = "all"\n', encoding="utf-8")
    hub, _, _ = scripted(repo)
    author = RunSpec(agent_id="a", engine="claude", model="opus", cwd=repo, mode=MODE_AUTHOR)
    reader = RunSpec(agent_id="b", engine="claude", model="opus", cwd=repo, mode=MODE_READONLY, mcp="all")
    await hub._apply_profile(author)
    await hub._apply_profile(reader)
    assert author.extra_tools == ["WebSearch"] and author.mcp == "all"
    assert reader.mcp == "none"                                              # only an agent that writes gets servers


# -- local models: more context, and saying so when it runs out -----------------

class FakeOllama:
    """Stands in for the local server: remembers which models exist and what was asked of it."""

    def __init__(self, models: list[str]) -> None:
        self.models = list(models)
        self.calls: list[tuple[str, dict | None]] = []
        self.fail_create = False

    def __call__(self, path: str, timeout: float = 2.0, payload: dict | None = None) -> dict | None:
        self.calls.append((path, payload))
        if path == "/api/tags":
            return {"models": [{"name": name, "size": 16 * 2 ** 30, "details": {}} for name in self.models]}
        if path == "/api/show":
            return {"capabilities": ["tools", "thinking"]}
        if path == "/api/create":
            if self.fail_create:
                return {"error": "sin espacio"}
            self.models.append(payload["model"])
            return {"status": "success"}
        return None


def test_a_local_model_is_loaded_with_the_context_the_profile_asks_for(monkeypatch, tmp_path):
    server = FakeOllama(["qwen3.8:27b"])
    monkeypatch.setattr(ollama, "get_json", server)
    monkeypatch.setattr(ollama, "_derived_ready", set())
    assert ollama.ensure_context("qwen3.8:27b", None) == ("qwen3.8:27b", "")
    assert ollama.ensure_context("qwen3.8:27b", 65536) == ("qwen3.8:27b-orq64k", "")
    created = [payload for path, payload in server.calls if path == "/api/create"]
    assert created == [{"model": "qwen3.8:27b-orq64k", "from": "qwen3.8:27b", "parameters": {"num_ctx": 65536}, "stream": False}]
    assert ollama.ensure_context("qwen3.8:27b", 65536) == ("qwen3.8:27b-orq64k", "") and len(server.calls) == 2   # made once
    assert ollama.ensure_context("qwen3.8:27b-orq64k", 98304)[0] == "qwen3.8:27b-orq64k"                           # never a copy of a copy
    # The copy is the same model with another window: it is not offered as one more model to choose.
    monkeypatch.setattr("orq.adapters.ollama.get_json", server)
    assert [choice.model for choice in ollama_choices()] == ["qwen3.8:27b"]
    argv = get_adapter("ollama").build_argv(RunSpec(agent_id="a", engine="ollama", model="qwen3.8:27b", cwd=tmp_path,
                                                    served_model="qwen3.8:27b-orq64k"))
    assert argv[argv.index("--model") + 1] == "qwen3.8:27b-orq64k"

    server.fail_create = True
    name, problem = ollama.ensure_context("qwen3.8:27b", 98304)
    assert name == "qwen3.8:27b" and "sin espacio" in problem                # it still runs, with the default window


def test_orq_says_when_a_local_model_runs_out_of_window(repo):
    hub, _, notes = scripted(repo)
    hub.fleet.register("a1", role="autor", engine="ollama", model="qwen3.8:27b", ticket_id="T-001")
    for read in (9000, 21000, 30000):
        hub.emit(E.Ev(E.USAGE, "", {"context_tokens": read, "context_window": 32768}, agent_id="a1"))
    assert any("lleva el 92% de su ventana" in note for note in notes)        # close to the edge: a warning
    # Measured on Ollama 0.40: a prompt that does not fit is cut to half the window, with no error.
    hub.emit(E.Ev(E.USAGE, "", {"context_tokens": 16386, "context_window": 32768}, agent_id="a1"))
    assert hub.fleet.agents["a1"].context_cut == (30000, 16386)
    assert any("se quedó sin ventana de contexto" in note and "de 30k a 16k" in note for note in notes)
    count = len(notes)
    hub.emit(E.Ev(E.USAGE, "", {"context_tokens": 9000, "context_window": 32768}, agent_id="a1"))
    assert len(notes) == count                                               # said once

    # A Claude model reading less after its own CLI compacted is not a server dropping text.
    fleet = Fleet()
    fleet.register("c1", role="autor", engine="claude", model="opus")
    for read in (300000, 60000):
        fleet.apply(E.Ev(E.USAGE, "", {"context_tokens": read}, agent_id="c1"))
    assert fleet.agents["c1"].context_cut is None
