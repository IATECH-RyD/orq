"""A phone that is revoked reads and orders nothing from that moment, whatever fails or runs at the same time."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_rc import SEALS, eventually, paired_phone
from test_rc_clave import aside, failing_reads as key_reads, remote
from test_rc_libro import failing_reads as book_reads, signed

from orq.rc import link, seal, session
from orq.rc.devices import Book, BookError, Gate, Refused
from orq.rc.link import Channel, Link, LinkError
from orq.rc.seal import House, open_envelope


@pytest.fixture(autouse=True)
def no_waits(monkeypatch):
    monkeypatch.setattr(seal, "READ_WAIT_S", 0.0)


def failing_stats(monkeypatch, name: str) -> dict:
    """While ``on``, nothing can be learnt of the file ``name`` without reading it."""
    real, state = Path.stat, {"on": False}

    def stat(self, *args, **kwargs):
        if state["on"] and self.name == name:
            raise PermissionError(13, "Acceso denegado", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    return state


def kid_of(envelope: dict) -> str:
    return envelope["k"].partition(".")[0]


def now_ms() -> int:
    return int(time.time() * 1000)


# -- the device list -------------------------------------------------------------------------------

def test_a_look_that_fails_twice_is_not_a_list_that_did_not_change(monkeypatch):
    dev, key, _ = paired_phone()
    gate = Gate("S-1")
    stats = failing_stats(monkeypatch, "devices.json")
    n = now_ms()
    stats["on"] = True
    assert gate.check(*signed(dev, key, n))[0].id == dev            # the list itself could be read
    book = Book.load()
    book.revoke(book.get(dev))                                      # from another process
    state = book_reads(monkeypatch)
    with pytest.raises(Refused, match="no pudo leer ahora"):
        gate.check(*signed(dev, key, n + 1))
    state["left"] = 0
    with pytest.raises(Refused, match="ya no está emparejado"):
        gate.check(*signed(dev, key, n + 2))


def test_a_list_that_cannot_be_looked_at_is_not_news_at_every_look(monkeypatch):
    paired_phone("Uno")
    gate = Gate("S-1")
    stats = failing_stats(monkeypatch, "devices.json")
    stats["on"] = True
    assert not gate.changed() and not gate.changed()
    paired_phone("Dos")
    assert gate.changed() and not gate.changed()


# -- the key in a running session --------------------------------------------------------------------

def test_a_clean_install_keeps_a_stamp_of_the_key_it_made(repo, monkeypatch):
    assert not House.path().exists()
    running = remote(repo)
    sent: list[dict] = []
    running.channel = SimpleNamespace(send=lambda to, envelope: sent.append(envelope))
    House.rotate()
    failing_stats(monkeypatch, "keys.json")["on"] = True
    key_reads(monkeypatch, float("inf"))
    running._send("*", {"t": "ev"})
    assert sent == []                                               # there was a stamp, so this is a change


def test_a_look_that_fails_twice_is_not_a_key_that_did_not_change(repo, monkeypatch):
    running = remote(repo)
    sent: list[dict] = []
    running.channel = SimpleNamespace(send=lambda to, envelope: sent.append(envelope))
    failing_stats(monkeypatch, "keys.json")["on"] = True
    running._send("*", {"t": "ev"})
    assert len(sent) == 1                                           # the key itself could be read
    House.rotate()
    left = key_reads(monkeypatch, float("inf"))
    running._send("*", {"t": "ev"})
    assert len(sent) == 1
    left[0] = 0
    running._key_retry_at = 0.0
    running._send("*", {"t": "ev"})
    assert [kid_of(e) for e in sent[1:]] == [House.load().kid]


def held(monkeypatch, name: str) -> tuple[threading.Event, threading.Event]:
    """The thread named «lento» comes out of ``House.<name>`` and stays there, with what it got in hand, until
    the second event."""
    real, reached, go = getattr(House, name), threading.Event(), threading.Event()

    def slow(*args):
        got = real(*args)
        if threading.current_thread().name == "lento" and not reached.is_set():
            reached.set()
            go.wait(10)
        return got

    monkeypatch.setattr(House, name, slow)
    return reached, go


def race(slow, quick, reached: threading.Event, go: threading.Event, between=lambda: None) -> None:
    """``slow`` gets as far as ``reached``; ``between`` and ``quick`` happen (or wait for it), and it goes on."""
    one, two = threading.Thread(target=slow, name="lento"), threading.Thread(target=quick)
    one.start()
    assert reached.wait(10)
    between()
    two.start()
    two.join(0.5)
    go.set()
    for thread in (one, two):
        thread.join(10)
        assert not thread.is_alive()


def test_a_slow_thread_does_not_take_the_session_back_to_a_revoked_key(repo, monkeypatch):
    running = remote(repo)
    House.rotate()
    reached, go = held(monkeypatch, "load")
    race(running._keys, running._keys, reached, go, between=House.rotate)
    in_force = json.loads(House.path().read_text(encoding="utf-8"))["kid"]
    assert running._house.kid == running._boot.kid == in_force


def test_two_threads_that_see_the_same_change_close_with_the_same_start(repo, monkeypatch):
    running = remote(repo)
    sent: list[dict] = []
    running.channel = SimpleNamespace(send=lambda to, envelope: sent.append(envelope))
    House.rotate()
    reached, go = held(monkeypatch, "boot")
    race(lambda: running._send("*", {"t": "ev"}), lambda: running._send("*", {"t": "ev"}), reached, go)
    assert len(sent) == 2 and sent[0]["k"] == sent[1]["k"] == running._boot.k


# -- what was already closed ---------------------------------------------------------------------------

class Wire:
    """The link of a channel, without a network: ``answer`` runs while the relay is answering a batch."""

    base = ""

    def __init__(self, answer) -> None:
        self.answer = answer
        self.batches: list[list[dict]] = []

    def connect(self, timeout):
        return SimpleNamespace(sock=object(), connect=lambda: None, close=lambda: None)

    def call(self, method, path, body=None, *, timeout=30.0, conn=None):
        if not path.startswith("/pc/send") or not body["msgs"]:
            return 200, {}
        self.batches.append([item["m"] for item in body["msgs"]])
        return self.answer(len(self.batches)), {}


def started(repo, monkeypatch, answer):
    """A session whose channel sends for real, to ``Wire``; it listens to nothing."""
    monkeypatch.setattr(Channel, "_read", lambda self: None)
    monkeypatch.setattr(link, "FLUSH_S", 0.01)
    running = remote(repo)
    running.link = Wire(answer)
    monkeypatch.setattr(running.bridge, "tick", lambda: None)
    monkeypatch.setattr(running.bridge, "send_snapshot", lambda to="*": running._send(to, {"t": "snapshot"}))
    running.start()
    running.channel.online = True
    return running


async def test_a_batch_being_tried_again_does_not_go_out_with_the_key_of_before(repo, monkeypatch):
    def answer(count: int) -> int:
        if count > 1:
            return 200
        House.rotate()                                              # a revocation while the relay says «later»
        return 503

    running = started(repo, monkeypatch, answer)
    old, wire = House.load(), running.link
    running._send("*", {"t": "snapshot"})
    running._send("*", {"t": "notice", "id": "n-1"})
    await eventually(lambda: running._picture_owed or len(wire.batches) > 1)
    running.tick()                                                  # what was dropped comes in a whole picture
    await eventually(lambda: len(wire.batches) > 1)
    await running.stop()
    new = House.load()
    assert {kid_of(m) for m in wire.batches[0]} == {old.kid}
    assert [kid_of(m) for batch in wire.batches[1:] for m in batch] == [new.kid]
    assert open_envelope(new, running.sid, wire.batches[1][0])["t"] == "snapshot"


@pytest.mark.parametrize("readable", [True, False], ids=["clave nueva", "clave sin leer"])
async def test_what_waits_in_the_queue_does_not_go_out_with_the_key_of_before(repo, monkeypatch, readable):
    inside, go = threading.Event(), threading.Event()

    def answer(count: int) -> int:
        if count == 1:
            inside.set()
            go.wait(10)
        return 200

    running = started(repo, monkeypatch, answer)
    wire = running.link
    running._send("*", {"t": "ev", "n": 0})
    await eventually(inside.is_set)
    for n in range(1, 4):
        running._send("*", {"t": "ev", "n": n})                     # closed, and waiting behind the first
    new = House.rotate()
    left = key_reads(monkeypatch, 0 if readable else float("inf"))
    go.set()
    await eventually(lambda: running._picture_owed or len(wire.batches) > 1)
    assert len(wire.batches) == 1
    left[0] = 0
    running._key_retry_at = 0.0
    running._send("*", {"t": "ev", "n": 4})
    await eventually(lambda: len(wire.batches) > 1)
    await running.stop()
    after = [open_envelope(new, running.sid, m) for batch in wire.batches[1:] for m in batch]
    assert after == [{"t": "ev", "n": 4}]


def test_an_upload_is_cut_when_the_key_changes(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(seal, "CHUNK", 16)
    path = tmp_path / "informe.md"
    path.write_bytes(b"x" * 64)
    running = remote(repo)
    pieces: list[bytes] = []

    def put(self, target, path, length, body, what):
        with path.open("rb") as fh:
            for piece in body(fh):
                pieces.append(piece)
                if len(pieces) == 2:
                    House.rotate()

    monkeypatch.setattr(Link, "_put", put)
    monkeypatch.setattr(Link, "has_file", lambda self, sid, key: False)
    with pytest.raises(LinkError, match="la clave de la casa cambió"):
        running._put_file("k", path)
    assert len(pieces) == 2
    running._put_file("k", path)
    assert len(pieces) == 2 + 5                                     # asked for again: whole, with the new key


# -- revoking, and telling the relay ----------------------------------------------------------------------

def test_the_key_changes_before_the_list_and_never_reaches_the_phone_it_was_made_against(repo, monkeypatch):
    stays, _, _ = paired_phone("Uno")
    gone, _, _ = paired_phone("Dos")
    running = remote(repo)
    old, real, told = House.load(), Book.save, []

    def save(self):
        told.append(running._announce()[0])                         # a session tells its phones right then
        real(self)

    book = Book.load()
    monkeypatch.setattr(Book, "save", save)
    book.revoke(book.get(gone))
    new = House.load()
    assert new.kid != old.kid and [t["kid"] for t in told] == [new.kid]
    assert [d["id"] for d in told[0]["devices"]] == [stays]
    aad = f"orq-rc-2 wrap\n{book.pc}\n{stays}\n{new.kid}"
    assert seal.unseal(SEALS[stays], told[0]["devices"][0]["wrap"], aad) == new.key
    assert [d["id"] for d in running._announce()[0]["devices"]] == [stays]


def test_a_revocation_that_cannot_save_the_list_says_so_and_the_phone_is_not_given_the_key(monkeypatch):
    dev, _, _ = paired_phone()
    old, book = House.load(), Book.load()

    def full(self):
        raise OSError(28, "disco lleno")

    monkeypatch.setattr(Book, "save", full)
    with pytest.raises(BookError, match="repite orq rc revoke"):
        book.revoke(book.get(dev))
    assert House.load().kid != old.kid
    assert Book.load().get(dev) is not None and Book.load().declared()["devices"] == []


async def test_a_change_of_key_is_told_to_the_relay_until_it_takes_it(repo, monkeypatch):
    running = remote(repo)
    monkeypatch.setattr(running.bridge, "tick", lambda: None)
    pictures: list[int] = []
    monkeypatch.setattr(running.bridge, "send_snapshot", lambda to="*": pictures.append(len(told)))
    clock = [100.0]
    monkeypatch.setattr(session.time, "monotonic", lambda: clock[0])
    told: list[str] = []

    def redeclare() -> dict:
        told.append(running._announce()[0]["kid"])
        if len(told) == 1:
            raise LinkError("el relé no responde ahora (HTTP 503)")
        return {}

    running.channel = SimpleNamespace(redeclare=redeclare, send=lambda to, envelope: None)

    async def tick() -> None:
        running.tick()
        for job in list(running.bridge._jobs):
            await job

    await tick()
    new = House.rotate()                                            # and the device list says nothing of it
    await tick()
    assert told == []                                               # there is no relay to tell yet
    running.bridge.online = True
    await tick()
    await tick()
    assert told == [new.kid] and pictures == []
    clock[0] += session.DECLARE_RETRY_S
    await tick()
    assert told == [new.kid, new.kid]
    await tick()
    await tick()
    assert told == [new.kid, new.kid] and pictures == [2]           # a new picture, once the relay has the key


def test_of_two_declarations_at_once_the_relay_is_left_with_the_newer():
    kid, posted = ["vieja"], []
    reached, go = threading.Event(), threading.Event()

    def announce() -> tuple[dict, dict]:
        seen = kid[0]
        if threading.current_thread().name == "lento":
            reached.set()
            go.wait(10)
        return {"kid": seen}, {"kid": seen}

    wire = SimpleNamespace(ask=lambda method, path, body: posted.append((path, body["kid"])) or {})
    channel = Channel(wire, "S-1", announce=announce, on_line=None, on_state=None, loop=None)
    race(channel.redeclare, channel.redeclare, reached, go, between=lambda: kid.__setitem__(0, "nueva"))
    assert posted[-2:] == [("/pc/devices", "nueva"), ("/pc/open", "nueva")] and len(posted) == 4


# -- the key file ------------------------------------------------------------------------------------------

def test_a_key_file_caught_half_written_once_is_read_again(monkeypatch):
    house = House.load()
    before, real, left = House.path().read_bytes(), Path.read_bytes, [1]

    def read_bytes(self):
        if self.name == "keys.json" and left[0]:
            left[0] -= 1
            return before[:20]
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    assert House.load() == house and left == [0]
    assert House.path().read_bytes() == before and aside() == []


def test_two_threads_on_a_broken_key_file_make_one_key(monkeypatch):
    House.path().parent.mkdir(parents=True, exist_ok=True)
    House.path().write_bytes(b"roto")
    real, reached, go = House._set_aside, threading.Event(), threading.Event()

    def set_aside(path):
        if threading.current_thread().name == "lento":
            reached.set()
            go.wait(10)
        real(path)

    monkeypatch.setattr(House, "_set_aside", staticmethod(set_aside))
    got: list[House] = []
    race(lambda: got.append(House.load()), lambda: got.append(House.load()), reached, go)
    assert got[0] == got[1] == House.load()
    assert [p.read_bytes() for p in aside()] == [b"roto"]
