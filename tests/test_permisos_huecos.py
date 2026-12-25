"""The gaps of the permissions left after 0.16 (T-155): agy without its hook, what `orq lock run` lets a rule for reading
git cover, and the forms of git that read any file of the disk."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import fake_argv, git
from test_auditoria_t152 import catches, held, passes

from orq import cli
from orq.adapters.base import MODE_AUTHOR, MODE_MAESTRO, MODE_READONLY
from orq.adapters.claude import ClaudeAdapter
from orq.adapters.ollama import OllamaAdapter
from orq.config import load_profile
from orq.core import agy_hook, lanzamiento
from orq.core import models as M
from orq.core import permissions as P
from orq.core.hub import Hub, LaunchRefused
from orq.core.mailbox import DecisionStore
from orq.core.maestro import MaestroSession
from orq.core.models import AgentReq, ReviewReq, Ticket
from orq.core.scheduler import Scheduler

NEON = "gemini-4-neon-high"
HOOKS = Path(".agents") / "hooks.json"


@pytest.fixture(autouse=True)
def no_real_quota_calls(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)


def _hub(repo: Path, monkeypatch, plan: dict | None = None) -> tuple[Hub, Scheduler, list]:
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv(plan or {"*": "ok"})
    launched: list = []
    spawn = hub.spawn
    monkeypatch.setattr(hub, "spawn", lambda spec, *a, **k: launched.append(spec) or spawn(spec, *a, **k))
    return hub, Scheduler(hub), launched


def _commit(repo: Path, name: str, text: str) -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "x")


# -- 1. an agy author without its hook -------------------------------------------------------------------------------

@pytest.mark.parametrize("left, says", [("[]", "no contiene un objeto JSON"), ("{no", "no es JSON válido"), (None, "hooks/")])
async def test_1_an_agy_author_whose_hook_cannot_be_installed_is_not_launched(repo, monkeypatch, left, says):
    if left is not None:
        _commit(repo, ".agents/hooks.json", left)
    hub, scheduler, launched = _hub(repo, monkeypatch)
    if left is None:                            # where the settings of the hook go cannot be a folder
        (hub.state_dir / "hooks").write_text("", encoding="utf-8")
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", max_rounds=0,
                              author=AgentReq(engine="agy", model=NEON, role="autor")))
    final = await scheduler.run_ticket("T-001")
    note = final.history[-1].note
    assert launched == [] and final.state == M.ESCALATED and final.runs == []
    assert "autor (agy) no se lanza" in note and says in note


async def test_1_with_its_hook_an_agy_author_is_launched_as_before(repo, monkeypatch):
    _commit(repo, ".agents/hooks.json", '{"suyo": {}}')
    hub, scheduler, launched = _hub(repo, monkeypatch, {"autor": "author"})
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", max_rounds=0,
                              author=AgentReq(engine="agy", model=NEON, role="autor")))
    await scheduler.run_ticket("T-001")
    assert [spec.mode for spec in launched][:1] == [MODE_AUTHOR]
    assert {"suyo", "orq-autor"} <= set(json.loads((Path(launched[0].cwd) / HOOKS).read_text(encoding="utf-8")))


# -- 2. every other place that launches agy --------------------------------------------------------------------------

async def test_2_an_integration_ends_without_its_agy_closing_agent_and_says_why(repo, monkeypatch):
    (repo / "orq.toml").write_text("[integrate]\nagent = 'agy:gemini-4-neon@high'\n", encoding="utf-8")
    _commit(repo, ".agents/hooks.json", "[]")
    hub, scheduler, launched = _hub(repo, monkeypatch, {"autor": "author"})
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", max_rounds=0, author=AgentReq(model="opus", role="autor")))
    assert (await scheduler.run_ticket("T-001")).state == M.AWAITING_HUMAN
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert [spec.role for spec in launched] == ["autor"]
    assert final.state == M.DONE and "integrador (agy) no se lanza" in final.history[-1].note


async def test_2_an_agy_shadow_without_its_hook_does_not_run_and_the_ticket_goes_on(repo, monkeypatch):
    from orq.core.scheduler import ShadowSkipped

    hub, scheduler, launched = _hub(repo, monkeypatch)
    (repo / HOOKS).parent.mkdir()
    (repo / HOOKS).write_text("[]", encoding="utf-8")
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", state=M.REVIEW, author=AgentReq(model="opus")))
    with pytest.raises(ShadowSkipped, match="solo lectura"):
        await scheduler._run_agent("T-001", ReviewReq(engine="agy", model=NEON, role="sombra"), "x", cwd=repo,
                                   mode=MODE_READONLY, shadow=True)
    assert launched == [] and hub.mailbox.get("T-001").state == M.REVIEW


async def test_2_an_agy_maestro_without_its_hook_does_not_start(repo, monkeypatch):
    from orq.config import MaestroSpec

    (repo / HOOKS).parent.mkdir()
    (repo / HOOKS).write_text("{no", encoding="utf-8")
    hub, _, launched = _hub(repo, monkeypatch)
    session = MaestroSession(hub, MaestroSpec.parse("agy:gemini-4-neon@high"))
    with pytest.raises(LaunchRefused, match="no es JSON válido"):
        await session.send("hola")
    assert launched == []
    (repo / HOOKS).write_text("{}", encoding="utf-8")       # put right, the next message starts it
    await session.send("hola")
    await session.run.wait_turn()
    assert [spec.mode for spec in launched] == [MODE_MAESTRO] and launched[0].ask_host
    await session.close()


def _ask(repo: Path, monkeypatch, *options: str, engine: str = "agy") -> tuple[int, list]:
    """`orq ask`, up to the launch: each spec that reached it with the hooks of its folder at that moment."""
    seen: list = []

    async def spawn(self, spec, *a, **k):
        path = Path(spec.cwd) / HOOKS
        seen.append((spec, json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}))
        raise LaunchRefused("hasta aquí")
    monkeypatch.setattr(Hub, "spawn", spawn)
    code = cli.main(["ask", "hola", "--agent", f"{engine}:gemini-4-neon@high", "-C", str(repo), *options])
    return code, seen


@pytest.mark.parametrize("options, module", [((), "orq.core.agy_hook reader"), (("--write",), "orq.core.write_guard")])
def test_2_orq_ask_runs_agy_with_its_hook_and_takes_it_away(repo, monkeypatch, options, module):
    _, seen = _ask(repo, monkeypatch, *options)
    (spec, hooks), = seen
    command, = (hook["PreToolUse"][0]["hooks"][0]["command"] for hook in hooks.values())
    assert module in command and spec.read_hook == (not options)
    assert not (repo / HOOKS).exists()
    assert _ask(repo, monkeypatch, engine="claude")[1][0][1] == {}         # nothing for another engine


@pytest.mark.parametrize("options", [(), ("--write",)])
@pytest.mark.parametrize("left, says", [("[]", "no contiene un objeto JSON"),
                                        ('{"orq-permisos": {}}', "otro agente de orq")])
def test_2_orq_ask_does_not_run_agy_without_its_hook(repo, monkeypatch, capsys, options, left, says):
    (repo / HOOKS).parent.mkdir()
    (repo / HOOKS).write_text(left, encoding="utf-8")
    code, seen = _ask(repo, monkeypatch, *options)
    assert code == 1 and seen == [] and says in capsys.readouterr().err
    assert (repo / HOOKS).read_text(encoding="utf-8") == left


def test_2_two_orq_ask_at_once_each_keep_their_own_hook(repo, tmp_path):
    from orq.adapters.base import RunSpec

    def spec(name):
        return RunSpec(agent_id=name, engine="agy", model=NEON, cwd=repo, mode=MODE_READONLY)
    one, two = (agy_hook.install_ask(repo, tmp_path / "estado", spec(name)) for name in ("ask-1", "ask-2"))
    agy_hook.drop_ask(*one[:2])
    assert set(json.loads((repo / HOOKS).read_text(encoding="utf-8"))) == {"orq-lectura-ask-2"}
    agy_hook.drop_ask(*two[:2])
    assert not (repo / HOOKS).exists()


# -- 3. what `orq lock run` lets a rule for reading git cover --------------------------------------------------------

READ_GIT = ["Bash(git diff*)", "Bash(git log*)", "Bash(git branch*)", "PowerShell(git diff*)"]


def _lock_run(monkeypatch, tmp_path: Path, argv: list[str], *rules: str) -> str | None:
    monkeypatch.setenv("ORQ_AGENT", "T-001-autor")
    monkeypatch.setenv(lanzamiento.RULES_ENV, json.dumps({"deny": [], "allow": list(rules)}))
    monkeypatch.setattr(lanzamiento, "vouchers", lambda: tmp_path / "vistos-buenos")
    monkeypatch.chdir(tmp_path)
    return lanzamiento.refused(argv)


@pytest.mark.parametrize("line", ["git diff --output=fuera.txt", "git diff --outp fuera.txt", "git diff --ext-diff", "git diff --no-index a b",
                                  "git branch -D main", "git diff ../a ../b", "git log -p --textconv"])
def test_3_orq_lock_run_refuses_under_a_rule_for_reading_git_what_does_more(monkeypatch, tmp_path, line):
    assert "ninguna regla" in (_lock_run(monkeypatch, tmp_path, line.split(), *READ_GIT) or "")


@pytest.mark.parametrize("argv, rule", [
    (["git", "diff", "--stat"], "Bash(git diff*)"), (["git", "log", "--format=%h $x {a,b}", "-5"], "Bash(git log*)"),
    (["git", "branch", "--list"], "Bash(git branch*)"), (["git", "diff", "--output", "f"], "Bash(git diff --output*)"),
    (["git", "diff", "--output=f"], "Bash(git diff --output=f)"), (["git", "diff", "--output=f"], "Bash"),
    (["npm", "test", "--", "--output=f"], "Bash(npm test*)"), (["git", "add", "x"], "Bash(git add*)")])
def test_3_orq_lock_run_still_runs_what_only_reads_and_what_a_rule_names(monkeypatch, tmp_path, argv, rule):
    assert _lock_run(monkeypatch, tmp_path, argv, rule) is None


# -- 4. the forms of git that read any file or run a program ---------------------------------------------------------

FILE_READS = {
    "difftool": ["git difftool", "git difftool -y -x calc", "git difftool --extcmd=calc"],
    "blame --contents": ["git blame --contents /etc/passwd a.py", "git blame --contents=/etc/passwd a.py", "git blame --con x a.py",
                         "git blame --ignore-revs-file /etc/passwd a.py", "git blame -S /etc/passwd a.py", "git blame -wS x a.py"],
    "grep -f": ["git grep -f /etc/passwd", "git grep -f/etc/passwd", "git grep -nf x", "git grep -n -if x", "git grep -n1f x"],
    "diff -O": ["git diff -O/etc/passwd", "git diff -O x", "git diff -pO/etc/passwd", "git log -p -O/etc/passwd", "git show -wDO/etc/passwd",
                "git log -pRRO x"],
    "ls-files -X": ["git ls-files -X /etc/passwd", "git ls-files -o -X/etc/passwd", "git ls-files -oX /etc/passwd", "git ls-files -oziX x",
                    "git ls-files --exclude-from=/etc/passwd -o", "git ls-files --exclude-f x", "git ls-files -o --exclude-per-directory=../x"],
}
STILL_READS = ["git diff --stat", "git diff -w -U5 HEAD~1", "git diff -SfOo", "git log -GTODO -p", "git log -5 -- TODO.md", "git blame -L 1,5 a.py",
               "git blame -w -C a.py", "git blame --ignore-rev HEAD a.py", "git grep -n -e foo", "git grep -C3 foo", "git grep -efoo",
               "git grep --fixed-strings foo", "git show -s HEAD", "git ls-files -o --exclude-standard", "git ls-files -o -x build", "git ls-files -oxX", "git ls-files src/X.py"]
RULES = [f"{shell}(git {sub}*)" for shell in ("Bash", "PowerShell") for sub in ("diff", "log", "show", "blame", "grep", "branch", "ls-files")]


def _call(command: str) -> tuple[str, list[str]]:
    _, sub, *args = command.split()
    return sub, args


@pytest.mark.parametrize("command", [c for some in FILE_READS.values() for c in some])
def test_4_they_are_not_a_reading_for_orq_nor_for_the_hooks_of_agy(tmp_path, monkeypatch, command):
    from orq.adapters.base import RunSpec

    assert not P.safe_git_read(*_call(command)) and not agy_hook.reads_only(command, tmp_path)
    box = P.Permissions(tmp_path / "estado", DecisionStore(tmp_path / "estado" / "decisions"))
    spec = RunSpec(agent_id="a", engine="claude", model="opus", cwd=tmp_path, role="autor", mode=MODE_AUTHOR, allowed_tools=RULES)
    for shell in ("Bash", "PowerShell"):
        assert box.allowed(shell, {"command": command}, spec) is None
        assert P.reading_that_writes(RULES, command, shell)     # an agy author in its automatic mode: asked all the same
    assert _lock_run(monkeypatch, tmp_path, command.split(), *RULES) is not None


@pytest.mark.parametrize("ask_host", (True, False))
@pytest.mark.parametrize("engine", (ClaudeAdapter(), OllamaAdapter()), ids=("claude", "ollama"))
@pytest.mark.parametrize("mode", (MODE_AUTHOR, MODE_MAESTRO))
def test_4_the_rules_for_the_engine_hold_them_also_in_quotes(tmp_path, engine, mode, ask_host):
    rules = held(tmp_path, engine, mode, *RULES, ask_host=ask_host)
    quoted = ['git diff"tool"', "git difft'ool'", "git diff\\tool", 'git diff "-O/etc/passwd"', "git diff -p\"O\"/etc/passwd", "git diff -p\\O x",
              "git diff -p''O x", "git diff -\\\nO x", "git diff\t-O x", "git show -\"D\"O x", "git show -w'DO' x", 'git grep "-f" x', "git grep -n'f' x",
              "git grep -n''f x", "git grep -\\f x", "git grep\t-f x", 'git grep -"nf" x', 'git blame "--contents" x a', "git blame -w\"S\" x a", 'git ls-files "-X" x', "git ls-files -o\"X\" x"]
    for command in [*(c for some in FILE_READS.values() for c in some), *quoted]:
        assert catches(rules, command), command
    if isinstance(engine, OllamaAdapter) or (mode == MODE_MAESTRO and not ask_host):
        for command in STILL_READS:         # nobody answers there: what only reads is not refused
            assert not catches(rules, command), command
        for command in ("git log --oneline -5 -- src/report.py", "git diff --word-diff", "git blame --porcelain tests/a.py"):
            assert not any(lanzamiento.covers(rule, command) for rule in rules), command       # nor compared without case


@pytest.mark.parametrize("command", STILL_READS)
def test_4_what_only_reads_goes_on_as_a_reading(tmp_path, command):
    assert P.safe_git_read(*_call(command)) and not P.reading_that_writes(RULES, command, "Bash")


@pytest.mark.parametrize("sub", ("diff-tree", "diff-index", "diff-files"))
def test_4_the_other_diffs_that_git_diff_names_are_held_when_they_do_more_than_read(tmp_path, sub):
    rules = held(tmp_path, OllamaAdapter(), MODE_AUTHOR, *RULES)
    for option in ("--ext-diff", "--textconv", "--ext", "-p --textc", "-O/etc/passwd", "-pO x", "--output=x"):
        command = f"git {sub} {option} HEAD"
        for shell in ("Bash", "PowerShell"):
            assert P.reading_that_writes(RULES, command, shell), command
            assert P.reading_that_writes(RULES, f"git diff && {command}", shell), command
        assert catches(rules, command), command
    for command in (f"git {sub} HEAD", f"git {sub} -p --stat HEAD", f"git {sub} -r HEAD -- a.py"):
        assert not P.reading_that_writes(RULES, command, "Bash") and not catches(rules, command), command


def test_4_the_rules_for_powershell_hold_its_quotes(tmp_path):
    rules = [rule.replace("PowerShell(", "Bash(", 1) for rule in held(tmp_path, OllamaAdapter(), MODE_AUTHOR, *RULES)
             if rule.startswith("PowerShell(")]
    for command in ('git diff "-O" x', "git diff -p'O' x", "git diff -p\u201cO\u201d x", "git diff \u2018-O\u2019 x", "git diff --no\u201d-index\u201d a b",
                    'git diff --no"-index" a b', "git log --ext'-diff'", "git difft'ool'", "git ls-files -o'X' x"):
        assert catches(rules, command), command
    for command in STILL_READS:
        assert not catches(rules, command), command


@pytest.mark.parametrize("engine, mode", [(OllamaAdapter(), MODE_AUTHOR), (ClaudeAdapter(), MODE_MAESTRO)])
def test_4_the_rules_do_not_grow_without_notice(tmp_path, engine, mode):
    from orq.core.scheduler import AUTHOR_GIT_TOOLS

    rules = held(tmp_path, engine, mode, *(AUTHOR_GIT_TOOLS if mode == MODE_AUTHOR else ["Read"]))
    assert len(rules) == len(set(rules)) < 1_100
    assert not any("\t" in rule for rule in rules if "git branch" not in rule)     # Claude Code reads a tab in a rule as a space


def test_4_a_rule_of_the_profile_that_names_one_still_lets_it(tmp_path):
    for rule, command in (("Bash(git difftool*)", "git difftool -y"), ("Bash(git diff -O*)", "git diff -O orden"),
                          ("Bash(git grep -f*)", "git grep -f patrones")):
        assert passes(tmp_path, OllamaAdapter(), MODE_AUTHOR, command, "Bash(git diff*)", "Bash(git grep*)", rule), rule


# -- 5. what only reads and was refused where nobody answers ---------------------------------------------------------

@pytest.mark.parametrize("engine, mode", [(OllamaAdapter(), MODE_AUTHOR), (OllamaAdapter(), MODE_MAESTRO), (ClaudeAdapter(), MODE_MAESTRO)])
def test_5_what_only_reads_runs_where_nobody_answers(tmp_path, engine, mode):
    def runs(command):
        return passes(tmp_path, engine, mode, command, *RULES)
    for command in ("git grep -n TODO", "git grep -n TODO src", "git grep TODO", "git branch --merged main", "git branch --no-merged main",
                    "git branch --merged HEAD"):
        assert runs(command), command
    rules = held(tmp_path, engine, mode, *RULES)
    assert not any(lanzamiento.covers(rule, "git grep -n TODO") for rule in rules)          # nor compared without case
    for command in ("git grep -O x", "git grep -nO x", "git grep -Ocalc TODO", "git grep -n1Ocalc x", "git grep -n\"O\"calc x", "git grep -n'iO' x",
                    "git grep '-O' x", "git grep -n\\Ocalc x", "git grep\t-O x", "git grep --op x", "git grep $x TODO", "git grep -n TODO > x",
                    "git branch --merged main -D main", "git branch --merged main nueva", "git branch --merged mainx", "git branch --merged $x",
                    "git branch --merged -D main"):
        assert not runs(command), command


def test_5_the_reader_and_the_automatic_mode_of_agy_let_it_by(tmp_path):
    for command in ("git grep -n TODO", "git branch --merged main"):
        assert agy_hook.reads_only(command, tmp_path) and not P.reading_that_writes(RULES, command, "PowerShell")
