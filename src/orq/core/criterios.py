"""``orq ticket criterios <id>``: see and correct a ticket's acceptance criteria after it was created.

``--criteria`` used to be fixed when the ticket was created: a scope cut with a note left the old criterion written,
and the reviewer judged against it. The person or the Maestro removes and adds them (never a ticket's agent), saying
why. The history keeps what changed, the author and the reviewer get the criteria in force in their next brief with
a sentence that they changed and why, and an author already at work gets a note.

Not while an orq is working the ticket in an active state (the scheduler saves the ticket it read), as the scope
(core/alcance.py).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..config import Profile
from . import models as M
from .alcance import KINDS
from .events import shorten
from .mailbox import Mailbox, MailboxError


class CriteriosError(MailboxError):
    """Why the criteria are not changed, in words for whoever asked."""


@dataclass
class Changed:
    ticket: M.Ticket
    removed: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    #: a note was left for an author that already has the old criteria
    noted: bool = False
    #: what the person or the Maestro should know about what is already judged
    warnings: list[str] = field(default_factory=list)


def listing(ticket: M.Ticket) -> list[str]:
    """The criteria numbered as ``--quitar`` takes them."""
    return [f"{n}. {text}" for n, text in enumerate(ticket.acceptance_criteria, 1)]


def refusal(ticket: M.Ticket) -> str:
    """Why this ticket's criteria may not be changed now; "" when they may."""
    tid = ticket.id
    if ticket.state in (M.DONE, M.CANCELLED):
        return f"{tid} está cerrado ({ticket.state_label()}): sus criterios ya no se cambian; crea otro ticket"
    if ticket.state == M.MERGING:
        return f"{tid} se está integrando ahora: sus criterios ya no se cambian"
    if ticket.merge_requested:
        return f"{tid} ya está pedido para integrar: se integra lo que hay, no se le cambian los criterios"
    return ""


def change(profile: Profile, box: Mailbox, ticket_id: str, *, add: list[str] | None = None,
           remove: list[int] | None = None, caller: str, by: str, motivo: str = "", pleno=None) -> Changed:
    """Remove the criteria numbered ``remove`` and then add ``add``. ``caller`` is who really runs it
    (core/caller.py) and ``by`` what the history says. ``pleno``: the Maestro's full power when it is on: written in
    its trail first. Raises ``MailboxError`` with the reason when it may not. Under the ticket's lock."""
    from . import caller as callers
    from .reassign import ReassignError, _ticket_lock

    refused = callers.criterios_refusal(caller)
    if refused:
        raise CriteriosError(refused)
    motivo = " ".join((motivo or "").split())
    add = [" ".join(str(c).split()) for c in add or []]
    remove = sorted(set(remove or []))
    if any(not c for c in add):
        raise CriteriosError("un criterio de --poner está vacío")
    if not add and not remove:
        raise CriteriosError("di qué cambiar con --poner \"<criterio>\" o --quitar <n>")
    if not motivo:
        raise CriteriosError("di por qué cambian los criterios con --motivo \"<por qué>\" (lo leen el autor y el revisor)")
    ticket_id = ticket_id.strip().upper()
    try:
        with _ticket_lock(profile.state_dir, ticket_id):
            return _change(profile, box, ticket_id, add, remove, by=by, motivo=motivo, pleno=pleno)
    except ReassignError as exc:
        raise CriteriosError(str(exc)) from None


def _change(profile: Profile, box: Mailbox, ticket_id: str, add: list[str], remove: list[int], *, by: str,
            motivo: str, pleno) -> Changed:
    from .scheduler import claimed_elsewhere, leave_note

    ticket = box.get(ticket_id)
    refused = refusal(ticket)
    if refused:
        raise CriteriosError(refused)
    if ticket.state in M.ACTIVE_STATES and ticket.id in claimed_elsewhere(profile.state_dir):
        raise CriteriosError(f"un orq está trabajando {ticket.id} ({ticket.state_label()}) y al guardarlo podría "
                             f"perderse el cambio: repite la orden cuando salga de ese estado")
    old = list(ticket.acceptance_criteria)
    wrong = [n for n in remove if not 1 <= n <= len(old)]
    if wrong:
        raise CriteriosError(f"{ticket.id} tiene {len(old)} criterio(s): no hay número {', '.join(map(str, wrong))} "
                             f"(lístalos con orq ticket criterios {ticket.id})")
    kept = [c for n, c in enumerate(old, 1) if n not in remove]
    done = Changed(ticket, removed=[old[n - 1] for n in remove])
    for text in add:
        if text not in kept:
            kept.append(text)
            done.added.append(text)
    if kept == old:
        return done
    said = "; ".join([f"quitado «{shorten(c, 200)}»" for c in done.removed]
                     + [f"puesto «{shorten(c, 200)}»" for c in done.added])
    if pleno is not None:
        from . import pleno as P

        try:
            P.record(profile.state_dir, pleno, "orden", f"orq ticket criterios {ticket.id}: {said}"[:400],
                     motivo=motivo, ticket=ticket.id)
        except P.TrailError as exc:
            raise CriteriosError(str(exc)) from None
    ticket.acceptance_criteria = kept
    ticket.criteria_changes = [*ticket.criteria_changes, {"at": time.time(), "by": by, "motivo": motivo}]
    ticket.history.append(M.HistoryItem(state=ticket.state, by=by, note=f"criterios cambiados: {said}. Motivo: {motivo}",
                                        aside=True))
    box.save(ticket)
    if ticket.verdicts:
        done.warnings.append(f"{ticket.id} ya tiene veredictos dados con los criterios anteriores; para que se juzgue "
                             f"con los de ahora: orq ticket requeue {ticket.id}")
    started = ticket.kind in KINDS and (ticket.state in M.ACTIVE_STATES or (
        ticket.author is not None and any(r.role == ticket.author.role for r in ticket.runs)))
    if started:
        # it waits for the author's next turn: a change of criteria never sends the work back to it on its own
        leave_note(profile.state_dir, ticket.id, note_for_author(ticket, motivo), by=by, wait=True)
        done.noted = True
    return done


def note_for_author(ticket: M.Ticket, motivo: str) -> str:
    now = "\n".join(f"- {c}" for c in ticket.acceptance_criteria) or "- (ninguno: se retiraron todos)"
    return (f"Cambiaron los criterios de aceptación de tu ticket. Motivo: {motivo}\nLos vigentes, que sustituyen a los "
            f"de tu encargo:\n{now}")
