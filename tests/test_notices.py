"""What a notice on the phone says (core/notices.py): written for a person, not for a terminal."""

from __future__ import annotations

from orq.core import notices as N
from orq.core.models import AgentReq, Decision, Ticket


def _ticket(state, **more):
    base = dict(id="T-012", kind="implement", title="Calendario de horas libres sin reservas dobles",
                author=AgentReq(model="sonnet"), state=state)
    base.update(more)
    return Ticket(**base)


def test_a_ready_ticket_says_who_approved_it_and_carries_no_path_or_command():
    ticket = _ticket("AWAITING_HUMAN")
    ticket.verdicts = [{"reviewer": "codex:gpt-5.5@high", "verdict": "APPROVE", "findings": 1, "verified": 1}]
    note = (r"listo para que lo revises: rama orq/t-012 en C:\Users\usuario\AppData\Local\orq\state\x\worktrees\T-012. "
            "Para integrarlo: orq ticket integrate T-012")
    told = N.for_ticket(ticket, note)
    assert told.title == "Listo para integrar: Calendario de horas libres sin reservas dobles"
    assert told.text == "Aprobado por gpt-5.5, queda 1 hallazgo menor. · T-012"
    assert (told.level, told.group, told.ticket) == (N.NORMAL, "T-012", "T-012")
    # without a verdict, the note, still clean
    bare = N.for_ticket(_ticket("AWAITING_HUMAN"), note)
    assert "C:\\" not in bare.text and "orq ticket" not in bare.text and bare.text.endswith("T-012")


def test_failures_and_stuck_tickets_are_urgent_and_say_why_in_plain_words():
    failed = N.for_ticket(_ticket("FAILED", title="Entorno de pruebas con Docker Compose", id="T-010"),
                          "compuerta e2e: la base de datos no arrancó (el puerto 5432 ya estaba en uso)")
    assert failed.title == "Falló: Entorno de pruebas con Docker Compose" and failed.level == N.URGENT
    assert failed.text == "Prueba e2e: la base de datos no arrancó (el puerto 5432 ya estaba en uso). · T-010"
    stuck = N.for_ticket(_ticket("ESCALATED", id="T-002", title="Iconos de laboratorio"),
                         "tras 2 rondas de corrección sigue fallando: auditor (agy:gemini-4-neon@medium) pide cambios")
    assert stuck.title == "Atascado: Iconos de laboratorio"
    assert stuck.text == "El revisor sigue pidiendo cambios tras 2 rondas. Decide tú. · T-002"
    asks = N.for_ticket(_ticket("ESCALATED"), "el autor pide permiso: ejecutar `npm pack simple-icons`")
    assert asks.title.startswith("Falta un permiso:") and "agy:" not in asks.text


def test_a_permission_names_the_model_the_command_and_the_wait():
    question = ("autor de T-014 (claude:sonnet) pide usar Bash: npm pack simple-icons\n"
                "Para qué: Descargar los logos de los laboratorios\n"
                "«Permitir siempre en este proyecto» añade la regla Bash(npm pack*).")
    told = N.for_decision(Decision(id="D-007", question=question, kind="permiso", tickets=["T-014"]))
    # who asks and for what in a few words; the command, its paths and why are in Te esperan
    assert told.title == "Sonnet (autor) pide un permiso" and told.level == N.URGENT and told.group == "D-007"
    assert told.text == "Ejecutar npm pack · T-014"
    maestro = N.for_decision(Decision(id="D-008", kind="permiso", question=r"maestro (agy:gemini-4-neon) pide usar Write: C:\x\notas.txt"))
    assert maestro.title == "El Maestro pide un permiso" and maestro.text == "Escribir notas.txt"
    web = N.for_decision(Decision(id="D-010", kind="permiso", question="maestro (claude:opus) pide usar WebFetch: https://docs.unity3d.com/Manual/x.html"))
    assert web.text == "Abrir docs.unity3d.com"


def test_a_question_and_a_reply_are_plain_text_and_can_wait():
    asked = N.for_decision(Decision(id="D-004", question="¿Hasta cuándo se puede cancelar una reserva sin coste?",
                                    options=["Hasta 24 h antes", "Siempre"], recommended="Hasta 24 h antes",
                                    interim="Hasta 24 h antes"))
    assert asked.title == "El Maestro pregunta" and asked.level == N.NORMAL
    assert asked.text == "¿Hasta cuándo se puede cancelar una reserva sin coste? Sigue con «Hasta 24 h antes»."
    reply = N.for_reply("Va bien. Ahora mismo:\n\n- **T-013** (cobro): `sonnet` arregla el webhook.\n- **T-014**: qwen revisa.")
    assert reply.title == "Maestro" and reply.group == "reply"
    assert reply.text == "Va bien. Ahora mismo: T-013 (cobro): sonnet arregla el webhook. T-014: qwen revisa."
    long = N.for_reply("palabra " * 80)
    assert len(long.text) <= N.TEXT_MAX and long.text.endswith("…") and "caracteres" not in long.text


PROJECT = r"C:\Users\usuario\proyectos\reservas"
# Two requests of a Maestro as they looked before paths were shortened at the source: long, deep paths
READ_TWO = (r"maestro (claude:opus) pide usar PowerShell: Get-Content " + PROJECT
            + r"\src\Reservas.Api\Modules\Features\Pagos\Domain\Contracts\Reservas.Pagos.csproj, " + PROJECT
            + r"\src\Reservas.Api\Modules\Features\Calendario\Domain\Contracts\Reservas.Calendario.csproj"
            + "\nPara qué: Show Pagos and Calendario project references"
            + "\n«Permitir siempre en este proyecto» añade la regla PowerShell(Get-Content*).")
WRITE_ONE = (r"maestro (claude:opus) pide usar Write: " + PROJECT + r"\.claude\relevo\encargos\T-cancelar-sin-coste.md"
             + "\nPara qué: " + r".claude\relevo\encargos\T-cancelar-sin-coste.md")


def test_a_permission_notice_never_carries_a_long_path():
    read = N.for_decision(Decision(id="D-008", kind="permiso", question=READ_TWO))
    assert read.title == "El Maestro pide un permiso"
    assert read.text == "Ejecutar Get-Content"
    write = N.for_decision(Decision(id="D-009", kind="permiso", question=WRITE_ONE))
    assert write.text == "Escribir T-cancelar-sin-coste.md"
    assert "Users" not in read.text + write.text


def test_the_question_itself_shows_a_file_relative_to_the_project():
    from pathlib import Path

    from orq.core import permissions as P

    root = [Path(PROJECT)]
    assert P.describe("Write", {"file_path": PROJECT + r"\.claude\relevo\encargos\T-cancelar-sin-coste.md"}, root) \
        == ".claude/relevo/encargos/T-cancelar-sin-coste.md"
    # outside the project it says so: that is the case where the person most needs to notice
    assert P.describe("Write", {"file_path": r"C:\Users\usuario\AppData\Local\Temp\x\notas.txt"}, root) \
        == "fuera del proyecto: …/x/notas.txt"
    command = "Get-Content " + PROJECT + r"\src\Reservas.Api\Reservas.Calendario.csproj"
    assert P.describe("PowerShell", {"command": command}, root) == "Get-Content Reservas.Calendario.csproj"
    assert not P.worth_saying(r".claude\relevo\x.md", ".claude/relevo/x.md")
    assert P.worth_saying("Show Pagos and Calendario project references", "x")


def test_a_decision_notice_carries_what_the_phone_may_answer_from_it():
    """The person answers a permission or a question from the notification itself."""
    question = "auditor de T-014 (claude:sonnet) pide usar Bash: npm test"
    perm = N.for_decision(Decision(id="D-011", kind="permiso", question=question, tickets=["T-014"],
                                   options=["Permitir", "Permitir siempre en este proyecto", "Rechazar"]))
    assert (perm.decision, perm.answers, perm.free) == ("D-011", ("Permitir", "Rechazar"), False)
    asked = N.for_decision(Decision(id="D-012", question="¿Con qué se mandan los correos?",
                                    options=["Un servicio con API", "Un servidor SMTP propio", "x" * 80]))
    assert (asked.decision, asked.answers, asked.free) == ("D-012", ("Un servicio con API", "Un servidor SMTP propio"), True)
    ready = N.for_reply("Listo.")
    assert (ready.decision, ready.answers) == ("", ())
