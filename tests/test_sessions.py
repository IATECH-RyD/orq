"""Conversations with the Maestro: new, resumed, handed to another model, relieved of context,
and what orq tells a Maestro that starts without any (the project's memory and state)."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from conftest import deliver_notices, fake_argv
from textual.widgets import RichLog

from orq import cli
from orq.config import MaestroSpec, load_profile
from orq.core import events as E, memory
from orq.core.conversations import ConversationStore
from orq.core.hub import Hub
from orq.core.maestro import MAESTRO_ID, MaestroSession
from orq.core.models import AgentReq, Decision, Ticket
from orq.core.runner import AgentRun
from orq.tui.app import PICK, OrqApp
from orq.tui.screens import SessionPicker, TextScreen

SIZE = (170, 46)
OPUS = "claude:opus@high"
NEON = "agy:gemini-4-neon@high"
QWEN = "ollama:qwen3.8:27b@high"
SUMMARY = "RESUMEN-DEL-SALIENTE: la persona quiere una calculadora; T-001 está en marcha; falta revisar divide."


@pytest.fixture(autouse=True)
def no_real_quota_calls(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)
    monkeypatch.setattr("orq.tui.app.local_server_up", lambda: False)


@pytest.fixture
def heard(tmp_path, monkeypatch) -> Path:
    """File where the scripted CLIs write down every message they are sent."""
    path = tmp_path / "recibido.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(path))
    return path


def messages(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def new_hub(repo) -> tuple[Hub, list[str]]:
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "ok"})
    notes: list[str] = []
    hub.subscribe(lambda ev: notes.append(ev.summary) if ev.kind == E.STATUS and ev.data.get("orq") else None)
    return hub, notes


async def say(session: MaestroSession, text: str) -> None:
    await session.send(text)
    await session.run.wait_turn()


async def eventually(condition, timeout: float = 20.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return
        await asyncio.sleep(0.1)
    raise AssertionError("la condición no se cumplió a tiempo")


async def until(pilot, condition, timeout: float = 20.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return
        await pilot.pause(0.1)
    raise AssertionError("la condición no se cumplió a tiempo")


def plain(lines) -> str:
    return "\n".join(getattr(item, "plain", str(item)) for item in lines)


# -- new, resumed, listed ----------------------------------------------------

async def test_a_new_conversation_leaves_the_old_one_reachable(repo):
    hub, _ = new_hub(repo)
    first = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(first, "arregla la suma")
    old_session = first.session_id
    first.detach()
    await first.close()

    fresh = MaestroSession(hub, MaestroSpec.parse(OPUS), resume=False)
    assert fresh.conversation.id == "C-002" and fresh.session_id is None and not fresh.resumed
    await say(fresh, "otra cosa")
    assert fresh.run.spec.resume is None and fresh.session_id != old_session
    fresh.detach()
    await fresh.close()

    talks = hub.conversations.list()
    assert [t.id for t in talks] == ["C-002", "C-001"]                 # the most recent first
    assert [t.title for t in talks] == ["otra cosa", "arregla la suma"] and talks[1].messages == 1
    assert hub.conversations.current().id == "C-002"

    back = MaestroSession(hub, MaestroSpec.parse(OPUS), conversation="C-001")
    assert back.resumed and back.session_id == old_session
    await say(back, "sigo con la suma")
    assert back.run.spec.resume == old_session                         # the CLI's own session carries on
    assert hub.conversations.current().id == "C-001"
    assert "persona: arregla la suma" in hub.conversations.text("C-001")
    assert "otra cosa" not in hub.conversations.text("C-001")
    await back.close()


async def test_asking_twice_for_a_new_conversation_does_not_pile_up_empty_ones(repo):
    hub, _ = new_hub(repo)
    MaestroSession(hub, MaestroSpec.parse(OPUS), resume=False).detach()
    MaestroSession(hub, MaestroSpec.parse(NEON), resume=False).detach()
    talks = hub.conversations.list()
    assert len(talks) == 1 and talks[0].label() == NEON


async def test_what_an_older_orq_remembered_becomes_conversations(repo):
    hub, _ = new_hub(repo)
    hub.profile.save_session(maestro={"label": QWEN, "session_id": "sesion-qwen"},
                             maestro_sessions={QWEN: "sesion-qwen", OPUS: "sesion-opus"})
    log = [
        {"kind": "status", "agent_id": "orq", "summary": "Maestro", "data": {"orq": True, "maestro_label": QWEN, "resumed": False}},
        {"kind": "user", "agent_id": "maestro", "summary": "hola", "data": {"text": "explícame el proyecto"}},
        {"kind": "text", "agent_id": "maestro", "summary": "es", "data": {"text": "Es una calculadora."}},
    ]
    hub.log.path.write_text("\n".join(json.dumps(item) for item in log) + "\n", encoding="utf-8")
    session = MaestroSession(hub, MaestroSpec.parse(QWEN))
    assert session.resumed and session.session_id == "sesion-qwen"
    assert session.conversation.title == "explícame el proyecto"
    assert "maestro: Es una calculadora." in hub.conversations.text(session.conversation.id)
    assert sorted(t.label() for t in hub.conversations.list()) == [OPUS, QWEN]     # the other model's is kept too


# -- changing the Maestro ----------------------------------------------------

async def test_another_model_of_the_same_cli_continues_the_same_session(repo):
    hub, _ = new_hub(repo)
    session = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(session, "hola")
    first = session.session_id
    how = await session.switch(MaestroSpec.parse("claude:fable@xhigh"))
    assert "misma sesión" in how
    await say(session, "sigue")
    spec = session.run.spec
    assert (spec.resume, spec.model, spec.effort) == (first, "fable", "xhigh")
    assert len(session.conversation.stretches) == 1 and session.conversation.label() == "claude:fable@xhigh"
    assert hub.profile.load_session()["maestro"]["label"] == "claude:fable@xhigh"
    await session.close()


async def test_another_cli_starts_from_the_summary_of_the_one_that_leaves(repo, heard, monkeypatch):
    monkeypatch.setenv("FAKE_SUMMARY", SUMMARY)
    hub, notes = new_hub(repo)
    shown: list[dict] = []
    hub.subscribe(lambda ev: shown.append(ev.data) if ev.kind == E.USER and ev.agent_id == MAESTRO_ID else None)
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar divide", state="AWAITING_HUMAN", author=AgentReq(model="opus")))
    session = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(session, "haz una calculadora")
    how = await session.switch(MaestroSpec.parse(NEON))
    assert "Relevo hecho" in how and "con el resumen que dejó" in how
    assert any("pide a claude:opus@high un resumen" in note for note in notes)
    await say(session, "sigue tú")

    talk = session.conversation
    assert [s.label() for s in talk.stretches] == [OPUS, NEON] and talk.stretches[1].origin == "relevo"
    assert talk.handoff == SUMMARY and talk.handoff_from == OPUS
    assert session.run.spec.engine == "agy" and session.run.spec.resume is None
    opening = [m for m in messages(heard) if m["engine"] == "agy"][0]["text"]
    assert opening.startswith("Eres el Maestro")                       # agy gets its instructions in the message
    assert "[Relevo de orq]" in opening and "llevaba otro Maestro (claude:opus@high)" in opening
    assert opening.count("RESUMEN-DEL-SALIENTE") == 1                   # the summary travels once, not twice
    assert "persona: haz una calculadora" in opening and "maestro: respuesta 1" in opening
    assert "T-001 TE ESPERA" in opening and "orq sessions show C-001" in opening
    assert opening.endswith("sigue tú")
    # On screen the person sees what they wrote, not everything orq put in front of it.
    assert shown[-1]["text"] == "sigue tú" and shown[-1]["preamble_chars"] > 500
    assert [d.get("internal") for d in shown] == [None, "relevo", None]
    await session.close()


async def test_without_a_summary_the_last_messages_are_handed_over(repo, heard):
    hub, _ = new_hub(repo)
    session = MaestroSession(hub, MaestroSpec.parse(NEON))
    await say(session, "haz una calculadora")
    how = await session.switch(MaestroSpec.parse(OPUS))               # the scripted CLI answers "respuesta 2": no summary
    assert "sin resumen suyo" in how
    await say(session, "sigue tú")
    opening = [m for m in messages(heard) if m["engine"] == "claude"][0]["text"]
    assert "No quedó resumen del Maestro anterior" in opening
    assert "persona: haz una calculadora" in opening and "maestro: respuesta 1" in opening
    assert "respuesta 2" not in opening                                 # the failed summary is not passed off as dialogue
    await session.close()


async def test_a_change_before_anything_was_said_needs_no_handover(repo, heard):
    hub, notes = new_hub(repo)
    session = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await session.switch(MaestroSpec.parse(NEON))
    await say(session, "hola")
    assert len(session.conversation.stretches) == 1 and session.run.spec.engine == "agy"
    assert not any("Relevo" in note for note in notes)
    assert "[Relevo de orq]" not in messages(heard)[0]["text"]
    await session.close()


# -- freeing context ---------------------------------------------------------

async def test_compacting_moves_the_conversation_to_a_clean_session(repo, heard, monkeypatch):
    monkeypatch.setenv("FAKE_SUMMARY", SUMMARY)
    hub, _ = new_hub(repo)
    session = MaestroSession(hub, MaestroSpec.parse(OPUS))
    assert "nada que compactar" in await session.compact()
    await say(session, "hola")
    first = session.session_id
    done = await session.compact()
    assert "Contexto liberado" in done and session.session_id is None
    await say(session, "sigue")
    talk = session.conversation
    assert [s.origin for s in talk.stretches] == ["nueva", "compacta"] and talk.label() == OPUS
    assert session.run.spec.resume is None and session.session_id != first
    opening = messages(heard)[-1]["text"]
    assert "sesión limpia para liberar contexto" in opening and SUMMARY in opening and opening.endswith("sigue")
    await session.close()


async def test_a_local_maestro_is_relieved_before_its_window_fills(repo, monkeypatch):
    # Nothing compacts a local model's conversation, and a full window silently loses its start.
    monkeypatch.setenv("FAKE_INPUT_TOKENS", "900")
    monkeypatch.setattr("orq.adapters.ollama.loaded_context", lambda model: 1000)
    hub, notes = new_hub(repo)
    session = MaestroSession(hub, MaestroSpec.parse(QWEN))
    await say(session, "uno")
    assert session.context() == (900, 1000) and len(session.conversation.stretches) == 1
    await say(session, "dos")
    assert [s.origin for s in session.conversation.stretches] == ["nueva", "compacta"]
    assert any("lo releva a una sesión limpia" in note for note in notes)
    await session.close()


async def test_a_claude_maestro_is_only_warned_because_its_cli_compacts_itself(repo, monkeypatch):
    monkeypatch.setenv("FAKE_INPUT_TOKENS", "190000")                   # of the 200 000 the scripted CLI reports
    hub, _ = new_hub(repo)
    session = MaestroSession(hub, MaestroSpec.parse(OPUS))
    assert session.context_notice() is None
    await say(session, "uno")
    notice = session.context_notice()
    assert notice and "190k tokens" in notice and "95%" in notice and "/compactar" in notice
    assert session.context_notice() is None                              # said once
    await say(session, "dos")
    assert len(session.conversation.stretches) == 1
    await session.close()


async def test_a_session_that_cannot_be_resumed_starts_over_from_what_was_said(repo, heard, tmp_path, monkeypatch):
    marker = tmp_path / "muere"
    monkeypatch.setenv("FAKE_DIE_FILE", str(marker))
    hub, notes = new_hub(repo)
    session = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(session, "hola")
    await session.interrupt()
    marker.write_text("x", encoding="utf-8")                             # the next process dies as it starts
    await session.send("sigues ahí")
    await eventually(lambda: any(m["text"].endswith("sigues ahí") for m in messages(heard)))
    assert [s.origin for s in session.conversation.stretches] == ["nueva", "relevo"]
    assert any("No se pudo retomar la sesión" in note for note in notes)
    resent = messages(heard)[-1]["text"]
    assert "persona: hola" in resent and "maestro: respuesta 1" in resent
    await session.run.wait_turn()
    await session.close()


def recording(hub: Hub, scenario: str = "ok") -> list[str | None]:
    """The scripted CLI playing ``scenario``; returns the session each process launched from now on resumes."""
    resumed: list[str | None] = []
    fake = fake_argv({"*": scenario})
    hub.argv_factory = lambda spec: (resumed.append(spec.resume), fake(spec))[1]
    return resumed


@pytest.mark.parametrize("raw_log_kept", [True, False])
async def test_a_session_the_cli_answers_it_does_not_have_starts_over_too(repo, heard, monkeypatch, raw_log_kept):
    # Claude Code 2.1.355 does not die in silence: it delivers an error result, also with a message already written.
    # The result's event says why: the run's raw log, which rotates and is compressed, is not read for it.
    if not raw_log_kept:
        monkeypatch.setattr("orq.core.hub.AgentRun", lambda *a, raw_log, **k: AgentRun(*a, **k))
    hub, notes = new_hub(repo)
    resumed = recording(hub)
    session = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(session, "hola")
    lost = session.session_id
    await session.interrupt()
    monkeypatch.setenv("FAKE_ON_RESUME", "unknown")                      # every process that resumes says so
    hub.avisos.add("T-001 terminó")

    await session.send("sigues ahí")
    await eventually(lambda: len(session.conversation.stretches) == 2 and session.run.spec.resume is None
                     and session.run.outcome.results == 1)

    assert [s.origin for s in session.conversation.stretches] == ["nueva", "relevo"]
    assert resumed == [None, lost, None] and session.run.outcome.ok and session.session_id != lost
    assert sum("No se pudo retomar la sesión" in note for note in notes) == 1
    heard_now = [m["text"] for m in messages(heard)]
    assert len(heard_now) == 2 and heard_now[1].endswith("sigues ahí")   # once: the failed process read nothing
    assert "persona: hola" in heard_now[1] and "maestro: respuesta 1" in heard_now[1]
    assert "T-001 terminó" in heard_now[1]                               # the notice it carried goes again
    await session.close()


@pytest.mark.parametrize("spoke_before", [False, True])
async def test_a_lost_session_a_notice_finds_out_starts_over_and_hears_it(repo, heard, monkeypatch, spoke_before):
    hub, notes = new_hub(repo)
    first = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(first, "hola")
    lost = first.session_id
    if spoke_before:
        session = first
        await session.interrupt()                                       # «hola» was answered: not to be sent again
    else:
        first.detach()
        await first.close()
        session = MaestroSession(hub, MaestroSpec.parse(OPUS))          # orq reopened; nobody has written yet
        assert session.session_id == lost
    resumed = recording(hub)
    monkeypatch.setenv("FAKE_ON_RESUME", "unknown")
    hub.avisos.add("T-001 terminó")

    await deliver_notices(hub)
    await eventually(lambda: len(session.conversation.stretches) == 2)
    assert session.session_id is None and resumed == [lost]
    await deliver_notices(hub, after=0)                                 # at once, not after the wait of a failure
    await session.run.wait_turn()

    assert [s.origin for s in session.conversation.stretches] == ["nueva", "relevo"]
    assert resumed == [lost, None] and session.run.outcome.ok and session.session_id not in (None, lost)
    heard_now = [m["text"] for m in messages(heard)]
    assert len(heard_now) == 2 and heard_now[1].endswith("[aviso de orq] T-001 terminó")
    assert "persona: hola" in heard_now[1]                              # the hand-over goes with it
    assert not hub.avisos._items                                        # delivered, once
    assert sum("No se pudo retomar la sesión" in note for note in notes) == 1
    assert not any("reenvía tu mensaje" in note for note in notes)
    await session.close()


async def test_a_new_session_that_fails_too_is_not_replaced_again(repo, heard, monkeypatch):
    hub, notes = new_hub(repo)
    session = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(session, "hola")
    lost = session.session_id
    await session.interrupt()
    resumed = recording(hub, "fail")
    monkeypatch.setenv("FAKE_ON_RESUME", "unknown")
    hub.avisos.add("T-001 terminó")

    await deliver_notices(hub)
    await eventually(lambda: len(session.conversation.stretches) == 2)
    await deliver_notices(hub, after=0)
    failed = session.run
    await failed.wait_turn()
    await failed.close_input()
    await asyncio.wait_for(failed.wait(), 20)
    await deliver_notices(hub, after=60)

    assert resumed == [lost, None] and len(session.conversation.stretches) == 2
    assert [i["state"] for i in hub.avisos._items] == [None]            # kept, for later
    assert sum("No se pudo retomar la sesión" in note for note in notes) == 1
    await session.close()


async def test_a_lost_session_asked_for_its_summary_is_replaced_once(repo, heard, monkeypatch):
    hub, notes = new_hub(repo)
    session = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(session, "hola")
    await session.interrupt()
    monkeypatch.setenv("FAKE_ON_RESUME", "unknown")

    await session.compact()

    assert [s.origin for s in session.conversation.stretches] == ["nueva", "compacta"]
    assert not any("No se pudo retomar" in note for note in notes)
    await session.close()


@pytest.mark.parametrize(("said", "scenario"), [
    ("notice", "quota"),                    # out of quota
    ("notice", "fail"),                     # the model failed
    ("startup", "ok"),                      # a start that failed for something else: same result, without the reason
])
async def test_another_error_of_a_resumed_session_keeps_it(repo, heard, monkeypatch, said, scenario):
    hub, notes = new_hub(repo)
    session = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(session, "hola")
    await session.interrupt()
    resumed = recording(hub, scenario)
    monkeypatch.setenv("FAKE_ON_RESUME", said)

    await say(session, "sigues ahí")
    failed = session.run
    await failed.close_input()
    await asyncio.wait_for(failed.wait(), 20)                            # its end is when a recovery is decided

    assert failed.spec.resume and failed.outcome.results == 1 and not failed.outcome.ok
    assert len(session.conversation.stretches) == 1 and len(resumed) == 1
    assert not any("No se pudo retomar" in note for note in notes)
    await session.close()


async def test_a_turn_of_a_resumed_session_cut_by_the_person_keeps_it(repo, heard, monkeypatch):
    hub, notes = new_hub(repo)
    session = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(session, "hola")
    await session.interrupt()
    resumed = recording(hub, "slow")
    monkeypatch.setenv("FAKE_ON_RESUME", "notice")

    await session.send("algo largo")
    cut = session.run
    await eventually(lambda: any(m["text"] == "algo largo" for m in messages(heard)))
    await session.interrupt()
    await asyncio.wait_for(cut.wait(), 20)

    assert cut.spec.resume and len(session.conversation.stretches) == 1 and len(resumed) == 1
    assert not any("No se pudo retomar" in note for note in notes)
    await session.close()


# -- what a Maestro is told before the person's first words -------------------

async def test_memory_and_open_work_open_every_new_conversation(repo, heard):
    hub, _ = new_hub(repo)
    profile = hub.profile
    assert memory.add(profile, "Los tests se lanzan con   uv run pytest") == (1, True)
    assert memory.add(profile, "los tests se lanzan con uv run pytest") == (1, False)      # the same fact, said again
    assert memory.add(profile, "La rama principal es main") == (2, True)
    assert not (repo / "MEMORIA.md").exists() and profile.memory_path().parent == profile.state_dir
    hub.mailbox.create(Ticket(id="T-007", kind="research", title="mirar divide", author=AgentReq(model="opus")))
    hub.decisions.save(Decision(id="D-001", question="¿Rodar o esquivar?", options=["rodar", "esquivar"]))

    session = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(session, "hola")
    await say(session, "y ahora qué")
    first, second = (m["text"] for m in messages(heard))
    assert "## Memoria del proyecto" in first and "uv run pytest" in first and "La rama principal es main" in first
    assert "## Estado en orq ahora" in first and "T-007 EN COLA" in first and "decisión D-001 sin contestar" in first
    assert first.endswith("---\n\nhola") and second == "y ahora qué"    # told once per session, like a CLAUDE.md
    await session.close()

    assert memory.remove(profile, 1).endswith("uv run pytest") and len(memory.entries(profile)) == 1
    with pytest.raises(ValueError):
        memory.remove(profile, 9)


def test_memory_handed_to_a_small_model_keeps_the_most_recent_facts(repo):
    profile = load_profile(repo)
    for index in range(40):
        memory.add(profile, f"hecho número {index} " + "x" * 80)
    text = memory.for_prompt(profile, chars=1000)
    assert "hecho número 39" in text and "hecho número 0 " not in text and "faltan los" in text


def test_memory_can_live_in_the_repository(repo):
    (repo / "orq.toml").write_text('[project]\nmemory_file = "docs/ORQ.md"\n', encoding="utf-8")
    profile = load_profile(repo)
    memory.add(profile, "Se despliega los jueves")
    assert "Se despliega los jueves" in (repo / "docs" / "ORQ.md").read_text(encoding="utf-8")


# -- from the command line ---------------------------------------------------

def test_sessions_and_memory_commands(repo, capsys):
    where = ["-C", str(repo)]
    assert cli.main(["sessions", *where]) == 0 and "ninguna conversación" in capsys.readouterr().out
    assert cli.main(["memory", "add", "Se", "compila", "con", "make", *where]) == 0
    assert cli.main(["memory", *where]) == 0
    out = capsys.readouterr().out
    assert "1. " in out and "Se compila con make" in out and "MEMORIA.md" in out

    profile = load_profile(repo)
    store = ConversationStore(profile.state_dir / "conversations")
    talk = store.new("claude", "opus", "high")
    talk.title, talk.messages = "arregla la suma", 1
    store.save(talk)
    store.append(talk.id, E.Ev(E.USER, "x", {"text": "arregla la suma"}, agent_id="maestro"))
    store.append(talk.id, E.Ev(E.TEXT, "x", {"text": "Hecho: T-001."}, agent_id="maestro"))
    store.set_current(talk.id)
    assert cli.main(["sessions", *where]) == 0
    listed = capsys.readouterr().out
    assert "* C-001" in listed and "claude:opus@high" in listed and "arregla la suma" in listed
    assert cli.main(["sessions", "show", "c-001", *where]) == 0
    shown = capsys.readouterr().out
    assert "persona: arregla la suma" in shown and "maestro: Hecho: T-001." in shown and "tramo 1" in shown
    assert cli.main(["sessions", "rename", "C-001", "la", "suma", *where]) == 0
    assert store.get("C-001").title == "la suma"
    assert cli.main(["sessions", "show", "C-404", *where]) == 1
    assert cli.main(["memory", "rm", "1", *where]) == 0 and memory.entries(profile) == []


def test_say_continues_starts_or_picks_a_conversation(repo, monkeypatch, capsys):
    original = Hub.__init__

    def scripted(self, profile):
        original(self, profile)
        self.argv_factory = fake_argv({"*": "ok"})
    monkeypatch.setattr(Hub, "__init__", scripted)

    def run(*argv: str) -> int:
        return cli.main(["say", *argv, "-C", str(repo)])

    assert run("hola", "--maestro", OPUS) == 0
    assert "conversación C-001" in capsys.readouterr().out
    assert run("sigo") == 0                                             # the last Maestro and the last conversation
    assert "respuesta 1" in capsys.readouterr().out                     # a new process each time, the same session
    store = ConversationStore(load_profile(repo).state_dir / "conversations")
    assert store.get("C-001").messages == 2
    assert run("otra", "--new") == 0 and store.current().id == "C-002"
    assert run("vuelvo", "--resume", "c-001") == 0 and store.get("C-001").messages == 3
    assert run("nada", "--resume", "C-404") == 1


# -- in the interface --------------------------------------------------------

def make_app(repo, **kwargs) -> OrqApp:
    profile = load_profile(repo)
    hub = Hub(profile)
    hub.argv_factory = fake_argv({"*": "ok"})
    from orq.core.catalog import claude_choices

    kwargs.setdefault("choices", claude_choices())
    kwargs.setdefault("view", "table")
    return OrqApp(profile, hub=hub, **kwargs)


async def type_line(pilot, text: str) -> None:
    await pilot.click("#prompt")
    pilot.app.query_one("#prompt").value = text
    await pilot.press("enter")


async def test_new_sessions_and_memory_from_the_message_line(repo):
    app = make_app(repo, maestro=MaestroSpec.parse(OPUS))
    async with app.run_test(size=SIZE) as pilot:
        await type_line(pilot, "arregla la suma")
        await until(pilot, lambda: "respuesta 1" in plain(app.logs.get(MAESTRO_ID, ())))
        first = app.maestro.session_id

        await type_line(pilot, "/clear")                                # what people type out of habit
        await until(pilot, lambda: app.maestro.conversation.id == "C-002")
        text = plain(app.logs[MAESTRO_ID])
        assert "arregla la suma" not in text and "conversación nueva (C-002)" in text
        shown = "\n".join(strip.text for strip in app.query_one("#log", RichLog).lines)
        assert "conversación nueva (C-002)" in shown and "arregla la suma" not in shown     # the screen was cleared too
        await type_line(pilot, "otra cosa")
        await until(pilot, lambda: "respuesta 1" in plain(app.logs.get(MAESTRO_ID, ())))

        await type_line(pilot, "/sesiones")
        await until(pilot, lambda: isinstance(app.screen, SessionPicker))
        await pilot.press("enter")                                      # the cursor starts on the one that is not open
        await until(pilot, lambda: app.maestro.conversation.id == "C-001")
        text = plain(app.logs[MAESTRO_ID])
        assert "C-001: lo anterior de esta conversación" in text and "tú> arregla la suma" in text
        assert "otra cosa" not in text and app.maestro.session_id == first
        await type_line(pilot, "sigo")
        await until(pilot, lambda: app.maestro.run is not None and app.maestro.run.spec.resume == first)

        await type_line(pilot, "/memoria Los tests se lanzan con uv run pytest")
        await pilot.pause(0.2)
        assert memory.entries(app.profile) and "uv run pytest" in memory.entries(app.profile)[0]
        await type_line(pilot, "/memoria")
        await until(pilot, lambda: isinstance(app.screen, TextScreen))
        await pilot.press("escape")
        await type_line(pilot, "/contexto")
        await until(pilot, lambda: isinstance(app.screen, TextScreen))
        await pilot.press("escape")
        await type_line(pilot, "/renombrar La suma")
        await pilot.pause(0.2)
        assert app.hub.conversations.get("C-001").title == "La suma"
        await pilot.press("ctrl+q")


async def test_changing_maestro_mid_conversation_hands_it_over_on_screen(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SUMMARY", SUMMARY)
    app = make_app(repo, maestro=MaestroSpec.parse(OPUS))
    async with app.run_test(size=SIZE) as pilot:
        await type_line(pilot, "haz una calculadora")
        await until(pilot, lambda: "respuesta 1" in plain(app.logs.get(MAESTRO_ID, ())))
        app._set_maestro(MaestroSpec.parse(NEON))                       # what F2 does once a model is chosen
        await until(pilot, lambda: "Relevo hecho" in plain(app.logs.get(MAESTRO_ID, ())))
        text = plain(app.logs[MAESTRO_ID])
        assert "orq pide al Maestro un resumen para el relevo" in text and SUMMARY in text
        assert app.maestro_spec.label() == NEON and app.maestro.conversation.id == "C-001"
        assert len(app.maestro.conversation.stretches) == 2
        await type_line(pilot, "/compactar")
        await until(pilot, lambda: "nada que compactar" in plain(app.logs.get(MAESTRO_ID, ())).lower()
                    or "Contexto liberado" in plain(app.logs.get(MAESTRO_ID, ())))
        await pilot.press("ctrl+q")


async def test_starting_with_resume_opens_the_list_or_the_conversation(repo):
    first = make_app(repo, maestro=MaestroSpec.parse(NEON))
    async with first.run_test(size=SIZE) as pilot:
        await type_line(pilot, "hola")
        await until(pilot, lambda: "respuesta 1" in plain(first.logs.get(MAESTRO_ID, ())))
        await type_line(pilot, "/nuevo")
        await until(pilot, lambda: first.maestro.conversation.id == "C-002")
        await pilot.press("ctrl+q")
    # No model given: the conversation comes back with the Maestro that held it.
    again = make_app(repo, resume="C-001")
    async with again.run_test(size=SIZE) as pilot:
        await pilot.pause(0.3)
        assert again.maestro.conversation.id == "C-001" and again.maestro_spec.label() == NEON
        assert "tú> hola" in plain(again.logs[MAESTRO_ID])
    listing = make_app(repo, resume=PICK)
    async with listing.run_test(size=SIZE) as pilot:
        await until(pilot, lambda: isinstance(listing.screen, SessionPicker))
        await pilot.press("escape")


async def test_a_maestro_past_compact_at_goes_on_in_a_clean_session_in_a_pause(repo, heard, monkeypatch):
    """A long-lived Maestro may end up reading a large share of its window on every call."""
    import time as _time

    from orq.core.scheduler import Scheduler

    (repo / "orq.toml").write_text("[maestro]\ncompact_at = 0.3\n", encoding="utf-8")
    hub, notes = new_hub(repo)
    scheduler = Scheduler(hub)
    maestro = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(maestro, "empieza")
    asked = []

    async def compact():
        asked.append(True)
        return "hecho"

    monkeypatch.setattr(maestro, "compact_in_a_pause", compact)
    monkeypatch.setattr(maestro, "context", lambda: (420_000, 1_000_000))
    view = hub.fleet.agents["maestro"]
    view.state, view.state_since = "LISTO", _time.time() - 300
    scheduler._compact_in_a_pause()
    await asyncio.sleep(0.1)
    assert asked == [True] and any("compact_at = 0.3" in n for n in notes)
    # never while a ticket runs, nor below the share
    asked.clear()
    scheduler._compact_checked = 0.0
    monkeypatch.setattr(maestro, "context", lambda: (200_000, 1_000_000))
    scheduler._compact_in_a_pause()
    await asyncio.sleep(0.1)
    assert asked == []
    maestro.detach()
    await maestro.close()
