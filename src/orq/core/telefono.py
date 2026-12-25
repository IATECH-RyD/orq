"""An Android phone connected over USB, for the agents that test an app on it: ``orq telefono``.

Every order is one or a few calls to adb made by orq, with a limit of time each and under the lock ``phone`` only while
they run (``ordenes.cerrojos.cmd_telefono``, with the same queue as ``orq lock run``). An agent never gets adb itself.

**What reaches the phone.** adb gets its arguments as a list, but joins those of ``adb shell`` and hands them to the
shell of the phone. So everything for that shell goes through ``shell``, which quotes each word.

**Who may** (``refused``). The person, and a gate, whose command is the profile's, if no agent nor Maestro is above it. An agent of a ticket, if the ticket
declared the lock ``phone``: that is read from the ticket, not from what the agent says. Its engine lets it through
without asking (``adapters/base.py`` ``RunSpec``). The Maestro, under the rules it has for adb under ``phone``: what
denies adb to it denies this, a rule that allows it is enough, and for the rest the person is asked.

**Where it is kept** (``folder_for``). A screenshot may carry personal data: it goes to the attachments folder, which git
ignores, and only its path is printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shlex
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from ..adapters.base import MODE_AUTHOR, PHONE_LOCK, RunSpec
from ..config import Profile, load_profile, repository
from . import caller, deliveries, lanzamiento
from .models import Ticket

#: seconds each kind of call may take: adb hangs when the phone or its server does
QUICK_S, TOUCH_S, DUMP_S, PULL_S, INSTALL_S = 20.0, 30.0, 60.0, 120.0, 300.0
TEXT_MAX = 1000
#: how long the Maestro's order waits for the person: less than the longest its shell tool waits
ASK_S = 9 * 60.0

KEYS = {"atras": "BACK", "atrás": "BACK", "inicio": "HOME", "recientes": "APP_SWITCH", "intro": "ENTER", "borrar": "DEL",
        "tabulador": "TAB", "espacio": "SPACE", "encender": "POWER", "despertar": "WAKEUP", "dormir": "SLEEP",
        "arriba": "DPAD_UP", "abajo": "DPAD_DOWN", "izquierda": "DPAD_LEFT", "derecha": "DPAD_RIGHT",
        "centro": "DPAD_CENTER", "subir-volumen": "VOLUME_UP", "bajar-volumen": "VOLUME_DOWN"}

_PACKAGE = re.compile(r"[A-Za-z]\w*(?:\.\w+)+", re.ASCII)
_ACTIVITY = re.compile(r"[A-Za-z]\w*(?:\.\w+)+/[\w.$]+", re.ASCII)
_PNG = b"\x89PNG\r\n\x1a\n"
#: adb and the programs of the phone say many failures only in what they print
_FAILED = re.compile(r"\bError\b|Exception\b|\bFailure\b|No activities found|: not found|inaccessible or not found")


class TelefonoError(Exception):
    """Why an order could not be done, in one line."""


@dataclass
class Order:
    """One ``orq telefono``, checked before the lock is asked for. ``calls``: the arguments of adb that do it."""

    action: str
    calls: list[list[str]]
    args: argparse.Namespace
    remote: str = ""


def shell(*words: str) -> list[str]:
    """``adb shell`` with each word as it is, whatever it has inside."""
    return ["shell", " ".join(shlex.quote(word) for word in words)]


def text_calls(text: str) -> list[list[str]]:
    """The ``input text`` that write a text. ``input`` reads ``%s`` as a space, so a space goes as ``%s`` and a ``%s`` of
    the text is written in two calls."""
    pieces = re.split(r"(?<=%)(?=s)", text)
    return [shell("input", "text", piece.replace(" ", "%s")) for piece in pieces]


def prepare(args: argparse.Namespace, *, only_in: Path | None = None) -> Order:
    """The order with its arguments checked. ``only_in``: the folder an agent's APK has to be in."""
    action, remote = args.action, ""
    if action == "estado":
        calls = [shell("wm", "size")]
    elif action == "captura":
        calls = [["exec-out", "screencap -p"]]
    elif action == "toca":
        calls = [shell("input", "tap", str(args.x), str(args.y))]
    elif action == "desliza":
        calls = [shell("input", "swipe", *map(str, (args.x1, args.y1, args.x2, args.y2, args.ms)))]
    elif action == "escribe":
        text = " ".join(args.texto)
        if not text or len(text) > TEXT_MAX:
            raise TelefonoError(f"el texto tiene que tener entre 1 y {TEXT_MAX} caracteres")
        if not text.isprintable():
            raise TelefonoError("el texto lleva saltos de línea u otros signos de control: escríbelo por partes, con "
                                "orq telefono tecla intro entre ellas")
        calls = text_calls(text)
    elif action == "tecla":
        name = KEYS.get(args.nombre.lower(), args.nombre.upper())
        if not re.fullmatch(r"\w+", name, re.ASCII):
            raise TelefonoError(f"no conozco la tecla {args.nombre}: usa {', '.join(sorted(set(KEYS) - {'atrás'}))} o un "
                                f"nombre de Android (KEYCODE_BACK)")
        calls = [shell("input", "keyevent", name if name.isdigit() or name.startswith("KEYCODE_") else f"KEYCODE_{name}")]
    elif action == "instala":
        apk = Path(args.apk).resolve()
        if apk.suffix.lower() != ".apk" or not apk.is_file():
            raise TelefonoError(f"no encuentro el archivo .apk {args.apk}")
        if only_in is not None and not apk.is_relative_to(only_in.resolve()):
            raise TelefonoError("un agente de un ticket solo instala un .apk de su carpeta de trabajo")
        calls = [["install", "-r", os.fspath(apk)]]
    elif action == "abre":
        if _ACTIVITY.fullmatch(args.paquete):
            calls = [shell("am", "start", "-n", args.paquete)]
        elif _PACKAGE.fullmatch(args.paquete):
            calls = [shell("monkey", "-p", args.paquete, "-c", "android.intent.category.LAUNCHER", "1")]
        else:
            raise TelefonoError(f"{args.paquete} no es un paquete (com.empresa.app) ni una actividad (com.empresa.app/.Principal)")
    elif action == "registro":
        what = args.filtro or ""
        if what.startswith("-") or (what and not what.isprintable()):
            raise TelefonoError("--filtro es un paquete (com.empresa.app) o una etiqueta (Unity)")
        by_tag = bool(what) and not _PACKAGE.fullmatch(what)
        calls = [shell("logcat", "-d", "-v", "threadtime",
                       *(["-s", what if ":" in what else f"{what}:V"] if by_tag else []))]
    elif action == "grabar":
        remote = f"/sdcard/orq-{uuid.uuid4().hex[:12]}.mp4"
        calls = [shell("screenrecord", "--time-limit", str(args.segundos), remote)]
    else:
        raise TelefonoError(f"no existe orq telefono {action}")
    return Order(action, calls, args, remote)


# -- adb -----------------------------------------------------------------------------------------------------------


def program() -> list[str]:
    """adb, as a list to put its arguments after."""
    found = lanzamiento.find("adb")
    if found is None:
        raise TelefonoError("no encuentro adb en el PATH: instala las platform-tools de Android o añade su carpeta al PATH")
    return [found]


def _line(text: str) -> str:
    """What adb said went wrong: the line that says it, else the last."""
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip() and not line.startswith("* ")]
    said = next((line for line in lines if _FAILED.search(line)), lines[-1] if lines else "")
    return said[:300]


class Adb:
    def __init__(self, command: list[str], serial: str = "") -> None:
        self.command, self.serial = command, serial

    def run(self, args: list[str], timeout: float) -> tuple[int, bytes, str]:
        """One call: its code, what it wrote and what it said went wrong. Through files, not pipes: the server adb starts
        inherits them and would keep a pipe open for ever."""
        argv = [*self.command, *(["-s", self.serial] if self.serial else []), *args]
        why = lanzamiento.script_refused(self.command[0], argv)
        if why:
            raise TelefonoError(why)
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            try:
                proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, creationflags=flags)
            except OSError as exc:
                raise TelefonoError(f"no se pudo ejecutar adb: {exc}") from exc
            try:
                code = proc.wait(timeout)
            except subprocess.TimeoutExpired:
                raise TelefonoError(f"adb no respondió en {timeout:.0f} s: mira el cable y la pantalla del teléfono") from None
            finally:
                if proc.poll() is None:
                    proc.kill()
                    try:
                        proc.wait(5)
                    except subprocess.TimeoutExpired:
                        pass
            out.seek(0)
            err.seek(0)
            return code, out.read(), err.read().decode("utf-8", errors="replace")

    def text(self, args: list[str], timeout: float, *, read: bool = False) -> str:
        """What a call printed; ``TelefonoError`` if it failed. ``read``: what it prints is data of the phone's, where a
        word like «Error» says nothing of the call."""
        code, raw, err = self.run(args, timeout)
        out = raw.decode("utf-8", errors="replace")
        if code != 0 or (not read and _FAILED.search(out + "\n" + err)):
            raise TelefonoError(_line(err + "\n" + out) or f"adb terminó con el código {code}")
        return out


def choose(command: list[str], serial: str | None) -> Adb:
    """The phone the order is for, ready; ``TelefonoError`` saying what is missing."""
    out = Adb(command).text(["devices"], QUICK_S, read=True)
    seen = dict(line.rstrip().rsplit("\t", 1) for line in out.splitlines() if "\t" in line.rstrip())
    if not seen:
        raise TelefonoError("no hay ningún teléfono conectado: conéctalo por USB con la depuración USB activada")
    if serial is None and len(seen) > 1:
        raise TelefonoError(f"hay varios teléfonos ({', '.join(seen)}): di cuál con --serie")
    name = serial if serial is not None else next(iter(seen))
    if name not in seen:
        raise TelefonoError(f"no está conectado el teléfono {name}; veo {', '.join(seen)}")
    if seen[name] == "unauthorized":
        raise TelefonoError(f"el teléfono {name} no ha autorizado este ordenador: acepta el aviso de depuración USB en su pantalla")
    if seen[name] != "device":
        raise TelefonoError(f"el teléfono {name} no está listo ({seen[name]}): desbloquéalo o vuelve a conectarlo")
    return Adb(command, name)


# -- doing it ------------------------------------------------------------------------------------------------------


def _target(folder: Path, kind: str, suffix: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{kind}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}{suffix}"


def _log(adb: Adb, order: Order) -> tuple[list[str], str]:
    """The lines of the log that are asked for, and what to say of them."""
    what, note, pids = order.args.filtro or "", "", set()
    package = bool(_PACKAGE.fullmatch(what))
    if package:
        # it ends with 1 when the app is not running: its log is still worth having, that is where a crash is
        pids = set(adb.run(shell("pidof", what), QUICK_S)[1].decode("ascii", errors="ignore").split())
        note = "" if pids else f"; {what} no está en marcha: solo las líneas que lo nombran"
    lines = [line for line in adb.text(order.calls[0], DUMP_S, read=True).splitlines()
             if line.strip() and not line.startswith("--------- ")]
    if package:
        def its(line: str) -> bool:
            words = line.split(None, 3)
            return what in line or (len(words) > 2 and words[2] in pids)

        lines = [line for line in lines if its(line)]
    return lines[-order.args.lineas:], note


def perform(order: Order, command: list[str], folder: Path) -> str:
    """Do it, with the lock already taken, and say what was done."""
    args = order.args
    adb = choose(command, args.serie)
    if order.action == "estado":
        def said(*words: str) -> str:
            return " ".join(adb.text(shell(*words), QUICK_S, read=True).split())

        sizes = dict(re.findall(r"(Physical|Override) size: (\d+x\d+)", adb.text(order.calls[0], QUICK_S, read=True)))
        size = sizes.get("Override") or sizes.get("Physical") or "desconocida"
        return (f"Teléfono {adb.serial} listo: {said('getprop', 'ro.product.model')}, Android "
                f"{said('getprop', 'ro.build.version.release')}, pantalla {size} (en su posición natural).")
    if order.action == "captura":
        code, raw, err = adb.run(order.calls[0], TOUCH_S)
        at = raw.find(_PNG, 0, 4096)            # some phones write a warning before the picture
        if code != 0 or at < 0 or b"IEND" not in raw[-16:]:
            said = err or (raw[:2000].decode("utf-8", errors="replace") if at < 0 else "")
            raise TelefonoError("el teléfono no dio una captura entera" + (f": {_line(said)}" if said.strip() else ""))
        width, height = struct.unpack(">II", raw[at + 16:at + 24])
        path = _target(folder, "captura", ".png")
        path.write_bytes(raw[at:])
        return f"Captura de {width}x{height}: {path}"
    if order.action == "registro":
        lines, note = _log(adb, order)
        path = _target(folder, "registro", ".txt")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return f"Registro, {len(lines)} líneas{note}: {path}"
    if order.action == "grabar":
        path = _target(folder, "grabacion", ".mp4")
        try:
            adb.text(order.calls[0], args.segundos + TOUCH_S)
            adb.text(["pull", order.remote, os.fspath(path)], PULL_S, read=True)
            if not path.is_file() or not path.stat().st_size:
                raise TelefonoError("el teléfono no dejó ninguna grabación")
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        finally:
            try:
                adb.run(shell("rm", "-f", order.remote), QUICK_S)
            except TelefonoError:
                pass                            # what went wrong before is what is told
        return f"Grabación de {args.segundos} s: {path}"
    for call in order.calls:
        try:
            adb.text(call, INSTALL_S if order.action == "instala" else TOUCH_S)
        except TelefonoError as exc:
            if order.action == "escribe" and not " ".join(args.texto).isascii():
                raise TelefonoError(f"{exc} (input text no sabe escribir algunos signos, como tildes o emojis)") from exc
            raise
    return {
        "toca": lambda: f"Tocado en {args.x},{args.y}.",
        "desliza": lambda: f"Deslizado de {args.x1},{args.y1} a {args.x2},{args.y2} en {args.ms} ms.",
        "escribe": lambda: f"Escrito: {' '.join(args.texto)}",
        "tecla": lambda: f"Tecla {args.nombre} pulsada.",
        "instala": lambda: f"Instalado {Path(args.apk).name}.",
        "abre": lambda: f"Abierto {args.paquete}.",
    }[order.action]()


# -- who and where -------------------------------------------------------------------------------------------------


def ticket_of(cwd: Path) -> tuple[Profile, Ticket] | None:
    """The ticket this process works on and its project. A work folder is a git worktree: its project is that of the
    checkout it was made from."""
    from .mailbox import Mailbox, MailboxError

    ticket_id = os.environ.get("ORQ_TICKET", "")
    if not re.fullmatch(r"[\w-]+", ticket_id):
        return None
    found = repository(cwd)
    for start in dict.fromkeys(f for f in (found[1] if found else None, cwd) if f):
        try:
            profile = load_profile(start)
            box = profile.state_dir / "mailbox"
            if (box / f"{ticket_id}.json").is_file():
                return profile, Mailbox(box).get(ticket_id)
        except (OSError, ValueError, MailboxError):
            continue
    return None


def _claims_gate() -> bool:
    """Whether this process says it is a gate, as orq leaves it (core/scheduler.py ``_gate_env``): with ``ORQ_MODE=gate``
    or, when the orq that runs it is the person's, with no mode and the role and the rules of one."""
    mode = os.environ.get("ORQ_MODE", "")
    return mode == caller.GATE or (not mode and os.environ.get("ORQ_ROLE") in ("compuerta", "integrador")
                                   and os.environ.get(lanzamiento.RULES_ENV) == lanzamiento.GATE_RULES)


def refused(profile: Profile, order: Order, who: str, ticket: Ticket | None) -> str | None:
    """Why whoever runs this may not, or None."""
    given = os.environ.get(lanzamiento.RULES_ENV)
    if who == caller.PERSON and not given:
        return None
    try:
        rules = json.loads(given or "{}")
        deny, allow = [str(r) for r in rules.get("deny") or []], [str(r) for r in rules.get("allow") or []]
    except (ValueError, TypeError, AttributeError):
        return "no se entienden las reglas de permisos de este agente"
    own = ["orq", "telefono", order.action]
    rule = lanzamiento.denied_by(deny, " ".join(own), own)
    if rule:
        return f"la regla {rule} lo deniega"
    if who != caller.MAESTRO:
        if _claims_gate():                      # its variables are whoever's put them: the processes above tell
            above = caller.identity_above()
            if above is None:
                return "no se puede saber quién lanzó esta compuerta (no se leen los procesos de los que desciende)"
            return (f"dice ser una compuerta, pero desciende de un proceso de «{above}», y una compuerta solo usa el teléfono "
                    f"si la lanza la sesión de la persona") if above else None
        if ticket is not None and os.environ.get("ORQ_MODE") == MODE_AUTHOR \
                and PHONE_LOCK in {name.strip().lower() for name in ticket.locks}:
            return None
        return ("solo usa el teléfono el autor de un ticket que declaró el cerrojo phone (--lock phone), y desde su carpeta. "
                "Si tu encargo lo necesita, dilo en tu entrega")
    return _maestro_refused(profile, order, deny, allow)


def _maestro_refused(profile: Profile, order: Order, deny: list[str], allow: list[str]) -> str | None:
    """The Maestro's: judged as the adb it would run under ``orq lock run --name phone``."""
    from .mailbox import DecisionStore
    from .permissions import Permissions

    serial = ["-s", order.args.serie] if order.args.serie else []
    # word by word, as a rule is written: `adb shell input tap 1 2`, not `adb shell "input tap 1 2"`
    calls = [["adb", *serial, call[0], *(word for arg in call[1:] for word in shlex.split(arg))]
             if call[0] in ("shell", "exec-out") else ["adb", *serial, *call] for call in order.calls]
    for argv in calls:
        rule = lanzamiento.denied_by(deny, lanzamiento.written(argv), argv)
        if rule:
            return f"la regla {rule} deniega adb, y orq telefono lo usa"
    permissions = Permissions(profile.state_dir, DecisionStore(profile.state_dir / "decisions"))
    if all(lanzamiento.allowed_by([*allow, *permissions.rules()], argv) for argv in calls):
        return None
    agent = os.environ.get("ORQ_AGENT", "")
    if not agent:                               # a session orq does not answer: nobody would see the question
        return "ninguna regla permite adb en esta sesión y aquí nadie puede aprobarlo"
    engine, _, model = os.environ.get("ORQ_MODEL", "").partition(":")
    powershell = sys.platform == "win32"
    quote = (lambda w: w if re.fullmatch(r"[\w./:\\-]+", w) else "'" + w.replace("'", "''") + "'") if powershell else shlex.quote
    command = " ".join(["orq", *map(quote, getattr(order.args, "_argv", None) or ["telefono", order.action])])
    # not as MODE_MAESTRO: its rule for any `orq` would answer by itself
    spec = RunSpec(agent_id=agent, engine=engine or "claude", model=model, cwd=profile.root, role="maestro")
    permissions.wait_s = ASK_S
    print("orq telefono: espera la respuesta de la persona al permiso.", file=sys.stderr, flush=True)
    answer = asyncio.run(permissions.ask(spec, {"tool_name": "PowerShell" if powershell else "Bash",
                                                "input": {"command": command}, "description": "usar el teléfono conectado"}))
    return None if answer.get("behavior") == "allow" else str(answer.get("message") or "la persona no lo autorizó")


def folder_for(profile: Profile, ticket: Ticket | None) -> Path:
    """The attachments folder, never one that git would take: the author's, in its work folder, from where orq collects
    it at the end of its turn; for a gate, where they end up; without a ticket, the project's."""
    from .worktrees import is_link

    rel = (profile.attachments_dir or "").strip().strip("/\\")
    if ticket is not None and (os.environ.get("ORQ_MODE") != MODE_AUTHOR or not ticket.worktree or not rel):
        return deliveries.attachments_dir(profile.state_dir, ticket.id)
    if not rel:
        return deliveries.attachments_dir(profile.state_dir, "telefono")
    if Path(rel).is_absolute() or ".." in Path(rel).parts:
        raise TelefonoError(f"[project] attachments_dir ({rel}) tiene que ser una carpeta dentro del proyecto")
    root = Path(ticket.worktree) if ticket is not None else profile.root
    folder = root
    for part in Path(rel).parts:
        folder = folder / part
        if is_link(folder):
            raise TelefonoError(f"la carpeta de adjuntos {folder} es un enlace: no guardo ahí lo del teléfono")
    deliveries.keep_out_of_git(root, rel)
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    seen = subprocess.run(["git", "check-ignore", "-q", f"{Path(rel).as_posix()}/x.png"], cwd=root, capture_output=True,
                          creationflags=flags)
    if seen.returncode == 1:                    # 128: it is not a repository
        raise TelefonoError(f"git no ignora la carpeta de adjuntos {folder}: no guardo ahí lo del teléfono")
    return folder
