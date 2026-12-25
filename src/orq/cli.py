"""The ``orq`` command.

Run with no arguments inside any project to open the interface. The other
subcommands are what the Maestro (and scripts) use to act on the mailbox.
"""

from __future__ import annotations

import argparse
import sys

from . import __version__, paths
from .ordenes import (
    diagnostico,
    permisos,
    sesion,
    trabajo,
    remoto,
    estado,
    ticket_crear,
    ticket_ver,
    ticket_ajustes,
    ticket_ciclo,
    ramas,
    perfil,
    evaluacion,
    version,
    decision,
    artefacto,
    memoria,
    cerrojos,
    grafica,
)
from .ordenes.comun import _caller, _pleno_for, _profile
from .ordenes.registro import Registro
from .ordenes.sesion import cmd_tui


def _utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass


def _command_name(args: argparse.Namespace) -> str:
    """The command as ``core.caller`` names it: ``ticket approve``, ``rc pair``, ``piloto pleno off``..."""
    command = str(getattr(args, "command", "") or "")
    action = str(getattr(args, "action", "") or "")
    if command == "rc":
        return f"rc {action or 'start'}"
    if command == "piloto":
        state = getattr(args, "state", None)
        if state == "pleno":
            return "piloto pleno" + (f" {args.pleno_action}" if getattr(args, "pleno_action", None) else "")
        return "piloto"
    return f"{command} {action}".strip()


def _person_only(args: argparse.Namespace) -> str | None:
    """What closes, approves, integrates or deletes is the person's: why this caller may not, or None."""
    from .core import caller

    name = _command_name(args)
    if name == "piloto" and not getattr(args, "state", None):
        return None                 # only reading it
    if name == "piloto pleno resumen":
        return None                 # only reading what was done
    if caller._base(name) not in caller.PERSON_ONLY:
        return None
    from .adapters.base import MAESTRO_ONLY

    who = _caller(args)
    if name in MAESTRO_ONLY and who == caller.MAESTRO:
        return None                 # the Maestro's, with its own conditions (core/autopilot.may_accept)
    return caller.refusal(name, who, pleno=_pleno_for(args, who) is not None)


#: commands that write their own, more detailed, line in the trail of full power
_OWN_TRAIL = ("ticket integrate", "decision answer", "ticket budget")


def _pleno_trail(args: argparse.Namespace) -> str | None:
    """Every command of ``PERSON_ONLY`` the Maestro runs with full power is written in its trail before it runs.
    Returns why it may not run (the trail could not be written), or None."""
    from .core import caller, pleno

    name = _command_name(args)
    if caller._base(name) not in caller.PERSON_ONLY or name in _OWN_TRAIL or name.startswith("piloto"):
        return None
    who = _caller(args)
    grant = _pleno_for(args, who)
    if grant is None:
        return None
    shown = " ".join(str(a) for a in (getattr(args, "_argv", None) or [name]))
    try:
        pleno.record(_profile(args).state_dir, grant, "orden", f"orq {shown}"[:300],
                     motivo=str(getattr(args, "reason", "") or getattr(args, "note", "") or getattr(args, "motivo", "") or ""),
                     ticket=str(getattr(args, "id", "") or "").upper())
    except pleno.TrailError as exc:
        return str(exc)
    return None


# -- parser --------------------------------------------------------------

#: cada módulo de ordenes/ con órdenes. Una orden nueva se declara en el suyo; aquí solo se añade una familia nueva
FAMILIAS = (
    diagnostico,
    permisos,
    sesion,
    trabajo,
    remoto,
    estado,
    ticket_crear,
    ticket_ver,
    ticket_ajustes,
    ticket_ciclo,
    ramas,
    perfil,
    evaluacion,
    version,
    decision,
    artefacto,
    memoria,
    cerrojos,
    grafica,
)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    # SUPPRESS: a subcommand must not reset to None a -C given before it (`orq -C X status`)
    common.add_argument("-C", "--project", default=argparse.SUPPRESS,
                        help="carpeta del proyecto (por defecto, la actual)")

    p = argparse.ArgumentParser(prog="orq", parents=[common],
                                description="Orquestador de agentes de varios laboratorios de IA.")
    p.add_argument("--version", action="version", version=f"orq {__version__}")
    p.add_argument("--maestro", help="motor:modelo[@esfuerzo] del Maestro, o 'none' para trabajar sin él")
    p.add_argument("--new", action="store_true", help="empieza una conversación nueva con el Maestro")
    p.add_argument("-r", "--resume", nargs="?", const="", metavar="ID",
                   help="abre una conversación anterior; sin id, las lista para elegir")
    p.add_argument("-c", "--continue", dest="keep", action="store_true",
                   help="sigue la última conversación (es lo que orq hace por defecto)")
    p.add_argument("--rc", action="store_true",
                   help="conecta esta sesión a tu relé para manejarla también desde el teléfono (ver orq rc)")
    sub = p.add_subparsers(dest="command")

    registro = Registro()
    for familia in FAMILIAS:
        familia.registrar(registro)
    registro.declarar(sub, common)
    return p


def main(argv: list[str] | None = None) -> int:
    _utf8()
    parser = build_parser()
    words = list(argv if argv is not None else sys.argv[1:])
    order = None
    if words[:2] == ["lock", "run"] and "--" in words:
        # the command of `orq lock run` is its own: none of its options is orq's. Only written like this, which is
        # what the permission rules look for (core/lanzamiento.py)
        at = words.index("--")
        words, order = words[:at], words[at + 1:]
    args = parser.parse_args(words)
    args.order = order
    func = getattr(args, "func", None)
    try:
        if func is None:
            return cmd_tui(args)
        refused = _person_only(args)
        if refused:
            print(f"Error: {refused}", file=sys.stderr)
            return 2
        args._argv = [a for a in (argv if argv is not None else sys.argv[1:])]
        unwritten = _pleno_trail(args)
        if unwritten:
            print(f"Error: {unwritten}", file=sys.stderr)
            return 2
        return func(args)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except PermissionError as exc:
        print(f"Error: sin acceso a {exc.filename or 'los datos de orq'}. Si esto ocurre dentro de un agente, "
              f"su entorno aislado no ve {paths.data_dir()}.", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
