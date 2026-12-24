"""Why a ticket does not move on, kept on the ticket with its hour (models.Wait, ``Scheduler._hold``)."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from conftest import fake_argv

from orq import cli
from orq.config import load_profile
from orq.core import locks, models as M, worktrees
from orq.core.hub import Hub
from orq.core.models import AgentReq, AssetSpec, HistoryItem, ReviewReq, Ticket, Wait
from orq.core.scheduler import Scheduler
from orq.rc.bridge import ticket_summary
from orq.tui import render


def _session(repo) -> tuple[Hub, Scheduler]:
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "ok"})
    return hub, Scheduler(hub)


def _research(hub: Hub, ticket_id: str = "T-001", **kw) -> None:
    hub.mailbox.create(Ticket(id=ticket_id, kind="research", title="mirar", author=AgentReq(model="haiku", role="lector"), **kw))


def _wait(hub: Hub, ticket_id: str = "T-001") -> Wait | None:
    """What the file says, read by nobody else before."""
    raw = json.loads((hub.state_dir / "mailbox" / f"{ticket_id}.json").read_text(encoding="utf-8"))["wait"]
    return Wait(**raw) if raw else None


def _held(hub: Hub, scheduler: Scheduler, kind: str, ticket_id: str = "T-001") -> Wait:
    """Two passes: held for that reason, with the hour of the first, and without counting as a change of the ticket."""
    updated, before = hub.mailbox.get(ticket_id).updated, time.time()
    scheduler.tick()
    first = _wait(hub, ticket_id)
    assert first is not None and first.kind == kind and first.why and first.since <= time.time()
    scheduler.tick()
    assert _wait(hub, ticket_id) == first and ticket_id not in scheduler.active
    now = hub.mailbox.get(ticket_id)
    assert now.updated == updated or now.updated >= before and now.state == M.PAUSED_QUOTA
    return first


async def _goes_on(hub: Hub, scheduler: Scheduler, ticket_id: str = "T-001") -> None:
    scheduler.tick()
    assert ticket_id in scheduler.active and _wait(hub, ticket_id) is None and ticket_id not in scheduler.waiting
    await asyncio.wait_for(asyncio.gather(*scheduler.active.values()), 60)
    await hub.stop_all()


async def test_waiting_for_a_seat(repo, monkeypatch, capsys):
    hub, scheduler = _session(repo)
    _research(hub)
    real = hub.load
    monkeypatch.setattr(hub, "load", lambda engine, model: (2, 2, "de Anthropic"))
    wait = _held(hub, scheduler, "seat")
    capsys.readouterr()
    said = f"espera plaza desde {M.clock(wait.since)}: ya hay 2 agentes de Anthropic en marcha (tope 2)"
    for args in (["status"], ["ticket", "show", "T-001"], ["ticket", "list"]):
        assert cli.main([*args, "-C", str(repo)]) == 0
        assert said in capsys.readouterr().out
    assert cli.main(["ticket", "show", "T-001", "--json", "-C", str(repo)]) == 0
    assert json.loads(capsys.readouterr().out)["wait"] == {"kind": "seat", "why": wait.why, "since": wait.since, "role": ""}
    ticket = hub.mailbox.get("T-001")
    assert said in render.ticket_row(ticket)[2].plain
    assert said in [getattr(item, "plain", "") for item in render.ticket_card(ticket)]
    phone = ticket_summary(ticket, hub.state_dir)["waiting_for"]        # the bridge as it is
    assert phone == {"kind": "seat", "label": f"Espera plaza: {wait.why}", "action": "", "reason": "seat",
                     "why": wait.why, "since": wait.since}
    monkeypatch.setattr(hub, "load", real)
    await _goes_on(hub, scheduler)


async def test_waiting_for_the_card(repo, monkeypatch):
    hub, scheduler = _session(repo)
    _research(hub)
    monkeypatch.setattr(hub, "gpu_free", lambda engine: (False, "la usa Unity"))
    assert _held(hub, scheduler, "card").why == "la usa Unity"
    monkeypatch.setattr(hub, "gpu_free", lambda engine: (True, ""))
    await _goes_on(hub, scheduler)


async def test_an_asset_waits_for_the_card_in_the_queue_and_out_of_it(repo, monkeypatch):
    hub, scheduler = _session(repo)
    monkeypatch.setattr(scheduler, "_card_free_for_assets", lambda: (False, "la usa Unity"))
    for ticket_id, state in (("T-001", M.QUEUED), ("T-002", M.WAITING_LOCK)):
        hub.mailbox.create(Ticket(id=ticket_id, kind="asset", title="una silla", state=state,
                                  asset=AssetSpec(type="concept", name="SM_Silla"), history=[HistoryItem(state=state, ts=1000.0)]))
    _held(hub, scheduler, "card")
    assert _wait(hub, "T-002").kind == "card" and _wait(hub, "T-002").since == 1000.0      # since it stopped


async def test_waiting_for_quota(repo, monkeypatch):
    hub, scheduler = _session(repo)
    _research(hub)
    monkeypatch.setattr(hub.quota, "can_dispatch", lambda *a: (False, "ventana de 5h agotada"))
    assert _held(hub, scheduler, "quota").why == "ventana de 5h agotada"
    paused = hub.mailbox.get("T-001")
    assert paused.state == M.PAUSED_QUOTA and "espera cuota desde" in render.ticket_row(paused)[2].plain
    assert paused.waiting_for() is None         # the phone has its own offer there (another laboratory)
    monkeypatch.setattr(hub.quota, "can_dispatch", lambda *a: (True, ""))
    monkeypatch.setattr("orq.core.resume.auto_resume", lambda hub: False)
    scheduler.tick()
    assert _wait(hub).kind == "quota"           # there is quota, but nobody takes it back to the queue
    monkeypatch.setattr("orq.core.resume.auto_resume", lambda hub: True)
    scheduler.tick()
    assert _wait(hub) is None and hub.mailbox.get("T-001").state == M.QUEUED
    await _goes_on(hub, scheduler)


async def test_waiting_for_room_on_the_disk(repo, monkeypatch):
    hub, scheduler = _session(repo)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", author=AgentReq(model="opus", role="autor")))
    monkeypatch.setattr(worktrees, "short_of_space", lambda profile: "quedan menos de 50 GB")
    assert _held(hub, scheduler, "disk").why == "quedan menos de 50 GB"
    monkeypatch.setattr(worktrees, "short_of_space", lambda profile: "")
    await _goes_on(hub, scheduler)


async def test_waiting_for_a_lock_and_then_for_a_seat_is_one_reason_at_a_time(repo, monkeypatch):
    hub, scheduler = _session(repo)
    _research(hub, locks=["phone"])
    assert locks.reserve("phone", "a mano")[0]
    real = hub.load
    first = _held(hub, scheduler, "lock")
    assert "a mano" in first.why
    monkeypatch.setattr(hub, "load", lambda engine, model: (2, 2, "de Anthropic"))
    second = _held(hub, scheduler, "seat")
    assert second.since >= first.since and "a mano" not in second.why
    monkeypatch.setattr(hub, "load", real)
    locks.release("phone")
    await _goes_on(hub, scheduler)


async def test_waiting_for_another_ticket(repo, capsys):
    hub, scheduler = _session(repo)
    _research(hub, "T-001", state=M.ESCALATED)
    _research(hub, "T-002", after=["T-001"])
    wait = _held(hub, scheduler, "after", "T-002")
    assert wait.why == "T-001"
    capsys.readouterr()
    assert cli.main(["status", "-C", str(repo)]) == 0
    assert f"espera a T-001 desde {M.clock(wait.since)}" in capsys.readouterr().out
    hub.mailbox.transition("T-001", M.DONE)
    await _goes_on(hub, scheduler, "T-002")


def _asked(hub: Hub, ticket_id: str, **kw) -> None:
    hub.mailbox.create(Ticket(id=ticket_id, kind="implement", title="x", author=AgentReq(model="opus", role="autor"),
                              state=M.AWAITING_HUMAN, delivered_commit="abc", merge_requested=True, **kw))


async def test_waiting_for_its_turn_in_a_batch(repo, monkeypatch):
    hub, scheduler = _session(repo)
    _asked(hub, "T-001", merge_batch="L-1", merge_batch_pos=1, merge_requested_at=1.0)
    _asked(hub, "T-002", merge_batch="L-1", merge_batch_pos=2, merge_requested_at=1.0)
    _asked(hub, "T-003", merge_requested_at=2.0)
    monkeypatch.setattr(scheduler, "_guard", lambda ticket_id: asyncio.sleep(0))
    scheduler.tick()
    assert list(scheduler.active) == ["T-001"]
    wait = _wait(hub, "T-002")
    assert (wait.kind, wait.why) == ("batch", "se integra T-001")
    assert hub.mailbox.get("T-002").waiting_for()["label"] == "En cola para integrar, espera su turno en el lote: se integra T-001"
    hub.mailbox.transition("T-001", M.MERGING)
    scheduler.tick()
    assert _wait(hub, "T-002") == wait and _wait(hub, "T-003").why == "se integra T-001, del lote L-1"
    assert _wait(hub, "T-003").kind == "batch" and _wait(hub, "T-001") is None
    await asyncio.gather(*scheduler.active.values())


@pytest.mark.parametrize("kind", ["seat", "reading", "card"])
async def test_a_reviewer_that_cannot_be_launched_says_so(repo, monkeypatch, kind):
    hub, scheduler = _session(repo)
    review = ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", state=M.REVIEW,
                              author=AgentReq(model="opus", role="autor"), reviews=[review]))
    monkeypatch.setattr(hub, "_agy_quota_ready", lambda: True)
    real = {"load": hub.load, "gpu_free": hub.gpu_free}
    if kind == "seat":
        monkeypatch.setattr(hub, "load", lambda *a: (3, 3, "de Google"))
    elif kind == "reading":                         # the old figures say it is spent; the new ones are on their way
        monkeypatch.setattr(hub, "_agy_quota_ready", lambda: False)
        monkeypatch.setattr(hub.quota, "can_dispatch", lambda *a: (False, "ventana agotada"))
        kind = "quota"
    else:
        monkeypatch.setattr(hub, "gpu_free", lambda *a: (False, "la usa Unity"))
    work = asyncio.create_task(scheduler._wait_slot("T-001", review, True))
    scheduler.active["T-001"] = work
    await asyncio.sleep(0.1)
    wait = _wait(hub)
    assert (wait.kind, wait.role) == (kind, "auditor") and "para lanzar auditor desde" in wait.text()
    scheduler.tick()                                # a pass of the queue does not take it away
    assert _wait(hub) == wait and hub.mailbox.get("T-001").waiting_for()["kind"] == kind
    monkeypatch.setattr(hub, "_agy_quota_ready", lambda: True)
    monkeypatch.setattr(hub.quota, "can_dispatch", lambda *a: (True, ""))
    for name, was in real.items():
        monkeypatch.setattr(hub, name, was)
    await asyncio.wait_for(work, 20)
    assert _wait(hub) is None and not scheduler.waiting
    scheduler.active.clear()


async def test_a_shadow_reviewer_without_a_seat_holds_nothing(repo, monkeypatch):
    hub, scheduler = _session(repo)
    _research(hub, state=M.REVIEW)
    monkeypatch.setattr(hub, "can_launch", lambda *a: (False, "ya hay 2"))
    work = asyncio.create_task(scheduler._wait_slot("T-001", ReviewReq(model="haiku", role="sombra"), shadow=True))
    await asyncio.sleep(0.1)
    assert _wait(hub) is None
    work.cancel()
    await asyncio.gather(work, return_exceptions=True)


@pytest.mark.parametrize("state", [M.CANCELLED, M.PAUSED_QUOTA])
def test_any_change_of_state_takes_the_reason_away(repo, state):
    hub, _ = _session(repo)
    _research(hub, wait=Wait(kind="seat", why="ya hay 2"))
    assert _wait(hub).kind == "seat"
    hub.mailbox.transition("T-001", state, "x")
    assert _wait(hub) is None


def test_no_reason_outlives_the_orq_that_saw_it(repo):
    hub, scheduler = _session(repo)
    _research(hub, wait=Wait(kind="seat", why="ya hay 2", since=1.0))           # one that was killed left it
    hub.mailbox.create(Ticket(id="T-002", kind="research", title="x", author=AgentReq(model="haiku"), state=M.REVIEW,
                              wait=Wait(kind="quota", why="agotada", role="auditor")))
    scheduler.reconcile()
    assert _wait(hub) is None and _wait(hub, "T-002") is None
    scheduler._hold("T-001", "card", "la usa Unity")
    scheduler.leave_queue()                         # and one that closes takes its own away
    assert _wait(hub) is None


def test_a_reason_saved_again_from_an_older_copy_goes_in_the_next_pass(repo, monkeypatch):
    hub, scheduler = _session(repo)
    _research(hub, state=M.ESCALATED, wait=Wait(kind="seat", why="ya hay 2"))
    scheduler.tick()
    assert _wait(hub) is None


# -- «Listo para integrar» only when it is ---------------------------------------------------------------------------

def _verdict(verdict: str, citation: str, severity: str = "major", reviewer: str = "agy:x", **item) -> dict:
    return {"reviewer": reviewer, "round": 0, "verdict": verdict, "findings": 1, "verified": int(citation == "ok"),
            "items": [{"n": 1, "severity": severity, "citation": citation, "problem": "p", **item}]}


@pytest.mark.parametrize("verdicts, kind", [
    ([_verdict("REQUEST_CHANGES", "no_encontrada")], "unverified"),
    ([_verdict("REQUEST_CHANGES", "no_encontrada", "minor")], "ready"),
    ([_verdict("REQUEST_CHANGES", "no_encontrada", resolved={"why": "no aplica"})], "ready"),
    ([_verdict("APPROVE", "no_encontrada")], "ready"),
    ([_verdict("REQUEST_CHANGES", "no_encontrada"), _verdict("APPROVE", "ok", "minor")], "ready"),      # it said so later
    ([_verdict("REQUEST_CHANGES", "no_encontrada"), _verdict("APPROVE", "ok", "minor", "claude:y")], "unverified"),
])
def test_changes_asked_for_without_a_verified_citation_are_not_ready(repo, capsys, verdicts, kind):
    hub, _ = _session(repo)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", author=AgentReq(model="opus"),
                              state=M.AWAITING_HUMAN, delivered_commit="abc", verdicts=verdicts))
    ticket = hub.mailbox.get("T-001")
    label = {"unverified": "El revisor pide cambios: cita sin verificar", "ready": "Listo para integrar"}[kind]
    assert (ticket.waiting_for()["kind"], ticket.waiting_for()["label"]) == (kind, label)
    assert ticket_summary(ticket, hub.state_dir)["waiting_for"]["label"] == label
    assert label in render.ticket_inbox_line(ticket)
    assert (label in render.ticket_row(ticket)[2].plain) == (kind == "unverified")
    assert cli.main(["status", "-C", str(repo)]) == 0 and label in capsys.readouterr().out
