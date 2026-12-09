"""agy's own updater stays off in every agy orq starts; orq updates agy itself.

agy's ``--bg-updater`` runs detached and starts ``agy --version`` in a console of its own: on Windows, with
Windows Terminal as the default terminal, a window flashed every ~15 minutes while `orq rc home` read /quota."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from conftest import REAL_UPDATE_AGY

from orq.adapters import get_adapter
from orq.core import catalog, quota


class FakeProc:
    def __init__(self, out: bytes = b"", code: int = 0) -> None:
        self.out, self.returncode = out, code

    async def communicate(self):
        return self.out, b""


@pytest.fixture
def launches(monkeypatch):
    """Every process started through asyncio, with what it was started with."""
    seen: list[tuple[tuple, dict]] = []
    answer = {"out": b"", "code": 0}

    async def fake_exec(*argv, **kwargs):
        seen.append((argv, kwargs))
        return FakeProc(answer["out"], answer["code"])
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr("shutil.which", lambda name: f"C:/bin/{name}.exe")
    return seen, answer


def test_agents_run_with_agys_updater_off():
    env = get_adapter("agy").environment({"PATH": "x"})
    assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true" and env["PATH"] == "x"


def test_quota_and_models_run_with_agys_updater_off_and_without_a_window(launches):
    seen, answer = launches
    answer["out"] = json.dumps({"command": {"data": {"groups": []}}}).encode()
    asyncio.run(quota.fetch_agy_quota())
    answer["out"] = b""
    asyncio.run(catalog.fetch_agy_models())
    assert [argv[1] for argv, _ in seen] == ["-p", "models"]
    for _, kwargs in seen:
        assert kwargs["env"]["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
        assert kwargs["creationflags"] == catalog.NO_WINDOW


def test_update_agy_runs_the_update_with_the_updater_on(launches, monkeypatch):
    monkeypatch.setenv("AGY_CLI_DISABLE_AUTO_UPDATE", "true")       # e.g. orq itself started by an agy
    seen, answer = launches
    answer["out"] = "⟳ Checking for updates...\nAlready on the latest version.\n".encode()
    ok, newer, said = asyncio.run(REAL_UPDATE_AGY())
    argv, kwargs = seen[-1]
    assert argv[1:] == ("update",) and "AGY_CLI_DISABLE_AUTO_UPDATE" not in kwargs["env"]
    assert kwargs["creationflags"] == catalog.NO_WINDOW
    assert ok and not newer and said == "Already on the latest version."
    assert not catalog.agy_update_due()                                 # stamped: the next one is tomorrow

    answer["out"] = b"Found new version 1.5.26.\nDownloading update...\nUpdate successful! Please restart agy.\n"
    assert asyncio.run(REAL_UPDATE_AGY()) == (True, True, "versión 1.5.26")
    answer["out"], answer["code"] = b"network down\n", 1
    assert asyncio.run(REAL_UPDATE_AGY()) == (False, False, "network down")


def test_update_is_due_once_a_day():
    assert catalog.agy_update_due()                                    # never ran
    catalog._agy_update_file().parent.mkdir(parents=True, exist_ok=True)
    catalog._agy_update_file().write_text(json.dumps({"ts": time.time() - 3600}), encoding="utf-8")
    assert not catalog.agy_update_due()
    assert catalog.agy_update_due(now=time.time() + catalog.AGY_UPDATE_EVERY_S)


def test_rc_home_updates_once_a_day_and_never_under_a_working_agy(monkeypatch):
    from types import SimpleNamespace

    from orq.rc.session import Session

    calls, notes = [], []

    async def update(timeout: float = 600):
        calls.append(1)
        return True, True, "versión 1.5.26"
    monkeypatch.setattr(catalog, "update_agy", update)
    session = Session.__new__(Session)
    session._jobs = set()
    session.hub = SimpleNamespace(runs={}, note=notes.append)

    async def tick() -> None:
        session._maybe_update_agy()
        await asyncio.gather(*session._jobs)

    session.hub.runs = {"a1": SimpleNamespace(spec=SimpleNamespace(engine="agy"))}
    asyncio.run(tick())
    assert calls == []                                                  # an agy is working: not now
    session.hub.runs = {"c1": SimpleNamespace(spec=SimpleNamespace(engine="claude"))}
    asyncio.run(tick())
    assert calls == [1] and notes == ["agy actualizado: versión 1.5.26"]
    monkeypatch.setattr(catalog, "agy_update_due", lambda now=None: False)
    asyncio.run(tick())
    assert calls == [1]                                                 # done for today
