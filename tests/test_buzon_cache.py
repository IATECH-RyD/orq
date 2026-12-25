"""The mailbox opens again only the files that changed, and never hands out an old one (core/mailbox.py)."""

from __future__ import annotations

import asyncio
import copy
import os
import pickle
import subprocess
import sys
import time
from pathlib import Path

import pytest

from orq.config import RcSpec, load_profile
from orq.core import mailbox
from orq.core import models as M
from orq.core.mailbox import DecisionStore, Mailbox, MailboxError
from orq.core.models import Decision, Ticket
from orq.rc.session import Session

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


# -- the copies ----------------------------------------------------------------


def _full(i: str, state: str = M.DONE) -> Ticket:
    """A ticket with something in every kind of container a ticket has."""
    return Ticket(
        id=i, title="lleno", state=state, author=M.AgentReq(model="claude-opus"), reviews=[M.ReviewReq(model="gemini-pro")],
        scope=M.Scope(allowed_write_globs=["src/**"]), gates=["pytest"], diff={"files": 1, "paths": ["a.py"]},
        verdicts=[{"reviewer": "g", "issues": [{"file": "a.py", "tags": ["x"]}]}],
        runs=[M.RunRecord(agent_id="a", role="autor", engine="claude", model="claude-opus")],
        history=[M.HistoryItem(state=state, note="nota")], after=["T-000"], wait=M.Wait(kind="seat", why="nadie"))


def _filled(tmp_path, *tickets: Ticket) -> Mailbox:
    box = Mailbox(tmp_path / "caja")
    for ticket in tickets:
        box._write(ticket.id, ticket)
        age(box._path(ticket.id))
    return box


#: what somebody could do to a ticket they were given, at every depth
CHANGES = {
    "campo": lambda t: setattr(t, "title", "otro"),
    "estado": lambda t: setattr(t, "state", M.QUEUED),
    "waits_on": lambda t: setattr(t, "waits_on", ["T-009"]),
    "lista": lambda t: t.gates.append("intruso"),
    "lista +=": lambda t: t.gates.__iadd__(["intruso"]),
    "lista vaciada": lambda t: t.after.clear(),
    "dict": lambda t: t.diff.update(files=99),
    "dict anidado": lambda t: t.verdicts[0]["issues"][0].__setitem__("file", "b.py"),
    "lista anidada": lambda t: t.verdicts[0]["issues"][0]["tags"].append("y"),
    "modelo": lambda t: setattr(t.author, "model", "otro"),
    "modelo en lista": lambda t: setattr(t.history[0], "note", "otra"),
    "lista de modelos": lambda t: t.runs.pop(),
    "lista de un modelo": lambda t: t.scope.allowed_write_globs.append("**"),
}


def test_a_copy_says_the_same_as_the_file(tmp_path):
    box = _filled(tmp_path, _full("T-001"))
    fresh = Ticket.model_validate_json(box._path("T-001").read_text(encoding="utf-8"))
    box.list()
    for mine in (box.get("T-001"), box.list()[0]):
        assert type(mine) is Ticket and mine == fresh
        assert mine.model_fields_set == fresh.model_fields_set
        assert mine.model_dump_json() == fresh.model_dump_json()
        mine.state = M.QUEUED                           # the model's own rules still hold: the wait goes with the move
        assert mine.wait is None


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
def test_changing_a_ticket_never_reaches_the_next_reader(tmp_path, change):
    box = _filled(tmp_path, _full("T-001"), _full("T-002", M.QUEUED))
    said_before = [t.model_dump_json() for t in box.list()]
    for _ in range(2):                                  # what the first look gives, and what comes from memory
        for ticket in (*box.list(), box.get("T-001")):
            change(ticket)
        assert [t.model_dump_json() for t in box.list()] == said_before
        assert all(t.waits_on == [] for t in box.list())


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
def test_a_closed_ticket_shared_in_a_tick_refuses_to_change(tmp_path, change):
    box = _filled(tmp_path, _full("T-001"), _full("T-002", M.QUEUED))
    said_before = [t.model_dump_json() for t in box.list()]
    with box.one_reading():
        closed, is_open = box.this_tick()
        assert isinstance(closed, Ticket) and closed.model_dump_json() == said_before[0]
        with pytest.raises(TypeError, match="solo lectura"):
            change(closed)
        change(is_open)                                 # a copy of this tick
    with box.one_reading():
        assert box.this_tick()[0] is closed             # not made again while its file is the same
        assert [t.model_dump_json() for t in box.this_tick()] == said_before
    assert [t.model_dump_json() for t in box.list()] == said_before


def test_a_copy_of_a_shared_ticket_can_be_changed_inside(tmp_path):
    box = _filled(tmp_path, _full("T-001"))
    with box.one_reading():
        closed = box.this_tick()[0]
        for copied in (copy.deepcopy(closed.verdicts), pickle.loads(pickle.dumps(closed.verdicts))):
            copied[0]["issues"][0]["tags"].append("y")
            assert type(copied) is list and type(copied[0]) is dict
        assert closed.verdicts[0]["issues"][0]["tags"] == ["x"]


COPIES = {
    "copy": copy.copy,
    "deepcopy": copy.deepcopy,
    "model_copy": lambda t: t.model_copy(),
    "model_copy deep": lambda t: t.model_copy(deep=True),
    "model_copy update": lambda t: t.model_copy(update={"title": "lleno"}),
    "pickle": lambda t: pickle.loads(pickle.dumps(t)),
}


@pytest.mark.parametrize("make", COPIES.values(), ids=COPIES)
def test_a_copy_of_a_shared_ticket_is_a_plain_one(tmp_path, make):
    box = _filled(tmp_path, _full("T-001"))
    fresh = box.get("T-001")
    with box.one_reading():
        closed = box.this_tick()[0]
        mine = make(closed)
        assert type(mine) is Ticket and type(mine.author) is M.AgentReq and type(mine.history[0]) is M.HistoryItem
        assert type(mine.gates) is list and type(mine.verdicts[0]["issues"][0]) is dict
        assert mine == fresh and mine.model_fields_set == fresh.model_fields_set
        for change in CHANGES.values():
            change(make(closed))
        mine.state = M.QUEUED
        assert mine.wait is None                        # with the rules of its model
        assert closed.model_dump_json() == fresh.model_dump_json()
        with pytest.raises(TypeError, match="solo lectura"):
            closed.title = "otro"
    assert closed.model_copy(update={"title": "nuevo"}).title == "nuevo"


def test_annotating_what_was_listed_stays_with_who_did_it(repo, tmp_path):
    from orq.core import despues

    waiting = Ticket(id="T-002", title="espera", after=["T-001"])
    box = _filled(tmp_path, Ticket(id="T-001", title="antes"), waiting, _full("T-003"))
    shown = despues.annotate(load_profile(repo), box, box.list())
    assert {t.id: t.waits_on for t in shown} == {"T-001": [], "T-002": ["T-001"], "T-003": []}
    assert all(t.waits_on == [] for t in box.list())


# -- one reading per tick --------------------------------------------------------


@pytest.fixture
def readings(monkeypatch):
    """How many times a mailbox of tickets went through its folder."""
    done: list[str] = []
    real = Mailbox._all

    def counted(self, *args, **kwargs):
        done.append(self.dir.name)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Mailbox, "_all", counted)
    return done


def _session(repo):
    """The session without interface, with nothing launched or watched outside the mailbox."""
    session = Session(load_profile(repo), RcSpec(url="https://127.0.0.1:9", token="prueba"), None)
    session.scheduler._health = session.scheduler._clean_closed = session.scheduler._measure = lambda: None
    session.scheduler._learn = lambda: None
    return session


def _put(box: Mailbox, ticket: Ticket) -> None:
    box._write(ticket.id, ticket)
    age(box._path(ticket.id))


async def test_a_tick_of_the_session_reads_the_mailbox_once(repo, readings, work):
    session = _session(repo)
    box = session.hub.mailbox
    for i in (1, 2, 3):
        # without a wait: the first pass would take it off, writing the file
        _put(box, _full(f"T-00{i}").model_copy(update={"wait": None}))
    session.scheduler.tick(), session._watch_tickets()
    asked = []
    real = Mailbox.this_tick
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Mailbox, "this_tick", lambda self: asked.append(sys._getframe(1).f_code.co_name) or real(self))
        for _ in range(3):
            await asyncio.sleep(0)
            session.scheduler._events_at = 0.0          # its look at the locks too, which goes every 10 s
            readings.clear(), work.clear(), asked.clear()
            session.scheduler.tick()
            session._watch_tickets()
            assert len(readings) == 1
            assert not [w for w in work if w == "valida" or "T-" in w]      # nor opens or validates any ticket
            # the queue, the quota, the reassignment (``tick`` twice), the locks and the session
            assert sorted(asked) == ["_tell_maestro", "_tick", "_watch_tickets", "tick", "tick"]


async def test_what_another_process_writes_is_seen_in_the_next_tick(repo):
    session = _session(repo)
    box = session.hub.mailbox
    _put(box, _full("T-001"))
    session.scheduler.tick(), session._watch_tickets()
    assert session._states == {"T-001": M.DONE}
    script = ("import sys; from pathlib import Path; from orq.core.mailbox import Mailbox\n"
              "box = Mailbox(Path(sys.argv[1])); t = box.get('T-001'); t.state = 'AWAITING_HUMAN'; box._write(t.id, t)\n"
              "box._write('T-002', t.model_copy(update={'id': 'T-002'}))")
    done = await asyncio.to_thread(subprocess.run, [sys.executable, "-c", script, str(box.dir)], timeout=60)
    assert done.returncode == 0
    # the session's look alone, with no pass of the queue before it: the reading of the last tick is over
    session._watch_tickets()
    assert session._states == {"T-001": M.AWAITING_HUMAN, "T-002": M.AWAITING_HUMAN}
    box._path("T-002").unlink()
    session.scheduler.tick()
    assert [t.id for t in box.this_tick()] == ["T-001"]


async def test_what_the_tick_itself_writes_is_seen_in_it(repo, readings):
    box = Mailbox(repo / "caja")
    _put(box, Ticket(id="T-001", title="uno"))
    _put(box, _full("T-002"))
    with box.one_reading():
        assert {t.id: t.state for t in box.this_tick()} == {"T-001": M.QUEUED, "T-002": M.DONE}
        Mailbox(box.dir).transition("T-001", M.CANCELLED)       # another store of the same folder, in this process
        assert {t.id: t.state for t in box.this_tick()} == {"T-001": M.CANCELLED, "T-002": M.DONE}
        box.this_tick()
        assert len(readings) == 2
    box.this_tick()                                     # what comes right after, before the loop goes on
    assert len(readings) == 2
    await asyncio.sleep(0)
    box.this_tick(), box.this_tick()
    assert len(readings) == 4


def test_without_a_loop_the_reading_ends_with_the_tick(tmp_path, readings):
    box = _filled(tmp_path, _full("T-001"))
    with box.one_reading():
        box.this_tick(), box.this_tick()
    assert len(readings) == 1
    box.this_tick()
    assert len(readings) == 2
