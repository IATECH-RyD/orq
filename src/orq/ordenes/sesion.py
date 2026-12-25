"""La interfaz (orq sin órdenes), ask y say: hablar con un agente o con el Maestro."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .. import paths
from ..config import MaestroSpec
from ..core import models as M
from .comun import ConsolePrinter, _caller, _holder_kind, _interface_open, _profile, _rc_setup_help, _stdin_text
from .registro import Registro


def cmd_tui(args: argparse.Namespace) -> int:
    try:
        from ..tui.app import run_app
    except ImportError as exc:
        print(f"No se pudo cargar la interfaz: {exc}", file=sys.stderr)
        return 1
    from ..core.lock import InstanceLock

    profile = _profile(args)
    maestro = None
    explicit_none = False
    if args.maestro:
        maestro = MaestroSpec.parse(args.maestro)
        explicit_none = maestro is None
    lock = InstanceLock(profile.state_dir / "orq.lock")
    other = lock.acquire()
    if other is not None:
        print(f"orq ya está abierto para este proyecto (proceso {other}). Usa esa ventana o ciérrala primero: "
              f"dos a la vez lanzarían el mismo ticket dos veces.", file=sys.stderr)
        return 1
    resume = None
    if args.resume is not None:
        from ..core.conversations import ConversationStore
        from ..tui.app import PICK

        resume = args.resume.upper() if args.resume else PICK
        known = ConversationStore(profile.state_dir / "conversations").ids()
        if resume != PICK and resume not in known:
            lock.release()
            print(f"No existe la conversación {args.resume} en este proyecto. "
                  + (f"Hay: {', '.join(known)}. " if known else "Todavía no hay ninguna. ")
                  + "`orq sessions` las lista.", file=sys.stderr)
            return 1
    remote = None
    if getattr(args, "rc", False):
        from ..config import load_rc

        remote = load_rc()
        if not remote.active:
            lock.release()
            print(_rc_setup_help(), file=sys.stderr)
            return 2
    try:
        return run_app(profile, maestro=maestro, no_maestro=explicit_none, fresh=args.new, resume=resume, rc=remote)
    finally:
        lock.release()


def cmd_ask(args: argparse.Namespace) -> int:
    from ..adapters import RunSpec
    from ..adapters.base import MODE_AUTHOR, MODE_READONLY
    from ..core.hub import Hub, LaunchRefused

    spec_in = MaestroSpec.parse(args.agent)
    if spec_in is None:
        raise SystemExit("usa --agent motor:modelo[@esfuerzo]")
    prompt = " ".join(args.prompt) if args.prompt else _stdin_text()
    schema = json.loads(Path(args.schema).read_text(encoding="utf-8")) if args.schema else None

    async def go() -> int:
        profile = _profile(args)
        hub = Hub(profile)
        hub.subscribe(ConsolePrinter(verbose=args.verbose))
        spec = RunSpec(
            agent_id=hub.new_agent_id("ask"), engine=spec_in.engine, model=spec_in.model, effort=spec_in.effort,
            cwd=Path(args.cwd).resolve() if args.cwd else profile.root, role="ask",
            mode=MODE_AUTHOR if args.write else MODE_READONLY,
            max_turns=args.max_turns, max_budget_usd=args.max_budget, timeout_s=args.timeout, json_schema=schema,
        )
        hook, hook_name = None, ""
        if spec.engine == "agy":            # what keeps it reading, or its writes inside: without it, it does not run
            from ..core import agy_hook

            hook, hook_name, why = agy_hook.install_ask(spec.cwd, hub.state_dir, spec)
            if hook is None:
                print(f"No arrancó: no se pudo poner el hook de orq que limita a agy; {why}", file=sys.stderr)
                return 1
            spec.read_hook = spec.mode == MODE_READONLY
        try:
            try:
                run = await hub.spawn(spec, prompt)
            except LaunchRefused as exc:
                print(f"No arrancó: {exc}", file=sys.stderr)
                return 1
            try:
                outcome = await run.wait()
            except (KeyboardInterrupt, asyncio.CancelledError):
                await run.stop("detenido")
                return 130
        finally:
            if hook is not None:
                agy_hook.drop_ask(hook, hook_name)
        await asyncio.sleep(0)   # let the accounting task finish
        if outcome.structured is not None:
            print(json.dumps(outcome.structured, indent=2, ensure_ascii=False))
        if not outcome.ok:
            print(f"Error: {outcome.error}", file=sys.stderr)
        return 0 if outcome.ok else 1

    return asyncio.run(go())


def cmd_say(args: argparse.Namespace) -> int:
    """One message to the Maestro without opening the interface; the conversation is kept."""
    from ..core.hub import Hub, LaunchRefused
    from ..core.maestro import MaestroSession
    from ..core.mailbox import MailboxError

    async def go() -> int:
        profile = _profile(args)
        text = None
        if getattr(args, "to", None) or (_interface_open(profile) and _holder_kind(profile) != "work"):
            # another session, or this project's own session already open: its inbox (core/eventos.py)
            from ..core import eventos
            from ..rc import projects

            if args.to:
                wanted = args.to.strip().lower()
                found = [s for s in projects.running() if s[0].lower() == wanted or
                         (wanted in ("home", "inicio") and s[2].name == paths.state_dir(projects.home()).name)]
                if not found:
                    names = ", ".join(n for n, _, _ in projects.running()) or "ninguna"
                    print(f"No hay ninguna sesión abierta llamada «{args.to}». Abiertas: {names}.", file=sys.stderr)
                    return 1
                target = found[0][2]
            else:
                target = profile.state_dir
            text = _stdin_text() if args.message == ["-"] else " ".join(args.message)
            if not text.strip():
                print("El mensaje está vacío.", file=sys.stderr)
                return 2
            who = _caller(args)
            sender = f"el Maestro de {profile.name}" if who == "maestro" else (f"{profile.name}" if args.to else "la persona")
            eventos.post(target, text, sender)
            print(f"Dejado en el buzón de {target.name.rsplit('-', 1)[0]}: su Maestro lo lee en cuanto la sesión lo recoja "
                  f"(unos segundos).")
            return 0
        spec = MaestroSpec.parse(args.maestro) if args.maestro else profile.maestro
        if text is not None:
            return 0
        if spec is None:
            label = (profile.load_session().get("maestro") or {}).get("label")
            spec = MaestroSpec.parse(label) if label else None
        if spec is None:
            print("No hay Maestro elegido para este proyecto. Indícalo con --maestro motor:modelo@esfuerzo.", file=sys.stderr)
            return 2
        hub = Hub(profile)
        hub.subscribe(ConsolePrinter(verbose=args.verbose))
        try:
            session = MaestroSession(hub, spec, resume=not args.new, conversation=args.resume.upper() if args.resume else None)
        except MailboxError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        session.remember()
        try:
            text = _stdin_text() if args.message == ["-"] else " ".join(args.message)
            if not text.strip():
                print("El mensaje está vacío.", file=sys.stderr)
                return 2
            await session.send(text)
            assert session.run is not None
            await session.run.wait_turn()
        except LaunchRefused as exc:
            print(f"El Maestro no arrancó: {exc}", file=sys.stderr)
            return 1
        finally:
            await session.close()
            await hub.stop_all()
        print(f"(conversación {session.conversation.id}; sigue con `orq say` o ábrela con `orq --resume {session.conversation.id}`)")
        queued = [t for t in hub.mailbox.list() if t.state == M.QUEUED]
        if queued and not _interface_open(profile):
            print("Tickets en cola: " + ", ".join(t.id for t in queued) + ". Abre `orq` para que se ejecuten, o usa `orq run <id>`.")
        return 0

    return asyncio.run(go())


def _args_ask(sub, common: argparse.ArgumentParser) -> None:
    a = sub.add_parser("ask", parents=[common], help="lanza un agente con un mensaje y muestra lo que hace")
    a.add_argument("prompt", nargs="*")
    a.add_argument("--agent", required=True, help="motor:modelo[@esfuerzo]")
    a.add_argument("--write", action="store_true", help="permite editar archivos (por defecto, solo lectura)")
    a.add_argument("--cwd", help="carpeta donde trabaja")
    a.add_argument("--schema", help="archivo con un JSON Schema para la respuesta")
    a.add_argument("--max-turns", type=int)
    a.add_argument("--max-budget", type=float)
    a.add_argument("--timeout", type=float, default=3600, help="segundos como máximo (3600 por defecto)")
    a.add_argument("-v", "--verbose", action="store_true")
    a.set_defaults(func=cmd_ask)


def _args_say(sub, common: argparse.ArgumentParser) -> None:
    y = sub.add_parser("say", parents=[common], help="un mensaje al Maestro sin abrir la interfaz")
    y.add_argument("message", nargs="+", help="el mensaje, o - para leerlo de la entrada estándar")
    y.add_argument("--maestro", help="motor:modelo[@esfuerzo]; por defecto, el último usado en el proyecto")
    y.add_argument("--new", action="store_true", help="empieza una conversación nueva")
    y.add_argument("-r", "--resume", metavar="ID", help="sigue esa conversación en vez de la última")
    y.add_argument("-v", "--verbose", action="store_true")
    y.add_argument("--to", metavar="SESIÓN",
                   help="al Maestro de otra sesión abierta (su nombre, o home): va a su buzón y lo lee en segundos")
    y.set_defaults(func=cmd_say)


def registrar(registro: Registro) -> None:
    registro.orden(60, _args_ask)
    registro.orden(70, _args_say)
