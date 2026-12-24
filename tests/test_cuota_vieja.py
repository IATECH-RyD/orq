"""An old reading of agy's quota does not start a ticket, one without quota does not keep its locks, and what an author
had to be told is told again when its turn did not get anywhere."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time

import pytest
from conftest import fake_argv
from test_auditoria_t074 import _again, _until
from test_correccion_limpia import _project, _ticket
from test_recursos_reposo import Asker, age, answer

from orq.config import load_profile
from orq.core import locks, models as M
from orq.core.hub import READING_QUOTA, Hub
from orq.core.models import AgentReq, HistoryItem, ReviewReq, RunRecord, Ticket
from orq.core.quota import AGY_ASKING_S, AGY_FRESH_S, QuotaBoard
from orq.core.resume import set_auto_resume
from orq.core.scheduler import Scheduler, leave_note, pending_notes

AGY = AgentReq(engine="agy", model="gemini-neon", role="lector")
SPENT = "ventana de 5h agotada"


class Slow(Asker):
    """agy answers when ``go`` is set."""

    def __init__(self, data: dict | None = None) -> None:
        super().__init__(data)
        self.go = asyncio.Event()

    async def __call__(self, timeout: float = 45) -> dict | None:
        self.calls += 1
        await self.go.wait()
        return self.data


def _session(repo, scenarios: dict | None = None) -> tuple[Hub, Scheduler]:
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv(scenarios or {"*": "ok"})
    return hub, Scheduler(hub)


def _held(hub: Hub, scheduler: Scheduler) -> bool:
    ticket = hub.mailbox.get("T-001")
    return (ticket.state == M.QUEUED and not scheduler.active and locks.holder_of("phone") is None
            and ticket.wait is not None and (ticket.wait.kind, ticket.wait.why) == ("quota", READING_QUOTA))


# -- 2a. in the queue until there is a fresh reading -----------------------------------------------------------------

@pytest.mark.parametrize("remaining", [0.9, 0.02])
async def test_a_queued_agy_ticket_waits_for_a_fresh_reading_without_its_locks(repo, monkeypatch, remaining):
    ask = Slow(answer(remaining))
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", ask)
    hub, scheduler = _session(repo)
    hub.quota.update_agy(answer(0.9))
    age(hub.quota, AGY_FRESH_S + 1)                         # it says there is margin, and it is old
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar", author=AGY, locks=["phone"]))
    scheduler.tick()
    assert _held(hub, scheduler)
    since = hub.mailbox.get("T-001").wait.since
    await asyncio.sleep(0.05)
    scheduler.tick()
    assert _held(hub, scheduler) and hub.mailbox.get("T-001").wait.since == since and ask.calls == 1
    ask.go.set()
    await hub._quota_reading
    scheduler.tick()
    if remaining < 0.5:                                     # it was spent: paused, and it never started
        ticket = hub.mailbox.get("T-001")
        assert ticket.state == M.PAUSED_QUOTA and "98%" in ticket.wait.why
        assert not scheduler.active and not ticket.runs and locks.holder_of("phone") is None
        return
    assert "T-001" in scheduler.active
    await asyncio.wait_for(asyncio.gather(*scheduler.active.values()), 60)
    assert hub.mailbox.get("T-001").runs[-1].ok
    await hub.stop_all()


async def test_figures_another_session_just_wrote_are_the_ones_that_decide(repo):
    hub, scheduler = _session(repo)
    hub.quota.update_agy(answer(0.9))
    age(hub.quota, AGY_FRESH_S + 1)
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar", author=AGY))
    QuotaBoard().update_agy(answer(0.02))                   # this session has not looked at the file since
    scheduler.tick()
    assert not scheduler.active and hub.mailbox.get("T-001").state == M.PAUSED_QUOTA


# -- 2b. an agent of a ticket that finds its quota spent -------------------------------------------------------------

async def test_an_author_without_quota_when_it_starts_pauses_its_ticket_and_lets_go_of_its_locks(repo, monkeypatch):
    hub, scheduler = _session(repo)
    moments = []
    hub.subscribe(lambda ev: moments.append(ev.data["moment"]) if ev.data.get("moment") else None)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", locks=["phone"],
                              author=AgentReq(model="opus", role="autor")))
    monkeypatch.setattr(hub.quota, "can_dispatch", lambda *a: (False, SPENT))
    await asyncio.wait_for(scheduler._guard("T-001"), 60)   # it was taken from the queue just before
    paused = hub.mailbox.get("T-001")
    assert [h.state for h in paused.history][-2:] == [M.AUTHORING, M.PAUSED_QUOTA] and paused.last_note == SPENT
    assert (paused.wait.kind, paused.wait.why) == ("quota", SPENT) and not paused.runs
    assert locks.holder_of("phone") is None and not scheduler.active
    scheduler.tick()
    assert moments == ["quota"]
    set_auto_resume(hub, False)
    monkeypatch.setattr(hub.quota, "can_dispatch", lambda *a: (True, ""))
    scheduler.tick()
    assert hub.mailbox.get("T-001").state == M.PAUSED_QUOTA
    set_auto_resume(hub, True)
    scheduler.tick()
    assert hub.mailbox.get("T-001").state == M.QUEUED and moments[-1] == "resumed"


async def test_a_ticket_paused_by_its_reviewer_waits_for_the_reviewers_quota(repo, monkeypatch):
    hub, scheduler = _session(repo)
    reviews = [ReviewReq(engine="codex", model="codex", role="auditor"),
               ReviewReq(engine="agy", model="gemini-neon", role="revisor")]
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", state=M.REVIEW, reviews=reviews,
                              history=[HistoryItem(state=M.REVIEW)], author=AgentReq(model="opus", role="autor")))
    monkeypatch.setattr(hub, "_agy_quota_ready", lambda: True)
    spent = {"agy"}
    monkeypatch.setattr(hub.quota, "can_dispatch", lambda engine, *a: (False, SPENT) if engine in spent else (True, ""))
    with pytest.raises(Exception) as stopped:
        await asyncio.wait_for(scheduler._wait_slot("T-001", reviews[1], True), 5)
    assert type(stopped.value).__name__ == "TicketStopped"
    for _ in range(3):                                      # its author has margin: that does not bring it back
        scheduler.tick()
        assert hub.mailbox.get("T-001").state == M.PAUSED_QUOTA and not scheduler.active
    assert list(scheduler.watch.down) == ["gemini"]         # and the person is told of the right account
    # once in the queue again, it is its author's quota that counts
    spent.symmetric_difference_update({"agy", "claude"})
    scheduler.tick()
    assert hub.mailbox.get("T-001").state == M.QUEUED
    scheduler.tick()
    scheduler.tick()
    assert hub.mailbox.get("T-001").state == M.PAUSED_QUOTA


async def test_a_cancelled_ticket_is_not_paused(repo, monkeypatch):
    hub, scheduler = _session(repo)
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="x", author=AGY, state=M.CANCELLED))
    monkeypatch.setattr(hub.quota, "can_dispatch", lambda *a: (False, SPENT))
    with pytest.raises(Exception, match="^$"):
        await asyncio.wait_for(scheduler._wait_slot("T-001", AGY), 5)
    assert hub.mailbox.get("T-001").state == M.CANCELLED


@pytest.mark.parametrize("who", ["shadow", "closing"])
async def test_a_shadow_and_a_closing_agent_still_wait(repo, monkeypatch, who):
    hub, scheduler = _session(repo)
    state = M.REVIEW if who == "shadow" else M.MERGING
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="x", author=AGY, state=state))
    monkeypatch.setattr(hub.quota, "can_dispatch", lambda *a: (False, SPENT))
    work = asyncio.create_task(scheduler._wait_slot("T-001", AGY, **{who: True}))
    await asyncio.sleep(0.2)
    assert not work.done() and hub.mailbox.get("T-001").state == state
    work.cancel()
    await asyncio.gather(work, return_exceptions=True)


# -- 3. what an author had to be told -------------------------------------------------------------------------------

def _resumable(repo, tmp_path) -> Hub:
    """A ticket whose author has a conversation, sent back with a note and something it never got to correct."""
    hub = _project(repo, tmp_path)
    _ticket(hub)
    ticket = hub.mailbox.get("T-001")
    ticket.runs = [RunRecord(agent_id="a", role="autor", engine="claude", model="opus", session_id="sesion-1", ok=True)]
    ticket.fresh_pending = {"why": "HALLAZGO-PENDIENTE", "read": 0, "at": time.time()}
    hub.mailbox.save(ticket)
    leave_note(hub.state_dir, "T-001", "NOTA-PENDIENTE", by="maestro")
    return hub


def _still_pending(hub: Hub) -> bool:
    kept = (hub.mailbox.get("T-001").fresh_pending or {}).get("why") or ""
    return "HALLAZGO-PENDIENTE" in kept and "NOTA-PENDIENTE" in kept and pending_notes(hub.state_dir, "T-001") == 0


async def _told_again(hub: Hub, log) -> None:
    _again(hub)
    seen = len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0
    hub.argv_factory = fake_argv({"autor": "author"})
    await Scheduler(hub).run_ticket("T-001")
    text = json.loads(log.read_text(encoding="utf-8").splitlines()[seen])["text"]
    assert text.count("HALLAZGO-PENDIENTE") == 1 and text.count("NOTA-PENDIENTE") == 1
    assert "HALLAZGO-PENDIENTE" not in str(hub.mailbox.get("T-001").fresh_pending)       # that turn did take it


async def test_a_resumed_turn_that_is_cancelled_leaves_it_pending(repo, tmp_path, monkeypatch):
    log = tmp_path / "recibido.ndjson"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_SLEEP", "60")
    hub = _resumable(repo, tmp_path)
    hub.argv_factory = fake_argv({"autor": "slow"})
    turn = asyncio.create_task(Scheduler(hub).run_ticket("T-001"))
    await _until(log.exists)
    turn.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await turn
    assert _still_pending(hub)
    await _told_again(hub, log)


async def test_a_resumed_turn_that_fails_with_a_session_and_no_turns_leaves_it_pending(repo, tmp_path, monkeypatch):
    log = tmp_path / "recibido.ndjson"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_ON_RESUME", "startup")         # says its session, zero turns, and ends in error
    hub = _resumable(repo, tmp_path)
    hub.argv_factory = fake_argv({"autor": "ok"})
    failed = await Scheduler(hub).run_ticket("T-001")
    assert failed.state == M.FAILED and failed.runs[-1].session_id and failed.runs[-1].turns == 0
    assert _still_pending(hub)
    monkeypatch.delenv("FAKE_ON_RESUME")
    await _told_again(hub, log)


async def test_a_resumed_turn_that_fails_after_working_took_it(repo, tmp_path):
    hub = _resumable(repo, tmp_path)
    hub.argv_factory = fake_argv({"autor": "fail"})
    failed = await Scheduler(hub).run_ticket("T-001")
    assert failed.state == M.FAILED and failed.runs[-1].turns == 1 and failed.fresh_pending is None


# -- 6. a question under way is not one that failed -----------------------------------------------------------------

async def test_a_second_session_waits_while_another_reads_the_quota(repo, monkeypatch):
    ask = Slow(answer(0.02))
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", ask)
    one, (other, scheduler) = Hub(load_profile(repo)), _session(repo)
    one.quota.update_agy(answer(0.9))
    age(one.quota, AGY_FRESH_S + 1)
    age(other.quota, AGY_FRESH_S + 1)
    other.mailbox.create(Ticket(id="T-001", kind="research", title="mirar", author=AGY))
    assert not one.can_launch("agy", "gemini-neon")[0]
    await asyncio.sleep(0.05)                               # asked, and no answer yet
    assert ask.calls == 1 and other.can_launch("agy", "gemini-neon") == (False, READING_QUOTA)
    scheduler.tick()
    assert _held(other, scheduler) and other._quota_reading is None         # nor does it ask on its own
    ask.go.set()
    await one._quota_reading
    ok, why = other.can_launch("agy", "gemini-neon")
    assert not ok and "98%" in why and ask.calls == 1


async def test_a_question_that_failed_or_was_left_half_way_does_not_hold_anyone_for_long(repo, monkeypatch):
    ask = Slow()
    ask.data = None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", ask)
    one, other = Hub(load_profile(repo)), Hub(load_profile(repo))
    one.quota.update_agy(answer(0.9))
    age(one.quota, AGY_FRESH_S + 1)
    age(other.quota, AGY_FRESH_S + 1)
    assert not one.can_launch("agy", "gemini-neon")[0]
    await asyncio.sleep(0.05)
    one._quota_reading.cancel()                             # that orq closed: nobody will write its answer
    await asyncio.gather(one._quota_reading, return_exceptions=True)
    assert not other._agy_quota_ready() and other._quota_reading is None
    asked = other.quota.agy_tried
    path = other.quota._file()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["agy"]["tried"] = other.quota.agy_tried = asked - AGY_ASKING_S
    path.write_text(json.dumps(data), encoding="utf-8")
    assert not other._agy_quota_ready() and other._quota_reading is not None        # it asks its own
    ask.go.set()
    await other._quota_reading
    assert ask.calls == 2 and other._agy_quota_ready()      # agy does not answer: with what is known
    third = Hub(load_profile(repo))
    assert third.can_launch("agy", "gemini-neon")[0] and third._quota_reading is None
