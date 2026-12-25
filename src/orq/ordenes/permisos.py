"""piloto y permiso: el piloto automático, el poder pleno y los permisos que piden los agentes."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..config import Profile
from .comun import _caller, _pleno_for, _pleno_settled, _profile
from .registro import Registro


def cmd_agy_hook(args: argparse.Namespace) -> int:
    """agy's PreToolUse hook for orq's agy Maestro (core/agy_hook.py): JSON in, the decision out."""
    from ..core import agy_hook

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
    from ..core import caller, locks, maestro_permits
    from ..core.mailbox import DecisionStore, MailboxError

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
    from ..core import pleno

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


def cmd_pleno(args: argparse.Namespace) -> int:
    """``orq piloto pleno [--horas N] [--objetivo "…"] | off | resumen``: full power (core/pleno.py)."""
    from ..core import caller, eventos, pleno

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
    from ..core.autopilot import autopilot_of

    on = autopilot_of(profile)
    return "Piloto automático: " + ("encendido. Los agentes trabajan en el modo automático de su motor: lo rutinario "
                                    "corre solo y lo delicado se rechaza con su motivo." if on else
                                    "apagado. Lo que las reglas de un agente no permiten te lo pregunta a ti.")


def cmd_piloto(args: argparse.Namespace) -> int:
    """``orq piloto [on|off]``: whether this project's agents decide the routine by themselves."""
    from ..core import caller, pleno
    from ..core.autopilot import KEY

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


def _args_piloto(sub, common: argparse.ArgumentParser) -> None:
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


def _args_permiso(sub, common: argparse.ArgumentParser) -> None:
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


def registrar(registro: Registro) -> None:
    registro.orden(50, _args_piloto)
    registro.orden(240, _args_permiso)
