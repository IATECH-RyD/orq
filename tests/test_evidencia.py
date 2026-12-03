"""What the gates proved reaches the reviewer, never the author's report (core/evidencia.py)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from orq.core import evidencia

NUNIT = """<?xml version="1.0"?>
<test-run total="12" passed="11" failed="1" skipped="0">
  <test-suite><test-case name="Divide" fullname="Calc.Tests.Divide" result="Failed"/>
  <test-case name="Suma" fullname="Calc.Tests.Suma" result="Passed"/></test-suite>
</test-run>"""
JUNIT = """<testsuites><testsuite tests="5" failures="0" errors="0" skipped="1"><testcase classname="a" name="b"/></testsuite></testsuites>"""


def test_totals_come_from_the_output_and_from_the_xml_a_gate_writes(tmp_path):
    assert evidencia.totals_in_text('{"total": 12, "passed": 11, "failed": 1}') == {"total": 12, "passed": 11, "failed": 1}
    assert evidencia.totals_in_text("==== 40 passed, 2 skipped in 3.1s ====") == {"passed": 40, "skipped": 2}
    started = time.time() - 1
    (tmp_path / "Logs").mkdir()
    (tmp_path / "Logs" / "tests-EditMode.xml").write_text(NUNIT, encoding="utf-8")
    (tmp_path / "junit.xml").write_text(JUNIT, encoding="utf-8")
    item = evidencia.record("editmode", 2, 61.0, "...\nerror\n", tmp_path, started, ok=False)
    files = {x["file"]: x for x in item["xml"]}
    assert files["Logs/tests-EditMode.xml"]["failed"] == 1 and files["junit.xml"]["passed"] == 4
    assert item["failed"] == ["Calc.Tests.Divide"] and "error" in item["tail"]
    text = evidencia.render([item], ["playmode"])
    assert "FALLÓ (código 2)" in text and "Calc.Tests.Divide" in text and "No aplicaban" in text and "playmode" in text


async def test_the_reviewer_reads_what_the_gates_proved_next_to_the_patch(repo, tmp_path, monkeypatch):
    from conftest import git
    from test_pipeline import hub_for, implement_ticket, verdict

    from orq.core import models as M

    script = tmp_path / "pruebas.py"
    script.write_text("print(json.dumps({'total': 3, 'passed': 3, 'failed': 0}))".replace("json.dumps", "__import__('json').dumps"),
                      encoding="utf-8")
    (repo / "orq.toml").write_text(f"[gates.tests]\ncmd = '\"{Path(sys.executable).as_posix()}\" \"{script.as_posix()}\"'\n"
                                   "default = true\n[gates.solo-cs]\ncmd = 'exit 1'\ndefault = true\nwhen = ['**/*.cs']\n",
                                   encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    log = tmp_path / "visto.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_LS", "1")
    monkeypatch.setenv("FAKE_VERDICT", verdict("APPROVE"))
    hub, scheduler = hub_for(repo, {"autor": "author", "auditor": "verdict"})
    hub.mailbox.create(implement_ticket())
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert final.evidence[0]["gate"] == "tests" and final.evidence[0]["totals"]["passed"] == 3
    assert final.evidence_skipped == ["solo-cs"]
    seen = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    review = next(entry for entry in seen if ".orq/PRUEBAS.md" in entry["text"])
    assert ".orq/PRUEBAS.md" in (review.get("files") or [])
