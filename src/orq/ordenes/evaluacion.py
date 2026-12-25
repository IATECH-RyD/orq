"""rsi, examen y ranking: lo que orq mide de los modelos y de sí mismo."""

from __future__ import annotations

import argparse
import json
import time

from ..config import known_projects, load_profile
from .comun import _caller, _pleno_for, _profile
from .registro import Registro


def cmd_examen(args: argparse.Namespace) -> int:
    """``orq examen``: seeded exams for reviewers (core/examenes.py): a known fault put in a real commit."""
    from ..core import caller as callers, examenes
    from ..core.mailbox import Mailbox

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

    from ..core import evaluacion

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
    from ..core import caller as callers, perfil, rsi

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
            from ..core import pleno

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


def _args_rsi(sub, common: argparse.ArgumentParser) -> None:
    rs = sub.add_parser("rsi", parents=[common],
                        help="lo que orq aprendió de su uso en este proyecto, como propuestas con sus cifras")
    rs.add_argument("action", nargs="?", choices=["ver", "aplicar", "descartar", "historial"])
    rs.add_argument("id", nargs="?", help="la propuesta (P-xxxxxx)")
    rs.add_argument("--lecciones", action="store_true", help="con descartar: todas las lecciones abiertas de una vez")
    rs.set_defaults(func=cmd_rsi)


def _args_examen(sub, common: argparse.ArgumentParser) -> None:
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


def _args_ranking(sub, common: argparse.ArgumentParser) -> None:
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


def registrar(registro: Registro) -> None:
    registro.orden(170, _args_rsi)
    registro.orden(180, _args_examen)
    registro.orden(190, _args_ranking)
