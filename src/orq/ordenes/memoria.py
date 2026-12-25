"""instructions, sessions y memory: lo que el Maestro lee y recuerda."""

from __future__ import annotations

import argparse
import sys
import time

from .comun import _profile
from .registro import Registro


def cmd_instructions(args: argparse.Namespace) -> int:
    """Print the Maestro's instructions, so any session can act as one (for example from a phone)."""
    from ..core.maestro import build_instructions

    print(build_instructions(_profile(args), external=True))
    return 0


def cmd_sessions(args: argparse.Namespace) -> int:
    """The project's conversations with the Maestro: list them, read one, rename it."""
    from ..core.conversations import ConversationStore, adopt_legacy
    from ..core.mailbox import MailboxError
    from ..core.maestro import describe

    profile = _profile(args)
    store = ConversationStore(profile.state_dir / "conversations")
    # A project last used with an older orq has its conversation in the old form: bring it over.
    adopt_legacy(store, profile.load_session(), profile.state_dir / "logs" / "events.jsonl")
    action = args.action or "list"
    try:
        if action == "list":
            talks = store.list()
            if not talks:
                print("  (ninguna conversación todavía: abre `orq` y escribe)")
                return 0
            current = store.current()
            for talk in talks:
                print(("* " if current and talk.id == current.id else "  ") + describe(talk))
            print("`orq --resume <id>` abre una; `orq --resume` las lista para elegir; `orq --new` empieza otra.")
            return 0
        if action == "show":
            talk = store.get(args.id)
            print(f"{talk.id} · {talk.shown_title()} · {talk.messages} mensajes")
            for index, stretch in enumerate(talk.stretches, start=1):
                when = time.strftime("%d-%m %H:%M", time.localtime(stretch.started))
                print(f"  tramo {index}: {when} {stretch.label()} ({stretch.origin}) sesión {stretch.session_id or '-'}")
            if talk.handoff:
                print(f"\nÚltimo resumen de relevo (de {talk.handoff_from}):\n{talk.handoff}")
            print()
            print(store.text(talk.id, chars=args.chars) or "(sin mensajes)")
            return 0
        if action == "rename":
            talk = store.get(args.id)
            talk.title = " ".join(args.title)
            store.save(talk)
            print(f"{talk.id}: {talk.title}")
            return 0
    except MailboxError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 2


def cmd_memory(args: argparse.Namespace) -> int:
    """What orq remembers about the project between conversations."""
    from ..core import memory

    profile = _profile(args)
    action = args.action or "show"
    if action == "path":
        print(profile.memory_path())
        return 0
    if action == "add":
        number, new = memory.add(profile, " ".join(args.text))
        print(f"Hecho {number} {'guardado' if new else 'ya estaba'} en la memoria de {profile.name}.")
        return 0
    if action in ("rm", "remove"):
        gone = memory.remove(profile, args.number)
        print(f"Quitado: {gone}")
        return 0
    facts = memory.entries(profile)
    if not facts:
        print(f"  (la memoria de {profile.name} está vacía; se llena con `orq memory add \"...\"` o con /init en la interfaz)")
    for index, fact in enumerate(facts, start=1):
        print(f"  {index:>2}. {fact}")
    print(f"Archivo: {profile.memory_path()}")
    return 0


def _args_instructions(sub, common: argparse.ArgumentParser) -> None:
    sub.add_parser("instructions", parents=[common],
                   help="instrucciones del Maestro, para usar otra sesión como Maestro").set_defaults(func=cmd_instructions)


def _args_sessions(sub, common: argparse.ArgumentParser) -> None:
    ss = sub.add_parser("sessions", parents=[common], help="conversaciones con el Maestro en este proyecto")
    ssub = ss.add_subparsers(dest="action")
    ssub.add_parser("list", parents=[common])
    sshow = ssub.add_parser("show", parents=[common])
    sshow.add_argument("id")
    sshow.add_argument("--chars", type=int, help="solo lo más reciente, hasta estos caracteres")
    srename = ssub.add_parser("rename", parents=[common])
    srename.add_argument("id")
    srename.add_argument("title", nargs="+")
    ss.set_defaults(func=cmd_sessions)


def _args_memory(sub, common: argparse.ArgumentParser) -> None:
    mem = sub.add_parser("memory", parents=[common], help="lo que orq recuerda del proyecto entre conversaciones")
    msub = mem.add_subparsers(dest="action")
    msub.add_parser("show", parents=[common])
    msub.add_parser("path", parents=[common])
    madd = msub.add_parser("add", parents=[common])
    madd.add_argument("text", nargs="+")
    for name in ("rm", "remove"):
        mrm = msub.add_parser(name, parents=[common])
        mrm.add_argument("number", type=int)
    mem.set_defaults(func=cmd_memory)


def registrar(registro: Registro) -> None:
    registro.orden(230, _args_instructions)
    registro.orden(280, _args_sessions)
    registro.orden(350, _args_memory)
