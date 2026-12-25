"""When git cannot say which files a branch changes, it is asked again; and what it never said is not taken for «no
file changed»: neither the scope nor the gates are skipped, and nothing is integrated or published on it."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from conftest import fake_argv, git
from test_integrate import _approved, _deliver

from orq import cli
from orq.config import load_profile
from orq.core import evaluacion, gitops, integrate, models as M
from orq.core.hub import Hub
from orq.core.models import AgentReq, ReviewReq, Scope, Ticket
from orq.core.scheduler import GIT_SILENT, Scheduler


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch):
    monkeypatch.setattr(integrate, "READ_AGAIN_S", (0, 0))


def _silent(monkeypatch, when, times: int = 99) -> list[tuple]:
    """git itself fails (code 124, no output) the first ``times`` times that ``when(root, args)`` holds."""
    calls, real = [], gitops.git

    async def flaky(root, *args, **kwargs):
        if when(Path(root), args):
            calls.append(args)
            if len(calls) <= times:
                return 124, "", "tiempo agotado"
        return await real(root, *args, **kwargs)

    monkeypatch.setattr(gitops, "git", flaky)
    return calls


def _names(root, args) -> bool:
    return args[:2] == ("diff", "--name-only") and "--diff-filter=U" not in args


def _status(root, args) -> bool:
    return args == ("status", "--porcelain")


def _counting(tmp_path: Path, name: str) -> tuple[str, Path]:
    """A gate that passes and leaves a line each time it runs."""
    script, seen = tmp_path / f"{name}.py", tmp_path / f"{name}.txt"
    script.write_text(f"open(r'{seen}', 'a').write('x\\n')\n", encoding="utf-8")
    return f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}"', seen


def _project(repo: Path, scope: list[str], toml: str = "", reviews=(), max_rounds: int = 2) -> tuple[Hub, Scheduler]:
    if toml:
        (repo / "orq.toml").write_text(toml, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "perfil")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "auditor": "verdict"})
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo", reviews=list(reviews),
                              author=AgentReq(model="opus", role="autor"), max_rounds=max_rounds,
                              scope=Scope(allowed_write_globs=scope)))
    return hub, Scheduler(hub)


def _authors(ticket: Ticket) -> int:
    return sum(1 for r in ticket.runs if r.role == "autor")


# -- the gates of a ticket ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("what", [_names, _status])
async def test_a_pass_that_cannot_read_the_change_neither_passes_nor_says_there_is_nothing(repo, monkeypatch, what):
    hub, scheduler = _project(repo, ["src/**"])                 # what its author writes is outside
    calls = _silent(monkeypatch, what)
    final = await scheduler.run_ticket("T-001")
    note = final.history[-1].note
    assert final.state == M.ESCALATED and GIT_SILENT in note, note
    assert "sin cambiar nada" not in note and "fuera del alcance" not in note and len(calls) == 3
    # no fault of its author: no other turn, no round, no correction or escalation counted against it
    assert _authors(final) == 1 and final.round == 0
    assert evaluacion.rework_count(final, []) == 0 and evaluacion.escalation_causes(final) == []


async def test_once_git_answers_only_its_gates_are_repeated(repo, monkeypatch):
    hub, scheduler = _project(repo, ["nuevo_*"])
    with monkeypatch.context() as patch:
        _silent(patch, _names)
        stopped = await scheduler.run_ticket("T-001")
    assert "orq ticket compuertas T-001" in stopped.history[-1].note
    assert cli.main(["ticket", "compuertas", "T-001", "-C", str(repo)]) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and _authors(final) == 1, final.history[-1].note


@pytest.mark.parametrize("scope, state, said", [(["nuevo_*"], M.AWAITING_HUMAN, "listo"),
                                                (["src/**"], M.ESCALATED, "fuera del alcance")])
async def test_a_change_read_at_the_second_try_goes_on_as_always(repo, monkeypatch, scope, state, said):
    hub, scheduler = _project(repo, scope, max_rounds=0)
    calls = _silent(monkeypatch, _names, times=1)
    final = await scheduler.run_ticket("T-001")
    assert final.state == state and said in final.history[-1].note, final.history[-1].note
    assert len(calls) == 2


async def test_the_reading_after_catching_up_counts_too(repo, tmp_path, monkeypatch):
    cmd, seen = _counting(tmp_path, "compuerta")
    hub, scheduler = _project(repo, [], f"[gates.t]\ncmd = '{cmd}'\ndefault = true\npaths = ['nuevo_*']\n")
    start = git(repo, "rev-parse", "HEAD")
    hub.mailbox.save(hub.mailbox.get("T-001").model_copy(update={"base": start}))
    (repo / "otro.txt").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "la rama avanza")
    tip = git(repo, "rev-parse", "HEAD")
    calls = _silent(monkeypatch, lambda root, args: _names(root, args) and args[2].startswith(tip))
    final = await scheduler.run_ticket("T-001")
    assert final.base == tip and len(calls) == 3
    assert final.state == M.ESCALATED and GIT_SILENT in final.history[-1].note, final.history[-1].note
    assert not seen.exists()


# -- the reviewer's copy -----------------------------------------------------------------------------------------

async def test_the_reviewer_is_given_what_the_patch_and_the_scope_name(repo, monkeypatch):
    review = ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")
    hub, scheduler = _project(repo, ["nuevo_*"], reviews=[review])
    given, real = [], scheduler._reading

    def reading(ticket, req, kind, touched=None):
        if kind == "reviewer":
            given.append(touched)
        return real(ticket, req, kind, touched)

    monkeypatch.setattr(scheduler, "_reading", reading)
    _silent(monkeypatch, lambda root, args: _names(root, args) and root == hub.profile.root)
    await scheduler.run_ticket("T-001")
    assert given and given[0] == ["nuevo_1.txt", "nuevo_*"]


# -- integrating -------------------------------------------------------------------------------------------------

async def _asked(repo: Path, toml: str, *flags: str) -> tuple[Hub, Scheduler]:
    hub, scheduler = _approved(repo, toml)
    await _deliver(hub, scheduler)
    assert cli.main(["ticket", "integrate", "T-001", *flags, "-C", str(repo)]) == 0
    return hub, scheduler


async def test_an_integration_that_cannot_read_its_files_stops_before_its_gates(repo, tmp_path, monkeypatch):
    cmd, seen = _counting(tmp_path, "antes")
    hub, scheduler = await _asked(repo, f"[gates.antes]\ncmd = '{cmd}'\npaths = ['nuevo_*']\n"
                                        "[integrate]\ngates = ['antes']\n")
    before = git(repo, "rev-parse", "HEAD")
    calls = _silent(monkeypatch, lambda root, args: _names(root, args) and root.name.endswith("-integra"))
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    note = final.history[-1].note
    assert final.state == M.AWAITING_HUMAN and "no se pudo leer qué archivos cambia" in note, note
    assert "no se movió nada" in note and len(calls) == 3 and not seen.exists()
    assert git(repo, "rev-parse", "HEAD") == before and final.merged_commit is None
    assert {s["key"]: s["state"] for s in final.merge_steps}["squash"] == "fail"


async def test_closing_again_does_not_skip_its_steps_when_the_files_cannot_be_read(repo, tmp_path, monkeypatch):
    cmd, seen = _counting(tmp_path, "cierre")
    flag = tmp_path / "falla"
    flag.write_text("x", encoding="utf-8")
    script = tmp_path / "cierre.py"
    script.write_text(script.read_text(encoding="utf-8") + f"import os, sys\nsys.exit(os.path.exists(r'{flag}'))\n",
                      encoding="utf-8")
    hub, scheduler = await _asked(repo, f"[gates.cierre]\ncmd = '{cmd}'\npaths = ['nuevo_*']\n"
                                        "[integrate]\nafter = ['cierre']\n")
    await scheduler._guard("T-001")
    merged = hub.mailbox.get("T-001").merged_commit
    assert merged and len(seen.read_text().splitlines()) == 1
    flag.unlink()
    with monkeypatch.context() as patch:
        _silent(patch, _names)
        assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
        await scheduler._guard("T-001")
    stopped = hub.mailbox.get("T-001")
    note = stopped.history[-1].note
    assert stopped.state == M.AWAITING_HUMAN and note.startswith("integrado en"), note
    assert "no se pudo leer qué archivos cambió" in note and stopped.merged_commit == merged
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await scheduler._guard("T-001")
    assert hub.mailbox.get("T-001").state == M.DONE and len(seen.read_text().splitlines()) == 2


@pytest.mark.parametrize("times, published", [(99, False), (1, True)])
async def test_only_a_commit_that_was_read_is_published(repo, tmp_path, monkeypatch, times, published):
    remote = tmp_path / "remoto.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    branch = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    hub, scheduler = await _asked(repo, "", "--publicar")
    before, pushes, reads = git(repo, "rev-parse", "HEAD"), [], []
    real_git, real_parse = gitops.git, gitops.rev_parse

    async def spy(root, *args, **kwargs):
        if args[0] == "push":
            pushes.append(args[-1])
        return await real_git(root, *args, **kwargs)

    async def flaky(root, ref):
        if ref == f"refs/heads/{branch}" and hub.mailbox.get("T-001").merged_commit:
            reads.append(ref)
            if len(reads) <= times:
                return None
        return await real_parse(root, ref)

    monkeypatch.setattr(gitops, "git", spy)
    monkeypatch.setattr(gitops, "rev_parse", flaky)
    await scheduler._guard("T-001")
    final, tip = hub.mailbox.get("T-001"), git(repo, "rev-parse", "HEAD")
    note = final.history[-1].note
    assert final.state == M.DONE and tip != before and final.merged_commit == tip, note      # integrated all the same
    if published:
        assert pushes == [f"{tip}:refs/heads/{branch}"] and "Publicado en origin" in note, note
    else:
        assert pushes == [] and len(reads) == 3, note
        assert "NO se publicó" in note and f"git push origin {branch}" in note, note


# -- git's own answers -------------------------------------------------------------------------------------------

async def test_no_answer_is_not_an_empty_one(repo, tmp_path):
    assert await gitops.changed_files(repo, "HEAD") == [] and await gitops.uncommitted(repo) == []
    nowhere = tmp_path / "nada"
    assert await gitops.changed_files(nowhere, "HEAD") is None and await gitops.uncommitted(nowhere) is None


async def test_an_abort_is_not_taken_for_done_when_the_folder_cannot_be_read(repo, monkeypatch):
    head, ref = git(repo, "rev-parse", "HEAD"), await gitops.branch_ref(repo)
    assert await gitops.undo(repo, "merge", head, ref)
    _silent(monkeypatch, _status)
    assert not await gitops.undo(repo, "merge", head, ref)
