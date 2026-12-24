"""The picture of the conversation and the notice of an answer (T-098): the transcript is not read again while it
does not change nor in the session's loop when it is big, the picture ranks its lines as the web does, and orq's
own turns answer nobody. The web's side of the same cases: relay/test/web-foto.test.ts."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from orq.core import events as E
from orq.core.events import Ev
from orq.core.maestro import MAESTRO_ID, REGISTRO
from orq.rc.bridge import BIG_READ, EVENTS_KEPT, SNAPSHOT_BYTES, conversation_window, fit_conversation, ranks

from test_chat_limpio import Talk, ended, moments, replies, said
from test_rc import bridge_for

CASES = json.loads((Path(__file__).parent / "rango_casos.json").read_text(encoding="utf-8"))


def event(kind: str, data: dict, parent: str = "", ts: float = 0.0) -> Ev:
    return Ev(kind, "", data, agent_id=MAESTRO_ID, parent=parent, ts=ts)


def test_the_picture_ranks_each_line_as_the_web_does():
    for case in CASES:
        events = [event(e["kind"], e["data"], e.get("parent", "")) for e in case["events"]]
        assert ranks(events) == case["ranks"], case["name"]


# -- what the chat shows stays in the picture ----------------------------------------------------------------------

def test_publications_and_failed_turns_are_not_pushed_out_by_orders(repo):
    talk = Talk(repo)
    card = talk.write(E.STATUS, {"orq": True, "artifact": {"id": "A-001", "version": 1, "name": "x.md"}}, "orq")
    failed = talk.write(E.RESULT, {"ok": False, "error": "sin cuota"})
    talk.orders(EVENTS_KEPT + 30)
    assert moments(talk.picture())[:2] == moments([card, failed])
    talk.close()
    # and when the picture does not fit, the orders go before them
    events = [event(E.RESULT, {"ok": False, "error": "x"}, ts=1), *(event(E.TOOL_START, {"id": "t"}, ts=2) for _ in range(9))]
    window, rank = conversation_window(events)
    views = [{"ts": e.ts, "pad": "x" * 100} for e in window]
    assert [v["ts"] for v in fit_conversation(views, rank, 300)] == [1, 2]


def test_an_opening_and_a_hand_over_in_force_come_with_the_last_events(repo):
    for internal, answer in (("apertura", "Listo."), ("relevo", "Resumen para quien siga.")):
        talk = Talk(repo)
        request = talk.write(E.USER, {"text": "lo de orq", "internal": internal})
        talk.write(E.USER, {"text": "[aviso de orq] T-001", "internal": "aviso"})
        if internal == "apertura":
            talk.me("/goal que pase todo")          # the person's message does not end an opening
        talk.orders(EVENTS_KEPT - 1)
        answered = talk.maestro(answer)
        shot = talk.picture()
        assert request.ts in moments(shot), internal
        assert answered.ts in moments(shot), internal
        talk.close()
    # once its turn ended it explains nothing any more
    talk = Talk(repo)
    old = talk.write(E.USER, {"text": "lo de orq", "internal": "apertura"})
    talk.write(E.RESULT, {"ok": True})
    talk.orders(EVENTS_KEPT)
    assert old.ts not in moments(talk.picture())
    talk.close()


def test_the_ready_of_an_opening_is_left_out_before_its_request():
    events = [event(E.USER, {"text": "lo de orq", "internal": "apertura"}, ts=1),
              event(E.TEXT, {"text": "Listo."}, ts=2)]
    window, rank = conversation_window(events)
    views = [{"ts": e.ts} for e in window]
    assert [v["ts"] for v in fit_conversation(views, rank, 12)] == [1]


# -- reading the transcript ----------------------------------------------------------------------------------------

def spy(talk: Talk, monkeypatch) -> list[tuple[int, int, bool]]:
    """Every read of the transcript: where it started, where it ended and whether it ran in the loop's thread."""
    reads: list[tuple[int, int, bool]] = []
    store = talk.hub.conversations
    real, main = store.read_from, threading.current_thread()

    def read_from(conversation_id, offset, feed):
        end = real(conversation_id, offset, feed)
        reads.append((offset, end, threading.current_thread() is main))
        return end

    def whole(*args, **kwargs):
        raise AssertionError("la foto no lee la transcripción entera")

    monkeypatch.setattr(store, "read_from", read_from)
    monkeypatch.setattr(store, "events", whole)
    return reads


def test_a_transcript_that_does_not_change_is_not_read_again(repo, monkeypatch):
    talk = Talk(repo)
    talk.me("hola")
    talk.orders(50)
    reads = spy(talk, monkeypatch)
    first = talk.picture()
    assert talk.picture() == first and talk.picture() == first
    assert len(reads) == 1
    size = reads[0][1]
    answer = talk.maestro("Hola.")
    assert talk.picture()[-1]["ts"] == answer.ts
    assert [read[0] for read in reads] == [0, size]             # only what was added
    # a line still being written waits for its end
    path = talk.hub.conversations.transcript_path(talk.session.conversation.id)
    line = said("A medias.").to_json()
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(line[:20])
    assert talk.picture()[-1]["ts"] == answer.ts
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(line[20:] + "\n")
    assert talk.picture()[-1]["data"]["text"] == "A medias."
    talk.close()


async def test_a_big_transcript_is_read_off_the_loop_and_then_sent(repo, monkeypatch):
    talk = Talk(repo)
    talk.me("el primero")
    for _ in range(BIG_READ // 4000 + 5):
        talk.write(E.TOOL_START, {"id": "t", "name": "Bash", "input": {"command": "x" * 4000}})
    reads = spy(talk, monkeypatch)
    bridge, wire = talk.bridge, talk.wire
    bridge.watchers = {"aaaaaaaaaaaa"}
    bridge.send_snapshot("*")
    bridge.send_snapshot("aaaaaaaaaaaa")                        # asked again while it is being read
    assert not wire.of("snapshot") and not reads
    await bridge._reading
    assert [(to, m["t"]) for to, m in wire.sent if m["t"] == "snapshot"] == [("*", "snapshot"), ("aaaaaaaaaaaa", "snapshot")]
    assert [read[2] for read in reads] == [False]               # once, and in a thread
    events = wire.of("snapshot")[0]["conversation"]["events"]
    assert events[0]["data"]["text"] == "el primero"
    assert len(json.dumps(wire.of("snapshot")[0], ensure_ascii=False).encode("utf-8")) <= SNAPSHOT_BYTES
    # read once: what comes next is sent at once
    bridge.send_snapshot("*")
    assert len(wire.of("snapshot")) == 3 and len(reads) == 1
    talk.close()


async def test_the_clock_does_not_read_a_big_transcript_in_the_loop_either(repo, monkeypatch):
    talk = Talk(repo)
    talk.me("el primero")
    for _ in range(BIG_READ // 4000 + 5):
        talk.write(E.TOOL_START, {"id": "t", "name": "Bash", "input": {"command": "x" * 4000}})
    reads = spy(talk, monkeypatch)
    talk.bridge.watchers, talk.bridge.online = {"aaaaaaaaaaaa"}, True
    talk.bridge.tick(2_000_000_000)
    assert not reads and not talk.wire.of("conversation") and not talk.wire.of("snapshot")
    await talk.bridge._reading
    assert len(talk.wire.of("snapshot")) == 1 and [read[2] for read in reads] == [False]
    talk.close()


# -- the notice of an answer ---------------------------------------------------------------------------------------

def asked(text: str, internal: str = "") -> Ev:
    return event(E.USER, {"text": text, **({"internal": internal} if internal else {})})


def waiting(repo):
    bridge, wire, host = bridge_for(repo)
    bridge._owes_reply = True
    return bridge, wire, host.hub


async def test_a_result_without_text_tells_what_was_said_or_nothing(repo):
    bridge, wire, hub = waiting(repo)
    hub.emit(said(f"{REGISTRO} nada para ti"))
    hub.emit(ended(""))
    hub.emit(ended(""))
    assert replies(wire) == [] and bridge._owes_reply
    hub.emit(said("Ya está encargado."))
    hub.emit(ended(""))
    assert replies(wire) == ["Ya está encargado."] and not bridge._owes_reply
    bridge.close()


async def test_a_failed_turn_is_told_even_with_nothing_said(repo):
    bridge, wire, hub = waiting(repo)
    hub.emit(event(E.RESULT, {"ok": False, "text": ""}))
    assert replies(wire) == ["El turno terminó con error."] and not bridge._owes_reply
    bridge.close()


async def test_the_ready_of_an_opening_is_not_the_answer(repo):
    bridge, wire, hub = waiting(repo)
    hub.emit(asked("solo es contexto", "apertura"))
    hub.emit(asked("/goal que pase todo"))
    hub.emit(said("Listo."))
    hub.emit(ended("Listo."))
    assert replies(wire) == [] and bridge._owes_reply
    hub.emit(said("Objetivo cumplido."))
    hub.emit(ended("Objetivo cumplido."))
    assert replies(wire) == ["Objetivo cumplido."]
    bridge.close()


async def test_an_opening_answered_in_the_same_turn_as_the_order_still_tells(repo):
    bridge, wire, hub = waiting(repo)
    hub.emit(asked("solo es contexto", "apertura"))
    hub.emit(asked("/plan"))
    hub.emit(said("Listo."))
    hub.emit(said("Propongo tres tickets."))
    hub.emit(ended(""))
    assert replies(wire) == ["Propongo tres tickets."]
    bridge.close()


async def test_a_hand_over_summary_and_a_compaction_answer_nobody(repo):
    for internal in ("relevo", "compactar"):
        bridge, wire, hub = waiting(repo)
        hub.emit(asked("resume", internal))
        hub.emit(said("1. Quiere reservas. Resumen para quien siga."))
        hub.emit(ended("1. Quiere reservas. Resumen para quien siga."))
        assert replies(wire) == [] and bridge._owes_reply, internal
        hub.emit(asked("¿y las reservas?"))
        hub.emit(said("En marcha."))
        hub.emit(ended("En marcha."))
        assert replies(wire) == ["En marcha."], internal
        bridge.close()
