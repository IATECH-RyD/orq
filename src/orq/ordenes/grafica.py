"""gpu y comfy: la tarjeta gráfica y ComfyUI."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .comun import _profile
from .registro import Registro


def cmd_gpu(args: argparse.Namespace) -> int:
    """Who uses the graphics card, and taking it or giving it back (also for sessions outside orq)."""
    from ..core import gpu

    profile = _profile(args)
    gpu.watch(profile.gpu.watch)
    action = args.action or "status"
    if action == "status":
        current = gpu.state()
        print("Tarjeta gráfica:")
        for line in current.lines():
            print("  " + line)
        free, why = gpu.can_use(getattr(args, "by", None) or f"{gpu.ORQ} {profile.name}", int(profile.gpu.need_gb * 1024), current)
        print("Un modelo local podría arrancar ahora." if free else f"Un modelo local esperaría: {why}.")
        return 0
    if action == "reserve":
        if args.wait:
            # Ask for it: whoever holds it (ComfyUI, a local model) finishes its current piece and lets go.
            gpu.request(args.by, args.purpose or "")
            deadline = time.time() + (args.timeout_min or 90) * 60
            told = ""
            try:
                while True:
                    current = gpu.read_lease()
                    if current is None or current.holder == args.by:
                        break
                    if current.describe() != told:
                        told = current.describe()
                        print(f"Pedida; espera a que la suelte {told}.", flush=True)
                    if time.time() > deadline:
                        print("Tiempo de espera agotado; la petición se retira.", file=sys.stderr)
                        return 2
                    time.sleep(3)
                    gpu.clear_cache()
                ok, how = gpu.reserve(args.by, args.purpose or "", args.minutes, unity_agreed=args.unity_agreed)
            finally:
                gpu.withdraw(args.by)
        else:
            ok, how = gpu.reserve(args.by, args.purpose or "", args.minutes, unity_agreed=args.unity_agreed, force=args.force)
        print(("Tarjeta " + how) if ok else f"No se pudo: {how}. Usa --wait para pedirla y esperar, o --force.",
              file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if action == "release":
        done = gpu.release(args.by)
        print("Reserva devuelta." if done else "No había ninguna reserva" + (f" de {args.by}" if args.by else "") + ".")
        if args.unload:
            freed = gpu.unload_local_models()
            print("Descargados de la tarjeta: " + (", ".join(freed) if freed else "nada"))
        return 0
    if action == "wait":
        deadline = time.time() + args.timeout_min * 60 if args.timeout_min else None
        holder = args.by or f"{gpu.ORQ} {profile.name}"
        need = int(profile.gpu.need_gb * 1024) if args.memory else 0
        told = ""
        while True:
            gpu.clear_cache()
            free, why = gpu.can_use(holder, need)
            if free:
                print("Tarjeta libre.")
                return 0
            if why != told:
                print(f"Esperando: {why}", flush=True)
                told = why
            if deadline and time.time() > deadline:
                print("Tiempo de espera agotado.", file=sys.stderr)
                return 2
            time.sleep(5)
    return 2


def cmd_comfy(args: argparse.Namespace) -> int:
    """Start or stop the local ComfyUI server, respecting the graphics card."""
    from ..core import comfy

    profile = _profile(args)
    info = comfy.ComfyInfo(Path(profile.comfy.path), profile.comfy.port)
    action = args.action or "status"
    if action == "start":
        ok, how = comfy.start(info, unity_agreed=args.unity_agreed)
        print(how, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if action == "stop":
        print(comfy.stop(info))
        return 0
    stats = comfy.answering(info)
    if not stats:
        print(f"ComfyUI no responde en {info.url}. `orq comfy start` lo arranca cuando la tarjeta esté libre.")
        return 1
    system = stats.get("system", {})
    print(f"ComfyUI {system.get('comfyui_version', '?')} en {info.url}, Python {str(system.get('python_version', '?')).split()[0]}")
    for device in stats.get("devices", []):
        print(f"  {device.get('name')}: {device.get('vram_free', 0) / 2**30:.1f} de {device.get('vram_total', 0) / 2**30:.1f} GB libres")
    return 0


def _args_gpu(sub, common: argparse.ArgumentParser) -> None:
    g = sub.add_parser("gpu", parents=[common], help="quién usa la tarjeta gráfica; reservarla y devolverla")
    gsub = g.add_subparsers(dest="action")
    gs = gsub.add_parser("status", parents=[common])
    gs.add_argument("--by", help="desde el punto de vista de quién (por defecto, orq de este proyecto)")
    gr = gsub.add_parser("reserve", parents=[common], help="reserva la tarjeta: los modelos locales de orq esperan")
    gr.add_argument("--by", required=True, help="quién la reserva, por ejemplo mi-proyecto o comfyui")
    gr.add_argument("--for", dest="purpose", help="para qué")
    gr.add_argument("--minutes", type=float, help="caduca sola tras estos minutos")
    gr.add_argument("--unity-agreed", action="store_true",
                    help="quien usa Unity aceptó dejarlo quieto: Unity abierto no cuenta como ocupado")
    gr.add_argument("--force", action="store_true", help="quita la reserva de otro")
    gr.add_argument("--wait", action="store_true",
                    help="la pide y espera a que quien la tenga (ComfyUI, un modelo local) acabe lo que hace y la suelte")
    gr.add_argument("--timeout-min", type=float, help="con --wait: deja de esperar tras estos minutos (90)")
    gl = gsub.add_parser("release", parents=[common], help="devuelve la reserva")
    gl.add_argument("--by", help="solo si es de este; sin él, la quita sea de quien sea")
    gl.add_argument("--unload", action="store_true", help="además descarga de la tarjeta los modelos de Ollama")
    gw = gsub.add_parser("wait", parents=[common], help="espera a que la tarjeta quede libre")
    gw.add_argument("--by", help="para quién (su propia reserva no cuenta como ocupada)")
    gw.add_argument("--memory", action="store_true", help="exige además la memoria libre que pide un modelo local")
    gw.add_argument("--timeout-min", type=float)
    g.set_defaults(func=cmd_gpu)


def _args_comfy(sub, common: argparse.ArgumentParser) -> None:
    c = sub.add_parser("comfy", parents=[common], help="arranca o para ComfyUI respetando la tarjeta gráfica")
    csub = c.add_subparsers(dest="action")
    csub.add_parser("status", parents=[common])
    cs = csub.add_parser("start", parents=[common])
    cs.add_argument("--unity-agreed", action="store_true", help="quien usa Unity aceptó dejarlo quieto")
    csub.add_parser("stop", parents=[common])
    c.set_defaults(func=cmd_comfy)


def registrar(registro: Registro) -> None:
    registro.orden(360, _args_gpu)
    registro.orden(370, _args_comfy)
