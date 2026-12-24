"""Render the orq interface with a simulated fleet and save SVG screenshots.

Usage: demo_capturas.py <output folder>
Nothing real is launched: agents, tickets and quotas are staged by hand.
"""
import asyncio
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

out_dir = Path(sys.argv[1])
out_dir.mkdir(parents=True, exist_ok=True)
os.environ["ORQ_HOME"] = tempfile.mkdtemp()

import orq.core.hub as hubmod  # noqa: E402
from orq.config import MaestroSpec, load_profile  # noqa: E402
from orq.core import events as E, gpu, models as M  # noqa: E402
from orq.core.catalog import ModelChoice, claude_choices  # noqa: E402
from orq.core.events import Ev  # noqa: E402
from orq.core.hub import Hub  # noqa: E402
from orq.core.models import AgentReq, Decision, ReviewReq, RunRecord, Scope, Ticket  # noqa: E402
from orq.tui.app import OrqApp  # noqa: E402

SIZE = (200, 54)


async def nothing():
    return None


hubmod.fetch_agy_quota = nothing

# The header reads the machine's graphics card; stage it too, so the screenshots never show the real card's
# free memory, the processes using it (a Unity Editor would name its project) or the models Ollama holds.
gpu.read_card = lambda: (0, 20 * 1024, 0)          # an invented card: 20 GB free, idle
gpu.find_blockers = lambda: []
gpu.loaded_local_models = lambda: []


def ev(hub, agent, kind, summary="", data=None, parent=None, ago=0.0):
    hub.emit(Ev(kind, summary, data or {}, parent=parent, agent_id=agent, ts=time.time() - ago))


def tool(hub, agent, summary, ago, *, op="other", file=None, skill=None, shell=False, done=True, parent=None, tid=None):
    tid = tid or f"t{int(ago * 10)}{abs(hash(summary)) % 1000}"
    data = {"id": tid, "name": "x", "shell": shell, "op": op}
    if file:
        data["file"] = file
    if skill:
        data["skill"] = skill
    ev(hub, agent, E.TOOL_START, summary, data, parent=parent, ago=ago)
    if done:
        ev(hub, agent, E.TOOL_END, summary, {"id": tid, "name": "x"}, parent=parent, ago=max(0.0, ago - 1))


def stage(hub: Hub) -> None:
    now = time.time()
    hub.quota.update_claude({"status": "allowed", "overageStatus": "rejected", "overageDisabledReason": "org_level_disabled",
                             "unifiedWindows": {"five_hour": {"utilization": 0.52, "resetsAt": now + 7800, "status": "allowed"},
                                                "seven_day": {"utilization": 0.20, "resetsAt": now + 500000, "status": "allowed"}}})
    soon = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 4 * 3600))
    week = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 6 * 86400))
    hub.quota.update_agy({"command": {"data": {"groups": [
        {"name": "Gemini Models", "buckets": [{"window": "5h", "remaining_fraction": 0.81, "reset_time": soon},
                                              {"window": "weekly", "remaining_fraction": 0.93, "reset_time": week}]},
        {"name": "Gemini 4 Argon", "buckets": [{"window": "weekly", "remaining_fraction": 1.0, "reset_time": week}]}]}}})
    box = hub.mailbox
    box.create(Ticket(id="T-051", kind="implement", title="Reservas: pago en dos pasos y confirmación por correo", state=M.AUTHORING,
                      author=AgentReq(model="opus", effort="high", role="ingeniero backend"), created_by="maestro",
                      reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")],
                      scope=Scope(branch="feat/pago-dos-pasos"), gates=["build", "test"]))
    box.create(Ticket(id="T-049", kind="audit_only", title="Auditoría ciega de c398804 (sesiones y cookies)", state=M.REVIEW,
                      target="c398804", reviewed_model="opus", created_by="maestro",
                      reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")]))
    box.create(Ticket(id="T-048", kind="implement", title="Quitar los registros de depuración del calendario", state=M.GATE, round=1,
                      author=AgentReq(model="opus", effort="high", role="ingeniero backend"), created_by="maestro",
                      reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")],
                      scope=Scope(branch="fix/calendario-logs"), gates=["build", "e2e"],
                      runs=[RunRecord(agent_id="x", role="ingeniero backend", engine="claude", model="opus", effort="high",
                                      ok=True, turns=31, tokens_in=1_420_000, tokens_out=18_300)]))
    box.create(Ticket(id="T-047", kind="spec_review", title="Revisar ADR-0016 contra ADR-0015", state=M.AWAITING_HUMAN,
                      target="docs/adr/0016-pagos.md", reviewed_model="fable", created_by="maestro",
                      reviews=[ReviewReq(engine="agy", model="gemini-4-argon-high", role="revisor")],
                      delivery="C:/x/deliveries/T-047-revisor-r0.md",
                      verdicts=[{"reviewer": "agy:gemini-4-argon@high", "verdict": "REQUEST_CHANGES", "findings": 9, "verified": 7,
                                 "items": [{"n": 1, "severity": "major", "file": "docs/adr/0016-pagos.md", "line": 42,
                                            "problem": "no dice qué pasa si el segundo paso caduca", "citation": "ok"},
                                           {"n": 2, "severity": "minor", "file": "docs/adr/0016-pagos.md", "line": 60,
                                            "problem": "falta el enlace a ADR-0015", "citation": "ok"}]}],
                      runs=[RunRecord(agent_id="y", role="revisor", engine="agy", model="gemini-4-argon-high", ok=True, turns=14,
                                      tokens_in=388_000, tokens_out=6_100)]))
    box.create(Ticket(id="T-046", kind="research", title="Tiempo de carga del calendario en un teléfono de gama media", state=M.PAUSED_QUOTA,
                      author=AgentReq(model="opus", effort="medium", role="investigador"), created_by="maestro"))
    hub.decisions.save(Decision(id="D-003", question="¿Se puede cancelar una reserva pagada, o solo cambiarla de hora?",
                                options=["solo cambiar", "cancelar con reembolso"], recommended="solo cambiar", tickets=["T-051"]))


def stage_fleet(hub: Hub) -> None:
    now = time.time()
    fleet = hub.fleet
    fleet.register("maestro", role="maestro", engine="claude", model="fable", effort="high", number="M", conversation=True)
    ev(hub, "maestro", E.INIT, "sesión 7c1d2e9a", {"session_id": "7c1d2e9a-0000", "model": "claude-fable-5-2"}, ago=2460)
    ev(hub, "maestro", E.USER, "", {"text": "Sigue con el pago en dos pasos y pide una auditoría ciega de c398804 a Gemini."}, ago=700)
    tool(hub, "maestro", "Read .claude/skills/playbook-orchestration/SKILL.md", 695, op="read",
         file=".claude/skills/playbook-orchestration/SKILL.md", skill="playbook-orchestration")
    tool(hub, "maestro", 'Bash: orq ticket new --kind implement --title "Pago en dos pasos"…', 690, shell=True)
    ev(hub, "maestro", E.TEXT, "", {"text": "Creé T-051 (autor Opus high, auditor Gemini Neon high) y T-049 (auditoría ciega de c398804).\n\n"
                                           "- **T-051**: Opus porque toca el cobro; esfuerzo alto por las reglas del ADR-0016.\n"
                                           "- **T-049**: Neon high en solo lectura sobre una copia del commit.\n\n"
                                           "Queda pendiente tu decisión **D-003** sobre las cancelaciones; mientras tanto uso «solo cambiar»."}, ago=660)
    ev(hub, "maestro", E.USAGE, "", {"context_tokens": 180000, "output_tokens": 5200}, ago=660)
    ev(hub, "maestro", E.RESULT, "turno terminado (7 turnos, $1.84)", {"ok": True, "turns": 7, "cost_usd": 1.84, "context_window": 1000000,
                                                                      "session_id": "7c1d2e9a-0000", "text": "ok"}, ago=655)

    a1 = fleet.register("a1", role="ingeniero backend", engine="claude", model="opus", effort="high", ticket_id="T-051",
                        cwd=r"C:\proyectos\reservas\.claude\worktrees\pago-dos-pasos")
    a1.started = now - 760
    ev(hub, "a1", E.INIT, "sesión", {"session_id": "aa11bb22-3344", "model": "claude-opus-5-5"}, ago=760)
    tool(hub, "a1", "Read .claude/skills/playbook-pagos/SKILL.md", 750, op="read", file=".claude/skills/playbook-pagos/SKILL.md", skill="playbook-pagos")
    tool(hub, "a1", "Read docs/adr/0016-pagos.md", 740, op="read", file="docs/adr/0016-pagos.md")
    tool(hub, "a1", "Edit src/api/reservas.ts", 400, op="write", file="src/api/reservas.ts")
    tool(hub, "a1", "Edit src/api/pagos.ts", 300, op="write", file="src/api/pagos.ts")
    tool(hub, "a1", "Skill /npm-test", 200, op="skill", skill="npm-test")
    tool(hub, "a1", "Edit src/correo/confirmacion.ts", 120, op="write", file="src/correo/confirmacion.ts")
    ev(hub, "a1", E.USAGE, "", {"context_tokens": 68000, "output_tokens": 9000}, ago=30)
    a1.context_window = 200000
    ev(hub, "a1", E.TOOL_START, "Subagente Explore: buscar usos de cobrarReserva", {"id": "toolu_sub001", "name": "Agent", "op": "subagent"}, ago=44)
    ev(hub, "a1", E.SUBAGENT_START, "Subagente Explore: buscar usos de cobrarReserva",
       {"id": "toolu_sub001", "role": "Explore", "description": "buscar usos de cobrarReserva", "model": "haiku"}, ago=44)
    tool(hub, "a1", 'Grep "cobrarReserva" en src/api', 3, op="search", done=False, parent="toolu_sub001")

    a2 = fleet.register("a2", role="validador", engine="agy", model="gemini-4-neon-high", ticket_id="T-051")
    a2.started = now - 520
    ev(hub, "a2", E.INIT, "conversación", {"session_id": "cc33dd44", "model": "gemini-4-neon-high"}, ago=520)
    tool(hub, "a2", "Write tests/e2e/pago-adversario.spec.ts", 400, op="write", file="tests/e2e/pago-adversario.spec.ts")
    ev(hub, "a2", E.USAGE, "", {"context_tokens": 41000, "output_tokens": 3000}, ago=300)
    tool(hub, "a2", "Cmd: npx playwright test tests/e2e --reporter=json", 281, shell=True, done=False)

    a3 = fleet.register("a3", role="auditor", engine="agy", model="gemini-4-neon-high", ticket_id="T-049")
    a3.started = now - 95
    ev(hub, "a3", E.INIT, "conversación", {"session_id": "ee55ff66", "model": "gemini-4-neon-high"}, ago=95)
    tool(hub, "a3", "Read .orq/DIFF.patch", 90, op="read", file=".orq/DIFF.patch")
    tool(hub, "a3", "Read src/auth/sesiones.ts", 60, op="read", file="src/auth/sesiones.ts")
    ev(hub, "a3", E.USAGE, "", {"context_tokens": 22000, "output_tokens": 800}, ago=20)
    tool(hub, "a3", "Read src/auth/cookies.ts", 2, op="read", done=False, file="src/auth/cookies.ts")

    j1 = fleet.register("j1", role="trabajo: e2e", engine="-", model="-", ticket_id="T-048", number="J1")
    j1.started = now - 1330
    tool(hub, "j1", "npm run test:e2e", 1330, shell=True, done=False)

    a4 = fleet.register("a4", role="investigador", engine="claude", model="opus", effort="medium", ticket_id="T-046")
    a4.started = now - 2900
    ev(hub, "a4", E.INIT, "sesión", {"session_id": "9988aa77", "model": "claude-opus-5-5"}, ago=2900)
    ev(hub, "a4", E.USAGE, "", {"context_tokens": 310000, "output_tokens": 4100}, ago=2450)
    ev(hub, "a4", E.RATE_LIMIT, "cuota: rejected", {"provider": "none", "info": {"status": "rejected"}}, ago=2400)
    ev(hub, "a4", E.RESULT, "error", {"ok": False, "error": "límite de uso"}, ago=2400)
    a4.activity = "se reanuda sola cuando vuelva a haber margen"


async def main() -> None:
    repo = Path(tempfile.mkdtemp()) / "reservas"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    profile = load_profile(repo)
    choices = claude_choices() + [
        ModelChoice("agy", "gemini-4-neon", "Gemini 4 Neon", ["low", "medium", "high", "xhigh"],
                    {e: f"gemini-4-neon-{e}" for e in ("low", "medium", "high", "xhigh")}),
        ModelChoice("agy", "gemini-4-argon", "Gemini 4 Argon", ["low", "medium", "high"],
                    {e: f"gemini-4-argon-{e}" for e in ("low", "medium", "high")})]

    # 1. Nothing open yet: the star.
    empty = OrqApp(profile, maestro=MaestroSpec.parse("claude:fable@high"), hub=Hub(profile), choices=choices)
    empty.scheduler.tick = lambda: None
    async with empty.run_test(size=SIZE) as pilot:
        await pilot.pause(1.5)
        empty.save_screenshot(str(out_dir / "orq-inicio.svg"))

    # 2. A working day.
    hub = Hub(profile)
    stage(hub)
    app = OrqApp(profile, maestro=MaestroSpec.parse("claude:fable@high"), hub=hub, choices=choices)
    app.scheduler.reconcile = lambda: []      # keep the staged ticket states as they are
    app.scheduler.tick = lambda: None
    async with app.run_test(size=SIZE) as pilot:
        stage_fleet(hub)
        app._ticket_stamp = {}
        await pilot.pause(3.2)
        app.save_screenshot(str(out_dir / "orq-esquema.svg"))
        await pilot.press("f4")
        await pilot.pause(0.6)
        app.save_screenshot(str(out_dir / "orq-esquema-maestro.svg"))
        await pilot.press("f4")
        from orq.tui.schema import AgentCard
        app.query(AgentCard).first().focus()
        await pilot.pause(0.6)
        app.save_screenshot(str(out_dir / "orq-esquema-foco.svg"))
        await pilot.press("enter")
        await pilot.pause(1.4)
        app.save_screenshot(str(out_dir / "orq-agente.svg"))
        await pilot.press("escape")
        await pilot.press("f6")
        await pilot.pause(1.5)
        app.save_screenshot(str(out_dir / "orq-tabla.svg"))
        await pilot.press("f2")
        await pilot.pause(0.8)
        app.save_screenshot(str(out_dir / "orq-selector.svg"))
        await pilot.press("escape")
        await pilot.press("f3")
        await pilot.pause(0.6)
        app.save_screenshot(str(out_dir / "orq-te-esperan.svg"))
        await pilot.press("escape")
        app.open_ticket("T-047")
        await pilot.pause(0.6)
        app.save_screenshot(str(out_dir / "orq-ficha.svg"))
        await pilot.press("escape")
        await pilot.press("escape")
        await pilot.press("slash")
        await pilot.pause(0.6)
        app.save_screenshot(str(out_dir / "orq-mensaje-ordenes.svg"))
        app.query_one("#prompt").value = "Dos cosas sobre los pagos:\n1. que el segundo paso caduque a los diez minutos\n2. mira antes T-0"
        await pilot.pause(0.6)
        app.save_screenshot(str(out_dir / "orq-mensaje.svg"))
    print("capturas en", out_dir)


asyncio.run(main())
