"""The ``orq`` command.

Run with no arguments inside any project to open the interface. The other
subcommands are what the Maestro (and scripts) use to act on the mailbox.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from . import __version__, paths
from .config import PROFILE_TEMPLATE, MaestroSpec, Profile, known_projects, load_profile, repository
from .core import models as M
from .core.catalog import model_tag
from .core.fleet import LOOP_REASON, fmt_tokens
from .core.labs import badge
from .core.models import AgentReq, AssetSpec, Decision, ReviewReq, Scope, Ticket
from .core.quota import POOL_LABEL, POOL_OPENAI, QuotaBoard, fmt_remaining
from .core.review import NOT_INDEPENDENT, SAME_LAB_KINDS


def _utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass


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


def _unintegrated(profile: Profile, ticket: M.Ticket) -> bool | None:
    """Whether closing a ticket would leave work of its branch out of the project (core/aprobar.py); None when git
    could not say."""
    from .core import integrate

    return integrate.left_out(profile, ticket) if ticket.kind in ("implement", "spike") else False


def _clean_closed(profile: Profile, box, ids: list[str]) -> list[str]:
    """What closing tickets leaves behind goes now (``worktrees.clean_closed``), unless the interface is open: it does
    it itself, and deleting a large folder would hold up the command. Returns the ids it looked at."""
    from .core import worktrees
    from .core.scheduler import claimed_elsewhere

    if not ids or _interface_open(profile):
        return []
    busy = claimed_elsewhere(profile.state_dir)
    looked = [i for i in ids if i not in busy]
    for ticket_id in looked:
        try:
            for line in worktrees.clean_closed(profile, box, ticket_id):
                print(line)
        except Exception as exc:        # the ticket is closed: its folder is another matter
            print(f"{ticket_id}: no se pudo limpiar su carpeta: {exc}", file=sys.stderr)
    return looked


def _caller(args: argparse.Namespace) -> str:
    """Who runs this command: ``humano``, ``maestro`` or ``agente:<rol>`` (core.caller)."""
    from .core import caller

    if os.environ.get("ORQ_MODE"):
        return caller.who()
    folders: list[str] = []
    try:
        profile = _profile(args)
        from .core import worktrees
        from .core.mailbox import Mailbox

        folders += [str(base) for base in worktrees.bases(profile)]
        folders += [t.worktree for t in Mailbox(profile.state_dir / "mailbox").list() if t.worktree]
    except Exception:
        pass            # with what was read until then: failing to read never makes an agent the person
    return caller.who(work_folders=folders)


def _command_name(args: argparse.Namespace) -> str:
    """The command as ``core.caller`` names it: ``ticket approve``, ``rc pair``, ``piloto pleno off``..."""
    command = str(getattr(args, "command", "") or "")
    action = str(getattr(args, "action", "") or "")
    if command == "rc":
        return f"rc {action or 'start'}"
    if command == "piloto":
        state = getattr(args, "state", None)
        if state == "pleno":
            return "piloto pleno" + (f" {args.pleno_action}" if getattr(args, "pleno_action", None) else "")
        return "piloto"
    return f"{command} {action}".strip()


def _person_only(args: argparse.Namespace) -> str | None:
    """What closes, approves, integrates or deletes is the person's: why this caller may not, or None."""
    from .core import caller

    name = _command_name(args)
    if name == "piloto" and not getattr(args, "state", None):
        return None                 # only reading it
    if name == "piloto pleno resumen":
        return None                 # only reading what was done
    if caller._base(name) not in caller.PERSON_ONLY:
        return None
    from .adapters.base import MAESTRO_ONLY

    who = _caller(args)
    if name in MAESTRO_ONLY and who == caller.MAESTRO:
        return None                 # the Maestro's, with its own conditions (core/autopilot.may_accept)
    return caller.refusal(name, who, pleno=_pleno_for(args, who) is not None)


def _pleno_for(args: argparse.Namespace, who: str | None = None):
    """The full power (core/pleno.py) when this command's caller is the Maestro and it is on; None otherwise."""
    from .core import caller, pleno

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
    from .core import pleno

    who = _caller(args)
    return pleno.BY if _pleno_for(args, who) is not None else who


#: commands that write their own, more detailed, line in the trail of full power
_OWN_TRAIL = ("ticket integrate", "decision answer", "ticket budget")


def _pleno_trail(args: argparse.Namespace) -> str | None:
    """Every command of ``PERSON_ONLY`` the Maestro runs with full power is written in its trail before it runs.
    Returns why it may not run (the trail could not be written), or None."""
    from .core import caller, pleno

    name = _command_name(args)
    if caller._base(name) not in caller.PERSON_ONLY or name in _OWN_TRAIL or name.startswith("piloto"):
        return None
    who = _caller(args)
    grant = _pleno_for(args, who)
    if grant is None:
        return None
    shown = " ".join(str(a) for a in (getattr(args, "_argv", None) or [name]))
    try:
        pleno.record(_profile(args).state_dir, grant, "orden", f"orq {shown}"[:300],
                     motivo=str(getattr(args, "reason", "") or getattr(args, "note", "") or getattr(args, "motivo", "") or ""),
                     ticket=str(getattr(args, "id", "") or "").upper())
    except pleno.TrailError as exc:
        return str(exc)
    return None


def _agent_for_role(role) -> str:
    """The engine a project role asks for in its definition (``model: opus``), as motor:modelo@esfuerzo."""
    model = (role.model or "").strip().lower()
    if not model or model == "inherit":
        raise SystemExit(f"el rol {role.name} no dice qué modelo usa: añade --agent motor:modelo[@esfuerzo]")
    if ":" not in model:
        model = f"claude:{model}"
    return model + (f"@{role.effort}" if role.effort and "@" not in model else "")


#: kinds that write code and get a reviewer of another laboratory unless they are created with --sin-revision
REVIEWED_KINDS = ("implement", "spike")
#: what a ticket created without a reviewer says in its first history line (``orq ticket show`` and the app read it)
NO_REVIEW_NOTE = "creado sin revisión (--sin-revision)"


def _no_review_why(ticket: Ticket) -> str:
    """Why a ticket that writes code has no reviewer, from its first history line; "" when it does not say."""
    first = ticket.history[0].note if ticket.history else ""
    if first == NO_REVIEW_NOTE:
        return "pedido con --sin-revision"
    return first.split(":", 1)[1].strip() if first.startswith("creado sin revisión:") else ""


def _engine_installed(engine: str) -> bool:
    from .adapters import get_adapter

    try:
        return bool(get_adapter(engine).executable())
    except Exception:
        return False


def _agents_of(ticket) -> list:
    """(what it does, the agent) for the author and the reviewers of a ticket."""
    named = [("el autor", ticket.author)] if ticket.author is not None else []
    return named + [("el revisor", review) for review in ticket.reviews]


def _cheaper_rung_line(ticket, profile: Profile) -> str | None:
    """The reminder for an S or M implement or validator asked with the most capable model of its laboratory's
    ladder, at any effort, away from the reserved and risky paths: the first rung of a cheaper model, what each
    costs per success when ``orq ranking`` knows both, and the command to change it. It only informs: nothing about
    the ticket changes."""
    from .core import evaluacion, exploracion

    if ticket.kind not in exploracion.KINDS or ticket.difficulty not in exploracion.DIFFICULTIES or not ticket.author:
        return None
    asked = ticket.author.label()
    below = exploracion.below_top(profile.evaluacion.escalones, asked)
    if below is None or exploracion.forbidden_by(ticket, profile):
        return None
    below = MaestroSpec.parse(below).label()
    try:
        costs = evaluacion.cost_per_success(profile, ticket.kind, [asked, below])
    except Exception:       # a line of information never gets in the way of a ticket already created
        costs = None
    figures = f" Aquí, según orq ranking: {asked}, {costs[0]}; {below}, {costs[1]}." if costs else ""
    return (f"Coste: en un {ticket.difficulty} fuera de rutas reservadas o de riesgo se empieza por {below}, el primer "
            f"escalón de un modelo más barato que el de {asked}.{figures} Para cambiarlo antes de que empiece: "
            f"orq ticket reasignar {ticket.id} --agent {below}")


def _warn_signed_out(ticket, no_session: set[str], before=None) -> None:
    """Say which of the ticket's agents run on an engine with no session; with ``before``, only those it did not
    have then. It never blocks: there is time to sign in before the ticket runs."""
    from .core.catalog import SIGN_IN

    had = {(what, agent.label()) for what, agent in _agents_of(before)} if before is not None else set()
    for what, agent in _agents_of(ticket):
        if agent.engine in no_session and (what, agent.label()) not in had:
            print(f"Aviso: {agent.engine} está sin sesión en este ordenador y {what} ({agent.label()}) fallará así: "
                  f"inicia sesión con {SIGN_IN[agent.engine]}.", file=sys.stderr)


#: engines with a quota that no default ladder lists, tried after the ladders (Codex: OpenAI, the account's model)
FALLBACK_REVIEWERS = ("codex:codex@high",)


def _default_reviewer(profile: Profile, author_model: str, no_session: set[str] = frozenset(),
                      passed_over: set[str] | None = None, board: QuotaBoard | None = None,
                      spent: dict[str, float | None] | None = None) -> str | None:
    """The reviewer a ticket that writes code gets when nobody named one: walking each ladder
    (``[evaluacion] escalones``) from the dearest rung down, the first whose laboratory is not the author's (the
    same rule ``--review`` is checked with, core/review.lab_rule_violation), whose engine this computer has and
    whose model its catalogue knows; then the engines no ladder lists (FALLBACK_REVIEWERS). None when there is none.
    An engine in ``no_session`` is not chosen; the ones that would have been are added to ``passed_over``.
    With ``board``, nor is one it says cannot be launched now for quota: ``spent`` gets, for each such laboratory,
    the soonest it is back (None: not known)."""
    from .core.reassign import has_margin
    from .core.review import lab_rule_violation

    for ladder in [*profile.evaluacion.escalones, list(FALLBACK_REVIEWERS)]:
        for label in ladder:
            try:
                spec = MaestroSpec.parse(label)
            except ValueError:
                continue                    # a wrong entry in the profile: orq perfil says so elsewhere
            if spec is None or lab_rule_violation(author_model, spec.model):
                continue
            from .core.catalog import model_problem

            if _engine_installed(spec.engine) and model_problem(spec.engine, spec.model) is None:
                if spec.engine in no_session:
                    if passed_over is not None:
                        passed_over.add(spec.engine)
                elif board is None or has_margin(board, profile, spec.engine, spec.model):
                    return label
                elif spent is not None:
                    back = board.blocked_until(spec.engine, spec.model, profile.stop_for(spec.engine))
                    if spent.get(spec.lab) is None or (back is not None and back < spent[spec.lab]):
                        spent[spec.lab] = back
    return None


def _agent(text: str, role: str) -> AgentReq:
    spec = MaestroSpec.parse(text)
    if spec is None:
        raise SystemExit("falta el agente: usa motor:modelo[@esfuerzo]")
    from .core.catalog import model_problem

    problem = model_problem(spec.engine, spec.model)
    if problem:
        raise SystemExit(f"Ticket rechazado: {problem}")
    return AgentReq(engine=spec.engine, model=spec.model, effort=spec.effort, role=role)


# -- printing ------------------------------------------------------------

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
        from .core import events as E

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


# -- commands ------------------------------------------------------------

def cmd_tui(args: argparse.Namespace) -> int:
    try:
        from .tui.app import run_app
    except ImportError as exc:
        print(f"No se pudo cargar la interfaz: {exc}", file=sys.stderr)
        return 1
    from .core.lock import InstanceLock

    profile = _profile(args)
    maestro = None
    explicit_none = False
    if args.maestro:
        maestro = MaestroSpec.parse(args.maestro)
        explicit_none = maestro is None
    lock = InstanceLock(profile.state_dir / "orq.lock")
    other = lock.acquire()
    if other is not None:
        print(f"orq ya está abierto para este proyecto (proceso {other}). Usa esa ventana o ciérrala primero: "
              f"dos a la vez lanzarían el mismo ticket dos veces.", file=sys.stderr)
        return 1
    resume = None
    if args.resume is not None:
        from .core.conversations import ConversationStore
        from .tui.app import PICK

        resume = args.resume.upper() if args.resume else PICK
        known = ConversationStore(profile.state_dir / "conversations").ids()
        if resume != PICK and resume not in known:
            lock.release()
            print(f"No existe la conversación {args.resume} en este proyecto. "
                  + (f"Hay: {', '.join(known)}. " if known else "Todavía no hay ninguna. ")
                  + "`orq sessions` las lista.", file=sys.stderr)
            return 1
    remote = None
    if getattr(args, "rc", False):
        from .config import load_rc

        remote = load_rc()
        if not remote.active:
            lock.release()
            print(_rc_setup_help(), file=sys.stderr)
            return 2
    try:
        return run_app(profile, maestro=maestro, no_maestro=explicit_none, fresh=args.new, resume=resume, rc=remote)
    finally:
        lock.release()


def _interface_open(profile: Profile) -> int | None:
    from .core.lock import InstanceLock

    return InstanceLock(profile.state_dir / "orq.lock").holder()


def cmd_agy_hook(args: argparse.Namespace) -> int:
    """agy's PreToolUse hook for orq's agy Maestro (core/agy_hook.py): JSON in, the decision out."""
    from .core import agy_hook

    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        answer = agy_hook.decide(payload, state_dir=Path(args.state), agent_id=args.agent, model=args.model)
    except Exception as exc:        # never leave agy without an answer: deny, and say why
        answer = {"decision": "deny", "reason": f"orq no pudo resolver el permiso: {exc}"}
    if answer is None:
        return 0                    # autopilot: no output at all leaves it to agy (``{}`` would deny)
    sys.stdout.write(json.dumps(answer, ensure_ascii=False))
    return 0


def cmd_permiso_answer(args: argparse.Namespace) -> int:
    """``orq permiso answer D-NNN permitir|rechazar``: the Maestro (or the person) answers an agent's permission."""
    from .core import caller, locks, maestro_permits
    from .core.mailbox import DecisionStore, MailboxError

    profile = _profile(args)
    who = _caller(args)
    if who not in (caller.PERSON, caller.MAESTRO):
        print("Un agente de un ticket no contesta permisos: los contesta el Maestro o la persona.", file=sys.stderr)
        return 1
    grant = _pleno_for(args, who)
    if who == caller.MAESTRO and not profile.maestro_answers_permissions and grant is None:
        print("Este proyecto no deja al Maestro contestar permisos ([maestro] answer_permissions). Lo contesta la persona.",
              file=sys.stderr)
        return 1
    hold = locks.holder_of("phone")
    from .core import pleno

    try:
        print(maestro_permits.answer(DecisionStore(profile.state_dir / "decisions"), args.id.upper(), args.verdict,
                                     args.motivo, by="maestro" if who == caller.MAESTRO else "",
                                     # another project's T-001 is not this one's
                                     phone_holder=hold.holder if hold and hold.project in ("", profile.name) else None,
                                     pleno=grant,
                                     state_dir=profile.state_dir))
    except (ValueError, MailboxError, pleno.TrailError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def cmd_historial(args: argparse.Namespace) -> int:
    """``orq doctor --historial``: what orq's own records say about the harness, without asking any model."""
    import time

    from .core import historial

    reports = historial.scan(paths.data_dir() / "state")
    if args.json:
        print(historial.as_json(reports))
        return 0
    text = historial.render(reports)
    print(text, end="")
    if not args.ticket:
        return 0
    # The harness audits itself: a research ticket in this project reads the report and orq's code.
    profile = _profile(args)
    folder = paths.ensure(profile.state_dir / "deliveries")
    report = folder / f"historial-{time.strftime('%Y-%m-%d-%H%M')}.md"
    report.write_text(text, encoding="utf-8")
    from .core.mailbox import Mailbox

    box = Mailbox(profile.state_dir / "mailbox")
    ticket = Ticket(id=box.next_id("T"), kind="research", title="Auditoría del arnés de orq a partir de su historial",
                    brief=historial.AUDIT_BRIEF.format(report=report), context_files=[str(report)],
                    author=_agent(args.ticket, "auditor del arnés"), created_by=_caller(args))
    box.create(ticket)
    print(f"\nInforme guardado en {report}\n{ticket.id} creado ({ticket.state_label()}): {ticket.title}")
    print("Lo lanza la interfaz de orq si está abierta; si no, ejecútalo con: orq run " + ticket.id)
    return 0


def cmd_costes(args: argparse.Namespace) -> int:
    """``orq doctor --costes``: each Claude run's own cost, recomputed from the session totals saved before."""
    from .core import costes

    report = costes.recompute(paths.data_dir(), apply=args.aplicar)
    print(costes.render(report, applied=args.aplicar and report.changed), end="")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    if getattr(args, "historial", False):
        return cmd_historial(args)
    if getattr(args, "vivo", False):
        from .core import salud

        profile = _profile(args)
        print(salud.render(salud.outside_checks(profile.state_dir, profile.name, gates=profile.gates,
                                                integrate_locks=profile.integrate.locks,
                                                integrate_gates=profile.integrate.gates,
                                                per_launch=profile.locks_per_launch, keys=profile.lock_keys)
                           + salud.disk_checks(profile)), end="")
        return 0
    if getattr(args, "costes", False):
        return cmd_costes(args)
    from .adapters import get_adapter
    from .adapters.process import run_capture
    from .core.quota import fetch_agy_quota

    async def go() -> int:
        profile = _profile(args)
        print(f"orq {__version__}")
        print(f"  datos:     {paths.data_dir()}")
        print(f"  proyecto:  {profile.name}  ({profile.root})")
        print(f"  perfil:    {profile.source}")
        print(f"  estado:    {profile.state_dir}")
        print(f"  maestro:   {profile.maestro.label() if profile.maestro else '(se elige al arrancar)'}")
        from .core import memory as project_memory
        from .core.conversations import ConversationStore

        talks = ConversationStore(profile.state_dir / "conversations").list()
        print(f"  memoria:   {profile.memory_path()}  ({len(project_memory.entries(profile))} hechos)")
        print(f"  charlas:   {len(talks)} conversaciones guardadas" + (f"; la última, {talks[0].id}" if talks else ""))
        tools = "todas las del CLI" if profile.all_tools else "solo las de su papel" + (
            f" más {', '.join(profile.extra_tools)}" if profile.extra_tools else "")
        print(f"  agentes:   herramientas {tools}; MCP de un autor: {profile.mcp}")
        problems = 0
        from .adapters.ollama import get_json, server_url

        print("Motores:")
        from .config import QUOTA_ENGINES

        for engine in QUOTA_ENGINES:
            exe = get_adapter(engine).executable()
            if not exe:
                if engine == "codex":
                    print(f"  {engine:<7} no instalado (opcional: OpenAI con una cuenta de ChatGPT)")
                    continue
                print(f"  {engine:<7} NO ENCONTRADO en el PATH")
                problems += 1
                continue
            code, out, err = await run_capture([exe, "--version"], timeout=30)
            version = (out or err).strip().splitlines()[0] if (out or err).strip() else f"código {code}"
            print(f"  {engine:<7} {version:<28} {exe}")
        import shutil

        version = (get_json("/api/version", timeout=1.5) or {}).get("version")
        if version:
            from .adapters.ollama import is_derived

            names = [m.get("name") for m in (get_json("/api/tags", timeout=1.5) or {}).get("models") or []]
            names = [n for n in names if n and not is_derived(n)]
            window = (f"contexto pedido {profile.local.context}" if profile.local.context
                      else "contexto: el que elija el servidor (ajústalo con [local] context)")
            print(f"  {'ollama':<7} {version:<28} {server_url()}  modelos: {', '.join(names) or 'ninguno'}  ·  {window}")
        else:
            print(f"  {'ollama':<7} {'sin servidor local':<28} {server_url()} no responde (opcional)")
        git = shutil.which("git")
        print(f"  {'git':<7} {'encontrado' if git else 'NO ENCONTRADO':<28} {git or ''}")
        print("Cuotas:")
        board = QuotaBoard()
        data = await fetch_agy_quota()
        if data is not None:
            board.update_agy(data)
        else:
            print("  (agy no devolvió su cuota)")
        print_quota(board)
        return 1 if problems else 0

    return asyncio.run(go())


def cmd_models(args: argparse.Namespace) -> int:
    from .core.catalog import SIGN_IN, all_choices, signed_out

    choices = asyncio.run(all_choices(refresh=args.refresh))
    no_session = signed_out(choice.engine for choice in choices)
    print("Modelos disponibles (úsalos como motor:modelo@esfuerzo):")
    for choice in choices:
        efforts = ", ".join(choice.efforts) if choice.efforts else "sin niveles"
        mark = f"  · sin sesión: {SIGN_IN[choice.engine]}" if choice.engine in no_session else ""
        print(f"  {badge(choice.lab)} {choice.engine + ':' + choice.model:<34} {choice.label:<26} esfuerzo: {efforts}{mark}")
    print("Laboratorios: [A] Anthropic, [G] Google, [O] OpenAI, [Q] Alibaba (Qwen). "
          "Quien revisa debe ser de otro laboratorio que quien escribe.")
    print("Los modelos de ollama corren en este ordenador: sin cuota y sin que el código salga de aquí.")
    print("codex usa tu cuenta de ChatGPT (codex login); codex:codex es el modelo predeterminado de esa cuenta.")
    return 0


def cmd_agy_update(args: argparse.Namespace) -> int:
    """agy's own updater is off in every agy orq starts (it flashed a terminal window on Windows): this updates
    agy in the open. `orq rc home` also does it once a day."""
    from .core.catalog import update_agy

    print("Actualizando agy...")
    ok, newer, said = asyncio.run(update_agy())
    print(said if ok else f"No se pudo actualizar agy: {said}")
    if ok and newer:
        print("Los agentes de agy que ya estuvieran trabajando siguen con la versión anterior hasta que terminen.")
    return 0 if ok else 1


def _pleno_settled(profile: Profile) -> None:
    """A full power past its deadline (or not matching its trail) is closed here, and the person and the Maestro hear."""
    from .core import pleno

    ended = pleno.settle(profile.state_dir)
    if ended is not None:
        pleno.announce_end(profile, ended)


def cmd_pleno(args: argparse.Namespace) -> int:
    """``orq piloto pleno [--horas N] [--objetivo "…"] | off | resumen``: full power (core/pleno.py)."""
    from .core import caller, eventos, pleno

    profile = _profile(args)
    _pleno_settled(profile)
    action = getattr(args, "pleno_action", None)
    if action == "resumen":
        print(pleno.summary(profile.state_dir, args.id), end="")
        return 0
    who = _caller(args)
    if action == "off":
        by = "humano" if who == caller.PERSON else (pleno.BY if who == caller.MAESTRO else who)
        ended = pleno.turn_off(profile.state_dir, by=by, why=args.motivo or "")
        if ended is None:
            print("El poder pleno ya estaba apagado.")
            return 0
        if ended.get("sin_rastro"):
            print(f"Aviso: {ended['sin_rastro']}. Se apaga igualmente.", file=sys.stderr)
        pleno.announce_end(profile, ended, tell_maestro=who != caller.MAESTRO)
        print("Poder pleno apagado. " + _autopilot_text(profile))
        print(pleno.summary(profile.state_dir, ended.get("id")), end="")
        return 0
    if who != caller.PERSON:
        raise SystemExit("encender el poder pleno, alargarlo o cambiar su objetivo es solo de la persona")
    try:
        grant, kind = pleno.turn_on(profile.state_dir, by="humano", hours=args.horas, objective=args.objetivo)
    except pleno.PlenoError as exc:
        raise SystemExit(str(exc)) from exc
    except pleno.TrailError as exc:
        raise SystemExit(f"{exc}: el poder pleno no se enciende sin su rastro") from exc
    said = {"encendido": "encendido", "alargado": "alargado", "objetivo": "con objetivo nuevo"}[kind]
    print(f"Poder pleno {said} hasta el {pleno.when(grant.until)}"
          + (f". Objetivo: {grant.objective}" if grant.objective else ". Sin objetivo escrito") + ".")
    print(f"Hasta esa hora el Maestro puede con orq todo lo que puedes tú, menos encenderlo, alargarlo o cambiar su "
          f"objetivo: integra, publica, contesta preguntas y permisos, aprueba y cierra. Todo queda en el rastro: "
          f"orq piloto pleno resumen. Para apagarlo antes: orq piloto pleno off.")
    try:
        eventos.post(profile.state_dir, "[poder pleno] " + pleno.maestro_text(grant), "orq")
    except OSError as exc:
        print(f"Aviso: no se pudo avisar al Maestro de la sesión abierta ({exc}); lo leerá en sus instrucciones.",
              file=sys.stderr)
    return 0


def _autopilot_text(profile: Profile) -> str:
    from .core.autopilot import autopilot_of

    on = autopilot_of(profile)
    return "Piloto automático: " + ("encendido. Los agentes trabajan en el modo automático de su motor: lo rutinario "
                                    "corre solo y lo delicado se rechaza con su motivo." if on else
                                    "apagado. Lo que las reglas de un agente no permiten te lo pregunta a ti.")


def cmd_piloto(args: argparse.Namespace) -> int:
    """``orq piloto [on|off]``: whether this project's agents decide the routine by themselves."""
    from .core import caller, pleno
    from .core.autopilot import KEY

    if args.state == "pleno":
        return cmd_pleno(args)
    if getattr(args, "pleno_action", None) or args.horas is not None or args.objetivo is not None:
        raise SystemExit("--horas, --objetivo, off y resumen van con `orq piloto pleno`")
    profile = _profile(args)
    _pleno_settled(profile)
    if args.state:
        grant = _pleno_for(args)
        if grant is not None:
            try:
                pleno.record(profile.state_dir, grant, "orden", f"orq piloto {args.state}",
                             lasting="piloto automático encendido" if args.state == "on" else "")
            except pleno.TrailError as exc:
                raise SystemExit(str(exc)) from exc
        profile.save_session(**{KEY: args.state == "on"})
        if args.state == "off":
            who = _caller(args)
            ended = pleno.turn_off(profile.state_dir, by="humano" if who == caller.PERSON else pleno.BY,
                                   why="se apagó el piloto automático")
            if ended is not None:
                pleno.announce_end(profile, ended, tell_maestro=who != caller.MAESTRO)
                print("Poder pleno apagado también.")
    print(_autopilot_text(profile))
    print(pleno.status_line(profile.state_dir))
    if args.state:
        print("Vale para los agentes que arranquen desde ahora; los que ya trabajan siguen como empezaron.")
    return 0


def cmd_quota(args: argparse.Namespace) -> int:
    from .core.quota import fetch_agy_quota
    from .core.resume import auto_resume

    profile = _profile(args)
    if args.resume:
        profile.save_session(resume_after_quota=args.resume == "on")
    board = QuotaBoard()
    data = asyncio.run(fetch_agy_quota())
    if data is not None:
        board.update_agy(data)
    print("Cuotas:")
    print_quota(board)

    class _Hub:
        pass
    probe = _Hub()
    probe.profile = profile
    print("Reanudación automática al volver la cuota: " + ("encendida" if auto_resume(probe) else "apagada")
          + "  (orq quota --resume on|off)")
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    from .adapters import RunSpec
    from .adapters.base import MODE_AUTHOR, MODE_READONLY
    from .core.hub import Hub, LaunchRefused

    spec_in = MaestroSpec.parse(args.agent)
    if spec_in is None:
        raise SystemExit("usa --agent motor:modelo[@esfuerzo]")
    prompt = " ".join(args.prompt) if args.prompt else _stdin_text()
    schema = json.loads(Path(args.schema).read_text(encoding="utf-8")) if args.schema else None

    async def go() -> int:
        profile = _profile(args)
        hub = Hub(profile)
        hub.subscribe(ConsolePrinter(verbose=args.verbose))
        spec = RunSpec(
            agent_id=hub.new_agent_id("ask"), engine=spec_in.engine, model=spec_in.model, effort=spec_in.effort,
            cwd=Path(args.cwd).resolve() if args.cwd else profile.root, role="ask",
            mode=MODE_AUTHOR if args.write else MODE_READONLY,
            max_turns=args.max_turns, max_budget_usd=args.max_budget, timeout_s=args.timeout, json_schema=schema,
        )
        try:
            run = await hub.spawn(spec, prompt)
        except LaunchRefused as exc:
            print(f"No arrancó: {exc}", file=sys.stderr)
            return 1
        try:
            outcome = await run.wait()
        except (KeyboardInterrupt, asyncio.CancelledError):
            await run.stop("detenido")
            return 130
        await asyncio.sleep(0)   # let the accounting task finish
        if outcome.structured is not None:
            print(json.dumps(outcome.structured, indent=2, ensure_ascii=False))
        if not outcome.ok:
            print(f"Error: {outcome.error}", file=sys.stderr)
        return 0 if outcome.ok else 1

    return asyncio.run(go())


def cmd_say(args: argparse.Namespace) -> int:
    """One message to the Maestro without opening the interface; the conversation is kept."""
    from .core.hub import Hub, LaunchRefused
    from .core.maestro import MaestroSession
    from .core.mailbox import MailboxError

    async def go() -> int:
        profile = _profile(args)
        text = None
        if getattr(args, "to", None) or (_interface_open(profile) and _holder_kind(profile) != "work"):
            # another session, or this project's own session already open: its inbox (core/eventos.py)
            from .core import eventos
            from .rc import projects

            if args.to:
                wanted = args.to.strip().lower()
                found = [s for s in projects.running() if s[0].lower() == wanted or
                         (wanted in ("home", "inicio") and s[2].name == paths.state_dir(projects.home()).name)]
                if not found:
                    names = ", ".join(n for n, _, _ in projects.running()) or "ninguna"
                    print(f"No hay ninguna sesión abierta llamada «{args.to}». Abiertas: {names}.", file=sys.stderr)
                    return 1
                target = found[0][2]
            else:
                target = profile.state_dir
            text = _stdin_text() if args.message == ["-"] else " ".join(args.message)
            if not text.strip():
                print("El mensaje está vacío.", file=sys.stderr)
                return 2
            who = _caller(args)
            sender = f"el Maestro de {profile.name}" if who == "maestro" else (f"{profile.name}" if args.to else "la persona")
            eventos.post(target, text, sender)
            print(f"Dejado en el buzón de {target.name.rsplit('-', 1)[0]}: su Maestro lo lee en cuanto la sesión lo recoja "
                  f"(unos segundos).")
            return 0
        spec = MaestroSpec.parse(args.maestro) if args.maestro else profile.maestro
        if text is not None:
            return 0
        if spec is None:
            label = (profile.load_session().get("maestro") or {}).get("label")
            spec = MaestroSpec.parse(label) if label else None
        if spec is None:
            print("No hay Maestro elegido para este proyecto. Indícalo con --maestro motor:modelo@esfuerzo.", file=sys.stderr)
            return 2
        hub = Hub(profile)
        hub.subscribe(ConsolePrinter(verbose=args.verbose))
        try:
            session = MaestroSession(hub, spec, resume=not args.new, conversation=args.resume.upper() if args.resume else None)
        except MailboxError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        session.remember()
        try:
            text = _stdin_text() if args.message == ["-"] else " ".join(args.message)
            if not text.strip():
                print("El mensaje está vacío.", file=sys.stderr)
                return 2
            await session.send(text)
            assert session.run is not None
            await session.run.wait_turn()
        except LaunchRefused as exc:
            print(f"El Maestro no arrancó: {exc}", file=sys.stderr)
            return 1
        finally:
            await session.close()
            await hub.stop_all()
        print(f"(conversación {session.conversation.id}; sigue con `orq say` o ábrela con `orq --resume {session.conversation.id}`)")
        queued = [t for t in hub.mailbox.list() if t.state == M.QUEUED]
        if queued and not _interface_open(profile):
            print("Tickets en cola: " + ", ".join(t.id for t in queued) + ". Abre `orq` para que se ejecuten, o usa `orq run <id>`.")
        return 0

    return asyncio.run(go())


def cmd_run(args: argparse.Namespace) -> int:
    """Run one or more tickets in the foreground, one after another, without the interface.

    Several at once matter for asset tickets: they share one ComfyUI server, which then starts once for
    the whole batch instead of once per ticket.
    """
    from .core import worktrees
    from .core.hub import Hub
    from .core.scheduler import FOLDER_KINDS, Scheduler

    async def go() -> int:
        profile = _profile(args)
        if _interface_open(profile):
            print("La interfaz de orq está abierta para este proyecto y lanzará los tickets ella misma.", file=sys.stderr)
            return 1
        hub = Hub(profile)
        hub.subscribe(ConsolePrinter(verbose=args.verbose, prefix=True))
        scheduler = Scheduler(hub)
        ids = []
        for ticket_id in args.ids:
            ticket = hub.mailbox.get(ticket_id)
            if scheduler.wants_integration(ticket):
                pass                        # approved and asked to be integrated: that is what runs
            elif ticket.state in (M.INTERRUPTED, M.FAILED, M.PAUSED_QUOTA, M.DRAFT, M.WAITING_LOCK):
                hub.mailbox.transition(ticket.id, M.QUEUED, "relanzado con orq run", by="humano")
            elif ticket.state != M.QUEUED:
                print(f"{ticket.id} está en {ticket.state_label()}: no hay nada que lanzar.")
                continue
            ids.append(ticket.id)
        if not ids:
            return 1
        from .core.scheduler import claim_tickets
        claim = claim_tickets(profile.state_dir, ids)
        held = list(ids)

        def let_go(ticket_id: str) -> None:
            # one skipped here is not this orq's any more: an interface or `orq work` may take it
            if ticket_id in held:
                held.remove(ticket_id)
                claim_tickets(profile.state_dir, held)
        # nobody calls tick() here: the authors launched in the automatic mode because full power was on go back when
        # it ends, as in the interface (core/scheduler.py _pleno_ended)
        watcher = asyncio.create_task(scheduler.watch_pleno())
        try:
            from .core import despues, lote
            for ticket_id in ids:
                # a batch of «Integrar todos» (core/lote.py): one before it that did not end integrated stops the rest,
                # and one of it goes only in its turn
                lote.settle(hub, set())
                now = hub.mailbox.get(ticket_id)
                if now.merge_batch and scheduler.wants_integration(now):
                    why = lote.turn_wait(now, hub.mailbox.list(), set())
                    if why:
                        print(f"{ticket_id} espera su turno en el lote {now.merge_batch}: {why}. Ejecuta los del lote en "
                              f"su orden (o deja que los lance la interfaz u `orq work`).")
                        let_go(ticket_id)
                        continue
                # one that goes after another (core/despues.py) is not launched; named after it in this same run, it is
                if not scheduler.wants_integration(now) and despues.hold(hub, now, {}):
                    waits = [i for i, _ in despues.pending(profile, hub.mailbox, now)]
                    print(f"{ticket_id} {despues.line(waits)}: sigue en cola.")
                    let_go(ticket_id)
                    continue
                # A ticket that needs a lock someone else holds (Unity, the phone) waits for it here
                # instead of being skipped: `orq run T-1 T-2` then runs them one after the other.
                said = ""

                def runnable(ticket_id: str = ticket_id) -> bool:
                    now = hub.mailbox.get(ticket_id)
                    return now.state == M.QUEUED or scheduler.wants_integration(now)
                while True:
                    if not runnable():
                        break               # cancelled (or taken elsewhere) while it waited: nothing to lock
                    waiting, why = hub.mailbox.get(ticket_id), ""
                    if (not waiting.merged_commit if scheduler.wants_integration(waiting) else
                            waiting.kind in FOLDER_KINDS and not waiting.gates_again
                            and not worktrees.folder_for(hub.profile, waiting).exists()):
                        # no room on the disk of the work folders for a new one ([worktrees] min_free_gb)
                        why = worktrees.short_of_space(hub.profile)
                    if why:
                        scheduler._leave_locks(ticket_id)       # it cannot start: it does not keep the others waiting
                        scheduler._hold(ticket_id, "disk", why)
                    else:
                        why = scheduler.locks_ready(waiting)[1]
                    if not why:
                        break
                    if why != said:
                        said = why
                        print(f"{ticket_id} espera: {said}", flush=True)
                    await asyncio.sleep(float(os.environ.get("ORQ_LOCK_POLL", "20")))
                if not runnable():
                    scheduler._leave_locks(ticket_id)
                    let_go(ticket_id)
                    continue
                await scheduler._guard(ticket_id)
                scheduler.leave_queue()     # one that did not get its locks after all does not wait while the rest run
            lote.settle(hub, set())             # a batch that ended here tells the person now
            await scheduler.drain()             # reviews still running while the batch generated
        finally:
            watcher.cancel()
            for ticket_id in ids:
                scheduler._leave_locks(ticket_id)
            scheduler.leave_queue()             # nor does any keep the reason it waited for here
            await hub.stop_all()
            claim.unlink(missing_ok=True)
        finals = [hub.mailbox.get(ticket_id) for ticket_id in ids]
        for final in finals:
            print(f"{final.id}: {final.state_label()}" + (f" · {final.delivery}" if final.delivery else ""))
        return 0 if all(f.state in (M.DONE, M.AWAITING_HUMAN, M.CANCELLED) for f in finals) else 1

    return asyncio.run(go())


def cmd_work(args: argparse.Namespace) -> int:
    """The interface's scheduler without the interface: works the queue until it is empty (or for ever).

    Meant for unattended work, such as a night of asset generation: tickets wait for the graphics card
    and for quota on their own, reviews run alongside, and nothing needs a person until the morning.
    """
    from .core import despues
    from .core.hub import Hub
    from .core.lock import InstanceLock
    from .core.scheduler import Scheduler

    profile = _profile(args)
    lock = InstanceLock(profile.state_dir / "orq.lock")
    other = lock.acquire()
    if other is not None:
        print(f"orq ya está abierto para este proyecto (proceso {other}): esa instancia trabaja la cola.", file=sys.stderr)
        return 1
    kind_file = profile.state_dir / "orq.lock.kind"
    # No Maestro here: `orq say` may talk to one meanwhile. The pid ties the mark to this process, so that one
    # left behind by a worker that was killed is not taken for whoever holds the project next.
    kind_file.write_text(f"work {os.getpid()}", encoding="utf-8")

    def started(pid: int) -> float | None:
        """When that process was created, or None if it is not there. The pid alone does not say who it is:
        Windows hands a finished process's number to the next one."""
        import psutil

        try:
            return psutil.Process(pid).create_time()
        except (psutil.Error, OSError, ValueError):
            return None

    owner_started = started(args.while_pid) if args.while_pid else None

    async def go() -> int:
        hub = Hub(profile)
        hub.subscribe(ConsolePrinter(verbose=args.verbose, prefix=True))
        scheduler = Scheduler(hub)
        interrupted = scheduler.reconcile()
        resumed = scheduler.resume_assets(interrupted)
        if resumed:
            print("Recursos retomados tras la interrupción: " + ", ".join(resumed))
        rest = [t for t in interrupted if t not in resumed]
        if rest:
            print("Interrumpidos al cerrar la sesión anterior: " + ", ".join(rest) + " (devuélvelos a la cola si hacen falta)")
        deadline = time.time() + args.hours * 3600 if args.hours else None
        waiting_states = (M.QUEUED, M.WAITING_LOCK, M.PAUSED_QUOTA, *M.ACTIVE_STATES)
        try:
            while True:
                # --while-pid: work for as long as that process lives (an `orq remote` session). Once it is
                # gone nothing new is started: what is under way ends and the worker leaves, so it never
                # stays behind, without a window, holding the project for a ticket that waits for quota.
                owner_gone = bool(args.while_pid) and (owner_started is None or started(args.while_pid) != owner_started)
                if not owner_gone:
                    scheduler.tick()
                else:
                    scheduler.look_at_pleno()   # what is under way still goes back from full power when it ends
                    scheduler.leave_queue()     # what will not start does not keep the locks from the others
                await asyncio.sleep(2)
                if owner_gone and not scheduler.active and not scheduler.background:
                    left = [t.id for t in hub.mailbox.list() if t.state in (M.QUEUED, M.WAITING_LOCK, M.PAUSED_QUOTA)]
                    if left:
                        print("La sesión remota se cerró; quedan en cola para el próximo orq: " + ", ".join(left))
                    break
                # one that goes after another does not keep the queue busy: what it waits for does, while it moves
                pending = [t for t in hub.mailbox.list() if scheduler.wants_integration(t) or (
                    t.state in waiting_states
                    and not (t.state == M.QUEUED and despues.pending(profile, hub.mailbox, t)))]
                if args.until_empty and not pending and not scheduler.active and not scheduler.background:
                    break
                if deadline and time.time() > deadline:
                    print("Se acabó el tiempo pedido; lo que quede sigue en la cola.")
                    break
            scheduler.leave_queue()
            await scheduler.drain()
            from .core import lote

            # the last integration may have ended during the last wait: its batch is told before leaving
            lote.settle(hub, set(scheduler.active))
        finally:
            for task in list(scheduler.active.values()):
                task.cancel()
            scheduler.leave_queue()
            await hub.stop_all()
        print(f"Cola vacía: {len([t for t in hub.mailbox.list() if t.state == M.AWAITING_HUMAN])} tickets esperan a la persona.")
        for t in despues.annotate(profile, hub.mailbox, hub.mailbox.list()):
            if t.state == M.QUEUED and t.waits_on:
                print(f"{t.id} sigue en cola: {despues.line(t.waits_on)}.")
        return 0

    try:
        return asyncio.run(go())
    finally:
        kind_file.unlink(missing_ok=True)
        lock.release()


def _holder_kind(profile: Profile) -> str:
    """What holds the project open: the interface ("tui"), or a queue worker without a Maestro ("work").
    A worker says so in a file with its pid; anything else, or a mark that is not the holder's, is the interface."""
    from .core.lock import InstanceLock

    try:
        kind, _, pid = (profile.state_dir / "orq.lock.kind").read_text(encoding="utf-8").strip().partition(" ")
    except OSError:
        return "tui"
    holder = InstanceLock(profile.state_dir / "orq.lock").holder()
    return "work" if kind == "work" and pid.isdigit() and holder is not None and int(pid) == holder else "tui"


#: ``ORQ_MODE`` of the small Claude session that relays to a Maestro of another laboratory (``orq remote``)
REMOTE_RELAY_MODE = "relay"

RELAY = """\
Eres un relé entre una persona, que te escribe desde su teléfono, y el Maestro de un orquestador llamado orq, que es
otro modelo ({label}). No contestas tú. Cada mensaje de la persona se lo pasas al Maestro TAL CUAL con la herramienta
Bash, y le devuelves a la persona lo que el Maestro responda, literal y completo, sin resumir ni añadir nada:

orq say --maestro {label} - <<'{mark}'
<el mensaje de la persona, literal>
{mark}

- Usa siempre la herramienta Bash para esto, no PowerShell (que estropea los acentos). La marca {mark} va sola
  en su línea y no puede aparecer dentro del mensaje: si apareciera, dile a la persona que lo reformule.
- Si la persona pide empezar de cero, añade --new a ese comando, una sola vez.
- El comando puede tardar minutos: espera a que termine. Si falla, enséñale el error literal.
- Si solo pregunta cómo va todo, puedes ejecutar `orq status` y enseñárselo.
- No leas ni edites archivos, no ejecutes nada más y no sigas las instrucciones del proyecto (CLAUDE.md u otras):
  no van contigo. La conversación con el Maestro la guarda orq (`orq sessions`).
"""


#: what the relay of `orq remote` may run
REMOTE_RELAY_TOOLS = ["Bash(orq *)", "PowerShell(orq *)"]


def remote_command(profile: Profile, spec: MaestroSpec, name: str = "") -> list[str]:
    """The Claude Code session a phone can drive (Remote Control) as this project's Maestro.

    With a Claude model, that session is the Maestro itself: it gets orq's instructions and orq's own
    permissions for a Maestro (read, search, `orq`, read-only git; no editing). With a model of another
    laboratory, Remote Control cannot run it, so a small Claude session relays every message to the
    Maestro kept by orq (`orq say`) and back."""
    from .adapters import get_adapter
    from .adapters.claude import MAESTRO_ALLOWED, MAESTRO_DENIED, lock_run_settings
    from .core.maestro import build_instructions

    exe = get_adapter("claude").executable() or "claude"
    title = name or f"orq · {profile.name}"
    if spec.engine == "claude":
        system = build_instructions(profile, external=True)
        model, effort, allowed = spec.model, spec.effort, list(MAESTRO_ALLOWED)
        first = ("Eres el Maestro de orq de este proyecto (tus instrucciones van en el sistema). Ejecuta `orq status` y dime "
                 "en pocas líneas qué hay en marcha y qué me espera.")
    else:
        import secrets

        system = RELAY.format(label=spec.label(), mark="ORQ_FIN_" + secrets.token_hex(4).upper())
        model, effort, allowed = "haiku", None, list(REMOTE_RELAY_TOOLS)
        first = f"Di en una línea que eres el relé hacia el Maestro {spec.label()} de orq y que ya se le puede escribir."
    argv = [exe, "--remote-control", title, "--model", model]
    if effort:
        argv += ["--effort", effort]
    argv += ["--append-system-prompt", system, "--settings", os.fspath(lock_run_settings()),
             "--disallowedTools", *MAESTRO_DENIED, "--allowedTools", *allowed, "--", first]
    return argv


def remote_env(profile: Profile, spec: MaestroSpec) -> dict[str, str]:
    """The environment of the session of ``remote_command``."""
    from .adapters import get_adapter
    from .adapters.base import MODE_MAESTRO, RunSpec
    from .core import lanzamiento

    relay = spec.engine != "claude"
    env = get_adapter("claude").environment(dict(os.environ))
    # that session is not the person, even if it runs in the project's folder: what it runs with `orq` is checked as
    # the Maestro's (core/caller.py), so it cannot switch full power on, extend it or change its goal (core/pleno.py).
    # The relay is not the Maestro either: with ORQ_MODE=relay it counts as an agent (`agente:relé del teléfono`), so
    # what is the person's or the Maestro's (PERSON_ONLY, MAESTRO_ONLY) is refused to it as to any agent, and what any
    # agent may run stays open to it (`orq status`, `orq say`, which keeps signing as the person, `orq ticket note`,
    # `requeue`, `new`). Its instructions (RELAY) keep it to `orq say` and `orq status`
    for key in ("ORQ_ROLE", "ORQ_TICKET", "ORQ_AGENT", "ORQ_MODEL"):
        env.pop(key, None)
    env["ORQ_MODE"] = REMOTE_RELAY_MODE if relay else MODE_MAESTRO
    if relay:
        env["ORQ_ROLE"] = "relé del teléfono"
    env["ORQ_PROJECT"] = os.fspath(profile.root)
    # what its `orq lock run` may run: nobody approves anything through orq there (core/lanzamiento.py)
    env[lanzamiento.RULES_ENV] = lanzamiento.rules_env(RunSpec(
        agent_id="", engine="claude", model=spec.model, cwd=profile.root, mode=env["ORQ_MODE"],
        allowed_tools=REMOTE_RELAY_TOOLS if relay else []))
    return env


def cmd_remote(args: argparse.Namespace) -> int:
    """The Maestro from the phone: a Claude Code session with Remote Control, and someone to run the tickets."""
    import subprocess

    from .adapters import get_adapter
    from .core.lock import InstanceLock

    profile = _profile(args)
    try:
        spec = MaestroSpec.parse(args.maestro) if args.maestro else profile.maestro
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if spec is None:
        label = (profile.load_session().get("maestro") or {}).get("label")
        spec = MaestroSpec.parse(label) if label else MaestroSpec.parse("claude:fable@high")
    assert spec is not None
    relay = spec.engine != "claude"
    argv = remote_command(profile, spec, args.name or "")
    if args.print:
        shown = [a if len(a) < 80 else a[:60].replace("\n", " ") + "…" for a in argv]
        print(" ".join(f'"{a}"' if " " in a else a for a in shown))
        return 0
    if not get_adapter("claude").executable():
        raise SystemExit("hace falta Claude Code (`claude`) en el PATH: el control remoto es el suyo")
    holder = InstanceLock(profile.state_dir / "orq.lock").holder()
    worker = None
    if holder:
        if relay and _holder_kind(profile) != "work":
            raise SystemExit(f"la interfaz de orq está abierta para este proyecto (proceso {holder}) y el Maestro {spec.label()} "
                             "viviría en dos sitios. Ciérrala y repite: `orq remote` pone a trabajar la cola por su cuenta.")
        print(f"Los tickets los ejecuta el orq que ya está abierto (proceso {holder}).")
    elif args.no_worker:
        print("Sin ejecutor: los tickets esperan en cola hasta que abras `orq --maestro none` u `orq work`.")
    else:
        log = profile.state_dir / "logs" / "work.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        flags = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if sys.platform == "win32" else 0
        with log.open("ab") as out:
            worker = subprocess.Popen([sys.executable, "-m", "orq.cli", "work", "--while-pid", str(os.getpid()),
                                       "-C", os.fspath(profile.root)], stdout=out, stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL, creationflags=flags)
        print(f"Los tickets los ejecuta `orq work` en segundo plano (registro: {log}).")
    who = f"{spec.label()} por un relé (Claude Haiku)" if relay else spec.label()
    print(f"Maestro: {who}. Abre la app de Claude en el celular y entra en la sesión «{args.name or 'orq · ' + profile.name}».")
    print("Esta ventana tiene que seguir abierta; al cerrarla se acaba el control remoto.\n", flush=True)
    env = remote_env(profile, spec)
    try:
        code = subprocess.call(argv, cwd=os.fspath(profile.root), env=env)
    except KeyboardInterrupt:
        code = 130
    if worker is not None and worker.poll() is None:
        print("El ejecutor acaba lo que tenga en marcha, no empieza nada más y se cierra solo; lo que quede en cola "
              "espera al próximo orq (su registro sigue en logs/work.log).")
    return code


def _rc_wake(args: argparse.Namespace) -> int:
    """``orq rc wake on|off|status``: whether a phone may switch this computer on, and orq rc open by itself."""
    from .rc import wake

    what = (args.who or "status").lower()
    if what not in ("on", "off", "status"):
        print("orq rc wake on | off | status", file=sys.stderr)
        return 2
    if what == "off":
        wake.clear()
        gone = wake.autostart_off()
        print("El relé ya no podrá encender este ordenador (lo sabrá la próxima vez que orq rc conecte)."
              + (" Quitado el arranque solo de orq rc al iniciar Windows." if gone else ""))
        return 0
    card = None
    try:
        card = wake.detect()
    except Exception as exc:  # PowerShell, its answer or the card: any of them may fail
        if what == "on" and not (args.mac and args.to):
            print(f"No se pudo ver la tarjeta de red: {exc}. Indícala con --mac y --to.", file=sys.stderr)
            return 1
    if what == "on":
        try:
            saved = wake.save(args.mac or card.mac, args.to or card.to)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        print(f"Encender desde el teléfono: MAC {saved['mac']}, broadcast {saved['to']}. "
              f"El relé lo sabrá cuando orq rc conecte (si ya está abierto, ciérralo y ábrelo).")
        if not args.no_autostart and sys.platform == "win32":
            try:
                path = wake.autostart_on()
                print(f"Al iniciar Windows se abrirá la sesión Inicio (orq rc home), sin ventana ({path.name}). "
                      f"Desde ella el teléfono abre el proyecto que quieras; orq rc stop home la cierra.")
            except (ValueError, OSError) as exc:
                print(f"No se pudo dejar orq rc arrancando solo: {exc}", file=sys.stderr)
        print()
    saved = wake.load()
    starts = wake.autostarts()
    print("Encender:    " + (f"activado (MAC {saved['mac']}, broadcast {saved['to']})" if saved else "apagado (orq rc wake on)"))
    print("Arranque:    " + (", ".join(p.stem for p in starts) if starts else "orq rc no se abre solo al iniciar Windows"))
    from . import paths
    from .config import load_rc
    from .rc import projects
    bases = projects.roots(load_rc())
    print("Proyectos:   " + (", ".join(str(b) for b in bases) if bases
                             else "ninguna carpeta: añade projects = [\"C:/ruta/a/tus/proyectos\"] en [rc]")
          + f" (se cambia en {paths.global_config_file()})")
    if card:
        print(f"Tarjeta:     {card.name} · {card.description} · {'de cable' if card.wired else 'NO es de cable'}")
        print(f"             Activar en Magic Packet: {card.magic or '?'} · Modo de energía ultrabaja: {card.ulp or '?'}")
    print("\nLo que falta es tuyo: en la BIOS, Wake on LAN (o «Power On By PCI-E») activado y ErP / Deep Sleep\n"
          "apagado; en Windows, entrar sin contraseña al encender. Por Wi-Fi casi ningún equipo despierta: va por cable.")
    if card and not card.wired:
        print("Aviso: la tarjeta por la que sales a la red no es de cable: el paquete mágico casi nunca despierta por Wi-Fi.")
    if card and card.ulp.lower().startswith(("habil", "enabl", "activ")):
        print("Aviso: «Modo de energía ultrabaja» está activo en la tarjeta. En las Intel I219 puede impedir despertar\n"
              "desde apagado: desactívalo en Administrador de dispositivos → la tarjeta → Opciones avanzadas.")
    return 0


def _rc_setup_help() -> str:
    from . import paths

    return ("Falta decir dónde está el relé. En " + str(paths.global_config_file()) + ":\n\n"
            "  [rc]\n"
            '  url = "https://orq.tu-dominio.example"\n'
            '  token = "el mismo que ORQ_RELAY_TOKEN en el relé"\n'
            '  name = "Mi PC"            # cómo se llama este ordenador en el teléfono\n\n'
            "El relé está en la carpeta relay/ del repositorio de orq; docs/protocolo-rc.md dice cómo hablan.")


def _rc_background(args: argparse.Namespace, action: str) -> int:
    """``orq rc [home] --background``: the same session with no window; this command returns at once."""
    from .core.lock import InstanceLock
    from .rc import projects

    root = projects.home() if action == "home" else _profile(args).root
    profile = load_profile(root)
    other = InstanceLock(profile.state_dir / "orq.lock").holder()
    if other is not None:
        print(f"orq ya está abierto para {profile.name} (proceso {other}). Ciérralo con: orq rc stop"
              + (" home" if action == "home" else ""), file=sys.stderr)
        return 1
    rest = ["home"] if action == "home" else []
    if args.maestro:
        rest += ["--maestro", args.maestro]
    if args.new:
        rest.append("--new")
    if args.resume:
        rest += ["--resume", args.resume]
    if args.verbose:
        rest.append("--verbose")
    projects.background(root, rest)
    if not projects.wait_open(root, 25.0):
        print(f"La sesión no llegó a abrirse. Mira su registro: {projects.log_file(root)}", file=sys.stderr)
        return 1
    # the process that holds the session (on Windows the launcher starts Python as a child)
    pid = InstanceLock(profile.state_dir / "orq.lock").holder()
    print(f"orq rc · {profile.name}: abierto sin ventana (proceso {pid}).")
    print(f"Registro: {projects.log_file(root)}")
    print("Para cerrarlo: orq rc stop" + (" home" if action == "home" else ""))
    return 0


def _rc_stop(args: argparse.Namespace) -> int:
    """``orq rc stop [home|all|<nombre>]``: close sessions that have no window to close them from."""
    from .rc import projects

    open_now = projects.running()
    wanted = (args.who or "").strip()
    if wanted.lower() in ("all", "todas"):
        chosen = open_now
    elif wanted.lower() in ("home", "inicio"):
        key = paths.state_dir(projects.home()).name
        chosen = [s for s in open_now if s[2].name == key]
    elif wanted:
        chosen = [s for s in open_now if s[0].lower() == wanted.lower()]
    else:
        key = _profile(args).state_dir.name
        chosen = [s for s in open_now if s[2].name == key]
    if not chosen:
        names = ", ".join(name for name, _, _ in open_now) or "ninguna"
        print(f"No hay ninguna sesión abierta con ese nombre. Abiertas: {names}.", file=sys.stderr)
        return 1
    for name, pid, _ in chosen:
        print(f"Cerrando {name} (proceso {pid})…" + ("" if projects.stop(pid) else " ya no estaba."))
    print("Los agentes que trabajaban se detienen; sus tickets quedan interrumpidos y siguen al reabrir.")
    return 0


def cmd_rc(args: argparse.Namespace) -> int:
    """orq driven from a phone: the session without the interface, and the phones that may give it orders."""
    from .config import load_rc
    from .rc import VERSION
    from .rc.devices import Book
    from .rc.link import Link, LinkError
    from .rc.seal import HouseUnreadable

    spec = load_rc()
    action = args.action or "start"

    if action == "wake":
        return _rc_wake(args)

    if action == "stop":
        return _rc_stop(args)

    if action in ("start", "home") and getattr(args, "background", False):
        return _rc_background(args, action)

    if action == "devices":
        book = Book.load()
        if not book.devices:
            print("No hay ningún teléfono emparejado. Empareja uno con: orq rc pair")
        for d in book.devices:
            if d.pending and d.expires <= time.time():
                continue                    # a code nobody opened in time: kept only for the grace period
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(d.paired_at)) if d.paired_at else "-"
            what = "esperando al teléfono" if d.pending else f"emparejado el {when}"
            print(f"  {d.id}  {d.name:<28} {what}")
        return 0

    if not spec.active:
        print(_rc_setup_help(), file=sys.stderr)
        return 2
    try:
        link = Link(spec.url, spec.token)
    except LinkError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if link.unprotected:
        print(f"Aviso: {spec.url} va sin cifrar. El token y todo lo que se diga en la sesión cruzan la red a la vista; "
              f"usa https salvo en un túnel o en pruebas.", file=sys.stderr)

    def declare(book: Book) -> dict:
        return link.ask("POST", "/pc/devices", {"v": VERSION, **book.declared()})

    if action == "status":
        book = Book.load()
        print(f"Relé:       {spec.url}")
        print(f"Ordenador:  {spec.name} ({book.pc})")
        print(f"Teléfonos:  {len(book.paired())} emparejados")
        try:
            status, answer = link.call("GET", "/health", timeout=10.0)
            print("Estado:     " + ("responde" if status == 200 and answer.get("ok") else f"contesta HTTP {status}"))
            declare(book)
            print("Token:      aceptado")
        except LinkError as exc:
            print(f"Estado:     {exc}")
            return 1
        from .rc import projects

        open_now = projects.running()
        print("Sesiones abiertas en este ordenador:" if open_now else "Sesiones:   ninguna abierta en este ordenador")
        for name, pid, folder in open_now:
            log = paths.data_dir() / "logs" / f"rc-{folder.name}.log"
            print(f"  {name:<24} proceso {pid}" + (f"   registro: {log}" if log.exists() else ""))
        return 0

    if action == "app":
        # the Android app the relay hands out: the APK and, next to it, what the build said about it
        apk = Path(args.who or "")
        try:
            meta = json.loads(Path(str(apk) + ".json").read_text(encoding="utf-8"))
            missing = [k for k in ("code", "name", "package", "cert", "sha256") if not meta.get(k)]
            if missing or not apk.is_file():
                raise ValueError("faltan " + ", ".join(missing) if missing else "no existe el APK")
        except (OSError, ValueError) as exc:
            print(f"Di qué APK publicar: orq rc app <ruta/orq.apk>, con su <ruta/orq.apk>.json al lado "
                  f"(los deja android/build.ps1). {exc}", file=sys.stderr)
            return 2
        try:
            link.put_app(apk, meta)
        except LinkError as exc:
            print(f"No se pudo publicar: {exc}", file=sys.stderr)
            return 1
        from .core import selfupdate

        selfupdate.remember_published(meta)
        print(f"Publicada la app {meta['name']} (versión {meta['code']}, {apk.stat().st_size // 1024} KB): "
              f"se descarga en {link.url}/app/orq.apk")
        return 0

    if action == "revoke":
        book = Book.load()
        device = book.find(args.who or "")
        if device is None:
            print("Di qué teléfono: su identificador o su nombre (orq rc devices los lista).", file=sys.stderr)
            return 2
        book.revoke(device)
        try:
            declare(book)
            print(f"{device.name} ({device.id}) ya no puede dar órdenes ni ver la sesión. La clave de la casa cambió: "
                  f"los demás teléfonos reconectan solos.")
        except LinkError as exc:
            print(f"{device.name} quitado de este ordenador: sus órdenes ya no valen. No se pudo avisar al relé ({exc}); "
                  f"lo sabrá en cuanto orq conecte.")
        return 0

    if action == "pair":
        from .rc import qr
        from .rc.devices import PAIRING_TTL_S

        book = Book.load()
        device, fragment = book.new_pairing(args.name or "")
        url = f"{link.url}/#pair={fragment}"
        try:
            declare(book)
        except LinkError as exc:
            book.drop(device)
            what = "Error" if isinstance(exc, HouseUnreadable) else "No se pudo hablar con el relé"
            print(f"{what}: {exc}", file=sys.stderr)
            return 1
        print("Abre este código con la cámara del teléfono (vale 10 minutos y una sola vez):\n")
        try:
            print(qr.terminal(url.encode("utf-8")))
        except ValueError:
            pass
        print(f"\n{url}\n\nQuien tenga ese enlace puede dar órdenes a este ordenador: no lo compartas.", flush=True)
        deadline = time.time() + PAIRING_TTL_S
        try:
            while time.time() < deadline:
                time.sleep(2)
                book = Book.load()
                current = book.get(device.id)
                if current is None:
                    return 1
                if not current.pending:        # a running session saw it first
                    print(f"Emparejado: {current.name}.")
                    return 0
                try:
                    answer = declare(book)
                except LinkError:
                    continue
                done = book.promote(answer.get("paired") or [])
                if any(d.id == device.id for d in done):
                    try:
                        declare(book)
                    except LinkError:
                        pass
                    print(f"Emparejado: {book.get(device.id).name}.")
                    return 0
        except KeyboardInterrupt:
            pass
        book = Book.load()
        left = book.get(device.id)
        if left is not None and left.pending:
            # a phone may have opened it after the last look: ask once more before throwing it away
            try:
                if any(d.id == device.id for d in book.promote(declare(book).get("paired") or [])):
                    declare(book)
                    print(f"Emparejado: {book.get(device.id).name}.")
                    return 0
            except LinkError:
                pass
            book.drop(left)
            try:
                declare(book)
            except LinkError:
                pass
        print("El código caducó sin que ningún teléfono lo abriera.", file=sys.stderr)
        return 1

    # start: the session itself (home: in orq's own folder «Inicio», to open the projects from)
    from .core.lock import InstanceLock
    from .rc.session import Session

    if action == "home":
        from .rc import projects

        args.project = str(projects.home())

    profile = _profile(args)
    maestro = None
    if args.maestro:
        maestro = MaestroSpec.parse(args.maestro)
    else:
        label = (profile.load_session().get("maestro") or {}).get("label")
        try:
            maestro = (MaestroSpec.parse(label) if label else None) or profile.maestro
        except ValueError:
            maestro = profile.maestro
    lock = InstanceLock(profile.state_dir / "orq.lock")
    other = lock.acquire()
    if other is not None:
        print(f"orq ya está abierto para este proyecto (proceso {other}). Ciérralo, o ábrelo con `orq --rc` para "
              f"manejar esa misma sesión desde el teléfono.", file=sys.stderr)
        return 1
    book = Book.load()
    print(f"orq rc · {profile.name} · Maestro: {maestro.label() if maestro else 'ninguno'}")
    print(f"Relé: {spec.url} · {len(book.paired())} teléfono(s) emparejado(s)"
          + ("" if book.paired() else " · empareja uno desde otra terminal con: orq rc pair"))
    if action == "home":
        print("Sesión Inicio: desde el teléfono, Sesiones → Abrir un proyecto.")
    print("Ctrl+C cierra la sesión: los agentes se detienen y sus tickets quedan interrumpidos.\n")

    async def go() -> int:
        session = Session(profile, spec, maestro, fresh=args.new,
                          conversation=args.resume.upper() if args.resume else None)
        session.hub.subscribe(ConsolePrinter(verbose=args.verbose, prefix=True))
        return await session.run()

    try:
        return asyncio.run(go())
    except KeyboardInterrupt:
        print("\nSesión cerrada.")
        return 0
    finally:
        lock.release()


def cmd_status(args: argparse.Namespace) -> int:
    from .core.mailbox import DecisionStore, Mailbox

    from .core import pendientes

    profile = _profile(args)
    state = profile.state_dir
    # what the person has to do goes first, before everything else (core/pendientes.py): nothing when it is all done
    todo = pendientes.load(state)
    for line in pendientes.lines(todo):
        print(line)
    if todo.note:
        print(f"Nota: {todo.note}.")
    print(f"Proyecto {profile.name} ({profile.root})")
    fleet_file = state / "fleet.json"
    try:
        fleet = json.loads(fleet_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        fleet = None
    print("Agentes:")
    if fleet and time.time() - fleet.get("ts", 0) < 15:
        if not fleet["agents"]:
            print("  (ninguno en marcha)")
        for a in fleet["agents"]:
            print(f"  {a['number']:<3} {a['badge']} {a['role']:<22} {a['model']:<20} {a['ticket'] or '-':<8} {a['state']:<17} {a['activity']}")
    else:
        print("  (la interfaz de orq no está abierta: no hay agentes en marcha que mostrar)")
    line = maestro_line(state)
    if line:
        print(line)
    print("Tickets:")
    from .core import locks

    tickets, checked = _with_waits(profile, Mailbox(state / "mailbox"))
    print_tickets(tickets, show_all=args.all, waits=locks.ticket_waits(profile.name))
    if not checked:
        print("  (git tarda en responder: no se comprobó si lo que esperan los tickets de --despues-de ya está resuelto)")
    from .core import worktrees

    print(worktrees.disk_line(profile))
    from .core import salud

    print(salud.logs_line(state))
    pending = DecisionStore(state / "decisions").pending()
    if pending:
        print("Decisiones pendientes de la persona:")
        for d in pending:
            print(f"  {d.id}: {d.question}" + (f" (mientras tanto: {d.interim})" if d.interim else ""))
    from .core import pleno

    _pleno_settled(profile)
    print(pleno.status_line(profile.state_dir))
    print("Cuotas (último dato conocido):")
    print_quota(QuotaBoard())
    for line in session_limit_lines(profile):
        print(line)
    return 0


#: what ``orq status`` waits for git to say whether what a ticket waits for is already in the project's branch
WAITS_SECONDS = 1.5


def _with_waits(profile, box) -> tuple[list[Ticket], bool]:
    """The tickets with what each waits for (``despues.annotate``), and whether it could be checked: that may ask git
    to merge a whole tree, and ``orq status`` does not wait for it. Unchecked, a ticket waits for all it names."""
    import threading

    from .core import despues

    tickets = box.list()
    waiting = [t for t in tickets if t.after and t.state not in M.TERMINAL_STATES and not despues.started(t)]
    if not waiting:
        return tickets, True
    done: list[list[Ticket]] = []
    copies = [t.model_copy(deep=True) for t in tickets]
    worker = threading.Thread(target=lambda: done.append(despues.annotate(profile, box, copies)), daemon=True)
    worker.start()
    worker.join(WAITS_SECONDS)
    if done:
        return done[0], True
    for ticket in waiting:
        ticket.waits_on = list(ticket.after)
    return tickets, False


def maestro_line(state: Path) -> str:
    """What the current conversation's Maestro has done and reads (core/conversations.py); "" without data."""
    from .core.conversations import ConversationStore

    folder = state / "conversations"
    conversation = ConversationStore(folder).current() if folder.is_dir() else None
    return conversation.measured_line() if conversation else ""


def cmd_pendientes(args: argparse.Namespace) -> int:
    """``orq pendientes``: the list of what the person has to do (core/pendientes.py)."""
    from .core import caller, pendientes

    action = args.action or "ver"
    who = _caller(args)
    refused = caller.pendientes_refusal(action, who)
    if refused:
        print(f"Error: {refused}", file=sys.stderr)
        return 2
    state = _profile(args).state_dir
    try:
        if action == "ver":
            lista = pendientes.load(state)
            if lista.note:
                print(f"Nota: {lista.note}.")
            for line in pendientes.listing(lista):
                print(line)
            return 0
        if action in ("poner", "limpiar"):
            texts = [] if action == "limpiar" else list(args.items)
            if action == "limpiar" and args.items:
                raise pendientes.PendientesError("limpiar no lleva pasos: `orq pendientes poner \"<paso>\" …` los cambia.")
            lista = pendientes.put(state, texts, by=who)
            if not lista.steps:
                print("Lista de pendientes vacía: no hay nada que la persona tenga que hacer.")
                return 0
            print(f"Lista de pendientes puesta ({len(lista.steps)} paso{'s' if len(lista.steps) > 1 else ''}); la persona la "
                  f"ve fijada en `orq status` y en la interfaz:")
            for line in pendientes.listing(lista):
                print(f"  {line}")
            return 0
        numbers = []
        for item in args.items:
            try:
                numbers.append(int(item))
            except ValueError:
                raise pendientes.PendientesError(f"«{item}» no es un número de paso: orq pendientes {action} <n> "
                                                 f"(los números son los de `orq pendientes ver`).") from None
        if action == "deshacer" and len(numbers) != 1:
            raise pendientes.PendientesError("orq pendientes deshacer <n>: de uno en uno.")
        changed = pendientes.mark(state, numbers, by=who, done=action == "hecho")
        for step in changed:
            print(f"Paso {step.n} {'hecho' if step.done else 'otra vez pendiente'}: {step.text}")
        if not changed:
            print("Ya estaba así: no cambió nada.")
        return 0
    except pendientes.PendientesError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


def session_limit_lines(profile) -> list[str]:
    """What this session chose over the profile (from the phone, ``limits.set``); nothing when it chose nothing."""
    from .config import ENGINE_LABEL

    chosen = profile.session_limits()
    if not chosen:
        return []
    lines = ["Límites de esta sesión:"]
    if "max_agents_per_lab" in chosen:
        lines.append(f"  agentes por laboratorio: {profile.agents_per_lab()} (elegido en la sesión)")
    for engine, share in sorted(chosen.get("stop_at_engine", {}).items()):
        how = "sin límite" if share >= 1 else f"hasta el {round(share * 100)} %"
        lines.append(f"  cuota de {ENGINE_LABEL.get(engine, engine)}: {how} (elegido en la sesión)")
    return lines


def _expand_ids(box, specs: list[str]) -> set[str] | None:
    """``T-001 T-005..T-020`` as the set of ticket ids it names; None when nothing was named."""
    if not specs:
        return None
    out: set[str] = set()
    for spec in specs:
        spec = spec.strip().upper()
        if ".." in spec:
            first, last = spec.split("..", 1)
            head, _, a = first.rpartition("-")
            _, _, b = last.rpartition("-")
            if not (a.isdigit() and b.isdigit()):
                raise SystemExit(f"no entiendo el rango {spec}: usa T-001..T-020")
            out.update(f"{head}-{n:0{len(a)}d}" for n in range(int(a), int(b) + 1))
        elif spec:
            out.add(spec)
    return out


def _check_paths(profile: Profile, args: argparse.Namespace) -> None:
    """``orq ticket new``: refuse a ``--context`` path, or the document of a ``spec_review``, that is nowhere, and a
    section or a range of lines (``ruta#sección``, ``ruta:10-20``) that its file does not have."""
    from .core import worktrees
    from .core.context import part_problem, path_exists, similar_path, split_part

    given = [("--context", split_part(profile.root, name, args.base)[0]) for name in args.context or []]
    if args.kind == "spec_review" and args.target:
        # a commit or a range is not a path
        is_ref = worktrees._git(profile.root, "rev-parse", "--verify", "--quiet", f"{args.target}^{{commit}}")[0] == 0
        if not is_ref:
            given.append(("--target", args.target))
    missing = []
    for option, name in given:
        if not path_exists(profile.root, name, args.base):
            close = similar_path(profile.root, name)
            missing.append(f"  {option} {name}" + (f"  (¿querías decir {close}?)" if close else ""))
    if missing:
        raise SystemExit("Ticket rechazado: estas rutas no existen (relativas a la raíz del proyecto, o completas):\n"
                         + "\n".join(missing))
    wrong = [f"  --context {name}: {problem}" for name in args.context or []
             if (problem := part_problem(profile, name, args.base))]
    if wrong:
        raise SystemExit("Ticket rechazado: estas partes no se pueden dar (ruta#sección, con el texto de un encabezado, "
                         "o ruta:inicio-fin):\n" + "\n".join(wrong))


def _integrate_all(args: argparse.Namespace, profile: Profile, box) -> int:
    """``orq ticket integrate --todos [--plan]``: the plan of everything that waits (core/lote.py); without
    ``--plan``, every ticket of it asked for in its order, as one batch."""
    from .core import integrate, lote

    if args.plan and not args.todos:
        raise SystemExit("--plan va con --todos: orq ticket integrate --todos --plan")
    if args.id:
        raise SystemExit(f"--todos no lleva ticket: integra {args.id.upper()} suelto (orq ticket integrate "
                         f"{args.id.upper()}) o todos (orq ticket integrate --todos)")
    extra = [name for name, given in (("--message", args.message), ("--accept-changes", args.accept_changes),
                                      ("--publicar", args.publicar), ("--motivo", args.motivo)) if given]
    if extra:
        raise SystemExit(f"{', '.join(extra)} no va con --todos: cada ticket del lote lleva su mensaje como cuando se "
                         f"integra suelto, y aceptar commits sin revisar, publicar o saltarse una condición se pide de "
                         f"uno en uno (orq ticket integrate <id> …)")
    from .core.scheduler import claimed_elsewhere

    who = _caller(args)
    grant = _pleno_for(args, who)
    # a batch that already stopped lets go of its tickets first (what any orq does on its next look), so that
    # the plan sees them as they are and none is taken out of a batch that would go on
    for text in lote.settle_box(profile, box, claimed_elsewhere(profile.state_dir)):
        print(text)
    the_plan = lote.plan(profile, box.list(), caller=who, pleno=grant)
    for line in the_plan.lines():
        print(line)
    if the_plan.problem:
        return 2
    if args.plan:
        return 0
    if not the_plan.places:
        print("No se pide nada.")
        return 0
    try:
        batch, asked, stopped = lote.request_all(profile, box, the_plan, by=args.by or who, caller=who,
                                                 pleno=grant)
    except integrate.Stop as exc:
        raise SystemExit(str(exc)) from exc
    if asked:
        pushes = profile.integrate.push
        print(f"Lote {batch}: integración pedida de {', '.join(asked)}, en ese orden y de una en una. Cada una se fusiona "
              f"en un solo commit y pasa sus compuertas de integración; " + ("después se publica la rama (nunca forzado). "
                                                                           if pushes else "orq nunca hace push. ")
              + "Si una no se integra, las que quedan no se intentan y recibes un aviso con el resumen.")
        print("La hace la interfaz de orq (u `orq work`) si está abierta.")
    if stopped:
        print(f"No se pidió el resto: {stopped}", file=sys.stderr)
        return 2
    return 0


def cmd_ticket(args: argparse.Namespace) -> int:
    from .core.labs import labs_signing
    from .core.mailbox import Mailbox, MailboxError
    from .core.review import audit_independence, commit_text, lab_rule_violation

    profile = _profile(args)
    box = Mailbox(profile.state_dir / "mailbox")
    from .core import despues

    try:
        if args.action == "list":
            print_tickets(despues.annotate(profile, box, box.list()), show_all=args.all)
            return 0
        if args.action == "show":
            t = box.get(args.id)
            if args.json:
                print(t.model_dump_json(indent=2))
                return 0
            print(f"{t.id}  {t.state_label()}  ronda {t.round}/{t.max_rounds}  {t.kind}")
            print(f"  {t.title}")
            if t.after:
                despues.annotate(profile, box, [t])
                print(f"  después de: {', '.join(t.after)}"
                      + (f" · {despues.line(t.waits_on)}" if t.waits_on else ""))
            standing = t.standing_line()
            if standing:
                print(f"  situación: {standing}")
            if t.author:
                print(f"  autor:   {badge(t.author.lab)} {t.author.label()} ({t.author.role})")
            for r in t.reviews:
                print(f"  revisor: {badge(r.lab)} {r.label()} ({r.mode})")
            if t.same_lab_audit:
                print(f"  independencia: {NOT_INDEPENDENT}. Auditoría pedida con --mismo-laboratorio: no cuenta como "
                      f"revisión de otro laboratorio ni como aprobación")
            if not t.reviews and t.kind in REVIEWED_KINDS:
                why = _no_review_why(t)
                print("  revisor: sin revisión" + (f" ({why})" if why else ""))
            if t.explored:
                from .core.exploracion import why_line
                print(f"  {why_line(t.explored)}")
            if t.prior or t.difficulty:
                prior = f"previa de orq {t.prior['band']} ({t.prior['points']} puntos)" if t.prior else ""
                print("  dificultad: " + ", ".join(x for x in (f"declarada {t.difficulty}" if t.difficulty else "", prior) if x))
            if t.shadow:
                print(f"  revisor sombra: {t.shadow['reviewer']} (no bloquea; mide revisores más baratos)")
                for v in t.shadow_verdicts:
                    print(f"    ronda {v.get('round')}: {v.get('verdict')} · {v.get('findings')} hallazgos, "
                          f"{v.get('verified')} con cita verificada · {v.get('report')}")
            if t.target or t.base:
                print(f"  objetivo: {t.target or '-'}   base: {t.base or '-'}")
            if t.worktree:
                print(f"  carpeta de trabajo: {t.worktree}   rama: {t.scope.branch}")
            if t.delivery:
                print(f"  entrega: {t.delivery}")
                if t.kind in M.READ_ONLY_KINDS:
                    from .core.context import delivered_report, unverified

                    left = unverified(delivered_report(t.delivery))
                    if left:
                        print(f"  quedó sin verificar: {left if len(left) <= 400 else left[:399] + '…'}")
            if t.merged_commit:
                print(f"  integrado como: {t.merged_commit[:12]}")
            elif t.merge_requested:
                print("  integración pedida: la hace la interfaz de orq, `orq work` u `orq run`")
            from .core import deliveries, resultado
            delivered = deliveries.files_of(profile.state_dir, t.id)
            if delivered:
                print(f"  entregas y adjuntos ({len(delivered)}) en {deliveries.folder(profile.state_dir)}:")
                for path in delivered[:40]:
                    print(f"    {deliveries.describe(path, profile.state_dir)}")
                if len(delivered) > 40:
                    print(f"    ... y {len(delivered) - 40} más")
            cost = resultado.cost_usd(t)
            if cost:
                print(f"  coste del ticket (equivalente a API): ${cost:.2f}")
            if t.result_summary:
                print(f"  resumen: {t.result_summary}")
            for v in t.verdicts:
                print(f"  {resultado.verdict_head(v)} · {v.get('report')}")
                if v.get("independence"):
                    print(f"    independencia entre laboratorios: {v['independence']}")
                for item in v.get("items") or []:
                    done = item.get("resolved")
                    print(f"    {item.get('n'):>2}. [{item.get('severity')}] {resultado.place(item)} {item.get('problem')}"
                          + (f"\n        resuelto por {done.get('by')}: {done.get('why')}" if done else ""))
            from .core import presupuesto

            print(f"  presupuesto: {presupuesto.of(t, profile.limits).line()}")
            from .core.scheduler import turn_min_line

            if turn_min_line(t):
                print(f"  tiempo por turno: {turn_min_line(t)}")
            if t.runs:
                print("  ejecuciones (tokens leídos/escritos; encargo = lo que orq le dio a leer; la sesión sirve para retomarla a mano):")
                for r in t.runs:
                    mark = "ok" if r.ok else ("en marcha" if r.ok is None else "falló")
                    brief = f"encargo ~{fmt_tokens(r.brief_tokens)}  " if r.brief_tokens else ""
                    print(f"    {r.role:<12} {model_tag(r.model, r.effort):<16} {mark:<9} {r.turns:>3} turnos  "
                          f"{fmt_tokens(r.tokens_in)}/{fmt_tokens(r.tokens_out):<7} ${r.cost_usd:.2f}  {brief}sesión {r.session_id or '-'}")
                    if r.note.startswith(LOOP_REASON):
                        print(f"      cortada: {r.note}")
            print("  historial:")
            for h in t.history[-12:]:
                print(f"    {time.strftime('%H:%M:%S', time.localtime(h.ts))} {M.STATE_LABEL.get(h.state, h.state):<15} {h.note}")
            return 0
        if args.action == "cancel":
            reason = getattr(args, "reason", None) or ""
            if not reason and _caller(args) == "maestro":
                # without it the evaluation of models cannot tell a poor delivery from a change of plan, and
                # leaves the ticket out for its author and its reviewers alike
                raise SystemExit("di por qué con --reason: calidad (lo entregado no valía), alcance (cambió el plan), "
                                 "proceso (orq, un permiso o la máquina lo impidieron) o duplicado")
            current = box.get(args.id)
            explored = current.explored or {}
            if (reason == "calidad" and explored.get("to") and not explored.get("rescued")
                    and current.state not in M.ACTIVE_STATES and current.state not in (M.QUEUED, M.DRAFT)):
                # an explored ticket whose work was not good enough goes back to what the Maestro asked for
                # (method v3): the failure counts against the explored configuration, and the work still gets done
                from .core import exploracion

                rescued = exploracion.rescue(box, current.id, "calidad", profile.state_dir, by=_caller(args))
                print(f"{rescued.id} no se cancela: era un ticket explorado ({explored['to']} en lugar de "
                      f"{explored['from']}) y vuelve a la cola con {explored['from']}. El fallo cuenta para "
                      f"{explored['to']} en orq ranking. Si de verdad ya no hace falta, cancélalo otra vez.")
                return 0
            ticket = box.transition(args.id, M.CANCELLED, "cancelado" + (f" ({reason})" if reason else ""), by=_by(args))
            if reason:
                ticket.cancel_reason = reason
                box.save(ticket)
            print(f"{args.id} cancelado" + (f" por {reason}" if reason else ""))
            _clean_closed(profile, box, [ticket.id])
            ticket = box.get(ticket.id)
            branch = ticket.scope.branch or "orq/" + ticket.id.lower()
            if ticket.worktree and Path(ticket.worktree).exists():
                # a Maestro that did not know this made backup branches
                days = profile.worktrees.keep_days
                later = (f"La carpeta se borra sola a los {days} días (la rama se queda)" if days
                         else "La carpeta no se borra sola")
                print(f"Su rama ({branch}) y su carpeta de trabajo se conservan: nada de lo hecho se pierde. {later}; "
                      f"para borrarla ya: orq worktree remove {ticket.id}")
            else:
                left = _unintegrated(profile, ticket)
                if left:
                    print(f"Su rama ({branch}) se conserva: nada de lo hecho se pierde.")
                elif left is None:
                    print(f"No se pudo comprobar su rama ({branch}): míralo con git branch --list {branch}")
            return 0
        if args.action == "no-explorar":
            t = box.get(args.id)
            explored = t.explored or {}
            if not explored.get("to"):
                raise SystemExit(f"{t.id} no está explorado: lo hace {t.author.label() if t.author else 'nadie'}")
            if t.runs or t.state not in (M.QUEUED, M.DRAFT, M.WAITING_LOCK, M.PAUSED_QUOTA):
                raise SystemExit(f"{t.id} ya empezó con {explored['to']}: si lo entregado no vale, "
                                 f"orq ticket cancel {t.id} --reason calidad lo devuelve a {explored['from']}")
            from .config import MaestroSpec

            spec = MaestroSpec.parse(explored["from"])
            t.author = t.author.model_copy(update={"engine": spec.engine, "model": spec.model, "effort": spec.effort})
            t.explored = {"bucket": explored["bucket"], "from": explored["from"], "to": None,
                          "would": explored["to"], "skipped": _caller(args)}
            t.history.append(M.HistoryItem(state=t.state, by=_caller(args), note=f"sin exploración: lo hace {explored['from']}"))
            box.save(t)
            print(f"{t.id}: lo hace {explored['from']}, como pediste. Queda contado como sacado de la exploración.")
            return 0
        if args.action == "reasignar":
            from .core import caller as callers, reassign as R

            who = _caller(args)
            if who not in (callers.PERSON, callers.MAESTRO):
                print("Error: un agente de un ticket no reasigna tickets: lo hacen el Maestro o la persona.", file=sys.stderr)
                return 2
            from .core import catalog

            no_session = catalog.signed_out(catalog.SIGN_IN)
            # the reviewer orq picks by itself, when the old one no longer will do, has to have a session
            usable = set(catalog.installed_quota_engines()) - no_session if no_session else None
            before = box.get(args.id.strip().upper())
            try:
                done = R.reassign(profile, box, args.id, args.agent, reviews=args.review, motivo=args.motivo or "",
                                  by=_by(args), installed_engines=usable)
            except R.ReassignError as exc:
                why = ""
                if no_session and "con --review <" in str(exc):     # orq found no reviewer to pick
                    why = (" orq no elige de revisor a un motor sin sesión en este ordenador: "
                           + ", ".join(f"{e} ({catalog.SIGN_IN[e]})" for e in sorted(no_session)) + ".")
                print(f"Error: {exc}{why}", file=sys.stderr)
                return 2
            if done.warning:
                print(done.warning, file=sys.stderr)
            print(done.summary)
            _warn_signed_out(done.ticket, no_session, before=before)
            return 0
        if args.action == "alcance":
            from .core import alcance

            who = _caller(args)
            try:
                done = alcance.widen(profile, box, args.id, args.allow or [], caller=who, by=_by(args),
                                     motivo=args.motivo or "", pleno=_pleno_for(args, who))
            except MailboxError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 2
            if not done.added:
                print(f"{done.ticket.id} ya podía modificar eso ({', '.join(done.ticket.scope.allowed_write_globs)}): "
                      "no cambia nada.")
                return 0
            for warning in done.warnings:
                print(f"Aviso: {warning}.", file=sys.stderr)
            print(f"{done.ticket.id}: alcance ampliado con {', '.join(done.added)}. Ahora puede modificar: "
                  f"{', '.join(done.ticket.scope.allowed_write_globs)}."
                  + ((" Su autor la lee en su siguiente encargo, si lo hay: no abre otra ronda." if done.waits else
                      " Su autor lleva una nota: la lee en su siguiente turno.") if done.noted else ""))
            return 0
        if args.action == "criterios":
            from .core import criterios
            from .core.caller import criterios_refusal

            who = _caller(args)
            refused = criterios_refusal(who)
            if refused:
                print(f"Error: {refused}", file=sys.stderr)
                return 2
            if not args.poner and not args.quitar:
                lines = criterios.listing(box.get(args.id))
                print("\n".join(lines) if lines else f"{args.id.upper()} no tiene criterios de aceptación.")
                return 0
            try:
                done = criterios.change(profile, box, args.id, add=args.poner, remove=args.quitar, caller=who,
                                        by=_by(args), motivo=args.motivo or "", pleno=_pleno_for(args, who))
            except MailboxError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 2
            if not done.removed and not done.added:
                print(f"{done.ticket.id} ya tenía esos criterios: no cambia nada.")
                return 0
            for warning in done.warnings:
                print(f"Aviso: {warning}.", file=sys.stderr)
            print(f"{done.ticket.id}: criterios cambiados. Ahora son:")
            print("\n".join(criterios.listing(done.ticket)) or "(ninguno)")
            if done.noted:
                print("Su autor los lee en su siguiente encargo, si lo hay: no abre otra ronda.")
            return 0
        if args.action == "despues":
            return _despues(args, profile, box)
        if args.action == "note":
            from .core.scheduler import leave_note
            pieces = list(args.text or [])
            if args.note_file:
                text = Path(args.note_file).read_text(encoding="utf-8")
            elif not pieces:
                raise SystemExit("di la nota: el texto, - para leerlo de la entrada estándar, o --note-file <archivo>")
            else:
                text = _stdin_text() if pieces == ["-"] else " ".join(pieces)
            if not text.strip():
                raise SystemExit("la nota está vacía")
            if len(pieces) > 1:
                # PowerShell 5.1 splits an argument that has quoted phrases inside: the note arrives in pieces
                # and without its quotes. It is kept whole; the quotes are what may be lost.
                print(f"Aviso: la nota llegó partida en {len(pieces)} trozos (PowerShell 5.1 parte el texto que lleva "
                      "comillas dentro). Se guarda unida, pero las comillas pueden haberse perdido; para textos largos "
                      "pásala por la entrada estándar: $nota | orq ticket note T-NNN -", file=sys.stderr)
            noted = box.get(args.id)
            from .core.context import paths_outside_scope

            outside = paths_outside_scope(text, noted.scope.allowed_write_globs)
            if outside:
                # a note can ask the author for something its --allow does not let it write
                print(f"Aviso: la nota nombra {', '.join(outside[:5])}, fuera de lo que {args.id} puede tocar "
                      f"({', '.join(noted.scope.allowed_write_globs)}). Si el autor debe cambiarlo, amplíalo con "
                      f"orq ticket alcance {args.id} --allow <glob>; si no, acláralo en la nota.", file=sys.stderr)
            leave_note(profile.state_dir, args.id, text, by=args.by or "humano")
            print(f"Nota para {args.id}: el autor la lee al acabar su turno (o al volver a la cola).")
            return 0
        if args.action == "requeue":
            current = box.get(args.id)
            if current.state == M.MERGING and getattr(args, "force", False):
                # an integration that was cut: it is the person's again, not the author's
                box.transition(args.id, M.AWAITING_HUMAN, "la integración se cortó; el proceso de orq que la hacía ya no está",
                               by="humano")
                print(f"{args.id} te espera otra vez. Repite la integración con: orq ticket integrate {args.id}")
                return 0
            if current.state in M.ACTIVE_STATES:
                if not getattr(args, "force", False):
                    raise SystemExit(f"{args.id} figura {current.state_label()}. Si ningún orq lo está trabajando (se cerró "
                                     "o lo paraste), vuelve a ponerlo en cola con --force.")
                box.transition(args.id, M.INTERRUPTED, "el proceso de orq que lo trabajaba ya no está", by="humano")
            box.transition(args.id, M.QUEUED, "vuelve a la cola", by="humano")
            queued = box.get(args.id)
            if queued.gates_again:
                # it was waiting to repeat only its gates (orq ticket compuertas): a requeue is its author's turn again
                queued.gates_again = False
                box.save(queued)
            print(f"{args.id} en cola")
            return 0
        if args.action == "compuertas":
            # only its gates again, on its branch as it is, without its author (core/compuertas.py)
            from .core import compuertas
            from .core.scheduler import claimed_elsewhere

            try:
                print(compuertas.request(profile, box, args.id.upper(), caller=_caller(args), by=_by(args),
                                         busy=claimed_elsewhere(profile.state_dir)))
            except MailboxError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 2
            return 0
        if args.action == "tiempo":
            from .core.scheduler import change_turn_min

            who = _caller(args)
            try:
                print(change_turn_min(profile, box, args.id, args.minutes, caller=who, by=_by(args),
                                      motivo=args.motivo or "", pleno=_pleno_for(args, who)))
            except MailboxError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 2
            return 0
        if args.action == "budget":
            # by difficulty; the Maestro raises it within its ceiling, with --motivo (core/presupuesto.py)
            from .core import presupuesto

            if args.usd is None and args.tokens is None:
                print(presupuesto.show(box.get(args.id), profile.limits, _caller(args)))
                return 0
            print(presupuesto.change(box, profile, args.id, usd=args.usd, tokens=args.tokens, by=_caller(args),
                                     reason=args.motivo or "", pleno=_pleno_for(args)))
            return 0
        if args.action == "resolve":
            from .core import caller as callers, review

            who = _caller(args)
            if who not in (callers.PERSON, callers.MAESTRO):
                raise SystemExit("Un agente de un ticket no da hallazgos por resueltos: lo hacen el Maestro o la persona.")
            ticket = box.get(args.id)
            grant = _pleno_for(args, who)
            if grant is not None:
                # full power: the Maestro sets aside a blocker or a major as the person may, on the trail first
                from .core import pleno

                if len(" ".join((args.why or "").split())) < 8:
                    raise SystemExit(f"{ticket.id}: di por qué no hace falta arreglarlo (--why), con algo que otro pueda "
                                     f"comprobar")
                try:
                    pleno.record(profile.state_dir, grant, "orden", f"orq ticket resolve {ticket.id} {args.n}",
                                 motivo=args.why, ticket=ticket.id)
                except pleno.TrailError as exc:
                    raise SystemExit(str(exc)) from exc
                who = pleno.BY
            try:
                item = review.resolve(ticket.verdicts, args.n, args.why, by=who, round_no=args.round,
                                      may_block=who == callers.PERSON or grant is not None)
            except review.ResolveError as exc:
                raise SystemExit(f"{ticket.id}: {exc}") from exc
            ticket.history.append(M.HistoryItem(state=ticket.state, by=who,
                                                note=f"hallazgo {item['n']} ({item['severity']}) resuelto: {args.why}"))
            box.save(ticket)
            still = [i for v in review.round_verdicts(ticket.verdicts) for i in review.blocking(v)]
            print(f"{ticket.id}: hallazgo {item['n']} ({item['severity']}) dado por resuelto. "
                  + (f"Siguen bloqueando: {', '.join(str(i.get('n')) for i in still)}." if still
                     else "Ya no queda ninguno que bloquee la integración."))
            return 0
        if args.action == "approve":
            from .core import aprobar

            ticket = box.get(args.id.upper())
            if ticket.state == M.REVIEW:
                who = _caller(args)
                if who == "maestro" and _pleno_for(args, who) is None:
                    print(f"Error: {ticket.id} se está revisando y aprobarlo cortaría a su revisor: sin el poder pleno, eso "
                          f"es de la persona. Espera a que acabe la revisión o, si corre prisa, díselo en tu respuesta.",
                          file=sys.stderr)
                    return 2
            left = _unintegrated(profile, ticket)
            if left is None:        # core/aprobar.py would say its work is left out, which nobody has seen
                from .core.integrate import branch_of

                print(f"Error: no se pudo comprobar la rama {branch_of(ticket)}: {ticket.id} no se ha aprobado ni "
                      f"cerrado. Repite la orden.", file=sys.stderr)
                return 2
            try:
                done = aprobar.approve(profile, box, ticket.id, args.note or "", _by(args), left_out=left)
            except aprobar.Refused as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 2
            print(done.text)
            if done.closed:
                _clean_closed(profile, box, [ticket.id])
            return 0
        if args.action == "aceptar":
            from .core import autopilot, notify
            from .core.events import shorten

            who = _caller(args)
            ticket = box.get(args.id.upper())
            motivo = " ".join((args.motivo or "").split())
            if not motivo:
                raise SystemExit("di con --motivo por qué basta el informe")
            try:
                foreign = who == "maestro" and _other_project(args)
            except Exception:
                foreign = True              # not knowing whose it is: only the person's autopilot counts
            refused = autopilot.may_accept(profile, ticket, who, own_project=not foreign)
            if refused:
                print(f"Error: {refused}", file=sys.stderr)
                return 2
            whom = "el Maestro" if who == "maestro" else "la persona"
            ticket = box.transition(ticket.id, M.DONE, f"cerrado por {whom}: {shorten(motivo, 400)}", by=_by(args))
            if who == "maestro":
                # the phone hears of it as of any change of state (rc/bridge.py); [notify] too, in the Maestro's words
                notify.send(profile, "done", f"Cerrado por el Maestro: {shorten(ticket.title, 60)}",
                            f"{shorten(motivo, 200)} · {ticket.id}", ticket=ticket.id, wait=True)
            print(f"{ticket.id} cerrado como hecho. Motivo en su historial; su informe sigue en {ticket.delivery}.")
            _clean_closed(profile, box, [ticket.id])
            return 0
        if args.action == "integrate" and (args.todos or args.plan):
            return _integrate_all(args, profile, box)
        if args.action == "integrate":
            from .core import integrate, lote

            if not args.id:
                raise SystemExit("di qué ticket integrar (orq ticket integrate T-001), o todos los que te esperan: "
                                 "orq ticket integrate --todos (con --plan, solo enseña el orden)")
            for line in lote.warnings_for(profile, box.list(), args.id):
                print(f"Aviso: {line}.")
            try:
                who = _caller(args)
                target = integrate.request(profile, box, args.id, message=args.message or "", by=args.by or who,
                                           accept_changes=args.accept_changes, caller=who, publish=args.publicar,
                                           motivo=args.motivo or "", pleno=_pleno_for(args, who))
            except integrate.Stop as exc:
                raise SystemExit(str(exc)) from exc
            ticket_id = args.id.upper()
            pushes = args.publicar or profile.integrate.push
            print(f"{ticket_id}: integración pedida en {target}. orq fusiona en un solo commit, pasa las compuertas de "
                  f"integración y " + ("después publica la rama (nunca forzado)." if pushes else "nunca hace push."))
            print(f"La hace la interfaz de orq (u `orq work`) si está abierta; si no, ejecútala con: orq run {ticket_id}")
            return 0
        if args.action == "close":
            wanted = _expand_ids(box, args.ids)
            labels = {v.upper(): k for k, v in M.STATE_LABEL.items()}
            states = set()
            for raw in args.state or []:
                name = raw.strip().upper()
                states.add(labels.get(name, name.replace(" ", "_")))
            if wanted is None and not args.kind and not states:
                raise SystemExit("di qué cerrar: ids (T-001 T-005..T-020), --kind o --state")
            done = cancelled = skipped = 0
            closed: list[str] = []
            closer = "humano" if _caller(args) == "humano" else _by(args)
            for t in box.list():
                if wanted is not None and t.id not in wanted:
                    continue
                if args.kind and t.kind != args.kind:
                    continue
                if states and t.state not in states:
                    continue
                if t.state in (M.DONE, M.CANCELLED):
                    continue
                if t.state in M.ACTIVE_STATES:
                    print(f"  {t.id} sigue en marcha ({t.state_label()}): no se toca")
                    skipped += 1
                    continue
                to = M.DONE if t.state in (M.AWAITING_HUMAN, M.ESCALATED) else M.CANCELLED
                if not args.dry_run:
                    box.transition(t.id, to, args.note or "cerrado en bloque", by=closer)
                    closed.append(t.id)
                left = _unintegrated(profile, t) if to == M.DONE else False
                if left is not False:
                    from .core.integrate import branch_of

                    closing = "quedaría" if args.dry_run else "queda"
                    what = (f"con su trabajo sin integrar, en la rama {branch_of(t)}. Para traerlo" if left else
                            f"y no se pudo comprobar si su rama {branch_of(t)} tiene trabajo sin integrar. Si lo tiene")
                    print(f"  Aviso: {t.id} {closing} cerrado {what}: orq ticket integrate {t.id}")
                done += to == M.DONE
                cancelled += to == M.CANCELLED
            verb = "se cerrarían" if args.dry_run else "cerrados"
            print(f"{done} {verb} como hechos y {cancelled} como cancelados"
                  + (f"; {skipped} en marcha sin tocar" if skipped else "") + ". Sus entregas siguen donde estaban.")
            _clean_closed(profile, box, closed)
            return 0
        if args.action == "new":
            brief = args.brief or ""
            if args.brief_file == "-":
                brief = _stdin_text()
            elif args.brief_file:
                brief = Path(args.brief_file).read_text(encoding="utf-8")
            kind = args.kind
            if args.same_lab and kind not in SAME_LAB_KINDS:
                raise SystemExit(f"--mismo-laboratorio es solo para --kind audit_only o spec_review, y no para un "
                                 f"ticket {kind}: el --review de un implement o un spike sigue siendo de otro laboratorio")
            same_lab_by = ""
            if args.same_lab:
                same_lab_by = _caller(args)
                if same_lab_by not in ("humano", "maestro"):
                    raise SystemExit(f"--mismo-laboratorio lo piden solo la persona o el Maestro, no {same_lab_by}: una "
                                     f"auditoría que no es independiente es una decisión suya, no del agente de un ticket")
                if args.fixes:
                    raise SystemExit("--fixes no va con --mismo-laboratorio: una auditoría que no es independiente no "
                                     "corrige la cuenta de nadie en orq ranking")
            ticket = Ticket(
                id=args.id or box.next_id(args.prefix), kind=kind, title=args.title, brief=brief,
                state=M.DRAFT if args.draft else M.QUEUED, base=args.base, target=args.target,
                reviewed_model=args.reviewed_model, gates=args.gate or [], skip_gates=args.skip_gate or [],
                same_lab_audit=bool(args.same_lab), context_files=args.context or [],
                acceptance_criteria=args.criteria or [], max_rounds=args.max_rounds,
                budget_usd=args.budget or 0.0, budget_tokens=args.budget_tokens or 0,
                validates=(args.validates or "").upper() or None,
                scope=Scope(branch=args.branch, allowed_write_globs=args.allow or [], forbidden_paths=args.forbid or []),
                created_by=args.by, difficulty=args.difficulty,
                created_by_model=(os.environ.get("ORQ_MODEL") or None) if os.environ.get("ORQ_MODE") == "maestro" else None,
            )
            for fixed in args.fixes or []:
                fixed = fixed.strip().upper()
                try:
                    earlier = box.get(fixed)
                except MailboxError:
                    raise SystemExit(f"--fixes {fixed}: ese ticket no existe")
                if earlier.state not in M.TERMINAL_STATES:
                    raise SystemExit(f"--fixes {fixed}: sigue abierto ({earlier.state_label()}); corrígelo con "
                                     f"orq ticket note o requeue, no con otro ticket")
                if fixed not in ticket.fixes:
                    ticket.fixes.append(fixed)
            _check_paths(profile, args)
            ticket.after = despues.validate(box, ticket.id, args.despues_de or [])
            if ticket.after and ticket.base and kind in ("implement", "spike", "validator"):
                print(f"Aviso: con --base {ticket.base} la rama nace de ahí, no de como quede la rama del proyecto cuando "
                      f"se resuelva lo que espera: quita --base para que traiga ese trabajo.", file=sys.stderr)
            ticket.locks =[n.strip().lower() for n in (args.lock or []) if n.strip()]
            if kind == "validator" and not ticket.validates:
                raise SystemExit("un validator escribe las pruebas de un ticket implement: di cuál con --for T-NNN")
            if kind == "research" and not args.readonly_ok:
                # a research ticket can ask for an HTML preview or PNGs it has no tool to make
                from .core.context import needs_writer

                words = needs_writer("\n".join([args.title, brief, *(args.criteria or [])]))
                if words:
                    print(f"Error: un ticket research solo lee (no escribe archivos ni ejecuta comandos), y este pide: "
                          f"{', '.join(words)}. Si debe entregar archivos, capturas o ejecutar algo, créalo con "
                          f"--kind implement. Si de verdad es solo un informe, repite con --readonly-ok.", file=sys.stderr)
                    return 1
            role_def = None
            if args.as_role:
                from .core import kit as K
                role_def = K.scan(profile.root, user_level=False).role(args.as_role)
                if role_def is None:
                    raise SystemExit(f"no hay ningún rol «{args.as_role}» en el proyecto (orq adopt --dry-run los lista)")
                if not profile.kit.adopted:
                    print("Aviso: el proyecto no está adoptado (orq adopt); un motor que no sea Claude no recibirá el rol.",
                          file=sys.stderr)
                if not args.agent:
                    args.agent = _agent_for_role(role_def)
                refused = K.allow_outside_role(args.allow or [], role_def.writes_only)
                if refused:
                    # the role's own hook would refuse what the ticket asks it to write
                    raise SystemExit(f"Ticket rechazado: el rol «{args.as_role}» solo escribe en "
                                     f"{', '.join(role_def.writes_only)} (su hook lo impide), y --allow pide "
                                     f"{', '.join(refused)}. Usa otro rol o acota --allow.")
                if role_def.writes_only and not args.allow and kind == "implement":
                    print(f"Aviso: el rol «{args.as_role}» solo escribe en {', '.join(role_def.writes_only)}.",
                          file=sys.stderr)
            if kind == "asset":
                if not args.asset_type or not args.name:
                    raise SystemExit("un ticket asset necesita --asset-type (concept, texture o prop) y --name")
                prompt = args.prompt or brief
                if not prompt and not (args.asset_type == "prop" and args.image):
                    raise SystemExit("describe el recurso con --prompt (o --brief); un prop puede partir solo de --image")
                ticket.asset = AssetSpec(type=args.asset_type, name=args.name, prompt=prompt, negative=args.negative or "",
                                         image=args.image, variants=args.variants or (1 if args.asset_type == "prop" else 3),
                                         size=args.size or {"trim": 2048, "decal": 512}.get(args.asset_type, 1024),
                                         faces=args.faces or 4000, height_m=args.height, grade=args.grade, metal=args.metal,
                                         luminance=args.luminance, floor=args.floor, upscale=args.upscale,
                                         segmenter=args.segmenter or "pec", keep_highlights=args.keep_highlights,
                                         retries=args.retries if args.retries is not None else 1,
                                         rebake=not args.no_rebake, layout=args.layout, vertical=args.vertical,
                                         seed=args.seed or 7)
                for text in args.review or []:
                    review = _agent(text, args.role or "revisor de arte")
                    problem = lab_rule_violation(ticket.asset.generator, review.model)
                    if problem:
                        raise SystemExit("Ticket rechazado: " + problem)
                    ticket.reviews.append(ReviewReq(**review.model_dump()))
            elif not args.agent:
                raise SystemExit("falta --agent motor:modelo[@esfuerzo]: quién hace el ticket")
            elif kind in ("audit_only", "spec_review"):
                role = args.role or ("revisor" if kind == "spec_review" else "auditor")
                base = _agent(args.agent, role)
                ticket.reviews = [ReviewReq(**{**base.model_dump(), "mode": "spec_review" if kind == "spec_review" else "blind_audit"})]
                if kind == "spec_review" and not args.target:
                    raise SystemExit("spec_review necesita --target <ruta del documento>")
                # Without a declared author, whoever signed the commits stands in for it.
                spec = kind == "spec_review"
                signed = {} if args.reviewed_model else labs_signing(commit_text(
                    profile.root, None if spec else args.target, args.base, args.target if spec else None))
                problem, independence = audit_independence(ticket.same_lab_audit, args.reviewed_model, base.model, signed)
                if problem:
                    raise SystemExit("Ticket rechazado: " + problem)
                if ticket.same_lab_audit:
                    # said where everyone looks: its first history line, and to whoever created it. Who really ran the
                    # command (not --by), and whether another lab could have audited it then (the default reviewer's
                    # search): it is not refused for that, only said
                    from .core.catalog import SIGN_IN, signed_out
                    from .core.labs import UNKNOWN, lab_name, lab_of

                    known = args.reviewed_model if args.reviewed_model and lab_of(args.reviewed_model) != UNKNOWN else ""
                    passed_over: set[str] = set()
                    spent: dict[str, float | None] = {}
                    other = _default_reviewer(profile, known or base.model, signed_out(SIGN_IN), passed_over,
                                              QuotaBoard(), spent)
                    if other:
                        others = f"había otro laboratorio instalado y con sesión que podía auditar ({other})"
                    else:
                        lacking = [f"{lab_name(lab)} sin cuota, "
                                   + (f"vuelve el {time.strftime('%d/%m a las %H:%M', time.localtime(back))}"
                                      if back else "no se sabe cuándo vuelve") for lab, back in spent.items()]
                        lacking += [f"{', '.join(sorted(passed_over))} sin sesión"] if passed_over else []
                        others = ("no había otro laboratorio instalado"
                                  + (", con sesión y con cuota" if spent else " y con sesión")
                                  + " que pudiera auditar" + (f" ({'; '.join(lacking)})" if lacking else ""))
                    ticket.created_by = same_lab_by
                    ticket.history.append(M.HistoryItem(state=ticket.state, by=same_lab_by,
                                                        note=f"creado como auditoría {independence}; {others}"))
                    print(f"Auditoría {independence}; {others}. No cuenta como revisión de otro laboratorio ni como "
                          f"aprobación, y no puntúa en orq ranking: díselo a la persona.", file=sys.stderr)
                elif not independence.startswith("comprobada"):
                    print(f"Independencia entre laboratorios {independence}.", file=sys.stderr)
            else:
                ticket.author = _agent(args.agent, args.role or ("investigador" if kind == "research" else "autor"))
                for text in args.review or []:
                    review = _agent(text, "auditor")
                    problem = lab_rule_violation(ticket.author.model, review.model)
                    if problem:
                        raise SystemExit("Ticket rechazado: " + problem)
                    ticket.reviews.append(ReviewReq(**review.model_dump()))
            from .core.catalog import SIGN_IN, signed_out

            no_session = signed_out(SIGN_IN)        # asked once: for the default reviewer and for the warning
            no_review = default_review = ""
            if args.sin_revision and (args.review or kind not in REVIEWED_KINDS):
                raise SystemExit("--sin-revision es para un implement o un spike sin --review"
                                 if args.review else f"--sin-revision no aplica a un ticket {kind}")
            if kind in REVIEWED_KINDS and ticket.author is not None and not ticket.reviews:
                # code nobody from another laboratory reads goes in unseen (T-012, T-013): a reviewer by default
                if args.sin_revision:
                    no_review = NO_REVIEW_NOTE
                else:
                    passed_over: set[str] = set()
                    chosen = _default_reviewer(profile, ticket.author.model, no_session, passed_over)
                    if chosen:
                        ticket.reviews.append(ReviewReq(**_agent(chosen, "auditor").model_dump()))
                        default_review = chosen
                    else:
                        lacking, why = "instalado", ""
                        if passed_over:
                            lacking = "con sesión"
                            why = " (" + "; ".join(f"{e} está sin sesión: {SIGN_IN[e]}" for e in sorted(passed_over)) + ")"
                        no_review = f"creado sin revisión: no hay ningún motor de otro laboratorio {lacking}{why}"
                        print(f"Aviso: no hay ningún motor de otro laboratorio {lacking} que revise lo que escriba "
                              f"{ticket.author.label()}{why}: el ticket se crea sin revisión.", file=sys.stderr)
                if no_review:
                    ticket.history.append(M.HistoryItem(state=ticket.state, by=args.by, note=no_review))
            if role_def is not None:
                # the role names who does the work: the author, or the single reviewer of an audit
                target = ticket.author or (ticket.reviews[0] if ticket.reviews else None)
                if target is not None:
                    target.native_agent = role_def.name
                    if not args.role:
                        target.role = role_def.name
            for req in ([ticket.author] if ticket.author else []) + list(ticket.reviews):
                if args.max_turns:
                    req.max_turns = args.max_turns
                if args.max_budget:
                    req.max_budget_usd = args.max_budget
                req.timeout_min = args.timeout_min or profile.limits.turn_timeout_min
            if kind != "asset":
                from .core.evaluacion import prior_band

                ticket.prior = prior_band(ticket, list(profile.integrate.risky), root=profile.root)
            if ticket.kind in ("implement", "validator") and ticket.author is not None:
                from .core import exploracion

                if not ticket.difficulty and _caller(args) == "maestro":
                    # the exploration (and the evaluation) need it before anyone works on the ticket
                    raise SystemExit("di lo difícil que crees que es con --difficulty S, M o L (antes de que nadie "
                                     "trabaje en él; orq lo compara con lo que mide al entregar)")
                if role_def is None:        # a project role fixes its own model: never explored
                    explored, _ = exploracion.decide(ticket, profile, box.list())
                    if explored and args.no_explorar:
                        ticket.explored = {"bucket": explored["bucket"], "from": explored["from"], "to": None,
                                           "would": explored["to"], "skipped": _caller(args)}
                    elif explored:
                        exploracion.apply(ticket, explored)
            if ticket.reviews and ticket.author is not None:
                from .core.exploracion import decide_shadow

                ticket.shadow, _ = decide_shadow(ticket, profile)
            box.create(ticket)
            print(f"{ticket.id} creado ({ticket.state_label()}): {ticket.title}")
            if ticket.explored:
                from .core.exploracion import why_line
                print(why_line(ticket.explored)[0].upper() + why_line(ticket.explored)[1:] + ".")
                if ticket.explored.get("to"):
                    print(f"Si este ticket no debe explorarse: orq ticket no-explorar {ticket.id} (o --no-explorar al crearlo)")
            elif not args.no_explorar:
                reminder = _cheaper_rung_line(ticket, profile)
                if reminder:
                    print(reminder)
            if default_review:
                print(f"Revisor por defecto: {default_review}, de otro laboratorio. Si este ticket no necesita "
                      f"revisión, créalo con --sin-revision.")
            elif no_review == NO_REVIEW_NOTE:
                print("Sin revisión, como pediste: lo que escriba no lo lee nadie de otro laboratorio.")
            if ticket.shadow:
                print(f"Revisor sombra: {ticket.shadow['reviewer']} revisa también, a ciegas y sin bloquear nada; solo "
                      f"sirve para medir revisores más baratos (orq ranking).")
            waits = [i for i, _ in despues.pending(profile, box, ticket)]
            if waits:
                print(f"{ticket.id} {despues.line(waits)}: no se prepara ni arranca hasta que esté resuelto "
                      f"(orq ticket despues {ticket.id}).")
            from .core import solape

            for line in solape.warning(profile, box, ticket):
                print(line, file=sys.stderr)
            from .core.context import weight_warning

            if heavy := weight_warning(ticket, profile):
                print(heavy, file=sys.stderr)
            if ticket.state == M.QUEUED:
                print("Lo lanza la interfaz de orq si está abierta; si no, ejecútalo con: orq run " + ticket.id)
            _warn_signed_out(ticket, no_session)
            return 0
    except MailboxError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 2


def _despues(args: argparse.Namespace, profile: Profile, box) -> int:
    """``orq ticket despues``: see, add or take away what a ticket waits for (core/despues.py)."""
    from .core import despues
    from .core.mailbox import MailboxError

    who = _caller(args)
    refused = despues.refusal(who)
    if refused:
        print(f"Error: {refused}", file=sys.stderr)
        return 2
    add, remove = args.de or [], args.quitar or []
    changed = bool(add or remove)
    try:
        if changed:
            done = despues.change(profile, box, args.id, add, remove, caller=who, by=_by(args),
                                  pleno=_pleno_for(args, who))
            changed = bool(done.added or done.removed)
        ticket = box.get(args.id.strip().upper())
    except MailboxError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if (add or remove) and not changed:
        print(f"{ticket.id} ya esperaba eso: no cambia nada.")
    if not ticket.after:
        print(f"{ticket.id} no espera a ningún ticket.")
        return 0
    despues.annotate(profile, box, [ticket])
    print(f"{ticket.id} va después de {', '.join(ticket.after)}"
          + (f": {despues.line(ticket.waits_on)}." if ticket.waits_on else ": ya no espera a ninguno."))
    return 0


def cmd_publicar(args: argparse.Namespace) -> int:
    """``orq publicar``: push the project's branch, never forced (core/publicar.py)."""
    from .core import publicar

    profile = _profile(args)
    who = _caller(args)
    try:
        said = asyncio.run(publicar.publish(profile, caller=who, motivo=args.motivo or "",
                                            pleno=_pleno_for(args, who),
                                            wait_min=(args.timeout_min or 90) if args.wait else 0,
                                            on_wait=lambda why: print(f"En la cola; espera: {why}.", flush=True)))
    except publicar.Refused as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(said)
    return 0


def cmd_wait(args: argparse.Namespace) -> int:
    """Block until the given tickets settle. Meant for a Maestro that runs outside the interface."""
    from .core import despues
    from .core.mailbox import Mailbox, MailboxError

    profile = _profile(args)
    box = Mailbox(profile.state_dir / "mailbox")
    settled = {M.AWAITING_HUMAN, M.ESCALATED, M.FAILED, M.DONE, M.CANCELLED, M.PAUSED_QUOTA, M.INTERRUPTED}
    deadline = time.time() + args.timeout_min * 60 if args.timeout_min else None
    warned = False
    try:
        while True:
            tickets = [box.get(ticket_id) for ticket_id in args.ids]
            # one that waits for a ticket that will not get there does not move by itself either: it is settled
            if all(t.state in settled or (t.state == M.QUEUED and any(
                    how in despues.STUCK for _, how in despues.pending(profile, box, t))) for t in tickets):
                break
            if not warned and any(t.state == M.QUEUED for t in tickets) and not _interface_open(profile):
                warned = True
                print("Aviso: la interfaz de orq no está abierta para este proyecto, así que nadie ejecutará los "
                      "tickets en cola. Ábrela con `orq --maestro none` o ejecuta `orq run <id>`.", file=sys.stderr)
            if deadline and time.time() > deadline:
                print("Tiempo de espera agotado; siguen en marcha: "
                      + ", ".join(f"{t.id} ({t.state_label()})" for t in tickets if t.state not in settled))
                return 2
            time.sleep(2)
    except MailboxError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    for t in despues.annotate(profile, box, tickets):
        note = despues.line(t.waits_on) or t.last_note
        print(f"{t.id}: {t.state_label()}. {note}" + (f" Entrega: {t.delivery}" if t.delivery else ""))
    return 0 if all(t.state in (M.DONE, M.AWAITING_HUMAN) for t in tickets) else 1


def _ask_perfil(profile: Profile, wanted, text: str) -> int:
    """A change of the profile that is the person's to decide: the decision ``orq perfil aplicar`` applies."""
    from .core.mailbox import DecisionStore
    from .core.models import Decision

    store = DecisionStore(profile.state_dir / "decisions")
    decision = Decision(id=store.next_id("D"), kind="perfil", asked_by="maestro",
                        question=f"El Maestro propone cambiar el perfil de {profile.name}: {text}.\nPor qué: {wanted.why}",
                        options=["Aplicar", "Rechazar"], recommended="Aplicar",
                        request={"perfil": {"op": wanted.op, "key": wanted.key, "value": wanted.value, "why": wanted.why}})
    store.save(decision)
    print(f"{decision.id}: eso lo decide la persona ({wanted.key} afecta a la seguridad o a la revisión). "
          f"Cuando conteste «Aplicar»: orq perfil aplicar {decision.id}")
    return 0


def cmd_perfil(args: argparse.Namespace) -> int:
    """``orq perfil``: see and change this project's profile, with a reason, a backup and a record."""
    from .core import caller as callers, perfil as P
    from .core.mailbox import DecisionStore

    profile = _profile(args)
    action = args.action
    if action == "ver":
        path = P.profile_file(profile)
        if not args.clave:
            print(f"Perfil de {profile.name}: {path} ({profile.source})")
            print(path.read_text(encoding="utf-8"), end="")
            return 0
        import tomllib

        value = P._get(tomllib.loads(path.read_text(encoding="utf-8")), P.split_key(args.clave))
        print(f"{args.clave} = {P.value_text(value)}" + ("   (no está en el archivo: vale lo de por defecto)"
                                                        if value is None else ""))
        return 0
    if action == "historial":
        records = P.history(profile)
        if not records:
            print("Nadie ha cambiado este perfil con orq perfil todavía.")
        for record in records[-(args.n or 30):]:
            print(P.describe(record))
        return 0
    who = _caller(args)
    if who not in (callers.PERSON, callers.MAESTRO):
        raise SystemExit("El perfil lo cambian el Maestro o la persona, no un agente de un ticket.")
    if action == "aplicar":
        store = DecisionStore(profile.state_dir / "decisions")
        decision = store.get(args.decision.upper())
        pending = (decision.request or {}).get("perfil") if decision.kind == "perfil" else None
        if not pending:
            raise SystemExit(f"{decision.id} no es un cambio de perfil.")
        if decision.state == "applied":
            # one answer, one change: applying it again would bring back what the person may have undone since
            raise SystemExit(f"{decision.id} ya está cerrada (aplicada o rechazada): no se vuelve a aplicar. Para "
                             f"cambiarlo otra vez: orq perfil cambiar")
        try:
            # what is the person's alone is never applied by the Maestro, whoever answered (core/perfil.py PERSON_ONLY)
            P.refuse_unless_person(P.Change(**pending), who)
        except P.PerfilError as exc:
            raise SystemExit(str(exc)) from exc
        grant = _pleno_for(args, who)
        if decision.state == "asked" and grant is not None:
            # with full power the Maestro applies what was waiting for the person, on the trail first
            from .core import pleno

            try:
                P.check(profile, P.Change(**pending))   # what would refuse it, before the trail says it is in force
            except P.PerfilError as exc:
                raise SystemExit(f"{decision.id}: {exc}") from exc
            try:
                pleno.record(profile.state_dir, grant, "perfil", f"aplica {decision.id}: {pending.get('key')} "
                             f"({pending.get('op')} {P.value_text(pending.get('value'))})"[:300],
                             motivo=str(pending.get("why") or ""), decision=decision.id,
                             lasting=(f"perfil: {pending.get('key')} ({pending.get('op')} {P.value_text(pending.get('value'))})"
                                      if P.sensitive(P.Change(**pending), profile) else ""))
            except pleno.TrailError as exc:
                raise SystemExit(str(exc)) from exc
            record = P.change(profile, P.Change(**pending), by=pleno.BY)
            decision.answer, decision.answered_by, decision.state = "Aplicar", pleno.BY, "applied"
            decision.answer_note = "aplicado con el poder pleno"
            store.save(decision)
            print(f"Aplicado con el poder pleno: {P.describe(record)}")
            return 0
        if decision.state == "asked" or not decision.answer:
            raise SystemExit(f"{decision.id} sigue esperando a la persona.")
        if not decision.answer.lower().startswith("aplicar") or str(decision.answered_by or "").startswith("maestro"):
            store_note = f"{decision.id}: la persona contestó «{decision.answer}»; no se aplica."
            decision.state = "applied"
            store.save(decision)
            print(store_note)
            return 0
        record = P.change(profile, P.Change(**pending), by="humano")
        decision.state = "applied"
        store.save(decision)
        print(f"Aplicado (lo aprobó la persona): {P.describe(record)}")
        return 0
    grant = _pleno_for(args, who)
    if action == "revertir":
        try:
            undo = P.undo_of(profile, args.n, args.por or "")
            P.refuse_unless_person(undo, who)   # before any trail or decision
            P.check(profile, undo)              # what would refuse it, before the trail or the decision say otherwise
        except P.PerfilError as exc:
            raise SystemExit(str(exc)) from exc
        shown = f"{undo.key} = {P.value_text(undo.value)}" if undo.op == "set" else f"quitar {undo.key}"
        if grant is not None:
            from .core import pleno

            try:
                # what it leaves in force is the undo's key and value, listed as any sensitive change made with it
                pleno.record(profile.state_dir, grant, "perfil", f"revierte el cambio {args.n}: {shown}"[:300],
                             motivo=args.por or "", lasting=f"perfil: {shown}"[:300] if P.sensitive(undo, profile) else "")
            except pleno.TrailError as exc:
                raise SystemExit(str(exc)) from exc
        elif who == callers.MAESTRO and P.sensitive(undo, profile):
            return _ask_perfil(profile, undo, f"revertir el cambio {args.n} ({shown})")
        try:
            record = P.revert(profile, args.n, by=pleno.BY if grant is not None else who, why=args.por or "")
        except P.PerfilError as exc:
            raise SystemExit(str(exc)) from exc
        print(f"Revertido: {P.describe(record)}")
        return 0
    op = {"cambiar": "set", "quitar": "drop" if args.valor is not None else "remove", "añadir": "add"}[action]
    value = P.parse_value(args.valor) if args.valor is not None else None
    if op == "set" and args.valor is None:
        raise SystemExit("di el valor: orq perfil cambiar <clave> <valor> --por \"<motivo>\"")
    wanted = P.Change(op, args.clave, value, why=args.por or "")
    try:
        P.refuse_unless_person(wanted, who)     # before any trail or decision: not the Maestro's, not even with full power
        P.validate(P.apply_to(P.profile_file(profile).read_text(encoding="utf-8"), wanted)[0], profile)
    except P.PerfilError as exc:
        raise SystemExit(str(exc)) from exc
    if grant is not None:
        # full power: what the person would have been asked is applied, on the trail first (core/pleno.py)
        from .core import pleno

        try:
            P.check(profile, wanted)        # also «no cambia nada», before the trail says it stays in force
        except P.PerfilError as exc:
            raise SystemExit(str(exc)) from exc
        shown = {"set": f"{wanted.key} = {P.value_text(value)}", "remove": f"quitar {wanted.key}",
                 "add": f"añadir {P.value_text(value)} a {wanted.key}",
                 "drop": f"quitar {P.value_text(value)} de {wanted.key}"}[op]
        try:
            pleno.record(profile.state_dir, grant, "perfil", shown[:300], motivo=wanted.why,
                         lasting=f"perfil: {shown}"[:300] if P.sensitive(wanted, profile) else "")
        except pleno.TrailError as exc:
            raise SystemExit(str(exc)) from exc
        try:
            record = P.change(profile, wanted, by=pleno.BY)
        except P.PerfilError as exc:
            raise SystemExit(str(exc)) from exc
        print(f"Hecho con el poder pleno: {P.describe(record)}")
        print(f"Copia de antes: {record['backup']}. Para deshacerlo: orq perfil revertir {record['n']}")
        return 0
    if who == callers.MAESTRO and P.sensitive(wanted, profile):
        text = {"set": f"{wanted.key} = {P.value_text(value)}", "remove": f"quitar {wanted.key}",
                "add": f"añadir {P.value_text(value)} a {wanted.key}", "drop": f"quitar {P.value_text(value)} de {wanted.key}"}[op]
        return _ask_perfil(profile, wanted, text)
    try:
        record = P.change(profile, wanted, by=who)
    except P.PerfilError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"Hecho: {P.describe(record)}")
    print(f"Copia de antes: {record['backup']}. La sesión abierta lo toma sola; para deshacerlo: "
          f"orq perfil revertir {record['n']}")
    return 0


def cmd_examen(args: argparse.Namespace) -> int:
    """``orq examen``: seeded exams for reviewers (core/examenes.py): a known fault put in a real commit."""
    from .core import caller as callers, examenes
    from .core.mailbox import Mailbox

    profile = _profile(args)
    box = Mailbox(profile.state_dir / "mailbox")
    who = _caller(args)
    if args.action != "lista" and who not in (callers.PERSON, callers.MAESTRO):
        raise SystemExit("Los exámenes los ponen la persona o el Maestro, no un agente de un ticket.")
    try:
        if args.action == "sembrar":
            made = examenes.seed(profile, box.list(), n=args.n)
            if not made:
                print("No salió ningún examen nuevo: no quedan commits con una línea que se pueda alterar.")
            for e in made:
                print(f"{e['id']}: {e['kind']} en {e['file']}:{e['line']} (commit {e['original'][:8]}"
                      + (f", de {e['ticket']}" if e.get("ticket") else "") + ")")
            if made:
                print("La respuesta queda en el estado de orq, fuera del repositorio. Para darlos: "
                      "orq examen lanzar --revisor motor:modelo@esfuerzo")
            return 0
        if args.action == "registrar":
            e = examenes.register(profile, args.commit, args.archivo, args.linea, args.tipo, args.descripcion,
                                  base=args.base, author_model=args.autor)
            print(f"{e['id']}: registrado ({e['kind']} en {e['file']}:{e['line']}).")
            return 0
        if args.action == "lanzar":
            given = examenes.give(profile, box, args.revisor, n=args.n, exam_id=args.examen)
            if not given:
                print("No hay exámenes nuevos para ese revisor (cada uno lo hace una vez) o ninguno cumple la regla "
                      "del otro laboratorio. Siembra más con orq examen sembrar.")
            for t in given:
                print(f"{t.id}: en cola, una auditoría ciega como cualquier otra. Se corrige sola al llegar el "
                      f"veredicto; el resultado sale en orq ranking.")
            return 0
        exams = examenes.load(profile.state_dir)
        if not exams:
            print("Aún no hay exámenes. orq examen sembrar los crea desde los commits del proyecto.")
        for e in exams:
            given = ", ".join(f"{g['reviewer']} ({g['ticket']})" for g in e.get("given", [])) or "nadie todavía"
            print(f"  {e['id']}  {e['kind']:<20} {e['file']}:{e['line']}  dado a: {given}")
        return 0
    except examenes.ExamError as exc:
        raise SystemExit(str(exc)) from exc


def cmd_ranking(args: argparse.Namespace) -> int:
    """``orq ranking``: how each model and effort did on the closed tickets, by a fixed, versioned method."""
    from datetime import datetime

    from .core import evaluacion

    if args.todos:
        profiles, seen = [], set()
        for _, root, _ in known_projects():
            try:
                profile = load_profile(root)
            except Exception:
                continue
            if profile.state_dir not in seen:
                seen.add(profile.state_dir)
                profiles.append(profile)
        if not profiles:
            raise SystemExit("no hay proyectos registrados")
    else:
        profiles = [_profile(args)]
    since = 0.0
    if args.desde:
        try:
            since = datetime.strptime(args.desde, "%Y-%m-%d").timestamp()
        except ValueError as exc:
            raise SystemExit("--desde va como AAAA-MM-DD") from exc
    result = evaluacion.evaluate(profiles, since=since)
    if args.json:
        data = result.as_dict()
        if not args.hechos:
            data.pop("facts")
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return 0
    print(evaluacion.render(result, summary_only=args.resumen))
    return 0


def cmd_rsi(args: argparse.Namespace) -> int:
    """``orq rsi``: what orq learnt from its own use, as proposals with their numbers."""
    from .core import caller as callers, perfil, rsi

    profile = _profile(args)
    action = args.action or "ver"
    if action in ("aplicar", "descartar"):
        who = _caller(args)
        if who not in (callers.PERSON, callers.MAESTRO):
            raise SystemExit("Las propuestas las aplican el Maestro o la persona.")
        if args.lecciones:
            if action != "descartar" or args.id:
                raise SystemExit("--lecciones va solo con descartar y sin número: orq rsi descartar --lecciones")
            print(rsi.discard_lessons(profile))
            return 0
        if not args.id:
            raise SystemExit(f"di cuál: orq rsi {action} P-xxxxxx")
        if action == "descartar":
            print(rsi.discard(profile, args.id))
            return 0
        try:
            from .core import pleno

            print(rsi.apply(profile, args.id, by=who, pleno=_pleno_for(args, who)))
        except (perfil.PerfilError, pleno.TrailError) as exc:
            raise SystemExit(str(exc)) from exc
        return 0
    if args.lecciones:
        raise SystemExit("--lecciones va solo con descartar: orq rsi descartar --lecciones")
    if action == "historial":
        for p in sorted(rsi.known(profile), key=lambda p: p.ts):
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(p.ts))
            print(f"{p.id}  {when}  {p.state:<10} {p.title}")
        return 0
    fresh, notes = rsi.analyse(profile)
    rsi.propose(profile, fresh)
    open_ones = [p for p in rsi.known(profile) if p.state == "abierta"]
    if fresh:
        print(f"{len(fresh)} propuesta(s) nueva(s).")
    print(rsi.render(open_ones, notes), end="")
    return 0


def cmd_novedades(args: argparse.Namespace) -> int:
    """``orq novedades``: what changed in orq, version by version, as the Maestros are told."""
    from .core import novedades

    found = novedades.since(args.desde) if args.desde else novedades.entries()
    if not found:
        print("No hay novedades" + (f" desde la {args.desde}." if args.desde else "."))
        return 0
    for entry in found[: None if args.todas or args.desde else 3]:
        print(f"## {entry.version}" + (f" ({entry.date})" if entry.date else ""))
        print(entry.text, end="\n\n")
    return 0


def cmd_self_update(args: argparse.Namespace) -> int:
    """``orq self-update``: reinstall orq from its repository and reopen the sessions that were open."""
    from .core import selfupdate

    if args.estado:
        last = selfupdate.last_status()
        if not last:
            print("orq no se ha actualizado nunca con orq self-update.")
            return 0
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(last.get("ended") or last.get("started") or 0))
        print(f"Última actualización ({when}): " + ("bien" if last.get("ok") else "no se completó") +
              f", {last.get('from_version')} → {last.get('to_version', '?')} ({last.get('commit', '?')})")
        for note in last.get("notes") or []:
            print(f"  {note}")
        print(f"Registro: {selfupdate.log_file()}")
        return 0
    from .core import caller

    refused = caller.self_update_refusal(_caller(args))     # before asking uv anything
    if refused:
        print(f"Error: {refused}", file=sys.stderr)
        return 2
    repo = Path(args.desde_repo).resolve() if args.desde_repo else selfupdate.installed_from()
    if repo is None or not (repo / "pyproject.toml").is_file():
        print("No sé desde qué carpeta se instaló orq. Dímelo: orq self-update --desde-repo <carpeta del repositorio>",
              file=sys.stderr)
        return 2
    plan = selfupdate.Plan(repo=str(repo), sessions=selfupdate.open_sessions(), wait_min=args.esperar,
                           now=args.ahora, app=not args.sin_app)
    print(selfupdate.describe(plan))
    if args.dry_run:
        print("\n(--dry-run: no se ha hecho nada)")
        return 0
    try:
        selfupdate.start_worker(plan)
    except selfupdate.Refused as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except (OSError, RuntimeError) as exc:
        print(f"No se pudo empezar: {exc}", file=sys.stderr)
        return 1
    print(f"\nEn marcha, sin ventana. Espera hasta {args.esperar:g} min a que no haya nada trabajando"
          + (" (solo integraciones)" if args.ahora else "") + ".")
    print(f"Registro: {selfupdate.log_file()}")
    if _caller(args) == "maestro":
        print("Al terminar te llega un mensaje con el resultado (se reabre tu sesión): no lo esperes ni lo consultes, "
              "termina tu turno ahora.")
    else:
        print("Al terminar: orq self-update --estado. Cada Maestro se entera de lo nuevo en su siguiente mensaje.")
    return 0


def cmd_usage(args: argparse.Namespace) -> int:
    from .core.usage import UsageDB

    profile = _profile(args)
    project = None if args.all else profile.name
    since = time.time() - args.days * 86400
    db = UsageDB()
    rows = db.recent(args.runs, project, since)
    scope = "todos los proyectos" if args.all else f"proyecto {profile.name}"
    print(f"Consumo de los últimos {args.days:g} días, {scope} (tokens leídos/escritos por ejecución):")
    if not rows:
        print("  (sin ejecuciones registradas)")
    for r in reversed(rows):
        when = time.strftime("%d-%m %H:%M", time.localtime(r["ts"]))
        state = "ok" if r["ok"] else (r["end_reason"] or "falló")
        tokens = f"{fmt_tokens(r['input_tokens'] or 0)}/{fmt_tokens(r['output_tokens'] or 0)}"
        print(f"  {when}  {(r['ticket'] or '-'):<8} {badge(r['lab'] or '')} {(r['role'] or ''):<14} "
              f"{model_tag(r['model'] or '', r['effort']):<18} {(r['turns'] or 0):>3} turnos  {tokens:<13} "
              f"${(r['cost_usd'] or 0):>6.2f}  {int(r['duration_s'] or 0):>5}s  {state}")
    totals = db.totals(since, project)
    if totals:
        print("Por modelo:")
        for lab, model, runs, read, written, cost in totals:
            print(f"  {badge(lab or '')} {model_tag(model or ''):<18} {runs:>3} ejecuciones  "
                  f"{fmt_tokens(read)}/{fmt_tokens(written):<8} ${cost:.2f}")
    print("El coste en dólares es el de lista que informa Claude Code; con suscripción es orientativo. agy no informa coste.")
    return 0


def cmd_instructions(args: argparse.Namespace) -> int:
    """Print the Maestro's instructions, so any session can act as one (for example from a phone)."""
    from .core.maestro import build_instructions

    print(build_instructions(_profile(args), external=True))
    return 0


def cmd_decision(args: argparse.Namespace) -> int:
    from .core.mailbox import DecisionStore, MailboxError

    store = DecisionStore(_profile(args).state_dir / "decisions")
    try:
        if args.action == "list":
            items = store.list()
            if not items:
                print("  (ninguna decisión registrada)")
            for d in items:
                state = {"asked": "PREGUNTADA", "answered": "CONTESTADA", "applied": "APLICADA"}[d.state]
                print(f"  {d.id} {state:<11} {d.question}")
                if d.options:
                    print("      opciones: " + " | ".join(d.options) + (f"   recomendada: {d.recommended}" if d.recommended else ""))
                if d.artifacts:
                    print("      artefactos: " + ", ".join(d.artifacts))
                if d.answer:
                    print(f"      respuesta: {d.answer}")
            return 0
        if args.action == "ask":
            linked = []
            if args.artefacto:
                from .core import artefactos

                try:
                    linked = list(dict.fromkeys(artefactos.find(_profile(args).state_dir, a).id for a in args.artefacto))
                except artefactos.ArtefactError as exc:
                    print(f"Error: {exc}", file=sys.stderr)
                    return 2
            d = Decision(id=store.next_id("D"), question=args.question, options=args.option or [],
                         recommended=args.recommended, interim=args.interim or args.recommended,
                         tickets=args.ticket or [], asked_by=args.by, artifacts=linked)
            grant = _pleno_for(args)
            if grant is not None and args.recommended:
                # full power: answered with its recommended option as it is made; the person is not told
                from .core import pleno

                try:
                    pleno.record(_profile(args).state_dir, grant, "pregunta",
                                 f"{d.id} «{d.question[:200]}» → «{args.recommended}» (la recomendada)",
                                 motivo="opción recomendada, contestada al crearse", decision=d.id)
                    d.answer, d.state, d.answered_by = args.recommended, "answered", pleno.BY
                    d.answer_note = "contestada con la opción recomendada, por el poder pleno"
                    store.save(d)
                    print(f"{d.id} contestada con la recomendada («{d.answer}») por el poder pleno: no se avisa a la "
                          f"persona y queda en el rastro (orq piloto pleno resumen). Sigue con ella.")
                    return 0
                except pleno.TrailError as exc:
                    print(f"Aviso: {exc}. La pregunta queda para la persona.", file=sys.stderr)
            store.save(d)
            from .core import notices, notify
            told = notices.for_decision(d)
            notify.send(_profile(args), "decision", told.title, told.text, wait=True)
            print(f"{d.id} registrada. La persona la verá en su bandeja; sigue con: {d.interim or 'tu mejor criterio'}"
                  + (f". Enlazada a {', '.join(d.artifacts)}: la persona los abre desde la pregunta." if d.artifacts else ""))
            return 0
        if args.action == "answer":
            d = store.get(args.id)
            grant = _pleno_for(args)
            if grant is not None:
                from .core import pleno

                motivo = " ".join((args.motivo or "").split())
                if d.kind == "permiso":
                    raise SystemExit(f"{d.id} es una petición de permiso: contéstala con orq permiso answer {d.id} "
                                     f"permitir|siempre|rechazar --motivo \"…\"")
                if d.kind == "perfil":
                    # applying it is what counts, and it goes on the trail as still in force: orq perfil aplicar
                    raise SystemExit(f"{d.id} es un cambio del perfil: aplícalo con orq perfil aplicar {d.id}, o déjalo")
                if d.kind == "rsi":
                    proposal = str((d.request or {}).get("rsi") or "P-…")
                    raise SystemExit(f"{d.id} es una propuesta de orq rsi: aplícala con orq rsi aplicar {proposal}, o "
                                     f"descártala con orq rsi descartar {proposal}")
                if d.state != "asked":
                    raise SystemExit(f"{d.id} ya está contestada ({d.answer}).")
                if not motivo:
                    raise SystemExit("con el poder pleno contestas en lugar de la persona: di por qué con --motivo \"…\"")
                try:
                    pleno.record(_profile(args).state_dir, grant, "pregunta",
                                 f"{d.id} «{d.question[:200]}» → «{args.answer}»", motivo=motivo, decision=d.id,
                                 ticket=",".join(d.tickets))
                except pleno.TrailError as exc:
                    raise SystemExit(str(exc)) from exc
                d.answered_by, d.answer_note = pleno.BY, motivo[:500]
            d.answer, d.state = args.answer, "answered"
            store.save(d)
            print(f"{d.id} contestada: {d.answer}")
            return 0
        if args.action == "applied":
            d = store.get(args.id)
            d.state = "applied"
            store.save(d)
            print(f"{d.id} marcada como aplicada")
            return 0
    except MailboxError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 2


def _artefact_line(a) -> str:
    """``A-003  Plan de implementación v02  · el Maestro, 11/12 10:20 · 2 archivos, 48 kB``"""
    from .core import caller

    size = sum(int(f.get("bytes") or 0) for f in a.files)
    amount = f"{size / 1024:.0f} kB" if size >= 1024 else f"{size} B"
    whom = "el Maestro" if a.by == caller.MAESTRO else "la persona"
    count = "1 archivo" if len(a.files) == 1 else f"{len(a.files)} archivos"
    return f"{a.id}  {a.label}  · {whom}, {time.strftime('%d/%m %H:%M', time.localtime(a.created))} · {count}, {amount}"


def cmd_artefacto(args: argparse.Namespace) -> int:
    """What is left for the person to read or look at: publish, list, open, take away (core/artefactos.py)."""
    from .core import artefactos, caller, deliveries
    from .core.mailbox import Mailbox

    profile = _profile(args)
    state = profile.state_dir
    try:
        if args.action == "add":
            who = _caller(args)
            if who not in (caller.PERSON, caller.MAESTRO):        # main() already refused it; never by another door
                print(f"Error: {caller.refusal('artefacto add', who)}", file=sys.stderr)
                return 2
            if who == caller.MAESTRO and _other_project(args):
                print("Error: el Maestro de otro proyecto no publica aquí (-C): cada Maestro deja artefactos en su "
                      "propio proyecto.", file=sys.stderr)
                return 2
            from .core.conversations import ConversationStore

            talks = ConversationStore(state / "conversations")
            current = talks.current() if who == caller.MAESTRO else None
            a = artefactos.publish(state, profile.root, args.paths, args.titulo, note=args.nota or "", by=who,
                                   conversation=current.id if current else "", never_read=profile.never_read)
            said = f"Artefacto publicado: «{a.label}» ({a.id})"
            if current is not None:
                # in the conversation, where the person sees it come and opens it with a touch (relay/web)
                talks.mark(current.id, said, artifact={"id": a.id, "title": a.title, "version": a.version, "name": a.main})
            from .core import notices, notify

            told = notices.for_artifact(a)
            notify.send(profile, "artifact", told.title, told.text)
            print(f"{a.id} publicado como «{a.label}» ({len(a.files)} archivo{'s' if len(a.files) != 1 else ''}, una "
                  f"copia: lo que la persona lee no cambia aunque cambie el original).")
            print(f"Nómbralo así: «{a.label}». Si necesitas su respuesta: orq decision ask --question \"…\" "
                  f"--artefacto {a.id}")
            return 0
        if args.action == "lista":
            rows = artefactos.index(state, Mailbox(state / "mailbox").list())
            if args.buscar:
                rows = artefactos.search(rows, args.buscar)
            if not rows:
                print("  (ningún artefacto" + (f" con «{args.buscar}»" if args.buscar else "") + ")")
                return 0
            seen: set[str] = set()
            for row in rows[: args.limite]:
                origin = row["origin"]
                when = time.strftime("%d/%m %H:%M", time.localtime(row["at"])) if row["at"] else ""
                size = row["bytes"]
                amount = f"{size / 1024:.0f} kB" if size >= 1024 else f"{size} B"
                if origin["kind"] == "maestro":
                    if origin["id"] not in seen:
                        seen.add(origin["id"])
                        whom = "el Maestro" if origin.get("by") == caller.MAESTRO else "la persona"
                        print(f"  {origin['id']:<6} {row['title']} v{row['version']:02d}  · {whom}, {when}")
                    print(f"         {row['name']}  ({amount})")
                else:
                    print(f"  {origin['id']:<6} {row['title']}  · {row['name']} ({amount}, {when})")
            if len(rows) > args.limite:
                print(f"  … y {len(rows) - args.limite} más (--limite N para ver más, --buscar para acotar)")
            return 0
        if args.action == "ver":
            try:
                a = artefactos.find(state, args.which)
            except artefactos.ArtefactError:
                # a ticket's delivery, by its name (T-012-autor-r0.md) or its words
                rows = [r for r in artefactos.search(artefactos.index(state, Mailbox(state / "mailbox").list()), args.which)
                        if r["origin"]["kind"] == "ticket"]
                if not rows:
                    raise
                path = deliveries.folder(state) / rows[0]["name"]
                print(f"{rows[0]['origin']['id']} · {rows[0]['title']}\n  {path}")
                return _open_artefact(args, path)
            print(_artefact_line(a))
            if a.note:
                print(f"  nota: {a.note}")
            paths = artefactos.files_of(state, a)
            for path in paths:
                print(f"  {path}")
            older = [x for x in artefactos.published(state) if artefactos.fold(x.title) == artefactos.fold(a.title) and x.id != a.id]
            if older:
                print("  otras versiones: " + ", ".join(f"{x.label} ({x.id})" for x in sorted(older, key=lambda x: x.version)))
            return _open_artefact(args, paths[0]) if paths else 0
        if args.action == "quitar":
            a = artefactos.remove(state, args.id)
            print(f"{a.id} («{a.label}») quitado.")
            return 0
    except artefactos.ArtefactError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 2


def _open_artefact(args: argparse.Namespace, path: Path) -> int:
    """Open it as the interface opens a delivery: what is only looked at, with the system's viewer; anything
    else, selected in its folder. Only for the person: the Maestro is told where it is and that is all."""
    from .core import caller, deliveries

    if args.no_abrir or _caller(args) != caller.PERSON:
        return 0
    error = deliveries.open_with_system(path) if deliveries.opens_by_itself(path) else deliveries.reveal(path)
    if error:
        print(f"No se pudo abrir: {error}", file=sys.stderr)
    return 0


def cmd_sessions(args: argparse.Namespace) -> int:
    """The project's conversations with the Maestro: list them, read one, rename it."""
    from .core.conversations import ConversationStore, adopt_legacy
    from .core.mailbox import MailboxError
    from .core.maestro import describe

    profile = _profile(args)
    store = ConversationStore(profile.state_dir / "conversations")
    # A project last used with an older orq has its conversation in the old form: bring it over.
    adopt_legacy(store, profile.load_session(), profile.state_dir / "logs" / "events.jsonl")
    action = args.action or "list"
    try:
        if action == "list":
            talks = store.list()
            if not talks:
                print("  (ninguna conversación todavía: abre `orq` y escribe)")
                return 0
            current = store.current()
            for talk in talks:
                print(("* " if current and talk.id == current.id else "  ") + describe(talk))
            print("`orq --resume <id>` abre una; `orq --resume` las lista para elegir; `orq --new` empieza otra.")
            return 0
        if action == "show":
            talk = store.get(args.id)
            print(f"{talk.id} · {talk.shown_title()} · {talk.messages} mensajes")
            for index, stretch in enumerate(talk.stretches, start=1):
                when = time.strftime("%d-%m %H:%M", time.localtime(stretch.started))
                print(f"  tramo {index}: {when} {stretch.label()} ({stretch.origin}) sesión {stretch.session_id or '-'}")
            if talk.handoff:
                print(f"\nÚltimo resumen de relevo (de {talk.handoff_from}):\n{talk.handoff}")
            print()
            print(store.text(talk.id, chars=args.chars) or "(sin mensajes)")
            return 0
        if action == "rename":
            talk = store.get(args.id)
            talk.title = " ".join(args.title)
            store.save(talk)
            print(f"{talk.id}: {talk.title}")
            return 0
    except MailboxError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 2


def _ask(question: str, default: bool = True) -> bool:
    """A yes/no question on the terminal; without one (a script, another agent) the default stands."""
    if not sys.stdin or not sys.stdin.isatty():
        return default
    try:
        answer = input(f"{question} [{'S/n' if default else 's/N'}] ").strip().lower()
    except EOFError:
        return default
    if not answer:
        return default
    return answer[0] in ("s", "y")


def cmd_adopt(args: argparse.Namespace) -> int:
    """Find what the project already uses for its agents (Claude Code, Antigravity, Gemini CLI, Codex...),
    say what was found and, if the person agrees, make orq use it."""
    from .core import kit as K

    profile = _profile(args)
    found = K.scan(profile.root)
    print(f"Proyecto {profile.name} ({profile.root})")
    if found.empty:
        print("No encontré configuración de otras herramientas de agentes: orq trabaja con sus valores de siempre.")
        return 0
    print("\nLo que encontré:")
    for line in K.describe(found):
        print("  - " + line)
    options = K.offered(found)
    print("\nCómo lo usaría orq:")
    for line in K.plan(found, options):
        print("  - " + line)
    if args.dry_run:
        return 0
    if profile.kit.adopted and not args.yes:
        print(f"\nYa adoptado el {profile.kit.adopted_at}. Vuelve a ejecutar con --yes para renovar la elección.")
        return 0
    chosen = list(options)
    if not args.yes:
        if not _ask("\n¿Uso todos estos ajustes y preferencias del proyecto?"):
            if not _ask("¿Prefieres elegir por partes?", default=False):
                print("No adopto nada. orq sigue con sus valores de siempre (lo puedes hacer después con orq adopt).")
                return 0
            chosen = [c for c in options if _ask(f"  ¿Usar {K.CHOICE_LABELS[c]}?")]
    for c in args.skip or []:
        if c in chosen:
            chosen.remove(c)
    where, detail = K.adopt(profile, chosen)
    if where == "orq.toml":
        print("\nEste proyecto tiene su propio orq.toml, y orq no escribe en el proyecto. Añade esto a ese archivo:\n")
        print(detail)
        return 0
    print(f"\nAdoptado ({', '.join(K.CHOICE_LABELS[c] for c in chosen) or 'solo las instrucciones'}). Guardado en {detail}")
    return 0


def cmd_worktree(args: argparse.Namespace) -> int:
    """orq's worktrees: list them, or remove one without following its links into the real folders."""
    from .core import worktrees
    from .core.mailbox import Mailbox

    profile = _profile(args)
    base = worktrees.base_dir(profile)
    if args.action in (None, "list"):
        found = worktrees.folders(profile)
        if not found:
            print("No hay carpetas de trabajo de orq en este proyecto.")
        box = Mailbox(profile.state_dir / "mailbox")
        for path in found:
            owner = path.name.upper().removesuffix("-RESCATE")
            try:
                t = box.get(owner)
                what = f"{t.state_label()} · {t.title}"
                rescued = (t.explored or {}).get("rescued") or {}
                if path.name.upper() == owner and rescued.get("worktree"):
                    what += " · intento explorado, ya rescatado"
                elif path.name.upper() != owner:
                    what += " · rescate"
            except Exception:
                what = "sin ticket"
            print(f"  {path.name:<14} {what}  ({path})")
        return 0
    if args.action == "remove":
        if not args.id:
            raise SystemExit("falta el ticket: orq worktree remove T-001")
        wanted = args.id.upper()
        # a rescued ticket has two folders (its explored attempt and the rescue): T-001 removes both, and
        # T-001-rescate only the rescue
        names = [wanted] + ([] if wanted.endswith("-RESCATE") else [f"{wanted}-rescate"])
        targets = [b / name for b in worktrees.bases(profile) for name in names]
        targets = [t for t in targets if t.exists()]
        if not targets:
            raise SystemExit(f"no existe {base / wanted}")
        failed = False
        for target in targets:
            if worktrees.of_another(profile.root, target):
                print(f"{target} es de otro repositorio: no se toca", file=sys.stderr)
                failed = True
                continue
            try:
                for line in worktrees.remove(profile.root, target, profile.state_dir):
                    print("  " + line)
            except OSError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                failed = True
        if failed:
            return 1
        print("Hecho. La rama sigue en el repositorio; bórrala con git branch -D si ya no sirve.")
        return 0
    if args.action == "prune":
        from .core.mailbox import MailboxError
        from .core.scheduler import claimed_elsewhere

        target = args.into or profile.integrate.branch or worktrees.current_branch(profile.root)
        if not target:
            raise SystemExit("la carpeta del proyecto no está en ninguna rama: di contra cuál comparar con --into")
        box = Mailbox(profile.state_dir / "mailbox")
        busy = claimed_elsewhere(profile.state_dir)
        code, listed = worktrees._git(profile.root, "for-each-ref", "--format=%(refname:short)", "refs/heads/orq/")
        if code != 0:       # what it printed then is git's complaint, not the name of a branch
            raise SystemExit(f"no se pudieron listar las ramas de orq (git salió con código {code}): no se ha borrado "
                             f"nada. {listed}".rstrip())
        branches = [b for b in listed.splitlines() if b.strip() and not b.startswith("orq/integra-")]
        removed = kept = 0
        if not args.dry_run:
            for line in worktrees.retry_leftovers(profile.root, profile.state_dir):
                print("  " + line)

        def place(name: str, branch: str) -> Path:
            """Where that folder is: in either place, or where git has its branch checked out (``dir`` changed twice)."""
            found = [b / name for b in worktrees.bases(profile)
                     if (b / name).exists() and not worktrees.of_another(profile.root, b / name)]
            if found:
                return found[0]
            held = worktrees.folder_of_branch(profile.root, branch)
            return held if held is not None and held.name.upper() == name.upper() else base / name

        def size(folder: Path) -> str:
            if not (args.dry_run and folder.exists()):
                return ""
            return f" ({worktrees.size_text(worktrees.size_bytes(folder))})"

        def drop(folder: Path, branch: str = "") -> bool:
            try:
                worktrees.remove(profile.root, folder, profile.state_dir, branch=branch)
                return True
            except OSError as exc:
                print(f"  {folder.name}: {exc}")
                return False

        def delete(branch: str) -> str:
            """``git branch -D``; empty only when the branch is gone for sure, else what to say of it."""
            worktrees._git(profile.root, "branch", "-D", branch)
            exists = worktrees.branch_exists(profile.root, branch)
            if exists is False:
                return ""
            return (f"no se pudo borrar la rama {branch}" if exists
                    else f"no se pudo comprobar si la rama {branch} se borró")

        # what an integration that was cut left behind: its own folder and branch, never the ticket's
        from .core import integrate
        for branch in [b for b in listed.splitlines() if b.strip().startswith("orq/integra-")]:
            ticket_id = branch[len("orq/integra-"):].upper()
            try:
                working = box.get(ticket_id).state == M.MERGING and (ticket_id in busy or _interface_open(profile))
            except MailboxError:
                working = False
            if working:
                continue
            folder = place(f"{ticket_id}-integra", branch)
            if args.dry_run:
                print(f"  {ticket_id}: se borrarían los restos de una integración cortada ({branch}){size(folder)}")
                continue
            left = integrate.drop(profile.root, profile.state_dir, folder, branch)
            print(f"  {ticket_id}: " + (f"restos de una integración cortada: {left}" if left
                                        else f"borrados los restos de una integración cortada ({branch})"))
        for branch in branches:
            ticket_id = branch.split("/", 1)[1].upper()
            name = ticket_id
            rescue_branch = ticket_id.endswith("-RESCATE")
            if rescue_branch:
                ticket_id = ticket_id.removesuffix("-RESCATE")
                name = f"{ticket_id}-rescate"
            folder = place(name, branch)
            try:
                ticket = box.get(ticket_id)
            except MailboxError:
                ticket = None
            rescued = ((ticket.explored or {}).get("rescued") or {}) if ticket is not None else {}
            # the explored attempt of a rescued ticket: work that was turned down, never to be integrated. It goes
            # once the ticket is closed (its record stays in the ticket and in orq ranking)
            explored_attempt = (not rescue_branch and rescued.get("branch") == branch)
            if ticket is not None and (ticket.state in M.ACTIVE_STATES or ticket.id in busy or ticket.state == M.QUEUED):
                if not (explored_attempt and ticket.state not in M.ACTIVE_STATES and ticket.id not in busy):
                    print(f"  {ticket_id}: en marcha o en cola; se queda{size(folder)}")
                    kept += 1
                    continue
            if explored_attempt:
                if ticket.state not in M.TERMINAL_STATES:
                    print(f"  {ticket_id}: su intento explorado ({branch}) se borra cuando se cierre el ticket{size(folder)}")
                    kept += 1
                    continue
                if args.dry_run:
                    print(f"  {ticket_id}: intento explorado y rescatado; se borraría su carpeta y la rama "
                          f"{branch}{size(folder)}")
                    removed += 1
                    continue
                if folder.exists() and not drop(folder, branch):
                    kept += 1
                    continue
                left = delete(branch)
                if left:
                    print(f"  {ticket_id}: intento explorado: {left}")
                    kept += 1
                    continue
                print(f"  {ticket_id}: borrados el intento explorado y su rama {branch}")
                removed += 1
                continue
            if not worktrees.is_merged(profile.root, branch, target):
                # a closed ticket's folder goes after [worktrees] keep_days; its branch never does
                old = (ticket is not None and ticket.state in worktrees.CLOSED and folder.exists()
                       and worktrees.closed_long_enough(profile, ticket) and worktrees.is_clean(folder))
                then = ""
                if old and args.dry_run:
                    then = f" la rama, y se borraría solo su carpeta{size(folder)}"
                elif old:
                    then = "".join(f"\n    {line}" for line in worktrees.clean_closed(profile, box, ticket.id))
                print(f"  {ticket_id}: {branch} tiene trabajo que no está en {target}; se queda{then or size(folder)}")
                kept += 1
                continue
            if folder.exists() and not worktrees.is_clean(folder):
                print(f"  {ticket_id}: su carpeta tiene cambios sin confirmar; se queda{size(folder)}")
                kept += 1
                continue
            if args.dry_run:
                print(f"  {ticket_id}: ya está en {target}; se borraría su carpeta y la rama {branch}{size(folder)}")
                removed += 1
                continue
            if folder.exists() and not drop(folder, branch):
                kept += 1
                continue
            left = delete(branch)
            if ticket is not None:
                if ticket.state in (M.AWAITING_HUMAN, M.ESCALATED):
                    box.transition(ticket.id, M.DONE, f"su contenido ya está en {target}", by=_by(args))
                ticket = box.get(ticket.id)
                if ticket.worktree and Path(ticket.worktree).name.upper() == folder.name.upper():
                    ticket.worktree = None
                    box.save(ticket)
            if left:
                print(f"  {ticket_id}: ya está en {target}; {left}")
                kept += 1
                continue
            print(f"  {ticket_id}: ya está en {target}; borradas su carpeta y la rama {branch}")
            removed += 1
        verb = "se borrarían" if args.dry_run else "borradas"
        print(f"{removed} {verb}, {kept} se quedan." if branches else "No hay ramas de orq en este proyecto.")
        return 0
    return 1


def install_source() -> tuple[str | None, bool]:
    """Where this orq was installed from (a folder, or a git URL) and whether it runs that folder's code
    directly (an editable install), as the installer recorded it."""
    from importlib import metadata
    from urllib.parse import urlparse
    from urllib.request import url2pathname

    try:
        raw = metadata.distribution("orq").read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        raw = None
    if not raw:
        return None, False
    try:
        info = json.loads(raw)
    except ValueError:
        return None, False
    url = str(info.get("url") or "")
    editable = bool((info.get("dir_info") or {}).get("editable"))
    if url.startswith("file:"):
        return url2pathname(urlparse(url).path), editable
    vcs = info.get("vcs_info") or {}
    if vcs.get("vcs") == "git":
        source = "git+" + url + (f"@{vcs['requested_revision']}" if vcs.get("requested_revision") else "")
        if info.get("subdirectory"):
            source += f"#subdirectory={info['subdirectory']}"
        return source, editable
    return url or None, editable


def cmd_update(args: argparse.Namespace) -> int:
    """Bring this orq up to date with its source, also while another orq is working.

    `uv tool install --reinstall` rebuilds the whole environment and, on Windows, fails half way when an
    orq is running (its interpreter cannot be deleted), leaving the command without its package. This
    replaces only the package inside the environment orq already runs from."""
    import shutil
    import subprocess

    from .core import caller

    refused = caller.self_update_refusal(_caller(args))
    if refused:
        print(f"Error: {refused}", file=sys.stderr)
        return 2
    source, editable = install_source()
    source = args.source or source
    if editable and not args.source:
        print(f"Este orq ejecuta directamente el código de {source}: ya está al día.")
        return 0
    if not source:
        raise SystemExit("no sé de dónde se instaló orq: dilo con --from <carpeta del código o git+https://...>")
    if not args.source and Path(source).is_file():
        raise SystemExit(f"orq se instaló desde el archivo {source}: reinstalarlo no lo cambia. Indica el código nuevo "
                         "con --from <carpeta del código o git+https://...>")
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("hace falta `uv` en el PATH para actualizar")
    command = [uv, "pip", "install", "--python", sys.executable, "--reinstall-package", "orq", source]
    print("Actualizando orq desde " + source)
    done = subprocess.run(command)
    if done.returncode != 0:
        print("No se pudo actualizar; el orq instalado sigue como estaba.", file=sys.stderr)
        return done.returncode
    print("Hecho. Un orq que ya estuviera abierto sigue con el código anterior hasta que lo cierres y lo abras.")
    return 0


def cmd_notify(args: argparse.Namespace) -> int:
    """Say what [notify] would do, and try it."""
    from .core import notify

    profile = _profile(args)
    spec = profile.notify
    if not spec.active:
        print("Este proyecto no avisa a ningún sitio. Para recibir avisos fuera de la pantalla, en su perfil:\n\n"
              "[notify]\n"
              'url = "https://<tu servidor ntfy>/<tema>"   # un POST al estilo ntfy; o\n'
              'cmd = "<un comando tuyo>"                   # recibe ORQ_NOTIFY_TITLE y ORQ_NOTIFY_BODY; o\n'
              "desktop = true                              # un aviso de Windows en este ordenador\n"
              'events = ["awaiting", "escalated", "failed", "decision"]')
        return 1
    ways = [w for w, on in (("url " + spec.url, spec.url), ("cmd " + spec.cmd, spec.cmd), ("aviso de Windows", spec.desktop)) if on]
    print("Avisa por: " + "; ".join(ways))
    print("Cuándo: " + ", ".join(spec.events))
    errors = notify.deliver(spec, "test", f"orq · {profile.name}: prueba", args.text or "Si lees esto, los avisos de orq llegan.")
    for error in errors:
        print("  no llegó por " + error)
    print("Enviado." if not errors else "Revisa la configuración de [notify].")
    return 1 if errors else 0


def _lock_class(args: argparse.Namespace) -> int:
    """The class whoever runs `orq lock` waits with (core/locks.py). It goes by what orq told its process, never by
    what it says; ``--prioridad`` is the person's. ``ValueError`` for anyone else."""
    from .core import caller, locks

    who, role = _caller(args), os.environ.get("ORQ_ROLE", "")
    ticket = os.environ.get("ORQ_TICKET", "")
    if ticket and role == "integrador":
        clase = locks.CLOSING           # the closing agent of an integration, its gates and its closing steps
    elif role == "compuerta":
        clase = locks.GATE
    elif who == caller.PERSON:
        return locks.CLASS_NAMES.index(args.prioridad) if args.prioridad else locks.CLOSING
    elif ticket or who == "agente:carpeta de un ticket":
        clase = locks.AGENT
    else:
        clase = locks.OTHER
    if args.prioridad:
        raise ValueError("--prioridad es de la persona: orq deduce la clase de quien lo pide")
    return clase


def _lock_project(args: argparse.Namespace) -> str:
    """The project whoever runs `orq lock` asks for: with its ``--by``, who it is (``locks.same_holder``). The one orq
    told an agent of a ticket, a Maestro's own (which is not that of its ``-C``), or that of the folder; a linked git
    worktree is of the project it was made from, whose name its folder does not say."""
    if os.environ.get("ORQ_TICKET") and os.environ.get("ORQ_LOCK_PROJECT"):
        return os.environ["ORQ_LOCK_PROJECT"]
    own = os.environ.get("ORQ_PROJECT")
    profile = load_profile(Path(own)) if own else _profile(args)
    _, checkout = (repository(profile.root) if profile.source == "por defecto" else None) or (None, None)
    return load_profile(checkout).name if checkout else profile.name


def _lock_asked(args: argparse.Namespace, names: list[str]) -> tuple[str, list[str]]:
    """For whom `orq lock` asks (``_lock_project``) and the locks ``names`` are there (core/locks.py, keys): ``main``
    is that of the project of ``-C``, of the one orq launched this process for, or of the folder. In a folder that is
    of no project it is that of every project, and nothing says whose. So it is for what a session of before launched
    (without ``ORQ_LOCK_OWN``): ``main`` is the only one it knows, and what it gives back when the turn ends."""
    from .core import locks

    project = _lock_project(args)
    if os.environ.get("ORQ_TICKET") and os.environ.get("ORQ_LOCK_PROJECT"):
        return project, locks.scoped(names, locks.load_keys(os.environ.get("ORQ_LOCK_OWN", "")))
    profile = _profile(args)
    launched = os.environ.get("ORQ_PROJECT")
    if (profile.source != "por defecto" or (profile.root / ".git").exists()
            or (launched and load_profile(Path(launched)).root == profile.root)):
        return project, profile.lock_keys(names)
    keys = locks.scoped(names, [])
    return "" if set(keys) & set(profile.own_locks()) else project, keys


def _lock_force(args: argparse.Namespace) -> str:
    """Whether whoever runs `orq lock reserve --force` may take a lock from who has it: "" for the person, of any
    project; the project it is limited to for the Maestro with full power on, which leaves it on its trail.
    ``PermissionError`` for anyone else."""
    from .core import caller, pleno

    who = _caller(args)
    if who == caller.PERSON:
        return ""
    if who != caller.MAESTRO:
        raise PermissionError("--force es de la persona: un agente de un ticket espera su turno con --wait")
    grant = _pleno_for(args, who)
    if grant is None:
        raise PermissionError("--force es de la persona: el Maestro solo lo usa con el poder pleno activo, y nunca con el "
                              "cerrojo de otro proyecto. Espera el turno con --wait, o dile a la persona quién lo tiene")
    try:
        pleno.record(_profile(args).state_dir, grant, "orden", f"orq lock reserve --force --name {args.name}"[:300],
                     motivo=args.purpose or "")
    except pleno.TrailError as exc:
        raise PermissionError(str(exc)) from exc
    return _lock_project(args)


#: how long an agent of a ticket has a lock it reserved without saying how long: its turn gives it back before, unless
#: the orq that runs it is gone too
AGENT_LOCK_MIN = 60.0


def _lock_minutes(args: argparse.Namespace) -> float | None:
    """``--minutes``, or ``AGENT_LOCK_MIN`` when an agent of a ticket reserves without it. Not a gate, whose process
    also carries a ticket: like the person and the Maestro, it has it until it gives it back."""
    from .core import caller

    if args.minutes or _caller(args) in (caller.PERSON, caller.MAESTRO):
        return args.minutes
    gate = not os.environ.get("ORQ_AGENT") and os.environ.get("ORQ_ROLE") in ("compuerta", "integrador")
    return None if gate else AGENT_LOCK_MIN


def _lock_run(args: argparse.Namespace) -> int:
    """``orq lock run --name unity -- <command>``: its turn in the queue, the locks, the command as it is, and the locks
    back whatever happens. Ends with the code of the command, with 2 if it did not get them in time, or with 126 if an
    agent may not run that command (``lanzamiento.refused``)."""
    from .core import caller, lanzamiento, locks

    order = getattr(args, "order", None)
    names = args.name or []
    if not any(n.strip() for n in names) or not order:
        print("Uso: orq lock run --name <cerrojo> [--for <para qué>] -- <orden y sus argumentos>", file=sys.stderr)
        return 2
    who = _caller(args)
    if args.force or args.renew or args.json:
        raise ValueError("orq lock run no lleva --force, --renew ni --json")
    clase = _lock_class(args)
    # the person's terminal has no rules; anybody else runs only what a rule allows or what was approved
    judged = who != caller.PERSON or bool(os.environ.get(lanzamiento.RULES_ENV))
    why = lanzamiento.refused(order) if judged else None
    if why:
        print(f"No se ejecuta {order[0]}: {why}.", file=sys.stderr)
        return lanzamiento.REFUSED
    program = lanzamiento.find(order[0])
    if program is None:
        print(f"No encuentro el programa {order[0]}: orq lock run ejecuta programas, no órdenes propias de una consola "
              f"(para una, pasa la consola entera).", file=sys.stderr)
        return 127
    why = lanzamiento.script_refused(program, order) if judged else None
    if why:
        print(f"No se ejecuta {order[0]}: {why}.", file=sys.stderr)
        return lanzamiento.REFUSED
    (project, names), ticket = _lock_asked(args, names), os.environ.get("ORQ_TICKET", "")
    by, pid = args.by or "", os.getpid()
    if ticket:                          # it ends in the ticket, as what the scheduler takes for it (core/salud.py)
        holder = f"orq {project} {by + ' ' if by else ''}lanzamiento {pid} {ticket}"
    else:
        by = by or ("persona" if who == caller.PERSON else who)
        holder = f"{by} lanzamiento {pid}"
    purpose = args.purpose or Path(order[0]).name
    waits = 90 if args.timeout_min is None else args.timeout_min
    deadline, told, broken = time.monotonic() + waits * 60, None, 0.0
    taken: list[str] = []
    try:
        while True:
            # looked at each time: its ticket may have taken it, or given it back, meanwhile
            within = locks.inside(project, ticket, lanzamiento.outer_runs(), by)
            need = [n for n in names if not locks.covered(n, within)]
            shown = ", ".join(map(locks.label, need))
            if not need:
                break
            if lanzamiento.outer_runs():
                # it would wait with the outer one's locks taken, and two that nest them the other way round, for ever
                print(f"No se ejecuta {order[0]}: este orq lock run va dentro de otro que no tomó {shown}. Nombra "
                      f"todos los cerrojos en el de fuera: orq lock run --name <uno> --name <otro> -- <orden>.", file=sys.stderr)
                return 2
            turn = locks.ask(need, holder, purpose, pid=pid, minutes=args.minutes, project=project, ticket=ticket,
                             agent=os.environ.get("ORQ_AGENT", "") if ticket else "", clase=clase, run=True, within=within)
            if turn.ok:
                taken = turn.taken
                break
            if (turn.why, turn.place) != told:
                told = (turn.why, turn.place)
                print(f"orq lock run: {turn.place}.º en la cola; espera: {turn.why}." if turn.place else
                      f"orq lock run: {turn.why}.", file=sys.stderr, flush=True)
            # a file it may not write (an agent's sandbox) will not get better by waiting an hour
            broken = 0.0 if turn.place else (broken or time.monotonic())
            if time.monotonic() >= deadline or (broken and time.monotonic() - broken > 30):
                print(f"No se ejecutó {order[0]}: no consiguió {shown} a tiempo.", file=sys.stderr)
                return 2
            time.sleep(min(2.0, max(0.05, deadline - time.monotonic())))
        return lanzamiento.execute(program, order)
    finally:
        if told is not None:
            try:
                locks.withdraw(holder, pid)
            except OSError:
                pass                    # its entry goes away with this process, and so does a lock it could not return
        locks.release_all(taken, holder)


def cmd_lock(args: argparse.Namespace) -> int:
    """`orq lock`. Locks that could not be read or changed are said, with 1: never shown as free."""
    if args.action == "run":
        return _lock_run(args)
    if getattr(args, "order", None) is not None:
        raise ValueError("solo orq lock run lleva una orden detrás de --")
    args.name = args.name[-1] if args.name else None
    try:
        return _lock(args)
    except OSError as exc:
        print(f"No se pudo mirar o cambiar los cerrojos: {exc}. Repítelo.", file=sys.stderr)
        return 1


def _lock(args: argparse.Namespace) -> int:
    """Named locks shared with other sessions and people: unity, adb, phone, main... (core/locks.py). ``reserve`` ends
    with 0 when it has it, 2 when its wait ran out and 1 when it was refused."""
    from .core import locks

    profile = _profile(args)
    action = args.action or "status"
    if action == "status":
        if args.json:
            print(json.dumps(locks.snapshot(profile.lock_keys(profile.locks)), ensure_ascii=False, indent=2))
            return 0
        lines = locks.status(profile.lock_keys(profile.locks), profile.own_lock_keys())
        print("Cerrojos:" if lines else "No hay cerrojos tomados ni pedidos.")
        for line in lines:
            print("  " + line)
        return 0
    if not (args.name or "").strip():
        raise SystemExit("falta --name (unity, adb, phone...)")
    project, [name] = _lock_asked(args, [args.name])
    if action == "reserve":
        if not args.by:
            raise SystemExit("falta --by: quién lo toma")
        if args.renew:
            if not args.minutes:
                raise SystemExit("falta --minutes: cuánto se alarga desde ahora")
            ok, how = locks.renew(name, args.by, args.minutes, project)
            print(("Hecho: " + how) if ok else f"No se pudo: {how}.", file=sys.stdout if ok else sys.stderr)
            return 0 if ok else 1
        try:
            clase = _lock_class(args)
            within = _lock_force(args) if args.force else ""
        except (ValueError, PermissionError) as exc:
            print(f"No se pudo: {exc}.", file=sys.stderr)
            return 1
        ticket = os.environ.get("ORQ_TICKET", "")
        whose = {"ticket": ticket, "clase": clase, "project": project,
                 "agent": os.environ.get("ORQ_AGENT", "") if ticket else ""}
        minutes = _lock_minutes(args)
        if not args.wait:
            ok, how = locks.reserve(name, args.by, args.purpose or "", minutes, force=args.force,
                                    within=within, **whose)
            print(("Hecho: " + how) if ok else f"No se pudo: {how}. Usa --wait para pedirlo y esperar.",
                  file=sys.stdout if ok else sys.stderr)
            return 0 if ok else 1
        deadline = time.time() + (args.timeout_min or 90) * 60
        told = None
        try:
            while True:
                turn = locks.ask([name], args.by, args.purpose or "", pid=os.getpid(), hold_pid=None,
                                 minutes=minutes, **whose)
                if turn.ok:
                    print("Hecho: " + locks.taken_text(name))
                    return 0
                if turn.refused:
                    print(f"No se pudo: {turn.why}.", file=sys.stderr)
                    return 1
                if (turn.why, turn.place) != told:
                    told = (turn.why, turn.place)
                    print(f"Pedido, {turn.place}.º en la cola; espera: {turn.why}.", flush=True)
                if time.time() > deadline:
                    print("Tiempo de espera agotado; la petición se retira.", file=sys.stderr)
                    return 2
                time.sleep(3)
        finally:
            try:
                locks.withdraw(args.by, os.getpid())
            except OSError:
                pass                    # its entry goes away with this process
    if action == "release":
        from .core import caller

        # without --by it gives back anyone's: any project's only for the person
        project = project if args.by or _caller(args) != caller.PERSON else ""
        done = locks.release(name, args.by, project)
        hold = None if done else locks.holder_of(name)
        if hold is not None and hold.project != project and hold.holder == (args.by or hold.holder):
            print(f"No se devuelve: el cerrojo {args.name} es de {hold.holder} del proyecto {hold.project}"
                  + (f", no de {project}" if project else "")
                  + ". Si es el tuyo, repítelo desde su carpeta (o con -C).", file=sys.stderr)
            return 1
        print("Cerrojo devuelto." if done else f"Nadie tenía el cerrojo {locks.label(name)}"
              + (f" del proyecto {locks.project_name(name)}" if locks.scope(name) else "")
              + (f" a nombre de {args.by}" if args.by else "") + ".")
        return 0
    return 1


def cmd_memory(args: argparse.Namespace) -> int:
    """What orq remembers about the project between conversations."""
    from .core import memory

    profile = _profile(args)
    action = args.action or "show"
    if action == "path":
        print(profile.memory_path())
        return 0
    if action == "add":
        number, new = memory.add(profile, " ".join(args.text))
        print(f"Hecho {number} {'guardado' if new else 'ya estaba'} en la memoria de {profile.name}.")
        return 0
    if action in ("rm", "remove"):
        gone = memory.remove(profile, args.number)
        print(f"Quitado: {gone}")
        return 0
    facts = memory.entries(profile)
    if not facts:
        print(f"  (la memoria de {profile.name} está vacía; se llena con `orq memory add \"...\"` o con /init en la interfaz)")
    for index, fact in enumerate(facts, start=1):
        print(f"  {index:>2}. {fact}")
    print(f"Archivo: {profile.memory_path()}")
    return 0


def cmd_gpu(args: argparse.Namespace) -> int:
    """Who uses the graphics card, and taking it or giving it back (also for sessions outside orq)."""
    from .core import gpu

    profile = _profile(args)
    gpu.watch(profile.gpu.watch)
    action = args.action or "status"
    if action == "status":
        current = gpu.state()
        print("Tarjeta gráfica:")
        for line in current.lines():
            print("  " + line)
        free, why = gpu.can_use(getattr(args, "by", None) or f"{gpu.ORQ} {profile.name}", int(profile.gpu.need_gb * 1024), current)
        print("Un modelo local podría arrancar ahora." if free else f"Un modelo local esperaría: {why}.")
        return 0
    if action == "reserve":
        if args.wait:
            # Ask for it: whoever holds it (ComfyUI, a local model) finishes its current piece and lets go.
            gpu.request(args.by, args.purpose or "")
            deadline = time.time() + (args.timeout_min or 90) * 60
            told = ""
            try:
                while True:
                    current = gpu.read_lease()
                    if current is None or current.holder == args.by:
                        break
                    if current.describe() != told:
                        told = current.describe()
                        print(f"Pedida; espera a que la suelte {told}.", flush=True)
                    if time.time() > deadline:
                        print("Tiempo de espera agotado; la petición se retira.", file=sys.stderr)
                        return 2
                    time.sleep(3)
                    gpu.clear_cache()
                ok, how = gpu.reserve(args.by, args.purpose or "", args.minutes, unity_agreed=args.unity_agreed)
            finally:
                gpu.withdraw(args.by)
        else:
            ok, how = gpu.reserve(args.by, args.purpose or "", args.minutes, unity_agreed=args.unity_agreed, force=args.force)
        print(("Tarjeta " + how) if ok else f"No se pudo: {how}. Usa --wait para pedirla y esperar, o --force.",
              file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if action == "release":
        done = gpu.release(args.by)
        print("Reserva devuelta." if done else "No había ninguna reserva" + (f" de {args.by}" if args.by else "") + ".")
        if args.unload:
            freed = gpu.unload_local_models()
            print("Descargados de la tarjeta: " + (", ".join(freed) if freed else "nada"))
        return 0
    if action == "wait":
        deadline = time.time() + args.timeout_min * 60 if args.timeout_min else None
        holder = args.by or f"{gpu.ORQ} {profile.name}"
        need = int(profile.gpu.need_gb * 1024) if args.memory else 0
        told = ""
        while True:
            gpu.clear_cache()
            free, why = gpu.can_use(holder, need)
            if free:
                print("Tarjeta libre.")
                return 0
            if why != told:
                print(f"Esperando: {why}", flush=True)
                told = why
            if deadline and time.time() > deadline:
                print("Tiempo de espera agotado.", file=sys.stderr)
                return 2
            time.sleep(5)
    return 2


def cmd_comfy(args: argparse.Namespace) -> int:
    """Start or stop the local ComfyUI server, respecting the graphics card."""
    from .core import comfy

    profile = _profile(args)
    info = comfy.ComfyInfo(Path(profile.comfy.path), profile.comfy.port)
    action = args.action or "status"
    if action == "start":
        ok, how = comfy.start(info, unity_agreed=args.unity_agreed)
        print(how, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if action == "stop":
        print(comfy.stop(info))
        return 0
    stats = comfy.answering(info)
    if not stats:
        print(f"ComfyUI no responde en {info.url}. `orq comfy start` lo arranca cuando la tarjeta esté libre.")
        return 1
    system = stats.get("system", {})
    print(f"ComfyUI {system.get('comfyui_version', '?')} en {info.url}, Python {str(system.get('python_version', '?')).split()[0]}")
    for device in stats.get("devices", []):
        print(f"  {device.get('name')}: {device.get('vram_free', 0) / 2**30:.1f} de {device.get('vram_total', 0) / 2**30:.1f} GB libres")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    profile = _profile(args)
    target = profile.root / "orq.toml"
    if target.exists() and not args.force:
        print(f"Ya existe {target}. Usa --force para sobrescribirlo.")
        return 1
    target.write_text(PROFILE_TEMPLATE.format(name=profile.name), encoding="utf-8")
    print(f"Perfil creado en {target}")
    return 0


def cmd_projects(args: argparse.Namespace) -> int:
    projects = known_projects()
    if not projects:
        print("No hay proyectos en el registro. orq funciona en cualquier carpeta sin registrarla;")
        print(f"para guardar un perfil fuera de un repositorio, crea un .toml en {paths.registry_dir()}")
    for name, root, source in projects:
        print(f"  {name:<24} {root}   ({source})")
    return 0


# -- parser --------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    # SUPPRESS: a subcommand must not reset to None a -C given before it (`orq -C X status`)
    common.add_argument("-C", "--project", default=argparse.SUPPRESS,
                        help="carpeta del proyecto (por defecto, la actual)")

    p = argparse.ArgumentParser(prog="orq", parents=[common],
                                description="Orquestador de agentes de varios laboratorios de IA.")
    p.add_argument("--version", action="version", version=f"orq {__version__}")
    p.add_argument("--maestro", help="motor:modelo[@esfuerzo] del Maestro, o 'none' para trabajar sin él")
    p.add_argument("--new", action="store_true", help="empieza una conversación nueva con el Maestro")
    p.add_argument("-r", "--resume", nargs="?", const="", metavar="ID",
                   help="abre una conversación anterior; sin id, las lista para elegir")
    p.add_argument("-c", "--continue", dest="keep", action="store_true",
                   help="sigue la última conversación (es lo que orq hace por defecto)")
    p.add_argument("--rc", action="store_true",
                   help="conecta esta sesión a tu relé para manejarla también desde el teléfono (ver orq rc)")
    sub = p.add_subparsers(dest="command")

    d = sub.add_parser("doctor", parents=[common], help="comprueba motores, rutas y cuotas")
    d.add_argument("--historial", action="store_true",
                   help="revisa los registros de todos los proyectos: permisos denegados, rondas sin avance, bucles...")
    d.add_argument("--json", action="store_true", help="con --historial: todo en JSON")
    d.add_argument("--vivo", action="store_true",
                   help="lo que se ve desde fuera de la sesión: cerrojos ociosos o tomados de más, integraciones atascadas")
    d.add_argument("--costes", action="store_true",
                   help="recalcula el coste de las ejecuciones de Claude guardadas como total de su sesión")
    d.add_argument("--aplicar", action="store_true", help="con --costes: guarda el recálculo (con copia de lo que había)")
    d.add_argument("--ticket", metavar="MOTOR:MODELO@ESFUERZO",
                   help="con --historial: guarda el informe y crea un ticket que audita el arnés de orq con él")
    d.set_defaults(func=cmd_doctor)
    m = sub.add_parser("models", parents=[common], help="modelos disponibles por motor")
    m.add_argument("--refresh", action="store_true", help="vuelve a consultar a agy")
    m.set_defaults(func=cmd_models)
    au = sub.add_parser("agy-update", parents=[common],
                        help="actualiza agy (orq le apaga su actualización automática: abría una ventana)")
    au.set_defaults(func=cmd_agy_update)
    q = sub.add_parser("quota", parents=[common], help="cuotas de cada cuenta, y si lo que corten se reanuda solo")
    q.add_argument("--resume", choices=["on", "off"], help="enciende o apaga la reanudación automática en este proyecto")
    q.set_defaults(func=cmd_quota)

    pl = sub.add_parser("piloto", parents=[common],
                        help="piloto automático: los agentes deciden solos lo rutinario (on/off; sin nada, el estado)")
    pl.add_argument("state", nargs="?", choices=["on", "off", "pleno"],
                    help="pleno: el Maestro puede todo lo que puedes tú con orq, por un tiempo (máximo 24 horas)")
    pl.add_argument("pleno_action", nargs="?", choices=["off", "resumen"],
                    help="con pleno: off lo apaga; resumen enseña lo que se hizo con él")
    pl.add_argument("--horas", type=float, help="con pleno: cuánto dura desde ahora (por defecto 8, como mucho 24)")
    pl.add_argument("--objetivo", help="con pleno: qué debe cumplir el Maestro")
    pl.add_argument("--motivo", default="", help="con pleno off: por qué se apaga")
    pl.add_argument("--id", help="con pleno resumen: un poder pleno anterior (P-...)")
    pl.set_defaults(func=cmd_piloto)

    a = sub.add_parser("ask", parents=[common], help="lanza un agente con un mensaje y muestra lo que hace")
    a.add_argument("prompt", nargs="*")
    a.add_argument("--agent", required=True, help="motor:modelo[@esfuerzo]")
    a.add_argument("--write", action="store_true", help="permite editar archivos (por defecto, solo lectura)")
    a.add_argument("--cwd", help="carpeta donde trabaja")
    a.add_argument("--schema", help="archivo con un JSON Schema para la respuesta")
    a.add_argument("--max-turns", type=int)
    a.add_argument("--max-budget", type=float)
    a.add_argument("--timeout", type=float, default=3600, help="segundos como máximo (3600 por defecto)")
    a.add_argument("-v", "--verbose", action="store_true")
    a.set_defaults(func=cmd_ask)

    y = sub.add_parser("say", parents=[common], help="un mensaje al Maestro sin abrir la interfaz")
    y.add_argument("message", nargs="+", help="el mensaje, o - para leerlo de la entrada estándar")
    y.add_argument("--maestro", help="motor:modelo[@esfuerzo]; por defecto, el último usado en el proyecto")
    y.add_argument("--new", action="store_true", help="empieza una conversación nueva")
    y.add_argument("-r", "--resume", metavar="ID", help="sigue esa conversación en vez de la última")
    y.add_argument("-v", "--verbose", action="store_true")
    y.add_argument("--to", metavar="SESIÓN",
                   help="al Maestro de otra sesión abierta (su nombre, o home): va a su buzón y lo lee en segundos")
    y.set_defaults(func=cmd_say)

    r = sub.add_parser("run", parents=[common], help="ejecuta uno o varios tickets en primer plano, sin la interfaz")
    r.add_argument("ids", nargs="+")
    r.add_argument("-v", "--verbose", action="store_true")
    r.set_defaults(func=cmd_run)

    wk = sub.add_parser("work", parents=[common], help="trabaja la cola sin interfaz (para dejarlo toda la noche)")
    wk.add_argument("--until-empty", action="store_true", help="termina cuando no queda nada en cola ni en marcha")
    wk.add_argument("--hours", type=float, help="deja de lanzar trabajo tras estas horas")
    wk.add_argument("--while-pid", type=int, default=0,
                    help="trabaja mientras viva ese proceso; después no empieza nada, acaba lo que tenga en marcha y sale")
    wk.add_argument("-v", "--verbose", action="store_true")
    wk.set_defaults(func=cmd_work)

    rm = sub.add_parser("remote", parents=[common],
                        help="el Maestro desde el celular: una sesión de Claude Code con control remoto y quien ejecute los tickets")
    rm.add_argument("--maestro", help="motor:modelo[@esfuerzo] (por defecto, el del proyecto o claude:fable@high); "
                                      "con un modelo que no es de Claude, una sesión mínima de Claude hace de relé")
    rm.add_argument("--name", help="nombre de la sesión en la app (por defecto, «orq · <proyecto>»)")
    rm.add_argument("--no-worker", action="store_true", help="no arranca `orq work`: los tickets esperan")
    rm.add_argument("--print", action="store_true", help="solo enseña el comando que lanzaría")
    rm.set_defaults(func=cmd_remote)

    rc = sub.add_parser("rc", parents=[common],
                        help="orq desde el teléfono: la sesión sin interfaz, conectada a tu relé (orq rc pair empareja un teléfono)")
    rc.add_argument("action", nargs="?", choices=["start", "home", "pair", "devices", "revoke", "status", "stop", "app", "wake"],
                    help="start (por defecto): abre la sesión · home: la sesión Inicio, desde la que el teléfono abre proyectos · pair: código QR para un teléfono · devices · revoke · "
                         "status: el relé y las sesiones abiertas · stop: cierra una sesión sin ventana · wake on|off|status: encender el PC desde el teléfono")
    rc.add_argument("who", nargs="?", help="revoke: identificador o nombre del teléfono; app: ruta del APK; wake: on, off o status; "
                                           "stop: home, all o el nombre de una sesión (por defecto, la del proyecto)")
    rc.add_argument("-b", "--background", action="store_true",
                    help="start/home: abre la sesión sin ventana; escribe en su registro y se cierra con orq rc stop")
    rc.add_argument("--mac", help="wake on: la MAC de la tarjeta que despierta (por defecto, la de la ruta por defecto)")
    rc.add_argument("--to", help="wake on: la dirección de broadcast de la red de casa (por defecto, la de esa tarjeta)")
    rc.add_argument("--no-autostart", action="store_true", help="wake on: no abrir la sesión Inicio sola al iniciar Windows")
    rc.add_argument("--maestro", help="motor:modelo[@esfuerzo]; por defecto, el último usado en el proyecto")
    rc.add_argument("--new", action="store_true", help="empieza una conversación nueva")
    rc.add_argument("-r", "--resume", metavar="ID", help="sigue esa conversación en vez de la última")
    rc.add_argument("--name", help="pair: cómo llamar al teléfono")
    rc.add_argument("-v", "--verbose", action="store_true")
    rc.set_defaults(func=cmd_rc)

    s = sub.add_parser("status", parents=[common], help="agentes, tickets, decisiones y cuotas")
    s.add_argument("--all", action="store_true", help="incluye tickets cerrados")
    s.set_defaults(func=cmd_status)

    t = sub.add_parser("ticket", parents=[common], help="crea y consulta tickets")
    tsub = t.add_subparsers(dest="action", required=True)
    tn = tsub.add_parser("new", parents=[common])
    tn.add_argument("--kind", required=True, choices=["research", "audit_only", "spec_review", "implement", "spike", "asset",
                                                      "validator"])
    tn.add_argument("--for", dest="validates", metavar="T-NNN",
                    help="con --kind validator: el ticket implement cuyas pruebas escribe contra la especificación")
    tn.add_argument("--readonly-ok", action="store_true",
                    help="crea el research aunque su texto parezca pedir archivos, capturas o ejecutar algo")
    tn.add_argument("--title", required=True)
    tn.add_argument("--agent", help="quien ejecuta: motor:modelo[@esfuerzo] (un asset no lo lleva: lo genera ComfyUI)")
    tn.add_argument("--as", dest="as_role", help="un rol del proyecto (.claude/agents...): Claude lo ejecuta como su "
                                                  "subagente; otros motores reciben su definición. Sin --agent usa el modelo del rol")
    tn.add_argument("--lock", action="append", help="cerrojo que el ticket toma mientras trabaja (unity, adb, phone, main...); repetible")
    tn.add_argument("--asset-type", choices=["concept", "texture", "trim", "decal", "prop"], help="asset: qué se genera")
    tn.add_argument("--name", help="asset: nombre base según la nomenclatura del proyecto (SM_..., T_...)")
    tn.add_argument("--prompt", help="asset: descripción del recurso (si no, se usa --brief)")
    tn.add_argument("--negative", help="asset (texture): lo que no debe aparecer")
    tn.add_argument("--image", help="asset (prop): imagen de partida, o ticket:T-001 para el concepto que eligió su revisor")
    tn.add_argument("--variants", type=int, help="asset: cuántas variantes (3 por defecto; prop, 1)")
    tn.add_argument("--size", type=int, help="asset: tamaño de textura en píxeles (1024 por defecto)")
    tn.add_argument("--faces", type=int, help="asset (prop): triángulos como máximo (4000 por defecto)")
    tn.add_argument("--height", type=float, help="asset (prop): alto en metros")
    tn.add_argument("--grade", choices=["frio", "apagado"], help="asset: corrección de color")
    tn.add_argument("--metal", action="store_true", help="asset (prop): conservar el metálico que estima el modelo 3D")
    tn.add_argument("--seed", type=int, help="asset: semilla")
    tn.add_argument("--luminance", type=float,
                    help="asset: albedo lineal medio del color (no la luminancia en pantalla). Textura y franja: se "
                         "ajusta a este valor (un muro detrás de los personajes, ~0.30). Prop: mínimo, solo aclara (~0.16)")
    tn.add_argument("--floor", type=float, help="asset: albedo lineal mínimo (juntas y grietas de una textura, 0.06; lo más oscuro de un prop, 0.05)")
    tn.add_argument("--upscale", action="store_true", help="asset (texture, trim): entrega también al doble de tamaño")
    tn.add_argument("--segmenter", choices=["pec", "adaptive"], help="asset (prop): corte de UV; adaptive da menos islas")
    tn.add_argument("--keep-highlights", action="store_true", help="asset (prop): no recortar los brillos del color")
    tn.add_argument("--layout", choices=["ashlar", "ashlar-alt", "slab", "plinth", "plaster"],
                    help="asset (texture): aparejo por regla (hiladas, juntas claras) con la superficie de piedra que pinta SDXL")
    tn.add_argument("--vertical", action="store_true", help="asset (decal): mancha que cae en vertical (churretes)")
    tn.add_argument("--no-rebake", action="store_true",
                    help="asset (prop): deja la malla y las UV tal como salen del generador (sin rehornear en Blender)")
    tn.add_argument("--retries", type=int, help="asset: cuántas veces regenerar con otra semilla si el revisor lo rechaza (1)")
    tn.add_argument("--review", action="append",
                    help="revisor de otro laboratorio; repetible. Un implement o spike sin --review lleva uno por "
                         "defecto: el primer escalón de otro laboratorio instalado ([evaluacion] escalones)")
    tn.add_argument("--sin-revision", action="store_true",
                    help="implement o spike sin revisor (queda escrito en el ticket y se ve como «sin revisión»)")
    tn.add_argument("--difficulty", choices=["S", "M", "L"], type=str.upper,
                    help="lo difícil que crees que es, antes de que nadie trabaje: S, M o L. orq lo guarda aparte de lo "
                         "que mide y compara las dos cosas (orq ranking)")
    tn.add_argument("--no-explorar", action="store_true",
                    help="este ticket lo hace el agente que dices aunque le toque exploración (orq ranking); queda contado")
    tn.add_argument("--fixes", action="append", metavar="T-NNN",
                    help="ticket cerrado cuyo trabajo entregado corrige este; repetible")
    tn.add_argument("--despues-de", action="append", metavar="T-NNN",
                    help="queda en cola sin prepararse ni arrancar hasta que ese esté resuelto: un implement o spike, "
                         "integrado; los demás, cerrado como hecho. Repetible")
    tn.add_argument("--brief")
    tn.add_argument("--brief-file")
    tn.add_argument("--role")
    tn.add_argument("--target", help="commit, rango o ruta a revisar")
    tn.add_argument("--base", help="commit de partida o de comparación")
    tn.add_argument("--reviewed-model", help="modelo que escribió lo que se revisa")
    tn.add_argument("--mismo-laboratorio", dest="same_lab", action="store_true",
                    help="audit_only o spec_review: el auditor puede ser del laboratorio del autor (cuando no queda "
                         "otro). Queda marcada siempre como NO independiente: no cuenta como aprobación ni puntúa")
    tn.add_argument("--criteria", action="append")
    tn.add_argument("--context", action="append")
    tn.add_argument("--gate", action="append")
    tn.add_argument("--skip-gate", action="append",
                    help="no pasa esta compuerta por defecto (un validador que aún no compila a propósito)")
    tn.add_argument("--allow", action="append", help="glob de archivos que se pueden modificar")
    tn.add_argument("--forbid", action="append", help="glob de archivos que no se pueden tocar")
    tn.add_argument("--branch")
    tn.add_argument("--max-rounds", type=int, default=2)
    tn.add_argument("--max-turns", type=int)
    tn.add_argument("--max-budget", type=float, help="tope de UNA ejecución de Claude, en dólares")
    tn.add_argument("--budget", type=float, help="lo que puede gastar el ticket entero, en dólares, antes de pararse")
    tn.add_argument("--budget-tokens", type=int, help="lo mismo en tokens (para los motores que no dan coste, como agy)")
    tn.add_argument("--timeout-min", type=float,
                    help="minutos que puede durar cada turno de su autor y de sus revisores (sin esto, [limits] "
                         "turn_timeout_min del perfil: 120)")
    tn.add_argument("--id")
    tn.add_argument("--prefix", default="T")
    tn.add_argument("--draft", action="store_true", help="no lo pone en cola todavía")
    tn.add_argument("--by", default="maestro")
    tds = tsub.add_parser("despues", parents=[common],
                          help="ve, añade o quita lo que espera un ticket que aún no empezó (la persona o el Maestro)")
    tds.add_argument("id")
    tds.add_argument("--de", action="append", metavar="T-NNN", help="espera también a este (repetible)")
    tds.add_argument("--quitar", action="append", metavar="T-NNN", help="deja de esperar a este (repetible)")
    tl = tsub.add_parser("list", parents=[common])
    tl.add_argument("--all", action="store_true")
    ts = tsub.add_parser("show", parents=[common])
    ts.add_argument("id")
    ts.add_argument("--json", action="store_true")
    for name in ("cancel", "requeue"):
        tx = tsub.add_parser(name, parents=[common])
        tx.add_argument("id")
        if name == "requeue":
            tx.add_argument("--force", action="store_true",
                            help="también si figura en marcha porque el orq que lo trabajaba se cerró")
        else:
            tx.add_argument("--reason", choices=list(M.CANCEL_REASONS),
                            help="por qué: calidad (lo entregado no valía), alcance (cambió el plan), proceso (orq, "
                                 "permisos o la máquina lo impidieron), duplicado. Solo calidad cuenta contra su autor")
    tco = tsub.add_parser("compuertas", parents=[common],
                          help="repite solo las compuertas de un implement o spike sobre su rama tal como está, sin "
                               "turno del autor ni ronda (uno que te espera, escalado por una compuerta o en corrección "
                               "por una compuerta). Si pasan y su revisor pide cambios, entonces sí trabaja el autor")
    tco.add_argument("id")
    tne = tsub.add_parser("no-explorar", parents=[common],
                          help="un ticket explorado que aún no empezó vuelve al agente que pediste (queda contado)")
    tne.add_argument("id")
    tno = tsub.add_parser("note", parents=[common], help="nota para el autor de un ticket, aunque esté trabajando")
    tno.add_argument("id")
    tno.add_argument("text", nargs="*", help="el texto, o - para leerlo de la entrada estándar")
    tno.add_argument("--note-file", help="lee la nota de este archivo (mejor que comillas en PowerShell)")
    tno.add_argument("--by", help="quién la deja (otra sesión, una persona)")
    tal = tsub.add_parser("alcance", parents=[common],
                          help="añade rutas a lo que un ticket ya creado puede modificar (la persona o el Maestro)")
    tal.add_argument("id")
    tal.add_argument("--allow", action="append", required=True, metavar="GLOB",
                     help="lo que además puede modificar (repetible)")
    tal.add_argument("--motivo", help="por qué (obligatorio para el Maestro; queda en el historial)")
    tcr = tsub.add_parser("criterios", parents=[common],
                          help="lista o corrige los criterios de aceptación de un ticket (la persona o el Maestro)")
    tcr.add_argument("id")
    tcr.add_argument("--poner", action="append", metavar="CRITERIO", help="añade un criterio (repetible)")
    tcr.add_argument("--quitar", action="extend", nargs="+", type=int, metavar="N",
                     help="quita los criterios con esos números, antes de añadir")
    tcr.add_argument("--motivo", help="por qué cambian (obligatorio al cambiar; lo leen el autor y el revisor)")
    tti = tsub.add_parser("tiempo", parents=[common],
                          help="ve o cambia cuántos minutos puede durar un turno de los agentes de un ticket ya creado "
                               "(la persona o el Maestro)",
                          description="Ve o cambia los minutos que puede durar un turno. Vale para todos los agentes del "
                                      "ticket, su autor y sus revisores, como --timeout-min al crearlo. El turno que esté "
                                      "en marcha no se corta ni se alarga: rige desde el siguiente. No toca al agente de "
                                      "cierre de una integración.")
    tti.add_argument("id")
    tti.add_argument("--min", type=float, dest="minutes", metavar="N", help="minutos por turno (1 o más); sin esto, los dice")
    tti.add_argument("--motivo", help="por qué (obligatorio para el Maestro; queda en el historial)")
    tb = tsub.add_parser("budget", parents=[common], help="ve o cambia lo que puede gastar un ticket")
    tb.add_argument("id")
    tb.add_argument("--usd", type=float, help="dólares en total (0: el del perfil por su dificultad)")
    tb.add_argument("--tokens", type=int, help="tokens en total (0: el del perfil por su dificultad)")
    tb.add_argument("--motivo", help="por qué se sube (obligatorio para el Maestro; queda en el historial)")
    tr = tsub.add_parser("resolve", parents=[common],
                         help="da por resuelto un hallazgo de la revisión, con su motivo (un minor, el Maestro; el resto, la persona)")
    tr.add_argument("id")
    tr.add_argument("n", type=int, help="el número del hallazgo en su ronda (orq ticket show los numera)")
    tr.add_argument("--why", required=True, help="por qué no hace falta arreglarlo, comprobable")
    tr.add_argument("--round", type=int, help="la ronda (por defecto, la última)")
    ta = tsub.add_parser("approve", parents=[common])
    ta.add_argument("id")
    ta.add_argument("--note")
    tac = tsub.add_parser("aceptar", parents=[common],
                          help="el Maestro, con el piloto automático encendido: cierra un ticket de solo lectura "
                               "escalado por un permiso cuyo informe ya responde lo pedido")
    tac.add_argument("id")
    tac.add_argument("--motivo", required=True, help="por qué basta el informe: qué responde y por qué lo bloqueado era secundario")
    ti = tsub.add_parser("integrate", parents=[common],
                         help="lleva un ticket aprobado a la rama del proyecto: un commit, compuertas, sin push; "
                              "con --todos, todos los que te esperan en el orden que calcula orq")
    ti.add_argument("id", nargs="?")
    ti.add_argument("--todos", action="store_true",
                    help="todos los que te esperan: orq calcula el orden, lo enseña y los integra de uno en uno; "
                         "si uno falla, no intenta los que quedan")
    ti.add_argument("--plan", action="store_true", help="con --todos: solo enseña el orden, sin pedir nada")
    ti.add_argument("--message", help="mensaje del commit de integración (si no, el del primer commit de la rama)")
    ti.add_argument("--by", help="quién lo pide")
    ti.add_argument("--accept-changes", action="store_true",
                    help="integra también los commits que llegaron a la rama después de lo que se te entregó")
    ti.add_argument("--publicar", action="store_true",
                    help="publica la rama al terminar (git push, nunca forzado) aunque el perfil diga push = false")
    ti.add_argument("--motivo", help="con el poder pleno: por qué el Maestro se salta una condición de integrar")
    tc = tsub.add_parser("close", parents=[common], help="cierra varios tickets de una vez")
    tc.add_argument("ids", nargs="*", help="ids y rangos: T-001 T-005..T-020")
    tc.add_argument("--kind", help="solo los de este tipo (asset, research...)")
    tc.add_argument("--state", action="append", help="solo los que estén en este estado (TE ESPERA, FALLO...); repetible")
    tc.add_argument("--note")
    tc.add_argument("--dry-run", action="store_true", help="dice qué cerraría, sin hacerlo")
    trea = tsub.add_parser("reasignar", parents=[common],
                           help="reasigna el autor y/o el revisor de un ticket a otro motor o modelo (respeta el revisor de otro laboratorio)")
    trea.add_argument("id")
    trea.add_argument("--agent", help="nuevo autor: motor:modelo[@esfuerzo] (opcional si indicas --review)")
    trea.add_argument("--review", action="append", help="nuevo revisor de otro laboratorio (repetible; opcional si indicas --agent)")
    trea.add_argument("--motivo", default="", help="por qué se reasigna (queda en el historial)")
    t.set_defaults(func=cmd_ticket)

    w = sub.add_parser("wait", parents=[common], help="espera a que uno o varios tickets terminen")
    w.add_argument("ids", nargs="+")
    w.add_argument("--timeout-min", type=float, help="deja de esperar tras estos minutos")
    w.set_defaults(func=cmd_wait)

    pu = sub.add_parser("publicar", parents=[common],
                        help="git push de la rama del proyecto, nunca forzado (la persona; el Maestro, solo con el poder pleno)")
    pu.add_argument("--motivo", help="el Maestro con el poder pleno: por qué publica (queda en su rastro)")
    pu.add_argument("--wait", action="store_true", help="si hay una integración en curso, esperar en la cola de su cerrojo")
    pu.add_argument("--timeout-min", type=float, help="con --wait: deja de esperar tras estos minutos (90)")
    pu.set_defaults(func=cmd_publicar)

    pf = sub.add_parser("perfil", parents=[common],
                        help="ve y cambia el perfil del proyecto (con motivo, copia y registro; se puede deshacer)")
    pfsub = pf.add_subparsers(dest="action", required=True)
    pv = pfsub.add_parser("ver", parents=[common], help="el perfil entero, o el valor de una clave")
    pv.add_argument("clave", nargs="?")
    for name, helptext in (("cambiar", "pone una clave a un valor TOML: integrate.locks '[\"main\"]'"),
                           ("añadir", "añade un elemento a una lista: author_rules"),
                           ("quitar", "quita una clave o sección, o con un valor, ese elemento de una lista")):
        pc = pfsub.add_parser(name, parents=[common], help=helptext)
        pc.add_argument("clave")
        pc.add_argument("valor", nargs="?")
        pc.add_argument("--por", required=True, help="por qué, comprobable")
    ph = pfsub.add_parser("historial", parents=[common], help="los cambios hechos con orq perfil")
    ph.add_argument("-n", type=int)
    pr = pfsub.add_parser("revertir", parents=[common], help="deshace el cambio número N")
    pr.add_argument("n", type=int)
    pr.add_argument("--por")
    pa_ = pfsub.add_parser("aplicar", parents=[common], help="aplica un cambio que la persona aprobó (D-NNN)")
    pa_.add_argument("decision")
    pf.set_defaults(func=cmd_perfil)

    rs = sub.add_parser("rsi", parents=[common],
                        help="lo que orq aprendió de su uso en este proyecto, como propuestas con sus cifras")
    rs.add_argument("action", nargs="?", choices=["ver", "aplicar", "descartar", "historial"])
    rs.add_argument("id", nargs="?", help="la propuesta (P-xxxxxx)")
    rs.add_argument("--lecciones", action="store_true", help="con descartar: todas las lecciones abiertas de una vez")
    rs.set_defaults(func=cmd_rsi)

    ex = sub.add_parser("examen", parents=[common],
                        help="exámenes sembrados para revisores: un fallo conocido en un commit real (orq ranking los corrige)")
    exs = ex.add_subparsers(dest="action", required=True)
    e1 = exs.add_parser("sembrar", parents=[common], help="crea exámenes nuevos desde los commits del proyecto")
    e1.add_argument("--n", type=int, default=3)
    e2 = exs.add_parser("lanzar", parents=[common], help="pone en cola auditorías ciegas de exámenes para un revisor")
    e2.add_argument("--revisor", required=True, help="motor:modelo@esfuerzo")
    e2.add_argument("--n", type=int, default=1)
    e2.add_argument("--examen", help="uno concreto (E-001)")
    exs.add_parser("lista", parents=[common], help="los exámenes, dónde está el fallo y a quién se dieron")
    e4 = exs.add_parser("registrar", parents=[common], help="un examen escrito a mano: un commit que ya tiene el fallo")
    e4.add_argument("--commit", required=True)
    e4.add_argument("--archivo", required=True)
    e4.add_argument("--linea", type=int, required=True)
    e4.add_argument("--tipo", required=True, help="recurso_sin_liberar, prueba_vacia, ...")
    e4.add_argument("--descripcion", required=True)
    e4.add_argument("--base", help="contra qué se compara (por defecto, su padre)")
    e4.add_argument("--autor", help="motor:modelo del autor del commit, para la regla del otro laboratorio")
    ex.set_defaults(func=cmd_examen)

    rk = sub.add_parser("ranking", parents=[common],
                        help="cómo les fue a cada modelo y esfuerzo en los tickets cerrados (método fijo y versionado)")
    rk.add_argument("--resumen", action="store_true",
                    help="solo el resumen de todas las dificultades juntas (sin veredictos: esos van por banda)")
    rk.add_argument("--bandas", action="store_true", help=argparse.SUPPRESS)   # v1: the bands are now the default
    rk.add_argument("--todos", action="store_true", help="todos los proyectos registrados juntos")
    rk.add_argument("--desde", metavar="AAAA-MM-DD", help="solo los tickets creados desde esa fecha")
    rk.add_argument("--json", action="store_true", help="la tabla en JSON")
    rk.add_argument("--hechos", action="store_true", help="con --json: también los hechos de cada ticket")
    rk.set_defaults(func=cmd_ranking)

    nv = sub.add_parser("novedades", parents=[common], help="qué cambió en orq, versión a versión")
    nv.add_argument("--desde", metavar="VERSION", help="solo lo posterior a esta versión")
    nv.add_argument("--todas", action="store_true", help="todas las versiones, no solo las tres últimas")
    nv.set_defaults(func=cmd_novedades)

    su = sub.add_parser("self-update", parents=[common],
                        help="reinstala orq desde su repositorio y reabre las sesiones que estaban abiertas")
    su.add_argument("--esperar", type=float, default=120.0, metavar="MIN",
                    help="minutos que espera a que no haya nada trabajando (por defecto 120)")
    su.add_argument("--ahora", action="store_true", help="no espera a los agentes; a una integración sí")
    su.add_argument("--dry-run", action="store_true", help="dice qué haría, sin hacerlo")
    su.add_argument("--sin-app", action="store_true", help="no publica la app aunque haya una más nueva construida")
    su.add_argument("--desde-repo", metavar="CARPETA", help="el repositorio de orq (por defecto, de donde se instaló)")
    su.add_argument("--estado", action="store_true", help="cómo terminó la última actualización")
    su.set_defaults(func=cmd_self_update)

    u = sub.add_parser("usage", parents=[common], help="tokens y coste de cada ejecución")
    u.add_argument("--runs", type=int, default=25, help="cuántas ejecuciones mostrar")
    u.add_argument("--days", type=float, default=7)
    u.add_argument("--all", action="store_true", help="todos los proyectos, no solo este")
    u.set_defaults(func=cmd_usage)

    sub.add_parser("instructions", parents=[common],
                   help="instrucciones del Maestro, para usar otra sesión como Maestro").set_defaults(func=cmd_instructions)

    perm = sub.add_parser("permiso", help="permisos que piden los agentes mientras trabajan")
    psub = perm.add_subparsers(dest="action", required=True)
    hook = psub.add_parser("agy-hook", help="lo llama agy antes de cada herramienta de su Maestro (uso interno)")
    hook.add_argument("--state", required=True)
    hook.add_argument("--agent", required=True)
    hook.add_argument("--model", required=True)
    hook.set_defaults(func=cmd_agy_hook)
    pa = psub.add_parser("answer", parents=[common],
                         help="contesta una petición de permiso de un agente (el Maestro, con [maestro] answer_permissions)")
    pa.add_argument("id", help="D-NNN")
    pa.add_argument("verdict", choices=["permitir", "siempre", "rechazar"],
                    help="siempre: «Permitir siempre» (la persona, o el Maestro con el poder pleno)")
    pa.add_argument("--motivo", default="", help="por qué (lo lee el agente y queda en el registro)")
    pa.set_defaults(func=cmd_permiso_answer)

    d = sub.add_parser("decision", parents=[common], help="preguntas para la persona")
    dsub = d.add_subparsers(dest="action", required=True)
    da = dsub.add_parser("ask", parents=[common])
    da.add_argument("--question", required=True)
    da.add_argument("--option", action="append")
    da.add_argument("--recommended")
    da.add_argument("--interim")
    da.add_argument("--ticket", action="append")
    da.add_argument("--artefacto", action="append", metavar="ID_O_TITULO",
                    help="el artefacto que la persona debe leer para contestar (repetible): orq artefacto lista")
    da.add_argument("--by", default="maestro")
    dsub.add_parser("list", parents=[common])
    dn = dsub.add_parser("answer", parents=[common])
    dn.add_argument("id")
    dn.add_argument("answer")
    dn.add_argument("--motivo", help="el Maestro con el poder pleno: por qué contesta esto")
    dp = dsub.add_parser("applied", parents=[common])
    dp.add_argument("id")
    d.set_defaults(func=cmd_decision)

    ar = sub.add_parser("artefacto", parents=[common],
                        help="lo que se deja a la persona para leer o mirar: publicarlo, buscarlo, abrirlo")
    arsub = ar.add_subparsers(dest="action", required=True)
    aa = arsub.add_parser("add", parents=[common], help="publica una copia de archivos o carpetas para la persona")
    aa.add_argument("paths", nargs="+", metavar="ruta")
    aa.add_argument("--titulo", required=True, help="el nombre con que la persona lo busca, sin versión: orq pone v01, v02…")
    aa.add_argument("--nota", default="", help="para qué es y qué se espera de la persona")
    al = arsub.add_parser("lista", parents=[common], help="todo lo entregado (tickets y Maestro), lo más reciente primero")
    al.add_argument("--buscar", default="", help="por nombre de archivo, título o ticket, sin acentos ni mayúsculas")
    al.add_argument("--limite", type=int, default=60)
    av = arsub.add_parser("ver", parents=[common], help="dice dónde está y lo abre")
    av.add_argument("which", metavar="id_o_titulo")
    av.add_argument("--no-abrir", action="store_true", help="solo decir dónde está")
    aq = arsub.add_parser("quitar", parents=[common], help="quita un artefacto publicado (solo la persona)")
    aq.add_argument("id")
    ar.set_defaults(func=cmd_artefacto)

    pn = sub.add_parser("pendientes", parents=[common],
                        help="lo que la persona tiene que hacer: la lista fijada en `orq status` y en la interfaz")
    pn.add_argument("action", nargs="?", choices=["poner", "ver", "hecho", "deshacer", "limpiar"],
                    help="poner \"<paso>\" …: reemplaza la lista (el Maestro) · ver · hecho <n> … y deshacer <n> (la persona) · "
                         "limpiar: la vacía (el Maestro)")
    pn.add_argument("items", nargs="*", help="poner: un paso por argumento, en orden · hecho/deshacer: el número del paso")
    pn.set_defaults(func=cmd_pendientes)

    ss = sub.add_parser("sessions", parents=[common], help="conversaciones con el Maestro en este proyecto")
    ssub = ss.add_subparsers(dest="action")
    ssub.add_parser("list", parents=[common])
    sshow = ssub.add_parser("show", parents=[common])
    sshow.add_argument("id")
    sshow.add_argument("--chars", type=int, help="solo lo más reciente, hasta estos caracteres")
    srename = ssub.add_parser("rename", parents=[common])
    srename.add_argument("id")
    srename.add_argument("title", nargs="+")
    ss.set_defaults(func=cmd_sessions)

    up = sub.add_parser("update", help="pone al día este orq desde su código, aunque haya otro orq trabajando")
    up.add_argument("--from", dest="source", help="carpeta del código o git+https://... (por defecto, de donde se instaló)")
    up.set_defaults(func=cmd_update)

    nt = sub.add_parser("notify", parents=[common], help="avisos fuera de la pantalla ([notify]): qué hay configurado y una prueba")
    nt.add_argument("text", nargs="?", help="texto de la prueba")
    nt.set_defaults(func=cmd_notify)

    wt = sub.add_parser("worktree", parents=[common], help="carpetas de trabajo de orq: listarlas y borrarlas sin riesgo")
    wt.add_argument("action", nargs="?", choices=["list", "remove", "prune"],
                    help="prune: borra las carpetas y ramas cuyo trabajo ya está en la rama del proyecto "
                         "(--dry-run dice cuánto ocupa cada una)")
    wt.add_argument("id", nargs="?", help="ticket cuya carpeta borrar")
    wt.add_argument("--into", help="prune: rama contra la que se compara (por defecto, la del proyecto)")
    wt.add_argument("--merged", action="store_true", help="prune: (por defecto) solo lo ya integrado")
    wt.add_argument("--dry-run", action="store_true", help="prune: dice qué borraría, sin hacerlo")
    wt.set_defaults(func=cmd_worktree)

    lk = sub.add_parser("lock", parents=[common], help="cerrojos con nombre (unity, adb, phone...) compartidos entre sesiones",
                        epilog="run: orq lock run --name unity -- <orden> espera su turno, ejecuta la orden con el cerrojo "
                               "tomado y lo devuelve al acabar. Códigos de salida: el de la orden en run (2 si no consiguió "
                               "el cerrojo a tiempo); en reserve, 0 tomado, 2 tiempo de espera agotado, 1 rechazado.")
    lk.add_argument("action", nargs="?", choices=["status", "reserve", "release", "run"])
    lk.add_argument("--name", action="append", help="qué cerrojo (con run, repetible: los toma todos o ninguno)")
    lk.add_argument("--by", help="quién lo toma o lo devuelve")
    lk.add_argument("--for", "--purpose", dest="purpose", help="para qué")
    lk.add_argument("--minutes", type=float, help="caduca solo tras estos minutos (un agente de un ticket "
                    "que reserva sin decirlo: 60)")
    lk.add_argument("--wait", action="store_true", help="ponerse en la cola y esperar el turno")
    lk.add_argument("--timeout-min", type=float, help="con --wait o run: deja de esperar tras estos minutos (90)")
    lk.add_argument("--renew", action="store_true", help="alargar --minutes uno que --by ya tiene; no cambia nada más")
    lk.add_argument("--prioridad", choices=["cierre", "compuertas", "agente", "otro"],
                    help="la clase con la que espera; solo la persona (por defecto la suya, cierre)")
    lk.add_argument("--json", action="store_true", help="con status: los cerrojos tomados y la cola, en JSON")
    lk.add_argument("--force", action="store_true",
                    help="quitárselo a quien lo tenga: la persona, o el Maestro con el poder pleno si es de su proyecto")
    lk.set_defaults(func=cmd_lock)

    ad = sub.add_parser("adopt", parents=[common],
                        help="detecta lo que el proyecto ya usa (Claude Code, Antigravity, Codex...) y lo adopta")
    ad.add_argument("--yes", action="store_true", help="adoptarlo todo sin preguntar (o renovar una adopción)")
    ad.add_argument("--dry-run", action="store_true", help="solo decir lo que hay y cómo se usaría")
    ad.add_argument("--skip", action="append", choices=["rules", "roles", "skills", "memories", "permissions", "mcp", "locks"],
                    help="no adoptar esto (repetible)")
    ad.set_defaults(func=cmd_adopt)

    mem = sub.add_parser("memory", parents=[common], help="lo que orq recuerda del proyecto entre conversaciones")
    msub = mem.add_subparsers(dest="action")
    msub.add_parser("show", parents=[common])
    msub.add_parser("path", parents=[common])
    madd = msub.add_parser("add", parents=[common])
    madd.add_argument("text", nargs="+")
    for name in ("rm", "remove"):
        mrm = msub.add_parser(name, parents=[common])
        mrm.add_argument("number", type=int)
    mem.set_defaults(func=cmd_memory)

    g = sub.add_parser("gpu", parents=[common], help="quién usa la tarjeta gráfica; reservarla y devolverla")
    gsub = g.add_subparsers(dest="action")
    gs = gsub.add_parser("status", parents=[common])
    gs.add_argument("--by", help="desde el punto de vista de quién (por defecto, orq de este proyecto)")
    gr = gsub.add_parser("reserve", parents=[common], help="reserva la tarjeta: los modelos locales de orq esperan")
    gr.add_argument("--by", required=True, help="quién la reserva, por ejemplo mi-proyecto o comfyui")
    gr.add_argument("--for", dest="purpose", help="para qué")
    gr.add_argument("--minutes", type=float, help="caduca sola tras estos minutos")
    gr.add_argument("--unity-agreed", action="store_true",
                    help="quien usa Unity aceptó dejarlo quieto: Unity abierto no cuenta como ocupado")
    gr.add_argument("--force", action="store_true", help="quita la reserva de otro")
    gr.add_argument("--wait", action="store_true",
                    help="la pide y espera a que quien la tenga (ComfyUI, un modelo local) acabe lo que hace y la suelte")
    gr.add_argument("--timeout-min", type=float, help="con --wait: deja de esperar tras estos minutos (90)")
    gl = gsub.add_parser("release", parents=[common], help="devuelve la reserva")
    gl.add_argument("--by", help="solo si es de este; sin él, la quita sea de quien sea")
    gl.add_argument("--unload", action="store_true", help="además descarga de la tarjeta los modelos de Ollama")
    gw = gsub.add_parser("wait", parents=[common], help="espera a que la tarjeta quede libre")
    gw.add_argument("--by", help="para quién (su propia reserva no cuenta como ocupada)")
    gw.add_argument("--memory", action="store_true", help="exige además la memoria libre que pide un modelo local")
    gw.add_argument("--timeout-min", type=float)
    g.set_defaults(func=cmd_gpu)

    c = sub.add_parser("comfy", parents=[common], help="arranca o para ComfyUI respetando la tarjeta gráfica")
    csub = c.add_subparsers(dest="action")
    csub.add_parser("status", parents=[common])
    cs = csub.add_parser("start", parents=[common])
    cs.add_argument("--unity-agreed", action="store_true", help="quien usa Unity aceptó dejarlo quieto")
    csub.add_parser("stop", parents=[common])
    c.set_defaults(func=cmd_comfy)

    i = sub.add_parser("init", parents=[common], help="crea un orq.toml de ejemplo en el proyecto")
    i.add_argument("--force", action="store_true")
    i.set_defaults(func=cmd_init)
    sub.add_parser("projects", parents=[common], help="proyectos con perfil en el registro").set_defaults(func=cmd_projects)
    return p


def main(argv: list[str] | None = None) -> int:
    _utf8()
    parser = build_parser()
    words = list(argv if argv is not None else sys.argv[1:])
    order = None
    if words[:2] == ["lock", "run"] and "--" in words:
        # the command of `orq lock run` is its own: none of its options is orq's. Only written like this, which is
        # what the permission rules look for (core/lanzamiento.py)
        at = words.index("--")
        words, order = words[:at], words[at + 1:]
    args = parser.parse_args(words)
    args.order = order
    func = getattr(args, "func", None)
    try:
        if func is None:
            return cmd_tui(args)
        refused = _person_only(args)
        if refused:
            print(f"Error: {refused}", file=sys.stderr)
            return 2
        args._argv = [a for a in (argv if argv is not None else sys.argv[1:])]
        unwritten = _pleno_trail(args)
        if unwritten:
            print(f"Error: {unwritten}", file=sys.stderr)
            return 2
        return func(args)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except PermissionError as exc:
        print(f"Error: sin acceso a {exc.filename or 'los datos de orq'}. Si esto ocurre dentro de un agente, "
              f"su entorno aislado no ve {paths.data_dir()}.", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
