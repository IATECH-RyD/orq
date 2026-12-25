"""Integrating when git cannot say, once or ever, where things are after the gates: it is asked again, and what was never
read stops the integration saying so, instead of being taken for a commit or for a change."""

from __future__ import annotations

import pytest
from conftest import git
from test_integrate import _approved, _deliver

from orq import cli
from orq.core import gitops, integrate, models as M


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch):
    monkeypatch.setattr(integrate, "READ_AGAIN_S", (0, 0))


@pytest.fixture
def merges(monkeypatch) -> list[tuple]:
    """Every ``git merge --ff-only`` that is launched."""
    seen, real = [], gitops.git

    async def spy(root, *args, **kwargs):
        if "--ff-only" in args:
            seen.append(args)
        return await real(root, *args, **kwargs)

    monkeypatch.setattr(gitops, "git", spy)
    return seen


def _fail(monkeypatch, name: str, when, times: int, gives=None) -> list[int]:
    """``gitops.<name>`` gives ``gives`` the first ``times`` times that ``when(*args)`` holds. Returns those calls."""
    calls, real = [], getattr(gitops, name)

    async def flaky(*args, **kwargs):
        if when(*args):
            calls.append(1)
            if len(calls) <= times:
                return gives
        return await real(*args, **kwargs)

    monkeypatch.setattr(gitops, name, flaky)
    return calls


def _prepared(root, ref="") -> bool:
    return ref == "HEAD" and root.name.endswith("-integra")


async def _integrate(hub, scheduler, repo):
    await scheduler._guard("T-001")
    return hub.mailbox.get("T-001")


async def _asked(repo):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    return hub, scheduler


async def test_a_prepared_commit_that_cannot_be_read_stops_before_moving_the_branch(repo, monkeypatch, merges):
    hub, scheduler = await _asked(repo)
    before = git(repo, "rev-parse", "HEAD")
    calls = _fail(monkeypatch, "rev_parse", _prepared, 99)
    final = await _integrate(hub, scheduler, repo)
    note = final.history[-1].note
    assert final.state == M.AWAITING_HUMAN and "no se pudo leer el commit preparado" in note, note
    assert "cambió" not in note and "no se movió nada" in note
    assert len(calls) == 3 and merges == []
    assert git(repo, "rev-parse", "HEAD") == before and final.merged_commit is None
    assert {s["key"]: s["state"] for s in final.merge_steps}["advance"] == "fail"


async def test_a_prepared_commit_read_at_the_second_try_is_integrated(repo, monkeypatch, merges):
    hub, scheduler = await _asked(repo)
    calls = _fail(monkeypatch, "rev_parse", _prepared, 1)
    final = await _integrate(hub, scheduler, repo)
    assert final.state == M.DONE, final.history[-1].note
    assert len(calls) == 2 and len(merges) == 1
    assert final.merged_commit == git(repo, "rev-parse", "HEAD")


def _after_the_gates(monkeypatch) -> list[int]:
    """Filled once the gates have passed: only the readings from then on fail."""
    passed, real = [], integrate._run_gates

    async def gates(*args, **kwargs):
        await real(*args, **kwargs)
        passed.append(1)

    monkeypatch.setattr(integrate, "_run_gates", gates)
    return passed


@pytest.mark.parametrize("name, gives", [("rev_parse", None), ("current_branch", "")])
async def test_a_project_folder_that_cannot_be_read_is_not_said_to_have_changed(repo, monkeypatch, merges, name, gives):
    hub, scheduler = await _asked(repo)
    before = git(repo, "rev-parse", "HEAD")
    passed = _after_the_gates(monkeypatch)
    _fail(monkeypatch, "checked_out", lambda *a: passed, 99)
    calls = _fail(monkeypatch, name, lambda root, *a: passed and root == hub.profile.root, 99, gives)
    final = await _integrate(hub, scheduler, repo)
    note = final.history[-1].note
    assert final.state == M.AWAITING_HUMAN and "no se pudo leer el estado de la carpeta del proyecto" in note, note
    assert "cambió" not in note and len(calls) == 3 and merges == []
    assert git(repo, "rev-parse", "HEAD") == before and final.merged_commit is None


async def test_a_project_folder_read_at_the_second_try_is_integrated(repo, monkeypatch, merges):
    hub, scheduler = await _asked(repo)
    passed = _after_the_gates(monkeypatch)
    seen = _fail(monkeypatch, "checked_out", lambda *a: passed, 1)
    _fail(monkeypatch, "current_branch", lambda *a: passed, 1, "")
    final = await _integrate(hub, scheduler, repo)
    assert final.state == M.DONE, final.history[-1].note
    assert len(seen) == 2 and len(merges) == 1
