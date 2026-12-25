"""The queue of the named locks (core/locks.py): order, aging, processes that die, `orq lock`, the scheduler in it, and
the clock of an author's turn while it waits (core/runner.py)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import FAKE_CLI, fake_argv

from orq import cli
from orq.config import load_profile, locks_aging_min
from orq.core import evaluacion, fleet, lock, locks, models as M, pleno, salud
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.runner import LOCK_WAIT_REASON, AgentRun, TicketSpec
from orq.core.scheduler import Scheduler, TicketStopped
from orq.ordenes import cerrojos
from orq.tui import render

SRC = str(Path(cli.__file__).parents[1])
ME = os.getpid()
#: the real one (the fixture below replaces it)
OUTSIDE = locks._outside_holder


@pytest.fixture(autouse=True)
def no_real_unity(monkeypatch):
    """An open Editor counts as holding ``unity``: never the one of the computer that runs the suite."""
    monkeypatch.setattr(locks, "_outside_holder", lambda name: None)


@pytest.fixture
def others():
    """Processes that are alive while the test runs, to wait in the name of someone else."""
    started: list[subprocess.Popen] = []

    def start() -> int:
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        started.append(proc)
        return proc.pid

    start.all = started
    yield start
    for proc in started:
        proc.kill()
        proc.wait()


def ask(holder: str, clase: int, *names: str, pid: int = ME, **kw) -> locks.Turn:
    return locks.ask(list(names or ("unity",)), holder, pid=pid, clase=clase, **kw)


def orq(repo: Path, *args: str, **env: str) -> subprocess.Popen:
    """`orq` in a process of its own."""
    return subprocess.Popen(
        [sys.executable, "-c", "import sys; from orq.cli import main; sys.exit(main(sys.argv[1:]))", *args, "-C", str(repo)],
        env={**os.environ, "PYTHONPATH": SRC, "PYTHONIOENCODING": "utf-8", **env}, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, encoding="utf-8")


def until(true, seconds: float = 30) -> None:
    end = time.time() + seconds
    while not true():
        assert time.time() < end, "no llegó a pasar"
        time.sleep(0.05)


# -- the order -----------------------------------------------------------------------------------------------------

def test_two_waits_at_once_do_not_block_each_other(repo):
    """Each refused the other for having asked, with the lock free, until both gave up with code 2."""
    first = orq(repo, "lock", "reserve", "--by", "a", "--name", "phone", "--wait", "--timeout-min", "1")
    second = orq(repo, "lock", "reserve", "--by", "b", "--name", "phone", "--wait", "--timeout-min", "1")
    try:
        until(lambda: locks.holder_of("phone") is not None and [w.place for w in locks.waits()] == [1])
        took, waits = (first, second) if locks.holder_of("phone").holder == "a" else (second, first)
        assert took.wait(30) == 0 and waits.poll() is None
        assert locks.release("phone", locks.holder_of("phone").holder)
        assert waits.wait(30) == 0 and "1.º en la cola" in waits.stdout.read()
        assert locks.holder_of("phone").holder == ("b" if took is first else "a") and locks.waits() == []
    finally:
        first.kill()
        second.kill()


def test_a_free_lock_goes_by_class_and_then_by_arrival():
    assert locks.reserve("unity", "quien lo tiene")[0]
    asked = [("autor", locks.AGENT), ("compuerta", locks.GATE), ("compuerta 2", locks.GATE), ("cierre", locks.CLOSING)]
    for holder, clase in asked:
        turn = ask(holder, clase)
        assert not turn.ok and "tomado por quien lo tiene" in turn.why
    locks.release("unity")
    order = []
    while locks.waits():
        for holder, clase in asked:
            if any(w.entry.holder == holder for w in locks.waits()) and ask(holder, clase).ok:
                order.append(holder)
                locks.release("unity", holder)
                break
    assert order == ["cierre", "compuerta", "compuerta 2", "autor"]


def test_whoever_is_behind_hears_who_goes_first():
    ask("cierre", locks.CLOSING, take=False)
    turn = ask("autor", locks.AGENT)
    assert not turn.ok and turn.place == 2 and "cierre va delante en la cola del cerrojo unity" in turn.why
    # neither someone who only looks, nor who does not wait, takes it from under the first
    assert not locks.can_take("unity", "otro")[0] and not locks.reserve("unity", "otro")[0]


def test_a_wait_that_grows_old_goes_up_a_class_and_then_another(orq_home, repo):
    old = time.time() - 50 * 60
    ask("autor", locks.AGENT, take=False, since=old)
    assert not ask("compuerta", locks.GATE).ok                  # 50 min > 45: ahead of a gate that has just come...
    assert ask("cierre", locks.CLOSING, take=False).ok          # ...and still behind an integration
    locks.withdraw("cierre", ME)
    locks.withdraw("autor", ME)
    ask("autor", locks.AGENT, take=False, since=time.time() - 91 * 60)
    assert not ask("cierre", locks.CLOSING).ok                  # twice that: as an integration, and it came before
    (orq_home / "config.toml").write_text("[locks]\naging_min = 0\n", encoding="utf-8")
    assert locks_aging_min() == 0 and ask("cierre", locks.CLOSING, take=False).ok


@pytest.mark.parametrize("text, value", [("", 45), ("[locks]\naging_min = 10\n", 10), ("[locks]\naging_min = -1\n", 45),
                                         ("[locks]\naging_min = 'x'\n", 45)])
def test_the_aging_is_the_persons_and_what_makes_no_sense_is_the_default(orq_home, text, value):
    orq_home.mkdir(exist_ok=True)
    (orq_home / "config.toml").write_text(text, encoding="utf-8")
    assert locks_aging_min() == value


def test_nobody_who_came_later_passes_one_that_has_gone_up_all_it_can():
    """«otro» goes up to «compuertas» and no more; an author reached «cierre» at 90 minutes and passed it every time."""
    now = time.time()
    ask("maestro", locks.OTHER, take=False, since=now - 200 * 60)
    assert "maestro va delante" in ask("autor", locks.AGENT, since=now - 95 * 60).why
    assert "maestro va delante" in ask("cierre", locks.CLOSING).why
    assert locks.effective_class(locks.waits()[0].entry) == locks.GATE      # its class is still two up at most
    # before that, an integration still goes first
    locks.withdraw("maestro", ME)
    ask("maestro", locks.OTHER, take=False, since=now - 80 * 60)
    assert [w.entry.holder for w in locks.waits()] == ["autor", "cierre", "maestro"]


def test_a_wait_for_several_does_not_keep_a_free_one_while_another_of_them_is_taken():
    locks.reserve("phone", "persona")
    assert not ask("T-1", locks.AGENT, "unity", "phone").ok
    assert ask("T-2", locks.AGENT, "unity").ok                  # free, and T-1 could not use it
    locks.release("unity")
    locks.release("phone")
    assert "T-1 va delante" in ask("T-2", locks.AGENT, "unity").why     # nothing it wants is taken: its turn
    locks.withdraw("T-1", ME)
    locks.withdraw("T-2", ME)
    # past aging_min it keeps it, or it would never find both free
    locks.reserve("phone", "persona")
    ask("T-1", locks.AGENT, "unity", "phone", since=time.time() - 50 * 60)
    assert "T-1 va delante" in ask("T-2", locks.AGENT, "unity").why


def test_who_no_longer_asks_holds_nobody_back_and_keeps_its_arrival(repo, capsys):
    ask("colgado", locks.CLOSING, take=False)
    since = locks.waits()[0].entry.since
    assert not ask("autor", locks.AGENT, take=False).ok
    data = locks._load()
    data["queue"][0]["seen"] -= locks.SILENT_S + locks.BEAT_S
    locks._save(data)
    assert cli.main(["lock", "-C", str(repo)]) == 0 and "ya no pregunta" in capsys.readouterr().out
    assert ask("autor", locks.AGENT, take=False).ok
    assert ask("colgado", locks.CLOSING, take=False).ok         # it asks again: its place is the one it had
    assert locks.waits()[0].entry.since == since and not ask("autor", locks.AGENT, take=False).ok


# -- several locks at once -----------------------------------------------------------------------------------------

def test_several_locks_are_all_or_none_and_two_such_waits_do_not_wait_for_each_other():
    locks.reserve("adb", "otro")
    assert not ask("a", locks.AGENT, "unity", "adb").ok and locks.holder_of("unity") is None
    assert not ask("b", locks.AGENT, "adb", "unity").ok
    locks.release("adb")
    assert not ask("b", locks.AGENT, "adb", "unity").ok         # one order for every lock: a came first
    assert ask("a", locks.AGENT, "unity", "adb").ok
    locks.release_all(["unity", "adb"], "a")
    assert ask("b", locks.AGENT, "adb", "unity").ok


def test_whoever_already_holds_one_does_not_wait_behind_an_entry_that_waits_for_it():
    """An integration that holds ``main`` and whose gate wants ``unity`` would wait for ever behind one that wants
    both; also behind a third that waits only behind that one."""
    assert ask("integra", locks.CLOSING, "main").ok
    # old enough to keep ``unity`` while ``main`` is taken (``locks._keeps``)
    assert not ask("siguiente", locks.CLOSING, "main", "unity", since=time.time() - 50 * 60).ok
    assert not ask("otro", locks.CLOSING, "unity", "adb").ok    # behind the second, that waits for ``main``
    assert ask("integra", locks.CLOSING, "unity").ok


# -- tied to a process ---------------------------------------------------------------------------------------------

def test_a_wait_and_a_hold_go_away_with_their_process(others):
    pid = others()
    assert ask("muerto", locks.CLOSING, "adb", pid=pid).ok
    ask("muerto", locks.CLOSING, "unity", pid=pid, take=False)
    assert not ask("vivo", locks.AGENT).ok and not ask("vivo 2", locks.AGENT, "adb").ok
    others.all[0].kill()
    others.all[0].wait()
    assert [w.entry.holder for w in locks.waits()] == ["vivo", "vivo 2"] and locks.holder_of("adb") is None
    assert ask("vivo", locks.AGENT).ok and ask("vivo 2", locks.AGENT, "adb").ok


def test_a_process_id_given_to_another_process_is_not_the_one_that_asked(monkeypatch):
    ask("otro", locks.CLOSING, take=False)
    assert locks.waits()
    real = lock.pid_started(ME)
    if real is None:
        pytest.skip("este sistema no dice cuándo empezó un proceso")
    monkeypatch.setattr(lock, "pid_started", lambda pid: real + 60)
    assert locks.waits() == []


def test_the_file_of_today_is_read(orq_home):
    """What orq 0.13 writes: no queue, no new fields, and what people asked for by lock and name."""
    now = time.time()
    orq_home.mkdir(exist_ok=True)
    locks.locks_file().write_text(json.dumps({
        "holds": {"unity": {"holder": "ci", "purpose": "pruebas", "since": now - 60, "until": None, "pid": None}},
        "requests": {"unity": {"estudio": {"purpose": "x", "since": now - 30}},
                     "adb": {"viejo": {"purpose": "", "since": now - locks.REQUEST_TTL - 5}}}}), encoding="utf-8")
    assert locks.holder_of("unity").holder == "ci" and locks.holder_of("unity").project == ""
    assert [w.entry.holder for w in locks.waits()] == ["estudio"]
    assert not ask("yo", locks.OTHER).ok and locks.release("unity", "ci")
    assert "estudio va delante" in ask("yo", locks.OTHER).why and ask("yo", locks.CLOSING).ok


def test_fields_of_a_later_orq_and_a_broken_file_do_not_stop_anyone(orq_home):
    orq_home.mkdir(exist_ok=True)
    locks.locks_file().write_text(json.dumps({"holds": {"unity": {"holder": "ci", "nuevo": 1}}}), encoding="utf-8")
    assert locks.holder_of("unity").holder == "ci"
    locks.locks_file().write_text("{roto", encoding="utf-8")
    assert ask("yo", locks.OTHER).ok and locks.holder_of("unity").holder == "yo"
    assert list(orq_home.glob("locks.ilegible-*.json"))


def test_many_at_once_never_share_it(repo):
    inside, seen = [], []

    def worker(n: int) -> None:
        while not ask(f"h{n}", locks.AGENT).ok:
            time.sleep(0.01)
        inside.append(n)
        seen.append(len(inside))
        time.sleep(0.01)
        inside.remove(n)
        locks.release("unity", f"h{n}")

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert seen == [1] * 6 and locks.waits() == []


# -- orq lock ------------------------------------------------------------------------------------------------------

def test_the_same_name_does_not_reserve_twice_and_renew_only_gives_it_more_time(repo, capsys):
    where = ["--by", "ci", "--name", "unity", "-C", str(repo)]
    assert cli.main(["lock", "reserve", "--minutes", "10", "--purpose", "pruebas", *where]) == 0
    before = locks.holder_of("unity")
    capsys.readouterr()
    for extra in ([], ["--wait"]):
        assert cli.main(["lock", "reserve", *extra, *where]) == 1
        assert "ci ya tiene el cerrojo unity desde las" in capsys.readouterr().err
    assert cli.main(["lock", "reserve", "--renew", "--minutes", "30", *where]) == 0
    after = locks.holder_of("unity")
    assert after.until > before.until + 19 * 60 and (after.since, after.purpose) == (before.since, "pruebas")
    assert cli.main(["lock", "reserve", "--renew", "--minutes", "1", *where]) == 0
    assert locks.holder_of("unity").until == after.until        # never less
    assert cli.main(["lock", "release", *where]) == 0
    assert cli.main(["lock", "reserve", "--renew", "--minutes", "1", *where]) == 1
    # the scheduler asking again in the same process keeps it
    assert locks.take_all(["unity"], "orq x T-1", "", pid=ME)[0] and locks.take_all(["unity"], "orq x T-1", "", pid=ME)[0]


def test_a_wait_that_runs_out_ends_with_2_and_leaves_the_queue(repo, capsys, monkeypatch):
    locks.reserve("unity", "otro")
    monkeypatch.setattr(cerrojos.time, "sleep", lambda s: None)
    assert cli.main(["lock", "reserve", "--by", "yo", "--name", "unity", "--wait", "--timeout-min", "0.001",
                     "-C", str(repo)]) == 2
    assert "Tiempo de espera agotado" in capsys.readouterr().err and locks.waits() == []


FIELDS = {"nombre", "quien", "proyecto", "proyecto_cerrojo", "ticket", "clase", "clase_efectiva", "para", "desde",
          "hasta", "pid", "puesto"}


@pytest.mark.parametrize("argv", [["lock", "--json"], ["lock", "status", "--json"]])
def test_the_json_has_the_documented_fields(repo, capsys, argv):
    locks.reserve("unity", "ci", "pruebas", 10, project="juego")
    ask("autor", locks.AGENT, project="juego", ticket="T-001", since=time.time() - 50 * 60)
    ask("cierre", locks.CLOSING, "unity", "main")
    assert cli.main([*argv, "-C", str(repo)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"version", "ahora", "tomados", "cola", "sin_reserva"}
    [held] = data["tomados"]
    assert set(held) == FIELDS and (held["nombre"], held["quien"], held["proyecto"]) == ("unity", "ci", "juego")
    assert held["puesto"] == 0 and held["hasta"] > held["desde"]
    rows = [(r["nombre"], r["puesto"], r["quien"], r["clase"], r["clase_efectiva"]) for r in data["cola"]]
    assert rows == [("main", 1, "cierre", "cierre", "cierre"), ("unity", 1, "cierre", "cierre", "cierre"),
                    ("unity", 2, "autor", "agente", "compuertas")]
    assert all(set(r) == FIELDS for r in data["cola"])
    assert data["cola"][2]["ticket"] == "T-001" and data["cola"][2]["pid"] == ME


def test_the_text_shows_the_queue_in_order(repo, capsys):
    locks.reserve("unity", "ci")
    ask("autor", locks.AGENT, since=time.time() - 12 * 60 - 5)
    ask("cierre", locks.CLOSING)
    assert cli.main(["lock", "-C", str(repo)]) == 0
    lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
    assert lines[2:] == ["1.º cierre [cierre], espera 0 min", "2.º autor [agente], espera 12 min"]


@pytest.mark.parametrize("env, clase", [
    ({}, "cierre"),
    ({"ORQ_MODE": "maestro"}, "otro"),
    ({"ORQ_MODE": "author", "ORQ_ROLE": "autor", "ORQ_TICKET": "T-001"}, "agente"),
    ({"ORQ_MODE": "author", "ORQ_ROLE": "integrador", "ORQ_TICKET": "T-001"}, "cierre"),
    ({"ORQ_MODE": "gate", "ORQ_ROLE": "compuerta", "ORQ_TICKET": "T-001"}, "compuertas"),
    ({"ORQ_ROLE": "compuerta", "ORQ_TICKET": "T-001"}, "compuertas"),         # the orq of the person runs the gate
])
def test_the_class_goes_by_who_calls_and_only_the_person_chooses_it(repo, monkeypatch, capsys, env, clase):
    for key, value in {**env, "ORQ_LOCK_PROJECT": "juego"}.items():
        monkeypatch.setenv(key, value)
    argv = ["lock", "reserve", "--by", "x", "--name", "adb", "-C", str(repo)]
    chosen = cli.main([*argv, "--prioridad", "otro"])
    assert chosen == (0 if not env else 1)
    locks.release("adb")
    assert cli.main(argv) == 0
    hold = locks.holder_of("adb")
    assert locks.CLASS_NAMES[hold.clase] == clase
    # an agent works in a copy whose folder says another name: its project is the one orq told it
    assert (hold.project, hold.ticket) == (("juego", "T-001") if "ORQ_TICKET" in env else (load_profile(repo).name, ""))


# -- the scheduler and the integration -----------------------------------------------------------------------------

def _research(hub: Hub, ticket_id: str = "T-001", **kw) -> None:
    hub.mailbox.create(Ticket(id=ticket_id, kind="research", title="mirar", locks=["phone"],
                              author=AgentReq(engine="claude", model="haiku", role="investigador"), **kw))


async def test_a_ticket_does_not_pass_a_wait_of_its_class_that_came_before(repo):
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "ok"})
    scheduler = Scheduler(hub)
    _research(hub)
    try:
        ask("a mano", locks.AGENT, "phone", take=False)
        scheduler.tick()
        assert not scheduler.active and "a mano va delante" in scheduler.waiting["T-001"]
        [_, mine] = locks.waits()
        assert (mine.entry.ticket, mine.entry.clase, mine.entry.pid, mine.place) == ("T-001", locks.AGENT, ME, 2)
        assert ask("a mano", locks.AGENT, "phone").ok
        scheduler.tick()
        assert not scheduler.active
        locks.release("phone")
        scheduler.tick()
        await asyncio.wait_for(scheduler.active["T-001"], 60)
        assert hub.mailbox.get("T-001").state == M.DONE and locks.waits() == [] and locks.holder_of("phone") is None
    finally:
        await hub.stop_all()


async def test_a_ticket_that_cannot_start_leaves_the_queue_and_comes_back_to_its_place(repo, monkeypatch):
    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    _research(hub)
    locks.reserve("phone", "otro")
    scheduler.tick()
    [wait] = locks.waits()
    real = hub.load
    monkeypatch.setattr(hub, "load", lambda *a: (9, 1, "[A]"))   # no seat: nobody waits for one that cannot go
    scheduler.tick()
    assert locks.waits() == []
    monkeypatch.setattr(hub, "load", real)
    scheduler.tick()
    assert locks.waits()[0].entry.since == wait.entry.since
    hub.mailbox.transition("T-001", M.CANCELLED, "ya no")
    scheduler.tick()
    assert locks.waits() == []


async def test_a_ticket_that_goes_after_another_does_not_wait_in_the_queue_meanwhile(repo):
    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    locks.reserve("unity", "ci")
    hub.mailbox.create(Ticket(id="T-001", title="x", state=M.AWAITING_HUMAN))
    for ticket_id, after in (("T-002", ["T-001"]), ("T-003", [])):
        hub.mailbox.create(Ticket(id=ticket_id, title="y", state=M.QUEUED, locks=["unity"], after=after,
                                  author=AgentReq(model="opus", role="autor")))
    scheduler._tick()
    assert set(locks.ticket_waits(hub.profile.name)) == {"T-003"} and not scheduler.active


def test_health_knows_the_locks_this_project_waits_for_by_its_queue(repo):
    hub = Hub(load_profile(repo))
    locks.reserve("unity", "ci", project="otro")
    data = locks._load()
    data["holds"]["unity"]["since"] -= 3 * 3600
    locks._save(data)
    locks.ask(["unity"], "autor", pid=os.getpid(), project="tercero")
    assert salud.session_checks(hub) == []                      # neither the holder nor who waits is of this project
    locks.ask(["unity"], "autor", pid=os.getpid(), project=hub.profile.name)
    [problem] = salud.session_checks(hub)
    assert problem.key.startswith("lock-long:unity:ci:")


async def test_what_waits_in_the_middle_of_a_ticket_leaves_the_queue_when_it_is_cancelled(repo, monkeypatch):
    monkeypatch.setenv("ORQ_LOCK_POLL", "0.05")
    (repo / "orq.toml").write_text("[gates.g]\ncmd = 'x'\nlocks = ['adb']\n", encoding="utf-8")
    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    _research(hub, state=M.AUTHORING)
    locks.reserve("phone", "otro")
    locks.reserve("adb", "otro")
    author = asyncio.create_task(scheduler._hold_locks("T-001"))
    await asyncio.sleep(0.2)
    assert [w.entry.clase for w in locks.waits()] == [locks.AGENT]
    author.cancel()
    with pytest.raises(asyncio.CancelledError):
        await author
    assert locks.waits() == []
    gate = asyncio.create_task(scheduler._gate_locks("T-001", "g"))
    await asyncio.sleep(0.2)
    assert [w.entry.clase for w in locks.waits()] == [locks.GATE]
    hub.mailbox.transition("T-001", M.CANCELLED, "ya no")
    with pytest.raises(TicketStopped):
        await asyncio.wait_for(gate, 10)
    assert locks.waits() == []
    ticket = hub.mailbox.get("T-001")
    ticket.state = M.MERGING                                    # a gate of an integration is a step of it
    assert scheduler._lock_class(ticket, gate=True) == locks.CLOSING


async def test_publishing_waits_in_the_queue_with_wait(repo, monkeypatch):
    from orq.core import publicar

    monkeypatch.setenv("ORQ_LOCK_POLL", "0.05")
    profile = load_profile(repo)

    async def done(*a, **kw):
        return "publicada"
    monkeypatch.setattr(publicar, "_locked", done)
    locks.reserve("main", "otro")
    told: list[str] = []
    task = asyncio.create_task(publicar.publish(profile, caller="humano", wait_min=1, on_wait=told.append))
    await asyncio.sleep(0.5)
    [wait] = locks.waits()
    assert wait.entry.clase == locks.CLOSING and "otro" in told[0]
    locks.release("main")
    assert await asyncio.wait_for(task, 20) == "publicada" and locks.waits() == [] and locks.holder_of("main") is None


async def test_a_ticket_paused_for_quota_comes_back_to_its_place(repo, monkeypatch):
    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    _research(hub)
    locks.reserve("phone", "otro")
    scheduler._tick()
    [wait] = locks.waits()
    monkeypatch.setattr(hub.quota, "can_dispatch", lambda *a: (False, "sin cuota"))
    scheduler._tick()
    scheduler._tick()
    assert hub.mailbox.get("T-001").state == M.PAUSED_QUOTA and locks.waits() == []
    monkeypatch.setattr(hub.quota, "can_dispatch", lambda *a: (True, ""))
    monkeypatch.setattr("orq.core.resume.auto_resume", lambda hub: True)
    scheduler._tick()
    scheduler._tick()
    assert locks.waits()[0].entry.since == wait.entry.since


@pytest.mark.parametrize("ends", ["the time is up", "the session it works for closed"])
def test_a_worker_that_starts_nothing_more_leaves_the_queue(repo, monkeypatch, ends):
    """`orq work` may stay for hours with what is under way: its waits would hold back every other project."""
    _research(Hub(load_profile(repo)))
    locks.reserve("phone", "otro")
    seen: dict[str, list] = {}
    real_tick, real_look = Scheduler.tick, Scheduler.look_at_pleno
    owner = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)

    def tick(self):
        real_tick(self)
        seen.setdefault("working", [w.entry.ticket for w in locks.waits()])
        if ends != "the time is up":
            owner.kill()
            owner.wait()
            self.background.add(asyncio.get_running_loop().create_task(under_way(self)))

    async def under_way(self):              # something still ends after the owner has gone
        while "gone" not in seen:
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.5)
        seen["leaving"] = locks.waits()
        self.background.clear()

    def look(self):
        real_look(self)
        if owner.poll() is not None:
            seen["gone"] = []

    async def drain(self):
        seen.setdefault("leaving", locks.waits())
    monkeypatch.setattr(Scheduler, "tick", tick)
    monkeypatch.setattr(Scheduler, "look_at_pleno", look)
    monkeypatch.setattr(Scheduler, "drain", drain)
    try:
        how = ["--hours", "0.0001"] if ends == "the time is up" else ["--while-pid", str(owner.pid)]
        assert cli.main(["work", *how, "-C", str(repo)]) == 0
    finally:
        owner.kill()
        owner.wait()
    assert seen["working"] == ["T-001"] and seen["leaving"] == []


# -- a file that cannot be read or written -------------------------------------------------------------------------

def _busy(*a, **kw):
    raise PermissionError("ocupado")


def test_a_file_that_cannot_be_read_changes_nothing_and_is_never_shown_as_free(repo, monkeypatch, capsys):
    locks.reserve("unity", "ci")
    ask("autor", locks.AGENT)
    before = locks.locks_file().read_text(encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(locks, "_read", _busy)
        turn = ask("yo", locks.CLOSING, "adb")
        assert not turn.ok and not turn.refused and "no se pudo cambiar" in turn.why
        with pytest.raises(OSError):
            locks.withdraw("autor", ME)
        assert locks.release_all(["unity"], "ci") == ["unity"]
        for argv in (["status"], ["status", "--json"], ["release", "--name", "unity", "--by", "ci"]):
            assert cli.main(["lock", *argv, "-C", str(repo)]) == 1
            out = capsys.readouterr()
            assert out.out == "" and "No se pudo mirar o cambiar los cerrojos" in out.err
    assert locks.locks_file().read_text(encoding="utf-8") == before


async def test_a_lock_that_cannot_be_given_back_does_not_keep_its_ticket_at_work_and_is_given_back_later(
        repo, monkeypatch):
    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    _research(hub)
    real = locks._alone

    async def breaks(ticket_id):
        monkeypatch.setattr(locks, "_alone", _busy)
    monkeypatch.setattr(scheduler, "run_ticket", breaks)
    scheduler.active["T-001"] = None
    await scheduler._guard("T-001")
    assert not scheduler.active and locks.holder_of("phone").holder.endswith("T-001")

    # the same ticket takes it again before it was given back: it is in use, and it ends given back
    async def works(ticket_id):
        scheduler._settle_locks()
        assert locks.holder_of("phone") is not None
        monkeypatch.setattr(locks, "_alone", _busy)
    monkeypatch.setattr(locks, "_alone", real)
    monkeypatch.setattr(scheduler, "run_ticket", works)
    await scheduler._guard("T-001")
    assert locks.holder_of("phone") is not None
    monkeypatch.setattr(locks, "_alone", real)
    hub.mailbox.transition("T-001", M.CANCELLED, "ya no")
    scheduler._tick()
    assert locks.holder_of("phone") is None and not scheduler._owed


async def test_an_entry_that_could_not_leave_the_queue_leaves_it_in_the_next_pass(repo, monkeypatch):
    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    _research(hub)
    locks.reserve("phone", "otro")
    scheduler._tick()
    hub.mailbox.transition("T-001", M.CANCELLED, "ya no")
    with monkeypatch.context() as patch:
        patch.setattr(locks, "_read", _busy)
        scheduler._tick()
    assert [w.entry.ticket for w in locks.waits()] == ["T-001"]
    scheduler._tick()
    assert locks.waits() == []


async def test_a_gate_gives_back_only_what_it_took_even_when_a_read_failed(repo, monkeypatch):
    (repo / "orq.toml").write_text("[gates.g]\ncmd = 'x'\nlocks = ['main', 'adb']\n", encoding="utf-8")
    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    _research(hub, state=M.AUTHORING)
    assert ask(scheduler._lock_holder("T-001"), locks.CLOSING, "main", project=hub.profile.name).ok
    monkeypatch.setattr(locks, "_load", lambda: locks._clean({}))       # what a failed read looks like
    assert await scheduler._gate_locks("T-001", "g") == ["adb"]


def test_the_computer_is_not_searched_for_an_editor_at_every_look(monkeypatch):
    from orq.core import gpu

    monkeypatch.setattr(locks, "_outside_holder", OUTSIDE)
    looks: list[int] = []
    monkeypatch.setattr(gpu, "find_blockers", lambda: looks.append(1) or [gpu.Blocker("Unity", 1, "Editor abierto")])
    assert all("sin reserva" in ask(f"T-{n}", locks.AGENT).why for n in range(5)) and looks == [1]
    monkeypatch.setattr(locks, "OUTSIDE_S", 0)
    ask("T-0", locks.AGENT)
    assert looks == [1, 1]


# -- the clock of an author ----------------------------------------------------------------------------------------

def _spec(tmp_path, turn_s: float, max_s: float) -> TicketSpec:
    return TicketSpec(agent_id="autor-1", engine="claude", model="opus", cwd=tmp_path, ticket_id="T-001", timeout_s=turn_s,
                      lock_project="juego", lock_names=["Unity"], lock_wait_max_min=max_s / 60)


async def _run(spec: TicketSpec, monkeypatch, sleep_s: float) -> AgentRun:
    monkeypatch.setenv("FAKE_SLEEP", str(sleep_s))
    monkeypatch.setenv("ORQ_LOCK_LOOK_S", "0.1")
    run = AgentRun(spec, lambda ev: None, argv_override=[sys.executable, str(FAKE_CLI), "claude", "slow"])
    await run.start("hola")
    return run


async def test_the_time_in_the_queue_of_a_lock_does_not_count_against_the_turn(tmp_path, monkeypatch, others):
    """10 minutes of turn and 15 waiting, in seconds divided by 200: it was cut at 10."""
    locks.reserve("unity", "otro")
    pid = others()
    ask("autor", locks.AGENT, pid=pid, project="juego", ticket="T-001", agent="autor-1")
    run = await _run(_spec(tmp_path, 3, 60), monkeypatch, 5.5)
    await asyncio.sleep(4.5)
    assert run.running and run.lock_wait.text == "espera cerrojo unity (0 min, 1.º)"
    locks.withdraw("autor", pid)
    outcome = await asyncio.wait_for(run.wait(), 20)
    assert outcome.ok and outcome.lock_wait_s >= 4


@pytest.mark.parametrize("project, ticket, agent", [("otro", "T-001", "autor-1"), ("juego", "T-002", "autor-1"),
                                                    ("juego", "T-001", "revisor-1")])
async def test_the_wait_of_someone_else_does_not_stop_the_clock(tmp_path, monkeypatch, others, project, ticket, agent):
    locks.reserve("unity", "otro")
    ask("x", locks.AGENT, pid=others(), project=project, ticket=ticket, agent=agent)
    run = await _run(_spec(tmp_path, 1, 60), monkeypatch, 30)
    outcome = await asyncio.wait_for(run.wait(), 20)
    assert outcome.end_reason == "tiempo agotado" and not outcome.lock_wait_exceeded


@pytest.mark.parametrize("case", ["a name nobody declared", "its own ticket has it", "nobody has it"])
async def test_an_agent_cannot_stop_its_own_clock(tmp_path, monkeypatch, others, case):
    name = "x" if case == "a name nobody declared" else "unity"
    if case == "its own ticket has it":
        locks.reserve(name, "a", project="juego", ticket="T-001")
    elif case != "nobody has it":
        locks.reserve(name, "a", project="otro")
    ask("b", locks.AGENT, name, pid=others(), project="juego", ticket="T-001", agent="autor-1", take=False)
    run = await _run(_spec(tmp_path, 1, 60), monkeypatch, 30)
    outcome = await asyncio.wait_for(run.wait(), 20)
    assert outcome.end_reason == "tiempo agotado" and outcome.lock_wait_s == 0


def test_a_wait_has_a_top_even_when_the_profile_says_zero(tmp_path):
    assert AgentRun(_spec(tmp_path, 1, 0), lambda ev: None)._lock_max_s == 240 * 60


def test_the_declared_locks_are_the_profiles_the_tickets_and_its_gates(repo):
    (repo / "orq.toml").write_text(
        "[project]\nlocks = ['unity']\n[integrate]\nlocks = ['main']\n[gates.g]\ncmd = 'x'\nlocks = ['adb']\n"
        "[gates.otra]\ncmd = 'x'\nlocks = ['ajeno']\n", encoding="utf-8")
    scheduler = Scheduler(Hub(load_profile(repo)))
    ticket = Ticket(id="T-001", title="x", locks=["phone"], gates=["g"])
    assert set(scheduler._declared_locks(ticket)) == {"unity", "main", "phone", "adb"}


@pytest.mark.parametrize("orphan", [False, True])
async def test_the_wait_an_agent_started_dies_with_its_turn(repo, tmp_path, monkeypatch, orphan):
    """It would take the lock later with nobody to give it back. An orphan (its parent ended first, as with a command
    left in the background) is not in the tree of the agent's process."""
    monkeypatch.setenv("PYTHONPATH", SRC)
    monkeypatch.setenv("ORQ_LOCK_LOOK_S", "0.1")
    locks.reserve("unity", "otro")
    wait = [sys.executable, "-c", "import sys; from orq.cli import main; sys.exit(main(sys.argv[1:]))", "lock", "reserve",
            "--by", "yo", "--name", "unity", "--wait", "-C", str(repo)]
    launch = f"import subprocess; subprocess.Popen({wait!r}, stdout=-3, stderr=-3)"
    if orphan:
        launch = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {launch!r}])"
    run = AgentRun(_spec(tmp_path, 60, 60), lambda ev: None,
                   argv_override=[sys.executable, "-c", launch + "; import time; time.sleep(60)"])
    await run.start()
    for _ in range(300):
        if run.lock_wait is not None:
            break
        await asyncio.sleep(0.1)
    pid = run.lock_wait.entry.pid
    await run.stop("cortado")
    for _ in range(50):
        if not lock.pid_alive(pid):
            break
        await asyncio.sleep(0.1)
    survived = lock.pid_alive(pid)
    if survived:
        os.kill(pid, 9)                     # not left running for an hour and a half by a test that fails
    assert not survived and locks.waits() == []
    locks.release("unity")
    await asyncio.sleep(0.5)
    assert locks.holder_of("unity") is None


def _waiting_author(repo: Path, others, monkeypatch) -> tuple[Hub, Scheduler]:
    """An author whose turn is in the queue of a lock from its start, with half a second of top."""
    monkeypatch.setenv("FAKE_SLEEP", "60")
    monkeypatch.setenv("ORQ_LOCK_LOOK_S", "0.1")
    (repo / "orq.toml").write_text("[project]\nname = 'juego'\nlocks = ['unity']\n[limits]\nlock_wait_max_min = 0.01\n", encoding="utf-8")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "slow"})
    locks.reserve("unity", "otro")
    ask("el autor", locks.AGENT, pid=others(), project="juego", ticket="T-001")
    return hub, Scheduler(hub)


async def test_past_its_top_the_turn_ends_with_its_own_reason_and_the_ticket_goes_back_to_the_queue(
        repo, others, monkeypatch):
    hub, scheduler = _waiting_author(repo, others, monkeypatch)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x",
                              author=AgentReq(engine="claude", model="opus", role="autor", timeout_min=10)))
    try:
        final = await asyncio.wait_for(scheduler.run_ticket("T-001"), 60)
    finally:
        await hub.stop_all()
    assert final.state == M.QUEUED and [h.state for h in final.history[-2:]] == [M.WAITING_LOCK, M.QUEUED]
    assert LOCK_WAIT_REASON in final.history[-2].note
    [run] = final.runs
    assert run.ok is None and run.lock_wait_s > 0 and "tiempo agotado" not in run.note
    # neither a failed run of its model nor a correction, whatever becomes of the ticket
    facts = evaluacion.run_facts(final)
    assert [f.ok for f in facts] == [None] and evaluacion.escalation_causes(final) == [] and final.round == 0
    [view] = hub.fleet.agents.values()
    assert view.state == fleet.STOPPED and not view.lock_wait


def test_an_agy_author_has_room_in_its_own_clock_for_the_wait(tmp_path):
    """agy ends its turn by itself at ``--print-timeout``: orq's clock is the one that counts."""
    from orq.adapters.agy import AgyAdapter

    spec = TicketSpec(agent_id="a", engine="agy", model="gemini-4-neon", cwd=tmp_path, ticket_id="T-001",
                      timeout_s=600 + 14400, turn_s=600, lock_project="juego", lock_wait_max_min=240)
    assert "15000s" in AgyAdapter().build_argv(spec) and AgentRun(spec, lambda ev: None)._limit_s == 600


# -- what is shown -------------------------------------------------------------------------------------------------

def test_an_agent_that_waits_for_a_lock_is_shown_waiting_not_silent(repo, capsys, others):
    view = fleet.AgentView("a", "autor", "claude", "opus", ticket_id="T-001", state=fleet.THINKING, activity="piensa",
                           last_event=time.time() - 3600)
    assert view.shown_state() == fleet.SILENT
    view.lock_wait = "espera cerrojo unity (12 min, 2.º)"
    assert view.shown_state() == fleet.WAIT_LOCK and view.live
    row = [cell.plain for cell in render.fleet_row(view, time.time(), 600)]
    assert fleet.WAIT_LOCK in row and view.lock_wait in row
    ticket = Ticket(id="T-001", title="x", state=M.AUTHORING, author=AgentReq(model="opus"))
    assert view.lock_wait in render.ticket_row(ticket, view.lock_wait)[2].plain

    profile = load_profile(repo)
    Hub(profile).mailbox.create(ticket)
    locks.reserve("unity", "otro")
    ask("cierre", locks.CLOSING)
    ask("autor", locks.AGENT, pid=others(), project=profile.name, ticket="T-001", since=time.time() - 12 * 60 - 5)
    assert cli.main(["status", "-C", str(repo)]) == 0
    assert "espera cerrojo unity (12 min, 2.º)" in capsys.readouterr().out


def test_an_integration_in_the_queue_of_a_lock_is_not_stuck(repo):
    profile = load_profile(repo)
    hub = Hub(profile)
    ticket = Ticket(id="T-005", title="x", state=M.MERGING)
    ticket.merge_steps = [{"key": "gate:g", "label": "g", "state": "run", "start": time.time() - 10 * 3600}]
    hub.mailbox.create(ticket)
    assert [p.key for p in salud.outside_checks(hub.state_dir, profile.name) if p.key.startswith("merge-long")]
    locks.reserve("unity", "otro")
    ask("orq x T-005", locks.CLOSING, project=profile.name, ticket="T-005")
    assert salud.outside_checks(hub.state_dir, profile.name) == []


def test_a_step_that_waited_for_its_lock_starts_when_it_gets_it(repo):
    from orq.core.integrate import Steps

    hub = Hub(load_profile(repo))
    hub.mailbox.create(Ticket(id="T-005", title="x", state=M.MERGING))
    steps = Steps(hub.mailbox, "T-005")
    steps.plan([("gate:g", "g")])
    steps.run("gate:g")
    steps.items[0]["start"] -= 3600
    steps.mark("gate:g", "run", "espera: x")
    steps.restart("gate:g", "con su cerrojo")
    [step] = hub.mailbox.get("T-005").merge_steps
    assert step["state"] == "run" and time.time() - step["start"] < 60 and "end" not in step


# -- other versions of orq, and the same name in two projects ------------------------------------------------------

def test_what_is_written_can_be_read_by_an_orq_that_knows_no_new_field(orq_home):
    """orq 0.13 does ``Hold(**raw)``: one field more in ``holds`` stopped every session that was open."""
    assert locks.reserve("unity", "maestro", "probar", 10, project="uno", ticket="T-001", clase=locks.GATE)[0]
    data = json.loads(locks.locks_file().read_text(encoding="utf-8"))
    assert set(data["holds"]["unity"]) == {"holder", "purpose", "since", "until", "pid"}
    hold = locks.holder_of("unity")
    assert (hold.project, hold.ticket, hold.clase) == ("uno", "T-001", locks.GATE)
    assert locks._load()["holds"]["unity"]["project"] == "uno"      # what core/salud.py and core/eventos.py read
    # that orq gives the lock to someone else and leaves the rest of the file as it was
    data["holds"]["unity"] = {"holder": "maestro", "purpose": "", "since": time.time() + 1, "until": None, "pid": None}
    locks.locks_file().write_text(json.dumps(data), encoding="utf-8")
    assert locks.holder_of("unity").project == "" and locks.holder_of("unity").clase is None


def test_unknown_fields_are_ignored_and_kept_in_holds_and_in_the_queue(orq_home):
    ask("autor", locks.AGENT, take=False)
    data = json.loads(locks.locks_file().read_text(encoding="utf-8"))
    data["queue"][0]["nuevo"] = data["otro"] = 1
    data["holds"]["adb"] = {"holder": "ci", "since": time.time(), "project": "uno", "nuevo": 1}
    locks.locks_file().write_text(json.dumps(data), encoding="utf-8")
    assert [w.entry.holder for w in locks.waits()] == ["autor"] and locks.holder_of("adb").project == "uno"
    assert locks.reserve("phone", "yo")[0]
    data = json.loads(locks.locks_file().read_text(encoding="utf-8"))
    assert data["otro"] == 1 and data["queue"][0]["nuevo"] == 1 and data["detalles"]["adb"]["nuevo"] == 1


def test_the_maestro_of_another_project_does_not_touch_the_lock_of_this_one(repo, tmp_path, capsys):
    other = tmp_path / "otro-juego"
    other.mkdir()
    who = ["--by", "maestro", "--name", "unity"]
    mine, theirs = ["-C", str(repo)], ["-C", str(other)]
    assert cli.main(["lock", "reserve", "--minutes", "10", *who, *mine]) == 0
    before = locks.holder_of("unity")
    capsys.readouterr()
    assert cli.main(["lock", "reserve", *who, *theirs]) == 1
    assert "tomado por maestro, desde las" in (err := capsys.readouterr().err) and f"(proyecto {repo.name})" in err
    assert cli.main(["lock", "reserve", "--renew", "--minutes", "90", *who, *theirs]) == 1
    assert cli.main(["lock", "release", *who, *theirs]) == 1
    assert f"es de maestro del proyecto {repo.name}" in capsys.readouterr().err and locks.holder_of("unity") == before
    # in the queue they are two as well, and each takes it in its turn
    ask("maestro", locks.OTHER, project="otro-juego", take=False)
    assert cli.main(["lock", "release", *who, *mine]) == 0
    assert "maestro (proyecto otro-juego) va delante" in ask("maestro", locks.OTHER, project=repo.name,
                                                              join=False).why
    assert ask("maestro", locks.OTHER, project="otro-juego").ok
    assert not locks.can_take("unity", "maestro", project=repo.name)[0]


def test_a_maestro_without_by_gives_back_only_what_is_of_its_project(repo, monkeypatch):
    locks.reserve("unity", "ci", project="otro")
    argv = ["lock", "release", "--name", "unity", "-C", str(repo)]
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert cli.main(argv) == 1 and locks.holder_of("unity") is not None
    monkeypatch.delenv("ORQ_MODE")
    assert cli.main(argv) == 0 and locks.holder_of("unity") is None     # the person, as always


def test_a_hold_whose_project_nobody_wrote_goes_by_its_name(repo):
    """Taken by an orq of before: whoever took it still gives it back with the same command."""
    locks.reserve("unity", "ci")
    assert locks.holder_of("unity").project == ""
    assert cli.main(["lock", "release", "--name", "unity", "--by", "ci", "-C", str(repo)]) == 0
    assert locks.holder_of("unity") is None


def test_a_git_worktree_is_of_its_project(repo, tmp_path):
    """Reserved in a worktree and given back from the project's folder, as scripts do."""
    from conftest import git

    git(repo, "worktree", "add", "-q", str(tmp_path / "cierre"))
    argv = ["--name", "unity", "--by", "ci"]
    assert cli.main(["lock", "reserve", *argv, "-C", str(tmp_path / "cierre")]) == 0
    assert locks.holder_of("unity").project == repo.name
    assert cli.main(["lock", "release", *argv, "-C", str(repo)]) == 0 and locks.holder_of("unity") is None


def test_a_maestro_asks_as_its_own_project_even_with_c(repo, tmp_path, monkeypatch):
    other = tmp_path / "otro-juego"
    other.mkdir()
    monkeypatch.setenv("ORQ_MODE", "maestro")
    monkeypatch.setenv("ORQ_PROJECT", str(repo))
    assert cli.main(["lock", "reserve", "--name", "adb", "--by", "maestro", "-C", str(other)]) == 0
    assert locks.holder_of("adb").project == repo.name


def test_only_the_person_forces_and_the_maestro_with_full_power_within_its_project(repo, monkeypatch, capsys):
    def forced(name: str = "main") -> int:
        code = cli.main(["lock", "reserve", "--by", "maestro", "--name", name, "--force", "-C", str(repo)])
        said.append(capsys.readouterr().err)
        return code
    said: list[str] = []
    mine = load_profile(repo).name
    locks.reserve("main", "maestro", project="otro")
    locks.reserve("adb", "ci", project=mine)
    locks.reserve("phone", "ci")                                # taken by an orq that does not say its project
    before = {n: locks.holder_of(n) for n in ("main", "adb", "phone")}
    for env in ({"ORQ_MODE": "maestro"}, {"ORQ_MODE": "author", "ORQ_ROLE": "autor", "ORQ_TICKET": "T-001"},
                {"ORQ_MODE": "gate", "ORQ_ROLE": "compuerta", "ORQ_TICKET": "T-001"}):
        with monkeypatch.context() as patch:
            for key, value in {**env, "ORQ_PROJECT": str(repo)}.items():
                patch.setenv(key, value)
            for name in before:
                assert forced(name) == 1 and "--force es de la persona" in said[-1]
    assert {n: locks.holder_of(n) for n in before} == before
    pleno.turn_on(load_profile(repo).state_dir, by="humano", hours=1, objective="probar")
    with monkeypatch.context() as patch:
        patch.setenv("ORQ_MODE", "maestro")
        patch.setenv("ORQ_PROJECT", str(repo))
        assert forced("main") == 1 and "no es del proyecto" in said[-1]
        assert forced("phone") == 1 and "no dice de qué proyecto es" in said[-1]
        assert forced("adb") == 0 and locks.holder_of("adb").holder == "maestro"
    assert any("--force" in str(r.get("what")) for r in pleno.records(load_profile(repo).state_dir))
    assert (locks.holder_of("main"), locks.holder_of("phone")) == (before["main"], before["phone"])
    assert forced("main") == 0 and locks.holder_of("main").project == mine      # the person
