"""orq doctor --historial: what orq's own records say about where agents were held back."""

from __future__ import annotations

import json

from orq import cli
from orq.config import load_profile
from orq.core import context, historial
from orq.core.models import AgentReq, ReviewReq, Ticket


def _write(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")


def _state(tmp_path):
    folder = tmp_path / "state" / "juego-0123abcd"
    runs = folder / "logs" / "runs"
    # an author on Claude Code denied `npm pack`, after cd'ing somewhere
    _write(runs / "T-002-autor-120823-2.ndjson", [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "cd /tmp && npm pack simple-icons"}}]}},
        {"type": "system", "subtype": "permission_denied", "tool_name": "Bash", "tool_use_id": "t1"},
    ])
    # a read-only agy reviewer listing its folder with a command, three times in a row
    step = lambda i, state, err=None: {"event": "step_update", "step_update": {  # noqa: E731
        "conversation_id": "c", "step_index": i, "state": state, "tool_info": {
            "name": "run_command", "parameters": {"CommandLine": "dir"},
            **({"error": {"message": "Permission denied for command(dir)."}} if err else {})}}}
    _write(runs / "T-002-auditor-121000-3.ndjson",
           [step(1, "ACTIVE"), step(1, "ERROR", True), step(2, "ACTIVE"), step(3, "ACTIVE")])
    mailbox = folder / "mailbox"
    mailbox.mkdir()
    implement = Ticket(id="T-002", kind="implement", title="iconos", author=AgentReq(model="sonnet", role="autor"),
                       reviews=[ReviewReq(engine="agy", model="gemini-4-neon", role="auditor")], state="ESCALATED")
    implement.verdicts = [{"reviewer": "agy:gemini-4-neon@medium", "commit": "9072385abc", "round": r,
                           "verdict": "REQUEST_CHANGES"} for r in (0, 1, 2)]
    implement.history.append(implement.history[0].model_copy(update={"state": "ESCALATED", "note": "tras 2 rondas"})) \
        if implement.history else None
    (mailbox / "T-002.json").write_text(implement.model_dump_json(), encoding="utf-8")
    research = Ticket(id="T-001", kind="research", title="Preview", brief="Entrega capturas PNG.",
                      author=AgentReq(model="sonnet"))
    (mailbox / "T-001.json").write_text(research.model_dump_json(), encoding="utf-8")
    return tmp_path / "state"


def test_the_history_finds_what_held_the_agents_back(tmp_path):
    [report] = historial.scan(_state(tmp_path))
    assert report.name == "juego" and report.runs == 2 and report.runs_with_denials == 2
    npm = next(d for d in report.denials if d.engine == "claude")
    assert (npm.ticket, npm.role, npm.tool, npm.readonly) == ("T-002", "autor", "Bash", False)
    assert "npm pack simple-icons" in npm.detail
    dir_ = next(d for d in report.denials if d.engine == "agy")
    assert dir_.readonly and dir_.detail == "dir"
    kinds = {f.kind for f in report.findings}
    assert {"misma-revision", "research-escritor", "bucle"} <= kinds
    text = historial.render([report])
    assert "revisó 3 veces el mismo commit 9072385" in text
    tips = "\n".join(historial.suggestions([report]))
    assert "1 denegación(es) a agentes que solo leen" in tips and '"Bash(npm pack*)"' in tips


def test_the_harness_audits_itself_with_a_ticket(repo, tmp_path, monkeypatch, capsys):
    state = _state(tmp_path)
    monkeypatch.setenv("ORQ_HOME", str(state.parent))
    assert cli.main(["doctor", "--historial", "-C", str(repo), "--ticket", "claude:opus@high"]) == 0
    out = capsys.readouterr().out
    assert "Auditoría del arnés" in out
    from orq.core.hub import Hub
    [ticket] = Hub(load_profile(repo)).mailbox.list()
    assert ticket.kind == "research" and ticket.author.model == "opus"
    assert ticket.context_files and "historial-" in ticket.context_files[0]


def test_reviewers_are_told_they_only_read():
    # since 2026-12-01 an agy reader runs what only reads, through orq's hook (core/agy_hook.install_reader)
    assert "`dir`, `Get-ChildItem`" in context.readonly_tools("agy", ask=False)
    agy = context.readonly_tools("agy")
    assert "órdenes que solo leen" in agy and context.FILE_INDEX in agy and "list_dir" not in agy
    assert "ni `dir`, ni `Get-ChildItem`" in context.readonly_tools("claude", ask=False)
    assert "Read, Grep y Glob" in context.readonly_tools("claude")
    assert context.PERMISSION_MARK not in context.readonly_tools("agy", ask=False)
