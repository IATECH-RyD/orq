"""run, work y wait: ejecutar los tickets sin la interfaz y esperarlos."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time

from ..core import models as M
from .comun import ConsolePrinter, _interface_open, _profile
from .registro import Registro


def cmd_run(args: argparse.Namespace) -> int:
    """Run one or more tickets in the foreground, one after another, without the interface.

    Several at once matter for asset tickets: they share one ComfyUI server, which then starts once for
    the whole batch instead of once per ticket.
    """
    from ..core import worktrees
    from ..core.hub import Hub
    from ..core.scheduler import FOLDER_KINDS, Scheduler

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
        from ..core.scheduler import claim_tickets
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
            from ..core import despues, lote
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
    from ..core import despues
    from ..core.hub import Hub
    from ..core.lock import InstanceLock
    from ..core.scheduler import Scheduler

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
            from ..core import lote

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


def cmd_wait(args: argparse.Namespace) -> int:
    """Block until the given tickets settle. Meant for a Maestro that runs outside the interface."""
    from ..core import despues
    from ..core.mailbox import Mailbox, MailboxError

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
        from ..core.scheduler import logs_as_they_are

        note = despues.line(t.waits_on) or logs_as_they_are(t.last_note, profile.state_dir)
        print(f"{t.id}: {t.state_label()}. {note}" + (f" Entrega: {t.delivery}" if t.delivery else ""))
    return 0 if all(t.state in (M.DONE, M.AWAITING_HUMAN) for t in tickets) else 1


def _args_run(sub, common: argparse.ArgumentParser) -> None:
    r = sub.add_parser("run", parents=[common], help="ejecuta uno o varios tickets en primer plano, sin la interfaz")
    r.add_argument("ids", nargs="+")
    r.add_argument("-v", "--verbose", action="store_true")
    r.set_defaults(func=cmd_run)


def _args_work(sub, common: argparse.ArgumentParser) -> None:
    wk = sub.add_parser("work", parents=[common], help="trabaja la cola sin interfaz (para dejarlo toda la noche)")
    wk.add_argument("--until-empty", action="store_true", help="termina cuando no queda nada en cola ni en marcha")
    wk.add_argument("--hours", type=float, help="deja de lanzar trabajo tras estas horas")
    wk.add_argument("--while-pid", type=int, default=0,
                    help="trabaja mientras viva ese proceso; después no empieza nada, acaba lo que tenga en marcha y sale")
    wk.add_argument("-v", "--verbose", action="store_true")
    wk.set_defaults(func=cmd_work)


def _args_wait(sub, common: argparse.ArgumentParser) -> None:
    w = sub.add_parser("wait", parents=[common], help="espera a que uno o varios tickets terminen")
    w.add_argument("ids", nargs="+")
    w.add_argument("--timeout-min", type=float, help="deja de esperar tras estos minutos")
    w.set_defaults(func=cmd_wait)


def registrar(registro: Registro) -> None:
    registro.orden(80, _args_run)
    registro.orden(90, _args_work)
    registro.orden(140, _args_wait)
