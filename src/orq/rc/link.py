"""The computer's side of the wire to the relay, with nothing but the standard library.

Every connection goes out from the computer: a response that never ends brings what the phones ask,
and small POSTs carry what the session has to say. Python ships HTTP and TLS, not WebSocket, which is
why this leg is HTTP (docs/protocolo-rc.md, section 3).
"""

from __future__ import annotations

import asyncio
import http.client
import json
import queue
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import VERSION

#: one line of the relay's stream; an order's body is far smaller (the relay caps a phone's frame at 256 KB)
LINE_MAX = 2 * 1024 * 1024

#: the gateway in front of the relay answers these while the relay restarts or when it is asked too fast
RETRY = (429, 502, 503, 504)
#: with nothing to send, the computer still says it is there this often (the relay gives up after 60 s)
HEARTBEAT_S = 20.0
#: what is waiting is sent together this often
FLUSH_S = 0.15
#: the relay writes a ping every 20 s: this long without one means the stream is dead
SILENCE_S = 60.0


class LinkError(Exception):
    """The relay could not be reached, or did not answer as agreed."""


class Unauthorized(LinkError):
    """The relay does not accept this computer's token. Retrying will not fix it."""


class Link:
    """Where the relay is and how to ask it one thing."""

    def __init__(self, url: str, token: str) -> None:
        parts = urlsplit(url.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise LinkError(f"la dirección del relé no es válida: {url!r} (se espera https://…)")
        self.url = url.strip().rstrip("/")
        self.secure = parts.scheme == "https"
        self.host = parts.hostname
        self.port = parts.port or (443 if self.secure else 80)
        self.base = parts.path.rstrip("/")
        self.token = token

    @property
    def unprotected(self) -> bool:
        """True when the token and the session would cross a network in the clear."""
        import ipaddress

        if self.secure or self.host == "localhost":
            return False
        try:
            return not ipaddress.ip_address(self.host).is_loopback
        except ValueError:
            return True

    def connect(self, timeout: float) -> http.client.HTTPConnection:
        if self.secure:
            return http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=ssl.create_default_context())
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def headers(self, extra: dict | None = None) -> dict:
        return {"Authorization": f"Bearer {self.token}", "User-Agent": "orq-rc", **(extra or {})}

    def call(self, method: str, path: str, body: dict | None = None, *, timeout: float = 30.0,
             conn: http.client.HTTPConnection | None = None) -> tuple[int, dict]:
        """One request and its JSON answer. With ``conn``, on that connection, which is left open."""
        own = conn is None
        conn = conn or self.connect(timeout)
        try:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
            headers = self.headers({"Content-Type": "application/json"} if data is not None else None)
            conn.request(method, self.base + path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        except (OSError, http.client.HTTPException) as exc:
            raise LinkError(_why(exc)) from exc
        finally:
            if own:
                conn.close()
        if resp.status == 401:
            raise Unauthorized("el relé no acepta el token de este ordenador (revisa [rc] token)")
        try:
            answer = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            answer = {}
        return resp.status, answer if isinstance(answer, dict) else {}

    def ask(self, method: str, path: str, body: dict | None = None, *, timeout: float = 30.0) -> dict:
        """Like ``call``, for a request that must succeed."""
        status, answer = self.call(method, path, body, timeout=timeout)
        if status in RETRY:
            raise LinkError(f"el relé no responde ahora (HTTP {status})")
        if status == 426:
            raise LinkError("el relé habla otra versión del protocolo: actualiza el relé (o este orq, con orq update)")
        if status == 403 and answer.get("error") == "home_only":
            raise LinkError("el relé solo atiende desde la casa o la VPN, y este ordenador llega desde fuera")
        if status != 200 or answer.get("ok") is False:
            raise LinkError(str(answer.get("error") or f"el relé contestó HTTP {status}"))
        return answer

    def has_file(self, sid: str, key: str) -> bool:
        status, _ = self.call("GET", f"/pc/file?sid={quote(sid)}&key={key}")
        return status == 200

    def put_file(self, sid: str, key: str, path: Path, house, still: Callable[[], bool] = lambda: True) -> None:
        """Upload a delivered file, sealed piece by piece as it is read: neither the file nor its sealed
        form is ever whole in memory, and the relay learns neither its name nor its kind. ``still`` is asked
        before each piece whether ``house`` is still the key to close it with; if not, the upload is cut."""
        size = path.stat().st_size

        def pieces(fh) -> Iterator[bytes]:
            for piece in house.seal_file(fh, size):
                if not still():
                    raise LinkError("la clave de la casa cambió mientras se subía el archivo: pídelo otra vez")
                yield piece

        self._put(f"/pc/file?sid={quote(sid)}&key={key}", path, house.sealed_size(size), pieces, "el archivo")

    def put_app(self, path: Path, meta: dict) -> None:
        """Publish the Android app the relay hands out."""
        query = "&".join(f"{k}={quote(str(meta[k]), safe='')}" for k in ("code", "name", "package", "cert", "sha256"))
        self._put(f"/pc/app?{query}", path, path.stat().st_size, lambda fh: fh, "la app")

    def _put(self, target: str, path: Path, length: int, body, what: str) -> None:
        conn = self.connect(900.0)
        try:
            with path.open("rb") as fh:
                conn.request("PUT", self.base + target, body=body(fh), headers=self.headers({
                    "Content-Type": "application/octet-stream", "Content-Length": str(length)}))
                resp = conn.getresponse()
                raw = resp.read()
        except (OSError, http.client.HTTPException) as exc:
            raise LinkError(_why(exc)) from exc
        finally:
            conn.close()
        if resp.status == 401:
            raise Unauthorized("el relé no acepta el token de este ordenador (revisa [rc] token)")
        if resp.status == 413:
            raise LinkError(f"{what} es demasiado grande para el relé")
        if resp.status != 200:
            try:
                why = str(json.loads(raw.decode("utf-8")).get("error") or "")
            except (ValueError, AttributeError):
                why = ""
            raise LinkError(f"el relé no aceptó {what} (HTTP {resp.status}{': ' + why if why else ''})")


def _why(exc: BaseException) -> str:
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"el certificado del relé no es válido ({exc.verify_message})"
    if isinstance(exc, TimeoutError):
        return "el relé no contesta"
    if isinstance(exc, ConnectionRefusedError):
        return "el relé no acepta conexiones"
    return str(exc) or exc.__class__.__name__


class Channel:
    """One session's live connection: the stream it listens to, and what it sends.

    Two threads, because ``http.client`` blocks. What they receive is handed to the session's event
    loop; nothing of the session is touched from them.
    """

    def __init__(self, link: Link, sid: str, *, announce: Callable[[], tuple[dict, dict]],
                 on_line: Callable[[dict], None], on_state: Callable[[bool, str], None],
                 loop: asyncio.AbstractEventLoop, sift: Callable[[list[dict]], list[dict]] = lambda batch: batch) -> None:
        self.link = link
        self.sid = sid
        #: returns the bodies of ``/pc/devices`` and ``/pc/open``, as they are now
        self._announce = announce
        #: which of these messages may still go out: what was closed with a key that has been retired may not.
        #: Asked before every try, because a message waits in the queue and a batch is tried for seconds
        self._sift = sift
        #: a declaration is read from disk and told in one go: of two at once, the older would be told last
        self._declaring = threading.Lock()
        self._on_line = on_line
        self._on_state = on_state
        self._loop = loop
        self._out: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._stream: http.client.HTTPConnection | None = None
        self._threads: list[threading.Thread] = []
        self.online = False
        self.last_error = ""

    # -- life ----------------------------------------------------------------

    def start(self) -> None:
        for target in (self._read, self._write):
            thread = threading.Thread(target=target, name=f"orq-rc-{target.__name__}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        """Say goodbye and let go. Never raises: it runs while the session is closing."""
        was_online = self.online           # closing the stream below makes the reader say "offline"
        self._stop.set()
        stream = self._stream
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
        if was_online:
            try:
                self.link.call("POST", f"/pc/close?sid={quote(self.sid)}", {}, timeout=5.0)
            except LinkError:
                pass
        for thread in self._threads:
            thread.join(timeout=3.0)

    def send(self, to: str, message: dict) -> None:
        """Queue a message for a device, or for everyone watching (``"*"``). Dropped while there is no relay."""
        if self.online:
            self._out.put({"to": to, "m": message})

    def redeclare(self) -> dict:
        """Tell the relay the device list again (it changed). Blocking: call it off the event loop."""
        with self._declaring:
            devices, opening = self._announce()
            answer = self.link.ask("POST", "/pc/devices", devices)
            # after a change of the house key the session's card is closed with the new one: open it again
            self.link.ask("POST", "/pc/open", opening)
        return answer

    # -- threads ---------------------------------------------------------------

    def _tell(self, fn: Callable, *args) -> None:
        try:
            self._loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:
            pass        # the loop is gone: the session is closing

    def _state(self, online: bool, why: str = "") -> None:
        changed = online != self.online or (not online and why and why != self.last_error)
        self.online = online
        self.last_error = "" if online else (why or self.last_error)
        if changed:
            self._tell(self._on_state, online, why)

    def _read(self) -> None:
        wait = 1.0
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                with self._declaring:
                    devices, opening = self._announce()
                    answer = self.link.ask("POST", "/pc/devices", devices)
                    if answer.get("paired"):
                        self._tell(self._on_line, {"t": "paired_list", "paired": answer["paired"]})
                    opened = self.link.ask("POST", "/pc/open", opening)
                conn = self.link.connect(SILENCE_S)
                self._stream = conn
                conn.request("GET", self.link.base + f"/pc/stream?sid={quote(self.sid)}", headers=self.link.headers())
                resp = conn.getresponse()
                if resp.status == 401:
                    raise Unauthorized("el relé no acepta el token de este ordenador (revisa [rc] token)")
                if resp.status != 200:
                    raise LinkError(f"el relé contestó HTTP {resp.status} al abrir el flujo")
                self._state(True)
                self._tell(self._on_line, {"t": "opened", "devices": int(opened.get("devices") or 0)})
                while not self._stop.is_set():
                    line = resp.readline(LINE_MAX + 1)
                    if not line:
                        raise LinkError("el relé cerró la conexión")
                    if len(line) > LINE_MAX:
                        raise LinkError("el relé mandó una línea demasiado larga")
                    try:
                        item = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(item, dict) and item.get("t") != "ping":
                        self._tell(self._on_line, item)
            except Unauthorized as exc:
                self._state(False, str(exc))
                wait = 60.0
            except LinkError as exc:
                self._state(False, str(exc))
            except (OSError, http.client.HTTPException, ValueError, AttributeError) as exc:
                # ValueError and AttributeError: the response was closed under the read, by stop()
                self._state(False, _why(exc))
            finally:
                stream, self._stream = self._stream, None
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            if self._stop.is_set():
                break
            if time.monotonic() - started > 30 and wait < 60:
                wait = 1.0          # it held for a while: this is a new problem, not the same one
            self._stop.wait(wait)
            wait = min(30.0, wait * 2) if wait < 60 else 60.0
        self._state(False)

    def _write(self) -> None:
        conn: http.client.HTTPConnection | None = None
        last = time.monotonic()
        while not self._stop.is_set():
            try:
                batch = [self._out.get(timeout=0.5)]
            except queue.Empty:
                # A sign of life when there is nothing to say: a computer that went to sleep leaves its stream
                # half open, and the relay only finds out because these stop arriving.
                if self.online and time.monotonic() - last > HEARTBEAT_S:
                    last = time.monotonic()
                    try:
                        conn = conn or self.link.connect(30.0)
                        self.link.call("POST", f"/pc/send?sid={quote(self.sid)}", {"v": VERSION, "msgs": []}, conn=conn)
                    except LinkError:
                        try:
                            conn.close()
                        except (OSError, AttributeError):
                            pass
                        conn = None
                continue
            last = time.monotonic()
            deadline = time.monotonic() + FLUSH_S
            size = len(json.dumps(batch[0], ensure_ascii=False))
            while size < 2_000_000 and len(batch) < 400:
                try:
                    item = self._out.get(timeout=max(0.0, deadline - time.monotonic()))
                except queue.Empty:
                    break
                batch.append(item)
                size += len(json.dumps(item, ensure_ascii=False))
            if not self.online:
                continue
            for attempt in range(4):
                if self._stop.is_set():
                    break
                try:
                    conn = conn or self.link.connect(30.0)
                    if conn.sock is None:
                        conn.connect()      # it may take long: before looking at the key, not after
                    batch = self._sift(batch)
                    if not batch:
                        break
                    status, _ = self.link.call("POST", f"/pc/send?sid={quote(self.sid)}", {"v": VERSION, "msgs": batch}, conn=conn)
                except (LinkError, OSError, http.client.HTTPException):
                    status = 0
                    try:
                        conn.close()
                    except (OSError, AttributeError):
                        pass
                    conn = None
                if status == 200:
                    break
                if status and status not in RETRY:
                    break                   # the relay refused this batch: sending it again changes nothing
                self._stop.wait(0.5 * (2 ** attempt))
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
