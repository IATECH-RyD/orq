"""On --resume, Claude Code answers the notice of a background command the last session left unfinished with
an empty ``result`` BEFORE it reads orq's message (measured on 2.1.341). That result is not the answer (T-035)."""

from __future__ import annotations

import json

from orq.adapters import RunSpec
from orq.adapters.claude import ClaudeParser
from orq.core import events as E
from orq.core.runner import AgentRun

SESSION = "sesion-1"

#: the measured stream, trimmed: notice, title, init, the notice's empty result, init, status
NOTICE_LINES = [
    {"type": "system", "subtype": "task_notification", "task_id": "bn3mxib56", "tool_use_id": "toolu_01x",
     "status": "stopped", "reason": "unfinished_at_resume",
     "summary": "Background shell command didn_t finish before the previous session ended"},
    {"type": "system", "subtype": "session_title_changed", "session_id": SESSION},
    {"type": "system", "subtype": "init", "session_id": SESSION, "model": "opus", "tools": []},
    {"type": "result", "subtype": "success", "is_error": False, "num_turns": 0, "result": "", "duration_ms": 161,
     "duration_api_ms": 0, "total_cost_usd": 5.53, "origin": {"kind": "task-notification"},
     "queued_turn_count": 0, "result_index": 0, "model_usage_since_last_result": {}, "session_id": SESSION},
    {"type": "system", "subtype": "init", "session_id": SESSION, "model": "opus", "tools": []},
    {"type": "system", "subtype": "status", "status": "requesting"},
]

#: the real turn that answers orq's message, and its final result
TURN_LINES = [
    {"type": "assistant", "session_id": SESSION,
     "message": {"content": [{"type": "text", "text": "Me pongo con ello."}]}},
    {"type": "result", "subtype": "success", "is_error": False, "num_turns": 7, "result": "Hecho: el informe.",
     "duration_ms": 90000, "total_cost_usd": 5.93, "session_id": SESSION, "usage": {"output_tokens": 10}},
]


class Alive:
    running = True


def fed(run: AgentRun, lines: list[dict]) -> None:
    for obj in lines:
        run._on_stdout(json.dumps(obj))


async def test_the_notice_result_on_resume_is_not_the_answer_to_orqs_message(tmp_path):
    seen = []
    spec = RunSpec(agent_id="a", engine="claude", model="opus", cwd=tmp_path, resume=SESSION)
    spec.cost_before = 5.75                              # what the session had cost before this run
    run = AgentRun(spec, seen.append)
    run._proc = Alive()
    run._pending = 1                                     # orq's message, sent

    fed(run, NOTICE_LINES)
    assert run.busy and not run._turn_done.is_set()
    assert run._linger is None                           # the process is not closed nor reaped
    assert run.outcome.results == 0 and run.outcome.text == "" and run.outcome.cost_usd == 0
    assert not any(e.kind == E.RESULT for e in seen)     # nothing downstream takes it for a reply
    assert any(e.kind == E.STATUS and e.data.get("origin") == "task-notification" for e in seen)

    fed(run, TURN_LINES)
    try:
        assert run._turn_done.is_set() and run._linger is not None
        o = run.outcome
        assert o.ok and o.text == "Hecho: el informe." and o.results == 1
        assert o.turns == 7
        # the process's counter started at the notice's 5.53, not at the 5.75 orq knew: this run cost 0.40
        assert abs(o.cost_usd - 0.40) < 1e-6
    finally:
        run._linger.cancel()


async def test_a_notice_result_with_nothing_pending_leaves_an_open_session_free(tmp_path):
    """The Maestro between turns: a background task's notice result still ends whatever it opened."""
    spec = RunSpec(agent_id="maestro", engine="claude", model="opus", cwd=tmp_path, keep_open=True)
    run = AgentRun(spec, lambda ev: None)
    run._proc = Alive()
    assert run._pending == 0
    fed(run, NOTICE_LINES)
    assert not run.busy and run._turn_done.is_set()
    assert run.outcome.results == 1
    assert run._linger is None                           # an open session is never reaped


def test_the_parser_names_the_origin_and_counts_the_notice_as_free():
    spec = RunSpec(agent_id="a", engine="claude", model="opus", cwd=".")
    spec.cost_before = 5.75
    parser = ClaudeParser(spec)
    notice = [ev for obj in NOTICE_LINES for ev in parser.feed(json.dumps(obj)) if ev.kind == E.RESULT][0]
    assert notice.data["origin"] == "task-notification" and notice.data["cost_usd"] == 0
    real = [ev for obj in TURN_LINES for ev in parser.feed(json.dumps(obj)) if ev.kind == E.RESULT][0]
    assert real.data["origin"] == "" and abs(real.data["cost_usd"] - 0.40) < 1e-6


def test_a_notice_above_what_was_known_does_not_move_the_start():
    """A notice that answers a task finished mid-session may have cost: the run still counts from before it."""
    spec = RunSpec(agent_id="a", engine="claude", model="opus", cwd=".")
    spec.cost_before = 1.0
    parser = ClaudeParser(spec)
    obj = dict(NOTICE_LINES[3], total_cost_usd=1.5)
    (ev,) = parser.feed(json.dumps(obj))
    assert abs(ev.data["cost_usd"] - 0.5) < 1e-6 and parser.cost_before == 1.0


#: a turn Claude Code opens on its own for a background task that ended: the model works and answers
NOTICE_TURN_LINES = [
    {"type": "assistant", "session_id": SESSION,
     "message": {"content": [{"type": "text", "text": "La orden terminó; reviso su salida."}]}},
    {"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "result": "La orden acabó bien.",
     "duration_ms": 4000, "total_cost_usd": 6.10, "origin": {"kind": "task-notification"}, "session_id": SESSION},
]


async def test_a_notice_turn_of_a_free_open_session_ends_like_any_turn(tmp_path):
    """The Maestro is free, a background command of its own ends and Claude Code opens a turn for it: the
    model works and answers. Its result has a notice's origin but is a real turn: the session is free again
    and the answer reaches whoever listens."""
    seen = []
    spec = RunSpec(agent_id="maestro", engine="claude", model="opus", cwd=tmp_path, keep_open=True)
    run = AgentRun(spec, seen.append)
    run._proc = Alive()
    fed(run, NOTICE_TURN_LINES[:1])
    assert run.busy                                      # its first activity opened a turn orq did not count
    fed(run, NOTICE_TURN_LINES[1:])
    assert not run.busy and run._turn_done.is_set()
    assert run.outcome.text == "La orden acabó bien." and run.outcome.turns == 2
    assert [e.data.get("text") for e in seen if e.kind == E.RESULT] == ["La orden acabó bien."]


async def test_a_notice_answered_with_its_own_turn_while_a_message_waits_ends_that_turn(tmp_path):
    """A notice that comes while orq's message waits and that Claude Code answers with a turn of its own."""
    spec = RunSpec(agent_id="maestro", engine="claude", model="opus", cwd=tmp_path, keep_open=True)
    run = AgentRun(spec, lambda ev: None)
    run._proc = Alive()
    run._pending = 1
    fed(run, NOTICE_TURN_LINES)
    assert not run.busy and run.outcome.text == "La orden acabó bien." and run.outcome.results == 1
