"""Child process handling that behaves on Windows.

The child gets no console of its own, so it cannot disturb the terminal the
interface is drawing on, and it is killed as a tree: an agent that launched a
long build must not leave it running behind.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

#: asyncio's default line limit is 64 KB; a single tool result can be far larger
LINE_LIMIT = 16 * 1024 * 1024

LineHandler = Callable[[str], None]


#: seconds to finish reading a child's output once it has exited
READ_AFTER_EXIT_S = 10.0

class AgentProcess:
    def __init__(self, argv: list[str], cwd: Path, env: dict[str, str]) -> None:
        self.argv = argv
        self.cwd = cwd
        self.env = env
        self.proc: asyncio.subprocess.Process | None = None
        self._readers: list[asyncio.Task] = []
        self._stdin_closed = False

    @property
    def pid(self) -> int | None:
        return self.proc.pid if self.proc else None

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def start(self, on_stdout: LineHandler, on_stderr: LineHandler) -> None:
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        self.proc = await asyncio.create_subprocess_exec(
            *self.argv,
            cwd=os.fspath(self.cwd),
            env=self.env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=LINE_LIMIT,
            creationflags=flags,
        )
        assert self.proc.stdout and self.proc.stderr
        self._readers = [
            asyncio.create_task(_pump(self.proc.stdout, on_stdout)),
            asyncio.create_task(_pump(self.proc.stderr, on_stderr)),
        ]

    async def send_line(self, line: str) -> bool:
        """Write one line to the child's stdin. False when it can no longer be written."""
        if not self.running or self._stdin_closed or self.proc is None or self.proc.stdin is None:
            return False
        try:
            self.proc.stdin.write(line.encode("utf-8") + b"\n")
            await self.proc.stdin.drain()
            return True
        except (BrokenPipeError, ConnectionResetError, OSError):
            return False

    async def close_stdin(self) -> None:
        if self._stdin_closed or self.proc is None or self.proc.stdin is None:
            return
        self._stdin_closed = True
        try:
            self.proc.stdin.close()
            await self.proc.stdin.wait_closed()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    async def wait(self) -> int:
        """Wait for the child to end and for its output to be fully read."""
        assert self.proc is not None
        code = await self.proc.wait()
        if self._readers:
            # A process the child left behind (a command it ran in the background) may still hold the pipes
            # open after the child is gone: what is in them is read for a while, and then nobody waits on it.
            done, pending = await asyncio.wait(self._readers, timeout=READ_AFTER_EXIT_S)
            for task in pending:
                task.cancel()
        return code

    async def kill_tree(self) -> None:
        """Stop the child and everything it started."""
        if self.proc is None or self.proc.returncode is not None:
            return
        pid = self.proc.pid
        if sys.platform == "win32":
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill", "/PID", str(pid), "/T", "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                await asyncio.wait_for(killer.wait(), 15)
            except (OSError, asyncio.TimeoutError):
                pass
        if self.proc.returncode is None:
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(self.proc.wait(), 10)
        except asyncio.TimeoutError:
            pass


async def _pump(stream: asyncio.StreamReader, handler: LineHandler) -> None:
    while True:
        try:
            raw = await stream.readline()
        except (ValueError, asyncio.LimitOverrunError):
            # A line longer than the limit: drop it and keep reading.
            handler('{"type":"orq_error","error":"línea demasiado larga descartada"}')
            continue
        except (ConnectionResetError, BrokenPipeError):
            break
        if not raw:
            break
        try:
            handler(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
        except Exception:
            # A bad line must not stop the stream.
            continue


async def run_capture(argv: list[str], cwd: Path | None = None, timeout: float = 60,
                      env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """Run a short command and return (exit code, stdout, stderr)."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=os.fspath(cwd) if cwd else None,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=flags,
        )
    except OSError as exc:
        return 127, "", str(exc)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        return 124, "", f"tiempo agotado tras {timeout:.0f} s"
    return proc.returncode or 0, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace")


Waiter = Callable[[], Awaitable[None]]
