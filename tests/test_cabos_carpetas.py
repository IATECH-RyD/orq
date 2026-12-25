"""What still took for granted that work folders are in ``state/worktrees``, with ``[worktrees] dir`` set (T-085)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq import cli, paths
from orq.adapters import agy as agy_adapter, claude as claude_adapter
from orq.adapters.base import RunSpec
from orq.config import load_profile
from orq.core import caller, exploracion, models as M, perfil, permissions as P, rsi
from orq.core.hub import Hub
from orq.core.mailbox import DecisionStore, Mailbox
from orq.core.models import AgentReq, Decision, ReviewReq, Ticket
from orq.core.quota import POOL_AGY_3P, POOL_GEMINI, POOL_LABEL, POOL_OPENAI, QuotaBoard, pool_for
from orq.core.scheduler import Scheduler
from orq.ordenes import comun

FOLDER = "agente:carpeta de un ticket"


@pytest.fixture
def dest(repo, tmp_path) -> Path:
    """The project's configured folder for its tickets' work folders."""
    folder = tmp_path / "otro disco" / "wt"
    (repo / "orq.toml").write_text(f"[worktrees]\ndir = '{folder.as_posix()}'\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    return folder


def _who(repo: Path) -> str:
    return comun._caller(argparse.Namespace(project=str(repo)))


def _inside(monkeypatch, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(folder)


# -- 1. who runs a command --------------------------------------------------------------------

def test_inside_a_ticket_folder_of_the_configured_dir_or_of_the_old_one_it_is_an_agent(repo, dest, monkeypatch):
    for base in (dest, load_profile(repo).state_dir / "worktrees"):
        _inside(monkeypatch, base / "T-001" / "src")
        assert _who(repo) == FOLDER
    monkeypatch.chdir(repo)
    assert _who(repo) == caller.PERSON


def test_a_mailbox_that_cannot_be_read_does_not_make_it_the_person(repo, dest, monkeypatch):
    def broken(self):
        raise OSError("sin acceso")

    monkeypatch.setattr(Mailbox, "list", broken)
    _inside(monkeypatch, dest / "T-001")
    assert _who(repo) == FOLDER


def test_a_profile_that_cannot_be_read_does_not_make_it_the_person_in_the_old_folder(repo, monkeypatch):
    old = load_profile(repo).state_dir / "worktrees"
    (repo / "orq.toml").write_text("[worktrees\n", encoding="utf-8")
    _inside(monkeypatch, old / "T-001")
    assert _who(repo) == FOLDER
    # orq's own folders that are not a ticket's are nobody's
    _inside(monkeypatch, paths.data_dir() / "state" / "otro" / "deliveries")
    assert _who(repo) == caller.PERSON


# -- 2. the Maestro's cd into a ticket's folder -----------------------------------------------

def test_the_maestro_may_name_the_configured_folder_as_its_own(repo, dest, tmp_path, monkeypatch):
    state = load_profile(repo).state_dir
    store = P.Permissions(state, decisions=None)

    def allowed(folder: Path, role: str = "maestro", cwd: Path = repo):
        spec = RunSpec(agent_id="M", engine="claude", model="opus", cwd=cwd, role=role, allowed_tools=["Bash(git log*)"])
        return store.allowed("Bash", {"command": f'cd "{folder.as_posix()}" && git log --oneline'}, spec)

    assert allowed(dest / "T-001") and allowed(state / "worktrees" / "T-001")
    assert allowed(tmp_path / "otro disco" / "ajena") is None
    assert allowed(dest / "T-001", role="autor", cwd=dest / "T-002") is None
    # agy runs its Maestro in another folder: the project travels in ORQ_PROJECT (core/caller.py stamp)
    elsewhere = tmp_path / "datos"
    elsewhere.mkdir()
    assert allowed(dest / "T-001", cwd=elsewhere) is None
    monkeypatch.setenv("ORQ_PROJECT", str(repo))
    assert allowed(dest / "T-001", cwd=elsewhere)
    # a profile that cannot be read leaves the old folder
    (repo / "orq.toml").write_text("[worktrees\n", encoding="utf-8")
    assert allowed(state / "worktrees" / "T-001") and allowed(dest / "T-001") is None


# -- 3. orq rsi reads the commands where they ran ---------------------------------------------

@pytest.mark.parametrize("where", ["configured", "ticket"])
def test_rsi_reads_a_cd_into_the_tickets_real_folder(repo, dest, tmp_path, where):
    profile = load_profile(repo)
    folder = dest / "T-001" if where == "configured" else tmp_path / "dir de antes" / "T-001"
    Mailbox(profile.state_dir / "mailbox").create(
        Ticket(id="T-001", title="x", worktree=str(folder) if where == "ticket" else None))
    store = DecisionStore(profile.state_dir / "decisions")
    for n in range(rsi.PERMISSION_REPEATS):
        store.save(Decision(id=store.next_id("D"), kind="permiso", answer="Permitir", state="applied",
                            question=f'autor de T-001 (claude:opus) pide usar Bash: cd "{folder}" && sed -n {n},9p a.cs',
                            options=["Permitir", "Rechazar"]))
    assert [p.change["value"] for p in rsi.permission_proposals(profile)] == ["Bash(sed*)"]


# -- 4. the folder of a rescue ----------------------------------------------------------------

async def test_a_rescue_names_its_folder_in_the_configured_dir(repo, dest, monkeypatch):
    finding = {"file": "src/calc.py", "line": 6, "quote": "return a / b", "severity": "blocker",
               "problem": "divide entre cero sin controlar", "fix": "validar b"}
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"verdict": "REQUEST_CHANGES", "summary": "s", "findings": [finding]}))
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "stuck", "auditor": "verdict"})
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo", difficulty="S",
                              author=AgentReq(model="sonnet", effort="high", role="autor"),
                              reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")],
                              explored={"bucket": 7, "from": "claude:opus@high", "to": "claude:sonnet@high"}))
    rescued = await Scheduler(hub).run_ticket("T-001")
    assert rescued.state == M.QUEUED and rescued.explored["rescued"]
    assert Path(rescued.worktree) == dest / "T-001-rescate"


def test_a_rescue_whose_project_cannot_be_told_keeps_the_old_folder(repo, tmp_path):
    state = tmp_path / "estado"
    box = Mailbox(state / "mailbox")
    box.create(Ticket(id="T-001", kind="implement", title="x", state=M.ESCALATED, worktree=str(tmp_path / "no está"),
                      author=AgentReq(model="sonnet"), explored={"from": "claude:opus@high", "to": "claude:sonnet@high"}))
    assert Path(exploracion.rescue(box, "T-001", "calidad", state).worktree) == state / "worktrees" / "T-001-rescate"


# -- 5. who decides where they go -------------------------------------------------------------

def test_where_work_folders_go_is_the_persons_and_the_rest_the_maestros(repo, dest, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ORQ_MODE", "maestro")
    before = load_profile(repo).worktrees.dir
    argv = ["perfil", "cambiar", "worktrees.dir", f"'{(tmp_path / 'nueva').as_posix()}'", "--por", "más sitio"]
    assert cli.main([*argv, "-C", str(repo)]) == 0
    assert "lo decide la persona" in capsys.readouterr().out and load_profile(repo).worktrees.dir == before
    assert cli.main(["perfil", "cambiar", "worktrees.keep_days", "3", "--por", "ocupan mucho", "-C", str(repo)]) == 0
    assert load_profile(repo).worktrees.keep_days == 3
    profile = load_profile(repo)
    for key, value in (("min_free_gb", 20), ("link", ["a"]), ("copy", ["b"]), ("seed", ["c"])):
        assert not perfil.sensitive(perfil.Change("set", f"worktrees.{key}", value), profile), key


# -- 6. Codex has its own allowance -----------------------------------------------------------

def test_codex_has_its_own_pool_and_a_spent_gemini_does_not_stop_it(capsys):
    assert pool_for("codex", "codex") == pool_for("codex", "gpt-5.5") == POOL_OPENAI
    assert pool_for("agy", "gpt-oss-120b-medium") == POOL_AGY_3P
    assert POOL_LABEL[POOL_OPENAI] == "OpenAI (Codex)"
    board = QuotaBoard(persist=False)
    board.mark_hit("agy", "gemini-4-neon-high")
    assert not board.can_dispatch("agy", "gemini-4-neon-high")[0]
    assert board.can_dispatch("codex", "codex") == (True, "")
    # and the other way round: Codex cut holds Codex alone
    board = QuotaBoard(persist=False)
    board.mark_hit("codex", "codex")
    assert POOL_GEMINI not in board.pools and board.can_dispatch("agy", "gemini-4-neon-high")[0]
    assert "OpenAI (Codex)" in board.can_dispatch("codex", "codex")[1] and board.blocked_until("codex", "codex")


def test_what_lists_the_pools_takes_codex_without_a_measured_window(repo, capsys):
    from orq.core import reassign
    from orq.rc.bridge import quota_view
    from orq.tui import render

    board = QuotaBoard(persist=False)
    board.mark_hit("codex", "codex")
    comun.print_quota(board)
    line = next(text for text in capsys.readouterr().out.splitlines() if "OpenAI (Codex)" in text)
    assert "sin límite conocido" in line and "se prueba otra vez a las" in line
    assert quota_view(board) == [] and render.quota_lines(board)
    assert "OpenAI (Codex)" in render.pool_hint(board, "codex", "codex")
    # what proposes who may take over a paused ticket looks at the same pool
    profile = load_profile(repo)
    assert not reassign.has_margin(board, profile, "codex", "codex")
    profile.save_session_limits(stop_at={"codex": 0.5})
    assert reassign.has_margin(QuotaBoard(persist=False), profile, "codex", "codex")


# -- 7. what waits for what is not an agent's -------------------------------------------------

def test_every_engine_closes_ticket_despues_to_the_agents_it_launches():
    assert {"Bash(orq ticket despues*)", "PowerShell(orq ticket despues*)"} <= set(claude_adapter.AGENT_DENIED)
    assert "command(regex:^orq ticket despues.*)" in agy_adapter.AUTHOR_DENY
