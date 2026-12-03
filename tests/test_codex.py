"""OpenAI through the Codex CLI: command line, events, and a ticket written by it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from orq.adapters import RunSpec, get_adapter
from orq.adapters.base import MODE_AUTHOR, MODE_MAESTRO, MODE_READONLY
from orq.config import MaestroSpec
from orq.core import events as E
from orq.core.labs import lab_of

EVENTS = [
    {"type": "thread.started", "thread_id": "0199a213-81c0-7800-8aa1-bbab2a035a53"},
    {"type": "turn.started"},
    {"type": "item.completed", "item": {"id": "item_0", "type": "reasoning", "text": "Mirar calc.py"}},
    {"type": "item.started", "item": {"id": "item_1", "type": "command_execution", "command": "git status",
                                      "aggregated_output": "", "status": "in_progress"}},
    {"type": "item.completed", "item": {"id": "item_1", "type": "command_execution", "command": "git status",
                                        "aggregated_output": "On branch orq/t-001\n", "exit_code": 0, "status": "completed"}},
    {"type": "item.completed", "item": {"id": "item_2", "type": "file_change", "status": "completed",
                                        "changes": [{"path": "src/calc.py", "kind": "update"}]}},
    {"type": "item.started", "item": {"id": "item_3", "type": "command_execution", "command": "git push origin HEAD",
                                      "status": "in_progress"}},
    {"type": "item.completed", "item": {"id": "item_3", "type": "command_execution", "command": "git push origin HEAD",
                                        "aggregated_output": "fatal", "exit_code": 128, "status": "failed"}},
    {"type": "item.completed", "item": {"id": "item_4", "type": "agent_message", "text": "{\"verdict\": \"APPROVE\"}"}},
    {"type": "turn.completed", "usage": {"input_tokens": 24763, "cached_input_tokens": 24448, "output_tokens": 122,
                                         "reasoning_output_tokens": 64}},
]


def test_codex_command_line(tmp_path):
    adapter = get_adapter("codex")
    author = adapter.build_argv(RunSpec(agent_id="a", engine="codex", model="codex", effort="max", cwd=tmp_path,
                                        mode=MODE_AUTHOR, add_dirs=[tmp_path / ".git"]))
    assert author[author.index("exec") + 1] == "--json" and author[-1] == "-"
    assert 'sandbox_mode="workspace-write"' in author and 'approval_policy="never"' in author
    assert 'model_reasoning_effort="xhigh"' in author and not any(a.startswith("model=") for a in author)
    assert author[author.index("--add-dir") + 1] == str(tmp_path / ".git")
    assert "--dangerously-bypass-approvals-and-sandbox" not in author
    review = adapter.build_argv(RunSpec(agent_id="b", engine="codex", model="gpt-6.1-sol", cwd=tmp_path, mode=MODE_READONLY,
                                        json_schema={"type": "object"}))
    assert 'sandbox_mode="read-only"' in review and 'model="gpt-6.1-sol"' in review
    schema = Path(review[review.index("--output-schema") + 1])
    assert json.loads(schema.read_text(encoding="utf-8")) == {"type": "object"}
    again = adapter.build_argv(RunSpec(agent_id="c", engine="codex", model="codex", cwd=tmp_path, resume="abc"))
    assert again[again.index("exec") + 1] == "resume" and again[-2:] == ["abc", "-"]
    with pytest.raises(ValueError):
        adapter.build_argv(RunSpec(agent_id="d", engine="codex", model="codex", cwd=tmp_path, mode=MODE_MAESTRO))
    assert getattr(adapter, "closes_input_after_prompt", False)
    env = adapter.environment({"OPENAI_API_KEY": "sk-x", "PATH": "p"})
    assert "OPENAI_API_KEY" not in env and env["PATH"] == "p"


def test_codex_events_become_orqs_events(tmp_path):
    parser = get_adapter("codex").parser(RunSpec(agent_id="a", engine="codex", model="codex", cwd=tmp_path,
                                                 json_schema={"type": "object"}))
    out = [ev for line in EVENTS for ev in parser.feed(json.dumps(line))]
    kinds = [ev.kind for ev in out]
    assert kinds[0] == E.INIT and out[0].data["session_id"].startswith("0199a213")
    starts = [ev for ev in out if ev.kind == E.TOOL_START]
    ends = [ev for ev in out if ev.kind == E.TOOL_END]
    assert [s.summary for s in starts] == ["git status", "edita src/calc.py", "git push origin HEAD"]
    assert [e.data["is_error"] for e in ends] == [False, False, True]
    result = out[-1]
    assert result.kind == E.RESULT and result.data["ok"] and result.data["structured"] == {"verdict": "APPROVE"}
    assert result.data["session_id"].startswith("0199a213") and result.data["input_tokens"] == 24763
    assert result.data["cache_read_tokens"] == 24448
    failed = parser.feed(json.dumps({"type": "turn.failed", "error": {"message": "usage limit reached"}}))
    assert failed[-1].kind == E.RESULT and not failed[-1].data["ok"] and "usage limit" in failed[-1].data["error"]


def test_codex_is_an_openai_engine_for_tickets_but_not_a_maestro_yet():
    spec = MaestroSpec.parse("codex:codex@high")
    assert spec.engine == "codex" and lab_of(spec.model) == "openai"
