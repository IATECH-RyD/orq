"""ticket despues, no-explorar, note, alcance, criterios, tiempo, budget y reasignar: cambiar lo pedido en un ticket ya creado."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..config import MaestroSpec, Profile
from ..adapters.base import WEB_TOOLS
from ..core import models as M
from .comun import _by, _caller, _no_web, _pleno_for, _profile, _stdin_text, _warn_signed_out
from .registro import Registro


def cmd_ticket_ajustes(args: argparse.Namespace) -> int:
    from ..core.mailbox import Mailbox, MailboxError

    profile = _profile(args)
    box = Mailbox(profile.state_dir / "mailbox")

    try:
        if args.action == "no-explorar":
            t = box.get(args.id)
            explored = t.explored or {}
            if not explored.get("to"):
                raise SystemExit(f"{t.id} no está explorado: lo hace {t.author.label() if t.author else 'nadie'}")
            if t.runs or t.state not in (M.QUEUED, M.DRAFT, M.WAITING_LOCK, M.PAUSED_QUOTA):
                raise SystemExit(f"{t.id} ya empezó con {explored['to']}: si lo entregado no vale, "
                                 f"orq ticket cancel {t.id} --reason calidad lo devuelve a {explored['from']}")
            from ..config import MaestroSpec

            spec = MaestroSpec.parse(explored["from"])
            t.author = t.author.model_copy(update={"engine": spec.engine, "model": spec.model, "effort": spec.effort})
            t.explored = {"bucket": explored["bucket"], "from": explored["from"], "to": None,
                          "would": explored["to"], "skipped": _caller(args)}
            t.history.append(M.HistoryItem(state=t.state, by=_caller(args), note=f"sin exploración: lo hace {explored['from']}"))
            box.save(t)
            print(f"{t.id}: lo hace {explored['from']}, como pediste. Queda contado como sacado de la exploración.")
            return 0
        if args.action == "reasignar":
            from ..core import caller as callers, reassign as R

            who = _caller(args)
            if who not in (callers.PERSON, callers.MAESTRO):
                print("Error: un agente de un ticket no reasigna tickets: lo hacen el Maestro o la persona.", file=sys.stderr)
                return 2
            from ..core import catalog

            no_session = catalog.signed_out(catalog.SIGN_IN)
            # the reviewer orq picks by itself, when the old one no longer will do, has to have a session
            usable = set(catalog.installed_quota_engines()) - no_session if no_session else None
            before = box.get(args.id.strip().upper())
            engine = (args.agent or "").split(":")[0].strip().lower()
            if before.web and engine and engine not in WEB_TOOLS:
                print(f"Error: {before.id} lleva acceso a la web y {_no_web(engine)}", file=sys.stderr)
                return 2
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
            from ..core import alcance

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
            from ..core import criterios
            from ..core.caller import criterios_refusal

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
            from ..core.scheduler import leave_note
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
            from ..core.context import paths_outside_scope

            outside = paths_outside_scope(text, noted.scope.allowed_write_globs)
            if outside:
                # a note can ask the author for something its --allow does not let it write
                print(f"Aviso: la nota nombra {', '.join(outside[:5])}, fuera de lo que {args.id} puede tocar "
                      f"({', '.join(noted.scope.allowed_write_globs)}). Si el autor debe cambiarlo, amplíalo con "
                      f"orq ticket alcance {args.id} --allow <glob>; si no, acláralo en la nota.", file=sys.stderr)
            leave_note(profile.state_dir, args.id, text, by=args.by or "humano")
            print(f"Nota para {args.id}: el autor la lee al acabar su turno (o al volver a la cola).")
            return 0
        if args.action == "tiempo":
            from ..core.scheduler import change_turn_min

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
            from ..core import presupuesto

            if args.usd is None and args.tokens is None:
                print(presupuesto.show(box.get(args.id), profile.limits, _caller(args)))
                return 0
            print(presupuesto.change(box, profile, args.id, usd=args.usd, tokens=args.tokens, by=_caller(args),
                                     reason=args.motivo or "", pleno=_pleno_for(args)))
            return 0
    except MailboxError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 2


def _despues(args: argparse.Namespace, profile: Profile, box) -> int:
    """``orq ticket despues``: see, add or take away what a ticket waits for (core/despues.py)."""
    from ..core import despues
    from ..core.mailbox import MailboxError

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


def _args_despues(tsub, common: argparse.ArgumentParser) -> None:
    tds = tsub.add_parser("despues", parents=[common],
                          help="ve, añade o quita lo que espera un ticket que aún no empezó (la persona o el Maestro)")
    tds.add_argument("id")
    tds.add_argument("--de", action="append", metavar="T-NNN", help="espera también a este (repetible)")
    tds.add_argument("--quitar", action="append", metavar="T-NNN", help="deja de esperar a este (repetible)")
    tds.set_defaults(func=cmd_ticket_ajustes)


def _args_no_explorar(tsub, common: argparse.ArgumentParser) -> None:
    tne = tsub.add_parser("no-explorar", parents=[common],
                          help="un ticket explorado que aún no empezó vuelve al agente que pediste (queda contado)")
    tne.add_argument("id")
    tne.set_defaults(func=cmd_ticket_ajustes)


def _args_note(tsub, common: argparse.ArgumentParser) -> None:
    tno = tsub.add_parser("note", parents=[common], help="nota para el autor de un ticket, aunque esté trabajando")
    tno.add_argument("id")
    tno.add_argument("text", nargs="*", help="el texto, o - para leerlo de la entrada estándar")
    tno.add_argument("--note-file", help="lee la nota de este archivo (mejor que comillas en PowerShell)")
    tno.add_argument("--by", help="quién la deja (otra sesión, una persona)")
    tno.set_defaults(func=cmd_ticket_ajustes)


def _args_alcance(tsub, common: argparse.ArgumentParser) -> None:
    tal = tsub.add_parser("alcance", parents=[common],
                          help="añade rutas a lo que un ticket ya creado puede modificar (la persona o el Maestro)")
    tal.add_argument("id")
    tal.add_argument("--allow", action="append", required=True, metavar="GLOB",
                     help="lo que además puede modificar (repetible)")
    tal.add_argument("--motivo", help="por qué (obligatorio para el Maestro; queda en el historial)")
    tal.set_defaults(func=cmd_ticket_ajustes)


def _args_criterios(tsub, common: argparse.ArgumentParser) -> None:
    tcr = tsub.add_parser("criterios", parents=[common],
                          help="lista o corrige los criterios de aceptación de un ticket (la persona o el Maestro)")
    tcr.add_argument("id")
    tcr.add_argument("--poner", action="append", metavar="CRITERIO", help="añade un criterio (repetible)")
    tcr.add_argument("--quitar", action="extend", nargs="+", type=int, metavar="N",
                     help="quita los criterios con esos números, antes de añadir")
    tcr.add_argument("--motivo", help="por qué cambian (obligatorio al cambiar; lo leen el autor y el revisor)")
    tcr.set_defaults(func=cmd_ticket_ajustes)


def _args_tiempo(tsub, common: argparse.ArgumentParser) -> None:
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
    tti.set_defaults(func=cmd_ticket_ajustes)


def _args_budget(tsub, common: argparse.ArgumentParser) -> None:
    tb = tsub.add_parser("budget", parents=[common], help="ve o cambia lo que puede gastar un ticket")
    tb.add_argument("id")
    tb.add_argument("--usd", type=float, help="dólares en total (0: el del perfil por su dificultad)")
    tb.add_argument("--tokens", type=int, help="tokens en total (0: el del perfil por su dificultad)")
    tb.add_argument("--motivo", help="por qué se sube (obligatorio para el Maestro; queda en el historial)")
    tb.set_defaults(func=cmd_ticket_ajustes)


def _args_reasignar(tsub, common: argparse.ArgumentParser) -> None:
    trea = tsub.add_parser("reasignar", parents=[common],
                           help="reasigna el autor y/o el revisor de un ticket a otro motor o modelo (respeta el revisor de otro laboratorio)")
    trea.add_argument("id")
    trea.add_argument("--agent", help="nuevo autor: motor:modelo[@esfuerzo] (opcional si indicas --review)")
    trea.add_argument("--review", action="append", help="nuevo revisor de otro laboratorio (repetible; opcional si indicas --agent)")
    trea.add_argument("--motivo", default="", help="por qué se reasigna (queda en el historial)")
    trea.set_defaults(func=cmd_ticket_ajustes)


def registrar(registro: Registro) -> None:
    registro.orden(20, _args_despues, en="ticket")
    registro.orden(70, _args_no_explorar, en="ticket")
    registro.orden(80, _args_note, en="ticket")
    registro.orden(90, _args_alcance, en="ticket")
    registro.orden(100, _args_criterios, en="ticket")
    registro.orden(110, _args_tiempo, en="ticket")
    registro.orden(120, _args_budget, en="ticket")
    registro.orden(180, _args_reasignar, en="ticket")
