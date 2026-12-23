"""Taking approved work into the project's branch, closing tickets in bulk and pruning what is already merged."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq import cli
from orq.config import load_profile
from orq.core import locks, models as M, review, worktrees
from orq.core.hub import Hub
from orq.core.models import AgentReq, Scope, Ticket
from orq.core.scheduler import Scheduler


def _approved(repo: Path, extra_toml: str = "") -> tuple[Hub, Scheduler]:
    """A ticket whose author already delivered and which waits for the person."""
    if extra_toml:
        (repo / "orq.toml").write_text(extra_toml, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "perfil")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "integrador": "ok"})
    return hub, Scheduler(hub)


async def _deliver(hub: Hub, scheduler: Scheduler, ticket_id: str = "T-001") -> Ticket:
    hub.mailbox.create(Ticket(id=ticket_id, kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"), max_rounds=0))
    final = await scheduler.run_ticket(ticket_id)
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    return final


def _script(tmp_path: Path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return f'"{Path(sys.executable).as_posix()}" "{path.as_posix()}"'


async def test_integrating_squashes_runs_the_gates_moves_the_branch_and_cleans_up(repo, tmp_path):
    seen = tmp_path / "donde.txt"
    record = _script(tmp_path, "anota.py", "import os, sys\nopen(sys.argv[1], 'a').write(sys.argv[2] + ' ' + os.getcwd() + '\\n')\n")
    hub, scheduler = _approved(repo, (
        "[gates.antes]\n" f"cmd = '{record} \"{seen.as_posix()}\" antes'\n"
        "[gates.cierre]\n" f"cmd = '{record} \"{seen.as_posix()}\" cierre'\n"
        "[integrate]\ngates = ['antes']\nafter = ['cierre']\n"))
    await _deliver(hub, scheduler)
    before = git(repo, "rev-parse", "HEAD")
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    assert scheduler.wants_integration(hub.mailbox.get("T-001"))
    assert scheduler.locks_needed(hub.mailbox.get("T-001")) == ["main"]
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.DONE, final.history[-1].note
    assert "sin push" in final.history[-1].note or "no hace push" in final.history[-1].note
    # one commit on top of where main was, with the author's file and the branch's own subject
    assert git(repo, "rev-parse", "HEAD~1") == before and final.merged_commit == git(repo, "rev-parse", "HEAD")
    assert (repo / "nuevo_1.txt").read_text(encoding="utf-8") == "contenido 1\n"
    assert git(repo, "log", "-1", "--format=%s") == "cambio 1"
    # the integration gate ran in a folder of its own, the closing step in the project folder
    lines = seen.read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("antes ") and "T-001-integra" in lines[0]
    assert lines[1].startswith("cierre ") and Path(lines[1].split(" ", 1)[1]).resolve() == repo.resolve()
    # nothing of orq is left in the repository, and the lock was given back
    assert git(repo, "branch", "--list", "orq/*") == "" and "orq" not in git(repo, "worktree", "list").split("\n", 1)[-1]
    assert not (hub.state_dir / "worktrees" / "T-001").exists()
    assert locks.can_take("main", "otra sesión")[0]
    # every step is kept on the ticket, for the phone to show
    steps = {s["key"]: s for s in final.merge_steps}
    assert list(steps) == ["check", "squash", "gate:antes", "advance", "after:cierre", "cleanup"]
    assert all(s["state"] == "ok" for s in steps.values()), final.merge_steps
    assert all(s["start"] <= s["end"] for s in steps.values())


async def test_a_failing_integration_gate_leaves_the_branch_where_it_was(repo, tmp_path):
    fail = _script(tmp_path, "falla.py", "import sys\nprint('roto')\nsys.exit(4)\n")
    hub, scheduler = _approved(repo, f"[gates.antes]\ncmd = '{fail}'\n[integrate]\ngates = ['antes']\n")
    await _deliver(hub, scheduler)
    before = git(repo, "rev-parse", "HEAD")
    cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN and "no se integró" in final.history[-1].note and "código 4" in final.history[-1].note
    assert git(repo, "rev-parse", "HEAD") == before and final.merged_commit is None
    assert not final.merge_requested                       # it is not tried again on its own
    states = {s["key"]: s["state"] for s in final.merge_steps}
    assert states == {"check": "ok", "squash": "ok", "gate:antes": "fail", "advance": "todo", "cleanup": "todo"}
    assert "código 4" in next(s for s in final.merge_steps if s["key"] == "gate:antes")["detail"]
    assert git(repo, "branch", "--list", "orq/t-001") != "" and git(repo, "branch", "--list", "orq/integra-*") == ""
    scheduler.tick()
    assert not scheduler.active


async def test_a_failing_closing_step_keeps_the_work_integrated_and_only_that_step_is_repeated(repo, tmp_path):
    flag = tmp_path / "arreglado"
    step = _script(tmp_path, "cierre.py", f"import os, sys\nsys.exit(0 if os.path.exists(r'{flag}') else 7)\n")
    hub, scheduler = _approved(repo, f"[gates.cierre]\ncmd = '{step}'\n[integrate]\nafter = ['cierre']\n")
    await _deliver(hub, scheduler)
    cli.main(["ticket", "integrate", "T-001", "--message", "feat: archivo nuevo", "-C", str(repo)])
    await scheduler._guard("T-001")
    waiting = hub.mailbox.get("T-001")
    assert waiting.state == M.AWAITING_HUMAN and waiting.history[-1].note.startswith("integrado en main como")
    merged = git(repo, "rev-parse", "HEAD")
    assert waiting.merged_commit == merged and git(repo, "log", "-1", "--format=%s") == "feat: archivo nuevo"
    flag.write_text("x", encoding="utf-8")
    cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    await scheduler._guard("T-001")
    assert hub.mailbox.get("T-001").state == M.DONE
    assert git(repo, "rev-parse", "HEAD") == merged         # no second commit


async def test_a_conflict_with_the_branch_says_who_must_fix_it(repo):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])     # asked for while it still fits
    (repo / "nuevo_1.txt").write_text("otra cosa en main\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "main se movió")
    before = git(repo, "rev-parse", "HEAD")
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN and "choca con main" in final.history[-1].note and "nuevo_1.txt" in final.history[-1].note
    assert git(repo, "rev-parse", "HEAD") == before and git(repo, "status", "--porcelain", "-uno") == ""


async def test_the_closing_agent_runs_in_the_project_folder(repo):
    hub, scheduler = _approved(repo, "[integrate]\nagent = 'claude:haiku'\nbrief = 'Apunta la integración en el relevo.'\ncleanup = false\n")
    await _deliver(hub, scheduler)
    cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.DONE, final.history[-1].note
    assert [r.role for r in final.runs] == ["autor", "integrador"]
    assert (hub.state_dir / "deliveries" / "T-001-integrador.md").is_file()
    assert git(repo, "branch", "--list", "orq/t-001") != ""          # cleanup = false keeps the branch


def test_only_work_that_waits_for_the_person_is_integrated(repo, capsys):
    hub = Hub(load_profile(repo))
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="x", author=AgentReq(model="opus"), state=M.AWAITING_HUMAN))
    hub.mailbox.create(Ticket(id="T-002", kind="implement", title="x", author=AgentReq(model="opus")))
    for ticket_id, text in (("T-001", "research"), ("T-002", "EN COLA")):
        try:
            cli.main(["ticket", "integrate", ticket_id, "-C", str(repo)])
        except SystemExit as exc:
            assert text in str(exc)
        else:
            raise AssertionError("debía rechazarlo")


def test_closing_tickets_in_bulk_by_range_and_state(repo, capsys):
    hub = Hub(load_profile(repo))
    for n, state in enumerate([M.AWAITING_HUMAN, M.FAILED, M.AUTHORING, M.DONE, M.AWAITING_HUMAN], start=1):
        hub.mailbox.create(Ticket(id=f"T-{n:03d}", kind="asset" if n < 5 else "implement", title="x",
                                  author=AgentReq(model="opus"), state=state))
    assert cli.main(["ticket", "close", "T-001..T-004", "--dry-run", "-C", str(repo)]) == 0
    assert "1 se cerrarían como hechos y 1 como cancelados; 1 en marcha" in capsys.readouterr().out
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN
    assert cli.main(["ticket", "close", "T-001..T-004", "--note", "tanda cerrada", "-C", str(repo)]) == 0
    assert [hub.mailbox.get(f"T-{n:03d}").state for n in range(1, 6)] == [M.DONE, M.CANCELLED, M.AUTHORING, M.DONE, M.AWAITING_HUMAN]
    assert hub.mailbox.get("T-001").history[-1].note == "tanda cerrada"
    assert cli.main(["ticket", "close", "--state", "TE ESPERA", "-C", str(repo)]) == 0
    assert hub.mailbox.get("T-005").state == M.DONE
    try:
        cli.main(["ticket", "close", "-C", str(repo)])
    except SystemExit as exc:
        assert "di qué cerrar" in str(exc)


async def test_prune_removes_what_is_already_in_the_branch_and_keeps_the_rest(repo, capsys):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler, "T-001")                 # will be squashed into main by hand
    hub.mailbox.create(Ticket(id="T-002", kind="implement", title="otro", author=AgentReq(model="opus", role="autor"),
                              max_rounds=0, scope=Scope(branch="orq/t-002")))
    await scheduler.run_ticket("T-002")                     # stays unmerged
    other = hub.state_dir / "worktrees" / "T-002"           # the fake author writes the same file: make it its own
    (other / "solo_t002.txt").write_text("distinto\n", encoding="utf-8")
    git(other, "add", "-A")
    git(other, "-c", "user.email=a@b.c", "-c", "user.name=Autor", "commit", "-q", "-m", "algo propio")
    git(repo, "merge", "--squash", "orq/t-001")
    git(repo, "commit", "-q", "-m", "squash a mano de t-001")
    assert worktrees.is_merged(repo, "orq/t-001", "main") and not worktrees.is_merged(repo, "orq/t-002", "main")
    assert cli.main(["worktree", "prune", "--dry-run", "-C", str(repo)]) == 0
    assert "1 se borrarían, 1 se quedan" in capsys.readouterr().out
    assert cli.main(["worktree", "prune", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "T-001: ya está en main" in out and "T-002: orq/t-002 tiene trabajo que no está en main" in out
    assert "orq/t-001" not in git(repo, "branch", "--list", "orq/*") and "orq/t-002" in git(repo, "branch", "--list", "orq/*")
    assert not (hub.state_dir / "worktrees" / "T-001").exists() and (hub.state_dir / "worktrees" / "T-002").exists()
    assert hub.mailbox.get("T-001").state == M.DONE and hub.mailbox.get("T-002").state == M.AWAITING_HUMAN


async def test_work_that_reached_the_branch_after_a_failed_closing_step_is_integrated_not_lost(repo, tmp_path):
    flag = tmp_path / "arreglado"
    step = _script(tmp_path, "cierre.py", f"import os, sys\nsys.exit(0 if os.path.exists(r'{flag}') else 7)\n")
    hub, scheduler = _approved(repo, f"[gates.cierre]\ncmd = '{step}'\n[integrate]\nafter = ['cierre']\n")
    await _deliver(hub, scheduler)
    cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    await scheduler._guard("T-001")
    first = hub.mailbox.get("T-001").merged_commit
    assert first and hub.mailbox.get("T-001").state == M.AWAITING_HUMAN
    # someone fixes what the closing step complained about, in the ticket's own branch
    work = hub.state_dir / "worktrees" / "T-001"
    (work / "arreglo.txt").write_text("lo que faltaba\n", encoding="utf-8")
    git(work, "add", "-A")
    git(work, "-c", "user.email=a@b.c", "-c", "user.name=Autor", "commit", "-q", "-m", "fix: lo que faltaba")
    flag.write_text("x", encoding="utf-8")
    # that commit did not go through the reviewer: it is said, and nothing is asked for
    try:
        cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    except SystemExit as exc:
        assert "cambió después de lo que se te entregó" in str(exc) and "--accept-changes" in str(exc)
    else:
        raise AssertionError("debía avisar")
    assert not hub.mailbox.get("T-001").merge_requested
    assert cli.main(["ticket", "integrate", "T-001", "--accept-changes", "-C", str(repo)]) == 0
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.DONE, final.history[-1].note
    assert (repo / "arreglo.txt").read_text(encoding="utf-8") == "lo que faltaba\n"      # the new work is in main
    assert final.merged_commit != first and git(repo, "rev-parse", "HEAD~1") == first
    assert git(repo, "branch", "--list", "orq/*") == ""                                    # and only then is the branch deleted


async def test_a_branch_that_moved_while_the_integration_waited_is_never_integrated_unseen(repo):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    work = hub.state_dir / "worktrees" / "T-001"
    (work / "colado.txt").write_text("nadie lo revisó\n", encoding="utf-8")
    git(work, "add", "-A")
    git(work, "-c", "user.email=a@b.c", "-c", "user.name=Autor", "commit", "-q", "-m", "algo más")
    before = git(repo, "rev-parse", "HEAD")
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN and "cambió después de lo que se te entregó" in final.history[-1].note
    assert git(repo, "rev-parse", "HEAD") == before and not (repo / "colado.txt").exists()
    assert "orq/t-001" in git(repo, "branch", "--list", "orq/*")


async def test_an_integration_that_is_cut_leaves_nothing_behind_and_the_ticket_waits_again(repo, monkeypatch, capsys):
    import asyncio

    import pytest

    hub, scheduler = _approved(repo, "[gates.antes]\ncmd = 'git --version'\n[integrate]\ngates = ['antes']\n")
    await _deliver(hub, scheduler)
    before = git(repo, "rev-parse", "HEAD")

    async def cut(*a, **k):
        raise asyncio.CancelledError()
    monkeypatch.setattr(scheduler, "_run_gate", cut)
    cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    with pytest.raises(asyncio.CancelledError):
        await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN and "la rama del proyecto no cambió" in final.history[-1].note
    assert git(repo, "rev-parse", "HEAD") == before
    assert git(repo, "branch", "--list", "orq/integra-*") == "" and not (hub.state_dir / "worktrees" / "T-001-integra").exists()
    # a ticket a dead orq left in the middle of an integration is the person's again, by itself or by hand
    hub.mailbox.transition("T-001", M.MERGING, "simulado")
    assert scheduler.reconcile() == [] and hub.mailbox.get("T-001").state == M.AWAITING_HUMAN
    hub.mailbox.transition("T-001", M.MERGING, "simulado")
    assert cli.main(["ticket", "requeue", "T-001", "--force", "-C", str(repo)]) == 0
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN


async def test_the_project_folder_changing_branch_during_the_gates_moves_nothing(repo, tmp_path):
    switch = _script(tmp_path, "cambia.py", "import subprocess, sys\nsubprocess.run(['git', '-C', sys.argv[1], 'switch', '-q', '-c', 'hotfix'], check=True)\n")
    hub, scheduler = _approved(repo, f"[gates.antes]\ncmd = '{switch} \"{repo.as_posix()}\"'\n[integrate]\ngates = ['antes']\n")
    await _deliver(hub, scheduler)
    main_before = git(repo, "rev-parse", "main")
    cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN and "la carpeta del proyecto cambió" in final.history[-1].note
    assert git(repo, "rev-parse", "main") == main_before == git(repo, "rev-parse", "hotfix")     # neither branch moved
    assert final.merged_commit is None and "orq/t-001" in git(repo, "branch", "--list", "orq/*")


async def test_leftovers_of_an_earlier_integration_do_not_block_the_next_and_prune_sweeps_them(repo, capsys):
    import shutil

    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    # what a killed orq leaves: git still lists the integration folder, which is gone, and its branch
    stale = hub.state_dir / "worktrees" / "T-001-integra"
    git(repo, "worktree", "add", "-q", str(stale), "-b", "orq/integra-t-001", "HEAD")
    shutil.rmtree(stale)
    assert cli.main(["worktree", "prune", "--dry-run", "-C", str(repo)]) == 0
    assert "restos de una integración cortada" in capsys.readouterr().out
    cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.DONE, final.history[-1].note
    assert git(repo, "branch", "--list", "orq/*") == ""


async def test_asking_to_integrate_is_for_the_work_that_was_shown_and_does_not_survive_another_round(repo):
    hub, scheduler = _approved(repo)
    delivered = await _deliver(hub, scheduler)
    assert delivered.delivered_commit == git(hub.state_dir / "worktrees" / "T-001", "rev-parse", "HEAD")
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    assert hub.mailbox.get("T-001").merge_requested
    assert cli.main(["ticket", "requeue", "T-001", "-C", str(repo)]) == 0           # back to its author instead
    assert not hub.mailbox.get("T-001").merge_requested
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and not scheduler.wants_integration(final)   # it waits for the person again


async def test_the_queue_picks_up_a_requested_integration_when_its_locks_are_free(repo):
    import asyncio

    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    locks.reserve("main", "otra sesión", "su pasada de cierre")
    try:
        scheduler.tick()
        assert not scheduler.active                             # main is taken: it waits
        locks.release("main", "otra sesión")
        scheduler.tick()
        await asyncio.wait_for(scheduler.active["T-001"], 60)
    finally:
        locks.release("main", "otra sesión")
        await hub.stop_all()
    assert hub.mailbox.get("T-001").state == M.DONE and (repo / "nuevo_1.txt").is_file()


async def test_with_push_the_branch_is_published_once_everything_passed(repo, tmp_path):
    remote = tmp_path / "remoto.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    hub, scheduler = _approved(repo, "[integrate]\npush = true\n")
    await _deliver(hub, scheduler)
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.DONE and "Publicado en origin" in final.history[-1].note, final.history[-1].note
    assert git(remote, "rev-parse", f"refs/heads/{branch}") == git(repo, "rev-parse", "HEAD")


async def test_a_push_that_fails_undoes_nothing_and_says_how_to_publish(repo):
    hub, scheduler = _approved(repo, "[integrate]\npush = true\n")       # no remote at all
    await _deliver(hub, scheduler)
    before = git(repo, "rev-parse", "HEAD")
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.DONE and git(repo, "rev-parse", "HEAD~1") == before
    assert "NO se pudo publicar" in final.history[-1].note and "git push origin" in final.history[-1].note


def test_the_maestro_is_told_who_integrates_and_who_pushes(repo):
    from orq.core.maestro import integrate_rules

    profile = load_profile(repo)
    told = integrate_rules(profile)
    assert "SOLO cuando la persona lo pida" in told["integrate_when"] and "Nunca hace push" in told["integrate_push"]
    assert "El push es siempre de la persona" in told["integrate_rule"]
    profile.integrate.by, profile.integrate.push = "maestro", True
    told = integrate_rules(profile)
    assert "integras tú" in told["integrate_rule"] and "sin preguntar" in told["integrate_rule"]
    assert "nunca haces push a mano" in told["integrate_rule"] and "publica la rama" in told["integrate_push"]
    assert "No hagas push ni fusiones ramas a mano" in told["integrate_rule"]


def _reviewed(hub: Hub, ticket_id: str = "T-001", *, findings: int = 0, reviewers: tuple[str, ...] = ("agy:gemini-4-neon",)) -> None:
    """What a reviewer from another laboratory leaves on a ticket it approved."""
    ticket = hub.mailbox.get(ticket_id)
    ticket.verdicts = [{"reviewer": r, "mode": "blind", "round": ticket.round, "verdict": "APPROVE", "findings": findings,
                        "commit": ticket.delivered_commit}
                       for r in reviewers]
    hub.mailbox.save(ticket)


async def test_the_maestro_integrates_on_its_own_only_what_was_approved_clean_and_is_not_reserved(repo, monkeypatch, capsys):
    hub, scheduler = _approved(repo, "[integrate]\nby = 'maestro'\nreserved = ['ajustes/**']\nrisky = ['nucleo/**']\n")
    await _deliver(hub, scheduler)
    monkeypatch.setenv("ORQ_MODE", "maestro")
    ask = ["ticket", "integrate", "T-001", "-C", str(repo)]

    def refused() -> str:
        try:
            cli.main(ask)
        except SystemExit as exc:
            return str(exc)
        raise AssertionError("se pidió la integración")

    assert "no tiene la aprobación de su revisor" in refused()              # nobody reviewed it
    _reviewed(hub, findings=2)
    assert "hallazgos que bloquean" in refused()                            # approved, with something left open
    _reviewed(hub)
    assert "revisor no vio" in (lambda: (ask.append("--accept-changes"), refused(), ask.pop())[1])()
    assert cli.main(ask) == 0                                               # approved and clean: it is the Maestro's
    ticket = hub.mailbox.get("T-001")
    assert ticket.merge_requested and ticket.history[-1].by == "maestro"

    # a ticket that touches what the person kept, or a risky area with a single approval
    for number, folder in (("T-002", "ajustes"), ("T-003", "nucleo")):
        monkeypatch.setenv("FAKE_AUTHOR_DIR", folder)
        monkeypatch.delenv("ORQ_MODE")              # the authors are launched by orq, not by the Maestro's shell
        await _deliver(hub, scheduler, number)
        monkeypatch.setenv("ORQ_MODE", "maestro")
        _reviewed(hub, number)
    ask[2] = "T-002"
    assert "se reservó (ajustes/nuevo_1.txt)" in refused()
    ask[2] = "T-003"
    assert "área de riesgo (nucleo/nuevo_1.txt)" in refused() and "1 revisor de 2" in refused()
    _reviewed(hub, "T-003", reviewers=("agy:gemini-4-neon", "codex:gpt-5"))
    assert cli.main(ask) == 0
    # the person is not held to any of that
    monkeypatch.delenv("ORQ_MODE")
    ask[2] = "T-002"
    assert cli.main(ask) == 0 and hub.mailbox.get("T-002").history[-1].by == "humano"
    capsys.readouterr()


async def test_an_agent_working_a_ticket_cannot_approve_integrate_cancel_or_delete(repo, monkeypatch, capsys):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    for command in (["ticket", "approve", "T-001"], ["ticket", "integrate", "T-001"], ["ticket", "cancel", "T-001"],
                    ["ticket", "close", "T-001"], ["worktree", "prune"], ["worktree", "remove", "T-001"],
                    ["decision", "answer", "D-001", "a"], ["rc", "devices"]):
        for env in ({"ORQ_MODE": "author", "ORQ_ROLE": "autor"}, {"ORQ_MODE": "readonly", "ORQ_ROLE": "revisor"}):
            for key, value in env.items():
                monkeypatch.setenv(key, value)
            assert cli.main([*command, "-C", str(repo)]) == 2, command
            assert "es de la persona" in capsys.readouterr().err
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN
    # nor from inside a ticket's work folder, whatever its environment says
    monkeypatch.delenv("ORQ_MODE")
    monkeypatch.delenv("ORQ_ROLE")
    inside = hub.state_dir / "worktrees" / "T-001"
    inside.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(inside)
    assert cli.main(["ticket", "approve", "T-001", "-C", str(repo)]) == 2
    assert "un agente de un ticket" in capsys.readouterr().err
    # the Maestro may approve when the person asks, and it shows who did; pairing a phone is never its
    monkeypatch.chdir(repo)
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert cli.main(["rc", "pair", "-C", str(repo)]) == 2 and "no lo ejecuta el Maestro" in capsys.readouterr().err
    assert cli.main(["ticket", "approve", "T-001", "-C", str(repo)]) == 0
    assert hub.mailbox.get("T-001").history[-1].by == "maestro"
    # what an agent may do is still there: reading, leaving a note, asking for a ticket
    monkeypatch.setenv("ORQ_MODE", "author")
    assert cli.main(["ticket", "show", "T-001", "-C", str(repo)]) == 0
    capsys.readouterr()


def test_every_engine_is_told_what_an_agent_never_runs():
    from orq.adapters.agy import AUTHOR_DENY
    from orq.adapters.base import MODE_AUTHOR, MODE_MAESTRO, MODE_READONLY, RunSpec
    from orq.adapters.claude import ClaudeAdapter

    for mode in (MODE_AUTHOR, MODE_READONLY):
        argv = ClaudeAdapter().build_argv(RunSpec(agent_id="a", engine="claude", model="haiku", cwd=Path("."), mode=mode))
        denied = argv[argv.index("--disallowedTools") + 1:]
        assert "Bash(orq ticket integrate*)" in denied and "PowerShell(orq rc*)" in denied
    maestro = ClaudeAdapter().build_argv(RunSpec(agent_id="m", engine="claude", model="opus", cwd=Path("."), mode=MODE_MAESTRO))
    assert "Bash(orq ticket integrate*)" not in maestro and "Bash(orq *)" in maestro
    assert "command(regex:^orq ticket approve.*)" in AUTHOR_DENY and "command(regex:^orq worktree prune.*)" in AUTHOR_DENY


async def test_the_closing_agent_is_told_which_ticket_and_commit(repo):
    hub, scheduler = _approved(repo, "[integrate]\nagent = 'claude:haiku'\nbrief = 'Apunta {ticket} ({commit}) en el relevo.'\n")
    await _deliver(hub, scheduler)
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.DONE, final.history[-1].note
    from orq.core.integrate import _filled

    assert _filled(" Apunta {ticket} ({commit}). ", "T-001", "abc1234") == "Apunta T-001 (abc1234)."


async def test_only_an_open_blocker_or_major_stops_the_maestro_and_it_may_set_aside_a_minor(repo, monkeypatch, capsys):
    """A minor wording finding must not keep the Maestro from integrating a fix it has checked."""
    hub, scheduler = _approved(repo, "[integrate]\nby = 'maestro'\n")
    await _deliver(hub, scheduler)
    ticket = hub.mailbox.get("T-001")
    found = [{"severity": "minor", "file": "a.py", "line": 3, "problem": "errata en un comentario"},
             {"severity": "major", "file": "b.py", "line": 9, "problem": "divide entre cero"}]
    ticket.verdicts = [{"reviewer": "agy:gemini-4-neon", "mode": "blind", "round": ticket.round, "verdict": "APPROVE",
                        "commit": ticket.delivered_commit, "findings": 2, "items": review.finding_items(found)}]
    hub.mailbox.save(ticket)
    monkeypatch.setenv("ORQ_MODE", "maestro")

    def run(*args: str) -> str:
        try:
            code = cli.main([*args, "-C", str(repo)])
        except SystemExit as exc:
            return str(exc)
        return f"ok {code} " + capsys.readouterr().out

    held = run("ticket", "integrate", "T-001")
    assert "hallazgos que bloquean" in held and "2 (major)" in held and "1 (minor)" not in held
    assert "por qué" in run("ticket", "resolve", "T-001", "1", "--why", "no")
    assert "lo da por resuelto la persona" in run("ticket", "resolve", "T-001", "2", "--why", "lo comprobé en el código")
    done = run("ticket", "resolve", "T-001", "1", "--why", "el comentario se reescribe en T-002, ya en cola")
    assert done.startswith("ok 0") and "Siguen bloqueando: 2" in done
    assert "ya está resuelto" in run("ticket", "resolve", "T-001", "1", "--why", "otra vez lo mismo")
    # the person may set aside a major too, and then the Maestro integrates
    monkeypatch.delenv("ORQ_MODE")
    assert "Ya no queda ninguno" in run("ticket", "resolve", "T-001", "2", "--why", "b.py nunca recibe cero: lo valida la UI")
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert run("ticket", "integrate", "T-001").startswith("ok 0")
    ticket = hub.mailbox.get("T-001")
    assert [i["resolved"]["by"] for i in ticket.verdicts[0]["items"]] == ["maestro", "humano"]
    assert any("hallazgo 1 (minor) resuelto" in h.note for h in ticket.history)
    shown = run("ticket", "show", "T-001")
    assert " 1. [minor] a.py:3 errata" in shown and "resuelto por maestro: el comentario" in shown


def test_findings_are_numbered_across_the_reviewers_of_a_round():
    first = {"round": 1, "items": review.finding_items([{"severity": "minor"}, {"severity": "rara"}])}
    second = {"round": 1, "items": review.finding_items([{"severity": "blocker"}], review.next_number([first], 1))}
    assert [i["n"] for i in first["items"] + second["items"]] == [1, 2, 3]
    assert first["items"][1]["severity"] == "major"                  # an unknown severity counts as major
    old = {"round": 0, "findings": 2}                                 # saved before findings were kept one by one
    assert len(review.blocking(old)) == 2 and review.blocking({"round": 0, "findings": 0}) == []


async def test_a_gate_takes_its_own_lock_only_while_it_runs_and_only_if_it_runs(repo, tmp_path, monkeypatch):
    """A ticket that only touched a document held `unity` for its whole integration, with the CI
    waiting. Now the integration takes `main`; a gate that opens Unity takes `unity` while it runs."""
    import asyncio

    monkeypatch.setenv("ORQ_LOCK_POLL", "0.2")
    seen = tmp_path / "cerrojos.txt"
    probe = _script(tmp_path, "mira.py", (
        "import json, os, sys\n"
        "data = json.load(open(os.path.join(os.environ['ORQ_HOME'], 'locks.json'), encoding='utf-8'))\n"
        "held = sorted(data.get('holds') or {})\n"
        "open(sys.argv[1], 'a').write(sys.argv[2] + ':' + ','.join(held) + chr(10))\n"))
    hub, scheduler = _approved(repo, (
        "[gates.compila]\n" f"cmd = '{probe} \"{seen.as_posix()}\" compila'\n" "locks = ['unity']\n" "when = ['**/*.cs']\n"
        "[gates.textos]\n" f"cmd = '{probe} \"{seen.as_posix()}\" textos'\n" "locks = ['unity']\n" "when = ['**/*.txt']\n"
        "[integrate]\ngates = ['compila', 'textos']\nlocks = ['main']\n"))
    await _deliver(hub, scheduler)
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    assert scheduler.locks_needed(hub.mailbox.get("T-001")) == ["main"]
    locks.reserve("unity", "ci", "la CI abre Unity")              # the CI has it when the gate wants it
    task = asyncio.create_task(scheduler._guard("T-001"))
    try:
        for _ in range(200):
            await asyncio.sleep(0.05)
            steps = {s["key"]: s for s in hub.mailbox.get("T-001").merge_steps}
            if "espera" in (steps.get("gate:textos", {}).get("detail") or ""):
                break
        steps = {s["key"]: s for s in hub.mailbox.get("T-001").merge_steps}
        assert steps["gate:compila"]["state"] == "skip"           # no .cs: it never asked for unity
        assert "ci" in steps["gate:textos"]["detail"] and not seen.exists()
        locks.release("unity", "ci")
        await asyncio.wait_for(task, 60)
    finally:
        locks.release("unity", "ci")
    final = hub.mailbox.get("T-001")
    assert final.state == M.DONE, final.history[-1].note
    assert seen.read_text(encoding="utf-8").split() == ["textos:main,unity"]
    assert locks.can_take("unity", "ci")[0] and locks.can_take("main", "ci")[0]


async def test_the_closing_agent_is_left_out_or_made_smaller_when_the_change_asks_for_less(repo):
    """Copying a report and writing a line does not need Sonnet, nor anybody for a document."""
    hub, scheduler = _approved(repo, "[integrate]\nagent = 'claude:opus'\nagent_when = ['src/**']\n"
                                     "agent_small = 'claude:haiku'\n")
    await _deliver(hub, scheduler)
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    steps = {s["key"]: s for s in final.merge_steps}
    assert final.state == M.DONE and steps["agent"]["state"] == "skip"           # nuevo_1.txt is not under src/
    assert not [r for r in final.runs if r.role == "integrador"]

    hub, scheduler = _approved(repo, "[integrate]\nagent = 'claude:opus'\nagent_small = 'claude:haiku'\n")
    await _deliver(hub, scheduler, "T-002")
    assert cli.main(["ticket", "integrate", "T-002", "-C", str(repo)]) == 0
    await scheduler._guard("T-002")
    final = hub.mailbox.get("T-002")
    assert final.state == M.DONE, final.history[-1].note
    assert [r.model for r in final.runs if r.role == "integrador"] == ["haiku"]
    assert "cambio pequeño" in {s["key"]: s for s in final.merge_steps}["agent"]["detail"]


async def test_integrations_go_in_the_order_they_were_asked_for_and_each_knows_its_place(repo):
    import time as _time

    hub, scheduler = _approved(repo)
    for number in ("T-001", "T-002", "T-003"):
        await _deliver(hub, scheduler, number)
    for number in ("T-003", "T-001", "T-002"):               # asked for in this order
        assert cli.main(["ticket", "integrate", number, "-C", str(repo)]) == 0
        _time.sleep(0.01)
    assert scheduler.merge_queue() == ["T-003", "T-001", "T-002"]
    second = hub.mailbox.get("T-001").waiting_for(position=2)
    assert second["position"] == 2 and "2.º" in second["label"]
    import asyncio

    scheduler.tick()                                          # one integration at a time: main is one lock
    assert list(scheduler.active) == ["T-003"]
    await asyncio.wait_for(scheduler.active["T-003"], 60)
    await hub.stop_all()


async def test_approving_an_escalated_ticket_with_a_branch_points_to_integrate_instead_of_closing_it(repo, capsys):
    """`orq ticket approve` on an escalated implement ticket used to close it with its branch left out (T-015).
    A ticket that escalates after its review rounds never had a delivered commit: what counts is its branch (T-020)."""
    hub, _ = _approved(repo)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo", author=AgentReq(model="opus", role="autor")))
    git(repo, "checkout", "-q", "-b", "orq/t-001")
    (repo / "nuevo.txt").write_text("hola\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "nuevo")
    git(repo, "checkout", "-q", "-")
    hub.mailbox.transition("T-001", M.AUTHORING, "empieza")
    hub.mailbox.transition("T-001", M.ESCALATED, "tras 2 rondas de corrección sigue fallando")
    assert hub.mailbox.get("T-001").delivered_commit is None
    assert cli.main(["ticket", "approve", "T-001", "-C", str(repo)]) == 2
    err = capsys.readouterr().err
    assert "orq ticket integrate T-001" in err and "orq ticket close T-001" in err
    assert hub.mailbox.get("T-001").state == M.ESCALATED
    # with nothing left out (no branch, or its work already in the target), approving closes it as before
    git(repo, "branch", "-q", "-D", "orq/t-001")
    assert cli.main(["ticket", "approve", "T-001", "-C", str(repo)]) == 0
    assert hub.mailbox.get("T-001").state == M.DONE


# -- what would fail is told when the integration is asked for, not when its turn comes ---------------------------

def _refusal_of(repo: Path, *extra: str) -> str:
    try:
        cli.main(["ticket", "integrate", "T-001", *extra, "-C", str(repo)])
    except SystemExit as exc:
        return str(exc.code)
    return ""


def _commit_msg_hook(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    hook = folder / "commit-msg"
    hook.write_text('#!/bin/sh\ns=$(head -n 1 "$1")\nif [ ${#s} -gt 100 ]; then echo "asunto de ${#s}: el tope es 100"; '
                    'exit 1; fi\n', encoding="utf-8", newline="\n")
    hook.chmod(0o755)


async def test_a_branch_that_clashes_is_refused_when_asked_for_and_nothing_changes(repo):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    (repo / "nuevo_1.txt").write_text("otra cosa en main\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "main se movió")
    before, kept = git(repo, "rev-parse", "HEAD"), hub.mailbox.get("T-001")
    said = _refusal_of(repo)
    assert "choca con main" in said and "nuevo_1.txt" in said and "orq ticket requeue T-001" in said
    now = hub.mailbox.get("T-001")
    assert now.state == M.AWAITING_HUMAN and not now.merge_requested and now.history == kept.history
    assert git(repo, "rev-parse", "HEAD") == before and git(repo, "status", "--porcelain", "-uno") == ""


@pytest.mark.parametrize("hooks_path", ["", ".ganchos"])
async def test_a_message_the_commit_msg_hook_refuses_is_refused_when_asked_for(repo, hooks_path):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    if hooks_path:
        git(repo, "config", "core.hooksPath", hooks_path)
    _commit_msg_hook(repo / (hooks_path or ".git/hooks"))
    head = git(repo, "rev-parse", "HEAD")
    said = _refusal_of(repo, "--message", "feat: " + "a" * 100)
    assert "commit-msg" in said and "el tope es 100" in said and "--message" in said
    assert not hub.mailbox.get("T-001").merge_requested and git(repo, "rev-parse", "HEAD") == head
    assert _refusal_of(repo, "--message", "feat: corto") == ""
    assert hub.mailbox.get("T-001").merge_requested


async def test_without_a_hook_any_message_passes_and_subject_max_limits_it(repo):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    assert _refusal_of(repo, "--message", "a" * 150) == ""


async def test_subject_max_of_the_profile_is_checked_when_asked_for(repo):
    hub, scheduler = _approved(repo, "[integrate]\nsubject_max = 72\n")
    await _deliver(hub, scheduler)
    said = _refusal_of(repo, "--message", "a" * 80)
    assert "80 caracteres" in said and "subject_max es 72" in said
    assert not hub.mailbox.get("T-001").merge_requested
    assert _refusal_of(repo, "--message", "a" * 72) == ""
