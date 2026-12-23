"""``orq ticket alcance``: add paths to what a ticket may write, after it was created (core/alcance.py)."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import fake_argv, git

from orq import cli
from orq.config import load_profile
from orq.core import evaluacion, models as M, pleno
from orq.core.hub import Hub
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, ReviewReq, Scope, Ticket
from orq.core.scheduler import Scheduler, back_for_correction, claim_tickets, pending_notes, take_notes


def _box(repo: Path) -> Mailbox:
    return Mailbox(load_profile(repo).state_dir / "mailbox")


def _ticket(repo: Path, ticket_id: str = "T-001", **changes) -> Ticket:
    base = dict(id=ticket_id, kind="implement", title="añadir archivo", author=AgentReq(model="opus", role="autor"),
                scope=Scope(allowed_write_globs=["src/**"]))
    base.update(changes)
    return _box(repo).create(Ticket(**base))


def _run(*args: str) -> tuple[int, str]:
    try:
        return cli.main(list(args)), ""
    except SystemExit as exc:
        return (exc.code if isinstance(exc.code, int) else 1), str(exc.code)


def _widen(repo: Path, *args: str) -> int:
    return cli.main(["ticket", "alcance", *args, "-C", str(repo)])


def test_the_person_adds_paths_and_the_history_says_who_and_why(repo, capsys):
    _ticket(repo)
    assert _widen(repo, "T-001", "--allow", "docs/**", "--allow", "README.md", "--allow", "src/**",
                  "--motivo", "le faltaba la documentación") == 0
    said = capsys.readouterr().out
    assert "docs/**" in said and "README.md" in said
    ticket = _box(repo).get("T-001")
    assert ticket.scope.allowed_write_globs == ["src/**", "docs/**", "README.md"]
    line = ticket.history[-1]
    assert line.by == "humano" and line.aside and line.state == M.QUEUED
    assert "docs/**" in line.note and "le faltaba la documentación" in line.note
    # nothing had started: the brief will say it, no note is left
    assert pending_notes(load_profile(repo).state_dir, "T-001") == 0
    # asking for what it already has changes nothing
    assert _widen(repo, "T-001", "--allow", "docs/**") == 0
    assert "no cambia nada" in capsys.readouterr().out
    assert len(_box(repo).get("T-001").history) == len(ticket.history)


def test_the_maestro_must_say_why_and_an_agent_never_may(repo, monkeypatch, capsys):
    _ticket(repo)
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert _widen(repo, "T-001", "--allow", "docs/**") == 2
    assert "--motivo" in capsys.readouterr().err
    assert _widen(repo, "T-001", "--allow", "docs/**", "--motivo", "le faltaba") == 0
    assert _box(repo).get("T-001").history[-1].by == "maestro"
    for mode in ("author", "readonly", "gate"):
        monkeypatch.setenv("ORQ_MODE", mode)
        monkeypatch.setenv("ORQ_ROLE", "autor")
        assert _widen(repo, "T-001", "--allow", "tests/**", "--motivo", "quiero") == 2
        assert "un agente de un ticket no amplía" in capsys.readouterr().err
    assert _box(repo).get("T-001").scope.allowed_write_globs == ["src/**", "docs/**"]


def test_from_inside_a_tickets_folder_it_is_an_agent_whatever_its_environment_says(repo, monkeypatch, capsys):
    folder = load_profile(repo).state_dir / "worktrees" / "T-001"
    folder.mkdir(parents=True)
    _ticket(repo, worktree=str(folder))
    monkeypatch.chdir(folder)
    assert _widen(repo, "T-001", "--allow", "docs/**") == 2
    assert _box(repo).get("T-001").scope.allowed_write_globs == ["src/**"]


def test_with_full_power_it_is_also_on_its_trail(repo, monkeypatch, capsys):
    _ticket(repo)
    assert cli.main(["piloto", "pleno", "-C", str(repo)]) == 0
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert _widen(repo, "T-001", "--allow", "docs/**", "--motivo", "le faltaba") == 0
    assert _box(repo).get("T-001").history[-1].by == pleno.BY
    done = [r for r in pleno.records(load_profile(repo).state_dir) if r.get("kind") == "accion"]
    assert [(r["ticket"], r["motivo"]) for r in done] == [("T-001", "le faltaba")]
    assert "orq ticket alcance T-001 --allow docs/**" in done[0]["what"]


def test_what_is_reserved_or_forbidden_stays_so(repo, capsys):
    (repo / "orq.toml").write_text("[integrate]\nreserved = ['version.txt', 'ajustes/**']\n", encoding="utf-8")
    _ticket(repo, scope=Scope(allowed_write_globs=["src/**"], forbidden_paths=["secreto/**"]))
    for glob, why in (("version.txt", "reservado"), ("ajustes/uno.json", "reservado"), ("ajustes/**", "reservado"),
                      ("secreto/a.py", "prohibido"), ("../fuera.py", "dentro del proyecto"),
                      ("C:/otro/**", "dentro del proyecto")):
        assert _widen(repo, "T-001", "--allow", "docs/**", "--allow", glob) == 2, glob
        assert why in capsys.readouterr().err, glob
    assert _box(repo).get("T-001").scope.allowed_write_globs == ["src/**"]      # all or nothing
    # a wider glob that covers them goes in, saying they stay as they were
    assert _widen(repo, "T-001", "--allow", "**/*.txt") == 0
    err = capsys.readouterr().err
    assert "version.txt" in err and "siguen reservadas" in err


def test_a_closed_integrating_or_read_only_ticket_and_one_without_allow_are_refused(repo, capsys):
    _ticket(repo, "T-001", state=M.DONE)
    _ticket(repo, "T-002", state=M.CANCELLED)
    _ticket(repo, "T-003", state=M.MERGING)
    _ticket(repo, "T-004", state=M.AWAITING_HUMAN, merge_requested=True)
    _ticket(repo, "T-005", kind="research", author=AgentReq(model="opus", role="investigador"))
    _ticket(repo, "T-006", scope=Scope())
    whys = ("cerrado", "cerrado", "integrando", "pedido para integrar", "no hay alcance", "sin --allow")
    for number, why in enumerate(whys, start=1):
        assert _widen(repo, f"T-00{number}", "--allow", "docs/**") == 2, number
        assert why in capsys.readouterr().err, number
    assert _box(repo).get("T-006").scope.allowed_write_globs == []      # adding one would have narrowed it
    assert _run("ticket", "alcance", "T-009", "--allow", "docs/**", "-C", str(repo))[0] == 2


def test_its_line_in_the_history_hides_nothing_that_happened(repo, capsys):
    """An escalated ticket stays escalated for the same reason: what reads the history skips the remark."""
    ticket = _ticket(repo)
    box = _box(repo)
    box.transition("T-001", M.PREPARING)
    box.transition("T-001", M.AUTHORING)
    box.transition("T-001", M.ESCALATED, "tras 0 rondas de corrección sigue fallando: compuerta «unit» falló")
    ticket = box.get("T-001")
    before = (ticket.waiting_for(), evaluacion.escalation_causes(ticket), back_for_correction(ticket),
              ticket.last_note)
    assert _widen(repo, "T-001", "--allow", "docs/**", "--motivo", "el presupuesto de la compuerta «x» falló") == 0
    after = box.get("T-001")
    assert (after.waiting_for(), evaluacion.escalation_causes(after), back_for_correction(after),
            after.last_note) == before
    assert evaluacion.rework_count(after, []) == evaluacion.rework_count(ticket, [])
    capsys.readouterr()
    # an author that had worked gets the note for its next turn
    assert pending_notes(load_profile(repo).state_dir, "T-001") == 0        # no run of its author on record
    box.transition("T-001", M.QUEUED, "vuelve a la cola")
    box.transition("T-001", M.PREPARING)
    box.transition("T-001", M.AUTHORING)
    assert _widen(repo, "T-001", "--allow", "tests/**") == 0
    notes = take_notes(load_profile(repo).state_dir, "T-001")
    assert len(notes) == 1 and "tests/**" in notes[0]["text"] and "docs/**" in notes[0]["text"]


async def test_the_author_reads_it_in_its_next_turn_and_the_gates_take_the_new_scope(repo, tmp_path, monkeypatch, capsys):
    log = tmp_path / "recibido.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo", max_rounds=0,
                              author=AgentReq(model="opus", role="autor"),
                              scope=Scope(allowed_write_globs=["src/**"])))
    first = await scheduler.run_ticket("T-001")
    assert first.state == M.ESCALATED and "alcance" in first.history[-1].note
    assert _widen(repo, "T-001", "--allow", "nuevo_*", "--motivo", "ese archivo sí va") == 0
    assert "nota" in capsys.readouterr().out
    log.write_text("", encoding="utf-8")
    hub.mailbox.transition("T-001", M.QUEUED, "vuelve a la cola", by="humano")
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    told = [json.loads(line)["text"] for line in log.read_text(encoding="utf-8").splitlines()]
    assert "Se amplió el alcance de tu ticket" in told[0] and "nuevo_*" in told[0]
    assert "nuevo_1.txt" in git(Path(final.worktree), "ls-files")


async def test_the_gates_read_the_scope_as_it_is_now(repo):
    """Widened while the pass held the ticket: its gates do not send the author to undo what is now allowed."""
    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    folder = hub.state_dir / "worktrees" / "T-001"
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "worktree", "add", "-b", "orq/t-001", str(folder), base)
    (folder / "extra.txt").write_text("x\n", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "extra")
    held = _ticket(repo, scope=Scope(allowed_write_globs=["src/**"]), worktree=str(folder), base=base)
    reason, _ = await scheduler._gates(held, folder, base, catch_up=False)
    assert reason == "hay archivos fuera del alcance del ticket"
    assert _widen(repo, "T-001", "--allow", "extra.txt") == 0
    assert held.scope.allowed_write_globs == ["src/**"]
    assert await scheduler._gates(held, folder, base, catch_up=False) == (None, "")


def test_not_while_an_orq_works_it_in_an_active_state(repo, capsys, monkeypatch):
    from orq.core import scheduler as sched

    _ticket(repo)
    box = _box(repo)
    box.transition("T-001", M.PREPARING)
    monkeypatch.setattr(sched, "claimed_elsewhere", lambda state_dir: {"T-001"})
    assert _widen(repo, "T-001", "--allow", "docs/**") == 2
    assert "repite la orden" in capsys.readouterr().err
    assert box.get("T-001").scope.allowed_write_globs == ["src/**"]
    box.transition("T-001", M.AUTHORING)
    box.transition("T-001", M.ESCALATED, "falló")           # out of the active states: claimed or not
    assert _widen(repo, "T-001", "--allow", "docs/**") == 0


async def test_widened_during_its_review_it_is_approved_without_another_round(repo, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"verdict": "APPROVE", "summary": "bien", "criteria": [], "findings": []}))
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "auditor": "verdict"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"),
                              reviews=[ReviewReq(engine="agy", model="gemini-4-neon", role="auditor")],
                              scope=Scope(allowed_write_globs=["nuevo_*"])))
    real = scheduler._one_review

    async def meanwhile(*args, **kw):
        assert _widen(repo, "T-001", "--allow", "docs/**") == 0
        return await real(*args, **kw)

    monkeypatch.setattr(scheduler, "_one_review", meanwhile)
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert final.round == 0 and not [h for h in final.history if h.state == M.REWORK]
    assert len([r for r in final.runs if r.role == "autor"]) == 1
    assert "no abre otra ronda" in capsys.readouterr().out
    # its author reads it with whatever it is asked next
    [note] = take_notes(load_profile(repo).state_dir, "T-001")
    assert "docs/**" in note["text"]


def test_an_explored_ticket_is_not_widened_into_what_exploring_leaves_out(repo, capsys):
    (repo / "orq.toml").write_text("[evaluacion]\nnunca = ['nucleo/**']\n[integrate]\nrisky = ['deploy/**']\n",
                                   encoding="utf-8")
    explored = {"bucket": 1, "from": "claude:opus", "to": "claude:sonnet"}
    _ticket(repo, explored=explored)
    for glob in ("nucleo/a.py", "deploy/**", "**/*.py"):
        assert _widen(repo, "T-001", "--allow", glob) == 2, glob
        assert "no-explorar" in capsys.readouterr().err
    assert _widen(repo, "T-001", "--allow", "docs/**") == 0
    _ticket(repo, "T-002", explored={**explored, "rescued": {"at": 0, "why": "x"}})
    assert _widen(repo, "T-002", "--allow", "nucleo/a.py") == 0


def test_widening_a_failed_ticket_does_not_move_when_it_closed(repo):
    ticket = _ticket(repo)
    box = _box(repo)
    ticket.state = M.FAILED
    ticket.history.append(M.HistoryItem(state=M.FAILED, note="falló", ts=ticket.created + 60))
    box.save(ticket)
    before = evaluacion.ticket_facts(box.get("T-001"), [])
    assert _widen(repo, "T-001", "--allow", "docs/**") == 0
    assert evaluacion.ticket_facts(box.get("T-001"), []) == before


async def test_widened_during_a_review_that_asks_for_changes_it_goes_with_that_brief(repo, tmp_path, monkeypatch, capsys):
    log = tmp_path / "recibido.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"verdict": "REQUEST_CHANGES", "summary": "no", "criteria": [], "findings": [
        {"severity": "major", "file": "nuevo_1.txt", "line": 1, "quote": "", "problem": "falta algo", "fix": ""}]}))
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "auditor": "verdict"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo", max_rounds=1,
                              author=AgentReq(model="opus", role="autor"),
                              reviews=[ReviewReq(engine="agy", model="gemini-4-neon", role="auditor")],
                              scope=Scope(allowed_write_globs=["nuevo_*"])))
    real = scheduler._one_review
    reviews = []

    async def meanwhile(*args, **kw):
        if not reviews:
            assert _widen(repo, "T-001", "--allow", "docs/**") == 0
        verdict, checked, path = await real(*args, **kw)
        reviews.append(verdict)
        # a finding with its citation checked, whatever the copy holds: it is what sends the work back
        return verdict, [{**f, "citation": "ok"} for f in checked], path

    monkeypatch.setattr(scheduler, "_one_review", meanwhile)
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and len(reviews) == 2, final.history[-1].note
    assert len([r for r in final.runs if r.role == "autor"]) == 2          # its turn and its correction, no other
    briefs = [json.loads(line)["text"] for line in log.read_text(encoding="utf-8").splitlines()]
    [correction] = [t for t in briefs if "Se amplió el alcance de tu ticket" in t]
    assert "falta algo" in correction
