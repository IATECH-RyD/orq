"""The house key of ``orq rc`` is never changed or written over because a read of it failed."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from orq import cli
from orq.config import RcSpec, load_profile
from orq.core.hub import Hub
from orq.rc import seal
from orq.rc.link import LinkError
from orq.rc.seal import House, b64u, open_envelope
from orq.rc.session import Remote, Session


@pytest.fixture(autouse=True)
def no_waits(monkeypatch):
    monkeypatch.setattr(seal, "READ_WAIT_S", 0.0, raising=False)


def failing_reads(monkeypatch, times: float) -> list[int]:
    """The next ``times`` reads of keys.json fail as one that meets another process's rename does on Windows.
    Returns a list with the number of failures still to come, which a test may change."""
    left = [times]
    for name in ("read_bytes", "read_text"):
        real = getattr(Path, name)

        def read(self, *args, _real=real, **kwargs):
            if self.name == "keys.json" and left[0] > 0:
                left[0] -= 1
                raise PermissionError(13, "Acceso denegado", str(self))
            return _real(self, *args, **kwargs)

        monkeypatch.setattr(Path, name, read)
    return left


def aside() -> list[Path]:
    return sorted(House.path().parent.glob("keys.json.roto-*"))


def test_without_a_file_a_key_is_made_and_stays():
    assert not House.path().exists()
    house = House.load()
    assert House.path().exists() and len(house.key) == 32 and len(house.kid) == 8
    assert House.load() == house and aside() == []


def test_a_read_that_fails_once_gives_the_same_key(monkeypatch):
    house = House.load()
    before = House.path().read_bytes()
    left = failing_reads(monkeypatch, 1)
    assert House.load() == house and left == [0]
    assert House.path().read_bytes() == before


def test_a_read_that_always_fails_is_said_and_nothing_is_written(monkeypatch):
    House.load()
    before = House.path().read_bytes()
    left = failing_reads(monkeypatch, float("inf"))
    with pytest.raises(LinkError, match="no se pudo leer la clave de la casa") as said:
        House.load()
    assert isinstance(said.value, ValueError)          # the command line shows it without a traceback
    left[0] = 0
    assert House.path().read_bytes() == before and aside() == []


@pytest.mark.parametrize("broken", [
    b'{"kid": "5e1d0c77", "key": ',                                                  # cut JSON
    b"\xff\xfe\x00",                                                                 # not text
    b"[1, 2]",                                                                       # not an object
    b'{"kid": "5e1d0c77"}',                                                          # no key
    json.dumps({"kid": "5e1d0c77", "key": b64u(bytes(16))}).encode(),                # a key of the wrong size
    json.dumps({"kid": "5e", "key": b64u(bytes(32))}).encode(),                      # an id of the wrong size
])
def test_a_file_without_a_key_is_set_aside_not_written_over(broken, capsys):
    House.path().parent.mkdir(parents=True, exist_ok=True)
    House.path().write_bytes(broken)
    house = House.load()
    assert len(house.key) == 32 and House.load() == house
    assert [p.read_bytes() for p in aside()] == [broken]
    err = capsys.readouterr().err
    assert aside()[0].name in err and err.count("apartado") == 1


def test_two_broken_files_in_the_same_second_are_both_kept(monkeypatch):
    monkeypatch.setattr(seal.time, "strftime", lambda *a: "20261212-101010")
    House.path().parent.mkdir(parents=True, exist_ok=True)
    for broken in (b"uno", b"dos"):
        House.path().write_bytes(broken)
        House.load()
    assert sorted(p.read_bytes() for p in aside()) == [b"dos", b"uno"]


def test_a_broken_file_that_cannot_be_set_aside_is_left_as_it_is(monkeypatch):
    House.path().parent.mkdir(parents=True, exist_ok=True)
    House.path().write_bytes(b"roto")

    def held(self, target):
        raise PermissionError(13, "Acceso denegado", str(self))

    monkeypatch.setattr(Path, "rename", held)
    with pytest.raises(LinkError, match="no se pudo apartar"):
        House.load()
    assert House.path().read_bytes() == b"roto" and aside() == []


def test_two_saves_within_the_same_tick_of_the_file_clock_have_different_stamps():
    House.rotate()
    first, at = House.stamp(), House.path().stat()
    House.rotate()
    os.utime(House.path(), ns=(at.st_atime_ns, at.st_mtime_ns))
    assert House.stamp() != first


def remote(repo) -> Remote:
    return Remote(SimpleNamespace(hub=Hub(load_profile(repo))), RcSpec(url="http://127.0.0.1:9", token="x", name="PC"))


def test_a_running_session_sends_nothing_while_it_cannot_read_the_changed_key(repo, monkeypatch):
    from orq.rc import session

    running = remote(repo)
    sent: list[dict] = []
    uploads: list[str] = []
    running.channel = SimpleNamespace(send=lambda to, envelope: sent.append(envelope))
    running.link = SimpleNamespace(has_file=lambda sid, key: False,
                                   put_file=lambda sid, key, path, house, still: uploads.append(house.kid))
    monkeypatch.setattr(running.bridge, "tick", lambda: None)
    monkeypatch.setattr(running.bridge, "send_snapshot", lambda to="*": running._send(to, {"t": "snapshot"}))
    notes: list[str] = []
    running.host.hub.subscribe(lambda ev: notes.append(ev.summary))
    clock = [100.0]
    monkeypatch.setattr(session.time, "monotonic", lambda: clock[0])
    old = House.load()
    new = House.rotate()                                # another process changed it: a revocation, perhaps
    before = House.path().read_bytes()
    left = failing_reads(monkeypatch, float("inf"))

    running._send("*", {"t": "ev", "n": 1})
    running._send("*", {"t": "ev", "n": 2})
    with pytest.raises(LinkError):
        running._put_file("k", House.path())
    running.tick()
    running.tick()
    assert sent == [] and uploads == []                 # not with the old key, not with any
    assert len([n for n in notes if "clave de la casa" in n]) == 1       # said, and only once

    left[0] = 0
    assert House.path().read_bytes() == before
    clock[0] += session.KEY_RETRY_S
    running._send("*", {"t": "ev", "n": 3})
    running.tick()                                      # and what was left out comes in a whole picture
    running.tick()
    assert [open_envelope(new, running.sid, m)["t"] for m in sent] == ["ev", "snapshot"]
    assert all(m["k"].split(".")[0] != old.kid for m in sent)
    running._put_file("k", House.path())
    assert uploads == [new.kid]


async def test_a_declaration_that_could_not_read_the_key_is_asked_for_again(repo, monkeypatch):
    from orq.rc import session

    running = remote(repo)
    told: list[str] = []

    def declare() -> dict:
        told.append(running._announce()[1]["kid"])
        return {}

    running.channel = SimpleNamespace(redeclare=declare, send=lambda to, envelope: None)
    running.bridge.online = True
    monkeypatch.setattr(running.bridge, "tick", lambda: None)       # only the retry, not the state it sends
    clock = [100.0]
    monkeypatch.setattr(session.time, "monotonic", lambda: clock[0])
    kid = House.load().kid
    left = failing_reads(monkeypatch, float("inf"))
    await running.bridge._redeclare()
    assert told == []

    left[0] = 0
    clock[0] += session.KEY_RETRY_S
    running.tick()
    for job in list(running.bridge._jobs):
        await job
    assert told == [kid]


def test_starting_the_remote_control_without_being_able_to_read_the_key_says_so(repo, monkeypatch, capsys):
    monkeypatch.setenv("ORQ_RC_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("ORQ_RC_TOKEN", "x")

    async def never_runs(self) -> int:
        return 0                    # if the start did not stop at the key, the test fails instead of hanging

    monkeypatch.setattr(Session, "run", never_runs)
    House.load()
    before = House.path().read_bytes()
    left = failing_reads(monkeypatch, float("inf"))
    assert cli.main(["rc", "-C", str(repo)]) == 2
    assert "Error: no se pudo leer la clave de la casa" in capsys.readouterr().err
    assert cli.main(["rc", "pair", "-C", str(repo)]) == 1
    err = capsys.readouterr().err
    assert "Error: no se pudo leer la clave de la casa" in err and "el relé" not in err
    left[0] = 0
    assert House.path().read_bytes() == before
