"""Work that stopped for quota goes on by itself when the window resets, and the person is told both times.

The scheduler already puts a ticket cut for quota back in the queue once the board allows it. This watch
adds what was missing around that: the Maestro's own turn (nothing resumed it), one notice per account
when the work stops, with the hour it comes back, and one when it went on. It is called from the
scheduler's tick, so the interface, ``orq rc`` and ``orq work`` all get it.
"""

from __future__ import annotations

import asyncio
import time
from typing import Callable

from . import events as E
from . import models as M
from .events import Ev
from .quota import POOL_LABEL, fmt_remaining, pool_for

RESUME_TEXT = ("[aviso de orq] El límite de uso que te cortó ya se restableció. Retoma lo que estabas haciendo cuando "
               "se cortó el turno; si quedó un mensaje de la persona sin responder, respóndelo. Si no había nada a "
               "medias, dilo en una línea.")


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
        for ticket in hub.mailbox.list():
            if ticket.state != M.PAUSED_QUOTA:
                continue
            req = self._first_agent(ticket)
            if req is None:
                continue
            item = waiting.setdefault(pool_for(req.engine, req.model), {"tickets": [], "maestro": False, "who": (req.engine, req.model)})
            item["tickets"].append(ticket.id)
        session = self.maestro()
        if session is not None and getattr(session, "quota_cut", False):
            stretch = session.stretch
            item = waiting.setdefault(pool_for(stretch.engine, stretch.model),
                                      {"tickets": [], "maestro": False, "who": (stretch.engine, stretch.model)})
            item["maestro"] = True

        for pool, item in waiting.items():
            engine, model = item["who"]
            known = self.down.get(pool)
            if known is None:
                until = hub.quota.blocked_until(engine, model, hub.profile.stop_for(engine), now)
                names = _names(item["tickets"], item["maestro"])
                tail = "Se reanuda solo." if auto else "La reanudación automática está apagada: tendrás que devolverlo a la cola."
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
                self._wake(session)
            if still and (still["tickets"] or still["maestro"]):
                # the board allows it and something is still held: the person turned the automatic way off
                if not auto and not known["idle"]:
                    known["idle"] = True
                    self._say("quota", f"Cuota de {POOL_LABEL.get(pool, pool)} disponible",
                              f"Sigue en pausa: {_names(still['tickets'], still['maestro'])}. Devuélvelo a la cola "
                              f"cuando quieras.", pool)
                continue
            gone = {t.id for t in hub.mailbox.list() if t.state == M.CANCELLED}
            back = sorted(known["tickets"] - gone)
            if back or known["maestro"]:
                self._say("resumed", f"Cuota de {POOL_LABEL.get(pool, pool)} disponible",
                          f"Se reanudó: {_names(back, known['maestro'])}.", pool)
            del self.down[pool]

    def _wake(self, session) -> None:
        async def go() -> None:
            try:
                await session.send(RESUME_TEXT, internal="aviso")
            except Exception as exc:        # refused again (the card, another limit): the person sees why
                self.hub.note(f"El Maestro no se pudo reanudar: {exc}")

        try:
            task = asyncio.get_running_loop().create_task(go())
        except RuntimeError:
            return
        self._task = task       # keep it alive until it ends


def _names(tickets, maestro: bool) -> str:
    names = sorted(tickets)
    shown = names[:6] + ([f"y {len(names) - 6} más"] if len(names) > 6 else [])
    if maestro:
        shown.append("el Maestro")
    return ", ".join(shown) or "nada"
