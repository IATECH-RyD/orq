from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
FAKE_CLI = Path(__file__).parent / "fakes" / "fake_cli.py"


@pytest.fixture(autouse=True)
def orq_home(tmp_path, monkeypatch):
    """Every test gets its own data directory: nothing touches the real one."""
    home = tmp_path / "orq-home"
    monkeypatch.setenv("ORQ_HOME", str(home))
    return home


@pytest.fixture(autouse=True)
def as_the_person(monkeypatch):
    """Every test starts as the person: none inherits the identity of the process that runs the suite (a gate runs
    it with ``ORQ_MODE=gate``, an agent's shell with its own; core/caller.py). A test that wants one sets it."""
    for key in ("ORQ_MODE", "ORQ_ROLE", "ORQ_PROJECT", "ORQ_TICKET", "ORQ_AGENT", "ORQ_MODEL"):
        monkeypatch.delenv(key, raising=False)


from orq.core import catalog as _catalog  # noqa: E402

#: the real one, for the tests that exercise it with a fake process
REAL_UPDATE_AGY = _catalog.update_agy
REAL_LOGIN_ARGV = _catalog._login_argv


@pytest.fixture(autouse=True)
def no_real_agy_update(monkeypatch):
    """`orq rc home` updates agy once a day: never the real one from a test."""
    from orq.core import catalog

    async def skipped(timeout: float = 600):
        return True, False, "Already on the latest version."
    monkeypatch.setattr(catalog, "update_agy", skipped)


@pytest.fixture(autouse=True)
def no_real_login_check(monkeypatch):
    """``orq models`` and ``orq ticket new`` ask each CLI whether it has a session: never the real ones from a
    test, whose answers would depend on the computer that runs the suite."""
    from orq.core import catalog

    monkeypatch.setattr(catalog, "_login_argv", lambda engine, env: None)


class FakeCard:
    """The graphics card as the tests see it: free unless a test says otherwise."""

    def __init__(self) -> None:
        self.blockers: list = []
        self.used_mb, self.total_mb = 2000, 24564
        self.loaded: list[tuple[str, int]] = []
        self.unloaded = 0

    def unload(self) -> list[str]:
        self.unloaded += 1
        names = [name for name, _ in self.loaded]
        self.loaded = []
        return names


@pytest.fixture(autouse=True)
def card(monkeypatch) -> FakeCard:
    """Never read the real card or the real process list: Unity may well be running while tests do."""
    from orq.adapters import ollama
    from orq.core import gpu

    fake = FakeCard()
    gpu.clear_cache()
    ollama._context_cache.clear()          # what one test learnt about the local server must not leak into the next
    ollama._context_missed.clear()
    monkeypatch.setattr(gpu, "find_blockers", lambda: list(fake.blockers))
    monkeypatch.setattr(gpu, "read_card", lambda: (fake.used_mb, fake.total_mb, 0))
    monkeypatch.setattr(gpu, "loaded_local_models", lambda: list(fake.loaded))
    monkeypatch.setattr(gpu, "unload_local_models", fake.unload)
    return fake


def fixture_lines(name: str) -> list[str]:
    return (FIXTURES / name).read_text(encoding="utf-8").splitlines()


def fixture_cwd(name: str) -> Path:
    """Working folder recorded in a captured stream, so relative paths come out as they did live."""
    first = json.loads(fixture_lines(name)[0])
    cwd = first.get("cwd") or (first.get("init") or {}).get("cwd")
    return Path(cwd)


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path) -> Path:
    """A small git repository with two commits."""
    root = tmp_path / "proyecto"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "user.name", "Test")
    git(root, "config", "commit.gpgsign", "false")
    (root / "src").mkdir()
    (root / "src" / "calc.py").write_text("def suma(a, b):\n    return a + b\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "inicial")
    (root / "src" / "calc.py").write_text(
        "def suma(a, b):\n    return a + b\n\n\ndef divide(a, b):\n    return a / b\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "divide")
    return root


def fake_argv(scenario_by_role: dict[str, str]):
    """An argv factory for ``Hub.argv_factory`` that runs the scripted CLI instead of a real one."""
    def factory(spec):
        scenario = scenario_by_role.get(spec.role, scenario_by_role.get("*", "ok"))
        # A local model runs inside Claude Code, so it speaks Claude Code's stream.
        dialect = spec.engine if spec.engine in ("agy", "codex") else "claude"
        return [sys.executable, str(FAKE_CLI), dialect, scenario]
    return factory
