"""What the phone is told about waiting (T-107): when each permission runs out, and what holds each ticket and since
when, also in the states whose ``waiting_for`` says nothing."""

from __future__ import annotations

import pytest
from test_rc import bridge_for

from orq.core import locks, models as M, permissions
from orq.core.models import AgentReq, Decision, Ticket, Wait
from orq.rc.bridge import ticket_full, ticket_summary, wait_view


@pytest.fixture(autouse=True)
def no_real_quota_calls(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)
    monkeypatch.setattr("orq.tui.app.local_server_up", lambda: False)


def ticket(id: str, state: str, **extra) -> Ticket:
    return Ticket(id=id, kind="implement", title="Multiplicar", author=AgentReq(model="sonnet"), state=state, **extra)


async def test_a_permission_travels_with_the_hour_it_runs_out_and_a_question_without(repo):
    bridge, _wire, _host = bridge_for(repo)
    bridge.hub.decisions.save(Decision(id="D-001", question="¿Qué resolución?", created=1_000_000.0))
    bridge.hub.decisions.save(Decision(id="D-002", question="autor pide usar Bash: npm pack", kind="permiso", created=1_000_060.0))
    question, permission = bridge.parts()["decisions"]
    assert "expires" not in question
    assert permission["expires"] == 1_000_060.0 + permissions.WAIT_S
    bridge.hub.permissions.wait_s = 90          # it is the time the permission really waits
    assert bridge.parts()["decisions"][1]["expires"] == 1_000_150.0


@pytest.mark.parametrize("state, wait, text", [
    (M.QUEUED, Wait(kind="seat", why="ya hay 2 agentes en marcha", since=100.0), "Espera plaza: ya hay 2 agentes en marcha"),
    ("REVIEW", Wait(kind="quota", why="Gemini sin margen", since=100.0, role="revisor"),
     "Espera cuota para lanzar revisor: Gemini sin margen"),
    ("PAUSED_QUOTA", Wait(kind="quota", why="ventana de 5h agotada", since=100.0), "Espera cuota: ventana de 5h agotada"),
    (M.QUEUED, Wait(kind="disk", why="quedan 2 GB", since=100.0), "Espera sitio en disco: quedan 2 GB"),
    (M.QUEUED, Wait(kind="card", why="la usa otro", since=100.0), "Espera la tarjeta gráfica: la usa otro"),
    ("MERGING", Wait(kind="batch", why="antes va T-001", since=100.0), "Espera su turno en el lote: antes va T-001"),
    (M.QUEUED, Wait(kind="after", why="T-001", since=100.0), "Espera a T-001"),
])
def test_what_holds_a_ticket_goes_in_words_and_with_its_hour(repo, state, wait, text):
    held = ticket("T-002", state)
    held.wait = wait                            # after the state: a change of state takes it away
    summary = ticket_summary(held, repo, files=0)
    assert summary["wait"] == {"kind": wait.kind, "text": text, "since": 100.0}


def test_nothing_holding_it_is_said_too_so_that_an_old_reason_does_not_linger(repo):
    free = ticket("T-001", M.QUEUED)
    assert ticket_summary(free, repo, files=0)["wait"] is None
    assert ticket_full(free, repo)["wait"] is None


def test_after_another_ticket_without_a_scheduler_has_no_hour(repo):
    held = ticket("T-002", M.QUEUED, after=["T-001"])
    held.waits_on = ["T-001"]
    assert wait_view(held) == {"kind": "after", "text": "Espera a T-001", "since": None}


async def test_an_agent_in_the_queue_of_a_lock_is_said_on_its_ticket(repo, monkeypatch):
    bridge, _wire, _host = bridge_for(repo)
    bridge.hub.mailbox.create(ticket("T-001", "AUTHORING"))
    bridge.hub.mailbox.create(ticket("T-002", M.DONE))
    entry = locks.Entry(names=["adb"], holder="T-001", since=200.0, ticket="T-001")
    queued = locks.Wait(entry, "adb", 2)
    monkeypatch.setattr(locks, "ticket_waits", lambda project: {"T-001": queued, "T-002": queued})
    first, closed = bridge.parts()["tickets"]
    assert first["wait"] == {"kind": "lock", "text": f"Espera el cerrojo {locks.label('adb')} (2.º en su cola)", "since": 200.0}
    assert closed["wait"] is None               # a closed one waits for nothing


async def test_grave_findings_nobody_could_verify_are_not_ready_to_integrate(repo):
    held = ticket("T-001", M.AWAITING_HUMAN, delivered_commit="abc", verdicts=[
        {"reviewer": "claude:haiku", "round": 0, "verdict": "REQUEST_CHANGES",
         "items": [{"n": 1, "severity": "major", "citation": "no_encontrada"}]}])
    waiting = ticket_summary(held, repo, files=0)["waiting_for"]
    assert waiting["kind"] == "unverified" and "Listo" not in waiting["label"]


async def test_paused_by_quota_says_its_reason_and_keeps_the_offer_of_another_laboratory(repo, monkeypatch):
    bridge, _wire, _host = bridge_for(repo)
    paused = ticket("T-001", "PAUSED_QUOTA")
    paused.wait = Wait(kind="quota", why="ventana de 5h agotada", since=100.0)
    bridge.hub.mailbox.create(paused)
    offer = {"kind": "quota_reassign", "label": "Espera cuota de Gemini; Anthropic tiene margen",
             "action": "reassign_suggested"}
    monkeypatch.setattr(bridge, "_quota_alt", lambda t: offer)
    [summary] = bridge.parts()["tickets"]
    assert summary["waiting_for"] == offer and summary["needs_human"]
    assert summary["wait"] == {"kind": "quota", "text": "Espera cuota: ventana de 5h agotada", "since": 100.0}
    monkeypatch.setattr(bridge, "_quota_alt", lambda t: None)       # nothing to offer: the reason still goes
    [summary] = bridge.parts()["tickets"]
    assert summary["waiting_for"] is None and summary["wait"]["kind"] == "quota"
