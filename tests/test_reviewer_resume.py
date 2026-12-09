"""Reviewer follow-up and session resume from round 1 onward (T-027)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from conftest import fake_argv, git
from orq.config import load_profile
from orq.core import context, events as E, models as M, presupuesto, review as rev_mod
from orq.core.hub import Hub
from orq.core.models import AgentReq, ReviewReq, RunRecord, Ticket
from orq.core.scheduler import Scheduler

BLOCKER_FINDING = {
    "file": "src/calc.py",
    "line": 6,
    "quote": "return a / b",
    "severity": "blocker",
    "problem": "divide entre cero sin controlar",
    "fix": "validar b != 0",
}
MINOR_FINDING = {
    "file": "src/calc.py",
    "line": 2,
    "quote": "return a + b",
    "severity": "minor",
    "problem": "nombre poco descriptivo en suma",
}


def verdict_json(kind: str, *findings: dict, summary: str = "resumen") -> str:
    return json.dumps({"verdict": kind, "summary": summary, "findings": list(findings)}, ensure_ascii=False)


def read_log(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


async def test_round_1_reviewer_gets_prior_findings_resolved_state_changes_patch_and_resumes_same_session(
    repo, tmp_path, monkeypatch
):
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_LS", "1")

    hub = Hub(load_profile(repo))
    specs: list = []
    reviewer_calls = 0
    author_calls = 0
    base_factory = fake_argv({"autor": "author", "auditor": "verdict"})

    def factory(spec):
        nonlocal reviewer_calls, author_calls
        specs.append(spec)
        if spec.role == "auditor":
            reviewer_calls += 1
            monkeypatch.setenv("FAKE_SESSION", "rev-claude-001")
            if reviewer_calls == 1:
                monkeypatch.setenv("FAKE_VERDICT", verdict_json("REQUEST_CHANGES", BLOCKER_FINDING, MINOR_FINDING))
            else:
                monkeypatch.setenv("FAKE_VERDICT", verdict_json("APPROVE"))
        else:
            author_calls += 1
            if author_calls == 2:
                # Resolve finding #2 (minor) between round 0 and round 1, before round 1 review builds its brief.
                t = hub.mailbox.get("T-001")
                rev_mod.resolve(
                    t.verdicts,
                    2,
                    "revisado por el Maestro: el nombre viene de la especificación",
                    by="maestro",
                    round_no=0,
                    may_block=False,
                )
                hub.mailbox.save(t)
            monkeypatch.delenv("FAKE_SESSION", raising=False)
        return base_factory(spec)

    hub.argv_factory = factory
    scheduler = Scheduler(hub)
    hub.mailbox.create(
        Ticket(
            id="T-001",
            kind="implement",
            title="validar división",
            brief="Añade validación de divisor cero en calc.py.",
            acceptance_criteria=["divide comprueba b == 0"],
            author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
            reviews=[ReviewReq(engine="claude", model="opus", effort="high", role="auditor")],
            max_rounds=2,
        )
    )

    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert final.round == 1

    rev_specs = [s for s in specs if s.role == "auditor"]
    assert len(rev_specs) == 2
    assert rev_specs[0].resume is None
    assert rev_specs[1].resume == "rev-claude-001"
    # Same snapshot working folder across rounds so Claude finds its session by cwd.
    assert rev_specs[0].cwd == rev_specs[1].cwd
    assert rev_specs[1].cwd == hub.state_dir / "snapshots" / "T-001-auditor"

    entries = read_log(log)
    rev_entries = [e for e in entries if e["engine"] == "claude"]
    assert len(rev_entries) == 2

    # Round 0: unchanged (full brief, no CAMBIOS.patch, no follow-up section)
    r0_msg = rev_entries[0]["text"]
    assert "# Revisión independiente T-001" in r0_msg
    assert "Tus hallazgos anteriores" not in r0_msg
    assert "CAMBIOS.patch" not in r0_msg
    assert rev_entries[0]["changes_patch"] is None
    assert "nuevo_1.txt" in (rev_entries[0]["patch"] or "")

    # Round 1: short follow-up message (does not repeat initial brief), findings with resolved state, CAMBIOS.patch
    r1_msg = rev_entries[1]["text"]
    assert "# Revisión independiente" not in r1_msg
    assert "## Indicaciones del encargo" not in r1_msg
    assert "## Criterios de aceptación" not in r1_msg
    assert "## Lee antes de empezar" not in r1_msg
    # Author report stays blind
    assert "hecho en la ronda" not in r1_msg
    # Finding 1 (open blocker) and finding 2 (resolved minor with reason)
    assert "1. [blocker] src/calc.py:6: divide entre cero sin controlar" in r1_msg
    assert "2. [minor] src/calc.py:2: nombre poco descriptivo en suma" in r1_msg
    assert "resuelto/descartado por maestro: revisado por el Maestro: el nombre viene de la especificación" in r1_msg
    # Ordered instructions: 1 -> 2 -> 3
    p1 = r1_msg.index("1. Verifica cada hallazgo anterior")
    p2 = r1_msg.index("2. Revisa `.orq/CAMBIOS.patch`")
    p3 = r1_msg.index("3. Fuera de esos cambios, informa solo de lo `blocker` o `major`")
    assert p1 < p2 < p3

    # .orq/DIFF.patch has both commits; .orq/CAMBIOS.patch has only round 1's new commit
    assert "nuevo_1.txt" in (rev_entries[1]["patch"] or "")
    assert "nuevo_2.txt" in (rev_entries[1]["patch"] or "")
    assert "nuevo_2.txt" in (rev_entries[1]["changes_patch"] or "")
    assert "nuevo_1.txt" not in (rev_entries[1]["changes_patch"] or "")
    assert ".orq/CAMBIOS.patch" in rev_entries[1]["files"]
    assert ".orq/DIFF.patch" in rev_entries[1]["files"]


async def test_cambios_patch_excludes_reports_dir_and_review_exclude(repo, tmp_path, monkeypatch):
    (repo / "orq.toml").write_text(
        '[project]\nreports_dir = "informes"\n\n[review]\nexclude = ["**/*.anim"]\n',
        encoding="utf-8",
    )
    git(repo, "add", "orq.toml")
    git(repo, "commit", "-q", "-m", "perfil")
    base = git(repo, "rev-parse", "HEAD")

    # Round 0 commit
    (repo / "src" / "r0.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "ronda 0")
    c0 = git(repo, "rev-parse", "HEAD")

    # Round 1 commit adds code, an author report, and an excluded .anim file
    (repo / "src" / "r1.py").write_text("y = 2\n", encoding="utf-8")
    (repo / "informes").mkdir()
    (repo / "informes" / "autor.md").write_text("SECRETO_DEL_AUTOR\n", encoding="utf-8")
    (repo / "art").mkdir()
    (repo / "art" / "walk.anim").write_text("YAML_GIGANTE\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "ronda 1")
    c1 = git(repo, "rev-parse", "HEAD")

    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_LS", "1")
    monkeypatch.setenv("FAKE_VERDICT", verdict_json("APPROVE"))

    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "verdict"})
    scheduler = Scheduler(hub)
    review = ReviewReq(engine="claude", model="opus", effort="high", role="auditor")
    hub.mailbox.create(
        Ticket(
            id="T-002",
            kind="implement",
            title="exclusiones",
            state=M.GATE,
            round=1,
            base=base,
            author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
            reviews=[review],
            verdicts=[
                {
                    "reviewer": review.label(),
                    "mode": "blind_audit",
                    "round": 0,
                    "commit": c0,
                    "verdict": "REQUEST_CHANGES",
                    "items": [{"n": 1, "severity": "major", "file": "src/r0.py", "line": 1, "problem": "p"}],
                }
            ],
        )
    )

    verdict, _, _ = await scheduler._one_review("T-002", review, c1, base, diff=True)
    assert verdict is not None and verdict["verdict"] == "APPROVE"
    [entry] = read_log(log)
    assert "informes/autor.md" not in entry["files"]
    assert "art/walk.anim" in entry["files"]
    assert "src/r1.py" in entry["changes_patch"]
    assert "src/r0.py" not in entry["changes_patch"]
    assert "SECRETO_DEL_AUTOR" not in entry["changes_patch"]
    assert "YAML_GIGANTE" not in entry["changes_patch"]
    assert "SECRETO_DEL_AUTOR" not in entry["patch"]
    assert "YAML_GIGANTE" not in entry["patch"]


async def test_resumed_reviewer_cost_and_tokens_are_not_double_counted(repo, monkeypatch):
    # 1. Claude reviewer: cumulative total_cost_usd 2.00 -> 2.45 must record 2.00 and 0.45 (not 4.45)
    hub = Hub(load_profile(repo))
    rev_specs: list = []
    rev_n = 0
    base_factory = fake_argv({"autor": "author", "auditor": "verdict"})

    def claude_factory(spec):
        nonlocal rev_n
        if spec.role == "auditor":
            rev_specs.append(spec)
            rev_n += 1
            monkeypatch.setenv("FAKE_SESSION", "rev-claude-cost")
            if rev_n == 1:
                monkeypatch.setenv("FAKE_COST_USD", "2.00")
                monkeypatch.setenv("FAKE_VERDICT", verdict_json("REQUEST_CHANGES", BLOCKER_FINDING))
            else:
                monkeypatch.setenv("FAKE_COST_USD", "2.45")
                monkeypatch.setenv("FAKE_VERDICT", verdict_json("APPROVE"))
        else:
            monkeypatch.delenv("FAKE_SESSION", raising=False)
            monkeypatch.delenv("FAKE_COST_USD", raising=False)
        return base_factory(spec)

    hub.argv_factory = claude_factory
    scheduler = Scheduler(hub)
    hub.mailbox.create(
        Ticket(
            id="T-003",
            kind="implement",
            title="coste claude",
            author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
            reviews=[ReviewReq(engine="claude", model="opus", effort="high", role="auditor")],
            max_rounds=2,
        )
    )
    final = await scheduler.run_ticket("T-003")
    await hub.stop_all()
    assert final.state == M.AWAITING_HUMAN
    assert len(rev_specs) == 2
    assert rev_specs[0].cost_before == 0.0
    assert rev_specs[1].resume == "rev-claude-cost" and rev_specs[1].cost_before == 2.0
    rev_runs = [r for r in final.runs if r.role == "auditor"]
    assert [round(r.cost_usd, 2) for r in rev_runs] == [2.0, 0.45]
    assert [round(r.cost_total_usd, 2) for r in rev_runs] == [2.0, 2.45]
    assert round(presupuesto.spent(final)[0], 2) == 2.45
    assert round(hub.usage.spent(), 2) == 2.45

    # 2. Agy reviewer: cumulative token totals must record only deltas on resume
    hub2 = Hub(load_profile(repo))
    agy_specs: list = []
    agy_n = 0
    base_factory2 = fake_argv({"autor": "author", "auditor": "verdict"})

    def agy_factory(spec):
        nonlocal agy_n
        if spec.role == "auditor":
            agy_specs.append(spec)
            agy_n += 1
            monkeypatch.setenv("FAKE_SESSION", "rev-agy-tok")
            if agy_n == 1:
                monkeypatch.setenv("FAKE_INPUT_TOKENS", "1000")
                monkeypatch.setenv("FAKE_OUTPUT_TOKENS", "200")
                monkeypatch.setenv("FAKE_CACHE_TOKENS", "5000")
                monkeypatch.setenv("FAKE_THINKING_TOKENS", "300")
                monkeypatch.setenv("FAKE_VERDICT", verdict_json("REQUEST_CHANGES", BLOCKER_FINDING))
            else:
                monkeypatch.setenv("FAKE_INPUT_TOKENS", "1350")
                monkeypatch.setenv("FAKE_OUTPUT_TOKENS", "260")
                monkeypatch.setenv("FAKE_CACHE_TOKENS", "6200")
                monkeypatch.setenv("FAKE_THINKING_TOKENS", "380")
                monkeypatch.setenv("FAKE_VERDICT", verdict_json("APPROVE"))
        else:
            for k in ("FAKE_SESSION", "FAKE_INPUT_TOKENS", "FAKE_OUTPUT_TOKENS", "FAKE_CACHE_TOKENS", "FAKE_THINKING_TOKENS"):
                monkeypatch.delenv(k, raising=False)
        return base_factory2(spec)

    hub2.argv_factory = agy_factory
    scheduler2 = Scheduler(hub2)
    hub2.mailbox.create(
        Ticket(
            id="T-004",
            kind="implement",
            title="tokens agy",
            author=AgentReq(engine="claude", model="opus", effort="high", role="autor"),
            reviews=[ReviewReq(engine="agy", model="gemini-4-neon", effort="high", role="auditor")],
            max_rounds=2,
        )
    )
    final2 = await scheduler2.run_ticket("T-004")
    await hub2.stop_all()
    assert final2.state == M.AWAITING_HUMAN
    assert agy_specs[1].resume == "rev-agy-tok"
    assert agy_specs[1].tokens_before == (1000, 200, 5000, 300)
    agy_runs = [r for r in final2.runs if r.role == "auditor"]
    assert (agy_runs[0].tokens_in, agy_runs[0].tokens_out, agy_runs[0].cache_read_tokens, agy_runs[0].thinking_tokens) == (
        1000,
        200,
        5000,
        300,
    )
    assert (agy_runs[1].tokens_in, agy_runs[1].tokens_out, agy_runs[1].cache_read_tokens, agy_runs[1].thinking_tokens) == (
        350,
        60,
        1200,
        80,
    )
    assert (agy_runs[1].tokens_total_in, agy_runs[1].tokens_total_out, agy_runs[1].tokens_total_cache, agy_runs[1].tokens_total_thinking) == (
        1350,
        260,
        6200,
        380,
    )


async def test_codex_reviewer_resumes_in_round_1(repo, tmp_path, monkeypatch):
    log = tmp_path / "codex.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_LS", "1")
    hub = Hub(load_profile(repo))
    specs: list = []
    calls = 0
    base_factory = fake_argv({"autor": "author", "auditor": "verdict"})

    def factory(spec):
        nonlocal calls
        specs.append(spec)
        if spec.role == "auditor":
            calls += 1
            monkeypatch.setenv("FAKE_SESSION", "codex-thread-1")
            monkeypatch.setenv(
                "FAKE_VERDICT",
                verdict_json("REQUEST_CHANGES", BLOCKER_FINDING) if calls == 1 else verdict_json("APPROVE"),
            )
        else:
            monkeypatch.delenv("FAKE_SESSION", raising=False)
        return base_factory(spec)

    hub.argv_factory = factory
    scheduler = Scheduler(hub)
    hub.mailbox.create(
        Ticket(
            id="T-005",
            kind="implement",
            title="revisor codex",
            author=AgentReq(engine="claude", model="opus", effort="high", role="autor"),
            reviews=[ReviewReq(engine="codex", model="codex", effort="high", role="auditor")],
            max_rounds=2,
        )
    )
    final = await scheduler.run_ticket("T-005")
    assert final.state == M.AWAITING_HUMAN
    rev_specs = [s for s in specs if s.role == "auditor"]
    assert [s.resume for s in rev_specs] == [None, "codex-thread-1"]
    codex_msgs = [e for e in read_log(log) if e["engine"] == "codex"]
    assert len(codex_msgs) == 2
    assert "# Revisión independiente" in codex_msgs[0]["text"]
    assert "# Revisión independiente" not in codex_msgs[1]["text"]
    assert "divide entre cero sin controlar" in codex_msgs[1]["text"]
    assert "nuevo_2.txt" in (codex_msgs[1]["changes_patch"] or "")


async def test_failed_resume_retries_once_from_scratch_with_full_brief_plus_followup(repo, tmp_path, monkeypatch):
    # Subcase A: resumed CLI dies (missing session) -> retried once from scratch and ticket succeeds
    log = tmp_path / "retry_die.jsonl"
    die = tmp_path / "die_once"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_LS", "1")
    monkeypatch.setenv("FAKE_DIE_FILE", str(die))

    hub = Hub(load_profile(repo))
    notes: list[str] = []
    hub.subscribe(lambda ev: notes.append(ev.summary) if ev.kind == E.STATUS and ev.data.get("orq") else None)
    rev_specs: list = []
    calls = 0
    base_factory = fake_argv({"autor": "author", "auditor": "verdict"})

    def factory_die(spec):
        nonlocal calls
        if spec.role == "auditor":
            rev_specs.append(spec)
            calls += 1
            if calls == 1:
                monkeypatch.setenv("FAKE_SESSION", "rev-lost")
                monkeypatch.setenv("FAKE_VERDICT", verdict_json("REQUEST_CHANGES", BLOCKER_FINDING))
            elif calls == 2:
                # Resumed call dies immediately (fake_cli deletes `die` and exits 1)
                die.write_text("boom", encoding="utf-8")
                monkeypatch.setenv("FAKE_VERDICT", verdict_json("APPROVE"))
            else:
                monkeypatch.setenv("FAKE_SESSION", "rev-fresh")
                monkeypatch.setenv("FAKE_VERDICT", verdict_json("APPROVE"))
        else:
            monkeypatch.delenv("FAKE_SESSION", raising=False)
        return base_factory(spec)

    hub.argv_factory = factory_die
    scheduler = Scheduler(hub)
    hub.mailbox.create(
        Ticket(
            id="T-006",
            kind="implement",
            title="reintento tras fallo de sesión",
            author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
            reviews=[ReviewReq(engine="claude", model="opus", effort="high", role="auditor")],
            max_rounds=2,
        )
    )
    final = await scheduler.run_ticket("T-006")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert [s.resume for s in rev_specs] == [None, "rev-lost", None]
    assert any("no se pudo retomar la sesión de auditor" in n for n in notes)
    rev_msgs = [e for e in read_log(log) if e["engine"] == "claude"]
    # Only calls 1 and 3 reached stdin (call 2 died on startup before reading stdin)
    assert len(rev_msgs) == 2
    fallback_msg = rev_msgs[1]["text"]
    assert "# Revisión independiente T-006" in fallback_msg
    assert "1. [blocker] src/calc.py:6: divide entre cero sin controlar" in fallback_msg
    assert "2. Revisa `.orq/CAMBIOS.patch`" in fallback_msg
    assert "nuevo_2.txt" in (rev_msgs[1]["changes_patch"] or "")

    # Subcase B: resumed CLI returns ok=True but without valid verdict JSON -> retried once from scratch
    log2 = tmp_path / "retry_bad_verdict.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log2))
    monkeypatch.delenv("FAKE_DIE_FILE", raising=False)
    hub2 = Hub(load_profile(repo))
    rev_specs2: list = []
    calls2 = 0
    ok_factory = fake_argv({"autor": "author", "auditor": "ok"})
    verdict_factory = fake_argv({"autor": "author", "auditor": "verdict"})

    def factory_noverdict(spec):
        nonlocal calls2
        if spec.role == "auditor":
            rev_specs2.append(spec)
            calls2 += 1
            if calls2 == 1:
                monkeypatch.setenv("FAKE_SESSION", "rev-nov")
                monkeypatch.setenv("FAKE_VERDICT", verdict_json("REQUEST_CHANGES", BLOCKER_FINDING))
                return verdict_factory(spec)
            if calls2 == 2:
                return ok_factory(spec)  # returns "respuesta 1" (not a verdict)
            monkeypatch.setenv("FAKE_SESSION", "rev-nov-fresh")
            monkeypatch.setenv("FAKE_VERDICT", verdict_json("APPROVE"))
            return verdict_factory(spec)
        monkeypatch.delenv("FAKE_SESSION", raising=False)
        return verdict_factory(spec)

    hub2.argv_factory = factory_noverdict
    scheduler2 = Scheduler(hub2)
    hub2.mailbox.create(
        Ticket(
            id="T-007",
            kind="implement",
            title="reintento sin veredicto",
            author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
            reviews=[ReviewReq(engine="claude", model="opus", effort="high", role="auditor")],
            max_rounds=2,
        )
    )
    final2 = await scheduler2.run_ticket("T-007")
    assert final2.state == M.AWAITING_HUMAN
    assert [s.resume for s in rev_specs2] == [None, "rev-nov", None]
    rev_msgs2 = [e for e in read_log(log2) if e["engine"] == "claude"]
    assert len(rev_msgs2) == 3
    assert "# Revisión independiente" not in rev_msgs2[1]["text"]  # resumed short message
    assert "# Revisión independiente T-007" in rev_msgs2[2]["text"]  # full brief + follow-up on retry
    assert "divide entre cero sin controlar" in rev_msgs2[2]["text"]

    # Subcase C: if both resumed attempt AND fresh retry fail, ticket fails after exactly 1 retry
    hub3 = Hub(load_profile(repo))
    rev_specs3: list = []
    calls3 = 0
    fail_factory = fake_argv({"autor": "author", "auditor": "fail"})

    def factory_both_fail(spec):
        nonlocal calls3
        if spec.role == "auditor":
            rev_specs3.append(spec)
            calls3 += 1
            if calls3 == 1:
                monkeypatch.setenv("FAKE_SESSION", "rev-both-fail")
                monkeypatch.setenv("FAKE_VERDICT", verdict_json("REQUEST_CHANGES", BLOCKER_FINDING))
                return verdict_factory(spec)
            return fail_factory(spec)
        monkeypatch.delenv("FAKE_SESSION", raising=False)
        return verdict_factory(spec)

    hub3.argv_factory = factory_both_fail
    scheduler3 = Scheduler(hub3)
    hub3.mailbox.create(
        Ticket(
            id="T-008",
            kind="implement",
            title="falla también el reintento",
            author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
            reviews=[ReviewReq(engine="claude", model="opus", effort="high", role="auditor")],
            max_rounds=2,
        )
    )
    final3 = await scheduler3.run_ticket("T-008")
    assert final3.state == M.FAILED
    assert [s.resume for s in rev_specs3] == [None, "rev-both-fail", None]


async def test_non_resumable_engine_and_ineligible_sessions_start_fresh_with_full_brief_plus_followup(
    repo, tmp_path, monkeypatch
):
    # A. Local ollama reviewer does not resume, so round 1 starts fresh with full brief + follow-up section
    log = tmp_path / "ollama.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_LS", "1")
    hub = Hub(load_profile(repo))
    rev_specs: list = []
    calls = 0
    base_factory = fake_argv({"autor": "author", "auditor": "verdict"})

    def factory_ollama(spec):
        nonlocal calls
        if spec.role == "auditor":
            rev_specs.append(spec)
            calls += 1
            monkeypatch.setenv("FAKE_SESSION", f"ol-{calls}")
            monkeypatch.setenv(
                "FAKE_VERDICT",
                verdict_json("REQUEST_CHANGES", BLOCKER_FINDING) if calls == 1 else verdict_json("APPROVE"),
            )
        else:
            monkeypatch.delenv("FAKE_SESSION", raising=False)
        return base_factory(spec)

    hub.argv_factory = factory_ollama
    scheduler = Scheduler(hub)
    hub.mailbox.create(
        Ticket(
            id="T-009",
            kind="implement",
            title="revisor ollama",
            author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
            reviews=[ReviewReq(engine="ollama", model="qwen3.8:27b", effort="medium", role="auditor")],
            max_rounds=2,
        )
    )
    final = await scheduler.run_ticket("T-009")
    assert final.state == M.AWAITING_HUMAN
    assert [s.resume for s in rev_specs] == [None, None]
    ol_msgs = [e for e in read_log(log) if e["engine"] == "claude"]  # ollama speaks claude dialect in fake_argv
    assert len(ol_msgs) == 2
    assert "# Revisión independiente T-009" in ol_msgs[1]["text"]
    assert "1. [blocker] src/calc.py:6: divide entre cero sin controlar" in ol_msgs[1]["text"]
    assert "nuevo_2.txt" in (ol_msgs[1]["changes_patch"] or "")

    # B. Session from before reassignment, failed run, or mismatched effort is NOT resumed
    review = ReviewReq(engine="claude", model="opus", effort="high", role="auditor")
    now = time.time()
    t_reassigned = Ticket(
        id="T-010",
        kind="implement",
        title="x",
        round=1,
        reassigned={"at": now},
        runs=[
            RunRecord(
                agent_id="r0",
                role="auditor",
                engine="claude",
                model="opus",
                effort="high",
                session_id="s-old",
                started=now - 50,
                ok=True,
            )
        ],
    )
    assert scheduler._last_review_session(t_reassigned, review) is None

    t_failed_and_wrong_effort = Ticket(
        id="T-011",
        kind="implement",
        title="x",
        round=1,
        runs=[
            RunRecord(
                agent_id="r1",
                role="auditor",
                engine="claude",
                model="opus",
                effort="medium",
                session_id="s-med",
                started=now,
                ok=True,
            ),
            RunRecord(
                agent_id="r2",
                role="auditor",
                engine="claude",
                model="opus",
                effort="high",
                session_id="s-fail",
                started=now + 1,
                ok=False,
            ),
        ],
    )
    assert scheduler._last_review_session(t_failed_and_wrong_effort, review) is None


async def test_round_0_shadow_new_reviewer_no_diff_and_rescued_attempt_stay_unchanged(
    repo, tmp_path, monkeypatch
):
    # 1. Shadow reviewer in round 1 (with sombra_rondas=0) gets neither CAMBIOS.patch, follow-up, nor resume
    log = tmp_path / "shadow.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_LS", "1")
    hub = Hub(load_profile(repo))
    hub.profile.evaluacion.sombra_rondas = 0
    seen_specs: list = []
    real_calls = 0
    base_factory = fake_argv({"autor": "author", "auditor": "verdict", "sombra": "verdict"})

    def shadow_factory(spec):
        nonlocal real_calls
        seen_specs.append(spec)
        if spec.role == "auditor":
            real_calls += 1
            monkeypatch.setenv("FAKE_SESSION", "real-sess")
            monkeypatch.setenv(
                "FAKE_VERDICT",
                verdict_json("REQUEST_CHANGES", BLOCKER_FINDING) if real_calls == 1 else verdict_json("APPROVE"),
            )
        elif spec.role == "sombra":
            monkeypatch.setenv("FAKE_SESSION", "shadow-sess")
            monkeypatch.setenv("FAKE_VERDICT", verdict_json("APPROVE"))
        else:
            monkeypatch.delenv("FAKE_SESSION", raising=False)
        return base_factory(spec)

    hub.argv_factory = shadow_factory
    scheduler = Scheduler(hub)
    hub.mailbox.create(
        Ticket(
            id="T-012",
            kind="implement",
            title="sombra sin retomar",
            author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
            reviews=[ReviewReq(engine="claude", model="opus", effort="high", role="auditor")],
            shadow={"bucket": 1, "of": "claude:opus@high", "reviewer": "claude:sonnet@high"},
            max_rounds=2,
        )
    )
    final = await scheduler.run_ticket("T-012")
    assert final.state == M.AWAITING_HUMAN
    real_specs = [s for s in seen_specs if s.role == "auditor"]
    shadow_specs = [s for s in seen_specs if s.role == "sombra"]
    assert [s.resume for s in real_specs] == [None, "real-sess"]
    assert [s.resume for s in shadow_specs] == [None, None]
    shadow_logs = [e for e in read_log(log) if e["session"] == "shadow-sess"]
    assert len(shadow_logs) == 2
    for entry in shadow_logs:
        assert "# Revisión independiente T-012" in entry["text"]
        assert "Tus hallazgos anteriores" not in entry["text"]
        assert entry["changes_patch"] is None

    # 2. New reviewer (different label, e.g. after `orq ticket reasignar --review`) gets no follow-up/CAMBIOS/resume
    base = git(repo, "rev-parse", "HEAD~1")
    head = git(repo, "rev-parse", "HEAD")
    log_new = tmp_path / "new_rev.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log_new))
    monkeypatch.setenv("FAKE_VERDICT", verdict_json("APPROVE"))
    hub2 = Hub(load_profile(repo))
    specs2: list = []

    def cap_factory(spec):
        specs2.append(spec)
        return fake_argv({"*": "verdict"})(spec)

    hub2.argv_factory = cap_factory
    scheduler2 = Scheduler(hub2)
    new_rev = ReviewReq(engine="codex", model="codex", effort="high", role="auditor")
    hub2.mailbox.create(
        Ticket(
            id="T-013",
            kind="implement",
            title="revisor nuevo",
            state=M.GATE,
            round=1,
            base=base,
            author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
            reviews=[new_rev],
            verdicts=[
                {
                    "reviewer": "claude:opus@high",
                    "mode": "blind_audit",
                    "round": 0,
                    "commit": base,
                    "verdict": "REQUEST_CHANGES",
                    "items": [{"n": 1, "severity": "blocker", "file": "src/calc.py", "line": 6, "problem": "p"}],
                }
            ],
            runs=[
                RunRecord(
                    agent_id="r0",
                    role="auditor",
                    engine="claude",
                    model="opus",
                    effort="high",
                    session_id="claude-s0",
                    ok=True,
                )
            ],
        )
    )
    verdict, _, _ = await scheduler2._one_review("T-013", new_rev, head, base, diff=True)
    assert verdict is not None and specs2[0].resume is None
    [entry_new] = read_log(log_new)
    assert "# Revisión independiente T-013" in entry_new["text"]
    assert "Tus hallazgos anteriores" not in entry_new["text"]
    assert entry_new["changes_patch"] is None

    # 3. Ticket without diff (`spec_review`) stays unchanged even at round 1 with prior verdict
    log_spec = tmp_path / "spec.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log_spec))
    specs3: list = []
    hub2.argv_factory = lambda spec: (specs3.append(spec), fake_argv({"*": "verdict"})(spec))[1]
    spec_rev = ReviewReq(engine="claude", model="opus", effort="high", role="revisor", mode="spec_review")
    hub2.mailbox.create(
        Ticket(
            id="T-014",
            kind="spec_review",
            title="sin diff",
            target="src/calc.py",
            state=M.PREPARING,
            round=1,
            reviews=[spec_rev],
            verdicts=[
                {
                    "reviewer": spec_rev.label(),
                    "mode": "spec_review",
                    "round": 0,
                    "commit": head,
                    "verdict": "REQUEST_CHANGES",
                    "items": [{"n": 1, "severity": "major", "file": "src/calc.py", "line": 1, "problem": "p"}],
                }
            ],
            runs=[
                RunRecord(
                    agent_id="r0",
                    role="revisor",
                    engine="claude",
                    model="opus",
                    effort="high",
                    session_id="spec-s0",
                    ok=True,
                )
            ],
        )
    )
    verdict, _, _ = await scheduler2._one_review("T-014", spec_rev, head, None, diff=False)
    assert verdict is not None and specs3[0].resume is None
    [entry_spec] = read_log(log_spec)
    assert "Tus hallazgos anteriores" not in entry_spec["text"]
    assert entry_spec["changes_patch"] is None

    # 4. Explored attempt verdicts (`attempt="explorado"`) are ignored in a rescued attempt
    rescued = Ticket(
        id="T-015",
        kind="implement",
        title="rescatado",
        round=1,
        explored={"from": "claude:opus@high", "to": "claude:sonnet@high", "rescued": {"at": 500.0}},
        verdicts=[
            {
                "reviewer": "agy:gemini-4-neon@high",
                "mode": "blind_audit",
                "round": 0,
                "attempt": "explorado",
                "commit": base,
                "verdict": "REQUEST_CHANGES",
                "items": [{"n": 1, "severity": "blocker", "file": "src/calc.py", "line": 6, "problem": "p"}],
            }
        ],
    )
    rev_g = ReviewReq(engine="agy", model="gemini-4-neon", effort="high", role="auditor")
    assert scheduler2._prev_review_verdict(rescued, rev_g) is None

    # 5. Exact byte-for-byte identity of review_brief when followup=""
    t0 = Ticket(id="T-016", kind="implement", title="r0", brief="algo")
    r0 = ReviewReq(engine="claude", model="opus", effort="high", role="auditor")
    assert context.review_brief(t0, r0, hub2.profile, stat="1 file", has_diff=True) == context.review_brief(
        t0, r0, hub2.profile, stat="1 file", has_diff=True, followup=""
    )


async def test_missing_previous_commit_omits_cambios_patch_and_informs_reviewer(repo, tmp_path, monkeypatch):
    base = git(repo, "rev-parse", "HEAD~1")
    head = git(repo, "rev-parse", "HEAD")
    log = tmp_path / "missing_commit.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_LS", "1")
    monkeypatch.setenv("FAKE_VERDICT", verdict_json("APPROVE"))

    hub = Hub(load_profile(repo))
    specs: list = []
    hub.argv_factory = lambda spec: (specs.append(spec), fake_argv({"*": "verdict"})(spec))[1]
    scheduler = Scheduler(hub)
    review = ReviewReq(engine="claude", model="opus", effort="high", role="auditor")
    hub.mailbox.create(
        Ticket(
            id="T-017",
            kind="implement",
            title="commit desaparecido tras rebase",
            state=M.GATE,
            round=1,
            base=base,
            author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
            reviews=[review],
            verdicts=[
                {
                    "reviewer": review.label(),
                    "mode": "blind_audit",
                    "round": 0,
                    "commit": "deadbeef" * 5,  # commit no longer exists
                    "verdict": "REQUEST_CHANGES",
                    "items": [
                        {
                            "n": 1,
                            "severity": "blocker",
                            "file": "src/calc.py",
                            "line": 6,
                            "problem": "divide entre cero sin controlar",
                        }
                    ],
                }
            ],
            runs=[
                RunRecord(
                    agent_id="r0",
                    role="auditor",
                    engine="claude",
                    model="opus",
                    effort="high",
                    session_id="rev-rebased",
                    ok=True,
                )
            ],
        )
    )

    verdict, _, _ = await scheduler._one_review("T-017", review, head, base, diff=True)
    assert verdict is not None and verdict["verdict"] == "APPROVE"
    assert specs[0].resume == "rev-rebased"
    [entry] = read_log(log)
    assert entry["changes_patch"] is None
    assert ".orq/CAMBIOS.patch" not in entry["files"]
    assert ".orq/DIFF.patch" in entry["files"]
    assert "ya no existe" in entry["text"]
    assert "se omitió `.orq/CAMBIOS.patch`" in entry["text"]
    assert ".orq/DIFF.patch" in entry["text"]
    assert "divide entre cero sin controlar" in entry["text"]
