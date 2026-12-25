"""ticket cancel, requeue, compuertas, resolve, approve, aceptar, integrate y close: mover un ticket de estado."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..config import Profile
from ..core import models as M
from .comun import _by, _caller, _interface_open, _other_project, _pleno_for, _profile
from .registro import Registro


def _unintegrated(profile: Profile, ticket: M.Ticket) -> tuple[bool | None, str]:
    """Whether closing a ticket would leave work of its branch out of the project (core/aprobar.py); None, and why,
    when git could not say."""
    from ..core import integrate

    return integrate.check_left_out(profile, ticket) if ticket.kind in ("implement", "spike") else (False, "")


def _clean_closed(profile: Profile, box, ids: list[str]) -> list[str]:
    """What closing tickets leaves behind goes now (``worktrees.clean_closed``), unless the interface is open: it does
    it itself, and deleting a large folder would hold up the command. Returns the ids it looked at."""
    from ..core import worktrees
    from ..core.scheduler import claimed_elsewhere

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


def _integrate_all(args: argparse.Namespace, profile: Profile, box) -> int:
    """``orq ticket integrate --todos [--plan]``: the plan of everything that waits (core/lote.py); without
    ``--plan``, every ticket of it asked for in its order, as one batch."""
    from ..core import integrate, lote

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
    from ..core.scheduler import claimed_elsewhere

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


def cmd_ticket_ciclo(args: argparse.Namespace) -> int:
    from ..core.mailbox import Mailbox, MailboxError

    profile = _profile(args)
    box = Mailbox(profile.state_dir / "mailbox")

    try:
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
                from ..core import exploracion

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
                left, why = _unintegrated(profile, ticket)
                if left:
                    print(f"Su rama ({branch}) se conserva: nada de lo hecho se pierde.")
                elif left is None:
                    print(f"No se pudo comprobar su rama ({branch}): {why}. Míralo con git branch --list {branch}")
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
            from ..core import compuertas
            from ..core.scheduler import claimed_elsewhere

            try:
                print(compuertas.request(profile, box, args.id.upper(), caller=_caller(args), by=_by(args),
                                         busy=claimed_elsewhere(profile.state_dir)))
            except MailboxError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 2
            return 0
        if args.action == "resolve":
            from ..core import caller as callers, review

            who = _caller(args)
            if who not in (callers.PERSON, callers.MAESTRO):
                raise SystemExit("Un agente de un ticket no da hallazgos por resueltos: lo hacen el Maestro o la persona.")
            ticket = box.get(args.id)
            grant = _pleno_for(args, who)
            if grant is not None:
                # full power: the Maestro sets aside a blocker or a major as the person may, on the trail first
                from ..core import pleno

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
            from ..core import aprobar

            ticket = box.get(args.id.upper())
            if ticket.state == M.REVIEW:
                who = _caller(args)
                if who == "maestro" and _pleno_for(args, who) is None:
                    print(f"Error: {ticket.id} se está revisando y aprobarlo cortaría a su revisor: sin el poder pleno, eso "
                          f"es de la persona. Espera a que acabe la revisión o, si corre prisa, díselo en tu respuesta.",
                          file=sys.stderr)
                    return 2
            left, why = _unintegrated(profile, ticket)
            if left is None:        # core/aprobar.py would say its work is left out, which nobody has seen
                from ..core.integrate import branch_of

                print(f"Error: no se pudo comprobar la rama {branch_of(ticket)} ({why}): {ticket.id} no se ha aprobado "
                      f"ni cerrado. Repite la orden.", file=sys.stderr)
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
            from ..core import autopilot, notify
            from ..core.events import shorten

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
            from ..core import integrate, lote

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
                left, why = _unintegrated(profile, t) if to == M.DONE else (False, "")
                if left is not False:
                    from ..core.integrate import branch_of

                    closing = "quedaría" if args.dry_run else "queda"
                    what = (f"con su trabajo sin integrar, en la rama {branch_of(t)}. Para traerlo" if left else
                            f"y no se pudo comprobar si su rama {branch_of(t)} tiene trabajo sin integrar "
                            f"({why}). Si lo tiene")
                    print(f"  Aviso: {t.id} {closing} cerrado {what}: orq ticket integrate {t.id}")
                done += to == M.DONE
                cancelled += to == M.CANCELLED
            verb = "se cerrarían" if args.dry_run else "cerrados"
            print(f"{done} {verb} como hechos y {cancelled} como cancelados"
                  + (f"; {skipped} en marcha sin tocar" if skipped else "") + ". Sus entregas siguen donde estaban.")
            _clean_closed(profile, box, closed)
            return 0
    except MailboxError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 2


def _args_cancel_requeue(tsub, common: argparse.ArgumentParser) -> None:
    for name in ("cancel", "requeue"):
        tx = tsub.add_parser(name, parents=[common])
        tx.add_argument("id")
        tx.set_defaults(func=cmd_ticket_ciclo)
        if name == "requeue":
            tx.add_argument("--force", action="store_true",
                            help="también si figura en marcha porque el orq que lo trabajaba se cerró")
        else:
            tx.add_argument("--reason", choices=list(M.CANCEL_REASONS),
                            help="por qué: calidad (lo entregado no valía), alcance (cambió el plan), proceso (orq, "
                                 "permisos o la máquina lo impidieron), duplicado. Solo calidad cuenta contra su autor")


def _args_compuertas(tsub, common: argparse.ArgumentParser) -> None:
    tco = tsub.add_parser("compuertas", parents=[common],
                          help="repite solo las compuertas de un implement o spike sobre su rama tal como está, sin "
                               "turno del autor ni ronda (uno que te espera, escalado por una compuerta o en corrección "
                               "por una compuerta). Si pasan y su revisor pide cambios, entonces sí trabaja el autor")
    tco.add_argument("id")
    tco.set_defaults(func=cmd_ticket_ciclo)


def _args_resolve(tsub, common: argparse.ArgumentParser) -> None:
    tr = tsub.add_parser("resolve", parents=[common],
                         help="da por resuelto un hallazgo de la revisión, con su motivo (un minor, el Maestro; el resto, la persona)")
    tr.add_argument("id")
    tr.add_argument("n", type=int, help="el número del hallazgo en su ronda (orq ticket show los numera)")
    tr.add_argument("--why", required=True, help="por qué no hace falta arreglarlo, comprobable")
    tr.add_argument("--round", type=int, help="la ronda (por defecto, la última)")
    tr.set_defaults(func=cmd_ticket_ciclo)


def _args_approve(tsub, common: argparse.ArgumentParser) -> None:
    ta = tsub.add_parser("approve", parents=[common])
    ta.add_argument("id")
    ta.add_argument("--note")
    ta.set_defaults(func=cmd_ticket_ciclo)


def _args_aceptar(tsub, common: argparse.ArgumentParser) -> None:
    tac = tsub.add_parser("aceptar", parents=[common],
                          help="el Maestro, con el piloto automático encendido: cierra un ticket de solo lectura "
                               "escalado por un permiso cuyo informe ya responde lo pedido")
    tac.add_argument("id")
    tac.add_argument("--motivo", required=True, help="por qué basta el informe: qué responde y por qué lo bloqueado era secundario")
    tac.set_defaults(func=cmd_ticket_ciclo)


def _args_integrate(tsub, common: argparse.ArgumentParser) -> None:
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
    ti.set_defaults(func=cmd_ticket_ciclo)


def _args_close(tsub, common: argparse.ArgumentParser) -> None:
    tc = tsub.add_parser("close", parents=[common], help="cierra varios tickets de una vez")
    tc.add_argument("ids", nargs="*", help="ids y rangos: T-001 T-005..T-020")
    tc.add_argument("--kind", help="solo los de este tipo (asset, research...)")
    tc.add_argument("--state", action="append", help="solo los que estén en este estado (TE ESPERA, FALLO...); repetible")
    tc.add_argument("--note")
    tc.add_argument("--dry-run", action="store_true", help="dice qué cerraría, sin hacerlo")
    tc.set_defaults(func=cmd_ticket_ciclo)


def registrar(registro: Registro) -> None:
    registro.orden(50, _args_cancel_requeue, en="ticket")
    registro.orden(60, _args_compuertas, en="ticket")
    registro.orden(130, _args_resolve, en="ticket")
    registro.orden(140, _args_approve, en="ticket")
    registro.orden(150, _args_aceptar, en="ticket")
    registro.orden(160, _args_integrate, en="ticket")
    registro.orden(170, _args_close, en="ticket")
