"""Usage windows of each account, and whether it is sensible to launch more work.

Two sources, both free:
- Claude Code reports its 5-hour and 7-day windows in a ``rate_limit_event`` on
  every run (it also reflects what other sessions on the account have spent).
- ``agy -p "/quota"`` answers without spending tokens.

``quota.json`` is shared by every orq of the computer: it is read again before it is written and merged by the date
of each piece of data, and a recent reading of agy is reused instead of asking once per session.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from .. import paths
from ..adapters.process import AgentProcess
from .catalog import NO_WINDOW, agy_env

POOL_ANTHROPIC = "anthropic"
POOL_GEMINI = "gemini"
POOL_ARGON = "gemini-argon"
POOL_AGY_3P = "agy-3p"
POOL_LOCAL = "local"
#: OpenAI through the Codex CLI (the person's ChatGPT account). It does not report its windows: no known limit until
#: a run is cut (``mark_hit``). The GPT models agy serves draw from agy's own (``POOL_AGY_3P``)
POOL_OPENAI = "codex"

#: with no reset time to go by, the first wait after a cut and the longest one
RETRY_FIRST = 15 * 60.0
RETRY_MAX = 60 * 60.0

#: a reading of agy this recent is reused, whichever orq made it
AGY_FRESH_S = 180.0
#: with no agy agent working or waiting, how often agy is still asked
AGY_IDLE_S = 15 * 60.0
#: a timer of exactly that period must not miss its turn by a few milliseconds
AGY_SLACK_S = 2.0
#: longer than any question to agy lasts (``fetch_agy_quota``, with the time to end it): one older than this with no
#: end written was left by an orq that closed
AGY_ASKING_S = 60.0

#: what a CLI says, in its error, when it was the account's limit that stopped it
QUOTA_WORDS = ("rate limit", "usage limit", "quota", "resource_exhausted", "429", "límite de uso")

POOL_LABEL = {
    POOL_ANTHROPIC: "Anthropic",
    POOL_GEMINI: "Gemini",
    POOL_ARGON: "Argon",
    POOL_AGY_3P: "Claude/GPT por agy",
    POOL_LOCAL: "Local",
    POOL_OPENAI: "OpenAI (Codex)",
}


@dataclass
class Window:
    used: float                      # 0..1
    resets_at: float | None = None   # epoch seconds
    status: str = "allowed"

    def resets_in(self, now: float | None = None) -> float | None:
        if self.resets_at is None:
            return None
        return max(0.0, self.resets_at - (now or time.time()))


@dataclass
class Pool:
    name: str
    windows: dict[str, Window] = field(default_factory=dict)   # "5h", "7d"
    seen: float = 0.0                # when this was last measured
    #: a run was cut for quota and nothing says when the window resets: no new work before this moment
    retry_at: float = 0.0
    wait: float = 0.0                # how long that last wait was, to double it if the next try is cut too

    def worst(self) -> tuple[str, Window] | None:
        live = {k: w for k, w in self.windows.items() if not _expired(w)}
        if not live:
            return None
        key = max(live, key=lambda k: live[k].used)
        return key, live[key]


def _expired(window: Window) -> bool:
    """A window whose reset time has passed no longer says anything."""
    return window.resets_at is not None and window.resets_at < time.time()


def pool_for(engine: str, model: str) -> str:
    """Which usage pool a run draws from."""
    if engine == "claude":
        return POOL_ANTHROPIC
    if engine == "ollama":
        return POOL_LOCAL
    if engine == "codex":
        return POOL_OPENAI
    m = model.lower()
    if m.startswith("claude") or m.startswith("gpt"):
        return POOL_AGY_3P
    if "argon" in m or "g1-pro" in m:
        return POOL_ARGON
    return POOL_GEMINI


def _iso_to_epoch(text: str | None) -> float | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class QuotaBoard:
    """Last known state of every pool, persisted because it is account-wide."""

    def __init__(self, persist: bool = True) -> None:
        self.pools: dict[str, Pool] = {}
        #: Claude's extra-usage state; billing is only possible when it is not "rejected"
        self.overage: dict = {}
        self.persist = persist
        #: when agy was last asked, answered or not, and when the last answered question was asked (by any orq)
        self.agy_tried = 0.0
        self.agy_read = 0.0
        #: the hour of the last question that is over, answered or not: before ``agy_tried``, one is under way
        self.agy_ended = 0.0
        self._asking: asyncio.Lock | None = None
        self.reload()

    # -- sources ---------------------------------------------------------

    def update_claude(self, info: dict) -> None:
        """``rate_limit_info`` of a Claude Code ``rate_limit_event``."""
        self.reload()
        pool = self.pools.setdefault(POOL_ANTHROPIC, Pool(POOL_ANTHROPIC))
        windows = info.get("unifiedWindows") or {}
        names = {"five_hour": "5h", "seven_day": "7d"}
        for key, short in names.items():
            w = windows.get(key)
            if isinstance(w, dict) and "utilization" in w:
                pool.windows[short] = Window(
                    used=float(w["utilization"]),
                    resets_at=w.get("resetsAt"),
                    status=w.get("status", "allowed"),
                )
        if not windows and info.get("rateLimitType") in names and info.get("status") != "allowed":
            # Only the tripped window is reported once the limit is hit.
            pool.windows[names[info["rateLimitType"]]] = Window(1.0, info.get("resetsAt"), info.get("status", "rejected"))
        pool.seen = time.time()
        self.overage = {
            "status": info.get("overageStatus"),
            "reason": info.get("overageDisabledReason"),
            "using": bool(info.get("isUsingOverage")),
        }
        self._save()

    def update_agy(self, quota: dict, asked_at: float | None = None) -> None:
        """Parsed output of ``agy -p "/quota" --output-format json``."""
        self.reload()
        groups = ((quota.get("command") or {}).get("data") or {}).get("groups") or []
        now = time.time()
        for group in groups:
            name = (group.get("name") or "").lower()
            if "argon" in name:
                key = POOL_ARGON
            elif "claude" in name or "gpt" in name:
                key = POOL_AGY_3P
            else:
                key = POOL_GEMINI
            old = self.pools.get(key)
            pool = Pool(key, seen=now, retry_at=old.retry_at if old else 0.0, wait=old.wait if old else 0.0)
            for bucket in group.get("buckets") or []:
                short = {"5h": "5h", "weekly": "7d"}.get(bucket.get("window"), bucket.get("window") or "?")
                remaining = bucket.get("remaining_fraction")
                if remaining is None:
                    continue
                pool.windows[short] = Window(
                    used=max(0.0, 1.0 - float(remaining)),
                    resets_at=_iso_to_epoch(bucket.get("reset_time")),
                )
            self.pools[key] = pool
        self.agy_read = max(self.agy_read, asked_at or now)
        self.agy_tried = max(self.agy_tried, self.agy_read)
        self.agy_ended = max(self.agy_ended, self.agy_read)
        self._save()

    async def refresh_agy(self, fetch, *, now_wanted: bool = False, busy: bool = True) -> bool:
        """Ask agy through ``fetch`` when it is due; True when the board ends up with a reading still fresh.

        ``now_wanted`` (an agent about to start, a person asking): due as soon as the reading is older than
        ``AGY_FRESH_S``. Otherwise (a timer): due when nobody has asked for ``AGY_FRESH_S``, or for ``AGY_IDLE_S``
        with no agy agent working or waiting (``busy``)."""
        if self._asking is None:
            self._asking = asyncio.Lock()
        if not now_wanted and self._asking.locked():
            return False
        async with self._asking:
            self.reload()
            now = time.time()
            if now_wanted:
                due = not self.agy_fresh(now)
            else:
                every = AGY_FRESH_S if busy else AGY_IDLE_S
                due = not 0 <= now - self.agy_tried < every - AGY_SLACK_S
            if due:
                self.agy_tried = now
                self._save()            # said before asking: another orq does not ask at the same time
                try:
                    data = await fetch()
                except Exception:       # not a cancellation: that question has no end, and another orq asks its own
                    self._agy_failed(now)
                    raise
                if data is not None:
                    self.update_agy(data, asked_at=now)
                else:
                    self._agy_failed(now)
            return self.agy_fresh()

    def agy_fresh(self, now: float | None = None) -> bool:
        return 0 <= (now or time.time()) - self.agy_read < AGY_FRESH_S

    def _agy_failed(self, asked_at: float) -> None:
        self.agy_ended = max(self.agy_ended, asked_at)
        self._save()

    def agy_being_read(self, now: float | None = None) -> bool:
        """Some orq has asked agy and has no answer yet."""
        return self.agy_ended < self.agy_tried and 0 <= (now or time.time()) - self.agy_tried < AGY_ASKING_S

    def agy_just_failed(self, now: float | None = None) -> bool:
        """agy was asked lately and gave no answer: it is not asked again for every launch."""
        return self.agy_ended >= self.agy_tried and 0 <= (now or time.time()) - self.agy_tried < AGY_FRESH_S

    def agy_outdated(self) -> bool:
        """There was a reading of agy, and it is too old to start an agent on it."""
        self.reload()
        return bool(self.agy_read) and not self.agy_fresh()

    # -- decisions -------------------------------------------------------

    @property
    def billing_risk(self) -> bool:
        """True when Claude could be charging extra usage right now."""
        if not self.overage:
            return False
        return bool(self.overage.get("using")) or self.overage.get("status") not in (None, "rejected")

    def has_local(self) -> None:
        """Note that a local engine is available, so the header can say it has no limit."""
        self.reload()
        if POOL_LOCAL not in self.pools:
            self.pools[POOL_LOCAL] = Pool(POOL_LOCAL, seen=time.time())
            self._save()

    def mark_hit(self, engine: str, model: str, now: float | None = None) -> None:
        """A run was just cut for quota. When no window says it is spent (the CLI only printed an error),
        nothing would stop the same work from being launched again at once, and cut again: hold the pool
        for a while, longer each time a try right after the wait is cut too."""
        if engine == "ollama":
            return
        now = now or time.time()
        self.reload()
        pool = self.pools.setdefault(pool_for(engine, model), Pool(pool_for(engine, model)))
        if any(not _expired(w) and w.resets_at and (w.used >= 1.0 or w.status not in ("allowed", "allowed_warning"))
               for w in pool.windows.values()):
            return                  # the window itself says when
        if pool.retry_at > now:
            return
        pool.wait = min(pool.wait * 2, RETRY_MAX) if pool.wait and now - pool.retry_at < 2 * RETRY_MAX else RETRY_FIRST
        pool.retry_at = now + pool.wait
        self._save()

    def blocked_until(self, engine: str, model: str, stop_at: float = 0.85, now: float | None = None) -> float | None:
        """When ``can_dispatch`` will say yes again, as far as it can be known (``None``: not known)."""
        now = now or time.time()
        pool = self.pools.get(pool_for(engine, model))
        if pool is None or engine == "ollama":
            return None
        times = [pool.retry_at] if pool.retry_at > now else []
        for window in pool.windows.values():
            if _expired(window):
                continue
            if window.used >= stop_at or window.status not in ("allowed", "allowed_warning"):
                if window.resets_at is None:
                    return None
                times.append(window.resets_at)
        return max(times) if times else None

    def can_dispatch(self, engine: str, model: str, stop_at: float = 0.85) -> tuple[bool, str]:
        if engine == "ollama":
            return True, ""        # a local model has no quota; the only limit is the graphics card
        pool = self.pools.get(pool_for(engine, model))
        if engine == "claude" and self.billing_risk:
            return False, "Claude está usando o puede usar créditos de excedente"
        if pool is None:
            return True, ""
        if pool.retry_at > time.time():
            return False, (f"límite de uso alcanzado en {POOL_LABEL.get(pool.name, pool.name)}; "
                           f"se prueba otra vez a las {time.strftime('%H:%M', time.localtime(pool.retry_at))}")
        worst = pool.worst()
        if worst is None:
            return True, ""
        key, window = worst
        if window.status not in ("allowed", "allowed_warning") or window.used >= 1.0:
            return False, f"ventana de {key} agotada en {POOL_LABEL.get(pool.name, pool.name)}"
        if window.used >= stop_at:
            return False, f"ventana de {key} al {window.used:.0%} en {POOL_LABEL.get(pool.name, pool.name)}"
        return True, ""

    # -- persistence -----------------------------------------------------

    def _file(self):
        return paths.data_dir() / "quota.json"

    def _save(self) -> None:
        if not self.persist:
            return
        from .locks import _alone
        from .mailbox import atomic_write_text

        try:
            with _alone():              # one orq at a time: what another wrote is merged in, not written over
                self.reload()
                data = {
                    "pools": {k: {"seen": p.seen, "retry_at": p.retry_at, "wait": p.wait,
                                  "windows": {w: asdict(v) for w, v in p.windows.items()}}
                              for k, p in self.pools.items()},
                    "overage": self.overage,
                    "agy": {"tried": self.agy_tried, "read": self.agy_read, "ended": self.agy_ended},
                }
                atomic_write_text(self._file(), json.dumps(data))
        except OSError:
            pass                        # the next write carries it

    def reload(self) -> None:
        """Take from the file what is newer than what this board holds: other sessions write it too."""
        if not self.persist:
            return
        try:
            data = json.loads(self._file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        claude = self.pools.get(POOL_ANTHROPIC)
        claude_seen = claude.seen if claude else 0.0
        for key, raw in (data.get("pools") or {}).items():
            theirs = Pool(key, seen=raw.get("seen", 0.0), retry_at=raw.get("retry_at", 0.0), wait=raw.get("wait", 0.0))
            for short, w in (raw.get("windows") or {}).items():
                theirs.windows[short] = Window(**w)
            mine = self.pools.get(key)
            if mine is None:
                self.pools[key] = theirs
                continue
            if theirs.seen > mine.seen:
                mine.windows, mine.seen = theirs.windows, theirs.seen
            if theirs.retry_at > mine.retry_at:
                mine.retry_at, mine.wait = theirs.retry_at, theirs.wait
        claude = self.pools.get(POOL_ANTHROPIC)
        if not self.overage or (claude is not None and claude.seen > claude_seen):
            self.overage = data.get("overage") or self.overage
        agy = data.get("agy") or {}
        self.agy_tried = max(self.agy_tried, agy.get("tried", 0.0))
        self.agy_read = max(self.agy_read, agy.get("read", 0.0))
        self.agy_ended = max(self.agy_ended, agy.get("ended", 0.0))


async def fetch_agy_quota(timeout: float = 45) -> dict | None:
    """Ask agy for its quota. ``None`` when agy is missing or the answer is unusable. An agy that does not answer
    in time is ended, with everything it started."""
    exe = shutil.which("agy")
    if not exe:
        return None
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            exe, "-p", "/quota", "--output-format", "json",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=agy_env(), creationflags=NO_WINDOW,     # agy's own updater would flash a window: see catalog
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except (OSError, asyncio.TimeoutError):
        return None
    finally:
        if proc is not None and proc.returncode is None:     # out of time, or the session is closing
            await _end_tree(proc)
    try:
        data = json.loads(out.decode("utf-8-sig", errors="replace"))
    except ValueError:
        return None
    # Without the "command" block the text went to a model as a prompt: not a quota answer.
    return data if isinstance(data, dict) and "command" in data else None


async def _end_tree(proc: asyncio.subprocess.Process) -> None:
    child = AgentProcess([], Path("."), {})
    child.proc = proc
    await child.kill_tree()


def fmt_remaining(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    seconds = int(seconds)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days}d{hours:02d}h"
    return f"{hours}h{minutes:02d}m"
