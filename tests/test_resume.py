"""What quota stops goes on by itself when the window resets, and the person is told both times."""

from __future__ import annotations

import asyncio
import time

from orq.core import events as E, models as M
from orq.core.quota import POOL_ANTHROPIC, POOL_GEMINI, QuotaBoard, RETRY_FIRST, Window
from orq.core.resume import RESUME_TEXT, auto_resume, set_auto_resume, when

from test_pipeline import hub_for, implement_ticket


def moments(hub):
    seen = []
    hub.subscribe(lambda ev: seen.append(ev.data) if ev.kind == E.STATUS and ev.data.get("moment") else None)
    return seen


def test_a_cut_without_a_reset_time_holds_the_account_for_a_while_and_longer_each_time():
    board = QuotaBoard(persist=False)
    now = time.time()
    board.mark_hit("agy", "gemini-4-neon-high", now)
    assert not board.can_dispatch("agy", "gemini-4-neon-high")[0]
    assert board.blocked_until("agy", "gemini-4-neon-high", now=now) == now + RETRY_FIRST
    pool = board.pools[POOL_GEMINI]
    # the try right after the wait is cut too: the next wait doubles
    later = pool.retry_at + 5
    board.mark_hit("agy", "gemini-4-neon-high", later)
    assert pool.retry_at == later + 2 * RETRY_FIRST
    # a local model has no account to hold
    board.mark_hit("ollama", "qwen", now)
    assert board.can_dispatch("ollama", "qwen")[0]


def test_a_window_that_says_when_it_resets_is_what_is_believed():
    board = QuotaBoard(persist=False)
    reset = time.time() + 3600
    board.pools[POOL_ANTHROPIC] = __import__("orq.core.quota", fromlist=["Pool"]).Pool(
        POOL_ANTHROPIC, windows={"5h": Window(1.0, reset, "rejected")})
    board.mark_hit("claude", "opus")
    assert board.pools[POOL_ANTHROPIC].retry_at == 0.0
    assert board.blocked_until("claude", "opus") == reset


def test_when_says_the_hour_and_the_day_if_it_is_not_today():
    now = time.mktime((2026, 11, 28, 10, 0, 0, 0, 0, -1))
    assert when(now + 2 * 3600 + 600, now) == "a las 12:10 (en 2h10m)"
    assert when(now + 30 * 3600, now).startswith("el 29/11 a las 16:00")
    assert when(None, now) == "no se sabe cuándo"


async def test_the_person_is_told_when_quota_stops_the_work_and_when_it_resumes(repo):
    hub, scheduler = hub_for(repo, {"autor": "quota"})
    seen = moments(hub)
    hub.mailbox.create(implement_ticket(reviews=[]))
    await scheduler._guard("T-001")
    assert hub.mailbox.get("T-001").state == M.PAUSED_QUOTA
    scheduler.tick()
    scheduler.tick()
    assert [d["moment"] for d in seen] == ["quota"]            # once, not at every tick
    assert "T-001" in seen[0]["text"] and "Se reanuda solo" in seen[0]["text"]
    # the window resets
    hub.quota.pools.clear()
    scheduler.tick()
    assert hub.mailbox.get("T-001").state == M.QUEUED
    assert [d["moment"] for d in seen] == ["quota", "resumed"] and "T-001" in seen[1]["text"]
    assert not scheduler.watch.down


async def test_with_the_automatic_way_off_the_ticket_waits_for_the_person(repo):
    hub, scheduler = hub_for(repo, {"autor": "quota"})
    seen = moments(hub)
    assert auto_resume(hub)
    set_auto_resume(hub, False)
    assert not auto_resume(hub)
    hub.mailbox.create(implement_ticket(reviews=[]))
    await scheduler._guard("T-001")
    scheduler.tick()
    assert "apagada" in seen[0]["text"]
    hub.quota.pools.clear()
    scheduler.tick()
    scheduler.tick()
    assert hub.mailbox.get("T-001").state == M.PAUSED_QUOTA
    assert [d["title"] for d in seen][1:] == ["Cuota de Anthropic disponible"] and "Sigue en pausa" in seen[1]["text"]
    # turned on again, it goes on
    set_auto_resume(hub, True)
    scheduler.tick()
    assert hub.mailbox.get("T-001").state == M.QUEUED


class FakeMaestro:
    def __init__(self) -> None:
        self.quota_cut = True
        self.busy = False
        self.sent: list[tuple[str, str | None]] = []

        class Stretch:
            engine, model = "claude", "opus"
        self.stretch = Stretch()

    async def send(self, text: str, internal: str | None = None) -> None:
        self.sent.append((text, internal))


async def test_the_maestro_cut_for_quota_is_woken_when_the_window_resets(repo):
    hub, scheduler = hub_for(repo, {})
    seen = moments(hub)
    maestro = FakeMaestro()
    scheduler.watch.maestro = lambda: maestro
    hub.quota.mark_hit("claude", "opus")
    scheduler.tick()
    assert [d["moment"] for d in seen] == ["quota"] and "el Maestro" in seen[0]["text"]
    assert not maestro.sent
    hub.quota.pools.clear()
    scheduler.tick()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert maestro.sent == [(RESUME_TEXT, "aviso")] and maestro.quota_cut is False
    assert [d["moment"] for d in seen] == ["quota", "resumed"]
    scheduler.tick()
    await asyncio.sleep(0)
    assert len(maestro.sent) == 1                               # once
