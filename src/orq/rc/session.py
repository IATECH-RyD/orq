"""`orq rc`: the whole session without the terminal interface, and the wiring both ways of running share.

``Remote`` joins a bridge to its channel for whoever runs the session. ``Session`` is that "whoever"
when there is no interface: the Maestro, the scheduler and the queue, driven only from the phone.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path

from ..config import MaestroSpec, Profile, RcSpec
from ..core import catalog, events as E, models as M
from ..core.events import Ev
from ..core.hub import Hub, LaunchRefused
from ..core.labs import badge
from ..core.maestro import MaestroSession
from ..core.mailbox import MailboxError, atomic_write_text
from ..core.scheduler import Scheduler
from . import VERSION, wake
from .bridge import Bridge, Host
from .devices import Book
from .link import Channel, Link
from .seal import House, HouseUnreadable

#: ticket states the Maestro is told about when a ticket it created reaches them
SETTLED = (M.AWAITING_HUMAN, M.ESCALATED, M.FAILED, M.DONE, M.PAUSED_QUOTA)

#: after the house key could not be read, how long until it is asked for again
KEY_RETRY_S = 2.0


def session_id(pc: str, root: Path) -> str:
    """Stable for a computer and a project: reopening replaces the session instead of adding one."""
    return f"{pc}-{hashlib.sha1(str(root.resolve()).lower().encode('utf-8')).hexdigest()[:8]}"


def session_title(profile) -> str:
    """The name the person gave this session (``session.rename`` from the phone); empty: the project's."""
    try:
        return str(profile.load_session().get("title") or "").strip()[:60]
    except Exception:
        return ""


class Remote:
    """A bridge and its channel to the relay, for one running session."""

    def __init__(self, host: Host, spec: RcSpec) -> None:
        self.host = host
        self.spec = spec
        self.link = Link(spec.url, spec.token)
        book = Book.load()
        self.pc = book.pc
        self.sid = session_id(book.pc, host.hub.profile.root)
        self.channel: Channel | None = None
        self.bridge = Bridge(host, self.sid, send=self._send, put_file=self._put_file, redeclare=self._redeclare)
        self._told = ""
        #: the house key and this start's own key; both change when a phone is revoked
        # stamped before it is read: a save that lands in between is read again, not missed
        self._house_stamp = House.stamp()
        self._house = House.load()
        self._boot = self._house.boot()
        #: why the key could not be read the last time (empty: it could), and what of that was already said
        self._key_trouble = self._trouble_told = ""
        self._key_retry_at = 0.0
        #: when the device list has to be told again because the key could not be read for it (0: not owed)
        self._declare_at = 0.0
        #: something may have been left unsent: once the key is read, the phones are sent a whole picture
        self._picture_owed = False

    # -- what the bridge is given ------------------------------------------

    def _keys(self) -> bool:
        """Follow the house key on disk: ``orq rc revoke`` changes it from another process, and from that
        moment nothing may be closed with the old one. False while the file changed and cannot be read: the
        change may be that revocation, so nothing is sent. The key in hand is only kept so as not to make one
        up, and the file is asked for again a moment later."""
        stamp = House.stamp()
        if stamp == self._house_stamp:
            return True
        if time.monotonic() < self._key_retry_at:
            return False
        try:
            house = House.load()
        except HouseUnreadable as exc:
            # no hub.note here: this may run off the loop, and a note is itself sent to the phones
            self._key_trouble = str(exc)
            self._key_retry_at = time.monotonic() + KEY_RETRY_S
            self._picture_owed = True
            return False
        if house.kid != self._house.kid:
            self._house, self._boot = house, house.boot()
        # last: another thread that sees this stamp must already find the key that goes with it
        self._house_stamp, self._key_trouble = stamp, ""
        return True

    def _send(self, to: str, message: dict) -> None:
        if self.channel is not None and self._keys():
            self.channel.send(to, self._boot.envelope(self.sid, message))

    def _put_file(self, key: str, path: Path) -> str:
        """Upload a file sealed with the house key. Returns the name the relay knows it by, which changes
        with the key: what was sealed for a revoked phone is never served again."""
        if not self._keys():
            raise HouseUnreadable("la clave de la casa cambió y no se puede leer: no se manda nada hasta leerla")
        house = self._house
        # keyed with the house's key: the relay, which sees the size and about when, cannot try names against it
        sealed_key = house.file_name(key)
        if not self.link.has_file(self.sid, sealed_key):
            self.link.put_file(self.sid, sealed_key, path, house)
        return sealed_key

    def _redeclare(self) -> dict:
        if self.channel is None:
            return {}
        try:
            return self.channel.redeclare()
        except HouseUnreadable as exc:
            # the bridge drops a failed declaration until the next reconnection: tick asks for it again
            self._key_trouble = str(exc)
            self._declare_at = time.monotonic() + KEY_RETRY_S
            raise

    def _announce(self) -> tuple[dict, dict]:
        from .projects import is_home

        book, house = Book.load(), House.load()
        self._key_trouble = ""              # read again: the next failure is said again
        devices = {"v": VERSION, **book.declared(house)}
        card = {"name": self.spec.name, "project": self.host.hub.profile.name}
        title = session_title(self.host.hub.profile)
        if title:
            card["title"] = title           # the name the person gave this session from the phone
        if is_home(self.host.hub.profile.root):
            card["home"] = True             # the session orq rc home keeps open, to open the others from
        opening = {"v": VERSION, "pc": book.pc, "sid": self.sid, "kid": house.kid,
                   "card": house.card(self.sid, card),
                   # how the relay may switch this computer on (orq rc wake on); null: it may not
                   "wake": wake.load()}
        return devices, opening

    # -- life ----------------------------------------------------------------

    def start(self) -> None:
        self.channel = Channel(self.link, self.sid, announce=self._announce, on_line=self.bridge.on_line,
                               on_state=self._on_state, loop=asyncio.get_running_loop())
        self.channel.start()

    def _on_state(self, online: bool, why: str) -> None:
        self.bridge.on_state(online, why)
        text = "conectado al relé" if online else f"sin relé: {why or 'conexión perdida'}"
        if text != self._told:
            self._told = text
            self.host.hub.note(f"Control remoto: {text}." + ("" if online else " orq sigue trabajando y reconecta solo."))

    def tick(self) -> None:
        if self._key_trouble != self._trouble_told:
            self._trouble_told = self._key_trouble
            if self._trouble_told:
                held = " Hasta leerla no se manda nada a los teléfonos." if self._picture_owed else ""
                self.host.hub.note(f"Control remoto: {self._trouble_told}. orq lo vuelve a intentar.{held}")
        # asked from here too: with nothing to send, nobody else would read the key again
        if self._picture_owed and self._keys():
            self._picture_owed = False
            self.bridge.send_snapshot("*")
        if self._declare_at and time.monotonic() >= self._declare_at:
            self._declare_at = 0.0
            self.bridge._spawn(self.bridge._redeclare())
        self.bridge.tick()

    def status(self) -> str:
        if self.channel is None:
            return "sin iniciar"
        if self.channel.online:
            watching = len(self.bridge.watchers)
            return "conectado" + (f" · {watching} mirando" if watching else "")
        return f"sin relé ({self.channel.last_error or 'conectando'})"

    async def stop(self) -> None:
        self.bridge.close()
        channel, self.channel = self.channel, None
        if channel is not None:
            await asyncio.to_thread(channel.stop)


class Session:
    """orq without its interface: what ``orq rc`` runs."""

    def __init__(self, profile: Profile, spec: RcSpec, maestro: MaestroSpec | None, *, fresh: bool = False,
                 conversation: str | None = None, hub: Hub | None = None) -> None:
        self.profile = profile
        self.hub = hub or Hub(profile)
        self.scheduler = Scheduler(self.hub)
        self.scheduler.watch.maestro = lambda: self._session
        from ..core.maestro_permits import attach
        attach(self.hub, lambda: self._session)
        self._session: MaestroSession | None = None
        self._states: dict[str, str] = {}
        self._jobs: set[asyncio.Task] = set()
        self._stopping = asyncio.Event()
        self._gpu_reading = False
        self.remote = Remote(self, spec)
        if maestro is not None:
            self._open(maestro, fresh=fresh, conversation=conversation)

    # -- Host ----------------------------------------------------------------

    @property
    def maestro(self) -> MaestroSession | None:
        return self._session

    async def say(self, text: str) -> None:
        if self._session is None:
            return
        try:
            await self._session.send(text)
        except LaunchRefused as exc:
            self.hub.note(f"El Maestro no arrancó: {exc}")
            raise

    async def switch(self, spec: MaestroSpec) -> str:
        session = self._session
        if session is None:
            self._open(spec)
            return f"Maestro: {spec.label()}"
        if spec.label() == session.spec.label():
            return f"El Maestro ya es {spec.label()}"
        try:
            how = await session.switch(spec)
        except Exception as exc:        # the change must never leave the session without a Maestro
            how = f"El cambio a {spec.label()} no se completó ({exc}); se hará con tu próximo mensaje"
        text = how[:1].upper() + how[1:].rstrip(".") + "."
        self.hub.emit(Ev(E.STATUS, text, {"orq": True, "maestro_label": spec.label(), "resumed": True}, agent_id="orq"))
        return text

    def open_conversation(self, conversation: str | None) -> None:
        session = self._session
        if session is None:
            return
        spec = session.spec
        if conversation:
            # a conversation comes back with the Maestro that held it
            try:
                holder = self.hub.conversations.get(conversation).current
                if holder is not None:
                    spec = MaestroSpec(engine=holder.engine, model=holder.model, effort=holder.effort)
            except (MailboxError, ValueError):
                pass
        self._open(spec, fresh=conversation is None, conversation=conversation)

    def _open(self, spec: MaestroSpec, *, fresh: bool = False, conversation: str | None = None) -> None:
        old = self._session
        session = MaestroSession(self.hub, spec, resume=not fresh, conversation=conversation)
        if old is not None:
            old.detach()
            self._spawn(old.close())
        self._session = session
        session.remember()
        talk = session.conversation
        name = talk.id + (f" «{talk.title[:50]}»" if talk.title else "")
        tail = f"conversación nueva ({talk.id})" if not session.resumed else f"continúa la conversación {name}"
        # This line is also what tells an older orq where each conversation begins in the event log.
        self.hub.emit(Ev(E.STATUS, f"Maestro: {spec.label()} · {tail}.",
                         {"orq": True, "maestro_label": spec.label(), "resumed": session.resumed}, agent_id="orq"))

    def _spawn(self, coro) -> None:
        try:
            task = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            coro.close()
            return
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)

    # -- what the interface does on its clock, done here ------------------------

    def _watch_tickets(self) -> None:
        """Tell the Maestro when a ticket it created settles, as the interface does."""
        for ticket in self.hub.mailbox.list():
            before = self._states.get(ticket.id)
            self._states[ticket.id] = ticket.state
            if before is None or before == ticket.state or ticket.state not in SETTLED:
                continue
            self.hub.avisos.ticket_settled(ticket)

    def _write_fleet_file(self, now: float) -> None:
        """What ``orq status`` reads from another terminal (the Maestro uses it)."""
        stall = self.profile.limits.stall_minutes * 60
        agents = [{
            "number": v.number, "badge": badge(v.lab) if v.engine != "-" else " - ", "role": v.role,
            "model": v.model + (f" {v.effort}" if v.effort else ""), "ticket": v.ticket_id,
            "state": v.shown_state(now, stall), "activity": v.activity[:80],
        } for v in self.hub.fleet.ordered() if v.live or (v.ended and now - v.ended < 300) or v.conversation]
        try:
            atomic_write_text(self.hub.state_dir / "fleet.json", json.dumps({"ts": now, "agents": agents}, ensure_ascii=False))
        except OSError:
            pass

    async def _read_gpu(self) -> None:
        """Who took the graphics card while a local model works: read off the loop, it is slow."""
        self._gpu_reading = True
        try:
            await asyncio.to_thread(self.hub.gpu_watch)
        except Exception:
            pass
        finally:
            self._gpu_reading = False

    def _maybe_update_agy(self) -> None:
        """Once a day, ``agy update`` in the open: every agy orq starts has its own updater off (core/catalog).

        Not while an agy is working: the update replaces the executable it runs from."""
        if not catalog.agy_update_due() or any(r.spec.engine == "agy" for r in list(self.hub.runs.values())):
            return

        async def go() -> None:
            ok, newer, said = await catalog.update_agy()
            if not ok:
                self.hub.note(f"No se pudo actualizar agy: {said}")
            elif newer:
                self.hub.note(f"agy actualizado: {said}")

        self._spawn(go())

    # -- running -----------------------------------------------------------------

    def stop(self) -> None:
        self._stopping.set()

    async def run(self) -> int:
        self._states = {t.id: t.state for t in self.hub.mailbox.list()}
        interrupted = self.scheduler.reconcile()
        if interrupted:
            self.hub.note("Tickets interrumpidos al cerrar la sesión anterior: " + ", ".join(interrupted)
                          + ". Devuélvelos a la cola si hacen falta.")
        self.remote.start()
        last_quota = last_agy_update = 0.0
        ticks = 0
        try:
            while not self._stopping.is_set():
                now = time.time()
                try:
                    self.scheduler.tick()
                except Exception as exc:   # one bad ticket must not stop the queue
                    self.hub.note(f"Error al planificar: {exc}")
                ticks += 1
                if ticks % 2 == 0:
                    self._watch_tickets()
                    self._write_fleet_file(now)
                if ticks % 6 == 0 and not self._gpu_reading:
                    self._spawn(self._read_gpu())
                if ticks % 2 == 0:
                    if self._session is not None:
                        notice = self._session.context_notice()
                        if notice:
                            self.hub.note(notice)
                if now - last_quota > 180:
                    last_quota = now
                    self._spawn(self.hub.refresh_agy_quota())
                if now - last_agy_update > 3600:
                    last_agy_update = now
                    self._maybe_update_agy()
                self.remote.tick()
                try:
                    await asyncio.wait_for(self._stopping.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
        finally:
            await self._close()
        return 0

    async def _close(self) -> None:
        for task in list(self.scheduler.active.values()):
            task.cancel()
        for task in list(self._jobs):
            task.cancel()
        self.hub.avisos.close()
        try:
            await self.remote.stop()
        except Exception:
            pass
        if self._session is not None:
            try:
                await self._session.close()
            except Exception:
                pass
        try:
            await self.hub.stop_all()
        except Exception:
            pass
        try:
            (self.hub.state_dir / "fleet.json").unlink(missing_ok=True)
        except OSError:
            pass
