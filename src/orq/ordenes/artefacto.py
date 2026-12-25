"""artefacto: lo que se deja a la persona para leer o mirar."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .. import paths
from .comun import _caller, _other_project, _profile
from .registro import Registro


def _artefact_line(a) -> str:
    """``A-003  Plan de implementación v02  · el Maestro, 11/12 10:20 · 2 archivos, 48 kB``"""
    from ..core import caller

    size = sum(int(f.get("bytes") or 0) for f in a.files)
    amount = f"{size / 1024:.0f} kB" if size >= 1024 else f"{size} B"
    whom = "el Maestro" if a.by == caller.MAESTRO else "la persona"
    count = "1 archivo" if len(a.files) == 1 else f"{len(a.files)} archivos"
    return f"{a.id}  {a.label}  · {whom}, {time.strftime('%d/%m %H:%M', time.localtime(a.created))} · {count}, {amount}"


def cmd_artefacto(args: argparse.Namespace) -> int:
    """What is left for the person to read or look at: publish, list, open, take away (core/artefactos.py)."""
    from ..core import artefactos, caller, deliveries
    from ..core.mailbox import Mailbox

    profile = _profile(args)
    state = profile.state_dir
    try:
        if args.action == "add":
            who = _caller(args)
            if who not in (caller.PERSON, caller.MAESTRO):        # main() already refused it; never by another door
                print(f"Error: {caller.refusal('artefacto add', who)}", file=sys.stderr)
                return 2
            if who == caller.MAESTRO and _other_project(args):
                print("Error: el Maestro de otro proyecto no publica aquí (-C): cada Maestro deja artefactos en su "
                      "propio proyecto.", file=sys.stderr)
                return 2
            from ..core.conversations import ConversationStore

            talks = ConversationStore(state / "conversations")
            current = talks.current() if who == caller.MAESTRO else None
            a = artefactos.publish(state, profile.root, args.paths, args.titulo, note=args.nota or "", by=who,
                                   conversation=current.id if current else "", never_read=profile.never_read)
            said = f"Artefacto publicado: «{a.label}» ({a.id})"
            if current is not None:
                # in the conversation, where the person sees it come and opens it with a touch (relay/web)
                talks.mark(current.id, said, artifact={"id": a.id, "title": a.title, "version": a.version, "name": a.main})
            from ..core import notices, notify

            told = notices.for_artifact(a)
            notify.send(profile, "artifact", told.title, told.text)
            print(f"{a.id} publicado como «{a.label}» ({len(a.files)} archivo{'s' if len(a.files) != 1 else ''}, una "
                  f"copia: lo que la persona lee no cambia aunque cambie el original).")
            print(f"Nómbralo así: «{a.label}». Si necesitas su respuesta: orq decision ask --question \"…\" "
                  f"--artefacto {a.id}")
            return 0
        if args.action == "lista":
            rows = artefactos.index(state, Mailbox(state / "mailbox").list())
            if args.buscar:
                rows = artefactos.search(rows, args.buscar)
            if not rows:
                print("  (ningún artefacto" + (f" con «{args.buscar}»" if args.buscar else "") + ")")
                return 0
            seen: set[str] = set()
            for row in rows[: args.limite]:
                origin = row["origin"]
                when = time.strftime("%d/%m %H:%M", time.localtime(row["at"])) if row["at"] else ""
                size = row["bytes"]
                amount = f"{size / 1024:.0f} kB" if size >= 1024 else f"{size} B"
                if origin["kind"] == "maestro":
                    if origin["id"] not in seen:
                        seen.add(origin["id"])
                        whom = "el Maestro" if origin.get("by") == caller.MAESTRO else "la persona"
                        print(f"  {origin['id']:<6} {row['title']} v{row['version']:02d}  · {whom}, {when}")
                    print(f"         {row['name']}  ({amount})")
                else:
                    print(f"  {origin['id']:<6} {row['title']}  · {row['name']} ({amount}, {when})")
            if len(rows) > args.limite:
                print(f"  … y {len(rows) - args.limite} más (--limite N para ver más, --buscar para acotar)")
            return 0
        if args.action == "ver":
            try:
                a = artefactos.find(state, args.which)
            except artefactos.ArtefactError:
                # a ticket's delivery, by its name (T-012-autor-r0.md) or its words
                rows = [r for r in artefactos.search(artefactos.index(state, Mailbox(state / "mailbox").list()), args.which)
                        if r["origin"]["kind"] == "ticket"]
                if not rows:
                    raise
                path = deliveries.folder(state) / rows[0]["name"]
                print(f"{rows[0]['origin']['id']} · {rows[0]['title']}\n  {path}")
                return _open_artefact(args, path)
            print(_artefact_line(a))
            if a.note:
                print(f"  nota: {a.note}")
            paths = artefactos.files_of(state, a)
            for path in paths:
                print(f"  {path}")
            older = [x for x in artefactos.published(state) if artefactos.fold(x.title) == artefactos.fold(a.title) and x.id != a.id]
            if older:
                print("  otras versiones: " + ", ".join(f"{x.label} ({x.id})" for x in sorted(older, key=lambda x: x.version)))
            return _open_artefact(args, paths[0]) if paths else 0
        if args.action == "quitar":
            a = artefactos.remove(state, args.id)
            print(f"{a.id} («{a.label}») quitado.")
            return 0
    except artefactos.ArtefactError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 2


def _open_artefact(args: argparse.Namespace, path: Path) -> int:
    """Open it as the interface opens a delivery: what is only looked at, with the system's viewer; anything
    else, selected in its folder. Only for the person: the Maestro is told where it is and that is all."""
    from ..core import caller, deliveries

    if args.no_abrir or _caller(args) != caller.PERSON:
        return 0
    error = deliveries.open_with_system(path) if deliveries.opens_by_itself(path) else deliveries.reveal(path)
    if error:
        print(f"No se pudo abrir: {error}", file=sys.stderr)
    return 0


def _args_artefacto(sub, common: argparse.ArgumentParser) -> None:
    ar = sub.add_parser("artefacto", parents=[common],
                        help="lo que se deja a la persona para leer o mirar: publicarlo, buscarlo, abrirlo")
    arsub = ar.add_subparsers(dest="action", required=True)
    aa = arsub.add_parser("add", parents=[common], help="publica una copia de archivos o carpetas para la persona")
    aa.add_argument("paths", nargs="+", metavar="ruta")
    aa.add_argument("--titulo", required=True, help="el nombre con que la persona lo busca, sin versión: orq pone v01, v02…")
    aa.add_argument("--nota", default="", help="para qué es y qué se espera de la persona")
    al = arsub.add_parser("lista", parents=[common], help="todo lo entregado (tickets y Maestro), lo más reciente primero")
    al.add_argument("--buscar", default="", help="por nombre de archivo, título o ticket, sin acentos ni mayúsculas")
    al.add_argument("--limite", type=int, default=60)
    av = arsub.add_parser("ver", parents=[common], help="dice dónde está y lo abre")
    av.add_argument("which", metavar="id_o_titulo")
    av.add_argument("--no-abrir", action="store_true", help="solo decir dónde está")
    aq = arsub.add_parser("quitar", parents=[common], help="quita un artefacto publicado (solo la persona)")
    aq.add_argument("id")
    ar.set_defaults(func=cmd_artefacto)


def registrar(registro: Registro) -> None:
    registro.orden(260, _args_artefacto)
