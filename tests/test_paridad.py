"""What orq gives a Claude agent, a Gemini agent (agy) gets too, in the same seat (2026-12-01).

The only differences left are the ones agy itself has; each one of those is written where it is handled."""

from __future__ import annotations

from orq.config import load_profile
from orq.core import context
from orq.core.maestro import build_instructions


def _reads(text: str) -> str:
    line = next((ln for ln in text.splitlines() if ln.startswith("Antes de tu primera respuesta lee:")), "")
    return line


def test_the_gemini_maestro_is_told_to_read_the_claude_md_that_claude_loads_by_itself(repo):
    (repo / "CLAUDE.md").write_text("# Reglas\nUsa tabs.\n", encoding="utf-8")
    profile = load_profile(repo)
    assert "CLAUDE.md" in _reads(build_instructions(profile, engine="agy"))
    assert "CLAUDE.md" not in _reads(build_instructions(profile, engine="claude"))
    # and the other way round: a Claude agent reads the AGENTS.md that agy loads
    (repo / "AGENTS.md").write_text("# Para agentes\nCommits en español.\n", encoding="utf-8")
    assert context.unloaded_instructions(repo, "claude") == ["AGENTS.md"]
    assert context.unloaded_instructions(repo, "agy") == ["CLAUDE.md"]
    # the same text twice is read once
    (repo / "AGENTS.md").write_text("# Reglas\nUsa tabs.\n", encoding="utf-8")
    assert context.unloaded_instructions(repo, "agy") == [] and context.unloaded_instructions(repo, "claude") == []


def test_a_gemini_author_reads_claude_md_even_when_the_project_also_has_agents_md(repo):
    from orq.core.models import AgentReq, Ticket

    (repo / "CLAUDE.md").write_text("# Reglas de Claude\nNo toques ProjectSettings.\n", encoding="utf-8")
    (repo / "AGENTS.md").write_text("# Reglas de agy\nCommits convencionales.\n", encoding="utf-8")
    profile = load_profile(repo)
    ticket = Ticket(id="T-1", kind="implement", title="x", author=AgentReq(model="gemini-4-neon"))
    gemini = context.reading_list(ticket, profile, kind="author", role="autor", engine="agy")
    claude = context.reading_list(ticket, profile, kind="author", role="autor", engine="claude")
    assert "CLAUDE.md" in gemini.files and "AGENTS.md" not in gemini.files
    assert "AGENTS.md" in claude.files and "CLAUDE.md" not in claude.files


def test_a_gemini_maestro_is_handed_over_before_it_fills_a_window_its_cli_never_reports(repo):
    """agy reports no window, so orq never relieved a Gemini Maestro; Claude compacts itself."""
    from conftest import fake_argv

    from orq.config import MaestroSpec
    from orq.core.hub import Hub
    from orq.core.maestro import MaestroSession

    (repo / "orq.toml").write_text("[limits]\ncontext_windows = { \"gemini-4-neon\" = 1000000 }\n", encoding="utf-8")
    profile = load_profile(repo)
    assert profile.limits.window_for("gemini-4-neon-high") == 1_000_000
    assert profile.limits.window_for("gemini-4-neonx") == 0 and profile.limits.window_for("gemini-4-argon-high") == 0
    hub = Hub(profile)
    hub.argv_factory = fake_argv({"*": "ok"})
    neon = MaestroSession(hub, MaestroSpec.parse("agy:gemini-4-neon@high"), resume=False)
    neon.stretch.session_id = "conv-1"
    neon.conversation.context_tokens = 900_000
    assert neon.context() == (900_000, 1_000_000) and neon._must_compact()
    argon = MaestroSession(hub, MaestroSpec.parse("agy:gemini-4-argon@high"), resume=False)
    argon.stretch.session_id = "conv-2"
    argon.conversation.context_tokens = 450_000
    assert not argon._must_compact()                      # no window known: the absolute limit (500k) decides
    argon.conversation.context_tokens = 520_000
    assert argon._must_compact()


def test_a_gemini_author_asks_the_person_what_no_rule_allows_as_a_claude_author_does(repo, tmp_path, monkeypatch):
    """A Claude author asks orq mid-turn (stdio); an agy author, through its hook. Same rules, same answers,
    and what the hook refused counts as denied, since agy reports nothing."""
    import json

    from orq.adapters import RunSpec
    from orq.core import agy_hook, denials, permissions as P

    state = tmp_path / "estado"
    work = tmp_path / "wt"
    work.mkdir()
    spec = RunSpec(agent_id="T-001-autor", engine="agy", model="gemini-4-neon-high", cwd=work, role="autor",
                   ticket_id="T-001", allowed_tools=["Bash(git status*)", "PowerShell(git status*)"],
                   denied_tools=["Bash(git push*)", "PowerShell(git push*)"])
    hook = agy_hook.install_author(work, state, spec)
    conf = json.loads((state / "hooks" / "T-001-autor.json").read_text(encoding="utf-8"))
    assert "orq-autor" in json.loads(hook.read_text(encoding="utf-8"))
    run = lambda command: {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}, "cwd": str(work)}  # noqa: E731
    # what a rule covers runs, even with its own folder in front
    assert agy_hook.decide_author(run(f'cd "{work}" && git status'), conf) == {"decision": "allow"}
    # what no rule covers is the person's to answer: here nobody answers, so it is refused and written down
    monkeypatch.setattr(P, "WAIT_S", 0)
    monkeypatch.setattr(P.Permissions, "_wait", lambda self, decision_id: _none())
    answer = agy_hook.decide_author(run("npm pack simple-icons"), conf)
    assert answer["decision"] == "deny" and "Nadie contestó" in answer["reason"]
    # a write outside its folder never gets that far
    out = {"toolCall": {"name": "write_file", "args": {"Path": str(tmp_path / "fuera.txt")}}, "cwd": str(work)}
    assert agy_hook.decide_author(out, conf)["decision"] == "deny"
    # reading or writing inside: agy decides, as Claude Code does
    inside = {"toolCall": {"name": "write_file", "args": {"Path": str(work / "a.txt")}}, "cwd": str(work)}
    assert agy_hook.decide_author(inside, conf) is None
    refused = denials.take(state, "T-001-autor")
    assert [d["tool"] for d in refused] == ["PowerShell" if __import__("sys").platform == "win32" else "Bash", "write_file"]
    assert refused[0]["what"] == "npm pack simple-icons" and denials.take(state, "T-001-autor") == []


async def _none():
    return None


def test_with_the_autopilot_an_agy_author_works_in_agys_own_automatic_mode(repo, tmp_path):
    from orq.adapters import RunSpec
    from orq.core import agy_hook, autopilot

    state = tmp_path / "estado"
    state.mkdir()
    (state / "session.json").write_text('{"autopilot": true}', encoding="utf-8")
    work = tmp_path / "wt"
    work.mkdir()
    spec = RunSpec(agent_id="a", engine="agy", model="gemini-4-neon-high", cwd=work, role="autor")
    agy_hook.install_author(work, state, spec)
    import json

    conf = json.loads((state / "hooks" / "a.json").read_text(encoding="utf-8"))
    assert autopilot.autopilot_in(state)
    run = {"toolCall": {"name": "run_command", "args": {"CommandLine": "npm pack x"}}, "cwd": str(work)}
    assert agy_hook.decide_author(run, conf) is None
    # the write guard still holds
    out = {"toolCall": {"name": "write_file", "args": {"Path": str(tmp_path / "fuera.txt")}}, "cwd": str(work)}
    assert agy_hook.decide_author(out, conf)["decision"] == "deny"


def test_the_gemini_maestro_writes_the_project_without_asking_as_the_claude_maestro_does(repo, tmp_path):
    """The Claude Maestro works in Claude Code's auto mode: plain project files need no one's yes."""
    from orq import paths
    from orq.core import agy_hook

    data = paths.data_dir()
    data.mkdir(parents=True, exist_ok=True)

    def write(path):
        return {"toolCall": {"name": "write_file", "args": {"TargetFile": str(path)}}, "cwd": str(data),
                "workspacePaths": [str(repo), str(data)]}

    assert agy_hook._plain_project_write(str(repo / "docs" / "nota.md"), write(repo / "docs" / "nota.md"))
    for kept in (repo / ".git" / "config", repo / ".claude" / "settings.json", repo / "orq.toml", repo / ".env",
                 repo / "ProjectSettings" / "x.asset", data / "state" / "x" / "mailbox" / "T-001.json",
                 tmp_path / "fuera.txt"):
        assert not agy_hook._plain_project_write(str(kept), write(kept)), kept


async def test_a_gemini_author_gets_a_copy_of_the_context_files_outside_the_project(repo, tmp_path):
    """A Claude author reads them through --add-dir; agy would move its work into that folder."""
    from conftest import fake_argv, git

    from orq.core.hub import Hub
    from orq.core.models import AgentReq, Ticket
    from orq.core.scheduler import Scheduler

    report = tmp_path / "entregas" / "T-000-informe.md"
    report.parent.mkdir()
    report.write_text("# Informe previo\n", encoding="utf-8")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", context_files=[str(report)], max_rounds=0,
                              author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor")))
    await scheduler.run_ticket("T-001")
    ticket = hub.mailbox.get("T-001")
    copy = __import__("pathlib").Path(ticket.worktree) / ".orq" / "contexto" / "T-000-informe.md"
    assert copy.read_text(encoding="utf-8") == "# Informe previo\n"
    assert ".orq" not in git(__import__("pathlib").Path(ticket.worktree), "status", "--porcelain")


def test_a_gemini_reviewer_runs_what_only_reads_as_a_claude_reviewer_greps_and_globs(tmp_path):
    """Many denials were agy reviewers running `dir` or `Get-ChildItem` to find what to read."""
    import json

    from orq.adapters import RunSpec
    from orq.adapters.agy import AgyAdapter
    from orq.adapters.base import MODE_READONLY
    from orq.core import agy_hook, denials

    copy = tmp_path / "copia"
    copy.mkdir()
    state = tmp_path / "estado"
    spec = RunSpec(agent_id="T-001-revisor", engine="agy", model="gemini-4-neon-high", cwd=copy, mode=MODE_READONLY)
    assert agy_hook.install_reader(copy, state, spec) is not None
    conf = json.loads((state / "hooks" / "T-001-revisor.json").read_text(encoding="utf-8"))
    run = lambda command: agy_hook.decide_reader(  # noqa: E731
        {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}, "cwd": str(copy)}, conf)
    for reading in ("dir", "Get-ChildItem -Recurse -Filter *.cs", "rg -n Stance src", "git log --oneline -5",
                    'Select-String -Path a.cs -Pattern "x" | Select-Object -First 5', f'Get-Content "{copy}/a.cs"'):
        assert run(reading) == {"decision": "allow"}, reading
    for doing in ("python tests.py", "Remove-Item a.cs", "git commit -m x", "dir > lista.txt", "curl http://x",
                  f'Get-Content "{tmp_path}/fuera.txt"', "rg x $(cat y)"):
        assert run(doing)["decision"] == "deny", doing
    assert len(denials.take(state, "T-001-revisor")) == 7
    # with the hook, its settings stop closing every command; without it, as before
    spec.read_hook = True
    argv = AgyAdapter().build_argv(spec)
    deny = json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"]
    assert "command(*)" not in deny and "write_file(*)" in deny and any("git push" in d for d in deny)
    spec.read_hook = False
    argv = AgyAdapter().build_argv(spec)
    assert "command(*)" in json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"]


def test_a_ticket_is_refused_when_its_model_does_not_exist_or_its_role_cannot_write_where_it_is_asked(repo, monkeypatch):
    """A model that does not exist was found only when it failed; a role hook refused what the ticket
    asked it to write, and the work stopped until someone noticed."""
    from orq import cli
    from orq.core import kit as K
    from orq.core.catalog import model_problem

    assert "¿Querías «sonnet»?" in model_problem("claude", "sonnet-5-5")
    assert model_problem("claude", "opus") is None and model_problem("claude", "claude-opus-5-5") is None
    assert K.writes_only('command: "x.ps1 -AllowOnly \\"Tests/,docs/perf/\\""') == ["Tests/", "docs/perf/"]
    limits = ["Tests/", "docs/perf/"]
    assert K.allow_outside_role(["unity/Assets/Tests/**", "docs/perf/a.md"], limits) == []
    assert K.allow_outside_role(["unity/Assets/Combat/**"], limits) == ["unity/Assets/Combat/**"]
    try:
        cli.main(["ticket", "new", "--kind", "implement", "--title", "x", "--agent", "claude:sonnet-5-5",
                  "--brief", "b", "-C", str(repo)])
    except SystemExit as exc:
        assert "sonnet" in str(exc)
    else:
        raise AssertionError("se aceptó un modelo que no existe")


def test_a_note_that_names_files_outside_the_ticket_scope_is_pointed_out(repo, capsys):
    from orq import cli
    from orq.core.context import paths_outside_scope
    from orq.core.mailbox import Mailbox
    from orq.core.models import Scope, Ticket

    allowed = ["unity/Assets/Tests/**", "docs/perf/**"]
    assert paths_outside_scope("arregla unity/Assets/Tests/A.cs y docs/perf/x.md", allowed) == []
    assert paths_outside_scope("cambia también unity/Assets/Combat/Runtime/Kit.cs", allowed) == \
        ["unity/Assets/Combat/Runtime/Kit.cs"]
    assert paths_outside_scope("lo que sea en src/a.py", []) == []
    profile_state = __import__("orq.config", fromlist=["load_profile"]).load_profile(repo).state_dir
    Mailbox(profile_state / "mailbox").create(Ticket(id="T-001", kind="implement", title="x",
                                                     scope=Scope(allowed_write_globs=allowed)))
    note = repo / "nota.md"
    note.write_text("Toca también unity/Assets/Combat/Runtime/Kit.cs, con \"comillas\".", encoding="utf-8")
    assert cli.main(["ticket", "note", "T-001", "--note-file", str(note), "-C", str(repo)]) == 0
    err = capsys.readouterr().err
    assert "fuera de lo que T-001 puede tocar" in err and "Kit.cs" in err


async def test_a_gemini_author_whose_sandbox_could_not_commit_gets_its_work_committed_by_orq(repo):
    """agy's sandbox sometimes cannot write in .git/worktrees: orq commits for it, a Claude author's
    uncommitted work is still sent back to it."""
    from conftest import fake_argv, git

    from orq.core import models as M
    from orq.core.hub import Hub
    from orq.core.models import AgentReq, Ticket
    from orq.core.scheduler import Scheduler

    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "dirty"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo", max_rounds=0,
                              author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor")))
    final = await scheduler.run_ticket("T-001")
    worktree = __import__("pathlib").Path(final.worktree)
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert git(worktree, "status", "--porcelain") == ""
    assert git(worktree, "log", "-1", "--format=%s") == "chore(t-001): añadir archivo"


def _project_with_hooks(folder):
    """A project with Claude Code hooks written as projects usually write them (tools/hooks/*.ps1)."""
    import json as _json
    import sys as _sys

    (folder / ".claude" / "agents").mkdir(parents=True)
    (folder / "tools").mkdir()
    # writes: answers with JSON, as protect-paths.ps1 does
    (folder / "tools" / "protege.py").write_text(
        "import json, sys\n"
        "p = json.load(sys.stdin)\n"
        "path = p['tool_input'].get('file_path', '')\n"
        "if 'ProjectSettings' in path:\n"
        "    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',\n"
        "                      'permissionDecisionReason': 'ProjectSettings es de la persona'}}))\n", encoding="utf-8")
    # commands: exit 2 and the reason on stderr, the other way Claude Code hooks refuse
    (folder / "tools" / "comandos.py").write_text(
        "import json, sys\n"
        "p = json.load(sys.stdin)\n"
        "if 'rm -rf' in p['tool_input'].get('command', ''):\n"
        "    print('nada de rm -rf en este proyecto', file=sys.stderr); sys.exit(2)\n", encoding="utf-8")
    py = _sys.executable.replace("\\", "/")
    (folder / ".claude" / "settings.json").write_text(_json.dumps({"hooks": {"PreToolUse": [
        {"matcher": "Edit|Write|MultiEdit", "hooks": [{"type": "command", "command": py, "args": ["${CLAUDE_PROJECT_DIR}/tools/protege.py"]}]},
        {"matcher": "Bash|PowerShell", "hooks": [{"type": "command", "command": py, "args": ["${CLAUDE_PROJECT_DIR}/tools/comandos.py"]}]},
    ], "PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "nunca"}]}]}}), encoding="utf-8")
    # a role whose own hook only lets it write tests
    (folder / ".claude" / "agents" / "qa.md").write_text(
        "---\nname: qa\nhooks:\n  PreToolUse:\n    - matcher: \"Edit|Write\"\n      hooks:\n        - type: command\n"
        f"          command: \"\\\"{py}\\\" -c \\\"import json,sys; p=json.load(sys.stdin); "
        "sys.exit(0 if 'Tests/' in p['tool_input'].get('file_path','').replace(chr(92),'/') else 2)\\\"\"\n---\nEres QA.\n", encoding="utf-8")


def test_the_projects_own_claude_hooks_hold_for_a_gemini_agent_too(tmp_path):
    """G9: the hooks a Claude agent meets in the project (exit 2, or a JSON decision), an agy agent meets too,
    with the very same scripts: orq turns agy's call into Claude Code's and the answer back."""
    import json

    from orq.adapters import RunSpec
    from orq.core import agy_hook, denials, hook_bridge

    work = tmp_path / "wt"
    work.mkdir()
    _project_with_hooks(work)
    hooks = hook_bridge.project_hooks(work, "qa")
    assert [h.matcher for h in hooks] == ["Edit|Write|MultiEdit", "Bash|PowerShell", "Edit|Write"]   # PostToolUse: not agy's
    state = tmp_path / "estado"
    spec = RunSpec(agent_id="T-001-autor", engine="agy", model="gemini-4-neon-high", cwd=work, role="autor")
    agy_hook.install_author(work, state, spec)
    conf = json.loads((state / "hooks" / "T-001-autor.json").read_text(encoding="utf-8"))
    call = lambda name, **args: {"toolCall": {"name": name, "args": args}, "cwd": str(work)}  # noqa: E731
    refused = agy_hook.decide_author(call("write_file", TargetFile=str(work / "ProjectSettings" / "x.asset")), conf)
    assert refused == {"decision": "deny", "reason": "ProjectSettings es de la persona"}
    refused = agy_hook.decide_author(call("run_command", CommandLine="rm -rf build"), conf)
    assert refused["decision"] == "deny" and "nada de rm -rf" in refused["reason"]
    assert agy_hook.decide_author(call("write_file", TargetFile=str(work / "src" / "a.cs")), conf) is None
    assert len(denials.take(state, "T-001-autor")) == 2
    # with the role (--as qa), its own hook too
    conf["persona"] = "qa"
    assert agy_hook.decide_author(call("write_file", TargetFile=str(work / "src" / "a.cs")), conf)["decision"] == "deny"
    assert agy_hook.decide_author(call("write_file", TargetFile=str(work / "Tests" / "a_test.cs")), conf) is None
    # and a reader is held by them as a Claude reviewer would be
    reader = {"state": str(state), "agent": "T-001-revisor"}
    assert agy_hook.decide_reader(call("run_command", CommandLine="rm -rf build"), reader)["decision"] == "deny"
