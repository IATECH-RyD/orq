"""Lo que comparten varias familias de órdenes: el perfil, quién llama, el poder pleno y lo que se imprime igual."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .. import paths
from ..config import MaestroSpec, Profile, load_profile
from ..adapters.base import WEB_TOOLS
from ..core import models as M
from ..core.models import AgentReq, Ticket
from ..core.quota import POOL_LABEL, POOL_OPENAI, QuotaBoard, fmt_remaining
from ..core.review import NOT_INDEPENDENT


def _stdin_text() -> str:
    """What was piped in, read as UTF-8. Left to itself, Python on Windows reads a pipe in the console's
    code page, and every accent of a message written by Git Bash or another program arrives broken."""
    buffer = getattr(sys.stdin, "buffer", None)
    if buffer is None:                  # a host that replaced stdin with a text stream
        return sys.stdin.read()
    data = buffer.read()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        import locale

        return data.decode(locale.getpreferredencoding(False) or "utf-8", errors="replace")


def _profile(args: argparse.Namespace) -> Profile:
    # -C first; then the project orq launched this process for (ORQ_PROJECT): agy runs the Maestro's
    # commands in the last folder added to its session (orq's data folder), not in the project
    chosen = getattr(args, "project", None) or os.environ.get("ORQ_PROJECT")
    return load_profile(Path(chosen) if chosen else None)


def _caller(args: argparse.Namespace) -> str:
    """Who runs this command: ``humano``, ``maestro`` or ``agente:<rol>`` (core.caller)."""
    from ..core import caller

    if os.environ.get("ORQ_MODE"):
        return caller.who()
    folders: list[str] = []
    try:
        profile = _profile(args)
        from ..core import worktrees
        from ..core.mailbox import Mailbox

        folders += [str(base) for base in worktrees.bases(profile)]
        folders += [t.worktree for t in Mailbox(profile.state_dir / "mailbox").list() if t.worktree]
    except Exception:
        pass            # with what was read until then: failing to read never makes an agent the person
    return caller.who(work_folders=folders)


def _pleno_for(args: argparse.Namespace, who: str | None = None):
    """The full power (core/pleno.py) when this command's caller is the Maestro and it is on; None otherwise."""
    from ..core import caller, pleno

    who = who or _caller(args)
    if who != caller.MAESTRO:
        return None
    try:
        if _other_project(args):
            return None             # the Maestro of another project (-C): this project's full power is not its own
        return pleno.power(_profile(args), who)
    except Exception:
        return None


def _other_project(args: argparse.Namespace) -> bool:
    """Whether this command is about a project other than the one of the Maestro that runs it (``-C``): its
    ``ORQ_PROJECT`` (core/caller.py ``stamp``) has another state folder. False without one."""
    own = os.environ.get("ORQ_PROJECT")
    if not own:
        return False
    return Path(load_profile(Path(own)).state_dir).resolve() != Path(_profile(args).state_dir).resolve()


def _by(args: argparse.Namespace) -> str:
    """Who a ticket's history says acted: the caller, or ``maestro (poder pleno)`` when it acts with full power."""
    from ..core import pleno

    who = _caller(args)
    return pleno.BY if _pleno_for(args, who) is not None else who


#: kinds that write code and get a reviewer of another laboratory unless they are created with --sin-revision
REVIEWED_KINDS = ("implement", "spike")


#: what a ticket created without a reviewer says in its first history line (``orq ticket show`` and the app read it)
NO_REVIEW_NOTE = "creado sin revisión (--sin-revision)"


def _agents_of(ticket) -> list:
    """(what it does, the agent) for the author and the reviewers of a ticket."""
    named = [("el autor", ticket.author)] if ticket.author is not None else []
    return named + [("el revisor", review) for review in ticket.reviews]


def _warn_signed_out(ticket, no_session: set[str], before=None) -> None:
    """Say which of the ticket's agents run on an engine with no session; with ``before``, only those it did not
    have then. It never blocks: there is time to sign in before the ticket runs."""
    from ..core.catalog import SIGN_IN

    had = {(what, agent.label()) for what, agent in _agents_of(before)} if before is not None else set()
    for what, agent in _agents_of(ticket):
        if agent.engine in no_session and (what, agent.label()) not in had:
            print(f"Aviso: {agent.engine} está sin sesión en este ordenador y {what} ({agent.label()}) fallará así: "
                  f"inicia sesión con {SIGN_IN[agent.engine]}.", file=sys.stderr)


def _agent(text: str, role: str) -> AgentReq:
    spec = MaestroSpec.parse(text)
    if spec is None:
        raise SystemExit("falta el agente: usa motor:modelo[@esfuerzo]")
    from ..core.catalog import model_problem

    problem = model_problem(spec.engine, spec.model)
    if problem:
        raise SystemExit(f"Ticket rechazado: {problem}")
    return AgentReq(engine=spec.engine, model=spec.model, effort=spec.effort, role=role)


def print_quota(board: QuotaBoard) -> None:
    if not board.pools:
        print("  (sin datos todavía: se llenan con la primera ejecución de cada motor)")
    for key, pool in board.pools.items():
        if key == "local":
            print(f"  {POOL_LABEL.get(key, key):<20} sin límite (modelos en este ordenador)")
            continue
        parts = []
        for name, window in sorted(pool.windows.items()):
            if window.resets_at is not None and window.resets_at < time.time():
                # what was measured belongs to a window that has already started over
                parts.append(f"{name} ya se restableció (sin medir desde entonces)")
            else:
                parts.append(f"{name} {window.used:.0%} usado, se restablece en {fmt_remaining(window.resets_in())}")
        if not parts:
            # Codex says nothing of its windows; any other pool without them was cut before being measured
            parts.append("sin límite conocido" if key == POOL_OPENAI else "sin datos de sus ventanas")
        if pool.retry_at > time.time():
            parts.append(f"cortada; se prueba otra vez a las {time.strftime('%H:%M', time.localtime(pool.retry_at))}")
        age = int(time.time() - pool.seen) if pool.seen else None
        seen = f" (medido hace {age // 60} min)" if age is not None else ""
        print(f"  {POOL_LABEL.get(key, key):<20} " + " | ".join(parts) + seen)
    if board.overage:
        risk = "SÍ" if board.billing_risk else "no"
        print(f"  Excedente de Claude: {board.overage.get('status')} ({board.overage.get('reason') or 'sin motivo'}); puede facturar: {risk}")


def print_tickets(tickets: list[Ticket], show_all: bool = False, waits: dict | None = None) -> None:
    """Next to each, why it does not move on and since when, or what it waits for the person for
    (``Ticket.standing_line``). ``waits``: the tickets in the queue of a lock (``locks.ticket_waits``)."""
    shown = [t for t in tickets if show_all or t.state not in (M.DONE, M.CANCELLED)]
    if not shown:
        print("  (ningún ticket abierto)")
    for t in shown:
        why = t.standing_line(waits[t.id].text if waits and t.id in waits else "")
        print(f"  {t.id:<8} {t.state_label():<15} r{t.round} {t.labs_line():<10} {t.kind:<12} {t.title}"
              + (f"  · auditoría {NOT_INDEPENDENT}" if t.same_lab_audit else "")
              + (f"  · {why}" if why else ""))


class ConsolePrinter:
    """Prints normalized events as readable lines, for ``orq ask`` and ``orq run``."""

    def __init__(self, verbose: bool = False, prefix: bool = False) -> None:
        self.verbose = verbose
        self.prefix = prefix
        self._typing = False

    def __call__(self, ev) -> None:
        from ..core import events as E

        tag = f"[{ev.agent_id.split('-')[0] if ev.agent_id else ''}] " if self.prefix else ""
        indent = "    " if ev.parent else ""
        kind = ev.kind
        if kind == E.TEXT_DELTA:
            return
        if kind == E.INIT:
            print(f"{tag}{indent}· {ev.summary} · {ev.data.get('model')} · permisos {ev.data.get('permission_mode')}")
        elif kind == E.TEXT:
            print(f"{tag}{indent}{ev.data.get('text', '').rstrip()}")
        elif kind == E.TOOL_START:
            print(f"{tag}{indent}  > {ev.summary}")
        elif kind == E.TOOL_END and (self.verbose or ev.data.get("is_error")):
            print(f"{tag}{indent}  < {'ERROR ' if ev.data.get('is_error') else ''}{ev.data.get('output', '')}")
        elif kind == E.SUBAGENT_START:
            print(f"{tag}{indent}  + subagente {ev.data.get('role')}: {ev.data.get('description')}")
        elif kind == E.PERMISSION_DENIED:
            print(f"{tag}{indent}  ! {ev.summary}")
        elif kind in (E.ERROR, E.RETRY):
            print(f"{tag}{indent}  ! {ev.summary}")
        elif kind == E.STDERR and self.verbose:
            print(f"{tag}{indent}  (stderr) {ev.summary}")
        elif kind == E.RATE_LIMIT and self.verbose:
            print(f"{tag}{indent}  (cuota) {json.dumps(ev.data.get('info'), ensure_ascii=False)[:200]}")
        elif kind == E.STATUS and ev.data.get("orq"):
            print(f"{tag}— {ev.summary}")
        elif kind == E.RESULT:
            print(f"{tag}{indent}· {ev.summary}")
        sys.stdout.flush()


def _interface_open(profile: Profile) -> int | None:
    from ..core.lock import InstanceLock

    return InstanceLock(profile.state_dir / "orq.lock").holder()


def _pleno_settled(profile: Profile) -> None:
    """A full power past its deadline (or not matching its trail) is closed here, and the person and the Maestro hear."""
    from ..core import pleno

    ended = pleno.settle(profile.state_dir)
    if ended is not None:
        pleno.announce_end(profile, ended)


def _holder_kind(profile: Profile) -> str:
    """What holds the project open: the interface ("tui"), or a queue worker without a Maestro ("work").
    A worker says so in a file with its pid; anything else, or a mark that is not the holder's, is the interface."""
    from ..core.lock import InstanceLock

    try:
        kind, _, pid = (profile.state_dir / "orq.lock.kind").read_text(encoding="utf-8").strip().partition(" ")
    except OSError:
        return "tui"
    holder = InstanceLock(profile.state_dir / "orq.lock").holder()
    return "work" if kind == "work" and pid.isdigit() and holder is not None and int(pid) == holder else "tui"


def _rc_setup_help() -> str:
    from .. import paths

    return ("Falta decir dónde está el relé. En " + str(paths.global_config_file()) + ":\n\n"
            "  [rc]\n"
            '  url = "https://orq.tu-dominio.example"\n'
            '  token = "el mismo que ORQ_RELAY_TOKEN en el relé"\n'
            '  name = "Mi PC"            # cómo se llama este ordenador en el teléfono\n\n'
            "El relé está en la carpeta relay/ del repositorio de orq; docs/protocolo-rc.md dice cómo hablan.")


def _no_web(engine: str) -> str:
    return (f"orq no sabe dar a {engine} herramientas para buscar y abrir páginas en solo lectura: usa "
            f"{' o '.join(WEB_TOOLS)}, o crea el ticket sin --web.")


def _web_line(ticket: Ticket) -> str:
    """What the agent of a ticket with ``--web`` can do there, with its risk."""
    engine = ticket.author.engine if ticket.author else ""
    if engine == "agy":
        can = "su agente busca en internet (search_web); abrir páginas (read_url_content), solo si agy se la ofrece"
    else:
        can = f"su agente busca y abre páginas de internet ({', '.join(WEB_TOOLS.get(engine, ())) or 'ninguna herramienta'})"
    return can + ". Lee el código del proyecto y tiene red; no escribe ni ejecuta nada."
