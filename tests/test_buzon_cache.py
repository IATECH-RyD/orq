"""The mailbox opens again only the files that changed, and never hands out an old one (core/mailbox.py)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from orq.core import mailbox
from orq.core.mailbox import DecisionStore, Mailbox, MailboxError
from orq.core.models import Decision, Ticket

KINDS = {
    "tickets": (Mailbox, lambda i, text: Ticket(id=i, title=text, gates=["pytest"])),
    "decisiones": (DecisionStore, lambda i, text: Decision(id=i, question=text, options=["pytest"])),
}


def said(item) -> str:
    return item.title if isinstance(item, Ticket) else item.question


def age(path: Path, seconds: float = 60) -> None:
    """As if it had been written a while ago."""
    then = time.time_ns() - int(seconds * 1e9)
    os.utime(path, ns=(then, then))


@pytest.fixture(params=list(KINDS))
def store(request, tmp_path):
    cls, make = KINDS[request.param]
    box = cls(tmp_path / "caja")
    for i in ("X-001", "X-002", "X-003"):
        box.save(make(i, "AAAA"))
        age(box._path(i))
    box.make = make
    return box


@pytest.fixture
def work(monkeypatch):
    """Files opened and items validated since it was last cleared."""
    done: list[str] = []
    read = Path.read_text

    def read_text(self, *args, **kwargs):
        done.append(f"abre {self.stem}")
        return read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    for model in (Ticket, Decision):
        def validate(cls, *args, _real=model.model_validate_json, **kwargs):
            done.append("valida")
            return _real(*args, **kwargs)

        monkeypatch.setattr(model, "model_validate_json", classmethod(validate))
    return done


def test_listing_again_opens_nothing(store, work):
    first = store.list()
    assert sorted(work) == ["abre X-001", "abre X-002", "abre X-003"] + ["valida"] * 3
    work.clear()
    assert store.list() == first and store.get("X-002") == first[1]
    # another store of the same folder, as the ones made for a single look (core/eventos.py)
    assert type(store)(store.dir).list() == first
    assert work == []
    # one changed: only that one
    store.save(store.make("X-002", "BBBB"))
    assert [said(i) for i in store.list() if i.id == "X-002"] == ["BBBB"]
    assert work == ["abre X-002", "valida"]


def test_a_recent_file_is_read_again_until_its_date_settles(store, work):
    path = store._path("X-001")
    age(path, 0)
    store.get("X-001"), store.get("X-001")
    assert work.count("abre X-001") == 2
    age(path, -3600)                                    # a date in the future says nothing either
    store.get("X-001"), store.get("X-001")
    assert work.count("abre X-001") == 4
    age(path, mailbox.SETTLED_S + 1)
    store.get("X-001"), store.get("X-001")
    assert work.count("abre X-001") == 5


def test_another_process_writes_within_the_same_tick_and_size(store):
    path = store._path("X-001")
    assert said(store.get("X-001")) == "AAAA"
    before = path.stat()
    script = ("import os, sys; from pathlib import Path; from orq.core.mailbox import atomic_write_text\n"
              "path = Path(sys.argv[1]); ns = path.stat().st_mtime_ns\n"
              "atomic_write_text(path, path.read_text(encoding='utf-8').replace('AAAA', 'BBBB'))\n"
              "os.utime(path, ns=(ns, ns))")
    subprocess.run([sys.executable, "-c", script, str(path)], check=True, timeout=60)
    after = path.stat()
    assert (after.st_mtime_ns, after.st_size) == (before.st_mtime_ns, before.st_size)
    assert said(store.get("X-001")) == "BBBB"
    assert [said(i) for i in store.list()] == ["BBBB", "AAAA", "AAAA"]


def test_the_same_file_written_in_place_within_the_same_tick(store, monkeypatch):
    """By hand, or where the file's number is used again: only its date being recent gives it away."""
    monkeypatch.setattr(mailbox, "SETTLED_S", 3600)
    path = store._path("X-001")
    assert said(store.get("X-001")) == "AAAA"
    before = path.stat()
    path.write_bytes(path.read_bytes().replace(b"AAAA", b"BBBB"))
    os.utime(path, ns=(before.st_mtime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_mtime_ns, after.st_size, after.st_ino) == (before.st_mtime_ns, before.st_size, before.st_ino)
    assert said(store.get("X-001")) == "BBBB"


def test_replaced_while_it_was_being_read(store, monkeypatch):
    """What was read is the old version: it must not be remembered as the new one."""
    path = store._path("X-001")
    stat, read = path.stat(), Path.read_text

    def read_text(self, *args, **kwargs):
        text = read(self, *args, **kwargs)
        mailbox.atomic_write_text(self, text.replace("AAAA", "BBBB"))
        os.utime(self, ns=(stat.st_mtime_ns, stat.st_mtime_ns))
        return text

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", read_text)
        store.get("X-001")
    assert said(store.get("X-001")) == "BBBB"


def test_deleted_and_new_files_are_seen(store):
    assert len(store.list()) == 3
    gone = store._path("X-002")
    text = gone.read_text(encoding="utf-8")
    gone.unlink()
    new = store._path("X-004")
    new.write_text(text.replace("X-002", "X-004"), encoding="utf-8")
    age(new)
    assert sorted(i.id for i in store.list()) == ["X-001", "X-003", "X-004"]
    assert "X-002" not in store._cache                  # nor kept in memory
    with pytest.raises(MailboxError, match="no existe"):
        store.get("X-002")
    store._path("X-001").unlink()                       # asked for alone, without listing first
    with pytest.raises(MailboxError, match="no existe"):
        store.get("X-001")


def test_each_reader_gets_its_own_copy(store):
    store.list()
    for item in (store.get("X-001"), store.list()[0]):
        (item.gates if isinstance(item, Ticket) else item.options).append("intruso")
        item.state = "answered"
    again = store.get("X-001")
    assert (again.gates if isinstance(again, Ticket) else again.options) == ["pytest"]
    assert again.state == store.list()[0].state != "answered"


def test_what_this_process_writes_is_seen_at_once(store):
    other = type(store)(store.dir)
    store.list(), other.list()
    for text in ("BBBB", "CCCC", "DDDD"):
        store.save(store.make("X-001", text))
        assert said(store.get("X-001")) == said(other.get("X-001")) == text


def test_a_half_written_file_is_not_replaced_by_what_it_said_before(store, work):
    whole = store._path("X-001").read_bytes()
    assert len(store.list()) == 3
    store._path("X-001").write_bytes(whole[:40])
    age(store._path("X-001"))
    work.clear()
    with pytest.raises(ValueError):
        store.get("X-001")
    assert work.count("abre X-001") == store.tries      # as many times as before there was a cache
    assert [i.id for i in store.list()] == ["X-002", "X-003"]
    store._path("X-001").write_bytes(whole)
    age(store._path("X-001"))
    assert len(store.list()) == 3
