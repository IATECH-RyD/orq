"""``orq models`` and ``orq ticket new`` say which engine has no session (T-039): the CLIs are simulated."""

from __future__ import annotations

import json
import subprocess
import sys
import time

import psutil
import pytest
from conftest import REAL_LOGIN_ARGV

from orq import cli
from orq.adapters.claude import ClaudeAdapter
from orq.adapters.codex import CodexAdapter
from orq.config import load_profile
from orq.core import catalog, models as M
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, ReviewReq, Ticket
from orq.ordenes import ticket_crear

#: a stand-in for ``codex login status`` and ``claude auth status``: it says what ``<name>.mode`` tells it to
FAKE = r'''
import json, os, subprocess, sys, time
from pathlib import Path
name = sys.argv[1]
here = Path(__file__).parent
with (here / (name + ".calls")).open("a") as log:
    log.write(" ".join(sys.argv[2:]) + "\n")
mode = (here / (name + ".mode")).read_text()
if mode == "hang":
    # with a child that keeps the output open, as the launcher npm installs for codex does. The child writes both
    # ids once it runs; whichever of the two is left to finish on its own says so
    child = """
import json, os, sys, time
from pathlib import Path
here = Path(sys.argv[1])
(here / "hang.tmp").write_text(json.dumps([int(sys.argv[2]), os.getpid()]))
os.replace(here / "hang.tmp", here / "hang.ready")
time.sleep(120)
(here / "child.ended").write_text("")
"""
    subprocess.Popen([sys.executable, "-c", child, str(here), str(os.getpid())])
    time.sleep(120)
    (here / "cli.ended").write_text("")
elif mode == "broken":
    sys.exit("Error checking login status: no pude leer la configuracion")
elif name == "codex":
    print("Logged in using ChatGPT" if mode == "in" else "Not logged in", file=sys.stderr)
    sys.exit(0 if mode == "in" else 1)
else:
    print(json.dumps({"loggedIn": mode == "in", "apiProvider": "bedrock" if mode == "other" else "firstParty"}))
    sys.exit(0 if mode == "in" else 1)
'''


class Engines:
    """The two simulated CLIs: what each one answers, and how often it was asked."""

    def __init__(self, folder) -> None:
        self.folder = folder
        self.script = folder / "fake_login.py"
        self.script.write_text(FAKE, encoding="utf-8")

    def says(self, name: str, mode: str) -> None:
        (self.folder / f"{name}.mode").write_text(mode)

    def asked(self, name: str) -> list[str]:
        log = self.folder / f"{name}.calls"
        return log.read_text().splitlines() if log.exists() else []


@pytest.fixture
def clis(tmp_path, monkeypatch) -> Engines:
    folder = tmp_path / "clis"
    folder.mkdir()
    engines = Engines(folder)
    engines.says("codex", "out")
    engines.says("claude", "in")
    for key in ("ORQ_USE_API_KEY", "CODEX_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(CodexAdapter, "executable", lambda self: "codex")
    monkeypatch.setattr(CodexAdapter, "command", lambda self: [sys.executable, str(engines.script), "codex"])
    monkeypatch.setattr(ClaudeAdapter, "executable", lambda self: "claude")

    def argv(engine, env):
        if engine == "claude":
            return [sys.executable, str(engines.script), "claude", "auth", "status"]
        return REAL_LOGIN_ARGV(engine, env)
    monkeypatch.setattr(catalog, "_login_argv", argv)
    return engines


def test_with_a_session_nothing_is_marked_and_the_answer_is_kept(clis):
    clis.says("codex", "in")
    assert catalog.signed_out(["claude", "codex", "agy", "ollama"]) == set()
    assert catalog.signed_out(["claude", "codex"]) == set()
    assert clis.asked("codex") == ["login status"] and clis.asked("claude") == ["auth status"]


def test_without_a_session_it_says_so_and_signing_in_shows_at_once(clis):
    clis.says("claude", "out")
    assert catalog.signed_out(["claude", "codex"]) == {"claude", "codex"}
    clis.says("codex", "in")                     # the person ran `codex login`
    assert catalog.signed_out(["claude", "codex"]) == {"claude"}


def test_a_kept_answer_expires(clis, monkeypatch):
    clis.says("codex", "in")
    assert catalog.signed_out(["codex"]) == set()
    clis.says("codex", "out")
    assert catalog.signed_out(["codex"]) == set()
    monkeypatch.setattr(catalog, "LOGIN_KEEP_S", 0.0)
    assert catalog.signed_out(["codex"]) == {"codex"}


@pytest.mark.parametrize("name, mode", [("codex", "broken"), ("claude", "broken"), ("claude", "other")])
def test_when_it_cannot_tell_nothing_is_marked(clis, name, mode):
    clis.says(name, mode)
    assert catalog.signed_out([name]) == set()


def gone(process: psutil.Process) -> bool:
    try:
        return not process.is_running() or process.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def test_a_check_that_hangs_is_cut_and_not_repeated(clis, monkeypatch):
    # nothing here is timed: a loaded machine may take any time to start the CLI and to end it
    clis.says("codex", "hang")
    monkeypatch.setattr(catalog, "LOGIN_TIMEOUT_S", 0.5)
    ready = clis.folder / "hang.ready"
    hung: list[psutil.Process] = []
    limits: list[float | None] = []

    class Held(subprocess.Popen):
        def wait(self, timeout=None):
            if not limits:
                # the limit starts once the CLI and its child run, or the cut could come before there is a tree
                deadline = time.monotonic() + 100        # only so that a broken fake cannot hang the suite
                while not ready.exists() and self.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                hung.extend(psutil.Process(pid) for pid in json.loads(ready.read_text()))
            limits.append(timeout)
            return super().wait(timeout)

    monkeypatch.setattr(subprocess, "Popen", Held)
    assert catalog.signed_out(["codex"]) == set()
    assert limits[0] == 0.5 and len(hung) == 2
    deadline = time.monotonic() + 100
    while not all(map(gone, hung)) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert all(map(gone, hung))                          # the CLI and its child
    assert not list(clis.folder.glob("*.ended"))         # and neither got to finish: orq did not wait for them
    assert catalog.signed_out(["codex"]) == set() and len(clis.asked("codex")) == 1


def test_a_cli_that_does_not_start_marks_nothing(clis, tmp_path, monkeypatch):
    monkeypatch.setattr(CodexAdapter, "command", lambda self: [str(tmp_path / "no-existe")])
    assert catalog.signed_out(["codex"]) == set()


def test_with_an_api_key_in_use_codex_is_not_asked(clis, monkeypatch):
    monkeypatch.setenv("ORQ_USE_API_KEY", "1")
    monkeypatch.setenv("CODEX_API_KEY", "una-clave-de-prueba")
    assert catalog.signed_out(["codex"]) == set() and clis.asked("codex") == []


def test_orq_models_marks_the_engine_without_a_session(clis, monkeypatch, capsys):
    async def choices(refresh=False):
        return catalog.claude_choices() + [catalog.ModelChoice("codex", "codex", "Codex", ["high"])]
    monkeypatch.setattr(catalog, "all_choices", choices)
    assert cli.main(["models"]) == 0
    marked = [line for line in capsys.readouterr().out.splitlines() if "sin sesión" in line]
    assert len(marked) == 1 and " codex:codex " in marked[0] and marked[0].endswith("· sin sesión: codex login")


def new_ticket(repo, *extra: str, agent: str = "claude:opus@high") -> int:
    return cli.main(["ticket", "new", "--kind", "implement", "--title", "cambio", "--agent", agent, "--difficulty",
                     "S", "--no-explorar", "--brief", "Toca src/calc.py", *extra, "-C", str(repo)])


@pytest.mark.parametrize("extra, agent, who", [
    (("--review", "codex:codex@high"), "claude:opus@high", "el revisor (codex:codex@high)"),
    (("--sin-revision",), "codex:codex@high", "el autor (codex:codex@high)"),
])
def test_ticket_new_warns_and_still_creates_the_ticket(repo, clis, capsys, extra, agent, who):
    assert new_ticket(repo, *extra, agent=agent) == 0
    said = capsys.readouterr()
    assert f"codex está sin sesión en este ordenador y {who}" in said.err and "codex login" in said.err
    assert "T-001 creado" in said.out
    assert Mailbox(load_profile(repo).state_dir / "mailbox").get("T-001").state == M.QUEUED


def test_ticket_new_says_nothing_when_the_check_fails(repo, clis, capsys):
    clis.says("codex", "broken")
    assert new_ticket(repo, "--review", "codex:codex@high") == 0
    assert "sin sesión" not in capsys.readouterr().err


# -- the reviewer orq picks by itself --------------------------------------------------------------------------


@pytest.fixture
def two_labs(monkeypatch):
    """This computer has Claude Code and Codex, no agy: the only reviewer for Claude's work is Codex."""
    monkeypatch.setattr(ticket_crear, "_engine_installed", lambda engine: engine in ("claude", "codex"))
    monkeypatch.setattr(catalog, "installed_quota_engines", lambda max_age_s=300: ["claude", "codex"])
    monkeypatch.setattr(catalog, "model_problem", lambda engine, model: None)


def ticket_of(repo, ticket_id: str = "T-001") -> Ticket:
    return Mailbox(load_profile(repo).state_dir / "mailbox").get(ticket_id)


def test_the_default_reviewer_passes_on_to_the_next_engine_with_a_session(repo, clis, monkeypatch, capsys):
    monkeypatch.setattr(ticket_crear, "_engine_installed", lambda engine: True)
    monkeypatch.setattr(catalog, "model_problem", lambda engine, model: None)
    clis.says("codex", "in")
    assert new_ticket(repo, agent="agy:gemini-4-neon@high") == 0
    assert [r.engine for r in ticket_of(repo).reviews] == ["claude"]     # Claude comes before Codex in the ladders
    clis.says("claude", "out")
    monkeypatch.setattr(catalog, "LOGIN_KEEP_S", 0.0)                    # forget that Claude had a session
    capsys.readouterr()
    assert new_ticket(repo, agent="agy:gemini-4-neon@high") == 0
    assert [r.label() for r in ticket_of(repo, "T-002").reviews] == ["codex:codex@high"]
    assert "sin sesión" not in capsys.readouterr().err


def test_with_no_other_reviewer_it_is_created_unreviewed_and_says_why(repo, clis, two_labs, capsys):
    assert new_ticket(repo) == 0
    why = "no hay ningún motor de otro laboratorio con sesión"
    said = capsys.readouterr()
    assert why in said.err and "codex está sin sesión: codex login" in said.err
    ticket = ticket_of(repo)
    assert ticket.reviews == [] and why in ticket.history[0].note and "codex login" in ticket.history[0].note


def test_when_it_cannot_tell_the_default_reviewer_is_chosen_as_before(repo, clis, two_labs):
    clis.says("codex", "broken")
    assert new_ticket(repo) == 0
    assert [r.label() for r in ticket_of(repo).reviews] == ["codex:codex@high"]


# -- reasignar -------------------------------------------------------------------------------------------------


def queued(repo, author: str = "claude", reviewer: str = "codex") -> None:
    agents = {"claude": ("claude", "opus"), "codex": ("codex", "codex")}
    Mailbox(load_profile(repo).state_dir / "mailbox").create(Ticket(
        id="T-001", kind="implement", title="cambio", brief="Toca src/calc.py", state=M.QUEUED,
        author=AgentReq(engine=agents[author][0], model=agents[author][1], effort="high", role="autor"),
        reviews=[ReviewReq(engine=agents[reviewer][0], model=agents[reviewer][1], effort="high", role="auditor")]))


def reasignar(repo, *extra: str) -> int:
    return cli.main(["ticket", "reasignar", "T-001", *extra, "-C", str(repo)])


def test_reasignar_warns_about_the_new_agent_only(repo, clis, two_labs, capsys):
    queued(repo, author="claude", reviewer="codex")
    assert reasignar(repo, "--agent", "claude:sonnet@high") == 0
    assert "sin sesión" not in capsys.readouterr().err          # codex was already its reviewer
    assert reasignar(repo, "--review", "codex:codex@medium") == 0
    said = capsys.readouterr()
    assert "codex está sin sesión en este ordenador y el revisor (codex:codex@medium)" in said.err
    assert ticket_of(repo).reviews[0].label() == "codex:codex@medium"


def test_reasignar_warns_about_a_new_author(repo, clis, two_labs, capsys):
    queued(repo, author="claude", reviewer="codex")
    clis.says("claude", "out")
    assert reasignar(repo, "--agent", "claude:sonnet@high") == 0
    assert "claude está sin sesión en este ordenador y el autor (claude:sonnet@high)" in capsys.readouterr().err


def test_reasignar_does_not_pick_a_reviewer_without_a_session(repo, clis, two_labs, capsys):
    # the author moves to Claude, whose reviewer is Claude's: orq needs another one, and only Codex is left
    queued(repo, author="codex", reviewer="claude")
    assert reasignar(repo, "--agent", "claude:opus@high") == 2
    err = capsys.readouterr().err
    assert "con --review <" in err and "orq no elige de revisor a un motor sin sesión" in err and "codex login" in err
    assert ticket_of(repo).author.engine == "codex"             # nothing was changed
    clis.says("codex", "in")
    assert reasignar(repo, "--agent", "claude:opus@high") == 0
    assert ticket_of(repo).reviews[0].label() == "codex:codex@high"
