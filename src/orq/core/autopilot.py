"""Autopilot: the agents of a project decide the routine by themselves.

Off, an author asks the person for whatever its rules do not allow (core/permissions.py), and nobody
answering within the wait denies it: at night, work stops at the first command off the list. On, each
agent works in its engine's own automatic mode, as the person works with Claude Code or agy by hand:

- a Claude author runs with ``--permission-mode auto``: what is harmless runs, what Claude Code's
  classifier finds delicate is refused with its reason, and the agent delivers what it has and says what
  it lacked. Its writes stay inside its worktree (``write_guard``), its deny rules still win;
- an agy Maestro's hook stops asking the person and lets agy's own review decide (core/agy_hook.py);
- what only the person decides (approving, integrating, deleting, pushing) stays closed either way.

It is chosen per project (``session.json``), from the phone or with ``orq piloto on|off``. From the phone
it also switches the Claude authors already working (``apply_to_running``; otherwise one that started just
before the switch would go on asking for every command). ``orq piloto`` runs in another process: it reaches
only the agents launched after it.
"""

from __future__ import annotations

import json
from pathlib import Path

KEY = "autopilot"


def autopilot(hub) -> bool:
    return autopilot_of(hub.profile)


def autopilot_of(profile) -> bool:
    """The same, from a process that has the profile but no hub (``orq ticket aceptar``). While full power is on
    (core/pleno.py) it counts as on; when it ends, it is again what the person left it at."""
    from . import pleno

    return person_autopilot(profile) or pleno.active_of(profile) is not None


def person_autopilot(profile) -> bool:
    """The autopilot as the person left it, without counting full power."""
    return bool(profile.load_session().get(KEY))


#: read-only kinds whose escalation for a permission the Maestro may close when the report is enough. Not
#: ``asset``, which never writes either but delivers images the person chooses from, not a report
ACCEPTABLE_KINDS = ("research", "audit_only", "spec_review")


def may_accept(profile, ticket, caller: str, *, own_project: bool = True) -> str | None:
    """Why ``orq ticket aceptar`` may not close this ticket for this caller, or None when it may.

    With the autopilot on, the Maestro may close a read-only ticket that escalated because its agent lacked a
    permission, when the report it delivered is there: what was blocked was secondary. Nothing else: a ticket
    that writes code, one stopped for any other reason, or one without a report stays the person's, and so
    does everything with the autopilot off. The person may always (they could approve it anyway).

    ``own_project``: False for the Maestro of another project (``-C``). Full power counts as the autopilot only for
    the Maestro of its own project (core/pleno.py); for that one, only the person's autopilot counts."""
    from . import caller as callers, context, models as M

    if caller not in (callers.PERSON, callers.MAESTRO):
        return "`orq ticket aceptar` es del Maestro: un agente de un ticket no cierra tickets."
    if ticket.kind not in ACCEPTABLE_KINDS or ticket.kind not in M.READ_ONLY_KINDS:
        return (f"{ticket.id} es {ticket.kind}: solo se aceptan así los tickets de solo lectura "
                f"({', '.join(ACCEPTABLE_KINDS)}). Un ticket que escribe código lo decide la persona.")
    waiting = ticket.waiting_for() or {}
    if ticket.state != M.ESCALATED or waiting.get("kind") != "permission":
        return (f"{ticket.id} está {ticket.state_label()}"
                + ("" if ticket.state != M.ESCALATED else " por otra razón que un permiso")
                + ": solo se acepta así un ticket escalado porque a su agente le faltó un permiso.")
    report = context.delivered_report(ticket.delivery)
    if not context.substantial_report(report):
        return f"{ticket.id} no tiene un informe entregado que baste: lo decide la persona."
    if caller == callers.MAESTRO and not (autopilot_of(profile) if own_project else person_autopilot(profile)):
        return (f"El piloto automático está apagado: cerrar {ticket.id} lo decide la persona. Cuéntale qué entregó el "
                f"informe y qué quedó bloqueado; desde «Te esperan» puede cerrarlo (Aprobar) o concederle el permiso.")
    return None


def set_autopilot(hub, on: bool) -> None:
    """Switching the autopilot off switches full power off too (core/pleno.py), as ``orq piloto off`` does."""
    hub.profile.save_session(**{KEY: bool(on)})
    if not on:
        from . import pleno

        ended = pleno.turn_off(hub.profile.state_dir, by="humano", why="se apagó el piloto automático")
        if ended is not None:
            pleno.announce_end(hub.profile, ended, wait=False)


def autopilot_in(state_dir: Path) -> bool:
    """The same, read from a process that only has the state folder (the agy hook)."""
    from . import pleno

    try:
        if json.loads((Path(state_dir) / "session.json").read_text(encoding="utf-8")).get(KEY):
            return True
    except (OSError, ValueError, AttributeError):
        return False
    return pleno.active_in(state_dir) is not None


async def apply_to_running(hub, on: bool) -> int:
    """Switches the Claude authors working now to the automatic mode, or back. How many it switched."""
    from ..adapters.base import MODE_AUTHOR

    switched = 0
    for run in list(getattr(hub, "runs", {}).values()):
        spec = run.spec
        if spec.engine != "claude" or spec.mode != MODE_AUTHOR or not getattr(run, "running", False):
            continue
        if spec.autopilot == bool(on):
            continue
        if await run.set_mode("auto" if on else "acceptEdits"):
            spec.autopilot = bool(on)
            switched += 1
    return switched
