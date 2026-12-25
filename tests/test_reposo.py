"""Less work at rest (T-140): only the work folders with activity are walked again, the session without an interface
slows down when nothing happens and nobody looks, ``fleet.json`` is left alone while it says the same, and the schema's
animation runs four times a second and only while there is something to see. Everything is counted, not timed."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from orq import cli
from orq.config import RcSpec, load_profile
from orq.core import models as M, worktrees
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.rc import session as rc_session
from orq.rc.devices import Book
from orq.rc.session import Session, write_fleet

# -- work folders -------------------------------------------------------------

HOUR = 3600.0


@pytest.fixture
def state(tmp_path) -> Path:
    folder = tmp_path / "estado"
    (folder / "mailbox").mkdir(parents=True)
    return folder


def _work(state: Path, name: str) -> Path:
    folder = state / "worktrees" / name
    folder.mkdir(parents=True)
    (folder / "a.bin").write_bytes(b"0" * 1000)
    return folder


def _ticket_file(state: Path, ticket_id: str, when: float) -> None:
    path = state / "mailbox" / f"{ticket_id}.json"
    path.write_text("{}", encoding="utf-8")
    os.utime(path, (when, when))


def _an_hour_passed(state: Path, *folders: Path) -> None:
    """As if the last measure were an hour old, and nothing had moved in the folders or their tickets since before it."""
    file = state / "worktree-sizes.json"
    kept = json.loads(file.read_text("utf-8"))
    file.write_text(json.dumps({k: [at - HOUR, size] for k, (at, size) in kept.items()}), encoding="utf-8")
    old = time.time() - 24 * HOUR
    for path in (*folders, *(state / "mailbox").glob("*.json")):
        os.utime(path, (old, old))


@pytest.fixture
def walked(monkeypatch) -> list[str]:
    """The names of the folders walked whole."""
    seen: list[str] = []
    real = worktrees.size_bytes
    monkeypatch.setattr(worktrees, "size_bytes", lambda folder: seen.append(folder.name) or real(folder))
    return seen


def test_a_folder_never_measured_is_measured_once_and_one_without_activity_keeps_its_size(state, walked):
    folders = [_work(state, "T-001"), _work(state, "T-002")]
    _ticket_file(state, "T-001", time.time() - 2 * HOUR)
    worktrees.measure(state, folders)
    assert walked == ["T-001", "T-002"]
    kept = json.loads((state / "worktree-sizes.json").read_text("utf-8"))
    for _ in range(3):                                      # three half hours at rest
        _an_hour_passed(state, *folders)
        worktrees.measure(state, folders)
    assert walked == ["T-001", "T-002"]                     # before: 2 walks each time, 8 in all
    after = json.loads((state / "worktree-sizes.json").read_text("utf-8"))
    assert {k: size for k, (_, size) in after.items()} == {k: size for k, (_, size) in kept.items()}
    assert all(after[k][0] == pytest.approx(kept[k][0] - 3 * HOUR) for k in kept)    # with its age


@pytest.mark.parametrize("how", ["ticket saved", "folder changed", "agent working", "rescue", "integration"])
def test_only_the_folder_that_had_activity_is_walked_again(state, walked, how):
    name = {"rescue": "T-002-rescate", "integration": "T-002-integra"}.get(how, "T-002")
    folders = [_work(state, "T-001"), _work(state, name)]
    _ticket_file(state, "T-001", 0)
    _ticket_file(state, "T-002", 0)
    worktrees.measure(state, folders)
    _an_hour_passed(state, *folders)
    walked.clear()
    if how == "folder changed":
        (folders[1] / "nuevo.txt").write_text("x", encoding="utf-8")
    elif how == "agent working":
        claims = state / "claims"
        claims.mkdir()
        (claims / f"sched-{os.getpid()}.json").write_text(json.dumps({"pid": os.getpid(), "ids": ["T-002"]}))
    else:
        _ticket_file(state, "T-002", time.time())           # an agent or a gate worked in it: its ticket was saved
    worktrees.measure(state, folders)
    assert walked == [name]


def test_orq_status_does_not_walk_again_what_had_no_activity(state, walked, monkeypatch):
    folders = [_work(state, "T-001"), _work(state, "T-002")]
    worktrees.measure(state, folders)
    _an_hour_passed(state, *folders)
    within: list[str] = []
    real = worktrees.size_within
    monkeypatch.setattr(worktrees, "size_within", lambda f, deadline=None: within.append(f.name) or real(f, deadline))
    out = worktrees.sizes(state, folders)
    assert within == [] and out.total == 2000 and "medido hace 60 min" in out.text()


def test_the_logs_are_no_work_folder_and_go_by_age(state, walked):
    logs = state / "logs"
    (logs / "a").mkdir(parents=True)
    worktrees.measure(state, [logs])
    _an_hour_passed(state, logs)
    worktrees.measure(state, [logs])
    assert walked == ["logs", "logs"]


# -- the session without an interface -----------------------------------------

class Clock:
    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now


class Counted:
    """A session whose beats are given by hand, a second apart, counting what each one does."""

    def __init__(self, repo: Path, monkeypatch, *, plan: bool = False) -> None:
        self.clock = Clock()
        hub = Hub(load_profile(repo))
        self.session = Session(hub.profile, RcSpec(url="http://127.0.0.1:9", token="t", name="pc"), None, hub=hub)
        self.hub = hub
        self.n = {"plan": 0, "tickets": 0, "fleet": 0, "remote": 0}
        real_tick, real_list, real_write = self.session.scheduler.tick, hub.mailbox.list, rc_session.atomic_write_text
        real_remote = self.session.remote.tick
        monkeypatch.setattr(time, "time", self.clock)
        monkeypatch.setattr(self.session, "_spawn", lambda coro: coro.close())
        monkeypatch.setattr(self.session, "_maybe_update_agy", lambda: None)
        monkeypatch.setattr(self.session.scheduler, "tick",
                            lambda: (self._count("plan"), plan and real_tick()))
        watch = self.session._watch_tickets
        monkeypatch.setattr(self.session, "_watch_tickets", lambda: (self._count("tickets"), watch()))
        monkeypatch.setattr(self.session.remote, "tick", lambda: (self._count("remote"), real_remote()))

        def write(path, text):
            if path.name == "fleet.json":
                self._count("fleet")
            real_write(path, text)

        monkeypatch.setattr(rc_session, "atomic_write_text", write)

    def _count(self, what: str) -> None:
        self.n[what] += 1

    def beat(self, times: int = 1) -> None:
        for _ in range(times):
            self.clock.now += 1.0
            self.session._step(self.clock.now)
            fleet = self.fleet()
            # what ``orq status`` takes for an open session, at every moment
            assert fleet is None or self.clock.now - fleet["ts"] < 15

    def fleet(self) -> dict | None:
        try:
            return json.loads((self.hub.state_dir / "fleet.json").read_text("utf-8"))
        except OSError:
            return None

    def counted(self, beats: int) -> dict:
        self.n = dict.fromkeys(self.n, 0)
        self.beat(beats)
        return dict(self.n)


def _ticket(hub: Hub, ticket_id: str = "T-001", state: str = M.AWAITING_HUMAN) -> Ticket:
    return hub.mailbox.create(Ticket(id=ticket_id, kind="research", title="mirar", state=state,
                                     author=AgentReq(model="haiku", role="lector")))


def test_at_rest_it_reads_the_tickets_and_writes_the_fleet_every_ten_seconds(repo, monkeypatch):
    run = Counted(repo, monkeypatch)
    _ticket(run.hub)
    run.beat(30)
    # a minute: before, 60 plannings, 30 readings of every ticket and 30 writes of fleet.json
    assert run.counted(60) == {"plan": 6, "tickets": 6, "remote": 6, "fleet": 6}


def test_the_real_planner_leaves_nothing_saved_that_would_keep_it_awake(repo, monkeypatch):
    run = Counted(repo, monkeypatch, plan=True)
    _ticket(run.hub)
    _ticket(run.hub, "T-002", M.ESCALATED)
    run.beat(30)
    assert run.counted(60)["plan"] == 6


@pytest.mark.parametrize("how", ["a ticket saved", "a phone looking", "an agent at work", "a phone paired"])
async def test_it_goes_back_to_its_normal_pace_at_once(repo, monkeypatch, how):
    run = Counted(repo, monkeypatch)
    ticket = _ticket(run.hub)
    run.beat(33)                                            # in the middle of a rest
    if how == "a ticket saved":
        run.hub.mailbox.save(ticket)
    elif how == "a phone looking":
        run.session.remote.bridge.watchers.add("d1")
    elif how == "an agent at work":
        run.hub.fleet.register("a", role="autor", engine="claude", model="opus", ticket_id="T-001")
    else:
        Book.load().new_pairing("Tableta")
    assert run.counted(1)["plan"] == 1 == run.n["remote"]   # the very next beat
    seen = run.counted(8)
    assert seen["plan"] == 8 == seen["remote"] and seen["tickets"] == 4
    if how in ("a ticket saved", "a phone paired"):         # it was only that: back to rest
        run.beat(20)
        assert run.counted(60)["plan"] == 6


async def test_with_activity_a_ticket_and_an_agent_are_seen_in_under_three_seconds(repo, monkeypatch, capsys):
    run = Counted(repo, monkeypatch)
    ticket = _ticket(run.hub)
    bridge = run.session.remote.bridge
    sent: list[dict] = []
    monkeypatch.setattr(bridge, "_send", lambda to, message: sent.append(message))
    bridge.online = True
    bridge.watchers.add("d1")
    view = run.hub.fleet.register("a", role="autor", engine="claude", model="opus", ticket_id="T-001")
    run.beat(20)
    for n in range(2):                                      # at either parity of the beat
        run.beat(n)
        sent.clear()
        ticket.title = f"otro título {n}"
        run.hub.mailbox.save(ticket)
        view.activity = f"editando {n}"
        run.beat(2)                                         # two seconds
        assert any(m["t"] == "state" and m.get("tickets", [{}])[0].get("title") == ticket.title for m in sent)
        assert run.fleet()["agents"][0]["activity"] == view.activity
        capsys.readouterr()
        assert cli.main(["status", "-C", str(repo)]) == 0
        out = capsys.readouterr().out
        assert ticket.title in out and view.activity in out


def test_fleet_json_is_not_written_again_while_it_says_the_same(tmp_path, monkeypatch):
    writes = []
    real = rc_session.atomic_write_text
    monkeypatch.setattr(rc_session, "atomic_write_text", lambda path, text: writes.append(text) or real(path, text))
    agents = [{"number": "1", "ticket": None, "state": "LISTO", "activity": "ñ"}]
    for second in range(9):
        write_fleet(tmp_path, agents, 1000.0 + second)
    assert len(writes) == 1
    write_fleet(tmp_path, [{**agents[0], "state": "PENSANDO"}], 1009.0)
    assert len(writes) == 2                                 # something changed
    write_fleet(tmp_path, [{**agents[0], "state": "PENSANDO"}], 1019.0)
    assert len(writes) == 3 and json.loads((tmp_path / "fleet.json").read_text("utf-8"))["ts"] == 1019.0    # its time
    (tmp_path / "fleet.json").unlink()                      # another session closed and took it away
    write_fleet(tmp_path, [{**agents[0], "state": "PENSANDO"}], 1020.0)
    assert len(writes) == 4
    (tmp_path / "fleet.json").write_text("{", encoding="utf-8")
    write_fleet(tmp_path, agents, 1021.0)
    assert len(writes) == 5
