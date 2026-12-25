"""The Maestro from a phone: the Claude Code session orq prepares, and the queue worker that goes with it."""

from __future__ import annotations

import io
import subprocess
import sys

from conftest import fake_argv

from orq import cli
from orq.config import MaestroSpec, load_profile
from orq.core import models as M
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.ordenes import comun, remoto, version


def test_a_claude_maestro_is_the_remote_session_itself_with_a_maestros_permissions(repo):
    argv = remoto.remote_command(load_profile(repo), MaestroSpec.parse("claude:fable@high"))
    assert argv[1:6] == ["--remote-control", "orq · proyecto", "--model", "fable", "--effort"] and argv[6] == "high"
    system = argv[argv.index("--append-system-prompt") + 1]
    assert system.startswith("Eres el Maestro de un orquestador llamado orq") and "`orq wait <id>`" in system
    assert "orq remote" in system                                    # how its tickets get executed
    denied = argv[argv.index("--disallowedTools") + 1:argv.index("--allowedTools")]
    allowed = argv[argv.index("--allowedTools") + 1:argv.index("--")]
    assert denied == ["Edit", "Write", "NotebookEdit"] and "Bash(orq *)" in allowed and "Bash(git log*)" in allowed
    assert argv[-2] == "--" and "orq status" in argv[-1]


def test_a_maestro_of_another_laboratory_is_reached_through_a_small_relay(repo):
    argv = remoto.remote_command(load_profile(repo), MaestroSpec.parse("agy:gemini-4-neon@high"), name="mi juego")
    assert argv[1:5] == ["--remote-control", "mi juego", "--model", "haiku"] and "--effort" not in argv
    system = argv[argv.index("--append-system-prompt") + 1]
    import re

    mark = re.search(r"orq say --maestro agy:gemini-4-neon@high - <<'(ORQ_FIN_[0-9A-F]{8})'", system)
    assert mark and system.count(mark.group(1)) >= 2 and "No contestas tú" in system
    other = remoto.remote_command(load_profile(repo), MaestroSpec.parse("agy:gemini-4-neon@high"))
    assert mark.group(1) not in other[other.index("--append-system-prompt") + 1]      # a mark of its own each time
    assert argv[argv.index("--allowedTools") + 1:argv.index("--")] == ["Bash(orq *)", "PowerShell(orq *)"]


def test_remote_print_shows_the_command_without_running_anything(repo, capsys):
    assert cli.main(["remote", "--maestro", "claude:opus@high", "--print", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "--remote-control" in out and "--model opus --effort high" in out
    assert cli.main(["remote", "--print", "-C", str(repo)]) == 0     # nothing chosen yet: Fable
    assert "--model fable --effort high" in capsys.readouterr().out


def test_say_talks_to_the_maestro_next_to_a_queue_worker_but_not_next_to_the_interface(repo, monkeypatch, capsys):
    original = Hub.__init__

    def with_fake_agents(self, *a, **k):
        original(self, *a, **k)
        self.argv_factory = fake_argv({"*": "ok"})
    monkeypatch.setattr(Hub, "__init__", with_fake_agents)
    profile = load_profile(repo)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])     # whoever holds the project
    try:
        profile.state_dir.mkdir(parents=True, exist_ok=True)
        (profile.state_dir / "orq.lock").write_text(str(other.pid), encoding="utf-8")
        # with the interface open, the message goes to its inbox, and that session's Maestro reads it (2026-12-01)
        assert cli.main(["say", "hola", "--maestro", "claude:opus@high", "-C", str(repo)]) == 0     # the interface
        assert "buzón" in capsys.readouterr().out
        (profile.state_dir / "orq.lock.kind").write_text("work 999999", encoding="utf-8")            # a killed worker's mark
        assert cli.main(["say", "hola", "--maestro", "claude:opus@high", "-C", str(repo)]) == 0     # is not believed
        capsys.readouterr()
        from orq.core import eventos
        assert [x["text"] for x in eventos.take(profile.state_dir)] == ["hola", "hola"]
        (profile.state_dir / "orq.lock.kind").write_text(f"work {other.pid}", encoding="utf-8")      # `orq work`
        monkeypatch.setattr(sys, "stdin", io.StringIO("un mensaje con 'comillas' y\ndos líneas\n"))
        assert cli.main(["say", "-", "--maestro", "claude:opus@high", "-C", str(repo)]) == 0
        out = capsys.readouterr().out
        assert "respuesta 1" in out and "Tickets en cola" not in out
    finally:
        other.kill()
        other.wait()


def test_the_worker_of_a_remote_session_leaves_once_its_owner_is_gone_and_nothing_is_left(repo, monkeypatch, capsys):
    original = Hub.__init__

    def with_fake_agents(self, *a, **k):
        original(self, *a, **k)
        self.argv_factory = fake_argv({"*": "ok"})
    monkeypatch.setattr(Hub, "__init__", with_fake_agents)
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    Hub(load_profile(repo)).mailbox.create(Ticket(id="T-001", kind="research", title="x", author=AgentReq(model="haiku")))
    # its owner is gone: it starts nothing new and leaves, instead of staying behind holding the project
    assert cli.main(["work", "--while-pid", str(gone.pid), "-C", str(repo)]) == 0
    profile = load_profile(repo)
    assert Hub(profile).mailbox.get("T-001").state == M.QUEUED
    assert "quedan en cola para el próximo orq: T-001" in capsys.readouterr().out
    assert not (profile.state_dir / "orq.lock.kind").exists()
    # while its owner lives it works the queue as usual (here, itself; --until-empty lets the test end)
    import os

    assert cli.main(["work", "--while-pid", str(os.getpid()), "--until-empty", "-C", str(repo)]) == 0
    assert Hub(profile).mailbox.get("T-001").state == M.DONE


def test_piped_text_is_read_as_utf8_whatever_the_console_says(monkeypatch):
    import io

    class Piped:
        buffer = io.BytesIO("¿Cómo va el ñandú? ✓\n".encode("utf-8"))

    monkeypatch.setattr(sys, "stdin", Piped())
    assert comun._stdin_text() == "¿Cómo va el ñandú? ✓\n"
    Piped.buffer = io.BytesIO("\ufeffcon BOM".encode("utf-8"))
    assert comun._stdin_text() == "con BOM"


def test_update_replaces_only_the_package_in_the_environment_orq_runs_from(monkeypatch, capsys):
    import subprocess as sp

    calls: list[list[str]] = []
    monkeypatch.setattr(version, "install_source", lambda: ("C:/codigo/orq", False))
    monkeypatch.setattr("shutil.which", lambda name: "uv" if name == "uv" else None)
    monkeypatch.setattr(sp, "run", lambda command, **kw: calls.append(command) or sp.CompletedProcess(command, 0))
    assert cli.main(["update"]) == 0
    assert calls == [["uv", "pip", "install", "--python", sys.executable, "--reinstall-package", "orq", "C:/codigo/orq"]]
    # an editable install already runs the folder's code
    monkeypatch.setattr(version, "install_source", lambda: ("C:/codigo/orq", True))
    assert cli.main(["update"]) == 0 and len(calls) == 1
    assert "ya está al día" in capsys.readouterr().out
