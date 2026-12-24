"""The runner and the ticket pipelines, end to end, with scripted CLIs and a real git repository."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest
from conftest import FAKE_CLI, fake_argv, git

from orq.adapters import RunSpec
from orq.config import MaestroSpec, load_profile
from orq.core import fleet as F, models as M
from orq.core.hub import Hub
from orq.core.maestro import MAESTRO_ID, MaestroSession
from orq.core.models import AgentReq, ReviewReq, Scope, Ticket
from orq.core.runner import AgentRun
from orq.core.scheduler import Scheduler

GOOD_FINDING = {"file": "src/calc.py", "line": 6, "quote": "return a / b", "severity": "blocker",
                "problem": "divide entre cero sin controlar", "fix": "validar b"}
BAD_FINDING = {"file": "src/calc.py", "line": 2, "quote": "return a * b", "severity": "major", "problem": "inventado"}


def hub_for(repo: Path, scenarios: dict[str, str]) -> tuple[Hub, Scheduler]:
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv(scenarios)
    return hub, Scheduler(hub)


def states(hub: Hub, ticket_id: str) -> list[str]:
    return [h.state for h in hub.mailbox.get(ticket_id).history]


def verdict(kind: str, *findings: dict) -> str:
    return json.dumps({"verdict": kind, "summary": "resumen", "findings": list(findings)})


# -- runner --------------------------------------------------------------

async def test_run_one_turn_and_exit(tmp_path):
    seen = []
    spec = RunSpec(agent_id="a", engine="claude", model="opus", cwd=tmp_path)
    run = AgentRun(spec, seen.append, raw_log=tmp_path / "raw.ndjson",
                   argv_override=[sys.executable, str(FAKE_CLI), "claude", "ok"])
    await run.start("hola")
    outcome = await run.wait()
    assert outcome.ok and outcome.text == "respuesta 1" and outcome.exit_code == 0 and outcome.session_id
    assert [e.kind for e in seen][0] == "user" and seen[-1].kind == "exit"
    assert all(e.agent_id == "a" for e in seen)
    assert (tmp_path / "raw.ndjson").read_text(encoding="utf-8").count("\n") >= 3


async def test_conversation_stays_open_between_turns(tmp_path):
    spec = RunSpec(agent_id="a", engine="agy", model="gemini-4-neon-high", cwd=tmp_path, keep_open=True)
    run = AgentRun(spec, lambda ev: None, argv_override=[sys.executable, str(FAKE_CLI), "agy", "ok"])
    await run.start("uno")
    await run.wait_turn()
    assert run.running and run.outcome.text == "respuesta 1" and not run.busy
    await run.send("dos")
    await run.wait_turn()
    assert run.outcome.text == "respuesta 2" and run.running
    await run.close_input()
    outcome = await run.wait()
    assert outcome.ok and outcome.results == 2


def test_one_result_ends_every_message_folded_into_the_turn(tmp_path):
    """Claude Code folds a message that arrives mid-turn into that turn and answers both with one result:
    the run must not stay «busy» for good (there are fewer results than messages)."""
    from orq.core import events as E
    from orq.core.events import Ev

    spec = RunSpec(agent_id="maestro", engine="claude", model="opus", cwd=tmp_path, keep_open=True)
    run = AgentRun(spec, lambda ev: None)

    class Alive:
        running = True

    run._proc = Alive()
    run._pending = 2                                   # two messages sent while one turn ran
    run._on_result(Ev(E.RESULT, "fin", {"ok": True, "text": "las dos"}))
    assert not run.busy and run._turn_done.is_set()
    # a turn the CLI opens on its own for what was queued is seen by its first activity, and ends with its result
    run._on_stdout('{"type":"assistant","message":{"content":[{"type":"text","text":"otra"}]}}')
    assert run.busy and not run._turn_done.is_set()
    run._on_result(Ev(E.RESULT, "fin", {"ok": True, "text": "otra"}))
    assert not run.busy


async def test_a_cli_that_stays_alive_after_its_last_result_is_ended_and_counts_as_done(tmp_path, monkeypatch):
    """The closing agent answered and a command it left running kept its CLI alive; the integration
    waited for the timeout. Now the run ends a moment after its last result."""
    monkeypatch.setenv("ORQ_LINGER_S", "1")
    seen = []
    spec = RunSpec(agent_id="a", engine="claude", model="sonnet", cwd=tmp_path, timeout_s=60.0)
    run = AgentRun(spec, seen.append, argv_override=[sys.executable, str(FAKE_CLI), "claude", "linger"])
    started = time.time()
    await run.start("cierra la integración")
    outcome = await asyncio.wait_for(run.wait(), 30)
    assert time.time() - started < 20
    assert outcome.ok and outcome.text == "hecho"
    assert any(e.kind == "status" and e.data.get("reaped") for e in seen)


async def test_timeout_kills_the_process_tree(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_SLEEP", "60")
    spec = RunSpec(agent_id="a", engine="claude", model="opus", cwd=tmp_path, timeout_s=1.0)
    run = AgentRun(spec, lambda ev: None, argv_override=[sys.executable, str(FAKE_CLI), "claude", "slow"])
    started = time.time()
    await run.start("hola")
    outcome = await run.wait()
    assert not outcome.ok and outcome.end_reason == "tiempo agotado"
    assert time.time() - started < 20 and not run.running


async def test_process_that_dies_without_result_is_a_failure(tmp_path):
    spec = RunSpec(agent_id="a", engine="claude", model="opus", cwd=tmp_path)
    run = AgentRun(spec, lambda ev: None, argv_override=[sys.executable, "-c", "import sys; sys.exit(7)"])
    await run.start("hola")
    outcome = await run.wait()
    assert not outcome.ok and outcome.exit_code == 7 and "sin entregar resultado" in outcome.error


# -- read-only tickets ---------------------------------------------------

async def test_research_ticket_delivers_a_report(repo):
    hub, scheduler = hub_for(repo, {"*": "ok"})
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar", author=AgentReq(model="opus", role="investigador")))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.DONE and Path(final.delivery).read_text(encoding="utf-8").strip() == "respuesta 1"
    assert final.runs[0].ok and final.runs[0].session_id
    view = next(v for v in hub.fleet.agents.values() if v.ticket_id == "T-001")
    assert view.state == F.DELIVERED
    assert hub.usage.totals()[0][2] == 1          # one run accounted for
    assert git(repo, "status", "--porcelain") == ""   # the project was not touched


async def test_audit_checks_every_citation(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", verdict("REQUEST_CHANGES", GOOD_FINDING, BAD_FINDING))
    hub, scheduler = hub_for(repo, {"*": "verdict"})
    hub.mailbox.create(Ticket(id="T-001", kind="audit_only", title="auditar", target="HEAD", reviewed_model="opus",
                              reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")]))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN
    v = final.verdicts[0]
    assert (v["verdict"], v["findings"], v["verified"]) == ("REQUEST_CHANGES", 2, 1)
    report = Path(v["report"]).read_text(encoding="utf-8")
    assert "cita verificada" in report and "CITA NO VERIFICADA: la cita no aparece en el archivo" in report
    assert not (hub.state_dir / "snapshots" / "T-001-auditor").exists()      # the copy is thrown away
    assert states(hub, "T-001") == [M.QUEUED, M.PREPARING, M.REVIEW, M.AWAITING_HUMAN]
    assert git(repo, "status", "--porcelain") == "" and git(repo, "worktree", "list").count("\n") == 0


async def test_reviewer_from_the_same_lab_is_refused_before_anything_runs(repo):
    hub, scheduler = hub_for(repo, {"*": "ok"})
    # Opus served by agy is still Anthropic.
    hub.mailbox.create(Ticket(id="T-001", kind="audit_only", title="auditar", target="HEAD", reviewed_model="opus",
                              reviews=[ReviewReq(engine="agy", model="claude-opus-5-5-high")]))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.FAILED and "mismo laboratorio" in final.result_summary
    assert hub.fleet.agents == {}


async def test_reply_without_a_verdict_fails_the_ticket(repo):
    hub, scheduler = hub_for(repo, {"*": "ok"})
    hub.mailbox.create(Ticket(id="T-001", kind="spec_review", title="spec", target="src/calc.py",
                              reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high")]))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.FAILED and "veredicto" in final.result_summary


# -- implement -----------------------------------------------------------

def implement_ticket(**changes) -> Ticket:
    base = dict(id="T-001", kind="implement", title="añadir archivo", author=AgentReq(model="opus", role="autor"),
                reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")])
    base.update(changes)
    return Ticket(**base)


async def test_implement_happy_path(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", verdict("APPROVE"))
    hub, scheduler = hub_for(repo, {"autor": "author", "auditor": "verdict"})
    hub.mailbox.create(implement_ticket())
    before = git(repo, "rev-parse", "HEAD")
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and final.round == 0
    assert states(hub, "T-001") == [M.QUEUED, M.PREPARING, M.AUTHORING, M.GATE, M.REVIEW, M.AWAITING_HUMAN]
    worktree = Path(final.worktree)
    assert (worktree / "nuevo_1.txt").exists() and final.scope.branch == "orq/t-001"
    assert git(repo, "rev-parse", "HEAD") == before          # main is untouched
    assert git(repo, "log", "--oneline", f"{before}..orq/t-001").count("\n") == 0   # exactly one new commit
    assert [r.role for r in final.runs] == ["autor", "auditor"] and final.verdicts[0]["verdict"] == "APPROVE"
    assert "orq ticket integrate T-001" in final.history[-1].note
    assert final.delivered_commit == git(repo, "rev-parse", "orq/t-001")       # what was reviewed is what gets integrated


async def test_uncommitted_work_goes_back_to_the_same_author_session(repo):
    hub, scheduler = hub_for(repo, {"autor": "dirty"})
    hub.mailbox.create(implement_ticket(reviews=[]))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and final.round == 1
    assert M.REWORK in states(hub, "T-001")
    # The correction went to a resumed session, not to a fresh agent.
    assert final.runs[0].session_id and len(final.runs) == 2


async def test_verified_blocker_sends_it_back_then_escalates(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", verdict("REQUEST_CHANGES", GOOD_FINDING))
    hub, scheduler = hub_for(repo, {"autor": "author", "auditor": "verdict"})
    hub.mailbox.create(implement_ticket(max_rounds=1))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and final.round == 1
    assert [v["verdict"] for v in final.verdicts] == ["REQUEST_CHANGES", "REQUEST_CHANGES"]
    assert states(hub, "T-001").count(M.REWORK) == 1


async def test_a_finding_with_a_miscounted_line_reaches_the_author_with_the_real_one(repo, tmp_path, monkeypatch):
    log = tmp_path / "mensajes.ndjson"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_VERDICT", verdict("REQUEST_CHANGES", {
        **GOOD_FINDING, "line": 1, "quote": "def divide(a, b):\n    return a / b"}))
    hub, scheduler = hub_for(repo, {"autor": "author", "auditor": "verdict"})
    hub.mailbox.create(implement_ticket(max_rounds=1))
    final = await scheduler.run_ticket("T-001")
    assert states(hub, "T-001").count(M.REWORK) == 1
    first = final.verdicts[0]
    assert first["verified"] == 1 and (first["items"][0]["line"], first["items"][0]["line_given"]) == (5, 1)
    assert "línea recolocada: el revisor dio la 1" in Path(first["report"]).read_text(encoding="utf-8")
    told = [json.loads(row)["text"] for row in log.read_text(encoding="utf-8").splitlines()]
    assert any("src/calc.py:5 [blocker] divide entre cero sin controlar" in text for text in told)


async def test_unverified_findings_never_reach_the_author(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", verdict("REQUEST_CHANGES", BAD_FINDING))
    hub, scheduler = hub_for(repo, {"autor": "author", "auditor": "verdict"})
    hub.mailbox.create(implement_ticket())
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and final.round == 0
    assert final.verdicts[0]["verified"] == 0 and M.REWORK not in states(hub, "T-001")


async def test_files_outside_the_scope_are_caught_without_a_reviewer(repo):
    hub, scheduler = hub_for(repo, {"autor": "author", "auditor": "ok"})
    hub.mailbox.create(implement_ticket(max_rounds=0, scope=Scope(allowed_write_globs=["src/**"])))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and "alcance" in final.history[-1].note
    assert [r.role for r in final.runs] == ["autor"]       # no reviewer tokens were spent


async def test_failing_gate_command_sends_it_back(repo):
    (repo / "orq.toml").write_text(
        f"[gates.falla]\ncmd = '\"{sys.executable}\" -c \"import sys; print(42); sys.exit(3)\"'\n", encoding="utf-8")
    hub, scheduler = hub_for(repo, {"autor": "author"})
    hub.mailbox.create(implement_ticket(reviews=[], gates=["falla"], max_rounds=0))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and "falla" in final.history[-1].note and "código 3" in final.history[-1].note
    assert any(v.role == "trabajo: falla" and v.state == F.FAILED for v in hub.fleet.agents.values())


async def test_default_gates_run_without_being_named_and_skip_what_the_change_does_not_touch(repo, tmp_path):
    record = tmp_path / "base.txt"
    writer = tmp_path / "anota.py"
    writer.write_text("import sys\nopen(sys.argv[1], 'w').write(sys.argv[2])\n", encoding="utf-8")
    failer = tmp_path / "falla.py"
    failer.write_text("import sys\nsys.exit(9)\n", encoding="utf-8")
    py = Path(sys.executable).as_posix()
    (repo / "orq.toml").write_text(
        "[gates.registro]\n"
        f"cmd = '\"{py}\" \"{writer.as_posix()}\" \"{record.as_posix()}\" {{base}}'\n"
        "default = true\n"
        "[gates.solo-cs]\n"
        f"cmd = '\"{py}\" \"{failer.as_posix()}\"'\n"
        "default = true\n"
        "when = ['**/*.cs']\n",
        encoding="utf-8")
    hub, scheduler = hub_for(repo, {"autor": "author"})
    hub.mailbox.create(implement_ticket(reviews=[], max_rounds=0))
    base = git(repo, "rev-parse", "HEAD")
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note      # solo-cs did not run: no .cs touched
    assert record.read_text(encoding="utf-8") == base                  # {base} is the ticket's starting commit


async def test_a_note_left_while_the_author_works_reaches_it_before_the_gates(repo, monkeypatch):
    from orq.core.scheduler import leave_note

    hub, scheduler = hub_for(repo, {"autor": "author"})
    hub.mailbox.create(implement_ticket(reviews=[], max_rounds=0))
    sent: list[str] = []
    original = scheduler._run_agent

    async def spy(ticket_id, req, message, **kw):
        sent.append(message)
        if len(sent) == 1:          # someone writes while the first turn is running
            leave_note(hub.state_dir, ticket_id, "Muta en memoria, no el .asset.", by="Juego-agente1")
        return await original(ticket_id, req, message, **kw)
    monkeypatch.setattr(scheduler, "_run_agent", spy)
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert len(sent) == 2 and "De Juego-agente1:\nMuta en memoria, no el .asset." in sent[1]
    assert not (hub.state_dir / "notes" / "T-001.jsonl").exists()    # delivered once


async def test_a_note_that_arrives_during_the_review_is_not_lost_on_approval(repo, monkeypatch):
    from orq.core.scheduler import leave_note

    monkeypatch.setenv("FAKE_VERDICT", verdict("APPROVE"))
    hub, scheduler = hub_for(repo, {"autor": "author", "auditor": "verdict"})
    hub.mailbox.create(implement_ticket())
    sent: list[str] = []
    original_run, original_review = scheduler._run_agent, scheduler._one_review

    async def run_spy(ticket_id, req, message, **kw):
        if req.role == "autor":
            sent.append(message)
        return await original_run(ticket_id, req, message, **kw)

    async def review_spy(ticket_id, *a, **k):
        if len(sent) == 1:
            leave_note(hub.state_dir, ticket_id, "Salpicaduras más redondas.", by="Juego-agente1")
        return await original_review(ticket_id, *a, **k)
    monkeypatch.setattr(scheduler, "_run_agent", run_spy)
    monkeypatch.setattr(scheduler, "_one_review", review_spy)
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert len(sent) == 2 and "Salpicaduras más redondas." in sent[1]
    assert len(final.verdicts) == 2                         # the answer to the note was reviewed again
    reports = sorted(p.name for p in (hub.state_dir / "deliveries").glob("T-001-*.md"))
    assert reports == ["T-001-auditor-r0-2.md", "T-001-auditor-r0.md", "T-001-autor-r0-2.md", "T-001-autor-r0.md"]


async def test_the_ticket_lends_its_locks_while_it_is_reviewed(repo, monkeypatch):
    from orq.core import locks

    monkeypatch.setenv("FAKE_VERDICT", verdict("APPROVE"))
    hub, scheduler = hub_for(repo, {"autor": "author", "auditor": "verdict"})
    hub.mailbox.create(implement_ticket(locks=["unity"]))
    seen: list[bool] = []
    original = scheduler._one_review

    async def spy(*a, **k):
        seen.append(locks.can_take("unity", "otra sesión")[0])
        return await original(*a, **k)
    monkeypatch.setattr(scheduler, "_one_review", spy)
    monkeypatch.setattr("orq.core.locks._outside_holder", lambda name: None)    # no real Unity in a test
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert seen == [True]                                   # free while the reviewer reads
    assert locks.can_take("unity", "otra sesión")[0]        # and given back at the end


async def test_an_interface_opened_meanwhile_leaves_the_tickets_of_orq_run_alone(repo):
    import json as _json
    import subprocess as _sp

    hub, scheduler = hub_for(repo, {"autor": "author"})
    hub.mailbox.create(implement_ticket(reviews=[], max_rounds=0))
    hub.mailbox.create(implement_ticket(id="T-002", reviews=[], max_rounds=0))
    hub.mailbox.transition("T-001", M.AUTHORING, "lo trabaja otro orq")
    other = _sp.Popen([sys.executable, "-c", "import time; time.sleep(30)"])      # the `orq run` process
    try:
        claims = hub.state_dir / "claims"
        claims.mkdir(parents=True, exist_ok=True)
        (claims / f"{other.pid}.json").write_text(_json.dumps({"pid": other.pid, "ids": ["T-001", "T-002"]}), encoding="utf-8")
        assert scheduler.reconcile() == []                          # T-001 is not marked interrupted
        scheduler.tick()
        assert not scheduler.active                                 # and T-002 is not launched twice
        assert hub.mailbox.get("T-001").state == M.AUTHORING
    finally:
        other.kill()
        other.wait()
    assert scheduler.reconcile() == ["T-001"]                       # once that process is gone, it is
    assert not (hub.state_dir / "claims" / f"{other.pid}.json").exists()


async def test_usage_limit_pauses_the_ticket_instead_of_failing_it(repo):
    hub, scheduler = hub_for(repo, {"autor": "quota"})
    hub.mailbox.create(implement_ticket(reviews=[]))
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.PAUSED_QUOTA and Path(final.worktree).exists()
    # The board now knows the window is spent, so the ticket stays paused...
    scheduler.tick()
    assert hub.mailbox.get("T-001").state == M.PAUSED_QUOTA
    # ...until the window resets.
    hub.quota.pools.clear()
    scheduler.tick()
    assert hub.mailbox.get("T-001").state == M.QUEUED


async def test_restart_marks_orphaned_tickets_as_interrupted(repo):
    hub, scheduler = hub_for(repo, {})
    t = implement_ticket()
    t.state = M.AUTHORING
    hub.mailbox.create(t)
    hub.mailbox.create(Ticket(id="T-002", kind="research", title="en cola", author=AgentReq(model="opus")))
    assert scheduler.reconcile() == ["T-001"]
    assert hub.mailbox.get("T-001").state == M.INTERRUPTED and hub.mailbox.get("T-002").state == M.QUEUED


async def test_tick_respects_the_cap_per_lab(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SLEEP", "3")
    hub, scheduler = hub_for(repo, {"*": "slow"})
    hub.profile.limits.max_agents_per_lab = 1
    for i in (1, 2):
        hub.mailbox.create(Ticket(id=f"T-00{i}", kind="research", title=f"r{i}", author=AgentReq(model="opus")))
    hub.mailbox.create(Ticket(id="T-003", kind="research", title="otro lab",
                              author=AgentReq(engine="agy", model="gemini-4-neon-high")))
    scheduler.tick()
    scheduler.tick()
    assert sorted(scheduler.active) == ["T-001", "T-003"]      # the second Anthropic ticket waits; Google is free
    await hub.stop_all()
    for task in list(scheduler.active.values()):
        task.cancel()


async def test_tick_respects_the_cap_the_session_chose_over_the_profile(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SLEEP", "3")
    hub, scheduler = hub_for(repo, {"*": "slow"})
    hub.profile.limits.max_agents_per_lab = 1
    hub.profile.save_session_limits(agents=2)          # from the phone: limits.set
    for i in (1, 2, 3):
        hub.mailbox.create(Ticket(id=f"T-00{i}", kind="research", title=f"r{i}", author=AgentReq(model="opus")))
    scheduler.tick()
    scheduler.tick()
    assert sorted(scheduler.active) == ["T-001", "T-002"]      # two, not the profile's one; the third waits
    assert "tope 2" in scheduler._told.get("T-003", "")
    await hub.stop_all()
    for task in list(scheduler.active.values()):
        task.cancel()


# -- maestro -------------------------------------------------------------

async def test_maestro_session_resumes_after_the_process_ends(repo):
    hub, _ = hub_for(repo, {"*": "ok"})
    maestro = MaestroSession(hub, MaestroSpec.parse("claude:opus@high"))
    await maestro.send("hola")
    await maestro.run.wait_turn()
    view = hub.fleet.agents[MAESTRO_ID]
    assert view.number == "M" and view.state == F.IDLE and view.conversation
    first = maestro.session_id
    assert first and hub.profile.load_session()["maestro"]["session_id"] == first
    await maestro.interrupt()
    await maestro.send("sigues ahí")
    assert maestro.run.spec.resume == first        # the new process continues the same conversation
    await maestro.run.wait_turn()
    await maestro.close()
    # A new orq process picks the conversation up again, and so does another model of the same CLI:
    # the conversation belongs to the project, not to the model.
    last = maestro.session_id          # (the scripted CLI makes up a new id per process; the real ones keep it)
    assert MaestroSession(hub, MaestroSpec.parse("claude:opus@high")).session_id == last
    assert MaestroSession(hub, MaestroSpec.parse("claude:fable@high")).session_id == last
    # Asking for a new one starts clean and leaves the old one where it was.
    fresh = MaestroSession(hub, MaestroSpec.parse("claude:opus@high"), resume=False)
    assert fresh.session_id is None and fresh.conversation.id == "C-002"
    assert hub.conversations.get("C-001").current.session_id == last


async def test_an_author_that_asks_for_a_permission_escalates_without_a_review(repo, monkeypatch):
    # a denied `npm` used to cost more rounds and reviews that could only end the same way
    monkeypatch.setenv("FAKE_VERDICT", verdict("REQUEST_CHANGES", GOOD_FINDING))
    hub, scheduler = hub_for(repo, {"autor": "blocked", "auditor": "verdict"})
    hub.mailbox.create(implement_ticket(max_rounds=2))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and final.round == 0
    assert "pide permiso: ejecutar `npm pack simple-icons`" in final.history[-1].note
    assert [r.role for r in final.runs] == ["autor"] and not final.verdicts
    assert M.GATE not in states(hub, "T-001")


async def test_a_rework_that_changes_nothing_is_not_reviewed_again(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", verdict("REQUEST_CHANGES", GOOD_FINDING))
    hub, scheduler = hub_for(repo, {"autor": "once", "auditor": "verdict"})
    hub.mailbox.create(implement_ticket(max_rounds=2))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and final.round == 1
    assert "no cambió nada desde la revisión anterior" in final.history[-1].note
    assert [r.role for r in final.runs] == ["autor", "auditor", "autor"] and len(final.verdicts) == 1


async def test_a_research_that_asks_for_a_permission_hands_its_report_and_escalates(repo):
    hub, scheduler = hub_for(repo, {"*": "blocked"})
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar", author=AgentReq(model="opus", role="investigador")))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and "pide permiso" in final.history[-1].note
    assert "Lo demás está hecho." in Path(final.delivery).read_text(encoding="utf-8")


async def test_an_author_that_says_it_cannot_correct_it_escalates_on_one_line(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", verdict("REQUEST_CHANGES", GOOD_FINDING))
    hub, scheduler = hub_for(repo, {"autor": "stuck", "auditor": "verdict"})
    hub.mailbox.create(implement_ticket(max_rounds=2))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and final.round == 1
    assert final.history[-1].note == "el autor no pudo corregirlo: sigue faltando la red para bajar los iconos"
    assert [r.role for r in final.runs] == ["autor", "auditor", "autor"]
    assert states(hub, "T-001")[-2:] == [M.AUTHORING, M.ESCALATED]       # no gates, no second review


async def test_an_agy_researcher_gets_a_copy_of_a_report_outside_the_project(repo, tmp_path, monkeypatch):
    # agy cannot be handed the folder (it would work inside it): the file travels into its copy of the project
    report = tmp_path / "entregas" / "historial.md"
    report.parent.mkdir()
    report.write_text("evidencia\n", encoding="utf-8")
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_LS", "1")
    hub, scheduler = hub_for(repo, {"*": "ok"})
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="auditar", context_files=[str(report)],
                              author=AgentReq(engine="agy", model="gemini-4-neon", role="auditor del arnés")))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.DONE
    seen = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert ".orq/contexto/historial.md" in seen["text"] and ".orq/contexto/historial.md" in seen["files"]
    assert str(report) not in seen["text"]
    assert ".orq/ARCHIVOS.txt" in seen["files"] and "src/calc.py" in seen["files"]       # it cannot list folders


async def test_reviews_that_do_not_lower_the_findings_stop_before_another_round(repo, monkeypatch):
    """Each round found a handful of new things and the count never went down; orq kept paying rounds."""
    monkeypatch.setenv("FAKE_VERDICT", verdict("REQUEST_CHANGES", GOOD_FINDING))
    hub, scheduler = hub_for(repo, {"autor": "author", "auditor": "verdict"})
    hub.mailbox.create(implement_ticket(max_rounds=5))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and final.round == 2, final.history[-1].note
    assert "no converge: 1 → 1 → 1" in final.history[-1].note
    assert states(hub, "T-001").count(M.REWORK) == 2


def test_stalling_means_two_rounds_without_fewer_blocking_findings():
    from orq.core.review import stalled

    assert not stalled([3, 3])                  # too soon to tell
    assert stalled([3, 3, 4]) and stalled([2, 2, 2])
    assert not stalled([5, 3, 4]) and not stalled([3, 4, 2]) and not stalled([0, 0, 0])


async def test_a_ticket_that_spent_its_budget_waits_for_the_person(repo, monkeypatch, capsys):
    from orq import cli

    monkeypatch.setenv("FAKE_VERDICT", verdict("REQUEST_CHANGES", GOOD_FINDING))
    hub, scheduler = hub_for(repo, {"autor": "author", "auditor": "verdict"})
    # the fake CLI reports 0.01 $ a turn: a budget of 0.005 $ is spent after the first run
    hub.mailbox.create(implement_ticket(max_rounds=5, budget_usd=0.005))
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.ESCALATED and "presupuesto agotado" in final.history[-1].note, final.history[-1].note
    assert cli.main(["ticket", "budget", "T-001", "--usd", "5", "-C", str(repo)]) == 0
    assert hub.mailbox.get("T-001").budget_usd == 5 and "orq ticket requeue T-001" in capsys.readouterr().out


async def test_a_ticket_may_skip_a_default_gate_and_cancelling_says_the_branch_stays(repo, tmp_path, capsys):
    """A validator writes tests before the code, so it fails to compile on purpose."""
    import sys as _sys

    from conftest import git

    from orq import cli

    fail = tmp_path / "falla.py"
    fail.write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
    (repo / "orq.toml").write_text(f"[gates.compila]\ncmd = '\"{Path(_sys.executable).as_posix()}\" \"{fail.as_posix()}\"'\n"
                                   "default = true\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    hub, scheduler = hub_for(repo, {"autor": "author", "auditor": "ok"})
    hub.mailbox.create(implement_ticket(id="T-001", reviews=[], max_rounds=0))
    hub.mailbox.create(implement_ticket(id="T-002", reviews=[], max_rounds=0, skip_gates=["compila"]))
    assert (await scheduler.run_ticket("T-001")).state == M.ESCALATED
    assert (await scheduler.run_ticket("T-002")).state == M.AWAITING_HUMAN
    assert cli.main(["ticket", "cancel", "T-002", "-C", str(repo)]) == 0
    assert "se conservan" in capsys.readouterr().out


async def test_a_branch_left_behind_is_put_on_top_of_main_or_stops_with_what_clashes(repo):
    """A ticket started from a main that then moved; its reviewer approved a diff that no longer applied."""
    from conftest import git

    hub, scheduler = hub_for(repo, {"autor": "author"})
    hub.mailbox.create(implement_ticket(reviews=[], max_rounds=0))
    first = await scheduler.run_ticket("T-001")
    worktree, base = Path(first.worktree), first.base
    # main moves on, without touching what the ticket touched: the branch goes on top, cleanly
    (repo / "otro.txt").write_text("de main\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "otro cambio en main")
    tip = git(repo, "rev-parse", "HEAD")
    clash, moved = await scheduler._catch_up(first, worktree, base)
    assert clash == "" and moved == tip and hub.mailbox.get("T-001").base == tip
    assert git(worktree, "merge-base", "--is-ancestor", tip, "HEAD") == ""
    assert (worktree / "otro.txt").is_file() and (worktree / "nuevo_1.txt").is_file()
    # main changes the very file the ticket wrote: nothing is touched, and the clash is named
    (repo / "nuevo_1.txt").write_text("otra cosa\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "choca")
    head = git(worktree, "rev-parse", "HEAD")
    clash, moved = await scheduler._catch_up(hub.mailbox.get("T-001"), worktree, tip)
    assert "nuevo_1.txt" in clash and moved is None
    assert git(worktree, "rev-parse", "HEAD") == head and git(worktree, "status", "--porcelain") == ""


@pytest.mark.parametrize("how", ["merge", "rebase"])
async def test_a_branch_its_author_put_on_top_of_main_by_hand_is_checked_against_main(repo, how):
    """The author merged or rebased main by hand: what main brought (other tickets' files, outside this ticket's
    --allow) was counted as the ticket's own and the author was told to undo it."""
    from conftest import git

    hub, scheduler = hub_for(repo, {"autor": "author"})
    hub.mailbox.create(implement_ticket(reviews=[], max_rounds=0, scope=Scope(allowed_write_globs=["nuevo_*"])))
    first = await scheduler.run_ticket("T-001")
    assert first.state == M.AWAITING_HUMAN, first.history[-1].note
    worktree, base = Path(first.worktree), first.base
    (repo / "otro").mkdir()
    (repo / "otro" / "de_otro_ticket.txt").write_text("de main\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "otro ticket integrado")
    tip = git(repo, "rev-parse", "HEAD")
    if how == "merge":
        git(worktree, "merge", "-q", "--no-edit", tip)
    else:
        git(worktree, "rebase", "-q", tip)
    reason, details = await scheduler._gates(hub.mailbox.get("T-001"), worktree, base)
    assert reason is None, (reason, details)
    assert hub.mailbox.get("T-001").base == tip


async def test_a_closed_ticket_leaves_its_card_for_orq_to_learn_from(repo, monkeypatch):
    from orq.core import retro

    monkeypatch.setenv("FAKE_VERDICT", verdict("REQUEST_CHANGES", GOOD_FINDING))
    hub, scheduler = hub_for(repo, {"autor": "author", "auditor": "verdict"})
    hub.mailbox.create(implement_ticket(max_rounds=1))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and retro.cards(hub.state_dir) == []        # open: no card yet
    hub.mailbox.transition("T-001", M.CANCELLED, "no sigue")
    [card] = retro.cards(hub.state_dir)
    assert card["ticket"] == "T-001" and card["state"] == M.CANCELLED and card["rounds"] == 1
    assert card["blocking_by_round"] == [1, 1] and card["findings"] == {"blocker": 2}
    assert card["by_role"]["autor"]["runs"] == 2 and card["cost_usd"] > 0 and card["escalations"]
    hub.mailbox.save(hub.mailbox.get("T-001"))
    assert len(retro.cards(hub.state_dir)) == 1                                   # once per close


async def test_a_validators_tests_reach_its_implement_ticket_by_themselves(repo, monkeypatch):
    """A validator writes tests against the specification before the code exists; the author
    of the implementation had to cherry-pick them by hand, and the compile gate failed the validator."""
    from conftest import git

    hub, scheduler = hub_for(repo, {"autor": "author", "validador": "author"})
    monkeypatch.setenv("FAKE_AUTHOR_DIR", "pruebas")
    hub.mailbox.create(Ticket(id="T-010", kind="validator", title="pruebas de la división", validates="T-011",
                              author=AgentReq(model="opus", role="validador"), max_rounds=0))
    validator = await scheduler.run_ticket("T-010")
    assert validator.state == M.AWAITING_HUMAN, validator.history[-1].note
    monkeypatch.setenv("FAKE_AUTHOR_DIR", "codigo")
    hub.mailbox.create(implement_ticket(id="T-011", reviews=[], max_rounds=0))
    final = await scheduler.run_ticket("T-011")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert final.brought == ["T-010"] and hub.mailbox.get("T-010").state == M.DONE
    worktree = Path(final.worktree)
    assert (worktree / "pruebas" / "nuevo_1.txt").is_file() and (worktree / "codigo" / "nuevo_1.txt").is_file()
