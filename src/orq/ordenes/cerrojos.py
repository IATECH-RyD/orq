"""lock y telefono: los cerrojos con nombre y lo que se hace con uno tomado."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from ..config import load_profile, repository
from .comun import _caller, _pleno_for, _profile
from .registro import Registro


def _lock_class(args: argparse.Namespace) -> int:
    """The class whoever runs `orq lock` waits with (core/locks.py). It goes by what orq told its process, never by
    what it says; ``--prioridad`` is the person's. ``ValueError`` for anyone else."""
    from ..core import caller, locks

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
    from ..core import locks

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
    from ..core import caller, pleno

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
    from ..core import caller

    if args.minutes or _caller(args) in (caller.PERSON, caller.MAESTRO):
        return args.minutes
    gate = not os.environ.get("ORQ_AGENT") and os.environ.get("ORQ_ROLE") in ("compuerta", "integrador")
    return None if gate else AGENT_LOCK_MIN


def _lock_run(args: argparse.Namespace) -> int:
    """``orq lock run --name unity -- <command>``: its turn in the queue, the locks, the command as it is, and the locks
    back whatever happens. Ends with the code of the command, with 2 if it did not get them in time, or with 126 if an
    agent may not run that command (``lanzamiento.refused``)."""
    from ..core import caller, lanzamiento, locks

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
    return _under_locks(args, names, lambda: lanzamiento.execute(program, order), title="orq lock run", what=order[0],
                        purpose=args.purpose or Path(order[0]).name, by=args.by, clase=clase, minutes=args.minutes,
                        waits=90 if args.timeout_min is None else args.timeout_min)


def _under_locks(args: argparse.Namespace, names: list[str], action, *, title: str, what: str, purpose: str,
                 by: str | None, clase: int, waits: float, minutes: float | None = None) -> int:
    """Run ``action`` with the locks taken, after waiting its turn in the queue ``waits`` minutes at most, and give them
    back whatever happens. Its code, or 2 if it did not get them. What its ticket or an outer ``orq lock run`` already has
    is neither asked for nor given back."""
    from ..core import caller, lanzamiento, locks

    who = _caller(args)
    (project, names), ticket = _lock_asked(args, names), os.environ.get("ORQ_TICKET", "")
    by, pid = by or "", os.getpid()
    if ticket:                          # it ends in the ticket, as what the scheduler takes for it (core/salud.py)
        holder = f"orq {project} {by + ' ' if by else ''}lanzamiento {pid} {ticket}"
    else:
        by = by or ("persona" if who == caller.PERSON else who)
        holder = f"{by} lanzamiento {pid}"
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
                print(f"No se ejecuta {what}: este orq lock run va dentro de otro que no tomó {shown}. Nombra "
                      f"todos los cerrojos en el de fuera: orq lock run --name <uno> --name <otro> -- <orden>.", file=sys.stderr)
                return 2
            turn = locks.ask(need, holder, purpose, pid=pid, minutes=minutes, project=project, ticket=ticket,
                             agent=os.environ.get("ORQ_AGENT", "") if ticket else "", clase=clase, run=True, within=within)
            if turn.ok:
                taken = turn.taken
                break
            if (turn.why, turn.place) != told:
                told = (turn.why, turn.place)
                print(f"{title}: {turn.place}.º en la cola; espera: {turn.why}." if turn.place else
                      f"{title}: {turn.why}.", file=sys.stderr, flush=True)
            # a file it may not write (an agent's sandbox) will not get better by waiting an hour
            broken = 0.0 if turn.place else (broken or time.monotonic())
            if time.monotonic() >= deadline or (broken and time.monotonic() - broken > 30):
                print(f"No se ejecutó {what}: no consiguió {shown} a tiempo.", file=sys.stderr)
                return 2
            time.sleep(min(2.0, max(0.05, deadline - time.monotonic())))
        return action()
    finally:
        if told is not None:
            try:
                locks.withdraw(holder, pid)
            except OSError:
                pass                    # its entry goes away with this process, and so does a lock it could not return
        locks.release_all(taken, holder)


#: minutes an order of `orq telefono` waits for the phone: a turn of someone else's is short
PHONE_WAIT_MIN = 10.0


def cmd_telefono(args: argparse.Namespace) -> int:
    """``orq telefono``: one order for the Android phone connected over USB (core/telefono.py), under the lock ``phone``
    while it runs. Ends with 0, 1 if it could not be done, 2 if it did not get the lock in time, 126 if it may not."""
    from ..adapters.base import PHONE_LOCK
    from ..core import caller, lanzamiento, telefono

    who = _caller(args)
    agent = who not in (caller.PERSON, caller.MAESTRO)
    profile, ticket = (telefono.ticket_of(Path.cwd()) if agent else None) or (_profile(args), None)
    try:
        only_in = None
        if agent:
            only_in = Path(ticket.worktree) if ticket is not None and ticket.worktree else Path.cwd()
        order = telefono.prepare(args, only_in=only_in)
        command = telefono.program()
        why = telefono.refused(profile, order, who, ticket)
        if why:
            print(f"No se ejecuta orq telefono {args.action}: {why.rstrip('.')}.", file=sys.stderr)
            return lanzamiento.REFUSED
        keeps = args.action in ("captura", "registro", "grabar")
        folder = telefono.folder_for(profile, ticket) if keeps else profile.state_dir

        def action() -> int:
            print(telefono.perform(order, command, folder))
            return 0

        name = f"orq telefono {args.action}"
        return _under_locks(args, [PHONE_LOCK], action, title="orq telefono", what=name, purpose=name, by=args.by,
                            clase=_lock_class(args), waits=PHONE_WAIT_MIN if args.timeout_min is None else args.timeout_min)
    except (telefono.TelefonoError, OSError) as exc:
        print(f"No se pudo: {str(exc).rstrip('.')}.", file=sys.stderr)
        return 1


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
    from ..core import locks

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
        from ..core import caller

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


def _args_lock(sub, common: argparse.ArgumentParser) -> None:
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


def _args_telefono(sub, common: argparse.ArgumentParser) -> None:
    tf = sub.add_parser("telefono", parents=[common],
                        help="prueba una app en el teléfono Android conectado por USB, con el cerrojo phone mientras dura cada orden",
                        epilog="Las capturas, grabaciones y registros quedan en la carpeta de adjuntos, fuera de git. Códigos de "
                               "salida: 0 hecho, 1 no se pudo, 2 no consiguió el cerrojo a tiempo, 126 sin permiso.")
    tsub = tf.add_subparsers(dest="action", required=True)
    phone = argparse.ArgumentParser(add_help=False)
    phone.add_argument("--serie", help="qué teléfono, si hay varios")
    phone.add_argument("--by", help="quién eres, si ya tienes el cerrojo phone con orq lock reserve --by")
    phone.add_argument("--timeout-min", type=float, help="deja de esperar el cerrojo tras estos minutos (10)")
    phone.set_defaults(prioridad=None)

    def number(low: int, high: int):
        def read(text: str) -> int:
            if not text.isascii() or not text.isdigit() or not low <= int(text) <= high:
                raise argparse.ArgumentTypeError(f"{text}: tiene que ser un número entero entre {low} y {high}")
            return int(text)
        return read

    def of_phone(name: str, text: str) -> argparse.ArgumentParser:
        return tsub.add_parser(name, parents=[common, phone], help=text, description=text)

    of_phone("estado", "qué teléfono hay y el tamaño de su pantalla")
    of_phone("captura", "guarda una captura de la pantalla y da su ruta")
    ph = of_phone("toca", "toca un punto de la pantalla")
    for name in ("x", "y"):
        ph.add_argument(name, type=number(0, 20000))
    ph = of_phone("desliza", "desliza de un punto a otro")
    for name in ("x1", "y1", "x2", "y2"):
        ph.add_argument(name, type=number(0, 20000))
    ph.add_argument("--ms", type=number(1, 10000), default=300, help="cuánto dura, en milisegundos (300)")
    of_phone("escribe", "escribe un texto donde está el cursor (uno que empieza por - va detrás de --)").add_argument(
        "texto", nargs="+")
    of_phone("tecla", "pulsa una tecla: atras, inicio, intro, borrar, recientes... o KEYCODE_BACK").add_argument("nombre")
    of_phone("instala", "instala un .apk, o lo actualiza sin borrar sus datos").add_argument("apk")
    of_phone("abre", "abre una app por su paquete, o una actividad (paquete/.Actividad)").add_argument("paquete")
    ph = of_phone("registro", "guarda el final del registro del teléfono (logcat) y da su ruta")
    ph.add_argument("--filtro", help="solo un paquete (com.empresa.app) o una etiqueta (Unity)")
    ph.add_argument("--lineas", type=number(1, 5000), default=300, help="cuántas líneas como mucho (300)")
    of_phone("grabar", "graba la pantalla unos segundos y da la ruta del vídeo").add_argument(
        "segundos", type=number(1, 180), help="hasta 180")
    tf.set_defaults(func=cmd_telefono)


def registrar(registro: Registro) -> None:
    registro.orden(320, _args_lock)
    registro.orden(330, _args_telefono)
