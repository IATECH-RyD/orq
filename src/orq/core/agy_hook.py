"""Phase 2 for agy: its Maestro asks the person through a PreToolUse hook (core/permissions.py).

agy 1.5.20 cannot hand a permission prompt to its host over stdio (``control_response`` "is not supported
yet"), but it runs the hooks of a workspace's ``.agents/hooks.json`` before every tool, also in print mode,
and obeys their answer (measured on 1.5.20: ``{"decision": "deny", "reason": ...}`` blocks the call and the
agent reads the reason; ``allow`` lets it run). A ``deny`` rule written as ``command(regex:...)`` still wins
over a hook that allows, so the hard limits stay in the adapter's settings.

While orq's agy Maestro runs, orq writes that file in the project (kept out of git) with one hook, which
calls back ``orq permiso agy-hook``: what is routine for a Maestro runs; the rest becomes a ``permiso``
decision the person answers from the interface or the phone, exactly as for Claude Code. The file is removed
when the Maestro stops. A project that already has its own ``.agents/hooks.json`` is left alone, and its agy
Maestro keeps the old closed rules.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from ..adapters.base import MODE_MAESTRO, MODE_READONLY, WEB_TOOLS, RunSpec
from . import lanzamiento
from .permissions import WAIT_S, Permissions, reading_that_writes, reads_git, safe_git_read, writes

HOOK_NAME = "orq-permisos"
RELATIVE = Path(".agents") / "hooks.json"

#: what a Maestro does all the time and never needs to ask: orq itself, and reading git
_ROUTINE = re.compile(r"^(orq(\.exe)?\s|git\s+(status|log|diff|show|branch)\b)", re.IGNORECASE)
_CHAIN = re.compile(r"&&|\|\||;|\||`|\$\(|>")
#: tools that only read or delegate; anything else (run_command, write_file, edit_file, browser...) is gated
_READING = re.compile(r"^(read|view|list|find|grep|search|invoke_subagent|manage_subagents)", re.IGNORECASE)


def _command(argv: list[str]) -> str:
    return subprocess.list2cmdline(argv) if sys.platform == "win32" else shlex.join(argv)


def install(folder: Path, state_dir: Path, *, agent_id: str, model: str) -> Path | None:
    """Write the hook for an agy Maestro working in ``folder``, next to the project's own hooks; the file to
    remove it from later, or None."""
    from .write_guard import put_hook

    argv = [sys.executable, "-m", "orq.cli", "permiso", "agy-hook", "--state", str(state_dir),
            "--agent", agent_id, "--model", model]
    return put_hook(Path(folder), HOOK_NAME, _command(argv), int(WAIT_S) + 60)


def uninstall(target: Path | None) -> None:
    from .write_guard import drop_hook

    drop_hook(target, HOOK_NAME)


# -- an agy author: what a Claude author gets -----------------------------------------------------------------
#
# A Claude author asks orq mid-turn for what its rules do not allow (--permission-prompt-tool stdio), and the
# person answers; with the project's autopilot it works in Claude Code's auto mode instead. An agy author gets
# the same through this hook: its write guard first, then, with the autopilot off, a command no rule covers
# becomes the same question to the person (core/permissions.py), with the same rules and the same answers.
# With the autopilot on, agy's own automatic mode decides, as Claude Code's does. What the hook refuses is
# written down (core/denials.py), because agy itself reports no denials.

AUTHOR_HOOK = "orq-autor"


def install_author(folder: Path, state_dir: Path, spec: RunSpec, persona: str | None = None) -> Path | None:
    """The author's hook in its worktree; its settings go to a file, the command line stays short."""
    from .write_guard import put_hook

    conf = Path(state_dir) / "hooks" / f"{spec.agent_id}.json"
    try:
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text(json.dumps({
            "state": str(state_dir), "agent": spec.agent_id, "model": spec.model, "ticket": spec.ticket_id,
            "role": spec.role, "persona": persona, "allowed": list(spec.allowed_tools), "denied": list(spec.denied_tools),
            "extra": [str(d) for d in spec.add_dirs]}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        return None
    command = _command([sys.executable, "-m", "orq.core.agy_hook", "author", str(conf)])
    return put_hook(Path(folder), AUTHOR_HOOK, command, int(WAIT_S) + 60)


def decide_author(payload: dict, conf: dict) -> dict | None:
    """The hook's answer for one tool call of an agy author; None leaves it to agy."""
    from . import denials
    from .autopilot import autopilot_in
    from .write_guard import agy_verdict

    state_dir = Path(conf["state"])
    agent_id = str(conf.get("agent") or "autor")
    call = payload.get("toolCall") or {}
    name = str(call.get("name") or "")
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    outside = agy_verdict(payload, list(conf.get("extra") or []))
    if outside is not None:
        denials.record(state_dir, agent_id, name, str(args.get("TargetFile") or args.get("Path") or ""), outside)
        return {"decision": "deny", "reason": outside}
    # the project's own hooks, as a Claude author would meet them (core/hook_bridge.py)
    project = project_verdict(payload, conf.get("persona"))
    if project.decision == "deny":
        denials.record(state_dir, agent_id, name, _what(args), project.reason)
        return {"decision": "deny", "reason": project.reason}
    command = str(args.get("CommandLine") or "").strip()
    tool = "PowerShell" if sys.platform == "win32" else "Bash"
    # neither a hook of the project nor agy's automatic mode says what an `orq lock run` may run: it needs the approval
    # that ``Permissions.ask`` leaves (core/lanzamiento.py)
    launch = name == "run_command" and lanzamiento.is_run(command, tool)
    if project.decision == "allow" and not launch:
        return {"decision": "allow"}
    # nor does agy's automatic mode see that a rule for reading, which it compares with the start of the text, covers a
    # command that writes a file (`git status > x.txt`)
    sent = name == "run_command" and reading_that_writes([str(r) for r in conf.get("allowed") or []], command, tool)
    if project.decision != "ask" and not launch and not sent and (name != "run_command" or autopilot_in(state_dir)):
        return None
    import asyncio

    from .mailbox import DecisionStore

    permissions = Permissions(state_dir, DecisionStore(state_dir / "decisions"))
    if name != "run_command":           # a project hook asked for the person on a file: the same question
        from .hook_bridge import claude_call

        tool, data = claude_call(name, args) or (name, args)
        request = {"tool_name": tool, "input": data, "description": project.reason}
        spec = RunSpec(agent_id=agent_id, engine="agy", model=str(conf.get("model") or ""), cwd=Path(payload.get("cwd") or "."),
                       role=str(conf.get("role") or "autor"), ticket_id=conf.get("ticket"))
        answer = asyncio.run(permissions.ask(spec, request))
        if answer.get("behavior") == "allow":
            return {"decision": "allow"}
        denials.record(state_dir, agent_id, tool, _what(args), answer.get("message") or "")
        return {"decision": "deny", "reason": answer.get("message") or "La persona no lo autorizó."}
    spec = RunSpec(agent_id=agent_id, engine="agy", model=str(conf.get("model") or ""),
                   cwd=Path(payload.get("cwd") or "."), role=str(conf.get("role") or "autor"),
                   ticket_id=conf.get("ticket"), allowed_tools=list(conf.get("allowed") or []),
                   denied_tools=list(conf.get("denied") or []))
    request = {"tool_name": tool, "input": {"command": command}, "description": args.get("toolSummary") or ""}
    answer = asyncio.run(permissions.ask(spec, request))
    if answer.get("behavior") == "allow":
        return {"decision": "allow"}
    reason = answer.get("message") or "La persona no lo autorizó."
    denials.record(state_dir, agent_id, tool, command, reason)
    return {"decision": "deny", "reason": reason}


# -- an agy reviewer or researcher: what a Claude one reads with Grep and Glob ---------------------------------

READER_HOOK = "orq-lectura"
#: commands that only read: a reviewer of Claude has Read, Grep and Glob; one of agy, these
_READ_HEADS = {"dir", "ls", "get-childitem", "gci", "tree", "rg", "grep", "select-string", "sls",
               "get-content", "gc", "cat", "type", "head", "tail", "wc", "test-path", "measure-object",
               "resolve-path", "get-item", "sort-object", "select-object", "where-object", "format-table",
               "format-list", "out-string", "out-host", "select", "measure", "where", "ft", "fl",
               # the filters people put after a `|`; sort and uniq are checked for what writes or runs (below)
               "sort", "uniq", "cut", "tr"}
#: bash `&>` / `&>>` redirection (also writes a file; permissions._REDIRECT leaves `&` before `>` alone)
_AMP_REDIRECT = re.compile(r"&>{1,2}(?!\s*(?:/dev/null|\$null)(?![^\s;&|)]))", re.IGNORECASE)
#: lowercase `git -c <key>=<val>` and `--config-env` set git config (e.g. core.pager / core.fsmonitor);
#: permissions._GIT_C is case-insensitive and would otherwise mistake `-c` for `-C <folder>`, even after an assignment.
#: Also refuse PowerShell splatting (`@var`) as the argument to `git -C`, before plain_commands strips `-C`.
_GIT_CONFIG = re.compile(
    r"""\b(?i:git(?:\.exe)?)\s+(?:(?:-C\s+(?:"[^"]*"|'[^']*'|\S+)\s+)*(?:-c(?:\s|=|$)|(?i:--config-env)(?:\s|=|$))|-C\s+["']?@)"""
)
#: what a reader may write outside quotes: letters, digits and a few signs that neither bash nor PowerShell turn
#: into anything else. Left out on purpose: $ % ` (variables, escapes), { } ( ) [ ] , (brace expansion,
#: subexpressions, arrays that split into several arguments), * ? (globs that bash expands to file names, which
#: may start with -), ; & | < > (split earlier or refused), \ (bash drops it, PowerShell keeps it: paths go with /
#: or whole in quotes) and a leading @ (splatting).
_PLAIN_CHARS = re.compile(r"[A-Za-z0-9_\-./:=@^~+À-ɏ]+")
#: the same with the globs * and ?, only for listing a folder (_GLOB_HEADS)
_GLOB_CHARS = re.compile(r"[A-Za-z0-9_\-./:=@^~+À-ɏ*?]+")
#: the only commands a reader may give an unquoted glob: listing a folder. Anywhere else bash would turn it into
#: file names, and a file in the copy named `--pre=calc` or `-o x` would become an option (T-025)
_GLOB_HEADS = {"get-childitem", "gci", "dir", "ls"}




#: redirections that write nothing (to the null device, or one stream into another): taken out before reading
#: the words; any other redirection is refused by permissions._REDIRECT and _AMP_REDIRECT
#: on Windows agy runs PowerShell, where `/dev/null` is a file (`C:\dev\null`); elsewhere `$null` is a file (T-026)
_NULL_DEVICE = r"\$null" if os.name == "nt" else r"/dev/null"
_NULL_REDIRECT = re.compile(r"(?:^|(?<=\s))\d?>\s*(?:&\d|" + _NULL_DEVICE + r")(?=\s|$)", re.IGNORECASE)
#: what a shell reads differently from split_chain and _words, so that the two would not agree on where a quoted
#: text ends: doubled quotes (PowerShell's escape inside quotes), a backslash or caret before a quote (bash, cmd),
#: the backtick (PowerShell's escape) and typographic quotes, which PowerShell takes as quotes (T-020)
_QUOTE_TRAPS = re.compile(r"""''|""|[\\^]["']|`|[‘-‟′″´]""")
#: commands that read the path they are given: after a `|`, the path would come from the command before
_PATH_TAKERS = {"get-childitem", "gci", "dir", "ls", "get-content", "gc", "cat", "type", "get-item", "resolve-path",
                "test-path", "tree"}
#: PowerShell drives that are not folders, and `~`: where a word points outside the reader's copy
_PS_DRIVE = re.compile(r"^(?:env|hkcu|hklm|hkcr|hku|cert|variable|function|alias|wsman|temp):", re.IGNORECASE)



def _words(part: str, globs: bool = False) -> list[str] | None:
    """The arguments a shell hands to the program, read from ``part`` without running anything, or None when
    a word holds something the shell would expand or compute, or something bash and PowerShell would read apart.

    A quote wraps a whole word (`'a b'`, `'--format=%an %s'`), which both shells read alike; inside a word
    PowerShell keeps it as a letter while bash opens a quoted text, so it is refused (T-021, T-025). Outside quotes
    there is no backslash either: bash drops it and PowerShell keeps it (`.\\./.\\./etc`, `C\\:/x`)."""
    words: list[str] = []
    i, n = 0, len(part)
    while i < n:
        while i < n and part[i] in " \t":
            i += 1
        if i >= n:
            break
        word, start = [], i
        while i < n and part[i] not in " \t":
            ch = part[i]
            if ch in "'\"":
                end = part.find(ch, i + 1)
                if end < 0:
                    return None
                inner = part[i + 1:end]
                if ch == '"' and any(c in inner for c in "$`'"):
                    return None
                if ch == "'" and '"' in inner:
                    return None             # Windows PowerShell 5.1 hands `'a "b c'` to a program split (T-026)
                if i != start or (end + 1 < n and part[end + 1] not in " \t"):
                    return None             # a quote inside a word: PowerShell keeps it as a letter (T-025)
                word.append(inner)
                i = end + 1
                continue
            plain = (_GLOB_CHARS if globs else _PLAIN_CHARS).match(part, i)
            if not plain:
                return None
            word.append(plain.group(0))
            i = plain.end()
        if part[start] == "@":
            return None                     # PowerShell splatting
        words.append("".join(word))
    return words


def _points_outside(word: str, cwd: Path, head: str = "") -> bool:
    """Whether a word names something outside the reader's copy: `..`, `~`, a PowerShell drive, a drive-relative
    path (`C:foo`), a provider path (`::`) or a path from a root that is not inside ``cwd``. The value of an option
    counts too (`--x=../y`, PowerShell's `-Path:../y`, `-f/etc/passwd`), and so does what bash leaves once it
    drops the backslashes (`.\\./.\\./etc`)."""
    from .permissions import inside

    pieces = [word, *word.split("=")[1:]]
    if word.startswith("-") and ":" in word:
        pieces.append(word.split(":", 1)[1])
    if word.startswith("-") and not word.startswith("--"):
        # every place a path could start, not only the first: `rg -.f../x` is --hidden then --file ../x (T-026)
        pieces += [word[1 + glued.start():] for glued in re.finditer(r"[~./\\]|[A-Za-z]:", word[1:])]
    pieces = [bit for piece in pieces for bit in re.split(r"[;,]", piece)]   # lists: `-D:.;..`
    for piece in pieces:
        if not piece:
            continue
        if any(re.match(r"\.[^\\/]*[*?\[]", seg) for seg in re.split(r"[\\/]", piece)):
            return True                     # `.?` and `.*` match `..` in bash
        if "::" in piece or piece.startswith("~") or _PS_DRIVE.match(piece) or re.match(r"^[A-Za-z]:(?![\\/])", piece):
            return True
        if ".." in re.split(r"[\\/]", piece):
            return True
        if re.match(r"^(?:[A-Za-z]:[\\/]|[\\/])", piece) and not inside(piece, cwd, [cwd]):
            return True
    return False


def _short_flags(args: list[str]) -> str:
    """The letters of the single-dash options (`-nz` -> "nz"), up to `--`."""
    out = []
    for arg in args:
        if arg == "--":
            break
        if arg.startswith("-") and not arg.startswith("--"):
            out.append(arg[1:])
    return "".join(out)


def _safe_sort(args: list[str]) -> bool:
    """Unix sort reads; `-o <file>` writes and `--compress-program=<prog>` runs a program (long options may be
    shortened to any unambiguous prefix, short ones grouped: `-uo f`)."""
    for arg in args:
        if arg.startswith("--"):
            name = arg.split("=", 1)[0]
            if len(name) >= 3 and any(full.startswith(name) for full in ("--output", "--compress-program", "--files0-from")):
                return False
        elif arg.startswith("-") and "o" in arg[1:]:
            return False
        elif arg.startswith("/") and arg[1:2].lower() == "o":
            return False                    # Windows sort /O <file>
    return True


def _safe_git_read(sub: str, args: list[str]) -> bool:
    """What a rule for reading covers (``permissions.safe_git_read``), and stricter for a reader: no `-o` either, which
    in some subcommands writes a file (`git ls-files --others` still works)."""
    return safe_git_read(sub, args) and not any(arg.lower().startswith("-o") for arg in args)


def install_reader(folder: Path, state_dir: Path, spec: RunSpec, name: str = READER_HOOK) -> Path | None:
    from .write_guard import put_hook

    conf = Path(state_dir) / "hooks" / f"{spec.agent_id}.json"
    try:
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text(json.dumps({"state": str(state_dir), "agent": spec.agent_id, "mode": "reader",
                                    "web": bool(spec.web_tools())}), encoding="utf-8")
    except OSError:
        return None
    return put_hook(Path(folder), name, _command([sys.executable, "-m", "orq.core.agy_hook", "reader", str(conf)]), 30)


def why_no_reader_hook(folder: Path, state_dir: Path, spec: RunSpec) -> str:
    """Which file kept ``install_reader`` from leaving the hook."""
    return why_no_hook(folder, state_dir, spec, "en la rama que lee")


def why_no_author_hook(folder: Path, state_dir: Path, spec: RunSpec) -> str:
    """Which file kept ``install_author`` from leaving the hook."""
    return why_no_hook(folder, state_dir, spec, "en la rama del ticket")


def why_no_hook(folder: Path, state_dir: Path | None = None, spec: RunSpec | None = None, where: str = "ahí") -> str:
    """Which file kept a hook from being left in ``folder``. ``state_dir`` and ``spec``, when it has settings of its own;
    ``where`` the project's file is put right."""
    if state_dir is not None and spec is not None and not (Path(state_dir) / "hooks" / f"{spec.agent_id}.json").is_file():
        return f"no se pudo escribir hooks/{spec.agent_id}.json en la carpeta de estado de orq"
    target = Path(folder) / RELATIVE
    try:
        if not target.exists() or isinstance(json.loads(target.read_text(encoding="utf-8")), dict):
            return f"no se pudo escribir {RELATIVE.as_posix()} en su carpeta"
        why = "no contiene un objeto JSON"
    except ValueError:
        why = "no es JSON válido"
    except OSError as exc:
        why = exc.strerror or type(exc).__name__
    return f"no se pudo leer {RELATIVE.as_posix()} de su carpeta ({why}): corrígelo {where}"


# -- `orq ask` with agy: one agent in a folder that is not only its own -----------------------------------------------

#: how the hooks of orq that are for one agent alone begin, in a folder others may work in
_ASK_READER, _ASK_AUTHOR = f"{READER_HOOK}-", "orq-escritura-"


def install_ask(folder: Path, state_dir: Path, spec: RunSpec) -> tuple[Path | None, str, str]:
    """The hook of an agent launched by hand (``orq ask``) in ``folder``, which may be the project's own: a reader's, or
    for one that writes the guard that keeps its writes inside (nobody is there to answer more, as for a Claude one).
    Returns its file (None: not left), its name to take it away with (``drop_ask``) and why it was not left.

    agy runs every hook of the folder for every agent in it. So its name is of this agent, and it is not left next to one
    of orq that is for another kind of agent: a reader's would stop the writes of a Maestro at work there."""
    from .write_guard import put_hook

    folder, reads = Path(folder), spec.mode == MODE_READONLY
    kind = _ASK_READER if reads else _ASK_AUTHOR
    try:
        there = json.loads((folder / RELATIVE).read_text(encoding="utf-8"))
        others = [name for name in there if name.startswith("orq-") and not name.startswith(kind)]
    except (OSError, ValueError, TypeError, AttributeError):
        others = []                         # no file, or one that ``put_hook`` will not take either
    if others:
        return None, "", (f"en {RELATIVE.as_posix()} de esa carpeta hay ya un hook de otro agente de orq ({', '.join(others)}): "
                          "espera a que acabe o usa --cwd con otra carpeta; si no hay ninguno trabajando, quita esa entrada")
    name = kind + spec.agent_id
    if reads:
        target = install_reader(folder, state_dir, spec, name)
        return target, name, "" if target else why_no_hook(folder, state_dir, spec)
    command = _command([sys.executable, "-m", "orq.core.write_guard", *(str(d) for d in spec.add_dirs)])
    target = put_hook(folder, name, command, 30)
    return target, name, "" if target else why_no_hook(folder)


def drop_ask(target: Path | None, name: str) -> None:
    from .write_guard import drop_hook

    drop_hook(target, name)


def reads_only(command: str, cwd: Path) -> bool:
    """Whether every command of a chain only reads, inside the reader's folder."""
    from .maestro_permits import _ABS, _inside
    from .permissions import _REDIRECT, inside, split_chain_seps

    if "\n" in command or "\r" in command or _QUOTE_TRAPS.search(command):
        return False                        # a second line, or quotes a shell would read differently from us
    raw = split_chain_seps(command.strip())
    if not raw or any(_GIT_CONFIG.search(part) for _, part in raw):
        return False
    for sep, part in raw:
        text = _NULL_REDIRECT.sub(" ", part)
        words = _words(text, globs=True)
        if not words:
            return False
        head = re.sub(r"\.exe$", "", words[0].lower())
        if head not in _GLOB_HEADS:
            words = _words(text)
            if not words:
                return False
        if _REDIRECT.search(text) or _AMP_REDIRECT.search(text):
            return False
        args = words[1:]
        if head == "git":
            while len(args) >= 2 and args[0] == "-C":
                if not inside(args[1], cwd, [cwd]) or _points_outside(args[1], cwd, head):
                    return False
                args = args[2:]
            if not args or args[0].startswith("-"):
                return False                # only `-C <own copy>` before the subcommand: no -c, -p, --git-dir
        if any(_points_outside(word, cwd, head) for word in args):
            return False
        if sep == "|" and head in _PATH_TAKERS:
            return False                    # `Get-Item . | Select-Object Root | Get-ChildItem`: a path from before
        if head == "git":
            if not _safe_git_read(args[0].lower(), args[1:]):
                return False
        elif head not in _READ_HEADS:
            return False                    # also an assignment (`$x=...`, `x=...`), `$x` or `cd`
        elif head == "rg" and (any(w.lower().split("=")[0] in ("--search-zip", "--hostname-bin")
                                   or w.lower().startswith("--pre") for w in args)
                               or "z" in _short_flags(args)):
            return False                    # rg --pre <program> / -z run a program on every file
        elif head == "sort" and not _safe_sort(args):
            return False
        elif head == "wc" and any(len(w.split("=")[0]) >= 3 and "--files0-from".startswith(w.split("=")[0])
                                  for w in args):
            return False                    # wc --files0-from=- reads the files named on its input
        elif head == "uniq" and _positionals(args) > 1:
            return False                    # uniq <in> <out> writes <out>
        elif head == "tree" and (any(c in _short_flags(args) for c in "oR")
                                 or any(w.lower().startswith("--o") for w in args)):
            return False                    # tree -o <file> writes it; -R with -H writes 00Tree.html files
        elif head in ("select-object", "select") and any(w.lower().startswith("-exp") for w in args):
            return False                    # -ExpandProperty Root / Parent hands on a folder outside the copy
        if any(not _inside(path, cwd) for path in _ABS.findall(part)):
            return False
    return True


def _positionals(args: list[str]) -> int:
    """Arguments that are not options; after `--`, all of them."""
    count, ended = 0, False
    for arg in args:
        if not ended and arg == "--":
            ended = True
        elif ended or not arg.startswith("-") or arg == "-":
            count += 1
    return count


#: why a reader is refused agy's web tools: it has the project's code in front of it, and no settings rule stops them
_NO_WEB = ("Este ticket no tiene acceso a la web: se pide al crearlo con --web (orq ticket new --kind research --web). "
           "Esta llamada no se ejecuta; sigue sin ella y, si te falta, dilo en tu entrega.")


#: the tools of agy a reader has: all the others are refused, also the ones a later version of agy brings. The web ones
#: (``WEB_TOOLS``) go by the mark of its ticket and ``run_command`` by ``reads_only``
_READER_TOOLS = {
    # reading files and looking in them (``read_file`` is how agy names ``view_file`` in a call)
    "read_file", "view_file", "view_file_outline", "view_code_item", "list_dir", "find_by_name", "grep_search",
    # how a turn goes on and ends: the output of a command already allowed, waiting for it, its own list of steps, the
    # delivery. None of them reaches a file, the network or another agent
    "command_status", "wait", "wait_5_seconds", "update_steps", "finish",
}
#: what a reader may ask of the background tasks of agy: how its command goes, never writing to it
_READER_TASK_ACTIONS = {"status", "list"}


def _reader_has(name: str, args: dict) -> bool:
    return name in _READER_TOOLS or (name == "manage_task" and str(args.get("Action")) in _READER_TASK_ACTIONS)


def decide_reader(payload: dict, conf: dict) -> dict | None:
    from . import denials

    call = payload.get("toolCall") or {}
    project = project_verdict(payload)
    if project.decision == "deny":
        denials.record(Path(conf["state"]), str(conf.get("agent") or "lector"), str(call.get("name") or ""), "", project.reason)
        return {"decision": "deny", "reason": project.reason}
    name = str(call.get("name") or "")
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    if name in WEB_TOOLS["agy"] and conf.get("web") is not True:       # without the mark, closed
        denials.record(Path(conf["state"]), str(conf.get("agent") or "lector"), name,
                       str(args.get("query") or args.get("Url") or "")[:300], _NO_WEB)
        return {"decision": "deny", "reason": _NO_WEB}
    if name in WEB_TOOLS["agy"] or _reader_has(name, args):
        return None                         # reading files is agy's own
    if name != "run_command":
        reason = (f"Solo puedes leer: las herramientas de leer archivos, listar carpetas y buscar en ellas, y órdenes que solo "
                  f"leen. {name or 'Esa herramienta'} no es una de ellas y no se ejecuta; sigue sin ella y, si te falta, dilo "
                  f"en tu entrega.")
        denials.record(Path(conf["state"]), str(conf.get("agent") or "lector"), name,
                       _what(args) or str(args.get("Url") or args.get("Action") or "")[:300], reason)
        return {"decision": "deny", "reason": reason}
    command = str(args.get("CommandLine") or "").strip()
    if reads_only(command, Path(payload.get("cwd") or ".")):
        return {"decision": "allow"}
    reason = ("Solo puedes leer: órdenes como dir, Get-ChildItem, rg, Select-String, Get-Content o git log, de una en "
              "una, en una sola línea y dentro de tu carpeta; cada argumento, palabra simple con / como separador, o "
              "entero entre comillas simples (sin variables, llaves, paréntesis, comas, barras invertidas ni comodines "
              "sueltos; un comodín solo para listar con dir o Get-ChildItem). Esta no se ejecuta; sigue sin ella y, "
              "si te falta, dilo en tu entrega.")
    denials.record(Path(conf["state"]), str(conf.get("agent") or "lector"), "run_command", command, reason)
    return {"decision": "deny", "reason": reason}


def _what(args: dict) -> str:
    return str(args.get("CommandLine") or args.get("TargetFile") or args.get("Path") or args.get("AbsolutePath") or "")[:300]


def project_verdict(payload: dict, persona: str | None = None, root: Path | None = None):
    """What the project's own Claude Code hooks say of this agy call (core/hook_bridge.py)."""
    from .hook_bridge import Verdict, project_hooks, run

    folder = Path(root or payload.get("cwd") or ".")
    hooks = project_hooks(folder, persona)
    if not hooks:
        return Verdict()
    call = payload.get("toolCall") or {}
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    try:
        return run(hooks, str(call.get("name") or ""), args, folder)
    except Exception:
        return Verdict()                # a hook that cannot run says nothing, as in Claude Code


def main(argv: list[str]) -> int:
    """``python -m orq.core.agy_hook author|reader <conf.json>``: agy's PreToolUse hook for an author or a reader."""
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        conf = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        decide_one = decide_reader if argv[0] == "reader" else decide_author
        answer = decide_one(payload if isinstance(payload, dict) else {}, conf)
    except Exception as exc:            # never leave agy without an answer: deny, and say why
        answer = {"decision": "deny", "reason": f"orq no pudo resolver el permiso: {exc}"}
    if answer is not None:
        sys.stdout.buffer.write(json.dumps(answer, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))


def _keep_out_of_git(folder: Path) -> None:
    exclude = folder / ".git" / "info" / "exclude"
    if not exclude.parent.is_dir():
        return
    line = RELATIVE.as_posix()
    try:
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if line not in text.splitlines():
            exclude.write_text(text + ("" if text.endswith("\n") or not text else "\n") + line + "\n", encoding="utf-8")
    except OSError:
        pass


def _plain_project_write(path: str, payload: dict) -> bool:
    """A write a Claude Maestro makes without asking (Claude Code's auto mode, as measured): a file of
    the project, not git's own, not the CLI's settings, the engine's ProjectSettings, orq's profile or state,
    nor a secret. agy works from orq's data folder, so the project is one of its other workspace folders."""
    from .. import paths
    from .maestro_permits import _COMPILED

    if not path:
        return False
    cwd = Path(payload.get("cwd") or ".")
    target = Path(path) if Path(path).is_absolute() else cwd / path
    try:
        target = target.resolve()
        data = paths.data_dir().resolve()
    except OSError:
        return False
    roots = []
    for folder in payload.get("workspacePaths") or []:
        if not isinstance(folder, str):
            continue
        try:
            root = Path(folder).resolve()
        except OSError:
            continue
        if root == data or data in root.parents or root in data.parents:
            continue                        # orq's own data, never the project
        roots.append(root)
    inside = next((r for r in roots if r == target or r in target.parents), None)
    if inside is None:
        return False
    relative = target.relative_to(inside).as_posix()
    if relative.split("/")[0] == ".git":
        return False
    return not any(pattern.search(relative) or pattern.search(str(target)) for _, pattern in _COMPILED[3:])


def _folders(payload: dict) -> list[Path]:
    return [Path(payload.get("cwd") or "."), *(Path(w) for w in payload.get("workspacePaths") or [] if isinstance(w, str))]


def decide(payload: dict, *, state_dir: Path, agent_id: str, model: str) -> dict | None:
    """The hook's answer for one tool call of the Maestro; None to say nothing and let agy decide.

    With the project's autopilot on (core/autopilot.py), agy's own automatic mode decides, as for the
    person working with agy by hand; the deny rules of the adapter's settings still win. Measured on
    1.5.20: a hook that prints nothing leaves the call to agy, while ``{}`` denies it."""
    from .autopilot import autopilot_in
    from .permissions import one_command

    call = payload.get("toolCall") or {}
    name = str(call.get("name") or "")
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    shell = "PowerShell" if sys.platform == "win32" else "Bash"
    launch = name == "run_command" and lanzamiento.is_run(str(args.get("CommandLine") or "").strip(), shell)
    if autopilot_in(state_dir) and not launch:      # an `orq lock run` needs the approval ``Permissions.ask`` leaves
        return None
    project_root = next((Path(w) for w in payload.get("workspacePaths") or []
                         if isinstance(w, str) and (Path(w) / ".claude").is_dir()), None)
    if project_root is not None:
        project = project_verdict(payload, root=project_root)
        if project.decision == "deny":
            from . import denials

            denials.record(state_dir, agent_id, name, _what(args), project.reason)
            return {"decision": "deny", "reason": project.reason}
    if _READING.match(name):
        return {"decision": "allow"}
    if name == "run_command":
        command = str(args.get("CommandLine") or "").strip()
        if _ROUTINE.match(command) and not _CHAIN.search(command) and one_command(command, shell) and not launch \
                and not writes(command, shell) and reads_git(command, shell, _folders(payload)):
            return {"decision": "allow"}
        request = {"tool_name": shell, "input": {"command": command}, "description": args.get("toolSummary") or ""}
    elif name in ("write_file", "edit_file"):
        path = args.get("TargetFile") or args.get("Path") or args.get("AbsolutePath") or ""
        if _plain_project_write(str(path), payload):
            return {"decision": "allow"}
        request = {"tool_name": "Write" if name == "write_file" else "Edit", "input": {"file_path": str(path)},
                   "description": args.get("toolSummary") or args.get("Description") or ""}
    else:
        request = {"tool_name": name, "input": {k: v for k, v in args.items() if k != "toolSummary"},
                   "description": args.get("toolSummary") or ""}
    import asyncio

    from .mailbox import DecisionStore

    permissions = Permissions(state_dir, DecisionStore(state_dir / "decisions"))
    spec = RunSpec(agent_id=agent_id, engine="agy", model=model, cwd=Path(payload.get("cwd") or "."),
                   role="maestro", mode=MODE_MAESTRO)
    # agy works in orq's data folder (the last --add-dir): the project is among its workspace folders, so a
    # file is shown to the person relative to the project, not as a long path
    request["roots"] = [w for w in payload.get("workspacePaths") or [] if isinstance(w, str)]
    answer = asyncio.run(permissions.ask(spec, request))
    if answer.get("behavior") == "allow":
        return {"decision": "allow"}
    reason = answer.get("message") or "La persona no lo autorizó."
    from . import denials

    denials.record(state_dir, agent_id, str(request.get("tool_name") or name),
                   str((request.get("input") or {}).get("command") or (request.get("input") or {}).get("file_path") or ""),
                   reason)
    return {"decision": "deny", "reason": reason}
