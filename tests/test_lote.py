"""«Integrar todos» (core/lote.py): the order orq works out, the batch that stops when one fails, the warning when
one is integrated on its own, and the action of the interface."""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq import cli
from orq.config import load_profile
from orq.core import lote, models as M, notify
from orq.core.hub import Hub
from orq.core.models import AgentReq, HistoryItem, Ticket
from orq.core.scheduler import Scheduler

LINES = "".join(f"línea {n}\n" for n in range(1, 21))


@pytest.fixture
def told(monkeypatch):
    """What [notify] was asked to send: (event, title, text)."""
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(notify, "send", lambda profile, event, title, body, ticket="", wait=False:
                        sent.append((event, title, body)))
    return sent


def _setup(repo: Path, toml: str = "") -> tuple[Hub, Scheduler]:
    """A list of twenty lines on main, so that two tickets may touch the same file far apart."""
    (repo / "lista.txt").write_text(LINES, encoding="utf-8")
    if toml:
        (repo / "orq.toml").write_text(toml, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "lista")
    hub = Hub(load_profile(repo))
    return hub, Scheduler(hub)


def _branch(repo: Path, ticket_id: str, files: dict[str, str], base: str = "main") -> str:
    """The branch an author left for a ticket, made on ``base``; the project folder stays on main."""
    name = f"orq/{ticket_id.lower()}"
    git(repo, "checkout", "-q", "-b", name, base)
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"trabajo de {ticket_id}")
    commit = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    return commit


def _line(n: int, text: str, source: str = LINES) -> str:
    lines = source.splitlines(keepends=True)
    lines[n - 1] = text + "\n"
    return "".join(lines)


def _waiting(hub: Hub, repo: Path, ticket_id: str, since: float, *, approved: bool = False) -> Ticket:
    """A ticket whose author delivered its branch and that came to wait for the person at ``since``."""
    ticket = Ticket(id=ticket_id, kind="implement", title=f"trabajo {ticket_id}", state=M.AWAITING_HUMAN,
                    author=AgentReq(model="opus", role="autor"),
                    delivered_commit=git(repo, "rev-parse", f"orq/{ticket_id.lower()}"),
                    history=[HistoryItem(state=M.QUEUED, ts=since - 50, note="creado"),
                             HistoryItem(state=M.AWAITING_HUMAN, ts=since, note="aprobado por su revisor")])
    if approved:
        ticket.verdicts = [{"reviewer": "agy:gemini-4-neon", "mode": "blind", "round": 0, "verdict": "APPROVE",
                            "commit": ticket.delivered_commit, "findings": 0}]
    return hub.mailbox.create(ticket)


async def _work(scheduler: Scheduler, rounds: int = 12) -> list[int]:
    """The interface's loop: a pass, then whatever it started runs to the end. Returns how many ran at once."""
    at_once = []
    for _ in range(rounds):
        scheduler.tick()
        tasks = list(scheduler.active.values())
        if not tasks:
            break
        at_once.append(len(tasks))
        await asyncio.gather(*tasks)
    scheduler.tick()
    return at_once


def _asked(hub: Hub, ticket_id: str) -> list[str]:
    return [h.note for h in hub.mailbox.get(ticket_id).history if h.note.startswith("integración pedida")]


# -- the order, without git -------------------------------------------------------------------------------------

def test_the_order_puts_dependencies_first_retries_what_clashed_and_names_what_never_enters():
    def fits(placed, candidate):        # B never enters; D only once C is in
        if candidate == "B" or (candidate == "D" and "C" not in placed):
            return ["x.py"]
        return None

    placed, left = lote.arrange(["D", "C", "A", "B"], {"C": {"A"}}, {"A": {"x.py"}, "B": {"x.py"}, "C": {"y.py"}},
                                fits, "main")
    assert [p for p, _ in placed] == ["A", "C", "D"]
    why = dict(placed)
    assert why["A"] == "va antes de C, cuya rama está hecha sobre la suya"
    assert why["C"] == "su rama está hecha sobre A"
    assert why["D"] == "solo entra limpio después de C (antes chocaba con main en x.py)"
    assert [(i, files, whom) for i, _, files, whom in left] == [("B", ["x.py"], ["main"])]
    assert "Devuélvelo a su autor" in left[0][1]


# -- the plan on a real repository -------------------------------------------------------------------------------

def test_a_branch_made_on_another_goes_after_it_even_if_it_came_first(repo):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"})
    _branch(repo, "T-003", {"c.txt": "c\n"}, base="orq/t-001")
    _waiting(hub, repo, "T-003", 100)
    _waiting(hub, repo, "T-001", 200)
    _waiting(hub, repo, "T-002", 300)
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.ids() == ["T-001", "T-003", "T-002"] and not plan.left and plan.rehearsed
    why = {p.id: p.reason for p in plan.places}
    assert why["T-003"] == "su rama está hecha sobre T-001"
    assert why["T-001"] == "va antes de T-003, cuya rama está hecha sobre la suya"


async def test_two_that_change_the_same_lines_the_second_stays_out_named_and_is_not_asked_for(repo, capsys, told):
    hub, scheduler = _setup(repo)
    _branch(repo, "T-001", {"lista.txt": _line(5, "cinco de T-001")})
    _branch(repo, "T-002", {"lista.txt": _line(5, "cinco de T-002")})
    _waiting(hub, repo, "T-001", 100)
    _waiting(hub, repo, "T-002", 200)
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.ids() == ["T-001"]
    [out] = plan.left
    assert out.id == "T-002" and out.files == ["lista.txt"] and out.clashes_with == ["T-001"]
    assert "choca con T-001 en lista.txt" in out.reason and "orq ticket requeue T-002" in out.reason
    assert out.reason.index("Cuando entre T-001") < out.reason.index("orq ticket note T-002")
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0
    shown = capsys.readouterr().out
    assert "1. T-001" in shown and "Quedan fuera (1)" in shown and "T-002" in shown
    assert hub.mailbox.get("T-001").merge_requested and hub.mailbox.get("T-001").merge_batch
    assert not hub.mailbox.get("T-002").merge_requested and _asked(hub, "T-002") == []
    await _work(scheduler)
    assert hub.mailbox.get("T-001").state == M.DONE
    assert [t for _, t, _ in told] == ["Lote integrado: 1 de 1"]


async def test_two_that_touch_the_same_file_far_apart_both_enter_and_are_integrated_in_order(repo, capsys, told):
    hub, scheduler = _setup(repo)
    _branch(repo, "T-001", {"lista.txt": _line(2, "dos de T-001")})
    _branch(repo, "T-002", {"lista.txt": _line(18, "dieciocho de T-002")})
    _waiting(hub, repo, "T-002", 100)
    _waiting(hub, repo, "T-001", 200)
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.ids() == ["T-002", "T-001"] and not plan.left
    assert plan.places[1].reason == "va después de T-002 porque tocan lista.txt"
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0
    capsys.readouterr()
    assert await _work(scheduler) == [1, 1]                 # strictly one by one
    first, second = hub.mailbox.get("T-002"), hub.mailbox.get("T-001")
    assert first.state == M.DONE and second.state == M.DONE, (first.history[-1].note, second.history[-1].note)
    assert git(repo, "rev-parse", "HEAD~1") == first.merged_commit and git(repo, "rev-parse", "HEAD") == second.merged_commit
    text = (repo / "lista.txt").read_text(encoding="utf-8")
    assert "dos de T-001" in text and "dieciocho de T-002" in text
    assert len(told) == 1 and told[0][1] == "Lote integrado: 2 de 2"
    assert not first.merge_batch and not second.merge_batch          # the batch is over


async def test_one_that_only_enters_after_a_later_one_is_put_after_it_and_the_plan_says_so(repo, capsys, told):
    hub, scheduler = _setup(repo)
    # T-001 was made before main changed line 10; T-002, after, changes that line to what T-001 wants
    _branch(repo, "T-001", {"lista.txt": _line(10, "diez nuevo"), "uno.txt": "1\n"})
    (repo / "lista.txt").write_text(_line(10, "diez en main"), encoding="utf-8")
    git(repo, "commit", "-q", "-am", "main cambia la línea 10")
    _branch(repo, "T-002", {"lista.txt": _line(10, "diez nuevo"), "otro.txt": "x\n"})
    _waiting(hub, repo, "T-001", 100)
    _waiting(hub, repo, "T-002", 200)
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.ids() == ["T-002", "T-001"] and not plan.left
    assert plan.places[0].reason == "va antes de T-001, que llegó antes pero aún no entra limpio"
    assert plan.places[1].reason == "solo entra limpio después de T-002 (antes chocaba con main en lista.txt)"
    # and git agrees when it is done for real
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0
    capsys.readouterr()
    await _work(scheduler)
    assert [hub.mailbox.get(i).state for i in ("T-002", "T-001")] == [M.DONE, M.DONE]
    assert told[0][1] == "Lote integrado: 2 de 2"


def _gate(tmp_path: Path, body: str) -> str:
    path = tmp_path / "compuerta.py"
    path.write_text(body, encoding="utf-8")
    return f'"{Path(sys.executable).as_posix()}" "{path.as_posix()}"'


async def test_when_the_second_of_three_fails_its_gate_the_third_is_not_tried_and_one_notice_says_it_all(
        repo, tmp_path, capsys, told):
    gate = _gate(tmp_path, "import os, sys\nprint('b.txt no pasa')\nsys.exit(4 if os.path.exists('b.txt') else 0)\n")
    hub, scheduler = _setup(repo, f"[gates.antes]\ncmd = '{gate}'\n[integrate]\ngates = ['antes']\n")
    for n, name in enumerate(("a", "b", "c"), 1):
        _branch(repo, f"T-00{n}", {f"{name}.txt": f"{name}\n"})
        _waiting(hub, repo, f"T-00{n}", 100 * n)
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0
    capsys.readouterr()
    assert [_asked(hub, i) for i in ("T-001", "T-002", "T-003")] == [
        [f"integración pedida (lote {hub.mailbox.get('T-001').merge_batch}, {n} de 3)"] for n in (1, 2, 3)]
    await _work(scheduler)
    first, second, third = (hub.mailbox.get(i) for i in ("T-001", "T-002", "T-003"))
    assert first.state == M.DONE and first.merged_commit == git(repo, "rev-parse", "HEAD")      # not undone
    assert second.state == M.AWAITING_HUMAN and "no se integró" in second.history[-1].note
    assert "código 4" in second.history[-1].note and second.merged_commit is None
    assert third.state == M.AWAITING_HUMAN and not third.merge_requested and third.merged_commit is None
    assert third.history[-1].note.startswith("no se intentó: T-002, del mismo lote, no se integró: ")
    assert "código 4" in third.history[-1].note
    assert not (repo / "c.txt").exists()
    assert len(told) == 1, told
    event, title, text = told[0]
    assert event == "awaiting" and title == "Lote parado: 1 de 3 integrados"
    assert f"T-001 ({first.merged_commit[:7]})" in text and "no entró T-002" in text and "no se intentaron T-003" in text
    # nothing is left of the batch: the third waits for the person as before, and asking for it alone works
    assert not any(t.merge_batch for t in hub.mailbox.list())
    scheduler.tick()
    assert not scheduler.active and len(told) == 1


async def test_a_batch_cut_because_orq_closed_does_not_go_on_when_it_opens_again(repo, capsys, told):
    hub, _ = _setup(repo)
    for n, name in enumerate(("a", "b", "c"), 1):
        _branch(repo, f"T-00{n}", {f"{name}.txt": f"{name}\n"})
        _waiting(hub, repo, f"T-00{n}", 100 * n)
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0
    capsys.readouterr()
    # orq closed while it integrated the first one: the ticket was left as integrate() leaves it at that point
    ticket = hub.mailbox.get("T-001")
    ticket.merge_requested = False
    hub.mailbox.save(ticket)
    hub.mailbox.transition("T-001", M.MERGING, "integrando")
    before = git(repo, "rev-parse", "HEAD")
    again = Hub(load_profile(repo))
    scheduler = Scheduler(again)
    scheduler.reconcile()
    assert await _work(scheduler) == []                     # nothing of the batch starts
    first = again.mailbox.get("T-001")
    assert first.state == M.AWAITING_HUMAN and "se cortó al cerrarse orq" in first.history[-1].note
    for ticket_id in ("T-002", "T-003"):
        left = again.mailbox.get(ticket_id)
        assert left.state == M.AWAITING_HUMAN and not left.merge_requested, ticket_id
        assert left.history[-1].note.startswith("no se intentó: T-001, del mismo lote, no se integró: la integración "
                                                "se cortó al cerrarse orq")
    assert git(repo, "rev-parse", "HEAD") == before
    assert len(told) == 1 and "no se intentaron T-002, T-003" in told[0][2]


def _snapshot(repo: Path, hub: Hub) -> dict:
    mailbox = hub.state_dir / "mailbox"
    return {
        "refs": git(repo, "for-each-ref", "--format=%(refname) %(objectname)"),
        "head": git(repo, "symbolic-ref", "HEAD"),
        "status": git(repo, "status", "--porcelain", "--untracked-files=all"),
        "worktrees": git(repo, "worktree", "list", "--porcelain"),
        "index": hashlib.sha256((repo / ".git" / "index").read_bytes()).hexdigest(),
        "tickets": {p.name: p.read_bytes() for p in sorted(mailbox.glob("*.json"))},
        "state": sorted(str(p.relative_to(hub.state_dir)) for p in hub.state_dir.rglob("*") if "mailbox" not in p.parts),
    }


def test_the_plan_alone_changes_no_ticket_and_nothing_in_git(repo, capsys):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"lista.txt": _line(5, "cinco de T-001")})
    _branch(repo, "T-002", {"lista.txt": _line(5, "cinco de T-002")})
    _branch(repo, "T-003", {"c.txt": "c\n"}, base="orq/t-001")
    for n in (1, 2, 3):
        _waiting(hub, repo, f"T-00{n}", 100 * n)
    before = _snapshot(repo, hub)
    assert cli.main(["ticket", "integrate", "--todos", "--plan", "-C", str(repo)]) == 0
    shown = capsys.readouterr().out
    assert "1. T-001" in shown and "2. T-003" in shown and "T-002" in shown and "choca con T-001" in shown
    assert _snapshot(repo, hub) == before
    assert not any(t.merge_requested or t.merge_batch for t in hub.mailbox.list())
    # and what does not go with --todos is said
    for extra in (["--message", "x"], ["--publicar"], ["--accept-changes"], ["T-001"]):
        with pytest.raises(SystemExit):
            cli.main(["ticket", "integrate", "--todos", *extra, "-C", str(repo)])
    with pytest.raises(SystemExit):
        cli.main(["ticket", "integrate", "--plan", "-C", str(repo)])
    assert _snapshot(repo, hub) == before


def test_integrating_one_alone_warns_of_the_branch_it_carries_and_of_who_touches_the_same_files(repo, capsys):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"c.txt": "c\n"}, base="orq/t-001")
    _branch(repo, "T-003", {"lista.txt": _line(2, "dos de T-003")})
    _branch(repo, "T-004", {"lista.txt": _line(19, "diecinueve de T-004")})
    for n in (1, 2, 3, 4):
        _waiting(hub, repo, f"T-00{n}", 100 * n)
    assert cli.main(["ticket", "integrate", "T-002", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert ("Aviso: T-002 trae dentro el trabajo de T-001, que aún no está integrado: intégralo antes, o usa --todos."
            in out)
    assert hub.mailbox.get("T-002").merge_requested                 # it warns, it does not stop
    assert _asked(hub, "T-002") == ["integración pedida"] and not hub.mailbox.get("T-002").merge_batch
    assert cli.main(["ticket", "integrate", "T-003", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert ("Aviso: T-004, que también te espera, toca lo mismo que T-003 (lista.txt): `orq ticket integrate --todos "
            "--plan` da el orden.") in out
    assert hub.mailbox.get("T-003").merge_requested
    # one with nothing to say says nothing
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    assert "Aviso" not in capsys.readouterr().out


def test_as_the_maestro_what_it_could_not_integrate_alone_stays_out_named(repo, monkeypatch, capsys):
    hub, _ = _setup(repo, "[integrate]\nby = 'maestro'\n")
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"})
    _branch(repo, "T-003", {"c.txt": "c\n"}, base="orq/t-002")
    _waiting(hub, repo, "T-001", 100, approved=True)
    _waiting(hub, repo, "T-002", 200)                              # nobody approved it
    _waiting(hub, repo, "T-003", 300, approved=True)               # approved, but it carries T-002
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert cli.main(["ticket", "integrate", "--todos", "--plan", "-C", str(repo)]) == 0
    shown = capsys.readouterr().out
    assert "1. T-001" in shown and "2." not in shown
    assert "T-002 «trabajo T-002»: T-002 no tiene la aprobación de su revisor en esta ronda" in shown
    assert "T-003 «trabajo T-003»: su rama está hecha sobre T-002 (no la puedes integrar en el lote), que queda fuera " \
           "del plan" in shown
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0
    capsys.readouterr()
    assert hub.mailbox.get("T-001").merge_requested and hub.mailbox.get("T-001").history[-1].by == "maestro"
    assert not hub.mailbox.get("T-002").merge_requested and not hub.mailbox.get("T-003").merge_requested
    # the person is not held to that
    monkeypatch.delenv("ORQ_MODE")
    assert cli.main(["ticket", "integrate", "--todos", "--plan", "-C", str(repo)]) == 0
    shown = capsys.readouterr().out
    assert "1. T-002" in shown and "2. T-003" in shown and "Quedan fuera" not in shown


def _doubt(hub: Hub, ticket: Ticket) -> None:
    """A reviewer asks for changes with a major finding whose citation orq could not verify."""
    ticket.verdicts = [{"reviewer": "agy:x", "round": 0, "verdict": "REQUEST_CHANGES", "findings": 1,
                        "items": [{"n": 1, "severity": "major", "citation": "no_encontrada", "problem": "p"}]}]
    hub.mailbox.save(ticket)


async def test_the_person_may_still_integrate_a_doubted_one_on_its_own(repo, capsys, told):
    hub, scheduler = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _doubt(hub, _waiting(hub, repo, "T-001", 100))
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await _work(scheduler)
    assert hub.mailbox.get("T-001").state == M.DONE


async def test_grave_findings_without_a_verified_citation_keep_a_ticket_out_until_decided(repo, capsys, told):
    hub, scheduler = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"})
    _branch(repo, "T-003", {"c.txt": "c\n"}, base="orq/t-002")
    _waiting(hub, repo, "T-001", 100)
    _doubt(hub, _waiting(hub, repo, "T-002", 200))
    _waiting(hub, repo, "T-003", 300)
    assert lote.count(hub.profile, hub.mailbox.list()) == 2
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0
    shown = capsys.readouterr().out
    assert "1. T-001" in shown and "2." not in shown and "Quedan fuera (2)" in shown
    assert "T-002 «trabajo T-002»: el revisor pide cambios con hallazgos graves sin cita verificada" in shown
    assert "orq ticket resolve T-002 <n>" in shown and "T-003 «trabajo T-003»: su rama está hecha sobre T-002" in shown
    assert _asked(hub, "T-002") == [] and _asked(hub, "T-003") == []
    await _work(scheduler)
    assert hub.mailbox.get("T-001").state == M.DONE and hub.mailbox.get("T-002").state == M.AWAITING_HUMAN
    # once the person settles the finding it goes in with the rest
    assert cli.main(["ticket", "resolve", "T-002", "1", "--why", "no aplica", "-C", str(repo)]) == 0
    assert lote.plan(hub.profile, hub.mailbox.list()).ids() == ["T-002", "T-003"]


# -- the interface -----------------------------------------------------------------------------------------------

@pytest.fixture
def no_real_quota_calls(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)
    monkeypatch.setattr("orq.tui.app.local_server_up", lambda: False)


async def test_the_interface_offers_integrar_todos_with_two_and_asks_for_them_in_the_plans_order(repo, no_real_quota_calls):
    from test_tui import SIZE, make_app, until
    from textual.widgets import OptionList

    from orq.tui.screens import ConfirmScreen, TicketScreen

    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"c.txt": "c\n"}, base="orq/t-001")
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        _waiting(app.hub, repo, "T-002", 100)
        app.open_ticket("T-002")
        await until(pilot, lambda: isinstance(app.screen, TicketScreen) and bool(app.screen.query(OptionList)))
        listed = app.screen.query_one(OptionList)
        options = [str(listed.get_option_at_index(i).id) for i in range(listed.option_count)]
        assert "integrate" in options and "integrate_all" not in options          # one alone: not offered
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, TicketScreen))
        _waiting(app.hub, repo, "T-001", 200)
        app.open_ticket("T-002")
        await until(pilot, lambda: isinstance(app.screen, TicketScreen) and bool(app.screen.query(OptionList)))
        listed = app.screen.query_one(OptionList)
        options = [str(listed.get_option_at_index(i).id) for i in range(listed.option_count)]
        assert options[options.index("integrate") + 1] == "integrate_all"
        assert "Integrar todos (2)" in str(listed.get_option("integrate_all").prompt)
        await pilot.press(*["down"] * options.index("integrate_all"), "enter")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        assert "1. T-001" in app.screen.question and "2. T-002" in app.screen.question
        assert "su rama está hecha sobre T-001" in app.screen.question
        await pilot.press("down", "enter")                                       # yes
        await until(pilot, lambda: bool(_asked(app.hub, "T-002")))
        first, second = _asked(app.hub, "T-001"), _asked(app.hub, "T-002")
        assert len(first) == 1 and first[0].endswith(", 1 de 2)") and len(second) == 1 and second[0].endswith(", 2 de 2)")
        assert first[0].split(",")[0] == second[0].split(",")[0]                  # the same batch
        # the interface's own scheduler integrates them, in that order
        await until(pilot, lambda: all(app.hub.mailbox.get(i).state == M.DONE for i in ("T-001", "T-002")), timeout=90)
        assert git(repo, "rev-parse", "HEAD~1") == app.hub.mailbox.get("T-001").merged_commit
        assert git(repo, "rev-parse", "HEAD") == app.hub.mailbox.get("T-002").merged_commit


def test_without_merge_tree_the_plan_orders_by_dependency_and_arrival_and_says_there_was_no_rehearsal(repo, monkeypatch):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"lista.txt": _line(5, "cinco de T-001")})
    _branch(repo, "T-002", {"lista.txt": _line(5, "cinco de T-002")})
    _branch(repo, "T-003", {"c.txt": "c\n"}, base="orq/t-002")
    for n in (3, 2, 1):
        _waiting(hub, repo, f"T-00{n}", 100 * (4 - n))
    monkeypatch.setattr(lote, "git_version", lambda root: (2, 37))
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert not plan.rehearsed and plan.ids() == ["T-002", "T-003", "T-001"] and not plan.left
    assert any(line.startswith("Sin ensayo: este git no trae `merge-tree --write-tree`") for line in plan.lines())


# -- what the audit of T-037 found (H1..H12), and the cases it said had no test ---------------------------------

NO_LOCK = "[integrate]\nlocks = []\n"


def _batch_of(hub: Hub, repo: Path, n: int, toml: str = "", start: int = 1) -> None:
    """``n`` independent tickets that wait, each adding its own file, asked for as one batch."""
    for k in range(start, start + n):
        _branch(repo, f"T-00{k}", {f"f{k}.txt": f"{k}\n"})
        _waiting(hub, repo, f"T-00{k}", 100 * k)
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0


def _set(hub: Hub, ticket_id: str, **fields) -> M.Ticket:
    ticket = hub.mailbox.get(ticket_id)
    for key, value in fields.items():
        setattr(ticket, key, value)
    return hub.mailbox.save(ticket)


async def test_h1_a_member_sent_back_while_another_integrates_stops_the_rest_and_is_heard(repo, capsys, told):
    hub, scheduler = _setup(repo, NO_LOCK)
    _batch_of(hub, repo, 3)
    capsys.readouterr()
    scheduler.tick()
    assert list(scheduler.active) == ["T-001"]
    _set(hub, "T-002", state=M.REWORK, merge_requested=False)       # sent back to its author meanwhile
    await asyncio.gather(*scheduler.active.values())
    assert hub.mailbox.get("T-001").state == M.DONE
    tickets = hub.mailbox.list()
    third = next(t for t in tickets if t.id == "T-003")
    assert not lote.its_turn(third, tickets, {"T-002"})              # the one before it is not integrated
    lote.settle(hub, {"T-002"})                                      # its author works: it is not an integration
    third = hub.mailbox.get("T-003")
    assert not third.merge_requested and third.history[-1].note.startswith("no se intentó: T-002, del mismo lote")
    assert len(told) == 1 and "no se intentaron T-003" in told[0][2]
    # and when T-002 comes back to the person it is told as any ticket; only integration results are silenced
    told.clear()
    back = _set(hub, "T-002", state=M.AWAITING_HUMAN, merge_batch="L-x", merge_batch_pos=2)
    scheduler._tell_person("awaiting", back, "te espera", "aprobado por su revisor")
    assert len(told) == 1
    scheduler._tell_person("awaiting", back, "te espera", "no se integró: la compuerta falló")
    scheduler._tell_person("done", back, "terminó", "integrado en main como abc1234")
    assert len(told) == 1


async def test_without_an_integration_lock_a_batch_still_goes_one_by_one(repo, capsys, told):
    hub, scheduler = _setup(repo, NO_LOCK)
    _batch_of(hub, repo, 3)
    capsys.readouterr()
    assert await _work(scheduler) == [1, 1, 1]
    assert all(hub.mailbox.get(f"T-00{k}").state == M.DONE for k in (1, 2, 3))


async def test_h12_with_no_lock_one_asked_alone_does_not_run_beside_the_batch(repo, capsys, told):
    hub, scheduler = _setup(repo, NO_LOCK)
    _batch_of(hub, repo, 2)
    _branch(repo, "T-005", {"f5.txt": "5\n"})
    _waiting(hub, repo, "T-005", 900)
    assert cli.main(["ticket", "integrate", "T-005", "-C", str(repo)]) == 0
    capsys.readouterr()
    assert await _work(scheduler) == [1, 1, 1]
    assert all(hub.mailbox.get(i).state == M.DONE for i in ("T-001", "T-002", "T-005"))


async def test_a_member_waiting_for_a_lock_does_not_stop_the_batch(repo, capsys, told):
    from orq.core import locks

    hub, scheduler = _setup(repo)
    _batch_of(hub, repo, 2)
    capsys.readouterr()
    assert locks.take_all(["main"], "otra sesión", "prueba")[0]
    scheduler.tick()
    scheduler.tick()
    assert not scheduler.active and all(hub.mailbox.get(i).merge_requested for i in ("T-001", "T-002"))
    locks.release_all(["main"], "otra sesión")
    await _work(scheduler)
    assert all(hub.mailbox.get(i).state == M.DONE for i in ("T-001", "T-002")) and len(told) == 1


async def test_two_batches_go_one_after_the_other_each_with_its_notice(repo, capsys, told):
    hub, scheduler = _setup(repo, NO_LOCK)
    _batch_of(hub, repo, 2)
    _batch_of(hub, repo, 2, start=3)
    capsys.readouterr()
    assert await _work(scheduler) == [1, 1, 1, 1]
    merged = [hub.mailbox.get(f"T-00{k}").merged_commit for k in (1, 2, 3, 4)]
    assert git(repo, "rev-list", "--reverse", "HEAD~4..HEAD").splitlines() == merged
    assert [t for _, t, _ in told] == ["Lote integrado: 2 de 2", "Lote integrado: 2 de 2"]


def test_h3_orq_run_keeps_the_batch_turn_and_stops_after_a_cancelled_member(repo, capsys, told):
    hub, _ = _setup(repo)
    _batch_of(hub, repo, 3)
    capsys.readouterr()
    cli.main(["run", "T-003", "-C", str(repo)])
    out = capsys.readouterr().out
    assert "espera su turno" in out and "T-001" in out
    assert hub.mailbox.get("T-003").merge_requested and not (repo / "f3.txt").exists()
    hub.mailbox.transition("T-001", M.CANCELLED, "cancelado")
    cli.main(["run", "T-001", "T-002", "-C", str(repo)])
    second = hub.mailbox.get("T-002")
    assert not (repo / "f2.txt").exists() and not second.merge_requested
    assert second.history[-1].note.startswith("no se intentó: T-001, del mismo lote, no se integró: se canceló")


def test_h4_one_still_asked_for_in_a_batch_is_not_taken_out_of_it(repo, capsys):
    hub, _ = _setup(repo)
    _batch_of(hub, repo, 3)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["ticket", "integrate", "T-003", "-C", str(repo)])
    assert "ya está pedido en el lote" in str(stopped.value)
    assert hub.mailbox.get("T-003").merge_batch and hub.mailbox.get("T-003").merge_batch_pos == 3


def test_h4_asking_again_for_one_whose_integration_was_cut_stops_the_rest_of_its_batch_first(repo, capsys, told):
    hub, _ = _setup(repo)
    _batch_of(hub, repo, 3)
    _set(hub, "T-001", merge_requested=False)
    hub.mailbox.transition("T-001", M.MERGING, "integrando")
    hub.mailbox.transition("T-001", M.AWAITING_HUMAN, "la integración se cortó; la rama del proyecto no cambió: "
                                                      "repítela con orq ticket integrate")
    capsys.readouterr()
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    first = hub.mailbox.get("T-001")
    assert first.merge_requested and not first.merge_batch and _asked(hub, "T-001")[-1] == "integración pedida"
    for ticket_id in ("T-002", "T-003"):
        left = hub.mailbox.get(ticket_id)
        assert not left.merge_requested and left.history[-1].note.startswith("no se intentó: T-001, del mismo lote")
    assert len(told) == 1 and "no se intentaron T-002, T-003" in told[0][2]


def test_h5_orq_work_until_empty_sends_the_summary_of_the_last_batch(repo, capsys, told):
    hub, _ = _setup(repo)
    _batch_of(hub, repo, 1)
    assert cli.main(["work", "--until-empty", "-C", str(repo)]) == 0
    assert hub.mailbox.get("T-001").state == M.DONE
    assert [t for _, t, _ in told] == ["Lote integrado: 1 de 1"]


def test_h2_a_branch_that_undoes_part_of_the_one_it_was_made_on_stays_out_of_the_plan(repo):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n", "lista.txt": _line(3, "tres de T-001")})
    git(repo, "checkout", "-q", "-b", "orq/t-002", "orq/t-001")
    git(repo, "rm", "-q", "a.txt")
    git(repo, "commit", "-q", "-m", "T-002 quita a.txt")
    git(repo, "checkout", "-q", "main")
    _waiting(hub, repo, "T-001", 100)
    _waiting(hub, repo, "T-002", 200)
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.ids() == ["T-001"]
    [out] = plan.left
    assert out.id == "T-002" and "a.txt" in out.files and "perdería" in out.reason and "T-001" in out.reason


async def test_h2_integrating_it_after_the_first_went_in_says_so_and_keeps_its_branch(repo, capsys):
    hub, scheduler = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n", "nuevo.txt": "n\n"})
    git(repo, "checkout", "-q", "-b", "orq/t-002", "orq/t-001")
    git(repo, "mv", "nuevo.txt", "renombrado.txt")
    git(repo, "rm", "-q", "a.txt")
    git(repo, "commit", "-q", "-m", "T-002 renombra y quita")
    git(repo, "checkout", "-q", "main")
    _waiting(hub, repo, "T-001", 100)
    _waiting(hub, repo, "T-002", 200)
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await _work(scheduler)
    assert hub.mailbox.get("T-001").state == M.DONE
    before = git(repo, "rev-parse", "HEAD")
    assert cli.main(["ticket", "integrate", "T-002", "-C", str(repo)]) == 0
    capsys.readouterr()
    await _work(scheduler)
    second = hub.mailbox.get("T-002")
    assert second.state == M.AWAITING_HUMAN and "perdería" in second.history[-1].note, second.history[-1].note
    assert git(repo, "rev-parse", "HEAD") == before and git(repo, "branch", "--list", "orq/t-002") != ""


def test_h6_a_branch_made_on_a_ticket_out_of_the_plan_stays_out_too(repo):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"}, base="orq/t-001")
    _waiting(hub, repo, "T-001", 100)
    _waiting(hub, repo, "T-002", 200)
    _set(hub, "T-001", state=M.ESCALATED)
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.ids() == [] and [i.id for i in plan.left] == ["T-002"]
    assert "T-001" in plan.left[0].reason and "fuera del plan" in plan.left[0].reason


def test_h6_a_branch_that_shares_an_older_round_of_another_goes_after_it(repo):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"}, base="orq/t-001")
    git(repo, "checkout", "-q", "orq/t-001")                       # T-001 did another round after T-002 left it
    (repo / "a2.txt").write_text("a2\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "segunda ronda de T-001")
    git(repo, "checkout", "-q", "main")
    _waiting(hub, repo, "T-002", 100)
    _waiting(hub, repo, "T-001", 200)
    _set(hub, "T-002", base=git(repo, "rev-parse", "orq/t-002~1"))     # its folder was made from T-001's first round
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.ids() == ["T-001", "T-002"]
    assert plan.places[1].reason == "su rama está hecha sobre T-001"


def test_h6_the_rehearsal_counts_what_is_already_asked_for_outside_the_plan(repo, capsys):
    hub, _ = _setup(repo)
    _branch(repo, "T-005", {"lista.txt": _line(5, "cinco de T-005")})
    _branch(repo, "T-006", {"lista.txt": _line(5, "cinco de T-006")})
    _waiting(hub, repo, "T-005", 100)
    _waiting(hub, repo, "T-006", 200)
    assert cli.main(["ticket", "integrate", "T-005", "-C", str(repo)]) == 0
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.ids() == [] and plan.left[0].id == "T-006" and "T-005" in plan.left[0].reason
    assert any("T-005" in line and "ya pedido" in line for line in plan.lines())


def test_h7_a_member_whose_save_fails_while_cutting_stays_in_its_batch_and_is_cut_next_time(repo, capsys, told,
                                                                                         monkeypatch):
    hub, _ = _setup(repo)
    _batch_of(hub, repo, 2)
    _set(hub, "T-001", merge_requested=False)
    hub.mailbox.transition("T-001", M.MERGING, "integrando")
    hub.mailbox.transition("T-001", M.AWAITING_HUMAN, "no se integró: algo falló")
    real = hub.mailbox.save
    fails = {"T-002": 1}

    def flaky(ticket):
        if fails.get(ticket.id) and ticket.history[-1].note.startswith("no se intentó"):
            fails[ticket.id] -= 1
            raise OSError("archivo en uso")
        return real(ticket)
    monkeypatch.setattr(hub.mailbox, "save", flaky)
    lote.settle(hub, set())
    second = hub.mailbox.get("T-002")
    assert not (second.merge_requested and not second.merge_batch)          # never asked for and out of the batch
    lote.settle(hub, set())
    second = hub.mailbox.get("T-002")
    assert not second.merge_requested and second.history[-1].note.startswith("no se intentó: T-001")
    assert not second.merge_batch and len(told) == 1


async def test_h8_the_summary_of_a_batch_that_went_well_is_told_with_the_default_events(repo, capsys, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "deliver", lambda spec, event, title, body, ticket="": sent.append((event, title)))
    hub, scheduler = _setup(repo, "[notify]\ncmd = 'echo'\n")
    _batch_of(hub, repo, 1)
    capsys.readouterr()
    await _work(scheduler)
    await asyncio.sleep(0.2)                    # deliver runs in its own thread
    assert [t for _, t in sent if t.startswith("orq")] and any("Lote integrado: 1 de 1" in t for _, t in sent), sent


def test_h9_one_closed_without_being_integrated_does_not_count_as_in(repo, capsys, told):
    hub, _ = _setup(repo)
    _batch_of(hub, repo, 2)
    _set(hub, "T-001", merge_requested=False, state=M.DONE)
    tickets = hub.mailbox.list()
    assert not lote.its_turn(next(t for t in tickets if t.id == "T-002"), tickets, set())
    lote.settle(hub, set())
    assert not hub.mailbox.get("T-002").merge_requested
    assert told[0][1] == "Lote parado: 0 de 2 integrados" and "no entró t-001: se cerró sin integrar" in told[0][2].lower()


def test_h10_a_plan_with_the_same_tickets_but_another_commit_is_not_the_one_shown():
    shown = lote.Plan("main", [lote.Place("T-001", "x", "llegó antes", "aaa")])
    same = lote.Plan("main", [lote.Place("T-001", "x", "llegó antes", "aaa")])
    other = lote.Plan("main", [lote.Place("T-001", "x", "llegó antes", "bbb")])
    assert lote.same_plan(shown, same) and not lote.same_plan(shown, other)


def test_h11_git_that_hangs_does_not_hang_the_plan(repo, monkeypatch):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _waiting(hub, repo, "T-001", 100)
    real = subprocess.run

    def slow(argv, *args, **kwargs):
        if "merge-tree" in argv:
            assert kwargs.get("timeout") == lote.GIT_TIMEOUT          # every git of the plan has its limit
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return real(argv, *args, **kwargs)
    monkeypatch.setattr(lote.subprocess, "run", slow)
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.problem and "tardó" in plan.problem


async def test_h11_a_long_plan_scrolls_and_its_answers_stay_on_screen(repo, no_real_quota_calls):
    from test_tui import make_app, until
    from textual.widgets import OptionList

    from orq.tui.screens import ConfirmScreen

    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=(90, 24)) as pilot:
        answers: list = []
        app.push_screen(ConfirmScreen("¿Integrar todos?\n" + "\n".join(f"  {n}. T-{n:03d}: llegó antes" for n in range(60)),
                                      yes="Sí", no="No"), answers.append)
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen) and bool(app.screen.query(OptionList)))
        await pilot.pause(0.2)
        options = app.screen.query_one(OptionList).region
        assert options.height > 0 and options.bottom <= 24, options
        await pilot.press("down", "enter")
        await until(pilot, lambda: answers == [True])


async def test_h12_an_orphan_integration_that_holds_the_batch_is_said(repo, capsys, told):
    hub, scheduler = _setup(repo)
    _batch_of(hub, repo, 1)
    _branch(repo, "T-009", {"f9.txt": "9\n"})
    _waiting(hub, repo, "T-009", 50)
    hub.mailbox.transition("T-009", M.MERGING, "integrando")      # an `orq run` that died, the interface already open
    scheduler.tick()
    assert not scheduler.active
    assert "T-009 figura integrando" in " ".join(scheduler._told.values())


async def test_h12_a_member_merged_whose_closing_step_failed_counts_as_integrated(repo, tmp_path, capsys, told):
    gate = _gate(tmp_path, "import sys\nsys.exit(3)\n")
    hub, scheduler = _setup(repo, f"[gates.cierre]\ncmd = '{gate}'\n[integrate]\nafter = ['cierre']\n")
    _batch_of(hub, repo, 2)
    capsys.readouterr()
    await _work(scheduler)
    first = hub.mailbox.get("T-001")
    assert first.merged_commit and first.state == M.AWAITING_HUMAN
    title, text = told[0][1], told[0][2]
    assert title == "Lote parado: 1 de 2 integrados", title
    assert f"T-001 quedó integrado como {first.merged_commit[:7]}" in text and "no se intentaron T-002" in text


async def test_full_power_ending_in_the_middle_of_a_batch_stops_it_and_the_trail_says_what_was_not_done(
        repo, monkeypatch, capsys, told):
    from orq.core import pleno
    from test_pleno import maestro, on, person

    hub, scheduler = _setup(repo)
    for k in (1, 2, 3):
        _branch(repo, f"T-00{k}", {f"f{k}.txt": f"{k}\n"})
        _waiting(hub, repo, f"T-00{k}", 100 * k, approved=True)
    grant = on(repo, monkeypatch, "--horas", "2")
    maestro(monkeypatch)
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0
    person(monkeypatch)
    assert all(hub.mailbox.get(f"T-00{k}").merge_pleno == grant.id for k in (1, 2, 3))
    scheduler.tick()
    await asyncio.gather(*scheduler.active.values())
    assert hub.mailbox.get("T-001").state == M.DONE
    assert cli.main(["piloto", "pleno", "off", "-C", str(repo)]) == 0
    capsys.readouterr()
    await _work(scheduler)
    second, third = hub.mailbox.get("T-002"), hub.mailbox.get("T-003")
    assert second.state == M.AWAITING_HUMAN and "poder pleno" in second.history[-1].note and not (repo / "f2.txt").exists()
    assert not third.merge_requested and third.history[-1].note.startswith("no se intentó: T-002")
    undone = {r.get("ticket") for r in pleno.records(hub.state_dir) if r.get("kind") == "sin_hacer"}
    assert undone == {"T-002", "T-003"}
    batches = [text for _, title, text in told if title.startswith("Lote")]
    assert len(batches) == 1 and "no se intentaron T-003" in batches[0] and "(;" not in batches[0]


# -- the second audit (T-040): N1..N10 --------------------------------------------------------------------------

def _stacked(repo: Path, variant: str) -> str:
    """T-001 adds a.txt and changes line 3; T-002, made on T-001, undoes part of it. Returns T-001's commit."""
    first = _branch(repo, "T-001", {"a.txt": "a\n", "lista.txt": _line(3, "tres de T-001")})
    git(repo, "checkout", "-q", "-b", "orq/t-002", "orq/t-001")
    if variant == "borra":
        git(repo, "rm", "-q", "a.txt")
    elif variant == "renombra":
        git(repo, "mv", "a.txt", "b.txt")
    else:
        (repo / "lista.txt").write_text(LINES, encoding="utf-8")         # line 3 back to how it was
    git(repo, "commit", "-q", "-am", f"T-002 {variant}")
    git(repo, "checkout", "-q", "main")
    return first


@pytest.mark.parametrize("variant", ["borra", "renombra", "revierte"])
async def test_n1_a_stacked_branch_is_refused_and_after_requeue_orq_puts_it_on_top_and_nothing_is_lost(
        repo, capsys, told, variant):
    hub, scheduler = _setup(repo)
    hub.argv_factory = fake_argv({"autor": "author"})
    first = _stacked(repo, variant)
    _waiting(hub, repo, "T-001", 100)
    _waiting(hub, repo, "T-002", 200)
    _set(hub, "T-002", base=first)                  # orq made its folder from T-001's delivered commit
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await _work(scheduler)
    assert hub.mailbox.get("T-001").state == M.DONE
    assert cli.main(["ticket", "integrate", "T-002", "-C", str(repo)]) == 0
    await _work(scheduler)
    refused = hub.mailbox.get("T-002").history[-1].note
    assert "perdería" in refused and "orq ticket requeue T-002" in refused and "fusiona main" not in refused
    assert cli.main(["ticket", "requeue", "T-002", "-C", str(repo)]) == 0
    capsys.readouterr()
    await _work(scheduler)
    second = hub.mailbox.get("T-002")
    assert second.state == M.AWAITING_HUMAN, second.history[-1].note
    assert second.base == git(repo, "rev-parse", "main")                       # put on top of the project's branch
    assert cli.main(["ticket", "integrate", "T-002", "-C", str(repo)]) == 0
    await _work(scheduler)
    assert hub.mailbox.get("T-002").state == M.DONE, hub.mailbox.get("T-002").history[-1].note
    names = git(repo, "ls-tree", "--name-only", "main").splitlines()
    assert ("a.txt" in names) == (variant == "revierte")         # what T-002 undid stays undone
    if variant == "renombra":
        assert "b.txt" in names
    if variant == "revierte":
        assert git(repo, "show", "main:lista.txt").splitlines()[2] == "línea 3"


async def test_n6_a_branch_already_on_top_of_the_first_is_not_held_to_the_stacked_check(repo, capsys, told):
    hub, scheduler = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-003", {"lista.txt": _line(7, "siete de T-003")})
    git(repo, "checkout", "-q", "-b", "orq/t-002", "orq/t-001")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "T-002")
    git(repo, "checkout", "-q", "main")
    _waiting(hub, repo, "T-001", 100)
    _waiting(hub, repo, "T-003", 150)
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0       # T-001 and T-003 go in
    await _work(scheduler)
    # T-002 brings main in and edits the line T-003 changed
    git(repo, "checkout", "-q", "orq/t-002")
    git(repo, "merge", "-q", "--no-edit", "main")
    (repo / "lista.txt").write_text(_line(7, "siete de T-002"), encoding="utf-8")
    git(repo, "commit", "-q", "-am", "T-002 ajusta la línea 7")
    git(repo, "checkout", "-q", "main")
    _waiting(hub, repo, "T-002", 300)
    assert lote.plan(hub.profile, hub.mailbox.list()).ids() == ["T-002"]
    assert cli.main(["ticket", "integrate", "T-002", "-C", str(repo)]) == 0
    capsys.readouterr()
    await _work(scheduler)
    assert hub.mailbox.get("T-002").state == M.DONE, hub.mailbox.get("T-002").history[-1].note
    assert git(repo, "show", "main:lista.txt").splitlines()[6] == "siete de T-002"


async def test_n1_a_branch_that_clashes_is_sent_back_with_requeue_and_a_note_not_with_a_merge(repo, capsys):
    hub, scheduler = _setup(repo)
    _branch(repo, "T-001", {"lista.txt": _line(5, "cinco de T-001")})
    (repo / "lista.txt").write_text(_line(5, "cinco en main"), encoding="utf-8")
    git(repo, "commit", "-q", "-am", "main cambia la línea 5")
    _waiting(hub, repo, "T-001", 100)
    left = lote.plan(hub.profile, hub.mailbox.list()).left[0].reason
    assert "orq ticket requeue T-001" in left and "orq ticket note T-001" in left and "fusiona" not in left
    with pytest.raises(SystemExit) as stopped:           # said when it is asked for, not when its turn comes
        cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    note = str(stopped.value)
    assert "choca con main" in note and "orq ticket requeue T-001" in note and "fusiona" not in note
    assert not hub.mailbox.get("T-001").merge_requested


def test_n2_asking_alone_for_a_member_that_integrates_or_is_integrated_changes_nothing(repo, capsys, told):
    hub, _ = _setup(repo)
    _batch_of(hub, repo, 3)
    _set(hub, "T-001", merge_requested=False)
    hub.mailbox.transition("T-001", M.MERGING, "integrando")
    for ticket_id in ("T-001", "T-002"):                 # the one integrating, and one of the same batch meanwhile
        if ticket_id == "T-002":
            _set(hub, "T-002", merge_requested=False)  # sent back and come back, not asked for
        with pytest.raises(SystemExit) as stopped:
            cli.main(["ticket", "integrate", ticket_id, "-C", str(repo)])
        assert "integrando" in str(stopped.value)
    assert hub.mailbox.get("T-003").merge_requested and hub.mailbox.get("T-003").merge_batch and told == []
    hub.mailbox.transition("T-001", M.DONE, "integrado")
    _set(hub, "T-001", merged_commit=git(repo, "rev-parse", "HEAD"))
    with pytest.raises(SystemExit) as stopped:
        cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    assert "ya está integrado" in str(stopped.value)
    assert hub.mailbox.get("T-003").merge_requested and told == []


def test_n2_a_request_refused_for_another_reason_does_not_close_the_batch(repo, capsys, told):
    hub, _ = _setup(repo)
    _batch_of(hub, repo, 3)
    _set(hub, "T-001", merge_requested=False)
    hub.mailbox.transition("T-001", M.MERGING, "integrando")
    hub.mailbox.transition("T-001", M.AWAITING_HUMAN, "no se integró: algo")
    git(repo, "checkout", "-q", "orq/t-001")                       # its branch moved after it was delivered
    (repo / "otra.txt").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "otro commit")
    git(repo, "checkout", "-q", "main")
    with pytest.raises(SystemExit) as stopped:
        cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    assert "cambió después" in str(stopped.value)
    assert all(hub.mailbox.get(i).merge_requested for i in ("T-002", "T-003")) and told == []
    assert hub.mailbox.get("T-001").merge_batch


def test_n3_a_branch_made_on_one_already_asked_for_stays_out_saying_on_which(repo, capsys):
    hub, _ = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"}, base="orq/t-001")
    _waiting(hub, repo, "T-001", 100)
    _waiting(hub, repo, "T-002", 200)
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.ids() == [] and [i.id for i in plan.left] == ["T-002"]
    assert "T-001" in plan.left[0].reason and "ya pedido" in plan.left[0].reason


def _siblings(hub: Hub, repo: Path) -> str:
    first = _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"}, base="orq/t-001")
    _branch(repo, "T-003", {"c.txt": "c\n"}, base="orq/t-001")
    _waiting(hub, repo, "T-001", 100)
    _waiting(hub, repo, "T-002", 200)
    _waiting(hub, repo, "T-003", 300)
    _set(hub, "T-002", base=first)
    _set(hub, "T-003", base=first)
    return first


def test_n5_two_branches_made_on_the_same_commit_both_enter(repo):
    hub, _ = _setup(repo)
    first = _siblings(hub, repo)
    # and one that has just started on that same commit, with nothing of its own yet
    git(repo, "branch", "orq/t-004", first)
    hub.mailbox.create(Ticket(id="T-004", kind="implement", title="recién empezado", state=M.AUTHORING,
                              author=AgentReq(model="opus", role="autor"), base=first))
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.ids() == ["T-001", "T-002", "T-003"] and not plan.left, plan.lines()


async def test_n5_two_branches_made_on_one_already_integrated_both_enter(repo, capsys, told):
    hub, scheduler = _setup(repo)
    _siblings(hub, repo)
    _set(hub, "T-002", merge_requested=False)
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await _work(scheduler)
    assert hub.mailbox.get("T-001").state == M.DONE
    plan = lote.plan(hub.profile, hub.mailbox.list())
    assert plan.ids() == ["T-002", "T-003"] and not plan.left, plan.lines()


def test_n7_todos_first_closes_an_old_batch_one_of_which_did_not_integrate(repo, capsys, told):
    hub, _ = _setup(repo)
    _batch_of(hub, repo, 3)
    old = hub.mailbox.get("T-001").merge_batch
    _set(hub, "T-001", merge_requested=False)
    hub.mailbox.transition("T-001", M.MERGING, "integrando")
    hub.mailbox.transition("T-001", M.AWAITING_HUMAN, "la integración se cortó; la rama del proyecto no cambió")
    time.sleep(1.1)                                              # another second: another batch id
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0
    batches = {hub.mailbox.get(i).merge_batch for i in ("T-001", "T-002", "T-003")}
    assert len(batches) == 1 and old not in batches
    assert [hub.mailbox.get(i).merge_batch_pos for i in ("T-001", "T-002", "T-003")] == [1, 2, 3]
    assert len(told) == 1 and told[0][1].startswith("Lote parado")


async def test_n8_a_git_that_fails_while_looking_for_stacked_branches_stops_the_integration(repo, capsys, monkeypatch):
    hub, scheduler = _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _waiting(hub, repo, "T-001", 100)
    real = lote._git

    def failing(root, *args):
        return (124, "git rev-list tardó más de 60 s") if args and args[0] == "rev-list" else real(root, *args)
    monkeypatch.setattr(lote, "_git", failing)
    before = git(repo, "rev-parse", "HEAD")
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    capsys.readouterr()
    await _work(scheduler)
    ticket = hub.mailbox.get("T-001")
    assert ticket.state == M.AWAITING_HUMAN and "no se integró" in ticket.history[-1].note
    assert "tardó" in ticket.history[-1].note and git(repo, "rev-parse", "HEAD") == before


async def test_n9_the_interface_does_not_ask_for_a_plan_whose_commit_changed_while_it_was_shown(repo, no_real_quota_calls):
    from test_tui import SIZE, make_app, until
    from textual.widgets import OptionList

    from orq.tui.screens import ConfirmScreen, TicketScreen

    _setup(repo)
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"})
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        _waiting(app.hub, repo, "T-001", 100)
        _waiting(app.hub, repo, "T-002", 200)
        app.open_ticket("T-001")
        await until(pilot, lambda: isinstance(app.screen, TicketScreen) and bool(app.screen.query(OptionList)))
        listed = app.screen.query_one(OptionList)
        options = [str(listed.get_option_at_index(i).id) for i in range(listed.option_count)]
        await pilot.press(*["down"] * options.index("integrate_all"), "enter")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        # T-002 went back to its author and came back with another commit while the question was open
        git(repo, "checkout", "-q", "orq/t-002")
        (repo / "b.txt").write_text("b otra vez\n", encoding="utf-8")
        git(repo, "commit", "-q", "-am", "otra ronda")
        git(repo, "checkout", "-q", "main")
        _set(app.hub, "T-002", delivered_commit=git(repo, "rev-parse", "orq/t-002"))
        await pilot.press("down", "enter")
        await until(pilot, lambda: not isinstance(app.screen, ConfirmScreen))
        await pilot.pause(1.0)
        assert _asked(app.hub, "T-001") == [] and _asked(app.hub, "T-002") == []


def test_n10_a_batch_is_told_once_even_if_leaving_it_fails_for_one(repo, capsys, told, monkeypatch):
    hub, _ = _setup(repo)
    _batch_of(hub, repo, 2)
    _set(hub, "T-001", merge_requested=False, state=M.DONE, merged_commit=git(repo, "rev-parse", "HEAD"))
    _set(hub, "T-002", merge_requested=False, state=M.DONE, merged_commit=git(repo, "rev-parse", "HEAD"))
    real = hub.mailbox.save
    fails = {"T-001": 1}

    def flaky(ticket):
        if not ticket.merge_batch and fails.get(ticket.id):
            fails[ticket.id] -= 1
            raise OSError("archivo en uso")
        return real(ticket)
    monkeypatch.setattr(hub.mailbox, "save", flaky)
    lote.settle(hub, set())
    lote.settle(hub, set())
    assert len(told) == 1 and not hub.mailbox.get("T-001").merge_batch


def test_n10_the_summary_says_which_one_could_not_be_published():
    done = Ticket(id="T-001", kind="implement", title="x", state=M.DONE, merged_commit="a" * 40,
                  history=[HistoryItem(state=M.DONE, note="integrado en main como aaaaaaa. NO se pudo publicar en origin "
                                                          "(rechazado): hazlo con `git push origin main`")])
    assert "sin publicar: T-001" in lote.summary([done], None)


async def test_n10_a_member_that_vanished_stops_its_batch(repo, capsys, told):
    hub, scheduler = _setup(repo, NO_LOCK)
    _batch_of(hub, repo, 2)
    capsys.readouterr()
    (hub.state_dir / "mailbox" / "T-001.json").unlink()            # deleted, or unreadable
    assert await _work(scheduler) == []
    second = hub.mailbox.get("T-002")
    assert not second.merge_requested and "falta" in second.history[-1].note and not (repo / "f2.txt").exists()
    assert len(told) == 1


def test_n10_orq_run_lets_go_of_the_ones_it_skips(repo, capsys, monkeypatch):
    import json

    hub, _ = _setup(repo)
    _batch_of(hub, repo, 3)
    seen: list[list[str]] = []
    real = Scheduler._guard

    async def watching(self, ticket_id):
        claim = hub.state_dir / "claims" / f"{os.getpid()}.json"
        seen.append(json.loads(claim.read_text(encoding="utf-8"))["ids"])
        return await real(self, ticket_id)
    monkeypatch.setattr(Scheduler, "_guard", watching)
    cli.main(["run", "T-003", "T-001", "-C", str(repo)])
    assert seen and all("T-003" not in ids for ids in seen), seen


async def test_n10_one_asked_alone_behind_an_orphan_of_a_batch_says_why_it_waits(repo, capsys, told):
    hub, scheduler = _setup(repo, NO_LOCK)
    _batch_of(hub, repo, 1)
    _set(hub, "T-001", merge_requested=False)
    hub.mailbox.transition("T-001", M.MERGING, "integrando")
    _branch(repo, "T-005", {"f5.txt": "5\n"})
    _waiting(hub, repo, "T-005", 900)
    assert cli.main(["ticket", "integrate", "T-005", "-C", str(repo)]) == 0
    scheduler.tick()
    assert not scheduler.active
    assert any("T-005" in text and "T-001 figura integrando" in text for text in scheduler._told.values())
