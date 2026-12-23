"""``orq ticket new`` refuses a ``--context`` path, or the document of a ``spec_review``, that is nowhere."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import git

from orq import cli
from orq.config import load_profile
from orq.core.mailbox import Mailbox


def _new(repo: Path, *extra: str, kind: str = "research") -> str:
    """"" when the ticket was created; what it said otherwise."""
    try:
        code = cli.main(["ticket", "new", "--kind", kind, "--title", "x", "--agent", "claude:haiku", "--brief", "lee",
                         "-C", str(repo), *extra])
    except SystemExit as exc:
        return str(exc.code)
    assert code == 0
    return ""


def _tickets(repo: Path) -> list:
    return Mailbox(load_profile(repo).state_dir / "mailbox").list()


@pytest.mark.parametrize("name", ["src/no_esta.py", "src/clac.py", "calc.py", "docs/nada/**"])
def test_a_context_path_that_is_not_there_is_named_and_no_ticket_is_made(repo, name):
    said = _new(repo, "--context", "src/calc.py", "--context", name)
    assert f"--context {name}" in said and "--context src/calc.py" not in said
    assert _tickets(repo) == []


@pytest.mark.parametrize("name", ["src/clac.py", "calc.py", "srcc/calc.py"])
def test_it_suggests_the_most_similar_one(repo, name):
    assert "(¿querías decir src/calc.py?)" in _new(repo, "--context", name)


def test_files_folders_globs_full_paths_and_urls_pass(repo, tmp_path):
    report = tmp_path / "informe.md"
    report.write_text("x\n", encoding="utf-8")
    for name in ("src/calc.py", "src", "src\\calc.py", "./src/calc.py", "src/*.py", str(report),
                 str(repo / "src" / "calc.py"), "https://ejemplo.invalid/doc"):
        assert _new(repo, "--context", name) == "", name


def test_with_base_a_path_of_that_commit_passes(repo):
    git(repo, "checkout", "-q", "-b", "otra")
    (repo / "solo_en_otra.md").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "solo en otra")
    git(repo, "checkout", "-q", "-")
    assert "solo_en_otra.md" in _new(repo, "--context", "solo_en_otra.md")
    assert _new(repo, "--context", "solo_en_otra.md", "--base", "otra") == ""


def test_the_document_of_a_spec_review_is_checked_too(repo):
    said = _new(repo, "--target", "src/clac.py", kind="spec_review")
    assert "--target src/clac.py" in said and "src/calc.py" in said and _tickets(repo) == []
    assert _new(repo, "--target", "src/calc.py", kind="spec_review") == ""
