"""One orq interface per project.

Two interfaces on the same project would both pick up the same queued ticket and
run it twice. The lock is a small file with the owner's process id; a lock whose
process is gone is ignored, so a crash never leaves the project locked.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        # os.kill(pid, 0) would terminate the process on Windows: ask the system instead.
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(wintypes.HANDLE(handle), ctypes.byref(code)):
                return False
            return code.value == 259                         # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(wintypes.HANDLE(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class InstanceLock:
    def __init__(self, path: Path) -> None:
        self.path = path

    def holder(self) -> int | None:
        """Process id of another live orq that owns the lock, or ``None``."""
        try:
            pid = int(self.path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None
        return pid if pid != os.getpid() and pid_alive(pid) else None

    def acquire(self) -> int | None:
        """Take the lock. Returns ``None`` on success, or the process id that already holds it."""
        other = self.holder()
        if other is not None:
            return other
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(str(os.getpid()), encoding="utf-8")
        return None

    def release(self) -> None:
        try:
            if int(self.path.read_text(encoding="utf-8").strip()) == os.getpid():
                self.path.unlink()
        except (OSError, ValueError):
            pass
