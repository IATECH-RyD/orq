"""Who is running an ``orq`` command: the person, the Maestro, or an agent working a ticket.

Some commands are the person's alone (approving, integrating, cancelling, deleting, answering a
decision, pairing a phone). An author or a reviewer has a shell, and nothing in a model's instructions
is a guarantee, so orq itself refuses those commands when they come from a ticket's process:

- every agent orq launches carries who it is in its environment;
- and whatever its environment says, a command run from inside a ticket's work folder is an agent's.

Neither check is unbreakable alone (an agent can clear a variable or change folder); together with the
tool rules each engine is given (``adapters``) and the note every approval leaves, it is enough that a
model does not do it by mistake, and that doing it on purpose shows.
"""

from __future__ import annotations

import os
from pathlib import Path

from .. import paths
from ..adapters.base import MODE_MAESTRO, PERSON_ONLY

PERSON = "humano"
MAESTRO = "maestro"
#: ``ORQ_MODE`` of a gate whose orq has an identity (core/scheduler.py ``gate_environment``)
GATE = "gate"

#: of those, the ones the Maestro may run (when the person asks, or by the project's ``[integrate] by``); and
#: switching full power off, when it deems the goal met (core/pleno.py)
MAESTRO_MAY = ("ticket approve", "ticket close", "ticket cancel", "ticket integrate", "worktree prune", "piloto pleno off")

#: what stays the person's even with full power on (core/pleno.py): switching it on, extending it or changing its
#: goal (``orq piloto pleno`` with or without --horas/--objetivo)...
PLENO_KEPT = ("piloto pleno",
              # ...taking away what was left for the person to read (core/artefactos.py)...
              "artefacto quitar")
#: ...and the ``orq rc`` actions that give another device control of a session, from which the mode could be
#: switched on: pairing a phone, opening a session the paired phones drive (start, home), making Windows open one
#: by itself (wake) and publishing the app the phones install (app). Open with full power: devices, status (they
#: only read), revoke (it takes control away) and stop (it closes a session)
RC_KEPT = ("start", "home", "pair", "wake", "app")


def stamp(spec) -> dict[str, str]:
    """What an agent's process is told about itself."""
    stamped = {"ORQ_MODE": str(spec.mode or ""), "ORQ_ROLE": str(spec.role or ""),
               "ORQ_TICKET": str(spec.ticket_id or ""), "ORQ_AGENT": str(spec.agent_id or ""),
               # what the ticket it creates records of its creator (core/evaluacion.py measures each Maestro's
               # declared difficulty against what orq measured)
               "ORQ_MODEL": f"{spec.engine}:{spec.model}" + (f"@{spec.effort}" if spec.effort else "")}
    if spec.mode == MODE_MAESTRO:
        # the project its `orq` commands are about, whatever folder the engine runs them in
        stamped["ORQ_PROJECT"] = str(spec.cwd)
    return stamped


def _inside(folder: Path, cwd: Path) -> bool:
    try:
        folder = folder.resolve()
    except OSError:
        return False
    return cwd == folder or folder in cwd.parents


def _own_folder(cwd: Path) -> Path | None:
    """The ``state/<project>/worktrees`` ``cwd`` would be in, whatever the project: told without reading any profile."""
    try:
        states = (paths.data_dir() / "state").resolve()
        return states / cwd.relative_to(states).parts[0] / "worktrees"
    except (OSError, ValueError, IndexError):
        return None


def who(state_dir: Path | None = None, work_folders: list[str] | None = None) -> str:
    """``humano``, ``maestro`` or ``agente:<role>``. ``work_folders``: where the project has its tickets' folders
    (``worktrees.bases``: ``[worktrees] dir`` may be anywhere); orq's own are looked at always."""
    mode = os.environ.get("ORQ_MODE", "")
    role = os.environ.get("ORQ_ROLE", "") or "agente"
    if mode == MODE_MAESTRO:
        return MAESTRO
    if mode:
        return f"agente:{role}"
    try:
        cwd = Path.cwd().resolve()
    except OSError:
        return PERSON
    folders = [Path(f) for f in work_folders or [] if f]
    if state_dir is not None:
        folders.append(state_dir / "worktrees")
    own = _own_folder(cwd)
    if own is not None:
        folders.append(own)
    if any(_inside(folder, cwd) for folder in folders):
        return "agente:carpeta de un ticket"
    return PERSON


def launched_by_agent() -> str:
    """The role of the ticket's agent (or gate) this process descends from, "" when there is none. An agent can clear
    ``ORQ_MODE`` or claim to be the Maestro in its own shell, and leave its folder, but not change the environment orq
    gave to the processes above it. It looks at every ancestor: only for what is worth that (``orq self-update``)."""
    try:
        import psutil

        parents = psutil.Process().parents()
    except Exception:
        return ""                           # not known: ``who`` has had its say
    for parent in parents:
        try:
            env = parent.environ()
        except (psutil.Error, OSError):
            continue                        # another user's, or gone
        mode = env.get("ORQ_MODE") or ""
        if mode and mode != MODE_MAESTRO:
            return env.get("ORQ_ROLE") or "agente"
    return ""


def identity_above() -> str | None:
    """Who orq launched above this process, an agent or the Maestro (its ``ORQ_ROLE``); "" when nobody, None when it
    cannot be told. A gate's own processes (``ORQ_MODE=gate``) say nothing: that variable is the one an agent could put
    on itself, and what orq gave to the process of an agent above it cannot be changed from below.

    A process of the system at the top of the chain cannot be read and is nobody's; one that cannot be read with others
    above it, or that is gone, might be an agent's. When none could be read, nothing is known."""
    try:
        import psutil

        parents = psutil.Process().parents()
        read = unread = False
        for parent in parents:
            try:
                env = parent.environ()
            except psutil.AccessDenied:
                unread = True
                continue
            if unread:
                return None
            read = True
            if (env.get("ORQ_MODE") or GATE) != GATE:
                return env.get("ORQ_ROLE") or "agente"
    except Exception:
        return None
    return "" if read else None


def self_update_refusal(who: str) -> str | None:
    """Why this caller may not reinstall orq (``orq self-update``, ``orq update``), or None if it may: the person and
    the Maestro may. An agent of a ticket would run code of its own outside its folder and close every open session."""
    if who in (PERSON, MAESTRO) and not launched_by_agent():
        return None
    return ("un agente de un ticket no actualiza orq: reinstalarlo ejecuta código fuera de tu carpeta y cierra las sesiones "
            "abiertas. Si tu cambio lo necesita, dilo en tu entrega.")


def _base(command: str) -> str:
    """The ``PERSON_ONLY`` entry a command falls under: ``rc pair`` under ``rc``, ``piloto pleno off`` under ``piloto``."""
    head = command.split(" ", 1)[0]
    return head if head in ("rc", "piloto") else command


#: ``orq pendientes`` (core/pendientes.py), the list of what the person has to do. Its actions are not in
#: ``PERSON_ONLY`` because the Maestro runs some of them and full power never opens the rest to it: the Maestro
#: publishes the list (``poner``), empties it (``limpiar``) and reads it (``ver``); marking a step done or taking
#: it back (``hecho``, ``deshacer``) is the person's, with or without full power, because only she knows she did it
#: (what no longer applies, the Maestro drops by putting a new list). An agent of a ticket runs none of them.
PENDIENTES_MAESTRO = ("poner", "limpiar", "ver")
PENDIENTES_PERSON = ("hecho", "deshacer")


def pendientes_refusal(action: str, who: str) -> str | None:
    """Why this caller may not run ``orq pendientes <action>``, or None if it may."""
    if who == PERSON:
        return None
    if who == MAESTRO:
        if action in PENDIENTES_MAESTRO:
            return None
        return (f"`orq pendientes {action}` es de la persona: solo ella da por hecho lo que le toca, ni con el poder pleno "
                f"lo marca el Maestro. Si un paso ya no aplica, pon la lista nueva sin él (`orq pendientes poner ...`) "
                f"o vacíala (`orq pendientes limpiar`).")
    return (f"`orq pendientes {action}` no lo ejecuta un agente de un ticket: la lista de lo que le toca a la persona "
            f"la publica el Maestro y la marca ella. Si algo le toca a la persona, dilo en tu entrega.")


def alcance_refusal(who: str) -> str | None:
    """Why this caller may not widen a ticket's scope (``orq ticket alcance``, core/alcance.py), or None if it may:
    the person and the Maestro may, an agent of a ticket never does (it would be giving itself permission)."""
    if who in (PERSON, MAESTRO):
        return None
    return ("un agente de un ticket no amplía el alcance de ningún ticket: si te falta un archivo, dilo en tu entrega "
            "con cuál y para qué.")


def criterios_refusal(who: str) -> str | None:
    """Why this caller may not see or change a ticket's criteria (``orq ticket criterios``, core/criterios.py), or
    None if it may: the person and the Maestro may, an agent of a ticket never does (it would be choosing what it is
    judged by)."""
    if who in (PERSON, MAESTRO):
        return None
    return ("un agente de un ticket no toca los criterios de ningún ticket: si uno no se puede cumplir o sobra, dilo en "
            "tu entrega con cuál y por qué.")


def publicar_refusal(who: str, pleno: bool = False) -> str | None:
    """Why this caller may not publish the project's branch (``orq publicar``, core/publicar.py), or None if it may:
    the person always; the Maestro only with full power on (core/pleno.py); an agent of a ticket never."""
    if who == PERSON or (who == MAESTRO and pleno):
        return None
    if who == MAESTRO:
        return ("`orq publicar` es de la persona: el Maestro solo publica con el poder pleno activo. Dile en tu "
                "respuesta qué queda sin publicar, o deja una decisión (orq decision ask).")
    return "un agente de un ticket no publica nada: deja tu trabajo en tu rama y dilo en tu entrega."


def kept_by_person(command: str) -> bool:
    """Whether a command stays the person's even with full power on."""
    if command in PLENO_KEPT:
        return True
    words = command.split()
    return bool(words) and words[0] == "rc" and (words[1:] or ["start"])[0] in RC_KEPT


def refusal(command: str, caller: str, pleno: bool = False) -> str | None:
    """Why this caller may not run this command, or None if it may.

    ``command``: ``ticket approve``, ``rc pair``, ``piloto pleno off``... ``pleno``: full power is on
    (core/pleno.py ``active_of``); it opens every command of ``PERSON_ONLY`` to the Maestro, except
    ``kept_by_person``. It never opens anything to an agent of a ticket."""
    if caller == PERSON or _base(command) not in PERSON_ONLY:
        return None
    if caller == MAESTRO and command in MAESTRO_MAY:
        return None
    if caller == MAESTRO and pleno and not kept_by_person(command):
        return None
    if command == "artefacto add" and caller != MAESTRO:
        return ("un agente de un ticket no publica artefactos: deja lo que la persona deba ver en la carpeta de adjuntos "
                "de tu ticket (.orq-adjuntos); orq lo recoge al acabar tu turno y se lo enseña.")
    if command == "artefacto quitar" and caller == MAESTRO:
        return ("quitar un artefacto es de la persona, también con el poder pleno: lo que se le dejó para leer solo lo "
                "quita la persona. Si sobra uno, dilo en tu respuesta.")
    whom = "el Maestro" if caller == MAESTRO else "un agente de un ticket"
    if caller == MAESTRO and pleno:
        return (f"`orq {command}` sigue siendo de la persona también con el poder pleno: encenderlo, alargarlo o cambiar "
                f"su objetivo, y dar a otro dispositivo el control de la sesión, no lo ejecuta {whom}. Si hace falta, "
                f"dilo en tu respuesta.")
    return (f"`orq {command}` es de la persona: no lo ejecuta {whom}. Si hace falta, dilo en tu respuesta o deja una "
            f"decisión (orq decision ask).")
