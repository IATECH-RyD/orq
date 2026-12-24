"""What each engine is told an agent of a ticket never runs, read from the command line it is launched with: a
second line behind ``orq``'s own refusal (core/caller.py), which goes by ORQ_MODE and the folder of the caller."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from orq.adapters import RunSpec, get_adapter
from orq.adapters.base import MODE_AUTHOR, MODE_MAESTRO, MODE_READONLY

CLOSED = ("ticket alcance", "ticket criterios", "ticket tiempo", "publicar")


def argv_of(engine: str, mode: str, **options) -> list[str]:
    spec = RunSpec(agent_id="a", engine=engine, model="haiku" if engine == "claude" else "neon", cwd=Path("."),
                   mode=mode, **options)
    return get_adapter(engine).build_argv(spec)


def denied_by_agy(argv: list[str]) -> list[str]:
    return json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"]


@pytest.mark.parametrize("command", CLOSED)
@pytest.mark.parametrize("mode", (MODE_AUTHOR, MODE_READONLY))
def test_claude_closes_it_to_author_and_reviewer(mode, command):
    argv = argv_of("claude", mode)
    denied = argv[argv.index("--disallowedTools") + 1:]
    assert f"Bash(orq {command}*)" in denied and f"PowerShell(orq {command}*)" in denied


@pytest.mark.parametrize("command", CLOSED)
@pytest.mark.parametrize("mode, options", ((MODE_AUTHOR, {}), (MODE_READONLY, {"read_hook": True})))
def test_agy_closes_it_to_author_and_reviewer(mode, options, command):
    assert f"command(regex:^orq {command}.*)" in denied_by_agy(argv_of("agy", mode, **options))


def test_agy_reviewer_without_the_read_hook_runs_no_command_at_all():
    assert "command(*)" in denied_by_agy(argv_of("agy", MODE_READONLY))


@pytest.mark.parametrize("ask_host", (False, True))
@pytest.mark.parametrize("engine", ("claude", "agy"))
def test_the_maestro_is_not_denied_them(engine, ask_host):
    line = " ".join(argv_of(engine, MODE_MAESTRO, ask_host=ask_host))
    for command in CLOSED:
        assert f"orq {command}" not in line
