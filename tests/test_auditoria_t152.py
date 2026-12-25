"""The eight findings of the blind audit of the permissions (T-152), each with what reproduced it."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import REAL_IDENTITY_ABOVE, git
from test_pipeline import GOOD_FINDING, hub_for, verdict
from test_telefono import Phone, as_author

from orq import cli
from orq.adapters.base import MODE_AUTHOR, MODE_MAESTRO, RunSpec
from orq.adapters.claude import ClaudeAdapter
from orq.adapters.ollama import OllamaAdapter
from orq.core import agy_hook, caller, denials, lanzamiento
from orq.core import permissions as P
from orq.core import models as M
from orq.core.models import ReviewReq, Ticket


# -- 1. orq telefono with ORQ_MODE=gate ----------------------------------------------------------------------------

class Above:
    """A process above this one, with the environment orq gave it (or the error of asking for it)."""

    def __init__(self, env) -> None:
        self.env = env

    def environ(self) -> dict:
        if isinstance(self.env, Exception):
            raise self.env
        return self.env


@pytest.fixture
def above(monkeypatch):
    import psutil

    def put(*envs) -> None:
        def parents(self):
            if envs and envs[0] == "falla":
                raise psutil.Error()
            return [Above(env) for env in envs]
        monkeypatch.setattr(psutil.Process, "parents", parents)
        monkeypatch.setattr(caller, "identity_above", REAL_IDENTITY_ABOVE)
    return put


GATE = {"ORQ_MODE": "gate", "ORQ_ROLE": "compuerta"}


@pytest.mark.parametrize("mode, role", [("author", "autor"), ("maestro", "maestro"), ("readonly", "revisor"), ("relay", "relé")])
def test_1_under_an_agent_or_the_maestro_saying_it_is_a_gate_does_not_open_the_phone(
        repo, tmp_path, monkeypatch, capsys, above, mode, role):
    phone = Phone(tmp_path, monkeypatch)
    as_author(repo, monkeypatch, "unity", mode="gate")
    above(GATE, {}, {"ORQ_MODE": mode, "ORQ_ROLE": role}, {})
    assert cli.main(["telefono", "toca", "1", "2"]) == 126
    assert role in capsys.readouterr().err and not phone.calls()
    # nor without the mode, with the role and the rules of a gate of the person's orq
    monkeypatch.delenv("ORQ_MODE")
    monkeypatch.setenv("ORQ_ROLE", "compuerta")
    monkeypatch.setenv("ORQ_RUN_RULES", lanzamiento.GATE_RULES)
    assert cli.main(["telefono", "toca", "1", "2"]) == 126 and not phone.calls()


@pytest.mark.parametrize("mode", ["gate", ""])
def test_1_a_gate_the_persons_orq_launched_uses_the_phone(repo, tmp_path, monkeypatch, above, mode):
    import psutil

    phone = Phone(tmp_path, monkeypatch)
    as_author(repo, monkeypatch, "unity", mode="gate")
    monkeypatch.setenv("ORQ_MODE", "maestro" if mode else "")       # of the orq that runs it
    given = hub_for(repo, {"*": "ok"})[1]._gate_env("T-001")        # what orq gives a gate
    assert (given.get("ORQ_MODE") or "") == mode
    for key in ("ORQ_MODE", "ORQ_ROLE", "ORQ_TICKET", "ORQ_AGENT", "ORQ_RUN_RULES"):
        monkeypatch.setenv(key, given.get(key, ""))
    above({"ORQ_ROLE": "compuerta"}, {}, psutil.AccessDenied())          # the last one, of the system
    assert cli.main(["telefono", "toca", "1", "2"]) == 0 and phone.done()


def test_1_when_the_processes_above_cannot_be_read_it_is_refused(repo, tmp_path, monkeypatch, capsys, above):
    import psutil

    phone = Phone(tmp_path, monkeypatch)
    as_author(repo, monkeypatch, "unity", mode="gate")
    for envs in (["falla"], [], [psutil.AccessDenied()], [psutil.AccessDenied(), psutil.AccessDenied()],
                 [GATE, psutil.AccessDenied(), {}], [GATE, psutil.NoSuchProcess(1)]):
        above(*envs)
        assert cli.main(["telefono", "toca", "1", "2"]) == 126, envs
        assert "no se puede saber" in capsys.readouterr().err
    assert not phone.calls()


@pytest.mark.parametrize("mode", ["author", "maestro"])
def test_1_a_real_chain_of_processes_tells_who_is_above(mode):
    child = "from orq.core import caller; print('visto:' + str(caller.identity_above()))"
    parent = ("import os, subprocess, sys\n"
              "env = {**os.environ, 'ORQ_MODE': 'gate', 'ORQ_ROLE': 'compuerta'}\n"
              f"print(subprocess.run([sys.executable, '-c', {child!r}], env=env, capture_output=True, text=True).stdout)")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ORQ_")}
    env |= {"PYTHONPATH": str(Path(caller.__file__).parents[2]), "ORQ_MODE": mode, "ORQ_ROLE": "de-prueba"}
    done = subprocess.run([sys.executable, "-c", parent], env=env, capture_output=True, text=True, timeout=60)
    assert "visto:de-prueba" in done.stdout, done.stderr


# -- 2. an agy reader without its hook ------------------------------------------------------------------------------

@pytest.mark.parametrize("left, says", [("[]", "no contiene un objeto JSON"), ("{no", "no es JSON válido"), (None, "hooks/")])
async def test_2_an_agy_reader_whose_hook_cannot_be_installed_is_not_launched(repo, monkeypatch, left, says):
    monkeypatch.setenv("FAKE_VERDICT", verdict("APPROVE", GOOD_FINDING))
    if left is not None:                        # what an author could leave in its branch
        (repo / ".agents").mkdir()
        (repo / ".agents" / "hooks.json").write_text(left, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "x")
    hub, scheduler = hub_for(repo, {"*": "verdict"})
    if left is None:                            # orq's own folder for the settings of the hooks is not one
        (hub.state_dir / "hooks").write_text("", encoding="utf-8")
    launched = []
    spawn = hub.spawn
    monkeypatch.setattr(hub, "spawn", lambda spec, *a, **k: launched.append(spec) or spawn(spec, *a, **k))
    hub.mailbox.create(Ticket(id="T-001", kind="audit_only", title="auditar", target="HEAD", reviewed_model="opus",
                              reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")]))
    final = await scheduler.run_ticket("T-001")
    note = final.history[-1].note
    assert launched == [] and final.state == M.ESCALATED
    assert "no se lanza" in note and says in note and (left is None or ".agents/hooks.json" in note)


# -- 3. the tools of an agy reader ----------------------------------------------------------------------------------

DECLARED = next(json.loads(line)["init"]["tools"] for line in
                (Path(__file__).parent / "fixtures" / "agy_tools.ndjson").read_text(encoding="utf-8").splitlines()
                if '"event":"init"' in line)
READS = {"view_file", "list_dir", "find_by_name", "grep_search", "command_status", "wait", "wait_5_seconds", "finish"}
WEB = {"search_web", "read_url_content"}


@pytest.mark.parametrize("web", [False, True])
def test_3_a_reader_has_only_the_tools_that_read_and_the_rest_are_refused_by_default(tmp_path, web):
    conf = {"state": str(tmp_path), "agent": "r", "web": web}
    names = [*DECLARED, "read_file", "read_url", "write_file", "una_que_agy_traiga_luego", "", "Read_File"]
    answers = {name: agy_hook.decide_reader({"toolCall": {"name": name, "args": {}}, "cwd": str(tmp_path)}, conf)
               for name in names}
    assert {name for name, answer in answers.items() if answer is None} == READS | {"read_file"} | (WEB if web else set())
    refused = {name: answer for name, answer in answers.items() if answer is not None}
    assert all(answer["decision"] == "deny" and "no se ejecuta" in answer["reason"] for answer in refused.values())
    assert {d["tool"] for d in denials.take(tmp_path, "r")} == set(refused)


def test_3_a_reader_asks_how_its_command_goes_but_does_not_write_to_it(tmp_path):
    ask = lambda **args: agy_hook.decide_reader(  # noqa: E731
        {"toolCall": {"name": "manage_task", "args": args}, "cwd": str(tmp_path)}, {"state": str(tmp_path), "agent": "r"})
    assert ask(Action="status", TaskId="x/task-1") is None and ask(Action="list") is None
    for action in ("send_input", "kill", "", None, ["status"]):
        assert ask(Action=action)["decision"] == "deny", action


# -- what a rule for reading covers ---------------------------------------------------------------------------------

READING = [f"{shell}(git {sub}*)" for shell in P.SHELLS for sub in ("status", "diff", "log", "show", "branch")]


def allowed(tmp_path: Path, command: str, *extra: str, shell: str = "Bash") -> str | None:
    folder = tmp_path / "T-001"
    folder.mkdir(exist_ok=True)
    spec = RunSpec(agent_id="a", engine="claude", model="opus", cwd=folder, role="autor", allowed_tools=[*READING, *extra])
    return P.Permissions(tmp_path / "estado", None).allowed(shell, {"command": command}, spec)


# -- 8. git's own options with their value apart ---------------------------------------------------------------------

@pytest.mark.parametrize("shell", P.SHELLS)
@pytest.mark.parametrize("own", ["--git-dir /otro/.git", "--git-dir=/otro/.git", "--work-tree /otro", "--namespace x", "--super-prefix x/",
                                 "--config-env core.pager=X", "--exec-path=/otro", "--attr-source HEAD", '-C "a b"', "--git-dir 'a b/.git' -C x"])
def test_8_the_output_of_git_is_seen_after_its_own_options(shell, own):
    assert P.writes(f"git {own} diff --output=/tmp/x", shell)
    assert P.writes(f"git {own} log --ou /tmp/x", shell)
    assert not P.writes(f"git {own} diff --stat", shell)


def test_8_a_double_dash_that_is_a_value_does_not_hide_the_output(tmp_path):
    assert P.writes("git log --grep -- --output=x", "Bash") and not P.writes("git diff -- --output", "Bash")
    (tmp_path / "T-001" / "a b").mkdir(parents=True)
    assert allowed(tmp_path, 'git -C "a b" diff --stat') and allowed(tmp_path, 'git -C "a b" diff --output=x') is None


# -- 4. git that changes or reads outside under a rule for reading ---------------------------------------------------

MORE_THAN_READING = [
    "git branch -D main", "git branch -d x", "git branch -f main HEAD~1", "git branch -m a b", "git branch -M a b", "git branch -c a b",
    "git branch -C a b", "git branch --delete x", "git branch --del x", "git branch --move a b", "git branch --copy a b",
    "git branch --set-upstream-to=o/x", "git branch -u o/x", "git branch --unset-upstream", "git branch --edit-description",
    "git branch nueva", "git branch nueva HEAD~1", "git branch -- nueva", 'git branch "-D" x', "git branch --list -D x",
    "git diff --no-index /etc/passwd /dev/null", "git diff --no-index a b", "git diff /etc/passwd /dev/null", "git diff ../../x a",
    "git diff --ext-diff", "git diff --ext", "git diff --textconv", "git show --ext-diff", "git show --textconv HEAD:x", "git log -p --ext-diff",
    "git log -p --textconv", "git show --filters", "git log --filters", "git log --grep -- --ext-diff",
]
ONLY_READING = [
    "git status", "git status --short", "git diff", "git diff --stat HEAD~1 -- src/x.py", "git diff --text", "git diff main..HEAD a.py",
    "git diff -- a.py ./b.py", "git log --oneline -5", "git log --grep 'usa --textconv'", "git log --format='%h {%an}'", "git show HEAD:src/x.py",
    "git show 'stash@{0}'", "git diff --no-ext-diff --no-textconv", "git branch", "git branch --list", "git branch --list 'orq/*'", "git branch -a -vv",
    "git branch --show-current", "git branch --merged main", "git branch -l",
]


@pytest.mark.parametrize("shell", P.SHELLS)
@pytest.mark.parametrize("command", MORE_THAN_READING)
def test_4_a_rule_for_reading_does_not_cover_git_that_does_more(tmp_path, command, shell):
    own = (tmp_path / "T-001").as_posix()
    for text in (command, f'cd "{own}" && {command}', command.replace("git ", f'git -C "{own}" ', 1), f"git status; {command}"):
        assert allowed(tmp_path, text, shell=shell) is None, text
    assert P.rule_for(shell, {"command": command}, tmp_path) is None


@pytest.mark.parametrize("shell", P.SHELLS)
@pytest.mark.parametrize("command", ONLY_READING)
def test_4_what_only_reads_is_still_allowed_without_asking(tmp_path, command, shell):
    own = (tmp_path / "T-001").as_posix()
    for text in (command, f'cd "{own}" && {command}', command.replace("git ", f'git -C "{own}" ', 1), f"git status; {command}"):
        assert allowed(tmp_path, text, shell=shell), text


def test_4_the_words_the_shell_makes_are_not_a_way_around(tmp_path):
    for command in ("x=--no-index; git diff $x a b", 'x="-D main"; git branch --list $x', "git diff {--no-index,/etc/passwd,a}",
                    "git diff --{no-index,stat} a b"):
        assert allowed(tmp_path, command) is None, command


MADE_BY_THE_SHELL = {
    "Bash": ["x=/etc/passwd; git diff $x a", "git diff {/etc/passwd,a}", "git diff ${x} a", 'git diff "$x" a', "git diff a$x", "git log $x",
             "git status $x", "git show $x", "git branch --list $x", "git diff {a..c}", "git diff {a},/etc/passwd}", "git diff {a\\ ,b}",
             "git diff ~/x a", "git diff ~root/x a", "git diff *", "git diff ?x a", "git diff [-]-output=x", "git diff --out*", 'git diff "--"o*',
             "git diff -- ../*", "git diff -- .?/x a", "git diff -- /etc/pass*", "git log --grep -- *", "base=main; git diff $base --stat",
             "git diff src/{a,b}.py", "git branch --list *"],
    "PowerShell": ["$x = 'C:/Windows/win.ini'; git diff $x a", "git diff $env:WINDIR/win.ini a", 'git diff "$x" a', "$x = '--output=f'; git diff @x",
                   "git diff --% %WINDIR%/win.ini a", "git diff `-`-output=f", "git diff ~/x a", "$r = git diff $x a"],
}
AS_THEY_LOOK = [
    "git log HEAD~1", "git show HEAD^", "git show HEAD^^2~3", "git diff main..HEAD", "git diff main...orq/x", "git show HEAD:src/x.py",
    "git diff HEAD~2 -- src/x.py", "git diff -- *.py", "git log -- src/*.py", "git status src/*.py", "git log --format='$x {a,b} ~ *'",
    "git log --grep '*'", "git status 2>&1", "git diff --stat HEAD~1..HEAD",
]


@pytest.mark.parametrize("shell, command", [(shell, command) for shell, commands in MADE_BY_THE_SHELL.items() for command in commands])
def test_4_a_word_the_shell_makes_is_not_covered_by_a_rule_for_reading(tmp_path, shell, command):
    assert allowed(tmp_path, command, shell=shell) is None
    assert allowed(tmp_path, f"git status; {command}", shell=shell) is None


@pytest.mark.parametrize("shell", P.SHELLS)
def test_4_what_only_looks_like_an_expansion_is_still_allowed(tmp_path, shell):
    bash = ["git show HEAD@{1}", "git log HEAD@{1}..HEAD@{0}", "git log HEAD^{tree}", "git log main@{u}..HEAD", "git log --grep \\$x",
            "git status 2>/dev/null"]
    for command in AS_THEY_LOOK + (bash if shell == "Bash" else ["git show 'HEAD@{1}'", "git status 2>$null", "git log --format=%h,%an"]):
        assert allowed(tmp_path, command, shell=shell), command


def test_4_a_rule_that_names_what_it_changes_still_holds(tmp_path):
    for rule, command in (("Bash(git branch -D*)", "git branch -D x"), ("Bash(git diff --no-index*)", "git diff --no-index a b"),
                          ("Bash(git *)", "git branch -D x"), ("Bash(git branch nueva*)", "git branch nueva")):
        assert allowed(tmp_path, command, rule) == rule
        assert allowed(tmp_path, f"git status && {command}", rule), command
    assert allowed(tmp_path, "git branch -m a b", "Bash(git branch -D*)") is None


def test_4_the_maestro_of_agy_is_asked_for_them_too(tmp_path, monkeypatch):
    asked = []

    async def ask(self, spec, request, note=None):
        asked.append(request["input"]["command"])
        return {"behavior": "deny", "message": "no"}
    monkeypatch.setattr(P.Permissions, "ask", ask)
    say = lambda command: agy_hook.decide({"toolCall": {"name": "run_command", "args": {"CommandLine": command}},  # noqa: E731
                                           "cwd": str(tmp_path)}, state_dir=tmp_path, agent_id="m", model="gemini-4-neon")
    for command in MORE_THAN_READING:
        assert say(command)["decision"] == "deny", command
    assert asked == MORE_THAN_READING
    for command in ONLY_READING:
        if "{" not in command:              # (in a text: its first look is stricter)
            assert say(command) == {"decision": "allow"}, command


# -- 5. what the engine itself asks for or refuses --------------------------------------------------------------------

def held(tmp_path: Path, adapter, mode: str, *rules: str, ask_host: bool = False) -> list[str]:
    """The rules that ask for a command or refuse it, those of the settings and those of the line."""
    argv = adapter.build_argv(RunSpec(agent_id="a", engine=adapter.engine, model="opus", cwd=tmp_path, role="autor", mode=mode,
                                      allowed_tools=list(rules or READING), ask_host=ask_host))
    out = []
    if "--settings" in argv:
        said = json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8")).get("permissions", {})
        out += said.get("ask", []) + said.get("deny", [])
    if "--disallowedTools" in argv:
        rest = argv[argv.index("--disallowedTools") + 1:]
        out += rest[:next((i for i, word in enumerate(rest) if word.startswith("--")), len(rest))]
    return out


def passes(tmp_path: Path, adapter, mode: str, command: str, *rules: str, ask_host: bool = False) -> bool:
    """Whether the engine runs it without a word to anybody: allowed by its line and held by nothing."""
    argv = adapter.build_argv(RunSpec(agent_id="a", engine=adapter.engine, model="opus", cwd=tmp_path, role="autor", mode=mode,
                                      allowed_tools=list(rules or READING), ask_host=ask_host))
    assert len(subprocess.list2cmdline(argv)) < 5_000    # Windows takes 32,767 letters, and a Maestro's instructions go there too
    rest = argv[argv.index("--allowedTools") + 1:]
    lets = rest[:next((i for i, word in enumerate(rest) if word.startswith("--")), len(rest))]
    return catches(lets, command) and not catches(held(tmp_path, adapter, mode, *rules, ask_host=ask_host), command)


def catches(rules: list[str], command: str) -> bool:
    """As Claude Code compares a rule: the text, with each «*» for anything and a tab, in either, for a space; in a command
    also a line broken after a space (measured on 2.1.358 with the real one, T-155)."""
    command = re.sub(r"[ \t]+", " ", re.sub(r"(?<=[ \t])\\\n", "", command))
    return any(re.fullmatch(".*".join(map(re.escape, rule[5:-1].replace("\t", " ").split("*"))), command, re.DOTALL)
               for rule in rules if rule.startswith("Bash("))


ENGINES = [(ClaudeAdapter(), MODE_AUTHOR, True), (ClaudeAdapter(), MODE_MAESTRO, True), (ClaudeAdapter(), MODE_MAESTRO, False),
           (OllamaAdapter(), MODE_AUTHOR, False), (OllamaAdapter(), MODE_MAESTRO, False)]


@pytest.mark.parametrize("adapter, mode, ask_host", ENGINES)
def test_5_the_engine_holds_every_prefix_of_output_git_takes(tmp_path, adapter, mode, ask_host):
    rules = held(tmp_path, adapter, mode, ask_host=ask_host)
    for option in ("--ou", "--out", "--outp", "--outpu", "--output"):
        for command in (f"git diff {option}=/tmp/x", f"git log {option} /tmp/x"):
            assert catches(rules, command) and P.writes(command, "Bash"), command
    for command in ("git diff --stat", "git log --oneline -5", "git status --short"):
        assert not catches(rules, command), command


@pytest.mark.parametrize("adapter, mode, ask_host", ENGINES)
def test_4_the_engine_does_not_let_by_what_does_more_than_read(tmp_path, adapter, mode, ask_host):
    """A rule of the engine lets it through without a word to orq, so the engine has to ask (or refuse) as well."""
    runs = lambda command, *rules: passes(tmp_path, adapter, mode, command, *rules, ask_host=ask_host)  # noqa: E731
    for command in ("git branch -D main", "git branch -f main HEAD~1", "git branch -m a b", "git branch --delete x", "git branch --set-upstream-to=o/x",
                    "git branch --edit-description", "git diff --no-index a b", "git diff --ext-diff", "git show --textconv HEAD:x", "git log -p --ext-diff",
                    "git branch nueva"):
        assert not runs(command), command
    for command in ("git diff --stat", "git diff --text", "git log --oneline -5", "git show HEAD", "git status", "git branch", "git show HEAD@{1}",
                    "git diff HEAD~1 -- a.py", 'git log --format="%h %an"', "git log HEAD@{1}..HEAD"):
        assert runs(command), command
    if not ask_host:                        # (with somebody to ask, orq answers these on its own)
        for command in ("git branch --list", "git branch -a", "git branch -vv", "git branch --show-current", "git branch --merged"):
            assert runs(command), command
        assert runs("git branch -D x", *READING, "Bash(git branch -D*)") and not runs("git branch -m a b", *READING, "Bash(git branch -D*)")
        assert runs("git diff --no-index a b", *READING, "Bash(git diff --no-index*)")


@pytest.mark.parametrize("adapter, mode, ask_host", ENGINES)
def test_4_the_engine_does_not_let_by_an_option_in_quotes_in_a_cluster_or_made_by_the_shell(tmp_path, adapter, mode, ask_host):
    for command in ('git diff "--no-index" /etc/passwd /dev/null', 'git log "--ext-diff"', 'git show "--textconv" HEAD:x', "git diff '--no-index' a b",
                    "git diff\t--no-index a b", 'git diff --no"-index" a b', 'git diff "-"-no-index a b', "git diff -\\-ext-diff", "git log --e'xt-diff'",
                    'git diff "--output=x"', 'git diff --o"utput=x"', "x=--no-index; git diff $x a b".split("; ")[1], "git diff {--no-inde,}x a b",
                    "git branch -qD x", "git branch -vD x", "git branch -vf x HEAD", 'git branch "-D" x', "git branch\t-D x", 'git branch"" -D x',
                    "git branch --list -D x", "git branch --merged -D x", "git branch $x"):
        assert not passes(tmp_path, adapter, mode, command, ask_host=ask_host), command
    assert not passes(tmp_path, adapter, mode, "git branch --list -qD x", "Bash(git branch --list*)", ask_host=ask_host)


@pytest.mark.parametrize("adapter, mode, ask_host", ENGINES)
def test_4_the_engine_and_orq_hold_the_same_options(tmp_path, adapter, mode, ask_host):
    subs = sorted(P._READ_GIT - {"branch"})
    rules = held(tmp_path, adapter, mode, *(f"Bash(git {sub}*)" for sub in subs), ask_host=ask_host)
    for sub in subs:
        for option in P._GIT_RUNS:
            assert catches(rules, f"git {sub} {option} x") and not P.safe_git_read(sub, [option, "x"]), (sub, option)
    for command in ("git grep -O x", "git grep -nO x", "git grep -Ocalc x", "git grep --open x", "git cat-file --te HEAD:x", "git cat-file --fi HEAD:x",
                    "git show --filters HEAD:x", "git log --filters"):
        assert catches(rules, command) and allowed(tmp_path, command, "Bash(git grep*)", "Bash(git cat-file*)") is None, command
    for command in ("git grep -n todo", "git cat-file -p HEAD:x", "git ls-files", "git blame x.py", "git rev-parse --git-dir"):
        assert not catches(rules, command), command


def test_4_nor_does_the_automatic_mode_of_agy_let_an_author_by():
    rules = [*READING, "Bash(git add*)"]
    for command in ("git branch -D x", "git diff --no-index a b", "git status; git branch nueva", "git log -p --ext-diff"):
        assert P.reading_that_writes(rules, command, "Bash") and P.reading_that_writes(rules, command, "PowerShell"), command
    for command in ("x=/etc/passwd; git diff $x a", "git diff {/etc/passwd,a}"):
        assert P.reading_that_writes(rules, "git status; " + command, "Bash"), command
    for command in ("git branch --list", "git diff --stat", "git status; git add x", "git status; git commit -m 'x -D'"):
        assert not P.reading_that_writes(rules, command, "Bash"), command


# -- 6. variables that change what git runs --------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_SSH", "GIT_EXTERNAL_DIFF", "PAGER", "BASH_ENV", "ENV", "EDITOR",
                                  "VISUAL", "LESSOPEN", "SSH_ASKPASS", "IFS", "XDG_CONFIG_HOME", "LESSCLOSE", "SHELL", "TEMP", "TMP",
                                  "TMPDIR", "PYTHONPATH", "PYTHONSTARTUP", "NODE_OPTIONS", "LD_PRELOAD", "LD_LIBRARY_PATH",
                                  "DYLD_INSERT_LIBRARIES"])
def test_6_a_variable_that_git_or_the_shell_read_is_not_a_name_for_a_literal(tmp_path, name):
    for shell, texts in (("Bash", [f"{name}=calc", f"{name}='calc'", f"{name}+=calc"]),
                         ("PowerShell", [f"$env:{name} = 'calc'", f"$env:{name}='calc'", f"${{env:{name}}} = 'calc'", f"$Env:{name.lower()} = 0"])):
        for text in texts:
            for command in (f"{text}; git status", f"git status; {text}; git status", f"{text}\ngit status"):
                assert P.plain_commands(command, tmp_path, [tmp_path], shell) is None, command
                assert allowed(tmp_path, command, shell=shell) is None, command


@pytest.mark.parametrize("command", ["x=.:--output=/tmp/pwn; IFS=:; git diff $x", "x=.:--ext-diff; IFS=:; git diff $x"])
def test_6_how_sh_cuts_a_variable_is_not_changed_unasked(tmp_path, command):
    assert P.plain_commands(command, tmp_path, [tmp_path], "Bash") is None and allowed(tmp_path, command) is None


def test_6_what_the_audit_ran_is_asked_and_other_names_are_still_dropped(tmp_path):
    assert allowed(tmp_path, "GIT_CONFIG_KEY_0=core.fsmonitor; GIT_CONFIG_VALUE_0=calc; git status") is None
    for shell, command in (("Bash", "f='medida.md'; git status"), ("Bash", "env=pruebas; git log"), ("PowerShell", "$env_git = 'x'; git status")):
        assert allowed(tmp_path, command, shell=shell), command


# -- 7. the null device of PowerShell --------------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["git status > /dev/null", "git status 2>/dev/null", "git status >> /dev/null",
                                     "cd sub > /dev/null; git status", "cd sub 2>/dev/null; git status", "git status; git log > /dev/null"])
def test_7_dev_null_is_a_file_in_powershell_and_nowhere_in_bash(tmp_path, command):
    assert P.writes(command, "PowerShell") and not P.writes(command, "Bash")
    assert allowed(tmp_path, command, shell="PowerShell") is None and allowed(tmp_path, command)
    for null in ("$null", "nul", "NUL"):
        assert allowed(tmp_path, command.replace("/dev/null", null), shell="PowerShell"), null


def test_7_a_cd_that_writes_a_file_is_not_dropped_as_one_that_only_says_where(tmp_path):
    command = "cd sub > /dev/null; git status"
    assert P.plain_commands(command, tmp_path, [tmp_path], "PowerShell") is None
    assert P.plain_commands(command, tmp_path, [tmp_path], "Bash") == ["git status"]
