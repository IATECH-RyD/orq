"""The evaluation of models (core/evaluacion.py): facts, versioned metrics and a table that only speaks when it can.

Several cases are the ones Gemini 4 Neon raised against method v1 (2026-12-01), each named after the flaw."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from orq import cli
from orq.adapters import RunSpec, get_adapter
from orq.adapters.agy import run_tokens
from orq.config import load_profile
from orq.core import evaluacion as ev
from orq.core import models as M
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, HistoryItem, ReviewReq, RunRecord, Ticket
from orq.core.usage import UsageDB

LATER = time.time() + 40 * 86400       # a cut-off far enough ahead for every ticket to be mature


# -- agy reports the whole conversation's tokens: each run keeps only its own ----------------------------------


def test_an_agy_run_counts_its_conversation_totals_minus_the_ones_before():
    # a conversation resumed over several turns: agy reports totals that include every turn before
    assert run_tokens((21151, 133, 900, 40), (10364, 129, 300, 10)) == (10787, 4, 600, 30)
    assert run_tokens((500, 10, 0, 0), (10364, 129, 0, 0)) == (500, 10, 0, 0)      # a conversation that started over
    assert run_tokens((5, 6, 7, 8), ()) == (5, 6, 7, 8)


def test_the_agy_parser_subtracts_what_the_resumed_conversation_had_reported_cache_included():
    spec = RunSpec(agent_id="a", engine="agy", model="gemini-4-neon", cwd=Path("."), tokens_before=(10364, 129, 1000, 50))
    parser = get_adapter("agy").parser(spec)
    usage = {"input_tokens": 21151, "output_tokens": 133, "cache_read_tokens": 4000, "thinking_tokens": 80}
    line = json.dumps({"event": "result", "result": {"status": "SUCCESS", "conversation_id": "c-1", "num_turns": 2,
                                                     "usage": usage}})
    data = parser.feed(line)[-1].data
    assert (data["input_tokens"], data["output_tokens"], data["cache_read_tokens"], data["thinking_tokens"]) == (10787, 4, 3000, 30)
    assert (data["input_total"], data["output_total"], data["cache_total"], data["thinking_total"]) == (21151, 133, 4000, 80)


def test_the_usage_database_knows_where_an_agy_conversation_was_old_rows_included(tmp_path):
    db = UsageDB(tmp_path / "usage.sqlite")
    assert db.session_tokens("c-1") == (0, 0, 0, 0) and db.session_tokens(None) == (0, 0, 0, 0)
    # written before orq 0.7.1: the conversation's totals sit in input_tokens and its neighbours
    db.record(session_id="c-1", engine="agy", input_tokens=10364, output_tokens=129, cache_read_tokens=500, ts=1.0)
    assert db.session_tokens("c-1") == (10364, 129, 500, 0)
    db.record(session_id="c-1", engine="agy", input_tokens=10787, output_tokens=4, input_total=21151, output_total=133,
              cache_read_tokens=100, cache_total=600, ts=2.0, agent_id="a-2")
    assert db.session_tokens("c-1") == (21151, 133, 600, 0)
    db.record(session_id="otra", engine="claude", input_tokens=5, output_tokens=5, ts=3.0)
    assert db.session_tokens("otra") == (0, 0, 0, 0)
    assert db.by_agent()["a-2"]["cache_read_tokens"] == 100


# -- facts -------------------------------------------------------------------------------------------------------


def _run(role, engine, model, effort, start, minutes, tin=0, tout=0, cost=0.0, session=None, total_in=0, total_out=0,
         rnd=None, ok=True, cache=0):
    return RunRecord(agent_id=f"{role}-{model}-{start}", role=role, engine=engine, model=model, effort=effort,
                     session_id=session, started=start, ended=start + minutes * 60, tokens_in=tin, tokens_out=tout,
                     cost_usd=cost, tokens_total_in=total_in, tokens_total_out=total_out, round=rnd, ok=ok,
                     cache_read_tokens=cache)


def test_old_agy_runs_are_split_by_conversation_and_priced_with_a_band():
    t = Ticket(id="T-001", kind="implement", title="x",
               author=AgentReq(engine="agy", model="gemini-4-neon", effort="high", role="autor"),
               runs=[_run("autor", "agy", "gemini-4-neon", "high", 0, 10, 1_000_000, 100_000, session="c"),
                     _run("autor", "agy", "gemini-4-neon", "high", 1000, 2, 1_200_000, 150_000, session="c")])
    runs = ev.run_facts(t, usage={})
    assert [(r.uncached, r.written) for r in runs] == [(1_000_000, 100_000), (200_000, 50_000)]
    assert runs[0].cost_kinds == ["estimado"]
    assert runs[0].cost == [pytest.approx(4.5 * 0.85), pytest.approx(4.5 * 1.15)]
    assert all(r.kind == ev.AUTHOR for r in runs)


def test_cache_is_cheap_and_counted_the_way_each_cli_reports_it():
    # Claude's input count includes the cache, agy's does not: each is read the way its CLI reports it
    claude = Ticket(id="T-1", kind="implement", title="x", author=AgentReq(engine="claude", model="opus", role="autor"),
                    runs=[_run("autor", "claude", "opus", "high", 0, 5, 1_000_000, 1000, cost=1.0, cache=900_000)])
    agy = Ticket(id="T-2", kind="implement", title="x", author=AgentReq(engine="agy", model="gemini-4-neon", role="autor"),
                 runs=[_run("autor", "agy", "gemini-4-neon", "high", 0, 5, 100_000, 1000, cache=900_000,
                            total_in=100_000, total_out=1000)])
    assert ev.run_facts(claude, usage={})[0].uncached == 100_000
    neon = ev.run_facts(agy, usage={})[0]
    assert neon.uncached == 100_000 and neon.cache == 900_000
    # 0.1 M × 3 + 0.001 M × 15 + 0.9 M × 0.15, give or take 15 %
    assert neon.cost[0] == pytest.approx((0.3 + 0.015 + 0.135) * 0.85)


def test_waiting_for_a_lock_is_not_time_of_whoever_waited():
    waited = _run("autor", "claude", "opus", "high", 0, 60, cost=1.0)
    waited.lock_wait_s = 45 * 60
    over = _run("autor", "claude", "opus", "high", 5000, 1, cost=1.0)
    over.lock_wait_s = 90                                   # measured by another clock: never under zero
    t = Ticket(id="T-001", kind="implement", title="x", author=AgentReq(engine="claude", model="opus", role="autor"),
               runs=[waited, over])
    assert [r.minutes for r in ev.run_facts(t, usage={})] == [15, 0]
    assert ev.ticket_cost(ev.ticket_facts(t, usage={}))[1] == 15


def test_f1_a_claude_run_that_died_did_not_cost_nothing():
    assert ev.run_cost("claude", "opus", 0.0, False, 0, 0, 0, 0).high is None          # killed by a timeout, no cost reported
    assert ev.run_cost("claude", "opus", 0.0, None, 0, 0, 0, 0).high is None           # nor one cut waiting for a lock
    assert ev.run_cost("claude", "opus", 1.25, True, 0, 0, 0, 0).as_list() == [1.25, 1.25]
    assert ev.run_cost("agy", "gpt-oss-120b-medium", 0.0, True, 10, 10, 0, 0).kinds == {"sin precio"}
    assert ev.run_cost("ollama", "qwen", 0.0, True, 10, 10, 0, 0).as_list() == [0.0, 0.0]


def test_f5_an_author_that_changed_model_is_seen_whatever_the_final_model():
    t = Ticket(id="T-1", kind="implement", title="x", author=AgentReq(engine="claude", model="opus", effort="high", role="autor"),
               reviews=[ReviewReq(engine="agy", model="gemini-4-neon", role="auditor")],
               runs=[_run("autor", "claude", "sonnet", "high", 0, 5, cost=2.5),
                     _run("autor", "claude", "sonnet", "high", 100, 5, cost=2.5),
                     _run("autor", "claude", "opus", "high", 200, 5, cost=3.0),
                     _run("auditor", "agy", "gemini-4-neon", "high", 300, 5)])
    kinds = [r.kind for r in ev.run_facts(t, usage={})]
    assert kinds == [ev.AUTHOR, ev.AUTHOR, ev.AUTHOR, ev.REVIEWER]
    facts = ev.ticket_facts(t, usage={})
    assert ev.author_outcome({**facts, "state": M.DONE}, False)["why"] == "cambió de modelo"


def test_f3_minors_and_unchecked_citations_do_not_block():
    t = Ticket(id="T-1", kind="implement", title="x", verdicts=[
        # saved before findings were kept one by one: an approval with a verified minor blocks nothing
        {"reviewer": "a", "round": 0, "verdict": "APPROVE", "findings": 1, "verified": 1},
        {"reviewer": "b", "round": 0, "verdict": "REQUEST_CHANGES", "findings": 3, "verified": 2},
        {"reviewer": "c", "round": 0, "verdict": "REQUEST_CHANGES", "findings": 2, "verified": 1, "items": [
            {"severity": "major", "citation": ""}, {"severity": "blocker", "citation": "ok", "resolved": {"why": "no"}},
            {"severity": "minor", "citation": "ok"}]}])
    facts = ev.verdict_facts(t)
    assert [(v["blocking"], v["dismissed"]) for v in facts] == [(0, 0), (2, 0), (1, 1)]


def test_f6_rework_counts_each_rejection_and_forgives_what_the_person_dismissed():
    verdicts = [{"verdict": "REQUEST_CHANGES", "blocking": 2, "dismissed": 0, "round": 2},
                {"verdict": "REQUEST_CHANGES", "blocking": 1, "dismissed": 0, "round": 2},     # same round, twice
                {"verdict": "REQUEST_CHANGES", "blocking": 1, "dismissed": 1, "round": 1},     # a false alarm
                {"verdict": "APPROVE", "blocking": 0, "dismissed": 0, "round": 3}]
    history = [HistoryItem(state=M.REWORK, note="la compuerta «tests» falló")]
    assert ev.rework_count(Ticket(id="T-1", kind="implement", title="x", history=history), verdicts) == 3


def _facts(**over):
    base = {"author": "claude:opus@high", "runs": [{"kind": ev.AUTHOR, "label": "claude:opus@high"}],
            "state": M.DONE, "cancel_reason": "", "merged": False, "rework": 0, "escalations": []}
    return {**base, **over}


def test_how_an_author_s_ticket_scores():
    assert ev.author_outcome(_facts(), False) == {"scored": True, "success": True, "clean": True, "quality": 1.0,
                                                  "why": "aceptado limpio"}
    assert ev.author_outcome(_facts(rework=1), False)["clean"] is True
    two = ev.author_outcome(_facts(rework=2), False)
    assert two["quality"] == 0.5 and two["success"] and not two["clean"]
    # F4: accepted after escalating for something of its own is a success, but neither clean nor full marks
    stuck = ev.author_outcome(_facts(escalations=["sin_acuerdo"]), False)
    assert stuck["success"] and not stuck["clean"] and stuck["quality"] == 0.5
    assert ev.author_outcome(_facts(escalations=["permiso"]), False)["clean"] is True       # asking leave is no fault
    assert ev.author_outcome(_facts(), True)["success"] is False
    assert ev.author_outcome(_facts(state=M.CANCELLED, cancel_reason="calidad"), False)["quality"] == 0.0
    # what is not the author's doing is left out, and says why
    assert ev.author_outcome(_facts(state=M.CANCELLED), False) == {"scored": False, "why": "cancelado (sin motivo)"}
    assert ev.author_outcome(_facts(state=M.CANCELLED, cancel_reason="alcance"), False)["scored"] is False
    assert ev.author_outcome(_facts(state=M.FAILED), False)["why"] == "falló el proceso"
    assert ev.author_outcome(_facts(state=M.FAILED, merged=True), False)["success"] is True    # only its closing failed


def test_escalations_are_read_from_orq_s_own_words():
    notes = ["el autor pide permiso: x", "no converge: 5 → 4 → 6 hallazgos", "tras 2 rondas de corrección sigue fallando: y",
             "el autor no pudo corregirlo: z", "el autor terminó sin cambiar nada", "revisor pide que decidas tú: w"]
    t = Ticket(id="T-1", kind="implement", title="x", history=[HistoryItem(state=M.ESCALATED, note=n) for n in notes])
    assert ev.escalation_causes(t) == ["permiso", "sin_acuerdo", "sin_acuerdo", "no_corrige", "sin_cambios",
                                       "revisor_pide_decidir"]


def _verdict(reviewer, rnd, verdict, blocking=0, dismissed=0, findings=None, verified=None):
    findings = blocking if findings is None else findings
    return {"reviewer": reviewer, "round": rnd, "verdict": verdict, "blocking": blocking, "dismissed": dismissed,
            "findings": findings, "verified": findings if verified is None else verified}


def test_f2_a_reviewer_counts_once_per_ticket_however_many_rounds():
    verdicts = [_verdict("claude:sonnet@high", r, "REQUEST_CHANGES", 5) for r in range(5)]
    out = ev.reviewer_outcomes({"verdicts": verdicts, "runs": [], "state": M.DONE, "cancel_reason": ""}, False)
    assert len(out) == 1 and out[0]["verdicts"] == 5 and out[0]["right"]


def test_a_reviewer_is_wrong_when_it_ends_approving_what_turned_out_bad_or_what_a_peer_blocked():
    verdicts = [_verdict("neon", 0, "APPROVE"), _verdict("opus", 0, "REQUEST_CHANGES", 2),
                _verdict("opus", 1, "APPROVE"), _verdict("neon", 1, "APPROVE")]
    out = {o["reviewer"]: o for o in ev.reviewer_outcomes({"verdicts": verdicts, "runs": [], "state": M.DONE,
                                                           "cancel_reason": ""}, fixed_later=True)}
    assert out["neon"]["missed_vs_peer"] and out["neon"]["false_approval"] and not out["neon"]["right"]
    assert out["opus"]["false_approval"] and not out["opus"]["right"]
    discarded = ev.reviewer_outcomes({"verdicts": [_verdict("neon", 0, "APPROVE")], "runs": [], "state": M.CANCELLED,
                                      "cancel_reason": "calidad"}, False)
    assert discarded[0]["false_approval"]


def test_f3_a_peer_s_minor_is_no_block_and_an_unfounded_alarm_is_an_error():
    verdicts = [_verdict("a", 0, "APPROVE"), _verdict("b", 0, "APPROVE", findings=1, verified=1)]
    out = {o["reviewer"]: o for o in ev.reviewer_outcomes({"verdicts": verdicts, "runs": [], "state": M.DONE,
                                                           "cancel_reason": ""}, False)}
    assert out["a"]["right"] and not out["a"]["missed_vs_peer"]
    invented = [_verdict("c", 0, "REQUEST_CHANGES", 0, findings=5, verified=0)]
    out = ev.reviewer_outcomes({"verdicts": invented, "runs": [], "state": M.DONE, "cancel_reason": ""}, False)
    assert out[0]["unfounded_alarm"] and not out[0]["right"]
    dismissed = [_verdict("d", 0, "REQUEST_CHANGES", 2, dismissed=1)]
    out = ev.reviewer_outcomes({"verdicts": dismissed, "runs": [], "state": M.DONE, "cancel_reason": ""}, False)
    assert out[0]["false_alarm"]


# -- difficulty --------------------------------------------------------------------------------------------------


def test_measured_difficulty_follows_the_published_steps_without_the_criteria():
    small = {"diff": {"files": 1, "added": 20, "deleted": 5, "paths": ["a.py"]}}
    middle = {"diff": {"files": 5, "added": 300, "deleted": 0, "paths": ["src/a.py"]}}
    large = {"diff": {"files": 12, "added": 900, "deleted": 10, "paths": ["src/nucleo/x.py"]}}
    assert ev.measured_band(small) == ("S", 0)
    assert ev.measured_band(middle) == ("M", 3)
    assert ev.measured_band(large, risky=["src/nucleo/**"]) == ("L", 6)
    assert ev.measured_band({"diff": None}) == (None, None)


def test_f8_documents_do_not_make_code_harder_and_a_documents_only_ticket_is_its_own_kind():
    mixed = {"group": "codigo", "diff": {"files": 2, "added": 520, "deleted": 0, "paths": ["a.py", "docs/adr/1.md"],
                                         "lines": [["a.py", 20, 0], ["docs/adr/1.md", 500, 0]]}}
    assert ev.measured_band(mixed) == ("S", 0) and ev.group_of(mixed) == "codigo"
    adr = {"group": "codigo", "diff": {"files": 1, "added": 450, "deleted": 0, "paths": ["docs/adr/0001.md"],
                                       "lines": [["docs/adr/0001.md", 450, 0]]}}           # one long ADR
    assert ev.group_of(adr) == "documentos" and ev.measured_band(adr) == ("M", 2)


# -- the decision rules --------------------------------------------------------------------------------------------


def test_the_wilson_interval_is_wide_with_few_tickets():
    lo, hi = ev.wilson(2, 2)
    assert hi == 1.0 and lo < 0.5
    assert ev.wilson(20, 20)[0] > 0.85


def test_f4_fisher_sees_a_drop_of_thirty_points_that_overlapping_intervals_hid():
    assert ev.fisher_worse(18, 20, 12, 20) == pytest.approx(0.0320, abs=0.002)
    assert ev.fisher_worse(18, 20, 17, 20) > 0.3


def test_non_inferiority_is_exact_and_sensible():
    assert ev.non_inferiority(28, 35, 27, 30) > 0.95
    assert ev.non_inferiority(28, 35, 10, 30) < 0.01
    assert ev.non_inferiority(10, 10, 5, 10) == ev.non_inferiority(10, 10, 5, 10)


def _row(label, mature, clean, cost, quality=1.0, rework=0, minutes=10.0, kinds=("real",), spread=0.0):
    r = ev.Row(label=label, papel=ev.AUTHOR, n=mature, mature=mature, clean_mature=clean, clean=clean, successes=clean,
               quality=[quality] * mature, rework=[rework] * mature, minutes=[minutes] * mature)
    r.cost = ev.Cost(cost * (1 - spread), cost * (1 + spread), set(kinds))
    return r


def test_the_table_only_speaks_when_the_numbers_allow_it():
    everyone = [_row("claude:opus@high", 5, 5, 30.0), _row("claude:sonnet@high", 6, 6, 10.0),
                _row("claude:haiku@low", 1, 0, 1.0)]       # F4: a row with too few tickets does not unlock verdicts
    ev.judge(everyone)
    assert [r.verdict[:11] for r in everyone[:2]] == ["nadie falla"] * 2

    # F4: a 5-of-5 does not take the reference from a 16-of-20
    rows = [_row("claude:opus@high", 20, 16, 200.0), _row("claude:haiku@low", 5, 5, 5.0)]
    ev.judge(rows)
    assert rows[0].verdict == "referencia" and rows[1].verdict == "sin diferencia clara"
    rows = [_row("claude:opus@high", 6, 5, 100.0), _row("claude:haiku@low", 5, 5, 5.0)]
    ev.judge(rows)
    assert rows[0].verdict.startswith("sin referencia aún")

    # F4: 12 of 20 against 18 of 20 is worse
    rows = [_row("claude:opus@high", 20, 18, 100.0), _row("claude:sonnet@low", 20, 12, 10.0)]
    ev.judge(rows)
    assert rows[1].verdict == "peor que la referencia"


def test_f4_as_good_and_cheaper_needs_quality_and_corrections_too():
    rows = [_row("claude:opus@high", 35, 32, 280.0), _row("claude:sonnet@low", 30, 26, 100.0, quality=0.5, rework=3)]
    ev.judge(rows)
    assert rows[0].verdict == "referencia" and rows[1].verdict == "sin diferencia clara"
    rows = [_row("claude:opus@high", 35, 32, 280.0), _row("claude:sonnet@low", 30, 26, 100.0)]
    ev.judge(rows)
    assert rows[1].verdict == "igual de bueno y más barato (coste real)"


def test_f1_cheaper_needs_a_real_saving_at_the_worst_edge_and_no_crawl():
    haiku = _row("claude:haiku@medium", 10, 10, 5.5, minutes=0.6)
    neon = _row("agy:gemini-4-neon@medium", 10, 10, 5.2, minutes=4.9, kinds=("estimado",), spread=0.15)
    assert ev.cheaper(neon, haiku) == (False, "no ahorra lo bastante")
    cheap_but_slow = _row("agy:gemini-4-neon@medium", 10, 10, 1.0, minutes=4.9, kinds=("estimado",), spread=0.15)
    assert ev.cheaper(cheap_but_slow, haiku) == (False, "demasiado lento")
    no_price = _row("agy:gemini-4-hydrogen@low", 10, 10, 0.0, minutes=0.5, kinds=("sin precio",))
    no_price.cost = ev.Cost(0.0, None, {"sin precio"})
    assert ev.cheaper(no_price, haiku) == (False, "coste sin cota")


def test_the_fingerprint_changes_with_any_parameter(monkeypatch):
    before = ev.fingerprint()
    monkeypatch.setitem(ev.PARAMS, "min_n", 4)
    assert ev.fingerprint() != before


def test_f9_a_revert_matches_short_and_long_hashes():
    assert ev._same_commit("abc1234", "abc1234def5678") and ev._same_commit("abc1234def5678", "abc1234")
    assert not ev._same_commit("", "abc") and not ev._same_commit("abc1235", "abc1234")


# -- the whole thing, from the mailbox -------------------------------------------------------------------------


@pytest.fixture
def proyecto(repo):
    (repo / "orq.toml").write_text("[project]\nname = \"juego\"\n", encoding="utf-8")
    profile = load_profile(repo)
    box = Mailbox(profile.state_dir / "mailbox")
    opus = AgentReq(engine="claude", model="opus", effort="high", role="autor")
    neon = ReviewReq(engine="agy", model="gemini-4-neon", effort="high", role="auditor")
    diff = {"files": 2, "added": 30, "deleted": 4, "paths": ["a.py", "b.py"], "lines": [["a.py", 20, 4], ["b.py", 10, 0]]}
    for n, (rounds, state, reason) in enumerate([(0, M.DONE, ""), (1, M.DONE, ""), (0, M.CANCELLED, "alcance"),
                                                  (0, M.CANCELLED, "calidad")], start=1):
        verdicts = [{"reviewer": "agy:gemini-4-neon@high", "mode": "blind_audit", "round": r,
                     "verdict": "REQUEST_CHANGES" if r < rounds else "APPROVE", "findings": 1, "verified": 1,
                     "items": [{"n": 1, "severity": "major" if r < rounds else "minor", "citation": "ok"}]}
                    for r in range(rounds + 1)]
        runs = []
        for r in range(rounds + 1):
            runs.append(_run("autor", "claude", "opus", "high", 1000 * n + 10 * r, 5, cost=2.0, rnd=r))
            runs.append(_run("auditor", "agy", "gemini-4-neon", "high", 1000 * n + 10 * r + 5, 3, 100_000, 10_000,
                             total_in=100_000, total_out=10_000, rnd=r))
        box.create(Ticket(id=f"T-00{n}", kind="implement", title="x", author=opus, reviews=[neon], state=state,
                          round=rounds, verdicts=verdicts, runs=runs, cancel_reason=reason, diff=diff,
                          difficulty="M", created_by="maestro", created_by_model="claude:opus@high",
                          history=[HistoryItem(state=state)]))
    # T-005 corrects T-001: its author did not get it right, and whoever approved it neither
    box.create(Ticket(id="T-005", kind="implement", title="arreglo", fixes=["T-001"], state=M.QUEUED))
    return repo


def test_the_evaluation_of_a_project_is_the_same_every_time(proyecto):
    profile = load_profile(proyecto)
    first = ev.evaluate([profile], cut_off=LATER, usage={}).as_dict()
    second = ev.evaluate([profile], cut_off=LATER, usage={}).as_dict()
    assert first == second and first["fingerprint"] == ev.fingerprint()

    authors = {r["label"]: r for r in first["cells"]["autor|codigo|S"]}
    opus = authors["claude:opus@high"]
    # T-001 was corrected later, T-002 accepted after one correction, T-004 discarded for quality; T-003 left out
    assert (opus["n"], opus["mature"], opus["successes"], opus["clean"]) == (3, 3, 1, 1)
    assert first["unscored"] == {"cancelado (alcance)": 1, "sin autor": 1}
    # 2 + 4 (two rounds) + 2 dollars of its own, and the reviewer's second round of T-002 (0.45 $ ± 15 %)
    assert opus["cost"] == [pytest.approx(8 + 0.45 * 0.85), pytest.approx(8 + 0.45 * 1.15)]
    assert opus["cost_kind"] == "estimado" and opus["verdict"].startswith("sin referencia aún")

    reviewers = {r["label"]: r for r in first["cells"]["revisor|revision|S"]}
    neon = reviewers["agy:gemini-4-neon@high"]
    # one per ticket: T-001 (approved what was corrected), T-002 (right), T-004 (approved what was discarded)
    assert (neon["n"], neon["clean_mature"], neon["false_approval"]) == (3, 1, 2)

    # the Maestro said M for tickets orq measured as S
    calibration = first["calibration"]["claude:opus@high"]
    assert calibration["pairs"] == 4 and calibration["agreement"] == 0.0 and calibration["bias"] == 1.0
    assert all(r["verdict"] in ("", "resumen: los veredictos van por banda") or r["verdict"].startswith("pocos")
               for r in first["cells"]["autor|codigo|todas"])


def test_a_turn_cut_while_it_waited_for_a_lock_is_neither_a_failure_nor_a_success_of_its_author(proyecto):
    profile = load_profile(proyecto)
    box = Mailbox(profile.state_dir / "mailbox")

    def opus() -> dict:
        cells = ev.evaluate([profile], cut_off=LATER, usage={}).as_dict()["cells"]
        return next(r for r in cells["autor|codigo|S"] if r["label"] == "claude:opus@high")

    before = opus()
    ticket = box.get("T-002")
    cut = _run("autor", "claude", "opus", "high", 1900, 60, cost=0.5, rnd=0, ok=None)
    cut.lock_wait_s = 3600
    ticket.runs.append(cut)
    box.save(ticket)
    after = opus()
    assert after["runs"] == before["runs"] + 1              # it is there, and changes nothing of how its author did
    for same in ("n", "successes", "clean", "quality", "rework", "minutes", "failed_runs"):
        assert after[same] == before[same], same


def test_recent_tickets_are_shown_but_not_judged(proyecto):
    now = ev.evaluate([load_profile(proyecto)], usage={}).as_dict()
    opus = {r["label"]: r for r in now["cells"]["autor|codigo|S"]}["claude:opus@high"]
    assert (opus["n"], opus["mature"]) == (3, 0) and opus["verdict"].startswith("pocos datos")


def test_orq_ranking_prints_the_method_and_its_fingerprint(proyecto, capsys):
    assert cli.main(["ranking", "-C", str(proyecto)]) == 0
    out = capsys.readouterr().out
    assert f"método {ev.METHOD} ({ev.fingerprint()})" in out
    assert "claude:opus@high" in out and "la sobreestima" in out and "dificultad S" in out
    assert cli.main(["ranking", "-C", str(proyecto), "--resumen"]) == 0
    assert "dificultad S" not in capsys.readouterr().out
    assert cli.main(["ranking", "-C", str(proyecto), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert "facts" not in data and data["method"] == ev.METHOD


def test_a_ticket_records_its_declared_difficulty_its_maestro_and_what_it_fixes(proyecto, monkeypatch, capsys):
    monkeypatch.setenv("ORQ_MODE", "maestro")
    monkeypatch.setenv("ORQ_MODEL", "agy:gemini-4-neon@high")
    assert cli.main(["ticket", "new", "-C", str(proyecto), "--kind", "research", "--title", "y", "--agent",
                     "claude:sonnet@low", "--brief", "lee", "--difficulty", "s", "--fixes", "t-002"]) == 0
    box = Mailbox(load_profile(proyecto).state_dir / "mailbox")
    made = [t for t in box.list() if t.title == "y"][0]
    assert made.difficulty == "S" and made.fixes == ["T-002"] and made.created_by_model == "agy:gemini-4-neon@high"
    with pytest.raises(SystemExit, match="sigue abierto"):
        cli.main(["ticket", "new", "-C", str(proyecto), "--kind", "research", "--title", "z", "--agent",
                  "claude:sonnet@low", "--brief", "lee", "--fixes", "T-005"])


def test_cancelling_says_why_and_the_maestro_must(proyecto, monkeypatch, capsys):
    monkeypatch.setenv("ORQ_MODE", "maestro")
    with pytest.raises(SystemExit, match="--reason"):
        cli.main(["ticket", "cancel", "T-005", "-C", str(proyecto)])
    assert cli.main(["ticket", "cancel", "T-005", "--reason", "duplicado", "-C", str(proyecto)]) == 0
    box = Mailbox(load_profile(proyecto).state_dir / "mailbox")
    assert box.get("T-005").cancel_reason == "duplicado" and "por duplicado" in capsys.readouterr().out
