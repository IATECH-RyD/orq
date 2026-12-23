"""``orq ticket alcance <id> --allow <glob>``: add paths to what a ticket may write, after it was created.

``--allow`` used to be fixed when the ticket was created: an author that needed one more file left it undone, or was
told to undo it. The person or the Maestro adds it (never a ticket's agent); it only ever adds, so it never takes a
path away. What the person reserved stays reserved (``[integrate] reserved``), and what the ticket forbids stays
forbidden. The history says who did it and why, the gates read the new scope at once, and an author already at work
gets a note, which it reads in its next turn.

Not while an orq is working the ticket in an active state: the scheduler saves the ticket it read, and what was
added in between would be lost. And an explored ticket (core/exploracion.py) is not widened into what exploring
leaves out.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..config import Profile
from . import exploracion, models as M
from .context import _touches
from .mailbox import Mailbox, MailboxError
from .review import _glob

#: the kinds whose author writes files: only they have a scope to widen
KINDS = ("implement", "spike", "validator")


class AlcanceError(MailboxError):
    """Why the scope is not widened, in words for whoever asked."""


@dataclass
class Widened:
    ticket: M.Ticket
    added: list[str] = field(default_factory=list)
    #: a note was left for an author that already has the old scope
    noted: bool = False
    #: that note waits for the author's next brief, if there is one: it does not open a turn of its own
    waits: bool = False
    #: what the person or the Maestro should know about what was added (reserved or forbidden paths inside it)
    warnings: list[str] = field(default_factory=list)


def clean(globs: list[str]) -> list[str]:
    """The globs as a ticket keeps them: forward slashes, inside the project, each once."""
    out: list[str] = []
    for raw in globs:
        glob = str(raw).strip().replace("\\", "/")
        while glob.startswith("./"):
            glob = glob[2:]
        if not glob:
            continue
        if glob.startswith("/") or glob[1:2] == ":" or ".." in glob.split("/"):
            raise AlcanceError(f"«{raw}» no es una ruta dentro del proyecto: --allow es relativo a su raíz, sin «..»")
        if glob not in out:
            out.append(glob)
    return out


def refusal(ticket: M.Ticket) -> str:
    """Why this ticket's scope may not be widened now; "" when it may."""
    tid = ticket.id
    if ticket.kind not in KINDS:
        return f"{tid} es un ticket {ticket.kind}: no escribe en el proyecto, no hay alcance que ampliar"
    if ticket.state in (M.DONE, M.CANCELLED):
        return f"{tid} está cerrado ({ticket.state_label()}): su alcance ya no se cambia; crea otro ticket"
    if ticket.state == M.MERGING:
        return f"{tid} se está integrando ahora: su alcance ya no se cambia"
    if ticket.merge_requested:
        return f"{tid} ya está pedido para integrar: se integra lo que hay, no se le amplía el alcance"
    if not ticket.scope.allowed_write_globs:
        # adding the first glob would narrow it: from «everything» to that alone
        return (f"{tid} se creó sin --allow: su autor ya puede modificar todo lo que no tenga prohibido ni reservado, "
                f"no hay nada que ampliar")
    return ""


def widen(profile: Profile, box: Mailbox, ticket_id: str, globs: list[str], *, caller: str, by: str,
          motivo: str = "", pleno=None) -> Widened:
    """Add ``globs`` to the ticket's scope. ``caller`` is who really runs it (core/caller.py) and ``by`` what the
    history says. ``pleno``: the Maestro's full power when it is on (core/pleno.py): written in its trail first.
    Raises ``MailboxError`` with the reason when it may not. Under the ticket's lock, as a reassignment."""
    from . import caller as callers
    from .reassign import ReassignError, _ticket_lock

    refused = callers.alcance_refusal(caller)
    if refused:
        raise AlcanceError(refused)
    motivo = " ".join((motivo or "").split())
    if caller == callers.MAESTRO and not motivo:
        raise AlcanceError("di por qué amplías el alcance con --motivo \"<por qué>\" (queda en el historial del ticket)")
    wanted = clean(globs)
    if not wanted:
        raise AlcanceError("di qué añadir con --allow <glob> (repetible)")
    ticket_id = ticket_id.strip().upper()
    try:
        with _ticket_lock(profile.state_dir, ticket_id):
            return _widen(profile, box, ticket_id, wanted, by=by, motivo=motivo, pleno=pleno)
    except ReassignError as exc:
        raise AlcanceError(str(exc)) from None


def _widen(profile: Profile, box: Mailbox, ticket_id: str, wanted: list[str], *, by: str, motivo: str,
           pleno) -> Widened:
    from .scheduler import claimed_elsewhere, leave_note

    ticket = box.get(ticket_id)
    refused = refusal(ticket)
    if refused:
        raise AlcanceError(refused)
    if ticket.state in M.ACTIVE_STATES and ticket.id in claimed_elsewhere(profile.state_dir):
        raise AlcanceError(f"un orq está trabajando {ticket.id} ({ticket.state_label()}) y al guardarlo podría perderse "
                           f"la ampliación: repite la orden cuando salga de ese estado")
    reserved = [r.strip().replace("\\", "/") for r in profile.integrate.reserved if r.strip()]
    for glob in wanted:
        held = next((r for r in reserved if _glob(glob, r)), None)
        if held is not None:
            raise AlcanceError(f"«{glob}» está reservado a la persona ([integrate] reserved: {held}): no entra en el "
                               f"alcance de un ticket. Si hace falta cambiarlo, que lo diga el autor en su entrega")
        forbidden = next((f for f in ticket.scope.forbidden_paths if _glob(glob, f.replace("\\", "/"))), None)
        if forbidden is not None:
            raise AlcanceError(f"«{glob}» está prohibido en {ticket.id} (--forbid {forbidden}): seguiría fuera aunque "
                               f"se añada")
    added = [g for g in wanted if g not in ticket.scope.allowed_write_globs]
    done = Widened(ticket, added)
    if not added:
        return done
    explored = ticket.explored or {}
    if explored.get("to") and not explored.get("rescued"):
        for glob in added:
            hit = exploracion.excluded(glob, profile)
            if hit:
                raise AlcanceError(f"{ticket.id} lo hace un modelo en exploración y «{glob}» toca lo que la exploración "
                                   f"excluye ({hit}): quita primero la exploración (orq ticket no-explorar {ticket.id}; "
                                   f"si ya empezó, orq ticket cancel {ticket.id} --reason calidad lo devuelve a "
                                   f"{explored.get('from')}) y repite la orden")
    for glob in added:
        inside = [r for r in reserved if _touches(r, glob)]
        if inside:
            done.warnings.append(f"«{glob}» abarca rutas reservadas a la persona ({', '.join(inside[:4])}): siguen "
                                 f"reservadas")
        inside = [f for f in ticket.scope.forbidden_paths if _touches(f, glob)]
        if inside:
            done.warnings.append(f"«{glob}» abarca rutas prohibidas en este ticket ({', '.join(inside[:4])}): siguen "
                                 f"prohibidas")
    if pleno is not None:
        from . import pleno as P

        try:
            P.record(profile.state_dir, pleno, "orden",
                     f"orq ticket alcance {ticket.id} " + " ".join(f"--allow {g}" for g in added),
                     motivo=motivo, ticket=ticket.id)
        except P.TrailError as exc:
            raise AlcanceError(str(exc)) from None
    ticket.scope.allowed_write_globs = [*ticket.scope.allowed_write_globs, *added]
    said = f"alcance ampliado: {', '.join(added)}" + (f". Motivo: {motivo}" if motivo else "")
    ticket.history.append(M.HistoryItem(state=ticket.state, by=by, note=said, aside=True))
    box.save(ticket)
    done.ticket = ticket
    # an author that already has its brief would not read the new scope anywhere else; one that has not started
    # gets it in the brief
    started = ticket.state in M.ACTIVE_STATES or (
        ticket.author is not None and any(r.role == ticket.author.role for r in ticket.runs))
    if started:
        # in its gates or its review the author has nothing to do: the note must not send the work back to it
        done.waits = ticket.state in (M.GATE, M.REVIEW)
        leave_note(profile.state_dir, ticket.id, note_for_author(ticket, added, motivo), by=by, wait=done.waits)
        done.noted = True
    return done


def note_for_author(ticket: M.Ticket, added: list[str], motivo: str) -> str:
    return (f"Se amplió el alcance de tu ticket: ahora también puedes modificar {', '.join(added)}."
            + (f" Motivo: {motivo}" if motivo else "")
            + f"\nDesde ahora solo puedes modificar: {', '.join(ticket.scope.allowed_write_globs)} (sustituye a lo que "
              f"decía tu encargo). Lo reservado a la persona y lo prohibido siguen igual.")
