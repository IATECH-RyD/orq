"""What a Claude run costs: the session total Claude reports minus what the session had cost before.

Measured on Claude Code 2.1.333 (2026-12-01): three equal turns of one session, the second and third with
``--resume``, reported ``total_cost_usd`` 0.0035, 0.0064 and 0.0068, and output tokens 5, 9 and 13 in
``modelUsage``; ``usage`` alone was the last turn. Two turns in one process: 0.0024 and 0.0047.
"""

from __future__ import annotations

import json
import sqlite3

from orq import paths
from orq.adapters import RunSpec, get_adapter
from orq.adapters.claude import run_cost
from orq.config import load_profile
from orq.core import costes, events as E, models as M
from orq.core.hub import Hub
from orq.core.usage import UsageDB


def result_line(total: float, session: str = "s-1") -> str:
    return json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok", "session_id": session,
                       "num_turns": 1, "total_cost_usd": total, "usage": {"input_tokens": 2, "output_tokens": 4},
                       "modelUsage": {"claude-x": {"contextWindow": 1000000}}})


def test_a_run_costs_the_session_total_minus_what_the_session_had_cost():
    assert run_cost(19.75, 16.50) == 3.25
    assert run_cost(0.0035, 0.0) == 0.0035
    # a total below the last one is a session that started over: all of it is this run's
    assert run_cost(1.5, 20.0) == 1.5


def test_the_claude_parser_gives_this_runs_share_and_keeps_the_total(tmp_path):
    spec = RunSpec(agent_id="a", engine="claude", model="opus", cwd=tmp_path, resume="s-1", cost_before=16.50)
    events = get_adapter("claude").parser(spec).feed(result_line(19.75))
    result = [e for e in events if e.kind == E.RESULT][0]
    assert result.data["cost_usd"] == 3.25 and result.data["cost_total_usd"] == 19.75
    assert "$3.250" in result.summary


def test_the_usage_database_knows_the_last_total_of_a_session():
    db = UsageDB()
    assert db.session_total("s-1") == 0.0 and db.session_total(None) == 0.0
    # written before orq kept the total: the cost was the session total
    db.record(engine="claude", session_id="s-1", cost_usd=11.25, ts=100.0)
    assert db.session_total("s-1") == 11.25
    db.record(engine="claude", session_id="s-1", cost_usd=5.25, cost_total=16.50, ts=200.0)
    # a run that reported nothing (stopped before its result) does not reset what the session had cost
    db.record(engine="claude", session_id="s-1", cost_usd=0.0, ts=300.0)
    assert db.session_total("s-1") == 16.50
    assert db.session_total("otra") == 0.0


def test_the_hub_hands_a_resumed_claude_session_what_it_had_cost(repo):
    hub = Hub(load_profile(repo))
    hub.usage.record(engine="claude", session_id="s-1", cost_usd=5.25, cost_total=16.50)
    assert hub.session_total("s-1") == 16.50
    # a result seen in this session counts at once, before its run is written down
    hub.emit(E.Ev(E.RESULT, "turno", {"ok": True, "session_id": "s-1", "cost_usd": 3.25, "cost_total_usd": 19.75},
                  agent_id="M"))
    assert hub.session_total("s-1") == 19.75


def _legacy(tmp_path):
    """T-006 as it was saved: three runs of one author session, each with the session total as its cost."""
    home = paths.data_dir()
    db = UsageDB()
    for ts, total in ((100.0, 11.25), (200.0, 16.50), (300.0, 19.75)):
        db.record(engine="claude", session_id="s-006", cost_usd=total, ts=ts)
    db.record(engine="agy", session_id="g-1", cost_usd=0.0, ts=150.0)
    db.record(engine="claude", session_id=None, cost_usd=2.0, ts=160.0)
    folder = home / "state" / "mi-juego-0123abcd" / "mailbox"
    folder.mkdir(parents=True)
    ticket = M.Ticket(id="T-006", title="ADR-0001", brief="b")
    for ts, total in ((100.0, 11.25), (200.0, 16.50), (300.0, 19.75)):
        ticket.runs.append(M.RunRecord(agent_id="a", role="autor", engine="claude", model="opus", session_id="s-006",
                                       started=ts, cost_usd=total))
    ticket.runs.append(M.RunRecord(agent_id="r", role="revisor", engine="agy", model="gemini-4-neon", started=150.0))
    (folder / "T-006.json").write_text(ticket.model_dump_json(indent=2), encoding="utf-8")
    return home, folder / "T-006.json"


def test_the_old_costs_are_shown_fixed_and_changed_only_when_asked(tmp_path):
    home, path = _legacy(tmp_path)
    saved = path.read_text(encoding="utf-8")
    report = costes.recompute(home)
    assert report.usage_rows == 3 and round(report.usage_after, 2) == 19.75
    [fix] = report.tickets
    assert fix.ticket == "T-006" and fix.project == "mi-juego" and round(fix.before, 2) == 47.50
    assert round(fix.after, 2) == 19.75
    assert path.read_text(encoding="utf-8") == saved          # nothing written without aplicar
    assert "orq doctor --costes --aplicar" in costes.render(report, applied=False)

    report = costes.recompute(home, apply=True)
    ticket = M.Ticket.model_validate_json(path.read_text(encoding="utf-8"))
    assert [round(r.cost_usd, 2) for r in ticket.runs] == [11.25, 5.25, 3.25, 0.0]
    assert [r.cost_total_usd for r in ticket.runs[:3]] == [11.25, 16.50, 19.75]
    assert any(p.name.startswith("usage.sqlite.bak-costes-") for p in report.backups)
    assert (path.parent.parent / "backups").is_dir()
    with sqlite3.connect(home / "usage.sqlite") as db:
        rows = list(db.execute("SELECT round(cost_usd, 2), cost_total FROM runs WHERE session_id = 's-006' ORDER BY ts"))
    assert rows == [(11.25, 11.25), (5.25, 16.50), (3.25, 19.75)]
    # a resumed session now counts from the right total
    assert UsageDB().session_total("s-006") == 19.75

    # twice changes nothing more
    again = costes.recompute(home, apply=True)
    assert not again.changed and "ya están bien" in costes.render(again, applied=True)
