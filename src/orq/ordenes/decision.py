"""decision: las preguntas para la persona."""

from __future__ import annotations

import argparse
import sys

from ..core.models import Decision
from .comun import _pleno_for, _profile
from .registro import Registro


def cmd_decision(args: argparse.Namespace) -> int:
    from ..core.mailbox import DecisionStore, MailboxError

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
                from ..core import artefactos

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
                from ..core import pleno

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
            from ..core import notices, notify
            told = notices.for_decision(d)
            notify.send(_profile(args), "decision", told.title, told.text, wait=True)
            print(f"{d.id} registrada. La persona la verá en su bandeja; sigue con: {d.interim or 'tu mejor criterio'}"
                  + (f". Enlazada a {', '.join(d.artifacts)}: la persona los abre desde la pregunta." if d.artifacts else ""))
            return 0
        if args.action == "answer":
            d = store.get(args.id)
            grant = _pleno_for(args)
            if grant is not None:
                from ..core import pleno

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


def _args_decision(sub, common: argparse.ArgumentParser) -> None:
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


def registrar(registro: Registro) -> None:
    registro.orden(250, _args_decision)
