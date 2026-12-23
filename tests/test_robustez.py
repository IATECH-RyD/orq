"""Gates that run out of time, a git that hangs, the notice of a full disk and the minutes of the card."""

from __future__ import annotations

import sys
import time

from conftest import git

from orq.config import load_profile
from orq.core import events as E, models as M, retro, worktrees
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler

GB = 1024 ** 3


def _new(hub: Hub, ticket_id: str) -> None:
    hub.mailbox.create(Ticket(id=ticket_id, kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"), max_rounds=0))


# -- a gate that runs out of time ---------------------------------------------------------------

async def test_a_gate_that_runs_out_of_time_keeps_what_it_had_written(repo):
    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    _new(hub, "T-001")
    cmd = f'echo prueba_que_se_quedo&& "{sys.executable}" -c "import time; time.sleep(60)"'
    code, tail = await scheduler._run_gate_now("T-001", "lenta", cmd, repo, 3)
    assert code == 124
    lines = tail.splitlines()
    assert lines[0].strip() == "prueba_que_se_quedo" and lines[-1] == "orq: tiempo agotado a los 3 s"
    log = scheduler._gate_logs[("T-001", "lenta")]
    # (on Windows the file doubles the line ends the command already had, as in any gate)
    assert [line for line in log.read_text(encoding="utf-8").splitlines() if line] == lines
    assert scheduler._gate_text["T-001"].splitlines() == lines


# -- a git that hangs ---------------------------------------------------------------------------

#: an alias in git's own shell: what hangs is a child of git, which keeps git's output open
HANGS = ("-c", "alias.cuelga=!echo algo; sleep 20", "cuelga")


def test_a_git_that_hangs_is_cut_and_says_so_with_124(repo, monkeypatch):
    monkeypatch.setattr(worktrees, "GIT_TIMEOUT_S", 2, raising=False)
    started = time.monotonic()
    code, out = worktrees._git(repo, *HANGS)
    assert code == 124 and "no acabó en 2 s" in out
    assert time.monotonic() - started < 15


def test_who_deletes_a_work_folder_is_given_longer(repo, tmp_path, monkeypatch):
    folder = tmp_path / "T-001"
    git(repo, "worktree", "add", "-q", "-b", "orq/t-001", str(folder))
    real, asked = worktrees._git, {}

    def spy(root, *args, **more):
        asked[args[:2]] = more.get("timeout")
        return real(root, *args, **more)

    monkeypatch.setattr(worktrees, "_git", spy)
    worktrees.remove(repo, folder, tmp_path / "state")
    assert asked[("worktree", "remove")] == 600 and not folder.exists()


def test_leftovers_do_not_call_deleted_a_branch_git_did_not_delete(repo, tmp_path, monkeypatch):
    state, folder = tmp_path / "state", tmp_path / "T-001"
    worktrees._remember_leftover(state, folder, "orq/t-001", [])
    real = worktrees._git
    monkeypatch.setattr(worktrees, "_git", lambda root, *args, **more:
                        (124, "git branch no acabó") if args[0] == "branch" else real(root, *args, **more))
    assert worktrees.retry_leftovers(repo, state) == [f"borrados los restos de {folder}"]


# -- the notice of a full disk ------------------------------------------------------------------

async def test_the_person_hears_of_a_full_disk_once_per_episode_and_when_there_is_room(repo, monkeypatch):
    free = [10 * GB]
    monkeypatch.setattr(worktrees, "free_bytes", lambda path: free[0])
    told: list[tuple[str, str]] = []
    monkeypatch.setattr("orq.core.notify.send",
                        lambda profile, event, title, text, **more: told.append((event, f"{title}. {text}")))
    (repo / "orq.toml").write_text("[worktrees]\nmin_free_gb = 50\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    on_screen: list[str] = []
    hub.subscribe(lambda ev: on_screen.append(ev.data.get("moment")) if ev.kind == E.STATUS
                  and ev.data.get("pool") == "disco" else None)
    _new(hub, "T-001")
    _new(hub, "T-002")
    for _ in range(3):
        scheduler.tick()
    Scheduler(hub).tick()                           # another orq, or the next one: the same episode
    assert [event for event, _ in told] == ["quota"] and on_screen == ["quota"]
    assert "disco" in told[0][1] and "50 GB" in told[0][1] and str(repo) not in told[0][1]
    # nobody waits any more when the room comes back: told all the same, so that the next episode is told too
    hub.mailbox.transition("T-001", M.CANCELLED)
    hub.mailbox.transition("T-002", M.CANCELLED)
    free[0] = 200 * GB
    for _ in range(3):
        scheduler.tick()
    assert [event for event, _ in told] == ["quota", "resumed"] and on_screen == ["quota", "resumed"]
    free[0] = 10 * GB
    _new(hub, "T-003")
    scheduler.tick()
    assert [event for event, _ in told] == ["quota", "resumed", "quota"]


# -- the card -----------------------------------------------------------------------------------

def test_the_minutes_of_the_card_do_not_count_the_wait_for_a_lock(tmp_path):
    ticket = Ticket(id="T-001", kind="implement", title="x")
    ticket.runs = [M.RunRecord(agent_id="a", role="autor", engine="claude", model="opus", started=1000.0,
                               ended=1600.0, lock_wait_s=420.0),
                   M.RunRecord(agent_id="b", role="autor", engine="claude", model="opus", started=1000.0,
                               ended=1060.0, lock_wait_s=500.0)]
    assert [run["minutes"] for run in retro.card(ticket, tmp_path)["runs"]] == [3.0, 0.0]
