"""Questions to git that go together in one process: they say the same as one by one, also when something is missing."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from conftest import commit_on, git
from test_lote import _branch, _setup, _waiting

from orq.core import gitops, integrate, lote, reuso, worktrees


@pytest.fixture
def launched(monkeypatch) -> list[tuple[str, ...]]:
    """Every git that ``worktrees`` and ``gitops`` ask for, as it is asked."""
    asked: list[tuple[str, ...]] = []
    sync, later = worktrees._git, gitops.git

    def spy(root, *args, **more):
        asked.append(args)
        return sync(root, *args, **more)

    async def spy_later(root, *args, **more):
        asked.append(args)
        return await later(root, *args, **more)
    monkeypatch.setattr(worktrees, "_git", spy)
    monkeypatch.setattr(gitops, "git", spy_later)
    return asked


# -- several refs at once -----------------------------------------------------------------------------------------

def test_several_names_are_told_together_or_not_at_all(repo):
    head, tree = git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD^{tree}")
    assert worktrees.resolved(repo, "main^{commit}", "HEAD^{tree}") == [head, tree]
    assert worktrees.resolved(repo, "HEAD^{commit}", "--abbrev-ref=loose", "HEAD") == [head, "main"]
    assert worktrees.resolved(repo, "main^{commit}", "refs/heads/no-esta^{commit}") is None


async def test_what_is_checked_out_is_told_as_one_by_one(repo, tmp_path):
    async def one_by_one(root: Path, ref: str):
        return (await gitops.current_branch(root), await gitops.rev_parse(root, ref),
                git(root, "rev-parse", f"{ref}^{{tree}}"))
    commit_on(repo, "otra", {"a.txt": "a\n"}, "otra")
    assert await gitops.checked_out(repo) == await one_by_one(repo, "HEAD")
    assert await gitops.checked_out(repo, "otra") == await one_by_one(repo, "otra")
    assert await gitops.checked_out(repo, "no-esta") is None
    git(repo, "checkout", "-q", "--detach")
    assert (await gitops.checked_out(repo))[0] == await gitops.current_branch(repo) == "HEAD"
    empty = tmp_path / "vacio"
    empty.mkdir()
    git(empty, "init", "-q")
    assert await gitops.checked_out(empty) is None


def test_the_tips_of_the_candidates_when_one_branch_is_gone(repo, monkeypatch):
    tips = {f"orq/t-00{n}": _branch(repo, f"T-00{n}", {f"{n}.txt": "a\n"}) for n in (1, 2, 3)}
    assert lote._tips(repo, list(tips)) == tips
    assert lote._tips(repo, [*tips, "orq/no-esta"]) == {**tips, "orq/no-esta": ""}
    assert lote._tips(repo, []) == {}
    monkeypatch.setattr(lote, "TIPS_AT_ONCE", 2)
    assert lote._tips(repo, list(tips)) == tips


def test_where_the_project_is_on_a_branch_on_none_and_with_one_that_is_not_there(repo):
    hub, _ = _setup(repo)
    head, tree = git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD^{tree}")
    assert lote._target_at(hub.profile) == ("main", head, tree)
    hub.profile.integrate.branch = "no-esta"
    assert lote._target_at(hub.profile) == ("no-esta", "", "")
    assert lote.plan(hub.profile, []).problem == "no existe la rama no-esta"
    hub.profile.integrate.branch = None
    git(repo, "checkout", "-q", "--detach")
    assert lote._target_at(hub.profile)[:2] == ("", "")
    assert "no está en ninguna rama" in lote.plan(hub.profile, []).problem


def test_the_look_before_asking_tells_a_branch_from_a_tag_of_its_name(repo):
    hub, _ = _setup(repo)
    tip = _branch(repo, "T-001", {"a.txt": "a\n"})
    head, tree = git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD^{tree}")
    assert integrate._look(hub.profile, "orq/t-001") == (tip, tip, head, tree, "main")
    git(repo, "tag", "orq/t-001", "HEAD")
    assert integrate._look(hub.profile, "orq/t-001") == (head, tip, head, tree, "main")
    assert integrate._look(hub.profile, "orq/no-esta") is None
    git(repo, "checkout", "-q", "--detach")
    assert integrate._look(hub.profile, "orq/t-001") is None


async def test_the_tree_of_a_repository_without_commits_is_not_known(repo, tmp_path):
    assert await reuso.clean_tree(repo) == (git(repo, "rev-parse", "HEAD^{tree}"), git(repo, "rev-parse", "HEAD"))
    git(tmp_path, "init", "-q", "vacio")
    assert await reuso.clean_tree(tmp_path / "vacio") is None


# -- whether a branch is in ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("broken", [(), ("merge-tree",), ("merge-tree", "merge-base")])
def test_with_the_content_of_the_target_the_answer_is_the_same(repo, monkeypatch, broken):
    old = git(repo, "rev-parse", "HEAD~1")
    git(repo, "branch", "antigua", old)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"})
    _branch(repo, "T-003", {"src/calc.py": "de la rama\n"})
    git(repo, "merge", "-q", "--squash", "orq/t-001")
    (repo / "src" / "calc.py").write_text("del proyecto\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "entra T-001 y algo más")
    real = worktrees._git
    monkeypatch.setattr(worktrees, "_git", lambda root, *a, **k: (128, "fatal: roto") if a[0] in broken
                        else real(root, *a, **k))
    commit, tree = git(repo, "rev-parse", "main"), git(repo, "rev-parse", "main^{tree}")
    for branch, answer in (("antigua", True), ("main", True), ("orq/t-001", True), ("orq/t-002", False),
                           ("orq/t-003", False)):
        told = worktrees.check_merged(repo, branch, commit, tree)
        assert told == worktrees.check_merged(repo, branch, "main")
        assert broken or told == (answer, "")


def test_asking_for_one_that_clashes_makes_the_merge_once_and_names_the_files(repo, monkeypatch):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"src/calc.py": "de la rama\n"})
    _waiting(hub, repo, "T-001", 100)
    (repo / "src" / "calc.py").write_text("del proyecto\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "sigue")
    monkeypatch.setattr(lote, "_merged_tree", lambda *a, **k: pytest.fail("la fusión ya se había ensayado"))
    clashed: dict = {}
    said = integrate.precheck(hub.profile, hub.mailbox.get("T-001"), "", clashed=clashed)
    assert "orq/t-001 choca con main en: src/calc.py" in said and clashed["files"] == ["src/calc.py"]


# -- git's record of the worktrees --------------------------------------------------------------------------------

def test_the_record_is_pruned_when_a_folder_is_gone_and_only_then(repo, tmp_path, launched):
    prune = ("worktree", "prune")
    worktrees.prune_records(repo)
    git(repo, "worktree", "add", "-q", str(tmp_path / "una"), "-b", "una")
    worktrees.prune_records(repo)
    assert prune not in launched
    git(repo, "worktree", "lock", str(tmp_path / "una"))
    shutil.rmtree(tmp_path / "una")
    worktrees.prune_records(repo)                       # git keeps a locked one
    assert prune not in launched
    git(repo, "worktree", "unlock", str(tmp_path / "una"))
    worktrees.prune_records(repo)
    assert prune in launched and "una" not in git(repo, "worktree", "list")


def test_a_record_that_cannot_be_read_is_left_to_git(repo, tmp_path):
    git(repo, "worktree", "add", "-q", str(tmp_path / "una"), "-b", "una")
    record = repo / ".git" / "worktrees" / "una" / "gitdir"
    assert not worktrees._stale_records(repo)
    record.write_text(os.path.relpath(tmp_path / "una" / ".git", record.parent) + "\n", encoding="utf-8")
    assert not worktrees._stale_records(repo)           # written relative to its place (worktree.useRelativePaths)
    record.unlink()
    assert worktrees._stale_records(repo)


def test_dropping_an_integration_that_is_not_there_only_looks(repo, tmp_path, launched):
    assert integrate.drop(repo, tmp_path / "estado", tmp_path / "T-001-integra", "orq/integra-t-001") == ""
    assert [a[:2] for a in launched] == [("worktree", "list"), ("rev-parse", "--verify")]
    git(repo, "branch", "orq/integra-t-001")
    assert integrate.drop(repo, tmp_path / "estado", tmp_path / "T-001-integra", "orq/integra-t-001") == ""
    assert not git(repo, "branch", "--list", "orq/integra-t-001")


async def test_a_branch_said_to_be_new_that_exists_is_not_taken(repo, tmp_path):
    git(repo, "branch", "orq/integra-t-001", "HEAD~1")
    with pytest.raises(gitops.GitError, match="git worktree add"):
        await gitops.add_worktree(repo, tmp_path / "x", "orq/integra-t-001", "HEAD", new=True)
    assert git(repo, "rev-parse", "orq/integra-t-001") == git(repo, "rev-parse", "HEAD~1")


# -- settings and version -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("settings, asked, is_set", [
    ({}, 3, True),                                                          # none of them is there
    ({"extensions.worktreeConfig": "yes"}, 2, True),
    ({"core.longpaths": "true"}, 1, False),                                 # already so for everyone
    ({"core.longpaths": "false"}, 3, True),
    ({"core.bare": "true"}, 1, False),                                      # git says to move it first
    ({"core.worktree": "../proyecto"}, 1, False),
])
async def test_long_paths_are_set_from_one_question(repo, tmp_path, monkeypatch, launched, settings, asked, is_set):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    wt = tmp_path / "T-001"
    git(repo, "worktree", "add", "-q", str(wt), "-b", "orq/t-001")
    for key in ("core.longpaths", "core.bare"):
        git(repo, "config", "--unset", key)
    for key, value in settings.items():
        git(repo, "config", key, value)
    await gitops._long_paths(repo, wt)
    own = repo / ".git" / "worktrees" / "T-001" / "config.worktree"
    assert len(launched) == asked and own.is_file() is is_set
    assert not is_set or "longpaths = true" in own.read_text(encoding="utf-8")


def test_a_yes_or_no_setting_is_read_as_git_does():
    any_scope, local = gitops._settings("global\0core.bare\nfalse\0local\0core.bare\0global\0core.longpaths\nOn\0")
    assert any_scope == {"core.bare": None, "core.longpaths": "On"} and local == {"core.bare": None}
    for value, answer in ((None, True), ("", False), ("true", True), ("YES", True), ("1", True), ("0", False), ("no", False)):
        assert gitops._is_true({"x": value}, "x") is answer
    assert not gitops._is_true({}, "x")


def test_the_version_is_asked_once_and_a_failure_is_not_kept(repo, monkeypatch):
    monkeypatch.setattr(lote, "_versions", {})
    answers = [(127, "no se pudo ejecutar git"), (0, "git version 2.41.0")]
    monkeypatch.setattr(lote, "_git", lambda root, *args: answers.pop(0))
    assert lote.git_version(repo) == (0, 0)
    assert lote.git_version(repo) == lote.git_version(repo) == (2, 41) and not answers
