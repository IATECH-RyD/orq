"""Repeating only a ticket's gates (``orq ticket compuertas T-001``), without a turn of its author.

A gate that fails for something outside the change (a flaky test, a loaded machine) used to send the ticket back to
its author, who spent a turn saying «it passes on its own»; and ``orq ticket requeue`` of a ticket that waits for
the person goes through its author again. This asks for one pass of the ticket's gates on its branch as it is:

- **Who**: the person and the Maestro (``adapters.base.MAESTRO_ONLY``); an agent of a ticket, never.
- **Which tickets** (``refusal``): an ``implement`` or ``spike`` that waits for the person, that escalated because a
  gate failed (or because this same order failed again), or that is in correction for a gate that failed while no
  orq works on it (``REWORK``, or ``INTERRUPTED`` from there or from a repetition cut half way). Also one whose
  author, sent back by a failed gate, said it could not correct it without committing anything or leaving anything
  uncommitted (a flaky test; ``gate_failed_on`` keeps the commit the gate failed on). Not one that escalated for
  anything else (a permission it asked for, it could not fix something after touching it, its reviewer asked the
  person, its budget): its work may be half done. Not one being integrated, nor one asked for in a batch of «Integrar todos» (core/lote.py),
  nor one asked for on its own: sending it back to the queue would void that request without saying so.
- **What is checked**: the commit at the tip of its branch, with nothing uncommitted in its folder and nothing
  added by orq (no catching up with the project's branch, no validator's tests brought in). When that commit is not
  the one that was delivered, it is said here; what ends approved is that commit (``delivered_commit``), and a
  reviewer that had not approved exactly it reviews it first.
- **How** (``request``, under the ticket's lock that core/reassign.py uses too): the ticket goes back to the queue
  through the transitions table with ``gates_again`` set; the scheduler that takes it (``Scheduler._implement``)
  starts at the gates, and the flag stays until that pass ends (a reviewer out of quota pauses it as a repetition).
  If they pass, the ticket goes on as after any good gates: its review if it is due, then the person; if that
  reviewer asks for changes, its author does work then, in a round of correction as always. If they fail, it stops
  for the person (``ESCALATED``) with the failure and the log of the gate that failed: no turn of its author, no
  round, no budget. Its notes wait for its author's next turn, and the ticket says how many.
- Every history line of it starts with ``models.GATES_AGAIN_NOTE``, which the evaluation of models and the rescue of
  explored tickets skip.

It also says **how a gate runs without choking the computer**:

- **Which are heavy** (``heavy``) and how many run at once on the whole computer (``[limits] max_heavy_gates``). The
  places are locks (core/locks.py): one numbered lock per place (``places``), tied to the process of the orq that runs
  the gate, so those of a session that dies are free again. A lock is waited for by name and here any place will do,
  so nobody waits for one: the queue is that of ``QUEUE``, a name nobody ever takes. Whoever is first in it takes a
  free place (``Scheduler._ask_place``), together with the locks its gate declares, or none of them: nobody takes
  a place while waiting for a lock, nor a declared lock while waiting for a place. Nor does it keep one from the
  others meanwhile, until it has waited ``[locks] aging_min``: from then on it keeps its turn for all of them at once,
  or with others always passing it would never find them free together.
- **The git of their environment** (``git_first``).
"""

from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from ..config import Profile
from . import models as M, worktrees
from .mailbox import Mailbox, MailboxError, atomic_write_text

#: what the scheduler says when a gate fails (``Scheduler._gates``), as a correction's reason
_GATE_FAILED = re.compile(r"la compuerta «[^»]+» falló")
#: the escalations that say so themselves. Only at their start: other notes quote what an author said
_GATE_ESCALATION = re.compile(r"(?:tras \d+ rondas de corrección sigue fallando: )?la compuerta «[^»]+» falló")
#: an author that answers a correction saying it cannot make it (``Scheduler._implement_pass``)
_STUCK = "el autor no pudo corregirlo"
#: how every history line of this order starts (the request, its pass, its failure)
NOTE = M.GATES_AGAIN_NOTE


def gate_failure(reason: str) -> bool:
    """Whether a correction's reason is a gate that failed."""
    return bool(_GATE_FAILED.match(reason or ""))


def _failed_record(state_dir: Path, ticket_id: str) -> Path:
    return state_dir / "gate-failed" / f"{ticket_id}.txt"


def gate_failed_on(state_dir: Path, ticket_id: str, commit: str) -> None:
    """Keep the commit a gate failed on, while its author corrects it; "" forgets it (the author touched something,
    or the correction is for something else)."""
    path = _failed_record(state_dir, ticket_id)
    if commit:
        atomic_write_text(path, commit + "\n")
    else:
        path.unlink(missing_ok=True)


def failed_on(state_dir: Path, ticket_id: str) -> str:
    try:
        return _failed_record(state_dir, ticket_id).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def named(ticket: M.Ticket, gates: dict) -> list[str]:
    """The gates orq asks for on this ticket, in the order it runs them (``Scheduler._gates``, and what the author's
    brief says): those the ticket names, then the profile's ``default`` ones it did not name nor skip. A validator
    gets only what it names (its tests do not compile yet, on purpose). Whether each one runs for a given change is
    ``applies``; a name the profile does not define is still here: the scheduler stops the ticket on it."""
    return list(ticket.gates) + [n for n, g in gates.items()
                                 if g.default and n not in ticket.gates and n not in ticket.skip_gates
                                 and ticket.kind != "validator"]


def applies(gate, files: list[str]) -> bool:
    """Whether a gate runs for a change that touches ``files``: always, unless it declares ``when`` globs and the
    change touches none of them."""
    from .review import _glob

    return not gate.when or any(_glob(f, pattern) for f in files for pattern in gate.when)


def usual_seconds(state_dir: Path, minimum: int = 3) -> dict[str, float]:
    """How long each gate usually takes in this project: the median of its passes in the cards of closed tickets
    (core/retro.py), only for a gate with at least ``minimum`` of them. Empty when there is no history."""
    from .retro import cards

    seen: dict[str, list[float]] = {}
    try:
        for card in cards(state_dir):
            for item in card.get("gates") or []:
                seconds = item.get("seconds")
                if item.get("gate") and item.get("ok") and isinstance(seconds, (int, float)) and seconds > 0:
                    seen.setdefault(str(item["gate"]), []).append(float(seconds))
    except Exception:
        return {}
    return {name: sorted(v)[len(v) // 2] for name, v in seen.items() if len(v) >= minimum}


#: the queue of the heavy gates: a lock everyone waits for and nobody takes
QUEUE = "compuerta-pesada"
_PLACE = re.compile(re.escape(QUEUE) + r"-\d+")
#: how much a gate gives way outside Windows (``nice``)
NICE = 10


def heavy(name: str, profile: Profile) -> bool:
    """Whether a gate waits for a place: what the profile says of it or, unsaid, that it usually takes more than
    ``[limits] heavy_gate_min``. One without history is not, until it has it."""
    gate, limits = profile.gates.get(name), profile.limits
    if not limits.max_heavy_gates or gate is None:
        return False
    if gate.heavy is not None:
        return gate.heavy
    return bool(limits.heavy_gate_min) and \
        usual_seconds(profile.state_dir).get(name, 0) > limits.heavy_gate_min * 60


def _taken(holder: str, project: str) -> dict:
    """The places others than ``holder`` have, and their holds."""
    from . import locks

    return {name: hold for name, hold in locks._holds(locks._look()).items()
            if _PLACE.fullmatch(name) and not locks.same_holder(hold, holder, project)}


def taken_places(holder: str, project: str) -> list[str]:
    """The names of the places others than ``holder`` have. ``OSError`` when it cannot be known."""
    return list(_taken(holder, project))


def places(top: int, holder: str, project: str) -> tuple[list[str], list[str]]:
    """``(the free places, who has the others)`` for ``holder``; no free one when as many as ``top`` are taken, whatever
    their number: another project may have a higher top. ``OSError`` when it cannot be known."""
    taken = _taken(holder, project)
    free = [name for name in (f"{QUEUE}-{n}" for n in range(1, top + 1)) if name not in taken]
    return free if len(taken) < top else [], [hold.purpose or hold.holder for hold in taken.values()]


def low_priority(command: str) -> tuple[str, int]:
    """``(command, creationflags)`` to launch a shell command below the normal priority. What it starts inherits it."""
    if sys.platform == "win32":
        return command, subprocess.BELOW_NORMAL_PRIORITY_CLASS
    import shlex

    return (f"exec nice -n {NICE} /bin/sh -c {shlex.quote(command)}" if shutil.which("nice") else command), 0


@functools.lru_cache(maxsize=8)
def _git_folders(git: str) -> tuple[str, ...]:
    """``mingw64/bin`` and ``usr/bin`` of the installation of that git.exe; nothing when it does not have both."""
    def under(start: Path) -> tuple[str, ...]:
        for root in list(start.parents)[:4]:
            found = root / "mingw64" / "bin", root / "usr" / "bin"
            if (found[0] / "git.exe").is_file() and (found[1] / "sh.exe").is_file():
                return tuple(map(str, found))
        return ()

    here = under(Path(git))
    if here:
        return here
    try:        # a launcher of another folder (scoop, winget): git itself says where it is
        said = subprocess.run([git, "--exec-path"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=20, stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ()
    return under(Path(said.stdout.strip())) if said.returncode == 0 and said.stdout.strip() else ()


def git_first(env: dict[str, str]) -> dict[str, str]:
    """``env`` with the ``mingw64/bin`` of the git in use just before the folder of its ``PATH`` where git is found, on
    Windows: the ``git.exe`` found otherwise is a launcher that starts the real one, up to a third of the processes of a
    test suite. Not before the rest: it also has a ``curl`` and an ``openssl``, that would hide those of Windows or of
    the project. And its ``usr/bin`` last: first, it would hide the ``find``, ``sort``, ``tar`` and ``link`` of Windows.
    Both or none: with only ``mingw64/bin``, or without the ``sh`` of the other, git crashes (0xC0000005) in a push and
    in the hooks."""
    if sys.platform != "win32":
        return env
    key = next((k for k in env if k.upper() == "PATH"), "")
    git = shutil.which("git", path=env[key]) if key and env[key] else None
    folders = _git_folders(git) if git else ()
    if not folders:
        return env

    def same(folder: str) -> str:
        return os.path.normcase(os.path.normpath(folder))

    entries, where = env[key].split(os.pathsep), same(os.path.dirname(git))
    at = next((n for n, entry in enumerate(entries) if same(entry) == where), None)
    if at is None:              # found in the current folder, not in the PATH: that one wins anyway
        return env
    return {**env, key: os.pathsep.join([*entries[:at], folders[0], *entries[at:], folders[1]])}


def about(seconds: float) -> str:
    return f"unos {max(1, round(seconds))} s" if seconds < 90 else f"unos {round(seconds / 60)} min"


def _branch(ticket: M.Ticket) -> str:
    return ticket.scope.branch or f"orq/{ticket.id.lower()}"


def _in_rework_for_a_gate(ticket: M.Ticket) -> bool:
    """In correction because a gate failed (or cut there when orq closed), not because a reviewer asked."""
    states = [h for h in ticket.events if h.state != M.INTERRUPTED]
    if ticket.state == M.INTERRUPTED and (not states or states[-1].state != M.REWORK):
        return False
    last = next((h for h in reversed(ticket.events) if h.state == M.REWORK), None)
    return last is not None and bool(_GATE_FAILED.match(last.note or ""))


def _repetition_cut(ticket: M.Ticket) -> bool:
    """Interrupted in the middle of a repetition of its gates: since it went back to the queue for it, no author ran."""
    if ticket.state != M.INTERRUPTED:
        return False
    events = ticket.events
    queued = next((i for i in range(len(events) - 1, -1, -1) if events[i].state == M.QUEUED), None)
    if queued is None or not (events[queued].note or "").startswith(NOTE):
        return False
    return all(h.state != M.AUTHORING for h in events[queued:])


def _escalated_for_a_gate(ticket: M.Ticket) -> bool:
    """Escalated because a gate failed, or because this order failed again; not for anything else."""
    last = next((h for h in reversed(ticket.events) if h.state == M.ESCALATED), None)
    note = (last.note if last else "") or ""
    return note.startswith(NOTE) or bool(_GATE_ESCALATION.match(note))


def _author_left_it_alone(profile: Profile, ticket: M.Ticket) -> bool:
    """Escalated because the author, sent back by a gate that failed, said it could not correct it and touched
    nothing: no commit since that gate failed, nothing uncommitted. The case of a flaky test."""
    events = ticket.events
    rework = next((i for i in range(len(events) - 1, -1, -1) if events[i].state == M.REWORK), None)
    if rework is None or not gate_failure(events[rework].note or ""):
        return False
    after = events[rework + 1:]
    stop = next((i for i, h in enumerate(after) if h.state in (M.ESCALATED, M.AWAITING_HUMAN)), None)
    if stop is None or not (after[stop].note or "").startswith(_STUCK):
        return False
    if any(h.state != M.ESCALATED for h in after[stop:]):
        return False                # it moved on since: that escalation is not this one
    folder = Path(ticket.worktree) if ticket.worktree else None
    if folder is None or not folder.is_dir():
        return False
    code, head = worktrees._git(folder, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    return code == 0 and head == failed_on(profile.state_dir, ticket.id) and worktrees.is_clean(folder)


def refusal(profile: Profile, ticket: M.Ticket, caller: str, busy: set[str]) -> str:
    """Why these gates may not be repeated now, in words for whoever asked; "" when they may.
    ``busy``: the tickets some orq is working on now (``scheduler.claimed_elsewhere``)."""
    from . import caller as callers

    tid = ticket.id
    if caller not in (callers.PERSON, callers.MAESTRO):
        return "Un agente de un ticket no repite compuertas: lo hacen el Maestro o la persona."
    if ticket.kind not in ("implement", "spike"):
        return (f"{tid} es un ticket {ticket.kind}: solo se repiten las compuertas de un implement o un spike, que "
                f"tienen una rama que comprobar")
    if ticket.state == M.MERGING:
        return f"{tid} se está integrando ahora: espera a que acabe"
    if ticket.merge_requested and ticket.merge_batch:
        return (f"{tid} está pedido en el lote {ticket.merge_batch} de «Integrar todos» (puesto {ticket.merge_batch_pos}): "
                f"mientras siga pedido no se repiten sus compuertas (el lote cuenta con él tal como está). Si quieres "
                f"repetirlas, sácalo antes del lote: devuélvelo a la cola o cancélalo")
    if ticket.merge_requested:
        return (f"{tid} ya está pedido para integrar: repetir sus compuertas anularía esa petición. Las de integración "
                f"corren igualmente al integrarlo")
    if ticket.state == M.QUEUED and ticket.gates_again:
        return f"{tid} ya está en cola para repetir sus compuertas"
    if tid in busy or ticket.state in (M.PREPARING, M.AUTHORING, M.GATE, M.REVIEW):
        return (f"{tid} está en {ticket.state_label()} y lo está trabajando un orq (su autor, sus compuertas o su "
                f"revisión): espera a que acabe")
    if ticket.state in (M.REWORK, M.INTERRUPTED):
        if not _in_rework_for_a_gate(ticket) and not _repetition_cut(ticket):
            return (f"{tid} está en {ticket.state_label()}, pero no por una compuerta que fallara: lo que falta es "
                    f"trabajo de su autor (orq ticket requeue {tid})")
    elif ticket.state == M.ESCALATED:
        if not _escalated_for_a_gate(ticket) and not _author_left_it_alone(profile, ticket):
            last = next((h.note for h in reversed(ticket.events) if h.state == M.ESCALATED), "") or ""
            return (f"{tid} no escaló por una compuerta que fallara ({last[:120]}): su trabajo puede estar a medias, y "
                    f"pasar sus compuertas lo dejaría esperándote como si estuviera listo. Decide qué hace falta, o "
                    f"devuélvelo a su autor (orq ticket requeue {tid})")
    elif ticket.state != M.AWAITING_HUMAN:
        return (f"{tid} está en {ticket.state_label()}: se repiten las compuertas de un ticket que te espera, que está "
                f"escalado, o que está en corrección por una compuerta que falló")
    folder = Path(ticket.worktree) if ticket.worktree else None
    if folder is None or not folder.is_dir():
        return (f"la carpeta de trabajo de {tid} ya no está: no hay rama que comprobar. Para que su autor lo rehaga: "
                f"orq ticket requeue {tid}")
    if not worktrees.is_clean(folder):
        return (f"la carpeta de trabajo de {tid} tiene cambios sin confirmar ({folder}): las compuertas pasan sobre lo "
                f"confirmado en su rama. Confírmalos o descártalos antes")
    return ""


def request(profile: Profile, box: Mailbox, ticket_id: str, *, caller: str, by: str, busy: set[str]) -> str:
    """Put the ticket back in the queue to repeat only its gates. Returns what to tell whoever asked; raises
    ``MailboxError`` with the reason when it may not. Under the ticket's lock (core/reassign.py ``_ticket_lock``),
    reading it there: a request to integrate it or a reassignment that lands meanwhile is not overwritten."""
    from .reassign import ReassignError, _ticket_lock

    try:
        with _ticket_lock(profile.state_dir, ticket_id.upper()):
            return _request(profile, box, ticket_id.upper(), caller=caller, by=by, busy=busy)
    except ReassignError as exc:
        raise MailboxError(str(exc)) from None


def _request(profile: Profile, box: Mailbox, ticket_id: str, *, caller: str, by: str, busy: set[str]) -> str:
    ticket = box.get(ticket_id)
    refused = refusal(profile, ticket, caller, busy)
    if refused:
        raise MailboxError(refused)
    branch = _branch(ticket)
    code, tip = worktrees._git(Path(ticket.worktree or ""), "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    code2, on_branch = worktrees._git(profile.root, "rev-parse", "--verify", "--quiet", f"{branch}^{{commit}}")
    if code != 0 or not tip or code2 != 0 or on_branch != tip:
        raise MailboxError(f"la carpeta de trabajo de {ticket.id} no está en la punta de su rama {branch}: no se sabe qué "
                           f"commit comprobar. Para que su autor lo rehaga: orq ticket requeue {ticket.id}")
    said = ""
    if ticket.delivered_commit and ticket.delivered_commit != tip:
        said = (f" Ojo: la rama {branch} cambió después de lo que se entregó (era {ticket.delivered_commit[:7]}, ahora "
                f"está en {tip[:7]}): se comprueba {tip[:7]}; si pasa, lo revisa su revisor antes de esperarte, y lo que "
                f"quede aprobado es {tip[:7]}.")
    # the flag goes in with the move, in one save: a scheduler never sees it queued without it
    box.transition(ticket.id, M.QUEUED, f"{NOTE}: repite sus compuertas sobre {tip[:7]}, sin turno del autor", by=by,
                   gates_again=True)
    return (f"{ticket.id} en cola para repetir sus compuertas sobre {tip[:7]}, sin turno del autor ni ronda: las pasa el "
            f"orq que esté abierto (la interfaz, o `orq run {ticket.id}`).{said}")
