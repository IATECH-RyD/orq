"""Closing what the computer and the phone say to each other, so the relay carries it without reading it.

Everything is AES-256-GCM (docs/protocolo-rc.md, section 2). The standard library has HMAC and SHA-2 but
no cipher, which is why this is the one module of ``orq rc`` that needs a library: ``cryptography``.

Three keys matter here:

- ``E``, a phone's own key, derived from its pairing secret: it closes the phone's orders and opens the
  house key for that phone;
- ``MK``, the house key, random and kept by the computer: every phone gets it wrapped with its ``E``;
- ``CK``, derived from ``MK`` for each start of a session: what the computer's messages are closed with,
  with a counter as nonce, so a nonce is never used twice without keeping anything on disk.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from .. import paths
from ..core.mailbox import atomic_write_text
from .link import LinkError

#: clear bytes in each piece of a sealed file
CHUNK = 1024 * 1024
MAGIC = b"ORQF2\n"
TAG = 16

#: how many times the house key is read while the disk says no, and the first wait between two tries
READ_ATTEMPTS = 5
READ_WAIT_S = 0.03

#: the stamp of a file that could not be looked at. It says nothing, so it is never the same as another
NO_STAMP = (0, 0, 0)

#: making, setting aside and changing the key file, one thread at a time (they also share a temporary name)
_writing = threading.RLock()


def unchanged(stamp: tuple[int, int, int], known: tuple[int, int, int]) -> bool:
    """Whether a file is the one that was read, by its stamps. Two looks that failed are not a match."""
    return stamp != NO_STAMP and stamp == known


class Unsealed(Exception):
    """Something sealed did not open: wrong key, wrong context, or tampered with."""


class HouseUnreadable(LinkError, ValueError):
    """The house key is there and cannot be had, and nothing was written over it. A ``LinkError`` and a
    ``ValueError``: whoever starts the remote control, and the command line, show it as it is."""


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _aes(key: bytes):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(key)


def label(key: bytes, text: str) -> bytes:
    """A key derived from another one for a single purpose."""
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()


def seal(key: bytes, data: bytes, aad: str, nonce: bytes | None = None) -> str:
    """``base64url(nonce || ciphertext || tag)``. Without a nonce, a random one: only for keys that close
    few things (a phone's orders, wraps, cards)."""
    nonce = nonce or secrets.token_bytes(12)
    return b64u(nonce + _aes(key).encrypt(nonce, data, aad.encode("utf-8")))


def unseal(key: bytes, sealed: str, aad: str) -> bytes:
    from cryptography.exceptions import InvalidTag

    try:
        raw = unb64u(sealed)
        if len(raw) < 12 + TAG:
            raise ValueError("short")
        return _aes(key).decrypt(raw[:12], raw[12:], aad.encode("utf-8"))
    except (InvalidTag, ValueError, TypeError) as exc:
        raise Unsealed("no abre") from exc


def device_key(secret: bytes) -> bytes:
    """``E``: the phone's own key, from its pairing secret."""
    return label(secret, "orq-rc-2 seal")


@dataclass
class House:
    """The house key: what everything the computer sends is derived from."""

    kid: str
    key: bytes
    #: the phones this key was made against. It travels in the key's own file: whoever reads the new key
    #: knows, even with a device list read a moment before, that it is not for them
    out: tuple[str, ...] = ()

    @staticmethod
    def path() -> Path:
        return paths.data_dir() / "rc" / "keys.json"

    @classmethod
    def load(cls) -> "House":
        """The house key on disk; a new one only when there is no file. A read that fails is tried again and
        then said (``HouseUnreadable``), never answered with another key: the paired phones would stop opening
        what the computer sends. A file that holds no key, read as many times, is set aside, not written over."""
        path = cls.path()
        for attempt in range(1, READ_ATTEMPTS + 1):
            try:
                house = cls._parse(path.read_bytes())
            except FileNotFoundError:
                break
            except OSError as exc:      # on Windows, a read that meets another process's rename
                if attempt == READ_ATTEMPTS:
                    raise cls._unread(path, exc) from exc
            else:
                if house is not None:
                    return house
            if attempt < READ_ATTEMPTS:
                time.sleep(READ_WAIT_S * attempt)
        with _writing:
            # read again: another thread may have put a good key there while this one waited for its turn
            try:
                house = cls._parse(path.read_bytes())
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise cls._unread(path, exc) from exc
            else:
                if house is not None:
                    return house
                cls._set_aside(path)
            try:
                return cls.rotate()
            except OSError as exc:
                raise HouseUnreadable(f"no se pudo guardar una clave de la casa nueva ({path}): "
                                      f"{exc.strerror or exc}") from exc

    @classmethod
    def _parse(cls, data: bytes) -> "House | None":
        try:
            raw = json.loads(data.decode("utf-8"))
            house = cls(kid=str(raw["kid"]), key=unb64u(str(raw["key"])), out=tuple(str(d) for d in raw.get("out") or ()))
        except (ValueError, TypeError, KeyError):
            return None
        return house if len(house.key) == 32 and len(house.kid) == 8 else None

    @staticmethod
    def _unread(path: Path, exc: OSError) -> HouseUnreadable:
        return HouseUnreadable(f"no se pudo leer la clave de la casa ({path}): {exc.strerror or exc}. "
                               "No se ha cambiado ni escrito nada")

    @staticmethod
    def _set_aside(path: Path) -> None:
        """Keep a file that holds no key under another name, one that nothing else has."""
        name = f"{path.name}.roto-{time.strftime('%Y%m%d-%H%M%S')}"
        try:
            aside, n = path.with_name(name), 1
            while aside.exists():
                n += 1
                aside = path.with_name(f"{name}-{n}")
            path.rename(aside)
        except OSError as exc:
            raise HouseUnreadable(f"la clave de la casa ({path}) no se puede entender y no se pudo apartar: "
                                  f"{exc.strerror or exc}. No se ha cambiado ni escrito nada") from exc
        print(f"orq: {path} no tenía una clave de la casa legible; queda apartado como {aside.name} "
              "y se crea una clave nueva.", file=sys.stderr)

    @classmethod
    def rotate(cls, out: tuple[str, ...] = ()) -> "House":
        """A new house key. Whoever held the old one (a revoked phone) opens nothing sent from now on. ``out``:
        the phones it is made against, which are never given it (``Book.declared``)."""
        house = cls(kid=secrets.token_hex(4), key=secrets.token_bytes(32), out=tuple(out))
        path = cls.path()
        kept = {"kid": house.kid, "key": b64u(house.key), **({"out": list(house.out)} if house.out else {})}
        with _writing:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(path, json.dumps(kept))
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        return house

    @classmethod
    def stamp(cls) -> tuple[int, int, int]:
        """What tells one save of the key from another. The time alone does not: the file clock moves in steps
        of some milliseconds. Every save is a new file renamed over the old one, so its id changes.
        ``NO_STAMP`` when it cannot be looked at: compare with ``unchanged``."""
        try:
            stat = cls.path().stat()
        except OSError:
            return NO_STAMP
        return stat.st_mtime_ns, stat.st_size, stat.st_ino

    def wrap(self, pc: str, dev: str, device_key_: bytes) -> str:
        """The house key for one phone, closed with that phone's key."""
        return seal(device_key_, self.key, f"orq-rc-2 wrap\n{pc}\n{dev}\n{self.kid}")

    def file_name(self, key: str) -> str:
        """The name the relay knows a sealed file by. Keyed: the relay sees a file's size and about when it
        was written, and with a plain hash could try guessed names against the name it holds."""
        return hmac.new(label(self.key, "orq-rc-2 filekey"), f"{self.kid}\n{key}".encode("utf-8"), hashlib.sha256).hexdigest()

    def card(self, sid: str, data: dict) -> str:
        """What the phone shows of a session in its list (computer, project), closed."""
        return seal(label(self.key, "orq-rc-2 card"), json.dumps(data, ensure_ascii=False).encode("utf-8"),
                    f"orq-rc-2 card\n{sid}")

    def boot(self) -> "Boot":
        return Boot(self)

    # -- files -------------------------------------------------------------------

    @staticmethod
    def sealed_size(size: int) -> int:
        """How many bytes a file of ``size`` takes once sealed."""
        pieces = max(1, -(-size // CHUNK))
        return len(MAGIC) + 16 + size + pieces * TAG

    def seal_file(self, fh: BinaryIO, size: int, salt: bytes | None = None) -> Iterator[bytes]:
        """The sealed form of a file, piece by piece, without holding it in memory. ``size`` is what was
        promised to whoever receives it: a file that changed meanwhile ends the stream short, and the
        receiver sees a cut file instead of a wrong one."""
        salt = salt or secrets.token_bytes(16)         # given only to write the protocol's known answers
        aes = _aes(label(self.key, f"orq-rc-2 file\n{salt.hex()}"))
        yield MAGIC + salt
        pieces = max(1, -(-size // CHUNK))
        for index in range(pieces):
            data = fh.read(CHUNK) if size else b""
            last = index == pieces - 1
            want = (size - index * CHUNK) if last else CHUNK
            if len(data) != want:
                return
            nonce = (1 if last else 0).to_bytes(4, "big") + index.to_bytes(8, "big")
            yield aes.encrypt(nonce, data, b"orq-rc-2 file")

    def open_file(self, sealed: bytes) -> bytes:
        """The reverse of ``seal_file``, whole in memory: for tests and small files."""
        if not sealed.startswith(MAGIC) or len(sealed) < len(MAGIC) + 16 + TAG:
            raise Unsealed("no es un archivo de orq")
        from cryptography.exceptions import InvalidTag

        salt, body = sealed[len(MAGIC):len(MAGIC) + 16], sealed[len(MAGIC) + 16:]
        aes = _aes(label(self.key, f"orq-rc-2 file\n{salt.hex()}"))
        out, index, step = [], 0, CHUNK + TAG
        try:
            while True:
                piece, body = body[:step], body[step:]
                last = not body
                nonce = (1 if last else 0).to_bytes(4, "big") + index.to_bytes(8, "big")
                out.append(aes.decrypt(nonce, piece, b"orq-rc-2 file"))
                if last:
                    return b"".join(out)
                index += 1
        except (InvalidTag, ValueError) as exc:
            raise Unsealed("el archivo está cortado o no es de esta casa") from exc


class Boot:
    """One start of a session: its own key and a counter, for everything it sends."""

    def __init__(self, house: House, boot: str | None = None) -> None:
        self.kid = house.kid
        self.id = boot or secrets.token_hex(8)
        self.k = f"{house.kid}.{self.id}"
        self._aes = _aes(label(house.key, f"orq-rc-2 boot\n{self.id}"))
        self._names = label(house.key, "orq-rc-2 notice")
        self._count = 0
        self._lock = threading.Lock()

    def envelope(self, sid: str, message: dict) -> dict:
        """A message of the protocol, closed. The relay is told only what it must do with it."""
        with self._lock:
            self._count += 1
            nonce = bytes(4) + self._count.to_bytes(8, "big")
        data = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        out = {"t": "x", "k": self.k,
               "c": b64u(nonce + self._aes.encrypt(nonce, data, f"orq-rc-2 msg\n{sid}\n{self.k}".encode("utf-8")))}
        kind = message.get("t")
        if kind == "snapshot":
            out["as"] = "snapshot"
        elif kind == "notice":
            # the relay needs a name to tell one notice from another, and the real one says which ticket and
            # why: it gets one that says nothing, and that nobody without the house key can work out
            out["as"] = "notice"
            out["id"] = hmac.new(self._names, str(message.get("id") or "").encode("utf-8"), hashlib.sha256).hexdigest()[:32]
        return out


def open_envelope(house: House, sid: str, envelope: dict) -> dict:
    """What a phone does with an envelope. Here for the tests and for whoever writes another client."""
    k = str(envelope.get("k") or "")
    kid, _, boot = k.partition(".")
    if kid != house.kid:
        raise Unsealed("es de otra clave de la casa")
    data = unseal(label(house.key, f"orq-rc-2 boot\n{boot}"), str(envelope.get("c") or ""), f"orq-rc-2 msg\n{sid}\n{k}")
    return json.loads(data)
