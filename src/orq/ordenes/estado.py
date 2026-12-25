"""status y pendientes: cómo está el proyecto y qué espera a la persona."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from ..core import models as M
from ..core.models import Ticket
from ..core.quota import QuotaBoard
from .comun import _caller, _pleno_settled, _profile, print_quota, print_tickets
from .registro import Registro


def cmd_status(args: argparse.Namespace) -> int:
    from ..core.mailbox import DecisionStore, Mailbox

    from ..core import pendientes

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
    from ..core import locks

    tickets, checked = _with_waits(profile, Mailbox(state / "mailbox"))
    print_tickets(tickets, show_all=args.all, waits=locks.ticket_waits(profile.name))
    if not checked:
        print("  (git tarda en responder: no se comprobó si lo que esperan los tickets de --despues-de ya está resuelto)")
    from ..core import worktrees

    print(worktrees.disk_line(profile))
    from ..core import salud

    print(salud.logs_line(state))
    pending = DecisionStore(state / "decisions").pending()
    if pending:
        print("Decisiones pendientes de la persona:")
        for d in pending:
            print(f"  {d.id}: {d.question}" + (f" (mientras tanto: {d.interim})" if d.interim else ""))
    from ..core import pleno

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

    from ..core import despues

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
    from ..core.conversations import ConversationStore

    folder = state / "conversations"
    conversation = ConversationStore(folder).current() if folder.is_dir() else None
    return conversation.measured_line() if conversation else ""


def cmd_pendientes(args: argparse.Namespace) -> int:
    """``orq pendientes``: the list of what the person has to do (core/pendientes.py)."""
    from ..core import caller, pendientes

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
    from ..config import ENGINE_LABEL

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


def _args_status(sub, common: argparse.ArgumentParser) -> None:
    s = sub.add_parser("status", parents=[common], help="agentes, tickets, decisiones y cuotas")
    s.add_argument("--all", action="store_true", help="incluye tickets cerrados")
    s.set_defaults(func=cmd_status)


def _args_pendientes(sub, common: argparse.ArgumentParser) -> None:
    pn = sub.add_parser("pendientes", parents=[common],
                        help="lo que la persona tiene que hacer: la lista fijada en `orq status` y en la interfaz")
    pn.add_argument("action", nargs="?", choices=["poner", "ver", "hecho", "deshacer", "limpiar"],
                    help="poner \"<paso>\" …: reemplaza la lista (el Maestro) · ver · hecho <n> … y deshacer <n> (la persona) · "
                         "limpiar: la vacía (el Maestro)")
    pn.add_argument("items", nargs="*", help="poner: un paso por argumento, en orden · hecho/deshacer: el número del paso")
    pn.set_defaults(func=cmd_pendientes)


def registrar(registro: Registro) -> None:
    registro.orden(120, _args_status)
    registro.orden(270, _args_pendientes)
