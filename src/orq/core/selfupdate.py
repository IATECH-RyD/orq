"""``orq self-update``: put orq up to date from its repository, without anybody closing and reopening sessions.

Until now an update meant: close every ``orq rc`` session, ``uv tool install --reinstall <repo>`` (orq is
installed as a copy), open the sessions again and publish the app apart. This does the same on its own:

1. it waits until no agent works and no ticket is being integrated in any open session (an integration is
   never cut halfway: it would leave its locks taken);
2. it closes the sessions, reinstalls, and opens each again in its folder, with its Maestro and its
   conversation (a session reopened in a folder resumes both);
3. it publishes the app when a newer one was built (``android/build/orq.apk.json``) than the last published;
4. it says whether the relay's web client changed, which the relay's own host deploys.

A Maestro that launched it was waiting for it to go on: it gets the result in its session's inbox
(core/eventos.py), which wakes it when the session opens again. The news of orq go with that first message
(core/maestro.py). The person who launched it is not waiting, and nobody is woken.

On Windows a program cannot be replaced while it runs, and the sessions to close may be the very ones that
asked for the update (a Maestro). So the command only plans and hands the work to a worker that runs from
the repository's own environment (``uv run --project <repo>``), detached: ``orq.exe`` has exited by then and
the worker is nobody's child. What the worker did is in ``logs/self-update.log`` and ``self-update.json``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .. import __version__, paths
from . import models as M
from .events import shorten

#: a fleet file older than this is a session that is not writing it any more (it writes every few seconds)
FLEET_FRESH_S = 30.0
#: fleet states of an agent at work (core/fleet.py LIVE_STATES, plus a silence that may still be work)
WORKING = {"ARRANCANDO", "PENSANDO", "HERRAMIENTA", "ESPERA PROCESO", "SUBAGENTE", "REINTENTO", "SILENCIO"}
POLL_S = 15.0


@dataclass
class Session:
    name: str
    pid: int
    state_dir: str
    root: str
    home: bool


@dataclass
class Plan:
    repo: str
    sessions: list[Session] = field(default_factory=list)
    wait_min: float = 30.0
    #: do not wait for agents at work; an integration is still waited for
    now: bool = False
    app: bool = True
    from_version: str = __version__
    stamp: str = field(default_factory=lambda: time.strftime("%Y%m%d-%H%M%S"))


def log_file() -> Path:
    return paths.data_dir() / "logs" / "self-update.log"


def status_file() -> Path:
    return paths.data_dir() / "self-update.json"


def app_file() -> Path:
    """The app the relay hands out now, as the last ``orq rc app`` published it."""
    return paths.data_dir() / "rc" / "app-publicada.json"


# -- where orq comes from ------------------------------------------------------

def uv() -> str | None:
    return shutil.which("uv")


def installed_from() -> Path | None:
    """The folder ``uv tool install`` copied orq from, read from uv's receipt for the tool."""
    tool = uv()
    if not tool:
        return None
    try:
        out = subprocess.run([tool, "tool", "dir"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                             creationflags=_NO_WINDOW).stdout.strip()
        receipt = Path(out) / "orq" / "uv-receipt.toml"
        data = tomllib.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, subprocess.SubprocessError, tomllib.TOMLDecodeError):
        return None
    for req in (data.get("tool") or {}).get("requirements") or []:
        if isinstance(req, dict) and req.get("name") == "orq" and req.get("directory"):
            return Path(req["directory"])
    return None


_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


# -- what is open, and whether it is busy -----------------------------------------

def _root_of(pid: int, state_dir: Path) -> Path | None:
    """The project folder of an open session: the folder its process runs in, checked against its state."""
    import psutil

    try:
        cwd = Path(psutil.Process(pid).cwd())
    except (psutil.Error, OSError):
        cwd = None
    if cwd is not None and paths.project_key(cwd) == state_dir.name:
        return cwd
    from ..config import known_projects
    from ..rc import projects

    for candidate in [projects.home(), *(root for _, root, _ in known_projects())]:
        try:
            if paths.project_key(candidate) == state_dir.name:
                return candidate
        except OSError:
            continue
    return None


def open_sessions() -> list[Session]:
    from ..rc import projects

    out = []
    for name, pid, state_dir in projects.running():
        root = _root_of(pid, state_dir)
        if root is None:
            continue                        # cannot be reopened where it was: left alone, and said so
        out.append(Session(name, pid, str(state_dir), str(root), projects.is_home(root)))
    return out


def unknown_sessions(known: list[Session]) -> list[str]:
    from ..rc import projects

    kept = {s.pid for s in known}
    return [name for name, pid, _ in projects.running() if pid not in kept]


def busy(session: Session, now_too: bool = False) -> list[str]:
    """Why this session should not be closed yet: integrations always, agents at work unless ``now_too``."""
    state = Path(session.state_dir)
    why: list[str] = []
    from .mailbox import Mailbox

    try:
        tickets = Mailbox(state / "mailbox").list()
    except Exception:
        tickets = []
    merging = [t.id for t in tickets if t.state == M.MERGING]
    if merging:
        why.append(f"integrando {', '.join(merging)}")
    if now_too:
        return why
    try:
        fleet = json.loads((state / "fleet.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        fleet = None
    if fleet and time.time() - float(fleet.get("ts") or 0) < FLEET_FRESH_S:
        working = [f"{a.get('number')} {a.get('role')}" for a in fleet.get("agents") or []
                   if a.get("state") in WORKING]
        if working:
            why.append("trabajando: " + ", ".join(working))
    return why


# -- the app -----------------------------------------------------------------------

def built_app(repo: Path) -> tuple[Path, dict] | None:
    apk = repo / "android" / "build" / "orq.apk"
    try:
        meta = json.loads((repo / "android" / "build" / "orq.apk.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return (apk, meta) if apk.is_file() and meta.get("code") else None


def published_code() -> int:
    try:
        return int(json.loads(app_file().read_text(encoding="utf-8")).get("code") or 0)
    except (OSError, ValueError, TypeError):
        return 0


def remember_published(meta: dict) -> None:
    """Called by ``orq rc app`` after the relay took the APK."""
    from .mailbox import atomic_write_text

    path = app_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({"code": meta.get("code"), "name": meta.get("name"), "ts": time.time()}))


def app_to_publish(repo: Path) -> tuple[Path, dict] | None:
    built = built_app(repo)
    if built and int(built[1]["code"]) > published_code():
        return built
    return None


# -- the last update ------------------------------------------------------------------

def last_status() -> dict:
    try:
        return json.loads(status_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _git(repo: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                              creationflags=_NO_WINDOW).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def relay_changed(repo: Path, since_commit: str | None) -> list[str]:
    """The relay's files that changed since the last update (its web client is served by the relay's host)."""
    if not since_commit:
        return []
    out = _git(repo, "diff", "--name-only", f"{since_commit}..HEAD", "--", "relay/")
    return [line for line in out.splitlines() if line.strip()]


# -- the command: plan and hand over --------------------------------------------------

def describe(plan: Plan) -> str:
    lines = [f"orq {plan.from_version} desde {plan.repo}"]
    if plan.sessions:
        lines.append("Sesiones que se cierran y se vuelven a abrir:")
        for s in plan.sessions:
            why = busy(s, plan.now)
            lines.append(f"  {s.name:<20} {s.root}" + (f"   (espera: {'; '.join(why)})" if why else ""))
    else:
        lines.append("No hay sesiones abiertas: solo se reinstala.")
    lost = unknown_sessions(plan.sessions)
    if lost:
        lines.append("No se sabe en qué carpeta reabrir: " + ", ".join(lost) + " (se dejan como están)")
    app = app_to_publish(Path(plan.repo)) if plan.app else None
    if app and asked_by_someone_else():
        lines.append(f"La app {app[1].get('name')} (versión {app[1].get('code')}) no se publica: es de la persona "
                     f"(orq rc app android/build/orq.apk).")
    elif app:
        lines.append(f"Se publica la app {app[1].get('name')} (versión {app[1].get('code')}; "
                     f"la publicada es la {published_code() or 'ninguna'}).")
    return "\n".join(lines)


class Refused(RuntimeError):
    """Whoever asks may not update orq."""


def _ticket_folders() -> list[str]:
    """Where the projects orq knows have their tickets' folders: ``[worktrees] dir`` may be anywhere."""
    from ..config import known_projects, load_profile
    from .worktrees import bases

    out: list[str] = []
    for _, root, _ in known_projects():
        try:
            out += [str(base) for base in bases(load_profile(root))]
        except Exception:
            continue                        # one unreadable profile does not open the rest
    return out


def refuse_agents() -> None:
    """``Refused`` unless the person or the Maestro runs this (core/caller.py)."""
    from . import caller

    why = caller.self_update_refusal(caller.who(work_folders=_ticket_folders()))
    if why:
        raise Refused(why)


def start_worker(plan: Plan) -> Path:
    """Write the plan and start the worker on its own; returns the plan's file. ``Refused`` for an agent of a ticket,
    whoever called this."""
    refuse_agents()
    folder = paths.ensure(paths.data_dir() / "self-update")
    plan_path = folder / f"plan-{plan.stamp}.json"
    plan_path.write_text(json.dumps(asdict(plan), ensure_ascii=False, indent=2), encoding="utf-8")
    log = log_file()
    log.parent.mkdir(parents=True, exist_ok=True)
    tool = uv()
    if not tool:
        raise RuntimeError("no se encuentra uv")
    # --no-sync: the repository's .venv may be in use (a test, an editor); the worker only needs its code
    command = [tool, "run", "--no-sync", "--project", plan.repo, "python", "-m", "orq.core.selfupdate", str(plan_path)]
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    env.pop("VIRTUAL_ENV", None)
    with log.open("ab") as out:
        out.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} orq self-update ({plan.stamp})\n".encode("utf-8"))
        out.flush()
        common = dict(cwd=plan.repo, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env,
                      close_fds=True)
        if sys.platform == "win32":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            try:
                subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **common)
            except OSError:
                subprocess.Popen(command, creationflags=flags, **common)
        else:
            subprocess.Popen(command, start_new_session=True, **common)
    return plan_path


# -- the worker --------------------------------------------------------------------------

def _say(text: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {text}", flush=True)


def _ancestors() -> set[int]:
    import psutil

    out = {os.getpid()}
    try:
        for p in psutil.Process().parents():
            out.add(p.pid)
    except psutil.Error:
        pass
    return out


def stop_session(pid: int, wait: float = 15.0) -> None:
    """Close a session and what it launched, never this worker or what runs it."""
    import psutil

    mine = _ancestors()
    try:
        proc = psutil.Process(pid)
        family = [p for p in [*proc.children(recursive=True), proc] if p.pid not in mine]
    except psutil.Error:
        return
    for p in family:
        try:
            p.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(family, timeout=wait)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass


def reinstall(repo: Path, tries: int = 4) -> tuple[bool, str]:
    """``uv tool install --reinstall``; a moment later again if a file was still in use (an ``orq lock`` of the CI)."""
    tool = uv()
    if not tool:
        return False, "no se encuentra uv"
    out = ""
    for attempt in range(tries):
        done = subprocess.run([tool, "tool", "install", "--reinstall", str(repo)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=600, creationflags=_NO_WINDOW, env=clean_env())
        out = (done.stdout + done.stderr).strip()
        if done.returncode == 0:
            return True, out
        _say(f"la reinstalación falló (intento {attempt + 1}): {out[-300:]}")
        time.sleep(10)
    return False, out


def clean_env() -> dict:
    """The environment of this computer without the repository's own: the worker runs inside
    ``uv run --project <repo>``, whose ``.venv`` comes first in PATH (otherwise the sessions would reopen
    with the repository's editable ``orq`` instead of the installed one)."""
    env = dict(os.environ)
    venv = env.pop("VIRTUAL_ENV", None)
    parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    if venv:
        base = os.path.normcase(os.path.normpath(venv))
        parts = [p for p in parts if not os.path.normcase(os.path.normpath(p)).startswith(base)]
    parts = [p for p in parts if ".venv" not in os.path.normcase(p)]
    env["PATH"] = os.pathsep.join(parts)
    env.pop("UV_PROJECT_ENVIRONMENT", None)
    return env


def installed_orq() -> str | None:
    """The ``orq`` that ``uv tool install`` put on this computer (its bin folder), never a project's."""
    tool = uv()
    if tool:
        try:
            out = subprocess.run([tool, "tool", "dir", "--bin"], capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=30, creationflags=_NO_WINDOW, env=clean_env()).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            out = ""
        for name in ("orq.exe", "orq"):
            candidate = Path(out) / name if out else None
            if candidate is not None and candidate.is_file():
                return str(candidate)
    return shutil.which("orq", path=clean_env().get("PATH"))


def installed_version() -> str:
    orq = installed_orq()
    if not orq:
        return "?"
    try:
        out = subprocess.run([orq, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=_NO_WINDOW)
        return out.stdout.strip().removeprefix("orq ").strip() or "?"
    except (OSError, subprocess.SubprocessError):
        return "?"


#: who an orq process says it is (core/caller.py ``stamp``): the Maestro's, an agent's or a gate's
IDENTITY = ("ORQ_MODE", "ORQ_ROLE", "ORQ_TICKET", "ORQ_AGENT", "ORQ_MODEL", "ORQ_PROJECT")


def asked_by_someone_else() -> bool:
    """Whether the ``orq self-update`` that started this worker was run by the Maestro or an agent, not the person."""
    return bool(os.environ.get("ORQ_MODE"))


def maestro_to_wake() -> Path | None:
    """The state folder of the project whose Maestro ran this ``orq self-update``; None when the person (or
    anybody else) did. From the identity its process handed to this worker (core/caller.py ``stamp``)."""
    from .caller import MAESTRO

    root = os.environ.get("ORQ_PROJECT")
    if os.environ.get("ORQ_MODE") != MAESTRO or not root:
        return None
    from ..config import load_profile

    try:
        return load_profile(Path(root)).state_dir
    except Exception:
        return None


def wake_text(status: dict) -> str:
    """What the Maestro that asked for the update reads when it is over."""
    end = (f"terminó bien: orq {status.get('from_version')} → {status.get('to_version')} ({status.get('commit')})"
           if status.get("ok") else "no se completó")
    notes = " ".join(status.get("notes") or [])
    return (f"La actualización de orq que lanzaste (orq self-update) {end}. {notes} Sigue con lo que ibas a hacer "
            f"con ella; lo que cambió en orq: `orq novedades`, y el detalle: `orq self-update --estado`.")


def wake_maestro(status: dict) -> None:
    """Leave the result in the inbox of the Maestro that asked for the update. After the sessions were closed, so
    that the one closing does not take it. Never raises: the update is over either way."""
    state = maestro_to_wake()
    if state is None:
        return
    from . import eventos

    try:
        eventos.post(state, wake_text(status), "orq")
    except OSError as exc:
        _say(f"no se pudo dejar el aviso al Maestro: {exc}")


def reopen(session: Session) -> bool:
    """Open again a session this worker closed. Without the identity of whoever asked for the update: reopening
    what was open is not a new decision, and ``orq rc`` refuses the Maestro (the session of ``orq remote`` is it),
    so with it the sessions would stay closed."""
    orq = installed_orq()
    if not orq:
        return False
    args = [orq, "rc", *(["home"] if session.home else []), "--background"]
    env = {k: v for k, v in clean_env().items() if k not in IDENTITY}
    done = subprocess.run(args, cwd=session.root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=120, creationflags=_NO_WINDOW, env=env)
    _say(f"{session.name}: {(done.stdout + done.stderr).strip()}")
    return done.returncode == 0


def publish_app(apk: Path) -> bool:
    orq = installed_orq()
    if not orq:
        return False
    done = subprocess.run([orq, "rc", "app", str(apk)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=900, creationflags=_NO_WINDOW, env=clean_env())
    _say((done.stdout + done.stderr).strip())
    return done.returncode == 0


def _why(exc: Exception) -> str:
    return shorten(" ".join(f"{type(exc).__name__}: {exc}".split()), 300)


def run_worker(plan: Plan, *, sleep=time.sleep) -> dict:
    """Do the planned update. Whatever raises or runs out of time on the way, it ends in a status that says it was
    not completed, with the sessions it closed opened again if they can be and the Maestro that waits told."""
    repo = Path(plan.repo)
    status: dict = {"stamp": plan.stamp, "started": time.time(), "from_version": plan.from_version, "ok": False,
                    "repo": plan.repo, "sessions": [s.name for s in plan.sessions], "notes": []}
    previous = last_status()
    closed: list[Session] = []              # stopped and not opened again yet
    reopened: list[str] = []
    broken: list[str] = []                  # what raised: any of it and the update was not completed

    def finish(ok: bool, note: str = "") -> dict:
        if note:
            status["notes"].append(note)
            _say(note)
        status["ok"] = ok
        status["ended"] = time.time()
        try:
            status_file().parent.mkdir(parents=True, exist_ok=True)
            status_file().write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            _say(f"no se pudo guardar el resultado: {exc}")
        wake_maestro(status)
        return status

    def open_again() -> None:
        while closed:
            s = closed.pop(0)
            try:
                if reopen(s):
                    reopened.append(s.name)
            except Exception as exc:
                broken.append(f"al reabrir {s.name}, {_why(exc)}")
                _say(broken[-1])
        status["reopened"] = list(reopened)

    try:
        return _update(plan, status, previous, closed, reopened, broken, open_again, finish, sleep)
    except Exception as exc:
        broken.append(_why(exc))
        open_again()
        return finish(False, f"La actualización se cortó: {'; '.join(broken)}. Mira logs/self-update.log.")


def _update(plan: Plan, status: dict, previous: dict, closed: list[Session], reopened: list[str], broken: list[str],
            open_again, finish, sleep) -> dict:
    """The steps of ``run_worker``, which catches what they raise."""
    repo = Path(plan.repo)
    deadline = time.time() + plan.wait_min * 60
    while True:
        waiting = {s.name: busy(s, plan.now) for s in plan.sessions}
        waiting = {k: v for k, v in waiting.items() if v}
        if not waiting:
            break
        if time.time() >= deadline:
            return finish(False, "No se actualizó: tras esperar, seguía " +
                          "; ".join(f"{k} {', '.join(v)}" for k, v in waiting.items()) + ". Las sesiones siguen como estaban.")
        _say("esperando: " + "; ".join(f"{k} {', '.join(v)}" for k, v in waiting.items()))
        sleep(POLL_S)

    for s in plan.sessions:
        _say(f"cerrando {s.name} (proceso {s.pid})")
        closed.append(s)
        stop_session(s.pid)
    try:
        ok, out = reinstall(repo)
    except Exception as exc:
        ok, out = False, _why(exc)
        broken.append(f"al reinstalar, {out}")
    status["reinstall"] = out[-2000:]
    version = installed_version()
    status["to_version"] = version
    status["commit"] = _git(repo, "rev-parse", "--short", "HEAD")
    if ok:
        _say(f"orq reinstalado: {version} ({status['commit']})")
    open_again()
    if len(reopened) != len(plan.sessions):
        missing = [s.name for s in plan.sessions if s.name not in reopened]
        status["notes"].append(f"No se reabrieron: {', '.join(missing)}. Ábrelas con orq rc --background desde su carpeta.")
    if plan.app:
        app = app_to_publish(repo)
        if app and asked_by_someone_else():
            # publishing the app the phones install stays the person's (core/caller.py RC_KEPT), with full power too
            note = (f"La app {app[1].get('name')} (versión {app[1].get('code')}) queda pendiente: publicarla es de la "
                    f"persona, y esta actualización no la pidió ella. Publícala con orq rc app android/build/orq.apk")
            status["notes"].append(note)
            _say(note)
        elif app:
            try:
                published = publish_app(app[0])
            except Exception as exc:
                published = False
                broken.append(f"al publicar la app, {_why(exc)}")
            if published:
                status["notes"].append(f"Publicada la app {app[1].get('name')} (versión {app[1].get('code')}).")
            else:
                status["notes"].append("No se pudo publicar la app: orq rc app android/build/orq.apk")
    changed = relay_changed(repo, previous.get("commit"))
    if changed:
        status["notes"].append(f"Cambió el relé ({len(changed)} archivos, p. ej. {changed[0]}): su web la despliega "
                               "el servidor del relé (git pull y docker compose up -d --build en relay/).")
    if not ok:
        return finish(False, "La reinstalación falló: orq sigue con la versión anterior. Mira logs/self-update.log."
                             + (f" ({'; '.join(broken)})" if broken else ""))
    if broken:
        return finish(False, f"orq quedó en {version}, pero la actualización no se completó: {'; '.join(broken)}. "
                             "Mira logs/self-update.log.")
    return finish(True, f"Actualizado a orq {version}.")


def main(argv: list[str]) -> int:
    data = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    data["sessions"] = [Session(**s) for s in data.get("sessions") or []]
    status = run_worker(Plan(**data))
    return 0 if status.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
