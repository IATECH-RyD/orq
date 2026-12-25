"""Locks taken by launch: ``orq lock run``, ``[locks] per_launch`` and how the command inside is judged
(core/lanzamiento.py), and what an agent leaves taken when its turn ends."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import fake_argv
from test_cerrojos import SRC, _run, _spec, ask, no_real_unity, others, until  # noqa: F401  (two are fixtures)
from test_integrate import _approved, _deliver, _script

from orq import cli
from orq.adapters.base import MODE_MAESTRO, RunSpec
from orq.adapters.claude import AGENT_DENIED, ClaudeAdapter
from orq.adapters.ollama import OllamaAdapter
from orq.config import load_profile
from orq.core import agy_hook, context, lanzamiento, locks, maestro_permits, models as M, permissions as P, salud
from orq.core.hub import Hub
from orq.core.mailbox import DecisionStore
from orq.core.models import AgentReq, Ticket
from orq.core.runner import AgentRun
from orq.core.scheduler import Scheduler
from orq.ordenes import remoto

#: the rules of an agent that may run Python, as orq gives them to its process
MAY_PYTHON = json.dumps({"deny": [], "allow": [f"Bash({sys.executable})", f"Bash({sys.executable}*)"]})
#: `orq` in a process of its own, which does not look at the Unity open in the computer either
ORQ = ("import sys; from orq.cli import main; from orq.core import locks; locks._outside_holder = lambda name: None; "
       "sys.exit(main(sys.argv[1:]))")
PER_LAUNCH = "[project]\nname = 'juego'\n[locks]\nper_launch = ['Unity']\n"


def run(repo: Path, code: str, *options: str, **env: str) -> subprocess.Popen:
    """`orq lock run --name unity <options> -- python -c <code>` in a process of its own."""
    return subprocess.Popen(
        [sys.executable, "-c", ORQ, "lock", "run",
         "--name", "unity", "-C", str(repo), *options, "--", sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": SRC, "PYTHONIOENCODING": "utf-8", **env}, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, encoding="utf-8")


# -- orq lock run --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("code", [0, 7, 2])
def test_the_command_runs_with_the_lock_and_its_code_and_streams_come_back(repo, code):
    look = ("import json, os, sys; h = json.load(open(os.path.join(os.environ['ORQ_HOME'], 'locks.json'), "
            "encoding='utf-8'))['holds']; print(list(h), sys.argv[1:]); sys.exit(%d)" % code)
    proc = subprocess.run(
        [sys.executable, "-c", ORQ, "lock", "run",
         "--name", "unity", "--name", "adb", "-C", str(repo), "--", sys.executable, "-c", look, "--name", "a b", "--", "%X% $x"],
        env={**os.environ, "PYTHONPATH": SRC}, capture_output=True, encoding="utf-8")
    assert proc.returncode == code, proc.stderr
    assert proc.stdout.strip() == "['unity', 'adb'] ['--name', 'a b', '--', '%X% $x']"      # as it was written, no shell
    assert locks.holder_of("unity") is None and locks.holder_of("adb") is None


def test_two_at_once_go_one_after_the_other_in_the_order_of_the_queue(repo, tmp_path):
    """Also of the same ticket: each is a holder of its own."""
    log = tmp_path / "orden.txt"
    code = (f"import sys, time; f = open({str(log)!r}, 'a'); f.write('{{0}}+'); f.flush(); time.sleep(0.6); "
            f"f.write('{{0}}- '); f.close()")
    agent = {"ORQ_MODE": "author", "ORQ_ROLE": "autor", "ORQ_TICKET": "T-001", "ORQ_AGENT": "a", "ORQ_LOCK_PROJECT": "juego",
             "ORQ_RUN_RULES": MAY_PYTHON}
    assert locks.reserve("unity", "ci")[0]
    # every wait is for what has to happen; the deadline only keeps a broken run from hanging
    hang = 300
    started, queued = [], []

    def all_queued() -> bool:
        queued[:] = locks.waits()      # what was seen is what is checked: a later read may fail while one of them writes
        return len(queued) == len(started)

    try:
        for n in "abc":                 # one behind the other, while someone else has it
            proc = run(repo, code.replace("{0}", n), **agent)
            started.append(proc)
            until(lambda: all_queued() or proc.poll() is not None, hang)
            assert proc.poll() is None, proc.stderr.read()
        assert [w.entry.clase for w in queued] == [locks.AGENT] * 3 and not log.exists()
        until(lambda: locks.release_all(["unity"], "ci") == [], hang)
        assert [p.wait(hang) for p in started] == [0, 0, 0]
    finally:
        for proc in started:
            proc.kill()
    assert log.read_text().split() == ["a+a-", "b+b-", "c+c-"]
    assert locks.holder_of("unity") is None and locks.waits() == []


def test_killing_it_leaves_the_lock_free(repo):
    proc = run(repo, "import time; time.sleep(8)")
    until(lambda: locks.holder_of("unity") is not None)
    assert locks.holder_of("unity").pid is not None and not locks.can_take("unity", "otro")[0]
    proc.kill()
    proc.wait()
    assert locks.holder_of("unity") is None and locks.can_take("unity", "otro")[0]


def test_without_the_lock_in_time_it_ends_with_2_and_runs_nothing(repo, tmp_path, capsys):
    mark = tmp_path / "corrio"
    locks.reserve("unity", "ci")
    order = [sys.executable, "-c", f"open({str(mark)!r}, 'w')"]
    assert cli.main(["lock", "run", "--name", "unity", "--timeout-min", "0", "-C", str(repo), "--", *order]) == 2
    assert "tomado por ci" in capsys.readouterr().err and not mark.exists() and locks.waits() == []
    assert locks.holder_of("unity").holder == "ci"


def test_a_command_that_does_not_exist_or_is_missing_takes_nothing(repo, capsys):
    assert cli.main(["lock", "run", "--name", "unity", "-C", str(repo), "--", "no-existe-esta-orden"]) == 127
    assert cli.main(["lock", "run", "--name", "unity", "-C", str(repo)]) == 2
    assert cli.main(["lock", "run", "-C", str(repo), "--", sys.executable]) == 2
    assert not locks.locks_file().exists()


def test_a_bare_name_is_never_a_program_of_the_current_folder(tmp_path, monkeypatch):
    """An agent that may run `git *` would write a git of its own next to its work."""
    name = "git.bat" if sys.platform == "win32" else "git"
    here, there = tmp_path / "aqui", tmp_path / "path"
    for folder in (here, there):
        folder.mkdir()
        (folder / name).write_text("", encoding="utf-8")
        (folder / name).chmod(0o755)
    monkeypatch.chdir(here)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(there)]))
    assert Path(lanzamiento.find("git")).parent == there
    monkeypatch.setenv("PATH", ".")
    assert lanzamiento.find("git") is None


@pytest.mark.parametrize("ticket, reentrant", [("T-001", True), ("T-002", False)])
def test_what_its_ticket_already_has_is_neither_taken_nor_given_back(repo, monkeypatch, capfd, ticket, reentrant):
    assert locks.ask(["unity"], "orq juego T-001", pid=os.getpid(), project="juego", ticket="T-001").ok
    for key, value in {"ORQ_MODE": "author", "ORQ_ROLE": "autor", "ORQ_TICKET": ticket, "ORQ_LOCK_PROJECT": "juego",
                       "ORQ_RUN_RULES": MAY_PYTHON}.items():
        monkeypatch.setenv(key, value)
    code = cli.main(["lock", "run", "--name", "unity", "--timeout-min", "0", "-C", str(repo), "--", sys.executable, "-c",
                     "print('corre')"])
    assert (code, "corre" in capfd.readouterr().out) == ((0, True) if reentrant else (2, False))
    assert locks.holder_of("unity").holder == "orq juego T-001"


@pytest.mark.parametrize("names, code", [(["unity"], 5), (["unity", "adb"], 2)])
def test_one_inside_another_has_its_lock_and_never_waits_for_one_more(repo, names, code):
    """It would wait with the outer one's taken: two that nest them the other way round, for ever."""
    inner = [sys.executable, "-c", ORQ, "lock", "run",
             *[w for n in names for w in ("--name", n)], "-C", str(repo), "--", sys.executable, "-c", "raise SystemExit(5)"]
    proc = run(repo, f"import subprocess, sys; sys.exit(subprocess.run({inner!r}).returncode)")
    err = proc.communicate(timeout=60)[1]
    assert proc.returncode == code and ("en el de fuera" in err) == (code == 2), err
    assert locks.holder_of("unity") is None and locks.holder_of("adb") is None


def test_a_launch_does_not_wait_behind_one_that_waits_for_its_own_ticket(others):
    """A closing step (its integration has `main`) that asks for unity, behind an old wait for both: for ever."""
    assert locks.ask(["main"], "orq juego T-001", pid=os.getpid(), project="juego", ticket="T-001").ok
    old = time.time() - 50 * 60
    ask("otra integración", locks.CLOSING, "main", "unity", pid=others(), since=old)
    within = locks.inside("juego", "T-001")
    asked = dict(pid=os.getpid(), project="juego", ticket="T-001", clase=locks.CLOSING, run=True)
    assert not locks.ask(["unity"], "orq juego lanzamiento 1 T-001", **asked, join=False).ok
    assert within == {"main"} and locks.ask(["unity"], "orq juego lanzamiento 1 T-001", **asked, within=within).ok


async def test_the_clock_of_the_author_stops_while_its_launch_waits(repo, tmp_path, monkeypatch):
    locks.reserve("unity", "otro")
    wait = run(repo, "pass", ORQ_MODE="author", ORQ_ROLE="autor", ORQ_TICKET="T-001", ORQ_AGENT="autor-1", ORQ_LOCK_PROJECT="juego",
               ORQ_RUN_RULES=MAY_PYTHON)
    try:
        until(lambda: locks.waits())
        turn = await _run(_spec(tmp_path, 1, 60), monkeypatch, 2.5)
        outcome = await asyncio.wait_for(turn.wait(), 20)       # 2.5 s of work in a turn of 1, all of it waiting
        assert outcome.ok and outcome.lock_wait_s >= 2
    finally:
        wait.kill()


# -- [locks] per_launch --------------------------------------------------------------------------------------------

def _hub(repo: Path, text: str = PER_LAUNCH) -> tuple[Hub, Scheduler]:
    (repo / "orq.toml").write_text(text, encoding="utf-8")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "ok"})
    return hub, Scheduler(hub)


def test_the_profile_lists_the_locks_taken_by_launch(repo):
    profile = _hub(repo)[0].profile
    assert profile.locks_per_launch == ["unity"] and [n.lower() for n in profile.locks] == ["unity"]
    assert profile.held_locks(["unity", "phone"]) == ["phone"]
    (repo / "orq.toml").write_text("[locks]\nper_launch = 'unity'\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_profile(repo)


@pytest.mark.parametrize("text, starts", [(PER_LAUNCH, True), ("[project]\nname = 'juego'\nlocks = ['unity']\n", False)])
async def test_a_ticket_starts_while_another_has_a_lock_taken_by_launch(repo, text, starts):
    hub, scheduler = _hub(repo, text)
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar", locks=["unity"],
                              author=AgentReq(engine="claude", model="haiku", role="investigador")))
    locks.reserve("unity", "otro ticket")
    try:
        scheduler.tick()
        assert bool(scheduler.active) == starts
        if starts:
            assert locks.waits() == []
            await asyncio.wait_for(scheduler.active["T-001"], 60)
            assert hub.mailbox.get("T-001").state == M.DONE
            assert not any("unity" in h.note for h in hub.mailbox.get("T-001").history)
        assert locks.holder_of("unity").holder == "otro ticket"
    finally:
        scheduler.leave_queue()
        await hub.stop_all()


async def test_neither_a_round_nor_health_wait_for_a_lock_taken_by_launch(repo):
    hub, scheduler = _hub(repo)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", locks=["unity"], state=M.AUTHORING))
    assert locks.ask(["unity"], "otro", project="otro").ok
    await asyncio.wait_for(scheduler._hold_locks("T-001"), 5)
    hub.mailbox.create(Ticket(id="T-002", kind="implement", title="x", locks=["unity"]))
    later = time.time() + 5 * 3600      # held for hours by another project: nobody here waits for it
    assert salud.session_checks(hub, now=later) == []


async def test_an_integration_takes_a_lock_by_launch_only_in_the_gates_that_declare_it_and_run(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("ORQ_LOCK_POLL", "0.1")
    seen = tmp_path / "vistos.txt"
    probe = _script(tmp_path, "mira.py", (
        "import json, os, sys\n"
        "data = json.load(open(os.path.join(os.environ['ORQ_HOME'], 'locks.json'), encoding='utf-8'))\n"
        "open(sys.argv[1], 'a').write(sys.argv[2] + ':' + ','.join(sorted(data.get('holds') or {})) + chr(10))\n"))
    cmd = lambda name: f"cmd = '{probe} \"{seen.as_posix()}\" {name}'\n"  # noqa: E731
    hub, scheduler = _approved(repo, PER_LAUNCH + (
        f"[gates.cs]\n{cmd('cs')}locks = ['unity']\nwhen = ['**/*.cs']\n[gates.libre]\n{cmd('libre')}"
        f"[gates.abre]\n{cmd('abre')}locks = ['unity']\n[integrate]\ngates = ['cs', 'libre', 'abre']\nlocks = ['main']\n"))
    await _deliver(hub, scheduler)
    ticket = hub.mailbox.get("T-001")
    ticket.locks = ["unity"]
    hub.mailbox.save(ticket)
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    assert scheduler.locks_needed(hub.mailbox.get("T-001")) == ["main"]
    await asyncio.wait_for(scheduler._guard("T-001"), 60)
    assert hub.mailbox.get("T-001").state == M.DONE, hub.mailbox.get("T-001").history[-1].note
    assert seen.read_text(encoding="utf-8").split() == ["libre:main", "abre:main,unity"]
    assert locks.holder_of("unity") is None


def test_the_brief_tells_its_author_to_wrap_each_launch(repo):
    profile = _hub(repo)[0].profile
    brief = lambda *names: context.author_brief(Ticket(id="T-001", title="x", locks=list(names)), profile, "wt", "r")  # noqa: E731
    assert "`orq lock run --name unity -- <orden>`" in brief("unity", "phone")
    assert "//sdcard/" in brief("unity")
    assert "orq lock run" not in brief("phone") and "orq lock run" not in brief()


# -- the command inside is judged as if it were alone --------------------------------------------------------------

def _author(tmp_path: Path, engine: str = "claude", **kw) -> RunSpec:
    return RunSpec(agent_id="a", engine=engine, model="m", cwd=tmp_path, role="autor", ticket_id="T-001", **kw)


@pytest.mark.parametrize("command, inside", [
    ("orq lock run --name unity -- npm test", "npm test"),
    ('orq.exe lock run --name unity --for "las pruebas" -- npm test "a b" --name x', 'npm test "a b" --name x'),
    ("& orq.exe lock run --name=unity -- npm test", "npm test"),
    ("orq lock run --name unity -- orq lock run --name adb -- npm test", "npm test"),
    ("orq lock reserve --by yo --name unity --for 'run -- npm test'", None),
    ("orq ticket note T-001 'usa orq lock run -- npm test'", None),
    ('orq ticket note T-001 "vale $x" -- lock run', None), ("python -m orq.cli status", None),
])
def test_the_wrapper_is_taken_off(tmp_path, command, inside):
    assert P.plain_commands(command, tmp_path, [tmp_path]) == [inside or command]
    assert lanzamiento.is_run(command) == (inside is not None)


@pytest.mark.parametrize("command", [
    "orq lock run --name unity -- rm -rf x", "orq lock run --name unity -- npm test && orq lock run --name unity -- rm x",
    "orq lock run --name unity -- npm test > x.txt", 'orq lock run --name "$x" -- npm test', 'orq "lock" run --name u -- rm x',
    "orq lock run --name unity \\-- rm x", "orq l'oc'k run --name unity -- rm x", "orq lock run --name unity --",
    "orq lock run --name unity -- cd ..",
    # words the shell computes: what `orq` gets is `lock run`
    "orq ('lock') run --name u -- rm -rf x", "orq lock ('run') --name u -- rm -rf x", "orq {lock,run} --name u -- rm x",
    "orq $'lock' run --name u -- rm x", "orq lock,run --name u -- rm x", "orq $l $r --name u -- rm x", "orq @todo -- rm x",
    "orq --% lock run --name u -- rm x", "orq lock run --name u @x cmd /c del y -- npm test", "orq lock run --name u,v -- npm test",
    # spaces, quotes, a path of one's own
    'orq  "lock"  run --name x -- powershell -File x.ps1', "orq  lock run --name x -- rm x", "orq\tlock run --name x -- rm x",
    "./orq lock run --name u -- npm test", '& "C:/mio/orq.exe" lock run --name u -- npm test',
    # the other ways to call it
    "python -m orq.cli lock run --name u -- npm test", "py -3 -m orq lock run --name u -- npm test",
    "python3 -m orq.cli ('lock') run --name u -- npm test", "uv run orq lock run --name u -- npm test",
    "uv run python -m orq.cli lock run --name u -- npm test",
    # more than one command
    "orq lock run --name u -- npm test & rm x", "orq lock run --name u -- npm test\nrm x",
    'orq lock run --name u -- npm test \\" ; rm -rf x ; \\"', 'orq lock run --name u -- npm test ^" ; rm -rf x ; ^"',
    "ORQ_RUN_RULES='{}'; orq lock run --name u -- npm test",
    # where orq keeps its locks and the approvals (T-091)
    *(f"{name}=x; orq lock run --name u -- npm test" for name in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE", "XDG_DATA_HOME")),
    "orq lock run --name u -- npm test <(rm x)", "orq lock run --name u -- npm test $'\\'' ; rm x #'",
])
@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
def test_no_rule_for_orq_covers_what_runs_inside(tmp_path, tool, command):
    rules = P.Permissions(tmp_path, DecisionStore(tmp_path / "decisions"))
    spec = _author(tmp_path, allowed_tools=[f"{tool}({r}*)" for r in ("orq ", "orq lock", "npm test", "orq")])
    assert rules.allowed(tool, {"command": command}, spec) is None
    assert P.rule_for(tool, {"command": command}, tmp_path) is None


def test_a_rule_for_the_command_covers_it_wrapped_and_leaves_no_lasting_one(tmp_path):
    rules = P.Permissions(tmp_path, DecisionStore(tmp_path / "decisions"))
    data = {"command": f'cd "{tmp_path.as_posix()}" && orq lock run --name unity -- npm test --watch'}
    assert rules.allowed("Bash", data, _author(tmp_path, allowed_tools=["Bash(npm test*)"])) == "Bash(npm test*)"
    assert P.rule_for("Bash", data, tmp_path) is None
    git_c = {"command": f'orq lock run --name unity -- git -C "{tmp_path.as_posix()}" status'}
    assert rules.allowed("Bash", git_c, _author(tmp_path, allowed_tools=["Bash(git status*)"])) == "Bash(git status*)"


@pytest.mark.parametrize("engine, command", [
    ("claude", "orq ticket approve T-001"), ("claude", "curl http://x"), ("agy", "git push origin x"), ("agy", "del.exe x"),
    ("agy", "'C:/Program Files/Git/cmd/git.exe' push origin x"), ("agy", "git 'push' origin x"),
    ("agy", '"C:/Program Files/Git/cmd/git.exe" push origin "$x"'),
])
async def test_a_denied_command_is_still_denied_inside(tmp_path, monkeypatch, engine, command):
    """Refused at once, as its engine does when it is alone: nobody is asked."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "casa")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text('{"permissions": {"deny": ["Bash(curl:*)"]}}', encoding="utf-8")
    store = DecisionStore(tmp_path / "decisions")
    spec = _author(tmp_path, engine, denied_tools=["Bash(del*)"], allowed_tools=["Bash(orq lock*)", "Bash(curl*)", "Bash(git*)"])
    request = {"tool_name": "Bash", "input": {"command": f"orq lock run --name unity -- {command}"}}
    answer = await asyncio.wait_for(P.Permissions(tmp_path, store).ask(spec, request), 5)
    assert answer["behavior"] == "deny" and "deniega" in answer["message"] and store.pending() == []


def _launch(repo: Path, monkeypatch, command: list[str], agent: str | None = "a", rules: str | None = None,
            mode: str = "author") -> tuple[int, bool]:
    """The exit code of `orq lock run -- <command>` from an agent, and whether it got to run it."""
    ran: list[list[str]] = []
    monkeypatch.setattr(lanzamiento, "find", lambda name: name)
    monkeypatch.setattr(lanzamiento, "execute", lambda program, argv: ran.append(argv) or 0)
    for key, value in {"ORQ_MODE": mode, "ORQ_AGENT": agent, "ORQ_RUN_RULES": rules}.items():
        monkeypatch.setenv(key, value) if value is not None else monkeypatch.delenv(key, raising=False)
    code = cli.main(["lock", "run", "--name", "unity", "-C", str(repo), "--", *command])
    assert locks.holder_of("unity") is None and ran in ([], [command])
    return code, bool(ran)


@pytest.mark.parametrize("engine", ["claude", "agy", "codex", "ollama"])
@pytest.mark.parametrize("command, runs", [
    (["git", "status"], True), (["git", "status", "--short", "a b"], True), (["git", "log"], False), (["rm", "-rf", "x"], False),
    (["git", "push"], False), (["C:/x/git.exe", "push"], False),
    (["C:\\Program Files\\Git\\cmd\\git.exe", "push", "origin"], False), (["orq", "ticket", "approve", "T-001"], False),
    (["C:/x/orq.exe", "ticket", "approve", "T-001"], False), (["git statusx"], False), (["git status/../../malo.exe"], False),
    (["git", "status-x"], False), (["cmd", "/c", "npm", "test"], True), (["cmd", "/c", "npm", "test", "&", "calc"], False),
])
def test_orq_lock_run_itself_runs_only_what_a_rule_allows(repo, tmp_path, monkeypatch, capsys, engine, command, runs):
    """Whatever let it get here (a rule for `orq`, an automatic mode) and however its text was written."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "casa")
    spec = _author(repo, engine, allowed_tools=["Bash(git status*)", "Bash(cmd /c npm test*)", "Bash(git push*)"],
                   denied_tools=["Bash(git push*)"])
    assert _launch(repo, monkeypatch, command, rules=lanzamiento.rules_env(spec)) == ((0, True) if runs else (126, False))
    err = capsys.readouterr().err
    if command[0] == "rm":              # how to ask for it, and the words it got, to ask for those
        assert "orq lock run --name <cerrojo>" in err and '["rm", "-rf", "x"]' in err
    if "push" in command:
        assert "lo deniega" in err


def test_without_rules_or_with_broken_ones_an_agent_runs_nothing_and_the_person_everything(repo, monkeypatch):
    assert _launch(repo, monkeypatch, ["git", "status"]) == (126, False)
    assert _launch(repo, monkeypatch, ["git", "status"], rules="[1") == (126, False)
    assert _launch(repo, monkeypatch, ["git", "status"], rules="[]") == (126, False)
    assert _launch(repo, monkeypatch, ["git", "status"], rules='{"allow": ["Bash(git status*)"]}', mode="maestro") == (0, True)
    monkeypatch.delenv("ORQ_MODE")
    assert _launch(repo, monkeypatch, ["rm", "x"], agent=None, mode=None) == (0, True)
    folder = Path(os.environ["ORQ_HOME"]) / "state" / "juego" / "worktrees" / "T-001"       # its environment cleared
    folder.mkdir(parents=True)
    monkeypatch.chdir(folder)
    assert _launch(repo, monkeypatch, ["rm", "x"], agent=None, mode=None) == (126, False)


def test_a_gate_runs_its_launches(repo, tmp_path, monkeypatch):
    """The command of a gate is the profile's: whoever launched this orq, it is not judged with an agent's rules."""
    hub, scheduler = _hub(repo)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x"))
    monkeypatch.setenv("ORQ_RUN_RULES", "{}")
    rules = scheduler._gate_env("T-001")["ORQ_RUN_RULES"]
    assert _launch(repo, monkeypatch, ["Unity.exe", "-batchmode"], agent=None, rules=rules, mode="gate") == (0, True)


async def _asked(tmp_path: Path, answer: str | None, command: str, tool: str = "Bash", **kw) -> dict:
    """What an agent is told when it asks for a command, with whoever answers saying ``answer``."""
    permissions = P.Permissions(tmp_path / "estado", DecisionStore(tmp_path / "estado" / "decisions"))

    async def wait(decision_id):
        assert answer is not None, "no había que preguntarlo"
        return answer
    permissions._wait = wait
    return await permissions.ask(_author(tmp_path, **kw), {"tool_name": tool, "input": {"command": command}})


async def test_an_approved_launch_runs_once_with_exactly_its_words(repo, tmp_path, monkeypatch):
    text = """orq lock run --name unity -- python 'a b.py' --x="1 2" > salida.txt 2>&1 | tail -5"""
    argv = ["python", "a b.py", "--x=1 2"]
    assert (await _asked(tmp_path, P.ALLOW, text))["behavior"] == "allow"
    assert _launch(repo, monkeypatch, [*argv, "--y"]) == (126, False)
    assert _launch(repo, monkeypatch, argv, agent="otro") == (126, False)
    assert _launch(repo, monkeypatch, argv) == (0, True)
    assert _launch(repo, monkeypatch, argv) == (126, False)
    assert list(lanzamiento.vouchers().iterdir()) == []


@pytest.mark.parametrize("tool, rule, text", [
    ("PowerShell", "cmd /c npm test", "cmd /c npm test '&' calc"), ("Bash", "cmd //c npm test", "cmd //c npm test '&' calc"),
    ("PowerShell", "powershell -Command npm test", "powershell -Command npm test ';' calc"),
])
async def test_what_a_shell_would_read_again_needs_somebody_who_read_it(repo, tmp_path, monkeypatch, tool, rule, text):
    """T-091: a rule covers how it starts, and what it left let `cmd /c npm test & calc` run with nobody seeing it."""
    rules = [f"{tool}({rule}*)"]
    order = f"orq lock run --name unity -- {text}"
    argv = [word.strip("'").replace("//c", "/c") for word in text.split()]
    given = json.dumps({"deny": [], "allow": rules})
    assert (await _asked(tmp_path, P.DENY, order, tool, allowed_tools=rules))["behavior"] == "deny"      # it was asked
    lanzamiento.vouch("a", [argv])                                                                        # by a rule
    assert _launch(repo, monkeypatch, argv, rules=given) == (126, False)
    assert (await _asked(tmp_path, P.ALLOW, order, tool, allowed_tools=rules))["behavior"] == "allow"
    if sys.platform == "win32" or tool == "PowerShell":
        assert _launch(repo, monkeypatch, argv, rules=given) == (0, True)
    assert _launch(repo, monkeypatch, argv, rules=given) == (126, False)
    # without those signs the rule is enough, and so it is for a script and its arguments
    assert (await _asked(tmp_path, None, order.split(" '")[0], tool, allowed_tools=rules))["behavior"] == "allow"
    assert not lanzamiento.reads_again(["powershell.exe", "-NoProfile", "-File", "x.ps1", "a;b"])
    request = {"tool": tool, "input": {"command": order}, "cwd": str(tmp_path), "ticket": "T-001"}
    assert "volvería a leer" in maestro_permits.refusal(request)                                          # nor the Maestro


async def test_an_approval_ends_and_a_refusal_leaves_none(repo, tmp_path, monkeypatch):
    text = "orq lock run --name unity -- python x.py"
    assert (await _asked(tmp_path, P.DENY, text))["behavior"] == "deny"
    assert _launch(repo, monkeypatch, ["python", "x.py"]) == (126, False)
    assert (await _asked(tmp_path, P.ALLOW, text))["behavior"] == "allow"
    now = time.time()
    monkeypatch.setattr(lanzamiento.time, "time", lambda: now + lanzamiento.VOUCH_S + 1)
    assert _launch(repo, monkeypatch, ["python", "x.py"]) == (126, False)


async def test_each_launch_of_a_chain_and_each_one_inside_another_gets_its_approval(repo, tmp_path, monkeypatch):
    inner = "orq lock run --name unity -- python b.py"
    await _asked(tmp_path, P.ALLOW, f"orq lock run --name u -- python a.py && orq lock run --name adb -- {inner}")
    assert _launch(repo, monkeypatch, ["python", "a.py"])[1] and _launch(repo, monkeypatch, inner.split())[1]
    assert _launch(repo, monkeypatch, ["python", "b.py"])[1]


async def test_a_lasting_rule_given_while_it_works_is_enough(repo, tmp_path, monkeypatch):
    """Its process does not know that rule: it was launched before."""
    P.Permissions(tmp_path / "estado", DecisionStore(tmp_path / "estado" / "decisions")).grant("Bash(npm test*)")
    assert (await _asked(tmp_path, None, "orq lock run --name unity -- npm test"))["behavior"] == "allow"
    assert _launch(repo, monkeypatch, ["npm", "test"]) == (0, True)


@pytest.mark.parametrize("command", [
    "orq ('lock') run --name u -- rm x", 'orq lock run --name u -- python "$x"', "orq lock run --name u -- rm *.txt",
    "uv run orq lock run --name u -- npm test",
])
async def test_what_cannot_be_read_is_refused_without_asking_anyone_and_says_how(tmp_path, command):
    answer = await _asked(tmp_path, None, command)
    assert answer == {"behavior": "deny", "message": lanzamiento.HOW}


@pytest.mark.skipif(sys.platform != "win32", reason="Git Bash")
async def test_an_approval_knows_what_git_bash_does_to_a_path(repo, tmp_path, monkeypatch):
    await _asked(tmp_path, P.ALLOW, "orq lock run --name unity -- cmd //c /c/x/y.exe --p=/d/z")
    assert _launch(repo, monkeypatch, ["cmd", "/c", "C:/x/y.exe", "--p=D:" + "/z"]) == (0, True)
    # `//a/b` as it is or with one bar less, whatever happens to the others
    for got in (["adb", "ls", "//sdcard/x", "C:/"], ["adb", "ls", "/sdcard/x", "C:/"]):
        await _asked(tmp_path, P.ALLOW, "orq lock run --name unity -- adb ls //sdcard/x /c")
        assert _launch(repo, monkeypatch, ["adb", "ls", "/data/x", "C:/"]) == (126, False)
        assert _launch(repo, monkeypatch, got) == (0, True)


@pytest.mark.parametrize("tool, text, argv", [
    ("Bash", "npm test -- 'it is' \"C:\\x y\" -k=a,b", ["npm", "test", "--", "it is", "C:\\x y", "-k=a,b"]),
    ("PowerShell", "C:\\x\\u.exe -p 'it''s' \"a b\" 2>&1", ["C:\\x\\u.exe", "-p", "it's", "a b"]),
    ("Bash", "npm test C:\\x", None), ("Bash", 'npm "a\\"b"', None), ("PowerShell", "npm a,b", None),
    ("PowerShell", "npm (ls)", None), ("Bash", "npm {a,b}", None), ("Bash", "npm ~/x", None),
    ("Bash", "git status <(calc)", None), ("Bash", "git status >(calc)", None), ("PowerShell", "npm > x(calc)", None),
])
def test_the_words_of_a_command_are_those_its_shell_hands_over(tool, text, argv):
    assert lanzamiento.argv_of(text, tool) == argv


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe")
def test_an_agent_does_not_run_a_cmd_script_with_what_cmd_would_read_again(repo, tmp_path, monkeypatch, capfd):
    """`npm` is `npm.cmd`: Windows gives its arguments to cmd.exe."""
    (tmp_path / "npm.cmd").write_text("@echo corre %*\n", encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    order = lambda *args: cli.main(["lock", "run", "--name", "unity", "-C", str(repo), "--", "npm", "test", *args])  # noqa: E731
    monkeypatch.setenv("ORQ_MODE", "author")
    monkeypatch.setenv("ORQ_RUN_RULES", '{"deny": [], "allow": ["Bash(npm test*)"]}')
    for bad in ('" & echo malo & "', "%PATH%", "a|b", "a>b", "a<b", "a^b", "a&b", "a\nb"):
        assert order(bad) == 126, bad
    out = capfd.readouterr()
    assert out.out == "" and "cmd /c" in out.err
    assert order("--watch", "a b") == 0
    assert capfd.readouterr().out.strip() == 'corre test --watch "a b"'


#: what a Maestro writes every day, and no rule about launches may catch (T-091)
FREE_TEXT = [
    "orq ticket new --lock unity --brief 'Haz que `npm run build` pase y usa `orq lock run --name unity -- npm test`'",
    "orq ticket new --lock unity --brief 'run $(git log) -- y ya'", "orq ticket new --title x --lock unity",
    "orq ticket new --lock unity --brief-file - <<'EOF'\nusa orq lock run --name unity -- npm run build\nit's\nEOF",
    "orq ticket new --lock unity --brief 'uv run pytest: antes -> después'", "orq say 'a -- b'",
    "orq ticket note T-001 'orq lock run -- npm run x > y'", "orq lock status --json", "orq lock reserve --name unity -- x",
    "orq ticket new --lock unity --brief 'it'\\''s npm run x -- y'",
]


def test_claude_asks_for_every_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "casa")

    def asks(spec: RunSpec) -> list[str]:
        argv = ClaudeAdapter().build_argv(spec)
        return json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))["permissions"]["ask"]

    maestro = dict(agent_id="m", model="m", cwd=tmp_path, mode=MODE_MAESTRO)
    for spec in (_author(tmp_path, ask_host=True), _author(tmp_path, ask_host=True, autopilot=True),
                 RunSpec(engine="claude", ask_host=True, **maestro)):
        for command in ("orq lock run --name u -- x", "orq.exe lock run --name u -- x"):
            assert any(lanzamiento.covers(rule, command) for rule in asks(spec)), command
        assert not [(rule, text) for rule in asks(spec) for text in FREE_TEXT if lanzamiento.covers(rule, text)]
    for argv in (ClaudeAdapter().build_argv(RunSpec(engine="claude", **maestro)),
                 OllamaAdapter().build_argv(RunSpec(engine="ollama", **maestro))):
        denied = argv[argv.index("--disallowedTools"):]                         # nobody to ask
        assert any(lanzamiento.covers(rule, "orq lock run --name u -- x") for rule in denied)
        assert not [(rule, text) for rule in denied for text in FREE_TEXT if lanzamiento.covers(rule, text)]


def test_a_brief_that_names_a_launch_is_not_one(repo, tmp_path, monkeypatch):
    """Its text is one word for the shell, whatever is in it: with the autopilot, agy decides on it as on any other."""
    for command in FREE_TEXT[:-1]:
        assert not lanzamiento.is_run(command, "Bash"), command
    monkeypatch.setattr("orq.core.autopilot.autopilot_in", lambda state: True)
    call = {"toolCall": {"name": "run_command", "args": {"CommandLine": FREE_TEXT[0]}}, "cwd": str(repo)}
    assert agy_hook.decide(call, state_dir=tmp_path / "estado", agent_id="maestro", model="x") is None
    assert lanzamiento.is_run("orq status `x`; orq lock run --name u -- rm x", "Bash")


async def test_the_maestro_is_not_asked_for_what_only_looks_like_a_launch(tmp_path):
    maestro = dict(mode=MODE_MAESTRO)
    for command in ('orq ticket new --lock unity "que run no espere"', "orq say 'a -- b'", "orq lock run --name u -- git status"):
        assert (await _asked(tmp_path, None, command, **maestro))["behavior"] == "allow", command
    assert (await _asked(tmp_path, P.DENY, "orq status > x.txt; rm x", **maestro))["behavior"] == "deny"


@pytest.mark.parametrize("maestro, mode", [("claude:fable@high", "maestro"), ("agy:gemini-4-neon@high", "relay")])
def test_the_session_of_a_phone_carries_its_rules_too(repo, tmp_path, monkeypatch, maestro, mode):
    from orq.core.maestro import MaestroSpec

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "casa")
    env = remoto.remote_env(load_profile(repo), MaestroSpec.parse(maestro))
    assert env["ORQ_MODE"] == mode
    assert _launch(repo, monkeypatch, ["powershell", "-File", "x.ps1"], None, env["ORQ_RUN_RULES"], mode) == (126, False)
    assert _launch(repo, monkeypatch, ["orq", "status"], None, env["ORQ_RUN_RULES"], mode) == (0, True)


@pytest.mark.parametrize("autopilot", [False, True])
def test_agy_asks_for_an_author_s_launch_and_leaves_its_approval(repo, tmp_path, monkeypatch, autopilot):
    """Its automatic mode, or a hook of the project that allows it, does not tell `orq lock run` anything."""
    async def yes(self, decision_id):
        return P.ALLOW
    monkeypatch.setattr(P.Permissions, "_wait", yes)
    monkeypatch.setattr("orq.core.autopilot.autopilot_in", lambda state: autopilot)
    conf = {"state": str(tmp_path / "estado"), "agent": "a", "model": "m", "ticket": "T-001", "role": "autor"}
    call = {"toolCall": {"name": "run_command", "args": {"CommandLine": "orq lock run --name unity -- python x.py"}},
            "cwd": str(repo)}
    assert agy_hook.decide_author(call, conf) == {"decision": "allow"}
    assert _launch(repo, monkeypatch, ["python", "x.py"]) == (0, True)
    assert agy_hook.decide(call, state_dir=tmp_path / "estado", agent_id="maestro", model="x") == {"decision": "allow"}
    assert _launch(repo, monkeypatch, ["python", "x.py"], agent="maestro", mode="maestro") == (0, True)


def test_health_does_not_call_idle_the_lock_of_a_launch_of_a_closing_step(repo):
    """Its ticket is already done while it runs. What the ticket itself still has is another matter."""
    hub, _ = _hub(repo)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", state=M.DONE))
    whose = dict(pid=os.getpid(), project="juego", ticket="T-001")
    assert locks.ask(["unity"], f"orq juego lanzamiento {os.getpid()} T-001", run=True, **whose).ok
    assert salud.session_checks(hub) == []
    assert locks.ask(["adb"], "orq juego T-001", **whose).ok
    assert [p.key.split(":")[:2] for p in salud.session_checks(hub)] == [["lock-idle", "adb"]]


def test_the_agy_maestro_asks_for_a_launch(repo, tmp_path, monkeypatch):
    asked = []

    async def ask_person(self, spec, request, note=None):
        asked.append(request["input"]["command"])
        return {"behavior": "deny", "message": "no"}
    monkeypatch.setattr(P.Permissions, "ask", ask_person)
    decide = lambda command: agy_hook.decide(  # noqa: E731
        {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}, "cwd": str(repo)},
        state_dir=tmp_path / "estado", agent_id="maestro", model="x")["decision"]
    assert decide("orq lock") == "allow" and decide("orq ticket note T-001 'dos\nlíneas & más'") == "allow"
    bad = ["orq lock run --name unity -- rm -rf x", "orq ('lock') run --name x -- python x.py", "orq {lock,run} --name x -- rm x",
           "orq  lock run --name x -- rm x", "orq status & rm x", "orq status\nrm x"]
    assert [decide(command) for command in bad] == ["deny"] * len(bad) and asked == bad


async def test_what_an_author_may_run_it_may_run_under_its_lock_by_launch(repo, monkeypatch):
    hub, scheduler = _hub(repo, PER_LAUNCH + "[agents]\nauthor_allowed_tools = ['Bash(npm test*)']\n")
    launched = []
    hub.argv_factory = lambda spec: launched.append(spec) or fake_argv({"*": "author"})(spec)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", locks=["unity"], author=AgentReq(model="opus", role="autor")))
    await scheduler.run_ticket("T-001")
    allowed = launched[0].allowed_tools
    assert "Bash(orq lock run --name unity -- npm test*)" in allowed and "Bash(orq lock run --name unity -- git status*)" in allowed
    assert not set(AGENT_DENIED) & set(allowed)


def test_the_maestro_may_allow_adb_under_the_phone_lock(tmp_path):
    ask_for = lambda command: maestro_permits.refusal(  # noqa: E731
        {"tool": "Bash", "input": {"command": command}, "cwd": str(tmp_path), "ticket": "T-001"})
    assert ask_for("orq lock run --name phone -- adb devices") is None
    for command in ("adb devices", "orq lock run --name unity -- adb devices", "orq lock run --name phone -- adb devices; adb shell"):
        assert "cerrojo phone" in ask_for(command)


# -- what an agent leaves taken ------------------------------------------------------------------------------------

@pytest.mark.parametrize("env, minutes", [
    ({"ORQ_MODE": "author", "ORQ_ROLE": "autor", "ORQ_TICKET": "T-001", "ORQ_AGENT": "a"}, 60),
    ({"ORQ_MODE": "gate", "ORQ_ROLE": "compuerta", "ORQ_TICKET": "T-001"}, None),
    ({"ORQ_MODE": "maestro", "ORQ_ROLE": "maestro"}, None), ({}, None),
])
@pytest.mark.parametrize("wait", [[], ["--wait"]])
def test_only_an_agent_of_a_ticket_reserves_for_an_hour_unless_it_says_more(repo, monkeypatch, env, minutes, wait):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert cli.main(["lock", "reserve", "--by", "x", "--name", "adb", "-C", str(repo), *wait]) == 0
    until_ = locks.holder_of("adb").until
    assert until_ is None if minutes is None else abs(until_ - time.time() - minutes * 60) < 30
    if minutes:
        assert cli.main(["lock", "reserve", "--by", "x", "--name", "usb", "--minutes", "5", "-C", str(repo), *wait]) == 0
        assert locks.holder_of("usb").until - time.time() < 301


async def test_what_an_agent_reserved_and_did_not_return_is_given_back_when_it_dies(repo, tmp_path):
    turn = AgentRun(_spec(tmp_path, 60, 60), lambda ev: None, argv_override=[sys.executable, "-c", "import time; time.sleep(60)"])
    whose = {"project": "juego", "ticket": "T-001"}
    for name, agent in [("unity", "autor-1"), ("adb", "autor-1"), ("usb", "revisor-1"), ("phone", "")]:
        assert locks.reserve(name, f"yo {name}", agent=agent, **whose)[0]
    assert locks.reserve("ajeno", "yo", agent="autor-1", project="otro", ticket="T-001")[0]
    assert locks.ask(["run"], "lanzado", pid=os.getpid(), agent="autor-1", run=True, **whose).ok
    await turn.start()
    os.kill(turn.pid, 9)
    await asyncio.wait_for(turn.wait(), 20)
    held = {n for n in ("unity", "adb", "usb", "phone", "ajeno", "run") if locks.holder_of(n)}
    assert held == {"usb", "phone", "ajeno", "run"}
