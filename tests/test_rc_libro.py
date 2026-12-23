"""The device file survives a read that fails, and every change of it reaches the relay."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from test_rc import FakeHost, Wire, closed, eventually, paired_phone

from orq import cli
from orq.config import load_profile
from orq.core.hub import Hub
from orq.rc import devices
from orq.rc.bridge import Bridge
from orq.rc.devices import Book, Gate, Refused, signature
from orq.rc.link import LinkError


@pytest.fixture(autouse=True)
def no_leftover_notices():
    getattr(devices, "take_notices", list)()


def failing_reads(monkeypatch, times: float = float("inf"), answer: str | None = None) -> dict:
    """The next ``times`` reads of the device file fail as they do on Windows while another process renames
    over it (or return ``answer``, a file caught half written). ``left`` of the result can be changed."""
    real = Path.read_text
    state = {"left": times}

    def read_text(self, *args, **kwargs):
        if self == Book.path() and state["left"] > 0:
            state["left"] -= 1
            if answer is not None:
                return answer
            raise PermissionError(13, "el archivo lo está usando otro proceso", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    return state


def signed(dev: str, key: bytes, n: int) -> tuple:
    body = closed("S-1", dev, n, {"op": "say", "text": "hola"})
    return dev, n, body, signature(key, "S-1", dev, n, body)


@pytest.mark.parametrize("answer", [None, '{"pc": "0123'], ids=["sin acceso", "a medio escribir"])
def test_one_failed_read_is_tried_again_and_the_phone_is_still_there(monkeypatch, answer):
    dev, _, _ = paired_phone()
    pc, before = Book.load().pc, Book.path().read_bytes()
    failing_reads(monkeypatch, times=1, answer=answer)
    book = Book.load()
    assert book.pc == pc and [d.id for d in book.paired()] == [dev]
    assert Book.path().read_bytes() == before and list(Book.path().parent.glob("*.roto-*")) == []


def test_a_file_that_cannot_be_read_is_never_written_over(monkeypatch):
    paired_phone()
    before = Book.path().read_bytes()
    state = failing_reads(monkeypatch)
    raised = None
    try:
        Book.load()
    except Exception as exc:
        raised = exc
    state["left"] = 0
    assert Book.path().read_bytes() == before
    # what orq already knows how to show: the session and /rc catch LinkError, the command line ValueError
    assert isinstance(raised, LinkError) and isinstance(raised, ValueError)
    assert "libro de teléfonos" in str(raised)


def test_the_command_line_says_that_the_book_could_not_be_read(monkeypatch, capsys):
    paired_phone()
    before = Book.path().read_bytes()
    state = failing_reads(monkeypatch)
    code = cli.main(["rc", "devices"])
    state["left"] = 0
    assert code == 2 and "No se pudo leer el libro de teléfonos" in capsys.readouterr().err
    assert Book.path().read_bytes() == before


def test_a_broken_file_is_put_aside_and_said_not_written_over(capsys):
    paired_phone()
    broken = Book.path().read_bytes()[:-20]
    Book.path().write_bytes(broken)
    book = Book.load()
    aside = list(Book.path().parent.glob("devices.json.roto-*"))
    assert len(aside) == 1 and aside[0].read_bytes() == broken
    assert book.devices == [] and len(book.pc) == 12 and Book.load().pc == book.pc
    assert aside[0].name in capsys.readouterr().err
    # a second one does not take the place of the first
    Book.path().write_bytes(b"[1, 2]")
    Book.load()
    assert sorted(p.read_bytes() for p in Book.path().parent.glob("devices.json.roto-*")) == sorted([broken, b"[1, 2]"])


def test_a_broken_file_that_cannot_be_put_aside_stays(monkeypatch):
    paired_phone()
    broken = Book.path().read_bytes()[:-20]
    Book.path().write_bytes(broken)

    def held(self, target):
        raise PermissionError(13, "el archivo lo está usando otro proceso", str(self))

    monkeypatch.setattr(Path, "rename", held)
    with pytest.raises(LinkError):
        Book.load()
    assert Book.path().read_bytes() == broken


def test_a_gate_that_cannot_reread_keeps_the_book_it_had_and_reads_it_at_the_next_order(monkeypatch):
    first, first_key, _ = paired_phone("Uno")
    gate = Gate("S-1")
    pc = gate.book.pc
    second, second_key, _ = paired_phone("Dos")
    before = Book.path().read_bytes()
    state = failing_reads(monkeypatch)
    n = int(time.time() * 1000)
    with pytest.raises(Refused, match="no pudo leer ahora su lista de teléfonos: repite la orden"):
        gate.check(*signed(first, first_key, n))
    assert gate.book.pc == pc and gate.book.get(first) is not None      # kept for when the read comes back
    state["left"] = 0
    assert Book.path().read_bytes() == before
    assert gate.check(*signed(first, first_key, n))[0].id == first      # the refused order used up no number
    assert gate.check(*signed(second, second_key, n))[0].id == second


def test_a_phone_revoked_in_a_change_that_cannot_be_read_gives_no_order(monkeypatch):
    stays, stays_key, _ = paired_phone("Uno")
    gone, gone_key, _ = paired_phone("Dos")
    gate = Gate("S-1")
    book = Book.load()
    book.revoke(book.get(gone))                         # from another process
    state = failing_reads(monkeypatch)
    n = int(time.time() * 1000)
    for dev, key in ((gone, gone_key), (stays, stays_key)):
        with pytest.raises(Refused, match="no pudo leer ahora"):
            gate.check(*signed(dev, key, n))
    state["left"] = 0
    assert gate.check(*signed(stays, stays_key, n + 1))[0].id == stays
    with pytest.raises(Refused, match="ya no está emparejado"):
        gate.check(*signed(gone, gone_key, n + 1))


def test_a_gate_that_cannot_reread_does_not_save_its_old_book_over_the_new_one(monkeypatch):
    first, _, _ = paired_phone("Uno")
    pending, _ = Book.load().new_pairing("Dos")
    gate = Gate("S-1")
    book = Book.load()
    book.revoke(book.get(first))                        # from another process
    before = Book.path().read_bytes()
    state = failing_reads(monkeypatch)
    assert gate.promote([{"id": pending.id}]) == []
    state["left"] = 0
    assert Book.path().read_bytes() == before
    assert [d.id for d in gate.promote([{"id": pending.id}])] == [pending.id]
    assert Book.load().get(first) is None


def test_a_change_read_by_an_order_is_still_reported_once():
    dev, key, _ = paired_phone("Uno")
    gate = Gate("S-1")
    assert not gate.changed()
    paired_phone("Dos")
    gate.check(*signed(dev, key, int(time.time() * 1000)))      # rereads the book before the bridge looks
    assert gate.changed() is True
    assert gate.changed() is False


def bridge_with(repo, redeclare) -> tuple[Bridge, Hub]:
    hub = Hub(load_profile(repo))
    wire = Wire()
    return Bridge(FakeHost(hub), "S-1", send=wire.send, put_file=wire.put_file, redeclare=redeclare), hub


async def settle(bridge: Bridge) -> None:
    await eventually(lambda: not bridge._jobs)


async def test_a_change_made_while_offline_is_declared_once_online(repo):
    declared: list[int] = []
    bridge, _ = bridge_with(repo, lambda: declared.append(1) or {})
    paired_phone()
    bridge.tick()
    await asyncio.sleep(0)
    assert declared == []
    bridge.on_state(True)
    bridge.tick()
    await settle(bridge)
    assert declared == [1]
    bridge.close()


async def test_a_declaration_that_could_not_read_the_book_is_made_again(repo):
    calls: list[int] = []

    def redeclare() -> dict:
        calls.append(1)
        if len(calls) == 1:
            raise devices.BookError("ocupado")
        return {}

    bridge, _ = bridge_with(repo, redeclare)
    bridge.on_state(True)
    paired_phone()
    for _ in range(3):
        bridge.tick()
        await settle(bridge)
    assert len(calls) == 2
    bridge.close()


async def test_the_session_says_that_the_book_was_put_aside(repo, monkeypatch):
    bridge, hub = bridge_with(repo, lambda: {})
    said: list[str] = []
    monkeypatch.setattr(hub, "note", said.append)
    Book.path().write_text("{", encoding="utf-8")
    Book.load()                                          # whoever read it first, in this session
    bridge.tick()
    assert [t for t in said if "devices.json.roto-" in t]
    bridge.close()
