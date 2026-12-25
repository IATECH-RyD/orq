"""doctor, models, agy-update, quota, usage y notify: qué hay en este ordenador, sus cuotas y lo gastado."""

from __future__ import annotations

import argparse
import asyncio
import time

from .. import __version__, paths
from ..core.catalog import model_tag
from ..core.fleet import fmt_tokens
from ..core.labs import badge
from ..core.models import Ticket
from ..core.quota import QuotaBoard
from .comun import _agent, _caller, _profile, print_quota
from .registro import Registro


def cmd_historial(args: argparse.Namespace) -> int:
    """``orq doctor --historial``: what orq's own records say about the harness, without asking any model."""
    import time

    from ..core import historial

    reports = historial.scan(paths.data_dir() / "state")
    if args.json:
        print(historial.as_json(reports))
        return 0
    text = historial.render(reports)
    print(text, end="")
    if not args.ticket:
        return 0
    # The harness audits itself: a research ticket in this project reads the report and orq's code.
    profile = _profile(args)
    folder = paths.ensure(profile.state_dir / "deliveries")
    report = folder / f"historial-{time.strftime('%Y-%m-%d-%H%M')}.md"
    report.write_text(text, encoding="utf-8")
    from ..core.mailbox import Mailbox

    box = Mailbox(profile.state_dir / "mailbox")
    ticket = Ticket(id=box.next_id("T"), kind="research", title="Auditoría del arnés de orq a partir de su historial",
                    brief=historial.AUDIT_BRIEF.format(report=report), context_files=[str(report)],
                    author=_agent(args.ticket, "auditor del arnés"), created_by=_caller(args))
    box.create(ticket)
    print(f"\nInforme guardado en {report}\n{ticket.id} creado ({ticket.state_label()}): {ticket.title}")
    print("Lo lanza la interfaz de orq si está abierta; si no, ejecútalo con: orq run " + ticket.id)
    return 0


def cmd_costes(args: argparse.Namespace) -> int:
    """``orq doctor --costes``: each Claude run's own cost, recomputed from the session totals saved before."""
    from ..core import costes

    report = costes.recompute(paths.data_dir(), apply=args.aplicar)
    print(costes.render(report, applied=args.aplicar and report.changed), end="")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    if getattr(args, "historial", False):
        return cmd_historial(args)
    if getattr(args, "vivo", False):
        from ..core import salud

        profile = _profile(args)
        print(salud.render(salud.outside_checks(profile.state_dir, profile.name, gates=profile.gates,
                                                integrate_locks=profile.integrate.locks,
                                                integrate_gates=profile.integrate.gates,
                                                per_launch=profile.locks_per_launch, keys=profile.lock_keys)
                           + salud.disk_checks(profile)), end="")
        return 0
    if getattr(args, "costes", False):
        return cmd_costes(args)
    from ..adapters import get_adapter
    from ..adapters.process import run_capture
    from ..core.quota import fetch_agy_quota

    async def go() -> int:
        profile = _profile(args)
        print(f"orq {__version__}")
        print(f"  datos:     {paths.data_dir()}")
        print(f"  proyecto:  {profile.name}  ({profile.root})")
        print(f"  perfil:    {profile.source}")
        print(f"  estado:    {profile.state_dir}")
        print(f"  maestro:   {profile.maestro.label() if profile.maestro else '(se elige al arrancar)'}")
        from ..core import memory as project_memory
        from ..core.conversations import ConversationStore

        talks = ConversationStore(profile.state_dir / "conversations").list()
        print(f"  memoria:   {profile.memory_path()}  ({len(project_memory.entries(profile))} hechos)")
        print(f"  charlas:   {len(talks)} conversaciones guardadas" + (f"; la última, {talks[0].id}" if talks else ""))
        tools = "todas las del CLI" if profile.all_tools else "solo las de su papel" + (
            f" más {', '.join(profile.extra_tools)}" if profile.extra_tools else "")
        print(f"  agentes:   herramientas {tools}; MCP de un autor: {profile.mcp}")
        problems = 0
        from ..adapters.ollama import get_json, server_url

        print("Motores:")
        from ..config import QUOTA_ENGINES

        for engine in QUOTA_ENGINES:
            exe = get_adapter(engine).executable()
            if not exe:
                if engine == "codex":
                    print(f"  {engine:<7} no instalado (opcional: OpenAI con una cuenta de ChatGPT)")
                    continue
                print(f"  {engine:<7} NO ENCONTRADO en el PATH")
                problems += 1
                continue
            code, out, err = await run_capture([exe, "--version"], timeout=30)
            version = (out or err).strip().splitlines()[0] if (out or err).strip() else f"código {code}"
            print(f"  {engine:<7} {version:<28} {exe}")
        import shutil

        version = (get_json("/api/version", timeout=1.5) or {}).get("version")
        if version:
            from ..adapters.ollama import is_derived

            names = [m.get("name") for m in (get_json("/api/tags", timeout=1.5) or {}).get("models") or []]
            names = [n for n in names if n and not is_derived(n)]
            window = (f"contexto pedido {profile.local.context}" if profile.local.context
                      else "contexto: el que elija el servidor (ajústalo con [local] context)")
            print(f"  {'ollama':<7} {version:<28} {server_url()}  modelos: {', '.join(names) or 'ninguno'}  ·  {window}")
        else:
            print(f"  {'ollama':<7} {'sin servidor local':<28} {server_url()} no responde (opcional)")
        git = shutil.which("git")
        print(f"  {'git':<7} {'encontrado' if git else 'NO ENCONTRADO':<28} {git or ''}")
        print("Cuotas:")
        board = QuotaBoard()
        data = await fetch_agy_quota()
        if data is not None:
            board.update_agy(data)
        else:
            print("  (agy no devolvió su cuota)")
        print_quota(board)
        return 1 if problems else 0

    return asyncio.run(go())


def cmd_models(args: argparse.Namespace) -> int:
    from ..core.catalog import SIGN_IN, all_choices, signed_out

    choices = asyncio.run(all_choices(refresh=args.refresh))
    no_session = signed_out(choice.engine for choice in choices)
    print("Modelos disponibles (úsalos como motor:modelo@esfuerzo):")
    for choice in choices:
        efforts = ", ".join(choice.efforts) if choice.efforts else "sin niveles"
        mark = f"  · sin sesión: {SIGN_IN[choice.engine]}" if choice.engine in no_session else ""
        print(f"  {badge(choice.lab)} {choice.engine + ':' + choice.model:<34} {choice.label:<26} esfuerzo: {efforts}{mark}")
    print("Laboratorios: [A] Anthropic, [G] Google, [O] OpenAI, [Q] Alibaba (Qwen). "
          "Quien revisa debe ser de otro laboratorio que quien escribe.")
    print("Los modelos de ollama corren en este ordenador: sin cuota y sin que el código salga de aquí.")
    print("codex usa tu cuenta de ChatGPT (codex login); codex:codex es el modelo predeterminado de esa cuenta.")
    return 0


def cmd_agy_update(args: argparse.Namespace) -> int:
    """agy's own updater is off in every agy orq starts (it flashed a terminal window on Windows): this updates
    agy in the open. `orq rc home` also does it once a day."""
    from ..core.catalog import update_agy

    print("Actualizando agy...")
    ok, newer, said = asyncio.run(update_agy())
    print(said if ok else f"No se pudo actualizar agy: {said}")
    if ok and newer:
        print("Los agentes de agy que ya estuvieran trabajando siguen con la versión anterior hasta que terminen.")
    return 0 if ok else 1


def cmd_quota(args: argparse.Namespace) -> int:
    from ..core.quota import fetch_agy_quota
    from ..core.resume import auto_resume

    profile = _profile(args)
    if args.resume:
        profile.save_session(resume_after_quota=args.resume == "on")
    board = QuotaBoard()
    data = asyncio.run(fetch_agy_quota())
    if data is not None:
        board.update_agy(data)
    print("Cuotas:")
    print_quota(board)

    class _Hub:
        pass
    probe = _Hub()
    probe.profile = profile
    print("Reanudación automática al volver la cuota: " + ("encendida" if auto_resume(probe) else "apagada")
          + "  (orq quota --resume on|off)")
    return 0


def cmd_usage(args: argparse.Namespace) -> int:
    from ..core.usage import UsageDB

    profile = _profile(args)
    project = None if args.all else profile.name
    since = time.time() - args.days * 86400
    db = UsageDB()
    rows = db.recent(args.runs, project, since)
    scope = "todos los proyectos" if args.all else f"proyecto {profile.name}"
    print(f"Consumo de los últimos {args.days:g} días, {scope} (tokens leídos/escritos por ejecución):")
    if not rows:
        print("  (sin ejecuciones registradas)")
    for r in reversed(rows):
        when = time.strftime("%d-%m %H:%M", time.localtime(r["ts"]))
        state = "ok" if r["ok"] else (r["end_reason"] or "falló")
        tokens = f"{fmt_tokens(r['input_tokens'] or 0)}/{fmt_tokens(r['output_tokens'] or 0)}"
        print(f"  {when}  {(r['ticket'] or '-'):<8} {badge(r['lab'] or '')} {(r['role'] or ''):<14} "
              f"{model_tag(r['model'] or '', r['effort']):<18} {(r['turns'] or 0):>3} turnos  {tokens:<13} "
              f"${(r['cost_usd'] or 0):>6.2f}  {int(r['duration_s'] or 0):>5}s  {state}")
    totals = db.totals(since, project)
    if totals:
        print("Por modelo:")
        for lab, model, runs, read, written, cost in totals:
            print(f"  {badge(lab or '')} {model_tag(model or ''):<18} {runs:>3} ejecuciones  "
                  f"{fmt_tokens(read)}/{fmt_tokens(written):<8} ${cost:.2f}")
    print("El coste en dólares es el de lista que informa Claude Code; con suscripción es orientativo. agy no informa coste.")
    return 0


def cmd_notify(args: argparse.Namespace) -> int:
    """Say what [notify] would do, and try it."""
    from ..core import notify

    profile = _profile(args)
    spec = profile.notify
    if not spec.active:
        print("Este proyecto no avisa a ningún sitio. Para recibir avisos fuera de la pantalla, en su perfil:\n\n"
              "[notify]\n"
              'url = "https://<tu servidor ntfy>/<tema>"   # un POST al estilo ntfy; o\n'
              'cmd = "<un comando tuyo>"                   # recibe ORQ_NOTIFY_TITLE y ORQ_NOTIFY_BODY; o\n'
              "desktop = true                              # un aviso de Windows en este ordenador\n"
              'events = ["awaiting", "escalated", "failed", "decision"]')
        return 1
    ways = [w for w, on in (("url " + spec.url, spec.url), ("cmd " + spec.cmd, spec.cmd), ("aviso de Windows", spec.desktop)) if on]
    print("Avisa por: " + "; ".join(ways))
    print("Cuándo: " + ", ".join(spec.events))
    errors = notify.deliver(spec, "test", f"orq · {profile.name}: prueba", args.text or "Si lees esto, los avisos de orq llegan.")
    for error in errors:
        print("  no llegó por " + error)
    print("Enviado." if not errors else "Revisa la configuración de [notify].")
    return 1 if errors else 0


def _args_doctor(sub, common: argparse.ArgumentParser) -> None:
    d = sub.add_parser("doctor", parents=[common], help="comprueba motores, rutas y cuotas")
    d.add_argument("--historial", action="store_true",
                   help="revisa los registros de todos los proyectos: permisos denegados, rondas sin avance, bucles...")
    d.add_argument("--json", action="store_true", help="con --historial: todo en JSON")
    d.add_argument("--vivo", action="store_true",
                   help="lo que se ve desde fuera de la sesión: cerrojos ociosos o tomados de más, integraciones atascadas")
    d.add_argument("--costes", action="store_true",
                   help="recalcula el coste de las ejecuciones de Claude guardadas como total de su sesión")
    d.add_argument("--aplicar", action="store_true", help="con --costes: guarda el recálculo (con copia de lo que había)")
    d.add_argument("--ticket", metavar="MOTOR:MODELO@ESFUERZO",
                   help="con --historial: guarda el informe y crea un ticket que audita el arnés de orq con él")
    d.set_defaults(func=cmd_doctor)


def _args_models(sub, common: argparse.ArgumentParser) -> None:
    m = sub.add_parser("models", parents=[common], help="modelos disponibles por motor")
    m.add_argument("--refresh", action="store_true", help="vuelve a consultar a agy")
    m.set_defaults(func=cmd_models)


def _args_agy_update(sub, common: argparse.ArgumentParser) -> None:
    au = sub.add_parser("agy-update", parents=[common],
                        help="actualiza agy (orq le apaga su actualización automática: abría una ventana)")
    au.set_defaults(func=cmd_agy_update)


def _args_quota(sub, common: argparse.ArgumentParser) -> None:
    q = sub.add_parser("quota", parents=[common], help="cuotas de cada cuenta, y si lo que corten se reanuda solo")
    q.add_argument("--resume", choices=["on", "off"], help="enciende o apaga la reanudación automática en este proyecto")
    q.set_defaults(func=cmd_quota)


def _args_usage(sub, common: argparse.ArgumentParser) -> None:
    u = sub.add_parser("usage", parents=[common], help="tokens y coste de cada ejecución")
    u.add_argument("--runs", type=int, default=25, help="cuántas ejecuciones mostrar")
    u.add_argument("--days", type=float, default=7)
    u.add_argument("--all", action="store_true", help="todos los proyectos, no solo este")
    u.set_defaults(func=cmd_usage)


def _args_notify(sub, common: argparse.ArgumentParser) -> None:
    nt = sub.add_parser("notify", parents=[common], help="avisos fuera de la pantalla ([notify]): qué hay configurado y una prueba")
    nt.add_argument("text", nargs="?", help="texto de la prueba")
    nt.set_defaults(func=cmd_notify)


def registrar(registro: Registro) -> None:
    registro.orden(10, _args_doctor)
    registro.orden(20, _args_models)
    registro.orden(30, _args_agy_update)
    registro.orden(40, _args_quota)
    registro.orden(220, _args_usage)
    registro.orden(300, _args_notify)
