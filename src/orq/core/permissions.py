"""Permissions asked while an agent works, and answered by the person.

Without this, an agent that needed something outside its rules was denied on the spot, because in print
mode nobody can answer a CLI's permission prompt (an author could be denied `npm` round after round).
Claude Code can hand that prompt to whoever launched it instead (``--permission-prompt-tool stdio``,
measured on 2.1.332): it writes ``{"type": "control_request", "request": {"subtype": "can_use_tool",
"tool_name", "input", "description"}}`` and waits, in the same turn, for a ``control_response`` that
allows it (optionally with an edited input) or denies it with a message the agent reads.

orq answers it:

1. a rule the person already granted "always" for this project allows it at once;
2. otherwise it becomes a question (a ``Decision`` of kind ``permiso``), which the interface's inbox and
   the phone already show and answer: allow once, allow always in this project, or deny;
3. nobody answering within the wait (or no answer possible) denies it, with a message that tells the
   agent to deliver what it has and say what it needed.

What only the person decides (approving, integrating, deleting, pushing) is never asked: those commands
stay denied by the adapters and by ``orq`` itself, whatever is answered here.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from . import lanzamiento
from ..adapters.base import MODE_MAESTRO, RunSpec

# agy's hook (core/agy_hook.py) starts a Python process per tool call and imports this module: what brings pydantic
# or asyncio (the mailbox, the models) is imported inside the functions that use it, so a call that is
# decided without asking does not pay for it.
if TYPE_CHECKING:
    from .mailbox import DecisionStore

#: how an agent says it cannot go on without a permission it does not have (asked for by core/context.py, read by
#: core/scheduler.py); here and not there because context.py brings the whole configuration
PERMISSION_MARK = "BLOQUEADO POR PERMISO:"
#: how an author gives its brief back because it cannot be done as written, and how the ticket's history says so
REPLAN_MARK = "NECESITA OTRO PLAN:"
REPLAN_NOTE = "el autor pide replantear:"

ALLOW = "Permitir"
ALWAYS = "Permitir siempre en este proyecto"
DENY = "Rechazar"
OPTIONS = [ALLOW, ALWAYS, DENY]

#: how long an agent waits for the person before the request is denied
WAIT_S = 30 * 60
SHELLS = ("Bash", "PowerShell")


#: commands whose first word says little: what they run (a subcommand, a script) is what a rule must name.
#: A rule for the bare word would allow anything («Permitir siempre» on a test run through PowerShell would
#: add ``PowerShell(powershell.exe*)``, which covers any PowerShell code at all).
_RUNNERS = {"npm", "npx", "git", "uv", "bun", "cargo", "dotnet", "pnpm", "yarn", "python", "py", "python3",
            "node", "deno", "cmd", "bash", "sh", "wsl", "&", ".", "start", "invoke-expression", "iex", "orq", "gh"}
_POWERSHELLS = {"powershell", "pwsh"}


def _bare(word: str) -> str:
    return re.sub(r"\.exe$", "", word.lower())


def _code_flag(word: str) -> bool:
    """A PowerShell flag whose value is code: -Command and -EncodedCommand with their abbreviations (-c, -e,
    -ec, -enc...). Not -ExecutionPolicy (-ex...), which many script command lines carry."""
    word = word.lower()
    return word in ("-c", "-e", "-ec") or (len(word) >= 3 and "-command".startswith(word)) \
        or (len(word) >= 3 and "-encodedcommand".startswith(word))


def _shell_head(command: str) -> str:
    """The part of a command a lasting rule covers: ``npm pack simple-icons`` -> ``npm pack``.

    A runner (npm, git, python, node, ``&``…) needs what it runs: ``python -m pytest``, ``& .\\x.ps1``,
    ``powershell -File x.ps1``; a flag or a quote where that should be (``python -c``, ``powershell
    -Command``, ``npm -v``) gives no rule, and the command is allowed once. Never through a chain
    (``a && b`` is not allowed by a rule for ``a``). Empty: no rule."""
    words = command.strip().split()
    if not words:
        return ""
    head = _bare(words[0])
    if head in _POWERSHELLS:
        lowered = [w.lower() for w in words]
        if "-file" not in lowered:
            return ""                       # its first argument is code (-Command): nothing to name
        at = lowered.index("-file")
        if at + 1 >= len(words) or words[at + 1][:1] in "\"'" or any(_code_flag(w) for w in lowered[1:at]):
            return ""
        return " ".join(words[:at + 2])
    if head in _RUNNERS:
        if head in ("python", "py", "python3") and len(words) > 2 and words[1] == "-m":
            return f"{words[0]} -m {words[2]}"
        if head in ("invoke-expression", "iex") or len(words) < 2 or words[1][:1] in "-/\"'":
            return ""
        return f"{words[0]} {words[1]}"
    if words[0][:1] in "\"'":
        return ""
    return words[0]


def safe_rule(rule: str) -> bool:
    """Whether a lasting rule names something narrower than a whole runner (see ``_shell_head``). Rules
    saved before that check are left unused rather than trusted."""
    found = re.fullmatch(r"(\w+)\((.*)\*\)", rule)
    if not found:
        return True
    return bool(found[2]) and _shell_head(found[2]) == found[2]


_CHAIN = re.compile(r"&&|\|\||;|\||`|\$\(")
#: an ``orq lock run`` with its command, however it is written: also inside something orq does not take apart
_WRAPS = re.compile(r"\block\b.*\brun\b.*\s--(?:\s|$)", re.IGNORECASE | re.DOTALL)


def rule_for(tool: str, data: dict, cwd: Path | None = None, roots: list[Path] | None = None) -> str | None:
    """The lasting rule an "always" answer adds, in Claude Code's syntax; None when none is safe.

    Knowing the agent's folder, ``cd <it> && grep x`` gives the rule for ``grep``: the ``cd`` says nothing."""
    if tool in SHELLS:
        command = str(data.get("command") or "")
        if lanzamiento.is_run(command, tool) or ("orq" in command.lower() and _WRAPS.search(re.sub(r"[\"'`^\\]", "", command))):
            return None                     # a rule for `orq lock` (or `python -m orq.cli`) would cover any command
        if cwd is not None:
            plain = plain_commands(command, cwd, roots or [cwd], tool)
            if plain and len(plain) == 1:
                command = plain[0]
        if _CHAIN.search(command) or not one_command(command, tool):
            return None                     # a chain is allowed once, never as a rule
        if writes(command, tool):
            return None                     # the rule would not cover it: see ``Permissions.allowed``
        call = next(iter(_git_calls(command)), None)
        if call and call[0] in _READ_GIT and not reads_git(command, tool, [*(roots or []), *([cwd] if cwd else [])]):
            return None                     # nor `git branch*` a `git branch -D x`
        head = _shell_head(command)
        return f"{tool}({head}*)" if head else None
    if tool in ("Edit", "Write", "NotebookEdit", "Read"):
        return None                         # a path outside the folder: once, never for good
    return tool                             # WebFetch, WebSearch...


def matches(rule: str, tool: str, data: dict, split: bool = False) -> bool:
    """Whether a rule covers one command. ``split``: the command is one piece of a chain already cut outside
    quotes (``split_chain``), so a ``|`` inside its quotes (``grep "a\\|b"``) is text, not a pipe."""
    if rule == tool:
        return True
    found = re.fullmatch(r"(\w+)\((.*)\*\)", rule)
    if not found or found[1] != tool or tool not in SHELLS:
        return False
    command = str(data.get("command") or "").strip()
    if not split and (_CHAIN.search(command) or not one_command(command, tool)):
        return False
    head = re.sub(r"(?:\s+|:)$", "", found[2])       # `npm test *` and `npm test:*` are Claude Code's other ways to say it
    if "*" not in head:
        return command == head or command.startswith(head + " ")
    # a «*» inside a rule the person wrote in the profile (``powershell*tools/reservas/importar.ps1*``) stands for
    # anything but a chain; the slashes of a path count the same either way. PowerShell itself only as
    # ``-File <script>``: with ``-Command`` the script's name may be any text inside code.
    if _bare(command.split()[0] if command else "") in _POWERSHELLS and not _shell_head(command):
        return False
    pattern = ".*".join(re.escape(part.replace("\\", "/")) for part in head.split("*"))
    return re.match(pattern + r"(?:\s|$)", command.replace("\\", "/")) is not None


# -- commands that only say where they run ---------------------------------------
#
# Almost every permission request used to be answered «Permitir» once, and most were a command a rule
# already covered with its folder in front: ``cd "<its worktree>" && grep …`` or
# ``git -C "<its worktree>" status``. A rule never fits a chain, so each one waited for the person.
# Saying where to run, when that is the agent's own folder, changes nothing a rule decides: orq drops it,
# and a chain is allowed only when every one of its commands is.

#: what splits a chain; a command substitution, a backtick or a here-document makes it unreadable: no rule
_SEPARATORS = ("&&", "||", ";", "|")
_OPAQUE = re.compile(r"\$\(|`|<<")
_CD = re.compile(r"^(cd|chdir|set-location|sl|push-location|pushd|pop-location|popd)(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)
#: `-C` only in capitals: `git -c core.pager=x log` runs `x`, it does not name a folder
_GIT_C = re.compile(r"""^((?i:git(?:\.exe)?))\s+-C\s+("[^"]*"|'[^']*'|\S+)\s+(.*)$""")
#: the one argument of a `cd`, with PowerShell's name for it or not
_CD_ARG = re.compile(r"""(?:(-(?:path|literalpath))(?:\s*:\s*|\s+))?("[^"]*"|'[^']*'|[^\s"']+)""", re.IGNORECASE)
#: a redirection of a `cd` that writes nothing: it says nothing of where it goes
#: (in PowerShell `/dev/null` is a file, `C:\dev\null`: there only `$null` and `nul` are nowhere)
_CD_QUIET = {shell: re.compile(rf"(?:^|\s+)(?:\d?>{{1,2}}\s*(?:{null})|\d>&\d)(?=\s|$)", re.IGNORECASE)
             for shell, null in (("Bash", r"/dev/null|\$null|nul"), ("PowerShell", r"\$null|nul"))}
#: more folders than these where a chain may be: it is not followed
_MAX_PLACES = 16
#: writing to a file is not what a rule for a command allows: a command that redirects (but to null) is not covered
_REDIRECTS = {shell: re.compile(rf"(?<![0-9&])>{{1,2}}(?!\s*(?:{null})(?![^\s;&|)]))|[0-9]>{{1,2}}(?!&|\s*(?:{null})(?![^\s;&|)]))",
                                re.IGNORECASE)
              for shell, null in (("Bash", r"/dev/null|\$null|nul"), ("PowerShell", r"\$null|nul"))}
#: for whoever does not know the shell
_REDIRECT = _REDIRECTS["Bash"]


#: what only reads what a pipe hands it: after a ``|`` and naming no path, it changes nothing a rule decides
_FILTERS = {"head", "tail", "wc", "sort", "uniq", "cut", "tr", "grep", "rg", "findstr", "more", "less", "cat",
            "select-string", "sls", "select-object", "select", "measure-object", "measure", "where-object", "where",
            "?", "sort-object", "format-table", "ft", "format-list", "fl", "out-string", "out-host"}
#: ``name=value`` (sh) or ``$name = value`` (PowerShell); group 1 is a command run for its value, if any. Each shell runs
#: the other's: ``$x = 1`` runs what `x` holds in sh, and in PowerShell ``x = 1`` runs `x` and ``$x = calc`` runs `calc`
_ASSIGN = {
    "Bash": re.compile(r"""^[A-Za-z_]\w*=(?:"[^"$]*"|'[^']*'|[^\s"'$;&|]*)\s*$()"""),
    "PowerShell": re.compile(r"""^\$[A-Za-z_]\w*\s*=\s*(?:(?:"[^"$\u2018-\u201e]*"|'[^'\u2018-\u201e]*'|-?\d+(?:\.\d+)?)\s*$|(.+)$)"""),
}
_PATHISH = re.compile(r"(?:^|\s)(?:[A-Za-z]:[\\/]|/|\.\.|~)")


#: what sets where `orq` finds its rules and its data (paths.py), or which program a name is: never "a name for a literal" (sh)
#: (CDPATH and OLDPWD: where a `cd` goes; GIT_ and the programs git, sh or a pager open: orq exports some of them, and one
#: already exported reaches the next command; IFS: how sh cuts what a variable holds, exported or not). In PowerShell they are `$env:NAME`, and it takes any case
_NAMES = (r"(?:ORQ_\w+|GIT_\w+|CDPATH|OLDPWD|PATH|PATHEXT|COMSPEC|LOCALAPPDATA|APPDATA|HOME|USERPROFILE|XDG_DATA_HOME"
          r"|XDG_CONFIG_HOME|TEMP|TMP|TMPDIR|IFS|SHELL|PAGER|BASH_ENV|ENV|EDITOR|VISUAL|LESSOPEN|LESSCLOSE|SSH_ASKPASS"
          r"|PYTHONPATH|PYTHONSTARTUP|NODE_OPTIONS|LD_PRELOAD|LD_LIBRARY_PATH|DYLD_INSERT_LIBRARIES)")
_IDENTITY = re.compile(rf"^(?:{_NAMES}\+?=|(?i:\$(?:env:{_NAMES}|\{{env:{_NAMES}\}})\s*[-+*/%]?=))")
#: PowerShell takes the typographic quotes as the plain ones
_QUOTES = {"Bash": {"'": "'", '"': '"'},
           "PowerShell": {**dict.fromkeys("'\u2018\u2019\u201a\u201b", "'"), **dict.fromkeys('"\u201c\u201d\u201e', '"')}}
_TYPOGRAPHIC = "\u2018\u2019\u201a\u201b\u201c\u201d\u201e"
_HERE_STRING = re.compile(r"""@(['"\u2018-\u201e])[ \t]*(?:\r\n?|\n)""")
#: `--%` with something in its line that PowerShell hands over as it is and would be read here as a text or a comment
_VERBATIM = re.compile(r"""[-\u2013-\u2015]{2}%[^\r\n]*['"#\u2018-\u201e]""")
#: with its whole word: `<<E"x"`, `<<E\x` or `<<E$x` end somewhere else than at `E`
_HEREDOC = re.compile(r"""<<(-?)[ \t]*(['"]?)([\w.-]+)\2(?=[ \t\n;|&<>()]|\r?(?:\n|\Z))""")
#: what opens a text or a command of its own outside quotes: `$'it\'s'`, `$"x"`, `<(calc)`
_OPENS = re.compile(r"""\$['"\u2018-\u201e]|[<>]\(""")
#: the only ``${…}`` that is read, as one piece: in the others a quote or a `#` is not what it is outside, or runs something
_BRACED = re.compile(r"""\$\{[^\s{}()'"\\;|&<>\u2018-\u201e]*\}""")
#: after which PowerShell takes the braces of ``${x}`` for a block: `$${calc}`, `@${calc}`, and an option, at the start of a
#: word (`-m${calc}`) or right after something that ends one (`$x.y-m${calc}`, `2>&1-m${calc}`)
_NOT_BRACED = re.compile(r"[$@]$|(?:^|\s|[^\w./\\:=\s-]\S*)[-\u2013-\u2015][^\W\d]\S*$")


def split_chain(command: str, shell: str = "", computed: bool = False) -> list[str] | None:
    """The commands of a chain, split outside quotes; None when it cannot be read safely."""
    found = split_chain_seps(command, shell, computed)
    return None if found is None else [text for _, text in found]


def split_chain_seps(command: str, shell: str = "", computed: bool = False) -> list[tuple[str, str]] | None:
    """Like ``split_chain``, with the separator before each command ("" for the first; ``;`` for a new line or a
    single ``&``). ``shell``: the tool that will run it (``Bash``, ``PowerShell``); the two end a quoted text at
    different places, so without it both have to read the same. ``computed``: see ``_read_chain``."""
    if _OPAQUE.search(command):
        return None
    first, *rest = [_read_chain(command, one, computed=computed) for one in ([shell] if shell in SHELLS else SHELLS)]
    return first if all(other == first for other in rest) else None


def one_command(command: str, shell: str = "", computed: bool = False) -> bool:
    """Whether a text is a single command, with its here-document if it has one. What sh would compute inside it
    (``$(…)``) is for whoever asks to look at (``_CHAIN``). ``computed``: see ``_read_chain``."""
    reads = [_read_chain(command, one, heredoc=True, computed=computed) for one in ([shell] if shell in SHELLS else SHELLS)]
    return all(read is not None and len(read) == 1 for read in reads)


def _read_chain(command: str, shell: str, heredoc: bool = False, computed: bool = False,
                sends: list[int] | None = None) -> list[tuple[str, str]] | None:
    """The commands of a chain as one shell separates them, or None. A quote after a backslash or a ``^`` (outside
    quotes) is a letter for some shells and opens a text for others: not read. Comments and the body of a
    here-document are left out.

    PowerShell runs what is in a parenthesis or a block outside quotes, and in a ``$(…)`` also inside double ones, before
    or while it runs the command (``git status (calc)``, ``… | where { calc }``): not read either. ``computed``: read it
    all the same, for whoever looks for a command to refuse and not for one to allow. ``sends``: filled with where each
    ``>`` that redirects is (not one in a text, a comment or the body of a here-document)."""
    quotes, bash = _QUOTES[shell], shell == "Bash"
    parts: list[tuple[str, str]] = []
    current: list[str] = []
    docs: list[tuple[str, str]] = []        # the here-documents whose body starts at the next line
    quote, before = "", ""
    escaped = -1                            # the last character bash takes as a letter because of a backslash
    i, n = 0, len(command)

    def cut(sep: str) -> None:
        nonlocal before, current
        parts.append((before, "".join(current).strip()))
        before, current = sep, []

    while i < n:
        ch, after = command[i], command[i + 1:i + 2]
        if ch == "$" and after == "{" and quote != "'":
            braced = _BRACED.match(command, i)
            if braced is None or (not (bash or quote or computed) and _NOT_BRACED.search("".join(current))):
                return None
            current.append(braced[0])
            i = braced.end()
            continue
        if quote:
            if not (bash or computed) and quote == '"' and ch == "$" and after == "(":
                return None
            if bash and quote == '"' and ch == "\\" and after:
                current.append(ch + after)
                i += 2
                continue
            current.append(ch)
            if quotes.get(ch) == quote:
                quote = ""
            i += 1
            continue
        if ch in "\\^" and after in _QUOTES["PowerShell"] or _OPENS.match(command, i):
            return None
        if bash and "\r" in (ch, after) and command[i:i + 2] != "\r\n" and (ch == "\\" or ch == "\r" and after):
            return None                     # a letter for bash, which ends no line and continues none
        if bash and ch == "\\" and after:
            if after == "\n":               # the command goes on in the next line
                if current and current[-1][-1] in "$<>":
                    return None             # `$` and a quote below it are `$'`
                i += 2
                if current and not current[-1][-1].isspace():
                    escaped = i - 1         # `a\\` and `#b` below it are one word: no comment
                continue
            current.append(ch + after)
            escaped = i + 1
            i += 2
            continue
        if not computed and (re.match(r"\(\s*\)", command[i:]) if bash else ch in "(){}"):
            return None                     # (in sh, `git ()(calc)` makes `git` another thing for what comes after)
        if not bash and _VERBATIM.match(command, i):
            return None                     # what follows goes as it is up to the end of the line: its quotes open nothing
        if not bash and ch == "@" and after in quotes:
            here = _HERE_STRING.match(command, i)
            if here is None or (i and command[i - 1] not in " \t\r\n;|&"):
                return None                 # inside a word it opens a text like any other quote
            same = "".join(c for c, kind in quotes.items() if kind == quotes[here[1]])
            end = re.compile(rf"[\r\n][{same}]@").search(command, here.end() - 1)
            if end is None or (not computed and quotes[here[1]] == '"' and "$(" in command[i:end.end()]):
                return None
            current.append(command[i:end.end()])
            i = end.end()
            continue
        if ch in quotes:
            quote = quotes[ch]
            current.append(ch)
            i += 1
            continue
        last = command[i - 1] if i and i - 1 != escaped else "" if not i else "\\"
        if ch == "#" and not (last.isalnum() or (last and last in "_-./:=?%+~\\")):
            if last and last not in " \t\r\n;&|(":
                return None                 # `<#`, `$#`, `,#`: a comment for one of them, perhaps
            while i < n and command[i] not in "\r\n":
                i += 1
            continue
        if ch in "\r\n":
            if "".join(current).strip():
                cut(";")                    # (after a `|` or a `&&` it only goes on)
            i += 1
            if ch == "\n" and docs:
                for dash, word in docs:
                    body = re.compile(rf"^{chr(92) + 't*' if dash else ''}{re.escape(word)}\r?$", re.MULTILINE).search(command, i)
                    if body is None:
                        return None
                    i = body.end()
                docs = []
            continue
        if heredoc and command.startswith("<<", i) and not command.startswith("<<<", i):
            doc = _HEREDOC.match(command, i) if bash else None
            if doc is None:
                return None
            docs.append((doc[1], doc[3]))
            current.append(doc[0])
            i = doc.end()
            continue
        if command.startswith("<<<", i):
            current.append("<<<")
            i += 3
            continue
        if ch == "&" and after != "&":
            text = "".join(current)
            # `2>&1`, `&>`; and PowerShell's call operator, where a command starts: `& "x.exe"`, `$r = & "x.exe"`
            if last in ("<", ">") or after == ">" or not text.strip() or re.fullmatch(r"\s*\$\w+\s*=\s*", text):
                current.append(ch)
            else:
                cut(";")
            i += 1
            continue
        sep = next((s for s in _SEPARATORS if command.startswith(s, i)), None)
        if sep:
            i += len(sep)
            if sep == "|" and command.startswith("&", i) and not command.startswith("&&", i):
                i += 1                      # `|&`: a pipe that also takes the errors
            cut(sep)
            continue
        if ch == ">" and sends is not None:
            sends.append(i)
        current.append(ch)
        i += 1
    if quote or docs:
        return None
    parts.append((before, "".join(current).strip()))
    return [(sep, text) for sep, text in parts if text]


#: where a redirection writes no file: the null device or another stream. In sh `$null` is a variable
#: like any other, and `nul` a file (measured in Git Bash); in PowerShell `/dev/null` is one
_NOWHERE = {
    "Bash": re.compile(r">{1,2}(?:&?\s*/dev/null|&\s*(?:\d+|-))(?=[\s;&|<>)]|$)"),
    "PowerShell": re.compile(r">{1,2}(?:\s*(?:\$null|nul)|&\s*\d)(?=[\s;&|<>)]|$)", re.IGNORECASE),
}
#: git that prints a diff or a log takes `--output=<file>`
_GIT_PRINTS = {"diff", "log", "show", "diff-tree", "diff-index", "diff-files", "whatchanged", "range-diff", "reflog", "stash"}


def writes(command: str, shell: str) -> bool:
    """Whether a command, or one of a chain, sends what it prints to a file: a redirection (but to the null device or to
    another stream) or git's ``--output``. A command that cannot be read counts as one that does. A ``>`` inside a text
    (``git log --format='<%an>'``) is not a redirection."""
    sends: list[int] = []
    parts = _read_chain(command, shell, heredoc=True, sends=sends)
    if parts is None or any(_git_output(part) for _, part in parts):
        return True
    after = -1                              # up to where the last redirection was read (`>>` is one)
    for at in sends:
        if at < after:
            continue
        nowhere = _NOWHERE[shell].match(command, at)
        if nowhere is None:
            return True
        after = nowhere.end()
    return False


#: git's own options, before the subcommand, whose value may be the next word (also joined with ``=``)
_GIT_VALUED = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix", "--exec-path",
               "--attr-source"}
#: a word of a command with its quoted texts whole
_WHOLE = re.compile(r"""(?:"[^"]*"|'[^']*'|[^\s"'])+""")


def _git_call(words: list[str]) -> tuple[str, list[str]] | None:
    """The subcommand of a git command and what follows it; None when it is not git or has none."""
    if "--" in words and _bare(words[0]) != "git":
        words = words[words.index("--") + 1:]        # `orq lock run --name x -- git diff --output=f`
    words = words[1:] if words[:1] == ["&"] else words
    if not words or _bare(words[0]) != "git":
        return None
    at = 1
    while at < len(words) and words[at].startswith("-"):
        at += 2 if words[at] in _GIT_VALUED else 1
    return (words[at].lower(), words[at + 1:]) if at < len(words) else None


def _git_calls(part: str) -> list[tuple[str, list[str]]]:
    """The git a command calls, read with its quoted texts whole and also cut at every space: whoever looks for something
    to refuse looks in both."""
    part = re.sub(r"^\$\w+\s*=\s*", "", part)
    marks = re.compile(r"""["'\\`^\u2018-\u201e]""")
    reads = ([marks.sub("", word) for word in _WHOLE.findall(part)], marks.sub("", part).split())
    return [call for call in map(_git_call, reads) if call is not None]


def _git_options(args: list[str]) -> list[str]:
    """What git may read as options: up to ``--``, unless that ``--`` may be the value of the option before it
    (``git log --grep -- --output=f``)."""
    at = args.index("--") if "--" in args else len(args)
    return args if at and at < len(args) and args[at - 1].startswith("-") else args[:at]


def _prints_to_file(sub: str, args: list[str]) -> bool:
    return sub in _GIT_PRINTS and any(arg.startswith("--ou") for arg in _git_options(args))


def _git_output(part: str) -> bool:
    return any(_prints_to_file(sub, args) for sub, args in _git_calls(part))


#: git that only reads. Today an agy reader works on a copy made with `git archive` (no .git: these fail there with
#: "not a git repository", and its brief says which commit the copy is, so it does not need them); they are allowed
#: so that a reader on a folder with git, or `git -C` to its own copy if it ever has one, is not refused for nothing
_READ_GIT = {
    "log", "show", "diff", "grep", "status", "blame", "ls-files", "ls-tree",
    "cat-file", "rev-parse", "merge-base", "describe", "branch",
}
#: long options that run a program, write a file or read outside the folder, in any of them, each with the shortest prefix
#: that is not a common option's (``--text``, ``--no-indent-heuristic``): what an engine's rule looks for (``git_more``)
_GIT_RUNS = {"--output": "--ou", "--ext-diff": "--ext", "--textconv": "--textc", "--filters": "--filters", "--no-index": "--no-i",
             "--open-files-in-pager": "--op"}
#: which of those each subcommand takes (git refuses the others with an error, measured on 2.55): only these need the
#: rules that look for them with a quote in the middle (``git_quoted``). One that is not here gets them all
_GIT_TAKES = {**dict.fromkeys(("status", "ls-files", "ls-tree", "merge-base", "describe"), ()),
              **dict.fromkeys(("log", "show", "blame"), ("--output", "--ext-diff", "--textconv")),
              "diff": ("--output", "--ext-diff", "--textconv", "--no-index"),
              "grep": ("--textconv", "--no-index", "--open-files-in-pager")}
#: git's own, which only count before the subcommand (where no rule for reading fits): refused after it all the same
_GIT_OWN = ("--config-env", "--exec-path", "--git-dir", "--work-tree")
#: what only some subcommands take: `cat-file` has no other option with these prefixes
_GIT_MORE_OF = {"cat-file": ("--t", "--fi"), "blame": ("--con", "--ignore-revs"), "ls-files": ("--exclude-f", "--exclude-p")}
#: of those, the ones that read any file of the disk (``git blame --contents <file>``), with the shortest prefix that is
#: only theirs
_GIT_READS_FILE = {"blame": ("--con", "--ignore-revs"), "ls-files": ("--exclude-f", "--exclude-p")}
#: the short option that reads any file of the disk (the order of a diff, the patterns of a grep, the history of a blame,
#: what a listing leaves out), and for each subcommand: the ones that take what is left of their word (after them the
#: letter is a value: `-SfOo`) and the ones that may go before it in one word (`-pO<file>`), measured on git 2.55
_DIFF_ORDER = ("O", "SGLI", "abpqsuwzDRW")
_GREP_FLAGS = "acfhilnopqrvwzEFGHILPW0123456789"
_GIT_SHORT_FILE = {**dict.fromkeys(("diff", "log", "show", "diff-tree", "diff-index", "diff-files"), _DIFF_ORDER),
                   "grep": ("f", "eABCm", _GREP_FLAGS), "blame": ("S", "L", "bceflnpstw"), "ls-files": ("X", "x", "cdfikmostuvz")}
#: read-only flags for `git branch`; anything else (mutating flags like `-D`/`-m`/`-f`, or a bare name that
#: creates a branch) is refused
_BRANCH_FLAGS = {
    "-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose",
    "-av", "-va", "-avv", "-rv", "-vr", "-rvv",
    "--show-current", "--list", "-l", "--no-color", "--color", "--no-abbrev", "--abbrev",
    "--no-column", "--column", "-i", "--ignore-case",
}
#: options that take a separate value argument (or `=value`)
_BRANCH_OPT_VALUE = {
    "--contains", "--no-contains", "--merged", "--no-merged",
    "--points-at", "--format", "--sort",
}
#: options whose optional value in git is only accepted attached with `=` (PARSE_OPT_OPTARG);
#: a following bare word would be parsed by git as a branch name to create
_BRANCH_EQ_ONLY = {"--abbrev", "--color", "--column"}


def _safe_git_branch(args: list[str]) -> bool:
    """Whether a ``git branch`` call only lists or inspects branches (never creates, deletes, renames or edits)."""
    listing = False
    take_value = False
    for arg in args:
        low = arg.lower()
        if take_value:
            take_value = False
            continue                        # git takes the next word as the value, even `--list` (T-021)
        if arg.startswith("-"):
            if "=" in arg:
                opt, _ = low.split("=", 1)
                if opt in _BRANCH_OPT_VALUE or opt in _BRANCH_EQ_ONLY:
                    continue
                return False
            if low in _BRANCH_OPT_VALUE:
                take_value = True
                continue
            if low in _BRANCH_FLAGS and arg != "-L":
                if low in ("--list", "-l"):
                    listing = True
                continue
            return False
        if not listing:
            return False                    # positional arg without --list creates a branch
    return True


def safe_git_read(sub: str, args: list[str]) -> bool:
    """Whether a git subcommand that reads does only that with these words: no option that writes a file, runs a program,
    reads outside or changes a branch."""
    return sub in _READ_GIT and _only_reading_options(sub, args) and (sub != "branch" or _safe_git_branch(args))


def _only_reading_options(sub: str, args: list[str]) -> bool:
    for arg in _git_options(args):
        name = arg.lower().split("=", 1)[0]
        # git accepts any unambiguous prefix of a long option (T-021); `--text` is one of its own where a diff is printed
        if len(name) >= 3 and not (name == "--text" and sub in _GIT_PRINTS) and any(full.startswith(name) for full in (*_GIT_RUNS, *_GIT_OWN)):
            return False
        if sub == "grep" and arg.startswith("-") and not arg.startswith("--") and "O" in arg:
            return False                    # -O, -1Osh, -nO: opens what it finds in a program
        if name.startswith(_GIT_READS_FILE.get(sub, ())) or _short_file(sub, arg):
            return False
    return True


def _short_file(sub: str, arg: str) -> bool:
    """Whether an argument has the short option that reads a file (``_GIT_SHORT_FILE``), alone or behind others."""
    letter, valued, _ = _GIT_SHORT_FILE.get(sub, ("", "", ""))
    return bool(letter) and re.match(rf"-[^-{valued}]*{letter}", arg) is not None


def git_clusters(sub: str, refuse: bool = False, shell: str = "Bash") -> list[str]:
    """``_short_file`` for an engine whose rules compare text, some without case: what follows the subcommand, with a ``*``
    for anything. The letter counts at the start of a word or right behind one that may go before it. That also catches
    some words (`-p docs/report.py`): asked for, orq lets them through. ``refuse``: nobody will, so for a capital letter
    the word has to begin with one of those too, and what follows a long option is not caught (`--stat docs/report.py`); not
    for the `-X` of a listing, that no usual name has behind a small letter."""
    letter, _, before = _GIT_SHORT_FILE.get(sub, ("", "", ""))
    if not letter:
        return []
    if sub == "grep":                       # its `-O` opens what it finds in a program: `-nO`, and not `-n TODO`
        return list(dict.fromkeys([*_clusters(letter, before, False, shell), *_clusters("O", before, False, shell)]))
    return _clusters(letter, before, refuse and letter.isupper() and sub != "ls-files", shell)


def rule_quotes(shell: str) -> str:
    """What may break a word in two without ending it: in PowerShell a bar is only a letter."""
    return "\"'" if shell == "PowerShell" else "\"'\\"


def _clusters(letter: str, before: str, narrow: bool, shell: str) -> list[str]:
    # an option in quotes. After a tab, a hard space or a broken line it needs no rule of its own: Claude Code reads them
    # as a space, also a tab in a rule (`git diff*\t-*` is `git diff* -*`, which refused every option; measured on 2.1.358)
    quotes = rule_quotes(shell)
    out = [*(f"*{quote}-" for quote in quotes), f"* -{letter}", *(f"* -*{quote}{letter}" for quote in quotes)]
    # what only one of them reads: a line broken inside a word, and the typographic quotes, that nobody writes for git
    out += [f"*{quote}" for quote in _TYPOGRAPHIC] if shell == "PowerShell" else [f"* -*\\\n{letter}"]
    firsts = before if narrow else ("",)
    return [*out, *(f"* -{one}{letter}" for one in before if narrow),
            *(f"* -{first}*{one}{letter}" for first in firsts for one in before)]


def git_more(sub: str) -> tuple[str, ...]:
    """How the options ``safe_git_read`` refuses in a subcommand begin, for an engine whose rules compare text
    (adapters/claude.py ``write_rules``); a ``*`` stands for anything. Those of ``git branch`` are its short list."""
    return (*_GIT_RUNS.values(), *_GIT_MORE_OF.get(sub, ()))


def git_quoted(sub: str) -> tuple[str, ...]:
    """Those of ``git_more`` that the subcommand takes: the ones worth looking for with a quote in the middle."""
    return (*(_GIT_RUNS[option] for option in _GIT_TAKES.get(sub, _GIT_RUNS)), *_GIT_MORE_OF.get(sub, ()))


def _leads_out(arg: str, roots: list[Path]) -> bool:
    return (re.match(r"[A-Za-z]:|[\\/~]", arg) is not None or ".." in re.split(r"[\\/]", arg)) \
        and not (roots and inside(arg, roots[0], roots))


def _shell_words(command: str, shell: str) -> list[tuple[str, str]]:
    """The words of one command, each as its text and as what the shell still reads in it: the same length, with a
    ``\0`` for each letter a quote or a bar makes a plain one. A redirection to nowhere is left out."""
    bash, quotes = shell != "PowerShell", _QUOTES["PowerShell" if shell == "PowerShell" else "Bash"]
    nowhere = _NOWHERE["Bash" if bash else "PowerShell"]
    words: list[tuple[str, str]] = []
    text = live = quote = ""
    open_word = False
    i = 0
    while i < len(command):
        ch, after = command[i], command[i + 1:i + 2]
        i += 1
        if quote:
            if quotes.get(ch) == quote:
                quote = ""
            elif bash and quote == '"' and ch == "\\" and after and after in '$`"\\\n':
                text, live, i = text + after, live + "\0", i + 1
            else:
                text, live = text + ch, live + (ch if quote == '"' and ch in "$`" else "\0")
            continue
        if ch in quotes:
            quote, open_word = quotes[ch], True
            continue
        sent = nowhere.match(command, i - 1) if ch == ">" else None
        if ch.isspace() or sent:
            if open_word and not (sent and re.fullmatch(r"\d|[*&]", live)):
                words.append((text, live))
            text, live, open_word = "", "", False
            i = sent.end() if sent else i
            continue
        open_word = True
        if bash and ch == "\\" and after:
            text, live, i = text + after, live + "\0", i + 1
        else:
            text, live = text + ch, live + ch
    return [*words, (text, live)] if open_word else words


def _braces(live: str) -> bool:
    """Whether sh makes several words of this one: ``{a,b}``, ``{1..3}``, and also ``{a},b}``; not ``HEAD@{1}..HEAD``."""
    depth = 0
    for i, ch in enumerate(live):
        depth += (ch == "{") - (ch == "}" and depth > 0)
        if depth and live.startswith("..", i):
            return True
    return "," in live[live.find("{"):] if "{" in live else False


def _shell_makes(command: str, shell: str) -> bool:
    """Whether the shell makes any word of a git command out of something else, so that what git gets is not what is read
    here: a variable, a brace, a backtick, a ``~`` that opens a word, or a wildcard that may give an option or, in a
    diff, files outside. ``HEAD~1``, ``HEAD^``, ``HEAD@{1}``, ``a..b`` and ``-- *.py`` are what they look like."""
    words = _shell_words(command, shell)
    call = _git_call([text for text, _ in words])
    sub, args = call or ("", [text for text, _ in words])
    first = len(words) - len(args)
    options = first + len(_git_options(args))
    for at, (text, live) in enumerate(words):
        if re.search(r"[$`]", live) or live.startswith("~") or _braces(live):
            return True
        if shell == "PowerShell" and (re.match(r"@[\w:?]", live) or re.match(r"[-\u2013-\u2015]{2}%", live)):
            return True                     # `@x` hands over what a list holds, and after `--%` a `%x%` is a variable
        glob = re.search(r"[*?\[]", live)
        if glob is None or at < first:
            continue
        if at < options and (glob.start() == 0 or text.startswith("-")):
            return True                     # there may be a file called `--output=x`
        if sub == "diff" and (_leads_out(text, []) or re.search(r"(?:^|[\\/])\.[^\\/]*[*?\[]", text)):
            return True                     # `../*` gives two files outside, and `.?` may be `..`
    return False


def reads_git(command: str, shell: str, roots: list[Path]) -> bool:
    """Whether a command a rule for reading git would let through (``git diff*``, ``git branch*``) only reads, in the
    folders of the agent; what is not git is not looked at. Not when the shell makes any of its words (``_shell_makes``)."""
    command = re.sub(r"^\$\w+\s*=\s*", "", command)
    argv = lanzamiento.argv_of(command, shell or "Bash")
    known = _git_call(argv) if argv else None
    calls = [known] if known else _git_calls(command)
    if calls and _shell_makes(command, shell):
        return False
    return _calls_read(calls, roots)


def reads_git_words(argv: list[str], roots: list[Path]) -> bool:
    """``reads_git`` of words that no shell reads again: the ones an ``orq lock run`` was given."""
    call = _git_call(argv)
    return call is not None and _calls_read([call], roots)


def rule_covers_words(rule: str, tool: str, argv: list[str], text: str, roots: list[Path]) -> bool:
    """Whether a rule covers these words (``text``: written as one command), as ``Permissions.allowed`` reads a command:
    one for reading git, only what reads; and git's ``--output``, only one that names it."""
    if not matches(rule, tool, {"command": text}, split=True):
        return False
    if _reading_git_rule(rule) and not reads_git_words(argv, roots):
        return False
    call = _git_call(argv)
    return "--ou" in rule or call is None or not _prints_to_file(*call)


def _calls_read(calls: list[tuple[str, list[str]]], roots: list[Path]) -> bool:
    for sub, args in calls:
        if not safe_git_read(sub, args):
            return False
        paths = [arg for arg in args if arg != "--" and not arg.startswith("-")]
        if sub == "diff" and len(paths) > 1 and any(_leads_out(arg, roots) for arg in paths):
            return False                    # with a path outside, git compares files as with --no-index
    return True


def reading_branch_rule(rule: str) -> bool:
    """Whether a rule lets branches be read, whatever follows (``git branch*``, ``git branch --list*``)."""
    return _reading_git_rule(rule) and (reading_head(rule) or "").split()[1:2] == ["branch"]


def _reading_git_rule(rule: str) -> bool:
    """Whether a rule lets git be read and no more: ``git branch*``, and not ``git branch -D*``, which names what it
    changes, nor ``git *``, which is for any git."""
    found = re.fullmatch(r"(\w+)\((.*?)(?::|\s+)?\*\)", rule.strip())
    call = _git_call(found[2].replace("*", " ").split()) if found and found[1] in SHELLS else None
    return call is not None and safe_git_read(*call)


def reading_head(rule: str) -> str | None:
    """What a rule that lets something be read without asking begins with (``Bash(git status*)`` -> ``git status``), or
    None for any other rule."""
    from .agy_hook import _READ_HEADS

    found = re.fullmatch(r"(\w+)\((.*?)(?::|\s+)?\*\)", rule.strip())
    if not found or found[1] not in SHELLS or "*" in found[2]:
        return None
    words = found[2].split()
    if not words:
        return None
    reads = len(words) > 1 and words[1].lower() in _READ_GIT if _bare(words[0]) == "git" else _bare(words[0]) in _READ_HEADS
    return found[2] if reads else None


#: what writes to a file what a pipe hands it
_WRITERS = {"tee", "tee-object", "out-file", "set-content", "sc", "add-content", "ac", "export-csv", "epcsv", "export-clixml"}


def _starts_as_reading(sub: str, args: list[str]) -> bool:
    """Whether the text of a rule for reading git may cover this call: also ``git diff*`` a ``git difftool``, which runs a
    program, or a ``git diff-tree --ext-diff``, which does more than read (a plain ``git diff-tree HEAD`` does not)."""
    return sub in _READ_GIT or sub == "difftool" or (sub.startswith("diff-") and not _only_reading_options(sub, args))


def reading_that_writes(rules: list[str], command: str, shell: str) -> bool:
    """Whether a command starts as a rule for reading says and yet writes a file, or does more than read with git: an
    engine that compares the rule with the start of the text would let it through."""
    command = command.strip()
    if not any(head and command.lower().startswith(head.lower()) for head in map(reading_head, rules)):
        return False
    return writes(command, shell) or any(
        _bare(part.split()[0]) in _WRITERS or (any(_starts_as_reading(*call) for call in _git_calls(part))
                                               and not reads_git(part, shell, []))
        for part in split_chain(command, shell) or [])


def _filter_writes(part: str, shell: str) -> bool:
    """Whether a filter after a ``|`` writes a file or runs a program with the options it has: ``sort -o f``,
    ``uniq - f``, ``rg --pre x``."""
    from .agy_hook import _positionals, _safe_sort, _short_flags

    head = _bare(part.split()[0])
    if head not in ("sort", "uniq", "rg", "less"):
        return False
    argv = lanzamiento.argv_of(part, shell or "Bash")
    if argv is None:
        return True
    args = argv[1:]
    if head == "sort":
        if shell == "PowerShell" and part.split()[0].lower() == "sort":      # Sort-Object, with its `-Property`
            return any(re.match(r"-\w{0,2}o$|-o[^u]|--[oc]", arg, re.IGNORECASE) for arg in args)
        return not _safe_sort(args)
    if head == "uniq":
        return _positionals(args) > 1
    if head == "less":
        return any(arg.startswith(("+", "--")) or (arg.startswith("-") and "o" in arg.lower()) for arg in args)
    return "z" in _short_flags(args) or any(arg.startswith(("--pre", "--search-zip", "--hostname-bin")) for arg in args)


def _unquote(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def _norm(path: str) -> str:
    text = re.sub(r"^/([A-Za-z])/", r"\1:/", path.replace("\\", "/"))      # Git Bash: /c/Users -> c:/Users
    return os.path.normcase(os.path.normpath(text))


def inside(path: str, cwd: Path, roots: list[Path]) -> bool:
    """Whether a folder a command names is the agent's own (its folder or below), or the folder's bare name."""
    raw = _unquote(path)
    if not raw or any(c in raw for c in "$%~"):
        return False                        # a variable: nobody knows where it points
    if raw == cwd.name:
        return True                         # `git -C "T-012"`: the agent names its own folder
    target = raw if re.match(r"^(?:[A-Za-z]:[\\/]|/[A-Za-z]/|[\\/])", raw) else str(cwd / raw)
    norm = _norm(target)
    for root in roots:
        base = _norm(str(root))
        if norm == base or norm.startswith(base.rstrip(os.sep) + os.sep):
            return True
    return False


def _own_folder(text: str, places: list[str], roots: list[Path], shell: str, literal: bool = False) -> list[str] | None:
    """Where a folder named in a command is, from each of the ``places`` the chain may be in; None unless it is the
    agent's own from all of them, or when the shell may make another path of what is written."""
    quoted = len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'"
    raw = text[1:-1] if quoted else text
    if not raw or raw == "+" or re.match(r"[-\u2013-\u2015]", raw) or re.search(r"[\"'`<>|\u2018-\u201e]", raw):
        return None                         # an option, `cd -`, or a quote inside a word (`'..'/x`)
    if not quoted and (re.search(r"[{}(),;&]|^@", raw) or (shell != "PowerShell" and "\\" in raw)):
        return None                         # what a shell expands; and the bar that sh drops (`.\\./x`)
    if re.search(r"[*?\[]", raw) and not (literal or (quoted and shell == "Bash")):
        return None                         # `.?` is `..` too
    if ":" in re.sub(r"^[A-Za-z]:[\\/]", "", raw) or (shell == "PowerShell" and re.match(r"/[A-Za-z](?:/|$)", raw)):
        return None                         # `env:`, `C:x`, `x::y`; and `/c/x` is a drive only in Git Bash
    if any(len(seg) > 2 - (" " in seg) and not seg.strip(" .") for seg in re.split(r"[\\/]", raw)):
        return None                         # `.. ` and `...`: Windows drops what ends a name
    real = [os.path.normcase(os.path.realpath(_norm(str(root)))) for root in roots]
    out = []
    for place in places:
        if not inside(raw, Path(place), roots):
            return None
        target = _norm(raw if re.match(r"^(?:[A-Za-z]:[\\/]|[\\/])", raw) else os.path.join(place, raw))
        there = os.path.normcase(os.path.realpath(target))      # a link inside the folder may lead out of it
        if not any(there == base or there.startswith(base.rstrip(os.sep) + os.sep) for base in real):
            return None
        out.append(target)
    return out


def _moved(name: str, rest: str, places: list[str], roots: list[Path], shell: str) -> list[str] | None:
    """The places a chain may be in after a ``cd``, or None when it may leave the agent's folder. The ones before it stay:
    a ``cd`` that fails moves nothing, and what follows a ``;`` runs all the same."""
    rest = _CD_QUIET["PowerShell" if shell == "PowerShell" else "Bash"].sub("", rest or "").strip()
    if shell != "Bash":
        rest = re.sub(r"^/d\s+", "", rest, flags=re.IGNORECASE)
    found = _CD_ARG.fullmatch(rest)
    if name.lower() in ("popd", "pop-location") or not found or (found[1] and shell == "Bash"):
        return None                         # back to a folder from before, home, or something that is not one path
    there = _own_folder(found[2], places, roots, shell, literal=(found[1] or "").lower() == "-literalpath")
    if there is None:
        return None
    places = list(dict.fromkeys([*places, *there]))
    return places if len(places) <= _MAX_PLACES else None


def plain_commands(command: str, cwd: Path, roots: list[Path], shell: str = "", computed: bool = False) -> list[str] | None:
    """The commands a chain runs, without the ones that only say where (into the agent's own folder), with
    ``git -C <its folder>`` as plain ``git`` and with what an ``orq lock run`` runs instead of it (core/lanzamiento.py).
    None when the chain cannot be read safely (``computed``: see ``_read_chain``) or may leave that folder: each folder is
    judged from where the ``cd`` before it leave the chain."""
    parts = split_chain_seps(command.strip(), shell, computed)
    if parts is None:
        return None
    out = []
    places = [str(cwd)]
    for sep, part in parts:
        if _IDENTITY.match(part):
            return None                     # what comes after it is not what a rule says
        assigned = _ASSIGN[shell].match(part) if shell in SHELLS else None
        if assigned:
            if not assigned[1]:
                continue                    # `f="medida.md"`: a name for a literal runs nothing
            part = assigned[1]              # `$r = powershell.exe …`: what runs is the command
        if shell == "PowerShell" and re.fullmatch(r"\$[A-Za-z_]\w*", part):
            continue                        # `$r`: shows what a variable holds (sh runs it)
        inner = part
        try:
            while (order := lanzamiento.order_of(inner)) is not None:
                inner = order[0]
        except lanzamiento.Unreadable:
            return None
        if inner != part:
            git = _GIT_C.match(inner)
            if git and _own_folder(git[2], places, roots, shell) is None:
                return None
            out.append(f"{git[1]} {git[3]}" if git else inner)
            continue                        # it is a program, never a `cd` or a filter of what came before
        words = part.split()
        if sep == "|" and out and _bare(words[0]) in _FILTERS and not _PATHISH.search(part) \
                and not _REDIRECTS.get(shell, _REDIRECT).search(part) and not _filter_writes(part, shell):
            continue                        # `… | head -20`: reads only what the command before it printed
        found = _CD.match(part)
        if found:
            moved = _moved(found[1], found[2], places, roots, shell)
            if moved is None:
                return None                 # moving somewhere else first: what follows runs there
            places = moved
            continue
        git = _GIT_C.match(part)
        if git:
            if _own_folder(git[2], places, roots, shell) is None:
                return None
            part = f"{git[1]} {git[3]}"
        out.append(part)
    return out


#: an absolute path inside a command or a file argument (Windows or POSIX)
_ABS = re.compile(r"""(?:[A-Za-z]:[\\/]|\\\\|/(?:home|Users|tmp|var|mnt|opt|srv)/)[^\s"'`,;|]*""")
OUTSIDE = "fuera del proyecto: "


def _tail(path: str, parts: int = 2) -> str:
    pieces = [p for p in re.split(r"[\\/]+", path) if p]
    return ("…/" if len(pieces) > parts else "") + "/".join(pieces[-parts:])


def short_path(path: str, roots=()) -> str:
    """A file the person reads on a phone: relative to the project when it is inside it, else marked as
    outside with its last two parts. The full path stays in the request the agent made (a notice used to
    carry a whole absolute path, such as «C:\\Users\\...\\reservas\\src\\pagos\\webhook.ts»)."""
    text = str(path or "").strip()
    if not _ABS.match(text):
        return text
    for root in roots:
        try:
            relative = Path(text).resolve().relative_to(Path(root).resolve())
            return relative.as_posix() or "."
        except (OSError, ValueError):
            continue
    return OUTSIDE + _tail(text)


def describe(tool: str, data: dict, roots=()) -> str:
    """What the agent wants, in one short line: paths relative to the project, a command's paths by name."""
    for key in ("command", "file_path", "url", "query", "pattern", "path"):
        if data.get(key):
            text = " ".join(str(data[key]).split())
            if key == "command":
                text = _ABS.sub(lambda m: [p for p in re.split(r"[\\/]+", m.group(0)) if p][-1], text)
            elif key in ("file_path", "path"):
                text = short_path(text, roots)
            return text if len(text) <= 300 else text[:299] + "…"
    return json.dumps(data, ensure_ascii=False)[:300]


def worth_saying(why: str, what: str) -> bool:
    """An agent's «what for» that is only the path again (or one bare token) says nothing."""
    plain = why.strip().replace("\\", "/")
    return bool(plain) and " " in plain and plain not in what.replace("\\", "/")


class Permissions:
    """Answers the permission requests of a hub's agents."""

    def __init__(self, state_dir: Path, decisions: DecisionStore) -> None:
        self.file = state_dir / "permisos.json"
        self.decisions = decisions
        self.wait_s = WAIT_S
        #: who else hears of a new request (core/maestro_permits.py sets it when the Maestro may answer)
        self.tell = None

    # -- lasting rules -------------------------------------------------------

    def rules(self) -> list[str]:
        try:
            data = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [str(r) for r in data.get("allow", []) if r and safe_rule(str(r))]

    def grant(self, rule: str) -> None:
        from .mailbox import atomic_write_text

        rules = self.rules()
        if rule not in rules:
            rules.append(rule)
            self.file.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self.file, json.dumps({"allow": rules}, indent=2, ensure_ascii=False))

    def allowed(self, tool: str, data: dict, spec: RunSpec | None = None, lasting: bool = True) -> str | None:
        """The rule that allows this request, if one does: a lasting rule of this project, or one of the rules
        the agent was launched with (``spec.allowed_tools``: the profile's ``author_allowed_tools``...).
        A shell chain is allowed when each of its commands is, once a ``cd`` into the agent's own folder and
        ``git -C <its folder>`` are read as what they are; never when one of them is denied or writes a file.
        That holds for a command alone too, unless the rule itself names where it writes (``npm test > salida.txt*``).
        A rule for reading git (``git branch*``) covers only what reads (``reads_git``), not ``git branch -D x``.
        ``lasting``: False to look only at the rules it was launched with, the ones ``orq lock run`` knows."""
        # the rules the agent was launched with were written by the person (the profile) or by orq: trusted as
        # they are; only the lasting ones added by «Permitir siempre» are kept to a narrow form (safe_rule)
        rules = (self.rules() if lasting else []) + ([r for r in spec.allowed_tools if r] if spec else [])
        # a rule for `orq` says nothing of what an `orq lock run` runs: only what is inside is looked at
        text = str(data.get("command") or "")
        wrapped = tool in SHELLS and lanzamiento.is_run(text, tool)
        sent = tool in SHELLS and writes(text, tool)
        roots = self.own_roots(spec) if spec and tool in SHELLS else []

        def covers(rule: str, one: dict, split: bool = False) -> bool:
            return matches(rule, tool, one, split) and (not _reading_git_rule(rule)
                                                        or reads_git(str(one.get("command") or ""), tool, roots))

        found = None if wrapped else next((rule for rule in rules if covers(rule, data)
                                           and (not sent or rule == tool or ">" in rule or "--ou" in rule)), None)
        if found or spec is None or tool not in SHELLS or sent:
            return found
        plain = plain_commands(text, Path(spec.cwd), roots, tool)
        if not plain:
            return None
        if spec.mode == MODE_MAESTRO:       # what it runs without asking: Claude Code asks for some of it (lanzamiento.ASK)
            rules = rules + lanzamiento.allowed_rules(spec)
        used = []
        for command in plain:
            if _REDIRECTS[tool].search(command) and plain != [text.strip()]:
                return None                 # (alone, ``writes`` has read it: that `>` is in a text)
            one = {**data, "command": command}
            if any(matches(rule, tool, one, split=True) for rule in spec.denied_tools):
                return None
            rule = next((r for r in rules if covers(r, one, split=True)), None)
            if rule is None:
                return None
            used.append(rule)
        return " + ".join(dict.fromkeys(used))

    def barred(self, tool: str, data: dict, spec: RunSpec) -> str | None:
        """The rule that denies a command inside an ``orq lock run``: the engine refuses it without asking when it is
        launched alone, and does not see it in there."""
        command = str(data.get("command") or "")
        if tool not in SHELLS or not lanzamiento.is_run(command, tool):
            return None
        rules = lanzamiento.denied_rules(spec)
        plain = plain_commands(command, Path(spec.cwd), self.own_roots(spec), tool, computed=True) or []
        return next((rule for one in plain if (rule := lanzamiento.denied_by(rules, one, lanzamiento.argv_of(one, tool)))),
                    None)

    def own_roots(self, spec: RunSpec) -> list[Path]:
        """The folders an agent may name as its own: its working folder; for the Maestro, also the tickets'."""
        roots = [Path(spec.cwd)]
        if spec.role == "maestro":
            from .worktrees import bases, profile_of

            state = self.file.parent
            # agy's Maestro runs in another folder: its project comes in ORQ_PROJECT (core/caller.py stamp)
            profile = profile_of(state, spec.cwd, os.environ.get("ORQ_PROJECT"))
            roots += bases(profile) if profile is not None else [state / "worktrees"]
        return roots

    # -- one request ---------------------------------------------------------

    async def _plan(self, spec: RunSpec, data: dict, note) -> dict:
        """``/plan`` (core/slash.py): leaving plan mode is the person's approval of the plan, never a rule."""
        from . import slash
        from .models import Decision

        decision = Decision(id=self.decisions.next_id("D"), question=slash.plan_question(str(data.get("plan") or "")),
                            options=[slash.APPROVE, slash.KEEP_PLANNING], recommended=slash.APPROVE, kind="plan",
                            asked_by=spec.agent_id, tickets=[spec.ticket_id] if spec.ticket_id else [])
        self.decisions.save(decision)
        note(f"{decision.id}: el {spec.role} propone un plan y espera tu aprobación")
        answer = await self._wait(decision.id)
        self._applied(decision.id)
        if answer == slash.APPROVE:
            return {"behavior": "allow", "updatedInput": data}
        return {"behavior": "deny", "message": slash.plan_refused(answer)}

    async def ask(self, spec: RunSpec, request: dict, note=lambda text: None) -> dict:
        """The answer for one ``can_use_tool`` request: ``{"behavior": "allow"|"deny", ...}``."""
        tool = str(request.get("tool_name") or "?")
        data = request.get("input") if isinstance(request.get("input"), dict) else {}
        if tool == "ExitPlanMode":
            return await self._plan(spec, data, note)
        who = f"{spec.role} de {spec.ticket_id}" if spec.ticket_id else spec.role
        roots = [spec.cwd, *[Path(r) for r in request.get("roots") or [] if r]]
        what = describe(tool, data, roots)
        barred = self.barred(tool, data, spec)
        if barred:
            note(f"Denegado por la regla {barred}: {who} pide {tool} {what}")
            return {"behavior": "deny", "message": f"La regla {barred} deniega esa orden, también dentro de orq lock run. No "
                                                   f"busques un rodeo; si sin ella no puedes terminar, dilo al empezar tu "
                                                   f"respuesta con `{PERMISSION_MARK} ...`."}
        launches, unclear = [], False
        if tool in SHELLS:
            try:
                launches = lanzamiento.launches(str(data.get("command") or ""), tool)
            except lanzamiento.Unreadable:
                unclear = True
        if unclear and not self.allowed(tool, data, spec, lasting=False):
            # `orq lock run` would refuse it whatever is answered: it runs only the exact words that were approved
            note(f"Denegado sin preguntar: {who} pide un orq lock run que no se puede leer: {what}")
            return {"behavior": "deny", "message": lanzamiento.HOW}
        rule = self.allowed(tool, data, spec)
        if rule and any(map(lanzamiento.reads_again, launches)):
            rule = None                     # a rule for its first words says nothing of the command after its `&`
        if rule:
            lanzamiento.vouch(spec.agent_id, launches)
            note(f"Permiso concedido por la regla {rule}: {who} usa {tool} {what}")
            return {"behavior": "allow", "updatedInput": data}
        why = str(request.get("description") or request.get("decision_reason") or "").strip()
        why = " ".join(why.split()) if worth_saying(why, what) else ""
        lasting = rule_for(tool, data, Path(spec.cwd), self.own_roots(spec))
        question = (f"{who} ({spec.engine}:{spec.model}) pide usar {tool}: {what}"
                    + (f"\nPara qué: {why}" if why else "")
                    + (f"\n«{ALWAYS}» añade la regla {lasting}." if lasting else ""))
        from .models import Decision

        decision = Decision(id=self.decisions.next_id("D"), question=question,
                            options=OPTIONS if lasting else [ALLOW, DENY], kind="permiso",
                            asked_by=spec.agent_id, tickets=[spec.ticket_id] if spec.ticket_id else [],
                            request={"tool": tool, "input": data, "cwd": str(spec.cwd), "ticket": spec.ticket_id,
                                     # the rule «Permitir siempre» grants (self.grant below), for whoever writes it down
                                     **({"rule": lasting} if lasting else {})})
        self.decisions.save(decision)
        note(f"{decision.id}: {who} pide permiso para {tool} {what}")
        if self.tell is not None:
            try:
                self.tell(decision)
            except Exception:
                pass                        # the person still sees it
        answer = await self._wait(decision.id)
        by, why_answer = self._who_answered(decision.id)
        if by.startswith("maestro"):
            verb = "permitido" if answer in (ALLOW, ALWAYS) else "rechazado"
            note(f"{decision.id}: {verb} por el Maestro: {who} usa {tool} {what}"
                 + (f" ({why_answer})" if why_answer else ""))
        if answer in (ALLOW, ALWAYS):
            if answer == ALWAYS and lasting:
                self.grant(lasting)
            self._applied(decision.id)
            lanzamiento.vouch(spec.agent_id, launches, by=lanzamiento.ANSWERED)
            return {"behavior": "allow", "updatedInput": data}
        self._applied(decision.id)
        if answer is None:
            message = ("Nadie contestó a tiempo a tu petición de permiso. No lo reintentes: entrega lo que tengas y "
                       f"empieza tu respuesta con `{PERMISSION_MARK} {tool} {describe(tool, data)[:120]}`.")
        elif by.startswith("maestro"):
            message = (f"El Maestro rechazó este permiso{': ' + why_answer if why_answer else ''}. No lo reintentes ni "
                       f"busques un rodeo; si sin él no puedes terminar, dilo al empezar tu respuesta con "
                       f"`{PERMISSION_MARK} ...`.")
        else:
            message = (f"La persona rechazó este permiso ({answer}). No lo reintentes ni busques un rodeo; si sin él no "
                       f"puedes terminar, dilo al empezar tu respuesta con `{PERMISSION_MARK} ...`.")
        return {"behavior": "deny", "message": message}

    async def _wait(self, decision_id: str) -> str | None:
        import asyncio

        from .mailbox import MailboxError

        deadline = time.monotonic() + self.wait_s
        while time.monotonic() < deadline:
            try:
                decision = self.decisions.get(decision_id)
            except MailboxError:
                return None
            if decision.state != "asked" and decision.answer:
                return decision.answer.strip()
            await asyncio.sleep(1.0)
        return None

    def _who_answered(self, decision_id: str) -> tuple[str, str]:
        from .mailbox import MailboxError

        try:
            decision = self.decisions.get(decision_id)
        except MailboxError:
            return "", ""
        return decision.answered_by, decision.answer_note

    def _applied(self, decision_id: str) -> None:
        from .mailbox import MailboxError

        try:
            decision = self.decisions.get(decision_id)
        except MailboxError:
            return
        if decision.state == "asked":
            decision.answer = decision.answer or "sin respuesta"
        decision.state = "applied"
        self.decisions.save(decision)
