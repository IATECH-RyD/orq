"""Which models each CLI can run, discovered at run time where possible."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .. import paths
from ..config import EFFORTS
from .labs import lab_of

#: agy, when it checks for a newer version (every 15 minutes at most), starts a detached ``--bg-updater`` that
#: runs ``agy --version`` in a console of its own: on Windows, with Windows Terminal as the default terminal, a
#: window flashes on the screen even when there is nothing to update. Every agy orq starts runs with that check
#: off ("1" is ignored: only "true" counts), and orq updates agy itself with ``agy update`` (update_agy).
AGY_NO_AUTO_UPDATE = {"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
AGY_UPDATE_EVERY_S = 24 * 3600


def agy_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for an agy orq starts: ``base`` (by default this process's) with agy's own updater off."""
    return {**(os.environ if base is None else base), **AGY_NO_AUTO_UPDATE}

#: Claude Code has no command that lists models; these are its documented aliases. No version is written here: the one
#: an alias shows is that of the last model orq saw answer it (served_claude_models)
CLAUDE_MODELS: list[tuple[str, str]] = [
    ("fable", "Claude Fable"),
    ("opus", "Claude Opus"),
    ("sonnet", "Claude Sonnet"),
    ("haiku", "Claude Haiku"),
]
#: ``claude-sonnet-5-6``, ``claude-haiku-5-5-20260101``, ``claude-opus-5-6[1m]``: the family and the version of a full id
_CLAUDE_ID = re.compile(r"^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?!\d)")

_EFFORT_SUFFIX = re.compile(r"^(?P<family>.+)-(?P<effort>low|medium|high|xhigh|max)$")
_EFFORT_END = re.compile(r"-(low|medium|high|xhigh|max)$")
_LABEL_EFFORT = re.compile(r"\s*\((?:Low|Medium|High|XHigh|Max)\)\s*$")


@dataclass
class ModelChoice:
    """One row of the model picker: a model and the efforts it accepts."""

    engine: str
    model: str            # what the user picks; for agy, the family without the effort
    label: str
    efforts: list[str] = field(default_factory=list)
    #: for agy: effort -> concrete model id
    ids: dict[str, str] = field(default_factory=dict)

    @property
    def lab(self) -> str:
        return lab_of(self.model)

    def resolve(self, effort: str | None) -> str:
        """Concrete model id to pass to the CLI."""
        if self.engine != "agy" or not self.ids:
            return self.model
        if effort and effort in self.ids:
            return self.ids[effort]
        for preferred in ("high", "medium", "low"):
            if preferred in self.ids:
                return self.ids[preferred]
        return next(iter(self.ids.values()))


def parse_agy_models(text: str) -> list[tuple[str, str]]:
    """``agy models`` prints ``id<TAB>label`` lines after a status line."""
    out = []
    for line in text.splitlines():
        if "\t" not in line:
            continue
        model_id, label = line.split("\t", 1)
        model_id = model_id.strip()
        if model_id and " " not in model_id:
            out.append((model_id, label.strip()))
    return out


def group_agy(models: list[tuple[str, str]]) -> list[ModelChoice]:
    """Fold ``gemini-4-neon-high`` and its siblings into one choice with efforts."""
    families: dict[str, ModelChoice] = {}
    for model_id, label in models:
        m = _EFFORT_SUFFIX.match(model_id)
        if m:
            family, effort = m.group("family"), m.group("effort")
            choice = families.setdefault(
                family, ModelChoice("agy", family, _LABEL_EFFORT.sub("", label))
            )
            choice.ids[effort] = model_id
        else:
            families[model_id] = ModelChoice("agy", model_id, label, ids={"": model_id})
    for choice in families.values():
        choice.efforts = [e for e in EFFORTS if e in choice.ids]
    return list(families.values())


def claude_choices() -> list[ModelChoice]:
    seen = served_claude_models()
    return [ModelChoice("claude", m, f"{label} {seen[m]}" if m in seen else label, list(EFFORTS))
            for m, label in CLAUDE_MODELS]


def _claude_file():
    return paths.data_dir() / "cache" / "claude-models.json"


def _claude_seen() -> dict:
    """``{"seen": {alias: {"id", "ts"}}, "scanned": ts}`` as kept in orq's data folder."""
    try:
        data = json.loads(_claude_file().read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("seen", {}), dict):
            return {"seen": data.get("seen", {}), "scanned": float(data.get("scanned") or 0)}
    except (OSError, ValueError, TypeError):
        pass
    return {"seen": {}, "scanned": 0.0}


def _keep_claude(data: dict) -> None:
    from .mailbox import atomic_write_text

    try:
        _claude_file().parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(_claude_file(), json.dumps(data))
    except OSError:
        pass                        # a label is never worth stopping anything for


def _note_claude(data: dict, alias: str, model_id: str, ts: float) -> bool:
    """Put into ``data`` that ``model_id`` answered ``alias`` at ``ts``, when it says something newer: a run that
    asked for a full id, or for another family, says nothing about what an alias serves."""
    found = _CLAUDE_ID.match(model_id or "")
    if alias not in [m for m, _ in CLAUDE_MODELS] or not found or found[1] != alias:
        return False
    if ts < float((data["seen"].get(alias) or {}).get("ts") or 0):
        return False
    data["seen"][alias] = {"id": model_id, "ts": ts}
    return True


def record_claude_model(alias: str, model_id: str, ts: float | None = None) -> None:
    """A run that asked for ``alias`` reported ``model_id`` as its model."""
    data = _claude_seen()
    if _note_claude(data, alias, model_id, time.time() if ts is None else ts):
        _keep_claude(data)


def _init_model(log) -> str:
    """The model of the last ``system/init`` event of a run's raw log (a resumed run appends to it)."""
    from .salud import log_lines

    model = ""
    for line in log_lines(log):
        if '"init"' not in line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("type") == "system" and obj.get("subtype") == "init":
            model = str(obj.get("model") or model)
    return model


def _scan_claude_runs(data: dict) -> None:
    """What the runs accounted since the last look say: their alias from the usage record, the model that answered
    from the run's own log. Both are local: nothing is launched and nothing goes to the network."""
    from .salud import log_patterns

    db = paths.data_dir() / "usage.sqlite"
    if not db.is_file():
        return
    names = [m for m, _ in CLAUDE_MODELS]
    conn = sqlite3.connect(db, timeout=5)
    try:
        rows = conn.execute(
            f"SELECT ts, agent_id, model FROM runs WHERE engine = 'claude' AND ok = 1 AND ts > ? AND model IN "
            f"({', '.join('?' for _ in names)}) ORDER BY ts DESC LIMIT 200", (data["scanned"], *names)).fetchall()
    finally:
        conn.close()
    done: set[str] = set()
    for ts, agent_id, alias in rows:
        if alias in done or not agent_id:
            continue                # only the newest run of each alias counts
        logs = [log for pattern in log_patterns(str(agent_id))
                for log in paths.data_dir().glob(f"state/*/logs/runs/{pattern}")]
        for log in sorted(logs, key=lambda p: abs(p.stat().st_mtime - ts)):
            if _note_claude(data, alias, _init_model(log), ts):
                done.add(alias)
                break
    if rows:
        data["scanned"] = max(row[0] for row in rows)
        _keep_claude(data)


def served_claude_models() -> dict[str, str]:
    """``{alias: version}`` of the last model orq saw answer each Claude alias; an alias never seen is not there."""
    data = _claude_seen()
    try:
        _scan_claude_runs(data)
    except (OSError, sqlite3.Error):
        pass
    out = {}
    for alias, seen in data["seen"].items():
        found = _CLAUDE_ID.match(str((seen or {}).get("id") or ""))
        if found:
            out[alias] = f"{found[2]}.{found[3]}" if found[3] else found[2]
    return out


def _cache_file():
    return paths.data_dir() / "cache" / "agy-models.json"


def cached_agy_models(max_age_s: float = 24 * 3600) -> list[tuple[str, str]] | None:
    try:
        data = json.loads(_cache_file().read_text(encoding="utf-8"))
        if time.time() - data["ts"] <= max_age_s:
            return [tuple(x) for x in data["models"]]
    except (OSError, ValueError, KeyError):
        pass
    return None


async def fetch_agy_models(timeout: float = 30) -> list[tuple[str, str]]:
    """Run ``agy models``. Empty list when agy is missing or the call fails."""
    exe = shutil.which("agy")
    if not exe:
        return []
    try:
        proc = await asyncio.create_subprocess_exec(
            exe, "models",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=agy_env(), creationflags=NO_WINDOW,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except (OSError, asyncio.TimeoutError):
        return []
    models = parse_agy_models(out.decode("utf-8", errors="replace"))
    if models:
        from .mailbox import atomic_write_text

        atomic_write_text(_cache_file(), json.dumps({"ts": time.time(), "models": models}))
    return models


def _agy_update_file():
    return paths.data_dir() / "cache" / "agy-update.json"


def agy_update_due(now: float | None = None) -> bool:
    """Whether a day has gone by since orq last ran ``agy update`` (or it never did)."""
    try:
        last = float(json.loads(_agy_update_file().read_text(encoding="utf-8"))["ts"])
    except (OSError, ValueError, KeyError, TypeError):
        return True
    return (time.time() if now is None else now) - last >= AGY_UPDATE_EVERY_S


async def update_agy(timeout: float = 600) -> tuple[bool, bool, str]:
    """Run ``agy update`` without a window: (it worked, it installed a newer version, what agy said).

    The update runs in agy's foreground path, not the detached ``--bg-updater``: whatever it starts shares
    this hidden console, so no window shows (checked on Windows 11 with agy 1.5.25)."""
    exe = shutil.which("agy")
    if not exe:
        return False, False, "no encuentro agy en el PATH"
    env = {k: v for k, v in os.environ.items() if k not in AGY_NO_AUTO_UPDATE}
    try:
        proc = await asyncio.create_subprocess_exec(
            exe, "update",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env, creationflags=NO_WINDOW,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except (OSError, asyncio.TimeoutError) as exc:
        return False, False, f"agy update no terminó: {exc or 'tiempo agotado'}"
    lines = [ln.strip() for ln in out.decode("utf-8", errors="replace").splitlines() if ln.strip()]
    said = lines[-1] if lines else ""
    ok = proc.returncode == 0
    # agy 1.5.25 says "(You are) Already on the latest version.", or "Found new version X." and then
    # "Update successful! Please restart agy."
    newer = ok and "already on the latest" not in " ".join(lines).lower()
    found = next((m.group(1) for ln in lines if (m := re.search(r"Found new version (\S+?)\.?$", ln))), None)
    if newer and found:
        said = f"versión {found}"
    from .mailbox import atomic_write_text

    try:
        atomic_write_text(_agy_update_file(), json.dumps({"ts": time.time(), "ok": ok, "said": said}))
    except OSError:
        pass
    return ok, newer, said or f"agy update terminó con código {proc.returncode}"


def ollama_choices() -> list[ModelChoice]:
    """Models installed in the local Ollama server. Empty when it is not running."""
    from ..adapters.ollama import get_json, is_derived

    out = []
    for entry in (get_json("/api/tags", timeout=1.5) or {}).get("models") or []:
        name = entry.get("name")
        if not name or is_derived(name):
            continue        # a copy orq made to load a model with more context is not another model
        details = entry.get("details") or {}
        size = (entry.get("size") or 0) / 2 ** 30
        label = " ".join(x for x in (details.get("parameter_size"), details.get("quantization_level"), f"{size:.0f} GB") if x)
        shown = get_json("/api/show", timeout=1.5, payload={"model": name}) or {}
        capabilities = shown.get("capabilities") or []
        if "tools" not in capabilities:
            continue        # without tool calls it cannot read a file, let alone edit one
        efforts = ["low", "medium", "high", "xhigh"] if "thinking" in capabilities else []
        out.append(ModelChoice("ollama", name, f"local · {label}", efforts))
    return out


def codex_choices() -> list[ModelChoice]:
    """OpenAI through the Codex CLI, when it is installed. ``codex`` means the model the person's ChatGPT
    account uses by default; any other name is passed to Codex as is."""
    import shutil
    if not shutil.which("codex"):
        return []
    return [ModelChoice("codex", "codex", "Codex (modelo de tu cuenta)", ["low", "medium", "high", "xhigh"])]


_installed: tuple[float, list[str]] = (0.0, [])


def installed_quota_engines(max_age_s: float = 300) -> list[str]:
    """The engines with a quota that this computer can run (claude, agy, codex), found as ``orq doctor`` finds
    them: their CLI on the PATH. Kept a few minutes: the phone's state asks for it every couple of seconds."""
    global _installed
    from ..adapters import get_adapter
    from ..config import QUOTA_ENGINES

    now = time.monotonic()
    if _installed[0] and now - _installed[0] < max_age_s:
        return list(_installed[1])
    found = [engine for engine in QUOTA_ENGINES if get_adapter(engine).executable()]
    _installed = (now, found)
    return list(found)


#: How to sign in to the engines whose CLI can say by itself, locally, whether it has a session. An installed
#: engine without one fails its first ticket with a 401. agy is not here: it has no command for this (``agy
#: models`` and ``agy usage`` go to Google).
SIGN_IN = {"codex": "codex login", "claude": "claude auth login"}
#: the most one check may take; the checks of several engines run at the same time
LOGIN_TIMEOUT_S = 5.0
#: how long an answer is kept, on disk: every ``orq`` command is a process of its own
LOGIN_KEEP_S = 300.0


def _login_cache_file():
    return paths.data_dir() / "cache" / "sessions.json"


def _login_argv(engine: str, env: dict[str, str]) -> list[str] | None:
    from ..adapters import get_adapter

    adapter = get_adapter(engine)
    if engine == "codex":
        return adapter.login_argv(env)
    return [adapter.executable(), "auth", "status"]


def _claude_signed_in(said: str) -> bool | None:
    """What ``claude auth status`` printed (JSON). Only Anthropic's own sign-in is judged: with another
    provider (Bedrock, Vertex) orq cannot tell."""
    try:
        data = json.loads(said[said.index("{"):said.rindex("}") + 1])
    except ValueError:
        return None
    if data.get("loggedIn") is True:
        return True
    return False if data.get("loggedIn") is False and data.get("apiProvider") == "firstParty" else None


def _end_tree(proc: subprocess.Popen) -> None:
    """Kill a check that did not finish, with whatever it started."""
    import psutil

    try:
        for child in psutil.Process(proc.pid).children(recursive=True):
            child.kill()
    except (psutil.Error, OSError):
        pass
    proc.kill()
    try:
        proc.wait(2)
    except subprocess.TimeoutExpired:
        pass


def _signed_in(engine: str) -> bool | None:
    """Ask the engine's CLI. None when it did not run, did not finish in time or did not say."""
    from ..adapters import get_adapter

    env = get_adapter(engine).environment(dict(os.environ))     # the one its agents will run with
    argv = _login_argv(engine, env)
    if argv is None:
        return None
    # to a file, not a pipe: a child of the CLI that outlives it cannot keep orq waiting
    with tempfile.TemporaryFile() as out:
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    env=env, creationflags=NO_WINDOW)
        except OSError:
            return None
        try:
            code = proc.wait(LOGIN_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _end_tree(proc)
            return None
        out.seek(0)
        said = out.read().decode("utf-8", errors="replace")
    if engine == "codex":
        return get_adapter(engine).signed_in(code, said)
    return _claude_signed_in(said)


def signed_out(engines: Iterable[str]) -> set[str]:
    """Of ``engines``, those installed here that answer that they have no session. Whatever cannot be told is
    left out. "No session" is not kept, so that signing in shows at once; "signed in" and "cannot tell" are,
    for LOGIN_KEEP_S."""
    from ..adapters import get_adapter
    from .mailbox import atomic_write_text

    try:
        cache = dict(json.loads(_login_cache_file().read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        cache = {}
    now = time.time()
    wanted = set(engines)
    ask = []
    for engine in SIGN_IN:
        kept = cache.get(engine)
        if (engine in wanted and not (isinstance(kept, (int, float)) and 0 <= now - kept < LOGIN_KEEP_S)
                and get_adapter(engine).executable()):
            ask.append(engine)
    if not ask:
        return set()
    with ThreadPoolExecutor(len(ask)) as pool:
        answers = dict(zip(ask, pool.map(_signed_in, ask)))
    cache.update({engine: now for engine, answer in answers.items() if answer is not False})
    try:
        atomic_write_text(_login_cache_file(), json.dumps(cache))
    except OSError:
        pass
    return {engine for engine, answer in answers.items() if answer is False}


async def all_choices(refresh: bool = False) -> list[ModelChoice]:
    """Everything the picker can offer: Claude aliases, agy's live catalogue and local models."""
    agy = None if refresh else cached_agy_models()
    if agy is None:
        agy = await fetch_agy_models()
    if not agy:
        agy = cached_agy_models(max_age_s=10 * 365 * 24 * 3600) or []
    local = await asyncio.to_thread(ollama_choices)
    return claude_choices() + group_agy(agy) + codex_choices() + local


def resolve_model(engine: str, model: str, effort: str | None) -> str:
    """Concrete id for the CLI. For agy, ``gemini-4-neon`` + ``high`` -> ``gemini-4-neon-high``."""
    if engine != "agy":
        return model
    if _EFFORT_SUFFIX.match(model):
        return model
    known = cached_agy_models(max_age_s=10 * 365 * 24 * 3600) or []
    for choice in group_agy(known):
        if choice.model == model:
            return choice.resolve(effort)
    return f"{model}-{effort}" if effort else model


_VERSION_TAIL = re.compile(r"(-\d+)+$")


def model_tag(model: str, effort: str | None = None) -> str:
    """Short name of a model with its effort: ``opus high``, ``neon high``, ``flash low``."""
    name = model
    tail = _EFFORT_END.search(name)
    if tail:
        effort = effort or tail.group(1)
        name = name[: tail.start()]
    for prefix in ("gemini-pro-", "gemini-", "claude-"):
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    name = re.sub(r"^\d+(\.\d+)?-", "", name)       # "4-neon" -> "neon", "3.8-flash" -> "flash"
    name = _VERSION_TAIL.sub("", name) or model      # "opus-5-5" -> "opus"
    return f"{name} {effort}" if effort else name


def model_problem(engine: str, model: str) -> str | None:
    """Why ``engine:model`` cannot run, with what it probably meant; None when it can, or when orq cannot
    tell (agy's list not fetched yet, Ollama off). Without it, a wrong name in a profile (``claude:sonnet-5``)
    is found only when the agent that uses it fails with api_error."""
    import difflib

    if engine == "claude":
        names = [m for m, _ in CLAUDE_MODELS]
        if model in names or re.match(r"^claude-[a-z]+-\d", model):
            return None
        near = difflib.get_close_matches(model.split("-")[0], names, n=1) or difflib.get_close_matches(model, names, n=1)
        return (f"Claude no conoce el modelo «{model}»: usa un alias ({', '.join(names)}) o un id completo "
                f"(claude-<modelo>-<versión>)" + (f". ¿Querías «{near[0]}»?" if near else ""))
    if engine == "agy":
        known = cached_agy_models(max_age_s=10 * 365 * 24 * 3600) or []
        if not known:
            return None
        ids = {m for m, _ in known}
        families = {c.model for c in group_agy(known)}
        if model in ids or model in families:
            return None
        near = difflib.get_close_matches(model, sorted(families | ids), n=2)
        return (f"agy no tiene el modelo «{model}» (orq models los lista)" + (f". ¿Querías {' o '.join(f'«{n}»' for n in near)}?" if near else ""))
    if engine == "ollama":
        names = [c.model for c in ollama_choices()]
        if not names or model in names or model.split(":")[0] in {n.split(":")[0] for n in names}:
            return None
        near = difflib.get_close_matches(model, names, n=1)
        return f"Ollama no tiene «{model}» instalado" + (f". ¿Querías «{near[0]}»?" if near else "")
    return None
