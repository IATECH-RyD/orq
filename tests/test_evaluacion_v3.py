"""Method v3, phases 3.2-3.4: the shadow reviewer, the prior difficulty and the seeded exams; and the folders a
rescue leaves behind."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from conftest import fake_argv, git
from orq import cli
from orq.config import load_profile
from orq.core import evaluacion as ev
from orq.core import examenes as EX
from orq.core import exploracion as X
from orq.core import models as M
from orq.core.hub import Hub
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, HistoryItem, ReviewReq, RunRecord, Ticket
from orq.core.scheduler import Scheduler

LATER = 4_000_000_000.0


@pytest.fixture
def proyecto(repo, monkeypatch):
    monkeypatch.delenv("ORQ_MODE", raising=False)
    (repo / "orq.toml").write_text('[project]\nname = "juego"\n\n[integrate]\nrisky = ["src/nucleo/**"]\n', encoding="utf-8")
    return repo


def box_of(repo: Path) -> Mailbox:
    return Mailbox(load_profile(repo).state_dir / "mailbox")


# -- 3.3 prior difficulty ----------------------------------------------------------------------------------------


def test_the_prior_difficulty_reads_what_the_ticket_names_before_anyone_works(tmp_path):
    small = Ticket(id="T-1", kind="implement", title="x", brief="Arregla src/calc.py", context_files=["src/calc.py"])
    assert ev.prior_band(small, root=tmp_path)["band"] == "S"
    many = [f"src/m{i}/f{i}.py" for i in range(10)]
    big = Ticket(id="T-2", kind="implement", title="x", brief="x" * 5000, context_files=many,
                 acceptance_criteria=[f"c{i}" for i in range(8)])
    prior = ev.prior_band(big, root=tmp_path)
    assert prior["band"] == "L" and prior["paths"] == 10 and prior["modules"] == 10
    docs = Ticket(id="T-3", kind="implement", title="x", context_files=[f"docs/d{i}.md" for i in range(12)])
    assert ev.prior_band(docs, root=tmp_path)["paths"] == 0                      # documents do not make it harder
    risky = Ticket(id="T-4", kind="implement", title="x", context_files=["src/nucleo/a.py"])
    assert ev.prior_band(risky, ["src/nucleo/**"], root=tmp_path)["risky"] == "src/nucleo/a.py"


def test_a_ticket_that_looks_big_before_starting_is_not_explored(proyecto):
    tid = next(f"T-{i:03d}" for i in range(1, 500) if X.bucket("juego", f"T-{i:03d}") < 2500)
    many = [x for i in range(10) for x in ("--context", f"src/m{i}/f.py")]
    for i in range(10):                                             # --context must exist
        (proyecto / "src" / f"m{i}").mkdir(parents=True, exist_ok=True)
        (proyecto / "src" / f"m{i}" / "f.py").write_text("x = 1\n", encoding="utf-8")
    assert cli.main(["ticket", "new", "--kind", "implement", "--title", "x", "--id", tid, "--agent", "claude:opus@high",
                     "--review", "agy:gemini-4-neon@high", "--difficulty", "M", *many, "-C", str(proyecto)]) == 0
    t = box_of(proyecto).get(tid)
    assert t.prior["band"] == "L" and t.explored is None and t.author.label() == "claude:opus@high"


# -- 3.2 shadow reviewer -----------------------------------------------------------------------------------------


def test_a_shadow_is_the_next_rung_of_the_real_reviewer_by_a_hash_of_its_own(proyecto, capsys):
    tid = next(f"T-{i:03d}" for i in range(1, 500) if X.bucket("juego", f"T-{i:03d}|sombra") < 5000)
    assert cli.main(["ticket", "new", "--kind", "implement", "--title", "x", "--id", tid, "--agent", "claude:opus@high",
                     "--review", "agy:gemini-4-neon@high", "--difficulty", "S", "--no-explorar", "-C", str(proyecto)]) == 0
    t = box_of(proyecto).get(tid)
    assert t.shadow == {"bucket": X.bucket("juego", f"{tid}|sombra"), "of": "agy:gemini-4-neon@high",
                        "reviewer": "agy:gemini-4-neon@medium"}
    assert "Revisor sombra: agy:gemini-4-neon@medium" in capsys.readouterr().out
    assert X.next_rung(load_profile(proyecto).evaluacion.escalones, "agy:gemini-4-neon-high") == "agy:gemini-4-neon@medium"


def shadowed_ticket(**changes) -> Ticket:
    base = dict(id="T-001", kind="implement", title="añadir archivo", difficulty="S",
                author=AgentReq(model="opus", effort="high", role="autor"),
                reviews=[ReviewReq(engine="agy", model="gemini-4-neon", effort="high", role="auditor")],
                shadow={"bucket": 3, "of": "agy:gemini-4-neon@high", "reviewer": "agy:gemini-4-neon@medium"})
    base.update(changes)
    return Ticket(**base)


async def test_the_shadow_reviews_the_same_delivery_and_decides_nothing(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"verdict": "APPROVE", "summary": "bien", "findings": []}))
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "auditor": "verdict", "sombra": "verdict"})
    hub.mailbox.create(shadowed_ticket())
    final = await Scheduler(hub).run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN
    assert [v["reviewer"] for v in final.verdicts] == ["agy:gemini-4-neon@high"]
    assert len(final.shadow_verdicts) == 1 and final.shadow_verdicts[0]["mode"] == "shadow"
    assert final.shadow_verdicts[0]["of"] == "agy:gemini-4-neon@high"
    assert final.shadow_verdicts[0]["reviewer"] == "agy:gemini-4-neon@medium"
    assert sorted(r.role for r in final.runs) == ["auditor", "autor", "sombra"]
    assert Path(final.delivery).name.startswith("T-001-auditor")       # the delivery is the real reviewer's


async def test_the_shadow_follows_only_round_0_unless_the_profile_says_otherwise(repo):
    hub = Hub(load_profile(repo))
    hub.mailbox.create(shadowed_ticket(round=1))
    real = hub.mailbox.get("T-001").reviews[0]
    scheduler = Scheduler(hub)
    assert hub.profile.evaluacion.sombra_rondas == 1
    assert scheduler._start_shadow("T-001", real, "HEAD", None) is None     # round 1: most findings came in round 0
    hub.profile.evaluacion.sombra_rondas = 0                                # 0: every round, as before
    task = scheduler._start_shadow("T-001", real, "HEAD", None)
    assert task is not None
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_a_shadow_that_fails_leaves_the_ticket_as_if_it_had_never_been_there(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"verdict": "APPROVE", "summary": "bien", "findings": []}))
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "auditor": "verdict", "sombra": "fail"})
    hub.mailbox.create(shadowed_ticket())
    final = await Scheduler(hub).run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and final.shadow_verdicts == []


def test_a_shadow_s_runs_never_spend_the_ticket_s_budget(repo):
    hub = Hub(load_profile(repo))
    run = RunRecord(agent_id="s", role="sombra", engine="claude", model="sonnet", cost_usd=50.0)
    hub.mailbox.create(shadowed_ticket(budget_usd=10.0, runs=[run]))
    Scheduler(hub)._check_budget("T-001")                             # no stop: the 50 $ are the shadow's


def _v(reviewer, rnd, verdict, blocking=0, attempt=""):
    items = [{"n": 1, "severity": "major", "citation": "ok"}] * blocking
    return {"reviewer": reviewer, "mode": "blind_audit", "round": rnd, "verdict": verdict, "findings": blocking,
            "verified": blocking, "items": items, "attempt": attempt}


def test_the_shadow_is_measured_against_the_real_reviewer_round_by_round(proyecto):
    box = box_of(proyecto)
    real, shadow = "agy:gemini-4-neon@high", "agy:gemini-4-neon@medium"
    diff = {"files": 1, "added": 10, "deleted": 0, "paths": ["a.py"], "lines": [["a.py", 10, 0]]}
    box.create(Ticket(
        id="T-001", kind="implement", title="x", state=M.DONE, diff=diff, round=1,
        author=AgentReq(model="opus", effort="high", role="autor"),
        reviews=[ReviewReq(engine="agy", model="gemini-4-neon", effort="high", role="auditor")],
        shadow={"bucket": 1, "of": real, "reviewer": shadow},
        verdicts=[_v(real, 0, "REQUEST_CHANGES", 2), _v(real, 1, "APPROVE")],
        shadow_verdicts=[_v(shadow, 0, "APPROVE"), _v(shadow, 1, "REQUEST_CHANGES", 1)],
        runs=[RunRecord(agent_id="a", role="autor", engine="claude", model="opus", effort="high", cost_usd=1.0, started=10, ended=70),
              RunRecord(agent_id="s", role="sombra", engine="claude", model="sonnet", cost_usd=0.2, started=20, ended=50)],
        history=[HistoryItem(state=M.DONE, ts=100.0)]))
    result = ev.evaluate([load_profile(proyecto)], cut_off=LATER, usage={})
    facts = result.facts[0]
    assert facts["shadow_outcome"]["omissions"] == 1 and facts["shadow_outcome"]["extra_alarms"] == 1
    assert facts["shadow_outcome"]["agree"] == 0 and not facts["shadow_outcome"]["right"]
    # the shadow's verdicts are not a peer of the real reviewer, and its runs are not the author's cost
    assert not facts["reviewer_outcomes"][0]["missed_vs_peer"]
    author = result.cells["autor|codigo|S"][0]
    assert author["cost"] == [1.0, 1.0]
    row = result.cells["sombra|revision|S"][0]
    assert row["label"] == shadow and row["omissions"] == 1 and row["extra_alarms"] == 1 and row["cost"] == [0.2, 0.2]
    assert "pocos datos" in row["verdict"]                           # described, never judged
    assert "## sombra · revision · dificultad S" in ev.render(result)


# -- 3.4 seeded exams --------------------------------------------------------------------------------------------


@pytest.fixture
def con_codigo(proyecto):
    (proyecto / "src" / "reglas.py").write_text(
        "def puede(a, b):\n    if a > 0 and b == 1:\n        return True\n    return False\n", encoding="utf-8")
    git(proyecto, "add", "-A")
    git(proyecto, "commit", "-q", "-m", "reglas\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>")
    return proyecto


def test_an_exam_is_a_real_commit_with_one_known_fault_and_the_answer_stays_outside(con_codigo):
    profile = load_profile(con_codigo)
    status_before = git(con_codigo, "status", "--porcelain")
    head = git(con_codigo, "rev-parse", "HEAD")
    made = EX.seed(profile, [], n=1)
    assert len(made) == 1
    exam = made[0]
    assert exam["original"] == head and exam["file"] == "src/reglas.py" and exam["base"] == git(con_codigo, "rev-parse", "HEAD~1")
    assert git(con_codigo, "rev-parse", f"refs/orq/examenes/{exam['id']}") == exam["commit"]
    seeded = git(con_codigo, "show", f"{exam['commit']}:src/reglas.py").splitlines()
    original = git(con_codigo, "show", f"{head}:src/reglas.py").splitlines()
    changed = [i + 1 for i, (a, b) in enumerate(zip(original, seeded)) if a != b]
    assert changed == [exam["line"]] and seeded[exam["line"] - 1].strip() == exam["after"]
    # nothing in the project moved, and the same project gives the same exam
    assert git(con_codigo, "rev-parse", "HEAD") == head and git(con_codigo, "status", "--porcelain") == status_before
    assert not (con_codigo / "examenes").exists() and (profile.state_dir / "examenes" / f"{exam['id']}.json").is_file()
    assert EX.mutate("    if a > 0 and b == 1:", "s") == EX.mutate("    if a > 0 and b == 1:", "s")
    assert EX.mutate("    # if a > 0", "s") is None


async def test_an_exam_is_given_once_blind_and_graded_when_its_verdict_comes(con_codigo, monkeypatch, capsys):
    profile = load_profile(con_codigo)
    exam = EX.seed(profile, [], n=1)[0]
    assert cli.main(["examen", "lanzar", "--revisor", "agy:gemini-4-neon@low", "-C", str(con_codigo)]) == 0
    box = box_of(con_codigo)
    t = next(x for x in box.list() if x.exam == exam["id"])
    assert t.kind == "audit_only" and t.title == f"Auditar {exam['commit'][:8]}" and "examen" not in t.brief.lower()
    assert t.target == exam["commit"] and t.reviewed_model is None
    # once per reviewer
    assert cli.main(["examen", "lanzar", "--revisor", "agy:gemini-4-neon@low", "-C", str(con_codigo)]) == 0
    assert sum(1 for x in box_of(con_codigo).list() if x.exam) == 1
    finding = {"file": exam["file"], "line": exam["line"], "quote": exam["after"], "severity": "major",
               "problem": "la condición cambió"}
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"verdict": "REQUEST_CHANGES", "summary": "s", "findings": [finding]}))
    hub = Hub(profile)
    hub.argv_factory = fake_argv({"*": "verdict"})
    final = await Scheduler(hub).run_ticket(t.id)
    assert final.state == M.DONE and final.history[-1].note.startswith(f"examen {exam['id']}: detectado como bloqueante")
    result = ev.evaluate([profile], cut_off=LATER, usage={})
    assert result.exams["agy:gemini-4-neon@low"]["detected"] == 1
    assert all(f["ticket"] != t.id for f in result.facts)              # never in the table of real work
    assert "## Exámenes sembrados" in ev.render(result)


def test_an_exam_gives_its_reviewer_the_profiles_minutes_per_turn(con_codigo):
    profile = load_profile(con_codigo)
    EX.seed(profile, [], n=1)
    profile.limits.turn_timeout_min = 300
    [ticket] = EX.give(profile, box_of(con_codigo), "agy:gemini-4-neon@low")
    assert [r.timeout_min for r in ticket.reviews] == [300]
    assert [r.timeout_min for r in box_of(con_codigo).get(ticket.id).reviews] == [300]


def test_grading_needs_the_right_file_and_a_line_close_by():
    exam = {"id": "E-001", "file": "src/reglas.py", "line": 10, "kind": "comparacion"}

    def graded(file, line, severity="minor"):
        t = Ticket(id="T-1", kind="audit_only", title="x",
                   verdicts=[{"reviewer": "r", "verdict": "APPROVE", "items": [{"file": file, "line": line, "severity": severity}]}])
        return EX.grade(exam, t)

    assert graded("src/reglas.py", 12)["detected"] and not graded("src/reglas.py", 12)["blocking"]
    assert not graded("src/reglas.py", 14)["detected"] and not graded("src/otra.py", 10)["detected"]
    assert graded("./src/reglas.py", 10, "blocker")["blocking"]


# -- the folders a rescue leaves -----------------------------------------------------------------------------------


def test_prune_takes_away_a_rescued_ticket_s_explored_attempt_once_it_is_closed(proyecto, capsys):
    profile = load_profile(proyecto)
    git(proyecto, "branch", "orq/t-001")
    git(proyecto, "checkout", "-q", "orq/t-001")
    (proyecto / "malo.txt").write_text("x\n", encoding="utf-8")
    git(proyecto, "add", "-A")
    git(proyecto, "commit", "-q", "-m", "intento explorado")
    git(proyecto, "checkout", "-q", "main")
    explored = {"bucket": 1, "from": "claude:opus@high", "to": "claude:sonnet@high",
                "rescued": {"at": 1.0, "why": "calidad", "round": 0, "branch": "orq/t-001", "worktree": None}}
    box = box_of(proyecto)
    box.create(Ticket(id="T-001", kind="implement", title="x", state=M.QUEUED, explored=explored))
    cli.main(["worktree", "prune", "-C", str(proyecto)])
    assert "se borra cuando se cierre el ticket" in capsys.readouterr().out
    box.transition("T-001", M.CANCELLED, "x")
    cli.main(["worktree", "prune", "-C", str(proyecto)])
    assert "borrados el intento explorado" in capsys.readouterr().out
    assert "orq/t-001" not in git(proyecto, "branch", "--list", "orq/*")
