"""A git that fails is not «there is no such branch»: nothing is deleted, closed or said to be gone on it."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from conftest import git

from orq import cli
from orq.config import load_profile
from orq.core import despues, integrate, models as M, worktrees
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, Ticket

_REAL_GIT = worktrees._git


def _failing(monkeypatch, *start: str) -> None:
    """Every git command that begins with ``start`` is cut at its limit (code 124), as ``worktrees._git`` answers."""
    def fake(root, *args, **kwargs):
        if args[:len(start)] == start:
            return 124, f"git {args[0]} no acabó en 1 s: orq lo cortó"
        return _REAL_GIT(root, *args, **kwargs)

    monkeypatch.setattr(worktrees, "_git", fake)


def _branch(repo: Path, name: str, folder: Path | None = None) -> None:
    """A branch with one commit that main does not have, optionally checked out in ``folder``."""
    git(repo, "checkout", "-q", "-b", name)
    (repo / "propio.txt").write_text("trabajo sin integrar\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "propio")
    git(repo, "checkout", "-q", "main")
    if folder is not None:
        git(repo, "worktree", "add", "-q", str(folder), name)


def _ticket(box: Mailbox, state: str, **more) -> Ticket:
    return box.create(Ticket(id=more.pop("id", "T-001"), kind="implement", title="x", author=AgentReq(model="opus"),
                             state=state, **more))


@pytest.fixture
def project(repo):
    profile = load_profile(repo)
    return repo, profile, Mailbox(profile.state_dir / "mailbox")


def test_only_exit_code_1_says_a_branch_does_not_exist(project, monkeypatch):
    repo, _, _ = project
    _branch(repo, "orq/t-001")
    assert worktrees.branch_exists(repo, "orq/t-001") is True
    assert worktrees.branch_exists(repo, "orq/no-esta") is False
    _failing(monkeypatch, "rev-parse")
    assert worktrees.branch_exists(repo, "orq/t-001") is None


def test_cleanup_keeps_the_folder_and_the_branch_it_could_not_check(project, monkeypatch, tmp_path):
    repo, profile, box = project
    folder = tmp_path / "T-001"
    _branch(repo, "orq/t-001", folder)
    _ticket(box, M.MERGING, worktree=str(folder))
    _failing(monkeypatch, "rev-parse")
    kept = integrate._cleanup(repo, profile.state_dir, box, "T-001", "orq/t-001", "main")
    assert kept == "no se pudo comprobar la rama orq/t-001: se queda, con su carpeta"
    assert folder.is_dir() and git(repo, "branch", "--list", "orq/t-001") != ""
    assert box.get("T-001").worktree == str(folder)


def test_a_branch_that_could_not_be_checked_counts_as_left_out(project, monkeypatch):
    repo, profile, box = project
    _branch(repo, "orq/t-001")
    ticket = _ticket(box, M.DONE)
    _failing(monkeypatch, "rev-parse")
    assert integrate.left_out(profile, ticket) is None
    assert integrate.unintegrated(profile, ticket) is True
    with pytest.raises(integrate.Stop, match="no se pudo comprobar la rama orq/t-001"):
        integrate.request(profile, box, "T-001")
    assert box.get("T-001").state == M.DONE


def test_approving_from_the_command_says_it_could_not_check(project, monkeypatch, capsys):
    repo, _, box = project
    _branch(repo, "orq/t-001")
    _ticket(box, M.AWAITING_HUMAN)
    _failing(monkeypatch, "rev-parse")
    assert cli.main(["ticket", "approve", "T-001", "-C", str(repo)]) == 2
    assert "no se pudo comprobar la rama orq/t-001" in capsys.readouterr().err
    assert box.get("T-001").state == M.AWAITING_HUMAN


def test_closing_and_cancelling_say_they_could_not_check_the_branch(project, monkeypatch, capsys):
    repo, _, box = project
    _branch(repo, "orq/t-001")
    _ticket(box, M.AWAITING_HUMAN)
    _ticket(box, M.QUEUED, id="T-002")
    _failing(monkeypatch, "rev-parse")
    assert cli.main(["ticket", "close", "T-001", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "no se pudo comprobar si su rama orq/t-001" in out and "con su trabajo sin integrar" not in out
    assert cli.main(["ticket", "cancel", "T-002", "--reason", "alcance", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "No se pudo comprobar su rama (orq/t-002)" in out and "se conserva" not in out


@pytest.mark.parametrize("state, merged", [(M.DONE, None), (M.FAILED, "abc")])
def test_a_wait_is_neither_resolved_nor_stuck_while_the_branch_cannot_be_checked(project, monkeypatch, state, merged):
    repo, profile, box = project
    _branch(repo, "orq/t-001")
    named = _ticket(box, state, merged_commit=merged)
    despues._merged.clear()
    _failing(monkeypatch, "rev-parse")
    assert despues.standing(profile, named) == despues.WAITS
    assert despues._merged == {}                        # the doubt is not kept: the next look asks git again
    monkeypatch.setattr(worktrees, "_git", _REAL_GIT)
    assert despues.standing(profile, named) == (despues.UNMERGED if state == M.DONE else despues.FAILED)


def test_dropping_an_integration_does_not_call_the_branch_gone_unchecked(project, monkeypatch, tmp_path):
    repo, profile, _ = project
    git(repo, "branch", "orq/integra-t-001")
    _failing(monkeypatch, "rev-parse")
    said = integrate.drop(repo, profile.state_dir, tmp_path / "T-001-integra", "orq/integra-t-001")
    assert said == "no se pudo comprobar si la rama orq/integra-t-001 se borró"


def test_prune_does_not_say_a_merged_branch_is_gone_without_checking(project, monkeypatch, capsys):
    repo, _, box = project
    git(repo, "branch", "orq/t-001")                    # nothing of its own: merged for merge-base
    _ticket(box, M.DONE)
    _failing(monkeypatch, "rev-parse")
    assert cli.main(["worktree", "prune", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "no se pudo comprobar si la rama orq/t-001 se borró" in out
    assert "borradas su carpeta" not in out and "0 borradas, 1 se quedan" in out


def test_prune_does_not_say_an_explored_attempt_s_branch_is_gone_without_checking(project, monkeypatch, capsys):
    repo, _, box = project
    _branch(repo, "orq/t-001")
    _ticket(box, M.DONE, explored={"rescued": {"branch": "orq/t-001"}})
    _failing(monkeypatch, "rev-parse")
    assert cli.main(["worktree", "prune", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "intento explorado: no se pudo comprobar si la rama orq/t-001 se borró" in out
    assert "borrados el intento" not in out


def test_prune_does_not_take_an_error_for_the_name_of_a_branch(project, monkeypatch):
    repo, _, _ = project
    _failing(monkeypatch, "for-each-ref")
    with pytest.raises(SystemExit, match="no se pudieron listar las ramas de orq .*124"):
        cli.main(["worktree", "prune", "-C", str(repo)])


def _closed_with_folder(repo: Path, box: Mailbox, folder: Path, own_commit: bool) -> None:
    """A DONE ticket with its folder; its branch with work main does not have, or with nothing of its own."""
    if own_commit:
        _branch(repo, "orq/t-001", folder)
    else:
        git(repo, "worktree", "add", "-q", "-b", "orq/t-001", str(folder))
    _ticket(box, M.DONE, worktree=str(folder), base=git(repo, "rev-parse", "main"))


def _later() -> float:
    return time.time() + 30 * 86400         # past ``keep_days``: only the doubt may keep the folder


@pytest.mark.parametrize("own_commit", [False, True])
@pytest.mark.parametrize("cut", [("rev-parse",), ("rev-parse", "--verify", "--quiet", "refs/heads/orq/t-001")])
def test_closed_cleanup_leaves_the_folder_of_a_branch_it_could_not_check_and_says_it_once(
        project, monkeypatch, tmp_path, cut, own_commit):
    repo, profile, box = project
    folder = tmp_path / "T-001"
    _closed_with_folder(repo, box, folder, own_commit)
    _failing(monkeypatch, *cut)
    said = worktrees.clean_closed(profile, box, "T-001", now=_later())
    # with every rev-parse cut not even the repository can be asked about: the folder is what is named
    expected = (f"T-001: limpieza: no se pudo comprobar su carpeta; no se toca ({folder})" if cut == ("rev-parse",)
                else "T-001: limpieza: no se pudo comprobar la rama orq/t-001; no se toca")
    assert said == [expected]
    assert worktrees.clean_closed(profile, box, "T-001", now=_later()) == []
    assert folder.is_dir() and box.get("T-001").worktree == str(folder)
    assert git(repo, "branch", "--list", "orq/t-001") != ""


@pytest.mark.parametrize("cut, own_commit", [
    (("status",), False),
    (("rev-parse", "--verify", "--quiet", "HEAD"), False),
    (("rev-parse", "HEAD"), True),
    (("for-each-ref",), False),                                     # what keeps the folder's HEAD
    (("for-each-ref", "--contains", "orq/t-001"), False),           # what keeps a branch with nothing of its own
    (("rev-list",), True),
    (("merge-tree",), True),
    (("symbolic-ref",), True),
])
def test_closed_cleanup_deletes_nothing_on_a_git_that_could_not_answer(project, monkeypatch, tmp_path, cut, own_commit):
    repo, profile, box = project
    folder = tmp_path / "T-001"
    _closed_with_folder(repo, box, folder, own_commit)
    if cut[0] == "for-each-ref" and len(cut) > 1:       # merge-base and merge-tree do not say yes: it is asked
        real = worktrees.merged_state
        monkeypatch.setattr(worktrees, "merged_state", lambda *a: False if real(*a) else real(*a))
    _failing(monkeypatch, *cut)
    said = worktrees.clean_closed(profile, box, "T-001", now=_later())
    assert len(said) == 1 and "no se pudo comprobar" in said[0] and "no se toca" in said[0]
    assert folder.is_dir() and box.get("T-001").worktree == str(folder)
    assert git(repo, "branch", "--list", "orq/t-001") != ""


@pytest.mark.parametrize("cut", ["merge-tree", "merge-base"])
def test_a_wait_does_not_call_a_branch_left_out_on_a_merge_it_could_not_check(project, monkeypatch, cut):
    repo, profile, box = project
    lines = [f"línea {n}\n" for n in range(20)]

    def commit(*changed: int) -> None:
        text = "".join("cambiada\n" if n in changed else line for n, line in enumerate(lines))
        (repo / "propio.txt").write_text(text, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "cambio")

    commit()
    git(repo, "checkout", "-q", "-b", "orq/t-001")
    commit(1)
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--squash", "orq/t-001")
    git(repo, "commit", "-q", "-m", "entra")
    commit(1, 18)       # the project went on in the same file: only merge-tree can tell the branch is in
    named = _ticket(box, M.DONE)
    despues._merged.clear()
    if cut == "merge-base":                                 # with git cut altogether for the merge
        monkeypatch.setattr(worktrees, "_git", lambda root, *a, **k: (124, "cortado")
                            if a[0] in ("merge-base", "merge-tree") else _REAL_GIT(root, *a, **k))
    else:
        _failing(monkeypatch, cut)
    assert despues.standing(profile, named) == despues.WAITS
    assert despues._merged == {}
    monkeypatch.setattr(worktrees, "_git", _REAL_GIT)
    assert despues.standing(profile, named) == ""
