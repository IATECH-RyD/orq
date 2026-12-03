"""Local models through Ollama: a third engine with no quota, capped by the graphics card."""

from __future__ import annotations

import time

import pytest
from conftest import fake_argv, fixture_lines

from orq.adapters import RunSpec, get_adapter
from orq.adapters import ollama as local
from orq.adapters.base import MODE_AUTHOR, MODE_MAESTRO, MODE_READONLY
from orq.config import MaestroSpec, load_profile
from orq.core import events as E, models as M
from orq.core.catalog import model_tag, ollama_choices
from orq.core.hub import Hub
from orq.core.labs import ALIBABA, GOOGLE, badge, lab_of
from orq.core.models import AgentReq, ReviewReq, Ticket
from orq.core.quota import POOL_LOCAL, QuotaBoard, pool_for
from orq.core.review import lab_rule_violation
from orq.core.scheduler import Scheduler
from orq.tui import render


def test_spec_and_lab_of_a_local_model():
    spec = MaestroSpec.parse("ollama:qwen3.8:27b@medium")      # the model name has its own colon
    assert (spec.engine, spec.model, spec.effort) == ("ollama", "qwen3.8:27b", "medium")
    assert spec.lab == ALIBABA and badge(spec.lab) == "[Q]"
    assert model_tag("qwen3.8:27b", "medium") == "qwen3.8:27b medium"
    # A third lab: Qwen may review what Claude or Gemini wrote, but not what another Qwen wrote.
    assert lab_rule_violation("opus", "qwen3.8:27b") is None
    assert lab_rule_violation("gemini-4-neon-high", "qwen3.8:27b") is None
    assert lab_rule_violation("qwen3:8b", "qwen3.8:27b")
    # Running locally does not change who trained a model: Gemma is Google's, like Gemini.
    assert lab_of("gemma3:27b") == GOOGLE and lab_rule_violation("gemini-4-neon-high", "gemma3:27b")


def test_argv_runs_claude_code_bare_with_only_the_tools_each_role_needs(tmp_path, monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("ORQ_OLLAMA_URL", raising=False)
    adapter = get_adapter("ollama")
    base = dict(agent_id="a", engine="ollama", model="qwen3.8:27b", effort="medium", cwd=tmp_path)
    reader = adapter.build_argv(RunSpec(**base, mode=MODE_READONLY, json_schema={"type": "object"}, max_budget_usd=3))
    assert "--bare" in reader and reader[reader.index("--model") + 1] == "qwen3.8:27b"
    assert reader[reader.index("--tools") + 1] == "Read,Grep,Glob"
    assert reader[reader.index("--permission-mode") + 1] == "dontAsk" and "--json-schema" in reader
    assert "--max-budget-usd" not in reader                       # nothing is billed, so there is no budget
    author = adapter.build_argv(RunSpec(**base, mode=MODE_AUTHOR, resume="s1", allowed_tools=["Bash(git commit*)"]))
    assert "Edit" in author[author.index("--tools") + 1] and "Bash(git commit*)" in author
    assert author[author.index("--permission-mode") + 1] == "acceptEdits" and author[author.index("--resume") + 1] == "s1"
    maestro = adapter.build_argv(RunSpec(**base, mode=MODE_MAESTRO))
    assert "Edit" not in maestro[maestro.index("--tools") + 1] and "Bash(orq *)" in maestro
    assert "--dangerously-skip-permissions" not in reader + author + maestro

    env = adapter.environment({"CLAUDECODE": "1", "ANTHROPIC_API_KEY": "sk-real", "PATH": "x"})
    assert env["ANTHROPIC_BASE_URL"] == "http://localhost:11434" and env["ANTHROPIC_API_KEY"] == "ollama"
    assert "CLAUDECODE" not in env and env["PATH"] == "x"         # the real key never reaches the local server
    monkeypatch.setenv("OLLAMA_HOST", "0.0.0.0:11500")
    assert local.server_url() == "http://localhost:11500"


def test_result_of_a_local_run_costs_nothing_and_reports_the_real_context(tmp_path, monkeypatch):
    local._context_cache.clear()
    monkeypatch.setattr(local, "get_json", lambda path, **kw: {"models": [{"name": "qwen3.8:27b", "context_length": 32768}]})
    parser = get_adapter("ollama").parser(RunSpec(agent_id="a", engine="ollama", model="qwen3.8:27b", cwd=tmp_path))
    events = [ev for line in fixture_lines("claude_simple.ndjson") for ev in parser.feed(line)]
    result = [e for e in events if e.kind == E.RESULT][-1]
    assert result.data["ok"] and result.data["cost_usd"] == 0.0 and result.data["context_window"] == 32768
    assert "local" in result.summary and "$" not in result.summary


def test_local_models_have_no_quota_but_share_one_card(repo):
    assert pool_for("ollama", "qwen3.8:27b") == POOL_LOCAL
    board = QuotaBoard(persist=False)
    board.update_claude({"overageStatus": "rejected",
                         "unifiedWindows": {"five_hour": {"utilization": 1.0, "resetsAt": time.time() + 600, "status": "rejected"}}})
    assert not board.can_dispatch("claude", "opus")[0]
    assert board.can_dispatch("ollama", "qwen3.8:27b")[0]        # an exhausted cloud window does not stop local work
    board.has_local()
    assert "Local sin límite" in render.quota_lines(board)[1].plain

    hub = Hub(load_profile(repo))
    assert hub.can_launch("ollama", "qwen3.8:27b") == (True, "")
    view = hub.fleet.register("a", role="autor", engine="ollama", model="qwen3.8:27b")
    view.set_state("PENSANDO")
    ok, why = hub.can_launch("ollama", "llama3.3:70b")           # another lab, same graphics card
    assert not ok and "locales" in why
    assert hub.can_launch("claude", "opus")[0] and hub.can_launch("agy", "gemini-4-neon-high")[0]
    hub.profile.limits.max_local_agents = 2
    assert hub.can_launch("ollama", "llama3.3:70b")[0]


def test_only_local_models_that_can_call_tools_are_offered(monkeypatch):
    def answer(path, timeout=2.0, payload=None):
        if path == "/api/tags":
            return {"models": [
                {"name": "qwen3.8:27b", "size": 17.7e9, "details": {"parameter_size": "27.3B", "quantization_level": "Q4_K_M"}},
                {"name": "viejo:7b", "size": 4e9, "details": {"parameter_size": "7B"}},
                {"name": "simple:8b", "size": 5e9, "details": {}}]}
        return {"qwen3.8:27b": {"capabilities": ["completion", "tools", "thinking"]},
                "viejo:7b": {"capabilities": ["completion"]},
                "simple:8b": {"capabilities": ["completion", "tools"]}}[payload["model"]]

    monkeypatch.setattr(local, "get_json", answer)
    choices = ollama_choices()
    assert [c.model for c in choices] == ["qwen3.8:27b", "simple:8b"]
    assert choices[0].efforts == ["low", "medium", "high", "xhigh"] and choices[1].efforts == []
    assert choices[0].label == "local · 27.3B Q4_K_M 16 GB" and choices[0].resolve("high") == "qwen3.8:27b"
    monkeypatch.setattr(local, "get_json", lambda *a, **k: None)
    assert ollama_choices() == []                                 # no server, no local models, no error


async def test_local_reviewer_and_author_go_through_the_same_pipelines(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", '{"verdict": "APPROVE", "summary": "bien", "findings": []}')
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author", "auditor": "verdict"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="local escribe, Gemini revisa",
                              author=AgentReq(engine="ollama", model="qwen3.8:27b", effort="medium", role="autor"),
                              reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")]))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and final.labs_line() == "[Q] > [G]"
    assert [(r.engine, r.ok) for r in final.runs] == [("ollama", True), ("agy", True)]
    # The same model may not audit its own lab's work.
    hub.mailbox.create(Ticket(id="T-002", kind="audit_only", title="x", target="HEAD", reviewed_model="qwen3:8b",
                              reviews=[ReviewReq(engine="ollama", model="qwen3.8:27b")]))
    rejected = await scheduler.run_ticket("T-002")
    assert rejected.state == M.FAILED and "mismo laboratorio" in rejected.result_summary
    await hub.stop_all()
