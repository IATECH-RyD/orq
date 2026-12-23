"""Tickets in order: ``--despues-de`` and ``orq ticket despues`` (core/despues.py)."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import deliver_notices, fake_argv, git

from orq import cli
from orq.config import load_profile
from orq.core import despues, models as M, notify, salud
from orq.core.hub import Hub
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler
from orq.rc.bridge import ticket_summary
from orq.tui import render


class Maestro:
    """What core/avisos.py needs of a session."""

    def __init__(self) -> None:
        self.run = object()
        self.busy = self.mid_turn = self.quota_cut = False
        self.folds_mid_turn = True
        self.sent: list[str] = []

    async def send(self, text: str, internal: str | None = None) -> None:
        self.sent.append(text)


@pytest.fixture
def told(monkeypatch) -> list[tuple]:
    """What the person was told by [notify]."""
    calls: list[tuple] = []
    monkeypatch.setattr(notify, "send", lambda profile, event, title, body, **kw: calls.append((event, kw.get("ticket"), body)))
    monkeypatch.setattr(despues, "GIT_KEPT_S", 0.0)
    return calls


def _box(repo: Path) -> Mailbox:
    return Mailbox(load_profile(repo).state_dir / "mailbox")


def _hub(repo: Path) -> tuple[Hub, Scheduler]:
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "investigador": "ok"})
    return hub, Scheduler(hub)


def _new(repo: Path, *args: str, kind: str = "implement", title: str = "un cambio") -> int:
    extra = ["--sin-revision"] if kind == "implement" else []
    return cli.main(["ticket", "new", "--kind", kind, "--title", title, "--agent", "claude:opus", "--by", "humano",
                     "--no-explorar", *extra, *args, "-C", str(repo)])


def _cli(repo: Path, *args: str) -> int:
    return cli.main([*args, "-C", str(repo)])


async def _held(scheduler: Scheduler, ticket_id: str) -> None:
    scheduler.tick()
    assert ticket_id not in scheduler.active
    ticket = scheduler.hub.mailbox.get(ticket_id)
    assert ticket.state == M.QUEUED and ticket.worktree is None and ticket.base is None and not ticket.runs


async def test_an_implement_starts_when_the_other_is_integrated_and_from_that_commit(repo, told):
    assert _new(repo, "--max-rounds", "0") == 0
    assert _new(repo, "--despues-de", "t-001", title="el que va detrás") == 0
    hub, scheduler = _hub(repo)
    assert hub.mailbox.get("T-002").after == ["T-001"]
    # while the other works...
    hub.mailbox.transition("T-001", M.AUTHORING)
    await _held(scheduler, "T-002")
    hub.mailbox.transition("T-001", M.INTERRUPTED)
    hub.mailbox.transition("T-001", M.QUEUED)
    # ...waits for the person...
    assert (await scheduler.run_ticket("T-001")).state == M.AWAITING_HUMAN
    await _held(scheduler, "T-002")
    # ...or is being integrated, even with its commit already in the branch (its closing steps run)
    hub.mailbox.transition("T-001", M.MERGING)
    first = hub.mailbox.get("T-001")
    first.merged_commit = git(repo, "rev-parse", "HEAD")
    hub.mailbox.save(first)
    await _held(scheduler, "T-002")
    hub.mailbox.transition("T-001", M.AWAITING_HUMAN)
    first = hub.mailbox.get("T-001")
    first.merged_commit = None
    hub.mailbox.save(first)

    assert _cli(repo, "ticket", "integrate", "T-001") == 0
    await scheduler._guard("T-001")
    done = hub.mailbox.get("T-001")
    assert done.state == M.DONE and done.merged_commit, done.last_note
    scheduler.tick()
    assert "T-002" in scheduler.active
    await scheduler.active["T-002"]
    second = hub.mailbox.get("T-002")
    assert second.base == done.merged_commit and second.runs
    assert not [c for c in told if c[0] == "escalated"]


async def test_waiting_for_a_research_ends_when_it_is_closed_as_done(repo, told):
    assert _new(repo, kind="research", title="mirar") == 0
    assert _new(repo, "--despues-de", "T-001", kind="research", title="seguir") == 0
    hub, scheduler = _hub(repo)
    hub.mailbox.transition("T-001", M.AUTHORING)
    await _held(scheduler, "T-002")
    hub.mailbox.transition("T-001", M.DONE)
    scheduler.tick()
    assert "T-002" in scheduler.active
    await scheduler.active["T-002"]


async def test_a_cancelled_one_leaves_it_queued_and_is_said_once_to_each(repo, told):
    assert _new(repo) == 0
    assert _new(repo, "--despues-de", "T-001", title="el que va detrás") == 0
    hub, scheduler = _hub(repo)
    hub.maestro_session = maestro = Maestro()
    notes: list[str] = []
    hub.subscribe(lambda ev: notes.append(str(ev.summary)) if ev.data.get("orq") else None)
    hub.mailbox.transition("T-001", M.CANCELLED)
    for _ in range(3):
        await _held(scheduler, "T-002")
    await deliver_notices(hub)
    # orq opened again: what was said is on the ticket
    again = Scheduler(hub)
    await _held(again, "T-002")
    await deliver_notices(hub)
    assert len(maestro.sent) == 1 and "T-002" in maestro.sent[0] and "T-001, que se canceló" in maestro.sent[0]
    assert "orq ticket despues T-002 --quitar T-001" in maestro.sent[0]
    assert [(e, t) for e, t, _ in told] == [("escalated", "T-002")]
    assert len([n for n in notes if "esperaba a T-001" in n]) == 1


async def test_a_maestro_that_was_not_there_hears_it_when_there_is_one(repo, told):
    assert _new(repo) == 0
    assert _new(repo, "--despues-de", "T-001", title="el que va detrás") == 0
    hub, scheduler = _hub(repo)
    hub.mailbox.transition("T-001", M.FAILED)
    await _held(scheduler, "T-002")
    hub.maestro_session = maestro = Maestro()
    await _held(scheduler, "T-002")
    await _held(scheduler, "T-002")
    await deliver_notices(hub)
    assert len(told) == 1 and len(maestro.sent) == 1 and "orq ticket requeue T-001" in maestro.sent[0]
    # on its way again and failing again is news
    hub.mailbox.transition("T-001", M.QUEUED)
    hub.mailbox.transition("T-001", M.PAUSED_QUOTA)
    await _held(scheduler, "T-002")
    hub.mailbox.transition("T-001", M.QUEUED)
    hub.mailbox.transition("T-001", M.FAILED)
    await _held(scheduler, "T-002")
    assert len(told) == 2


async def test_closed_as_done_with_its_branch_left_out_does_not_count_until_it_is_in(repo, told):
    assert _new(repo) == 0
    assert _new(repo, "--despues-de", "T-001", title="el que va detrás") == 0
    hub, scheduler = _hub(repo)
    assert (await scheduler.run_ticket("T-001")).state == M.AWAITING_HUMAN
    assert _cli(repo, "ticket", "close", "T-001") == 0
    await _held(scheduler, "T-002")
    stuck = [c for c in told if c[0] == "escalated"]
    assert len(stuck) == 1 and "sin integrar su rama" in stuck[0][2]
    git(repo, "merge", "-q", "--no-ff", "-m", "a mano", "orq/t-001")
    scheduler.tick()
    assert "T-002" in scheduler.active
    await scheduler.active["T-002"]


def test_a_cycle_itself_a_missing_one_and_a_cancelled_one_are_refused(repo, capsys):
    assert _new(repo, kind="research", title="A") == 0
    assert _new(repo, "--despues-de", "T-001", kind="research", title="B") == 0
    capsys.readouterr()
    assert _cli(repo, "ticket", "despues", "T-001", "--de", "T-002") == 2
    assert "ciclo: T-001 espera a T-002 espera a T-001" in capsys.readouterr().err
    assert _new(repo, "--despues-de", "T-999", kind="research") == 1
    assert "T-999: ese ticket no existe" in capsys.readouterr().err
    assert _new(repo, "--id", "T-007", "--despues-de", "T-007", kind="research") == 1
    assert "a sí mismo" in capsys.readouterr().err
    # a cycle at creation: a ticket written by hand that already waits for the new one
    box = _box(repo)
    box.create(Ticket(id="T-005", title="a mano", after=["T-006"]))
    assert _new(repo, "--id", "T-006", "--despues-de", "T-005", kind="research") == 1
    assert "ciclo" in capsys.readouterr().err
    box.transition("T-002", M.CANCELLED)
    assert _new(repo, "--despues-de", "T-002", kind="research") == 1
    assert "cancelado" in capsys.readouterr().err
    assert box.ids() == ["T-001", "T-002", "T-005"] and box.get("T-001").after == []


def test_a_ticket_saved_without_the_field_loads_the_same(repo):
    box = _box(repo)
    (box.dir / "T-001.json").write_text('{"id": "T-001", "title": "de antes", "state": "QUEUED"}', encoding="utf-8")
    ticket = box.get("T-001")
    assert ticket.after == [] and ticket.after_told == [] and ticket.waiting_for() is None
    box.save(ticket)
    assert "waits_on" not in (box.dir / "T-001.json").read_text(encoding="utf-8")


def test_ticket_despues_is_the_persons_and_the_maestros_and_only_before_it_starts(repo, monkeypatch, capsys):
    box = _box(repo)
    for ticket_id in ("T-001", "T-002", "T-003"):
        box.create(Ticket(id=ticket_id, kind="research", title=ticket_id, author=AgentReq(model="opus")))
    assert _cli(repo, "ticket", "despues", "T-003", "--de", "T-001", "--de", "T-002") == 0
    assert "espera a T-001, T-002" in capsys.readouterr().out
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert _cli(repo, "ticket", "despues", "T-003", "--quitar", "T-002") == 0
    assert box.get("T-003").after == ["T-001"] and box.get("T-003").history[-1].by == "maestro"
    capsys.readouterr()
    for mode in ("author", "readonly"):
        monkeypatch.setenv("ORQ_MODE", mode)
        assert _cli(repo, "ticket", "despues", "T-003", "--quitar", "T-001") == 2
        assert "un agente de un ticket" in capsys.readouterr().err
    monkeypatch.delenv("ORQ_MODE")
    assert _cli(repo, "ticket", "despues", "T-003", "--quitar", "T-002") == 2
    assert "no espera a T-002" in capsys.readouterr().err
    assert _cli(repo, "ticket", "despues", "T-003") == 0
    assert "va después de T-001" in capsys.readouterr().out
    box.transition("T-003", M.AUTHORING)
    assert _cli(repo, "ticket", "despues", "T-003", "--quitar", "T-001") == 2
    assert "ya empezó" in capsys.readouterr().err


def test_every_view_says_what_it_waits_for_and_health_does_not_mind(repo, capsys):
    assert _new(repo, kind="research", title="mirar") == 0
    assert _new(repo, "--despues-de", "T-001", "--lock", "unity", kind="research", title="seguir") == 0
    assert "T-002 espera a T-001" in capsys.readouterr().out
    assert _cli(repo, "status") == 0
    assert "espera a T-001" in capsys.readouterr().out
    assert _cli(repo, "ticket", "show", "T-002") == 0
    assert "después de: T-001 · espera a T-001" in capsys.readouterr().out
    profile, box = load_profile(repo), _box(repo)
    ticket = despues.annotate(profile, box, box.list())[1]
    seen = ticket_summary(ticket, profile.state_dir)
    assert seen["note"] == "espera a T-001" and seen["waiting_for"]["label"] == "Espera a T-001"
    assert not seen["needs_human"]
    assert "espera a T-001" in render.ticket_row(ticket)[1].plain
    assert any("espera a T-001" in getattr(line, "plain", "") for line in render.ticket_card(ticket))
    hub = Hub(profile)
    assert salud.session_checks(hub, None) == []


def test_orq_run_and_orq_work_leave_it_queued_and_wait_does_not_hang(repo, monkeypatch, capsys):
    monkeypatch.setattr(despues, "GIT_KEPT_S", 0.0)
    assert _new(repo) == 0
    assert _new(repo, "--despues-de", "T-001", title="el que va detrás") == 0
    box = _box(repo)
    box.transition("T-001", M.AUTHORING)
    box.transition("T-001", M.AWAITING_HUMAN)
    capsys.readouterr()
    assert _cli(repo, "run", "T-002") == 1
    assert "T-002 espera a T-001: sigue en cola" in capsys.readouterr().out
    assert _cli(repo, "work", "--until-empty", "--hours", "0.02") == 0
    said = capsys.readouterr().out
    assert "T-002 sigue en cola: espera a T-001" in said and "Se acabó el tiempo" not in said
    box.transition("T-001", M.CANCELLED)
    assert _cli(repo, "wait", "T-002", "--timeout-min", "0.05") == 1
    assert "espera a T-001" in capsys.readouterr().out
    assert box.get("T-002").state == M.QUEUED and box.get("T-002").worktree is None
