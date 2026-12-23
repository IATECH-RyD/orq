"""Deterministic exploration with rescue (core/exploracion.py, evaluation method v3, phase 3.1)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import fake_argv
from orq import cli
from orq.config import DEFAULT_LADDERS, load_profile
from orq.core import evaluacion as ev
from orq.core import exploracion as X
from orq.core import models as M
from orq.core.hub import Hub
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, HistoryItem, ReviewReq, RunRecord, Ticket
from orq.core.scheduler import Scheduler

LATER = 4_000_000_000.0


def ids_in(project: str, share: float = 0.25, inside: bool = True, n: int = 3) -> list[str]:
    """Ticket ids whose bucket falls (or not) in the explored share of ``project``."""
    out = []
    for i in range(1, 2000):
        tid = f"T-{i:03d}"
        if (X.bucket(project, tid) < share * X.BUCKETS) == inside:
            out.append(tid)
            if len(out) == n:
                return out
    raise AssertionError("no hay bastantes ids")


@pytest.fixture
def proyecto(repo, monkeypatch):
    monkeypatch.delenv("ORQ_MODE", raising=False)
    (repo / "orq.toml").write_text('[project]\nname = "juego"\n\n[integrate]\nrisky = ["src/nucleo/**"]\n'
                                   'reserved = ["ProjectSettings/**"]\n\n[evaluacion]\nnunca = ["docs/legal/**"]\n',
                                   encoding="utf-8")
    return repo


def new(repo: Path, tid: str, *extra: str, agent: str = "claude:opus@high", difficulty: str = "S") -> int:
    return cli.main(["ticket", "new", "--kind", "implement", "--title", "cambio", "--id", tid, "--agent", agent,
                     "--review", "agy:gemini-4-neon@high", "--difficulty", difficulty, "--brief", "Toca src/calc.py",
                     *extra, "-C", str(repo)])


def box_of(repo: Path) -> Mailbox:
    return Mailbox(load_profile(repo).state_dir / "mailbox")


# -- who is explored ---------------------------------------------------------------------------------------------


def test_the_same_ticket_always_gets_the_same_bucket_and_about_a_quarter_are_explored():
    assert X.bucket("juego", "T-042") == X.bucket("juego", "t-042") == X.bucket("juego", "T-042")
    assert X.bucket("juego", "T-042") != X.bucket("orq", "T-042") or X.bucket("juego", "T-043") != X.bucket("orq", "T-043")
    share = sum(X.bucket("juego", f"T-{i:04d}") < 2500 for i in range(4000)) / 4000
    assert 0.22 < share < 0.28


def test_each_laboratory_goes_one_rung_down_its_own_ladder():
    assert X.next_rung(DEFAULT_LADDERS, "claude:opus@high") == "claude:opus@medium"
    assert X.next_rung(DEFAULT_LADDERS, "claude:claude-opus-5-5@high") == "claude:opus@medium"
    assert X.next_rung(DEFAULT_LADDERS, "claude:sonnet@medium") == "claude:haiku@medium"
    assert X.next_rung(DEFAULT_LADDERS, "agy:gemini-4-carbon@high") == "agy:gemini-4-neon@high"     # 2026-12-02
    assert X.next_rung(DEFAULT_LADDERS, "agy:gemini-4-neon@medium") == "agy:gemini-4-hydrogen@high"
    assert X.next_rung(DEFAULT_LADDERS, "claude:haiku@medium") is None          # the last rung
    assert X.next_rung(DEFAULT_LADDERS, "claude:opus") is None                  # no effort: not on a rung
    assert X.next_rung(DEFAULT_LADDERS, "agy:gemini-4-argon@high") is None      # not on a ladder


def test_an_explored_ticket_says_what_it_uses_instead_and_keeps_its_reviewer(proyecto, capsys):
    tid = ids_in("juego")[0]
    assert new(proyecto, tid) == 0
    t = box_of(proyecto).get(tid)
    assert t.author.label() == "claude:opus@medium" and t.author.role == "autor"
    assert t.explored == {"bucket": X.bucket("juego", tid), "from": "claude:opus@high", "to": "claude:opus@medium"}
    assert [r.label() for r in t.reviews] == ["agy:gemini-4-neon@high"]
    out = capsys.readouterr().out
    assert "Exploración: lo hace claude:opus@medium en lugar de claude:opus@high" in out
    assert f"orq ticket no-explorar {tid}" in out
    cli.main(["ticket", "show", tid, "-C", str(proyecto)])
    assert "exploración: lo hace claude:opus@medium" in capsys.readouterr().out


def test_a_ticket_outside_its_bucket_or_of_another_kind_is_left_as_asked(proyecto):
    out_id = ids_in("juego", inside=False)[0]
    assert new(proyecto, out_id) == 0
    t = box_of(proyecto).get(out_id)
    assert t.author.label() == "claude:opus@high" and t.explored is None
    in_id = ids_in("juego")[0]
    assert cli.main(["ticket", "new", "--kind", "research", "--title", "mirar", "--id", in_id,
                     "--agent", "claude:opus@high", "-C", str(proyecto)]) == 0
    assert box_of(proyecto).get(in_id).explored is None


@pytest.mark.parametrize("extra", [
    ["--context", "src/nucleo/motor.py"],               # risky
    ["--allow", "src/**"],                              # a glob that covers a risky one
    ["--brief", "Arregla ProjectSettings/Input.asset"],  # reserved, named in the brief
    ["--brief", "Revisa docs/legal/licencia.md"],      # [evaluacion] nunca
])
def test_never_on_a_risky_reserved_or_never_path(proyecto, extra):
    (proyecto / "src" / "nucleo").mkdir(parents=True, exist_ok=True)
    (proyecto / "src" / "nucleo" / "motor.py").write_text("x = 1\n", encoding="utf-8")   # --context must exist
    tid = ids_in("juego")[0]
    assert new(proyecto, tid, *extra) == 0
    t = box_of(proyecto).get(tid)
    assert t.explored is None and t.author.label() == "claude:opus@high"


def test_globs_touch_only_where_they_can_overlap():
    reserved = ["unity/J/Assets/[!_]*/**", "unity/J/ProjectSettings/**"]     # a game project's profile, 2026-12-02
    assert X._touches("unity/J/Assets/_Project/Features/Ui/**", reserved) is None
    assert X._touches("unity/J/Assets/Plugins/**", reserved) == "unity/J/Assets/[!_]*/**"
    assert X._touches("unity/J/**", reserved)                                  # it reaches over both
    assert X._touches("**/*.cs", reserved)                                     # no fixed part: in doubt, yes
    assert X._touches("unity/J/Assets/_Project/A.cs", reserved) is None
    assert X._touches("unity/J/ProjectSettings", reserved)                     # a folder that holds it


def test_only_small_and_medium_tickets_are_explored(proyecto):
    tid = ids_in("juego")[0]
    assert new(proyecto, tid, difficulty="L") == 0
    assert box_of(proyecto).get(tid).explored is None


def test_no_more_explored_tickets_at_work_than_the_cap(proyecto):
    a, b, c = ids_in("juego", n=3)
    for tid in (a, b, c):
        assert new(proyecto, tid) == 0
    box = box_of(proyecto)
    assert box.get(a).explored and box.get(b).explored and box.get(c).explored is None
    # one waiting for the person no longer counts: its work is done
    box.transition(a, M.CANCELLED, "x")
    d = ids_in("juego", n=4)[3]
    assert new(proyecto, d) == 0
    assert box_of(proyecto).get(d).explored


def test_the_maestro_can_take_a_ticket_out_and_it_is_counted(proyecto, capsys):
    a, b = ids_in("juego", n=2)
    assert new(proyecto, a, "--no-explorar") == 0
    t = box_of(proyecto).get(a)
    assert t.author.label() == "claude:opus@high"
    assert t.explored["to"] is None and t.explored["skipped"] and t.explored["would"] == "claude:opus@medium"
    assert new(proyecto, b) == 0
    assert cli.main(["ticket", "no-explorar", b, "-C", str(proyecto)]) == 0
    t = box_of(proyecto).get(b)
    assert t.author.label() == "claude:opus@high" and t.explored["to"] is None


def test_the_maestro_must_declare_the_difficulty(proyecto, monkeypatch):
    monkeypatch.setenv("ORQ_MODE", "maestro")
    with pytest.raises(SystemExit, match="--difficulty"):
        cli.main(["ticket", "new", "--kind", "implement", "--title", "x", "--agent", "claude:opus@high",
                  "--review", "agy:gemini-4-neon@high", "-C", str(proyecto)])


def test_the_maestro_cannot_turn_exploration_off_on_its_own():
    from orq.core import perfil as P
    assert P.sensitive(P.Change("set", "evaluacion.explorar", 0))


# -- rescue ------------------------------------------------------------------------------------------------------


GOOD_FINDING = {"file": "src/calc.py", "line": 6, "quote": "return a / b", "severity": "blocker",
                "problem": "divide entre cero sin controlar", "fix": "validar b"}


def explored_ticket(**changes) -> Ticket:
    base = dict(id="T-001", kind="implement", title="añadir archivo", difficulty="S",
                author=AgentReq(model="sonnet", effort="high", role="autor"),
                reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")],
                explored={"bucket": 7, "from": "claude:opus@high", "to": "claude:sonnet@high"})
    base.update(changes)
    return Ticket(**base)


async def test_an_explored_author_that_cannot_correct_it_goes_back_to_what_was_asked(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"verdict": "REQUEST_CHANGES", "summary": "s",
                                                   "findings": [GOOD_FINDING]}))
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "stuck", "auditor": "verdict"})
    notified = []
    scheduler = Scheduler(hub)
    monkeypatch.setattr(scheduler, "_tell_person", lambda *a, **k: notified.append(a))
    hub.mailbox.create(explored_ticket())
    first = await scheduler.run_ticket("T-001")
    assert first.state == M.QUEUED
    assert first.author.label() == "claude:opus@high"
    rescued = first.explored["rescued"]
    assert rescued["why"] == "no_corrige" and rescued["branch"] == "orq/t-001"
    assert first.scope.branch == "orq/t-001-rescate" and first.worktree.endswith("T-001-rescate")
    assert first.round == 0 and first.delivered_commit is None
    assert all(v["attempt"] == "explorado" for v in first.verdicts)
    assert "rescate (no_corrige)" in first.history[-1].note
    assert not [n for n in notified if n[0] == "escalated"]            # orq answered it: nobody is bothered
    assert scheduler._last_session(first, "autor") is None             # the rescuer does not resume the other's session
    # the second attempt is the normal route, and an escalation there is not rescued again
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and final.author.label() == "claude:opus@high"
    assert {r.model for r in final.runs if r.role == "autor"} == {"sonnet", "opus"}


async def test_two_corrections_take_an_explored_ticket_back(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"verdict": "REQUEST_CHANGES", "summary": "s",
                                                   "findings": [GOOD_FINDING]}))
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "auditor": "verdict"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(explored_ticket(max_rounds=5))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.QUEUED and final.explored["rescued"]["why"] == "dos_correcciones"
    assert final.author.label() == "claude:opus@high"


def test_cancelling_an_explored_ticket_for_its_quality_rescues_it_once(proyecto, capsys):
    box = box_of(proyecto)
    box.create(explored_ticket(state=M.AWAITING_HUMAN, worktree=str(proyecto / "wt"), scope={"branch": "orq/t-001"}))
    assert cli.main(["ticket", "cancel", "T-001", "--reason", "calidad", "-C", str(proyecto)]) == 0
    t = box_of(proyecto).get("T-001")
    assert t.state == M.QUEUED and t.author.label() == "claude:opus@high"
    assert t.explored["rescued"]["why"] == "calidad" and "no se cancela" in capsys.readouterr().out
    # a second cancel is a real one
    assert cli.main(["ticket", "cancel", "T-001", "--reason", "calidad", "-C", str(proyecto)]) == 0
    assert box_of(proyecto).get("T-001").state == M.CANCELLED


# -- the table ---------------------------------------------------------------------------------------------------


def _run(role, model, effort, start, cost=1.0, rnd=0):
    return RunRecord(agent_id=f"{role}-{model}-{start}", role=role, engine="claude", model=model, effort=effort,
                     started=start, ended=start + 300, cost_usd=cost, ok=True, round=rnd)


def test_a_rescued_attempt_is_a_failure_of_the_explored_configuration_and_the_rescue_is_not_scored(proyecto):
    box = box_of(proyecto)
    diff = {"files": 1, "added": 10, "deleted": 0, "paths": ["a.py"], "lines": [["a.py", 10, 0]]}
    rescue_at = 5000.0
    box.create(Ticket(
        id="T-001", kind="implement", title="x", state=M.DONE, difficulty="S", diff=diff,
        author=AgentReq(model="opus", effort="high", role="autor"),
        explored={"bucket": 7, "from": "claude:opus@high", "to": "claude:sonnet@high",
                  "rescued": {"at": rescue_at, "why": "calidad", "round": 0}},
        verdicts=[{"reviewer": "agy:gemini-4-neon@high", "round": 0, "verdict": "APPROVE", "findings": 0,
                   "verified": 0, "attempt": "explorado"},
                  {"reviewer": "agy:gemini-4-neon@high", "round": 0, "verdict": "APPROVE", "findings": 0, "verified": 0}],
        reviews=[ReviewReq(engine="agy", model="gemini-4-neon", effort="high", role="auditor")],
        runs=[_run("autor", "sonnet", "high", 1000, cost=0.5), _run("autor", "opus", "high", 6000, cost=3.0)],
        history=[HistoryItem(state=M.DONE, ts=9000.0)]))
    box.create(Ticket(
        id="T-002", kind="implement", title="y", state=M.DONE, difficulty="S", diff=diff,
        author=AgentReq(model="sonnet", effort="high", role="autor"),
        explored={"bucket": 9, "from": "claude:opus@high", "to": "claude:sonnet@high"},
        runs=[_run("autor", "sonnet", "high", 1000, cost=0.25)], history=[HistoryItem(state=M.DONE, ts=9000.0)]))
    box.create(Ticket(
        id="T-003", kind="implement", title="z", state=M.QUEUED, difficulty="S",
        author=AgentReq(model="opus", effort="high", role="autor"),
        explored={"bucket": 11, "from": "claude:opus@high", "to": None, "would": "claude:opus@medium",
                  "skipped": "maestro"}))
    result = ev.evaluate([load_profile(proyecto)], cut_off=LATER, usage={})
    facts = {f["ticket"]: f for f in result.facts}
    assert facts["T-001"]["author_outcome"]["why"] == "rescatado"
    rows = {r["label"]: r for r in result.cells["autor|codigo|S"]}
    assert set(rows) == {"claude:sonnet@high"}                     # the rescue by Opus is not scored
    sonnet = rows["claude:sonnet@high"]
    assert sonnet["n"] == 2 and sonnet["clean"] == 1 and sonnet["explored"] == 2 and sonnet["rescued"] == 1
    assert sonnet["cost"] == [0.75, 0.75]                          # only the explored attempt's runs
    assert result.exploration == {"explored": 2, "rescued": 1, "skipped": 1, "causes": {"calidad": 1}}
    # the reviewer approved the explored attempt the Maestro discarded: a false approval
    review = facts["T-001"]["reviewer_outcomes"][0]
    assert review["false_approval"] and not review["right"]
    text = ev.render(result)
    assert "Exploración: 2 tickets explorados, 1 rescatados (50%: calidad 1), 1 sacados por el Maestro." in text
    assert " 2r1 " in text and result.method == "v3"
