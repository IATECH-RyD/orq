"""Taking an approved ticket into the project's branch (``orq ticket integrate T-001``).

The person decides (or the Maestro, if the project says ``[integrate] by = "maestro"``); orq does the
mechanical part, and pushes only if the project says ``push = true``:

1. the commit the person was shown is squashed onto the tip of the target branch in a folder of its
   own, so the project folder is not touched while anything can still fail;
2. the integration gates (``[integrate] gates``) run there; with ``[integrate] reuse_gates``, one that already passed
   on exactly that tree a moment ago (the ticket's own gates, when its branch was up to date) is not run again and
   its step says so (core/reuso.py);
3. only then the target branch moves, fast-forward, in the project folder;
4. the closing steps (``[integrate] after``) run in the project folder: a full pass, a build,
   installing it on a device;
5. an optional agent closes the integration (handoff notes, reading a measurement);
6. the ticket's work folder and branch are removed, if all their work is in the target branch;
7. with ``push = true``, the target branch is published, never forced. A push that fails does not undo
   anything: the ticket says so and the person publishes by hand.

Whatever fails or is cut before step 3 leaves the project's branch exactly as it was. From step 3 on the
work is integrated and the ticket says so at once, whatever happens next; asking again repeats only the
closing steps, unless the ticket's branch has grown since, in which case what is new is integrated too.
Nothing is deleted that is not already in the target branch.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Awaitable, Callable, NamedTuple, TypeVar

from ..adapters.base import MODE_AUTHOR
from ..config import MaestroSpec, Profile
from . import gitops, models as M, reintento, retro, reuso, review, worktrees
from .context import per_launch_rule
from .events import shorten
from .mailbox import Mailbox, MailboxError, atomic_write_text
from .models import AgentReq
from .review import _glob

if TYPE_CHECKING:
    from .scheduler import Scheduler

_TRAILER = re.compile(r"^Co-Authored-By:\s*.+$", re.I | re.M)


T = TypeVar("T")
READ_AGAIN_S = (0.5, 2.0)       # pauses before asking git again for something it could not say


class Stop(Exception):
    """The integration cannot go on; the message is for the person."""


class GateFailed(Stop):
    """A gate failed: ``gate`` and the ``code`` it ended with."""

    def __init__(self, text: str, gate: str, code: int) -> None:
        super().__init__(text)
        self.gate, self.code = gate, code


class PlenoOver(Stop):
    """The full power the Maestro asked for this integration with ended while it ran: it is not merged."""


#: the history line of an escalated ticket the Maestro accepts as it is with full power (``request``)
ACCEPTED_WITH_PLENO = "el Maestro lo acepta como está, con el poder pleno"


def branch_of(ticket: M.Ticket) -> str:
    return ticket.scope.branch or f"orq/{ticket.id.lower()}"


def unintegrated(profile: Profile, ticket: M.Ticket) -> bool:
    """``left_out``, taken as yes when git could not say: closing on it must not orphan a branch unannounced."""
    return left_out(profile, ticket) is not False


def left_out(profile: Profile, ticket: M.Ticket) -> bool | None:
    """Whether a ticket's branch exists and holds work its target branch does not have yet; None when git could not
    say, for whoever words it. A ticket that escalated before a reviewer approved it has no delivered commit, but its
    branch does (T-020)."""
    return check_left_out(profile, ticket)[0]


def check_left_out(profile: Profile, ticket: M.Ticket, seen: tuple[str, str, str] | None = None) -> tuple[bool | None, str]:
    """``left_out``, with why it is not known (git's error, cut short; empty when it is). ``seen``: ``(tip of its branch,
    commit of the target, its tree)``, from whoever has just resolved them."""
    root = profile.root
    branch = branch_of(ticket)
    at = profile.integrate.branch or "HEAD"
    seen = seen or worktrees.resolved(root, f"refs/heads/{branch}^{{commit}}", f"{at}^{{commit}}", f"{at}^{{tree}}")
    if seen:
        tip, target, tree = seen
    else:                           # something is missing: one by one, to say what
        exists, why = worktrees.check_branch(root, branch)
        if not exists:
            return exists, why
        code, tip, why = worktrees._asked(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}")
        if code != 0 or not tip:
            return None, why or f"git no dijo en qué commit está {branch}"
        target, tree = profile.integrate.branch or worktrees.current_branch(root) or "HEAD", ""
    went_in: bool | None = False
    if ticket.merged_commit and tip == ticket.delivered_commit:
        went_in, why = worktrees.check_ancestor(root, ticket.merged_commit, target)
        if went_in:
            return False, ""    # it went in and has not grown, whatever the target changed since
    merged, merge_why = worktrees.check_merged(root, branch, target, tree)
    if merged:
        return False, ""
    if went_in is None:         # what it holds may differ only because the target changed after it went in
        return None, why
    return (None, merge_why) if merged is None else (True, "")


def _closed_from(ticket: M.Ticket) -> str:
    """What a closed ticket counts as when it is reopened to be integrated: it waited for the person (or was
    being integrated), or else no reviewer's approval stands for it, as for an escalated one."""
    events = ticket.events
    at = len(events) - 1
    while at >= 0 and events[at].state == M.DONE:
        at -= 1
    return M.AWAITING_HUMAN if at >= 0 and events[at].state in (M.AWAITING_HUMAN, M.MERGING) else M.ESCALATED


def _closed_by_person(ticket: M.Ticket) -> bool:
    last = ticket.events[-1] if ticket.events else None
    return last is not None and last.state == M.DONE and last.by == "humano"


def _unmet(profile: Profile, ticket: M.Ticket, accept_changes: bool) -> list[tuple[str, str]]:
    """The conditions of the Maestro integrating on its own that this ticket does not meet, in the order they are
    told: ``(what, message for the person)``. Empty when the Maestro may integrate it by itself."""
    spec = profile.integrate
    mine = "eso lo integra la persona (desde la interfaz, el teléfono o `orq ticket integrate`). Déjale una decisión"
    out: list[tuple[str, str]] = []
    if _closed_by_person(ticket):
        out.append(("lo cerró la persona sin integrarlo",
                    f"{ticket.id} lo cerró la persona con su trabajo sin integrar: reabrirlo es suyo; {mine}."))
    if ticket.state != M.AWAITING_HUMAN:
        out.append((f"sin aprobación (está {ticket.state_label()})",
                    f"{ticket.id} está en {ticket.state_label()}, no aprobado por su revisor: {mine}."))
    if accept_changes:
        out.append(("--accept-changes: commits que el revisor no vio",
                    f"aceptar cambios que el revisor no vio es cosa de la persona: {mine}."))
    last = [v for v in ticket.verdicts if v.get("round") == ticket.round and v.get("mode") != "asset"]
    approvals = {str(v.get("reviewer")) for v in last if v.get("verdict") == "APPROVE"}
    if not approvals or any(v.get("verdict") != "APPROVE" for v in last):
        out.append(("sin la aprobación de su revisor en esta ronda",
                    f"{ticket.id} no tiene la aprobación de su revisor en esta ronda: {mine}."))
    else:
        # an approval is of a commit: one from before its author went on, or a reviewer that had not finished when it
        # was approved (orq ticket approve), says nothing of what would go in
        final = {str(v.get("reviewer")): v for v in last}
        waited = {r.label() for r in ticket.reviews} | set(final)
        blind = sorted(r for r in waited if not ticket.delivered_commit
                       or (final.get(r) or {}).get("commit") != ticket.delivered_commit)
        if blind:
            what = f"el commit que se integraría ({(ticket.delivered_commit or '?')[:7]}) no lo aprobó {', '.join(blind)}"
            out.append((what, f"{ticket.id}: {what}: {mine}."))
    held = [i for v in last for i in review.blocking(v)]
    if held:
        which = ", ".join(f"{i['n']} ({i['severity']})" for i in held if i.get("n")) or str(len(held))
        out.append((f"hallazgos que bloquean: {which}",
                    f"la revisión de {ticket.id} dejó hallazgos que bloquean, aunque aprobara: {which}. Un minor lo "
                    f"puedes dar por resuelto con `orq ticket resolve {ticket.id} <n> --why`; estos, {mine}."))
    if not spec.reserved and not spec.risky:
        return out
    target = spec.branch or worktrees.current_branch(profile.root) or "HEAD"
    code, diff = worktrees._git(profile.root, "diff", "--name-only", f"{target}...{branch_of(ticket)}")
    if code != 0:
        out.append(("no se pudo ver qué archivos toca", f"no se pudo ver qué archivos toca {ticket.id}: {mine}."))
        return out
    files = [line.strip().replace("\\", "/") for line in diff.splitlines() if line.strip()]
    kept = sorted({f for f in files for pattern in spec.reserved if _glob(f, pattern)})
    if kept:
        some = f"{', '.join(kept[:4])}{'…' if len(kept) > 4 else ''}"
        out.append((f"toca lo reservado a la persona ({some})",
                    f"{ticket.id} toca lo que la persona se reservó ({some}): {mine}."))
    risky = sorted({f for f in files for pattern in spec.risky if _glob(f, pattern)})
    if risky and len(approvals) < max(1, spec.risky_reviewers):
        some = f"{', '.join(risky[:4])}{'…' if len(risky) > 4 else ''}"
        out.append((f"área de riesgo ({some}) con {len(approvals)} revisor de {spec.risky_reviewers}",
                    f"{ticket.id} toca un área de riesgo ({some}) y la aprobó {len(approvals)} revisor de "
                    f"{spec.risky_reviewers}: encarga la validación que falta, o {mine}."))
    return out


def _own_decision(profile: Profile, ticket: M.Ticket, accept_changes: bool) -> None:
    """The Maestro integrating on its own (``[integrate] by = "maestro"``): only what a reviewer approved
    without leaving anything open, and nothing the person kept for themselves. Raises ``Stop`` with what
    to tell the person otherwise; the same request made by the person goes through."""
    unmet = _unmet(profile, ticket, accept_changes)
    if unmet:
        raise Stop(unmet[0][1])


#: the first git with ``git hook run``, which runs a hook as git itself does (``core.hooksPath``, its shebang on Windows)
HOOK_RUN_SINCE = (2, 36)
#: the longest the project's commit-msg hook may take when it is tried, in seconds
HOOK_TIMEOUT = 60
#: what git says when a hook is there but cannot be started: no verdict on the message
_HOOK_UNRUNNABLE = re.compile(r"^(?:error|fatal): cannot (?:spawn|run|exec)", re.M)


def _commit_msg_hook(root: Path, message: str) -> str:
    """What the project's commit-msg hook says when it refuses ``message``; "" when it accepts it, there is none, or
    it cannot be tried (git before 2.36, a hook that does not start or does not finish). Git runs it on a temporary
    file with the message: nothing is committed."""
    from . import lote

    if lote.git_version(root) < HOOK_RUN_SINCE:
        return ""
    try:
        with tempfile.TemporaryDirectory(prefix="orq-msg-", ignore_cleanup_errors=True) as tmp:
            path, said = Path(tmp) / "COMMIT_EDITMSG", Path(tmp) / "salida.txt"
            path.write_text(message, encoding="utf-8", newline="\n")
            # to a file, not a pipe: a hook's own child left alive would keep the pipe open past the timeout
            with said.open("wb") as out:
                done = subprocess.run(["git", "hook", "run", "--ignore-missing", "commit-msg", "--", path.as_posix()],
                                      cwd=root, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                      creationflags=getattr(worktrees, "_NO_WINDOW", 0), timeout=HOOK_TIMEOUT)
            text = said.read_text(encoding="utf-8", errors="replace").strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if done.returncode == 0 or _HOOK_UNRUNNABLE.search(text):
        return ""
    return text[-800:] or f"(sin salida; acabó con código {done.returncode})"


class Seen(NamedTuple):
    """Where the project's branch and a ticket's branch are, all of the same instant (``_look``)."""

    tip: str                #: the ticket's branch, by its short name
    wanted: str             #: the same by its whole name (they differ only if a tag is called like it)
    before: str             #: the project's branch
    tree: str               #: its content
    target: str             #: its name


def _look(profile: Profile, branch: str) -> Seen | None:
    """All of it in one process; None when anything is missing, for whoever asks to go one by one."""
    given = profile.integrate.branch
    at = f"refs/heads/{given}" if given else "HEAD"
    names = [f"{branch}^{{commit}}", f"refs/heads/{branch}^{{commit}}", f"{at}^{{commit}}", f"{at}^{{tree}}"]
    said = worktrees.resolved(profile.root, *names, *([] if given else ["--abbrev-ref=loose", "HEAD"]))
    if not said or not given and said[-1] == "HEAD":        # on no branch
        return None
    return Seen(*said[:4], given or said[-1])


def precheck(profile: Profile, ticket: M.Ticket, message: str, *, rehearse: bool = True,
             tickets: list[M.Ticket] | None = None, clashed: dict | None = None, seen: Seen | None = None) -> str:
    """The cheap failures of an integration, told when it is asked for and not when its turn comes: the message the
    commit will have (``[integrate] subject_max`` and the project's commit-msg hook) and, with ``rehearse``, the merge
    itself, in git objects only. Returns why it would fail, or "". Only an early look: ``integrate`` checks again, and
    whatever cannot be tried here is no refusal. Nothing is written in the project. ``clashed``: filled in with the
    ``ours``, ``theirs`` and ``files`` of a merge that clashes. ``seen``: what ``_look`` has just said."""
    from . import lote

    root, spec = profile.root, profile.integrate
    branch = branch_of(ticket)
    seen = seen or _look(profile, branch)
    rehearsed: dict = {}
    # the same commit `request` will ask for: what was delivered, or the new tip when that is accepted
    if seen:
        target, wanted, before = seen.target, seen.wanted, seen.before
        merged, why = worktrees.check_merged(root, wanted, before, seen.tree, rehearsed)
    else:
        target = lote.target_of(profile)
        wanted = lote._commit(root, f"refs/heads/{branch}") or ticket.delivered_commit or ""
        before = lote._commit(root, f"refs/heads/{target}") if target else ""
        if not wanted or not before:
            return ""                   # nothing to try
        merged, why = worktrees.check_merged(root, wanted, target)
    if merged is None:                  # the integration would stop on it too: said now, to whoever asks
        return (f"no se pudo comprobar si lo que trae {branch} ya está en {target} ({why}). No se ha pedido nada: "
                f"repite la orden")
    if merged:
        return ""                       # nothing left to commit (only closing steps)
    # the very message the integration will compose, without the commits of the work the branch was built on
    code, log = lote._git(root, *_message_log(target, wanted, built_on(root, tickets or [], ticket, target, wanted)))
    if code == 0:
        composed = _compose(log, branch, message)
        again = f'orq ticket integrate {ticket.id} --message "tipo(ámbito): asunto"'
        subject = " ".join(composed.strip().split("\n\n", 1)[0].splitlines())
        if spec.subject_max > 0 and len(subject) > spec.subject_max:
            return (f"el asunto del commit de integración tiene {len(subject)} caracteres y [integrate] subject_max es "
                    f"{spec.subject_max}: «{shorten(subject, 160)}». No se ha pedido; usa otro mensaje: {again}")
        said = _commit_msg_hook(root, composed)
        if said:
            return (f"el hook commit-msg del proyecto rechaza el mensaje del commit de integración:\n{said}\n"
                    f"No se ha pedido; usa otro mensaje: {again}")
    if not rehearse or not lote.has_merge_tree(root):
        return ""
    if rehearsed:                       # ``check_merged`` has just made that very merge
        clashes, clash = rehearsed["clashes"], rehearsed["files"]
    else:
        try:
            code, _, clash = lote._merged_tree(root, before, wanted)
        except Stop:
            return ""                   # git could not rehearse it: the integration itself will say
        clashes = code == 1
    if not clashes:
        return ""
    if clashed is not None:
        clashed.update(ours=wanted, theirs=before, files=clash)
    where = ", ".join(clash) or "(no se pudo saber en qué archivos)"
    return f"{branch} choca con {target} en: {where}. No se ha pedido. {lote.clash_text(ticket.id, target, where)}"


def request(profile: Profile, box: Mailbox, ticket_id: str, *, message: str = "", by: str = "humano",
            accept_changes: bool = False, caller: str = "humano", publish: bool = False, motivo: str = "",
            pleno=None, batch: tuple[str, int, int] | None = None) -> str:
    """Record that the person wants this ticket integrated. Returns the branch it will go to, for the
    answer. Raises ``Stop`` when it is not something to integrate.

    What is integrated is the commit the person was shown when the ticket was handed to them. If the
    ticket's branch has moved since (someone committed in its work folder), that is said and nothing is
    asked for, unless the person accepts the new tip.

    ``caller`` is who really runs the command (``core.caller``), whatever ``by`` says: when it is the
    Maestro and the project lets it integrate on its own, the conditions of that are checked here.

    ``pleno``: the Maestro's full power (core/pleno.py ``power``). Then it integrates whatever ``[integrate] by``
    says, and may go past any of those conditions with a ``motivo``; what it went past, the reason and the push are
    written in the trail first, and if the trail cannot be written nothing is asked for. ``publish``: push the
    target branch at the end even if the profile says ``push = false`` (never forced); the Maestro only with full
    power.

    ``batch``: ``(id, place, of)`` when it is asked for as part of «Integrar todos» (core/lote.py). One that is still
    asked for in a batch is not asked for again on its own (it would leave the batch, and the batch would go on
    without it); one of a batch whose integration did not end integrated first stops the rest of its batch.

    Before anything is written, ``precheck`` refuses a message the project would not take and a merge that would
    clash (which the ticket keeps, for its card: ``Ticket.clashes``). In a batch the merge is not tried here: the plan
    already did it, each one on top of the ones before."""
    from . import pleno as P

    ticket = box.get(ticket_id)
    if ticket.kind not in ("implement", "spike"):
        raise Stop(f"{ticket.id} es un ticket {ticket.kind}: solo se integra lo que un autor escribió en su rama")
    # closed with its work left out: judged as it was when it was closed, and reopened only once all says yes
    closed = ticket.state == M.DONE
    if closed:
        left, why = check_left_out(profile, ticket)
        if left is None:            # reopening it would claim work is left out, which nobody has seen
            raise Stop(f"{ticket.id}: no se pudo comprobar la rama {branch_of(ticket)} ({why}): no se ha reabierto ni "
                       f"pedido nada. Repite la orden")
        if not left:
            why = ("ya está integrado" if ticket.merged_commit else "está HECHO") + (
                f" y no tiene trabajo sin integrar en su rama {branch_of(ticket)}")
            raise Stop(f"{ticket.id} {why}: no hay nada que integrar")
        ticket = ticket.model_copy(update={"state": _closed_from(ticket)})
    # still in a batch it would leave: refused while that batch is healthy; the batch is closed only once
    # everything below has said yes (a request refused changes nothing)
    old_batch = ticket.merge_batch if ticket.merge_batch and (batch is None or batch[0] != ticket.merge_batch) else ""
    if old_batch:
        if ticket.merge_requested and ticket.state == M.AWAITING_HUMAN:
            raise Stop(f"{ticket.id} ya está pedido en el lote {old_batch} (puesto {ticket.merge_batch_pos}): "
                       f"orq lo integra cuando le toque, después de los anteriores. Si ya no lo quieres ahí, devuélvelo "
                       f"a la cola o cancélalo")
        if ticket.state == M.MERGING:
            raise Stop(f"{ticket.id} se está integrando ahora, en el lote {old_batch}: espera a que acabe")
        if not closed and (ticket.state == M.DONE or ticket.merged_commit):
            raise Stop(f"{ticket.id} ya está integrado (lote {old_batch}): no hay nada que pedir")
        busy = [t.id for t in box.list() if t.merge_batch == old_batch and t.id != ticket.id and t.state == M.MERGING]
        if busy:
            raise Stop(f"en el lote {old_batch} de {ticket.id} se está integrando {busy[0]}: espera a que acabe y "
                       f"vuelve a pedirlo")
    motivo = " ".join((motivo or "").split())
    skipped: list[str] = []
    if caller == "maestro" and pleno is not None:
        unmet = _unmet(profile, ticket, accept_changes)
        skipped = [what for what, _ in unmet]
        if skipped and not motivo:
            raise Stop(f"con el poder pleno puedes integrar {ticket.id} aunque " + "; ".join(skipped) + ". Es saltarse "
                       "una condición: di por qué con --motivo \"<por qué>\" (queda en el rastro que lee la persona).")
        by = P.BY
    elif caller == "maestro" and publish:
        raise Stop("pedir el push al integrar (--publicar) es de la persona; el Maestro, solo con el poder pleno")
    elif caller == "maestro" and closed and _closed_by_person(ticket):
        # whatever `[integrate] by` says: leaving that work out was the person's decision
        raise Stop(f"{ticket.id} lo cerró la persona con su trabajo sin integrar: reabrirlo para integrarlo es suyo (o del "
                   f"poder pleno, con --motivo). Si crees que hace falta, dilo en tu respuesta o déjale una decisión.")
    elif caller == "maestro" and profile.integrate.by == "maestro":
        _own_decision(profile, ticket, accept_changes)
    if ticket.state in (M.ESCALATED, M.AWAITING_HUMAN):
        # a branch that moved and is not accepted is refused below, with its own words
        seen = _look(profile, branch_of(ticket))
        code, tip = (0, seen.tip) if seen else worktrees._git(profile.root, "rev-parse", "--verify", "--quiet",
                                                              f"{branch_of(ticket)}^{{commit}}")
        moved = code == 0 and tip and ticket.delivered_commit and tip != ticket.delivered_commit
        if accept_changes or not moved:
            # a closed one that clashes is not refused here: the way out is its queue, which a closed ticket does not
            # take. Its integration says so, moves nothing and leaves it waiting, where it does
            clashed: dict = {}
            problem = precheck(profile, ticket, message or ticket.merge_message or "", rehearse=batch is None and not closed,
                               tickets=box.list(), clashed=clashed, seen=seen)
            if clashed:
                failed = retro.clash(box, ticket.id, profile.root, where="integración", **clashed)
                problem += f" (No se pudo anotar el choque en su ficha: {failed})" if failed else ""
            if problem:
                raise Stop(problem)
    if pleno is not None and caller == "maestro":
        # what would stop it below is said before anything is written: the trail holds what was asked for
        if ticket.state not in (M.ESCALATED, M.AWAITING_HUMAN):
            raise Stop(f"{ticket.id} está en {ticket.state_label()}: se integra cuando espera a la persona (aprobado por "
                       "su revisor o escalado)")
        code, tip = worktrees._git(profile.root, "rev-parse", "--verify", "--quiet", f"{branch_of(ticket)}^{{commit}}")
        if code == 0 and tip and ticket.delivered_commit and tip != ticket.delivered_commit and not accept_changes:
            raise Stop(f"la rama {branch_of(ticket)} cambió después de lo que se entregó (era {ticket.delivered_commit[:7]}, "
                       f"ahora está en {tip[:7]}): eso no pasó por el revisor. Para integrarlo igualmente: "
                       f"orq ticket integrate {ticket.id} --accept-changes --motivo \"…\"")
        try:
            P.record(profile.state_dir, pleno, "integrar", f"{ticket.id} {ticket.title}"[:200], motivo=motivo,
                     skipped=skipped, ticket=ticket.id, push=bool(publish) or None)
        except P.TrailError as exc:
            raise Stop(str(exc)) from exc
    if closed:
        code, tip = worktrees._git(profile.root, "rev-parse", "--verify", "--quiet", f"{branch_of(ticket)}^{{commit}}")
        if code == 0 and tip and ticket.delivered_commit and tip != ticket.delivered_commit and not accept_changes:
            raise Stop(f"la rama {branch_of(ticket)} cambió después de lo que se entregó (era "
                       f"{ticket.delivered_commit[:7]}, ahora está en {tip[:7]}): eso no pasó por el revisor. Para "
                       f"integrarlo igualmente: orq ticket integrate {ticket.id} --accept-changes")
        ticket = box.reopen(ticket.id, ticket.state, f"se reabre para integrarlo: estaba HECHO con trabajo sin integrar "
                                                     f"en {branch_of(ticket)}", by=by)
    if ticket.state == M.ESCALATED:
        box.transition(ticket.id, M.AWAITING_HUMAN, ACCEPTED_WITH_PLENO
                       + (f": {motivo}" if motivo else "") if by == P.BY else "la persona lo acepta como está", by=by)
        ticket = box.get(ticket.id)
    if ticket.state != M.AWAITING_HUMAN:
        raise Stop(f"{ticket.id} está en {ticket.state_label()}: se integra cuando te espera (aprobado por su revisor "
                   "o aceptado por ti)")
    branch = branch_of(ticket)
    code, tip = worktrees._git(profile.root, "rev-parse", "--verify", "--quiet", f"{branch}^{{commit}}")
    tip = tip if code == 0 and tip else ""
    shown = ticket.delivered_commit
    if tip and shown and tip != shown:
        if not accept_changes:
            raise Stop(f"la rama {branch} cambió después de lo que se te entregó (era {shown[:7]}, ahora está en {tip[:7]}): "
                       f"eso no pasó por el revisor. Para integrarlo igualmente: orq ticket integrate {ticket.id} "
                       f"--accept-changes. Para que se revise: orq ticket requeue {ticket.id}")
        ticket.delivered_commit = tip
    elif tip and not shown:
        ticket.delivered_commit = tip
    if old_batch:
        from . import lote

        commit = ticket.delivered_commit
        lote.close(profile, box, old_batch)        # the rest of its batch is not tried after it
        ticket = box.get(ticket.id)
        ticket.delivered_commit = commit
    ticket.merge_requested = True
    ticket.merge_requested_at = time.time()
    if message:
        ticket.merge_message = message
    ticket.merge_publish = bool(publish)
    # tied to the full power (not done if it is over when orq comes to it) only what the Maestro could not ask for
    # without it: with `[integrate] by = "maestro"`, what is approved, clean and not published is its own anyway
    needed = bool(skipped) or bool(publish) or profile.integrate.by != "maestro"
    ticket.merge_pleno = pleno.id if (pleno is not None and caller == "maestro" and needed) else None
    ticket.merge_batch, ticket.merge_batch_pos = (batch[0], batch[1]) if batch else ("", 0)
    note = "integración pedida" + (" con push (--publicar)" if publish else "")
    if batch:
        note += f" (lote {batch[0]}, {batch[1]} de {batch[2]})"
    if by == P.BY:
        note += " con el poder pleno" + (f"; saltó: {'; '.join(skipped)}. Motivo: {motivo}" if skipped else "")
    ticket.history.append(M.HistoryItem(state=ticket.state, note=note, by=by))
    box.save(ticket)
    return profile.integrate.branch or "la rama que tenga la carpeta del proyecto"


def built_on(root: Path, tickets: list[M.Ticket], ticket: M.Ticket, target: str, commit: str) -> list[str]:
    """The commits of ``commit`` that are other tickets' work already integrated (each as a single commit, so git
    still counts theirs as this ticket's): what they delivered, or the earlier commit of it this one started from."""
    from .lote import _git, _is_ancestor

    tickets = [t for t in tickets if t.id != ticket.id and t.merged_commit and t.delivered_commit]
    if not tickets:
        return []
    mine = set(_git(root, "rev-list", commit, f"^{target}")[1].split())
    found = []
    for other in tickets:
        if other.delivered_commit in mine:
            shared = other.delivered_commit
        elif ticket.base in mine and _is_ancestor(root, ticket.base or "", other.delivered_commit):
            shared = ticket.base or ""
        else:
            continue
        if _is_ancestor(root, other.merged_commit, target):
            found.append(shared)
    return list(dict.fromkeys(found))


async def squash_message(root: Path, target: str, branch: str, given: str = "", without: list[str] | None = None) -> str:
    """The message of the single commit a branch becomes: the given one, or the branch's own first
    subject, with the other subjects listed and the co-author lines of every commit kept (they are
    how a later audit knows which laboratory wrote the code). ``without``: commits whose work, and all before it, is
    not the branch's own (``built_on``)."""
    _, out, _ = await gitops.git(root, *_message_log(target, branch, without))
    return _compose(out, branch, given)


def _message_log(target: str, branch: str, without: list[str] | None = None) -> list[str]:
    """The ``git log`` that ``_compose`` reads."""
    return ["log", "--reverse", "--format=%P%x00%s%x00%b%x1e", f"{target}..{branch}",
            *(f"^{commit}" for commit in without or [])]


def _compose(out: str, branch: str, given: str = "") -> str:
    """``squash_message`` from the output of its ``git log``."""
    commits = [c.strip("\n").split("\x00", 2) for c in out.split("\x1e") if c.strip()]
    # a merge commit (the branch put up to date, or a clash solved) is no subject of the work; its co-authors are
    subjects = [c[1].strip() for c in commits if len(c) > 1 and c[1].strip() and len(c[0].split()) < 2]
    trailers: list[str] = []
    for commit in commits:
        for line in _TRAILER.findall(commit[2] if len(commit) > 2 else ""):
            if line.strip() not in trailers:
                trailers.append(line.strip())
    head = given.strip() or (subjects[0] if subjects else f"integra {branch}")
    lines = [head]
    others = [s for s in subjects if s != head.splitlines()[0]]
    if not given.strip() and others:
        lines += ["", "Incluye:"] + [f"- {s}" for s in others]
    if trailers and not any(t in head for t in trailers):
        lines += [""] + trailers
    return "\n".join(lines) + "\n"


def drop(root: Path, state_dir: Path, folder: Path, branch: str) -> str:
    """Remove an integration's own folder and branch, as far as it can be done. Returns what could not be
    done (a file in use), or an empty text. Never raises: it also runs while everything else is failing."""
    problem = ""
    # where git has it, which may be where work folders went before [worktrees] dir changed
    held = worktrees.folder_of_branch(root, branch)
    for where in dict.fromkeys([folder, held] if held is not None and held.name == folder.name else [folder]):
        try:
            if where.exists():
                worktrees.remove(root, where, state_dir)
        except OSError as exc:
            problem = f"no se pudo borrar {where}: {exc}"
    worktrees.prune_records(root)                   # a folder that is gone may still be registered
    # one that was checked out is there; of any other it is asked, and one that is not there needs no deleting
    exists = True if held is not None else worktrees.branch_exists(root, branch)
    if exists is not False:
        deleted = worktrees._git(root, "branch", "-D", branch)[0] == 0
        exists = False if deleted and exists else worktrees.branch_exists(root, branch)
    if exists is not False:
        problem = problem or (f"no se pudo borrar la rama {branch}" if exists
                              else f"no se pudo comprobar si la rama {branch} se borró")
    return problem


class Steps:
    """The integration's steps as the ticket keeps them (``merge_steps``), so that the phone and the
    terminal can say which one runs and how long it has taken. Never raises: it is only what is shown."""

    def __init__(self, box: Mailbox, ticket_id: str) -> None:
        self.box, self.ticket_id = box, ticket_id
        self.items: list[dict] = []

    def _save(self) -> None:
        try:
            ticket = self.box.get(self.ticket_id)
            ticket.merge_steps = [dict(item) for item in self.items]
            self.box.save(ticket)
        except (MailboxError, OSError):
            pass

    def plan(self, items: list[tuple[str, str]]) -> None:
        old = {item["key"]: item for item in self.items}
        self.items = [old.get(key) or {"key": key, "label": label, "state": "todo"} for key, label in items]
        self._save()

    def _get(self, key: str) -> dict | None:
        return next((item for item in self.items if item["key"] == key), None)

    def run(self, key: str) -> None:
        now = round(time.time(), 1)
        for item in self.items:
            if item["state"] == "run" and item["key"] != key:
                item.update(state="ok", end=now)
        item = self._get(key)
        if item is not None and item["state"] != "run":
            item.update(state="run", start=now)
        self._save()

    def restart(self, key: str, detail: str) -> None:
        """A running step that waited for its lock starts now: the wait is not time it took (core/salud.py)."""
        item = self._get(key)
        if item is not None:
            item.pop("end", None)
            item.update(state="run", start=round(time.time(), 1), detail=detail)
            self._save()

    def mark(self, key: str, state: str, detail: str = "") -> None:
        item = self._get(key)
        if item is None:
            return
        item["state"] = state
        if state != "skip":
            item["end"] = round(time.time(), 1)
        if detail:
            item["detail"] = shorten(detail, 300)
        self._save()

    def finish(self, failed: str = "") -> None:
        """The end: what ran is done (or failed, with why); what never started stays as it was."""
        now = round(time.time(), 1)
        for item in self.items:
            if item["state"] == "run":
                item.update(state="fail" if failed else "ok", end=now)
                if failed:
                    item["detail"] = shorten(failed, 300)
        self._save()


async def _run_gates(sched: "Scheduler", ticket_id: str, names: list[str], where: Path, base: str, files: list[str],
                     label: str, steps: Steps | None = None, prefix: str = "gate") -> None:
    profile = sched.hub.profile
    for name in names:
        gate = profile.gates.get(name)
        if gate is None:
            raise Stop(f"la compuerta «{name}» de [integrate] no está definida en el perfil")
        if gate.when and not any(_glob(f, pattern) for f in files for pattern in gate.when):
            if steps is not None:
                steps.mark(f"{prefix}:{name}", "skip", "no toca lo que mira")
            continue
        command = gate.cmd.replace("{base}", base)
        key = f"{prefix}:{name}"
        found, seen = None, None
        if prefix == "gate":
            # not the closing steps: they build and install, which is not a check a same tree makes needless
            found, seen = await sched._reusable(name, gate, command, where)
        if found is not None:
            if steps is not None:
                steps.mark(key, "skip", reuso.said(found))
            sched._said_reused(ticket_id, name, found)
            continue
        if steps is not None:
            steps.run(key)
        wait = (lambda why, key=key: steps.mark(key, "run", f"espera: {why}") if why
                else steps.restart(key, "con su cerrojo")) if steps is not None else None
        # not the closing steps either: a retry would build or install a second time
        retry = gate.retry_cmd.replace("{base}", base) if prefix == "gate" else ""
        code, tail = await sched._run_gate(ticket_id, name, command, where, gate.timeout_min * 60, on_wait=wait,
                                           retry=retry, ok_exit=gate.ok_exit)
        retried = sched._gate_retry.get(ticket_id)
        if retried:
            sched._said_retried(ticket_id, name, retried, "integración")
        if code not in gate.ok_exit:
            if retried and retried.get("refused"):
                raise GateFailed(f"{label} «{name}» falló (código {code}). {reintento.refusal_text(retried)}\n"
                                 f"Últimas líneas:\n{tail[-1500:]}", name, code)
            if retried:
                raise GateFailed(f"{label} «{name}» falló (código {code}), también al reintentarla. Reintento:\n"
                                 f"{tail[-900:]}\nPrimer intento (código {retried['code']}):\n{retried['tail'][-900:]}",
                                 name, code)
            raise GateFailed(f"{label} «{name}» falló (código {code}). Últimas líneas:\n{tail[-1500:]}", name, code)
        if not retried:
            await sched._remember_pass(ticket_id, name, seen, where, "integración")
        elif steps is not None:
            steps.mark(key, "ok", reintento.step_detail(retried))


async def _note_clash(sched: "Scheduler", ticket_id: str, ours: str, theirs: str, **what) -> None:
    """``retro.clash`` from the integration; what goes wrong is only said."""
    why = await asyncio.to_thread(retro.clash, sched.hub.mailbox, ticket_id, sched.hub.profile.root, ours, theirs,
                                  where="integración", **what)
    if why:
        sched.hub.note(f"{ticket_id}: no se pudo anotar el choque en su ficha ({why})")


def _failed_by_joining(ticket: M.Ticket, folder: Path, wanted: str, failed: GateFailed) -> bool:
    """Whether an integration gate fails because of what both branches are together, and not on the branch alone: the
    same gate passed on that very commit and the joined tree is another. Not when it cannot be told: one that ran out
    of time, that has ever needed a retry, or that the ticket did not run on what is integrated."""
    if failed.code == 124 or any(event.get("gate") == failed.gate for event in ticket.unstable):
        return False
    if not any(item.get("gate") == failed.gate and item.get("ok") and item.get("head") == wanted for item in ticket.evidence):
        return False
    code, out = worktrees._git(folder, "rev-parse", "HEAD^{tree}", f"{wanted}^{{tree}}", timeout=worktrees.CLASH_TIMEOUT_S)
    trees = out.split()
    return code == 0 and len(trees) == 2 and trees[0] != trees[1]


async def _note_joined(sched: "Scheduler", ticket_id: str, folder: Path, wanted: str, before: str,
                       failed: GateFailed) -> None:
    try:
        ticket = sched.hub.mailbox.get(ticket_id)
        if not await asyncio.to_thread(_failed_by_joining, ticket, folder, wanted, failed):
            return
    except Exception as exc:            # only a measure: the integration goes on to say what failed
        sched.hub.note(f"{ticket_id}: no se pudo saber si «{failed.gate}» falla solo al juntar ({exc})")
        return
    await _note_clash(sched, ticket_id, wanted, before, gate=failed.gate)


def _cleanup(root: Path, state_dir: Path, box: Mailbox, ticket_id: str, branch: str, target: str) -> str:
    """Remove the ticket's work folder and branch, only if nothing would be lost. Returns why they stay."""
    ticket = box.get(ticket_id)
    own = (Path(ticket.worktree) if ticket.worktree
           else worktrees.folder_of_branch(root, branch) or state_dir / "worktrees" / ticket.id)
    seen = worktrees.resolved(root, f"refs/heads/{branch}^{{commit}}", f"{target}^{{commit}}", f"{target}^{{tree}}")
    exists = True if seen else worktrees.branch_exists(root, branch)
    if exists is None:
        return f"no se pudo comprobar la rama {branch}: se queda, con su carpeta"
    if seen:
        merged, why = worktrees.check_merged(root, branch, seen[1], seen[2])
    else:
        merged, why = worktrees.check_merged(root, branch, target) if exists else (True, "")
    if merged is None:
        return f"no se pudo comprobar si la rama {branch} ya está en {target} ({why}): se queda, con su carpeta"
    if not merged:
        return f"la rama {branch} tiene trabajo que no está en {target}: se queda, con su carpeta"
    if own.exists() and not worktrees.is_clean(own):
        return f"la carpeta de trabajo tiene cambios sin confirmar: se queda ({own})"
    try:
        if own.exists():
            worktrees.remove(root, own, state_dir)
    except OSError as exc:
        return f"no se pudo borrar la carpeta de trabajo ({exc}): bórrala luego con orq worktree prune"
    worktrees.prune_records(root)
    worktrees._git(root, "branch", "-D", branch)
    ticket = box.get(ticket_id)
    ticket.worktree = None
    box.save(ticket)
    return ""


def _accepted_with_pleno(ticket: M.Ticket) -> bool:
    """Whether the ticket waits for the person only because the Maestro accepted it as it was, escalated, with full
    power (``request``): no reviewer approved it. Read back in its history to where it last came to wait."""
    from . import pleno as P

    for item in reversed(ticket.history):
        if item.state == M.AWAITING_HUMAN and item.by == P.BY and item.note.startswith(ACCEPTED_WITH_PLENO):
            return True
        if item.state not in (M.AWAITING_HUMAN, M.MERGING):
            return False
    return False


def _pleno_over(hub, ticket: M.Ticket, publish: bool, when: str) -> None:
    """An integration the Maestro asked for with a full power that is over (switched off, past its deadline, another
    one since) is not done, nor its push: said in the ticket's history and in the trail. An escalated ticket it had
    accepted as it was goes back to escalated, so that it does not look approved. Never raises."""
    from . import pleno as P

    grant_id = ticket.merge_pleno or "?"
    ticket.merge_requested, ticket.merge_publish, ticket.merge_pleno = False, False, None
    note = (f"no se integra{' ni se publica' if publish else ''}: lo pidió el Maestro con el poder pleno {grant_id}, "
            f"que {when}. Si lo quieres, pídelo tú (orq ticket integrate {ticket.id})")
    if ticket.state not in M.TERMINAL_STATES:
        if _accepted_with_pleno(ticket):
            # not a move of the transitions table: it undoes the Maestro's acceptance, which only that power allowed
            ticket.state = M.ESCALATED
            note += (". Vuelve a escalado: venía escalado y lo aceptó como estaba el Maestro con ese poder, sin la "
                     "aprobación de un revisor")
        elif ticket.state == M.MERGING:
            ticket.state = M.AWAITING_HUMAN
        ticket.history.append(M.HistoryItem(state=ticket.state, note=note, by="orq"))
    try:
        hub.mailbox.save(ticket)
    except (MailboxError, OSError):
        pass
    P.not_done(hub.state_dir, grant_id, f"integrar {ticket.id}" + (" y publicar" if publish else ""), ticket=ticket.id)
    hub.note(f"{ticket.id}: {note}")


async def _insist(read: Callable[[], Awaitable[T | None]]) -> T | None:
    """What ``read`` gives, asked again after a short pause while it is None: on a loaded computer git may fail or run
    out of time once. None when it never answered, which is not the same as an answer: the caller stops."""
    got = await read()
    for pause in READ_AGAIN_S:
        if got is not None:
            break
        await asyncio.sleep(pause)
        got = await read()
    return got


async def _where_is(root: Path, target: str) -> tuple[str, str] | None:
    """The branch the project folder is on and the commit of ``target``; None when either could not be read."""
    seen = await gitops.checked_out(root, target)
    if seen:
        return seen[:2]
    branch, tip = await gitops.current_branch(root), await gitops.rev_parse(root, target)
    return (branch, tip) if branch and tip else None


async def integrate(sched: "Scheduler", ticket_id: str) -> None:
    hub = sched.hub
    profile, spec, root = hub.profile, hub.profile.integrate, hub.profile.root
    ticket = hub.mailbox.get(ticket_id)
    ticket.merge_requested = False              # whatever happens, it is not tried again on its own
    if ticket.merge_pleno:
        from . import pleno as P

        if not P.still_on(hub.state_dir, ticket.merge_pleno):
            # asked for with a full power that is over: what the Maestro could only ask for with it is not done now
            _pleno_over(hub, ticket, spec.push or ticket.merge_publish, "ya no está activo")
            return
    hub.mailbox.save(ticket)
    branch = branch_of(ticket)
    sched._move(ticket_id, M.MERGING, "integrando")
    folder = worktrees.base_dir(profile) / f"{ticket.id}-integra"
    temp_branch = f"orq/integra-{ticket.id.lower()}"
    merged: str | None = ticket.merged_commit
    target = spec.branch

    def remember(commit: str | None) -> None:
        now = hub.mailbox.get(ticket_id)
        now.merged_commit = commit
        if commit:
            retro.joined(now)
            retro.settle(now)
        hub.mailbox.save(now)

    steps = Steps(hub.mailbox, ticket_id)
    steps.plan([("check", "Comprobar la rama del proyecto")])
    steps.run("check")
    try:
        seen = await gitops.checked_out(root, spec.branch)
        current = seen[0] if seen else await gitops.current_branch(root)
        target = spec.branch or current
        plan = [("check", "Comprobar la rama del proyecto"), ("squash", "Fusionar en una carpeta aparte")]
        plan += [(f"gate:{n}", f"Compuerta «{n}»") for n in spec.gates]
        plan += [("advance", f"Avanzar {target or 'la rama'}")]
        plan += [(f"after:{n}", f"Cierre «{n}»") for n in spec.after]
        if spec.agent:
            plan.append(("agent", "Agente de cierre"))
        if spec.cleanup:
            plan.append(("cleanup", "Borrar la rama y la carpeta del ticket"))
        push = spec.push or bool(ticket.merge_publish)
        if push:
            plan.append(("publish", f"Publicar en {spec.remote or 'origin'}"))
        steps.plan(plan)
        skipped = [key for key, _ in plan if key in ("squash", "advance") or key.startswith("gate:")]
        if not target or target == "HEAD":
            raise Stop("la carpeta del proyecto no está en ninguna rama; di cuál recibe el trabajo en [integrate] branch")
        if current != target:
            raise Stop(f"la carpeta del proyecto está en la rama {current}, no en {target}")
        before = seen[1] if seen else await gitops.rev_parse(root, target)
        if before is None:
            raise Stop(f"no existe la rama {target}")
        # what ``check_merged`` compares with: that very commit and its content, or the branch by its name
        onto = (before, seen[2]) if seen else (target, "")
        tip = await gitops.rev_parse(root, branch)
        shown = ticket.delivered_commit
        files: list[str] = []
        already: bool | None = False
        if merged:
            already, why = await asyncio.to_thread(worktrees.check_ancestor, root, merged, target)
            if already is None:         # neither integrated nor forgotten: the ticket keeps its commit
                before_it, merged = merged[:7], None
                raise Stop(f"no se pudo comprobar si {before_it}, con el que se integró antes, sigue en {target} ({why}). "
                           f"No se ha tocado nada: repite la integración")
        if tip is None:
            exists, why = await asyncio.to_thread(worktrees.check_branch, root, branch)
            if exists is not False:
                raise Stop(f"no se pudo comprobar la rama {branch} ({why or 'git no dijo en qué commit está'}). No se ha "
                           f"tocado nada: repite la integración")
        if already and tip is not None:
            whole, why = await asyncio.to_thread(worktrees.check_merged, root, tip, *onto)
            if whole is None:
                raise Stop(f"integrado en {target} como {(merged or '')[:7]}, pero no se pudo comprobar si {branch} trae "
                           f"algo nuevo desde entonces ({why}). No se ha tocado nada: repite la integración")
            already = whole             # the branch grew after that integration: what is new goes in too
        if merged and not already:
            merged = None
            remember(None)
        if already:
            # which closing steps run, and which agent closes, depends on them
            read = await _insist(lambda: gitops.changed_files(root, f"{merged}~1", merged or "HEAD"))
            if read is None:
                raise Stop(f"integrado en {target} como {(merged or '')[:7]}, pero no se pudo leer qué archivos cambió "
                           f"(git falló o tardó demasiado): no se hizo ningún paso de cierre. Repite la integración: "
                           f"solo se repiten esos pasos")
            files = read
            for key in skipped:
                steps.mark(key, "skip", f"ya estaba integrado como {(merged or '')[:7]}")
            hub.note(f"{ticket_id}: ya estaba integrado como {(merged or '')[:7]}; se repiten solo los pasos de cierre")
        else:
            if tip is None:
                raise Stop(f"no existe la rama {branch}")
            if shown and tip != shown:
                raise Stop(f"la rama {branch} cambió después de lo que se te entregó (era {shown[:7]}, ahora está en "
                           f"{tip[:7]}). Para integrarlo igualmente: orq ticket integrate {ticket_id} --accept-changes; "
                           f"para que se revise: orq ticket requeue {ticket_id}")
            wanted = shown or tip
            from . import lote

            # a branch built on one that went in as a single commit: a plain merge loses what it undoes of it
            lost_to, lost = await asyncio.to_thread(lote.stacked_losses, root, hub.mailbox.list(), ticket_id, before,
                                                    wanted)
            if lost_to:
                raise Stop(lote.loss_text(ticket_id, lost_to, lost, target))
            there, why = await asyncio.to_thread(worktrees.check_merged, root, wanted, *onto)
            if there is None:
                raise Stop(f"no se pudo comprobar si lo que trae {branch} ya está en {target} ({why}). No se ha fusionado "
                           f"nada: repite la integración")
            if there:
                for key in skipped:
                    steps.mark(key, "skip", f"ya está en {target}")
                hub.note(f"{ticket_id}: lo que trae {branch} ya está en {target}; no hay nada que fusionar")
                merged = before
                remember(merged)
            else:
                code, out, _ = await gitops.git(root, "status", "--porcelain", "-uno")
                if code != 0 or out.strip():
                    raise Stop(f"la carpeta del proyecto tiene cambios sin confirmar:\n{out.strip()[:600]}")
                stale = await asyncio.to_thread(drop, root, hub.state_dir, folder, temp_branch)
                if stale:
                    raise Stop(f"queda sin limpiar una integración anterior ({stale}): cierra lo que la tenga abierta y repite")
                steps.run("squash")
                await gitops.add_worktree(root, folder, temp_branch, before, new=True)     # ``drop`` saw it gone
                await asyncio.to_thread(worktrees.prepare, root, folder, hub.state_dir, profile.worktrees)
                code, out, err = await gitops.git(folder, "merge", "--squash", wanted, timeout=300)
                if code != 0:
                    _, clash, _ = await gitops.git(folder, "diff", "--name-only", "--diff-filter=U")
                    from .lote import clash_text

                    clashing = await asyncio.to_thread(worktrees.unmerged_files, folder)
                    if clashing:
                        await _note_clash(sched, ticket_id, wanted, before, files=clashing)
                    where = ', '.join(clash.split()) or (err or out).strip()[:300]
                    raise Stop(f"{branch} choca con {target} en: {where}. {clash_text(ticket_id, target, where)}")
                message = await squash_message(root, target, wanted, ticket.merge_message,
                                               await asyncio.to_thread(built_on, root, hub.mailbox.list(), ticket,
                                                                       target, wanted))
                with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
                    fh.write(message)
                try:
                    code, out, err = await gitops.git(folder, "commit", "-q", "-F", fh.name, timeout=300)
                finally:
                    os.unlink(fh.name)
                said = (err or out or "").lower()
                if code != 0 and ("user.email" in said or "tell me who you are" in said):
                    raise Stop("git no sabe con qué nombre firmar el commit de integración: configura user.name y "
                               "user.email en este repositorio (git config user.name ... / user.email ...) y repite")
                if code != 0:
                    raise Stop(f"git no aceptó el commit de integración (¿un hook del proyecto?):\n{(err or out).strip()[-800:]}\n"
                               f"Repite con otro mensaje: orq ticket integrate {ticket_id} --message \"tipo(ámbito): asunto\"")
                read = await _insist(lambda: gitops.changed_files(folder, before))
                if read is None:        # its gates are chosen by them: none would run
                    raise Stop("no se pudo leer qué archivos cambia (git falló o tardó demasiado), y de eso depende qué "
                               "compuertas corren: no se movió nada. Repite la integración")
                files = read
                steps.mark("squash", "ok")
                try:
                    await _run_gates(sched, ticket_id, spec.gates, folder, before, files, "la compuerta de integración", steps)
                except GateFailed as exc:
                    await _note_joined(sched, ticket_id, folder, wanted, before, exc)
                    raise
                steps.run("advance")
                commit = await _insist(lambda: gitops.rev_parse(folder, "HEAD"))
                if commit is None:
                    raise Stop("no se pudo leer el commit preparado (git falló o tardó demasiado): no se movió nada. "
                               "Repite la integración")
                # The gates may have taken long: the project folder must still be on the same branch, at the
                # same commit, or the fast-forward would move something else.
                now = await _insist(lambda: _where_is(root, target))
                if now is None:
                    raise Stop("no se pudo leer el estado de la carpeta del proyecto (git falló o tardó demasiado): no se "
                               "movió nada. Repite la integración")
                now_branch, now_tip = now
                if now_branch != target or now_tip != before:
                    raise Stop(f"mientras corrían las compuertas la carpeta del proyecto cambió (ahora en la rama {now_branch}, "
                               f"{target} en {now_tip[:7]}): no se movió nada. Repite la integración")
                if ticket.merge_pleno:
                    from . import pleno as P

                    if not P.still_on(hub.state_dir, ticket.merge_pleno):
                        # the full power it was asked with ended while the gates ran: the branch does not move
                        raise PlenoOver("se acabó mientras corrían las compuertas de integración: la rama no se movió")
                code, out, err = await gitops.git(root, "merge", "--ff-only", commit, timeout=300)
                if code != 0:
                    raise Stop(f"{target} no pudo avanzar (¿cambió mientras tanto?): {(err or out).strip()[:400]}")
                merged = commit
                remember(merged)                # from here on it IS integrated, whatever fails next
                steps.mark("advance", "ok", f"{target} en {(merged or '')[:7]}")
                left = await asyncio.to_thread(drop, root, hub.state_dir, folder, temp_branch)
                hub.note(f"{ticket_id}: integrado en {target} como {(merged or '')[:7]}" + (f" ({left})" if left else ""))
        short = (merged or "")[:7]
        try:
            await _run_gates(sched, ticket_id, spec.after, root, before, files, "el paso de cierre", steps, "after")
        except Stop as exc:
            raise Stop(f"integrado en {target} como {short}, pero {exc}\nCuando esté resuelto, repite "
                       f"`orq ticket integrate {ticket_id}`: solo se repiten los pasos de cierre.") from None
        closing = ""
        if spec.agent:
            who, why = await closing_agent_for(spec, root, f"{merged}~1" if merged else before, merged or "HEAD", files)
            if who:
                steps.run("agent")
                if why:
                    steps.mark("agent", "run", why)
                closing = await _closing_agent(sched, ticket_id, target, short, who)
            else:
                steps.mark("agent", "skip", why)
        kept = ""
        if spec.cleanup:
            steps.run("cleanup")
            kept = await asyncio.to_thread(_cleanup, root, hub.state_dir, hub.mailbox, ticket_id, branch, target)
            if kept:
                steps.mark("cleanup", "ok", kept)
        if push:
            steps.run("publish")
        # where the branch is once its closing steps passed (its closing agent may have added a commit)
        done = await _insist(lambda: gitops.rev_parse(root, f"refs/heads/{target}")) if push else None
        published = await _publish(root, spec, target, hub, push=push, pleno_id=ticket.merge_pleno, ticket_id=ticket_id,
                                   commit=done)
        steps.finish()
        sched._move(ticket_id, M.DONE, f"integrado en {target} como {short}{closing}. {published}"
                                       + (f". Aviso: {kept}" if kept else ""))
    except Exception as exc:
        from .scheduler import TicketStopped

        await asyncio.to_thread(drop, root, hub.state_dir, folder, temp_branch)
        if isinstance(exc, TicketStopped):
            raise
        if isinstance(exc, PlenoOver):
            steps.finish(failed=f"el poder pleno con el que se pidió {exc}")
            now = hub.mailbox.get(ticket_id)
            now.merge_pleno = now.merge_pleno or ticket.merge_pleno
            _pleno_over(hub, now, push, str(exc))
            return
        text = str(exc) if isinstance(exc, (Stop, gitops.GitError, OSError)) else f"error interno: {type(exc).__name__}: {exc}"
        if merged and not text.startswith("integrado en"):
            text = f"integrado en {target} como {merged[:7]}, pero después falló: {text}"
        steps.finish(failed=text)
        sched._move(ticket_id, M.AWAITING_HUMAN, text if text.startswith("integrado en") else f"no se integró: {text}")
    except BaseException:
        # Cut (Ctrl+C, the interface closing): nothing is left half way and the ticket waits again, saying
        # whether the branch had moved. Only synchronous steps: this task is being cancelled.
        drop(root, hub.state_dir, folder, temp_branch)
        steps.finish(failed="la integración se cortó")
        try:
            hub.mailbox.transition(ticket_id, M.AWAITING_HUMAN, "la integración se cortó; "
                                   + (f"ya estaba integrado como {merged[:7]}: repetirla solo repite el cierre" if merged
                                      else "la rama del proyecto no cambió: repítela con orq ticket integrate"))
        except MailboxError:
            pass
        raise


def _filled(brief: str, ticket_id: str, commit: str) -> str:
    """The project's own words for the closing agent, with ``{ticket}`` and ``{commit}`` put in."""
    return brief.strip().replace("{ticket}", ticket_id).replace("{commit}", commit)


async def _publish(root: Path, spec, target: str, hub, push: bool | None = None, pleno_id: str | None = None,
                   ticket_id: str = "", commit: str | None = "") -> str:
    """Push the target branch if the project asks for it (or the integration was asked with ``--publicar``).
    Returns what to tell the person. Never forces, and never fails the integration: the work is already in the
    branch. A push asked for with full power is written in its trail first; if it cannot be, there is no push.
    ``commit``: the one that was checked, and the only one that goes out: the branch may move on meanwhile. Whoever
    checks something first gives it (an integration, core/publicar.py); without it, the branch as it is. None: git could
    not say which one it is, so nothing goes out."""
    if not (spec.push if push is None else push):
        return "orq no hace push: publícalo con `git push` cuando quieras"
    remote = spec.remote or "origin"
    if pleno_id:
        from . import pleno as P

        if not spec.push and not P.still_on(hub.state_dir, pleno_id):
            # only --publicar asked for it, with a full power that ended while the integration ran
            P.not_done(hub.state_dir, pleno_id, f"publicar {target} en {remote}", ticket=ticket_id)
            hub.note(f"no se publicó {target}: el poder pleno con el que se pidió ya no está activo")
            return (f"NO se publicó: el push lo pidió el Maestro con el poder pleno {pleno_id}, que ya no está activo. "
                    f"Si lo quieres: `git push {remote} {target}`")
    if commit is None:          # before the trail: with full power, it would say a push that is not made
        hub.note(f"no se publicó {target}: git no dijo en qué commit está")
        return (f"NO se publicó: no se pudo leer en qué commit quedó {target} (git falló o tardó demasiado) y la rama no "
                f"se publica sin saberlo. Hazlo con `git push {remote} {target}`")
    if pleno_id:
        try:
            P.write(hub.state_dir, "accion", id=pleno_id, by=P.BY, action="push", what=f"{target} a {remote}",
                    ticket=ticket_id)
        except P.TrailError as exc:
            hub.note(f"no se publicó {target}: {exc}")
            return f"NO se publicó: {exc}. Hazlo con `git push {remote} {target}`"
    try:
        code, out, err = await gitops.git(root, "push", remote, f"{commit or f'refs/heads/{target}'}:refs/heads/{target}",
                                         timeout=300)
    except (gitops.GitError, OSError) as exc:
        code, out, err = 1, "", str(exc)
    if code == 0:
        hub.note(f"{target} publicada en {remote}")
        return f"Publicado en {remote}"
    why = shorten((err or out).strip().replace("\n", " "), 300)
    hub.note(f"no se pudo publicar {target} en {remote}: {why}")
    return f"NO se pudo publicar en {remote} ({why}): hazlo con `git push {remote} {target}`"


async def closing_agent_for(spec, root: Path, base: str, head: str, files: list[str]) -> tuple[str, str]:
    """Which agent closes this integration, and why when it is not the usual one: none when the change touches
    nothing ``agent_when`` names, ``agent_small`` when it is small, ``agent`` otherwise."""
    if spec.agent_when and not any(_glob(f, pattern) for f in files for pattern in spec.agent_when):
        return "", "no toca nada que necesite al agente de cierre"
    if spec.agent_small and len(files) <= spec.small_files:
        code, out, _ = await gitops.git(root, "diff", "--numstat", f"{base}..{head}", timeout=120)
        lines = 0
        for row in out.splitlines() if code == 0 else []:
            added, _, rest = row.partition("\t")
            removed = rest.partition("\t")[0]
            lines += int(added) if added.isdigit() else 0
            lines += int(removed) if removed.isdigit() else 0
        if code == 0 and lines <= spec.small_lines:
            return spec.agent_small, f"cambio pequeño ({len(files)} archivos, {lines} líneas): {spec.agent_small}"
    return spec.agent, ""


async def _closing_agent(sched: "Scheduler", ticket_id: str, target: str, short: str, who: str = "") -> str:
    """The agent the project wants at the end of an integration, working in the project folder."""
    hub = sched.hub
    spec = hub.profile.integrate
    try:
        parsed = MaestroSpec.parse(who or spec.agent)
    except ValueError as exc:
        return f" (el agente de cierre no se lanzó: {exc})"
    if parsed is None:
        return ""
    ticket = hub.mailbox.get(ticket_id)
    req = AgentReq(engine=parsed.engine, model=parsed.model, effort=parsed.effort, role="integrador")
    brief = (f"# Cierre de la integración de {ticket.id}: {ticket.title}\n\n"
             f"El trabajo del ticket ya está en la rama `{target}` de esta carpeta como {short}, con las compuertas de "
             f"integración y los pasos de cierre del proyecto pasados.\n\n## Qué se pide\n"
             f"{_filled(spec.brief, ticket.id, short) or 'Deja constancia de la integración donde el proyecto lleva sus notas entre sesiones.'}\n\n"
             f"## Reglas\n- No hagas push ni cambies de rama.\n- No toques el código que se acaba de integrar: si ves un "
             f"problema, dilo en tu respuesta.\n- Si confirmas algo, que sea solo lo que este encargo te pide.\n"
             f"{per_launch_rule(hub.profile.locks_per_launch)}\n"
             f"## Entrega\nTu respuesta final dice qué dejaste escrito y dónde, y qué queda abierto.\n")
    outcome = await sched._run_agent(ticket_id, req, brief, cwd=hub.profile.root, mode=MODE_AUTHOR)
    path = sched._deliveries() / f"{sched._free_stem(f'{ticket_id}-integrador', '.md')}.md"
    atomic_write_text(path, (outcome.text or outcome.error or "").strip() + "\n")
    return "" if outcome.ok else f" (el agente de cierre no terminó: {shorten(outcome.error or '', 120)})"
