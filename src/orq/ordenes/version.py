"""novedades, self-update y update: la versión de orq instalada."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .comun import _caller
from .registro import Registro


def cmd_novedades(args: argparse.Namespace) -> int:
    """``orq novedades``: what changed in orq, version by version, as the Maestros are told."""
    from ..core import novedades

    found = novedades.since(args.desde) if args.desde else novedades.entries()
    if not found:
        print("No hay novedades" + (f" desde la {args.desde}." if args.desde else "."))
        return 0
    for entry in found[: None if args.todas or args.desde else 3]:
        print(f"## {entry.version}" + (f" ({entry.date})" if entry.date else ""))
        print(entry.text, end="\n\n")
    return 0


def cmd_self_update(args: argparse.Namespace) -> int:
    """``orq self-update``: reinstall orq from its repository and reopen the sessions that were open."""
    from ..core import selfupdate

    if args.estado:
        last = selfupdate.last_status()
        if not last:
            print("orq no se ha actualizado nunca con orq self-update.")
            return 0
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(last.get("ended") or last.get("started") or 0))
        print(f"Última actualización ({when}): " + ("bien" if last.get("ok") else "no se completó") +
              f", {last.get('from_version')} → {last.get('to_version', '?')} ({last.get('commit', '?')})")
        for note in last.get("notes") or []:
            print(f"  {note}")
        print(f"Registro: {selfupdate.log_file()}")
        return 0
    from ..core import caller

    refused = caller.self_update_refusal(_caller(args))     # before asking uv anything
    if refused:
        print(f"Error: {refused}", file=sys.stderr)
        return 2
    repo = Path(args.desde_repo).resolve() if args.desde_repo else selfupdate.installed_from()
    if repo is None or not (repo / "pyproject.toml").is_file():
        print("No sé desde qué carpeta se instaló orq. Dímelo: orq self-update --desde-repo <carpeta del repositorio>",
              file=sys.stderr)
        return 2
    plan = selfupdate.Plan(repo=str(repo), sessions=selfupdate.open_sessions(), wait_min=args.esperar,
                           now=args.ahora, app=not args.sin_app)
    print(selfupdate.describe(plan))
    if args.dry_run:
        print("\n(--dry-run: no se ha hecho nada)")
        return 0
    try:
        selfupdate.start_worker(plan)
    except selfupdate.Refused as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except (OSError, RuntimeError) as exc:
        print(f"No se pudo empezar: {exc}", file=sys.stderr)
        return 1
    print(f"\nEn marcha, sin ventana. Espera hasta {args.esperar:g} min a que no haya nada trabajando"
          + (" (solo integraciones)" if args.ahora else "") + ".")
    print(f"Registro: {selfupdate.log_file()}")
    if _caller(args) == "maestro":
        print("Al terminar te llega un mensaje con el resultado (se reabre tu sesión): no lo esperes ni lo consultes, "
              "termina tu turno ahora.")
    else:
        print("Al terminar: orq self-update --estado. Cada Maestro se entera de lo nuevo en su siguiente mensaje.")
    return 0


def install_source() -> tuple[str | None, bool]:
    """Where this orq was installed from (a folder, or a git URL) and whether it runs that folder's code
    directly (an editable install), as the installer recorded it."""
    from importlib import metadata
    from urllib.parse import urlparse
    from urllib.request import url2pathname

    try:
        raw = metadata.distribution("orq").read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        raw = None
    if not raw:
        return None, False
    try:
        info = json.loads(raw)
    except ValueError:
        return None, False
    url = str(info.get("url") or "")
    editable = bool((info.get("dir_info") or {}).get("editable"))
    if url.startswith("file:"):
        return url2pathname(urlparse(url).path), editable
    vcs = info.get("vcs_info") or {}
    if vcs.get("vcs") == "git":
        source = "git+" + url + (f"@{vcs['requested_revision']}" if vcs.get("requested_revision") else "")
        if info.get("subdirectory"):
            source += f"#subdirectory={info['subdirectory']}"
        return source, editable
    return url or None, editable


def cmd_update(args: argparse.Namespace) -> int:
    """Bring this orq up to date with its source, also while another orq is working.

    `uv tool install --reinstall` rebuilds the whole environment and, on Windows, fails half way when an
    orq is running (its interpreter cannot be deleted), leaving the command without its package. This
    replaces only the package inside the environment orq already runs from."""
    import shutil
    import subprocess

    from ..core import caller

    refused = caller.self_update_refusal(_caller(args))
    if refused:
        print(f"Error: {refused}", file=sys.stderr)
        return 2
    source, editable = install_source()
    source = args.source or source
    if editable and not args.source:
        print(f"Este orq ejecuta directamente el código de {source}: ya está al día.")
        return 0
    if not source:
        raise SystemExit("no sé de dónde se instaló orq: dilo con --from <carpeta del código o git+https://...>")
    if not args.source and Path(source).is_file():
        raise SystemExit(f"orq se instaló desde el archivo {source}: reinstalarlo no lo cambia. Indica el código nuevo "
                         "con --from <carpeta del código o git+https://...>")
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("hace falta `uv` en el PATH para actualizar")
    command = [uv, "pip", "install", "--python", sys.executable, "--reinstall-package", "orq", source]
    print("Actualizando orq desde " + source)
    done = subprocess.run(command)
    if done.returncode != 0:
        print("No se pudo actualizar; el orq instalado sigue como estaba.", file=sys.stderr)
        return done.returncode
    print("Hecho. Un orq que ya estuviera abierto sigue con el código anterior hasta que lo cierres y lo abras.")
    return 0


def _args_novedades(sub, common: argparse.ArgumentParser) -> None:
    nv = sub.add_parser("novedades", parents=[common], help="qué cambió en orq, versión a versión")
    nv.add_argument("--desde", metavar="VERSION", help="solo lo posterior a esta versión")
    nv.add_argument("--todas", action="store_true", help="todas las versiones, no solo las tres últimas")
    nv.set_defaults(func=cmd_novedades)


def _args_self_update(sub, common: argparse.ArgumentParser) -> None:
    su = sub.add_parser("self-update", parents=[common],
                        help="reinstala orq desde su repositorio y reabre las sesiones que estaban abiertas")
    su.add_argument("--esperar", type=float, default=120.0, metavar="MIN",
                    help="minutos que espera a que no haya nada trabajando (por defecto 120)")
    su.add_argument("--ahora", action="store_true", help="no espera a los agentes; a una integración sí")
    su.add_argument("--dry-run", action="store_true", help="dice qué haría, sin hacerlo")
    su.add_argument("--sin-app", action="store_true", help="no publica la app aunque haya una más nueva construida")
    su.add_argument("--desde-repo", metavar="CARPETA", help="el repositorio de orq (por defecto, de donde se instaló)")
    su.add_argument("--estado", action="store_true", help="cómo terminó la última actualización")
    su.set_defaults(func=cmd_self_update)


def _args_update(sub, common: argparse.ArgumentParser) -> None:
    up = sub.add_parser("update", help="pone al día este orq desde su código, aunque haya otro orq trabajando")
    up.add_argument("--from", dest="source", help="carpeta del código o git+https://... (por defecto, de donde se instaló)")
    up.set_defaults(func=cmd_update)


def registrar(registro: Registro) -> None:
    registro.orden(200, _args_novedades)
    registro.orden(210, _args_self_update)
    registro.orden(290, _args_update)
