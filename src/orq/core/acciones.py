"""What can be done with a ticket, when and by whom: one set of rules for the interface and the phone.

The interface's ticket dialog (tui/screens.py) and the phone's bridge (rc/bridge.py) offer the same things for the same
ticket, so what is offered is decided here:

- ``actions``: what travels to the phone as the ticket's ``actions``;
- ``more_actions``: what the phone offers next to them without listing it (a note, setting a finding aside), and
  repeating only the gates (``orq ticket compuertas``), which has no order in the phone's protocol;
- ``refused_to``: who may. The interface and the phone are the person's doors: an agent of a ticket and the Maestro
  have the ``orq`` commands, each with its own limits, and are turned away here.

What is offered is a first look, without git. Doing it goes through what the ``orq`` command does (core/presupuesto.py
``change``, core/reassign.py ``reassign``, core/compuertas.py ``request``, core/review.py ``resolve``), whose own checks
have the last word on the ticket as it is by then.
"""

from __future__ import annotations

import math
from pathlib import Path

from . import caller as callers, compuertas, models as M, review
from .mailbox import MailboxError

NOTE = "note"
RESOLVE = "resolve"
GATES = "gates"


# -- when ------------------------------------------------------------------------------------------------------

def actions(ticket: M.Ticket) -> list[str]:
    """The actions of a ticket as the phone gets them."""
    allowed = []
    if ticket.state in (M.AWAITING_HUMAN, M.ESCALATED) and not ticket.merge_requested:
        # with its integration asked for, it waits for orq, not for the person: approving would close it unmerged
        allowed.append("approve")
        if ticket.kind in ("implement", "spike"):
            allowed.append("integrate")
    if ticket.state in (M.AWAITING_HUMAN, M.ESCALATED, M.INTERRUPTED, M.FAILED, M.PAUSED_QUOTA, M.DRAFT):
        allowed.append("requeue")
    from .reassign import ALLOWED_STATES as REASSIGN_STATES
    if ticket.state in REASSIGN_STATES and ticket.kind != "asset" and not ticket.merge_requested and not ticket.merged_commit:
        allowed.append("reassign")
    waiting = ticket.waiting_for() or {}
    if waiting.get("kind") == "budget":
        allowed.append("budget")            # raise it and send it back to the queue
    if ticket.state not in M.TERMINAL_STATES:
        allowed.append("cancel")
    return allowed


def more_actions(ticket: M.Ticket) -> list[str]:
    """What can be done besides ``actions``. A note and setting a finding aside, until the ticket closes, as in the
    phone; repeating its gates, when it stopped where ``orq ticket compuertas`` takes it."""
    out = []
    if not note_refusal(ticket):
        out.append(NOTE)
    if ticket.state not in M.TERMINAL_STATES and open_findings(ticket):
        out.append(RESOLVE)
    if _gates_may_repeat(ticket):
        out.append(GATES)
    return out


def note_refusal(ticket: M.Ticket) -> str:
    """Why a note makes no sense on this ticket; "" when it does."""
    if ticket.state in M.TERMINAL_STATES:
        return f"{ticket.id} ya está cerrado: una nota no llegaría a nadie."
    return ""


def open_findings(ticket: M.Ticket) -> list[dict]:
    """The findings of the last round that nobody set aside and that can be: those with a number."""
    return [item for verdict in review.round_verdicts(ticket.verdicts) for item in review.open_items(verdict)
            if item.get("n") is not None]


def reassign_roles(ticket: M.Ticket) -> list[str]:
    """Whose engine may be changed: ``author``, ``reviewer``. An audit has only its reviewer (core/reassign.py)."""
    if ticket.kind in ("audit_only", "spec_review"):
        return ["reviewer"]
    return ["author"] + (["reviewer"] if ticket.reviews or ticket.kind in ("implement", "spike", "validator") else [])


def _gates_may_repeat(ticket: M.Ticket) -> bool:
    """``compuertas.refusal`` without what needs git or the other processes (a clean folder, an author that left its
    branch alone): the order itself looks at that, and says it."""
    if ticket.kind not in ("implement", "spike") or ticket.merge_requested:
        return False
    if not ticket.worktree or not Path(ticket.worktree).is_dir():
        return False
    if ticket.state == M.AWAITING_HUMAN:
        return True
    if ticket.state in (M.REWORK, M.INTERRUPTED):
        return compuertas._in_rework_for_a_gate(ticket) or compuertas._repetition_cut(ticket)
    if ticket.state == M.ESCALATED:
        return compuertas._escalated_for_a_gate(ticket) or _author_stuck(ticket)
    return False


def _author_stuck(ticket: M.Ticket) -> bool:
    last = next((h for h in reversed(ticket.events) if h.state == M.ESCALATED), None)
    return last is not None and (last.note or "").startswith(compuertas._STUCK)


# -- who -------------------------------------------------------------------------------------------------------

def caller_here(profile, tickets: list[M.Ticket]) -> str:
    """Who runs this process, told as every ``orq`` command does (core/caller.py)."""
    from . import worktrees

    try:
        folders = [str(base) for base in worktrees.bases(profile)]
    except Exception:
        folders = []
    return callers.who(profile.state_dir, folders + [t.worktree for t in tickets if t.worktree])


def refused_to(who: str) -> str:
    """Why this caller may not act on tickets from the interface; "" when it may: it is the person."""
    if who == callers.PERSON:
        return ""
    whom = "el Maestro" if who == callers.MAESTRO else "un agente de un ticket"
    return (f"Las acciones de la ficha y las respuestas son de la persona, y esta interfaz la abrió {whom} (o desde la "
            f"carpeta de trabajo de un ticket). Ábrela desde la carpeta del proyecto.")


# -- doing it --------------------------------------------------------------------------------------------------

def new_budget(ticket: M.Ticket, value) -> float:
    """The new budget of a ticket that spent its own, in dollars. ``MailboxError`` when it would stop it again."""
    try:
        usd = float(value)
    except (TypeError, ValueError):
        usd = math.nan
    if not math.isfinite(usd):
        raise MailboxError("Di el presupuesto nuevo, en dólares.")
    spent = sum(r.cost_usd or 0 for r in ticket.runs)
    if usd <= spent:
        raise MailboxError(f"{ticket.id} ya gastó {spent:.2f} $: el presupuesto nuevo tiene que ser mayor.")
    return usd


def raise_budget(box, profile, ticket_id: str, value) -> str:
    """``orq ticket budget --usd`` by the person and back to the queue, as the phone's «Subir presupuesto»."""
    from . import presupuesto

    ticket = box.get(ticket_id)
    if "budget" not in actions(ticket):
        raise MailboxError(f"{ticket.id} está {ticket.state_label()}: su presupuesto ya no es lo que lo para.")
    usd = new_budget(ticket, value)
    try:
        presupuesto.change(box, profile, ticket.id, usd=usd, tokens=None, by=callers.PERSON)
    except SystemExit as exc:               # how that order says no
        raise MailboxError(str(exc)) from None
    box.transition(ticket.id, M.QUEUED, f"vuelve a la cola con {usd:g} $ de presupuesto", by=callers.PERSON)
    return f"{ticket.id} vuelve a la cola con {usd:g} $ de presupuesto."


def resolve(box, ticket_id: str, n: int, why: str, where: str = "") -> dict:
    """The person sets aside a finding of the last round, whatever its severity, with a reason (``orq ticket
    resolve``). ``where``: from which device, for the ticket's history."""
    ticket = box.get(ticket_id)
    try:
        item = review.resolve(ticket.verdicts, n, why, by=callers.PERSON, may_block=True)
    except review.ResolveError as exc:
        raise MailboxError(f"{ticket.id}: {exc}") from exc
    ticket.history.append(M.HistoryItem(
        state=ticket.state, by=callers.PERSON,
        note=f"hallazgo {item['n']} ({item['severity']}) resuelto{f' desde {where}' if where else ''}: {why}"))
    box.save(ticket)
    return item


def leave_note(profile, box, ticket_id: str, text: str) -> str:
    """``orq ticket note``: returns the warning that order gives when the note names files the author may not write."""
    from .context import paths_outside_scope
    from .scheduler import leave_note as leave

    ticket = box.get(ticket_id)
    refused = note_refusal(ticket)
    if refused:
        raise MailboxError(refused)
    if not text.strip():
        raise MailboxError("la nota está vacía")
    leave(profile.state_dir, ticket.id, text.strip(), by=callers.PERSON)
    outside = paths_outside_scope(text, ticket.scope.allowed_write_globs)
    if not outside:
        return ""
    return (f"La nota nombra {', '.join(outside[:5])}, fuera de lo que {ticket.id} puede tocar. Si el autor debe "
            f"cambiarlo, amplíalo con orq ticket alcance {ticket.id} --allow <glob>.")
