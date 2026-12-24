from __future__ import annotations

import json
import time

import pytest
from conftest import FIXTURES, fixture_cwd, fixture_lines

from orq.adapters import RunSpec, get_adapter
from orq.config import MaestroSpec, load_profile
from orq.core import fleet as F, models as M
from orq.core.catalog import group_agy, parse_agy_models
from orq.core.fleet import Fleet
from orq.core.labs import ANTHROPIC, GOOGLE, OPENAI, UNKNOWN, lab_of, same_lab
from orq.core.mailbox import DecisionStore, Mailbox, MailboxError
from orq.core.models import Decision, Ticket
from orq.core.quota import POOL_AGY_3P, POOL_ANTHROPIC, POOL_ARGON, POOL_GEMINI, QuotaBoard, pool_for
from orq.core.review import MIN_RELOCATE, finding_items, lab_rule_violation, out_of_scope, render_verdict, verify_findings


# -- labs ----------------------------------------------------------------

def test_lab_is_about_the_model_not_the_cli():
    assert lab_of("opus") == ANTHROPIC and lab_of("claude-opus-5-5-high") == ANTHROPIC
    assert lab_of("gemini-4-neon-high") == GOOGLE and lab_of("gpt-oss-120b-medium") == OPENAI
    assert lab_of("algo-raro") == UNKNOWN and lab_of(None) == UNKNOWN
    # Opus through agy is still Anthropic: it cannot review Opus through claude.
    assert lab_rule_violation("opus", "claude-opus-5-5-high")
    assert lab_rule_violation("opus", "gemini-4-neon-high") is None
    assert lab_rule_violation(None, "opus") is None
    assert same_lab("raro-1", "raro-2")   # independence cannot be shown for unknown models


# -- config --------------------------------------------------------------

def test_maestro_spec_parsing():
    spec = MaestroSpec.parse("claude:fable@high")
    assert (spec.engine, spec.model, spec.effort) == ("claude", "fable", "high")
    assert MaestroSpec.parse("agy:gemini-4-neon").effort is None
    assert MaestroSpec.parse("none") is None
    assert MaestroSpec.parse("codex:codex@high").engine == "codex"
    for bad in ("fable", "cursor:gpt@high", "claude:opus@enorme", "claude:@high"):
        with pytest.raises(ValueError):
            MaestroSpec.parse(bad)


def test_profile_defaults_and_orq_toml(tmp_path):
    bare = tmp_path / "suelto"
    bare.mkdir()
    profile = load_profile(bare)
    assert profile.name == "suelto" and profile.source == "por defecto" and profile.maestro is None
    assert str(tmp_path / "orq-home") in str(profile.state_dir)
    (bare / "orq.toml").write_text(
        '[project]\nname = "demo"\nnever_read = ["Logs/**"]\n[maestro]\ndefault = "agy:gemini-4-neon@high"\n'
        '[gates.tests]\ncmd = "pytest"\ntimeout_min = 5\n[limits]\nmax_agents_per_lab = 3\n', encoding="utf-8")
    sub = bare / "a" / "b"
    sub.mkdir(parents=True)
    profile = load_profile(sub)   # found from a subfolder
    assert profile.name == "demo" and profile.root == bare.resolve()
    assert profile.maestro.model == "gemini-4-neon" and profile.gates["tests"].cmd == "pytest"
    assert "Logs/**" in profile.never_read and "**/.env*" in profile.never_read
    assert profile.limits.max_agents_per_lab == 3


# -- mailbox -------------------------------------------------------------

def test_mailbox_roundtrip_ids_and_transitions(tmp_path):
    box = Mailbox(tmp_path / "mb")
    assert box.next_id("T") == "T-001"
    t = box.create(Ticket(id="T-001", title="uno", kind="research"))
    assert box.next_id("t") == "T-002"
    assert box.get("T-001").history[0].note == "creado"
    with pytest.raises(MailboxError):
        box.create(Ticket(id="T-001", title="dup"))
    box.transition("T-001", M.AUTHORING)
    with pytest.raises(MailboxError):
        box.transition("T-001", M.QUEUED)          # not an allowed move
    box.transition("T-001", M.DONE)
    with pytest.raises(MailboxError):
        box.transition("T-001", M.QUEUED)          # terminal
    with pytest.raises(MailboxError):
        box.get("../fuera")
    assert not list((tmp_path / "mb").glob("*.tmp"))
    assert [x.id for x in box.list()] == [t.id]


def test_unreadable_ticket_does_not_hide_the_rest(tmp_path):
    box = Mailbox(tmp_path / "mb")
    box.create(Ticket(id="T-001", title="bueno"))
    (tmp_path / "mb" / "T-002.json").write_text("{ roto", encoding="utf-8")
    assert [t.id for t in box.list()] == ["T-001"]


def test_decisions(tmp_path):
    store = DecisionStore(tmp_path / "d")
    d = store.save(Decision(id=store.next_id("D"), question="¿A o B?", options=["A", "B"], recommended="A"))
    assert [x.id for x in store.pending()] == ["D-001"]
    d.answer, d.state = "B", "answered"
    store.save(d)
    assert store.pending() == [] and store.get("D-001").answer == "B"


# -- review --------------------------------------------------------------

def test_citations_are_checked_against_the_files(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "calc.py").write_text("def suma(a, b):\n    return a + b\n\ndef divide(a, b):\n    return a / b\n", encoding="utf-8")
    findings = [
        {"file": "src/calc.py", "line": 5, "quote": "return a / b"},
        {"file": "src/calc.py", "line": 5, "quote": "return   a /  b"},          # whitespace does not matter
        {"file": "src/calc.py", "line": 1, "quote": "return a / b"},              # right text, wrong line
        {"file": "src/calc.py", "line": 2, "quote": "return a * b"},              # invented
        {"file": "src/nada.py", "line": 1, "quote": "x"},                         # no such file
        {"file": "src/calc.py", "line": 99, "quote": "x"},                        # out of range
        {"file": "../fuera.py", "line": 1, "quote": "x"},                         # escapes the snapshot
        {"file": "src/calc.py", "line": 2, "quote": ""},
    ]
    got = [f["citation"] for f in verify_findings(findings, tmp_path)]
    assert got[0] == "ok" and got[1] == "ok"
    assert got[2] == "la cita está en la línea 5, no en la 1; no se recoloca porque es demasiado corta"
    assert got[3] == "la cita no aparece en el archivo"
    assert got[4] == "el archivo no existe en ese commit"
    assert "fuera de rango" in got[5]
    assert got[6] == "ruta fuera del repositorio"
    assert got[7] == "sin cita literal"


def _cited(tmp_path, quote, line, text=None, **extra):
    rows = [f"relleno_{n} = {n}" for n in range(1, 41)]
    rows[19] = "    total = precio * cantidad"
    rows[29], rows[34] = "    return calcular(total)", "    return calcular(total)"
    rows[9] = "    x = y"
    (tmp_path / "a.py").write_text("\n".join(rows) if text is None else text, encoding="utf-8")
    return verify_findings([{"file": "a.py", "line": line, "quote": quote, "severity": "major", "problem": "p", **extra}],
                           tmp_path)[0]


def test_a_misplaced_quote_that_appears_once_is_moved_to_its_line(tmp_path):
    moved = _cited(tmp_path, "total  =  Precio *\n cantidad", 3)              # compared as always: spaces and case
    assert (moved["citation"], moved["line"], moved["line_given"]) == ("ok", 20, 3)
    assert finding_items([moved])[0]["line"] == 20 and finding_items([moved])[0]["line_given"] == 3
    report = render_verdict("T-1", "agy:gemini-4-neon-high", {"verdict": "REQUEST_CHANGES"}, [moved])
    assert "a.py:20 (cita verificada; línea recolocada: el revisor dio la 3)" in report
    assert "con cita verificada: 1 (con la línea recolocada: 1); con cita que no se sostiene: 0" in report
    several = _cited(tmp_path, "relleno_18 = 18\nrelleno_19 = 19\n\n    total = precio", 2)   # it starts at the first one
    assert (several["citation"], several["line"]) == ("ok", 18)


def test_a_misplaced_quote_that_identifies_nothing_stays_unverified(tmp_path):
    for quote, line, why in [
        ("return calcular(total)", 5, "la cita está en la línea 30, no en la 5; no se recoloca porque aparece 2 veces"),
        ("x = y", 30, "la cita está en la línea 10, no en la 30; no se recoloca porque es demasiado corta"),
        ("total = precio / cantidad", 3, "la cita no aparece en el archivo"),
        ("return calcular(total)", 900, "línea 900 fuera de rango (el archivo tiene 40)"),
        ("x = y", 0, "línea 0 fuera de rango (el archivo tiene 40)"),
    ]:
        got = _cited(tmp_path, quote, line, line_given=7)                      # the reviewer cannot write orq's note
        assert (got["citation"], got["line"], "line_given" in got) == (why, line, False)
        assert "línea recolocada" not in render_verdict("T-1", "agy:gemini-4-neon-high", {}, [got])
        assert "line_given" not in finding_items([got])[0]


@pytest.mark.parametrize("line", [0, -1, 41, 900])
def test_a_quote_is_not_moved_from_a_line_the_file_does_not_have(tmp_path, line):
    got = _cited(tmp_path, "total = precio * cantidad", line)
    assert got["citation"] == f"línea {line} fuera de rango (el archivo tiene 40)"
    assert got["line"] == line and "line_given" not in got


def test_a_quote_is_not_moved_into_a_longer_identifier(tmp_path):
    text = "\n" * 20 + "x = recalcular_total_2(Aa)\n"
    for quote in ("calcular_total_2(Aa)", "recalcular_total", "recalcular_total_2(A", "calcular_total"):
        got = _cited(tmp_path, quote, 1, text)
        assert got["citation"].endswith("no se recoloca porque solo coincide dentro de una palabra más larga"), quote
        assert got["line"] == 1 and "line_given" not in got
        assert _cited(tmp_path, quote, 20, text)["citation"] == "ok"           # near its line, as before
    # whole words, and a quote that starts or ends in punctuation, are moved
    for quote in ("recalcular_total_2", "= recalcular_total_2(", "x = recalcular_total_2(Aa)"):
        assert (_cited(tmp_path, quote, 1, text)["citation"], _cited(tmp_path, quote, 1, text)["line"]) == ("ok", 21)


def test_a_quote_near_its_line_is_verified_as_before(tmp_path):
    for quote, line in [("x = y", 7), ("x = y", 13), ("return calcular(total)", 32), ("total = precio * cantidad", 23)]:
        got = _cited(tmp_path, quote, line)                                    # short or repeated: near is enough
        assert (got["citation"], got["line"], "line_given" in got) == ("ok", line, False)


def test_the_length_of_a_quote_counts_letters_and_digits(tmp_path):
    enough, short = "a" * MIN_RELOCATE, "b" * (MIN_RELOCATE - 1)
    text = "\n" * 20 + f"{enough}\n{short} ((((( ))))) -----\n"
    assert _cited(tmp_path, enough, 1, text)["citation"] == "ok"
    assert "demasiado corta" in _cited(tmp_path, f"{short} ((((( ))))) -----", 1, text)["citation"]


def test_scope():
    files = ["src/a.py", "src/deep/b.py", "docs/x.md", "Assets/Foo.meta", "ProjectSettings/p.asset"]
    bad = out_of_scope(files, ["src/**"], ["**/*.meta", "ProjectSettings/**"])
    assert bad == ["docs/x.md (fuera de lo permitido)", "Assets/Foo.meta (ruta prohibida)", "ProjectSettings/p.asset (ruta prohibida)"]
    assert out_of_scope(files[:2], [], []) == []


# -- quota ---------------------------------------------------------------

def test_quota_from_real_claude_and_agy_payloads():
    board = QuotaBoard(persist=False)
    info = next(json.loads(line)["rate_limit_info"] for line in fixture_lines("claude_simple.ndjson") if '"rate_limit_event"' in line)
    info["unifiedWindows"]["five_hour"]["resetsAt"] = time.time() + 3600
    info["unifiedWindows"]["seven_day"]["resetsAt"] = time.time() + 86400
    board.update_claude(info)
    pool = board.pools[POOL_ANTHROPIC]
    assert pool.windows["5h"].used == pytest.approx(0.25) and pool.windows["7d"].used == pytest.approx(0.15)
    assert board.overage["status"] == "rejected" and not board.billing_risk
    assert board.can_dispatch("claude", "opus")[0]

    data = json.loads((FIXTURES / "agy_quota.json").read_text(encoding="utf-8-sig"))
    board.update_agy(data)
    assert {POOL_GEMINI, POOL_AGY_3P, POOL_ARGON} <= set(board.pools)
    assert board.pools[POOL_GEMINI].windows["5h"].used < 0.01


def test_quota_blocks_when_spent_or_when_billing_is_possible():
    board = QuotaBoard(persist=False)
    soon = time.time() + 600
    board.update_claude({"status": "allowed", "overageStatus": "rejected",
                         "unifiedWindows": {"five_hour": {"utilization": 0.9, "resetsAt": soon, "status": "allowed"}}})
    ok, why = board.can_dispatch("claude", "opus", stop_at=0.85)
    assert not ok and "90%" in why
    assert board.can_dispatch("agy", "gemini-4-neon-high")[0]      # a different pool is unaffected
    board.update_claude({"status": "allowed", "overageStatus": "allowed", "isUsingOverage": True, "unifiedWindows": {}})
    assert board.billing_risk and not board.can_dispatch("claude", "haiku")[0]
    # A window whose reset time has passed says nothing about now.
    stale = QuotaBoard(persist=False)
    stale.update_claude({"overageStatus": "rejected",
                         "unifiedWindows": {"five_hour": {"utilization": 1.0, "resetsAt": time.time() - 5, "status": "rejected"}}})
    assert stale.can_dispatch("claude", "opus")[0]


def test_pools():
    assert pool_for("claude", "opus") == POOL_ANTHROPIC
    assert pool_for("agy", "claude-opus-5-5-high") == POOL_AGY_3P
    assert pool_for("agy", "gemini-4-argon-high") == POOL_ARGON
    assert pool_for("agy", "gemini-4-neon-high") == POOL_GEMINI


# -- catalog -------------------------------------------------------------

def test_agy_catalog_is_grouped_by_family():
    text = ("Fetching available models...\n"
            "gemini-4-neon-high\tGemini 4 Neon (High)\ngemini-4-neon-xhigh\tGemini 4 Neon (XHigh)\n"
            "gemini-4-neon-low\tGemini 4 Neon (Low)\ngemini-pro-orchestrator-neon\tOrchestrator (Neon)\n"
            "claude-opus-5-5-high\tClaude Opus 5.5 (High)\n")
    choices = {c.model: c for c in group_agy(parse_agy_models(text))}
    neon = choices["gemini-4-neon"]
    assert neon.label == "Gemini 4 Neon" and neon.efforts == ["low", "high", "xhigh"]
    assert neon.resolve("xhigh") == "gemini-4-neon-xhigh" and neon.resolve("max") == "gemini-4-neon-high"
    assert choices["gemini-pro-orchestrator-neon"].resolve("high") == "gemini-pro-orchestrator-neon"
    assert choices["claude-opus-5-5"].lab == ANTHROPIC


# -- fleet ---------------------------------------------------------------

def run_fixture(engine: str, name: str, conversation: bool = False) -> tuple[Fleet, list]:
    fleet = Fleet()
    fleet.register("a1", role="autor", engine=engine, model="opus" if engine == "claude" else "gemini-4-neon-high",
                   ticket_id="T-001", conversation=conversation)
    parser = get_adapter(engine).parser(RunSpec(agent_id="a1", engine=engine, model="m", cwd=fixture_cwd(name)))
    seen = []
    for line in fixture_lines(name):
        for ev in parser.feed(line):
            ev.agent_id = "a1"
            fleet.apply(ev)
            seen.append((ev.kind, fleet.agents["a1"].state))
    return fleet, seen


def test_fleet_follows_a_run_to_delivery():
    fleet, seen = run_fixture("claude", "claude_tools_partials.ndjson")
    view = fleet.agents["a1"]
    assert (("tool_start", F.TOOL) in seen) and view.state == F.DELIVERED
    assert view.tool_calls == 2 and view.turns >= 1 and view.cost_usd > 0
    assert view.context_pct is not None and 0 < view.context_pct < 1
    assert view.session_id and view.number == "1"


def test_fleet_shows_native_subagents_under_their_parent():
    fleet, seen = run_fixture("claude", "claude_subagent.ndjson")
    ordered = fleet.ordered()
    assert [v.number for v in ordered] == ["1", "1a"]
    child = ordered[1]
    assert child.role == "Explore" and child.parent_id == "a1" and child.state == F.DELIVERED
    assert child.tool_calls >= 2 and child.denials == 2
    assert ("subagent_start", F.SUBAGENT) in seen
    assert fleet.agents["a1"].denials == 0 and fleet.agents["a1"].state == F.DELIVERED


def test_fleet_conversation_goes_idle_and_agy_works_too():
    fleet, _ = run_fixture("claude", "claude_stdin_two_turns.ndjson", conversation=True)
    assert fleet.agents["a1"].state == F.IDLE
    fleet, _ = run_fixture("agy", "agy_tools.ndjson")
    assert fleet.agents["a1"].state == F.DELIVERED and fleet.agents["a1"].tool_calls == 2


def test_fleet_tells_waiting_on_a_process_from_silence():
    fleet = Fleet()
    view = fleet.register("a", role="x", engine="claude", model="opus")
    now = time.time()
    view.set_state(F.TOOL, "Bash: npm test", now - 60)
    view.shell_running, view.last_event = True, now - 60
    assert view.shown_state(now) == F.WAIT_PROCESS
    view.set_state(F.THINKING, "", now - 1200)
    view.shell_running, view.last_event = False, now - 1200
    assert view.shown_state(now, stall_s=600) == F.SILENT
    for _ in range(5):
        assert not view.looping()
        view.called({"name": "Read", "input": {"file_path": "a"}}, "Read a")
    assert view.looping()


def test_a_profile_written_by_powershell_with_a_bom_loads(tmp_path):
    from orq.config import load_profile

    (tmp_path / "orq.toml").write_bytes("\ufeff[limits]\nmax_agents_per_lab = 3\n".encode("utf-8"))
    assert load_profile(tmp_path).limits.max_agents_per_lab == 3


def test_a_ticket_says_why_it_waits_and_what_moves_it_on():
    """2026-12-01: «Te espera» meant approved, closing failed, integration waiting for a lock..."""
    from orq.core import models as M

    t = M.Ticket(id="T-1", kind="implement", title="x", state=M.AWAITING_HUMAN, delivered_commit="abc")
    assert t.waiting_for() == {"kind": "ready", "label": "Listo para integrar", "action": "integrate"}
    t.merge_requested = True
    assert t.waiting_for("el cerrojo unity, que tiene ci")["label"] == "En cola para integrar, esperando el cerrojo unity, que tiene ci"
    t.merge_requested, t.state = False, M.ESCALATED
    t.history.append(M.HistoryItem(state=M.ESCALATED, note="el autor pide permiso: npm test"))
    assert t.waiting_for()["label"] == "Parado: pide permiso"
    t.round = 2
    t.history.append(M.HistoryItem(state=M.ESCALATED, note="no converge: 3 → 3 → 4 hallazgos"))
    assert t.waiting_for()["label"] == "Parado: sin acuerdo tras 2 revisiones"
    t.state, t.merged_commit = M.FAILED, "def"
    assert t.waiting_for()["kind"] == "closing_failed"
    assert M.Ticket(id="T-2", title="y", state=M.AUTHORING).waiting_for() is None
