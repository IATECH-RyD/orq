"""The phone's app, end to end: relay/test/e2e/recorrido.mjs walks the web client in demo mode in a headless
Chrome at phone size (2026-12-01). It also runs before every APK (android/build.ps1, which calls the script itself).
Out of the default pytest run: ``uv run pytest --recorrido`` includes it (tests/conftest.py)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "relay" / "test" / "e2e" / "recorrido.mjs"
CHROMES = [Path("C:/Program Files/Google/Chrome/Application/chrome.exe"),
           Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"),
           Path("/usr/bin/google-chrome"), Path("/usr/bin/chromium")]


@pytest.mark.recorrido
@pytest.mark.skipif(not shutil.which("node") or not any(p.exists() for p in CHROMES),
                    reason="el recorrido necesita Node y Chrome")
def test_the_app_walks_end_to_end_in_a_headless_chrome():
    done = subprocess.run(["node", str(SCRIPT)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=900)     # only for safety: some 2 min alone, past 3 on a busy computer
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-2000:]
    assert "pasos bien" in done.stdout
