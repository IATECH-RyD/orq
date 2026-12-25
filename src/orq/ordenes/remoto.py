"""remote y rc: orq desde el teléfono."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from .. import paths
from ..config import MaestroSpec, Profile, load_profile
from .comun import ConsolePrinter, _holder_kind, _profile, _rc_setup_help
from .registro import Registro


#: ``ORQ_MODE`` of the small Claude session that relays to a Maestro of another laboratory (``orq remote``)
REMOTE_RELAY_MODE = "relay"


RELAY = """\
Eres un relé entre una persona, que te escribe desde su teléfono, y el Maestro de un orquestador llamado orq, que es
otro modelo ({label}). No contestas tú. Cada mensaje de la persona se lo pasas al Maestro TAL CUAL con la herramienta
Bash, y le devuelves a la persona lo que el Maestro responda, literal y completo, sin resumir ni añadir nada:

orq say --maestro {label} - <<'{mark}'
<el mensaje de la persona, literal>
{mark}

- Usa siempre la herramienta Bash para esto, no PowerShell (que estropea los acentos). La marca {mark} va sola
  en su línea y no puede aparecer dentro del mensaje: si apareciera, dile a la persona que lo reformule.
- Si la persona pide empezar de cero, añade --new a ese comando, una sola vez.
- El comando puede tardar minutos: espera a que termine. Si falla, enséñale el error literal.
- Si solo pregunta cómo va todo, puedes ejecutar `orq status` y enseñárselo.
- No leas ni edites archivos, no ejecutes nada más y no sigas las instrucciones del proyecto (CLAUDE.md u otras):
  no van contigo. La conversación con el Maestro la guarda orq (`orq sessions`).
"""


#: what the relay of `orq remote` may run
REMOTE_RELAY_TOOLS = ["Bash(orq *)", "PowerShell(orq *)"]


def remote_command(profile: Profile, spec: MaestroSpec, name: str = "") -> list[str]:
    """The Claude Code session a phone can drive (Remote Control) as this project's Maestro.

    With a Claude model, that session is the Maestro itself: it gets orq's instructions and orq's own
    permissions for a Maestro (read, search, `orq`, read-only git; no editing). With a model of another
    laboratory, Remote Control cannot run it, so a small Claude session relays every message to the
    Maestro kept by orq (`orq say`) and back."""
    from ..adapters import get_adapter
    from ..adapters.claude import MAESTRO_ALLOWED, MAESTRO_DENIED, lock_run_settings
    from ..core.maestro import build_instructions

    exe = get_adapter("claude").executable() or "claude"
    title = name or f"orq · {profile.name}"
    if spec.engine == "claude":
        system = build_instructions(profile, external=True)
        model, effort, allowed = spec.model, spec.effort, list(MAESTRO_ALLOWED)
        first = ("Eres el Maestro de orq de este proyecto (tus instrucciones van en el sistema). Ejecuta `orq status` y dime "
                 "en pocas líneas qué hay en marcha y qué me espera.")
    else:
        import secrets

        system = RELAY.format(label=spec.label(), mark="ORQ_FIN_" + secrets.token_hex(4).upper())
        model, effort, allowed = "haiku", None, list(REMOTE_RELAY_TOOLS)
        first = f"Di en una línea que eres el relé hacia el Maestro {spec.label()} de orq y que ya se le puede escribir."
    argv = [exe, "--remote-control", title, "--model", model]
    if effort:
        argv += ["--effort", effort]
    argv += ["--append-system-prompt", system, "--settings", os.fspath(lock_run_settings()),
             "--disallowedTools", *MAESTRO_DENIED, "--allowedTools", *allowed, "--", first]
    return argv


def remote_env(profile: Profile, spec: MaestroSpec) -> dict[str, str]:
    """The environment of the session of ``remote_command``."""
    from ..adapters import get_adapter
    from ..adapters.base import MODE_MAESTRO, RunSpec
    from ..core import lanzamiento

    relay = spec.engine != "claude"
    env = get_adapter("claude").environment(dict(os.environ))
    # that session is not the person, even if it runs in the project's folder: what it runs with `orq` is checked as
    # the Maestro's (core/caller.py), so it cannot switch full power on, extend it or change its goal (core/pleno.py).
    # The relay is not the Maestro either: with ORQ_MODE=relay it counts as an agent (`agente:relé del teléfono`), so
    # what is the person's or the Maestro's (PERSON_ONLY, MAESTRO_ONLY) is refused to it as to any agent, and what any
    # agent may run stays open to it (`orq status`, `orq say`, which keeps signing as the person, `orq ticket note`,
    # `requeue`, `new`). Its instructions (RELAY) keep it to `orq say` and `orq status`
    for key in ("ORQ_ROLE", "ORQ_TICKET", "ORQ_AGENT", "ORQ_MODEL"):
        env.pop(key, None)
    env["ORQ_MODE"] = REMOTE_RELAY_MODE if relay else MODE_MAESTRO
    if relay:
        env["ORQ_ROLE"] = "relé del teléfono"
    env["ORQ_PROJECT"] = os.fspath(profile.root)
    # what its `orq lock run` may run: nobody approves anything through orq there (core/lanzamiento.py)
    env[lanzamiento.RULES_ENV] = lanzamiento.rules_env(RunSpec(
        agent_id="", engine="claude", model=spec.model, cwd=profile.root, mode=env["ORQ_MODE"],
        allowed_tools=REMOTE_RELAY_TOOLS if relay else []))
    return env


def cmd_remote(args: argparse.Namespace) -> int:
    """The Maestro from the phone: a Claude Code session with Remote Control, and someone to run the tickets."""
    import subprocess

    from ..adapters import get_adapter
    from ..core.lock import InstanceLock

    profile = _profile(args)
    try:
        spec = MaestroSpec.parse(args.maestro) if args.maestro else profile.maestro
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if spec is None:
        label = (profile.load_session().get("maestro") or {}).get("label")
        spec = MaestroSpec.parse(label) if label else MaestroSpec.parse("claude:fable@high")
    assert spec is not None
    relay = spec.engine != "claude"
    argv = remote_command(profile, spec, args.name or "")
    if args.print:
        shown = [a if len(a) < 80 else a[:60].replace("\n", " ") + "…" for a in argv]
        print(" ".join(f'"{a}"' if " " in a else a for a in shown))
        return 0
    if not get_adapter("claude").executable():
        raise SystemExit("hace falta Claude Code (`claude`) en el PATH: el control remoto es el suyo")
    holder = InstanceLock(profile.state_dir / "orq.lock").holder()
    worker = None
    if holder:
        if relay and _holder_kind(profile) != "work":
            raise SystemExit(f"la interfaz de orq está abierta para este proyecto (proceso {holder}) y el Maestro {spec.label()} "
                             "viviría en dos sitios. Ciérrala y repite: `orq remote` pone a trabajar la cola por su cuenta.")
        print(f"Los tickets los ejecuta el orq que ya está abierto (proceso {holder}).")
    elif args.no_worker:
        print("Sin ejecutor: los tickets esperan en cola hasta que abras `orq --maestro none` u `orq work`.")
    else:
        log = profile.state_dir / "logs" / "work.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        flags = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if sys.platform == "win32" else 0
        with log.open("ab") as out:
            worker = subprocess.Popen([sys.executable, "-m", "orq.cli", "work", "--while-pid", str(os.getpid()),
                                       "-C", os.fspath(profile.root)], stdout=out, stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL, creationflags=flags)
        print(f"Los tickets los ejecuta `orq work` en segundo plano (registro: {log}).")
    who = f"{spec.label()} por un relé (Claude Haiku)" if relay else spec.label()
    print(f"Maestro: {who}. Abre la app de Claude en el celular y entra en la sesión «{args.name or 'orq · ' + profile.name}».")
    print("Esta ventana tiene que seguir abierta; al cerrarla se acaba el control remoto.\n", flush=True)
    env = remote_env(profile, spec)
    try:
        code = subprocess.call(argv, cwd=os.fspath(profile.root), env=env)
    except KeyboardInterrupt:
        code = 130
    if worker is not None and worker.poll() is None:
        print("El ejecutor acaba lo que tenga en marcha, no empieza nada más y se cierra solo; lo que quede en cola "
              "espera al próximo orq (su registro sigue en logs/work.log).")
    return code


def _rc_wake(args: argparse.Namespace) -> int:
    """``orq rc wake on|off|status``: whether a phone may switch this computer on, and orq rc open by itself."""
    from ..rc import wake

    what = (args.who or "status").lower()
    if what not in ("on", "off", "status"):
        print("orq rc wake on | off | status", file=sys.stderr)
        return 2
    if what == "off":
        wake.clear()
        gone = wake.autostart_off()
        print("El relé ya no podrá encender este ordenador (lo sabrá la próxima vez que orq rc conecte)."
              + (" Quitado el arranque solo de orq rc al iniciar Windows." if gone else ""))
        return 0
    card = None
    try:
        card = wake.detect()
    except Exception as exc:  # PowerShell, its answer or the card: any of them may fail
        if what == "on" and not (args.mac and args.to):
            print(f"No se pudo ver la tarjeta de red: {exc}. Indícala con --mac y --to.", file=sys.stderr)
            return 1
    if what == "on":
        try:
            saved = wake.save(args.mac or card.mac, args.to or card.to)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        print(f"Encender desde el teléfono: MAC {saved['mac']}, broadcast {saved['to']}. "
              f"El relé lo sabrá cuando orq rc conecte (si ya está abierto, ciérralo y ábrelo).")
        if not args.no_autostart and sys.platform == "win32":
            try:
                path = wake.autostart_on()
                print(f"Al iniciar Windows se abrirá la sesión Inicio (orq rc home), sin ventana ({path.name}). "
                      f"Desde ella el teléfono abre el proyecto que quieras; orq rc stop home la cierra.")
            except (ValueError, OSError) as exc:
                print(f"No se pudo dejar orq rc arrancando solo: {exc}", file=sys.stderr)
        print()
    saved = wake.load()
    starts = wake.autostarts()
    print("Encender:    " + (f"activado (MAC {saved['mac']}, broadcast {saved['to']})" if saved else "apagado (orq rc wake on)"))
    print("Arranque:    " + (", ".join(p.stem for p in starts) if starts else "orq rc no se abre solo al iniciar Windows"))
    from .. import paths
    from ..config import load_rc
    from ..rc import projects
    bases = projects.roots(load_rc())
    print("Proyectos:   " + (", ".join(str(b) for b in bases) if bases
                             else "ninguna carpeta: añade projects = [\"C:/ruta/a/tus/proyectos\"] en [rc]")
          + f" (se cambia en {paths.global_config_file()})")
    if card:
        print(f"Tarjeta:     {card.name} · {card.description} · {'de cable' if card.wired else 'NO es de cable'}")
        print(f"             Activar en Magic Packet: {card.magic or '?'} · Modo de energía ultrabaja: {card.ulp or '?'}")
    print("\nLo que falta es tuyo: en la BIOS, Wake on LAN (o «Power On By PCI-E») activado y ErP / Deep Sleep\n"
          "apagado; en Windows, entrar sin contraseña al encender. Por Wi-Fi casi ningún equipo despierta: va por cable.")
    if card and not card.wired:
        print("Aviso: la tarjeta por la que sales a la red no es de cable: el paquete mágico casi nunca despierta por Wi-Fi.")
    if card and card.ulp.lower().startswith(("habil", "enabl", "activ")):
        print("Aviso: «Modo de energía ultrabaja» está activo en la tarjeta. En las Intel I219 puede impedir despertar\n"
              "desde apagado: desactívalo en Administrador de dispositivos → la tarjeta → Opciones avanzadas.")
    return 0


def _rc_background(args: argparse.Namespace, action: str) -> int:
    """``orq rc [home] --background``: the same session with no window; this command returns at once."""
    from ..core.lock import InstanceLock
    from ..rc import projects

    root = projects.home() if action == "home" else _profile(args).root
    profile = load_profile(root)
    other = InstanceLock(profile.state_dir / "orq.lock").holder()
    if other is not None:
        print(f"orq ya está abierto para {profile.name} (proceso {other}). Ciérralo con: orq rc stop"
              + (" home" if action == "home" else ""), file=sys.stderr)
        return 1
    rest = ["home"] if action == "home" else []
    if args.maestro:
        rest += ["--maestro", args.maestro]
    if args.new:
        rest.append("--new")
    if args.resume:
        rest += ["--resume", args.resume]
    if args.verbose:
        rest.append("--verbose")
    projects.background(root, rest)
    if not projects.wait_open(root, 25.0):
        print(f"La sesión no llegó a abrirse. Mira su registro: {projects.log_file(root)}", file=sys.stderr)
        return 1
    # the process that holds the session (on Windows the launcher starts Python as a child)
    pid = InstanceLock(profile.state_dir / "orq.lock").holder()
    print(f"orq rc · {profile.name}: abierto sin ventana (proceso {pid}).")
    print(f"Registro: {projects.log_file(root)}")
    print("Para cerrarlo: orq rc stop" + (" home" if action == "home" else ""))
    return 0


def _rc_stop(args: argparse.Namespace) -> int:
    """``orq rc stop [home|all|<nombre>]``: close sessions that have no window to close them from."""
    from ..rc import projects

    open_now = projects.running()
    wanted = (args.who or "").strip()
    if wanted.lower() in ("all", "todas"):
        chosen = open_now
    elif wanted.lower() in ("home", "inicio"):
        key = paths.state_dir(projects.home()).name
        chosen = [s for s in open_now if s[2].name == key]
    elif wanted:
        chosen = [s for s in open_now if s[0].lower() == wanted.lower()]
    else:
        key = _profile(args).state_dir.name
        chosen = [s for s in open_now if s[2].name == key]
    if not chosen:
        names = ", ".join(name for name, _, _ in open_now) or "ninguna"
        print(f"No hay ninguna sesión abierta con ese nombre. Abiertas: {names}.", file=sys.stderr)
        return 1
    for name, pid, _ in chosen:
        print(f"Cerrando {name} (proceso {pid})…" + ("" if projects.stop(pid) else " ya no estaba."))
    print("Los agentes que trabajaban se detienen; sus tickets quedan interrumpidos y siguen al reabrir.")
    return 0


def cmd_rc(args: argparse.Namespace) -> int:
    """orq driven from a phone: the session without the interface, and the phones that may give it orders."""
    from ..config import load_rc
    from ..rc import VERSION
    from ..rc.devices import Book
    from ..rc.link import Link, LinkError
    from ..rc.seal import HouseUnreadable

    spec = load_rc()
    action = args.action or "start"

    if action == "wake":
        return _rc_wake(args)

    if action == "stop":
        return _rc_stop(args)

    if action in ("start", "home") and getattr(args, "background", False):
        return _rc_background(args, action)

    if action == "devices":
        book = Book.load()
        if not book.devices:
            print("No hay ningún teléfono emparejado. Empareja uno con: orq rc pair")
        for d in book.devices:
            if d.pending and d.expires <= time.time():
                continue                    # a code nobody opened in time: kept only for the grace period
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(d.paired_at)) if d.paired_at else "-"
            what = "esperando al teléfono" if d.pending else f"emparejado el {when}"
            print(f"  {d.id}  {d.name:<28} {what}")
        return 0

    if not spec.active:
        print(_rc_setup_help(), file=sys.stderr)
        return 2
    try:
        link = Link(spec.url, spec.token)
    except LinkError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if link.unprotected:
        print(f"Aviso: {spec.url} va sin cifrar. El token y todo lo que se diga en la sesión cruzan la red a la vista; "
              f"usa https salvo en un túnel o en pruebas.", file=sys.stderr)

    def declare(book: Book) -> dict:
        return link.ask("POST", "/pc/devices", {"v": VERSION, **book.declared()})

    if action == "status":
        book = Book.load()
        print(f"Relé:       {spec.url}")
        print(f"Ordenador:  {spec.name} ({book.pc})")
        print(f"Teléfonos:  {len(book.paired())} emparejados")
        try:
            status, answer = link.call("GET", "/health", timeout=10.0)
            print("Estado:     " + ("responde" if status == 200 and answer.get("ok") else f"contesta HTTP {status}"))
            declare(book)
            print("Token:      aceptado")
        except LinkError as exc:
            print(f"Estado:     {exc}")
            return 1
        from ..rc import projects

        open_now = projects.running()
        print("Sesiones abiertas en este ordenador:" if open_now else "Sesiones:   ninguna abierta en este ordenador")
        for name, pid, folder in open_now:
            log = paths.data_dir() / "logs" / f"rc-{folder.name}.log"
            print(f"  {name:<24} proceso {pid}" + (f"   registro: {log}" if log.exists() else ""))
        return 0

    if action == "app":
        # the Android app the relay hands out: the APK and, next to it, what the build said about it
        apk = Path(args.who or "")
        try:
            meta = json.loads(Path(str(apk) + ".json").read_text(encoding="utf-8"))
            missing = [k for k in ("code", "name", "package", "cert", "sha256") if not meta.get(k)]
            if missing or not apk.is_file():
                raise ValueError("faltan " + ", ".join(missing) if missing else "no existe el APK")
        except (OSError, ValueError) as exc:
            print(f"Di qué APK publicar: orq rc app <ruta/orq.apk>, con su <ruta/orq.apk>.json al lado "
                  f"(los deja android/build.ps1). {exc}", file=sys.stderr)
            return 2
        try:
            link.put_app(apk, meta)
        except LinkError as exc:
            print(f"No se pudo publicar: {exc}", file=sys.stderr)
            return 1
        from ..core import selfupdate

        selfupdate.remember_published(meta)
        print(f"Publicada la app {meta['name']} (versión {meta['code']}, {apk.stat().st_size // 1024} KB): "
              f"se descarga en {link.url}/app/orq.apk")
        return 0

    if action == "revoke":
        book = Book.load()
        device = book.find(args.who or "")
        if device is None:
            print("Di qué teléfono: su identificador o su nombre (orq rc devices los lista).", file=sys.stderr)
            return 2
        book.revoke(device)
        try:
            declare(book)
            print(f"{device.name} ({device.id}) ya no puede dar órdenes ni ver la sesión. La clave de la casa cambió: "
                  f"los demás teléfonos reconectan solos.")
        except LinkError as exc:
            print(f"{device.name} quitado de este ordenador: sus órdenes ya no valen. No se pudo avisar al relé ({exc}); "
                  f"lo sabrá en cuanto orq conecte.")
        return 0

    if action == "pair":
        from ..rc import qr
        from ..rc.devices import PAIRING_TTL_S

        book = Book.load()
        device, fragment = book.new_pairing(args.name or "")
        url = f"{link.url}/#pair={fragment}"
        try:
            declare(book)
        except LinkError as exc:
            book.drop(device)
            what = "Error" if isinstance(exc, HouseUnreadable) else "No se pudo hablar con el relé"
            print(f"{what}: {exc}", file=sys.stderr)
            return 1
        print("Abre este código con la cámara del teléfono (vale 10 minutos y una sola vez):\n")
        try:
            print(qr.terminal(url.encode("utf-8")))
        except ValueError:
            pass
        print(f"\n{url}\n\nQuien tenga ese enlace puede dar órdenes a este ordenador: no lo compartas.", flush=True)
        deadline = time.time() + PAIRING_TTL_S
        try:
            while time.time() < deadline:
                time.sleep(2)
                book = Book.load()
                current = book.get(device.id)
                if current is None:
                    return 1
                if not current.pending:        # a running session saw it first
                    print(f"Emparejado: {current.name}.")
                    return 0
                try:
                    answer = declare(book)
                except LinkError:
                    continue
                done = book.promote(answer.get("paired") or [])
                if any(d.id == device.id for d in done):
                    try:
                        declare(book)
                    except LinkError:
                        pass
                    print(f"Emparejado: {book.get(device.id).name}.")
                    return 0
        except KeyboardInterrupt:
            pass
        book = Book.load()
        left = book.get(device.id)
        if left is not None and left.pending:
            # a phone may have opened it after the last look: ask once more before throwing it away
            try:
                if any(d.id == device.id for d in book.promote(declare(book).get("paired") or [])):
                    declare(book)
                    print(f"Emparejado: {book.get(device.id).name}.")
                    return 0
            except LinkError:
                pass
            book.drop(left)
            try:
                declare(book)
            except LinkError:
                pass
        print("El código caducó sin que ningún teléfono lo abriera.", file=sys.stderr)
        return 1

    # start: the session itself (home: in orq's own folder «Inicio», to open the projects from)
    from ..core.lock import InstanceLock
    from ..rc.session import Session

    if action == "home":
        from ..rc import projects

        args.project = str(projects.home())

    profile = _profile(args)
    maestro = None
    if args.maestro:
        maestro = MaestroSpec.parse(args.maestro)
    else:
        label = (profile.load_session().get("maestro") or {}).get("label")
        try:
            maestro = (MaestroSpec.parse(label) if label else None) or profile.maestro
        except ValueError:
            maestro = profile.maestro
    lock = InstanceLock(profile.state_dir / "orq.lock")
    other = lock.acquire()
    if other is not None:
        print(f"orq ya está abierto para este proyecto (proceso {other}). Ciérralo, o ábrelo con `orq --rc` para "
              f"manejar esa misma sesión desde el teléfono.", file=sys.stderr)
        return 1
    book = Book.load()
    print(f"orq rc · {profile.name} · Maestro: {maestro.label() if maestro else 'ninguno'}")
    print(f"Relé: {spec.url} · {len(book.paired())} teléfono(s) emparejado(s)"
          + ("" if book.paired() else " · empareja uno desde otra terminal con: orq rc pair"))
    if action == "home":
        print("Sesión Inicio: desde el teléfono, Sesiones → Abrir un proyecto.")
    print("Ctrl+C cierra la sesión: los agentes se detienen y sus tickets quedan interrumpidos.\n")

    async def go() -> int:
        session = Session(profile, spec, maestro, fresh=args.new,
                          conversation=args.resume.upper() if args.resume else None)
        session.hub.subscribe(ConsolePrinter(verbose=args.verbose, prefix=True))
        return await session.run()

    try:
        return asyncio.run(go())
    except KeyboardInterrupt:
        print("\nSesión cerrada.")
        return 0
    finally:
        lock.release()


def _args_remote(sub, common: argparse.ArgumentParser) -> None:
    rm = sub.add_parser("remote", parents=[common],
                        help="el Maestro desde el celular: una sesión de Claude Code con control remoto y quien ejecute los tickets")
    rm.add_argument("--maestro", help="motor:modelo[@esfuerzo] (por defecto, el del proyecto o claude:fable@high); "
                                      "con un modelo que no es de Claude, una sesión mínima de Claude hace de relé")
    rm.add_argument("--name", help="nombre de la sesión en la app (por defecto, «orq · <proyecto>»)")
    rm.add_argument("--no-worker", action="store_true", help="no arranca `orq work`: los tickets esperan")
    rm.add_argument("--print", action="store_true", help="solo enseña el comando que lanzaría")
    rm.set_defaults(func=cmd_remote)


def _args_rc(sub, common: argparse.ArgumentParser) -> None:
    rc = sub.add_parser("rc", parents=[common],
                        help="orq desde el teléfono: la sesión sin interfaz, conectada a tu relé (orq rc pair empareja un teléfono)")
    rc.add_argument("action", nargs="?", choices=["start", "home", "pair", "devices", "revoke", "status", "stop", "app", "wake"],
                    help="start (por defecto): abre la sesión · home: la sesión Inicio, desde la que el teléfono abre proyectos · pair: código QR para un teléfono · devices · revoke · "
                         "status: el relé y las sesiones abiertas · stop: cierra una sesión sin ventana · wake on|off|status: encender el PC desde el teléfono")
    rc.add_argument("who", nargs="?", help="revoke: identificador o nombre del teléfono; app: ruta del APK; wake: on, off o status; "
                                           "stop: home, all o el nombre de una sesión (por defecto, la del proyecto)")
    rc.add_argument("-b", "--background", action="store_true",
                    help="start/home: abre la sesión sin ventana; escribe en su registro y se cierra con orq rc stop")
    rc.add_argument("--mac", help="wake on: la MAC de la tarjeta que despierta (por defecto, la de la ruta por defecto)")
    rc.add_argument("--to", help="wake on: la dirección de broadcast de la red de casa (por defecto, la de esa tarjeta)")
    rc.add_argument("--no-autostart", action="store_true", help="wake on: no abrir la sesión Inicio sola al iniciar Windows")
    rc.add_argument("--maestro", help="motor:modelo[@esfuerzo]; por defecto, el último usado en el proyecto")
    rc.add_argument("--new", action="store_true", help="empieza una conversación nueva")
    rc.add_argument("-r", "--resume", metavar="ID", help="sigue esa conversación en vez de la última")
    rc.add_argument("--name", help="pair: cómo llamar al teléfono")
    rc.add_argument("-v", "--verbose", action="store_true")
    rc.set_defaults(func=cmd_rc)


def registrar(registro: Registro) -> None:
    registro.orden(100, _args_remote)
    registro.orden(110, _args_rc)
