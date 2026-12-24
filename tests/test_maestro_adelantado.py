"""A change of model or effort within one CLI opens the next process at once, without sending it anything, and the
next message finds it: core/maestro.py ``_open_ahead``."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import pytest
from conftest import fake_argv

from orq.config import MaestroSpec, load_profile
from orq.core import events as E
from orq.core.fleet import IDLE
from orq.core.hub import Hub
from orq.core.maestro import MAESTRO_ID, MaestroSession

OPUS = "claude:opus@high"
MEDIUM = "claude:opus@medium"
SONNET = "claude:sonnet@low"


@pytest.fixture
def heard(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "recibido.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(path))
    return path


def texts(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [json.loads(line)["text"] for line in path.read_text(encoding="utf-8").splitlines()]


class Rig:
    """A hub on the scripted CLI that keeps what was launched and what orq said by itself."""

    def __init__(self, repo, spec: str = OPUS) -> None:
        self.hub = Hub(load_profile(repo))
        self.launched: list = []
        self.broken = False
        fake = fake_argv({"*": "ok"})

        def argv(run_spec):
            self.launched.append(run_spec)
            return ["orq-no-existe-este-programa"] if self.broken else fake(run_spec)

        self.hub.argv_factory = argv
        self.notes: list[str] = []
        self.results: list = []
        self.hub.subscribe(self._on_event)
        self.session = MaestroSession(self.hub, MaestroSpec.parse(spec))

    def _on_event(self, ev) -> None:
        if ev.kind == E.STATUS and ev.data.get("orq"):
            self.notes.append(ev.summary)
        if ev.kind == E.RESULT and ev.agent_id == MAESTRO_ID:
            self.results.append(ev)

    async def say(self, text: str) -> None:
        await self.session.send(text)
        await asyncio.wait_for(self.session.run.wait_turn(), 30)

    async def switch(self, spec: str) -> str:
        return await self.session.switch(MaestroSpec.parse(spec))

    @property
    def view(self):
        return self.hub.fleet.agents[MAESTRO_ID]


async def eventually(condition, timeout: float = 20.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("la condición no se cumplió a tiempo")


def launches(rig: Rig) -> list[tuple]:
    return [(s.model, s.effort, s.resume) for s in rig.launched]


async def test_the_change_opens_the_next_process_without_sending_it_anything(repo, heard):
    rig = Rig(repo)
    await rig.say("hola")
    first, old = rig.session.session_id, rig.session.run

    how = await rig.switch(MEDIUM)

    assert "misma sesión" in how and "no se pierde nada" in how
    assert launches(rig) == [("opus", "high", None), ("opus", "medium", first)]     # already, before any message
    ahead = rig.session._ahead
    assert ahead.running and rig.session.run is None and not rig.session.busy and not old.running
    assert rig.view.state == IDLE and rig.view.effort == "medium"
    assert len(texts(heard)) == 1                                                   # nothing went to the model

    await rig.say("sigue")
    assert rig.session.run is ahead and len(rig.launched) == 2                      # the one that was waiting
    assert texts(heard)[1:] == ["sigue"] and len(rig.results) == 2
    assert len(rig.session.conversation.stretches) == 1
    await rig.session.close()


async def test_a_message_that_arrives_while_it_still_starts_is_delivered_once(repo, heard, monkeypatch):
    rig = Rig(repo)
    await rig.say("hola")
    monkeypatch.setenv("FAKE_START_SLEEP", "1.5")

    await rig.switch(MEDIUM)
    await rig.say("sin esperar")

    assert len(rig.launched) == 2 and texts(heard)[1:] == ["sin esperar"]
    assert rig.session.run.outcome.ok and rig.view.state == IDLE
    await rig.session.close()


async def test_a_message_sent_while_the_change_is_being_made_is_delivered_once(repo, heard):
    rig = Rig(repo)
    await rig.say("hola")
    first = rig.session.session_id

    await asyncio.gather(rig.switch(MEDIUM), rig.session.send("a la vez"))
    await asyncio.wait_for(rig.session.run.wait_turn(), 30)

    assert launches(rig)[1:] == [("opus", "medium", first)]
    assert texts(heard)[1:] == ["a la vez"] and len(rig.results) == 2
    await rig.session.close()


@pytest.mark.parametrize("together", [False, True])
async def test_two_changes_in_a_row_leave_one_process_and_no_failure(repo, heard, monkeypatch, together):
    rig = Rig(repo)
    await rig.say("hola")
    first = rig.session.session_id
    exits: list = []
    rig.hub.subscribe(lambda ev: exits.append(ev.data) if ev.kind == E.EXIT else None)
    monkeypatch.setenv("FAKE_START_SLEEP", "0.5")                               # the first is still starting

    if together:
        await asyncio.gather(rig.switch(MEDIUM), rig.switch(SONNET))
    else:
        await rig.switch(MEDIUM)
        await rig.switch(SONNET)

    assert launches(rig)[1:] == [("opus", "medium", first), ("sonnet", "low", first)]
    assert rig.session._ahead.running and rig.view.state == IDLE
    await rig.say("sigue")
    assert len(rig.launched) == 3 and texts(heard)[1:] == ["sigue"]
    assert all(data["ok"] for data in exits)                                    # neither end counted as a failure
    assert not any("No se pudo retomar" in n or "sin usarse" in n for n in rig.notes)
    assert len(rig.session.conversation.stretches) == 1
    await rig.session.close()


async def test_a_change_waits_for_the_turn_under_way(repo, heard, monkeypatch):
    rig = Rig(repo)
    rig.hub.argv_factory = lambda spec: (rig.launched.append(spec), fake_argv({"*": "slow"})(spec))[1]
    monkeypatch.setenv("FAKE_SLEEP", "1.5")
    await rig.session.send("algo largo")
    working = rig.session.run

    changing = asyncio.create_task(rig.switch(MEDIUM))
    await asyncio.sleep(0.3)
    assert len(rig.launched) == 1 and working.busy
    await changing

    assert working.outcome.ok and working.outcome.results == 1 and len(rig.launched) == 2
    await rig.session.close()


async def test_a_start_that_fails_leaves_the_next_message_to_open_it(repo, heard):
    rig = Rig(repo)
    await rig.say("hola")
    rig.broken = True

    how = await rig.switch(MEDIUM)

    assert "misma sesión" in how and rig.session.run is None and rig.session._ahead is None
    assert any("próximo mensaje" in n for n in rig.notes)
    rig.broken = False
    await rig.say("sigue")
    assert texts(heard)[1:] == ["sigue"] and rig.session.run.outcome.ok
    await rig.session.close()


async def test_a_process_that_dies_before_any_message_resends_nothing(repo, heard, monkeypatch, tmp_path):
    rig = Rig(repo)
    await rig.say("hola")
    first = rig.session.session_id
    die = tmp_path / "muere"
    die.write_text("", encoding="utf-8")
    monkeypatch.setenv("FAKE_DIE_FILE", str(die))

    await rig.switch(MEDIUM)
    await eventually(lambda: rig.session._ahead is None)

    assert any("sin usarse" in n for n in rig.notes)
    assert len(rig.launched) == 2 and len(texts(heard)) == 1                    # no recovery, nothing sent again
    assert len(rig.session.conversation.stretches) == 1 and rig.session.session_id == first
    await rig.say("sigue")
    assert launches(rig)[2] == ("opus", "medium", first) and texts(heard)[1:] == ["sigue"]
    await rig.session.close()


async def test_a_session_it_says_it_cannot_resume_is_not_used(repo, heard, monkeypatch):
    rig = Rig(repo)
    await rig.say("hola")
    monkeypatch.setenv("FAKE_ON_RESUME", "unknown")
    await rig.switch(MEDIUM)
    ahead = rig.session._ahead
    await eventually(lambda: not ahead.running and rig.session._ahead is None)
    monkeypatch.delenv("FAKE_ON_RESUME")

    await rig.say("sigue")

    assert rig.session.run is not ahead and len(rig.launched) == 3
    assert texts(heard)[1:] == ["sigue"] and rig.session.run.outcome.ok
    await rig.session.close()


async def test_what_it_says_by_itself_on_resume_is_no_turn_of_the_conversation(repo, heard, monkeypatch):
    rig = Rig(repo)
    await rig.say("hola")
    turns = rig.session.stretch.turns
    monkeypatch.setenv("FAKE_ON_RESUME", "notice")

    await rig.switch(MEDIUM)
    ahead = rig.session._ahead
    await eventually(lambda: ahead.outcome.results == 1)

    assert rig.session.stretch.turns == turns and len(texts(heard)) == 1
    await rig.say("sigue")
    assert rig.session.run is ahead and ahead.outcome.results == 1 and ahead.outcome.ok
    assert texts(heard)[1:] == ["sigue"]
    await rig.session.close()


async def test_closing_or_leaving_the_conversation_ends_the_waiting_process(repo, heard):
    rig = Rig(repo)
    await rig.say("hola")
    await rig.switch(MEDIUM)
    ahead = rig.session._ahead

    rig.session.detach()
    await rig.session.close()

    assert not ahead.running and ahead.outcome.ok and rig.session._ahead is None


@pytest.mark.parametrize("leave", ["close", "detach"])
async def test_nothing_is_opened_for_a_conversation_left_while_it_was_changing(repo, heard, monkeypatch, leave):
    rig = Rig(repo)
    rig.hub.argv_factory = lambda spec: (rig.launched.append(spec), fake_argv({"*": "slow"})(spec))[1]
    monkeypatch.setenv("FAKE_SLEEP", "1")
    await rig.session.send("algo largo")

    changing = asyncio.create_task(rig.switch(MEDIUM))
    await asyncio.sleep(0.2)
    if leave == "detach":
        rig.session.detach()
    else:
        await rig.session.close()
    await changing

    assert len(rig.launched) == 1 and rig.session._ahead is None
    await rig.session.close()


async def test_a_local_model_without_a_process_does_not_take_the_card_ahead(repo, heard):
    rig = Rig(repo, "ollama:qwen3.8:27b@high")
    await rig.say("hola")
    await rig.session._stop_process()

    await rig.switch("ollama:qwen3.8:27b@low")

    assert len(rig.launched) == 1 and rig.session._ahead is None
    await rig.say("sigue")
    await rig.switch("ollama:qwen3.8:27b@medium")                               # with one: it already had the card
    assert rig.session._ahead is not None
    await rig.session.close()


async def test_another_engine_is_handed_over_as_before(repo, heard):
    rig = Rig(repo)
    await rig.say("hola")

    await rig.switch("agy:gemini-4-neon@high")

    assert rig.session._ahead is None and rig.session.run is None
    await rig.session.close()
