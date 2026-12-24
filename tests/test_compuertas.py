"""Repeating only a ticket's gates, without its author (``orq ticket compuertas``, core/compuertas.py)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq import cli
from orq.config import load_profile
from orq.core import models as M
from orq.core.hub import Hub
from orq.core.models import AgentReq, ReviewReq, Ticket
from orq.core.scheduler import Scheduler

APPROVE = json.dumps({"verdict": "APPROVE", "summary": "bien", "findings": []})


def _gate(tmp_path: Path) -> tuple[str, Path, Path]:
    """A gate that counts its runs and fails (code 5) while its flag exists."""
    calls, flag = tmp_path / "corridas.txt", tmp_path / "falla"
    script = tmp_path / "compuerta.py"
    script.write_text("import os, sys\n"
                      f"open(r'{calls}', 'a').write('x\\n')\n"
                      f"print('prueba inestable' if os.path.exists(r'{flag}') else '3 passed')\n"
                      f"sys.exit(5 if os.path.exists(r'{flag}') else 0)\n", encoding="utf-8")
    return f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}"', calls, flag


def _runs(calls: Path) -> int:
    return len(calls.read_text(encoding="utf-8").splitlines()) if calls.exists() else 0


def _project(repo: Path, tmp_path: Path, reviewed: bool = False) -> tuple[Hub, Scheduler, Path, Path]:
    cmd, calls, flag = _gate(tmp_path)
    (repo / "orq.toml").write_text(f"[gates.t]\ncmd = '{cmd}'\ndefault = true\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "auditor": "verdict"})
    reviews = [ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")] if reviewed else []
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo", reviews=reviews,
                              author=AgentReq(model="opus", role="autor"), max_rounds=0))
    return hub, Scheduler(hub), calls, flag


def _ask(repo: Path, ticket_id: str = "T-001") -> int:
    return cli.main(["ticket", "compuertas", ticket_id, "-C", str(repo)])


def _authors(ticket: Ticket) -> int:
    return sum(1 for r in ticket.runs if r.role == "autor")


# -- 4. a gate that failed for nothing of the change passes on its own, with no turn of the author -------------------

async def test_an_escalated_ticket_whose_gate_passes_now_ends_where_good_gates_take_it(repo, tmp_path, capsys):
    hub, scheduler, calls, flag = _project(repo, tmp_path)
    flag.write_text("x", encoding="utf-8")
    failed = await scheduler.run_ticket("T-001")
    assert failed.state == M.ESCALATED and "código 5" in failed.history[-1].note
    flag.unlink()
    assert _ask(repo) == 0
    assert "en cola para repetir sus compuertas" in capsys.readouterr().out
    queued = hub.mailbox.get("T-001")
    assert queued.state == M.QUEUED and queued.gates_again
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert _authors(final) == _authors(failed) == 1 and final.round == failed.round == 0     # no author, no round
    assert not final.gates_again and _runs(calls) == 2
    assert final.delivered_commit == git(repo, "rev-parse", "orq/t-001")
    assert [h.state for h in final.history][-3:] == [M.QUEUED, M.GATE, M.AWAITING_HUMAN]


async def test_a_note_for_the_author_waits_for_its_next_turn_and_does_not_start_one(repo, tmp_path):
    from orq.core.scheduler import leave_note, take_notes

    hub, scheduler, calls, flag = _project(repo, tmp_path)
    flag.write_text("x", encoding="utf-8")
    await scheduler.run_ticket("T-001")
    flag.unlink()
    leave_note(hub.state_dir, "T-001", "cuando vuelvas, renombra el archivo")
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and _authors(final) == 1
    assert [n["text"] for n in take_notes(hub.state_dir, "T-001")] == ["cuando vuelvas, renombra el archivo"]


async def test_when_it_fails_again_it_stops_for_the_person_with_its_log_and_no_author(repo, tmp_path):
    hub, scheduler, calls, flag = _project(repo, tmp_path)
    flag.write_text("x", encoding="utf-8")
    failed = await scheduler.run_ticket("T-001")
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and _authors(final) == 1 and final.round == failed.round
    note = final.history[-1].note
    assert note.startswith("Repetir compuertas: «t» volvió a fallar (código 5)")
    assert "prueba inestable" not in note                  # the output is in its log, not in the note (F1)
    assert "Registro: " in note and "orq ticket requeue T-001" in note
    log = Path(note.split("Registro: ", 1)[1].split(".log", 1)[0] + ".log")
    assert log.is_file() and "prueba inestable" in log.read_text(encoding="utf-8")


async def test_with_a_reviewer_it_is_reviewed_first_since_nobody_reviewed_that_commit(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    hub, scheduler, calls, flag = _project(repo, tmp_path, reviewed=True)
    flag.write_text("x", encoding="utf-8")
    failed = await scheduler.run_ticket("T-001")
    assert failed.state == M.ESCALATED and not failed.verdicts           # the gate stopped it before the review
    flag.unlink()
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert [r.role for r in final.runs] == ["autor", "auditor"]
    assert final.verdicts[-1]["commit"] == final.delivered_commit == git(repo, "rev-parse", "orq/t-001")


async def test_on_a_ticket_already_approved_on_that_commit_the_review_is_not_repeated(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    hub, scheduler, calls, flag = _project(repo, tmp_path, reviewed=True)
    waiting = await scheduler.run_ticket("T-001")
    assert waiting.state == M.AWAITING_HUMAN and len(waiting.runs) == 2
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and len(final.runs) == 2 and _runs(calls) == 2
    assert final.delivered_commit == waiting.delivered_commit


async def test_a_branch_that_moved_since_it_was_delivered_is_said_and_that_commit_is_what_ends_approved(repo, tmp_path,
                                                                                                    capsys):
    hub, scheduler, calls, flag = _project(repo, tmp_path)
    waiting = await scheduler.run_ticket("T-001")
    folder = Path(waiting.worktree)
    (folder / "colado.txt").write_text("después de entregar\n", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "después")
    tip = git(folder, "rev-parse", "HEAD")
    assert _ask(repo) == 0
    out = capsys.readouterr().out
    assert f"era {waiting.delivered_commit[:7]}" in out and f"ahora está en {tip[:7]}" in out
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and final.delivered_commit == tip


async def test_a_ticket_in_correction_for_a_failed_gate_with_its_author_idle_is_accepted(repo, tmp_path):
    hub, scheduler, calls, flag = _project(repo, tmp_path)
    flag.write_text("x", encoding="utf-8")
    await scheduler.run_ticket("T-001")
    # as orq leaves it when it closes between the failed gate and the author's turn
    ticket = hub.mailbox.get("T-001")
    ticket.state, ticket.round = M.REWORK, 1
    ticket.history += [M.HistoryItem(state=M.REWORK, note="la compuerta «t» falló (código 5)"),
                       M.HistoryItem(state=M.INTERRUPTED, note="orq se cerró con el ticket en marcha")]
    ticket.state = M.INTERRUPTED
    hub.mailbox.save(ticket)
    flag.unlink()
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and final.round == 1 and _authors(final) == 1


async def test_the_queue_starts_it_without_asking_for_the_authors_quota(repo, tmp_path, monkeypatch):
    hub, scheduler, calls, flag = _project(repo, tmp_path)
    flag.write_text("x", encoding="utf-8")
    await scheduler.run_ticket("T-001")
    flag.unlink()
    assert _ask(repo) == 0
    monkeypatch.setattr(hub.quota, "can_dispatch", lambda *a, **k: (False, "sin cuota"))
    scheduler.tick()
    assert "T-001" in scheduler.active
    await scheduler.active["T-001"]
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN


# -- the author answered that the failure is not of its change ----------------------------------------------------------

async def _answered_unrelated(repo: Path, tmp_path: Path, scenario: str) -> tuple[Hub, Scheduler, Ticket, Path]:
    """The gate fails, orq gives it back to its author, and the author says it is not its change's fault."""
    hub, scheduler, calls, flag = _project(repo, tmp_path)
    hub.argv_factory = fake_argv({"autor": scenario})
    ticket = hub.mailbox.get("T-001")
    ticket.max_rounds = 2
    hub.mailbox.save(ticket)
    flag.write_text("x", encoding="utf-8")
    failed = await scheduler.run_ticket("T-001")
    assert failed.state == M.ESCALATED and failed.history[-1].note.startswith("el autor no pudo corregirlo")
    assert _authors(failed) == 2 and failed.round == 1 and _runs(calls) == 1
    flag.unlink()
    return hub, scheduler, failed, calls


async def test_an_author_that_touched_nothing_after_a_failed_gate_lets_its_gates_be_repeated(repo, tmp_path):
    hub, scheduler, failed, calls = await _answered_unrelated(repo, tmp_path, "unrelated")
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert _authors(final) == 2 and final.round == 1 and _runs(calls) == 2


@pytest.mark.parametrize("scenario", ["unrelated_commits", "unrelated_dirty"])
async def test_an_author_that_touched_something_before_saying_so_is_still_refused(repo, tmp_path, capsys, monkeypatch,
                                                                               scenario):
    # quoting orq's own words about the gate does not make it an escalation for a gate
    monkeypatch.setenv("FAKE_SAYS", "la compuerta «t» falló por una prueba inestable")
    hub, scheduler, failed, calls = await _answered_unrelated(repo, tmp_path, scenario)
    # what it left uncommitted is cleared away by hand: it was still left half way
    (Path(failed.worktree) / "intento.txt").unlink(missing_ok=scenario == "unrelated_dirty")
    if scenario == "unrelated_commits":
        git(Path(failed.worktree), "checkout", "--", "intento.txt")
    assert "no escaló por una compuerta" in _refused(repo, capsys)


async def test_a_commit_made_after_the_author_answered_is_not_checked_as_its_answer(repo, tmp_path, capsys):
    hub, scheduler, failed, calls = await _answered_unrelated(repo, tmp_path, "unrelated")
    folder = Path(failed.worktree)
    (folder / "colado.txt").write_text("después\n", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "después")
    assert "no escaló por una compuerta" in _refused(repo, capsys)


async def test_an_author_that_could_not_correct_what_a_reviewer_asked_is_still_refused(repo, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"verdict": "REQUEST_CHANGES", "summary": "mal", "findings": [
        {"severity": "blocker", "file": "trabajo.txt", "line": 1, "quote": "hecho", "problem": "está mal"}]}))
    hub, scheduler, calls, flag = _project(repo, tmp_path, reviewed=True)
    hub.argv_factory = fake_argv({"autor": "unrelated", "auditor": "verdict"})
    ticket = hub.mailbox.get("T-001")
    ticket.max_rounds = 2
    hub.mailbox.save(ticket)
    failed = await scheduler.run_ticket("T-001")
    assert failed.state == M.ESCALATED and failed.history[-1].note.startswith("el autor no pudo corregirlo")
    assert "no escaló por una compuerta" in _refused(repo, capsys)


# -- the refusals ----------------------------------------------------------------------------------------------------

def _refused(repo: Path, capsys) -> str:
    assert _ask(repo) == 2
    return capsys.readouterr().err


async def test_refusals_say_why(repo, tmp_path, capsys, monkeypatch):
    hub, scheduler, calls, flag = _project(repo, tmp_path)
    waiting = await scheduler.run_ticket("T-001")
    assert waiting.state == M.AWAITING_HUMAN

    def put(**changes) -> None:
        ticket = hub.mailbox.get("T-001")
        for key, value in changes.items():
            setattr(ticket, key, value)
        hub.mailbox.save(ticket)

    # its author is working
    put(state=M.AUTHORING)
    assert "lo está trabajando un orq" in _refused(repo, capsys)
    # another orq has it, even if it looks idle
    put(state=M.ESCALATED)
    claims = hub.state_dir / "claims"
    claims.mkdir(parents=True, exist_ok=True)
    (claims / "otro.json").write_text(json.dumps({"pid": os.getppid(), "ids": ["T-001"]}), encoding="utf-8")
    assert "lo está trabajando un orq" in _refused(repo, capsys)
    (claims / "otro.json").unlink()
    # being integrated
    put(state=M.MERGING)
    assert "se está integrando" in _refused(repo, capsys)
    # asked for in a batch of «Integrar todos»
    put(state=M.AWAITING_HUMAN, merge_requested=True, merge_batch="L-1", merge_batch_pos=2)
    assert "lote L-1" in _refused(repo, capsys)
    # asked for on its own
    put(merge_batch="", merge_batch_pos=0)
    assert "ya está pedido para integrar" in _refused(repo, capsys)
    put(merge_requested=False)
    # in correction because a reviewer asked, not a gate
    put(state=M.REWORK, history=hub.mailbox.get("T-001").history + [
        M.HistoryItem(state=M.REWORK, note="auditor (agy:gemini) pide cambios")])
    assert "no por una compuerta" in _refused(repo, capsys)
    put(state=M.AWAITING_HUMAN)
    # uncommitted work in its folder
    (Path(waiting.worktree) / "suelto.txt").write_text("x", encoding="utf-8")
    assert "cambios sin confirmar" in _refused(repo, capsys)
    (Path(waiting.worktree) / "suelto.txt").unlink()
    # an agent of a ticket
    monkeypatch.setenv("ORQ_MODE", "author")
    monkeypatch.setenv("ORQ_ROLE", "autor")
    assert "no lo ejecuta un agente de un ticket" in _refused(repo, capsys)
    # the Maestro may
    monkeypatch.setenv("ORQ_MODE", "maestro")
    monkeypatch.delenv("ORQ_ROLE")
    assert _ask(repo) == 0
    assert hub.mailbox.get("T-001").history[-1].by == "maestro"
    capsys.readouterr()


def test_a_ticket_of_another_kind_is_refused(repo, capsys):
    hub = Hub(load_profile(repo))
    hub.mailbox.create(Ticket(id="T-002", kind="research", title="investigar", state=M.AWAITING_HUMAN,
                              author=AgentReq(model="opus")))
    assert _ask(repo, "T-002") == 2
    assert "es un ticket research" in capsys.readouterr().err


def test_the_transitions_table_lets_the_queue_go_straight_to_the_gates():
    assert M.GATE in M.TRANSITIONS[M.QUEUED]
    for state in (M.AWAITING_HUMAN, M.ESCALATED, M.REWORK, M.INTERRUPTED):
        assert M.QUEUED in M.TRANSITIONS[state]


@pytest.mark.parametrize("command", ["ticket compuertas"])
def test_it_is_closed_to_agents_in_every_engines_rules(command):
    from orq.adapters.base import MAESTRO_ONLY, PERSON_ONLY

    assert command in MAESTRO_ONLY and command in PERSON_ONLY


# -- the corrections of the audit T-046: each was a test that failed first -----------------------------------------

def _gate_saying(tmp_path: Path, words: str) -> tuple[str, Path, Path]:
    """Like ``_gate``, but what it prints when it fails is ``words``."""
    calls, flag = tmp_path / "corridas.txt", tmp_path / "falla"
    script = tmp_path / "compuerta.py"
    script.write_text("import os, sys\n"
                      f"open(r'{calls}', 'a').write('x\\n')\n"
                      f"print({words!r} if os.path.exists(r'{flag}') else '3 passed')\n"
                      f"sys.exit(5 if os.path.exists(r'{flag}') else 0)\n", encoding="utf-8")
    return f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}"', calls, flag


async def test_f1_a_failed_repetition_is_not_a_correction_nor_an_escalation_cause_nor_a_rescue(repo, tmp_path):
    from orq.core import evaluacion, exploracion

    cmd, calls, flag = _gate_saying(tmp_path, "presupuesto agotado; el solver no converge")
    (repo / "orq.toml").write_text(f"[gates.t]\ncmd = '{cmd}'\ndefault = true\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"), max_rounds=0))
    flag.write_text("x", encoding="utf-8")
    failed = await scheduler.run_ticket("T-001")
    assert failed.state == M.ESCALATED
    explored = hub.mailbox.get("T-001")
    explored.explored = {"bucket": 0.1, "from": "claude:opus@high", "to": "claude:opus@medium"}
    hub.mailbox.save(explored)
    before = (evaluacion.rework_count(explored, []), evaluacion.escalation_causes(explored))
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED, final.history[-1].note          # not rescued: back in the queue otherwise
    assert not (final.explored or {}).get("rescued") and exploracion.rescue_cause(final) is None
    assert (evaluacion.rework_count(final, []), evaluacion.escalation_causes(final)) == before
    note = final.history[-1].note
    assert "presupuesto" not in note and "no converge" not in note    # no raw output in the note
    assert "Registro: " in note


async def test_f2_a_reviewer_out_of_quota_does_not_turn_the_repetition_into_an_author_turn(repo, tmp_path, monkeypatch):
    hub, scheduler, calls, flag = _project(repo, tmp_path, reviewed=True)
    flag.write_text("x", encoding="utf-8")
    await scheduler.run_ticket("T-001")
    flag.unlink()
    assert _ask(repo) == 0
    from orq.core.scheduler import TicketStopped

    async def out_of_quota(ticket_id, *args, **kwargs):
        # what _run_agent does when the reviewer's engine says its quota is spent
        scheduler._pause_for_quota(ticket_id, "límite de uso del revisor")
        raise TicketStopped()

    with monkeypatch.context() as patched:      # not monkeypatch.undo(): that takes the test's own data folder too
        patched.setattr(scheduler, "_one_review", out_of_quota)
        paused = await scheduler.run_ticket("T-001")
    assert paused.state == M.PAUSED_QUOTA and paused.gates_again       # still a repetition of its gates
    hub.mailbox.transition("T-001", M.QUEUED, "la cuota vuelve a permitirlo")
    assert hub.mailbox.get("T-001").gates_again
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    hub.argv_factory = fake_argv({"autor": "author", "auditor": "verdict"})
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and _authors(final) == 1 and not final.gates_again


async def test_f2_when_the_reviewer_asks_for_changes_the_author_does_work_and_the_flag_is_gone(repo, tmp_path,
                                                                                             monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"verdict": "REQUEST_CHANGES", "summary": "no", "findings": [
        {"file": "nuevo_1.txt", "line": 1, "quote": "contenido 1", "severity": "blocker", "problem": "mal"}]}))
    hub, scheduler, calls, flag = _project(repo, tmp_path, reviewed=True)
    flag.write_text("x", encoding="utf-8")
    await scheduler.run_ticket("T-001")
    flag.unlink()
    ticket = hub.mailbox.get("T-001")
    ticket.max_rounds = 1
    hub.mailbox.save(ticket)
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    assert _authors(final) == 2 and not final.gates_again and M.REWORK in [h.state for h in final.history]


async def test_f3_reassigning_a_ticket_queued_to_repeat_its_gates_gives_the_new_author_its_turn(repo, tmp_path):
    from orq.core import reassign

    hub, scheduler, calls, flag = _project(repo, tmp_path)
    await scheduler.run_ticket("T-001")
    assert _ask(repo) == 0
    reassign.reassign(hub.profile, hub.mailbox, "T-001", "claude:sonnet@high", motivo="otro autor lo rehace",
                      auto_review=False, installed_engines={"claude", "agy"})
    queued = hub.mailbox.get("T-001")
    assert queued.state == M.QUEUED and not queued.gates_again
    final = await scheduler.run_ticket("T-001")
    assert _authors(final) == 2


async def test_f3_every_way_back_to_the_queue_but_a_pause_clears_the_flag(repo, tmp_path):
    hub, scheduler, calls, flag = _project(repo, tmp_path)
    await scheduler.run_ticket("T-001")
    assert _ask(repo) == 0
    hub.mailbox.transition("T-001", M.CANCELLED, "ya no", by="humano")
    assert not hub.mailbox.get("T-001").gates_again or hub.mailbox.get("T-001").state == M.CANCELLED
    ticket = hub.mailbox.get("T-001")
    ticket.state, ticket.gates_again = M.FAILED, True
    hub.mailbox.save(ticket)
    hub.mailbox.transition("T-001", M.QUEUED, "devuelto a la cola", by="humano")   # the phone, the TUI, orq run
    assert not hub.mailbox.get("T-001").gates_again


async def test_f6_an_interrupted_repetition_can_be_asked_for_again(repo, tmp_path):
    hub, scheduler, calls, flag = _project(repo, tmp_path)
    await scheduler.run_ticket("T-001")
    assert _ask(repo) == 0
    from orq.core import compuertas

    hub.mailbox.transition("T-001", M.GATE, compuertas.NOTE + ": repite sus compuertas sobre su rama tal como está")
    assert scheduler.reconcile() == ["T-001"]
    assert hub.mailbox.get("T-001").state == M.INTERRUPTED
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and _authors(final) == 1


async def test_f7_unread_notes_are_said_in_the_history_and_in_the_notice(repo, tmp_path, monkeypatch):
    from orq.core import notices
    from orq.core.scheduler import leave_note

    hub, scheduler, calls, flag = _project(repo, tmp_path)
    flag.write_text("x", encoding="utf-8")
    await scheduler.run_ticket("T-001")
    flag.unlink()
    leave_note(hub.state_dir, "T-001", "una")
    leave_note(hub.state_dir, "T-001", "otra")
    told = []
    monkeypatch.setattr("orq.core.notify.send", lambda profile, event, title, text, ticket=None: told.append(text))
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN
    assert "2 notas para el autor sin leer" in final.history[-1].note
    told = notices.for_ticket(final, final.history[-1].note)
    assert "2 notas para el autor sin leer" in told.text


@pytest.mark.parametrize("why", ["el autor pide permiso: ejecutar npm", "el autor no pudo corregirlo: sin red",
                                 "auditor pide que decidas tú: dudas"])
async def test_f13_an_escalation_that_was_not_a_failed_gate_is_refused(repo, tmp_path, capsys, why):
    hub, scheduler, calls, flag = _project(repo, tmp_path)
    await scheduler.run_ticket("T-001")
    ticket = hub.mailbox.get("T-001")
    ticket.state = M.ESCALATED
    ticket.history.append(M.HistoryItem(state=M.ESCALATED, note=why))
    hub.mailbox.save(ticket)
    assert "no escaló por una compuerta" in _refused(repo, capsys)


async def test_f14_the_request_takes_the_tickets_lock(repo, tmp_path):
    from orq.core import compuertas, reassign
    from orq.core.mailbox import MailboxError

    hub, scheduler, calls, flag = _project(repo, tmp_path)
    await scheduler.run_ticket("T-001")
    with reassign._ticket_lock(hub.state_dir, "T-001"):
        with pytest.raises((MailboxError, reassign.ReassignError), match="otro proceso"):
            compuertas.request(hub.profile, hub.mailbox, "T-001", caller="humano", by="humano", busy=set())
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN


async def test_f15_the_notice_keeps_the_reason_and_the_log_is_the_failing_gates(repo, tmp_path):
    from orq.core import notices

    hub, scheduler, calls, flag = _project(repo, tmp_path)
    flag.write_text("x", encoding="utf-8")
    await scheduler.run_ticket("T-001")
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    told = notices.for_ticket(final, final.history[-1].note)
    assert "«t» volvió a fallar (código 5)" in told.text, told.text
    # a gate that is not defined: no log of another gate is named as its own
    flag.unlink()
    ticket = hub.mailbox.get("T-001")
    ticket.gates = ["t", "nadie"]
    hub.mailbox.save(ticket)
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    note = final.history[-1].note
    assert "«nadie» no está definida" in note and "Registro" not in note


# -- the tests the audit missed ------------------------------------------------------------------------------------

async def test_a_branch_that_moved_since_it_was_delivered_goes_to_its_reviewer_again(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    hub, scheduler, calls, flag = _project(repo, tmp_path, reviewed=True)
    waiting = await scheduler.run_ticket("T-001")
    assert [r.role for r in waiting.runs] == ["autor", "auditor"]
    folder = Path(waiting.worktree)
    (folder / "colado.txt").write_text("después de entregar\n", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "después")
    tip = git(folder, "rev-parse", "HEAD")
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    assert [r.role for r in final.runs] == ["autor", "auditor", "auditor"]
    assert final.verdicts[-1]["commit"] == tip == final.delivered_commit


async def test_a_requeue_after_the_order_launches_the_author(repo, tmp_path):
    hub, scheduler, calls, flag = _project(repo, tmp_path)
    await scheduler.run_ticket("T-001")
    assert _ask(repo) == 0
    assert cli.main(["ticket", "requeue", "T-001", "-C", str(repo)]) == 0
    assert not hub.mailbox.get("T-001").gates_again
    final = await scheduler.run_ticket("T-001")
    assert _authors(final) == 2


async def test_two_orders_in_a_row(repo, tmp_path, capsys):
    hub, scheduler, calls, flag = _project(repo, tmp_path)
    flag.write_text("x", encoding="utf-8")
    await scheduler.run_ticket("T-001")
    assert _ask(repo) == 0
    assert "ya está en cola para repetir sus compuertas" in _refused(repo, capsys)
    await scheduler.run_ticket("T-001")                    # fails again: escalated by the order itself
    flag.unlink()
    assert _ask(repo) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and _authors(final) == 1 and _runs(calls) == 3
