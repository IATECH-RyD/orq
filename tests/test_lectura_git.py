"""Read-only git permissions for readers (reviewers, researchers, auditors) in Claude and agy."""

from __future__ import annotations

import json
import os

from orq.adapters import RunSpec, get_adapter
from orq.adapters.base import MODE_READONLY
from orq.adapters.claude import AGENT_DENIED
from orq.core import agy_hook, denials

#: the null device of the shell agy runs here: PowerShell on Windows, bash elsewhere
NULL = "$null" if os.name == "nt" else "/dev/null"
OTHER_NULL = "/dev/null" if os.name == "nt" else "$null"


def _flag_values(argv: list[str], flag: str) -> list[str]:
    """Values passed immediately after a multi-value CLI flag, up to the next flag."""
    idx = argv.index(flag) + 1
    out: list[str] = []
    while idx < len(argv) and not argv[idx].startswith("--"):
        out.append(argv[idx])
        idx += 1
    return out


def test_claude_reader_has_no_shell(tmp_path):
    """A Claude reader keeps Read, Grep and Glob. Claude Code matches --allowedTools by text prefix, so a shell
    limited by rules can be talked past (quotes, tabs, a flag after the prefix); what a reader needs from git
    comes in its brief instead (its copy is exactly one commit: core/context.py)."""
    argv = get_adapter("claude").build_argv(
        RunSpec(agent_id="r", engine="claude", model="sonnet", cwd=tmp_path, mode=MODE_READONLY))
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob"
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    for rule in AGENT_DENIED:
        assert rule in _flag_values(argv, "--disallowedTools")


def test_agy_reader_hook_allows_read_git_and_refuses_writes_and_dangerous_flags(tmp_path):
    copy = tmp_path / "copia"
    copy.mkdir()
    state = tmp_path / "estado"
    spec = RunSpec(agent_id="T-015-revisor", engine="agy", model="gemini-4-neon-high", cwd=copy, mode=MODE_READONLY)
    assert agy_hook.install_reader(copy, state, spec) is not None
    conf = json.loads((state / "hooks" / "T-015-revisor.json").read_text(encoding="utf-8"))

    def run(command: str):
        return agy_hook.decide_reader(
            {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}, "cwd": str(copy)}, conf,
        )

    allowed = (
        "git ls-files",
        "git ls-files --others",
        "git ls-tree -r HEAD",
        "git cat-file -p HEAD:README.md",
        "git merge-base HEAD main",
        "git describe --tags --always",
        "git status --short",
        "git log --oneline -5",
        "git diff HEAD~1",
        "git show --stat HEAD",
        "git grep -n READER_ALLOWED src",
        "git grep -e READER_ALLOWED src",
        "git grep --only-matching READER_ALLOWED src",
        "git rev-parse --abbrev-ref HEAD",
        "git blame -L '1,10' README.md",
        "git branch",
        "git branch -a",
        "git branch --show-current",
        "git branch --list",
        'git branch --list "orq/*"',
        "git branch --merged main",
        "git branch --color",
        "git branch --color=always",
        "git branch --abbrev=8",
        f"git ls-files 2>{NULL}",
    )
    for cmd in allowed:
        assert run(cmd) == {"decision": "allow"}, cmd

    refused = (
        "git checkout main",
        "git commit -m x",
        "git branch -D x",
        "git branch -d x",
        "git branch --delete x",
        "git branch nueva",
        "git branch -m a b",
        "git branch -f main HEAD",
        "git branch --list -D x",
        "git branch -aD x",
        "git branch --color nueva",
        "git branch --abbrev nueva",
        "git branch --column nueva",
        "git archive -o out.zip HEAD",
        "git ls-files > f.txt",
        "git ls-files >> f.txt",
        "git ls-files 1> f.txt",
        "git ls-files 2> err.txt",
        "git ls-files &> f.txt",
        "git diff --output=f.txt",
        "git diff --output f.txt",
        "git log --output=f.txt",
        "git show --output=f.txt HEAD",
        "git diff -o f.txt",
        "git diff -of.txt",
        "git ls-tree -o f.txt HEAD",
        "git grep -O sh foo",
        "git grep -1O foo",
        "git grep -1Osh foo",
        "git grep -nO sh foo",
        "git grep --o foo",
        "git grep --o=sh foo",
        "git grep --op=sh foo",
        "git grep --open foo",
        "git grep --open=sh foo",
        "git grep --open-files=sh foo",
        "git grep --open-files-in-pager=x foo",
        "git ls-files | Out-File f.txt",
        "git ls-files | tee f.txt",
        "git ls-files; git commit -m x",
        "git -c core.pager=sh log",
        "$r = git -c core.pager=sh log",
        "$r = git -c core.fsmonitor=calc status",
        "$r = git -c diff.external=sh diff",
        f'git -C "{copy}" -c core.pager=sh log',
        "git --config-env=core.pager=PAGER log",
        "git --config-env core.pager=PAGER log",
        "$r = git --config-env=core.pager=PAGER log",
        f'git -C "{copy}" --config-env=core.pager=PAGER log',
    )
    for cmd in refused:
        answer = run(cmd)
        assert answer is not None and answer["decision"] == "deny", cmd

    recorded = denials.take(state, "T-015-revisor")
    assert len(recorded) == len(refused)


def test_git_dash_c_for_agy_readers(tmp_path):
    """agy's reader hook normalizes `git -C <own copy>` via core/permissions.plain_commands."""
    copy = tmp_path / "copia"
    other = tmp_path / "otra"
    copy.mkdir()
    other.mkdir()

    # agy reader hook: allows `git -C` pointing to its own copy, refuses outside folders and write subcommands
    assert agy_hook.reads_only(f'git -C "{copy}" ls-files', copy)
    assert agy_hook.reads_only(f'git -C "{copy.name}" ls-files', copy)
    assert agy_hook.reads_only(f'git -C "{copy}" ls-tree -r HEAD', copy)
    assert not agy_hook.reads_only(f'git -C "{other}" ls-files', copy)
    assert not agy_hook.reads_only("git -C ../otra ls-files", copy)
    assert not agy_hook.reads_only(f'git -C "{copy}" commit -m x', copy)
    assert not agy_hook.reads_only(f'git -C "{copy}" branch -D x', copy)



# The flag checks read the words as written: a quoted option or one in a variable reaches git unchecked.
# A reader's git arguments are plain words (T-015, round 2 of the review).
SHELL_TRICKS = [
    'git diff "--output=f.txt"',
    "git diff '--output=../../x'",
    'git diff --out""put=f.txt',
    "a=--output=f.txt; git diff $a",
    "$a='--output=f.txt'; git diff @a",
    "git diff %OPT%",
    'git grep -e x "-Ocalc"',
    'git grep "--open-files-in-pager=sh" x',
    "p=-Ocalc; git grep $p x",
    'git grep "-Osh" foo',
    'git branch "-D" x',
    "git branch @a",
    "git -C @a ls-files",
    r"git diff \--output=f",
    r"git diff -\-output=f",
    "rg --pre calc foo",
    "git ls-files | rg --pre calc foo src",
    "git ls-files | rg --pre calc foo .",
    "git log | sort -o notas.txt",
    "git log | uniq - notas.txt",
    # a second line is a second command (round 2, review 4)
    "git status\nnotepad",
    "git ls-files\ncalc",
    "rg foo\r\nRemove-Item -Recurse x",
    # bash brace expansion and PowerShell expressions build an option the word does not show
    "git diff {--output=../../x,--stat}",
    "git grep {-Opython,-l} import",
    "git grep {-Ocalc,-n} x",
    "rg {--pre=calc,-n} foo",
    "git diff (-join([char[]](45,45,111,117,116,112,117,116,61,102)))",
    "git diff --stat,--output=f",
    "git diff $(echo --output=f)",
    "git diff `echo --output=f`",
    "git diff *",
    "Get-ChildItem | Where-Object { Remove-Item $_ }",
    # filters after a `|` that write or run something (round 2, review 5)
    "git log | sort -uo notas.txt",
    "rg -l x | sort --out=notas.txt",
    "rg -l x | sort --compress-program=calc",
    "git log | uniq -c - notas.txt",
    # the cross-lab audit (T-020): quotes a shell reads differently
    "dir 'a'''; Set-Content pwned.txt hi; #'",
    'dir "a"""; Set-Content pwned.txt hi; #"',
    "dir \u2018a\u2019; Set-Content pwned.txt hi; #\u2018",
    r"dir \'; Set-Content pwned.txt hi; #'",
    'dir ^" & calc & "',
    # what plain_commands leaves out: assignments, a bare variable, cd
    "$x=[IO.File]::WriteAllText([string][char]120,[string][char]121); dir",
    "x=calc; dir",
    "cd . > ../pwned.txt; dir",
    "Set-Location .; dir",
    # a null device only when the word ends there
    "dir > nul-pwned",
    "Get-Content README.md > nul.txt",
    "dir > nul",
    "dir &> /dev/null-x",
    # options that write or run
    "sort.exe /O pwned.txt README.md",
    "git log | sort /o ../../pwned.txt",
    "git log | uniq -- - -pwned",
    "tree -o pwned.txt",
    "tree -ao pwned.txt",
    "rg -z foo",
    "rg -nz foo",
    "rg --search-zip foo",
    "git log --ext-diff",
    "git show --textconv HEAD",
    "git diff --no-index README.md otro.md",
    # outside the copy
    "Get-Content ../../.env",
    "cat ../../../etc/passwd",
    "dir ..",
    "rg secret ..",
    "Get-Content ~/.ssh/id_rsa",
    "Get-Content env:PATH",
    "Get-ChildItem HKCU:Software",
    "Get-Content C:secreto.txt",
    "Get-Content -Path:../x",
    "Get-Content /etc/passwd",
    r"Get-Content \Windows\win.ini",
    r"Get-Content Microsoft.PowerShell.Core\FileSystem::C:\x",
    # the second cross-lab pass (T-021): a quote inside a word, which PowerShell keeps as a letter
    "dir a'; Set-Content pwned.txt hi; #'",
    'dir a"; Set-Content pwned.txt hi; #"',
    "git log 'a'b",
    # the argument of git -C, and global options before the subcommand
    "git -C ([IO.File]::WriteAllText('pwned.txt','hi')) ls-files",
    "git -C (calc) ls-files",
    "git -C >pwned.txt ls-files",
    "git -C <(calc) ls-files",
    "git -C .&id ls-files",
    "git -C {.,-c,core.pager=sh} log",
    "git -p log",
    "git --git-dir=../otro/.git log",
    # a folder outside the copy handed along a PowerShell pipeline
    "Get-Item . | Select-Object -ExpandProperty Root | Get-ChildItem",
    "Get-Item . | Select-Object -Exp Parent",
    "Get-ChildItem | Get-Content",
    # `..` behind backslashes that bash drops
    r"cat .\./.\./etc/passwd",
    r"rg secret .\./.\.",
    r"cat \/etc/passwd",
    # a glob that bash expands into two names for uniq
    "uniq *.md",
    "sort *",
    "tree *",
    # a root path that looks like a switch, and switch values that name a folder
    "ls -R /c",
    r"findstr /D:'\Windows' /R . win.ini",
    "findstr /G:secreto.txt README.md",
    # a path glued to a short option
    "rg -f/etc/passwd README.md",
    "grep -f/etc/passwd README.md",
    "git grep -f/etc/passwd",
    "rg -f../../secreto README.md",
    # git branch: a value option takes the next word, even --list
    "git branch --format --list pwned",
    "git branch --sort --list pwned",
    # git long options by any prefix git accepts
    "git cat-file --text HEAD:README.md",
    "git cat-file --te HEAD:README.md",
    "git cat-file --filters HEAD:README.md",
    "git grep --no-i foo",
    "git log --outp=f",
    # fourth cross-lab pass (T-026)
    """rg -e 'x" --pre=calc "' README.md""",
    "rg --hostname-bin=calc --hyperlink-format=default --color=always . README.md",
    "rg --hostname-bin calc -p . README.md",
    "rg -.f../secreto.txt README.md",
    "rg -.f/etc/passwd README.md",
    "rg -.fC:secreto.txt README.md",
    f"Get-Content README.md > {OTHER_NULL}",
    # third cross-lab pass (T-025): a quote inside a word, with spaces or commas PowerShell splits on
    "rg -e' --pre calc -e a' README.md",
    "git log --format='%an' | sort -r",
    "Get-Content a',b'",
    # `.?` / `.*` that bash expands to `..`, and unquoted globs outside a listing
    "cat .?/.?/secreto.txt",
    "ls .?",
    "Get-ChildItem .*/x",
    "cat *",
    "rg foo *",
    # git -C with backslashes bash drops, or a drive bash would rebuild
    r"git -C .\./.\./otro-repo log",
    r"git -C C\:/otro-repo log",
    # findstr reads folder lists (-D:) and files (-G:): out
    "findstr '-D:.;..' /S /R . '*'",
    "findstr foo README.md",
    # sort / wc reading the files named on their input
    "git log -1 | sort --files0-from=-",
    "git log -1 | sort --fil=-",
    "git log -1 | wc --files0-from=-",
    # backslashes outside quotes, glued drives, three-letter git prefixes
    r"cat C\:/Windows/win.ini",
    "rg -fC:secreto.txt README.md",
    "git cat-file --t HEAD:README.md",
    "Get-Content 'a;..'",
]
PLAIN_READS = [
    "git log --oneline HEAD~3..HEAD",
    "git diff main...HEAD --stat",
    f"git log > {NULL}",
    f"rg -n foo src 2> {NULL}",
    "tree src",
    "Get-Content ./README.md",
    "git show HEAD:src/orq/cli.py",
    "git log --oneline | sort",
    "rg -l x | sort | uniq",
    "rg -l x | sort -u | uniq -c",
    "git log '--format=%an' | sort -r",
    "rg -n 'def main' src",
    "Get-ChildItem | select Name",
    "git branch --list 'orq/*'",
    "git log --grep 'fix bug' -5",
    "git log -- 'src/**/*.py'",
    "Get-ChildItem -Recurse -Filter '*.py'",
    "git diff HEAD~1 --stat",
    "git show HEAD^:src/orq/cli.py",
    "git log --oneline -5",
    "git ls-files",
    "git ls-tree -r HEAD",
    r"git log -- 'src\orq\cli.py'",
    "git log -- src/orq/cli.py",
    'rg -n "def main" src',
    "git cat-file -p HEAD:README.md",
    "git grep -n foo",
]


def test_quotes_variables_and_escapes_never_hide_a_git_flag(tmp_path):
    from orq.core.agy_hook import reads_only

    for command in SHELL_TRICKS:
        assert not reads_only(command, tmp_path), command
    for command in PLAIN_READS:
        assert reads_only(command, tmp_path), command


def test_claude_research_brief_names_the_live_commit_and_what_differs():
    from orq.core import context
    assert context.live_line(None, []) == ""
    clean = context.live_line("0123456789abcdef", [])
    assert "`0123456789`" in clean and "sin cambios a medias" in clean
    dirty = context.live_line("0123456789abcdef", [" M src/a.py", "?? notas.md"])
    assert "2 archivo(s)" in dirty and "`src/a.py`" in dirty and "`notas.md`" in dirty
