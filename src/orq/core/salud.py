"""orq watches itself.

Two failures (the Maestro «busy» forever; a closing agent whose process outlived its answer with its
integration's locks held) went unnoticed for a long time, and the Maestro had to find them with a
stopwatch. These checks look for that kind of thing, without any model:

- a lock held by a ticket of this project that is not doing anything that needs it;
- a lock held much longer than usual;
- an integration step running past what it can take (a gate: its ``timeout_min`` plus a margin; another
  step: what that step usually takes here);
- an agent process still alive long after it delivered its result;
- a Maestro whose turn counter says «busy» while its process says it is waiting.

In a session they run every minute and each new problem is said once (to the person and to the Maestro);
``orq doctor --vivo`` runs the ones that can be seen from outside.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from . import models as M

#: a lock held longer than this is pointed out, whoever holds it
LOCK_LONG_S = 90 * 60
#: an integration without history to compare with: this long is too long
MERGE_DEFAULT_S = 45 * 60
#: an agent alive this long after its final result is stuck (orq reaps one at 20 s)
AFTER_RESULT_S = 120
#: a gate is cut by orq at its ``timeout_min``: past it by this much, something did not cut it
GATE_MARGIN_S = 5 * 60
#: a step that is not a gate is never pointed out before this, however fast it usually is
STEP_FLOOR_S = 10 * 60


@dataclass
class Problem:
    key: str
    text: str


def _usual_step_s(state_dir: Path) -> dict[str, float]:
    """Per step key: twice the median of the seconds that step took in the integrations this project
    finished (at least 3 samples, never under ``STEP_FLOOR_S``). Steps without enough history are absent."""
    from .retro import cards

    samples: dict[str, list[float]] = {}
    for card in cards(state_dir):
        if not card.get("merged"):
            continue
        for step in card.get("merge_steps") or []:
            if step.get("seconds") and step.get("step") and step.get("state") == "ok":
                samples.setdefault(str(step["step"]), []).append(float(step["seconds"]))
    usual = {}
    for key, times in samples.items():
        if len(times) >= 3:
            times.sort()
            usual[key] = max(2 * times[len(times) // 2], STEP_FLOOR_S)
    return usual


def _step_limit(key: str, usual: dict[str, float], gates: dict | None) -> tuple[float, str]:
    """How long a running integration step may last before it is pointed out, and what that comes from."""
    name = key.split(":", 1)[1] if key.startswith(("gate:", "after:")) else None
    gate = (gates or {}).get(name) if name else None
    if gate is not None:
        limit = gate.timeout_min * 60 + GATE_MARGIN_S
        return limit, f"el límite de la compuerta, {gate.timeout_min:g} min, más {GATE_MARGIN_S // 60} min de margen"
    if key in usual:
        return usual[key], "el doble de lo que suele tardar este paso aquí"
    return MERGE_DEFAULT_S, "el valor por defecto, sin historial de este paso"


def outside_checks(state_dir: Path, project: str, now: float | None = None, gates: dict | None = None) -> list[Problem]:
    """What can be seen from the files: locks and integrations. ``gates`` are the profile's (name -> GateSpec):
    a gate step is judged by its own ``timeout_min``; without them every step is judged by its history."""
    from . import locks
    from .mailbox import Mailbox

    now = now or time.time()
    out: list[Problem] = []
    try:
        tickets = {t.id: t for t in Mailbox(state_dir / "mailbox").list()}
    except Exception:
        tickets = {}
    data = locks._load()
    for name, raw in (data.get("holds") or {}).items():
        holder = str(raw.get("holder") or "")
        since = float(raw.get("since") or now)
        mine = holder.startswith(f"orq {project} ")
        ticket = tickets.get(holder.rsplit(" ", 1)[-1]) if mine else None
        if mine and ticket is not None and ticket.state not in M.ACTIVE_STATES and ticket.state != M.WAITING_LOCK:
            out.append(Problem(f"lock-idle:{name}:{holder}",
                               f"El cerrojo «{name}» lo tiene {ticket.id}, que está {ticket.state_label()}: no hace nada "
                               f"que lo necesite. Si sigue así, suéltalo con orq lock release {name}."))
        elif now - since > LOCK_LONG_S:
            out.append(Problem(f"lock-long:{name}:{holder}:{int(since)}",
                               f"El cerrojo «{name}» lleva {int((now - since) / 60)} min tomado por {holder}"
                               + (f" ({raw.get('purpose')})" if raw.get("purpose") else "") + "."))
    usual = None
    for ticket in tickets.values():
        if ticket.state != M.MERGING:
            continue
        started = next((h.ts for h in reversed(ticket.history) if h.state == M.MERGING), now)
        step = next((s for s in ticket.merge_steps if s.get("state") == "run"), None)
        if step is None:
            limit, why, since, label, tag = MERGE_DEFAULT_S, "el valor por defecto, sin un paso en curso", started, "?", ""
        else:
            usual = _usual_step_s(state_dir) if usual is None else usual
            limit, why = _step_limit(str(step.get("key") or ""), usual, gates)
            since = float(step.get("start") or started)
            label, tag = step.get("label") or step.get("key") or "?", f":{step.get('key')}"
        if now - since > limit:
            out.append(Problem(f"merge-long:{ticket.id}:{int(started)}{tag}",
                               f"{ticket.id} lleva {int((now - since) / 60)} min en el paso «{label}» de su integración "
                               f"(cota: {int(limit / 60)} min, {why})."))
    return out


def session_checks(hub, maestro=None, now: float | None = None) -> list[Problem]:
    """What only the session can see: its own processes and its Maestro."""
    now = now or time.time()
    out = outside_checks(hub.state_dir, hub.profile.name, now, hub.profile.gates)
    for agent_id, run in list(hub.runs.items()):
        outcome = getattr(run, "outcome", None)
        if outcome is None or not outcome.results or not getattr(run, "running", False):
            continue
        if getattr(run.spec, "keep_open", False):
            continue                    # a conversation stays open on purpose
        last = getattr(run, "result_at", 0.0) or 0.0
        if last and now - last > AFTER_RESULT_S:
            out.append(Problem(f"alive:{agent_id}:{int(last)}",
                               f"{agent_id} entregó su resultado hace {int((now - last) / 60)} min y su proceso sigue vivo."))
    if maestro is not None and getattr(maestro, "run", None) is not None:
        view = hub.fleet.agents.get("maestro")
        if maestro.busy and view is not None and view.state == "LISTO" and view.state_since and now - view.state_since > 180:
            out.append(Problem(f"maestro-busy:{int(view.state_since)}",
                               "El Maestro figura ocupado, pero su proceso lleva más de 3 min esperando un mensaje: "
                               "orq y la CLI no coinciden en sus turnos."))
    return out


class Watch:
    """Says each new problem once, every ``every`` seconds at most."""

    def __init__(self, every: float = 60.0) -> None:
        self.every = every
        self.last = 0.0
        self.told: set[str] = set()

    def due(self, now: float | None = None) -> bool:
        now = now or time.time()
        if now - self.last < self.every:
            return False
        self.last = now
        return True

    def new(self, problems: list[Problem]) -> list[Problem]:
        fresh = [p for p in problems if p.key not in self.told]
        self.told |= {p.key for p in problems}
        return fresh


def render(problems: list[Problem]) -> str:
    if not problems:
        return "Nada raro: ningún cerrojo ocioso ni de más, ninguna integración atascada.\n"
    return "".join(f"- {p.text}\n" for p in problems)

