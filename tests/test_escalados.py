"""Escalations that do not need the person (T-016).

B: «I could not» against «I did it and something secondary is left unchecked»: the permission mark only when the
   work cannot be delivered, a «## Sin verificar» section otherwise, and the commit of an agent's copy in its brief.
C: with the autopilot on, the Maestro closes a read-only ticket that escalated for a permission when its report is
   enough (``orq ticket aceptar``); nobody else gains anything.
D: a ticket that writes code gets a reviewer of another laboratory by default; ``--sin-revision`` says otherwise.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from conftest import git

from orq import cli
from orq.adapters import agy as agy_adapter, claude as claude_adapter
from orq.adapters.base import MAESTRO_ONLY, PERSON_ONLY
from orq.config import load_profile
from orq.core import autopilot, caller, context, models as M
from orq.core.hub import Hub
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler
from orq.ordenes import comun, ticket_crear

REPORT = ("# Informe\n\n" + "Lo que se pidió, respondido con `src/calc.py:5` y su contexto. " * 12
          + "\n\n## Sin verificar\n- no pude ejecutar `git ls-files` para confirmar que no hay archivos sin seguimiento\n")
BLOCKED = "**BLOQUEADO POR PERMISO:** ejecutar `git ls-files` para confirmar la lista de archivos\n\n" + REPORT


def box_of(repo) -> Mailbox:
    return Mailbox(load_profile(repo).state_dir / "mailbox")


def as_maestro(monkeypatch) -> None:
    monkeypatch.setenv("ORQ_MODE", "maestro")
    monkeypatch.setenv("ORQ_ROLE", "maestro")


def as_person(monkeypatch) -> None:
    monkeypatch.delenv("ORQ_MODE", raising=False)
    monkeypatch.delenv("ORQ_ROLE", raising=False)


# -- B: what read-only agents are told -------------------------------------------------------------------------


def test_the_mark_is_only_for_work_that_cannot_be_delivered(repo):
    profile = load_profile(repo)
    ticket = Ticket(id="T-001", title="auditar", kind="research", author=AgentReq(engine="agy", model="gemini-4-neon"))
    brief = context.research_brief(ticket, profile, commit="0123456789abcdef")
    assert "solo si sin ese permiso NO puedes entregar lo que se te pidió" in brief
    assert "«## Sin verificar»" in brief
    assert "Tu copia es exactamente el commit `0123456789`" in brief
    # without a copy (a Claude researcher reads the project itself) nothing is said about a commit
    assert "Tu copia es exactamente" not in context.research_brief(ticket, profile)


def test_the_unverified_section_in_one_line():
    assert context.unverified(REPORT) == ("no pude ejecutar `git ls-files` para confirmar que no hay archivos sin "
                                          "seguimiento")
    assert context.unverified("# Informe\n\nTodo.\n\n## Sin verificar\nNada.\n") is None
    assert context.unverified("# Informe\n\nTodo comprobado.\n") is None
    two = "## Sin verificar\n- uno\n- dos\n\n## Anexo\n- no es de la sección\n"
    assert context.unverified(two) == "uno; dos"
    assert context.unverified("**Sin verificar:**\n- la red\n") == "la red"
    # short lines that start like «nothing» but say what was left are kept
    for said in ("No hay acceso a la red", "Sin permisos para ejecutar pytest", "Ningún test ejecutado",
                 "No hay pruebas de X", "Nada de la carpeta docs/"):
        assert context.unverified(f"## Sin verificar\n- {said}\n") == said, said
    for nothing in ("Nada.", "Ninguno", "No hay nada.", "-", "No.", "*Nada*"):
        assert context.unverified(f"## Sin verificar\n{nothing}\n") is None, nothing
    assert context.substantial_report(BLOCKED) and not context.substantial_report(
        "BLOQUEADO POR PERMISO: ejecutar npm\n\nNo pude empezar.")


def research_hub(repo, engine: str = "claude") -> tuple[Hub, Scheduler, list[str]]:
    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", title="auditoría", kind="research",
                              author=AgentReq(engine=engine, model="gemini-4-neon" if engine == "agy" else "opus",
                                              role="investigador")))
    return hub, scheduler, []


def answer_with(scheduler: Scheduler, text: str, briefs: list[str]) -> None:
    async def fake(ticket_id, req, brief, **_):
        briefs.append(brief)
        return SimpleNamespace(ok=True, text=text, denials=[], error="")

    scheduler._run_agent = fake


async def test_a_report_with_unverified_checks_and_no_mark_is_done(repo, capsys, monkeypatch):
    hub, scheduler, briefs = research_hub(repo)
    answer_with(scheduler, REPORT, briefs)
    ticket = await scheduler.run_ticket("T-001")
    assert ticket.state == M.DONE
    assert "quedó sin verificar: no pude ejecutar `git ls-files`" in ticket.history[-1].note
    as_person(monkeypatch)
    assert cli.main(["ticket", "show", "T-001", "-C", str(repo)]) == 0
    assert "quedó sin verificar: no pude ejecutar `git ls-files`" in capsys.readouterr().out
    # the phone's ticket card shows its last note
    from orq.rc.bridge import ticket_summary
    assert "quedó sin verificar" in ticket_summary(hub.mailbox.get("T-001"), hub.state_dir)["note"]


async def test_a_marked_report_still_escalates_and_says_it_was_delivered(repo):
    hub, scheduler, briefs = research_hub(repo)
    answer_with(scheduler, BLOCKED, briefs)
    ticket = await scheduler.run_ticket("T-001")
    assert ticket.state == M.ESCALATED
    note = ticket.history[-1].note
    assert "pide permiso: ejecutar `git ls-files`" in note and "el informe está entregado" in note
    assert ticket.waiting_for()["kind"] == "permission"


async def test_an_agent_on_a_copy_is_told_its_commit(repo):
    hub, scheduler, briefs = research_hub(repo, engine="agy")
    answer_with(scheduler, REPORT, briefs)
    await scheduler.run_ticket("T-001")
    head = git(repo, "rev-parse", "HEAD")
    assert f"Tu copia es exactamente el commit `{head[:10]}`" in briefs[0]


# -- C: the Maestro accepts a report that is enough, only with the autopilot on -------------------------------


def escalated(repo, kind: str = "research", text: str = BLOCKED, note: str = "pide permiso: ejecutar `git ls-files`",
              tid: str = "T-001") -> Ticket:
    box = box_of(repo)
    profile = load_profile(repo)
    path = profile.state_dir / "deliveries" / f"{tid}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    author = AgentReq(engine="claude", model="opus", role="autor")
    box.create(Ticket(id=tid, title="auditoría", kind=kind, author=author, delivery=str(path)))
    box.transition(tid, M.AUTHORING)
    return box.transition(tid, M.ESCALATED, f"informe en {path}; {note}")


def aceptar(repo, tid: str = "T-001", motivo: str = "el informe responde lo pedido; git ls-files era una comprobación de más") -> int:
    return cli.main(["ticket", "aceptar", tid, "--motivo", motivo, "-C", str(repo)])


def test_with_the_autopilot_off_the_maestro_may_not_accept(repo, monkeypatch, capsys):
    escalated(repo)
    as_maestro(monkeypatch)
    assert not autopilot.autopilot_of(load_profile(repo))
    assert aceptar(repo) == 2
    err = capsys.readouterr().err
    assert "piloto automático está apagado" in err and "lo decide la persona" in err
    assert box_of(repo).get("T-001").state == M.ESCALATED


def test_with_the_autopilot_on_the_maestro_closes_it_with_its_reason(repo, monkeypatch, capsys):
    escalated(repo)
    load_profile(repo).save_session(autopilot=True)
    as_maestro(monkeypatch)
    assert aceptar(repo) == 0
    ticket = box_of(repo).get("T-001")
    assert ticket.state == M.DONE
    last = ticket.history[-1]
    assert last.by == "maestro" and last.note.startswith("cerrado por el Maestro: el informe responde lo pedido")
    # the phone hears of it as of any change of state: the ticket's note says who closed it and why
    from orq.rc.bridge import ticket_summary
    assert "cerrado por el Maestro" in ticket_summary(ticket, load_profile(repo).state_dir)["note"]


def test_a_ticket_that_writes_code_is_never_accepted(repo, monkeypatch, capsys):
    escalated(repo, kind="implement", note="el autor pide permiso: ejecutar npm")
    load_profile(repo).save_session(autopilot=True)
    as_maestro(monkeypatch)
    assert aceptar(repo) == 2
    assert "Un ticket que escribe código lo decide la persona" in capsys.readouterr().err
    assert box_of(repo).get("T-001").state == M.ESCALATED


def test_only_an_escalation_for_a_permission_with_a_report(repo, monkeypatch, capsys):
    escalated(repo, note="no converge: 3 → 3 hallazgos", tid="T-001")
    escalated(repo, text="BLOQUEADO POR PERMISO: ejecutar npm\n\nNo pude empezar.", tid="T-002")
    load_profile(repo).save_session(autopilot=True)
    as_maestro(monkeypatch)
    assert aceptar(repo, "T-001") == 2
    assert "por otra razón que un permiso" in capsys.readouterr().err
    assert aceptar(repo, "T-002") == 2
    assert "no tiene un informe entregado que baste" in capsys.readouterr().err
    assert {box_of(repo).get(t).state for t in ("T-001", "T-002")} == {M.ESCALATED}


def test_an_agent_can_never_run_it(repo, monkeypatch, capsys):
    escalated(repo)
    load_profile(repo).save_session(autopilot=True)
    monkeypatch.setenv("ORQ_MODE", "author")
    monkeypatch.setenv("ORQ_ROLE", "autor")
    assert aceptar(repo) == 2
    assert "es de la persona" in capsys.readouterr().err
    assert box_of(repo).get("T-001").state == M.ESCALATED
    # and every engine's deny rules for its agents close it (built from PERSON_ONLY)
    assert "ticket aceptar" in MAESTRO_ONLY and "ticket aceptar" in PERSON_ONLY
    assert "Bash(orq ticket aceptar*)" in claude_adapter.AGENT_DENIED
    assert "PowerShell(orq ticket aceptar*)" in claude_adapter.AGENT_DENIED
    assert any("ticket aceptar" in rule for rule in agy_adapter.AUTHOR_DENY)
    assert caller.refusal("ticket aceptar", "agente:revisor") is not None
    # nothing else is widened for the Maestro: what was the person's still is
    assert autopilot.may_accept(load_profile(repo), box_of(repo).get("T-001"), "agente:autor") is not None


def test_the_person_may_accept_too_whatever_the_autopilot(repo, monkeypatch, capsys):
    escalated(repo)
    as_person(monkeypatch)
    assert aceptar(repo, motivo="me basta") == 0
    last = box_of(repo).get("T-001").history[-1]
    assert last.by == "humano" and last.note == "cerrado por la persona: me basta"


def test_the_app_already_closes_an_escalated_report(repo):
    """With the autopilot off, the person closes it from Te esperan: an escalated ticket offers «approve»
    (in the app, «Aprobar sin integrar» under «⋯»), which leaves it done."""
    from orq.rc.bridge import ticket_actions

    ticket = escalated(repo)
    assert "approve" in ticket_actions(ticket)


# -- D: a reviewer of another laboratory by default ------------------------------------------------------------


def new_implement(repo, *extra: str, agent: str = "claude:opus@high", kind: str = "implement") -> int:
    return cli.main(["ticket", "new", "--kind", kind, "--title", "cambio", "--agent", agent, "--difficulty", "S",
                     "--no-explorar", "--brief", "Toca src/calc.py", *extra, "-C", str(repo)])


@pytest.fixture
def engines(monkeypatch):
    installed = {"claude", "agy"}
    monkeypatch.setattr(ticket_crear, "_engine_installed", lambda engine: engine in installed)
    return installed


def test_implement_without_review_gets_one_of_another_lab(repo, engines, monkeypatch, capsys):
    as_person(monkeypatch)
    assert new_implement(repo) == 0
    ticket = box_of(repo).get("T-001")
    assert [r.label() for r in ticket.reviews] == ["agy:gemini-4-carbon@high"]      # top of the other lab's ladder
    assert "Revisor por defecto: agy:gemini-4-carbon@high" in capsys.readouterr().out
    assert new_implement(repo, agent="agy:gemini-4-neon@high", kind="spike") == 0
    assert [r.label() for r in box_of(repo).get("T-002").reviews] == ["claude:opus@high"]


def test_the_profile_ladders_choose_the_default(repo, engines, monkeypatch):
    (repo / "orq.toml").write_text('[evaluacion]\nescalones = [["claude:opus@high"], ["agy:gemini-4-neon@medium"]]\n',
                                   encoding="utf-8")
    as_person(monkeypatch)
    assert new_implement(repo) == 0
    assert [r.label() for r in box_of(repo).get("T-001").reviews] == ["agy:gemini-4-neon@medium"]


def test_a_rung_the_catalogue_lacks_goes_to_the_next_one(repo, engines, monkeypatch):
    """An account without Carbon (only Neon and Hydrogen): the ladder is walked down, not given up."""
    from orq.core import catalog

    real = catalog.model_problem
    monkeypatch.setattr(catalog, "model_problem",
                        lambda engine, model: "no está" if model == "gemini-4-carbon" else real(engine, model))
    as_person(monkeypatch)
    assert new_implement(repo) == 0
    assert [r.label() for r in box_of(repo).get("T-001").reviews] == ["agy:gemini-4-neon@high"]


def test_codex_reviews_when_no_ladder_has_another_lab(repo, engines, monkeypatch):
    engines.discard("agy")
    engines.add("codex")
    as_person(monkeypatch)
    assert new_implement(repo) == 0
    assert [r.label() for r in box_of(repo).get("T-001").reviews] == ["codex:codex@high"]
    # an author of OpenAI is not reviewed by OpenAI: Claude's ladder comes first
    assert new_implement(repo, agent="codex:codex@high") == 0
    assert [r.label() for r in box_of(repo).get("T-002").reviews] == ["claude:opus@high"]


def test_sin_revision_is_written_and_shown(repo, engines, monkeypatch, capsys):
    as_person(monkeypatch)
    assert new_implement(repo, "--sin-revision") == 0
    ticket = box_of(repo).get("T-001")
    assert ticket.reviews == [] and ticket.history[0].note == comun.NO_REVIEW_NOTE
    capsys.readouterr()
    assert cli.main(["ticket", "show", "T-001", "-C", str(repo)]) == 0
    assert "revisor: sin revisión (pedido con --sin-revision)" in capsys.readouterr().out
    # the app's timeline shows the ticket's history
    from orq.rc.bridge import ticket_full
    assert "sin revisión" in ticket_full(ticket, load_profile(repo).state_dir)["history"][0]["note"]
    with pytest.raises(SystemExit):
        new_implement(repo, "--sin-revision", "--review", "agy:gemini-4-neon@high")


def test_without_engines_of_another_lab_it_warns_and_creates_it_unreviewed(repo, engines, monkeypatch, capsys):
    engines.discard("agy")
    as_person(monkeypatch)
    assert new_implement(repo) == 0
    ticket = box_of(repo).get("T-001")
    assert ticket.reviews == [] and "no hay ningún motor de otro laboratorio" in ticket.history[0].note
    assert "no hay ningún motor de otro laboratorio instalado" in capsys.readouterr().err
    assert cli.main(["ticket", "show", "T-001", "-C", str(repo)]) == 0
    assert "revisor: sin revisión (no hay ningún motor de otro laboratorio instalado)" in capsys.readouterr().out


def test_a_named_reviewer_is_kept_and_research_gets_none(repo, engines, monkeypatch):
    as_person(monkeypatch)
    assert new_implement(repo, "--review", "agy:gemini-4-neon@medium") == 0
    assert [r.label() for r in box_of(repo).get("T-001").reviews] == ["agy:gemini-4-neon@medium"]
    assert cli.main(["ticket", "new", "--kind", "research", "--title", "lee", "--agent", "claude:opus@high",
                     "--brief", "Lee src/calc.py", "-C", str(repo)]) == 0
    assert box_of(repo).get("T-002").reviews == []
