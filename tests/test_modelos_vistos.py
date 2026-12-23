"""The version ``orq models`` shows for a Claude alias is that of the last model seen answering it (core/catalog.py)."""

from __future__ import annotations

import asyncio
import shutil

import pytest
from conftest import fake_argv

from orq import cli
from orq.config import DEFAULT_LADDERS, load_profile
from orq.core import catalog, events as E, exploracion as X
from orq.core.events import Ev
from orq.core.hub import Hub
from orq.core.maestro import MAESTRO_ID, MaestroSession
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler


def _labels() -> dict[str, str]:
    return {choice.model: choice.label for choice in catalog.claude_choices()}


async def _run(repo, monkeypatch, asked: str, answered: str, ticket_id: str) -> Hub:
    """One research ticket of ``claude:asked`` whose run reports ``answered`` as its model."""
    monkeypatch.setenv("FAKE_MODEL", answered)
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"investigador": "ok"})
    hub.mailbox.create(Ticket(id=ticket_id, kind="research", title="mirar", brief="mira",
                              author=AgentReq(model=asked, role="investigador")))
    await Scheduler(hub).run_ticket(ticket_id)
    if hub._tasks:
        await asyncio.wait(hub._tasks, timeout=30)          # the run is accounted in a task of its own
    return hub


def test_an_alias_never_seen_shows_no_version(repo, monkeypatch, capsys):
    assert _labels() == {"fable": "Claude Fable", "opus": "Claude Opus", "sonnet": "Claude Sonnet",
                         "haiku": "Claude Haiku"}
    monkeypatch.setattr(catalog, "cached_agy_models", lambda *a, **k: [("x-high", "X (High)")])
    monkeypatch.setattr(catalog, "ollama_choices", lambda: [])
    monkeypatch.setattr(catalog, "signed_out", lambda engines: set())
    assert cli.main(["models", "-C", str(repo)]) == 0
    [line] = [x for x in capsys.readouterr().out.splitlines() if "claude:sonnet " in x]
    assert "Claude Sonnet " in line and not any(char.isdigit() for char in line)


def test_after_a_run_that_answered_with_5_6_the_alias_says_5_6_and_it_is_kept(repo, monkeypatch, capsys):
    hub = asyncio.run(_run(repo, monkeypatch, "sonnet", "claude-sonnet-5-6", "T-001"))
    assert _labels()["sonnet"] == "Claude Sonnet 5.6" and _labels()["opus"] == "Claude Opus"
    shutil.rmtree(hub.state_dir / "logs" / "runs")           # kept in orq's data folder, not read again from the log
    assert _labels()["sonnet"] == "Claude Sonnet 5.6"
    monkeypatch.setattr(catalog, "cached_agy_models", lambda *a, **k: [("x-high", "X (High)")])
    monkeypatch.setattr(catalog, "ollama_choices", lambda: [])
    monkeypatch.setattr(catalog, "signed_out", lambda engines: set())
    assert cli.main(["models", "-C", str(repo)]) == 0
    assert "Claude Sonnet 5.6" in capsys.readouterr().out


async def test_the_newest_answer_counts_and_a_run_asked_by_its_full_id_says_nothing_of_the_alias(repo, monkeypatch):
    await _run(repo, monkeypatch, "opus", "claude-opus-5-5", "T-001")
    assert _labels()["opus"] == "Claude Opus 5.5"
    await _run(repo, monkeypatch, "opus", "claude-opus-5-6[1m]", "T-002")
    assert _labels()["opus"] == "Claude Opus 5.6"
    await _run(repo, monkeypatch, "claude-opus-4-8", "claude-opus-4-8", "T-003")
    assert _labels()["opus"] == "Claude Opus 5.6"


@pytest.mark.parametrize("model_id, shown", [("claude-haiku-5-5-20260101", "5.5"), ("claude-haiku-6-20270101", "6"),
                                             ("claude-fake", None), ("claude-sonnet-5-6", None)])
def test_what_an_id_says_of_an_alias(model_id, shown):
    catalog.record_claude_model("haiku", model_id)
    assert _labels()["haiku"] == (f"Claude Haiku {shown}" if shown else "Claude Haiku")


def test_the_maestros_start_is_seen_at_once(repo):
    hub = Hub(load_profile(repo))
    maestro = MaestroSession(hub, catalog_spec("sonnet"))
    maestro._on_event(Ev(E.INIT, "sesión", {"model": "claude-sonnet-5-6"}, agent_id=MAESTRO_ID))
    assert _labels()["sonnet"] == "Claude Sonnet 5.6"


def catalog_spec(model: str):
    from orq.config import MaestroSpec

    return MaestroSpec(engine="claude", model=model)


def test_nothing_depends_on_the_number():
    assert catalog.model_problem("claude", "claude-sonnet-5-6") is None
    assert catalog.model_tag("claude-sonnet-5-6", "high") == "sonnet high"
    assert X.next_rung(DEFAULT_LADDERS, "claude:claude-opus-5-6@high") == "claude:opus@medium"
    assert X.below_top(DEFAULT_LADDERS, "claude:claude-opus-5-6@medium") == "claude:sonnet@high"
