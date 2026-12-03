"""``/plan`` and ``/goal`` for the Maestro, as in Claude Code and agy.

What the person writes to the Maestro (interface, phone, ``orq say``) can start with one of them:

- ``/plan <tarea>``: the Maestro investigates and proposes a plan without changing anything, and waits for
  the person to approve it. Claude Code: orq switches its session to plan mode (``set_permission_mode``),
  and the plan's approval (ExitPlanMode) comes to the person as a question («Aprobar el plan» or «Seguir
  planificando», with what to change). agy: its own ``/plan``. Measured on Claude Code 2.1.332 and agy
  1.5.20: Claude Code answers «/plan isn't available» to the command itself in print mode.
- ``/goal <condición>``: the Maestro keeps working until the condition holds. Both CLIs take it as the
  message (measured: Claude Code answers «Goal set: …»). ``/goal`` alone shows it, ``/goal clear`` ends it.

Other engines get the same request in words.
"""

from __future__ import annotations

import re

PLAN = "plan"
GOAL = "goal"
_NAMES = {"plan": PLAN, "planificar": PLAN, "planear": PLAN, "goal": GOAL, "objetivo": GOAL, "meta": GOAL}
_SLASH = re.compile(r"^\s*/(\w+)(?:\s+(.*))?$", re.DOTALL)

APPROVE = "Aprobar el plan"
KEEP_PLANNING = "Seguir planificando"

#: when a command opens a conversation, orq's opening goes first in a message of its own
OPENING_NOTE = ("[orq] Esto es solo el contexto de la conversación. La persona manda su primer mensaje justo después: "
                "responde únicamente «Listo».")

PLAN_IN_WORDS = ("Modo plan: investiga y propón un plan para lo que sigue, sin cambiar nada (ni archivos, ni tickets, "
                 "ni comandos que modifiquen algo). Termina con el plan y espera a que la persona lo apruebe.\n\n")
GOAL_IN_WORDS = ("Objetivo: sigue trabajando, turno tras turno, hasta que se cumpla esta condición, y dilo cuando se "
                 "cumpla o si es imposible:\n\n")


def parse(text: str) -> tuple[str | None, str]:
    """(``plan``/``goal``/None, the rest of the message)."""
    found = _SLASH.match(text or "")
    if not found:
        return None, text
    command = _NAMES.get(found[1].lower())
    if command is None:
        return None, text
    return command, (found[2] or "").strip()


def plan_question(plan: str) -> str:
    plan = (plan or "").strip()
    if len(plan) > 6000:
        plan = plan[:5999] + "…"
    return f"El Maestro propone este plan y espera tu aprobación:\n\n{plan}"


def plan_refused(answer: str | None) -> str:
    if answer is None:
        return ("Nadie aprobó el plan todavía. Sigue en modo plan: no cambies nada y espera a que la persona "
                "te diga algo.")
    if answer == KEEP_PLANNING:
        return "La persona quiere seguir planificando: pregúntale qué cambiar o mejora el plan, sin cambiar nada."
    return f"La persona no aprobó el plan y dice: {answer}\nAjusta el plan con eso, sin cambiar nada todavía."
