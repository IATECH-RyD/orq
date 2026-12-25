"""agy's hook is a new Python process per tool call: a call decided without asking must not load what is slow to
import (pydantic, asyncio, the configuration), and one that cannot load it must still be refused."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

HEAVY = ("asyncio", "pydantic", "orq.config", "orq.core.context", "orq.core.mailbox", "orq.core.models")
SHELL = "PowerShell" if sys.platform == "win32" else "Bash"

#: runs the hook as agy does (``-m orq.core.agy_hook``) and says on stderr which modules it ended up loading
_RUN = """
import json, runpy, sys
for name in json.loads(sys.argv.pop(1)):
    sys.modules[name] = None        # importing it fails
try:
    runpy.run_module("orq.core.agy_hook", run_name="__main__", alter_sys=True)
finally:
    sys.stderr.write(json.dumps([m for m, loaded in sys.modules.items() if loaded is not None]))
"""


def _python(*argv: str, stdin: bytes = b"") -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ORQ_")}
    return subprocess.run([sys.executable, *argv], input=stdin, capture_output=True, timeout=60, env=env)


def _hook(tmp_path, mode: str, name: str, args: dict, broken: tuple[str, ...] = ()) -> tuple[dict | None, set[str]]:
    copy = tmp_path / "copia"
    copy.mkdir(exist_ok=True)
    conf = tmp_path / "conf.json"
    conf.write_text(json.dumps({"state": str(tmp_path / "estado"), "agent": "T-1-autor", "model": "m", "ticket": "T-1",
                                "allowed": [f"{SHELL}(git status*)"], "denied": []}), encoding="utf-8")
    payload = json.dumps({"cwd": str(copy), "toolCall": {"name": name, "args": args}}).encode()
    done = _python("-c", _RUN, json.dumps(broken), mode, str(conf), stdin=payload)
    assert done.returncode == 0, done.stderr.decode(errors="replace")[-2000:]
    return (json.loads(done.stdout) if done.stdout else None), set(json.loads(done.stderr))


@pytest.mark.parametrize("mode", ["author", "reader"])
def test_a_read_is_decided_without_the_slow_modules(tmp_path, mode):
    answer, loaded = _hook(tmp_path, mode, "read_file", {"Path": str(tmp_path / "copia" / "a.txt")})
    assert answer is None                               # left to agy, as always
    assert "orq.core.permissions" in loaded             # the hook did run
    assert not loaded & set(HEAVY)


def test_the_permissions_module_alone_brings_nothing_slow():
    done = _python("-c", "import sys, orq.core.permissions; print(*sys.modules)")
    assert done.returncode == 0, done.stderr.decode(errors="replace")[-2000:]
    loaded = set(done.stdout.decode().split())
    assert "orq.core.permissions" in loaded
    assert not loaded & set(HEAVY)


@pytest.mark.parametrize("broken", ["pydantic", "orq.core.mailbox", "orq.core.models"])
def test_an_import_that_fails_midway_refuses_the_command(tmp_path, broken):
    answer, _ = _hook(tmp_path, "author", "run_command", {"CommandLine": "npm publish"}, broken=(broken,))
    assert answer["decision"] == "deny"
    assert "orq no pudo resolver el permiso" in answer["reason"]
