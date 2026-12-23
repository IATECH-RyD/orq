"""Full power («poder pleno»): for a time the person sets, at most 24 hours, the Maestro may do with orq everything
the person may, except turning this mode on, extending it or changing its goal.

The person decided it in writing (decision D-009 of orq's own project): «sin ningún límite salvo encenderlo y
alargarlo». It is a total delegation, written, with a deadline, that only the person switches on: the Maestro is
given a goal and works until it is met, integrating, answering the questions (which the person is not shown),
granting the agents' permissions, approving, closing and publishing.

- **State.** In the project's ``session.json`` (``pleno``): who switched it on, when, until when (absolute time) and
  the goal. ``MAX_HOURS`` is a constant of the code, never a key of the profile.
- **Active** only when there is a state, its start is not in the future, its deadline has not passed, it does not
  last more than ``MAX_HOURS`` and it matches, field by field, the last time the person switched it on or extended
  it in the trail. It is checked on every use (``active_of`` / ``active_in``), never by a timer: past its deadline
  it is off without anybody doing anything.
- **Trail** (``pleno.jsonl`` in the project's state folder): switching on, off, expiring, and everything done with
  the power. It is the only control the person keeps, so it cannot fail in silence: an action whose line cannot be
  written is not done (``TrailError``).
- While it is active the autopilot counts as on (``core/autopilot.py``); when it ends, the autopilot is what it was.

As in ``core/caller.py``, none of this is unbreakable (the Maestro has a shell and can write files): it is enough
that it does not happen by mistake and that doing it on purpose shows. A ``session.json`` rewritten to extend the
deadline no longer matches the line the person's switching on left in the trail, so it does not count as active,
and the next look at it (``settle``) writes «invalidado» with why.
"""

from __future__ import annotations

import json
import math
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

KEY = "pleno"
TRAIL = "pleno.jsonl"
#: the longest it may be on in one go: a constant of the code, on purpose not a key of the profile
MAX_HOURS = 24
DEFAULT_HOURS = 8
MAX_S = MAX_HOURS * 3600
#: who the trail, the tickets' history and the decisions say acted, when the Maestro did it with this power
BY = "maestro (poder pleno)"
#: records that grant it (the person's), and those that end it
GRANTS = ("encendido", "alargado", "objetivo")
ENDS = ("apagado", "caducado", "invalidado")

#: the clock every check reads; tests replace it instead of sleeping
clock = time.time


class TrailError(Exception):
    """The trail could not be written: what was about to be done with full power is not done."""


class PlenoError(ValueError):
    """What may not be done (turning it on for longer than MAX_HOURS, or by someone other than the person)."""


@dataclass
class Grant:
    id: str
    by: str
    start: float
    until: float
    objective: str = ""

    def as_state(self) -> dict:
        return {"id": self.id, "by": self.by, "start": self.start, "until": self.until, "objective": self.objective}

    def remaining_s(self, now: float | None = None) -> float:
        return max(0.0, self.until - (clock() if now is None else now))


def _now(now: float | None) -> float:
    return clock() if now is None else float(now)


def _stamp(ts: object, fmt: str) -> str:
    """``ts`` as local time; "?" for what is not a finite time (a trail or a state edited by hand)."""
    try:
        value = float(ts or 0)
        return time.strftime(fmt, time.localtime(value)) if math.isfinite(value) else "?"
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


def when(ts: float | None) -> str:
    return _stamp(ts, "%Y-%m-%d %H:%M")


# -- the trail -----------------------------------------------------------------------------------------------

def trail_file(state_dir: Path) -> Path:
    return Path(state_dir) / TRAIL


def _cut_short(path: Path) -> bool:
    """Whether the trail does not end with a line break."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                return False
            fh.seek(-1, os.SEEK_END)
            return fh.read(1) != b"\n"
    except FileNotFoundError:
        return False


def write(state_dir: Path, kind: str, now: float | None = None, **fields: object) -> dict:
    """Append one line to the trail, flushed to disk. Raises ``TrailError`` when it cannot."""
    record = {"ts": round(_now(now), 3), "kind": kind, **{k: v for k, v in fields.items() if v not in (None, "", [])}}
    try:
        path = trail_file(state_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False) + "\n"
        if _cut_short(path):
            line = "\n" + line          # a line left half-written (a full disk) must not swallow this one
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
    except (OSError, TypeError, ValueError) as exc:
        raise TrailError(f"no se pudo escribir el rastro del poder pleno ({exc}): no se hace") from exc
    return record


def records(state_dir: Path) -> list[dict]:
    try:
        # a line cut inside a character of several bytes (a full disk) spoils that line, never the whole trail
        text = trail_file(state_dir).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def _grant_record(items: list[dict], grant_id: str) -> dict | None:
    """The last line that granted ``grant_id``, if nothing ended it after."""
    found = None
    for item in items:
        if item.get("id") != grant_id:
            continue
        if item.get("kind") in GRANTS:
            found = item
        elif item.get("kind") in ENDS:
            found = None
    return found


# -- the state -----------------------------------------------------------------------------------------------

def _session(state_dir: Path) -> dict:
    try:
        data = json.loads((Path(state_dir) / "session.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_session(state_dir: Path, **changes: object) -> None:
    from .mailbox import atomic_write_text

    data = _session(state_dir)
    data.update(changes)
    atomic_write_text(Path(state_dir) / "session.json", json.dumps(data, indent=2, ensure_ascii=False))


def _parse(state: object) -> Grant | None:
    if not isinstance(state, dict):
        return None
    try:
        grant = Grant(id=str(state["id"]), by=str(state["by"]), start=float(state["start"]),
                      until=float(state["until"]), objective=str(state.get("objective") or ""))
    except (KeyError, TypeError, ValueError, OverflowError):        # OverflowError: a whole number of 400 digits
        return None
    # NaN passes every comparison below (all false) and inf would never expire: neither is a time
    return grant if math.isfinite(grant.start) and math.isfinite(grant.until) else None


def _same_time(written: object, held: float) -> bool:
    """Whether the trail's time is the state's: never for one that is not a finite number."""
    try:
        value = float(written)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(value) and abs(value - held) <= 0.01


EXPIRED = "pasó su plazo"


def problem(state_dir: Path, now: float | None = None) -> tuple[Grant | None, str]:
    """The state saved and why it does not count as active ("" when it does). ``(None, "")`` when there is none."""
    raw = _session(state_dir).get(KEY)
    if not raw:
        return None, ""
    grant = _parse(raw)
    if grant is None:
        return None, "el estado guardado está mal formado"
    now = _now(now)
    if grant.by != "humano":
        return grant, f"lo encendió «{grant.by}», no la persona"
    if grant.start > now + 1:
        return grant, "su inicio es futuro"
    if grant.until - grant.start > MAX_S + 1:
        return grant, f"su plazo pasa de {MAX_HOURS} horas desde su inicio"
    if now >= grant.until:
        return grant, EXPIRED
    granted = _grant_record(records(state_dir), grant.id)
    if granted is None:
        return grant, "el rastro no tiene el encendido de la persona que lo respalde"
    if (granted.get("by") != "humano" or not _same_time(granted.get("start"), grant.start)
            or not _same_time(granted.get("until"), grant.until)
            or str(granted.get("objective") or "") != grant.objective):
        return grant, "session.json no cuadra con lo que la persona encendió según el rastro"
    return grant, ""


def active_in(state_dir: Path, now: float | None = None) -> Grant | None:
    """The full power in force in this state folder, or None. The one check every use goes through."""
    grant, why = problem(state_dir, now)
    return grant if grant is not None and not why else None


def active_of(profile, now: float | None = None) -> Grant | None:
    """The same, from a process that has the profile."""
    return active_in(profile.state_dir, now)


def power(profile, caller: str, now: float | None = None) -> Grant | None:
    """The grant when this caller is the Maestro and full power is on; None otherwise (the person never needs it,
    and an agent of a ticket never gets it)."""
    from . import caller as callers

    if caller != callers.MAESTRO:
        return None
    return active_of(profile, now)


# -- switching it on and off -----------------------------------------------------------------------------------

def check_hours(hours: float | None) -> float:
    value = DEFAULT_HOURS if hours is None else float(hours)
    if value != value or value <= 0:
        raise PlenoError("las horas del poder pleno son un número mayor que cero")
    if value > MAX_HOURS:
        raise PlenoError(f"el poder pleno dura como mucho {MAX_HOURS} horas (pediste {value:g}). Es un tope de orq, no "
                         f"del perfil: para más, vuelve a encenderlo cuando acabe.")
    return value


def turn_on(state_dir: Path, *, by: str, hours: float | None = None, objective: str | None = None,
            now: float | None = None, device: dict | None = None, goal_required: bool = False,
            no_shorter: bool = False) -> tuple[Grant, str]:
    """Switch it on, extend it (``hours`` from now) or change its goal. Only the person (``by == "humano"``).
    Returns the grant and what was done ("encendido", "alargado", "objetivo"). Writes the trail before the state.

    ``device``: ``{"id", "name"}`` of the phone that gave the order, kept on the trail. ``goal_required``: switching it
    on needs a goal, decided here and not before (the deadline may pass in between). ``no_shorter``: extending
    never brings its end closer (extending counts from now, as in the terminal; ending sooner is switching it off)."""
    from .pendientes import clean

    if by != "humano":
        raise PlenoError("encender el poder pleno, alargarlo o cambiar su objetivo es solo de la persona")
    now = _now(now)
    settle(state_dir, now)
    current = active_in(state_dir, now)
    goal = clean(objective or "")[:1000]
    if current is None and goal_required and not goal:
        raise PlenoError("Escribe el objetivo: es lo que el Maestro tiene que conseguir con el poder pleno.")
    if current is not None and hours is not None and no_shorter:
        length = check_hours(hours)
        if now + length * 3600 < current.until - 60:
            need = min(MAX_HOURS, int(-(-(current.until - now) // 3600)))
            raise PlenoError(f"Eso lo acortaría: le quedan {_left_text(current.until - now)} y alargar cuenta desde ahora, "
                             f"así que pide al menos {need} h. Apágalo si quieres que acabe antes.")
    if current is None:
        length = check_hours(hours)
        grant = Grant(id=f"P-{time.strftime('%Y%m%d-%H%M', time.localtime(now))}-{uuid.uuid4().hex[:4]}", by=by,
                      start=round(now, 3), until=round(now + length * 3600, 3), objective=goal)
        kind = "encendido"
    elif hours is not None:
        length = check_hours(hours)
        grant = Grant(id=current.id, by=by, start=round(now, 3), until=round(now + length * 3600, 3),
                      objective=goal if objective is not None else current.objective)
        kind = "alargado"
    else:
        grant = Grant(id=current.id, by=by, start=current.start, until=current.until,
                      objective=goal if objective is not None else current.objective)
        kind = "objetivo"
    extra = {"device": {"id": str(device.get("id") or ""), "name": str(device.get("name") or "")[:80]}} if device else {}
    write(state_dir, kind, now, **grant.as_state(), hours=round((grant.until - grant.start) / 3600, 3), **extra)
    _save_session(state_dir, **{KEY: grant.as_state()})
    return grant, kind


def _left_text(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    return f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"


def device_text(item: dict) -> str:
    """« desde el teléfono «Móvil»» for a line of the trail written on a phone's order; "" from the terminal."""
    found = item.get("device")
    if not isinstance(found, dict):
        return ""
    return f" desde el teléfono «{found.get('name') or found.get('id') or '?'}»"


def announce_grant(profile, grant: Grant, kind: str, device: dict) -> None:
    """A phone switched it on or extended it: the person hears it by [notify] (event «pleno», always told), so that
    a phone she did not have in her hand does not do it unseen."""
    from . import notify

    name = str(device.get("name") or device.get("id") or "un teléfono")
    done = "encendido" if kind == "encendido" else "alargado"
    title = f"poder pleno {done} desde «{name}»"
    text = (f"Hasta el {when(grant.until)}." + (f" Objetivo: {grant.objective}" if grant.objective else "")
            + " Si no fuiste tú: orq piloto pleno off, y revoca ese teléfono.")
    try:
        notify.send(profile, "pleno", title, text[:3500])
    except Exception:
        pass


def turn_off(state_dir: Path, *, by: str, why: str = "", now: float | None = None) -> dict | None:
    """Switch it off. Anybody who may (the person, or the Maestro when it deems the goal met) and never fails:
    taking a power away does not wait for the trail. Returns the line written (or what it would have said), or
    None when it was not on."""
    now = _now(now)
    ended = settle(state_dir, now)
    if ended is not None:
        return ended
    grant = active_in(state_dir, now)
    if grant is None:
        return None
    fields = {"id": grant.id, "by": by, "motivo": " ".join((why or "").split())[:500]}
    try:
        record = write(state_dir, "apagado", now, **fields)
    except TrailError as exc:
        record = {"ts": now, "kind": "apagado", **fields, "sin_rastro": str(exc)}
    _save_session(state_dir, **{KEY: None})
    return record


def settle(state_dir: Path, now: float | None = None) -> dict | None:
    """A state that no longer counts (past its deadline, or not matching the trail) is cleared and its end written
    once. Returns that line, for whoever tells the person and the Maestro; None when there was nothing to settle."""
    grant, why = problem(state_dir, now)
    raw = _session(state_dir).get(KEY)
    if not raw or not why:
        return None
    grant_id = grant.id if grant is not None else str((raw or {}).get("id") if isinstance(raw, dict) else "?")
    items = records(state_dir)
    ended_before = any(i.get("id") == grant_id and i.get("kind") in ENDS for i in items) and \
        _grant_record(items, grant_id) is None
    kind = "caducado" if why == EXPIRED else "invalidado"
    record: dict | None = None
    if not ended_before:
        fields = {"id": grant_id, "motivo": why}
        try:
            record = write(state_dir, kind, grant.until if (grant is not None and why == EXPIRED) else now, **fields)
        except TrailError as exc:
            record = {"ts": _now(now), "kind": kind, **fields, "sin_rastro": str(exc)}
    _save_session(state_dir, **{KEY: None})
    return record


# -- what is done with it --------------------------------------------------------------------------------------

def record(state_dir: Path, grant: Grant, action: str, what: str, *, motivo: str = "", skipped: list[str] | None = None,
           refused: str = "", lasting: str = "", ticket: str = "", decision: str = "", now: float | None = None,
           **extra: object) -> dict:
    """One thing the Maestro did with the power. Raises ``TrailError`` when the line cannot be written: the caller
    must not do it then. ``skipped``: the conditions it went past; ``refused``: why ``maestro_permits.refusal``
    would have refused; ``lasting``: what stays in force after the power ends (a «Permitir siempre» rule, a
    sensitive key of the profile)."""
    return write(state_dir, "accion", now, id=grant.id, by=BY, action=action, what=what,
                 motivo=" ".join((motivo or "").split())[:1000], skipped=list(skipped or []), refused=refused,
                 lasting=lasting, ticket=ticket, decision=decision, **extra)


#: what was asked for with a power that was over when orq came to do it (an integration, its push): not done
NOT_DONE = "sin_hacer"


def still_on(state_dir: Path, grant_id: str | None, now: float | None = None) -> bool:
    """Whether the very full power ``grant_id`` is still the one in force (not another switched on after it)."""
    grant = active_in(state_dir, now)
    return bool(grant_id) and grant is not None and grant.id == grant_id


def not_done(state_dir: Path, grant_id: str, what: str, *, ticket: str = "", now: float | None = None) -> dict:
    """Write that something asked for with ``grant_id`` was not done because that power is over. Never raises: not
    doing it does not wait for the trail."""
    fields = {"id": grant_id, "by": "orq", "what": what[:300], "ticket": ticket,
              "motivo": "el poder pleno con el que se pidió ya no está activo"}
    try:
        return write(state_dir, NOT_DONE, now, **fields)
    except TrailError as exc:
        return {"ts": _now(now), "kind": NOT_DONE, **fields, "sin_rastro": str(exc)}


# -- what the Maestro is told ----------------------------------------------------------------------------------

def maestro_text(grant: Grant) -> str:
    goal = grant.objective or "(sin objetivo escrito: pregúntale a la persona cuál es al empezar, o sigue con lo que ya te pidió)"
    return (f"## Poder pleno activo hasta el {when(grant.until)}\n"
            f"La persona te ha dado el poder pleno (decisión escrita, con plazo): hasta esa hora puedes hacer con orq todo lo "
            f"que puede ella, menos encender este modo, alargarlo o cambiar su objetivo.\n"
            f"Objetivo: {goal}\n"
            "- Trabaja hasta cumplirlo sin esperar a la persona: integra (`orq ticket integrate`, con `--publicar` para el "
            "push), publica lo que ya está en la rama (`orq publicar --motivo \"…\"`), aprueba, cierra, cancela, borra carpetas de trabajo, contesta permisos de los agentes (`orq permiso "
            "answer`, también `siempre`), cambia claves sensibles del perfil y aplica sus decisiones pendientes.\n"
            "- No preguntes lo que puedes decidir. `orq decision ask` con `--recommended` queda contestada con ella sin "
            "avisar a la persona; una pendiente la contestas con `orq decision answer <id> <opción> --motivo \"…\"`.\n"
            "- Poder saltarte una revisión no es saltártela por costumbre: lo normal sigue siendo pasar las compuertas y un "
            "revisor de otro laboratorio. Cada condición que te saltes (integrar sin aprobación, con hallazgos, con "
            "--accept-changes, en lo reservado o con menos revisores; permitir lo que orq te rechazaría) exige "
            "`--motivo \"<por qué>\"`, y todo queda en el rastro que la persona lee (`orq piloto pleno resumen`).\n"
            "- Lo que tampoco puede la persona sigue sin poderse: orq no fuerza un push ni integra con las compuertas en "
            "rojo.\n"
            "- Cuando des el objetivo por cumplido, apágalo con `orq piloto pleno off --motivo \"…\"` y resume lo que "
            "decidiste: qué integraste y publicaste, qué contestaste, qué permisos y reglas diste y qué queda vigente.\n")


def ended_text(record: dict) -> str:
    kind = record.get("kind")
    if kind == "caducado":
        head = "El poder pleno caducó"
    elif kind == "invalidado":
        head = f"El poder pleno dejó de valer: {record.get('motivo')}"
    else:
        head = f"El poder pleno se apagó ({record.get('by') or '?'})"
    return head + ". Desde ahora vuelves a trabajar como antes: lo que es de la persona, se lo dejas a ella."


# -- what the person reads ------------------------------------------------------------------------------------

def view(state_dir: Path, now: float | None = None) -> dict:
    """What a screen shows (rc/bridge.py, the TUI): ``{"active", "until", "until_text", "objective", "by",
    "start", "remaining_s", "id"}``; ``{"active": False}`` when it is off."""
    grant = active_in(state_dir, now)
    if grant is None:
        return {"active": False}
    return {"active": True, "id": grant.id, "by": grant.by, "start": grant.start, "until": grant.until,
            "until_text": when(grant.until), "objective": grant.objective, "remaining_s": round(grant.remaining_s(now))}


def set_pleno(hub, on: bool, *, by: str = "humano", hours: float | None = None, objective: str | None = None,
              device: dict | None = None, goal_required: bool = False, no_shorter: bool = False) -> dict:
    """Switch it on or off from a hub (the phone, the TUI), as ``autopilot.set_autopilot``. Returns ``view``, plus
    ``done`` (what ``turn_on`` did) when switching on and ``sin_rastro`` when switching off could not write its line.
    Switching it on is the person's: whoever calls this on behalf of a device must be one the person paired, and
    names it (``device``): it goes on the trail and the person is told."""
    from . import eventos

    extra: dict = {}
    if on:
        grant, kind = turn_on(hub.state_dir, by=by, hours=hours, objective=objective, device=device,
                              goal_required=goal_required, no_shorter=no_shorter)
        extra["done"] = kind
        try:
            eventos.post(hub.state_dir, "[poder pleno] " + maestro_text(grant), "orq")
        except OSError:
            pass                        # its instructions say it too (core/maestro.py build_instructions)
        if device and kind in ("encendido", "alargado"):
            announce_grant(hub.profile, grant, kind, device)
    else:
        ended = turn_off(hub.state_dir, by=by)
        if ended is not None:
            if ended.get("sin_rastro"):
                extra["sin_rastro"] = str(ended["sin_rastro"])
            announce_end(hub.profile, ended, wait=False)
    return {**view(hub.state_dir), **extra}


def status_line(state_dir: Path, now: float | None = None) -> str:
    grant = active_in(state_dir, now)
    if grant is None:
        return "Poder pleno: apagado."
    return (f"Poder pleno: ACTIVO hasta el {when(grant.until)} (encendido por {grant.by})"
            + (f". Objetivo: {grant.objective}" if grant.objective else ". Sin objetivo escrito") + ".")


def _action_line(item: dict) -> str:
    parts = [f"  {_stamp(item.get('ts'), '%m-%d %H:%M')} {item.get('action')}: "
             f"{item.get('what')}"]
    if item.get("skipped"):
        parts.append(f"saltó: {'; '.join(item['skipped'])}")
    if item.get("refused"):
        parts.append(f"orq lo habría rechazado: {item['refused']}")
    if item.get("motivo"):
        parts.append(f"motivo: {item['motivo']}")
    return " · ".join(parts)


def summary(state_dir: Path, grant_id: str | None = None, now: float | None = None) -> str:
    """``orq piloto pleno resumen``: what was done with the last full power (or ``grant_id``), also after it ended,
    with what stays in force after it on its own."""
    items = records(state_dir)
    ids = [i.get("id") for i in items if i.get("kind") == "encendido"]
    if not ids:
        return "El poder pleno no se ha encendido nunca en este proyecto.\n"
    wanted = grant_id or ids[-1]
    mine = [i for i in items if i.get("id") == wanted]
    if not mine:
        return f"No hay ningún poder pleno {wanted} en el rastro.\n"
    lines = []
    for item in mine:
        kind = item.get("kind")
        if kind == "encendido":
            lines.append(f"Poder pleno {wanted}: encendido por {item.get('by')}{device_text(item)} el {when(item.get('start'))} "
                         f"hasta el {when(item.get('until'))}." + (f" Objetivo: {item.get('objective')}" if item.get("objective") else ""))
        elif kind == "alargado":
            lines.append(f"  {when(item.get('ts'))} alargado por {item.get('by')}{device_text(item)} hasta el {when(item.get('until'))}")
        elif kind == "objetivo":
            lines.append(f"  {when(item.get('ts'))} objetivo cambiado por {item.get('by')}: {item.get('objective')}")
    grant = active_in(state_dir, now)
    end = next((i for i in mine if i.get("kind") in ENDS), None)
    if grant is not None and grant.id == wanted:
        lines.append(f"Estado: activo hasta el {when(grant.until)}.")
    elif end is not None:
        what = {"apagado": f"apagado por {end.get('by')}", "caducado": "caducó",
                "invalidado": f"dejó de valer ({end.get('motivo')})"}[end["kind"]]
        lines.append(f"Estado: {what} el {when(end.get('ts'))}"
                     + (f". Motivo: {end.get('motivo')}" if end["kind"] == "apagado" and end.get("motivo") else "") + ".")
    else:
        lines.append("Estado: apagado (su fin se escribirá en cuanto orq vuelva a mirarlo).")
    actions = [i for i in mine if i.get("kind") == "accion"]
    lines.append(f"\nLo que hizo el Maestro con él ({len(actions)}):")
    lines += [_action_line(i) for i in actions] or ["  (nada)"]
    undone = [i for i in mine if i.get("kind") == NOT_DONE]
    if undone:
        lines.append(f"\nPedido con él que no se hizo porque ya no estaba activo ({len(undone)}):")
        lines += [f"  {_stamp(i.get('ts'), '%m-%d %H:%M')} {i.get('what')}" for i in undone]
    lasting = [i for i in actions if i.get("lasting")]
    lines.append("\nSigue vigente después de apagarse (reglas «Permitir siempre» y claves sensibles del perfil):")
    lines += [f"  - {i['lasting']}" + (f" ({i['decision']})" if i.get("decision") else "")
              + (f" · motivo: {i['motivo']}" if i.get("motivo") else "") for i in lasting] or ["  (nada)"]
    earlier = [g for g in ids if g != wanted]
    if earlier and grant_id is None:
        lines.append(f"\nAnteriores: {', '.join(dict.fromkeys(earlier))} (orq piloto pleno resumen --id <id>).")
    return "\n".join(lines) + "\n"


def notice_for_person(state_dir: Path, ended: dict) -> tuple[str, str]:
    """Title and text of the notice the person gets when it ends: the summary, short."""
    text = summary(state_dir, str(ended.get("id") or "") or None)
    title = {"caducado": "el poder pleno caducó", "invalidado": "el poder pleno dejó de valer"}.get(
        str(ended.get("kind")), "el poder pleno se apagó")
    return title, text[:3500]


def announce_end(profile, ended: dict, *, tell_maestro: bool = True, wait: bool = True) -> None:
    """The person hears by [notify] (event «pleno»), with the summary; the Maestro, by its inbox (core/eventos.py)."""
    from . import eventos, notify

    title, text = notice_for_person(profile.state_dir, ended)
    try:
        notify.send(profile, "pleno", title, text, wait=wait)
    except Exception:
        pass
    if tell_maestro:
        try:
            eventos.post(profile.state_dir, ended_text(ended), "orq")
        except OSError:
            pass
