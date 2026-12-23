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

import asyncio
import json
import os
import re
import time
from pathlib import Path

from . import lanzamiento
from ..adapters.base import MODE_MAESTRO, RunSpec
from .context import PERMISSION_MARK
from .mailbox import DecisionStore, MailboxError, atomic_write_text
from .models import Decision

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
_CD = re.compile(r"^(?:cd|chdir|set-location|sl|pushd)(?:\s+/d)?\s+(.+)$", re.IGNORECASE)
_GIT_C = re.compile(r"""^(git(?:\.exe)?)\s+-C\s+("[^"]*"|'[^']*'|\S+)\s+(.*)$""", re.IGNORECASE)
#: writing to a file is not what a rule for a command allows: a command that redirects (but to null) is not covered
_REDIRECT = re.compile(r"(?<![0-9&])>{1,2}(?!\s*(?:/dev/null|\$null|nul)(?![^\s;&|)]))|[0-9]>{1,2}(?!&|\s*(?:/dev/null|\$null|nul)(?![^\s;&|)]))",
                       re.IGNORECASE)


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
_IDENTITY = re.compile(r"^(?:ORQ_\w+|PATH|PATHEXT|COMSPEC|LOCALAPPDATA|APPDATA|HOME|USERPROFILE|XDG_DATA_HOME)=")
#: PowerShell takes the typographic quotes as the plain ones
_QUOTES = {"Bash": {"'": "'", '"': '"'},
           "PowerShell": {**dict.fromkeys("'\u2018\u2019\u201a\u201b", "'"), **dict.fromkeys('"\u201c\u201d\u201e', '"')}}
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


def _read_chain(command: str, shell: str, heredoc: bool = False, computed: bool = False) -> list[tuple[str, str]] | None:
    """The commands of a chain as one shell separates them, or None. A quote after a backslash or a ``^`` (outside
    quotes) is a letter for some shells and opens a text for others: not read. Comments and the body of a
    here-document are left out.

    PowerShell runs what is in a parenthesis or a block outside quotes, and in a ``$(…)`` also inside double ones, before
    or while it runs the command (``git status (calc)``, ``… | where { calc }``): not read either. ``computed``: read it
    all the same, for whoever looks for a command to refuse and not for one to allow."""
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
        current.append(ch)
        i += 1
    if quote or docs:
        return None
    parts.append((before, "".join(current).strip()))
    return [(sep, text) for sep, text in parts if text]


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


def plain_commands(command: str, cwd: Path, roots: list[Path], shell: str = "", computed: bool = False) -> list[str] | None:
    """The commands a chain runs, without the ones that only say where (into the agent's own folder), with
    ``git -C <its folder>`` as plain ``git`` and with what an ``orq lock run`` runs instead of it (core/lanzamiento.py).
    None when the chain cannot be read safely (``computed``: see ``_read_chain``)."""
    parts = split_chain_seps(command.strip(), shell, computed)
    if parts is None:
        return None
    out = []
    for sep, part in parts:
        if _IDENTITY.match(part):
            return None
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
            if git and not inside(git[2], cwd, roots):
                return None
            out.append(f"{git[1]} {git[3]}" if git else inner)
            continue                        # it is a program, never a `cd` or a filter of what came before
        words = part.split()
        if sep == "|" and out and _bare(words[0]) in _FILTERS and not _PATHISH.search(part) \
                and not _REDIRECT.search(part):
            continue                        # `… | head -20`: reads only what the command before it printed
        found = _CD.match(part)
        if found:
            if inside(found[1], cwd, roots):
                continue
            return None                     # moving somewhere else first: what follows runs there
        git = _GIT_C.match(part)
        if git:
            if not inside(git[2], cwd, roots):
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
        ``lasting``: False to look only at the rules it was launched with, the ones ``orq lock run`` knows."""
        # the rules the agent was launched with were written by the person (the profile) or by orq: trusted as
        # they are; only the lasting ones added by «Permitir siempre» are kept to a narrow form (safe_rule)
        rules = (self.rules() if lasting else []) + ([r for r in spec.allowed_tools if r] if spec else [])
        # a rule for `orq` says nothing of what an `orq lock run` runs: only what is inside is looked at
        wrapped = tool in SHELLS and lanzamiento.is_run(str(data.get("command") or ""), tool)
        found = None if wrapped else next((rule for rule in rules if matches(rule, tool, data)), None)
        if found or spec is None or tool not in SHELLS:
            return found
        plain = plain_commands(str(data.get("command") or ""), Path(spec.cwd), self.own_roots(spec), tool)
        if not plain:
            return None
        if spec.mode == MODE_MAESTRO:       # what it runs without asking: Claude Code asks for some of it (lanzamiento.ASK)
            rules = rules + lanzamiento.allowed_rules(spec)
        used = []
        for command in plain:
            if _REDIRECT.search(command):
                return None
            one = {**data, "command": command}
            if any(matches(rule, tool, one, split=True) for rule in spec.denied_tools):
                return None
            rule = next((r for r in rules if matches(r, tool, one, split=True)), None)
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
        try:
            decision = self.decisions.get(decision_id)
        except MailboxError:
            return "", ""
        return decision.answered_by, decision.answer_note

    def _applied(self, decision_id: str) -> None:
        try:
            decision = self.decisions.get(decision_id)
        except MailboxError:
            return
        if decision.state == "asked":
            decision.answer = decision.answer or "sin respuesta"
        decision.state = "applied"
        self.decisions.save(decision)
