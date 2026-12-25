"""publicar y worktree: la rama del proyecto y las carpetas de trabajo."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from ..core import models as M
from .comun import _by, _caller, _interface_open, _pleno_for, _profile
from .registro import Registro


def cmd_publicar(args: argparse.Namespace) -> int:
    """``orq publicar``: push the project's branch, never forced (core/publicar.py)."""
    from ..core import publicar

    profile = _profile(args)
    who = _caller(args)
    try:
        said = asyncio.run(publicar.publish(profile, caller=who, motivo=args.motivo or "",
                                            pleno=_pleno_for(args, who),
                                            wait_min=(args.timeout_min or 90) if args.wait else 0,
                                            on_wait=lambda why: print(f"En la cola; espera: {why}.", flush=True)))
    except publicar.Refused as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(said)
    return 0


def cmd_worktree(args: argparse.Namespace) -> int:
    """orq's worktrees: list them, or remove one without following its links into the real folders."""
    from ..core import worktrees
    from ..core.mailbox import Mailbox

    profile = _profile(args)
    base = worktrees.base_dir(profile)
    if args.action in (None, "list"):
        found = worktrees.folders(profile)
        if not found:
            print("No hay carpetas de trabajo de orq en este proyecto.")
        box = Mailbox(profile.state_dir / "mailbox")
        for path in found:
            owner = path.name.upper().removesuffix("-RESCATE")
            try:
                t = box.get(owner)
                what = f"{t.state_label()} · {t.title}"
                rescued = (t.explored or {}).get("rescued") or {}
                if path.name.upper() == owner and rescued.get("worktree"):
                    what += " · intento explorado, ya rescatado"
                elif path.name.upper() != owner:
                    what += " · rescate"
            except Exception:
                what = "sin ticket"
            print(f"  {path.name:<14} {what}  ({path})")
        return 0
    if args.action == "remove":
        if not args.id:
            raise SystemExit("falta el ticket: orq worktree remove T-001")
        wanted = args.id.upper()
        # a rescued ticket has two folders (its explored attempt and the rescue): T-001 removes both, and
        # T-001-rescate only the rescue
        names = [wanted] + ([] if wanted.endswith("-RESCATE") else [f"{wanted}-rescate"])
        targets = [b / name for b in worktrees.bases(profile) for name in names]
        targets = [t for t in targets if t.exists()]
        if not targets:
            raise SystemExit(f"no existe {base / wanted}")
        failed = False
        for target in targets:
            if worktrees.of_another(profile.root, target):
                print(f"{target} es de otro repositorio: no se toca", file=sys.stderr)
                failed = True
                continue
            try:
                for line in worktrees.remove(profile.root, target, profile.state_dir):
                    print("  " + line)
            except OSError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                failed = True
        if failed:
            return 1
        print("Hecho. La rama sigue en el repositorio; bórrala con git branch -D si ya no sirve.")
        return 0
    if args.action == "prune":
        from ..core.mailbox import MailboxError
        from ..core.scheduler import claimed_elsewhere

        target = args.into or profile.integrate.branch or worktrees.current_branch(profile.root)
        if not target:
            raise SystemExit("la carpeta del proyecto no está en ninguna rama: di contra cuál comparar con --into")
        box = Mailbox(profile.state_dir / "mailbox")
        busy = claimed_elsewhere(profile.state_dir)
        code, listed = worktrees._git(profile.root, "for-each-ref", "--format=%(refname:short)", "refs/heads/orq/")
        if code != 0:       # what it printed then is git's complaint, not the name of a branch
            raise SystemExit(f"no se pudieron listar las ramas de orq (git salió con código {code}): no se ha borrado "
                             f"nada. {listed}".rstrip())
        branches = [b for b in listed.splitlines() if b.strip() and not b.startswith("orq/integra-")]
        removed = kept = 0
        if not args.dry_run:
            for line in worktrees.retry_leftovers(profile.root, profile.state_dir):
                print("  " + line)

        def place(name: str, branch: str) -> Path:
            """Where that folder is: in either place, or where git has its branch checked out (``dir`` changed twice)."""
            found = [b / name for b in worktrees.bases(profile)
                     if (b / name).exists() and not worktrees.of_another(profile.root, b / name)]
            if found:
                return found[0]
            held = worktrees.folder_of_branch(profile.root, branch)
            return held if held is not None and held.name.upper() == name.upper() else base / name

        def size(folder: Path) -> str:
            if not (args.dry_run and folder.exists()):
                return ""
            return f" ({worktrees.size_text(worktrees.size_bytes(folder))})"

        def drop(folder: Path, branch: str = "") -> bool:
            try:
                worktrees.remove(profile.root, folder, profile.state_dir, branch=branch)
                return True
            except OSError as exc:
                print(f"  {folder.name}: {exc}")
                return False

        def delete(branch: str) -> str:
            """``git branch -D``; empty only when the branch is gone for sure, else what to say of it."""
            worktrees._git(profile.root, "branch", "-D", branch)
            exists = worktrees.branch_exists(profile.root, branch)
            if exists is False:
                return ""
            return (f"no se pudo borrar la rama {branch}" if exists
                    else f"no se pudo comprobar si la rama {branch} se borró")

        # what an integration that was cut left behind: its own folder and branch, never the ticket's
        from ..core import integrate
        for branch in [b for b in listed.splitlines() if b.strip().startswith("orq/integra-")]:
            ticket_id = branch[len("orq/integra-"):].upper()
            try:
                working = box.get(ticket_id).state == M.MERGING and (ticket_id in busy or _interface_open(profile))
            except MailboxError:
                working = False
            if working:
                continue
            folder = place(f"{ticket_id}-integra", branch)
            if args.dry_run:
                print(f"  {ticket_id}: se borrarían los restos de una integración cortada ({branch}){size(folder)}")
                continue
            left = integrate.drop(profile.root, profile.state_dir, folder, branch)
            print(f"  {ticket_id}: " + (f"restos de una integración cortada: {left}" if left
                                        else f"borrados los restos de una integración cortada ({branch})"))
        for branch in branches:
            ticket_id = branch.split("/", 1)[1].upper()
            name = ticket_id
            rescue_branch = ticket_id.endswith("-RESCATE")
            if rescue_branch:
                ticket_id = ticket_id.removesuffix("-RESCATE")
                name = f"{ticket_id}-rescate"
            folder = place(name, branch)
            try:
                ticket = box.get(ticket_id)
            except MailboxError:
                ticket = None
            rescued = ((ticket.explored or {}).get("rescued") or {}) if ticket is not None else {}
            # the explored attempt of a rescued ticket: work that was turned down, never to be integrated. It goes
            # once the ticket is closed (its record stays in the ticket and in orq ranking)
            explored_attempt = (not rescue_branch and rescued.get("branch") == branch)
            if ticket is not None and (ticket.state in M.ACTIVE_STATES or ticket.id in busy or ticket.state == M.QUEUED):
                if not (explored_attempt and ticket.state not in M.ACTIVE_STATES and ticket.id not in busy):
                    print(f"  {ticket_id}: en marcha o en cola; se queda{size(folder)}")
                    kept += 1
                    continue
            if explored_attempt:
                if ticket.state not in M.TERMINAL_STATES:
                    print(f"  {ticket_id}: su intento explorado ({branch}) se borra cuando se cierre el ticket{size(folder)}")
                    kept += 1
                    continue
                if args.dry_run:
                    print(f"  {ticket_id}: intento explorado y rescatado; se borraría su carpeta y la rama "
                          f"{branch}{size(folder)}")
                    removed += 1
                    continue
                if folder.exists() and not drop(folder, branch):
                    kept += 1
                    continue
                left = delete(branch)
                if left:
                    print(f"  {ticket_id}: intento explorado: {left}")
                    kept += 1
                    continue
                print(f"  {ticket_id}: borrados el intento explorado y su rama {branch}")
                removed += 1
                continue
            merged, why = worktrees.check_merged(profile.root, branch, target)
            if merged is None:      # neither deleted nor said to be pending: the next prune asks again
                print(f"  {ticket_id}: no se pudo comprobar si {branch} ya está en {target} ({why}); no se toca"
                      f"{size(folder)}")
                kept += 1
                continue
            if not merged:
                # a closed ticket's folder goes after [worktrees] keep_days; its branch never does
                old = (ticket is not None and ticket.state in worktrees.CLOSED and folder.exists()
                       and worktrees.closed_long_enough(profile, ticket) and worktrees.is_clean(folder))
                then = ""
                if old and args.dry_run:
                    then = f" la rama, y se borraría solo su carpeta{size(folder)}"
                elif old:
                    then = "".join(f"\n    {line}" for line in worktrees.clean_closed(profile, box, ticket.id))
                print(f"  {ticket_id}: {branch} tiene trabajo que no está en {target}; se queda{then or size(folder)}")
                kept += 1
                continue
            if folder.exists() and not worktrees.is_clean(folder):
                print(f"  {ticket_id}: su carpeta tiene cambios sin confirmar; se queda{size(folder)}")
                kept += 1
                continue
            if args.dry_run:
                print(f"  {ticket_id}: ya está en {target}; se borraría su carpeta y la rama {branch}{size(folder)}")
                removed += 1
                continue
            if folder.exists() and not drop(folder, branch):
                kept += 1
                continue
            left = delete(branch)
            if ticket is not None:
                if ticket.state in (M.AWAITING_HUMAN, M.ESCALATED):
                    box.transition(ticket.id, M.DONE, f"su contenido ya está en {target}", by=_by(args))
                ticket = box.get(ticket.id)
                if ticket.worktree and Path(ticket.worktree).name.upper() == folder.name.upper():
                    ticket.worktree = None
                    box.save(ticket)
            if left:
                print(f"  {ticket_id}: ya está en {target}; {left}")
                kept += 1
                continue
            print(f"  {ticket_id}: ya está en {target}; borradas su carpeta y la rama {branch}")
            removed += 1
        verb = "se borrarían" if args.dry_run else "borradas"
        print(f"{removed} {verb}, {kept} se quedan." if branches else "No hay ramas de orq en este proyecto.")
        return 0
    return 1


def _args_publicar(sub, common: argparse.ArgumentParser) -> None:
    pu = sub.add_parser("publicar", parents=[common],
                        help="git push de la rama del proyecto, nunca forzado (la persona; el Maestro, solo con el poder pleno)")
    pu.add_argument("--motivo", help="el Maestro con el poder pleno: por qué publica (queda en su rastro)")
    pu.add_argument("--wait", action="store_true", help="si hay una integración en curso, esperar en la cola de su cerrojo")
    pu.add_argument("--timeout-min", type=float, help="con --wait: deja de esperar tras estos minutos (90)")
    pu.set_defaults(func=cmd_publicar)


def _args_worktree(sub, common: argparse.ArgumentParser) -> None:
    wt = sub.add_parser("worktree", parents=[common], help="carpetas de trabajo de orq: listarlas y borrarlas sin riesgo")
    wt.add_argument("action", nargs="?", choices=["list", "remove", "prune"],
                    help="prune: borra las carpetas y ramas cuyo trabajo ya está en la rama del proyecto "
                         "(--dry-run dice cuánto ocupa cada una)")
    wt.add_argument("id", nargs="?", help="ticket cuya carpeta borrar")
    wt.add_argument("--into", help="prune: rama contra la que se compara (por defecto, la del proyecto)")
    wt.add_argument("--merged", action="store_true", help="prune: (por defecto) solo lo ya integrado")
    wt.add_argument("--dry-run", action="store_true", help="prune: dice qué borraría, sin hacerlo")
    wt.set_defaults(func=cmd_worktree)


def registrar(registro: Registro) -> None:
    registro.orden(150, _args_publicar)
    registro.orden(310, _args_worktree)
