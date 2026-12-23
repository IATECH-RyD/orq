"""A Maestro with nothing to do is not woken in a loop: health notices only about what is this project's, stale ones
dropped, and resuming after a quota cut with a limit (core/salud.py, core/avisos.py, core/resume.py)."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from conftest import deliver_notices, fake_argv

from orq import cli
from orq.config import GateSpec, MaestroSpec, load_profile
from orq.core import avisos, events as E, locks, models as M, salud
from orq.core.hub import Hub
from orq.core.maestro import MaestroSession
from orq.core.models import Decision, Ticket
from orq.core.resume import RESUME_TEXT
from orq.core.scheduler import Scheduler

HOURS_3 = 3 * 3600


def _aged(name: str, seconds: float = HOURS_3) -> None:
    """The lock as if it had been taken that long ago."""
    data = locks._load()
    next(raw for key, raw in data["holds"].items() if locks.label(key) == name)["since"] -= seconds
    locks._save(data)


def _problems(hub: Hub) -> list[salud.Problem]:
    return salud.outside_checks(hub.state_dir, hub.profile.name)


class Case:
    """A project with its scheduler and a real Maestro session on the scripted CLI, whose next turns end as told."""

    def __init__(self, repo, tmp_path, monkeypatch) -> None:
        self.log, self.scenario = tmp_path / "recibido.ndjson", tmp_path / "escenario"
        monkeypatch.setenv("FAKE_LOG", str(self.log))
        monkeypatch.setenv("FAKE_SCENARIO", str(self.scenario))
        self.repo = repo
        self.ends("ok")
        self.open()

    def open(self) -> None:
        """A session of orq's: again for what a restart does."""
        self.hub = Hub(load_profile(self.repo))
        self.hub.argv_factory = fake_argv({"*": "switch"})
        self.scheduler = Scheduler(self.hub)
        self.scheduler._salud = salud.Watch(every=0)
        self.session = MaestroSession(self.hub, MaestroSpec.parse("claude:opus@high"))
        self.scheduler.watch.maestro = lambda: self.session
        self.turns, self.statuses = 0, []
        self.hub.subscribe(self._saw)

    def _saw(self, ev) -> None:
        self.turns += ev.kind == E.RESULT
        if ev.kind == E.STATUS and ev.data.get("moment"):
            self.statuses.append(ev.data)

    def ends(self, scenario: str) -> None:
        self.scenario.write_text(scenario, encoding="utf-8")

    def received(self) -> list[str]:
        return [json.loads(line)["text"] for line in self.log.read_text(encoding="utf-8").splitlines()]

    def waiting(self) -> list[str]:
        return [i["text"] for i in self.hub.avisos._items or []]

    async def says(self, text: str) -> None:
        await self.session.send(text)
        await self.session.run.wait_turn()

    async def settle(self) -> None:
        self.scheduler.tick()
        await deliver_notices(self.hub)
        if self.session.busy:
            await self.session.run.wait_turn()

    async def window(self) -> None:
        """What is due goes out, the account's window resets, and what orq does then goes out too."""
        await self.settle()
        self.hub.quota.pools.clear()
        await self.settle()

    def capped_statuses(self) -> list[dict]:
        return [s for s in self.statuses if "ya no se reanuda" in s["title"]]

    async def close(self) -> None:
        await self.session.close()


@pytest.fixture
async def case(repo, tmp_path, monkeypatch):
    made = Case(repo, tmp_path, monkeypatch)
    yield made
    await made.close()


async def test_the_real_case_a_lock_of_another_project_and_a_dry_account_opens_no_turn(case):
    await case.says("hola")                                             # it has a process: it can be told things
    locks.reserve("main", "orq otro T-009", "integrando")
    _aged("main")
    case.ends("quota")
    case.turns = 0
    for _ in range(8):
        await case.window()
    assert case.turns == 0 and not case.waiting()


async def test_a_notice_turn_cut_with_nothing_open_is_not_resumed_and_waits_for_the_person(case):
    await case.says("hola")
    case.ends("quota")
    case.turns = 0
    case.hub.avisos.add("Salud: algo raro")
    for _ in range(4):
        await case.window()
    assert case.turns == 1 and not case.capped_statuses()
    [told] = [s for s in case.statuses if s["moment"] == "quota"]
    assert "No hay nada a medias" in told["text"] and "Se reanuda solo" not in told["text"]
    assert case.waiting() == ["Salud: algo raro"]                       # no «carry on» queued behind it
    # an informative one asks for nothing: it does not wake it either
    case.ends("ok")
    case.hub.avisos.add("orq rsi tiene 1 propuesta", urgent=False)
    await deliver_notices(case.hub, after=avisos.MAX_WAIT_S + 60)
    assert case.turns == 1
    await case.says("¿qué tal?")
    last = case.received()[-1]
    assert "Salud: algo raro" in last and "propuesta" in last and "¿qué tal?" in last and RESUME_TEXT[16:60] not in last
    assert not case.waiting() and not (case.hub.state_dir / avisos.FILE).exists()


async def test_the_next_notice_that_asks_to_act_takes_what_was_held(case):
    await case.says("hola")
    case.ends("quota")
    case.hub.avisos.add("Salud: lo de antes")
    await case.window()
    case.ends("ok")
    case.turns = 0
    case.hub.avisos.add("[mensaje de Inicio] ¿seguimos?")
    await case.settle()
    assert case.turns == 1 and "lo de antes" in case.received()[-1] and "¿seguimos?" in case.received()[-1]
    assert not case.waiting()


async def test_what_the_person_said_is_resumed_with_nothing_open(case):
    case.ends("quota")
    await case.says("hazme esto")
    case.ends("ok")
    case.turns = 0
    await case.window()
    assert case.turns == 1 and RESUME_TEXT[16:60] in case.received()[-1]


async def test_work_half_done_by_the_maestro_is_resumed(case):
    await case.says("hola")
    case.ends("busy-quota")
    case.hub.avisos.add("Salud: algo raro")
    await case.settle()
    case.ends("ok")
    case.turns = 0
    case.hub.quota.pools.clear()
    await case.settle()
    assert case.turns == 1 and RESUME_TEXT[16:60] in case.received()[-1]


@pytest.mark.parametrize("opened", ["ticket", "decision"])
async def test_with_something_open_it_is_resumed_twice_and_then_the_person_is_told_once(case, opened):
    await case.says("hola")
    if opened == "ticket":
        case.hub.mailbox.create(Ticket(id="T-001", title="x", state=M.AWAITING_HUMAN))
    else:
        case.hub.decisions.save(Decision(id="D-001", question="¿Sigo?"))
    case.ends("quota")
    case.turns = 0
    case.hub.avisos.add("Salud: algo raro")
    for _ in range(6):
        await case.window()
    assert case.turns == 3                                              # the cut one and two resumptions
    [told] = case.capped_statuses()
    assert "2 reanudaciones" in told["text"] and "cuota" in told["text"]
    assert case.waiting() == ["Salud: algo raro"]
    # a turn that ends well (a new notice opens it) starts the count again
    case.ends("ok")
    case.hub.avisos.add("Salud: otra cosa")
    await case.settle()
    assert case.turns == 4 and not case.waiting() and case.session.resumes == 0
    case.ends("quota")
    case.turns = 0
    case.hub.avisos.add("Salud: una más")
    for _ in range(6):
        await case.window()
    assert case.turns == 3 and len(case.capped_statuses()) == 2


async def test_the_person_writing_starts_the_count_again(case):
    await case.says("hola")
    case.hub.mailbox.create(Ticket(id="T-001", title="x", state=M.AWAITING_HUMAN))
    case.ends("quota")
    case.hub.avisos.add("Salud: algo raro")
    for _ in range(5):
        await case.window()
    case.turns = 0
    await case.says("¿sigues ahí?")                                     # cut as well
    for _ in range(5):
        await case.window()
    assert case.turns == 3


async def test_what_is_held_and_one_resume_at_most_survive_a_restart(case):
    await case.says("hola")
    case.ends("quota")
    case.hub.avisos.add("Salud: algo raro")
    await case.window()
    await case.close()
    case.open()
    case.ends("ok")
    for _ in range(3):
        await case.window()
    await deliver_notices(case.hub, after=avisos.MAX_WAIT_S + 60)
    assert case.turns == 0 and case.waiting() == ["Salud: algo raro"]
    case.hub.avisos.add(RESUME_TEXT, unless_person=True)
    case.hub.avisos.add(RESUME_TEXT, unless_person=True)
    assert len(case.waiting()) == 2


async def test_two_resumes_left_on_disk_are_read_as_one(repo):
    hub = Hub(load_profile(repo))
    hub.maestro_session = object()
    entry = {"ts": time.time(), "text": RESUME_TEXT.removeprefix(avisos.PREFIX).strip(), "unless_person": True}
    (hub.state_dir / avisos.FILE).write_text(json.dumps([entry, entry]), encoding="utf-8")
    assert len(hub.avisos.take()) == 1


async def test_a_resume_cut_after_a_restart_keeps_what_it_owed(case):
    case.ends("quota")
    await case.says("hazme esto")
    await case.window()                                                 # the resumption is cut too
    case.scheduler.watch.tick()
    await case.close()
    case.open()
    for _ in range(5):
        await case.window()
    # the new session knows from the queued resumption what was owed and how many had been tried
    assert case.turns == 2 and len(case.capped_statuses()) == 1


async def test_a_health_notice_whose_problem_is_gone_is_neither_delivered_nor_opens_a_turn(case):
    await case.says("hola")
    case.hub.mailbox.create(Ticket(id="T-005", title="x", state=M.AWAITING_HUMAN))
    locks.reserve("unity", f"orq {case.hub.profile.name} T-005", "T-005 cierre")
    case.session.quota_cut = True                                       # nothing can go yet
    case.scheduler._health()
    assert any("«unity»" in text for text in case.waiting())
    locks.release("unity")
    case.session.quota_cut = False
    case.turns = 0
    await deliver_notices(case.hub)
    assert case.turns == 0 and not case.waiting() and not (case.hub.state_dir / avisos.FILE).exists()


async def test_a_stale_health_notice_does_not_travel_with_the_persons_words(case):
    await case.says("hola")
    case.hub.mailbox.create(Ticket(id="T-005", title="x", state=M.AWAITING_HUMAN))
    locks.reserve("unity", f"orq {case.hub.profile.name} T-005", "T-005 cierre")
    case.session.quota_cut = True
    case.scheduler._health()
    case.session.quota_cut = False
    locks.release("unity")
    await case.says("¿qué tal?")
    assert case.received()[-1] == "¿qué tal?"


async def test_a_health_notice_of_an_integration_that_ended_is_dropped(case):
    await case.says("hola")
    now = time.time()
    ticket = Ticket(id="T-005", title="x", state=M.MERGING)
    ticket.history.append(M.HistoryItem(state=M.MERGING, note="integrando", ts=now - HOURS_3))
    ticket.merge_steps = [{"key": "agent", "label": "Agente de cierre", "state": "run", "start": now - HOURS_3}]
    case.hub.mailbox.create(ticket)
    case.session.quota_cut = True
    case.scheduler._health()
    assert case.waiting()
    ticket = case.hub.mailbox.get("T-005")
    ticket.state, ticket.merge_steps = M.DONE, []
    case.hub.mailbox.save(ticket)
    case.session.quota_cut = False
    case.turns = 0
    await deliver_notices(case.hub)
    assert case.turns == 0 and not case.waiting()


# -- whose a lock is ---------------------------------------------------------------------------------------------------

def test_a_lock_of_another_project_is_not_this_ones_problem_until_a_ticket_here_waits_for_it(repo):
    hub = Hub(load_profile(repo))
    locks.reserve("main", "orq otro T-009", "integrando")
    _aged("main")
    assert _problems(hub) == []
    hub.mailbox.create(Ticket(id="T-001", title="x", state=M.WAITING_LOCK, locks=["main"]))
    [problem] = _problems(hub)
    assert problem.key.startswith("lock-long:main:orq otro T-009:") and "«main»" in problem.text


def test_a_ticket_queued_for_the_lock_is_waiting_for_it_too(repo):
    hub = Hub(load_profile(repo))
    locks.reserve("unity", "ci")
    _aged("unity")
    hub.mailbox.create(Ticket(id="T-001", title="x", state=M.QUEUED, locks=["Unity"]))
    assert [p.key.split(":")[0] for p in _problems(hub)] == ["lock-long"]


async def test_a_working_ticket_waiting_for_the_lock_counts_as_waiting(repo, monkeypatch):
    monkeypatch.setenv("ORQ_LOCK_POLL", "0.05")
    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    locks.reserve("unity", "ci")
    _aged("unity")
    hub.mailbox.create(Ticket(id="T-001", title="x", state=M.AUTHORING, locks=["unity"]))
    assert salud.session_checks(hub) == []                              # working, not waiting yet
    waiting = asyncio.create_task(scheduler._hold_locks("T-001"))
    await asyncio.sleep(0.2)
    [problem] = salud.session_checks(hub)
    assert problem.key.startswith("lock-long:unity:ci:")
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert salud.session_checks(hub) == []


def test_the_lock_this_projects_maestro_took_is_its_own_and_another_maestros_is_not(repo, monkeypatch):
    hub = Hub(load_profile(repo))
    monkeypatch.setenv("ORQ_MODE", "maestro")
    monkeypatch.setenv("ORQ_PROJECT", str(repo))
    assert cli.main(["lock", "reserve", "--name", "main", "--by", "maestro"]) == 0
    _aged("main")
    [problem] = _problems(hub)
    assert problem.key.startswith("lock-long:main:maestro:") and hub.profile.name in problem.text
    assert salud.outside_checks(hub.state_dir, "otro") == []
    assert locks.holder_of("main").project == hub.profile.name


def test_a_lock_saved_without_its_project_breaks_nothing(repo):
    hub = Hub(load_profile(repo))
    locks._save({"holds": {"main": {"holder": "maestro", "purpose": "", "since": time.time() - HOURS_3}},
                 "requests": {}})
    assert _problems(hub) == [] and locks.holder_of("main").project == ""
    hub.mailbox.create(Ticket(id="T-001", title="x", state=M.WAITING_LOCK, locks=["main"]))
    assert len(_problems(hub)) == 1
    assert locks.release("main") and locks.holder_of("main") is None


def test_a_lock_taken_again_without_a_project_does_not_keep_the_old_one(repo):
    locks.reserve("main", "maestro", project="uno")
    assert locks.holder_of("main").project == "uno"
    assert not locks.reserve("main", "maestro")[0]                      # the same name does not take it twice...
    assert locks.reserve("main", "maestro", force=True)[0]              # ...unless it is forced
    assert locks.holder_of("main").project == ""


async def test_the_scheduler_says_whose_the_locks_it_takes_are(repo):
    hub = Hub(load_profile(repo))
    hub.profile.gates["suite"] = GateSpec(cmd="x", locks=["adb"])
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", title="x", state=M.AUTHORING, locks=["unity"]))
    await scheduler._hold_locks("T-001")                                # before an author's round
    await scheduler._gate_locks("T-001", "suite")                       # for a gate
    assert [locks.holder_of(n).project for n in ("unity", "adb")] == [hub.profile.name] * 2
    hub.mailbox.create(Ticket(id="T-002", title="x", state=M.QUEUED, locks=["phone"]))
    taken: list[str] = []

    async def run_ticket(ticket_id: str) -> None:                       # to start a ticket
        taken.append(locks.holder_of("phone").project)

    scheduler.run_ticket = run_ticket
    await scheduler._guard("T-002")
    assert taken == [hub.profile.name]
