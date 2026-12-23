"""``orq publicar``: the push of an integration, without a ticket to integrate (core/publicar.py). The remote is a
bare repository next to the project."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import git

from orq import cli
from orq.config import load_profile
from orq.core import integrate, locks, models as M, pleno, publicar
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, Ticket


@pytest.fixture(autouse=True)
def no_inherited_git(monkeypatch):
    """An author's own git cannot push (orq sets it in its environment): these tests push to a folder of theirs."""
    import os

    for key in list(os.environ):
        if key.startswith("GIT_CONFIG"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def remote(repo, tmp_path) -> Path:
    bare = tmp_path / "remoto.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "origin", "main")
    return bare


def _commit(folder: Path, name: str) -> str:
    (folder / name).write_text(name, encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", name)
    return git(folder, "rev-parse", "HEAD")


def _publish(repo: Path, *args: str) -> int:
    return cli.main(["publicar", *args, "-C", str(repo)])


def _trail(repo: Path) -> list[dict]:
    return [r for r in pleno.records(load_profile(repo).state_dir) if r.get("kind") == "accion"]


def test_the_person_publishes_what_is_committed_and_nothing_when_there_is_nothing(repo, remote, capsys, monkeypatch):
    calls = []
    real = integrate._publish

    async def spy(*args, **kw):
        calls.append(kw)
        return await real(*args, **kw)

    monkeypatch.setattr(integrate, "_publish", spy)
    assert _publish(repo) == 0
    assert "No hay commits que publicar" in capsys.readouterr().out and not calls
    _commit(repo, "uno.txt")
    tip = _commit(repo, "dos.txt")
    assert _publish(repo) == 0                                  # push = false in the profile: it is asked for
    assert "2 commit(s)" in capsys.readouterr().out
    assert git(remote, "rev-parse", "main") == tip
    assert calls == [{"push": True, "pleno_id": None}]          # the very push of an integration
    assert not _trail(repo)


def test_a_new_branch_of_the_profile_is_published_to_its_remote(repo, tmp_path, capsys):
    bare = tmp_path / "otro.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "remote", "add", "copia", str(bare))
    (repo / "orq.toml").write_text("[integrate]\nbranch = 'main'\nremote = 'copia'\n", encoding="utf-8")
    assert _publish(repo) == 0
    assert git(bare, "rev-parse", "main") == git(repo, "rev-parse", "main")


def test_a_remote_that_is_ahead_is_never_overwritten(repo, remote, tmp_path, capsys):
    other = tmp_path / "otra-copia"
    git(tmp_path, "clone", "-q", "-b", "main", str(remote), str(other))
    git(other, "config", "user.email", "o@example.com")
    git(other, "config", "user.name", "Otro")
    theirs = _commit(other, "suyo.txt")
    git(other, "push", "-q", "origin", "main")
    assert _publish(repo) == 2                                  # nothing of ours, and it is ahead
    assert "va por delante" in capsys.readouterr().err
    _commit(repo, "mio.txt")
    assert _publish(repo) == 2                                  # both moved
    assert "va por delante" in capsys.readouterr().err
    assert git(remote, "rev-parse", "main") == theirs


def test_the_maestro_only_with_full_power_and_a_reason_that_stays_on_the_trail(repo, remote, monkeypatch, capsys):
    before = git(remote, "rev-parse", "main")
    tip = _commit(repo, "uno.txt")
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert _publish(repo, "--motivo", "quedó sin publicar") == 2
    assert "poder pleno" in capsys.readouterr().err
    monkeypatch.delenv("ORQ_MODE")
    assert cli.main(["piloto", "pleno", "-C", str(repo)]) == 0
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert _publish(repo) == 2
    assert "--motivo" in capsys.readouterr().err
    assert git(remote, "rev-parse", "main") == before and not _trail(repo)
    assert _publish(repo, "--motivo", "quedó sin publicar") == 0
    assert git(remote, "rev-parse", "main") == tip
    assert [(a["action"], a.get("motivo")) for a in _trail(repo)] == [("publicar", "quedó sin publicar"), ("push", None)]
    # with nothing left, nothing is written
    assert _publish(repo, "--motivo", "otra vez") == 0
    assert len(_trail(repo)) == 2


def test_what_cannot_be_written_on_the_trail_is_not_pushed(repo, remote, monkeypatch, capsys):
    before = git(remote, "rev-parse", "main")
    _commit(repo, "uno.txt")
    assert cli.main(["piloto", "pleno", "-C", str(repo)]) == 0
    monkeypatch.setenv("ORQ_MODE", "maestro")

    def broken(*args, **kw):
        raise pleno.TrailError("no se pudo escribir el rastro del poder pleno: no se hace")

    monkeypatch.setattr(pleno, "record", broken)
    assert _publish(repo, "--motivo", "x y z") == 2
    assert "rastro" in capsys.readouterr().err and git(remote, "rev-parse", "main") == before


def test_an_agent_never_publishes_with_full_power_either(repo, remote, monkeypatch, capsys):
    before = git(remote, "rev-parse", "main")
    _commit(repo, "uno.txt")
    assert cli.main(["piloto", "pleno", "-C", str(repo)]) == 0
    for mode in ("author", "readonly", "gate"):
        monkeypatch.setenv("ORQ_MODE", mode)
        monkeypatch.setenv("ORQ_ROLE", "autor")
        assert _publish(repo, "--motivo", "quiero") == 2
        assert "no publica nada" in capsys.readouterr().err
    assert git(remote, "rev-parse", "main") == before


def test_it_asks_what_an_integration_asks_of_the_project_folder(repo, remote, capsys):
    before = git(remote, "rev-parse", "main")
    _commit(repo, "uno.txt")
    box = Mailbox(load_profile(repo).state_dir / "mailbox")
    box.create(Ticket(id="T-001", kind="implement", title="x", state=M.MERGING,
                      author=AgentReq(model="opus", role="autor")))
    assert _publish(repo) == 2
    assert "se está integrando" in capsys.readouterr().err
    ticket = box.get("T-001")
    ticket.state = M.DONE
    box.save(ticket)
    (repo / "orq.toml").write_text("[integrate]\nbranch = 'main'\n", encoding="utf-8")
    git(repo, "checkout", "-q", "-b", "otra")
    assert _publish(repo) == 2
    assert "está en la rama otra, no en main" in capsys.readouterr().err
    git(repo, "checkout", "-q", "main")
    git(repo, "remote", "remove", "origin")
    assert _publish(repo) == 2
    assert "no hay remoto" in capsys.readouterr().err
    assert git(remote, "rev-parse", "main") == before


def test_a_push_the_remote_rejects_says_why(repo, remote, capsys):
    if not (remote / "hooks").is_dir():
        (remote / "hooks").mkdir()
    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'rama protegida' >&2\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    _commit(repo, "uno.txt")
    assert _publish(repo) == 2
    err = capsys.readouterr().err
    assert "NO se pudo publicar en origin" in err and "rama protegida" in err


def _locked_project(repo: Path) -> None:
    (repo / "orq.toml").write_text("[integrate]\nbranch = 'main'\nlocks = ['main']\n", encoding="utf-8")


def test_it_holds_the_locks_of_an_integration_while_it_checks_and_pushes(repo, remote, capsys, monkeypatch):
    _locked_project(repo)
    before = git(remote, "rev-parse", "main")
    tip = _commit(repo, "uno.txt")
    assert locks.reserve("main", "otro", "integra lo suyo")[0]
    assert _publish(repo) == 2
    err = capsys.readouterr().err
    assert "cerrojo main" in err and "otro" in err and git(remote, "rev-parse", "main") == before
    locks.release("main", "otro")
    held = []
    real = integrate._publish

    async def spy(*args, **kw):
        held.append(locks.holder_of("main"))
        return await real(*args, **kw)

    monkeypatch.setattr(integrate, "_publish", spy)
    assert _publish(repo) == 0
    assert held[0] is not None and "publicar" in held[0].holder and locks.holder_of("main") is None
    assert git(remote, "rev-parse", "main") == tip


def test_an_integration_that_starts_while_the_remote_answers_stops_the_push(repo, remote, capsys, monkeypatch):
    before = git(remote, "rev-parse", "main")
    _commit(repo, "uno.txt")
    real = publicar._pending

    async def meanwhile(*args):
        found = await real(*args)
        Mailbox(load_profile(repo).state_dir / "mailbox").create(
            Ticket(id="T-001", kind="implement", title="x", state=M.MERGING,
                   author=AgentReq(model="opus", role="autor")))
        return found

    monkeypatch.setattr(publicar, "_pending", meanwhile)
    assert _publish(repo) == 2
    assert "T-001 se está integrando" in capsys.readouterr().err and git(remote, "rev-parse", "main") == before


def test_a_tip_that_was_integrated_and_failed_afterwards_is_not_published(repo, remote, capsys):
    before = git(remote, "rev-parse", "main")
    tip = _commit(repo, "uno.txt")
    box = Mailbox(load_profile(repo).state_dir / "mailbox")
    box.create(Ticket(id="T-001", kind="implement", title="x", state=M.AWAITING_HUMAN, merged_commit=tip,
                      author=AgentReq(model="opus", role="autor")))
    assert _publish(repo) == 2
    err = capsys.readouterr().err
    assert "T-001" in err and "después falló" in err and git(remote, "rev-parse", "main") == before
    ticket = box.get("T-001")
    ticket.state = M.DONE                   # its closing steps passed: it goes out
    box.save(ticket)
    assert _publish(repo) == 0
    assert git(remote, "rev-parse", "main") == tip
