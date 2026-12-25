"""``orq lock run``: a command that holds a named lock only while it runs (core/locks.py), and how it is judged.

``orq lock run --name unity -- <command>`` runs any command, so nothing may be decided about it by its first words: a
rule for ``orq`` is not one for what comes after the ``--``. The command is judged as if it were launched alone, and
**``orq lock run`` itself is what guarantees it** (``refused``): it is the only one that sees the words as they arrive,
whatever the shell made of them. For an agent or a Maestro it runs nothing unless

- a rule its agent was launched with allows those words (``ORQ_RUN_RULES``, for every engine) and none denies them; or
- they were approved: whoever answered the permission (core/permissions.py ``ask``, also from agy's hook) left a
  ``vouch`` for exactly those words, which one launch uses up and which ends after a few minutes.

What reads the text of the command comes before that, so that it is asked in time and nobody is asked in vain:

- ``order_of`` takes the wrapper off and the rules look at the rest; one that cannot be read safely is covered by none;
- Claude Code decides some by itself, by text, before asking orq: ``LOCK_RUN`` (adapters/claude.py) makes it ask for the
  plain way to write it, and ``wrapped_rules`` repeats each rule of the author for its command wrapped. Any other way to
  write it may get through there, and ends here: a wider rule would catch the free text of an ``orq ticket new``.

The rules come in the environment and the approvals are files of orq's data folder: out of reach of what the rules let an
agent write, not of a program it is allowed to run. As the rest of core/caller.py, it is not a wall against that.

The command runs as it is, without a shell and with the streams of ``orq lock run``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from .. import paths
from ..adapters.base import AGENT_NEVER, MODE_MAESTRO, PERSON_ONLY, RunSpec

SHELLS = ("Bash", "PowerShell")
#: the ``orq lock run`` a process runs inside of (their process ids): what they hold is held for it too
RUNS_ENV = "ORQ_LOCK_RUN"
RULES_ENV = "ORQ_RUN_RULES"
#: what a gate runs with: its command is the profile's, and it runs the code of the ticket with nobody judging it
GATE_RULES = json.dumps({"deny": [], "allow": ["Bash"]})
#: how an ``orq lock run`` that was not allowed ends, without running anything
REFUSED = 126
HOW = ("orq no puede leer qué ejecuta ese orq lock run, así que no lo permite ni lo pregunta. Escríbelo como una orden "
       "suelta, con `orq lock run` tal cual, y con cada palabra literal o entera entre comillas simples, sin variables, "
       "comodines ni sustituciones: orq lock run --name <cerrojo> -- <programa> <argumentos>.")

#: a word a shell hands over as it is written, or whole in quotes with nothing to expand inside. Not `@x`, `a,b` or `&`:
#: PowerShell makes other words of them. Nor typographic quotes, which are quotes for it
_WORD = re.compile(r"""\s*(?:"([^"$`\u2018-\u201e]*)(?<!\\)"|'([^'\u2018-\u201e]*)'|([\w./:=+-]+))(?=\s|$)""")
_ORQ = re.compile(r"^(?:.*[\\/])?orq(?:\.exe)?$", re.IGNORECASE)
_PYTHON = re.compile(r"^(?:.*[\\/])?(?:python[\d.]*w?|pyw?)(?:\.exe)?$", re.IGNORECASE)
_UV = re.compile(r"^(?:.*[\\/])?uvx?(?:\.exe)?$", re.IGNORECASE)
#: what `orq` takes as one: `lock run` right after its name (cli.main). Looked for once quotes and escapes are out
_LOOKS = re.compile(r"orq(?:\.exe|\.cli)?\s+lock\s+run(?:\s|$)", re.IGNORECASE)


class Unreadable(ValueError):
    """It is, or looks like, an ``orq lock run`` and what it runs cannot be told from its text. ``sure``: it is `orq`
    who is called, not a text that names it."""

    def __init__(self, text: str, sure: bool = False) -> None:
        super().__init__(text)
        self.sure = sure


def _bare_text(text: str) -> str:
    return re.sub(r"[\"'`^\\]", "", text)


def _after_orq(words: list[str]) -> tuple[int, bool] | None:
    """Where the arguments of `orq` start in a command, and whether it is called by its bare name; None when it is not
    `orq`. By a path, ``python -m orq.cli`` or ``uv run orq``, it may be a file or a package of the agent's."""
    if not words:
        return None
    if _ORQ.match(words[0]):
        return 1, not re.search(r"[\\/]", words[0])
    if _PYTHON.match(words[0]):
        for i, word in enumerate(words[1:], 1):
            if re.fullmatch(r"-morq(\.\w+)*", word) or (word == "-m" and re.fullmatch(r"orq(\.\w+)*", (words[i + 1:] or [""])[0])):
                return i + (1 if word != "-m" else 2), False
    if _UV.match(words[0]):
        for i in range(1, len(words)):
            found = _after_orq(words[i:])
            if found:
                return i + found[0], False
    return None


def order_of(part: str) -> tuple[str, list[str]] | None:
    """What one command (no chain) runs under ``orq lock run`` and the locks it takes, or None when it is not one.
    ``Unreadable`` when a shell could make one of it and what it runs is not clear."""
    words: list[str] = []
    part = re.sub(r"^\s*&\s*", "", part)              # PowerShell's `& "C:/.../orq.exe" lock run …`
    at, ended = 0, False
    while (found := _WORD.match(part, at)) is not None:
        at = found.end()
        word = next(g for g in found.groups() if g is not None)
        if word == "--":
            ended = True
            break
        words.append(word)
    rest = part[at:].strip()
    orq = _after_orq(words)
    if orq is None:
        # something a shell expands or joins before the name, or before the `--`
        if not ended and rest and _LOOKS.search(_bare_text(part)):
            raise Unreadable(part)
        return None
    given = words[orq[0]:]
    if given[:2] != ["lock", "run"][:len(given)]:
        return None                     # another command of orq's, whatever comes after
    if not ended:
        if rest:
            raise Unreadable(part, sure=True)
        return None                     # without `--` it runs nothing: `orq` refuses it
    if len(given) < 2:
        return None
    if not rest or not orq[1]:
        raise Unreadable(part, sure=True)
    names = [w.split("=", 1)[1] for w in given if w.startswith("--name=")]
    names += [given[i + 1] for i, w in enumerate(given[:-1]) if w == "--name"]
    return rest, [n.strip().lower() for n in names]


def _parts(command: str, shell: str) -> list[str] | None:
    from .permissions import split_chain

    parts = split_chain(command, shell, computed=True)      # to see it is a launch; `argv_of` refuses its parentheses
    return None if parts is None else [re.sub(r"^\$\w+\s*=\s*", "", part) for part in parts]


def is_run(command: str, shell: str = "") -> bool:
    """Whether some command of a chain is, or could be, an ``orq lock run``."""
    parts = _parts(command, shell)
    if parts is None:
        from .permissions import one_command

        if not one_command(command, shell, computed=True):
            return bool(_LOOKS.search(_bare_text(command)))
        parts = [command]               # one `orq ticket new` whose brief has a backtick or comes in a here-document
    for part in parts:
        try:
            if order_of(part) is not None:
                return True
        except Unreadable:
            return True
    return False


# -- the words of a command, and their approval --------------------------------------------------------------------

#: a redirection is the shell's: it never reaches the program
_REDIRECTED = re.compile(r"""(?:\d|[&*])?(?:>>|>\||>|<)\s*(?:&\s*(?:\d|-)|"[^"]*"|'[^']*'|[^\s"'<>|&;()]+)(?=\s|$)""")
_BASH_PIECE = re.compile(r"""'([^']*)'|"((?:[^"\\$`]|\\(?!["\\$`\n]))*)"|([\w./:=+,@%^-][\w./:=+,@%^~-]*)""")
_PS_PIECE = re.compile(r"""'((?:[^'\u2018-\u201b]|'')*)'(?=\s|$)|"([^"$`\u201c-\u201e]*)"(?=\s|$)|([\w./\\:=+%~-]+)(?=\s|$)""")


def argv_of(text: str, shell: str) -> list[str] | None:
    """The arguments the shell hands to the program for one command, or None when it computes any of them."""
    piece = _PS_PIECE if shell == "PowerShell" else _BASH_PIECE
    out: list[str] = []
    at = 0
    text = text.strip()
    while at < len(text):
        if text[at].isspace():
            at += 1
            continue
        sent = _REDIRECTED.match(text, at)
        if sent:
            at = sent.end()
            continue
        word, start = "", at
        while at < len(text) and not text[at].isspace():
            found = piece.match(text, at)
            if found is None or found.end() == at:
                return None
            single, double, plain = found.groups()
            word += single.replace("''", "'") if single is not None and piece is _PS_PIECE else \
                next(g for g in (single, double, plain) if g is not None)
            at = found.end()
        if at == start:
            return None
        out.append(word)
    return out or None


def _msys(arg: str) -> set[str]:
    """What Git Bash may make of an argument that looks like a path of its own before it hands it to a Windows program.
    Not `/sdcard/x`: it goes under the folder of Git, and the launch is refused with the words it got."""
    drive = re.sub(r"^(-[\w-]*=)?/([A-Za-z])(/|$)", lambda m: f"{m[1] or ''}{m[2].upper()}:/", arg)
    # `//c`, how `cmd /c` is written there. `//a/b` stays as it is in the Git Bash measured; others may take a bar off
    return {arg, drive, arg[1:] if arg.startswith("//") else arg}


def launches(command: str, shell: str) -> list[list[str]]:
    """The words of every command an ``orq lock run`` of this one runs, also those of one inside another. None are
    given for a command that cannot be taken apart (its launches will be refused); ``Unreadable`` when it is `orq` who
    is called and the words cannot be told."""
    out: list[list[str]] = []
    for part in _parts(command, shell) or []:
        while True:
            try:
                order = order_of(part)
            except Unreadable as exc:
                if exc.sure:
                    raise
                break
            if order is None:
                break
            part = order[0]
            argv = argv_of(part, shell)
            if argv is None:
                raise Unreadable(part, sure=True)
            out.append(argv)
    return out


#: who left an approval: somebody who read the whole command, or a rule that only names how it starts
ANSWERED, BY_RULE = "persona", "regla"
#: how long an approval waits for its launch (it comes right after the answer; the queue of the lock does not count)
VOUCH_S = 10 * 60


def vouchers() -> Path:
    """Where the approvals are: orq's own data, never the folder of an agent."""
    return paths.data_dir() / "vistos-buenos"


def vouch(agent: str, orders: list[list[str]], by: str = BY_RULE) -> None:
    """Leave the approval of each of these launches, for one use by this agent."""
    from .mailbox import atomic_write_text

    for argv in orders:
        try:
            vouchers().mkdir(parents=True, exist_ok=True)
            atomic_write_text(vouchers() / f"{uuid.uuid4().hex}.json",
                              json.dumps({"agent": agent, "ts": time.time(), "by": by, "argv": argv}, ensure_ascii=False))
        except OSError:
            pass                        # `orq lock run` will refuse it and say so


def _same(approved: list[str], argv: list[str]) -> bool:
    if sys.platform != "win32":
        return approved == argv
    return len(approved) == len(argv) and all(got in _msys(word) for word, got in zip(approved, argv))


def redeem(agent: str, argv: list[str], answered: bool = False) -> bool:
    """Whether this launch was approved; ``answered``: by somebody, not by a rule. The approval is used up; the old ones
    go away."""
    try:
        files = sorted(vouchers().glob("*.json"))
    except OSError:
        return False
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            fresh = 0 <= time.time() - float(data["ts"]) < VOUCH_S
            mine = data["agent"] == agent and _same(data["argv"], argv) and (not answered or data["by"] == ANSWERED)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError):
            fresh, mine = False, False
        if fresh and not mine:
            continue
        for attempt in range(5):
            try:
                path.unlink()           # only one can: whoever deletes it has it
            except FileNotFoundError:
                break
            except OSError:             # Windows: another launch is reading it
                time.sleep(0.02 * (attempt + 1))
                continue
            if fresh:
                return True
            break
    return False


# -- the rules -----------------------------------------------------------------------------------------------------


def covers(rule: str, command: str) -> bool:
    """Whether a rule in Claude Code's syntax names a command, as Claude Code reads it: ``*`` is any text, ``:*`` or
    `` *`` at the end also match without more words. For either shell, without case: it is used to refuse."""
    found = re.fullmatch(r"(\w+)(?:\((.*)\))?", rule.strip(), re.DOTALL)
    if not found or found[1] not in SHELLS:
        return False
    text = (found[2] if found[2] is not None else "*").strip()
    text = text[:-2] + " *" if text.endswith(":*") else text
    bare = text[:-2] if text.endswith(" *") else None
    command = command.strip()
    if bare is not None and command.lower() == bare.lower():
        return True
    return re.fullmatch(".*".join(map(re.escape, text.split("*"))), command, re.IGNORECASE | re.DOTALL) is not None


def _project_rules(cwd: Path, kind: str) -> list[str]:
    """The rules Claude Code reads by itself: the project's and the person's own (``deny`` or ``allow``)."""
    out: list[str] = []
    for path in (cwd / ".claude" / "settings.json", cwd / ".claude" / "settings.local.json",
                 Path.home() / ".claude" / "settings.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            out += [str(r) for r in (data.get("permissions") or {}).get(kind) or []]
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return out


def denied_rules(spec: RunSpec) -> list[str]:
    """What the engine of this run would refuse without asking anyone, in Claude Code's syntax."""
    out = list(spec.denied_tools)
    if spec.mode != MODE_MAESTRO:
        out += [f"Bash(orq {command}*)" for command in (*PERSON_ONLY, *AGENT_NEVER)]
    if spec.engine in ("claude", "ollama"):
        out += _project_rules(Path(spec.cwd), "deny")
    if spec.engine == "agy":
        from ..adapters.agy import AUTHOR_GIT_DENY, MAESTRO_GIT_DENY

        out += [f"Bash({c})" for c in (MAESTRO_GIT_DENY if spec.mode == MODE_MAESTRO else AUTHOR_GIT_DENY)]
    return list(dict.fromkeys(out))


def denied_by(rules: list[str], command: str, argv: list[str] | None = None) -> str | None:
    """The rule that denies a command, also written with its whole path (with spaces or not) or ``.exe``. ``argv``: its
    words, when they are known."""
    def short(program: str) -> str:
        return re.sub(r"\.exe$", "", re.split(r"[\\/]", program)[-1], flags=re.IGNORECASE)

    forms = {command.strip()}
    head = re.match(r"""\s*(?:&\s*)?(?:"([^"]*)"|'([^']*)'|(\S+))""", command)
    if head:
        forms.add(short(next(g for g in head.groups() if g is not None)) + command[head.end():].rstrip())
    if argv:
        for words in (argv, [short(argv[0]), *argv[1:]]):
            forms |= {" ".join(words), written(words)}
    return next((rule for rule in rules if any(covers(rule, form) for form in forms)), None)


def wrapped_rules(rules: list[str], names: list[str]) -> list[str]:
    """For each command an author may run, the same one under each lock taken by launch, written as its brief says."""
    out = []
    for rule in rules:
        found = re.fullmatch(r"(\w+)\((.+)\)", rule.strip())
        if found and found[1] in SHELLS and found[2].strip() != "*":
            out += [f"{found[1]}(orq lock run --name {name} -- {found[2]})" for name in names]
    return out


def allowed_rules(spec: RunSpec) -> list[str]:
    """The rules orq launches an agent with that let it run a command without asking, in Claude Code's syntax."""
    from ..adapters.claude import MAESTRO_ALLOWED

    return list(dict.fromkeys([*(MAESTRO_ALLOWED if spec.mode == MODE_MAESTRO else []), *spec.allowed_tools]))


def rules_env(spec: RunSpec) -> str:
    """``ORQ_RUN_RULES`` for the process of an agent: what decides, in its ``orq lock run``, about the command inside."""
    return json.dumps({"deny": denied_rules(spec), "allow": allowed_rules(spec)}, ensure_ascii=False)


def written(argv: list[str]) -> str:
    """The words as a command line, each one apart: `"a b"` is not `a b` for a rule."""
    return " ".join(f'"{a}"' if not a or re.search(r"[\s\"]", a) else a for a in argv)


#: what cmd.exe reads as something else than a letter, wherever it is
_CMD_READS = re.compile(r"[\"%&|<>^\r\n]")


#: the same for the code PowerShell joins from its arguments (`-Command`, or nothing before them)
_PS_READS = re.compile(r"[;&|<>(){}$`@\"'\u2018-\u201e\r\n]")


def reads_again(argv: list[str]) -> bool:
    """Whether the program is a shell that would take something in these arguments for another command: `cmd /c npm test
    "&" calc`. A rule that covers how it starts says nothing of that: it takes somebody who read it."""
    program = re.sub(r"\.exe$", "", re.split(r"[\\/]", argv[0].lower())[-1])
    if program == "cmd":
        return any(_CMD_READS.search(arg) for arg in argv[1:])
    if program not in ("powershell", "pwsh"):
        return False
    from .permissions import _code_flag

    for i, arg in enumerate(argv[1:], 1):
        if arg.lower() == "-file":
            return False                # a script and its arguments, which are not code
        if _code_flag(arg):
            break
    return any(_PS_READS.search(arg) for arg in argv[1:])


def allowed_by(rules: list[str], argv: list[str]) -> str | None:
    """The rule that allows a program with these arguments, or None. With the same reading as a command an agent asks
    for (``permissions.matches``, and for one that reads git, only what reads); what a shell would read again
    (``reads_again``), never."""
    from .permissions import rule_covers_words

    if reads_again(argv):
        return None
    text = written(argv)
    for rule in rules:
        found = re.fullmatch(r"(\w+)(?:\((.*)\))?", rule.strip(), re.DOTALL)
        if not found or found[1] not in SHELLS:
            continue
        if found[2] in (None, "*", text) or rule_covers_words(rule.strip(), found[1], argv, text, [Path.cwd()]):
            return rule
    return None


def refused(argv: list[str]) -> str | None:
    """Why the agent or the Maestro that runs ``orq lock run`` may not run these words, or None. Closed by default."""
    try:
        rules = json.loads(os.environ.get(RULES_ENV) or "{}")
        deny, allow = [str(r) for r in rules.get("deny") or []], [str(r) for r in rules.get("allow") or []]
    except (ValueError, TypeError, AttributeError):
        return "no se entienden las reglas de permisos de este agente"
    rule = denied_by(deny, written(argv), argv)
    if rule:
        return f"la regla {rule} lo deniega, igual que si se lanzara sin orq lock run"
    # used up also when a rule allows it: it was for this launch
    if redeem(os.environ.get("ORQ_AGENT", ""), argv, answered=reads_again(argv)) or allowed_by(allow, argv):
        return None
    return ("ninguna regla con la que se lanzó este agente permite esa orden y nadie la ha aprobado. Para pedirla, lánzala "
            "suelta y escrita así, con cada palabra literal o entre comillas simples: orq lock run --name <cerrojo> -- "
            "<programa> <argumentos>; si tu herramienta pregunta, orq se lo pasa a la persona. No busques un rodeo: si no "
            "se puede pedir, dilo en tu respuesta. Las palabras que recibió, y las que hay que aprobar, son "
            f"{json.dumps(argv, ensure_ascii=False)}: si no son las que escribiste, tu consola las cambió (Git Bash hace "
            "de /sdcard/x una ruta de Windows; //sdcard/x o PowerShell la dejan como está)")


# -- running it ----------------------------------------------------------------------------------------------------


def find(command: str) -> str | None:
    """The program a command names, as a shell finds it: a path as it is, a bare name only in ``PATH``. Windows (and
    ``shutil.which``) would also look in the current folder, where an agent may write a ``git.exe`` of its own."""
    if os.path.dirname(command):
        return shutil.which(command)
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip('"')
        found = shutil.which(os.path.join(folder, command)) if os.path.isabs(folder) else None
        if found:
            return found
    return None


def script_refused(program: str, argv: list[str]) -> str | None:
    """Why an agent may not run this program with these arguments, or None. Windows hands a ``.cmd`` or a ``.bat`` (npm,
    npx…) to cmd.exe, which reads the arguments again: `"& calc &"` would be another command, that nobody judged."""
    if sys.platform != "win32" or not re.search(r"\.(?:cmd|bat)$", program.rstrip(". "), re.IGNORECASE):
        return None
    if not any(_CMD_READS.search(arg) for arg in argv[1:]):
        return None
    return (f"{Path(program).name} es un script de cmd, que volvería a interpretar los argumentos con comillas dobles, saltos "
            f"de línea o alguno de los signos % & | < > ^. Quítalos, llama al programa que hay detrás (node, python…) o "
            f"pide `cmd /c …` tal cual")


def execute(program: str, argv: list[str]) -> int:
    """Run it, wait for it and return its exit code. Ctrl+C reaches it too: it decides when to end."""
    env = dict(os.environ)
    env[RUNS_ENV] = ",".join(part for part in (env.get(RUNS_ENV, ""), str(os.getpid())) if part)
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        proc = subprocess.Popen([program, *argv[1:]], env=env)
    except OSError as exc:
        print(f"No se pudo ejecutar {argv[0]}: {exc}", file=sys.stderr)
        return 126
    while True:
        try:
            code = proc.wait()
            break
        except KeyboardInterrupt:
            continue
    if code < 0:
        return 128 - code               # ended by a signal, as a shell says it
    return code if code <= 0x7FFFFFFF else code - 2 ** 32       # Windows: the same 32 bits, as sys.exit takes them


def outer_runs() -> list[int]:
    return [int(p) for p in os.environ.get(RUNS_ENV, "").split(",") if p.isdigit()]
