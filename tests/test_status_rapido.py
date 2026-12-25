"""``orq status`` never walks the work folders whole: it reads what the open session measured, or measures for a moment."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from conftest import git

from orq import cli
from orq.config import load_profile
from orq.core import despues, models as M, worktrees
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler
from orq.ordenes import estado

MB = 1024 * 1024


def _folder(repo: Path, name: str = "T-001", folders: int = 200) -> Path:
    folder = load_profile(repo).state_dir / "worktrees" / name
    folder.mkdir(parents=True)
    (folder / "a.bin").write_bytes(b"0" * MB)
    for n in range(folders):
        (folder / f"d{n:03}").mkdir()
    return folder


def _slow(monkeypatch, seconds: float = 0.05) -> list[str]:
    """Each folder read takes ``seconds``: 200 of them, 10 s. Returns the paths read."""
    real, read = os.scandir, []

    def scandir(path="."):
        read.append(str(path))
        time.sleep(seconds)
        return real(path)

    monkeypatch.setattr(worktrees.os, "scandir", scandir)
    return read


def _status(repo: Path, capsys) -> tuple[float, dict[str, str]]:
    capsys.readouterr()
    started = time.monotonic()
    assert cli.main(["status", "-C", str(repo)]) == 0
    took = time.monotonic() - started
    return took, {line.split(":")[0]: line for line in capsys.readouterr().out.splitlines() if ":" in line}


def _age(repo: Path, seconds: float) -> None:
    file = load_profile(repo).state_dir / "worktree-sizes.json"
    file.write_text(json.dumps({k: [at - seconds, size] for k, (at, size) in json.loads(file.read_text("utf-8")).items()}),
                    encoding="utf-8")


def test_with_nothing_kept_and_a_slow_disk_it_answers_and_says_at_least(repo, monkeypatch, capsys):
    _folder(repo)
    logs = load_profile(repo).state_dir / "logs"
    for n in range(100):
        (logs / f"d{n}").mkdir(parents=True)
    _slow(monkeypatch)
    took, lines = _status(repo, capsys)
    assert took < 5
    assert "1, ocupan al menos 1.0 MB;" in lines["Carpetas de trabajo"] and "al menos" in lines["Registros"]
    # what was not counted whole is not kept as if it were
    assert not (load_profile(repo).state_dir / "worktree-sizes.json").exists()


def test_it_reads_what_the_session_measured_with_its_age_without_walking(repo, monkeypatch, capsys):
    folder = _folder(repo)
    state = load_profile(repo).state_dir
    worktrees.measure(state, [folder])
    _age(repo, 12 * 60 + 5)
    read = _slow(monkeypatch)
    took, lines = _status(repo, capsys)
    assert took < 5 and "ocupan 1.0 MB (medido hace 12 min);" in lines["Carpetas de trabajo"]
    assert not [path for path in read if "T-001" in path]


def test_an_old_size_that_cannot_be_measured_again_in_time_is_said_with_its_age(repo, monkeypatch, capsys):
    folder = _folder(repo)
    worktrees.measure(load_profile(repo).state_dir, [folder])
    _age(repo, 5 * 3600)
    _slow(monkeypatch)
    took, lines = _status(repo, capsys)
    assert took < 5 and "ocupan 1.0 MB (medido hace 5 h);" in lines["Carpetas de trabajo"]


def test_a_small_project_is_measured_in_the_command_and_a_folder_that_is_gone_is_forgotten(repo, capsys):
    folder, gone = _folder(repo, folders=3), _folder(repo, "T-002", folders=0)
    state = load_profile(repo).state_dir
    worktrees.measure(state, [folder, gone])
    (gone / "a.bin").unlink()
    gone.rmdir()
    _age(repo, 3600)
    (folder / "b.bin").write_bytes(b"0" * MB)
    assert "1, ocupan 2.0 MB;" in _status(repo, capsys)[1]["Carpetas de trabajo"]
    kept = json.loads((state / "worktree-sizes.json").read_text("utf-8"))
    assert str(folder) in kept and str(gone) not in kept


@pytest.mark.parametrize("text", ("{", "[]", '{"x": 3, "y": ["a", 1], "z": [1]}'))
def test_a_broken_file_of_sizes_is_as_none(repo, capsys, text):
    _folder(repo, folders=1)
    (load_profile(repo).state_dir / "worktree-sizes.json").write_text(text, encoding="utf-8")
    assert "ocupan 1.0 MB;" in _status(repo, capsys)[1]["Carpetas de trabajo"]


async def test_the_open_session_measures_in_a_thread_whole_and_only_what_is_old(repo, monkeypatch):
    folder = _folder(repo, folders=2)
    scheduler = Scheduler(Hub(load_profile(repo)))
    scheduler.tick()
    first = scheduler._measuring
    assert first is not None and first.daemon
    first.join(20)
    file = load_profile(repo).state_dir / "worktree-sizes.json"
    assert json.loads(file.read_text("utf-8"))[str(folder)][1] == MB
    scheduler.tick()
    assert scheduler._measuring is first                    # looked at just now
    walked = []
    monkeypatch.setattr(worktrees, "size_bytes", lambda f: walked.append(f) or 7)
    scheduler._measured_at -= 3600
    scheduler._measure()
    scheduler._measuring.join(20)
    assert folder not in walked                             # its size is recent
    _age(repo, 3600)
    scheduler._measured_at -= 3600
    scheduler._measure()
    scheduler._measuring.join(20)
    assert folder in walked and json.loads(file.read_text("utf-8"))[str(folder)][1] == 7


def test_the_git_folder_is_asked_for_once_for_all_the_work_folders(repo, monkeypatch):
    profile = load_profile(repo)
    for n in range(3):
        git(repo, "worktree", "add", "-q", str(profile.state_dir / "worktrees" / f"T-00{n}"), "-b", f"r{n}")
    asked = []
    real = worktrees._git
    monkeypatch.setattr(worktrees, "_git", lambda *a, **kw: asked.append(a) or real(*a, **kw))
    assert len(worktrees.folders(profile)) == 3 and len(asked) <= 1


def test_it_does_not_wait_for_a_git_that_takes_long(repo, monkeypatch, capsys):
    box = Hub(load_profile(repo)).mailbox
    who = AgentReq(model="haiku", role="lector")
    box.create(Ticket(id="T-001", kind="research", title="x", author=who, state=M.ESCALATED))
    box.create(Ticket(id="T-002", kind="research", title="y", author=who, after=["T-001"]))
    monkeypatch.setattr(estado, "WAITS_SECONDS", 0.2)
    monkeypatch.setattr(despues, "annotate", lambda *a: time.sleep(8))
    capsys.readouterr()
    started = time.monotonic()
    assert cli.main(["status", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert time.monotonic() - started < 5 and "T-001" in out.split("T-002", 1)[1] and "git tarda" in out
