"""ticket list y show: consultar los tickets."""

from __future__ import annotations

import argparse
import sys
import time

from ..core import models as M
from ..core.catalog import model_tag
from ..core.fleet import LOOP_REASON, fmt_tokens
from ..core.labs import badge
from ..core.models import Ticket
from ..core.review import NOT_INDEPENDENT
from .comun import NO_REVIEW_NOTE, REVIEWED_KINDS, _profile, _web_line, print_tickets
from .registro import Registro


def _no_review_why(ticket: Ticket) -> str:
    """Why a ticket that writes code has no reviewer, from its first history line; "" when it does not say."""
    first = ticket.history[0].note if ticket.history else ""
    if first == NO_REVIEW_NOTE:
        return "pedido con --sin-revision"
    return first.split(":", 1)[1].strip() if first.startswith("creado sin revisión:") else ""


def cmd_ticket_ver(args: argparse.Namespace) -> int:
    from ..core.mailbox import Mailbox, MailboxError

    profile = _profile(args)
    box = Mailbox(profile.state_dir / "mailbox")
    from ..core import despues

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
            if t.web:
                print(f"  web:     lleva acceso a la web de solo lectura: {_web_line(t)}")
            for r in t.reviews:
                print(f"  revisor: {badge(r.lab)} {r.label()} ({r.mode})")
            if t.same_lab_audit:
                print(f"  independencia: {NOT_INDEPENDENT}. Auditoría pedida con --mismo-laboratorio: no cuenta como "
                      f"revisión de otro laboratorio ni como aprobación")
            if not t.reviews and t.kind in REVIEWED_KINDS:
                why = _no_review_why(t)
                print("  revisor: sin revisión" + (f" ({why})" if why else ""))
            if t.explored:
                from ..core.exploracion import why_line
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
                    from ..core.context import delivered_report, unverified

                    left = unverified(delivered_report(t.delivery))
                    if left:
                        print(f"  quedó sin verificar: {left if len(left) <= 400 else left[:399] + '…'}")
            if t.merged_commit:
                print(f"  integrado como: {t.merged_commit[:12]}")
            elif t.merge_requested:
                print("  integración pedida: la hace la interfaz de orq, `orq work` u `orq run`")
            from ..core import deliveries, resultado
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
            from ..core import presupuesto

            print(f"  presupuesto: {presupuesto.of(t, profile.limits).line()}")
            from ..core.scheduler import turn_min_line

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
            from ..core.scheduler import logs_as_they_are

            for h in t.history[-12:]:
                print(f"    {time.strftime('%H:%M:%S', time.localtime(h.ts))} {M.STATE_LABEL.get(h.state, h.state):<15} "
                      f"{logs_as_they_are(h.note, profile.state_dir)}")
            return 0
    except MailboxError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 2


def _args_list(tsub, common: argparse.ArgumentParser) -> None:
    tl = tsub.add_parser("list", parents=[common])
    tl.add_argument("--all", action="store_true")
    tl.set_defaults(func=cmd_ticket_ver)


def _args_show(tsub, common: argparse.ArgumentParser) -> None:
    ts = tsub.add_parser("show", parents=[common])
    ts.add_argument("id")
    ts.add_argument("--json", action="store_true")
    ts.set_defaults(func=cmd_ticket_ver)


def registrar(registro: Registro) -> None:
    registro.orden(30, _args_list, en="ticket")
    registro.orden(40, _args_show, en="ticket")
