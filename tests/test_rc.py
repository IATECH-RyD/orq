"""`orq rc`: the phones that may give orders, the orders, and a whole session through a relay."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import fake_argv

from orq import cli
from orq.config import MaestroSpec, load_profile, load_rc
from orq.core import deliveries, events as E, models as M
from orq.core.events import Ev
from orq.core.hub import Hub
from orq.core.models import AgentReq, Decision, Ticket
from orq.ordenes import remoto
from orq.rc import qr, seal
from orq.rc.bridge import Bridge, slim, ticket_actions
from orq.rc.devices import Book, Gate, Refused, auth_hash, b64u, derive, signature, unb64u
from orq.rc.link import Link, LinkError
from orq.rc.seal import House, Unsealed, open_envelope
from orq.rc.session import Session, session_id

OPUS = "claude:opus@high"
TOKEN = "token-del-relé-de-prueba"
#: each test phone's own key (E), as the phone would hold it
SEALS: dict[str, bytes] = {}


@pytest.fixture(autouse=True)
def no_real_quota_calls(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)
    monkeypatch.setattr("orq.tui.app.local_server_up", lambda: False)


@pytest.fixture
def heard(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "recibido.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(path))
    return path


async def eventually(condition, timeout: float = 20.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("la condición no se cumplió a tiempo")


def paired_phone(name: str = "Teléfono de prueba") -> tuple[str, bytes, str]:
    """A phone already paired with this computer: ``(device id, K, A)``, as the phone would hold them."""
    book = Book.load()
    device, fragment = book.new_pairing(name)
    dev, secret = fragment.split(".")
    assert dev == device.id
    auth, key = derive(unb64u(secret))
    SEALS[dev] = seal.device_key(unb64u(secret))
    assert book.promote([{"id": dev, "name": name, "at": time.time()}])
    return dev, key, auth


def closed(sid: str, dev: str, n: int, body: dict | str) -> str:
    """An order's body as it travels: closed with the phone's own key, for that session and that number."""
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    return seal.seal(SEALS[dev], text.encode("utf-8"), f"orq-rc-2 order\n{sid}\n{dev}\n{n}")


def order(sid: str, dev: str, key: bytes, body: dict, n: int | None = None) -> dict:
    n = n or int(time.time() * 1000)
    text = closed(sid, dev, n, body)
    return {"t": "order", "dev": dev, "n": n, "body": text, "sig": signature(key, sid, dev, n, text)}


# -- pairing and signatures -------------------------------------------------------------------

def test_what_a_pairing_derives_matches_the_protocol_and_the_relay_never_gets_a_key():
    secret = bytes(range(32))
    auth, key = derive(secret)
    assert auth == b64u(hmac.new(secret, b"orq-rc-1 relay", hashlib.sha256).digest()) and len(auth) == 43
    assert key == hmac.new(secret, b"orq-rc-1 orders", hashlib.sha256).digest()
    assert auth_hash(auth) == hashlib.sha256(auth.encode()).hexdigest()
    # the signature is over the body exactly as it travels
    body = '{"op":"say","text":"¿qué tal?"}'
    expected = hmac.new(key, f"orq-rc-2\nS-1\nabc\n42\n{body}".encode("utf-8"), hashlib.sha256).hexdigest()
    assert signature(key, "S-1", "abc", 42, body) == expected
    assert seal.device_key(secret) == hmac.new(secret, b"orq-rc-2 seal", hashlib.sha256).digest()

    book = Book.load()
    assert len(book.pc) == 12 and Book.load().pc == book.pc              # the computer's id is made once
    house = House.load()
    assert House.load().kid == house.kid and len(house.key) == 32         # and so is the house key
    device, fragment = book.new_pairing()
    declared = book.declared()
    assert declared["devices"] == [] and declared["pairings"][0]["id"] == device.id and declared["kid"] == house.kid
    told = json.dumps(declared)
    assert device.key not in told and device.seal not in told and fragment.split(".")[1] not in told
    assert b64u(house.key) not in told and "name" not in declared         # nor the house key, nor the computer's name
    assert book.promote([{"id": device.id, "name": "Android · Chrome", "at": 5.0}])[0].name == "Android · Chrome"
    entry = Book.load().declared()["devices"][0]
    assert {k: entry[k] for k in ("id", "auth", "name")} == {"id": device.id, "auth": device.auth, "name": "Android · Chrome"}
    # the phone opens its copy of the house key with the key it derived from the code, and only for itself
    mine = seal.device_key(unb64u(fragment.split(".")[1]))
    assert seal.unseal(mine, entry["wrap"], f"orq-rc-2 wrap\n{book.pc}\n{device.id}\n{house.kid}") == house.key
    with pytest.raises(Unsealed):
        seal.unseal(mine, entry["wrap"], f"orq-rc-2 wrap\n{book.pc}\n{'0' * 12}\n{house.kid}")
    assert not Book.load().promote([{"id": device.id}])                   # once
    # a phone paired before orders were sealed has no key of its own: it is not declared and has to pair again
    book = Book.load()
    book.devices[0].seal = ""
    assert book.declared()["devices"] == [] and book.paired() == []
    book = Book.load()
    book.revoke(book.find("android · chrome"))
    assert Book.load().devices == []
    assert House.load().kid != house.kid and House.load().key != house.key    # what the revoked phone held opens nothing new


def test_what_the_computer_sends_is_closed_and_a_nonce_is_never_used_twice():
    house = House.load()
    first, second = house.boot(), house.boot()
    a = first.envelope("S-1", {"t": "snapshot", "tickets": [{"title": "secreto ñ"}]})
    b = first.envelope("S-1", {"t": "notice", "id": "n-1", "text": "T-001 te espera"})
    c = first.envelope("S-1", {"t": "ev", "ev": {}})
    assert (a["as"], b["as"]) == ("snapshot", "notice") and "as" not in c and "id" not in c
    # the relay tells notices apart by a name that says nothing: neither which ticket nor why
    assert len(b["id"]) == 32 and "n-1" not in b["id"] and b["id"] == first.envelope("S-1", {"t": "notice", "id": "n-1"})["id"]
    assert b["id"] != first.envelope("S-1", {"t": "notice", "id": "n-2"})["id"]
    assert all(m["t"] == "x" and m["k"] == f"{house.kid}.{first.id}" for m in (a, b, c))
    assert "secreto" not in json.dumps(a) and "espera" not in json.dumps(b)
    nonces = [unb64u(m["c"])[:12] for m in (a, b, c)]
    assert nonces == [bytes(4) + i.to_bytes(8, "big") for i in (1, 2, 3)]
    assert first.id != second.id and second.envelope("S-1", {"t": "ev"})["k"] != a["k"]     # another start, another key
    assert open_envelope(house, "S-1", a)["tickets"][0]["title"] == "secreto ñ"
    touched = a["c"][:30] + ("A" if a["c"][30] != "A" else "B") + a["c"][31:]
    for wrong in (lambda: open_envelope(house, "S-2", a),                                  # of another session
                  lambda: open_envelope(House.rotate(), "S-1", a),                         # with another house key
                  lambda: open_envelope(house, "S-1", {**a, "c": touched})):               # touched on the way
        with pytest.raises(Unsealed):
            wrong()
    assert json.loads(seal.unseal(seal.label(house.key, "orq-rc-2 card"), house.card("S-1", {"name": "PC", "project": "x"}),
                                  "orq-rc-2 card\nS-1")) == {"name": "PC", "project": "x"}


def test_a_file_is_sealed_in_pieces_and_a_cut_one_does_not_open(monkeypatch):
    import io
    import os

    monkeypatch.setattr(seal, "CHUNK", 64)
    house = House.load()
    for size in (0, 1, 63, 64, 65, 64 * 3, 64 * 3 + 7):
        data = os.urandom(size)
        sealed = b"".join(house.seal_file(io.BytesIO(data), size))
        assert len(sealed) == house.sealed_size(size) and house.open_file(sealed) == data
        assert size < 16 or data[:16] not in sealed
    data = os.urandom(200)
    sealed = b"".join(house.seal_file(io.BytesIO(data), 200))
    for broken in (sealed[:-1], sealed[:6 + 16 + 80], sealed[:6 + 16 + 80 * 2] + sealed[6 + 16 + 80 * 3:], b"otra cosa"):
        with pytest.raises(Unsealed):
            house.open_file(broken)
    # a file that shrank while it was being read ends short instead of saying something false
    assert len(b"".join(house.seal_file(io.BytesIO(data[:100]), 200))) < house.sealed_size(200)


def test_a_code_opened_at_the_last_moment_is_still_declared_for_a_while(monkeypatch):
    from orq.rc import devices

    book = Book.load()
    device, _ = book.new_pairing()
    later = device.expires + 60
    monkeypatch.setattr(devices.time, "time", lambda: later)
    assert [p["id"] for p in Book.load().declared()["pairings"]] == [device.id]
    monkeypatch.setattr(devices.time, "time", lambda: device.expires + devices.PAIRING_GRACE_S + 1)
    assert Book.load().declared()["pairings"] == []


def test_an_order_is_only_accepted_signed_fresh_and_once():
    dev, key, _ = paired_phone()
    gate = Gate("S-1")
    now = 1_764_300_000.0
    n = int(now * 1000)
    said = {"op": "say", "text": "hola"}
    body = closed("S-1", dev, n, said)
    good = signature(key, "S-1", dev, n, body)

    def signed(number: int, what: dict | str = said, sid: str = "S-1") -> tuple:
        text = closed(sid, dev, number, what)
        return dev, number, text, signature(key, "S-1", dev, number, text)

    def refused(*args) -> str:
        with pytest.raises(Refused) as caught:
            gate.check(*args, now=now)
        return str(caught.value)

    assert "firma" in refused(dev, n, body, signature(key, "S-2", dev, n, body))          # signed for another session
    assert "firma" in refused(dev, n, closed("S-1", dev, n, {"op": "say", "text": "borra"}), good)   # the body was changed
    assert "firma" in refused(dev, n + 1, body, good)
    assert "emparejado" in refused("0" * 12, n, body, good)
    assert "mal formada" in refused(dev, str(n), body, good)
    old = n - 11 * 60 * 1000
    assert "reloj" in refused(*signed(old))
    # signed by the phone but closed for another number or another session: it does not open
    moved, clear = closed("S-1", dev, n + 7, said), json.dumps(said)
    assert "mal formada" in refused(dev, n, moved, signature(key, "S-1", dev, n, moved))
    assert "mal formada" in refused(*signed(n, sid="S-2"))
    assert "mal formada" in refused(dev, n, clear, signature(key, "S-1", dev, n, clear))
    device, parsed = gate.check(dev, n, body, good.upper(), now=now)
    assert device.id == dev and parsed == {"op": "say", "text": "hola"}
    assert "ya se había recibido" in refused(dev, n, body, good)                           # the same order again
    assert "ya se había recibido" in refused(*signed(n - 5))
    # a rejected order does not use up a number, and the count survives a restart
    assert Gate("S-1").counters.last == {dev: n}
    later = n + 1
    assert "mal formada" in refused(*signed(later, "esto no es una orden"))
    assert Gate("S-1").check(*signed(later), now=now)[1]["op"] == "say"
    # a phone that is revoked from another process stops being heard at once
    book = Book.load()
    book.revoke(book.get(dev))
    assert "emparejado" in refused(*signed(n + 2))


def save_within_the_same_tick(write) -> None:
    """``write`` saves the device file, and the file keeps the time it had: what a coarse file clock does."""
    path = Book.path()
    before = path.stat()
    write()
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_mtime_ns == before.st_mtime_ns


def said_by(gate: Gate, dev: str, key: bytes) -> str:
    sent = order("S-1", dev, key, {"op": "say", "text": "hola"})
    return gate.check(dev, sent["n"], sent["body"], sent["sig"])[1]["op"]


def test_the_gate_sees_a_pairing_saved_with_the_same_file_time():
    gate = Gate("S-1")
    paired = []
    save_within_the_same_tick(lambda: paired.append(paired_phone()))
    dev, key, _ = paired[0]
    assert gate.changed() and not gate.changed()
    assert said_by(gate, dev, key) == "say"


def test_the_gate_sees_a_revocation_saved_with_the_same_file_time():
    dev, key, _ = paired_phone()
    gate = Gate("S-1")
    assert said_by(gate, dev, key) == "say"
    book = Book.load()
    save_within_the_same_tick(lambda: book.revoke(book.get(dev)))
    assert gate.changed() and not gate.changed()
    with pytest.raises(Refused, match="emparejado"):
        said_by(gate, dev, key)


def test_the_gate_sees_a_save_that_changes_neither_the_file_time_nor_its_size():
    dev, _, _ = paired_phone("Antes")
    gate = Gate("S-1")
    size = Book.path().stat().st_size
    book = Book.load()
    book.get(dev).name = "Luego"
    save_within_the_same_tick(book.save)
    assert Book.path().stat().st_size == size
    assert gate.changed() and gate.book.get(dev).name == "Luego"


def test_the_qr_code_is_the_one_an_independent_reader_decoded():
    # These grids were read back with OpenCV's QR detector when the encoder was written; the digests
    # pin them, so a change that breaks the code cannot go unnoticed. The link's host became the example one
    # on 2026-12-02: that digest was taken from this same encoder, not read back by OpenCV again.
    def digest(text: str) -> tuple[int, str]:
        grid = qr.matrix(text.encode("utf-8"))
        assert all(len(row) == len(grid) for row in grid)
        return len(grid), hashlib.sha256("".join("1" if cell else "0" for row in grid for cell in row).encode()).hexdigest()[:16]

    assert digest("hola") == PINNED["hola"]
    link = "https://orq.ejemplo.net/#pair=0a1b2c3d4e5f.q1w2e3r4t5y6u7i8o9p0a1s2d3f4g5h6j7k8l9z0xcvbn"
    assert digest(link) == PINNED["link"]
    assert digest("f" * 230)[0] == 53
    with pytest.raises(ValueError):
        qr.matrix(b"g" * 231)
    drawn = qr.terminal(b"hola")
    assert drawn.count("\n") + 1 == (21 + 6 + 1) // 2 and "\x1b[0m" in drawn


PINNED = {"hola": (21, "9ed4c908ff438949"), "link": (37, "e1e6ec1dfeb0a3b1")}


# -- the bridge, with a session that is not there -------------------------------------------------

class FakeHost:
    def __init__(self, hub: Hub) -> None:
        self.hub = hub
        self.maestro = None
        self.said: list[str] = []
        self.opened: list[str | None] = []

    async def say(self, text: str) -> None:
        self.said.append(text)

    async def switch(self, spec) -> str:
        return f"ahora {spec.label()}"

    def open_conversation(self, conversation) -> None:
        self.opened.append(conversation)


class Wire:
    """What the bridge sends, kept to look at."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict]] = []
        self.files: dict[str, Path] = {}

    def send(self, to: str, message: dict) -> None:
        self.sent.append((to, json.loads(json.dumps(message))))

    def put_file(self, key: str, path: Path) -> str:
        self.files[key] = path
        return key

    def of(self, kind: str) -> list[dict]:
        return [m for _, m in self.sent if m["t"] == kind]

    def result(self, n: int) -> dict:
        return next(m for _, m in self.sent if m["t"] == "result" and m["n"] == n)


def bridge_for(repo) -> tuple[Bridge, Wire, FakeHost]:
    hub = Hub(load_profile(repo))
    host, wire = FakeHost(hub), Wire()
    bridge = Bridge(host, "S-1", send=wire.send, put_file=wire.put_file)
    bridge.on_state(True)
    return bridge, wire, host


async def give(bridge: Bridge, wire: Wire, dev: str, key: bytes, body: dict, n: int | None = None) -> dict:
    item = order("S-1", dev, key, body, n)
    await bridge._order(item)
    return wire.result(item["n"])


async def test_the_snapshot_says_what_the_terminal_shows_and_later_only_what_changed(repo):
    bridge, wire, host = bridge_for(repo)
    box = bridge.hub.mailbox
    box.create(Ticket(id="T-001", kind="implement", title="Multiplicar", author=AgentReq(engine="agy", model="gemini-3.8-flash"),
                      state=M.AWAITING_HUMAN))
    box.create(Ticket(id="T-002", kind="research", title="Leer el motor", author=AgentReq(model="haiku"), state=M.DONE))
    bridge.hub.decisions.save(Decision(id="D-001", question="¿Qué resolución?", options=["720p", "1080p"], recommended="1080p",
                                       created=1764300000.04))
    # a permission travels as what it is: the phone shows it apart, as what stops an agent
    bridge.hub.decisions.save(Decision(id="D-002", question="autor de T-001 (agy:gemini-3.8-flash) pide usar Bash: npm pack",
                                       options=["Permitir", "Rechazar"], kind="permiso", asked_by="T-001-autor-1",
                                       tickets=["T-001"], created=1764300060.0))
    bridge._baseline()                      # all of this was there when the session opened
    bridge.on_line({"t": "opened", "devices": 0})
    shot = wire.of("snapshot")[0]
    assert shot["v"] == 2 and shot["project"]["name"] == load_profile(repo).name and shot["maestro"] is None
    first, second = shot["tickets"]
    assert first["id"] == "T-001" and first["needs_human"] and first["label"] == "TE ESPERA" and not first["closed"]
    assert first["author"] == {"label": "agy:gemini-3.8-flash", "model": "gemini-3.8-flash", "effort": None,
                               "lab": "google", "lab_name": "Google"}
    assert second["closed"] and second["author"]["lab"] == "anthropic"
    assert shot["decisions"] == [
        {"id": "D-001", "kind": "decision", "question": "¿Qué resolución?", "options": ["720p", "1080p"],
         "recommended": "1080p", "interim": None, "tickets": [], "artifacts": [], "created": 1764300000.0},
        {"id": "D-002", "kind": "permiso", "question": "autor de T-001 (agy:gemini-3.8-flash) pide usar Bash: npm pack",
         "options": ["Permitir", "Rechazar"], "recommended": None, "interim": None, "tickets": ["T-001"], "artifacts": [],
         "created": 1764300060.0, "expires": 1764301860.0}]
    assert shot["conversation"] is None and shot["fleet"] == []

    # nobody is looking: nothing but the snapshot travels, however much happens
    bridge.hub.emit(Ev(E.TEXT, "hola", {"text": "hola"}, agent_id="maestro"))
    bridge.tick(time.time() + 3)
    assert [m["t"] for _, m in wire.sent] == ["snapshot"]

    bridge.on_line({"t": "want", "what": "snapshot", "dev": "aaaaaaaaaaaa"})
    assert wire.sent[-1][0] == "aaaaaaaaaaaa" and wire.sent[-1][1]["t"] == "snapshot"
    box.transition("T-001", M.DONE, "aprobado", by="humano")
    bridge.tick(time.time() + 6)
    state = wire.of("state")[-1]
    assert set(state) == {"t", "tickets"} and state["tickets"][0]["label"] == "HECHO"
    wire.sent.clear()
    bridge.tick(time.time() + 9)
    assert wire.sent == []                                                  # nothing changed: nothing is said


async def test_live_events_reach_a_phone_that_looks_joined_and_trimmed(repo):
    bridge, wire, host = bridge_for(repo)
    bridge.on_line({"t": "watchers", "devs": ["aaaaaaaaaaaa"]})
    hub = bridge.hub
    for piece in ("Ho", "la ", "Ana"):
        hub.emit(Ev(E.TEXT_DELTA, "", {"text": piece}, agent_id="maestro"))
    hub.emit(Ev(E.TOOL_START, "Write", {"id": "t1", "name": "Write", "input": {"content": "x" * 9000}}, agent_id="maestro"))
    hub.emit(Ev(E.USAGE, "", {"input_tokens": 5}, agent_id="maestro"))                   # noise on a phone
    hub.emit(Ev(E.RATE_LIMIT, "", {"info": {"cuenta": "privada"}}, agent_id="maestro"))
    hub.emit(Ev(E.TEXT_DELTA, "", {"text": "otro"}, agent_id="T-001-autor-1"))
    await asyncio.sleep(0.25)
    sent = [m["ev"] for m in wire.of("ev")]
    assert [e["kind"] for e in sent] == [E.TEXT_DELTA, E.TOOL_START, E.TEXT_DELTA]
    assert sent[0]["data"]["text"] == "Hola Ana" and sent[2]["agent_id"] == "T-001-autor-1"
    assert len(sent[1]["data"]["input"]["content"]) < 4100 and "caracteres" in sent[1]["data"]["input"]["content"]
    assert slim({"a": ["y" * 5000]})["a"][0].endswith("(+1000 caracteres)")
    # without a relay nothing is queued
    bridge.on_state(False, "sin red")
    hub.emit(Ev(E.TEXT, "x", {"text": "x"}, agent_id="maestro"))
    await asyncio.sleep(0.15)
    assert len(wire.of("ev")) == 3


def test_what_is_said_reaches_the_phone_whole_and_tool_output_is_still_cut():
    from orq.core import events as E
    from orq.core.events import Ev
    from orq.rc.bridge import event_view

    long = "palabra " * 1200
    said = event_view(Ev(E.RESULT, "fin", {"ok": True, "text": long, "extra": "z" * 5000}, agent_id="maestro"))
    assert said["data"]["text"] == long
    assert said["data"]["extra"].endswith("(+1000 caracteres)")
    tool = event_view(Ev(E.TOOL_END, "x", {"text": long}, agent_id="maestro"))
    assert tool["data"]["text"].endswith("caracteres)")


def test_the_phone_sees_an_integration_waiting_running_and_how_it_ended():
    from orq.core import models as M
    from orq.rc.bridge import merge_view

    ticket = M.Ticket(id="T-001", title="x", state=M.AWAITING_HUMAN, merge_requested=True)
    assert merge_view(ticket, "unity está ocupado por Juego-agente1") == {
        "phase": "queued", "steps": [], "waiting": "unity está ocupado por Juego-agente1"}
    ticket.merge_requested, ticket.state = False, M.MERGING
    ticket.merge_steps = [{"key": "check", "label": "Comprobar", "state": "ok", "start": 1.0, "end": 2.0},
                          {"key": "gate:tests", "label": "Compuerta «tests»", "state": "run", "start": 2.0}]
    view = merge_view(ticket)
    assert view["phase"] == "running" and [s["state"] for s in view["steps"]] == ["ok", "run"] and view["waiting"] == ""
    ticket.state = M.DONE
    assert merge_view(ticket)["phase"] == "ended"
    assert merge_view(M.Ticket(id="T-002", title="y")) is None


async def test_answering_a_permission_that_ran_out_says_so(repo):
    from orq.core.runner import MODE_AUTHOR, RunSpec

    bridge, wire, _ = bridge_for(repo)
    dev, key, _ = paired_phone()
    hub = bridge.hub
    hub.permissions.wait_s = 0                  # its agent gives up at once, as when the time it had is over
    spec = RunSpec(agent_id="T-009-autor-1", engine="claude", model="sonnet", cwd=repo, role="autor",
                   ticket_id="T-009", mode=MODE_AUTHOR, ask_host=True)
    assert (await hub.permissions.ask(spec, {"tool_name": "Bash", "input": {"command": "npm pack"}}))["behavior"] == "deny"
    late = hub.decisions.list()[0]
    n = int(time.time() * 1000)
    result = await give(bridge, wire, dev, key, {"op": "decision.answer", "id": late.id, "answer": "Permitir"}, n)
    assert not result["ok"] and result["error"] == f"El permiso {late.id} caducó antes de recibir tu respuesta."
    assert hub.decisions.get(late.id).answer == "sin respuesta"

    # one that was answered is still told as answered
    hub.decisions.save(Decision(id="D-050", question="x", options=["Permitir", "Rechazar"], kind="permiso",
                                state="applied", answer="Permitir"))
    result = await give(bridge, wire, dev, key, {"op": "decision.answer", "id": "D-050", "answer": "Rechazar"}, n + 1)
    assert not result["ok"] and "ya estaba contestada" in result["error"]


async def test_answering_a_plan_that_ran_out_says_so(repo):
    from orq.core import slash
    from orq.core.runner import MODE_AUTHOR, RunSpec

    bridge, wire, _ = bridge_for(repo)
    dev, key, _ = paired_phone()
    hub = bridge.hub
    hub.permissions.wait_s = 0                  # its agent gives up at once, as when the time it had is over
    spec = RunSpec(agent_id="maestro", engine="claude", model="opus", cwd=repo, role="maestro",
                   mode=MODE_AUTHOR, ask_host=True)
    assert (await hub.permissions.ask(spec, {"tool_name": "ExitPlanMode", "input": {"plan": "1. Leer"}}))["behavior"] == "deny"
    late = hub.decisions.list()[0]
    assert late.kind == "plan"
    n = int(time.time() * 1000)
    result = await give(bridge, wire, dev, key, {"op": "decision.answer", "id": late.id, "answer": slash.APPROVE}, n)
    assert not result["ok"] and result["error"] == f"El plan {late.id} caducó antes de recibir tu respuesta."
    assert hub.decisions.get(late.id).answer == "sin respuesta"

    # a plan the person did answer is still told as answered
    hub.decisions.save(Decision(id="D-050", question="x", options=[slash.APPROVE, slash.KEEP_PLANNING], kind="plan",
                                state="applied", answer=slash.APPROVE))
    result = await give(bridge, wire, dev, key, {"op": "decision.answer", "id": "D-050", "answer": slash.APPROVE}, n + 1)
    assert not result["ok"] and "ya estaba contestada" in result["error"]


def test_a_relocated_citation_travels_with_the_line_the_reviewer_gave(repo):
    from orq.core import deliveries
    from orq.rc.bridge import review_rounds

    folder = deliveries.folder(repo) / "T-001"
    folder.mkdir(parents=True)
    report = folder / "T-001-revisor-r0.md"
    report.write_text("informe", encoding="utf-8")
    moved = {"severity": "major", "file": "a.py", "line": 20, "line_given": 3, "problem": "p", "citation": "ok"}
    stayed = {"severity": "minor", "file": "a.py", "line": 8, "problem": "q", "citation": "ok"}
    said = {"severity": "major", "file": "a.py", "line": 3, "line_given": 99, "problem": "r"}    # the reviewer's own words
    ticket = Ticket(id="T-001", title="x", verdicts=[{"round": 0, "verdict": "REQUEST_CHANGES", "report": str(report)}])

    report.with_suffix(".json").write_text(json.dumps({"verdict": {"findings": [said]}, "checked": [moved, stayed]}),
                                           encoding="utf-8")
    first, second = review_rounds(ticket, repo)[0]["findings"]
    assert (first["line"], first["line_given"]) == (20, 3)
    assert "line_given" not in second

    report.with_suffix(".json").write_text(json.dumps({"verdict": {"findings": [said]}}), encoding="utf-8")
    assert "line_given" not in review_rounds(ticket, repo)[0]["findings"][0]       # orq did not check it: not its note


async def test_orders_do_what_the_terminal_does_and_nothing_else(repo):
    bridge, wire, host = bridge_for(repo)
    dev, key, _ = paired_phone()
    hub, box = bridge.hub, bridge.hub.mailbox
    box.create(Ticket(id="T-001", kind="research", title="Leer el motor", author=AgentReq(model="haiku"), state=M.AWAITING_HUMAN))
    box.create(Ticket(id="T-002", kind="research", title="Otro", author=AgentReq(model="haiku"), state=M.AUTHORING))
    hub.decisions.save(Decision(id="D-001", question="¿Qué resolución?", options=["720p", "1080p"]))
    n = int(time.time() * 1000)

    # without a Maestro, talking to it is refused with the reason
    result = await give(bridge, wire, dev, key, {"op": "say", "text": "hola"}, n)
    assert not result["ok"] and "no tiene Maestro" in result["error"] and host.said == []

    # an order that is not signed by the phone does nothing, and the phone is told
    forged = order("S-1", dev, b"otra clave" * 4, {"op": "ticket.cancel", "id": "T-001"}, n + 1)
    await bridge._order(forged)
    assert not wire.result(n + 1)["ok"] and box.get("T-001").state == M.AWAITING_HUMAN

    full = (await give(bridge, wire, dev, key, {"op": "ticket.get", "id": "t-001"}, n + 2))["ticket"]
    assert full["actions"] == ["approve", "requeue", "reassign", "cancel"] and full["history"][-1]["label"] == "TE ESPERA"
    assert ticket_actions(box.get("T-002")) == ["cancel"]

    # what the state does not allow is refused: an active ticket cannot be approved from a phone either
    result = await give(bridge, wire, dev, key, {"op": "ticket.approve", "id": "T-002"}, n + 3)
    assert not result["ok"] and "AUTOR" in result["error"] and box.get("T-002").state == M.AUTHORING

    assert (await give(bridge, wire, dev, key, {"op": "ticket.requeue", "id": "T-001", "note": "mira también el audio"}, n + 4))["ok"]
    assert box.get("T-001").state == M.QUEUED
    from orq.core.scheduler import take_notes
    assert [note["text"] for note in take_notes(hub.state_dir, "T-001")] == ["mira también el audio"]

    assert (await give(bridge, wire, dev, key, {"op": "ticket.cancel", "id": "T-002"}, n + 5))["ok"]
    assert box.get("T-002").state == M.CANCELLED and "Teléfono de prueba" in box.get("T-002").history[-1].note

    assert (await give(bridge, wire, dev, key, {"op": "decision.answer", "id": "D-001", "answer": "1080p"}, n + 6))["ok"]
    assert hub.decisions.get("D-001").answer == "1080p"
    again = await give(bridge, wire, dev, key, {"op": "decision.answer", "id": "D-001", "answer": "720p"}, n + 7)
    assert not again["ok"] and hub.decisions.get("D-001").answer == "1080p"

    # integrating a ticket that is not code says why, in orq's own words
    result = await give(bridge, wire, dev, key, {"op": "ticket.integrate", "id": "T-001"}, n + 8)
    assert not result["ok"] and result["error"]

    for bad in ({"op": "shell", "cmd": "dir"}, {"op": "__init__"}, {"op": "ticket.get"}, {"op": "ticket.get", "id": "T-999"},
                {"op": "ticket.note", "id": "T-002", "text": "tarde"}, {"op": "maestro.switch", "label": "none"}):
        n += 20
        result = await give(bridge, wire, dev, key, bad, n)
        assert not result["ok"] and result["error"], bad

    # what changes something is in the project's log with who asked; what only reads is not
    logged = [json.loads(line) for line in hub.log.path.read_text(encoding="utf-8").splitlines()]
    remote = [e["summary"] for e in logged if e["data"].get("rc")]
    assert "orden remota de Teléfono de prueba: ticket.cancel T-002" in remote and not any("ticket.get" in line for line in remote)


async def test_only_what_a_ticket_delivered_can_be_asked_for(repo, tmp_path):
    bridge, wire, host = bridge_for(repo)
    dev, key, _ = paired_phone()
    hub = bridge.hub
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="x", author=AgentReq(model="haiku"), state=M.AWAITING_HUMAN))
    base = deliveries.folder(hub.state_dir)
    extra = deliveries.attachments_dir(hub.state_dir, "T-001")
    extra.mkdir(parents=True)
    (base / "T-001-autor-r0.md").write_text("# Informe\n", encoding="utf-8")
    (extra / "captura.png").write_bytes(b"\x89PNG....")
    (extra / "pagina.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    (extra / "instalar.bat").write_text("echo no\n", encoding="utf-8")
    secret = tmp_path / "secreto.txt"
    secret.write_text("no es una entrega", encoding="utf-8")
    n = int(time.time() * 1000)

    listed = (await give(bridge, wire, dev, key, {"op": "ticket.get", "id": "T-001"}, n))["ticket"]["files"]
    assert {(f["name"], f["type"], f["attachment"]) for f in listed} == {
        ("T-001-autor-r0.md", "text", False), ("T-001-adjuntos/captura.png", "image", True),
        ("T-001-adjuntos/pagina.html", "text", True), ("T-001-adjuntos/instalar.bat", "other", True)}

    got = (await give(bridge, wire, dev, key, {"op": "file.get", "ticket": "T-001", "name": "T-001-adjuntos/captura.png"}, n + 1))["file"]
    assert got["type"] == "image" and got["bytes"] == 8 and len(got["key"]) == 64
    assert wire.files[got["key"]] == extra / "captura.png" and got["mime"] == "image/png"
    assert got["name"] == "T-001-adjuntos/captura.png"
    # a page an agent left travels as text, never as a page; a script, as something to download
    page = (await give(bridge, wire, dev, key, {"op": "file.get", "ticket": "T-001", "name": "T-001-adjuntos/pagina.html"}, n + 2))["file"]
    assert page["mime"] == "text/plain; charset=utf-8"
    script = (await give(bridge, wire, dev, key, {"op": "file.get", "ticket": "T-001", "name": "T-001-adjuntos/instalar.bat"}, n + 3))["file"]
    assert script["mime"] == "application/octet-stream"

    for name in ("../secreto.txt", str(secret), "T-001-adjuntos/../../secreto.txt", "T-002-autor-r0.md", ""):
        n += 10
        result = await give(bridge, wire, dev, key, {"op": "file.get", "ticket": "T-001", "name": name}, n)
        assert not result["ok"], name
    assert len(wire.files) == 3


async def test_what_starts_waiting_is_told_once_wherever_the_phone_is(repo):
    bridge, wire, host = bridge_for(repo)
    box = bridge.hub.mailbox
    box.create(Ticket(id="T-001", kind="research", title="Ya esperaba", author=AgentReq(model="haiku"), state=M.AWAITING_HUMAN))
    bridge._baseline()
    box.create(Ticket(id="T-002", kind="research", title="Leer el motor", author=AgentReq(model="haiku"), state=M.AUTHORING))
    bridge.tick(time.time() + 3)
    assert wire.of("notice") == []                                         # what already waited is not news
    box.transition("T-002", M.AWAITING_HUMAN, "aprobado por el revisor")
    bridge.hub.decisions.save(Decision(id="D-001", question="¿Qué resolución?"))
    bridge.tick(time.time() + 6)
    bridge.tick(time.time() + 9)
    notices = wire.of("notice")
    assert [(m["event"], m["ticket"]) for m in notices] == [("awaiting", "T-002"), ("decision", "")]
    assert notices[0]["title"] == "Te espera: Leer el motor" and notices[0]["text"] == "Aprobado por el revisor. · T-002"
    assert (notices[0]["group"], notices[0]["level"]) == ("T-002", "normal")      # one notice per ticket, and it can wait
    assert notices[1]["title"] == "El Maestro pregunta" and notices[1]["group"] == "D-001"


# -- a whole session through a relay ----------------------------------------------------------------

class FakeRelay:
    """The computer's side of a relay, enough to hold a session: what it is told, and a way to talk back."""

    def __init__(self) -> None:
        self.devices: list[dict] = []
        self.opened: list[dict] = []
        self.received: list[dict] = []
        self.files: dict[str, tuple[bytes, str]] = {}
        self.apps: list[tuple[dict, bytes]] = []
        self.paired: list[dict] = []
        #: every house key seen so far: an envelope on its way when the key changes is of the one before
        self.houses: dict[str, House] = {}
        self.opened_msgs: list[dict] = []
        self.unauthorized = 0
        self.streams = 0
        self.closed = 0
        self.sends = 0
        self._to_pc: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self.cut = threading.Event()
        relay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _answer(self, status: int, body: dict) -> None:
                data = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _ok(self) -> bool:
                if self.headers.get("Authorization") == f"Bearer {TOKEN}":
                    return True
                relay.unauthorized += 1
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self._answer(401, {"ok": False})
                return False

            def _body(self) -> bytes:
                return self.rfile.read(int(self.headers.get("Content-Length") or 0))

            def do_POST(self):  # noqa: N802
                if not self._ok():
                    return
                path = urlsplit(self.path).path
                body = json.loads(self._body() or b"{}")
                if path == "/pc/devices":
                    relay.devices.append(body)
                    self._answer(200, {"ok": True, "paired": relay.paired})
                elif path == "/pc/open":
                    relay.opened.append(body)
                    self._answer(200, {"ok": True, "devices": 0})
                elif path == "/pc/send":
                    relay.sends += 1
                    sid = parse_qs(urlsplit(self.path).query)["sid"][0]
                    house = House.load()
                    relay.houses[house.kid] = house
                    for item in body["msgs"]:
                        envelope = item["m"]
                        assert envelope["t"] == "x" and set(envelope) <= {"t", "k", "c", "as", "id"}, envelope
                        relay.received.append(item)
                        relay.opened_msgs.append({"to": item["to"], "as": envelope.get("as"), "kid": envelope["k"].split(".")[0],
                                                  "m": open_envelope(relay.houses[envelope["k"].split(".")[0]], sid, envelope)})
                    self._answer(200, {"ok": True, "watchers": 1})
                elif path == "/pc/close":
                    relay.closed += 1
                    self._answer(200, {"ok": True})
                else:
                    self._answer(404, {"ok": False})

            def do_PUT(self):  # noqa: N802
                if not self._ok():
                    return
                parts = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(parts.query).items()}
                assert self.headers.get("X-Orq-Name") is None
                if parts.path == "/pc/app":
                    relay.apps.append((query, self._body()))
                else:
                    relay.files[query["key"]] = (self._body(), self.headers.get("Content-Type"))
                self._answer(200, {"ok": True})

            def do_GET(self):  # noqa: N802
                parts = urlsplit(self.path)
                if parts.path == "/health":
                    return self._answer(200, {"ok": True, "v": 2})
                if not self._ok():
                    return
                if parts.path == "/pc/file":
                    return self._answer(200 if parse_qs(parts.query)["key"][0] in relay.files else 404, {"ok": True})
                relay.streams += 1
                relay.cut.clear()
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    while not relay._stop.is_set() and not relay.cut.is_set():
                        try:
                            item = relay._to_pc.get(timeout=0.1)
                        except queue.Empty:
                            item = {"t": "ping"}
                        line = (json.dumps(item) + "\n").encode("utf-8")
                        self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
                        self.wfile.flush()
                except OSError:
                    pass
                self.close_connection = True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tell(self, item: dict) -> None:
        self._to_pc.put(item)

    def got(self, kind: str) -> list[dict]:
        """The messages of one kind, opened as a phone holding the house key would."""
        return [m["m"] for m in list(self.opened_msgs) if m["m"].get("t") == kind]

    def stop(self) -> None:
        self._stop.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def relay(monkeypatch):
    fake = FakeRelay()
    monkeypatch.setenv("ORQ_RC_URL", fake.url)
    monkeypatch.setenv("ORQ_RC_TOKEN", TOKEN)
    yield fake
    fake.stop()


async def test_a_phone_drives_a_whole_session_through_the_relay(repo, heard, relay, monkeypatch):
    from orq.rc import link

    monkeypatch.setattr(link, "HEARTBEAT_S", 1.0)
    dev, key, auth = paired_phone()
    tablet, _, _ = paired_phone("Tablet")
    house = House.load()
    profile = load_profile(repo)
    hub = Hub(profile)
    hub.argv_factory = fake_argv({"*": "ok"})
    session = Session(profile, load_rc(), MaestroSpec.parse(OPUS), hub=hub)
    sid = session.remote.sid
    assert sid == session_id(Book.load().pc, repo) and sid.startswith(Book.load().pc + "-")
    running = asyncio.create_task(session.run())
    try:
        await eventually(lambda: relay.got("snapshot"))
        # the relay was told who may connect, by the hash of its credential and nothing else
        told = relay.devices[0]
        assert told["v"] == 2 and told["kid"] == house.kid and [d["id"] for d in told["devices"]] == [dev, tablet]
        assert {k: told["devices"][0][k] for k in ("id", "auth", "name")} == {"id": dev, "auth": auth_hash(auth), "name": "Teléfono de prueba"}
        assert seal.unseal(SEALS[dev], told["devices"][0]["wrap"], f"orq-rc-2 wrap\n{told['pc']}\n{dev}\n{house.kid}") == house.key
        opening = relay.opened[0]
        assert {k: opening[k] for k in ("v", "pc", "sid", "kid")} == {"v": 2, "pc": Book.load().pc, "sid": sid, "kid": house.kid}
        assert set(opening) == {"v", "pc", "sid", "kid", "card", "wake"} and opening["wake"] is None and profile.name not in json.dumps(opening)
        assert json.loads(seal.unseal(seal.label(house.key, "orq-rc-2 card"), opening["card"], f"orq-rc-2 card\n{sid}")) == {
            "name": load_rc().name, "project": profile.name}
        shot = relay.got("snapshot")[0]
        assert relay.opened_msgs[0]["as"] == "snapshot"
        assert shot["maestro"]["label"] == OPUS and shot["maestro"]["lab"] == "anthropic" and shot["conversation"]["events"] == []

        relay.tell({"t": "watchers", "devs": [dev]})
        relay.tell(order(sid, dev, key, {"op": "say", "text": "¿Cómo va el nivel 2?"}, n := int(time.time() * 1000)))
        await eventually(lambda: any(r["n"] == n for r in relay.got("result")))
        assert relay.got("result")[0] == {"t": "result", "n": n, "ok": True}
        await eventually(lambda: heard.exists() and any("¿Cómo va el nivel 2?" in json.dumps(json.loads(line), ensure_ascii=False)
                                                        for line in heard.read_text(encoding="utf-8").splitlines()))
        # what the Maestro answers reaches the phone as it comes, and its state follows
        await eventually(lambda: any(m["ev"]["kind"] == E.RESULT for m in relay.got("ev")))
        kinds = [m["ev"]["kind"] for m in relay.got("ev") if m["ev"]["agent_id"] == "maestro"]
        assert E.USER in kinds and E.TEXT in kinds and E.USAGE not in kinds
        await eventually(lambda: any("maestro" in m for m in relay.got("state")))
        assert all(to == "*" or to == dev for to in (m["to"] for m in relay.received))

        # a ticket the phone asks about, and a file it delivered: the relay gets it once
        hub.mailbox.create(Ticket(id="T-001", kind="research", title="Leer el motor", author=AgentReq(model="haiku"),
                                  state=M.AWAITING_HUMAN))
        report = deliveries.folder(hub.state_dir) / "T-001-autor-r0.md"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("# Informe\n\nTodo bien: ñ ✓\n", encoding="utf-8")
        for step in (1, 2):
            relay.tell(order(sid, dev, key, {"op": "file.get", "ticket": "T-001", "name": "T-001-autor-r0.md"}, n + step))
            await eventually(lambda: any(r["n"] == n + step for r in relay.got("result")))
        answers = [r for r in relay.got("result") if r["n"] in (n + 1, n + 2)]
        assert answers[0]["file"] == answers[1]["file"] and answers[0]["file"]["type"] == "text"
        assert answers[0]["file"]["mime"] == "text/plain; charset=utf-8" and len(relay.files) == 1
        sealed, kind = relay.files[answers[0]["file"]["key"]]
        assert kind == "application/octet-stream" and b"Informe" not in sealed
        assert house.open_file(sealed) == report.read_bytes()
        await eventually(lambda: any(m["event"] == "awaiting" and m["ticket"] == "T-001" for m in relay.got("notice")))
        assert [m["as"] for m in relay.opened_msgs if m["m"]["t"] == "notice"][0] == "notice"
        # nothing the relay was given can be read: not what was said, not the project, not the report
        raw = json.dumps(relay.received, ensure_ascii=False) + json.dumps(relay.opened) + json.dumps(relay.devices)
        for clear in ("nivel 2", "Leer el motor", "Informe", "T-001", f'"{profile.name}"'):
            assert clear not in raw, clear

        # the stream is cut: the session keeps working, comes back on its own and says where it is
        before = len(relay.got("snapshot"))
        relay.cut.set()
        await eventually(lambda: relay.streams >= 2 and len(relay.got("snapshot")) > before, timeout=30)
        relay.tell(order(sid, dev, key, {"op": "ticket.approve", "id": "T-001"}, n + 3))
        await eventually(lambda: hub.mailbox.get("T-001").state == M.DONE)
        # with nothing to say, the computer still tells the relay it is there
        quiet = relay.sends
        await eventually(lambda: relay.sends >= quiet + 2, timeout=10)

        # a phone is revoked from another process: the house key changes, the relay is told the new copies
        # and from then on nothing is closed with the key the revoked phone held
        book = Book.load()
        book.revoke(book.get(tablet))
        fresh = House.load()
        assert fresh.kid != house.kid
        await eventually(lambda: relay.devices[-1]["kid"] == fresh.kid, timeout=20)
        assert [d["id"] for d in relay.devices[-1]["devices"]] == [dev]
        assert seal.unseal(SEALS[dev], relay.devices[-1]["devices"][0]["wrap"],
                           f"orq-rc-2 wrap\n{book.pc}\n{dev}\n{fresh.kid}") == fresh.key
        seen = len(relay.opened_msgs)
        relay.tell(order(sid, dev, key, {"op": "snapshot"}, n + 4))
        await eventually(lambda: any(r["n"] == n + 4 for r in relay.got("result")))
        assert {m["kid"] for m in relay.opened_msgs[seen:]} == {fresh.kid}
    finally:
        session.stop()
        await asyncio.wait_for(running, timeout=30)
    assert relay.closed == 1 and relay.unauthorized == 0
    notes = [json.loads(line)["summary"] for line in hub.log.path.read_text(encoding="utf-8").splitlines()]
    assert any("Control remoto: conectado al relé" in note for note in notes)


async def test_the_terminal_interface_and_a_phone_share_one_session(repo, heard, relay):
    from orq.core.catalog import claude_choices
    from orq.tui.app import OrqApp

    dev, key, _ = paired_phone()
    profile = load_profile(repo)
    hub = Hub(profile)
    hub.argv_factory = fake_argv({"*": "ok"})
    notes: list[str] = []
    hub.subscribe(lambda ev: notes.append(ev.summary) if ev.kind == E.STATUS and ev.data.get("orq") else None)
    app = OrqApp(profile, hub=hub, maestro=MaestroSpec.parse(OPUS), choices=claude_choices(), view="table", rc=load_rc())

    async def until(pilot, condition, timeout: float = 20.0) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if condition():
                return
            await pilot.pause(0.1)
        raise AssertionError("la condición no se cumplió a tiempo")

    async with app.run_test(size=(170, 46)) as pilot:
        try:
            await until(pilot, lambda: relay.got("snapshot"))
            assert any("Control remoto activado" in note for note in notes)
            sid = app.remote.sid
            relay.tell({"t": "watchers", "devs": [dev]})
            n = int(time.time() * 1000)
            relay.tell(order(sid, dev, key, {"op": "say", "text": "hola desde el teléfono"}, n))
            await until(pilot, lambda: any(r["n"] == n and r["ok"] for r in relay.got("result")))
            # it is the interface's own Maestro that hears it, and its answer goes to both
            await until(pilot, lambda: heard.exists() and "hola desde el tel" in heard.read_text(encoding="utf-8"))
            await until(pilot, lambda: any(m["ev"]["kind"] == E.RESULT for m in relay.got("ev")))
            assert app.maestro.conversation.messages == 1
            await until(pilot, lambda: not app.maestro.busy)
            first = app.maestro.conversation.id
            relay.tell(order(sid, dev, key, {"op": "conversation.new"}, n + 1))
            await until(pilot, lambda: any(r["n"] == n + 1 and r["ok"] for r in relay.got("result")))
            assert app.maestro.conversation.id != first
            await until(pilot, lambda: any(m["id"] == app.maestro.conversation.id for m in relay.got("conversation")))
            # /rc on a session that is already connected says how it is
            app._command("/rc")
            assert any("Control remoto: conectado" in note for note in notes)
        finally:
            await app.remote.stop()


def test_pairing_and_revoking_from_the_command_line(repo, relay, capsys, monkeypatch):
    assert cli.main(["rc", "devices", "-C", str(repo)]) == 0
    assert "No hay ningún teléfono emparejado" in capsys.readouterr().out
    assert cli.main(["rc", "status", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert relay.url in out and "responde" in out and "aceptado" in out

    # the phone opens the code while the command waits: the relay says so at the next look
    def phone_arrives(seconds):
        pending = relay.devices[-1]["pairings"]
        if pending:
            relay.paired = [{"id": pending[0]["id"], "name": "Android · Chrome", "at": time.time()}]

    monkeypatch.setattr(remoto.time, "sleep", phone_arrives)
    assert cli.main(["rc", "pair", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "#pair=" in out and "▀" in out and "Emparejado: Android · Chrome." in out
    book = Book.load()
    assert [d.name for d in book.paired()] == ["Android · Chrome"]
    last = relay.devices[-1]
    assert last["pairings"] == [] and last["devices"][0]["id"] == book.devices[0].id      # the relay was told the result
    assert book.devices[0].key not in json.dumps(relay.devices) and book.devices[0].seal not in json.dumps(relay.devices)
    kid = last["kid"]

    assert cli.main(["rc", "revoke", "android · chrome", "-C", str(repo)]) == 0
    assert "ya no puede dar órdenes" in capsys.readouterr().out
    assert Book.load().devices == [] and relay.devices[-1]["devices"] == []
    assert relay.devices[-1]["kid"] == House.load().kid != kid

    # a code nobody opens leaves nothing behind
    relay.paired = []
    clock = iter(range(0, 100000, 400))
    monkeypatch.setattr(remoto.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(remoto.time, "time", lambda: 1_764_300_000 + next(clock))
    assert cli.main(["rc", "pair", "-C", str(repo)]) == 1
    assert Book.load().devices == []


def test_without_a_relay_configured_the_command_says_how_to_set_it(repo, capsys, monkeypatch):
    monkeypatch.delenv("ORQ_RC_URL", raising=False)
    monkeypatch.delenv("ORQ_RC_TOKEN", raising=False)
    assert cli.main(["rc", "-C", str(repo)]) == 2
    err = capsys.readouterr().err
    assert "[rc]" in err and "token" in err
    # a project's own file cannot point the session at a relay
    (repo / "orq.toml").write_text('[rc]\nurl = "https://de-otro.example"\ntoken = "x"\n', encoding="utf-8")
    assert not load_rc().active
    with pytest.raises(LinkError):
        Link("ftp://relé", "x")


def test_a_wrong_token_is_said_plainly(repo, relay, capsys, monkeypatch):
    monkeypatch.setenv("ORQ_RC_TOKEN", "otro")
    assert cli.main(["rc", "status", "-C", str(repo)]) == 1
    assert "no acepta el token" in capsys.readouterr().out


def test_publishing_the_android_app_sends_what_the_build_said_about_it(repo, relay, capsys, tmp_path):
    apk = tmp_path / "orq.apk"
    apk.write_bytes(b"PK\x03\x04 un apk de mentira")
    assert cli.main(["rc", "app", str(apk), "-C", str(repo)]) == 2                # without what the build leaves next to it
    assert "orq.apk.json" in capsys.readouterr().err
    meta = {"code": 3, "name": "0.3.0", "package": "tech.novaia.orq", "cert": "ab" * 32,
            "sha256": hashlib.sha256(apk.read_bytes()).hexdigest(), "bytes": apk.stat().st_size}
    (tmp_path / "orq.apk.json").write_text(json.dumps(meta), encoding="utf-8")
    assert cli.main(["rc", "app", str(apk), "-C", str(repo)]) == 0
    assert "0.3.0" in capsys.readouterr().out
    query, body = relay.apps[0]
    assert body == apk.read_bytes()
    assert query == {"code": "3", "name": "0.3.0", "package": "tech.novaia.orq", "cert": "ab" * 32, "sha256": meta["sha256"]}


async def test_the_person_names_a_session_from_the_phone(repo):
    from orq.rc.session import session_title

    declared = []
    hub = Hub(load_profile(repo))
    host, wire = FakeHost(hub), Wire()
    bridge = Bridge(host, "S-1", send=wire.send, put_file=wire.put_file, redeclare=lambda: declared.append(1) or {})
    bridge.on_state(True)
    dev, key, _ = paired_phone()
    n = int(time.time() * 1000)
    done = await give(bridge, wire, dev, key, {"op": "session.rename", "name": "  Reservas   del gimnasio "}, n)
    assert done["ok"] and done["title"] == "Reservas del gimnasio"
    assert session_title(hub.profile) == "Reservas del gimnasio"
    assert bridge.snapshot()["project"] == {"name": hub.profile.name, "title": "Reservas del gimnasio"}
    await eventually(lambda: declared)                 # the card every phone lists is announced again
    # an empty name gives it back the project's; a name too long is refused
    assert (await give(bridge, wire, dev, key, {"op": "session.rename", "name": ""}, n + 1))["title"] == ""
    assert session_title(hub.profile) == ""
    assert not (await give(bridge, wire, dev, key, {"op": "session.rename", "name": "x" * 61}, n + 2))["ok"]


async def test_the_phone_raises_a_spent_budget_sets_a_finding_aside_and_sees_why_a_ticket_waits(repo):
    """2026-12-01: the actions behind «Subir presupuesto» and «Dar por resuelto», and the evidence of the gates."""
    from orq.core import review as R

    bridge, wire, _ = bridge_for(repo)
    dev, key, _ = paired_phone()
    box = bridge.hub.mailbox
    spent = Ticket(id="T-001", kind="implement", title="Panel", author=AgentReq(model="opus"), state=M.ESCALATED, budget_usd=5)
    spent.runs.append(M.RunRecord(agent_id="a", role="autor", engine="claude", model="opus", cost_usd=6.2))
    spent.history.append(M.HistoryItem(state=M.ESCALATED, note="presupuesto agotado (6.20 $ de 5 $)"))
    spent.evidence = [{"gate": "tests", "ok": True, "seconds": 41, "totals": {"passed": 12}}]
    box.create(spent)
    n = int(time.time() * 1000)
    full = (await give(bridge, wire, dev, key, {"op": "ticket.get", "id": "T-001"}, n))["ticket"]
    assert full["waiting_for"]["action"] == "budget" and "budget" in full["actions"]
    assert full["evidence"][0]["totals"] == {"passed": 12}
    refused = await give(bridge, wire, dev, key, {"op": "ticket.budget", "id": "T-001", "usd": 6}, n + 1)
    assert not refused["ok"] and "mayor" in refused["error"]
    assert (await give(bridge, wire, dev, key, {"op": "ticket.budget", "id": "T-001", "usd": 20}, n + 2))["ok"]
    assert box.get("T-001").budget_usd == 20 and box.get("T-001").state == M.QUEUED

    ready = Ticket(id="T-002", kind="implement", title="Calendario", author=AgentReq(model="opus"), state=M.AWAITING_HUMAN)
    ready.verdicts = [{"reviewer": "agy:gemini-4-neon", "round": 0, "verdict": "APPROVE", "findings": 1,
                       "items": R.finding_items([{"severity": "major", "file": "a.py", "line": 1, "problem": "x"}])}]
    box.create(ready)
    assert (await give(bridge, wire, dev, key, {"op": "ticket.resolve", "id": "T-002", "n": 1,
                                                "why": "lo cubre la migración 0007, ya en main"}, n + 3))["ok"]
    assert box.get("T-002").verdicts[0]["items"][0]["resolved"]["by"] == "humano"


async def test_slash_clear_from_the_phone_opens_a_new_conversation_and_a_session_closes(repo):
    """2026-12-01: «/clear» typed in the phone went to Claude Code as a message; orq kept the same conversation."""
    bridge, wire, host = bridge_for(repo)
    dev, key, _ = paired_phone()
    n = int(time.time() * 1000)
    for k, text in enumerate(["/clear", " /Nuevo ", "/limpiar"]):
        result = await give(bridge, wire, dev, key, {"op": "say", "text": text}, n + k)
        assert result["ok"] and "Conversación nueva" in result["text"]
    assert host.opened == [None, None, None] and host.said == []
    # a slash with more words is the Maestro's (/plan, /goal) or plain text: it goes as it is
    result = await give(bridge, wire, dev, key, {"op": "say", "text": "/clear el caché del juego"}, n + 5)
    assert not result["ok"] and "no tiene Maestro" in result["error"] and host.opened == [None, None, None]

    # closing: a host that cannot stop says so; one that can stops after answering
    result = await give(bridge, wire, dev, key, {"op": "session.close"}, n + 6)
    assert not result["ok"] and "no se puede cerrar" in result["error"]
    stopped = []
    host.stop = lambda: stopped.append(True)
    result = await give(bridge, wire, dev, key, {"op": "session.close"}, n + 7)
    assert result["ok"] and "Se cierra" in result["text"] and stopped == []
    await eventually(lambda: stopped, timeout=10)
    assert stopped == [True]


async def test_the_phone_chooses_agents_per_lab_and_how_far_each_quota_goes(repo, monkeypatch):
    from orq.core import catalog

    monkeypatch.setattr(catalog, "installed_quota_engines", lambda max_age_s=300: ["claude", "agy"])
    bridge, wire, host = bridge_for(repo)
    hub = bridge.hub
    dev, key, _ = paired_phone()
    n = int(time.time() * 1000)
    # what the phone is told: the values orq obeys, and only the engines this computer has (no codex, no ollama)
    assert bridge.snapshot()["auto"]["limits"] == {
        "agents": 2, "agents_chosen": False,
        "engines": [{"id": "claude", "name": "Claude Code", "stop": 0.85, "chosen": False},
                    {"id": "agy", "name": "Antigravity (Gemini, y Claude/GPT por agy)", "stop": 0.85, "chosen": False}]}

    done = await give(bridge, wire, dev, key, {"op": "limits.set", "agents": 5}, n)
    assert done["ok"] and "5 agentes" in done["text"] and hub.profile.agents_per_lab() == 5
    done = await give(bridge, wire, dev, key, {"op": "limits.set", "stop": {"claude": 1.0, "agy": 0.9}}, n + 1)
    assert done["ok"] and "Claude Code: sin límite, puede gastar su cuota entera." in done["text"] and "hasta el 90 %" in done["text"]
    assert hub.profile.stop_for("claude") == 1.0 and hub.profile.stop_for("agy") == 0.9
    done = await give(bridge, wire, dev, key, {"op": "limits.set", "agents": 3}, n + 2)
    assert "Los que ya trabajan terminan lo suyo" in done["text"]
    limits = bridge.snapshot()["auto"]["limits"]
    assert limits["agents"] == 3 and limits["agents_chosen"]
    assert [(e["stop"], e["chosen"]) for e in limits["engines"]] == [(1.0, True), (0.9, True)]

    # each change leaves a note in the session, with who made it
    notes = [json.loads(line)["summary"] for line in hub.log.path.read_text(encoding="utf-8").splitlines()]
    assert "Agentes por laboratorio: 5, desde Teléfono de prueba." in notes
    assert "Cuota de Claude Code: sin límite (puede gastarla entera), desde Teléfono de prueba." in notes
    assert "Cuota de Antigravity (Gemini, y Claude/GPT por agy): hasta el 90 %, desde Teléfono de prueba." in notes

    for bad, says in (({}, "Falta decir"), ({"agents": 9}, "de 1 a 8"), ({"agents": 0}, "de 1 a 8"), ({"agents": "4"}, "de 1 a 8"),
                      ({"agents": True}, "de 1 a 8"), ({"stop": {"claude": 0.45}}, "de 50 % a 100 %"),
                      ({"stop": {"claude": 1.2}}, "de 50 % a 100 %"), ({"stop": {"ollama": 0.9}}, "No conozco"),
                      ({"stop": [0.9]}, "formato"), ({"agents": 4, "stop": {"codex": "mucho"}}, "Codex")):
        n += 20
        result = await give(bridge, wire, dev, key, {"op": "limits.set", **bad}, n)
        assert not result["ok"] and says in result["error"], (bad, result)
    assert hub.profile.agents_per_lab() == 3 and hub.profile.stop_for("claude") == 1.0        # nothing changed


async def test_the_phone_reassigns_a_ticket_to_another_engine(repo, monkeypatch):
    from orq.core import catalog
    from orq.core.models import ReviewReq

    monkeypatch.setattr(catalog, "installed_quota_engines", lambda max_age_s=300: ["claude", "agy"])
    monkeypatch.setattr(catalog, "model_problem", lambda engine, model: None)
    bridge, wire, _ = bridge_for(repo)
    dev, key, _ = paired_phone()
    box = bridge.hub.mailbox
    box.create(Ticket(
        id="T-001", kind="implement", title="Precios", state=M.PAUSED_QUOTA,
        author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
        reviews=[ReviewReq(engine="claude", model="opus", effort="high", role="auditor")],
    ))
    n = int(time.time() * 1000)
    full = (await give(bridge, wire, dev, key, {"op": "ticket.get", "id": "T-001"}, n))["ticket"]
    assert "reassign" in full["actions"]

    done = await give(bridge, wire, dev, key, {
        "op": "ticket.reassign", "id": "T-001", "agent": "claude:sonnet@medium", "motivo": "cuota de Gemini",
    }, n + 1)
    assert done["ok"] and "T-001 reasignado" in done["text"]
    ticket = box.get("T-001")
    assert ticket.state == M.QUEUED and ticket.author.label() == "claude:sonnet@medium"
    assert ticket.reviews[0].lab == "google"
    assert "reasignado de agy:gemini-4-neon@high a claude:sonnet@medium: cuota de Gemini" in ticket.history[-1].note

    refused = await give(bridge, wire, dev, key, {
        "op": "ticket.reassign", "id": "T-001", "agent": "claude:opus@high", "review": "claude:haiku",
    }, n + 2)
    assert not refused["ok"] and "mismo laboratorio" in refused["error"]

    rev_only = await give(bridge, wire, dev, key, {
        "op": "ticket.reassign", "id": "T-001", "review": "codex:codex@high",
    }, n + 3)
    assert rev_only["ok"] and box.get("T-001").reviews[0].label() == "codex:codex@high"
