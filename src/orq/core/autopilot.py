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
    return bool(hub.profile.load_session().get(KEY))


def set_autopilot(hub, on: bool) -> None:
    hub.profile.save_session(**{KEY: bool(on)})


def autopilot_in(state_dir: Path) -> bool:
    """The same, read from a process that only has the state folder (the agy hook)."""
    try:
        return bool(json.loads((Path(state_dir) / "session.json").read_text(encoding="utf-8")).get(KEY))
    except (OSError, ValueError, AttributeError):
        return False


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
