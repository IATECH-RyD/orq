"""What orq launches while idle: one shared, bounded reading of agy's quota, and the card read only when it matters."""

from __future__ import annotations

import asyncio
import json
import sys
import time
import types

import pytest
from conftest import fake_argv

from orq.config import load_profile
from orq.core import gpu, models as M, quota
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.quota import AGY_FRESH_S, AGY_IDLE_S, POOL_ANTHROPIC, POOL_GEMINI, QuotaBoard

#: the real one (conftest replaces it in every test)
FIND_BLOCKERS = gpu.find_blockers
AGY = AgentReq(engine="agy", model="gemini-neon", role="autor")


def answer(remaining: float = 0.5) -> dict:
    return {"command": {"data": {"groups": [
        {"name": "Gemini", "buckets": [{"window": "5h", "remaining_fraction": remaining}]}]}}}


class Asker:
    """Stands for ``fetch_agy_quota``: counts how often agy would have been launched."""

    def __init__(self, data: dict | None = None) -> None:
        self.data, self.calls = data if data is not None else answer(), 0

    async def __call__(self, timeout: float = 45) -> dict | None:
        self.calls += 1
        await asyncio.sleep(0.01)
        return self.data


def age(board: QuotaBoard, seconds: float) -> None:
    """Make the reading in the file as old as said."""
    path = board._file()
    data = json.loads(path.read_text(encoding="utf-8"))
    then = time.time() - seconds
    data["agy"] = {"tried": then, "read": then, "ended": then}
    path.write_text(json.dumps(data), encoding="utf-8")
    board.agy_tried = board.agy_read = board.agy_ended = then


# -- the process that does not answer ---------------------------------------------

async def test_an_agy_that_does_not_answer_is_killed_with_its_children(tmp_path, monkeypatch):
    import psutil

    pids = tmp_path / "pids"
    stuck = tmp_path / "stuck.py"
    stuck.write_text(
        "import os, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pids)!r}, 'w').write(f'{{os.getpid()}} {{child.pid}}')\n"
        "time.sleep(60)\n", encoding="utf-8")
    real = asyncio.create_subprocess_exec

    async def fake(*argv, **kwargs):
        if "/quota" in argv:
            argv = (sys.executable, str(stuck))
        return await real(*argv, **kwargs)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    monkeypatch.setattr("shutil.which", lambda name: f"C:/bin/{name}.exe")
    assert await quota.fetch_agy_quota(timeout=4) is None
    parent, child = (int(x) for x in pids.read_text().split())
    started = [parent, child] if sys.platform == "win32" else [parent]     # elsewhere only the process itself
    for _ in range(50):
        if not any(psutil.pid_exists(pid) for pid in started):
            break
        await asyncio.sleep(0.1)
    assert not any(psutil.pid_exists(pid) for pid in started)


# -- one reading for every session --------------------------------------------

async def test_two_sessions_share_one_reading():
    one, other, ask = QuotaBoard(), QuotaBoard(), Asker()
    assert await one.refresh_agy(ask) and await other.refresh_agy(ask)
    assert ask.calls == 1 and other.pools[POOL_GEMINI].windows["5h"].used == 0.5
    age(one, AGY_FRESH_S - 10)
    third = QuotaBoard()
    assert await third.refresh_agy(ask) and ask.calls == 1
    age(one, AGY_FRESH_S)
    assert await QuotaBoard().refresh_agy(ask) and ask.calls == 2


async def test_sessions_asking_at_the_same_time_launch_one_agy():
    one, other, ask = QuotaBoard(), QuotaBoard(), Asker()
    await asyncio.gather(one.refresh_agy(ask), other.refresh_agy(ask), one.refresh_agy(ask))
    assert ask.calls == 1


async def test_a_failed_question_is_not_repeated_by_every_session_but_is_before_a_launch():
    ask = Asker()
    ask.data = None
    assert not await QuotaBoard().refresh_agy(ask) and not await QuotaBoard().refresh_agy(ask)
    assert ask.calls == 1
    assert not await QuotaBoard().refresh_agy(ask, now_wanted=True) and ask.calls == 2


def test_writing_merges_by_the_date_of_each_piece():
    one, other = QuotaBoard(), QuotaBoard()
    one.update_agy(answer(0.9))
    other.update_claude({"unifiedWindows": {"five_hour": {"utilization": 0.4}}, "overageStatus": "rejected"})
    one.mark_hit("claude", "opus")                          # knows nothing of what the other one wrote
    final = QuotaBoard()
    assert final.pools[POOL_GEMINI].windows["5h"].used == pytest.approx(0.1)
    assert final.pools[POOL_ANTHROPIC].windows["5h"].used == 0.4
    assert final.pools[POOL_ANTHROPIC].retry_at > time.time() and final.overage["status"] == "rejected"
    other.update_agy(answer(0.2))                           # newer: it wins over what `one` holds
    one.has_local()
    assert QuotaBoard().pools[POOL_GEMINI].windows["5h"].used == pytest.approx(0.8)
    assert QuotaBoard().pools[POOL_ANTHROPIC].retry_at == final.pools[POOL_ANTHROPIC].retry_at


# -- how often the hub asks ------------------------------------------------------

async def test_the_timer_asks_less_with_no_agy_agent_around(repo, monkeypatch):
    ask = Asker()
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", ask)
    hub = Hub(load_profile(repo))

    async def timer(seconds_after: float) -> int:
        age(hub.quota, seconds_after)
        hub._quota_asked = float("-inf")                    # a whole period since the last call of the timer
        await hub.refresh_agy_quota()
        return ask.calls

    await hub.refresh_agy_quota()
    assert ask.calls == 1
    assert await timer(AGY_FRESH_S) == 1 and await timer(AGY_IDLE_S) == 2
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar", author=AGY))
    assert await timer(AGY_FRESH_S) == 3                    # one waits: back to every three minutes
    hub.mailbox.transition("T-001", M.CANCELLED)
    assert await timer(AGY_FRESH_S) == 3
    age(hub.quota, AGY_FRESH_S)
    await hub.refresh_agy_quota()                           # sooner than the timer: a person asks (F5, the phone)
    assert ask.calls == 4


async def test_an_old_reading_is_renewed_before_an_agy_agent_starts(repo, monkeypatch):
    ask = Asker(answer(0.02))
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", ask)
    hub = Hub(load_profile(repo))
    hub.quota.update_agy(answer(0.9))
    assert hub.can_launch("agy", "gemini-neon")[0] and ask.calls == 0
    age(hub.quota, AGY_FRESH_S + 1)
    ok, why = hub.can_launch("agy", "gemini-neon")
    assert not ok and "cuota de agy" in why
    await hub._quota_reading
    ok, why = hub.can_launch("agy", "gemini-neon")          # decided on the new figures
    assert not ok and "98%" in why and ask.calls == 1


async def test_a_quota_that_does_not_answer_does_not_hold_the_launch(repo, monkeypatch):
    ask = Asker()
    ask.data = None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", ask)
    hub = Hub(load_profile(repo))
    hub.quota.update_agy(answer(0.9))
    age(hub.quota, AGY_FRESH_S + 1)
    assert not hub.can_launch("agy", "gemini-neon")[0]
    await hub._quota_reading
    assert hub.can_launch("agy", "gemini-neon")[0] and ask.calls == 1


async def test_spawning_an_agy_agent_renews_an_old_reading(repo, monkeypatch):
    from orq.adapters import RunSpec

    ask = Asker()
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", ask)
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "ok"})
    spec = dict(engine="agy", model="gemini-neon", cwd=repo, role="autor")
    await (await hub.spawn(RunSpec(agent_id="a1", **spec), "hola")).wait()
    await (await hub.spawn(RunSpec(agent_id="a2", **spec), "hola")).wait()
    assert ask.calls == 1                                   # the second one finds it recent
    age(hub.quota, AGY_FRESH_S + 1)
    await (await hub.spawn(RunSpec(agent_id="a3", **spec), "hola")).wait()
    assert ask.calls == 2
    await hub.stop_all()


# -- the graphics card -----------------------------------------------------------

@pytest.fixture
def reads(card, monkeypatch) -> list[int]:
    """One entry per time the card is really read."""
    seen: list[int] = []
    monkeypatch.setattr(gpu, "read_card", lambda: seen.append(1) or (card.used_mb, card.total_mb, 0))
    return seen


def later(seconds: float) -> None:
    """Make the saved reading of the card that much older."""
    at, reading = gpu._cache["state"]
    gpu._cache["state"] = (at - seconds, reading)


def test_an_idle_card_is_read_once_a_minute_and_always_before_using_it(repo, card, reads):
    hub = Hub(load_profile(repo))
    hub.gpu_watch()
    for _ in range(10):
        gpu.state()
    assert len(reads) == 1
    card.blockers = [gpu.Blocker("Unity", 1, "Editor abierto")]
    assert gpu.state().blockers == []                       # the saved one
    assert not gpu.can_use("orq x")[0] and len(reads) == 2  # about to use it: read again
    assert gpu.state().blockers
    later(gpu.IDLE_EVERY_S)
    gpu.state()
    assert len(reads) == 3


def test_a_reservation_a_request_or_a_waiting_ticket_keep_the_card_watched(repo, reads):
    hub = Hub(load_profile(repo))

    def read_twice() -> int:
        before = len(reads)
        hub.gpu_watch()
        gpu.state()
        gpu.state()
        return len(reads) - before

    gpu.state(fresh=True)
    assert read_twice() == 0
    gpu.reserve("estudio", "unity", 30)
    assert read_twice() == 2
    gpu.release("estudio")
    gpu.request("estudio", "unity")
    assert read_twice() == 2
    gpu.withdraw("estudio")
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar",
                              author=AgentReq(engine="ollama", model="qwen3.8:27b", role="investigador")))
    assert read_twice() == 2
    hub.mailbox.transition("T-001", M.CANCELLED)
    gpu.state(fresh=True)
    assert read_twice() == 0


def test_path_and_arguments_are_only_asked_of_the_processes_that_matter(monkeypatch):
    asked: list[str] = []

    class Gone(Exception):
        pass

    class Proc:
        def __init__(self, pid: int, name: str) -> None:
            self.pid, self.info = pid, {"name": name}

        def as_dict(self, attrs):
            asked.append(self.info["name"])
            if self.pid == 4:
                raise Gone()
            return {"exe": f"C:/x/Editor/{self.info['name']}", "cmdline": None}

    running = [Proc(1, "chrome.exe"), Proc(2, "Unity.exe"), Proc(3, "juego.exe"), Proc(4, "Unity.exe")]

    def process_iter(attrs):
        assert attrs == ["name"]
        return running

    monkeypatch.setitem(sys.modules, "psutil", types.SimpleNamespace(process_iter=process_iter, NoSuchProcess=Gone))
    monkeypatch.setattr(gpu, "_extra_watched", ["Juego.exe"])
    assert [pid for pid, _, _ in gpu._processes()] == [2, 3]
    assert asked == ["Unity.exe", "juego.exe", "Unity.exe"]
