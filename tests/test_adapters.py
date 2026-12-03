"""Parsers against streams captured from the real CLIs (Claude Code 2.1.329, agy 1.5.12)."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import fixture_cwd, fixture_lines

from orq.adapters import RunSpec, get_adapter
from orq.adapters.base import MODE_AUTHOR, MODE_MAESTRO, MODE_READONLY, describe_tool
from orq.core import events as E


def parse(engine: str, name: str):
    spec = RunSpec(agent_id="a", engine=engine, model="m", cwd=fixture_cwd(name))
    parser = get_adapter(engine).parser(spec)
    out = []
    for line in fixture_lines(name):
        out.extend(parser.feed(line))
    return out


def kinds(events):
    return [e.kind for e in events]


def test_claude_tools_and_result():
    events = parse("claude", "claude_tools_partials.ndjson")
    assert events[0].kind == E.INIT and events[0].data["session_id"]
    starts = [e.summary for e in events if e.kind == E.TOOL_START]
    assert starts == ["Read nota.txt", "Write salida.txt"]
    assert sum(1 for e in events if e.kind == E.TOOL_END) == 2
    assert [e.data["text"] for e in events if e.kind == E.TEXT] == ["LISTO"]
    assert any(e.kind == E.TEXT_DELTA for e in events)
    assert any(e.kind == E.RATE_LIMIT and "unifiedWindows" in e.data["info"] for e in events)
    result = [e for e in events if e.kind == E.RESULT][-1]
    assert result.data["ok"] and result.data["turns"] >= 1
    assert result.data["cost_usd"] > 0 and result.data["context_window"] > 0
    usage = [e for e in events if e.kind == E.USAGE]
    assert usage and usage[-1].data["context_tokens"] > 1000


def test_claude_permission_denial_is_reported():
    events = parse("claude", "claude_denial.ndjson")
    result = [e for e in events if e.kind == E.RESULT][-1]
    assert [d["tool"] for d in result.data["denials"]] == ["Write"]
    assert result.data["denials"][0]["what"] == "Write x.txt"


def test_claude_subagent_events_carry_their_parent():
    events = parse("claude", "claude_subagent.ndjson")
    start = [e for e in events if e.kind == E.SUBAGENT_START]
    assert len(start) == 1 and start[0].data["role"] == "Explore"
    tool_id = start[0].data["id"]
    inner = [e for e in events if e.parent == tool_id and e.kind == E.TOOL_START]
    assert len(inner) >= 2
    assert sum(1 for e in events if e.kind == E.PERMISSION_DENIED) == 2
    ends = [e for e in events if e.kind == E.SUBAGENT_END]
    assert len(ends) == 1 and ends[0].data["status"] == "completed"
    assert any(e.kind == E.SUBAGENT_PROGRESS for e in events)


def test_claude_two_turns_over_stdin():
    events = parse("claude", "claude_stdin_two_turns.ndjson")
    results = [e for e in events if e.kind == E.RESULT]
    assert [r.data["text"] for r in results] == ["uno", "dos"]
    assert len({r.data["session_id"] for r in results}) == 1


def test_agy_tools_and_result():
    events = parse("agy", "agy_tools.ndjson")
    assert events[0].kind == E.INIT and events[0].data["model"] == "gemini-3.8-flash-low"
    starts = [e.summary for e in events if e.kind == E.TOOL_START]
    assert starts == ["Read nota.txt", "Write salida2.txt"]
    assert [e.data["text"] for e in events if e.kind == E.TEXT][-1].startswith("LISTO")
    result = events[-1]
    assert result.kind == E.RESULT and result.data["ok"] and result.data["output_tokens"] > 0


def test_agy_error_and_two_turns():
    bad = parse("agy", "agy_error_bad_input.ndjson")
    assert bad[-1].kind == E.RESULT and not bad[-1].data["ok"]
    two = [e for e in parse("agy", "agy_stdin_two_turns.ndjson") if e.kind == E.RESULT]
    assert [r.data["text"] for r in two] == ["uno", "dos"]


def test_garbage_lines_do_not_break_the_parser():
    for engine in ("claude", "agy"):
        parser = get_adapter(engine).parser(RunSpec(agent_id="a", engine=engine, model="m", cwd=Path(".")))
        assert parser.feed("") == []
        assert parser.feed("no es json")[0].kind == E.STDERR
        assert parser.feed('{"type": "algo_nuevo"}') == []
        assert parser.feed("[1, 2]") == []


def test_claude_argv_by_mode(tmp_path):
    adapter = get_adapter("claude")
    base = dict(agent_id="a", engine="claude", model="opus", effort="high", cwd=tmp_path)
    ro = adapter.build_argv(RunSpec(**base, mode=MODE_READONLY, json_schema={"type": "object"}, max_turns=9))
    assert ro[ro.index("--permission-mode") + 1] == "dontAsk"
    assert ro[ro.index("--tools") + 1] == "Read,Grep,Glob"
    assert "--json-schema" in ro and ro[ro.index("--max-turns") + 1] == "9"
    assert ro[ro.index("--permission-prompts") + 1] == "none"
    author = adapter.build_argv(RunSpec(**base, mode=MODE_AUTHOR, resume="abc", allowed_tools=["Bash(git add*)"]))
    assert author[author.index("--permission-mode") + 1] == "acceptEdits"
    assert author[author.index("--resume") + 1] == "abc" and "Bash(git add*)" in author
    maestro = adapter.build_argv(RunSpec(**base, mode=MODE_MAESTRO, system_append="hola"))
    assert "Bash(orq *)" in maestro and "Write" in maestro[maestro.index("--disallowedTools"):]
    assert "--dangerously-skip-permissions" not in " ".join(ro + author + maestro)


def test_agy_argv_and_messages(tmp_path):
    adapter = get_adapter("agy")
    argv = adapter.build_argv(RunSpec(agent_id="a", engine="agy", model="gemini-4-neon", effort="high", cwd=tmp_path,
                                      mode=MODE_AUTHOR, timeout_s=90, resume="conv"))
    assert argv[argv.index("--model") + 1] == "gemini-4-neon-high"
    assert "--mode" not in argv        # Auto mode: the only one where an author can run git on Windows
    assert argv[argv.index("--print-timeout") + 1] == "90s" and argv[argv.index("--conversation") + 1] == "conv"
    readonly = adapter.build_argv(RunSpec(agent_id="a", engine="agy", model="gemini-4-neon-high", cwd=tmp_path, mode=MODE_READONLY))
    assert "--mode" not in readonly
    # agy asks for nothing in print mode: a reviewer is held back by deny rules for this session only.
    assert '"command(*)"' in readonly[readonly.index("--settings") + 1]
    assert '"write_file(*)"' in readonly[readonly.index("--settings") + 1]
    maestro = adapter.build_argv(RunSpec(agent_id="a", engine="agy", model="gemini-4-neon-high", cwd=tmp_path, mode=MODE_MAESTRO))
    rules = maestro[maestro.index("--settings") + 1]
    assert '"write_file(*)"' in rules and "command" not in rules      # it still has to run `orq`
    # an author gets explicit command rules (agy denies every command without one in headless mode),
    # never a blanket approval
    author_rules = json.loads(argv[argv.index("--settings") + 1])["permissions"]
    assert "command(regex:^git push.*)" in author_rules["deny"] and "command(*)" not in author_rules["allow"]
    assert "--dangerously-skip-permissions" not in argv + readonly + maestro
    assert '"event": "user"' in adapter.user_message("hola")
    assert '"type": "user"' in get_adapter("claude").user_message("hola")


def test_describe_tool(tmp_path):
    inside = str(tmp_path / "src" / "a.py")
    assert describe_tool("Edit", {"file_path": inside}, tmp_path) == "Edit src/a.py"
    assert describe_tool("Bash", {"command": "npm test"}, tmp_path) == "Bash: npm test"
    assert describe_tool("Grep", {"pattern": "foo", "path": inside}, tmp_path) == 'Grep "foo" en src/a.py'
    assert describe_tool("run_command", {"CommandLine": "git status"}, tmp_path) == "Cmd: git status"
    assert describe_tool("Agent", {"subagent_type": "Explore", "description": "contar"}, tmp_path) == "Subagente Explore: contar"
    assert describe_tool("mcp__rea__open_binary", {}, tmp_path) == "MCP rea.open_binary"
