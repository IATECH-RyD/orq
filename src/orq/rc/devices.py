"""Which phones may give orders to this computer, and how an order is checked.

The computer is the only source of truth: the relay is told which devices exist, and never holds the
key that signs orders. Pairing hands a phone a secret through a QR code; from it both sides derive the
credential the phone shows the relay (``A``), the key that signs its orders (``K``) and the key that
closes them (``E``, in ``seal.py``).

``orq rc pair`` and ``orq rc revoke`` write the device file, and a running session only to turn into
devices the pairings a phone completed. The session keeps the last order number of each device in a file
of its own.

A read that fails never writes over the file: a new book is only made where there is none. One that is
there but makes no sense is put aside, under another name, before starting a new one.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .. import paths
from ..core.mailbox import atomic_write_text
from . import seal
from .link import LinkError

#: how long a QR code is good for
PAIRING_TTL_S = 600
#: how long an expired code is still declared, so that a pairing completed just before it expired survives
PAIRING_GRACE_S = 900
#: an order whose clock is further than this from ours is not accepted, even if nobody saw it before
SKEW_MS = 10 * 60 * 1000
#: how many times the device file is read before giving up, waiting a little longer each time
READ_ATTEMPTS = 5


class Refused(Exception):
    """An order was not accepted; the message is what the phone shows."""


class BookError(LinkError, ValueError):
    """The device file is there and could not be read; nothing was written. It is both of these so that
    whoever starts the remote control (``LinkError``) and the command line (``ValueError``) show it as it is."""


#: what the person has not been told yet in a running session (the bridge takes it: ``take_notices``)
_notices: list[str] = []


def take_notices() -> list[str]:
    taken = _notices[:]
    del _notices[:len(taken)]
    return taken


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def derive(secret: bytes) -> tuple[str, bytes]:
    """``(A, K)`` from the pairing secret: what the phone shows the relay, and what signs its orders."""
    auth = b64u(hmac.new(secret, b"orq-rc-1 relay", hashlib.sha256).digest())
    key = hmac.new(secret, b"orq-rc-1 orders", hashlib.sha256).digest()
    return auth, key


def auth_hash(auth: str) -> str:
    """What the relay keeps of ``A``: enough to recognise it, not enough to show it."""
    return hashlib.sha256(auth.encode("ascii")).hexdigest()


def signature(key: bytes, sid: str, dev: str, n: int, body: str) -> str:
    message = f"orq-rc-2\n{sid}\n{dev}\n{n}\n{body}".encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


@dataclass
class Device:
    id: str
    name: str
    key: str                    # K, base64url
    auth: str                   # sha256 hex of A
    #: E, base64url: closes this phone's orders and wraps the house key for it. Empty in a phone paired
    #: before orders were sealed: it has to be paired again
    seal: str = ""
    paired_at: float = 0.0
    #: a pairing that no phone has completed yet stops being good at this time
    expires: float = 0.0

    @property
    def pending(self) -> bool:
        return self.expires > 0


@dataclass
class Book:
    """The device file: this computer's id and its phones."""

    pc: str = ""
    devices: list[Device] = field(default_factory=list)

    @staticmethod
    def path() -> Path:
        return paths.data_dir() / "rc" / "devices.json"

    @classmethod
    def load(cls) -> "Book":
        """The device file; a new one where there is none. ``BookError`` when it cannot be read: on Windows
        that happens while another process renames over it, so it is tried a few times first."""
        path = cls.path()
        for attempt in range(1, READ_ATTEMPTS + 1):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                book = cls(pc=str(raw.get("pc") or ""), devices=[Device(**d) for d in raw.get("devices") or []])
                break
            except FileNotFoundError:
                book = cls()
                break
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                if attempt < READ_ATTEMPTS:
                    time.sleep(0.03 * attempt)
                    continue
                if isinstance(exc, OSError):
                    raise BookError(f"No se pudo leer el libro de teléfonos ({path}): {exc}. No se ha tocado; "
                                    f"vuelve a intentarlo.") from exc
                cls._put_aside(path)
                book = cls()
        if not book.pc:
            book.pc = secrets.token_hex(6)
            try:
                book.save()
            except OSError as exc:
                raise BookError(f"No se pudo guardar el libro de teléfonos ({path}): {exc}.") from exc
        return book

    @staticmethod
    def _put_aside(path: Path) -> None:
        """Keep a file that makes no sense under a name of its own: the phones may still be got out of it."""
        name = f"{path.name}.roto-{time.strftime('%Y%m%d-%H%M%S')}"
        aside, again = path.with_name(name), 1
        while aside.exists():
            again += 1
            aside = path.with_name(f"{name}-{again}")
        try:
            path.rename(aside)
        except OSError as exc:
            raise BookError(f"El libro de teléfonos ({path}) está ilegible y no se pudo apartar: {exc}. "
                            f"No se ha tocado.") from exc
        said = (f"El libro de teléfonos estaba ilegible: queda apartado como {aside.name}, en {path.parent}, y se "
                f"empieza uno nuevo. Cierra orq rc, ábrelo otra vez y empareja los teléfonos (orq rc pair).")
        _notices.append(said)
        print(said, file=sys.stderr)

    def save(self) -> None:
        path = self.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps({"pc": self.pc, "devices": [asdict(d) for d in self.devices]},
                                           ensure_ascii=False, indent=1))

    # -- reading -----------------------------------------------------------

    def get(self, device_id: str) -> Device | None:
        return next((d for d in self.devices if d.id == device_id), None)

    def find(self, text: str) -> Device | None:
        """A device by its id, the start of it, or its name."""
        wanted = text.strip().lower()
        exact = [d for d in self.devices if d.id == wanted or d.name.lower() == wanted]
        if exact:
            return exact[0]
        starts = [d for d in self.devices if wanted and d.id.startswith(wanted)]
        return starts[0] if len(starts) == 1 else None

    def paired(self) -> list[Device]:
        return [d for d in self.devices if not d.pending and d.seal]

    def declared(self, house: seal.House | None = None, now: float | None = None) -> dict:
        """What the relay is told (``POST /pc/devices``): never a key it can use. Each phone's copy of the
        house key goes closed with that phone's own key."""
        now = now or time.time()
        house = house or seal.House.load()
        # a phone being revoked is still in a list read a moment ago: the key made against it is not for it
        told = [d for d in self.devices if d.seal and d.id not in house.out]

        def wrap(d: Device) -> str:
            return house.wrap(self.pc, d.id, unb64u(d.seal))

        return {
            "pc": self.pc, "kid": house.kid,
            "devices": [{"id": d.id, "auth": d.auth, "name": d.name, "wrap": wrap(d)}
                        for d in told if not d.pending],
            # still listed for a while after the code expired: a phone that paired at the last moment, while
            # nobody was asking the relay, must not be thrown out by the next declaration. The relay itself
            # refuses a hello on an expired pairing, so this opens nothing.
            "pairings": [{"id": d.id, "auth": d.auth, "expires": int(d.expires), "wrap": wrap(d)}
                         for d in told if d.pending and d.expires + PAIRING_GRACE_S > now],
        }

    # -- writing (orq rc pair / revoke only) ---------------------------------

    def new_pairing(self, name: str = "", ttl: float = PAIRING_TTL_S) -> tuple[Device, str]:
        """A pairing to show as a QR code: the device it will become, and what goes after ``#pair=``."""
        secret = secrets.token_bytes(32)
        auth, key = derive(secret)
        device = Device(id=secrets.token_hex(6), name=name or "teléfono", key=b64u(key), auth=auth_hash(auth),
                        seal=b64u(seal.device_key(secret)), expires=time.time() + ttl)
        self.devices = [d for d in self.devices if not (d.pending and d.expires + PAIRING_GRACE_S <= time.time())]
        self.devices.append(device)
        self.save()
        return device, f"{device.id}.{b64u(secret)}"

    def promote(self, paired: list[dict]) -> list[Device]:
        """The relay says these pairings were completed by a phone: they become devices."""
        done = []
        for item in paired or []:
            device = self.get(str(item.get("id") or ""))
            if device is None or not device.pending:
                continue
            if time.time() > device.expires + PAIRING_GRACE_S:
                continue                    # the relay's word is not enough for a code that is long dead
            device.expires = 0.0
            device.paired_at = float(item.get("at") or time.time())
            # the name comes through the relay: it ends up in the terminal and in the project's log, so only
            # what can be printed is kept
            shown = "".join(c for c in str(item.get("name") or "") if c.isprintable() and c not in "<>[]`\\").strip()
            if shown and device.name in ("", "teléfono"):
                device.name = shown[:40]
            done.append(device)
        if done:
            self.save()
        return done

    def drop(self, device: Device) -> None:
        """Throw away a pairing no phone completed. Nobody got the house key through it, so it stays."""
        self.devices = [d for d in self.devices if d.id != device.id]
        self.save()

    def revoke(self, device: Device) -> None:
        """Take a phone out, and change the house key: what it held opens nothing sent from now on. The
        phones that stay get the new key the next time they connect.

        The key goes first: a running session declares its phones again when the list changes, and with the
        old key still there it would leave the relay with one key and the session with another. The new key
        says whom it was made against, so a session that meets it before the new list does not hand it over."""
        seal.House.rotate(out=(device.id,))
        self.devices = [d for d in self.devices if d.id != device.id]
        try:
            self.save()
        except OSError as exc:
            raise BookError(f"La clave de la casa cambió, pero no se pudo quitar el teléfono del libro "
                            f"({self.path()}): {exc}. Sigue en la lista: repite orq rc revoke.") from exc


class Counters:
    """The last order number accepted from each device, for one session. Survives a restart, so that an
    order someone recorded cannot be played again after it."""

    def __init__(self, sid: str) -> None:
        self.path = paths.data_dir() / "rc" / f"n-{sid}.json"
        try:
            self.last: dict[str, int] = {str(k): int(v) for k, v in json.loads(self.path.read_text(encoding="utf-8")).items()}
        except (OSError, ValueError, TypeError, AttributeError):
            self.last = {}

    def accept(self, dev: str, n: int) -> bool:
        if n <= self.last.get(dev, 0):
            return False
        self.last[dev] = n
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self.path, json.dumps(self.last))
        except OSError:
            pass
        return True


class Gate:
    """Checks every order before anything is done with it."""

    def __init__(self, sid: str) -> None:
        self.sid = sid
        self.counters = Counters(sid)
        Book.load()                             # makes the file if there is none, so that there is one to stamp
        # stamped before it is read: a save that lands in between is read again, not missed
        self._stamp = self._seen()
        self._book = Book.load()
        self._stale = False                     # the file changed and could not be read
        self._unannounced = False               # read again since the bridge last asked

    @staticmethod
    def _seen() -> tuple[int, int, int]:
        """What tells one save of the device file from another. The time alone does not: the file clock moves
        in steps of some milliseconds, and two saves within one step carry the same. Every save is a new file
        renamed over the old one, so its id changes."""
        try:
            stat = Book.path().stat()
        except OSError:
            return seal.NO_STAMP
        return stat.st_mtime_ns, stat.st_size, stat.st_ino

    @property
    def book(self) -> Book:
        """The device file as it is now: ``orq rc pair`` and ``revoke`` change it from another process. When it
        cannot be read, the one read before, and it is tried again the next time. A file that cannot be looked
        at (``NO_STAMP``) is read, every time: it may have changed."""
        stamp = self._seen()
        if seal.unchanged(stamp, self._stamp):
            self._stale = False
            return self._book
        try:
            book = Book.load()
        except BookError:
            self._stale = True
            return self._book
        # without a stamp, only a different list is news: or it would be told to the relay at every look
        if stamp != seal.NO_STAMP or book != self._book:
            self._stamp, self._unannounced = stamp, True
        self._book, self._stale = book, False
        return self._book

    def changed(self) -> bool:
        """True once after the device file was read again, whoever asked for it first."""
        _ = self.book
        owed, self._unannounced = self._unannounced, False
        return owed

    def announce_again(self) -> None:
        """What ``changed`` reported did not reach the relay: report it again."""
        self._unannounced = True

    def promote(self, paired: list[dict]) -> list[Device]:
        """``Book.promote``, which saves: never on a book older than the file, that would undo what changed."""
        book = self.book
        return [] if self._stale else book.promote(paired)

    def check(self, dev: str, n: object, body: object, sig: object, now: float | None = None) -> tuple[Device, dict]:
        """The device and the parsed order, or ``Refused`` with what to tell the phone."""
        device = self.book.get(str(dev))
        if self._stale:
            # what could not be read may be a revocation: nobody is heard on the old book
            raise Refused("El ordenador no pudo leer ahora su lista de teléfonos: repite la orden.")
        if device is None or device.pending or not device.seal:
            raise Refused("Este teléfono ya no está emparejado con el ordenador.")
        if not isinstance(n, int) or isinstance(n, bool) or not isinstance(body, str) or not isinstance(sig, str):
            raise Refused("La orden llegó mal formada.")
        expected = signature(unb64u(device.key), self.sid, device.id, n, body)
        if not hmac.compare_digest(expected, sig.lower()):
            raise Refused("La firma de la orden no es válida.")
        now_ms = int((now or time.time()) * 1000)
        if abs(n - now_ms) > SKEW_MS:
            raise Refused("El reloj del teléfono y el del ordenador no coinciden: la orden se descarta.")
        try:
            order = json.loads(seal.unseal(unb64u(device.seal), body, f"orq-rc-2 order\n{self.sid}\n{device.id}\n{n}"))
        except (seal.Unsealed, ValueError):
            order = None
        if not isinstance(order, dict) or not isinstance(order.get("op"), str):
            raise Refused("La orden llegó mal formada.")
        if not self.counters.accept(device.id, n):
            raise Refused("Esa orden ya se había recibido.")
        return device, order
