"""Corrections in a clean session (T-054): an author whose conversation already reads a lot per call corrects from
a compact handoff instead of resuming it (``[limits] fresh_correction_at``, core/scheduler.py, reassign.fresh_section)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import FIXTURES, git

from orq import cli
from orq.adapters import RunSpec
from orq.config import PROFILE_TEMPLATE, Limits, load_profile
from orq.core import models as M, reassign as R, retro
from orq.core.hub import Hub
from orq.core.models import AgentReq, HistoryItem, ReviewReq, RunRecord, Ticket
from orq.core.runner import AgentRun, Outcome
from orq.core.scheduler import (Scheduler, back_for_correction, end_context, fresh_correction, leave_note,
                                pending_notes)

BRIEF = "Añadir el archivo de arreglo que pide la compuerta."


def _project(repo: Path, tmp_path: Path, limit: int | None = None) -> Hub:
    """A project whose gate fails until the author's branch has ``arreglo.txt``, printing why."""
    script = tmp_path / "compuerta.py"
    script.write_text("import os, sys\n"
                      "ok = os.path.exists('arreglo.txt')\n"
                      "print('3 passed' if ok else 'FALTA-ARREGLO: no está arreglo.txt en la rama')\n"
                      "sys.exit(0 if ok else 4)\n", encoding="utf-8")
    cmd = f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}"'
    text = f"[gates.t]\ncmd = '{cmd}'\ndefault = true\n"
    if limit is not None:
        text += f"\n[limits]\nfresh_correction_at = {limit}\n"
    (repo / "orq.toml").write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    return Hub(load_profile(repo))


def _ticket(hub: Hub, engine: str = "claude", reviews: list[ReviewReq] | None = None) -> None:
    model = {"claude": "opus", "agy": "gemini-4-neon", "codex": "codex"}[engine]
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir arreglo", brief=BRIEF,
                              author=AgentReq(engine=engine, model=model, role="autor"), reviews=reviews or [],
                              max_rounds=2))


class OrqClosed(Exception):
    """orq's process ends in the middle of an author's turn."""


class Author:
    """A fake author: each turn commits one file (``files`` in order) and records its run as ``_run_agent`` does,
    reading ``context`` tokens per call at its end."""

    def __init__(self, hub: Hub, context: int, files: list[str], texts: list[str] | None = None,
                 crash_on: tuple[int, ...] = ()) -> None:
        self.hub, self.context, self.files = hub, context, list(files)
        self.texts = list(texts or [])
        self.calls: list[dict] = []
        self.crash_on = crash_on

    async def __call__(self, ticket_id, req, brief, **kwargs):
        n = len(self.calls) + 1
        self.calls.append({"brief": brief, "resume": kwargs.get("resume"), "fresh": kwargs.get("fresh", False),
                           "reading": kwargs.get("reading")})
        if n in self.crash_on:
            raise OrqClosed()           # orq dies mid-turn: no run is ever recorded
        worktree = Path(kwargs["cwd"])
        name = "nada"
        if self.files:
            name = self.files.pop(0)
            (worktree / name).write_text(f"turno {n}\n", encoding="utf-8")
            git(worktree, "add", name)
            git(worktree, "commit", "-q", "-m", f"feat: {name} del turno {n}")
        session = f"sesion-{n}"
        ticket = self.hub.mailbox.get(ticket_id)
        ticket.runs.append(RunRecord(agent_id=f"a{n}", role=req.role, engine=req.engine, model=req.model,
                                     session_id=session, ok=True, context_tokens=self.context,
                                     fresh=bool(kwargs.get("fresh")), round=ticket.round))
        self.hub.mailbox.save(ticket)
        text = self.texts.pop(0) if self.texts else f"Entregado en el turno {n}: añadí {name}."
        return SimpleNamespace(ok=True, text=text, denials=[], error="", session_id=session)


def _scheduler(hub: Hub, author: Author) -> Scheduler:
    scheduler = Scheduler(hub)
    scheduler._run_agent = author
    return scheduler


# -- 1. off by default: every correction resumes ---------------------------------------------------------------

async def test_off_by_default_a_correction_resumes_its_session_whatever_it_read(repo, tmp_path):
    hub = _project(repo, tmp_path)
    assert hub.profile.limits.fresh_correction_at == 0
    _ticket(hub)
    author = Author(hub, context=900_000, files=["a.txt", "arreglo.txt"])
    final = await _scheduler(hub, author).run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert len(author.calls) == 2
    second = author.calls[1]
    assert second["resume"] == "sesion-1" and not second["fresh"]
    assert second["brief"].startswith("El trabajo no pasó: la compuerta «t» falló")
    assert R.FRESH_HEADING not in second["brief"]
    assert not any(r.fresh for r in final.runs)
    assert not any("sesión limpia" in (h.note or "") for h in final.history)


# -- 2. on and past the limit: a clean session with the whole brief and the handoff, in one message ----------------

async def test_past_the_limit_the_correction_starts_clean_with_its_brief_and_where_it_is(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["a.txt", "arreglo.txt"],
                    texts=["# Entrega\n\nAñadí `a.txt` con su prueba; queda abierto el arreglo."])
    final = await _scheduler(hub, author).run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    first, second = author.calls
    assert first["resume"] is None and not first["fresh"]
    assert second["resume"] is None and second["fresh"] is True
    brief = second["brief"]
    # the whole brief of a new session...
    assert brief.startswith("# Encargo T-001: añadir arreglo") and BRIEF in brief and "## Entrega" in brief
    # ...and, in the same message, where it is
    section = brief[brief.index(R.FRESH_HEADING):]
    assert "leía unos 150 k tokens por llamada" in section and "orq/t-001" in section
    assert "### Tu última entrega (T-001-autor-r0.md)" in section
    assert "Añadí `a.txt` con su prueba; queda abierto el arreglo." in section      # as it is in deliveries
    assert "feat: a.txt del turno 1" in section                                    # git log --oneline
    assert "```\n a.txt | 1 +\n 1 file changed" in section                       # git diff --stat over the base
    why = section[section.index("### Qué hay que corregir"):]
    assert "la compuerta «t» falló (código 4)" in why
    assert "FALTA-ARREGLO: no está arreglo.txt en la rama" in why                  # the gate's output, whole
    assert "Corrige solo esto" in why
    # recorded: in the run, in the history, in the card of the closed ticket
    assert [r.fresh for r in final.runs] == [False, True]
    said = [h.note for h in final.history if h.state == M.AUTHORING]
    assert said == ["ronda 0", "ronda 1; corrección en sesión limpia: la anterior leía 150 k tokens por turno"]
    hub.mailbox.transition("T-001", M.DONE, "aprobado")
    card = retro.card(hub.mailbox.get("T-001"), hub.state_dir)
    assert card["fresh_corrections"] == 1
    assert [(r["fresh"], r["context_tokens"]) for r in card["runs"]] == [(False, 150_000), (True, 150_000)]


async def test_the_clean_session_gets_the_reading_a_new_session_gets(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    (repo / "docs").mkdir()
    (repo / "docs" / "guia.md").write_text("cómo se hace\n", encoding="utf-8")
    text = (repo / "orq.toml").read_text(encoding="utf-8") + '\n[context]\nauthor = ["docs/guia.md"]\n'
    (repo / "orq.toml").write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "guía")
    hub = Hub(load_profile(repo))
    _ticket(hub)
    author = Author(hub, context=150_000, files=["a.txt", "arreglo.txt"])
    await _scheduler(hub, author).run_ticket("T-001")
    first, second = author.calls
    assert first["reading"] is not None and "docs/guia.md" in first["reading"].files
    assert second["reading"] is not None and second["reading"].files == first["reading"].files
    assert "docs/guia.md" in second["brief"]


# -- 3. under the limit, or a context orq does not know: it resumes ----------------------------------------------

@pytest.mark.parametrize("context", [100_000, 40_000, 0])
async def test_under_the_limit_or_unknown_it_resumes(repo, tmp_path, context):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=context, files=["a.txt", "arreglo.txt"])
    final = await _scheduler(hub, author).run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN
    assert author.calls[1]["resume"] == "sesion-1" and not author.calls[1]["fresh"]
    assert R.FRESH_HEADING not in author.calls[1]["brief"]


# -- 4. the same for every engine that writes code: the scheduler decides ---------------------------------------

@pytest.mark.parametrize("engine", ["claude", "agy", "codex"])
async def test_every_engine_that_writes_code_gets_it_the_same(repo, tmp_path, engine):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub, engine=engine)
    author = Author(hub, context=150_000, files=["a.txt", "arreglo.txt"])
    final = await _scheduler(hub, author).run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert author.calls[1]["resume"] is None and author.calls[1]["fresh"] is True
    assert R.FRESH_HEADING in author.calls[1]["brief"]


def test_agy_resuming_a_conversation_without_knowing_its_past_is_unknown():
    # H5: this run's share of the conversation needs what it had read before; without it, it may count other runs
    seen = Outcome(calls=3, input_tokens=13_560, cache_read_tokens=14_116)
    assert end_context("agy", seen) == 9_225                                         # a new conversation
    assert end_context("agy", seen, resumed=True, before=(40_000, 900, 30_000, 0)) == 9_225
    assert end_context("agy", seen, resumed=True, before=()) == 0
    assert end_context("agy", seen, resumed=True, before=(0, 0, 0, 0)) == 0
    assert end_context("claude", Outcome(last_context=34_607), resumed=True) == 34_607  # Claude does not need it


def test_what_orq_knows_of_each_engines_context():
    # Claude: what its last call read (its usage includes the cache)
    assert end_context("claude", Outcome(last_context=34_607, calls=2, input_tokens=64_799)) == 34_607
    assert end_context("ollama", Outcome(last_context=12_000)) == 12_000
    # agy: its calls leave the cache out; the run's whole reading over its calls, below its last call
    assert end_context("agy", Outcome(last_context=2_336, calls=3, input_tokens=13_560, cache_read_tokens=14_116)) == 9_225
    assert end_context("agy", Outcome(input_tokens=13_560)) == 0                   # no calls seen: unknown
    # codex: a whole turn's sum, no calls: unknown
    assert end_context("codex", Outcome(last_context=200_000, calls=1, input_tokens=200_000)) == 0


def _fed(engine: str, fixture: str) -> Outcome:
    run = AgentRun(RunSpec(agent_id="a", engine=engine, model="m", cwd=Path(".")), lambda ev: None)
    for line in (FIXTURES / fixture).read_text(encoding="utf-8").splitlines():
        run._on_stdout(line)
    return run.outcome


def test_the_runner_measures_the_agent_itself_from_real_streams():
    claude = _fed("claude", "claude_subagent.ndjson")
    assert claude.last_context == 34_607 and claude.calls == 2          # its subagent's calls do not count
    assert end_context("claude", claude) == 34_607
    agy = _fed("agy", "agy_tools.ndjson")
    assert agy.calls == 3 and end_context("agy", agy) == 9_225          # its calls read 9007, 9183 and 9486


def test_the_decision():
    run = RunRecord(agent_id="a", role="autor", engine="claude", model="opus", ok=True, context_tokens=150_000)
    assert fresh_correction(100_000, run) == 150_000
    assert fresh_correction(0, run) == 0                                 # off
    assert fresh_correction(150_000, run) == 0                           # it must pass the limit
    assert fresh_correction(100_000, None) == 0
    assert fresh_correction(100_000, run.model_copy(update={"ok": False})) == 0
    assert fresh_correction(100_000, run.model_copy(update={"context_tokens": 0})) == 0


# -- 5. the reviewer's findings ----------------------------------------------------------------------------------

async def test_a_reviewers_findings_reach_the_clean_session_whole(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub, reviews=[ReviewReq(engine="agy", model="gemini-4-neon", role="auditor")])
    author = Author(hub, context=150_000, files=["arreglo.txt", "b.txt"])
    scheduler = _scheduler(hub, author)
    verdicts = iter([
        ({"verdict": "REQUEST_CHANGES", "summary": "falta un caso"},
         [{"file": "arreglo.txt", "line": 1, "severity": "major", "citation": "ok",
           "problem": "no cubre el caso vacío", "fix": "añade b.txt"}], None),
        ({"verdict": "APPROVE", "summary": "bien"}, [], None),
    ])

    async def review(*args, **kwargs):
        return next(verdicts)
    scheduler._one_review = review
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    second = author.calls[1]
    assert second["resume"] is None and second["fresh"] is True
    why = second["brief"][second["brief"].index("### Qué hay que corregir"):]
    assert "auditor (agy:gemini-4-neon) pide cambios" in why
    assert "- arreglo.txt:1 [major] no cubre el caso vacío Arreglo propuesto: añade b.txt" in why


# -- 6. the Maestro's notes: once, never lost ----------------------------------------------------------------------

async def _first_pass(hub: Hub, author: Author) -> Scheduler:
    scheduler = _scheduler(hub, author)
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    return scheduler


async def test_notes_after_a_delivery_are_a_clean_correction_and_arrive_once(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["arreglo.txt", "b.txt"])
    scheduler = await _first_pass(hub, author)
    leave_note(hub.state_dir, "T-001", "NOTA-UNICA: renombra la función a `arreglar`", by="maestro")
    hub.mailbox.transition("T-001", M.QUEUED, "vuelve a la cola", by="humano")
    assert back_for_correction(hub.mailbox.get("T-001"))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    second = author.calls[1]
    assert second["resume"] is None and second["fresh"] is True
    assert second["brief"].count("NOTA-UNICA") == 1
    why = second["brief"][second["brief"].index("### Qué hay que corregir"):]
    assert "De maestro:\nNOTA-UNICA" in why
    assert pending_notes(hub.state_dir, "T-001") == 0
    assert len(author.calls) == 2                       # not read again before its gates


async def test_notes_after_a_cut_still_resume_its_conversation(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["arreglo.txt", "b.txt"])
    scheduler = await _first_pass(hub, author)
    hub.mailbox.transition("T-001", M.QUEUED, "vuelve a la cola", by="humano")
    hub.mailbox.transition("T-001", M.AUTHORING, "ronda 0")          # its author was working when quota ran out
    hub.mailbox.transition("T-001", M.PAUSED_QUOTA, "sin cuota")
    hub.mailbox.transition("T-001", M.QUEUED, "hay margen")
    leave_note(hub.state_dir, "T-001", "NOTA-CORTE", by="maestro")
    assert not back_for_correction(hub.mailbox.get("T-001"))
    await scheduler.run_ticket("T-001")
    second = author.calls[1]
    assert second["resume"] == "sesion-1" and not second["fresh"]
    assert second["brief"].count("NOTA-CORTE") == 1 and "Continúa el encargo" in second["brief"]
    assert pending_notes(hub.state_dir, "T-001") == 0


async def test_when_the_handoff_cannot_be_made_the_notes_still_reach_its_conversation(repo, tmp_path, monkeypatch):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["arreglo.txt", "b.txt"])
    scheduler = await _first_pass(hub, author)

    async def broken(*args, **kwargs):
        raise OSError("disco lleno")
    monkeypatch.setattr(R, "fresh_section", broken)
    leave_note(hub.state_dir, "T-001", "NOTA-FALLO", by="maestro")
    hub.mailbox.transition("T-001", M.QUEUED, "vuelve a la cola", by="humano")
    await scheduler.run_ticket("T-001")
    second = author.calls[1]
    assert second["resume"] == "sesion-1" and not second["fresh"]
    assert second["brief"].count("NOTA-FALLO") == 1
    assert pending_notes(hub.state_dir, "T-001") == 0


async def test_notes_that_arrive_during_the_review_are_a_clean_correction(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub, reviews=[ReviewReq(engine="agy", model="gemini-4-neon", role="auditor")])
    author = Author(hub, context=150_000, files=["arreglo.txt", "b.txt"])
    scheduler = _scheduler(hub, author)
    reviews = 0

    async def review(*args, **kwargs):
        nonlocal reviews
        reviews += 1
        if reviews == 1:
            leave_note(hub.state_dir, "T-001", "NOTA-REVISION: añade b.txt", by="humano")
        return {"verdict": "APPROVE", "summary": "bien"}, [], None
    scheduler._one_review = review
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    second = author.calls[1]
    assert second["resume"] is None and second["fresh"] is True
    assert second["brief"].count("NOTA-REVISION") == 1
    assert pending_notes(hub.state_dir, "T-001") == 0


def test_which_requeues_are_corrections():
    def ticket(*states: str) -> Ticket:
        return Ticket(id="T-001", kind="implement", title="x", history=[HistoryItem(state=s) for s in states])

    q, p, a, g, r, e, f = M.QUEUED, M.PREPARING, M.AUTHORING, M.GATE, M.REVIEW, M.ESCALATED, M.FAILED
    assert back_for_correction(ticket(q, p, a, g, r, M.AWAITING_HUMAN, q))
    assert back_for_correction(ticket(q, p, a, g, r, e, q, M.WAITING_LOCK, q))       # waiting for a lock is no cut
    assert back_for_correction(ticket(q, p, a, g, e, q))                              # its gates kept failing
    assert back_for_correction(ticket(q, p, a, g, r, M.AWAITING_HUMAN, M.MERGING, M.AWAITING_HUMAN, q))
    assert not back_for_correction(ticket(q, p, a, e, q))                             # it asked for a permission
    assert not back_for_correction(ticket(q, p, a, f, q))                             # its turn did not end
    assert not back_for_correction(ticket(q, p, a, M.INTERRUPTED, q))                 # orq closed
    # a pause or an interruption while still in the queue, with no turn after the requeue, is no cut (H2)
    assert back_for_correction(ticket(q, p, a, g, r, M.AWAITING_HUMAN, q, M.PAUSED_QUOTA, q))
    assert back_for_correction(ticket(q, p, a, g, r, M.AWAITING_HUMAN, q, p, M.INTERRUPTED, q, M.PAUSED_QUOTA, q))
    assert not back_for_correction(ticket(q, p, a, g, r, M.AWAITING_HUMAN, q, p, a, M.PAUSED_QUOTA, q))
    assert not back_for_correction(ticket(q, p, a, g, r, M.AWAITING_HUMAN, q, p, a, M.INTERRUPTED, q))
    assert not back_for_correction(ticket(q))
    # work that was never delivered (H3)
    undelivered = ticket(q, p, a, g, e, q)
    undelivered.history[-2].note = "el autor terminó sin cambiar nada"
    assert not back_for_correction(undelivered)
    gone = ticket(q, p, g, e, q)
    gone.history[-2].note = "Repetir compuertas: su carpeta de trabajo ya no está (x). Para que su autor lo rehaga: …"
    assert not back_for_correction(gone)


# -- 7. only its gates: no session at all ----------------------------------------------------------------------------

async def test_repeating_only_its_gates_starts_no_session_with_the_key_on(repo, tmp_path, capsys):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["a.txt"])
    scheduler = _scheduler(hub, author)
    failed = await scheduler.run_ticket("T-001")
    # its corrections never bring arreglo.txt: after its rounds it stops for the person on its gate
    calls = len(author.calls)
    assert failed.state == M.ESCALATED and "la compuerta «t» falló" in failed.history[-1].note
    leave_note(hub.state_dir, "T-001", "NOTA-ESPERA", by="maestro")
    assert cli.main(["ticket", "compuertas", "T-001", "-C", str(repo)]) == 0
    capsys.readouterr()
    again = await scheduler.run_ticket("T-001")
    assert again.state == M.ESCALATED
    assert len(author.calls) == calls                                     # no author, no session
    assert pending_notes(hub.state_dir, "T-001") == 1                    # its note waits for its author's turn


# -- 8. an explored, rescued or reassigned ticket keeps its rules ------------------------------------------------------

def test_a_rescued_or_reassigned_ticket_has_no_session_to_leave_behind():
    old = RunRecord(agent_id="a", role="autor", engine="claude", model="opus", session_id="s", ok=True,
                    context_tokens=900_000, started=time.time() - 100)
    for marks in ({"explored": {"rescued": {"at": time.time() - 10}}}, {"reassigned": {"at": time.time() - 10}}):
        ticket = Ticket(id="T-001", kind="implement", title="x", runs=[old], **marks)
        assert Scheduler._last_author_run(ticket, "autor", "claude") is None
    ticket = Ticket(id="T-001", kind="implement", title="x", runs=[old])
    assert Scheduler._last_author_run(ticket, "autor", "claude") is old
    assert Scheduler._last_author_run(ticket, "autor", "agy") is None               # not across engines


async def test_the_reassignment_handoff_is_unchanged(repo):
    profile = load_profile(repo)
    base = git(repo, "rev-parse", "HEAD")
    worktree = profile.state_dir / "worktrees" / "T-001"
    from orq.core import deliveries, gitops

    await gitops.add_worktree(repo, worktree, "orq/t-001", base)
    (worktree / "nuevo.txt").write_text("x\n", encoding="utf-8")
    git(worktree, "add", "nuevo.txt")
    git(worktree, "commit", "-q", "-m", "feat: avance")
    (worktree / "suelto.txt").write_text("y\n", encoding="utf-8")
    folder = deliveries.folder(profile.state_dir)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "T-001-autor-r0.md").write_text("Entrega anterior.", encoding="utf-8")
    ticket = Ticket(id="T-001", kind="implement", title="x", scope=M.Scope(branch="orq/t-001"),
                    author=AgentReq(engine="agy", model="gemini-4-neon", role="autor"),
                    reassigned={"from": "claude:opus", "to": "agy:gemini-4-neon", "motivo": "cuota", "at": time.time()})
    section = await R.handoff_section(ticket, worktree, base, profile.state_dir)
    log = git(worktree, "log", "--no-color", "-n", "20", "--format=%h %s", "--stat", f"{base}..HEAD")
    assert section == (
        "## Trabajo previo en esta rama (ticket reasignado)\n\n"
        "Este ticket fue reasignado de `claude:opus` a `agy:gemini-4-neon` (cuota). Sigues sobre la misma rama "
        "`orq/t-001` sin retomar la sesión del autor anterior: revisa lo que ya está hecho y completa o corrige lo "
        "que falte sin empezar de cero.\n\n"
        f"### Commits en la rama\n```\n{log}\n```\n\n"
        "### Cambios sin confirmar en la carpeta\n```\n?? suelto.txt\n```\n\n"
        "### Última entrega del autor anterior (T-001-autor-r0.md)\nEntrega anterior.\n"
    )


# -- 9. the key ---------------------------------------------------------------------------------------------------------

def test_the_key_is_in_the_template_and_off_by_default():
    assert Limits().fresh_correction_at == 0
    assert "# fresh_correction_at = 200000" in PROFILE_TEMPLATE


def test_orq_perfil_validates_it_and_the_maestro_may_change_it(repo, monkeypatch, capsys):
    from orq.core import perfil as P

    (repo / "orq.toml").write_text("[limits]\nmax_agents_per_lab = 2\n", encoding="utf-8")
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert not P.sensitive(P.Change("set", "limits.fresh_correction_at", 150_000))
    before = (repo / "orq.toml").read_text(encoding="utf-8")
    for bad, said in (("-5", "son tokens de contexto por llamada"), ('"mucho"', "fresh_correction_at")):
        with pytest.raises(SystemExit) as refused:
            cli.main(["perfil", "cambiar", "limits.fresh_correction_at", bad, "--por", "probar un valor inválido",
                      "-C", str(repo)])
        assert "no sería válido" in str(refused.value) and said in str(refused.value)
    assert (repo / "orq.toml").read_text(encoding="utf-8") == before
    assert cli.main(["perfil", "cambiar", "limits.fresh_correction_at", "150000", "--por",
                     "las correcciones leían casi lo mismo que construir", "-C", str(repo)]) == 0
    assert load_profile(repo).limits.fresh_correction_at == 150_000



# -- auditoría T-056 ------------------------------------------------------------------------------------------------------

async def _crashed_in_the_clean_pass(hub: Hub, author: Author) -> Scheduler:
    """Runs the ticket until orq dies during the clean correction, and brings it back to the queue as a person would
    after reopening orq."""
    with pytest.raises(OrqClosed):
        await _scheduler(hub, author).run_ticket("T-001")
    assert hub.mailbox.get("T-001").state == M.AUTHORING
    assert Scheduler(hub).reconcile() == ["T-001"]
    hub.mailbox.transition("T-001", M.QUEUED, "vuelve a la cola", by="humano")
    return _scheduler(hub, author)


async def test_h1_a_clean_correction_cut_by_orq_closing_is_made_again_not_lost(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["a.txt", "arreglo.txt"], crash_on=(2,))
    scheduler = await _crashed_in_the_clean_pass(hub, author)
    assert hub.mailbox.get("T-001").fresh_pending["read"] == 150_000
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    third = author.calls[2]
    # never the old conversation without the reason: the handoff again, with the gate's output
    assert third["resume"] is None and third["fresh"] is True
    assert "FALTA-ARREGLO: no está arreglo.txt en la rama" in third["brief"]
    assert third["brief"].count("la compuerta «t» falló (código 4)") == 1
    assert final.fresh_pending is None


async def test_h1_notes_taken_by_a_clean_pass_that_never_ended_reach_the_next_turn_once(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["arreglo.txt", "b.txt"], crash_on=(2,))
    await _first_pass(hub, author)
    leave_note(hub.state_dir, "T-001", "NOTA-H1: renombra la función", by="maestro")
    hub.mailbox.transition("T-001", M.QUEUED, "vuelve a la cola", by="humano")
    scheduler = await _crashed_in_the_clean_pass(hub, author)
    assert pending_notes(hub.state_dir, "T-001") == 0                       # taken by the turn that died
    leave_note(hub.state_dir, "T-001", "NOTA-H1-BIS: y su prueba", by="maestro")
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    third = author.calls[2]
    assert third["resume"] is None and third["fresh"] is True
    assert third["brief"].count("NOTA-H1: renombra") == 1 and third["brief"].count("NOTA-H1-BIS") == 1
    assert len(author.calls) == 3 and final.fresh_pending is None


async def test_h1_with_the_key_off_after_the_cut_the_old_conversation_gets_the_reason(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["a.txt", "arreglo.txt"], crash_on=(2,))
    await _crashed_in_the_clean_pass(hub, author)
    text = (repo / "orq.toml").read_text(encoding="utf-8").replace("fresh_correction_at = 100000", "fresh_correction_at = 0")
    (repo / "orq.toml").write_text(text, encoding="utf-8")
    hub = Hub(load_profile(repo))
    author.hub = hub
    final = await _scheduler(hub, author).run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    third = author.calls[2]
    assert third["resume"] == "sesion-1" and not third["fresh"]
    assert "se cortó antes de terminar" in third["brief"] and "FALTA-ARREGLO" in third["brief"]


async def test_h1_a_clean_run_on_record_with_its_session_is_what_a_cut_resumes(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["a.txt", "arreglo.txt"])
    final = await _scheduler(hub, author).run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and final.fresh_pending is None
    assert final.runs[-1].fresh and final.runs[-1].session_id == "sesion-2"


async def test_h2_a_requeue_paused_while_still_queued_is_still_a_correction(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["arreglo.txt", "b.txt"])
    scheduler = await _first_pass(hub, author)
    leave_note(hub.state_dir, "T-001", "NOTA-H2", by="maestro")
    hub.mailbox.transition("T-001", M.QUEUED, "vuelve a la cola", by="humano")
    hub.mailbox.transition("T-001", M.PAUSED_QUOTA, "sin margen para lanzarlo")    # _tick, before any turn
    hub.mailbox.transition("T-001", M.QUEUED, "hay margen")
    await scheduler.run_ticket("T-001")
    second = author.calls[1]
    assert second["resume"] is None and second["fresh"] is True and second["brief"].count("NOTA-H2") == 1


async def test_h3_notes_after_an_author_that_changed_nothing_resume(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=[])
    first = await _scheduler(hub, author).run_ticket("T-001")
    assert first.state == M.ESCALATED and "terminó sin cambiar nada" in first.history[-1].note
    leave_note(hub.state_dir, "T-001", "NOTA-H3: empieza por arreglo.txt", by="maestro")
    hub.mailbox.transition("T-001", M.QUEUED, "vuelve a la cola", by="humano")
    await _scheduler(hub, author).run_ticket("T-001")
    second = author.calls[1]
    assert second["resume"] == "sesion-1" and not second["fresh"] and second["brief"].count("NOTA-H3") == 1


async def test_h3_a_branch_without_commits_of_its_own_gets_no_clean_session(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["arreglo.txt"])
    await _first_pass(hub, author)
    ticket = hub.mailbox.get("T-001")
    worktree = Path(ticket.worktree)
    git(worktree, "reset", "-q", "--hard", ticket.base)                       # its commits are gone
    notes: list[str] = []
    hub.note = notes.append
    scheduler = Scheduler(hub)
    assert await scheduler._clean_correction("T-001", ticket.author, worktree, ticket.base, "orq/t-001", "x") is None
    assert any("no trae commits" in n for n in notes)


async def test_h4_a_git_that_fails_while_making_the_handoff_resumes_and_says_so(repo, tmp_path, monkeypatch):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["a.txt", "arreglo.txt"])
    from orq.core import gitops

    real = gitops.git

    async def failing(cwd, *args, **kwargs):
        if args[:1] == ("diff",) and "--stat" in args:
            return 124, "", "tiempo agotado"
        return await real(cwd, *args, **kwargs)
    monkeypatch.setattr(gitops, "git", failing)
    notes: list[str] = []
    real_note = hub.note
    hub.note = lambda text: (notes.append(text), real_note(text))
    final = await _scheduler(hub, author).run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert author.calls[1]["resume"] == "sesion-1" and not author.calls[1]["fresh"]
    assert any("no se pudo preparar la corrección en sesión limpia" in n and "código 124" in n for n in notes)


async def test_h4_without_its_delivery_file_it_resumes_and_says_so(repo, tmp_path):
    hub = _project(repo, tmp_path, limit=100_000)
    _ticket(hub)
    author = Author(hub, context=150_000, files=["arreglo.txt", "b.txt"])
    scheduler = await _first_pass(hub, author)
    for path in (hub.state_dir / "deliveries").glob("T-001-autor-*.md"):
        path.unlink()
    notes: list[str] = []
    real_note = hub.note
    hub.note = lambda text: (notes.append(text), real_note(text))
    leave_note(hub.state_dir, "T-001", "NOTA-H4", by="maestro")
    hub.mailbox.transition("T-001", M.QUEUED, "vuelve a la cola", by="humano")
    await scheduler.run_ticket("T-001")
    second = author.calls[1]
    assert second["resume"] == "sesion-1" and not second["fresh"] and second["brief"].count("NOTA-H4") == 1
    assert any("última entrega" in n for n in notes)
