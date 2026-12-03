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

from ..adapters.base import MODE_MAESTRO, PERSON_ONLY

PERSON = "humano"
MAESTRO = "maestro"

#: of those, the ones the Maestro may run (when the person asks, or by the project's ``[integrate] by``)
MAESTRO_MAY = ("ticket approve", "ticket close", "ticket cancel", "ticket integrate", "worktree prune")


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


def who(state_dir: Path | None = None, work_folders: list[str] | None = None) -> str:
    """``humano``, ``maestro`` or ``agente:<role>``."""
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
    if any(_inside(folder, cwd) for folder in folders):
        return "agente:carpeta de un ticket"
    return PERSON


def refusal(command: str, caller: str) -> str | None:
    """Why this caller may not run this command, or None if it may."""
    if caller == PERSON or command not in PERSON_ONLY:
        return None
    if caller == MAESTRO and command in MAESTRO_MAY:
        return None
    whom = "el Maestro" if caller == MAESTRO else "un agente de un ticket"
    return (f"`orq {command}` es de la persona: no lo ejecuta {whom}. Si hace falta, dilo en tu respuesta o deja una "
            f"decisión (orq decision ask).")
