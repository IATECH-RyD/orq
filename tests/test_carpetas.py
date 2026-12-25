"""Where work folders go, how they go away when a ticket closes, long paths, and the disk-space guard."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq import cli, paths
from orq.config import load_profile
from orq.core import gitops, models as M, worktrees
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler

GB = 1024 ** 3
windows = pytest.mark.skipif(sys.platform != "win32", reason="rutas largas y archivos abiertos de Windows")


def _toml(repo: Path, body: str) -> None:
    (repo / "orq.toml").write_text(body, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")


def _session(repo: Path) -> tuple[Hub, Scheduler]:
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author"})
    return hub, Scheduler(hub)


def _new(hub: Hub, ticket_id: str = "T-001", **more) -> None:
    hub.mailbox.create(Ticket(id=ticket_id, kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"), max_rounds=0, **more))


async def _deliver(hub: Hub, scheduler: Scheduler, ticket_id: str = "T-001") -> Ticket:
    _new(hub, ticket_id)
    final = await scheduler.run_ticket(ticket_id)
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    return final


def _branches(repo: Path) -> str:
    return git(repo, "branch", "--list", "orq/*")


def _age(hub: Hub, ticket_id: str, days: float) -> None:
    ticket = hub.mailbox.get(ticket_id)
    for item in ticket.history:
        item.ts -= days * 86400
    hub.mailbox.save(ticket)


async def _pass(scheduler: Scheduler) -> None:
    """One look for closed tickets' folders, as ``tick`` does every so often."""
    scheduler._cleaned_at = 0.0
    scheduler._clean_later.clear()
    scheduler._clean_closed()
    await scheduler.drain()


# -- where they go ------------------------------------------------------------------------------

async def test_a_ticket_goes_through_its_whole_cycle_in_the_configured_folder(repo, tmp_path):
    dest, seen = tmp_path / "otro disco" / "wt", tmp_path / "donde.txt"
    gate = tmp_path / "anota.py"
    gate.write_text(f"import os\nopen(r'{seen}', 'a').write(os.getcwd() + '\\n')\n", encoding="utf-8")
    command = f'"{Path(sys.executable).as_posix()}" "{gate.as_posix()}"'
    _toml(repo, f"[worktrees]\ndir = '{dest.as_posix()}'\n[gates.antes]\ncmd = '{command}'\ndefault = true\n"
                "[integrate]\ngates = ['antes']\n")
    hub, scheduler = _session(repo)
    final = await _deliver(hub, scheduler)
    assert Path(final.worktree).resolve() == (dest / "T-001").resolve() and (dest / "T-001" / "nuevo_1.txt").is_file()
    assert not (hub.state_dir / "worktrees").exists()
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await scheduler._guard("T-001")
    assert hub.mailbox.get("T-001").state == M.DONE, hub.mailbox.get("T-001").history[-1].note
    assert [Path(line).name for line in seen.read_text(encoding="utf-8").splitlines()] == ["T-001", "T-001-integra"]
    assert all(Path(line).parent.resolve() == dest.resolve() for line in seen.read_text(encoding="utf-8").splitlines())
    assert list(dest.iterdir()) == [] and _branches(repo) == ""


async def test_a_ticket_that_already_has_a_folder_keeps_it_when_the_place_changes(repo, tmp_path):
    hub, scheduler = _session(repo)
    old = (await _deliver(hub, scheduler)).worktree
    _toml(repo, f"[worktrees]\ndir = '{(tmp_path / 'nueva').as_posix()}'\n")
    hub, scheduler = _session(repo)
    hub.mailbox.transition("T-001", M.QUEUED, "otra vez")
    again = await scheduler.run_ticket("T-001")
    assert again.worktree == old and not (tmp_path / "nueva" / "T-001").exists()
    # a new one goes to the new place, and whoever walks the folders sees both
    new = await _deliver(hub, scheduler, "T-002")
    assert Path(new.worktree).resolve().parent == (tmp_path / "nueva").resolve()
    assert [p.name for p in worktrees.folders(hub.profile)] == ["T-002", "T-001"]


def test_the_global_configuration_gives_each_project_its_own_subfolder(repo, tmp_path, orq_home):
    orq_home.mkdir(parents=True)
    (orq_home / "config.toml").write_text(f"[worktrees]\ndir = '{(tmp_path / 'todas').as_posix()}'\nkeep_days = 3\n",
                                          encoding="utf-8")
    profile = load_profile(repo)
    assert Path(profile.worktrees.dir) == tmp_path / "todas" / paths.project_key(repo)
    assert profile.worktrees.keep_days == 3 and worktrees.base_dir(profile) == Path(profile.worktrees.dir)
    (repo / "orq.toml").write_text(f"[worktrees]\ndir = '{(tmp_path / 'suya').as_posix()}'\n", encoding="utf-8")
    assert Path(load_profile(repo).worktrees.dir) == tmp_path / "suya"       # the project's wins


@pytest.mark.parametrize("where, said", [
    ("dentro", "dentro del repositorio"), ("relativa", "ruta absoluta"), ("archivo", "no se puede crear"),
    ("de_trabajo", "otra carpeta de trabajo")])
def test_a_place_that_will_not_do_is_refused_when_the_profile_loads(repo, tmp_path, capsys, where, said):
    (tmp_path / "un-archivo").write_text("x", encoding="utf-8")
    git(repo, "worktree", "add", "-q", str(tmp_path / "otra"), "-b", "otra")
    value = {"dentro": (repo / "carpetas").as_posix(), "relativa": "carpetas",
             "archivo": (tmp_path / "un-archivo" / "x").as_posix(), "de_trabajo": (tmp_path / "otra" / "x").as_posix()}
    (repo / "orq.toml").write_text(f"[worktrees]\ndir = '{value[where]}'\n", encoding="utf-8")
    with pytest.raises(ValueError, match=said):
        load_profile(repo)
    assert cli.main(["status", "-C", str(repo)]) == 2 and said in capsys.readouterr().err
    assert not (repo / "carpetas").exists()


# -- closing ------------------------------------------------------------------------------------

async def test_closing_a_ticket_whose_work_is_in_the_branch_removes_folder_and_branch(repo, capsys):
    hub, scheduler = _session(repo)
    folder = Path((await _deliver(hub, scheduler)).worktree)
    git(repo, "merge", "--squash", "orq/t-001")
    git(repo, "commit", "-q", "-m", "a mano")
    await _pass(scheduler)
    assert folder.exists()                                  # it still waits for the person: never touched
    assert cli.main(["ticket", "close", "T-001", "-C", str(repo)]) == 0
    assert not folder.exists() and _branches(repo) == ""
    final = hub.mailbox.get("T-001")
    assert final.worktree is None and "liberados" in final.history[-1].note and final.history[-1].aside
    assert "liberados" in capsys.readouterr().out


async def test_cancelled_with_unmerged_work_keeps_the_branch_and_loses_the_folder_after_keep_days(repo, capsys):
    hub, scheduler = _session(repo)
    folder = Path((await _deliver(hub, scheduler)).worktree)
    tip = git(repo, "rev-parse", "orq/t-001")
    assert cli.main(["ticket", "cancel", "T-001", "-C", str(repo)]) == 0
    assert folder.exists() and "se conservan" in capsys.readouterr().out
    _age(hub, "T-001", 6)
    await _pass(scheduler)
    assert folder.exists()
    _age(hub, "T-001", 2)
    scheduler._cleaned_at = 0.0
    scheduler._clean_later.clear()
    scheduler.tick()                                        # the interface's own pass
    await scheduler.drain()
    assert not folder.exists() and git(repo, "rev-parse", "orq/t-001") == tip
    final = hub.mailbox.get("T-001")
    assert final.worktree is None and "se conserva" in final.history[-1].note and "liberados" in final.history[-1].note


async def test_with_keep_days_zero_an_unmerged_folder_never_goes_by_itself(repo):
    _toml(repo, "[worktrees]\nkeep_days = 0\n")
    hub, scheduler = _session(repo)
    folder = Path((await _deliver(hub, scheduler)).worktree)
    hub.mailbox.transition("T-001", M.CANCELLED, "no")
    _age(hub, "T-001", 900)
    await _pass(scheduler)
    assert folder.exists()


async def test_uncommitted_changes_are_not_touched_and_it_is_said_once(repo, capsys):
    hub, scheduler = _session(repo)
    folder = Path((await _deliver(hub, scheduler)).worktree)
    (folder / "a-medias.txt").write_text("x", encoding="utf-8")
    assert cli.main(["ticket", "cancel", "T-001", "-C", str(repo)]) == 0
    assert "sin confirmar" in capsys.readouterr().out
    _age(hub, "T-001", 30)
    await _pass(scheduler)
    await _pass(scheduler)
    assert (folder / "a-medias.txt").is_file() and "orq/t-001" in _branches(repo)
    assert sum("sin confirmar" in h.note for h in hub.mailbox.get("T-001").history) == 1


async def test_commits_on_no_branch_keep_the_folder(repo):
    hub, scheduler = _session(repo)
    folder = Path((await _deliver(hub, scheduler)).worktree)
    git(folder, "checkout", "-q", "--detach")
    (folder / "suelto.txt").write_text("x", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "-c", "user.email=a@b.c", "-c", "user.name=A", "commit", "-q", "-m", "suelto")
    hub.mailbox.transition("T-001", M.CANCELLED, "no")
    _age(hub, "T-001", 30)
    await _pass(scheduler)
    assert (folder / "suelto.txt").is_file() and "ninguna rama" in hub.mailbox.get("T-001").history[-1].note


async def test_another_repository_s_folder_in_a_shared_place_is_left_alone(repo, tmp_path, capsys):
    other = tmp_path / "ajeno"
    other.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "a@b.c"], ["config", "user.name", "A"],
                 ["commit", "-q", "--allow-empty", "-m", "i"]):
        git(other, *args)
    shared = tmp_path / "compartida"
    git(other, "worktree", "add", "-q", str(shared / "T-001"), "-b", "orq/t-001")
    _toml(repo, f"[worktrees]\ndir = '{shared.as_posix()}'\n")
    hub, scheduler = _session(repo)
    assert worktrees.folders(hub.profile) == []
    _new(hub)
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.FAILED and "no es una carpeta de trabajo" in final.history[-1].note
    assert cli.main(["worktree", "remove", "T-001", "-C", str(repo)]) == 1
    assert (shared / "T-001" / ".git").is_file()


async def test_prune_dry_run_says_what_each_folder_takes_and_status_what_they_all_take(repo, capsys):
    hub, scheduler = _session(repo)
    folder = Path((await _deliver(hub, scheduler)).worktree)
    (folder / "grande.bin").write_bytes(b"0" * (3 * 1024 * 1024))
    assert cli.main(["worktree", "prune", "--dry-run", "-C", str(repo)]) == 0
    assert "se queda (3.0 MB)" in capsys.readouterr().out
    assert cli.main(["status", "-C", str(repo)]) == 0
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith("Carpetas de trabajo:"))
    assert "1, ocupan 3.0 MB" in line and "libres en su disco" in line


# -- long paths ---------------------------------------------------------------------------------

def _deep(wt: Path) -> Path:
    deep = wt
    for n in range(8):
        deep = deep / f"nivel-{n}-{'x' * 36}"
    os.makedirs(worktrees.extended(deep))
    return deep


@windows
def test_a_tree_past_260_characters_goes_whole(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)     # no core.longpaths from whoever runs the tests
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    git(repo, "config", "--unset", "core.longpaths")        # nor from the repository the tests start with
    state = tmp_path / "estado"
    wt = state / "worktrees" / "T-001"
    asyncio.run(gitops.add_worktree(repo, wt, "orq/t-001", "HEAD"))
    assert git(wt, "config", "--get", "core.longpaths") == "true"
    assert git(repo, "config", "--get", "extensions.worktreeConfig") == "true"
    assert "longpaths" not in (repo / ".git" / "config").read_text(encoding="utf-8")      # that worktree only
    real = tmp_path / "real"
    real.mkdir()
    (real / "no-tocar.txt").write_text("x", encoding="utf-8")
    deep = _deep(wt)
    worktrees._make_link(real, Path(worktrees.extended(deep / "enlace")))
    target = worktrees.extended(deep / "solo-lectura.txt")
    with open(target, "w", encoding="utf-8") as fh:
        fh.write("x")
    os.chmod(target, stat.S_IREAD)
    assert len(str(deep / "solo-lectura.txt")) > 260
    out = worktrees.remove(repo, wt, state)
    assert not os.path.lexists(worktrees.extended(wt)) and any("quita el enlace" in line for line in out)
    assert (real / "no-tocar.txt").is_file()
    assert "T-001" not in git(repo, "worktree", "list")


@windows
async def test_what_cannot_be_deleted_is_named_and_tried_again(repo):
    hub, scheduler = _session(repo)
    folder = Path((await _deliver(hub, scheduler)).worktree)
    git(repo, "merge", "--squash", "orq/t-001")
    git(repo, "commit", "-q", "-m", "a mano")
    with open(folder / "nuevo_1.txt", encoding="utf-8"):     # held open: Windows will not delete it
        hub.mailbox.transition("T-001", M.DONE, "ya está")
        await _pass(scheduler)
        said = hub.mailbox.get("T-001").history[-1].note
        assert "quedan restos" in said and "nuevo_1.txt" in said
        assert str(folder) in worktrees.leftovers(hub.state_dir)
    await _pass(scheduler)
    assert not folder.exists() and worktrees.leftovers(hub.state_dir) == {} and _branches(repo) == ""


# -- disk space ---------------------------------------------------------------------------------

async def test_short_of_space_a_new_ticket_waits_with_one_notice_and_starts_when_there_is_room(repo, monkeypatch, capsys):
    free = [10 * GB]
    monkeypatch.setattr(worktrees, "free_bytes", lambda path: free[0])
    _toml(repo, "[worktrees]\nmin_free_gb = 50\n")
    hub, scheduler = _session(repo)
    said: list[str] = []
    hub.subscribe(lambda ev: said.append(ev.summary))
    _new(hub)

    def look() -> None:
        scheduler.tick()
        if hasattr(scheduler, "_salud"):
            scheduler._salud.last = 0.0                     # the next pass looks again

    for _ in range(3):
        look()
    assert not scheduler.active and hub.mailbox.get("T-001").state == M.QUEUED
    assert "min_free_gb" in scheduler.waiting["T-001"] and not (hub.state_dir / "worktrees").exists()
    assert len([t for t in said if t.startswith("Salud de orq")]) == 1
    assert len([t for t in said if t.startswith("T-001 espera")]) == 1
    await scheduler.run_ticket("T-001")                     # ``orq run``'s way in: it does not prepare it either
    assert hub.mailbox.get("T-001").state == M.QUEUED
    assert cli.main(["status", "-C", str(repo)]) == 0 and "Ojo:" in capsys.readouterr().out
    free[0] = 200 * GB
    look()
    assert "T-001" in scheduler.active and "T-001" not in scheduler.waiting
    await asyncio.gather(*scheduler.active.values())
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN
    free[0] = 10 * GB                                       # short again: said again
    look()
    assert len([t for t in said if t.startswith("Salud de orq")]) == 2


async def test_short_of_space_an_integration_waits_too(repo, monkeypatch):
    free = [200 * GB]
    monkeypatch.setattr(worktrees, "free_bytes", lambda path: free[0])
    _toml(repo, "[worktrees]\nmin_free_gb = 50\n")
    hub, scheduler = _session(repo)
    await _deliver(hub, scheduler)
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    free[0] = 10 * GB
    scheduler.tick()
    assert not scheduler.active and "min_free_gb" in scheduler.waiting["T-001"]
    free[0] = 200 * GB
    scheduler.tick()
    await asyncio.gather(*scheduler.active.values())
    assert hub.mailbox.get("T-001").state == M.DONE
