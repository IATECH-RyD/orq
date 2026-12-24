"""The chat is only the conversation (T-068): the Maestro's log mark, what it is told about writing, and no notice
for what only went to its log. What the phone and the web show of it: relay/test/web-actividad.test.ts."""

from __future__ import annotations

import json
import re
from pathlib import Path

from orq.config import MaestroSpec, load_profile
from orq.core import events as E
from orq.core.events import Ev
from orq.core.maestro import INSTRUCTIONS, MAESTRO_ID, REGISTRO, MaestroSession, build_instructions, split_registro
from orq.rc.bridge import EVENTS_KEPT, MESSAGES_KEPT, SNAPSHOT_BYTES
from orq.tui.render import event_lines

from test_rc import bridge_for

CASES = json.loads((Path(__file__).parent / "registro_casos.json").read_text(encoding="utf-8"))


def test_the_log_lines_are_told_apart_from_what_is_for_the_person():
    for case in CASES:
        assert split_registro(case["text"]) == (case["said"], case["log"]), case["name"]


def test_the_web_client_uses_the_same_mark():
    client = (Path(__file__).parent.parent / "relay" / "web" / "actividad.js").read_text(encoding="utf-8")
    assert re.search(r"^export const REGISTRO = '(.*)';", client, re.M)[1] == REGISTRO


def test_every_maestro_is_told_to_write_only_when_the_person_must_know(repo):
    rule = INSTRUCTIONS[INSTRUCTIONS.index("\n11. "):INSTRUCTIONS.index("{extra}")].strip().format(registro=REGISTRO)
    assert len(rule.split("\n")) <= 6
    flat = " ".join(line.strip() for line in rule.split("\n"))
    assert "solo cuando deba saber, decidir o aprobar algo, cuando termines lo que pidió o cuando ella pregunte" in flat
    assert "no repitas en cada aviso el estado de lo que sigue pendiente" in flat
    assert "turno que abrió un aviso de orq y sin nada para ella" in flat
    assert f"una sola línea que empiece por «{REGISTRO} »" in flat
    profile = load_profile(repo)
    for engine in ("claude", "agy", "ollama"):
        assert rule in build_instructions(profile, engine=engine), engine


def said(text: str) -> Ev:
    return Ev(E.TEXT, text[:80], {"text": text}, agent_id=MAESTRO_ID)


def ended(text: str) -> Ev:
    return Ev(E.RESULT, "fin", {"ok": True, "text": text}, agent_id=MAESTRO_ID)


def replies(wire) -> list[str]:
    return [m["text"] for _to, m in wire.sent if m.get("t") == "notice" and m.get("event") == "reply"]


async def test_a_turn_that_only_wrote_its_log_notifies_nobody(repo):
    bridge, wire, host = bridge_for(repo)
    bridge._owes_reply = True
    host.hub.emit(said(f"{REGISTRO} Encargué T-014."))
    host.hub.emit(ended(f"{REGISTRO} Encargué T-014."))
    assert replies(wire) == []
    # the answer to what the person said is still owed, and is told when it comes, without the log
    host.hub.emit(said(f"{REGISTRO} Puse la lista al día.\nT-012 espera tu sí."))
    host.hub.emit(ended(f"{REGISTRO} Puse la lista al día.\nT-012 espera tu sí."))
    assert replies(wire) == ["T-012 espera tu sí."]
    host.hub.emit(said("Otra cosa."))
    host.hub.emit(ended("Otra cosa."))
    assert replies(wire) == ["T-012 espera tu sí."]
    bridge.close()


async def test_an_answer_before_the_last_log_line_is_still_told(repo):
    bridge, wire, host = bridge_for(repo)
    bridge._owes_reply = True
    host.hub.emit(said("Ya está encargado: T-014."))
    host.hub.emit(said(f"{REGISTRO} Puse la lista al día."))
    host.hub.emit(ended(f"{REGISTRO} Puse la lista al día."))
    assert replies(wire) == ["Ya está encargado: T-014."]
    bridge.close()


async def test_a_turn_cut_short_does_not_lend_its_words_to_the_next(repo):
    bridge, wire, host = bridge_for(repo)
    bridge._owes_reply = True
    host.hub.emit(said("A medias."))
    host.hub.emit(Ev(E.EXIT, "detenido", {"ok": False, "reason": "detenido"}, agent_id=MAESTRO_ID))
    host.hub.emit(ended(f"{REGISTRO} Puse la lista al día."))
    assert replies(wire) == []
    bridge.close()


def test_the_computer_shows_the_log_dim_and_whole():
    lines = event_lines(said(f"{REGISTRO} Encargué T-014.\n{REGISTRO} Relancé T-015."))
    assert len(lines) == 1 and "Encargué T-014. · Relancé T-015." in lines[0].plain
    assert any(span.style == "grey50" for span in lines[0].spans)
    mixed = event_lines(said(f"{REGISTRO} a\nPara ti."))
    assert "responde:" in mixed[0].plain


# -- the picture of the conversation: the last events and, however far back, the last messages ----------------------

class Talk:
    """A saved conversation written line by line, and the bridge that pictures it."""

    def __init__(self, repo) -> None:
        self.bridge, self.wire, host = bridge_for(repo)
        self.hub = host.hub
        host.maestro = self.session = MaestroSession(self.hub, MaestroSpec.parse("claude:haiku"))
        self.written: list[Ev] = []

    def write(self, kind: str, data: dict, agent_id: str = MAESTRO_ID) -> Ev:
        ev = Ev(kind, "", data, agent_id=agent_id, ts=1_800_000_000 + len(self.written))
        # the line as the transcript holds it: `append` writes what was said and run, `mark` orq's own notes
        with self.hub.conversations.transcript_path(self.session.conversation.id).open("a", encoding="utf-8") as fh:
            fh.write(ev.to_json() + "\n")
        self.written.append(ev)
        return ev

    def me(self, text: str) -> Ev:
        return self.write(E.USER, {"text": text})

    def maestro(self, text: str) -> Ev:
        return self.write(E.TEXT, {"text": text})

    def orders(self, n: int) -> None:
        for _ in range(n):
            self.write(E.TOOL_START, {"id": f"tu_{len(self.written)}", "name": "Bash", "input": {"command": "orq status"}})

    def picture(self) -> list[dict]:
        return self.bridge.snapshot()["conversation"]["events"]

    def close(self) -> None:
        self.session.detach()
        self.bridge.close()


def moments(events) -> list[float]:
    return [e["ts"] if isinstance(e, dict) else e.ts for e in events]


def test_hours_of_orders_do_not_push_the_messages_out_of_the_picture(repo):
    talk = Talk(repo)
    messages = []
    for k, write in enumerate((talk.me, talk.maestro, talk.me, talk.maestro, talk.me)):
        if k:
            talk.orders(300)
        messages.append(write(f"mensaje {k}"))
    shot = talk.picture()
    expected = sorted({*moments(messages), *moments(talk.written[-EVENTS_KEPT:])})
    assert moments(shot) == expected                         # in order, each once, and nothing else
    assert len(shot) == EVENTS_KEPT + 4                      # the fifth message is among the last 120
    assert [e["data"]["text"] for e in shot if e["kind"] in (E.USER, E.TEXT)] == [f"mensaje {k}" for k in range(5)]
    talk.close()


def test_what_counts_as_a_message_is_what_the_chat_shows(repo):
    talk = Talk(repo)
    first = talk.me("el que ya no cabe")
    said = [talk.maestro(f"mensaje {k}") for k in range(MESSAGES_KEPT - 2)]     # with the card and the next, sixty
    card = talk.write(E.STATUS, {"orq": True, "artifact": {"id": "A-001", "version": 1, "name": "x.md"}}, "orq")
    mixed = talk.maestro(f"{REGISTRO} anotado\nPara ti.")
    for _ in range(10):
        talk.maestro(f"{REGISTRO} nada que contar")
    talk.write(E.USER, {"text": "[aviso de orq] T-001", "internal": "aviso"})
    request = talk.write(E.USER, {"text": "resume", "internal": "relevo"})
    talk.maestro("Resumen para quien siga.")
    talk.write(E.RESULT, {"ok": True})
    talk.orders(EVENTS_KEPT)
    older = [e["ts"] for e in talk.picture()][:-EVENTS_KEPT]
    assert older == moments([*said, card, mixed])
    assert first.ts not in older and request.ts not in older
    # the last events may begin inside a hand-over: its request comes too, or the phone would show the summary as said
    talk.write(E.USER, {"text": "resume", "internal": "relevo"})
    asked = talk.written[-1]
    talk.maestro("Otro resumen.")
    talk.orders(EVENTS_KEPT - 1)
    assert asked.ts in moments(talk.picture())
    talk.close()


def weight(shot: dict) -> int:
    return len(json.dumps(shot, ensure_ascii=False).encode("utf-8"))


def test_sixty_long_messages_fit_and_when_they_do_not_the_orders_go_first(repo):
    talk = Talk(repo)
    for k in range(MESSAGES_KEPT):
        (talk.me if k % 2 else talk.maestro)(f"{k:02} " + "Conversación con acentos. " * 150)      # ~4000 characters
        talk.orders(10)
    talk.orders(300)
    shot = talk.bridge.snapshot()
    events = shot["conversation"]["events"]
    print(f"foto con 60 mensajes de 4000 caracteres: {weight(shot)} bytes, {len(events)} eventos")
    assert weight(shot) <= SNAPSHOT_BYTES
    assert [e["data"]["text"][:2] for e in events if e["kind"] != E.TOOL_START] == [f"{k:02}" for k in range(MESSAGES_KEPT)]
    assert sum(e["kind"] == E.TOOL_START for e in events) == EVENTS_KEPT
    talk.close()


def test_messages_too_heavy_for_a_picture_lose_the_oldest_and_keep_the_newest(repo):
    talk = Talk(repo)
    for k in range(MESSAGES_KEPT):
        talk.maestro(f"{k:02} " + "x" * 12_000)
    talk.orders(EVENTS_KEPT)
    shot = talk.bridge.snapshot()
    events = shot["conversation"]["events"]
    assert weight(shot) <= SNAPSHOT_BYTES
    assert all(e["kind"] == E.TEXT for e in events)
    kept = [int(e["data"]["text"][:2]) for e in events]
    assert kept == list(range(MESSAGES_KEPT - len(kept), MESSAGES_KEPT)) and len(kept) > 25
    # the message that tells a phone the conversation changed is held to the same size
    talk.bridge.watchers = {"aaaaaaaaaaaa"}
    talk.bridge.online = True
    talk.bridge.tick(2_000_000_000)
    sent = talk.wire.of("conversation")[-1]
    assert weight(sent) <= SNAPSHOT_BYTES + 200 and sent["events"][-1]["data"]["text"].startswith("59 ")
    talk.close()
