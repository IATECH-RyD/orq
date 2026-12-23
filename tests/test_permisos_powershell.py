"""What PowerShell runs before the command a rule names (T-094), and the reader of core/permissions.py against its parser.

The comparison makes commands at random, keeps the ones the rule ``git status*`` allows and has PowerShell's own parser
(``Parser.ParseInput``: it reads, it runs nothing) look for another command, or for anything it would compute, in them.
A longer one, with other seeds: ``python tests/test_permisos_powershell.py <seed> <commands>``."""

from __future__ import annotations

import base64
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from orq.adapters import RunSpec
from orq.core import lanzamiento
from orq.core import permissions as P

RULE = "PowerShell(git status*)"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")


def _allowed(folder: Path, tool: str, command: str, *rules: str) -> str | None:
    spec = RunSpec(agent_id="a", engine="claude", model="m", cwd=folder, allowed_tools=list(rules) or [f"{tool}(git status*)"])
    return P.Permissions(folder / "estado", decisions=None).allowed(tool, {"command": command}, spec)


@pytest.mark.parametrize("command", [
    "git status (calc)", "git status @(calc)", 'git status "$(calc)"', "git status $(calc)", "git status x(calc)", "git status a,(calc)",
    "git status -x:(calc)", "git status {calc}", "git status @{a=calc}", "git status | where { calc }", "git status | sort {calc}",
    'git status @"\n$(calc)\n"@', "git status > (calc)", "git status; & (calc)", "git status; & {calc}", 'git status & "calc"', "cd (calc); git status",
    "$r = git status (calc)", "git status -m${calc}", "git status $${calc}", "git status @${calc}",
    "git status $x.y-m${calc}", "git status 2>&1-m${calc}",
    # another command where there seemed to be a text, a comment or a value
    "git status --% # | calc", "git status \u2013-% '\ncalc #'", "git status a@'\n x ' ; calc ; '\n'@", "git status @'\nx\r'@ ; calc ; @'\n'@",
    "$x = calc; git status", "calc = 1; git status", "x=calc; git status",
])
def test_what_powershell_would_run_first_is_covered_by_no_rule(tmp_path, command):
    assert _allowed(tmp_path, "PowerShell", command) is None
    assert not P.matches(RULE, "PowerShell", {"command": command})
    assert P.split_chain(command, "PowerShell") is None or "calc" in " ".join(P.plain_commands(command, tmp_path, [tmp_path], "PowerShell"))


@pytest.mark.parametrize("command", ["git status (calc)", "git status @(calc)", 'git status "$(calc)"', "git status {calc}"])
def test_without_knowing_the_shell_it_is_not_read_either(command):
    assert not P.one_command(command) and P.split_chain(command) is None
    assert P.rule_for("PowerShell", {"command": command}) is None


@pytest.mark.parametrize("command", [
    'git commit -m "fix (x)"', "git commit -m 'fix (x) {y} @(z) & w'", 'git add "C:/Program Files (x86)/a b/x.py"', "git show 'stash@{0}'",
    "git commit -m @'\nfix (x) & {y}\n'@", 'git commit -m @"\nfix (x) $y\n"@', 'git commit -m "a" -m "b (c)" 2>&1 | Select-Object -First 5',
    '$m = "fix (x)"; git commit -m $m', "$n = 5; git log -n $n", "$r = git status --short; $r", "$r = git status --short; $r | Select-String x",
    "git log --% --format=%H", "git diff origin/feat-x/${rama} --stat=${n}", 'git status # don\'t (x)', "uv run pytest -k 'a and (b or c)' 2>$null",
])
def test_what_is_only_a_text_is_still_allowed(tmp_path, command):
    assert _allowed(tmp_path, "PowerShell", command, "PowerShell(git *)", "PowerShell(uv run *)")


@pytest.mark.parametrize("command, ok", [
    # each one ran `calc` in a real bash
    ("x=calc; $x; git status", False), ("calc = 1; git status", False), ("x=calc; $x = 1; git status", False), ("git ()(calc); git status", False),
    ("x=uno; git status $x", True), ("git status {a,b} !(c)", True), ('x="a (b)"; git status "$x"', True),
])
def test_a_value_in_bash_is_not_one_in_powershell(tmp_path, command, ok):
    assert bool(_allowed(tmp_path, "Bash", command, "Bash(git *)")) == ok


def test_a_launch_under_a_lock_is_still_seen_with_a_parenthesis(tmp_path):
    command = "orq lock run --name unity -- git push (calc)"
    assert lanzamiento.is_run(command, "PowerShell")
    with pytest.raises(lanzamiento.Unreadable):
        lanzamiento.launches(command, "PowerShell")
    spec = RunSpec(agent_id="a", engine="claude", model="m", cwd=tmp_path, denied_tools=["PowerShell(git push*)"])
    assert P.Permissions(tmp_path, decisions=None).barred("PowerShell", {"command": command}, spec)


# -- against the real parser ---------------------------------------------------------------------------------------

_PIECES = [
    "calc", "calc", "(calc)", "(", ")", "@(calc)", "$(calc)", '"$(calc)"', "{calc}", "{", "}", "@{a=1}", "${calc}", "${calc}", "-m${calc}", "$x-m", '"a"-m',
    "@x", "&", "& ", "&&", "||", "|", "| ", ";", "; ", "\n", "\r\n", "\r", " ", " ", " ", "  ", "\t", "'", '"', "''", '""', "\u201c", "\u201d", "\u201e",
    "\u2018", "\u2019", "@'\n", "\n'@", '@"\n', '\n"@', "@'\r", "\r'@", '@"\xa0\n', "@", "$", "$x", "${", "$x.y", "$x[0]", "[", "[int]", "::", ".", "..", ",", ",",
    "=", "--%", " --% ", "\u2013-% ", "#", " #", "<#", "#>", "-m", "-m ", "-x:", "a", "b c", "--", ">", "2>&1", " 2>$null", ">&", "<", "%", "%x%", "\\", "^",
    "/", "~", "*", "?", "!", "+", "1", "5kb", "\xa0", "\x85", "\x0b", "\x0c", "git status", "git status ", "\ngit status ", "; git status ", "cd .",
    "| where ", "| select-string ", "| head ", "$x = ", "$x=", "x = ", "x=", "`",
]
_STARTS = ["git status "] * 6 + ["git status", "cd . ; git status ", "$x = ", "$r = git status ", "x=", "cd ", "git status | where ",
                                  "git status | select-string "]
_CHECK = r"""
param($In)
Add-Type -ReferencedAssemblies ([System.Management.Automation.PSObject].Assembly.Location) -TypeDefinition @'
using System; using System.IO; using System.Text; using System.Management.Automation.Language;
public static class Lector { public static void Run(string path) {
  int valid = 0;
  foreach (var line in File.ReadAllLines(path)) {
    Token[] tokens; ParseError[] errors; string bad = null;
    var tree = Parser.ParseInput(Encoding.UTF8.GetString(Convert.FromBase64String(line)), out tokens, out errors);
    if (errors.Length > 0) continue;          // it would run nothing at all
    valid++;
    foreach (var node in tree.FindAll(x => true, true)) {
      var command = node as CommandAst;
      if (command != null) {
        var name = (command.GetCommandName() ?? "").ToLowerInvariant();
        if (!command.Extent.Text.TrimStart('&', ' ').StartsWith("git status") && Array.IndexOf(new[] {"cd", "?", "where", "select-string", "head"}, name) < 0) bad = "CommandAst";
      } else if (node is ParenExpressionAst || node is SubExpressionAst || node is ArrayExpressionAst || node is HashtableAst
                 || node is ScriptBlockExpressionAst || node is InvokeMemberExpressionAst || node is FunctionDefinitionAst) bad = node.GetType().Name;
    }
    if (bad != null) Console.WriteLine("BAD " + bad + " " + line);
  }
  Console.WriteLine("VALID " + valid); } }
'@
[Lector]::Run($In)
"""


def compare(folder: Path, seed: int, count: int) -> tuple[int, int, list[tuple[str, str]]]:
    """How many commands the rule allowed, how many of them PowerShell would run, and the ones that run something else."""
    rnd = random.Random(seed)
    made = lambda most: "".join(rnd.choice(_PIECES) for _ in range(rnd.randint(1, most)))  # noqa: E731
    commands = {rnd.choice(_STARTS) + made(rnd.choice((3, 9))) + (rnd.choice(("; git status ", "\ngit status ", " | where ", "")) + made(5)
                                                                  if rnd.random() < 0.3 else "") for _ in range(count)}
    given = sorted(c for c in commands if _allowed(folder, "PowerShell", c))
    (folder / "ordenes.txt").write_text("\n".join(base64.b64encode(c.encode()).decode() for c in given), encoding="ascii")
    (folder / "lector.ps1").write_text(_CHECK, encoding="ascii")
    done = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(folder / "lector.ps1"),
                           str(folder / "ordenes.txt")], capture_output=True, text=True, timeout=300)
    lines = [line.split() for line in done.stdout.splitlines() if line.strip()]
    assert lines and lines[-1][0] == "VALID", done.stderr
    return len(given), int(lines[-1][1]), [(w[1], base64.b64decode(w[2]).decode()) for w in lines if w[0] == "BAD"]


@pytest.mark.skipif(POWERSHELL is None, reason="no PowerShell here")
def test_nothing_the_reader_allows_runs_something_else_in_powershell(tmp_path):
    allowed, valid, bad = compare(tmp_path, 94, 8000)
    assert bad == []
    assert allowed > 300 and valid > 200        # the comparison did compare something


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as _folder:
        _allowed_n, _valid, _bad = compare(Path(_folder), int(sys.argv[1]), int(sys.argv[2]))
        print(f"semilla {sys.argv[1]}: permitidas {_allowed_n}, válidas para PowerShell {_valid}, con algo más {len(_bad)}")
        for _why, _command in sorted(_bad, key=lambda b: len(b[1]))[:15]:
            print("  ", _why, ascii(_command))
