"""tests/git_repetido.py keeps an answer of git only while what git reads to give it is the same."""

import asyncio
import functools
import inspect
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import git_repetido
from conftest import commit_on, git


@pytest.fixture
def asked(monkeypatch, request):
    """A memory of its own, empty, and the list of what really reached git."""
    if request.config.getoption("--git-sin-memoria") or request.config.getoption("--git-comprobar"):
        pytest.skip("la batería corre sin memoria de git")
    from orq.core import gitops, worktrees

    launched: list[list[str]] = []
    run, capture = subprocess.run, gitops.run_capture
    real_run, real_capture, real_git = run.__self__.real_run, capture.__self__.real_capture, worktrees._git.__self__.real_git

    def counted(argv, **kwargs):
        launched.append(list(argv))
        return real_run(argv, **kwargs)

    @functools.wraps(real_capture)
    async def counted_capture(argv, **kwargs):
        launched.append(list(argv))
        return await real_capture(argv, **kwargs)

    @functools.wraps(real_git)
    def counted_git(root, *args, **kwargs):
        launched.append(["git", *args])
        return real_git(root, *args, **kwargs)
    memory = git_repetido.Memory(counted, counted_capture, counted_git, {})
    monkeypatch.setattr(subprocess, "run", memory.run)
    monkeypatch.setattr(gitops, "run_capture", memory.run_capture)
    monkeypatch.setattr(worktrees, "_git", memory.git)
    return launched


def ask(folder, *args) -> tuple[int, str]:
    done = subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True, encoding="utf-8")
    return done.returncode, done.stdout.strip()


def test_the_same_question_is_asked_once_and_again_after_any_commit(repo, asked):
    first = ask(repo, "rev-parse", "--verify", "--quiet", "main^{commit}")
    assert ask(repo, "rev-parse", "--verify", "--quiet", "main^{commit}") == first and len(asked) == 1
    git(repo, "commit", "-q", "--allow-empty", "-m", "otro")
    asked.clear()
    second = ask(repo, "rev-parse", "--verify", "--quiet", "main^{commit}")
    assert second != first and len(asked) == 1


def test_a_branch_that_comes_goes_or_moves_and_another_checkout_are_seen(repo, asked):
    one = git(repo, "rev-parse", "HEAD~1")
    look = lambda: (ask(repo, "rev-parse", "--verify", "--quiet", "orq/t-001"), ask(repo, "rev-parse", "--abbrev-ref", "HEAD"),  # noqa: E731
                    ask(repo, "symbolic-ref", "--quiet", "--short", "HEAD"), ask(repo, "log", "--format=%H", "-1"))
    assert look()[0] == (1, "")
    git(repo, "branch", "orq/t-001")
    head = git(repo, "rev-parse", "HEAD")
    assert look() == ((0, head), (0, "main"), (0, "main"), (0, head))
    git(repo, "branch", "-f", "orq/t-001", one)
    git(repo, "checkout", "-q", "orq/t-001")
    assert look() == ((0, one), (0, "orq/t-001"), (0, "orq/t-001"), (0, one))
    git(repo, "pack-refs", "--all")
    git(repo, "checkout", "-q", "--detach")
    assert look() == ((0, one), (0, "HEAD"), (1, ""), (0, one))
    git(repo, "branch", "-D", "orq/t-001")
    assert look()[0] == (1, "")


#: one or more of each command that is kept
KEPT = [["version"], ["rev-parse", "HEAD"], ["rev-parse", "--verify", "--quiet", "orq/t-001^{commit}"],
        ["rev-parse", "main^{tree}"], ["rev-parse", "--abbrev-ref", "HEAD"], ["rev-parse", "--is-inside-work-tree"],
        ["rev-parse", "--git-common-dir"], ["rev-parse", "--show-toplevel"], ["symbolic-ref", "--quiet", "--short", "HEAD"],
        ["config", "--type=bool", "--get", "core.longpaths"], ["config", "--local", "--get", "prueba.valor"],
        ["check-ignore", "-q", "salida/x"], ["merge-base", "main", "orq/t-001"],
        ["merge-base", "--is-ancestor", "orq/t-001", "main"], ["log", "--reverse", "--format=%H %s"],
        ["log", "--format=%B", "orq/t-001..main"], ["rev-list", "--count", "main"], ["rev-list", "HEAD", "^orq/t-001"],
        ["diff", "--name-only", "orq/t-001..HEAD"], ["diff", "--name-only", "main...orq/t-001"]]
#: and what looks at the files of the folder or the index, which never is
NEVER = [["status", "--porcelain"], ["diff", "--name-only"], ["diff", "--name-only", "HEAD"], ["ls-files", "-s"],
         ["worktree", "list", "--porcelain"], ["for-each-ref"]]


def _write(repo, name, text):
    (repo / name).parent.mkdir(exist_ok=True)
    (repo / name).write_text(text, encoding="utf-8")


CHANGES = {
    "un commit nuevo": lambda r: (_write(r, "a.txt", "a"), git(r, "add", "-A"), git(r, "commit", "-q", "-m", "nuevo")),
    "un commit enmendado": lambda r: git(r, "commit", "-q", "--amend", "-m", "otro mensaje"),
    "una rama movida": lambda r: git(r, "branch", "-f", "orq/t-001", "main"),
    "una rama borrada": lambda r: git(r, "branch", "-D", "orq/t-001"),
    "refs empaquetadas y movidas": lambda r: (git(r, "pack-refs", "--all"), git(r, "update-ref", "refs/heads/orq/t-001", "main")),
    "otra rama en la carpeta": lambda r: git(r, "checkout", "-q", "orq/t-001"),
    "HEAD suelto": lambda r: git(r, "checkout", "-q", "--detach", "HEAD~1"),
    "un reset": lambda r: git(r, "reset", "-q", "--hard", "HEAD~1"),
    "una fusión": lambda r: (git(r, "checkout", "-q", "orq/t-001"), git(r, "merge", "-q", "--no-ff", "-m", "fusión", "main")),
    "un archivo modificado": lambda r: _write(r, "src/calc.py", "otra cosa\n"),
    "un archivo sin seguir": lambda r: _write(r, "salida/x", "x"),
    "un archivo preparado": lambda r: (_write(r, "salida/x", "x"), git(r, "add", "-A")),
    "un .gitignore": lambda r: _write(r, ".gitignore", "salida/\n"),
    "un ajuste": lambda r: (git(r, "config", "prueba.valor", "2"), git(r, "config", "core.longpaths", "false")),
    "un ajuste traído de otro archivo": lambda r: (_write(r, "mas.cfg", "[prueba]\n\tvalor = 9\n"),
                                                   git(r, "config", "include.path", str(r / "mas.cfg"))),
    "un worktree": lambda r: git(r, "worktree", "add", "-q", str(r.parent / "wt"), "orq/t-001"),
    "un commit reemplazado": lambda r: git(r, "replace", "main", "orq/t-001"),
}


@pytest.mark.parametrize("change", CHANGES)
def test_after_any_real_change_no_answer_is_an_old_one(repo, change, asked):
    """Everything that is kept is asked twice, something changes, and all of it says what git says without memory."""
    real = subprocess.run.__self__.real_run

    def fresh(args):
        done = real(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8")
        return done.returncode, done.stdout.strip()
    git(repo, "branch", "orq/t-001", "HEAD~1")
    git(repo, "config", "prueba.valor", "1")
    for args in KEPT + NEVER:
        ask(repo, *args)
    asked.clear()
    for args in KEPT + NEVER:
        ask(repo, *args)
    assert [a[1:] for a in asked] == NEVER                 # the rest was already kept: this is not a test of nothing
    CHANGES[change](repo)
    for args in KEPT + NEVER:
        assert ask(repo, *args) == fresh(args), args
        assert ask(repo, *args) == fresh(args), args       # and what it keeps now is right too


def test_a_bare_repository_inside_another_is_not_taken_for_it(repo, asked):
    bare = repo / "remoto.git"
    git(repo, "init", "-q", "--bare", "-b", "main", str(bare))
    git(repo, "push", "-q", str(bare), "main~1:refs/heads/main")
    before = ask(bare, "rev-parse", "main")
    git(repo, "push", "-q", str(bare), "main")
    assert ask(bare, "rev-parse", "main") != before and git_repetido.commit_of(bare, "main") is None


def test_a_ref_written_by_hand_within_the_same_instant_is_seen(repo, asked):
    head, one = git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD~1")
    for sha in (one, head, one):
        (repo / ".git" / "refs" / "heads" / "main").write_text(sha + "\n", encoding="utf-8")
        assert ask(repo, "rev-parse", "main") == (0, sha)


def test_a_setting_that_changes_is_asked_again(repo, asked):
    want = lambda: ask(repo, "config", "--type=bool", "--get", "core.longpaths")  # noqa: E731
    before = want()
    git(repo, "config", "core.longpaths", "false" if before[1] == "true" else "true")
    assert want() == (0, "false" if before[1] == "true" else "true")


def test_a_copy_shares_the_answers_but_not_the_paths_nor_the_commits_it_lacks(repo, tmp_path, asked):
    other = tmp_path / "copia"
    shutil.copytree(repo, other)
    assert ask(repo, "rev-parse", "HEAD") == ask(other, "rev-parse", "HEAD") and len(asked) == 1
    assert ask(repo, "rev-parse", "--show-toplevel") != ask(other, "rev-parse", "--show-toplevel")
    git(repo, "commit", "-q", "--allow-empty", "-m", "solo aquí")
    sha = git(repo, "rev-parse", "HEAD")
    assert ask(repo, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}") == (0, sha)
    assert ask(other, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")[0] == 1


def test_a_worktree_answers_for_itself(repo, tmp_path, asked):
    tree = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", str(tree), "-b", "orq/t-001")
    assert ask(repo, "rev-parse", "--abbrev-ref", "HEAD") == (0, "main")
    assert ask(tree, "rev-parse", "--abbrev-ref", "HEAD") == (0, "orq/t-001")
    assert ask(repo, "rev-parse", "--git-common-dir") == (0, ".git")
    assert ask(tree, "rev-parse", "--git-common-dir")[1].endswith("/.git")


@pytest.mark.parametrize("change", [
    lambda repo: (repo / ".gitignore").write_text("salida/\n", encoding="utf-8"),
    lambda repo: (repo / ".git" / "info" / "exclude").write_text("salida/\n", encoding="utf-8"),
    lambda repo: ((repo / "salida").mkdir(), (repo / "salida" / ".gitignore").write_text("*\n", encoding="utf-8")),
])
def test_whether_a_path_is_ignored_is_asked_again_when_a_list_changes(repo, asked, change):
    look = lambda: ask(repo, "check-ignore", "-q", "salida/x")[0]  # noqa: E731
    assert (look(), look()) == (1, 1) and len(asked) == 1
    change(repo)
    assert look() == 0
    if (repo / "salida").is_dir():
        return
    (repo / "salida").mkdir()
    (repo / "salida" / "x").write_text("x", encoding="utf-8")
    git(repo, "add", "-f", "salida/x")
    assert look() == 1                                     # what git follows is not ignored


def test_the_commit_read_from_the_file_is_the_one_git_says(repo, tmp_path):
    git(repo, "tag", "-a", "v1", "-m", "una", "HEAD~1")
    git(repo, "worktree", "add", "-q", str(tmp_path / "wt"), "-b", "orq/t-001", "HEAD~1")
    for folder in (repo, tmp_path / "wt"):
        for name in ("HEAD", "main", "orq/t-001", "refs/heads/main", "v1"):
            assert git_repetido.commit_of(folder, name) == git(folder, "rev-parse", "--verify", "--quiet", name), name
    git(repo, "pack-refs", "--all")
    for name in ("main", "HEAD~1", "nada", "main..v1", "--all"):
        assert git_repetido.commit_of(repo, name) is None


def test_a_branch_made_without_checking_it_out_is_like_one_made_by_hand(repo):
    files = {"src/calc.py": "x = 1\n", "nuevo/ñ.txt": "día\n"}
    commit_on(repo, "a", files, "trabajo")
    assert git(repo, "status", "--porcelain") == "" and git(repo, "symbolic-ref", "--short", "HEAD") == "main"
    git(repo, "checkout", "-q", "-b", "b")
    for path, text in files.items():
        (repo / path).parent.mkdir(exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8", newline="\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "trabajo")
    told = [git(repo, "log", "-1", "--format=%T %P %an %ae %cn %ce %B", name) for name in ("a", "b")]
    assert told[0] == told[1]


def test_orq_s_own_git_goes_through_it(repo, asked):
    from orq.core import gitops, worktrees

    assert asyncio.run(gitops.rev_parse(repo, "main")) == asyncio.run(gitops.rev_parse(repo, "main"))
    assert len(asked) == 1
    ask_name = ("symbolic-ref", "--quiet", "--short", "HEAD")
    assert worktrees._git(repo, *ask_name) == worktrees._git(repo, *ask_name) == (0, "main") and len(asked) == 2


def _stands_in_for(mine, real) -> list[str]:
    """What the stand-in ``mine`` would not take, or would take otherwise, of what ``real`` takes; empty if nothing."""
    ours, theirs = inspect.signature(mine).parameters, inspect.signature(real).parameters
    named = lambda ps: [p for p in ps.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]  # noqa: E731
    wrong = []
    if [(p.name, p.default) for p in named(ours)] != [(p.name, p.default) for p in named(theirs)]:
        wrong.append(f"por posición: {named(ours)} y la real {named(theirs)}")
    kinds, any_option = {p.kind for p in ours.values()}, any(p.kind is p.VAR_KEYWORD for p in ours.values())
    for p in theirs.values():
        if p.kind is p.VAR_POSITIONAL and p.kind not in kinds:
            wrong.append(f"*{p.name}")
        elif p.kind is p.VAR_KEYWORD and not any_option:
            wrong.append(f"**{p.name}")
        elif p.kind is p.KEYWORD_ONLY and (ours[p.name].default != p.default if p.name in ours else not any_option):
            wrong.append(str(p))
    return wrong + [f"{p.name}, que la real no tiene" for p in ours.values()
                    if p.kind is p.KEYWORD_ONLY and p.name not in theirs]


def test_the_stand_ins_take_what_the_real_functions_of_orq_take(git_once):
    from orq.adapters import process
    from orq.core import gitops, worktrees

    if git_once is None:
        pytest.skip("la batería corre sin memoria de git")
    real_git = git_once.real_git
    assert real_git.__module__ == "orq.core.worktrees"     # the real one, not another stand-in
    assert _stands_in_for(worktrees._git, real_git) == []
    assert _stands_in_for(gitops.run_capture, process.run_capture) == []


def test_a_stand_in_that_falls_behind_is_told():
    def real(root, *args, timeout=None, errors=False): ...
    def before(root, *args, timeout=None): ...
    def other_default(root, *args, timeout=5, errors=False): ...
    def without_place(*args, **kwargs): ...
    def open_to_all(root, *args, **kwargs): ...

    assert _stands_in_for(before, real) == ["errors=False"]
    assert _stands_in_for(other_default, real) == ["timeout=None"]
    assert _stands_in_for(without_place, real) and _stands_in_for(open_to_all, real) == []


def test_an_option_reaches_the_real_function_and_has_answers_of_its_own(repo):
    """Also one this memory has never heard of: what it changes is not known here, so no answer is shared."""
    calls = []

    def real_git(root, *args, **kwargs):
        calls.append(kwargs)
        return 0, f"con {kwargs}"

    async def real_capture(argv, cwd=None, timeout=60, env=None, **more):
        calls.append(more)
        return 0, f"con {more}", ""
    memory = git_repetido.Memory(subprocess.run, real_capture, real_git, {})
    options = [{"errors": True}, {}, {"errors": False}, {"nueva": "x"}, {"errors": True, "nueva": "x"}]
    for launch in (lambda o: memory.git(repo, "rev-parse", "HEAD", **o),
                   lambda o: asyncio.run(memory.run_capture(["git", "rev-parse", "HEAD~1"], cwd=repo, **o))):
        calls.clear()
        for _ in (1, 2):
            assert [launch(o)[1] for o in options] == [f"con {o}" for o in options]
        assert calls == options                            # each once: the second time was kept


def test_with_each_option_of_orq_s_git_the_answer_is_the_real_one(repo, asked):
    """A yes, a no and a failure (which with ``errors`` says why), with each option that is a yes or no turned over."""
    from orq.core import worktrees

    real = inspect.unwrap(worktrees._git.__self__.real_git)
    turned = [{p.name: not p.default} for p in inspect.signature(real).parameters.values() if isinstance(p.default, bool)]
    for args in (["rev-parse", "main"], ["rev-parse", "--verify", "--quiet", "nada"], ["rev-parse", "--verify", "nada"]):
        for options in [{}, *turned, {}]:
            told = [worktrees._git(repo, *args, **options) for _ in (1, 2)]
            assert told == [real(repo, *args, **options)] * 2, (args, options)


def test_a_commit_is_the_same_by_any_of_its_names_but_a_name_is_not(repo, asked):
    git(repo, "branch", "orq/t-001", "HEAD~1")
    one = git(repo, "rev-parse", "orq/t-001")
    asked.clear()
    walks = [ask(repo, "log", "--format=%H", f"{a}..{b}") for a in ("orq/t-001", one) for b in ("main", "HEAD", "")]
    assert len(set(walks)) == 1 and walks[0][1] and len(asked) == 1
    assert ask(repo, "log", "--format=%H", "main..orq/t-001") == (0, "")
    names = [ask(repo, "rev-parse", "--abbrev-ref", name)[1] for name in ("main", "HEAD", "orq/t-001")]
    assert names == ["main", "main", "orq/t-001"]


def test_every_way_of_launching_it_gets_the_answer_as_it_reads_it(repo, asked):
    from orq.core import gitops, worktrees

    git(repo, "commit", "-q", "--allow-empty", "-m", "añadir")
    for args in (["log", "-1", "--format=%B"], ["log", "--format=%H%n", "main"]):
        kept = [(asyncio.run(gitops.git(repo, *args)), worktrees._git(repo, *args), ask(repo, *args)) for _ in (1, 2)]
        real = asyncio.run(gitops.run_capture.__self__.real_capture(["git", *args], cwd=repo))
        assert kept[0] == kept[1] == (real, (real[0], real[1].strip()), (real[0], real[1].strip()))


def test_a_setting_that_changes_how_commits_are_told_is_seen(repo, asked):
    git(repo, "commit", "-q", "--allow-empty", "-m", "x")
    (repo / "ñ.txt").write_text("x", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "x")
    look = lambda: ask(repo, "diff", "--name-only", "HEAD~1..HEAD")[1]  # noqa: E731
    git(repo, "config", "core.quotePath", "true")
    assert look() == '"\\303\\261.txt"'
    git(repo, "config", "core.quotePath", "false")
    assert look() == "ñ.txt"


def test_a_name_that_is_a_branch_and_a_tag_is_asked_to_git(repo, asked):
    git(repo, "branch", "dos")
    git(repo, "tag", "dos", "HEAD~1")
    assert git_repetido.commit_of(repo, "dos") is None
    assert ask(repo, "rev-parse", "dos") == ask(repo, "rev-parse", "refs/tags/dos")


@pytest.mark.parametrize("args", [
    ["status", "--porcelain"], ["add", "-A"], ["commit", "-q", "-m", "x"], ["diff", "--name-only"], ["diff", "--name-only", "HEAD"],
    ["diff", "main..x"], ["merge-tree", "--write-tree", "main", "x"], ["worktree", "list"], ["worktree", "prune"],
    ["branch", "-D", "x"], ["symbolic-ref", "HEAD", "refs/heads/x"], ["config", "core.longpaths", "true"],
    ["check-ignore", "x"], ["check-ignore", "-q", "../x"], ["log", "-g"], ["log", "--all"], ["log", "--format=%ar"], ["log", "--format=%h"],
    ["log", "--since=ayer"], ["log", "-p"], ["rev-parse", "main@{1}"], ["rev-parse", ":a.txt"], ["-c", "a.b=c", "log"], [],
])
def test_what_writes_or_looks_at_the_files_the_index_or_the_clock_is_never_kept(args):
    assert not git_repetido._repeatable(args)


@pytest.mark.skipif(sys.platform != "win32", reason="el lanzador es de Git para Windows")
def test_the_git_of_the_tests_is_not_its_launcher_and_still_runs_hooks(repo):
    if (Path(shutil.which("git")).parents[1] / "mingw64" / "bin" / "git.exe").is_file():
        assert Path(shutil.which("git")).parent.name.lower() != "cmd"
    hook = repo / ".git" / "hooks" / "commit-msg"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho no >&2\nexit 1\n", encoding="utf-8", newline="\n")
    done = subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "x"], cwd=repo, capture_output=True, text=True)
    assert done.returncode == 1 and "no" in done.stderr


@pytest.mark.parametrize("option", ["--abbrev-ref", "--abbrev-ref=loose"])
def test_a_commit_and_the_name_of_the_branch_asked_together_are_both_looked_at(repo, asked, option):
    question = ("rev-parse", "HEAD^{commit}", option, "HEAD")
    first = ask(repo, *question)
    assert ask(repo, *question) == first and len(asked) == 1
    git(repo, "commit", "-q", "--allow-empty", "-m", "otro")            # the same name, another commit
    second = ask(repo, *question)
    assert second == (0, git(repo, "rev-parse", "HEAD") + "\nmain") != first
    git(repo, "checkout", "-q", "-b", "otra")                           # the same commit, another name
    assert ask(repo, *question) == (0, second[1].replace("main", "otra"))
