"""An author gives its brief back to the Maestro, with evidence, when it cannot be done as written (T-158).

The sister of «BLOQUEADO POR PERMISO:»: it escalates before the gates and the reviewer, and only with something orq can
check without a model. The Maestro is told why, with the evidence, and that it is not a permission."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from conftest import fake_argv, git

from orq import cli
from orq.config import load_profile
from orq.core import autopilot, avisos, caller, context, maestro, models as M, notices, resultado
from orq.core.hub import Hub
from orq.core.models import AgentReq, HistoryItem, ReviewReq, Ticket
from orq.core.permissions import PERMISSION_MARK, REPLAN_MARK, REPLAN_NOTE
from orq.core.scheduler import Scheduler, leave_note, replan_note

WHY = "la función `resta_segura` que hay que usar no existe"
REPORT = (f"**{REPLAN_MARK}** {WHY}\n\n- src/calc.py:5 define `divide`, y ninguna otra\n"
          "- el criterio 2 pide usarla\n\n## Qué hice\nUna parte.\n")
OUTPUT = "```\n$ git grep resta_segura\n(sin resultados)\n```\n"


def _start(repo, monkeypatch, report: str, times: int = 1, kind: str = "implement", **changes) -> tuple[Hub, Scheduler]:
    monkeypatch.setenv("FAKE_REPLAN", report)
    monkeypatch.setenv("FAKE_REPLAN_TIMES", str(times))
    monkeypatch.setenv("FAKE_VERDICT", json.dumps({"verdict": "APPROVE", "summary": "bien", "findings": []}))
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "replan", "auditor": "verdict"})
    base = dict(id="T-001", kind=kind, title="restar", created_by="maestro", author=AgentReq(model="opus", role="autor"),
                reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="auditor")])
    hub.mailbox.create(Ticket(**{**base, **changes}))
    return hub, Scheduler(hub)


def _states(ticket: Ticket) -> list[str]:
    return [h.state for h in ticket.history]


def _notice(hub: Hub, ticket: Ticket) -> list[dict]:
    """What the Maestro is told of the ticket as it is."""
    hub.maestro_session = SimpleNamespace(context=lambda: (0, 0))
    hub.avisos.ticket_settled(ticket)
    return hub.avisos._items or []


# -- it escalates, before anything else is spent ---------------------------------------------------------------


@pytest.mark.parametrize("kind", ["implement", "spike", "validator"])
async def test_a_mark_with_evidence_escalates_without_gates_or_reviewer(repo, monkeypatch, kind):
    _, scheduler = _start(repo, monkeypatch, REPORT, kind=kind)
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and final.round == 0
    assert final.last_note == f"{REPLAN_NOTE} {WHY}"
    assert M.GATE not in _states(final) and M.REVIEW not in _states(final)
    assert [r.role for r in final.runs] == ["autor"] and not final.verdicts


@pytest.mark.parametrize("said", ["nada", "", "ninguno, todo hecho", "-"])
async def test_a_mark_that_asks_for_nothing_goes_on_as_a_delivery(repo, monkeypatch, said):
    _, scheduler = _start(repo, monkeypatch, f"{REPLAN_MARK} {said}\n\n- src/calc.py:5\n\n{OUTPUT}")
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and final.verdicts


@pytest.mark.parametrize("under", ["", "- src/no_existe.py:3 no está\n", "```\n\n```\n",
                                   "No se puede, de verdad.\n\n## Qué hice\nMiré src/calc.py:5\n\n" + OUTPUT])
async def test_a_mark_without_evidence_goes_back_to_its_author_for_a_round(repo, tmp_path, monkeypatch, under):
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    hub, scheduler = _start(repo, monkeypatch, f"{REPLAN_MARK} es muy difícil\n\n{under}")
    gates: list[str] = []
    real = scheduler._gates

    async def counted(ticket, *args, **kwargs):
        gates.append(ticket.id)
        return await real(ticket, *args, **kwargs)

    monkeypatch.setattr(scheduler, "_gates", counted)
    final = await scheduler.run_ticket("T-001")
    # neither gates nor reviewer for the half-done work: only once it delivers
    assert [r.role for r in final.runs] == ["autor", "autor", "auditor"] and len(gates) == 1
    assert final.state == M.AWAITING_HUMAN and final.round == 1 and M.ESCALATED not in _states(final)
    assert [h.note for h in final.history if h.state == M.REWORK] == ["el autor pide otro plan sin evidencia comprobable"]
    second = json.loads(log.read_text(encoding="utf-8").splitlines()[1])["text"]
    assert context.REPLAN_UNPROVEN in second and context.NO_CHANGES_MARK not in second
    assert not any("replantear" in i["text"] for i in _notice(hub, final))


async def test_a_mark_without_evidence_cannot_repeat_for_ever_nor_stop_the_ticket(repo, monkeypatch):
    hub, scheduler = _start(repo, monkeypatch, f"{REPLAN_MARK} es muy difícil\n", times=99, max_rounds=1)
    final = await scheduler.run_ticket("T-001")
    assert [r.role for r in final.runs] == ["autor", "autor", "auditor"] and final.round == 1
    assert final.state == M.AWAITING_HUMAN and M.ESCALATED not in _states(final)
    assert ["su marca se ignora" in h.note for h in final.history if h.aside] == [True]


async def test_an_author_that_adds_the_evidence_then_escalates(repo, monkeypatch):
    _, scheduler = _start(repo, monkeypatch, f"{REPLAN_MARK} {WHY}\n\n- parte_2.txt:1 choca\n", times=2)
    final = await scheduler.run_ticket("T-001")         # the file it cites is there only in its second turn
    assert final.state == M.ESCALATED and final.round == 1 and final.last_note == f"{REPLAN_NOTE} {WHY}"
    assert [r.role for r in final.runs] == ["autor", "autor"]


async def test_with_both_marks_the_permission_rules(repo, monkeypatch):
    _, scheduler = _start(repo, monkeypatch, REPORT.replace("\n\n", f"\n{PERMISSION_MARK} ejecutar npm ci\n", 1))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and final.last_note == "el autor pide permiso: ejecutar npm ci"


# -- what it did stays, and a requeue goes on from there -------------------------------------------------------


async def test_the_branch_is_kept_and_a_requeue_goes_on_over_it(repo, monkeypatch):
    hub, scheduler = _start(repo, monkeypatch, REPORT)
    first = await scheduler.run_ticket("T-001")
    before = git(first.worktree, "rev-parse", "HEAD")
    leave_note(hub.state_dir, "T-001", "usa divide en su lugar")
    assert cli.main(["ticket", "requeue", "T-001", "-C", str(repo)]) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and final.worktree == first.worktree
    assert git(final.worktree, "merge-base", before, "HEAD") == before
    assert {"parte_1.txt", "parte_2.txt"} <= set(git(final.worktree, "ls-files").split())


# -- what the Maestro and the person are told ------------------------------------------------------------------


async def test_the_notice_carries_the_reason_and_the_evidence_and_says_what_it_is(repo, monkeypatch):
    hub, scheduler = _start(repo, monkeypatch, REPORT, times=2)
    final = await scheduler.run_ticket("T-001")
    [item] = _notice(hub, final)
    text = item["text"]
    assert item["urgent"] and not item["gathers"]
    assert "Es para replantear el encargo, no un permiso" in text and WHY in text
    # what the agent wrote is quoted, line by line, and only what goes with the mark
    assert resultado.QUOTE + "- src/calc.py:5 define `divide`, y ninguna otra" in text
    assert resultado.QUOTE + "- el criterio 2 pide usarla" in text
    assert "Una parte." not in text and resultado.CITED in text and "vez que su autor" not in text
    assert "Atascado" in notices.for_ticket(final, final.last_note).title

    hub.mailbox.transition("T-001", M.QUEUED, "vuelve a la cola", by="humano")
    again = await scheduler.run_ticket("T-001")
    assert again.state == M.ESCALATED
    assert "Es la 2.ª vez que su autor lo pide" in _notice(hub, again)[-1]["text"]


async def test_long_evidence_is_cut_and_says_so(repo, monkeypatch):
    lines = "\n".join(f"línea {i} " + "x" * 400 for i in range(30))
    hub, scheduler = _start(repo, monkeypatch, f"{REPLAN_MARK} {WHY}\n```\n{lines}\n```\n")
    text = _notice(hub, await scheduler.run_ticket("T-001"))[0]["text"]
    assert f"y {30 - avisos.EVIDENCE_LINES} línea(s) más en su informe" in text
    assert len(text) < resultado.LIMIT + avisos.EVIDENCE_LINES * (avisos.EVIDENCE_WIDTH + 5) + 300


@pytest.mark.parametrize("why", ["el criterio 1 choca con el 3", "el criterio 2 pide permiso a otro servicio",
                                 "el cálculo no converge con esa fórmula", "no cabe en el presupuesto de memoria"])
async def test_a_reason_with_the_words_of_another_cause_is_not_taken_for_it(repo, monkeypatch, why):
    """An explored ticket would even be started again on its own for «no converge» (core/exploracion.py)."""
    hub, scheduler = _start(repo, monkeypatch, f"{REPLAN_MARK} {why}\n\n- src/calc.py:5\n",
                            explored={"from": "claude:opus@high", "to": "claude:opus@medium"})
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and final.last_note.startswith(REPLAN_NOTE)
    assert final.waiting_for()["kind"] == "escalated"
    assert why in _notice(hub, final)[0]["text"]             # the Maestro still reads it


def test_the_autopilot_does_not_take_it_for_a_permission(repo):
    profile = load_profile(repo)
    profile.save_session(autopilot=True)
    for kind in ("implement", "research"):
        ticket = Ticket(id="T-001", title="x", kind=kind, state=M.ESCALATED)
        note = replan_note(ticket, "el criterio 2 pide permiso")
        ticket.history.append(HistoryItem(state=M.ESCALATED, by="orq", note=note))
        assert autopilot.may_accept(profile, ticket, caller.MAESTRO) is not None
    assert "por otra razón que un permiso" in autopilot.may_accept(profile, ticket, caller.MAESTRO)


# -- reading the mark ------------------------------------------------------------------------------------------


def test_what_is_a_reason_and_what_is_nothing():
    for why in ("no hay ninguna función así", "no existe el archivo", "nada de lo que pide existe"):
        assert context.replan_asked(f"{REPLAN_MARK} {why}\n") == (why, []), why
    for nothing in ("nada", "Nada.", "nada (todo hecho)", "ninguno", "-", "N/A", "no", ""):
        assert context.replan_asked(f"{REPLAN_MARK} {nothing}\nsrc/calc.py") is None, nothing
    # only at the start of the report, or after a permission mark that asks for nothing
    assert context.replan_asked(f"# Informe\n{REPLAN_MARK} x\n") is None
    assert context.replan_asked(f"{PERMISSION_MARK} nada\n{REPLAN_MARK} x\n") == ("x", [])
    assert context.author_blocked_by(f"{REPLAN_MARK} x\n> {PERMISSION_MARK} citado\n", []) is None


def test_what_counts_as_evidence(tmp_path):
    folder = tmp_path / "wt"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "a.py").write_text("x\n", encoding="utf-8")
    (tmp_path / "fuera.py").write_text("x\n", encoding="utf-8")

    def proven(under: str) -> bool:
        return context.replan_proven(f"{REPLAN_MARK} motivo\n{under}", folder)

    for good in ("- `src/a.py:3-9`: no", "mira src/a.py.", "[a](src/a.py#L3)", "src\\a.py:1", "src/a.py::test_x",
                 str(folder / "src" / "a.py") + ":3", "## Evidencia\nsrc/a.py:1", "```\nsalida\n```", "> salida"):
        assert proven(good), good
    for bad in ("", "src no la tiene", "en src/", "solo prosa, sin nada.", "../fuera.py", str(tmp_path / "fuera.py"), "src/b.py:1", "y/o . .. / ...",
                "\\\\servidor\\recurso\\a.py", "```\n```", ">", "## Qué hice\nsrc/a.py"):
        assert not proven(bad), bad
    assert not context.replan_proven(f"{REPLAN_MARK} src/a.py:3 no vale\n", folder)     # under the mark, not beside it


# -- the instructions ------------------------------------------------------------------------------------------


def test_the_instructions_are_there_and_short(repo):
    ticket = Ticket(id="T-001", kind="implement", title="x", author=AgentReq(model="opus"))
    profile = load_profile(repo)
    assert context.REPLAN_RULE in context.author_brief(ticket, profile, "wt", "orq/t-1")
    assert REPLAN_MARK not in context.research_brief(ticket, profile)
    assert len(context.REPLAN_RULE.split()) <= 60
    text = maestro.INSTRUCTIONS
    told = text[text.index("    Si escala con «el autor pide replantear»"):text.index("- `orq ticket compuertas <id>`")]
    assert len(told.split()) <= 50
    for order in ("nota", "requeue", "orq ticket alcance", "orq ticket criterios", "pártelo", "--reason alcance"):
        assert order in told
