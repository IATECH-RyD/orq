"""``orq publicar``: push the project's branch without a ticket to integrate.

The push used to exist only as the last step of an integration (core/integrate.py ``_publish``), so commits
already in the project's branch had no way out through orq. This is that same push, never forced, after the
checks an integration makes of the project folder: it is on the branch that is published, and no ticket is being
integrated into it. What goes out is the very commit it checked, wherever the branch is by then. It holds the locks
of ``[integrate] locks`` while it checks and pushes, so that no integration starts in between, in the queue of those
locks with the class of an integration (core/locks.py): without ``wait_min`` it takes them now or says who has them.
It does not push a tip that was integrated and failed afterwards. The person runs it; the Maestro only with full
power (core/pleno.py), still on when the push starts, and a reason, which goes to its trail (one line for each
order); an agent of a ticket never.

Before pushing it asks the remote where the branch is: with nothing to publish it says so and does nothing, and
when the remote has commits the branch lacks it says why it will not push.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable

from ..config import Profile
from . import gitops, integrate, locks, models as M
from .events import shorten
from .hub import Hub
from .mailbox import Mailbox


class Refused(Exception):
    """Why nothing is published, in words for whoever asked."""


async def publish(profile: Profile, *, caller: str, motivo: str = "", pleno=None, wait_min: float = 0,
                  on_wait: Callable[[str], None] | None = None) -> str:
    """Publish the project's branch. Returns what to tell whoever asked; raises ``Refused`` when nothing was
    published for a reason. ``caller`` is who really runs it (core/caller.py); ``pleno``: the Maestro's full
    power when it is on. ``wait_min``: how long it may stay in the queue of the locks; ``on_wait(why)`` each time
    what it waits for changes."""
    from . import caller as callers, pleno as P

    refused = callers.publicar_refusal(caller, pleno=pleno is not None)
    if refused:
        raise Refused(refused)
    motivo = " ".join((motivo or "").split())
    if caller == callers.MAESTRO and not motivo:
        raise Refused("publicar con el poder pleno exige --motivo \"<por qué>\" (queda en el rastro que lee la persona)")
    if not await gitops.is_repo(profile.root):
        raise Refused("publicar necesita un repositorio git")
    names = profile.lock_keys(profile.integrate.locks)
    holder = f"orq {profile.name} publicar {os.getpid()}"
    deadline, said = time.monotonic() + wait_min * 60, ""
    try:
        while True:
            turn = locks.ask(names, holder, "orq publicar", pid=os.getpid(), project=profile.name, clase=locks.CLOSING,
                             join=wait_min > 0)
            if turn.ok:
                break
            if time.monotonic() >= deadline:
                raise Refused(f"no se publica ahora, {turn.why}: repítelo cuando quede libre, o espera con --wait")
            if on_wait is not None and turn.why != said:
                on_wait(turn.why)
            said = turn.why
            await asyncio.sleep(float(os.environ.get("ORQ_LOCK_POLL", "3")))
    finally:
        try:
            locks.withdraw(holder, os.getpid())
        except OSError:
            pass                    # the entry goes with this process; the locks, if it took them, are given back below
    try:
        return await _locked(profile, caller=caller, motivo=motivo, pleno=pleno)
    finally:
        locks.release_all(names, holder)


async def _locked(profile: Profile, *, caller: str, motivo: str, pleno) -> str:
    """``publish`` once the locks of an integration are held."""
    from . import caller as callers, pleno as P

    root, spec = profile.root, profile.integrate
    current = await gitops.current_branch(root)
    target = spec.branch or current
    if not target or target == "HEAD":
        raise Refused("la carpeta del proyecto no está en ninguna rama; di cuál recibe el trabajo en [integrate] branch")
    if current != target:
        raise Refused(f"la carpeta del proyecto está en la rama {current}, no en {target}")
    tip = await gitops.rev_parse(root, f"refs/heads/{target}")
    if tip is None:
        raise Refused(f"no existe la rama {target}")
    held = _held_back(profile, target, tip)
    if held:
        raise Refused(held)
    remote = spec.remote or "origin"
    pending = await _pending(root, remote, target, tip)
    if pending == 0:
        return f"No hay commits que publicar: {remote} ya tiene {target} en {tip[:7]}. No se hace nada."

    hub = Hub(profile)
    # asked again: the remote may have taken long to answer, and a project without locks integrates meanwhile
    if await gitops.rev_parse(root, f"refs/heads/{target}") != tip:
        raise Refused(f"{target} cambió mientras se consultaba {remote}: repite orq publicar")
    held = _held_back(profile, target, tip)
    if held:
        raise Refused(held)
    if caller == callers.MAESTRO:
        # the queue of the locks and the remote may have taken long. From here to the push nothing else is waited for
        if pleno is None or not P.still_on(profile.state_dir, pleno.id):
            raise Refused("el poder pleno se apagó o caducó mientras se comprobaba: no se publica nada")
        try:
            P.record(profile.state_dir, pleno, "publicar", f"{target} a {remote}", motivo=motivo)
        except P.TrailError as exc:
            raise Refused(str(exc)) from None
    # without ``pleno_id``: its line is on the trail already, with its reason
    said = await integrate._publish(root, spec, target, hub, push=True, commit=tip)
    if not said.startswith("Publicado"):
        raise Refused(said)
    count = f"{pending} commit(s), " if pending else ""
    return f"{target} publicada en {remote} ({count}hasta {tip[:7]})."


def _held_back(profile: Profile, target: str, tip: str) -> str:
    """Why the branch may not go out as it is; "" when it may. The branch moves before the closing steps of an
    integration run: publishing then could send what they may still stop, or did stop."""
    tickets = Mailbox(profile.state_dir / "mailbox").list()
    merging = [t.id for t in tickets if t.state == M.MERGING]
    if merging:
        return f"{', '.join(merging)} se está integrando: publica cuando acabe"
    for t in tickets:
        if t.merged_commit and t.state != M.DONE and tip.startswith(t.merged_commit):
            return (f"la punta de {target} ({tip[:7]}) es de {t.id}, que se integró pero después falló y no ha terminado "
                    f"sus pasos de cierre ({shorten(t.last_note, 200)}). Resuélvelo y repite orq ticket integrate "
                    f"{t.id}, que solo repite el cierre")
    return ""


async def _pending(root, remote: str, target: str, tip: str) -> int | None:
    """How many commits of ``target`` the remote lacks; None when it cannot be counted (the branch is new there,
    or the remote pushes to several places). Raises ``Refused`` when there is no such remote, it cannot be asked,
    or it has commits the branch lacks: a push would be rejected, and orq never forces one."""
    code, out, err = await gitops.git(root, "remote", "get-url", "--push", "--all", remote, timeout=30)
    urls = [line.strip() for line in out.splitlines() if line.strip()]
    if code != 0 or not urls:
        raise Refused(f"no hay remoto «{remote}» en este repositorio (git remote add {remote} <url>, o "
                      f"[integrate] remote en el perfil)")
    if len(urls) > 1:
        return None                     # each place is at its own point: git says what each one refuses
    # asked where it pushes to, not where it fetches from, and without touching any reference of the repository
    code, out, err = await gitops.git(root, "ls-remote", urls[0], f"refs/heads/{target}", timeout=120)
    if code != 0:
        why = shorten((err or out).strip().replace("\n", " "), 300)
        raise Refused(f"no se pudo consultar {remote}: {why}")
    there = next((line.split()[0] for line in out.splitlines() if line.split()[1:] == [f"refs/heads/{target}"]), "")
    if not there:
        return None                     # the branch does not exist there yet
    if there == tip:
        return 0
    code, _, _ = await gitops.git(root, "merge-base", "--is-ancestor", there, tip, timeout=60)
    if code != 0:
        raise Refused(f"{remote} va por delante: su {target} está en {there[:7]}, con commits que la tuya no tiene. "
                      f"orq nunca fuerza un push: tráelos (git pull) y vuelve a publicar")
    code, out, _ = await gitops.git(root, "rev-list", "--count", f"{there}..{tip}", timeout=60)
    return int(out.strip()) if code == 0 and out.strip().isdigit() else None
