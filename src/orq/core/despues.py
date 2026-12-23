"""Tickets in order: ``orq ticket new … --despues-de T-NNN``, ``orq ticket despues``.

A ticket with ``after`` stays queued, and nothing of it is prepared or started, until every ticket named there is
resolved, so that its branch is born from a project branch that already brings that work:

- an implement or a spike: integrated in the project's branch, or closed as done with no branch left out of it;
- any other (research, audit_only, spec_review, validator, asset...): closed as done.

A named ticket that will not get there as it is (cancelled, failed, closed without integrating its branch) does not
let the one that waits start: orq says so once to the person and once to the Maestro, with what can be done.

The wait only holds a ticket that has not started. ``orq ticket despues`` shows, adds or takes away waits: the person
or the Maestro, never a ticket's agent.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..config import Profile
from . import models as M
from .mailbox import Mailbox, MailboxError

#: the kinds whose work has to reach the project's branch: closing them is not enough
CODE_KINDS = ("implement", "spike")

#: how a named ticket stands: "" resolved, WAITS still on its way, the rest will not get there as it is
WAITS, CANCELLED, FAILED, UNMERGED, MISSING = "waits", "cancelled", "failed", "unmerged", "missing"
STUCK = (CANCELLED, FAILED, UNMERGED, MISSING)

_SAID = {CANCELLED: "se canceló", FAILED: "falló", UNMERGED: "se cerró como hecho sin integrar su rama",
         MISSING: "ya no existe"}

#: how long what git said about a named ticket's branch is kept: the queue is looked at every second or two
GIT_KEPT_S = 10.0
_merged: dict[tuple, tuple[float, bool]] = {}


class DespuesError(MailboxError):
    """Why the waits are not changed, in words for whoever asked."""


def started(ticket: M.Ticket) -> bool:
    """Whether work on the ticket has already begun: then it waits for nobody any more."""
    return bool(ticket.runs or ticket.worktree) or any(h.state in M.ACTIVE_STATES for h in ticket.history)


def _branch_left_out(profile: Profile, ticket: M.Ticket) -> bool | None:
    """Whether the ticket's branch exists and holds work the project's branch does not have. None when git could not
    say: that is not kept, so the next look asks again."""
    from . import integrate, worktrees

    branch = integrate.branch_of(ticket)
    key = (str(profile.root), branch, ticket.updated)
    now = time.monotonic()
    kept = _merged.get(key)
    if kept is not None and now - kept[0] < GIT_KEPT_S:
        return kept[1]
    left = worktrees.branch_exists(profile.root, branch)
    if left is None:
        return None
    if left:
        target = profile.integrate.branch or worktrees.current_branch(profile.root) or "HEAD"
        merged = worktrees.merged_state(profile.root, branch, target)
        if merged is None:
            return None
        left = not merged
    _merged[key] = (now, left)
    return left


def standing(profile: Profile, named: M.Ticket | None) -> str:
    """How a named ticket stands for whoever waits for it: "" (resolved), ``WAITS`` or one of ``STUCK``."""
    if named is None:
        return MISSING
    if named.kind not in CODE_KINDS:
        if named.state == M.DONE:
            return ""
    elif named.merged_commit and named.state == M.DONE:
        return ""
    elif named.merged_commit and not named.merge_requested and named.state in (
            M.AWAITING_HUMAN, M.ESCALATED, M.FAILED, M.CANCELLED):
        # integrated and a closing step failed; unless it went back to its author and has newer work left out
        left = _branch_left_out(profile, named)
        if not left:
            return WAITS if left is None else ""     # not known: neither resolved nor stuck, looked at again
    elif named.state == M.DONE:
        left = _branch_left_out(profile, named)
        if left is None:
            return WAITS
        return UNMERGED if left else ""
    if named.state == M.CANCELLED:
        return CANCELLED
    return FAILED if named.state == M.FAILED else WAITS


def _find(box: Mailbox, ticket_id: str, known: dict[str, M.Ticket]) -> tuple[M.Ticket | None, bool]:
    """``(the named ticket, readable)``; an unreadable file is not a missing ticket."""
    if ticket_id in known:
        return known[ticket_id], True
    try:
        return box.get(ticket_id), True
    except MailboxError:
        return None, True
    except (OSError, ValueError):
        return None, False


def pending(profile: Profile, box: Mailbox, ticket: M.Ticket,
            known: dict[str, M.Ticket] | None = None) -> list[tuple[str, str]]:
    """What a ticket that has not started still waits for: ``[(id, how it stands)]``. Empty: nothing holds it."""
    if not ticket.after or ticket.state in M.TERMINAL_STATES or started(ticket):
        return []
    out = []
    for ticket_id in ticket.after:
        named, readable = _find(box, ticket_id, known or {})
        how = standing(profile, named) if readable else WAITS
        if how:
            out.append((ticket_id, how))
    return out


def line(waits: list[str]) -> str:
    """``espera a T-001, T-002``; "" with nothing to wait for."""
    return "espera a " + ", ".join(waits) if waits else ""


def annotate(profile: Profile, box: Mailbox, tickets: list[M.Ticket]) -> list[M.Ticket]:
    """Fill ``waits_on`` of each ticket (never saved), for whoever shows them."""
    known = {t.id: t for t in tickets}
    for ticket in tickets:
        try:
            ticket.waits_on = [i for i, _ in pending(profile, box, ticket, known)]
        except OSError:         # no git to ask: what is shown must not fail for it
            ticket.waits_on = list(ticket.after)
    return tickets


def _stuck_text(ticket: M.Ticket, named_id: str, how: str) -> str:
    out = [f"quitar la espera (orq ticket despues {ticket.id} --quitar {named_id})",
           "esperar a otro (añadiendo --de T-NNN a esa orden)",
           f"cancelarlo (orq ticket cancel {ticket.id} --reason alcance)"]
    if how == FAILED:
        out.insert(0, f"devolver {named_id} a la cola (orq ticket requeue {named_id}), y arrancará cuando quede resuelto")
    if how == UNMERGED:
        out.insert(0, f"llevar tú la rama de {named_id} a la del proyecto, y arrancará solo")
    return (f"{ticket.id} («{ticket.title}») esperaba a {named_id}, que {_SAID[how]}: no arranca solo. "
            f"Puedes: {'; '.join(out)}.")


def hold(hub, ticket: M.Ticket, known: dict[str, M.Ticket]) -> bool:
    """Whether the scheduler must leave the ticket queued. Says once, to the person and to the Maestro, that a
    named ticket will not get there; a Maestro that is not there yet hears it when there is one."""
    waits = pending(hub.profile, hub.mailbox, ticket, known)
    stuck = {i: how for i, how in waits if how in STUCK}
    maestro = getattr(hub, "maestro_session", None) is not None
    # one that is on its way again (requeued) is forgotten: if it stops again, that is news
    told = [mark for mark in ticket.after_told if mark.rsplit(":", 1)[-1] in stuck]
    person = [i for i in stuck if i not in told]
    master = [i for i in stuck if maestro and f"maestro:{i}" not in told]
    marks = told + person + [f"maestro:{i}" for i in master]
    if marks != ticket.after_told and _remember(hub, ticket.id, marks, {i: stuck[i] for i in person}):
        from . import notify

        for named_id in person:
            text = _stuck_text(ticket, named_id, stuck[named_id])
            hub.note(text)
            notify.send(hub.profile, "escalated", f"{ticket.id} ya no arranca solo", text, ticket=ticket.id)
        for named_id in master:
            hub.avisos.add(_stuck_text(ticket, named_id, stuck[named_id]))
    return bool(waits)


def _remember(hub, ticket_id: str, marks: list[str], news: dict[str, str]) -> bool:
    """Save what was said about a waiting ticket, before saying it. False: it could not now, try at the next look."""
    from .reassign import ReassignError, _ticket_lock

    try:
        with _ticket_lock(hub.state_dir, ticket_id):
            now = hub.mailbox.get(ticket_id)
            now.after_told = marks
            for named_id, how in news.items():
                now.history.append(M.HistoryItem(state=now.state, aside=True,
                                                 note=f"esperaba a {named_id}, que {_SAID[how]}: no arranca solo"))
            hub.mailbox.save(now)
    except (ReassignError, MailboxError, OSError, ValueError):
        return False
    return True


# -- creating and changing ---------------------------------------------------


def _clean(ids: list[str]) -> list[str]:
    return list(dict.fromkeys(str(i).strip().upper() for i in ids if str(i).strip()))


def _reaches(box: Mailbox, start: str, goal: str) -> list[str]:
    """The chain of waits from ``start`` to ``goal`` (both included), or [] when there is none."""
    seen: set[str] = set()
    queue = [[start]]
    while queue:
        path = queue.pop(0)
        if path[-1] == goal:
            return path
        if path[-1] in seen:
            continue
        seen.add(path[-1])
        named, _ = _find(box, path[-1], {})
        queue += [[*path, i] for i in (named.after if named is not None else [])]
    return []


def validate(box: Mailbox, ticket_id: str, wanted: list[str]) -> list[str]:
    """The ids as a ticket keeps them, or why ``ticket_id`` cannot wait for them: each exists, none is itself or
    cancelled, and no cycle is formed."""
    ticket_id = ticket_id.strip().upper()
    out = _clean(wanted)
    for named_id in out:
        if named_id == ticket_id:
            raise DespuesError(f"{ticket_id} no puede esperarse a sí mismo")
        named, readable = _find(box, named_id, {})
        if not readable:
            raise DespuesError(f"{named_id}: no se pudo leer ese ticket, repite la orden")
        if named is None:
            raise DespuesError(f"{named_id}: ese ticket no existe")
        if named.state == M.CANCELLED:
            raise DespuesError(f"{named_id} está cancelado: nada puede esperarlo")
        chain = _reaches(box, named_id, ticket_id)
        if chain:
            raise DespuesError(f"se formaría un ciclo: {' espera a '.join([ticket_id, *chain])}")
    return out


@dataclass
class Changed:
    ticket: M.Ticket
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def refusal(who: str) -> str | None:
    """Why this caller (core/caller.py) may not change what a ticket waits for, or None if it may: the person and the
    Maestro may, an agent of a ticket never does."""
    from . import caller as callers

    if who in (callers.PERSON, callers.MAESTRO):
        return None
    return ("un agente de un ticket no cambia el orden de los tickets: si tu trabajo necesita el de otro, dilo en tu "
            "entrega.")


def change(profile: Profile, box: Mailbox, ticket_id: str, add: list[str], remove: list[str], *, caller: str,
           by: str, pleno=None) -> Changed:
    """Add and take away waits of a ticket that has not started. ``caller`` is who really runs it (core/caller.py)
    and ``by`` what the history says. ``pleno``: the Maestro's full power when it is on, written in its trail first."""
    from .reassign import ReassignError, _ticket_lock

    refused = refusal(caller)
    if refused:
        raise DespuesError(refused)
    ticket_id = ticket_id.strip().upper()
    add, remove = _clean(add), _clean(remove)
    box.get(ticket_id)                  # a clear «no existe» before taking its lock
    try:
        with _ticket_lock(profile.state_dir, ticket_id):
            return _change(profile, box, ticket_id, add, remove, by=by, pleno=pleno)
    except ReassignError as exc:
        raise DespuesError(str(exc)) from None


def _change(profile: Profile, box: Mailbox, ticket_id: str, add: list[str], remove: list[str], *, by: str,
            pleno) -> Changed:
    from .scheduler import claimed_elsewhere

    ticket = box.get(ticket_id)
    if ticket.state in M.TERMINAL_STATES - {M.FAILED} or started(ticket):
        raise DespuesError(f"{ticket_id} ya empezó o está cerrado ({ticket.state_label()}): sus esperas ya no se cambian")
    if ticket.id in claimed_elsewhere(profile.state_dir):
        raise DespuesError(f"un orq está a punto de lanzar {ticket_id}: sus esperas ya no se cambian")
    absent = [i for i in remove if i not in ticket.after]
    if absent:
        raise DespuesError(f"{ticket_id} no espera a {', '.join(absent)}")
    kept = [i for i in ticket.after if i not in remove]
    new = [i for i in validate(box, ticket_id, add) if i not in kept]
    done = Changed(ticket, new, remove)
    if not new and not remove:
        return done
    words = [f"--de {i}" for i in new] + [f"--quitar {i}" for i in remove]
    if pleno is not None:
        from . import pleno as P

        try:
            P.record(profile.state_dir, pleno, "orden", f"orq ticket despues {ticket_id} {' '.join(words)}",
                     ticket=ticket_id)
        except P.TrailError as exc:
            raise DespuesError(str(exc)) from None
    ticket.after = [*kept, *new]
    ticket.after_told = [m for m in ticket.after_told if m.rsplit(":", 1)[-1] in ticket.after]
    said = "; ".join(x for x in (f"ahora espera también a {', '.join(new)}" if new else "",
                                 f"deja de esperar a {', '.join(remove)}" if remove else "") if x)
    ticket.history.append(M.HistoryItem(state=ticket.state, by=by, note=said, aside=True))
    box.save(ticket)
    return done
