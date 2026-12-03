"""orq watches itself (core/salud.py): idle or long locks, stuck integrations, processes that outlive their result."""

from __future__ import annotations

import time

from orq.config import load_profile
from orq.core import locks, models as M, salud
from orq.core.hub import Hub
from orq.core.models import Ticket


def test_a_lock_held_by_a_ticket_that_does_nothing_with_it_is_pointed_out(repo):
    profile = load_profile(repo)
    hub = Hub(profile)
    hub.mailbox.create(Ticket(id="T-005", title="un documento", state=M.AWAITING_HUMAN))
    locks.reserve("unity", f"orq {profile.name} T-005", "T-005 cierre")
    try:
        problems = salud.outside_checks(hub.state_dir, profile.name)
        assert any("«unity»" in p.text and "T-005" in p.text for p in problems)
    finally:
        locks.release("unity")
    locks.reserve("phone", "ci", "pruebas en el teléfono")
    try:
        later = time.time() + salud.LOCK_LONG_S + 60
        assert any("«phone»" in p.text and "min tomado por ci" in p.text for p in salud.outside_checks(hub.state_dir, profile.name, later))
        assert salud.outside_checks(hub.state_dir, profile.name) == []
    finally:
        locks.release("phone")


def test_an_integration_that_takes_far_longer_than_usual_is_pointed_out(repo):
    profile = load_profile(repo)
    hub = Hub(profile)
    ticket = Ticket(id="T-005", title="x", state=M.MERGING)
    ticket.history.append(M.HistoryItem(state=M.MERGING, note="integrando"))
    ticket.merge_steps = [{"key": "agent", "label": "Agente de cierre", "state": "run"}]
    hub.mailbox.create(ticket)
    later = time.time() + salud.MERGE_DEFAULT_S + 60
    [problem] = salud.outside_checks(hub.state_dir, profile.name, later)
    assert "T-005 lleva" in problem.text and "Agente de cierre" in problem.text


def test_each_problem_is_said_once():
    watch = salud.Watch(every=0)
    first = [salud.Problem("a", "uno")]
    assert watch.new(first) == first and watch.new(first) == []
    assert watch.new(first + [salud.Problem("b", "dos")]) == [salud.Problem("b", "dos")]
