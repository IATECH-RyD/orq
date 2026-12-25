"""A command that reads is not one that writes a file, nor one that runs in another folder (T-131)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from orq.adapters import RunSpec
from orq.adapters.base import MODE_AUTHOR, MODE_MAESTRO
from orq.adapters.claude import ClaudeAdapter
from orq.adapters.ollama import OllamaAdapter
from orq.core import agy_hook, lanzamiento
from orq.core import permissions as P

READING = [f"{shell}({text}*)" for shell in P.SHELLS for text in ("git status", "git log", "git diff", "grep")]
SHELL = "PowerShell" if os.name == "nt" else "Bash"         # the one agy runs


@pytest.fixture
def work(tmp_path) -> Path:
    for name in ("T-131/src/app", "otro"):
        (tmp_path / name).mkdir(parents=True)
    return tmp_path / "T-131"


def _allowed(work: Path, tool: str, command: str, rules=READING, mode: str = MODE_AUTHOR) -> str | None:
    spec = RunSpec(agent_id="a", engine="claude", model="m", cwd=work, allowed_tools=list(rules), mode=mode)
    return P.Permissions(work.parent / "estado", None).allowed(tool, {"command": command}, spec)


# -- writing a file ----------------------------------------------------------------------------------------------

WRITES = {
    "PowerShell": ["git status > x.txt", "git status >> x.txt", "git status 2> x.txt", "git status 2>> x.txt", "git status *> x.txt",
                   "git status>x.txt", 'git status > "x y.txt"', "git status | Out-File x.txt", "git status | Tee-Object x.txt",
                   "git status | Tee-Object -FilePath x.txt", "git status | Set-Content x.txt", "git status | Add-Content x.txt",
                   "git status | tee x.txt", "git status 2>&1 > x.txt", "git status > $null.txt", "git status > nul.txt"],
    "Bash": ["git status > x.txt", "git status >> x.txt", "git status 2> x.txt", "git status 2>> x.txt", "git status &> x.txt",
             "git status &>> x.txt", "git status >& x.txt", "git status >| x.txt", "git status>x.txt", "git status 1<> x.txt",
             "git status | tee x.txt", "git status | tee -a x.txt", "git status 2>&1 >x.txt", "git status > /dev/null.txt",
             "git status > /dev/null 2> x.txt",
             # `$null` is a variable there
             "null=x.txt; git status > $null", "git status > $null",
             # and `nul`, a file
             "git status > nul"],
}
#: other ways to write, or to run something, of the same kind
ALSO = ["git status | head &> x.txt", "git log | sort -o x.txt", "git log | sort -uo x.txt", "git log | uniq - x.txt",
        "git log | rg --pre calc x", "git diff --output=x.txt", "git diff --output x.txt", 'git log "--output=x.txt"',
        'git diff --out""put=x.txt', "git -c core.pager=calc log", "git -c core.fsmonitor=calc status"]
STILL = ["git status 2>&1", "git status > /dev/null", "git status 2>/dev/null", "git log --format='<%an> %s'", 'git log --grep "a -> b"', "git status > /dev/null 2>&1", "git log | sort -u | uniq -c",
         "git status 2>&1 | head -5", "git diff -- --output"]


@pytest.mark.parametrize("tool, command", [(t, c) for t in P.SHELLS for c in WRITES[t] + ALSO])
def test_a_reading_that_writes_a_file_is_covered_by_no_rule(work, tool, command):
    for text in (command, f"cd src; {command}"):
        assert _allowed(work, tool, text) is None
        assert _allowed(work, tool, text, mode=MODE_MAESTRO) is None
    if tool == SHELL:                       # what a reader of agy has
        assert not agy_hook.reads_only(command, work)


@pytest.mark.parametrize("tool, command", [(t, c.replace("/dev/null", "$null") if t == "PowerShell" else c) for t in P.SHELLS for c in STILL]
                         + [("PowerShell", "git status > $null"), ("PowerShell", "git status > nul"), ("PowerShell", "git status 2> NUL"),
                            ("PowerShell", "git status *> $null"), ("PowerShell", "git log | sort -Property x"),
                            ("Bash", "git status &> /dev/null"), ("Bash", "git status >&2"), ("Bash", "git status # > x")])
def test_the_null_device_another_stream_and_a_text_are_no_file(work, tool, command):
    assert not P.writes(command, tool)
    assert _allowed(work, tool, command)


def test_the_maestro_keeps_its_rules_with_a_sign_in_a_text(work):
    for command in ("git log --format='<%an>'", "git status 2>&1"):
        assert _allowed(work, "Bash", command, rules=(), mode=MODE_MAESTRO), command


def test_a_rule_that_names_the_file_or_the_whole_shell_still_covers_it(work):
    assert _allowed(work, "Bash", "npm test > salida.txt", rules=["Bash(npm test > salida.txt*)"])
    assert _allowed(work, "Bash", "npm test > salida.txt", rules=["Bash"])
    assert _allowed(work, "Bash", "npm test > salida.txt", rules=["Bash(npm test*)"]) is None
    # and «Permitir siempre» offers no rule that would not cover what was asked
    assert P.rule_for("Bash", {"command": "npm test > salida.txt"}) is None
    assert P.rule_for("Bash", {"command": "npm test 2>&1"}) == "Bash(npm test*)"


def test_claude_asks_orq_for_a_reading_that_writes(tmp_path):
    """Claude Code compares its rules with the start of the text by itself: it has to ask, or to refuse if nobody answers."""
    base = dict(agent_id="a", model="m", cwd=tmp_path)
    rules = [*READING, "Bash(npm test*)", "Bash(git add*)", "Bash(git log:*)"]

    def asks(**more) -> list[str]:
        argv = ClaudeAdapter().build_argv(RunSpec(engine="claude", ask_host=True, **base, **more))
        return json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))["permissions"]["ask"]

    def denies(adapter, engine, **more) -> list[str]:
        argv = adapter.build_argv(RunSpec(engine=engine, **base, **more))
        return json.loads(Path(argv[argv.index("--settings") + 1]).read_text(encoding="utf-8"))["permissions"]["deny"]

    author, maestro = dict(allowed_tools=rules), dict(mode=MODE_MAESTRO)
    for found in (asks(**author), asks(**author, autopilot=True), asks(**maestro), denies(ClaudeAdapter(), "claude", **maestro),
                  denies(OllamaAdapter(), "ollama", **maestro), denies(OllamaAdapter(), "ollama", **author)):
        for command in ("git status > x.txt", "git status 2>> x.txt", "git log --oneline &> x.txt", "git diff --output=x.txt"):
            for shell in P.SHELLS:
                assert any(rule.startswith(shell) and lanzamiento.covers(rule, command) for rule in found), command
        for command in ("git status --short", "git log --oneline -5", "npm test > x.txt", "orq ticket new --brief 'git log > x'"):
            assert not any(lanzamiento.covers(rule, command) for rule in found), command


def _agy(work: Path, command: str) -> dict:
    return {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}, "cwd": str(work)}


@pytest.fixture
def nobody(monkeypatch):
    async def none(self, decision_id):
        return None
    monkeypatch.setattr(P.Permissions, "_wait", none)


@pytest.mark.parametrize("autopilot", [False, True])
def test_an_agy_author_asks_for_a_reading_that_writes(work, tmp_path, nobody, autopilot):
    state = tmp_path / "estado"
    state.mkdir()
    (state / "session.json").write_text(json.dumps({"autopilot": autopilot}), encoding="utf-8")
    conf = {"state": str(state), "agent": "a", "model": "x", "allowed": READING}
    for command in ("git status > x.txt", "git status | tee x.txt", "git status | Out-File x.txt", "git diff --output=x.txt"):
        assert agy_hook.decide_author(_agy(work, command), conf)["decision"] == "deny", command
    # with the autopilot, agy decides on the rest
    for command in ("git status", "git status 2>&1", "git status | head -3"):
        assert agy_hook.decide_author(_agy(work, command), conf) == (None if autopilot else {"decision": "allow"}), command
    if autopilot:
        assert agy_hook.decide_author(_agy(work, "npm test > x.txt"), conf) is None


def test_the_agy_maestro_asks_for_a_reading_that_writes(work, tmp_path, nobody):
    decide = lambda command: agy_hook.decide(_agy(work, command), state_dir=tmp_path / "estado", agent_id="m", model="x")  # noqa: E731
    assert decide("git diff HEAD~1") == {"decision": "allow"}
    for command in ("git status > x.txt", "git diff --output=x.txt", "git log | tee x.txt"):
        assert decide(command)["decision"] == "deny", command


# -- another folder ----------------------------------------------------------------------------------------------

_VERBS = {"Bash": ["cd", "pushd"], "PowerShell": ["cd", "chdir", "sl", "pushd", "Set-Location", "Push-Location"]}
_NAMES = {"Bash": [""], "PowerShell": ["", "-Path ", "-LiteralPath ", "-path:"]}
MOVES = [(tool, f"{verb} {name}{{}}") for tool in P.SHELLS for verb in _VERBS[tool] for name in _NAMES[tool]]


@pytest.mark.parametrize("tool, move", MOVES)
def test_what_follows_a_change_of_folder_is_judged_from_there(work, tool, move):
    out = ["../otro", "'../otro'", '"../otro"', "src/../../otro", f'"{work.parent.as_posix()}/otro"', "$x", '"$HOME"', "~", "''"]
    own = ["src", "'src'", '"src/app"', ".", f'"{work.as_posix()}"']
    if tool == "PowerShell":
        out += [r"..\otro", r"'..\otro'", "(calc)", "env:", "C:otro", "'.. /otro'"]
        own += [r"src\app", r"'.\src'"]
    for where in out:
        for join in ("; ", "\n", " | "):
            assert _allowed(work, tool, move.format(where) + join + "git status") is None, where
    for where in own:
        assert _allowed(work, tool, move.format(where) + "; git status"), where


@pytest.mark.parametrize("tool, command", [
    *((t, c) for t in P.SHELLS for c in (
        "cd src; cd ../../otro; git status", "cd '..'/otro; git status", "cd -; git status", "cd -- ../otro; git status",
        "cd .?/otro; git status", "cd src > ../x.txt; git status", "cd src ../otro; git status", "git -C '..'/otro status",
        # if the first one fails, the second one leaves the folder
        "cd noexiste; cd ..; git status", "popd; git status")),
    ("Bash", r"cd .\./.\./otro; git status"), ("Bash", "cd {..,}; git status"), ("Bash", "CDPATH=/x; cd src; git status"),
    ("Bash", r"git -C .\./.\./otro status"),
    ("PowerShell", "Set-Location -StackName x; git status"), ("PowerShell", "cd \u2013Path ../otro; git status"),
    ("PowerShell", "Pop-Location; git status"), ("PowerShell", "cd /c/x; git status"),
])
def test_a_folder_that_is_not_known_is_not_its_own(work, tool, command):
    assert _allowed(work, tool, command) is None


def test_a_link_that_leads_out_is_not_its_own_folder(work):
    link = work / "src" / "enlace"
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(work.parent / "otro"), str(link))
        else:
            link.symlink_to(work.parent / "otro", target_is_directory=True)
    except OSError:
        pytest.skip("no links here")
    for command in ("cd src/enlace; git status", "cd src; cd enlace; git status", "cd src; git -C enlace status"):
        assert _allowed(work, SHELL, command) is None, command
    assert _allowed(work, SHELL, "cd src; cd app; git status")


def test_a_reader_changes_to_no_folder(work):
    for tool, move in MOVES:
        assert not agy_hook.reads_only(move.format("../otro") + "; git status", work)
