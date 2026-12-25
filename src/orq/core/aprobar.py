"""Approving a ticket, the same from the command, the interface and the phone.

Approving closes a ticket only when that leaves nothing behind. An ``implement`` or ``spike`` whose branch holds work
the project does not have yet stays waiting, approved, for ``orq ticket integrate``; an escalated one is refused, since
taking it as it is means integrating it. The three doors show the same words (``Approval.text``, ``Refused``).

Who may approve is each door's matter: the interface and the phone are the person's, and the command looks at who runs
it (``ordenes/ticket_ciclo.py``: a Maestro without full power does not approve what is being reviewed).
"""

from __future__ import annotations

from dataclasses import dataclass

from ..config import Profile
from . import integrate, models as M, worktrees
from .mailbox import Mailbox, MailboxError


class Refused(Exception):
    """It cannot be approved as it is; the message says what to do instead."""


@dataclass(frozen=True)
class Approval:
    closed: bool
    #: what the person reads
    text: str


def unintegrated(profile: Profile, ticket: M.Ticket) -> bool:
    """Whether closing a ticket would leave work of its branch out of the project (``integrate.left_out``). Raises
    ``Refused`` when git could not say: then it is neither closed nor said to be left out. It runs git, which may
    rehearse a merge: with an event loop, call it in a thread and hand ``approve`` the answer."""
    if ticket.kind not in ("implement", "spike"):
        return False
    left = integrate.left_out(profile, ticket)
    if left is None:
        raise Refused(f"no se pudo comprobar la rama {integrate.branch_of(ticket)}: repite la orden")
    return left


def approve(profile: Profile, box: Mailbox, ticket_id: str, note: str = "", by: str = "humano",
            left_out: bool | None = None) -> Approval:
    """Approve a ticket: closed, or approved and waiting to be integrated. ``left_out``: what ``unintegrated`` said of
    it, if it was already asked. Raises ``Refused``, or ``MailboxError`` when its state does not allow it."""
    ticket = box.get(ticket_id)
    if left_out is None:
        left_out = unintegrated(profile, ticket)
    if left_out and ticket.state == M.ESCALATED:
        # approving would close it with its branch left out: what the person means is integrating it as it is
        raise Refused(f"{ticket.id} tiene una rama sin integrar; aprobarlo lo cerraría sin ella. Para aceptarlo como "
                      f"está: `orq ticket integrate {ticket.id}`, o «Integrar» en su ficha; para cerrarlo sin integrar: "
                      f"`orq ticket close {ticket.id}`.")
    # one whose integration is already asked for is left to the transition, which says so
    if left_out and ticket.state in (M.REVIEW, M.AWAITING_HUMAN) and not ticket.merge_requested:
        return _without_closing(profile, box, ticket, note, by)
    box.transition(ticket.id, M.DONE, note or "aprobado", by=by)
    return Approval(True, f"{ticket.id} cerrado")


def _without_closing(profile: Profile, box: Mailbox, ticket: M.Ticket, note: str, by: str) -> Approval:
    """The person approved work that is not integrated yet: closing the ticket would leave it out, so it waits,
    approved, for its integration."""
    branch = integrate.branch_of(ticket)
    said = (f"{note or 'aprobado'} (sin cerrar: su trabajo está sin integrar en {branch}; para traerlo: "
            f"orq ticket integrate {ticket.id})")
    reviewing = ticket.state == M.REVIEW
    if reviewing:
        ticket = box.transition(ticket.id, M.AWAITING_HUMAN, said, by=by)
    else:
        ticket.history.append(M.HistoryItem(state=ticket.state, by=by, note=said))
    if reviewing or not ticket.delivered_commit:
        # what is approved is what the branch holds now: a commit that lands later is said when integrating it
        code, tip = worktrees._git(profile.root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
        ticket.delivered_commit = tip if code == 0 and tip else ticket.delivered_commit
    box.save(ticket)
    target = profile.integrate.branch or "la rama del proyecto"
    return Approval(False, f"{ticket.id} aprobado, pero no se cierra: su trabajo está en la rama {branch} y todavía no en "
                           f"{target}. Queda esperándote, listo para: orq ticket integrate {ticket.id}, o «Integrar» en su "
                           f"ficha (para cerrarlo sin integrarlo: orq ticket close {ticket.id})")


class Unmoved(Mailbox):
    """The mailbox for a request that runs in a thread while the session goes on (``integrate.request``: its early look
    may take a minute). It reads the ticket, looks, and writes it back: if the person cancelled it or orq moved it
    meanwhile, writing what was read before would undo that. This one refuses instead, and nothing is asked for."""

    def __init__(self, box: Mailbox) -> None:
        super().__init__(box.dir)

    def save(self, ticket: M.Ticket) -> M.Ticket:
        now = self.get(ticket.id)
        if now.updated != ticket.updated:
            raise MailboxError(f"{ticket.id} cambió mientras se comprobaba (está {now.state_label()}): no se ha pedido "
                               f"nada. Míralo y, si sigue haciendo falta, pídelo otra vez.")
        return super().save(ticket)
