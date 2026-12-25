"""perfil, adopt, init y projects: la configuración de cada proyecto."""

from __future__ import annotations

import argparse
import sys

from .. import paths
from ..config import PROFILE_TEMPLATE, Profile, known_projects
from ..core.models import Decision
from .comun import _caller, _pleno_for, _profile
from .registro import Registro


def _ask_perfil(profile: Profile, wanted, text: str) -> int:
    """A change of the profile that is the person's to decide: the decision ``orq perfil aplicar`` applies."""
    from ..core.mailbox import DecisionStore
    from ..core.models import Decision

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
    from ..core import caller as callers, perfil as P
    from ..core.mailbox import DecisionStore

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
            from ..core import pleno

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
            from ..core import pleno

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
        from ..core import pleno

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
    from ..core import kit as K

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


def _args_perfil(sub, common: argparse.ArgumentParser) -> None:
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


def _args_adopt(sub, common: argparse.ArgumentParser) -> None:
    ad = sub.add_parser("adopt", parents=[common],
                        help="detecta lo que el proyecto ya usa (Claude Code, Antigravity, Codex...) y lo adopta")
    ad.add_argument("--yes", action="store_true", help="adoptarlo todo sin preguntar (o renovar una adopción)")
    ad.add_argument("--dry-run", action="store_true", help="solo decir lo que hay y cómo se usaría")
    ad.add_argument("--skip", action="append", choices=["rules", "roles", "skills", "memories", "permissions", "mcp", "locks"],
                    help="no adoptar esto (repetible)")
    ad.set_defaults(func=cmd_adopt)


def _args_init(sub, common: argparse.ArgumentParser) -> None:
    i = sub.add_parser("init", parents=[common], help="crea un orq.toml de ejemplo en el proyecto")
    i.add_argument("--force", action="store_true")
    i.set_defaults(func=cmd_init)


def _args_projects(sub, common: argparse.ArgumentParser) -> None:
    sub.add_parser("projects", parents=[common], help="proyectos con perfil en el registro").set_defaults(func=cmd_projects)


def registrar(registro: Registro) -> None:
    registro.orden(160, _args_perfil)
    registro.orden(340, _args_adopt)
    registro.orden(380, _args_init)
    registro.orden(390, _args_projects)
