"""``orq ticket criterios``: correct a ticket's acceptance criteria after it was created (core/criterios.py)."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import fake_argv

from orq import cli
from orq.config import load_profile
from orq.core import context, models as M, pleno
from orq.core.hub import Hub
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, ReviewReq, Ticket
from orq.core.scheduler import Scheduler, forcing_notes, pending_notes

OLD = ["exporta a CSV", "exporta a PDF", "tiene pruebas"]


def _box(repo: Path) -> Mailbox:
    return Mailbox(load_profile(repo).state_dir / "mailbox")


def _ticket(repo: Path, ticket_id: str = "T-001", **changes) -> Ticket:
    base = dict(id=ticket_id, kind="implement", title="exportar", author=AgentReq(model="opus", role="autor"),
                acceptance_criteria=list(OLD))
    base.update(changes)
    return _box(repo).create(Ticket(**base))


def _criteria(repo: Path, *args: str) -> int:
    return cli.main(["ticket", "criterios", *args, "-C", str(repo)])


def test_without_options_it_lists_them_numbered(repo, capsys):
    _ticket(repo)
    assert _criteria(repo, "T-001") == 0
    assert capsys.readouterr().out.splitlines() == ["1. exporta a CSV", "2. exporta a PDF", "3. tiene pruebas"]
    assert len(_box(repo).get("T-001").history) == 1          # only its creation


def test_it_removes_first_and_then_adds_and_the_history_says_so_without_counting_as_a_change_of_state(repo, capsys):
    _ticket(repo)
    assert _criteria(repo, "T-001", "--poner", "exporta a JSON", "--quitar", "2", "--motivo", "se recortó el PDF") == 0
    assert "3. exporta a JSON" in capsys.readouterr().out
    ticket = _box(repo).get("T-001")
    assert ticket.acceptance_criteria == ["exporta a CSV", "tiene pruebas", "exporta a JSON"]
    line = ticket.history[-1]
    assert line.aside and line.state == M.QUEUED and line.by == "humano"
    assert "quitado «exporta a PDF»" in line.note and "puesto «exporta a JSON»" in line.note
    assert "se recortó el PDF" in line.note
    brief = context.author_brief(ticket, load_profile(repo), "carpeta", "rama")
    assert "cambiaron después de crear el ticket (motivo: se recortó el PDF)" in brief
    assert "- exporta a JSON" in brief and "exporta a PDF" not in brief
    assert pending_notes(load_profile(repo).state_dir, "T-001") == 0      # not started: the brief says it


def test_a_change_needs_a_reason_and_numbers_that_exist(repo, capsys):
    _ticket(repo)
    for args, why in ((("--quitar", "1"), "--motivo"), (("--quitar", "4", "--motivo", "x"), "no hay número 4"),
                      (("--poner", "  ", "--motivo", "x"), "vacío")):
        assert _criteria(repo, "T-001", *args) == 2, args
        assert why in capsys.readouterr().err, args
    assert _box(repo).get("T-001").acceptance_criteria == OLD


def test_a_ticket_agent_never_may_and_the_maestro_may(repo, monkeypatch, capsys):
    _ticket(repo)
    for mode in ("author", "readonly", "gate"):
        monkeypatch.setenv("ORQ_MODE", mode)
        monkeypatch.setenv("ORQ_ROLE", "autor")
        for args in ((), ("--quitar", "1", "--motivo", "me estorba")):
            assert _criteria(repo, "T-001", *args) == 2
            assert "un agente de un ticket no toca los criterios" in capsys.readouterr().err
    assert _box(repo).get("T-001").acceptance_criteria == OLD
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert _criteria(repo, "T-001", "--quitar", "1", "2", "--motivo", "recorte") == 0
    assert _box(repo).get("T-001").acceptance_criteria == ["tiene pruebas"]
    assert _box(repo).get("T-001").history[-1].by == "maestro"


def test_with_full_power_it_is_also_on_its_trail(repo, monkeypatch, capsys):
    _ticket(repo)
    assert cli.main(["piloto", "pleno", "-C", str(repo)]) == 0
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert _criteria(repo, "T-001", "--quitar", "2", "--motivo", "recorte") == 0
    assert _box(repo).get("T-001").history[-1].by == pleno.BY
    done = [r for r in pleno.records(load_profile(repo).state_dir) if r.get("kind") == "accion"]
    assert [(r["ticket"], r["motivo"]) for r in done] == [("T-001", "recorte")]


def test_a_closed_or_integrating_ticket_is_refused(repo, capsys):
    _ticket(repo, "T-001", state=M.DONE)
    _ticket(repo, "T-002", state=M.CANCELLED)
    _ticket(repo, "T-003", state=M.MERGING)
    _ticket(repo, "T-004", state=M.AWAITING_HUMAN, merge_requested=True)
    for number, why in enumerate(("cerrado", "cerrado", "integrando", "pedido para integrar"), start=1):
        assert _criteria(repo, f"T-00{number}", "--quitar", "1", "--motivo", "x") == 2, number
        assert why in capsys.readouterr().err, number


async def test_the_next_briefs_of_author_and_reviewer_bring_the_criteria_in_force_and_why(repo, tmp_path,
                                                                                          monkeypatch, capsys):
    log = tmp_path / "recibido.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_SESSION", "ses-1")
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"verdict": "REQUEST_CHANGES", "summary": "no", "criteria": [], "findings": [
        {"severity": "major", "file": "nuevo_1.txt", "line": 1, "quote": "", "problem": "falta el PDF", "fix": ""}]}))
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "auditor": "verdict"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="exportar", max_rounds=1,
                              author=AgentReq(engine="agy", model="gemini-4-neon", role="autor"),
                              reviews=[ReviewReq(engine="claude", model="opus", role="auditor")],
                              acceptance_criteria=list(OLD)))
    real = scheduler._one_review
    reviews = []

    async def then_change(*args, **kw):
        verdict, checked, path = await real(*args, **kw)
        if not reviews:
            assert _criteria(repo, "T-001", "--quitar", "2", "--motivo", "se recortó el PDF") == 0
            assert forcing_notes(hub.state_dir, "T-001") == 0          # it never opens a turn on its own
        reviews.append(verdict)
        return verdict, [{**f, "citation": "ok"} for f in checked], path

    monkeypatch.setattr(scheduler, "_one_review", then_change)
    final = await scheduler.run_ticket("T-001")
    assert len(reviews) == 2, final.history[-1].note
    sent = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    first, second = [e["text"] for e in sent if e["engine"] == "claude"]
    assert "- exporta a PDF" in first and "cambiaron" not in first
    assert "cambiaron después de crear el ticket (motivo: se recortó el PDF)" in second
    assert "- tiene pruebas" in second and "- exporta a PDF" not in second
    correction = [e["text"] for e in sent if e["engine"] == "agy" and "Cambiaron los criterios" in e["text"]]
    assert len(correction) == 1 and "se recortó el PDF" in correction[0] and "- exporta a CSV" in correction[0]
