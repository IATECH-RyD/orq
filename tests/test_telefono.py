"""``orq telefono`` (core/telefono.py) with an adb that touches no phone (fakes/fake_adb.py)."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import git

from orq import cli
from orq.adapters.base import MODE_MAESTRO, MODE_READONLY, PHONE_RULES, RunSpec
from orq.adapters.claude import ClaudeAdapter
from orq.config import load_profile
from orq.core import context, lanzamiento, locks, maestro_permits, permissions as P, telefono
from orq.core.mailbox import DecisionStore, Mailbox
from orq.core.models import AgentReq, Ticket
from orq.core.runner import TicketSpec

FAKE = Path(__file__).parent / "fakes" / "fake_adb.py"


class Phone:
    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.log, self.patch = tmp_path / "adb.log", monkeypatch
        monkeypatch.setattr(telefono, "program", lambda: [sys.executable, str(FAKE)])
        self.set()

    def set(self, devices: dict | None = None, say: dict | None = None) -> None:
        self.patch.setenv("FAKE_ADB", json.dumps({"log": str(self.log), "say": say or {},
                                                  "devices": {"ABC": "device"} if devices is None else devices}))

    def calls(self) -> list[dict]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def done(self) -> list[list[str]]:
        """What was asked of the phone, without the serial."""
        return [c["args"][2:] for c in self.calls() if c["args"] != ["devices"]]


@pytest.fixture
def phone(tmp_path, monkeypatch) -> Phone:
    return Phone(tmp_path, monkeypatch)


def orq(repo: Path, *words: str) -> int:
    action, *rest = words
    return cli.main(["telefono", action, "-C", str(repo), *rest])


def as_author(repo: Path, monkeypatch, *names: str, mode: str = "author") -> Path:
    """This process is the author of T-001, which declared these locks; its work folder."""
    profile = load_profile(repo)
    work = profile.state_dir / "worktrees" / "T-001"
    git(repo, "worktree", "add", "-q", str(work), "-b", "orq/t-001")
    Mailbox(profile.state_dir / "mailbox").create(
        Ticket(id="T-001", kind="implement", title="x", locks=list(names), worktree=str(work), author=AgentReq(model="opus", role="autor")))
    spec = TicketSpec(agent_id="a", engine="claude", model="m", cwd=work, role="autor", ticket_id="T-001", lock_names=list(names))
    for key, value in {"ORQ_MODE": mode, "ORQ_ROLE": "autor", "ORQ_TICKET": "T-001", "ORQ_AGENT": "a",
                       "ORQ_LOCK_PROJECT": profile.name, "ORQ_RUN_RULES": lanzamiento.rules_env(spec)}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(work)
    return work


# -- each order ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("words, calls, says", [
    (["estado"], [["shell", "wm size"], ["shell", "getprop ro.product.model"], ["shell", "getprop ro.build.version.release"]],
     "Teléfono ABC listo: Modelo X, Android 15, pantalla 1080x2400"),
    (["captura"], [["exec-out", "screencap -p"]], "Captura de 1080x2400: "),
    (["toca", "10", "20"], [["shell", "input tap 10 20"]], "Tocado en 10,20."),
    (["desliza", "1", "2", "3", "4", "--ms", "50"], [["shell", "input swipe 1 2 3 4 50"]], "Deslizado"),
    (["escribe", "hola"], [["shell", "input text hola"]], "Escrito: hola"),
    (["tecla", "atras"], [["shell", "input keyevent KEYCODE_BACK"]], "Tecla atras"),
    (["tecla", "KEYCODE_HOME"], [["shell", "input keyevent KEYCODE_HOME"]], "Tecla"),
    (["instala", "APK"], [["install", "-r", "APK"]], "Instalado mi app.apk."),
    (["abre", "com.empresa.app"], [["shell", "monkey -p com.empresa.app -c android.intent.category.LAUNCHER 1"]], "Abierto"),
    (["abre", "com.empresa.app/.Uno$Dos"], [["shell", "am start -n 'com.empresa.app/.Uno$Dos'"]], "Abierto"),
    (["registro"], [["shell", "logcat -d -v threadtime"]], "Registro, 300 líneas: "),
    (["registro", "--filtro", "Unity", "--lineas", "7"], [["shell", "logcat -d -v threadtime -s Unity:V"]], "Registro, 7 líneas: "),
    (["grabar", "3"], [["shell", "screenrecord --time-limit 3 REMOTO"], ["pull", "REMOTO", "LOCAL"], ["shell", "rm -f REMOTO"]],
     "Grabación de 3 s: "),
])
def test_each_order_reaches_adb_under_the_phone_lock_and_gives_it_back(repo, tmp_path, phone, capsys, words, calls, says):
    apk = tmp_path / "mi app.apk"
    apk.write_bytes(b"x")
    assert orq(repo, *[str(apk) if w == "APK" else w for w in words]) == 0
    out = capsys.readouterr().out
    assert says in out and out.count("\n") == 1
    done = [[re.sub(r"/sdcard/orq-\w+\.mp4", "REMOTO", w) for w in call] for call in phone.done()]
    for call in done:
        if call[0] == "pull":
            call[2] = "LOCAL"
    assert done == [[str(apk) if w == "APK" else w for w in call] for call in calls]
    assert all(c["held"] == ["phone"] for c in phone.calls())
    assert locks.holder_of("phone") is None and locks.waits() == []


@pytest.mark.parametrize("words, say, why", [
    (["toca", "1", "2"], [1, "error: closed"], "error: closed"),
    (["escribe", "ñ"], [0, "Exception occurred\njava.lang.NullPointerException: x"], "tildes"),
    (["tecla", "RARA"], [0, "Error: Unknown keycode: KEYCODE_RARA"], "Unknown keycode"),
    (["abre", "com.no.esta"], [0, "** No activities found to run, monkey aborted."], "No activities found"),
    (["captura"], [0, "sin pantalla"], "captura entera: sin pantalla"),
    (["grabar", "1"], [1, "Unable to record"], "Unable to record"),
])
def test_what_adb_could_not_do_is_said_and_the_lock_goes_back(repo, phone, capsys, words, say, why):
    phone.set(say={start: say for start in ("shell input", "shell monkey", "exec-out", "shell screenrecord")})
    assert orq(repo, *words) == 1
    got = capsys.readouterr()
    assert why in got.err and got.err.count("\n") == 1 and not got.out
    assert locks.holder_of("phone") is None and not list(repo.glob(".orq-adjuntos/*"))
    if words[0] == "grabar":
        assert phone.done()[-1][1].startswith("rm -f /sdcard/orq-")


@pytest.mark.parametrize("words", [["toca", "1", "-2"], ["toca", "1", "a;b"], ["grabar", "181"], ["grabar", "0"], ["abre"], []])
def test_bad_arguments_never_reach_adb(repo, phone, words):
    with pytest.raises(SystemExit) as end:
        cli.main(["telefono", *words])
    assert end.value.code == 2 and not phone.calls()


@pytest.mark.parametrize("words", [["abre", "x; reboot"], ["tecla", "a b"], ["instala", "no-esta.apk"], ["escribe", "a\nb"],
                                   ["registro", "--filtro=-c"]])
def test_what_makes_no_sense_is_said_without_taking_the_lock(repo, phone, words):
    assert orq(repo, *words) == 1 and not phone.calls() and not locks.locks_file().exists()


def test_the_log_of_a_package_is_its_processes_and_what_names_it(repo, phone, capsys):
    assert orq(repo, "registro", "--filtro", "com.empresa.app", "--lineas", "5000") == 0
    text = Path(capsys.readouterr().out.strip().split("líneas: ")[1]).read_text(encoding="utf-8")
    assert len(text.splitlines()) == 201 and "  88  99 E Unity" not in text and "Process: com.empresa.app" in text
    phone.set(say={"shell pidof": [1, ""]})
    assert orq(repo, "registro", "--filtro", "com.empresa.app") == 0
    assert "1 líneas; com.empresa.app no está en marcha" in capsys.readouterr().out


# -- the lock ------------------------------------------------------------------------------------------------------

def test_it_waits_its_turn_and_ends_with_2_when_it_does_not_come(repo, phone, capsys):
    locks.reserve("phone", "otro")
    assert orq(repo, "toca", "1", "2", "--timeout-min", "0") == 2
    assert "tomado por otro" in capsys.readouterr().err and not phone.calls() and locks.waits() == []
    assert locks.holder_of("phone").holder == "otro"
    assert orq(repo, "toca", "1", "2", "--timeout-min", "0", "--by", "otro") == 0      # it is the one who has it
    assert locks.holder_of("phone").holder == "otro"


def test_inside_an_orq_lock_run_or_with_the_lock_of_its_ticket_it_does_not_wait_for_itself(repo, phone, monkeypatch):
    pid = os.getppid()
    assert locks.ask(["phone"], "fuera", pid=pid, run=True).ok
    monkeypatch.setenv("ORQ_LOCK_RUN", str(pid))
    assert orq(repo, "toca", "1", "2", "--timeout-min", "0") == 0 and locks.holder_of("phone").holder == "fuera"
    monkeypatch.delenv("ORQ_LOCK_RUN")
    locks.release("phone")
    as_author(repo, monkeypatch, "phone")
    name = load_profile(repo).name
    assert locks.ask(["phone"], f"orq {name} T-001", pid=os.getpid(), project=name, ticket="T-001").ok
    assert cli.main(["telefono", "toca", "1", "2", "--timeout-min", "0"]) == 0
    assert locks.holder_of("phone").holder == f"orq {name} T-001"


def test_an_adb_that_hangs_is_ended_and_the_lock_goes_back(repo, phone, monkeypatch, capsys):
    monkeypatch.setattr(telefono, "TOUCH_S", 1.0)
    phone.set(say={"shell input": "hang"})
    before = time.monotonic()
    assert orq(repo, "toca", "1", "2") == 1
    assert time.monotonic() - before < 30 and "no respondió en 1 s" in capsys.readouterr().err
    assert locks.holder_of("phone") is None


# -- the phone that is not there -----------------------------------------------------------------------------------

@pytest.mark.parametrize("devices, extra, why", [
    ({}, [], "no hay ningún teléfono"),
    ({"ABC": "device", "DEF": "device"}, [], "varios teléfonos (ABC, DEF): di cuál con --serie"),
    ({"ABC": "unauthorized"}, [], "no ha autorizado"),
    ({"ABC": "offline"}, [], "no está listo (offline)"),
    ({"ABC": "device"}, ["--serie", "XYZ"], "no está conectado el teléfono XYZ"),
])
def test_without_a_phone_ready_it_says_why_in_a_line(repo, phone, capsys, devices, extra, why):
    phone.set(devices)
    for words in (["estado"], ["captura"], ["toca", "1", "2"]):
        assert orq(repo, *words, *extra) == 1
        err = capsys.readouterr().err
        assert why in err and err.count("\n") == 1
    assert not phone.done() and locks.holder_of("phone") is None


def test_with_several_phones_the_order_goes_to_the_one_said(repo, phone):
    phone.set({"ABC": "device", "DEF": "device"})
    assert orq(repo, "toca", "1", "2", "--serie", "DEF") == 0
    assert phone.calls()[-1]["args"] == ["-s", "DEF", "shell", "input tap 1 2"]


def test_without_adb_or_with_one_that_does_not_answer(repo, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert orq(repo, "estado") == 1 and "no encuentro adb en el PATH" in capsys.readouterr().err
    phone = Phone(tmp_path, monkeypatch)
    phone.set(say={"devices": "hang"})
    monkeypatch.setattr(telefono, "QUICK_S", 1.0)
    assert orq(repo, "estado") == 1 and "no respondió" in capsys.readouterr().err


# -- what reaches the phone ----------------------------------------------------------------------------------------

NASTY = ["a b", "it's", 'di "hola"', "a; reboot", "$HOME $(id) `id`", "a && b | c > d", "*?[x] ~ #!", "\\n \\", "100%", "100%s", "%%s s",
         "-x", "<&>"]


def typed(calls: list[list[str]], words=shlex.split) -> str:
    """What the ``input text`` of Android writes for these calls."""
    out = ""
    for kind, line in calls:
        got = words(line)
        assert kind == "shell" and got[:2] == ["input", "text"] and len(got) == 3
        out += got[2].replace("%s", " ")
    return out


@pytest.mark.parametrize("text", NASTY)
def test_a_text_reaches_the_phone_as_it_was_written(repo, phone, text):
    assert orq(repo, "escribe", "--", text) == 0
    assert typed(phone.done()) == text


@pytest.mark.skipif(shutil.which("sh") is None, reason="no hay un sh con el que leerlo")
@pytest.mark.parametrize("text", NASTY)
def test_a_real_shell_reads_each_word_as_it_is(text):
    def read(line: str) -> list[str]:
        script = "input() { printf '%s\\0' input \"$@\"; }\n" + line
        return subprocess.run(["sh"], input=script.encode(), capture_output=True).stdout.decode().split("\0")[:-1]
    assert typed(telefono.text_calls(text), read) == text


# -- where it is kept ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("words", [["captura"], ["registro"], ["grabar", "1"]])
@pytest.mark.parametrize("ticket", [True, False])
def test_files_go_to_the_attachments_never_to_git(repo, phone, monkeypatch, capsys, words, ticket):
    root = as_author(repo, monkeypatch, "phone") if ticket else repo
    assert cli.main(["telefono", *words, *([] if ticket else ["-C", str(repo)])]) == 0
    path = Path(capsys.readouterr().out.strip().split(": ", 1)[1])
    assert path.is_file() and path.stat().st_size and path.parent.resolve() == (root / ".orq-adjuntos").resolve()
    git(root, "add", "-A")
    assert git(root, "status", "--porcelain") == ""


def test_a_gate_leaves_them_with_what_its_ticket_delivered(repo, phone, monkeypatch, capsys):
    as_author(repo, monkeypatch, "phone", mode="gate")
    assert cli.main(["telefono", "captura"]) == 0
    folder = load_profile(repo).state_dir / "deliveries" / "T-001-adjuntos"
    assert Path(capsys.readouterr().out.strip().split(": ", 1)[1]).parent == folder


def test_a_folder_outside_the_project_or_that_git_would_take_is_refused(repo, phone, capsys):
    (repo / "orq.toml").write_text("[project]\nname = 'juego'\nattachments_dir = '../fuera'\n", encoding="utf-8")
    assert orq(repo, "captura") == 1 and "dentro del proyecto" in capsys.readouterr().err
    (repo / "orq.toml").write_text("[project]\nname = 'juego'\nattachments_dir = 'fotos'\n", encoding="utf-8")
    (repo / ".gitignore").write_text("!/fotos/\n", encoding="utf-8")          # it wins over what orq writes
    assert orq(repo, "captura") == 1 and "git no ignora" in capsys.readouterr().err
    assert not phone.calls()


# -- who may -------------------------------------------------------------------------------------------------------

def test_only_the_author_of_a_ticket_that_declared_the_lock_may(repo, phone, monkeypatch, capsys):
    as_author(repo, monkeypatch, "unity")
    monkeypatch.setenv("ORQ_RUN_RULES", json.dumps({"deny": [], "allow": ["Bash(orq *)", *PHONE_RULES]}))   # whatever its rules
    assert cli.main(["telefono", "toca", "1", "2"]) == 126
    assert "declaró el cerrojo phone" in capsys.readouterr().err and not phone.calls()
    box = Mailbox(load_profile(repo).state_dir / "mailbox")
    ticket = box.get("T-001")
    ticket.locks = ["Phone"]
    box.save(ticket)
    assert cli.main(["telefono", "toca", "1", "2"]) == 0
    monkeypatch.setenv("ORQ_MODE", MODE_READONLY)
    assert cli.main(["telefono", "toca", "1", "2"]) == 126                          # its reviewer
    monkeypatch.setenv("ORQ_MODE", "author")
    monkeypatch.setenv("ORQ_RUN_RULES", json.dumps({"deny": ["Bash(orq telefono instala*)"], "allow": []}))
    Path("x.apk").write_bytes(b"x")
    assert cli.main(["telefono", "instala", "x.apk"]) == 126 and "lo deniega" in capsys.readouterr().err


def test_an_author_installs_only_what_is_in_its_folder(repo, tmp_path, phone, monkeypatch, capsys):
    as_author(repo, monkeypatch, "phone")
    (tmp_path / "otra.apk").write_bytes(b"x")
    assert cli.main(["telefono", "instala", str(tmp_path / "otra.apk")]) == 1
    assert "de su carpeta" in capsys.readouterr().err and not phone.calls()
    Path("mia.apk").write_bytes(b"x")
    assert cli.main(["telefono", "instala", "mia.apk"]) == 0


async def test_its_engine_does_not_ask_for_it_and_no_other_rule_changes(tmp_path, monkeypatch):
    def spec(*names: str, **kw) -> TicketSpec:
        return TicketSpec(agent_id="a", engine="claude", model="m", cwd=tmp_path, ticket_id="T-001", lock_names=list(names),
                          allowed_tools=["Bash(git status*)"], **kw)
    assert spec("Phone").allowed_tools == ["Bash(git status*)", *PHONE_RULES]
    for other in (spec("unity", "adb"), spec("phone", mode=MODE_READONLY), spec("phone", mode=MODE_MAESTRO)):
        assert other.allowed_tools == ["Bash(git status*)"]
    argv = ClaudeAdapter().build_argv(spec("phone"))
    assert PHONE_RULES[0] in argv[argv.index("--allowedTools"):argv.index("--disallowedTools")]
    permissions = P.Permissions(tmp_path, DecisionStore(tmp_path / "decisions"))
    asked = lambda command, who: permissions.allowed("Bash", {"command": command}, who)  # noqa: E731
    assert asked("orq telefono escribe 'a; b'", spec("phone")) and not asked("orq telefono captura", spec("unity"))
    for command in ("adb devices", "orq lock run --name phone -- adb devices", "orq telefono captura; adb shell", "orq status"):
        assert not asked(command, spec("phone"))


def _as_maestro(monkeypatch, repo: Path, *allow: str, deny: tuple = (), agent: str = "maestro") -> None:
    rules = json.loads(lanzamiento.rules_env(RunSpec(agent_id="maestro", engine="claude", model="m", cwd=repo, mode=MODE_MAESTRO)))
    for key, value in {"ORQ_MODE": "maestro", "ORQ_ROLE": "maestro", "ORQ_AGENT": agent, "ORQ_MODEL": "claude:opus",
                       "ORQ_RUN_RULES": json.dumps({"deny": [*deny], "allow": [*rules["allow"], *allow]})}.items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("answer, code", [(P.ALLOW, 0), (P.DENY, 126), (None, 126)])
def test_the_maestro_asks_the_person_as_for_adb_under_phone(repo, phone, monkeypatch, answer, code):
    asked = []

    async def wait(self, decision_id):
        asked.append(self.decisions.get(decision_id))
        assert locks.holder_of("phone") is None              # nobody waits for the phone meanwhile
        return answer
    monkeypatch.setattr(P.Permissions, "_wait", wait)
    _as_maestro(monkeypatch, repo)
    assert orq(repo, "escribe", "a b") == code
    assert len(asked) == 1 and "escribe" in asked[0].question and asked[0].kind == "permiso"
    assert bool(phone.calls()) == (code == 0)


def test_a_rule_for_adb_is_enough_for_the_maestro_and_one_against_it_too(repo, phone, monkeypatch, capsys):
    async def nobody(self, decision_id):
        raise AssertionError("no había que preguntarlo")
    monkeypatch.setattr(P.Permissions, "_wait", nobody)
    _as_maestro(monkeypatch, repo, "Bash(adb shell input*)")
    assert orq(repo, "toca", "1", "2") == 0
    _as_maestro(monkeypatch, repo, "Bash(adb*)", deny=("Bash(adb install*)",))
    (repo / "x.apk").write_bytes(b"x")
    assert orq(repo, "instala", str(repo / "x.apk")) == 126 and "deniega adb" in capsys.readouterr().err
    _as_maestro(monkeypatch, repo, agent="")                 # the session of a phone: nobody answers there
    assert orq(repo, "captura") == 126


def test_the_maestro_may_allow_an_agent_the_order_as_adb_under_phone(tmp_path):
    ask_for = lambda command: maestro_permits.refusal(  # noqa: E731
        {"tool": "Bash", "input": {"command": command}, "cwd": str(tmp_path), "ticket": "T-001"})
    assert ask_for("orq telefono captura") is None and ask_for("orq telefono escribe 'usa adb'") is None
    for command in ("orq telefono captura; adb shell", "./orq telefono escribe adb", "orq status adb"):
        assert "cerrojo phone" in ask_for(command)
    assert "fuera de la carpeta" in ask_for("orq telefono instala C:/otra/x.apk")


def test_the_brief_tells_the_orders_only_to_who_declared_the_lock(repo):
    profile = load_profile(repo)
    brief = lambda *names: context.author_brief(Ticket(id="T-001", title="x", locks=list(names)), profile, "wt", "r")  # noqa: E731
    told = brief("Phone")
    assert all(f"`{action}" in told for action in ("estado", "captura", "toca", "desliza", "escribe", "tecla", "instala", "abre",
                                                   "registro", "grabar"))
    assert "orq telefono" not in brief("unity") and "orq telefono" not in brief()
