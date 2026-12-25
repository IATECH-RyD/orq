"""Whether a branch is already integrated has three answers: yes, no, and «git could not say». On the third nothing is
deleted, merged or called pending: it is said, with git's error, and left for the next look."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from conftest import commit_on, git
from test_lote import _branch, _setup, _waiting, _work

from orq import cli
from orq.core import integrate, lote, models as M, worktrees

_REAL_GIT = worktrees._git
SAID = "fatal: no se pudo leer el objeto"


def _broken(monkeypatch, *names: str, about: str = "", code: int = 128) -> None:
    """The git commands called ``names`` (and that mention ``about``) fail: cut at their limit with 124, else with
    ``code`` and git's error. The other commands are real."""
    def fake(root, *args, **kwargs):
        if args[0] in names and (not about or any(about in a for a in args)):
            return code, f"git {args[0]} no acabó en 1 s: orq lo cortó" if code == 124 else SAID
        return _REAL_GIT(root, *args, **kwargs)
    monkeypatch.setattr(worktrees, "_git", fake)


def _heal(monkeypatch) -> None:
    monkeypatch.setattr(worktrees, "_git", _REAL_GIT)


def _refs(repo: Path) -> str:
    return git(repo, "for-each-ref", "--format=%(refname) %(objectname)")


def _squashed(repo: Path, ticket_id: str) -> str:
    """The branch goes into main as a single commit, as an integration leaves it."""
    git(repo, "merge", "-q", "--squash", f"orq/{ticket_id.lower()}")
    git(repo, "commit", "-q", "-m", f"entra {ticket_id}")
    return git(repo, "rev-parse", "HEAD")


# -- the question itself ------------------------------------------------------------------------------------------

def test_the_three_answers_and_the_reason_of_the_doubt(repo, monkeypatch):
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"})
    _squashed(repo, "T-001")
    assert worktrees.check_merged(repo, "orq/t-001", "main") == (True, "")
    assert worktrees.check_merged(repo, "orq/t-002", "main") == (False, "")
    _broken(monkeypatch, "merge-tree", "merge-base")
    assert worktrees.check_merged(repo, "orq/t-002", "main") == (None, f"git merge-base salió con código 128: {SAID}")
    _broken(monkeypatch, "merge-tree", "merge-base", code=124)
    assert worktrees.check_merged(repo, "orq/t-002", "main") == (None, "git merge-base no acabó en 1 s: orq lo cortó")


@pytest.mark.parametrize("version, answer", [("git version 2.55.0", None), ("git version 2.37.1", False)])
def test_a_rehearsal_that_fails_is_a_no_only_with_a_git_that_has_none(repo, monkeypatch, version, answer):
    _branch(repo, "T-001", {"a.txt": "a\n"})

    def fake(root, *args, **kwargs):
        if args[0] == "merge-tree":
            return 128, SAID
        return (0, version) if args[0] == "version" else _REAL_GIT(root, *args, **kwargs)
    monkeypatch.setattr(worktrees, "_git", fake)
    merged, why = worktrees.check_merged(repo, "orq/t-001", "main")
    assert merged is answer and why == ("" if answer is False else f"git merge-tree salió con código 128: {SAID}")


def _no_rehearsal(monkeypatch, version: str) -> None:
    def fake(root, *args, **kwargs):
        if args[0] == "merge-tree":
            return 128, SAID
        return (0, version) if args[0] == "version" else _REAL_GIT(root, *args, **kwargs)
    monkeypatch.setattr(worktrees, "_git", fake)


@pytest.mark.parametrize("version, answer", [("git version 2.55.0", None), ("git version 2.37.1", False)])
@pytest.mark.parametrize("name", ["docs/diseño.md", "camión.txt", "con espacios.txt", " delante.txt", "[a]b.txt",
                                  "a*.txt", ":(top)c.txt"])
def test_without_the_rehearsal_no_name_hides_what_is_not_in(repo, monkeypatch, name, version, answer):
    """The commits are made without a folder: Windows does not take some of these names, its git does if asked."""
    git(repo, "config", "core.protectNTFS", "false")
    _branch(repo, "T-001", {name: "a\n"})
    commit_on(repo, "destino", {name: "a\n", "otro.txt": "el proyecto siguió\n"}, "entra T-001 y algo más")
    _no_rehearsal(monkeypatch, version)
    assert worktrees.check_merged(repo, "orq/t-001", "main")[0] is answer
    assert worktrees.check_merged(repo, "orq/t-001", "destino") == (True, "")


def test_without_the_rehearsal_a_branch_of_many_files_is_looked_at_whole(repo, monkeypatch):
    """Their names do not fit in a command line of Windows (32767 characters)."""
    files = {f"carpeta/{'x' * 60}-{n}.txt": "a\n" for n in range(1000)}
    _branch(repo, "T-001", files)
    commit_on(repo, "destino", files, "todos")
    commit_on(repo, "casi", dict(list(files.items())[:-1]), "todos menos uno")
    _no_rehearsal(monkeypatch, "git version 2.37.1")
    assert worktrees.check_merged(repo, "orq/t-001", "destino") == (True, "")
    assert worktrees.check_merged(repo, "orq/t-001", "casi") == (False, "")


def test_a_file_in_conflict_that_starts_with_a_blank_keeps_its_name(repo):
    for branch, text in (("una", "1\n"), ("otra", "2\n")):
        commit_on(repo, branch, {" delante.txt": text}, branch)
    git(repo, "checkout", "-q", "una")
    subprocess.run(["git", "-C", str(repo), "merge", "-q", "otra"], capture_output=True)
    assert worktrees.unmerged_files(repo) == [" delante.txt"]
    assert [subject for _, subject in worktrees.came_in(repo, "una", "otra", [" delante.txt"])] == ["otra"]


def test_without_the_rehearsal_a_rename_whose_old_name_is_still_there_is_not_in(repo, monkeypatch):
    _branch(repo, "T-000", {"viejo.txt": "una\ndos\ntres\n"})
    _squashed(repo, "T-000")
    git(repo, "checkout", "-q", "-b", "orq/t-001")
    git(repo, "mv", "viejo.txt", "nuevo.txt")
    git(repo, "commit", "-q", "-m", "cambia el nombre")
    git(repo, "checkout", "-q", "main")
    (repo / "nuevo.txt").write_text("una\ndos\ntres\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "solo la mitad")
    _broken(monkeypatch, "merge-tree")
    assert worktrees.check_merged(repo, "orq/t-001", "main")[0] is None


def test_branches_with_no_history_in_common_are_a_no(repo):
    git(repo, "checkout", "-q", "--orphan", "suelta")
    git(repo, "commit", "-q", "--allow-empty", "-m", "otra historia")
    git(repo, "checkout", "-q", "-f", "main")
    assert worktrees.check_merged(repo, "suelta", "main") == (False, "")


def test_the_reason_is_git_s_own_error_cut_short(repo):
    merged, why = worktrees.check_merged(repo, "main", "no-existe-" + "x" * 400)
    assert merged is None and why.startswith("git merge-base salió con código 128: fatal:") and "no-existe" in why
    assert len(why) < worktrees.WHY_LIMIT + 60 and "\n" not in why


def test_a_commit_that_is_gone_is_not_in_the_branch_but_a_failure_is_a_doubt(repo, monkeypatch):
    head = git(repo, "rev-parse", "HEAD")
    assert worktrees.check_ancestor(repo, head, "main") == (True, "")
    assert worktrees.check_ancestor(repo, "1" * 40, "main") == (False, "")
    _broken(monkeypatch, "merge-base")
    assert worktrees.check_ancestor(repo, head, "main") == (None, f"git merge-base salió con código 128: {SAID}")


def test_nothing_in_orq_decides_on_the_answer_that_hides_the_doubt():
    source = Path(worktrees.__file__).parents[1]
    users = [p.name for p in source.rglob("*.py") if re.search(r"\bis_merged\b", p.read_text(encoding="utf-8"))]
    assert users == ["worktrees.py"]            # where it is defined


# -- left_out, and asking for one -----------------------------------------------------------------------------------

def test_left_out_tells_the_three_apart(repo, monkeypatch):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"})
    _squashed(repo, "T-001")
    first, second = _waiting(hub, repo, "T-001", 100), _waiting(hub, repo, "T-002", 200)
    assert integrate.left_out(hub.profile, first) is False and integrate.left_out(hub.profile, second) is True
    _broken(monkeypatch, "merge-tree", "merge-base")
    left, why = integrate.check_left_out(hub.profile, second)
    assert left is None and SAID in why and integrate.left_out(hub.profile, second) is None


def test_left_out_does_not_call_pending_what_went_in_when_it_cannot_look_for_its_commit(repo, monkeypatch):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    ticket = _waiting(hub, repo, "T-001", 100)
    ticket.merged_commit = _squashed(repo, "T-001")
    (repo / "a.txt").write_text("el proyecto siguió\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "sigue")           # merging the branch again would clash
    assert integrate.left_out(hub.profile, ticket) is False
    _broken(monkeypatch, "merge-base")
    assert integrate.check_left_out(hub.profile, ticket) == (None, f"git merge-base salió con código 128: {SAID}")


def test_asking_for_one_that_cannot_be_checked_asks_for_nothing_and_says_why(repo, monkeypatch):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _waiting(hub, repo, "T-001", 100)
    _broken(monkeypatch, "merge-tree", "merge-base")
    with pytest.raises(integrate.Stop, match=f"no se pudo comprobar si lo que trae orq/t-001 ya está en main .*{SAID}"):
        integrate.request(hub.profile, hub.mailbox, "T-001")
    assert not hub.mailbox.get("T-001").merge_requested
    _heal(monkeypatch)
    integrate.request(hub.profile, hub.mailbox, "T-001")
    assert hub.mailbox.get("T-001").merge_requested


def test_the_commands_that_close_say_why_they_could_not_check(repo, monkeypatch, capsys):
    hub, _ = _setup(repo)
    for n in (1, 2, 3):
        _branch(repo, f"T-00{n}", {f"{n}.txt": "a\n"})
        _waiting(hub, repo, f"T-00{n}", 100)
    _broken(monkeypatch, "merge-tree", "merge-base")
    assert cli.main(["ticket", "approve", "T-001", "-C", str(repo)]) == 2
    assert SAID in capsys.readouterr().err and hub.mailbox.get("T-001").state == M.AWAITING_HUMAN
    assert cli.main(["ticket", "close", "T-002", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "no se pudo comprobar si su rama" in out and SAID in out and "con su trabajo sin integrar" not in out
    assert cli.main(["ticket", "cancel", "T-003", "--reason", "alcance", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "No se pudo comprobar su rama" in out and SAID in out


# -- the integration ------------------------------------------------------------------------------------------------

async def test_an_integration_that_cannot_check_the_branch_merges_nothing(repo, monkeypatch):
    hub, scheduler = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _waiting(hub, repo, "T-001", 100)
    integrate.request(hub.profile, hub.mailbox, "T-001")
    before = _refs(repo)
    _broken(monkeypatch, "merge-tree", "merge-base")
    await _work(scheduler)
    ticket = hub.mailbox.get("T-001")
    assert ticket.state == M.AWAITING_HUMAN and ticket.merged_commit is None and _refs(repo) == before
    note = ticket.history[-1].note
    assert note.startswith("no se integró: no se pudo comprobar si lo que trae orq/t-001 ya está en main") and SAID in note
    _heal(monkeypatch)
    integrate.request(hub.profile, hub.mailbox, "T-001")
    await _work(scheduler)
    assert hub.mailbox.get("T-001").state == M.DONE and (repo / "a.txt").is_file()


@pytest.mark.parametrize("names, about, said", [
    (("merge-base",), "", "no se integró: no se pudo comprobar si {commit}, con el que se integró antes, sigue en main"),
    (("merge-tree", "merge-base"), "{tip}", "integrado en main como {commit}, pero no se pudo comprobar si orq/t-001 trae"),
])
async def test_repeating_an_integration_it_cannot_check_forgets_and_merges_nothing(repo, monkeypatch, names, about, said):
    hub, scheduler = _setup(repo)
    tip = _branch(repo, "T-001", {"a.txt": "a\n"})
    ticket = _waiting(hub, repo, "T-001", 100)
    ticket.merged_commit = merged = _squashed(repo, "T-001")
    hub.mailbox.save(ticket)
    integrate.request(hub.profile, hub.mailbox, "T-001")
    before = _refs(repo)
    _broken(monkeypatch, *names, about=about.format(tip=tip))
    await _work(scheduler)
    now = hub.mailbox.get("T-001")
    assert now.state == M.AWAITING_HUMAN and now.merged_commit == merged and _refs(repo) == before
    assert now.history[-1].note.startswith(said.format(commit=merged[:7])) and SAID in now.history[-1].note


async def test_an_integration_does_not_say_there_is_no_branch_when_git_failed(repo, monkeypatch):
    from orq.core import gitops

    hub, scheduler = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _waiting(hub, repo, "T-001", 100)
    integrate.request(hub.profile, hub.mailbox, "T-001")
    real = gitops.rev_parse

    async def failing(root, ref):
        return None if ref == "orq/t-001" else await real(root, ref)
    monkeypatch.setattr(gitops, "rev_parse", failing)
    _broken(monkeypatch, "rev-parse", about="orq/t-001")
    await _work(scheduler)
    note = hub.mailbox.get("T-001").history[-1].note
    assert "no se pudo comprobar la rama orq/t-001" in note and SAID in note and "no existe" not in note


def test_the_cleanup_after_integrating_keeps_what_it_could_not_check(repo, monkeypatch, tmp_path):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    ticket = _waiting(hub, repo, "T-001", 100)
    folder = tmp_path / "T-001"
    git(repo, "worktree", "add", "-q", str(folder), "orq/t-001")
    ticket.worktree = str(folder)
    hub.mailbox.save(ticket)
    _squashed(repo, "T-001")
    _broken(monkeypatch, "merge-tree", "merge-base")
    args = (repo, hub.profile.state_dir, hub.mailbox, "T-001", "orq/t-001", "main")
    kept = integrate._cleanup(*args)
    assert kept.startswith("no se pudo comprobar si la rama orq/t-001 ya está en main") and SAID in kept
    assert folder.is_dir() and git(repo, "branch", "--list", "orq/t-001")
    _heal(monkeypatch)
    assert integrate._cleanup(*args) == "" and not folder.exists() and not git(repo, "branch", "--list", "orq/t-001")


# -- «Integrar todos» -------------------------------------------------------------------------------------------------

def test_the_plan_tells_the_three_apart_and_leaves_the_doubtful_out_with_what_is_built_on_it(repo, monkeypatch, capsys):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"})
    _branch(repo, "T-003", {"c.txt": "c\n"})
    _branch(repo, "T-004", {"d.txt": "d\n"}, base="orq/t-002")
    for n in (1, 2, 3, 4):
        _waiting(hub, repo, f"T-00{n}", 100 * n)
    _squashed(repo, "T-001")
    _broken(monkeypatch, "merge-tree", "merge-base", about="orq/t-002")
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert not plan.problem and plan.ids() == ["T-001", "T-003"]
    why = {p.id: p.reason for p in plan.places}
    assert "lo que trae ya está en main" in why["T-001"] and "ya está" not in why["T-003"]
    left = {item.id: item for item in plan.left}
    assert set(left) == {"T-002", "T-004"} and left["T-002"].unsure
    assert left["T-002"].reason.startswith("no se pudo comprobar su rama orq/t-002") and SAID in left["T-002"].reason
    assert "hecha sobre T-002 (no se pudo comprobar)" in left["T-004"].reason
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0
    assert "T-002 «trabajo T-002»: no se pudo comprobar su rama" in capsys.readouterr().out
    assert [t.id for t in hub.mailbox.list() if t.merge_requested] == ["T-001", "T-003"]
    _heal(monkeypatch)
    assert "T-002" in lote.plan(hub.profile, hub.mailbox.list()).ids()


def test_the_plan_names_a_ticket_whose_branch_git_could_not_look_up(repo, monkeypatch):
    hub, _ = _setup(repo)
    for n in (1, 2):
        _branch(repo, f"T-00{n}", {f"{n}.txt": "a\n"})
        _waiting(hub, repo, f"T-00{n}", 100 * n)
    git(repo, "branch", "-m", "orq/t-002", "otra")          # one that is really gone is not named, as before
    real = lote._git
    monkeypatch.setattr(lote, "_git", lambda root, *a, **k: (128, "") if "refs/heads/orq/t-001^{commit}" in a
                        else real(root, *a, **k))
    _broken(monkeypatch, "rev-parse", about="orq/t-001")
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.ids() == [] and [item.id for item in plan.left] == ["T-001"]
    assert "no se pudo comprobar su rama orq/t-001" in plan.left[0].reason and SAID in plan.left[0].reason


# -- orq worktree prune -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("dry", [[], ["--dry-run"]])
def test_prune_tells_the_three_apart_and_touches_nothing_it_could_not_check(repo, monkeypatch, capsys, tmp_path, dry):
    hub, _ = _setup(repo)
    for n in (1, 2, 3):
        _branch(repo, f"T-00{n}", {f"{n}.txt": "a\n"})
        ticket = _waiting(hub, repo, f"T-00{n}", 100)       # closed long ago: only the doubt may keep the folder
        folder = hub.profile.state_dir / "worktrees" / ticket.id
        git(repo, "worktree", "add", "-q", str(folder), f"orq/t-00{n}")
        ticket.state, ticket.worktree = M.DONE, str(folder)
        ticket.history.append(M.HistoryItem(state=M.DONE, ts=200, note="cerrado"))
        hub.mailbox.save(ticket)
    _squashed(repo, "T-001")
    _squashed(repo, "T-003")
    _broken(monkeypatch, "merge-tree", "merge-base", about="orq/t-003")
    assert cli.main(["worktree", "prune", *dry, "-C", str(repo)]) == 0
    lines = capsys.readouterr().out.splitlines()
    said = {i: next(x for x in lines if x.startswith(f"  {i}:")) for i in ("T-001", "T-002", "T-003")}
    assert "ya está en main; " in said["T-001"] and "tiene trabajo que no está en main" in said["T-002"]
    assert "no se pudo comprobar si orq/t-003 ya está en main" in said["T-003"] and SAID in said["T-003"]
    assert "no se toca" in said["T-003"] and "tiene trabajo" not in said["T-003"]
    assert lines[-1] == f"1 {'se borrarían' if dry else 'borradas'}, 2 se quedan."
    assert (hub.profile.state_dir / "worktrees" / "T-003").is_dir() and git(repo, "branch", "--list", "orq/t-003")
    assert hub.mailbox.get("T-003").worktree
    assert bool(git(repo, "branch", "--list", "orq/t-001")) is bool(dry)
    if not dry:
        _heal(monkeypatch)
        assert cli.main(["worktree", "prune", "-C", str(repo)]) == 0
        assert not git(repo, "branch", "--list", "orq/t-003")
