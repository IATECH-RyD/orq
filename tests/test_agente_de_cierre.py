"""The closing agent of an integration does not wait for a seat behind the tickets' agents (``Scheduler._can_launch``),
and any other wait of its is on the ticket and told."""

from __future__ import annotations

import asyncio

from conftest import fake_argv, git

from orq import cli
from orq.config import load_profile
from orq.core import models as M, notify, scheduler as S
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler


async def _asked(repo) -> tuple[Hub, Scheduler]:
    """A ticket delivered whose integration was asked for, in a project with a closing agent."""
    (repo / "orq.toml").write_text("[limits]\nmax_agents_per_lab = 2\n[integrate]\nagent = 'claude:haiku'\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "integrador": "ok"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", max_rounds=0,
                              author=AgentReq(model="opus", role="autor")))
    assert (await scheduler.run_ticket("T-001")).state == M.AWAITING_HUMAN
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    return hub, scheduler


def _fill(hub: Hub) -> None:
    for n in (7, 8):
        hub.fleet.register(f"T-00{n}-autor", role="autor", engine="claude", model="opus", effort=None,
                           ticket_id=f"T-00{n}", cwd=".")
    busy, cap, _ = hub.load("claude", "haiku")
    assert busy == cap == 2 and not hub.can_launch("claude", "haiku")[0]


async def test_it_starts_with_every_seat_of_its_laboratory_taken(repo):
    hub, scheduler = await _asked(repo)
    _fill(hub)
    await asyncio.wait_for(scheduler._guard("T-001"), 60)
    final = hub.mailbox.get("T-001")
    assert final.state == M.DONE and final.wait is None, final.history[-1].note
    assert [r.role for r in final.runs] == ["autor", "integrador"] and final.runs[-1].ok
    assert hub.load("claude", "haiku")[0] == 2              # the others were not touched


async def test_a_tickets_agent_still_waits_for_a_seat_whatever_its_role(repo):
    hub, scheduler = await _asked(repo)
    _fill(hub)
    req = AgentReq(model="haiku", role="integrador")        # a role of the project with that name: it is not closing
    assert not scheduler._can_launch(req)[0] and scheduler._can_launch(req, closing=True) == (True, "")


async def test_a_local_one_does_not_go_over_the_cards_top(repo, monkeypatch):
    hub, scheduler = await _asked(repo)
    monkeypatch.setattr(hub, "load", lambda engine, model: (1, 1, "locales"))
    ok, why = scheduler._can_launch(AgentReq(engine="ollama", model="qwen", role="integrador"), closing=True)
    assert not ok and "locales" in why


async def test_without_quota_the_ticket_says_it_and_the_person_hears_it_once(repo, monkeypatch):
    hub, scheduler = await _asked(repo)
    _fill(hub)
    told, events = [], []
    real_sleep = asyncio.sleep
    monkeypatch.setattr(S, "CLOSING_TELL_AFTER_S", 0.0)
    monkeypatch.setattr(notify, "send", lambda profile, event, title, body, **kw: told.append((event, title, body, kw)))
    monkeypatch.setattr(S.asyncio, "sleep", lambda s: real_sleep(min(s, 0.05)))
    hub.subscribe(lambda ev: events.append(ev) if ev.data.get("pool") == "cierre-T-001" else None)
    real = hub.quota.can_dispatch
    monkeypatch.setattr(hub.quota, "can_dispatch", lambda *a: (False, "ventana de 5h agotada"))
    task = asyncio.create_task(scheduler._guard("T-001"))
    for _ in range(600):
        await real_sleep(0.05)
        wait = hub.mailbox.get("T-001").wait
        if wait is not None and wait.role == "integrador":
            break
    ticket = hub.mailbox.get("T-001")
    assert ticket.state == M.MERGING and (ticket.wait.kind, ticket.wait.why) == ("quota", "ventana de 5h agotada")
    assert "espera cuota" in ticket.waiting_for()["label"]
    await real_sleep(0.5)
    monkeypatch.setattr(hub.quota, "can_dispatch", real)
    await asyncio.wait_for(task, 60)
    final = hub.mailbox.get("T-001")
    assert final.state == M.DONE and final.wait is None
    said = [t for t in told if t[0] == "quota"]
    assert len(said) == len(events) == 1 and "T-001" in said[0][1] and "ventana de 5h agotada" in said[0][2]
