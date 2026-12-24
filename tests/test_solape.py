"""``orq ticket new`` says when the new ticket touches the same files as an open one (core/solape.py)."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import git

from orq import cli
from orq.config import load_profile
from orq.core import lote, models as M, solape
from orq.core.mailbox import Mailbox


def _box(repo: Path) -> Mailbox:
    return Mailbox(load_profile(repo).state_dir / "mailbox")


def _new(repo: Path, capsys, *args: str, kind: str = "implement", title: str = "un cambio") -> str:
    """Create a ticket (it always has to be created) and return what was said on stderr."""
    extra = ["--sin-revision"] if kind in ("implement", "spike") else []
    before = len(_box(repo).list())
    assert cli.main(["ticket", "new", "--kind", kind, "--title", title, "--agent", "claude:opus", "--by", "humano",
                     "--no-explorar", *extra, *args, "-C", str(repo)]) == 0
    assert len(_box(repo).list()) == before + 1
    return capsys.readouterr().err


def _branch(repo: Path, name: str, *files: str) -> None:
    """A branch with a commit that writes those files; the project folder goes back to main."""
    git(repo, "checkout", "-q", "-b", name)
    for file in files:
        (repo / file).parent.mkdir(parents=True, exist_ok=True)
        (repo / file).write_text(f"# {name}\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", name)
    git(repo, "checkout", "-q", "main")


def test_warns_of_a_file_both_name_and_suggests_to_go_after(repo, capsys):
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", "src/calc.py", "--allow", "src/nuevo.py",
                                       title="el primero")
    said = _new(repo, capsys, "--allow", "src/nuevo.py", "--allow", "src/calc.py")
    assert "T-002 toca lo mismo que T-001 «el primero» (en cola): src/calc.py, src/nuevo.py." in said
    assert "--despues-de T-001" in said and "orq ticket despues T-002 --de T-001" in said
    assert _box(repo).get("T-002").after == []                      # only said: nothing is changed


#: an --allow next to a --context of src/calc.py, and whether that file counts: not covered, covered, no --allow
CONTEXT_CASES = [(["--allow", "src/otro.py"], False), (["--allow", "src/**"], True), ([], True)]


@pytest.mark.parametrize("allow, counts", CONTEXT_CASES)
def test_the_context_of_the_new_ticket_counts_only_if_it_may_write_it(repo, capsys, allow, counts):
    _new(repo, capsys, "--allow", "src/calc.py")
    said = _new(repo, capsys, *allow, "--context", "src/calc.py")
    assert ("que T-001 " in said) is counts


@pytest.mark.parametrize("allow, counts", CONTEXT_CASES)
def test_the_context_of_an_open_ticket_counts_only_if_it_may_write_it(repo, capsys, allow, counts):
    _new(repo, capsys, *allow, "--context", "src/calc.py")
    said = _new(repo, capsys, "--allow", "src/calc.py")
    assert ("que T-001 " in said) is counts


def test_what_a_branch_changed_counts_even_outside_its_allow_but_not_for_who_only_reads_it(repo, capsys):
    _new(repo, capsys, "--allow", "docs/**", "--context", "src/calc.py")
    _branch(repo, "orq/t-001", "src/calc.py")
    assert "src/calc.py (ya cambiado en su rama)" in _new(repo, capsys, "--allow", "src/calc.py")
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", "src/otro.py", "--context", "src/calc.py")


def test_names_every_ticket_it_clashes_with(repo, capsys):
    _new(repo, capsys, "--allow", "src/calc.py")
    _new(repo, capsys, "--allow", "src/otro.py")
    said = _new(repo, capsys, "--allow", "src/calc.py", "--allow", "src/otro.py")
    assert "que T-001 " in said and "que T-002 " in said
    assert "orq ticket despues T-003 --de T-001 --de T-002" in said


def test_silent_for_other_files_and_with_the_wait_already_there(repo, capsys):
    _new(repo, capsys, "--allow", "src/calc.py")
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", "src/otro.py")
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", "src/calc.py", "--despues-de", "T-001")
    # T-004 waits for T-003, which has not started and waits for T-001: both are already behind
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", "src/calc.py", "--despues-de", "t-003")
    # waiting for one says nothing about the others
    said = _new(repo, capsys, "--allow", "src/calc.py", "--despues-de", "T-001")
    assert "que T-003 " in said and "que T-004 " in said and "que T-001 " not in said


@pytest.mark.parametrize("wide", ["tests/**", "src/**", "docs/**", "src", "src/", "src/*.py", "**/*.py"])
def test_wide_patterns_and_folders_do_not_warn_on_their_own(repo, capsys, wide):
    _new(repo, capsys, "--allow", wide)
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", wide)
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", "src/calc.py", "--allow", "tests/test_x.py")


def test_warns_of_what_the_other_branch_already_changed(repo, capsys):
    _new(repo, capsys, "--allow", "src/**", "--allow", "tests/**")
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", "src/calc.py", "--id", "T-010")
    _box(repo).transition("T-010", M.CANCELLED)
    _branch(repo, "orq/t-001", "src/calc.py", "tests/test_x.py")
    said = _new(repo, capsys, "--allow", "src/calc.py")
    assert "que T-001 " in said and "src/calc.py (ya cambiado en su rama)." in said
    # a wide pattern of the new one still says nothing, even of what the other changed
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", "tests/**")
    # a file its branch did not touch
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", "src/libre.py")


def test_a_renamed_file_counts_by_its_old_name(repo, capsys):
    _new(repo, capsys, "--allow", "src/**")
    git(repo, "checkout", "-q", "-b", "orq/t-001")
    git(repo, "mv", "src/calc.py", "src/cuentas.py")
    git(repo, "commit", "-q", "-m", "renombrar")
    git(repo, "checkout", "-q", "main")
    assert "src/calc.py (ya cambiado en su rama)" in _new(repo, capsys, "--context", "src/calc.py")


def test_what_the_project_branch_changed_since_is_not_the_other_tickets(repo, capsys):
    _new(repo, capsys, "--allow", "src/**")
    _branch(repo, "orq/t-001", "src/suyo.py")
    (repo / "src" / "calc.py").write_text("# main\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "main sigue")
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", "src/calc.py")


def test_closed_and_read_only_tickets_do_not_count(repo, capsys):
    _new(repo, capsys, "--allow", "src/calc.py")
    _box(repo).transition("T-001", M.CANCELLED)
    _new(repo, capsys, "--context", "src/calc.py", "--readonly-ok", kind="research")
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", "src/calc.py")
    assert "toca lo mismo" not in _new(repo, capsys, "--context", "src/calc.py", "--readonly-ok", kind="research")


def test_spike_and_validator_warn_but_not_against_the_ticket_they_test(repo, capsys):
    _new(repo, capsys, "--allow", "src/calc.py")
    assert "que T-001 " in _new(repo, capsys, "--context", "src/calc.py", kind="spike")
    said = _new(repo, capsys, "--context", "src/calc.py", "--for", "T-001", kind="validator")
    assert "que T-002 " in said and "que T-001 " not in said


@pytest.mark.parametrize("broken", [(127, "no se pudo ejecutar git"), OSError("sin git")])
def test_a_failure_looking_at_the_branches_still_creates_and_says_what_is_named(repo, capsys, monkeypatch, broken):
    _new(repo, capsys, "--allow", "src/calc.py")

    def fail(*_args, **_kwargs):
        if isinstance(broken, Exception):
            raise broken
        return broken

    monkeypatch.setattr(lote, "_git", fail)
    said = _new(repo, capsys, "--allow", "src/calc.py")
    assert "que T-001 " in said and "el solape puede estar incompleto" in said


def test_git_is_not_waited_for_beyond_the_budget(repo, capsys, monkeypatch):
    _new(repo, capsys, "--allow", "src/**")
    _branch(repo, "orq/t-001", "src/calc.py")
    monkeypatch.setattr(solape, "BUDGET_S", 0.0)
    monkeypatch.setattr(lote, "_git", lambda *a, **k: pytest.fail("sin tiempo no se llama a git"))
    assert "el solape puede estar incompleto" in _new(repo, capsys, "--allow", "src/calc.py")


def test_any_other_failure_says_nothing_and_creates(repo, capsys, monkeypatch):
    _new(repo, capsys, "--allow", "src/calc.py")

    def boom(*_args):
        raise RuntimeError("roto")

    monkeypatch.setattr(solape, "overlaps", boom)
    assert "toca lo mismo" not in _new(repo, capsys, "--allow", "src/calc.py")


def test_concrete_files(repo, tmp_path):
    (repo / "src" / "[id].py").write_text("", encoding="utf-8")
    names = [str(repo / "src" / "calc.py"), "./src/x.py", "src\\y.py", "src/[id].py", "src", "docs/", "tests/**",
             "src/?.py", str(tmp_path / "fuera.md"), "../fuera.md", "https://ejemplo.invalid/a.md", "", "."]
    assert solape.concrete(repo, names) == {"src/calc.py", "src/x.py", "src/y.py", "src/[id].py"}
