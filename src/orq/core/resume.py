"""Work that stopped for quota goes on by itself when the window resets, and the person is told both times.

The scheduler already puts a ticket cut for quota back in the queue once the board allows it. This watch
adds what was missing around that: the Maestro's own turn (nothing resumed it), one notice per account
when the work stops, with the hour it comes back, and one when it went on. It is called from the
scheduler's tick, so the interface, ``orq rc`` and ``orq work`` all get it.

Resuming the Maestro costs a turn that reads its whole conversation, so it has limits (``stays_down``): not a
turn that only a notice of orq's opened in a project with nothing open, and not more than ``MAX_RESUMES`` times
in a row cut again.
"""

from __future__ import annotations

import time
from typing import Callable

from . import events as E
from . import models as M
from .events import Ev
from .quota import POOL_LABEL, fmt_remaining, pool_for

RESUME_TEXT = ("[aviso de orq] El límite de uso que te cortó ya se restableció. Retoma lo que estabas haciendo cuando "
               "se cortó el turno; si quedó un mensaje de la persona sin responder, respóndelo. Si no había nada a "
               "medias, dilo en una línea.")
#: resumptions in a row that are cut again before orq leaves the Maestro to the person
MAX_RESUMES = 2


def something_open(hub) -> bool:
    """A ticket not done with, or a decision waiting for its answer."""
    try:
        return (any(t.state not in M.TERMINAL_STATES for t in hub.mailbox.this_tick())
                or bool(hub.decisions.pending()))
    except Exception:
        return True                     # not known: resumed, as ever


def stays_down(hub, session) -> str:
    """Why a Maestro whose turn was cut for quota is not resumed by itself; "" when it is. "idle": only orq had
    opened it (``session.cut_owed`` is False) and nothing is open. "capped": resumed ``MAX_RESUMES`` times in a row
    and cut every time."""
    if not (getattr(session, "cut_owed", True) or something_open(hub)):
        return "idle"
    if getattr(session, "resumes", 0) >= MAX_RESUMES:
        return "capped"
    return ""


def auto_resume(hub) -> bool:
    """The profile's ``[limits] resume_after_quota``, unless the person changed it for this project
    (from the phone, or with ``orq quota --resume``)."""
    chosen = hub.profile.load_session().get("resume_after_quota")
    return bool(chosen) if isinstance(chosen, bool) else hub.profile.limits.resume_after_quota


def set_auto_resume(hub, on: bool) -> None:
    hub.profile.save_session(resume_after_quota=bool(on))


def when(moment: float | None, now: float | None = None) -> str:
    """«a las 15:40 (en 2h10m)», with the day when it is not today."""
    if moment is None:
        return "no se sabe cuándo"
    now = now or time.time()
    there, here = time.localtime(moment), time.localtime(now)
    day = "" if (there.tm_year, there.tm_yday) == (here.tm_year, here.tm_yday) else time.strftime("el %d/%m ", there)
    return f"{day}a las {time.strftime('%H:%M', there)} (en {fmt_remaining(moment - now)})"


class QuotaWatch:
    def __init__(self, hub, first_agent: Callable) -> None:
        self.hub = hub
        self._first_agent = first_agent
        #: whoever holds the Maestro's conversation sets this; ``None`` where there is no Maestro
        self.maestro: Callable[[], object | None] = lambda: None
        #: account -> what stopped there and what the person was told
        self.down: dict[str, dict] = {}

    def _say(self, moment: str, title: str, text: str, pool: str, until: float | None = None) -> None:
        from . import notify

        self.hub.emit(Ev(E.STATUS, f"{title}. {text}", {"orq": True, "moment": moment, "title": title, "text": text,
                                                        "pool": pool, "until": until}, agent_id="orq"))
        notify.send(self.hub.profile, moment, title, text)

    def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        hub = self.hub
        auto = auto_resume(hub)
        waiting: dict[str, dict] = {}
        for ticket in hub.mailbox.this_tick():
            if ticket.state != M.PAUSED_QUOTA:
                continue
            req = self._first_agent(ticket)
            if req is None:
                continue
            item = waiting.setdefault(pool_for(req.engine, req.model), {"tickets": [], "maestro": False, "who": (req.engine, req.model)})
            item["tickets"].append(ticket.id)
        session = self.maestro()
        down = ""                       # why the Maestro, if cut, will not be resumed (``stays_down``)
        if session is not None and getattr(session, "quota_cut", False):
            stretch = session.stretch
            item = waiting.setdefault(pool_for(stretch.engine, stretch.model),
                                      {"tickets": [], "maestro": False, "who": (stretch.engine, stretch.model)})
            item["maestro"] = True
            down = stays_down(hub, session) if auto else ""
            if down == "capped" and not getattr(session, "told_capped", False):
                session.told_capped = True
                self._say("quota", "El Maestro ya no se reanuda solo",
                          f"La cuota volvió a cortar su turno tras {MAX_RESUMES} reanudaciones seguidas sin ninguno "
                          f"que terminara bien. Lo pendiente le llega cuando le escribas, o con el siguiente aviso que "
                          f"pida actuar.", pool_for(stretch.engine, stretch.model))

        for pool, item in waiting.items():
            engine, model = item["who"]
            known = self.down.get(pool)
            if known is None:
                until = hub.quota.blocked_until(engine, model, hub.profile.stop_for(engine), now)
                names = _names(item["tickets"], item["maestro"])
                tail = "Se reanuda solo." if auto else "La reanudación automática está apagada: tendrás que devolverlo a la cola."
                if item["maestro"] and down == "idle":
                    tail = ("No hay nada a medias, así que al Maestro no se le reanuda solo: lo pendiente le llega "
                            "cuando le escribas.")
                elif item["maestro"] and down:
                    tail = "Los tickets se reanudan solos; el Maestro no."
                # only the Maestro, and it was just said that orq leaves it: once is enough
                if not (down == "capped" and not item["tickets"]):
                    self._say("quota", f"Cuota de {POOL_LABEL.get(pool, pool)} agotada",
                              f"Vuelve {when(until, now)}. En pausa: {names}. {tail}", pool, until)
                known = self.down[pool] = {"tickets": set(), "maestro": False, "who": item["who"], "idle": False}
            known["tickets"].update(item["tickets"])
            known["maestro"] = known["maestro"] or item["maestro"]

        for pool in list(self.down):
            known = self.down[pool]
            engine, model = known["who"]
            if not hub.quota.can_dispatch(engine, model, hub.profile.stop_for(engine))[0]:
                continue
            still = waiting.get(pool)
            if still and still["maestro"] and auto and session is not None and not session.busy:
                session.quota_cut = False
                still["maestro"] = False
                if stays_down(hub, session):
                    known["maestro"] = False        # nothing was resumed: not said it was
                    self.hub.avisos.hold()
                else:
                    session.resumes = getattr(session, "resumes", 0) + 1
                    # at once, and not at all if the person speaks first: it must not ride on their words. Refused
                    # again (the card, another limit): the person sees why, and it is tried later (core/avisos.py)
                    self.hub.avisos.add(RESUME_TEXT, unless_person=True, resume=session.resumes,
                                        owed=getattr(session, "cut_owed", False))
            if still and (still["tickets"] or still["maestro"]):
                # the board allows it and something is still held: the person turned the automatic way off
                if not auto and not known["idle"]:
                    known["idle"] = True
                    self._say("quota", f"Cuota de {POOL_LABEL.get(pool, pool)} disponible",
                              f"Sigue en pausa: {_names(still['tickets'], still['maestro'])}. Devuélvelo a la cola "
                              f"cuando quieras.", pool)
                continue
            gone = {t.id for t in hub.mailbox.this_tick() if t.state == M.CANCELLED}
            back = sorted(known["tickets"] - gone)
            if back or known["maestro"]:
                self._say("resumed", f"Cuota de {POOL_LABEL.get(pool, pool)} disponible",
                          f"Se reanudó: {_names(back, known['maestro'])}.", pool)
            del self.down[pool]

def _names(tickets, maestro: bool) -> str:
    names = sorted(tickets)
    shown = names[:6] + ([f"y {len(names) - 6} más"] if len(names) > 6 else [])
    if maestro:
        shown.append("el Maestro")
    return ", ".join(shown) or "nada"
