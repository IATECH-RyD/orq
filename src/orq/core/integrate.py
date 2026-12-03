"""Taking an approved ticket into the project's branch (``orq ticket integrate T-001``).

The person decides (or the Maestro, if the project says ``[integrate] by = "maestro"``); orq does the
mechanical part, and pushes only if the project says ``push = true``:

1. the commit the person was shown is squashed onto the tip of the target branch in a folder of its
   own, so the project folder is not touched while anything can still fail;
2. the integration gates (``[integrate] gates``) run there;
3. only then the target branch moves, fast-forward, in the project folder;
4. the closing steps (``[integrate] after``) run in the project folder: a full pass, a build,
   installing it on a device;
5. an optional agent closes the integration (handoff notes, reading a measurement);
6. the ticket's work folder and branch are removed, if all their work is in the target branch;
7. with ``push = true``, the target branch is published, never forced. A push that fails does not undo
   anything: the ticket says so and the person publishes by hand.

Whatever fails or is cut before step 3 leaves the project's branch exactly as it was. From step 3 on the
work is integrated and the ticket says so at once, whatever happens next; asking again repeats only the
closing steps, unless the ticket's branch has grown since, in which case what is new is integrated too.
Nothing is deleted that is not already in the target branch.
"""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..adapters.base import MODE_AUTHOR
from ..config import MaestroSpec, Profile
from . import gitops, models as M, review, worktrees
from .events import shorten
from .mailbox import Mailbox, MailboxError, atomic_write_text
from .models import AgentReq
from .review import _glob

if TYPE_CHECKING:
    from .scheduler import Scheduler

_TRAILER = re.compile(r"^Co-Authored-By:\s*.+$", re.I | re.M)


class Stop(Exception):
    """The integration cannot go on; the message is for the person."""


def branch_of(ticket: M.Ticket) -> str:
    return ticket.scope.branch or f"orq/{ticket.id.lower()}"


def _own_decision(profile: Profile, ticket: M.Ticket, accept_changes: bool) -> None:
    """The Maestro integrating on its own (``[integrate] by = "maestro"``): only what a reviewer approved
    without leaving anything open, and nothing the person kept for themselves. Raises ``Stop`` with what
    to tell the person otherwise; the same request made by the person goes through."""
    spec = profile.integrate
    mine = "eso lo integra la persona (desde la interfaz, el teléfono o `orq ticket integrate`). Déjale una decisión"
    if ticket.state != M.AWAITING_HUMAN:
        raise Stop(f"{ticket.id} está en {ticket.state_label()}, no aprobado por su revisor: {mine}.")
    if accept_changes:
        raise Stop(f"aceptar cambios que el revisor no vio es cosa de la persona: {mine}.")
    last = [v for v in ticket.verdicts if v.get("round") == ticket.round and v.get("mode") != "asset"]
    approvals = {str(v.get("reviewer")) for v in last if v.get("verdict") == "APPROVE"}
    if not approvals or any(v.get("verdict") != "APPROVE" for v in last):
        raise Stop(f"{ticket.id} no tiene la aprobación de su revisor en esta ronda: {mine}.")
    held = [i for v in last for i in review.blocking(v)]
    if held:
        which = ", ".join(f"{i['n']} ({i['severity']})" for i in held if i.get("n")) or str(len(held))
        raise Stop(f"la revisión de {ticket.id} dejó hallazgos que bloquean, aunque aprobara: {which}. Un minor lo "
                   f"puedes dar por resuelto con `orq ticket resolve {ticket.id} <n> --why`; estos, {mine}.")
    if not spec.reserved and not spec.risky:
        return
    target = spec.branch or worktrees.current_branch(profile.root) or "HEAD"
    code, out = worktrees._git(profile.root, "diff", "--name-only", f"{target}...{branch_of(ticket)}")
    if code != 0:
        raise Stop(f"no se pudo ver qué archivos toca {ticket.id}: {mine}.")
    files = [line.strip().replace("\\", "/") for line in out.splitlines() if line.strip()]
    kept = sorted({f for f in files for pattern in spec.reserved if _glob(f, pattern)})
    if kept:
        raise Stop(f"{ticket.id} toca lo que la persona se reservó ({', '.join(kept[:4])}{'…' if len(kept) > 4 else ''}): {mine}.")
    risky = sorted({f for f in files for pattern in spec.risky if _glob(f, pattern)})
    if risky and len(approvals) < max(1, spec.risky_reviewers):
        raise Stop(f"{ticket.id} toca un área de riesgo ({', '.join(risky[:4])}{'…' if len(risky) > 4 else ''}) y la aprobó "
                   f"{len(approvals)} revisor de {spec.risky_reviewers}: encarga la validación que falta, o {mine}.")


def request(profile: Profile, box: Mailbox, ticket_id: str, *, message: str = "", by: str = "humano",
            accept_changes: bool = False, caller: str = "humano") -> str:
    """Record that the person wants this ticket integrated. Returns the branch it will go to, for the
    answer. Raises ``Stop`` when it is not something to integrate.

    What is integrated is the commit the person was shown when the ticket was handed to them. If the
    ticket's branch has moved since (someone committed in its work folder), that is said and nothing is
    asked for, unless the person accepts the new tip.

    ``caller`` is who really runs the command (``core.caller``), whatever ``by`` says: when it is the
    Maestro and the project lets it integrate on its own, the conditions of that are checked here."""
    ticket = box.get(ticket_id)
    if ticket.kind not in ("implement", "spike"):
        raise Stop(f"{ticket.id} es un ticket {ticket.kind}: solo se integra lo que un autor escribió en su rama")
    if caller == "maestro" and profile.integrate.by == "maestro":
        _own_decision(profile, ticket, accept_changes)
    if ticket.state == M.ESCALATED:
        box.transition(ticket.id, M.AWAITING_HUMAN, "la persona lo acepta como está", by=by)
        ticket = box.get(ticket.id)
    if ticket.state != M.AWAITING_HUMAN:
        raise Stop(f"{ticket.id} está en {ticket.state_label()}: se integra cuando te espera (aprobado por su revisor "
                   "o aceptado por ti)")
    branch = branch_of(ticket)
    code, tip = worktrees._git(profile.root, "rev-parse", "--verify", "--quiet", f"{branch}^{{commit}}")
    tip = tip if code == 0 and tip else ""
    shown = ticket.delivered_commit
    if tip and shown and tip != shown:
        if not accept_changes:
            raise Stop(f"la rama {branch} cambió después de lo que se te entregó (era {shown[:7]}, ahora está en {tip[:7]}): "
                       f"eso no pasó por el revisor. Para integrarlo igualmente: orq ticket integrate {ticket.id} "
                       f"--accept-changes. Para que se revise: orq ticket requeue {ticket.id}")
        ticket.delivered_commit = tip
    elif tip and not shown:
        ticket.delivered_commit = tip
    ticket.merge_requested = True
    ticket.merge_requested_at = time.time()
    if message:
        ticket.merge_message = message
    ticket.history.append(M.HistoryItem(state=ticket.state, note="integración pedida", by=by))
    box.save(ticket)
    return profile.integrate.branch or "la rama que tenga la carpeta del proyecto"


async def squash_message(root: Path, target: str, branch: str, given: str = "") -> str:
    """The message of the single commit a branch becomes: the given one, or the branch's own first
    subject, with the other subjects listed and the co-author lines of every commit kept (they are
    how a later audit knows which laboratory wrote the code)."""
    _, out, _ = await gitops.git(root, "log", "--reverse", "--format=%s%x00%b%x1e", f"{target}..{branch}")
    commits = [c.strip("\n").split("\x00", 1) for c in out.split("\x1e") if c.strip()]
    subjects = [c[0].strip() for c in commits if c and c[0].strip()]
    trailers: list[str] = []
    for commit in commits:
        for line in _TRAILER.findall(commit[1] if len(commit) > 1 else ""):
            if line.strip() not in trailers:
                trailers.append(line.strip())
    head = given.strip() or (subjects[0] if subjects else f"integra {branch}")
    lines = [head]
    others = [s for s in subjects if s != head.splitlines()[0]]
    if not given.strip() and others:
        lines += ["", "Incluye:"] + [f"- {s}" for s in others]
    if trailers and not any(t in head for t in trailers):
        lines += [""] + trailers
    return "\n".join(lines) + "\n"


def drop(root: Path, state_dir: Path, folder: Path, branch: str) -> str:
    """Remove an integration's own folder and branch, as far as it can be done. Returns what could not be
    done (a file in use), or an empty text. Never raises: it also runs while everything else is failing."""
    problem = ""
    try:
        if folder.exists():
            worktrees.remove(root, folder, state_dir)
    except OSError as exc:
        problem = f"no se pudo borrar {folder}: {exc}"
    worktrees._git(root, "worktree", "prune")       # a folder that is gone may still be registered
    worktrees._git(root, "branch", "-D", branch)
    if worktrees._git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[0] == 0:
        problem = problem or f"no se pudo borrar la rama {branch}"
    return problem


class Steps:
    """The integration's steps as the ticket keeps them (``merge_steps``), so that the phone and the
    terminal can say which one runs and how long it has taken. Never raises: it is only what is shown."""

    def __init__(self, box: Mailbox, ticket_id: str) -> None:
        self.box, self.ticket_id = box, ticket_id
        self.items: list[dict] = []

    def _save(self) -> None:
        try:
            ticket = self.box.get(self.ticket_id)
            ticket.merge_steps = [dict(item) for item in self.items]
            self.box.save(ticket)
        except (MailboxError, OSError):
            pass

    def plan(self, items: list[tuple[str, str]]) -> None:
        old = {item["key"]: item for item in self.items}
        self.items = [old.get(key) or {"key": key, "label": label, "state": "todo"} for key, label in items]
        self._save()

    def _get(self, key: str) -> dict | None:
        return next((item for item in self.items if item["key"] == key), None)

    def run(self, key: str) -> None:
        now = round(time.time(), 1)
        for item in self.items:
            if item["state"] == "run" and item["key"] != key:
                item.update(state="ok", end=now)
        item = self._get(key)
        if item is not None and item["state"] != "run":
            item.update(state="run", start=now)
        self._save()

    def mark(self, key: str, state: str, detail: str = "") -> None:
        item = self._get(key)
        if item is None:
            return
        item["state"] = state
        if state != "skip":
            item["end"] = round(time.time(), 1)
        if detail:
            item["detail"] = shorten(detail, 300)
        self._save()

    def finish(self, failed: str = "") -> None:
        """The end: what ran is done (or failed, with why); what never started stays as it was."""
        now = round(time.time(), 1)
        for item in self.items:
            if item["state"] == "run":
                item.update(state="fail" if failed else "ok", end=now)
                if failed:
                    item["detail"] = shorten(failed, 300)
        self._save()


async def _run_gates(sched: "Scheduler", ticket_id: str, names: list[str], where: Path, base: str, files: list[str],
                     label: str, steps: Steps | None = None, prefix: str = "gate") -> None:
    profile = sched.hub.profile
    for name in names:
        gate = profile.gates.get(name)
        if gate is None:
            raise Stop(f"la compuerta «{name}» de [integrate] no está definida en el perfil")
        if gate.when and not any(_glob(f, pattern) for f in files for pattern in gate.when):
            if steps is not None:
                steps.mark(f"{prefix}:{name}", "skip", "no toca lo que mira")
            continue
        if steps is not None:
            steps.run(f"{prefix}:{name}")
        command = gate.cmd.replace("{base}", base)
        key = f"{prefix}:{name}"
        wait = (lambda why, key=key: steps.mark(key, "run", f"espera: {why}" if why else "con su cerrojo")) if steps is not None else None
        code, tail = await sched._run_gate(ticket_id, name, command, where, gate.timeout_min * 60, on_wait=wait)
        if code not in gate.ok_exit:
            raise Stop(f"{label} «{name}» falló (código {code}). Últimas líneas:\n{tail[-1500:]}")


def _cleanup(root: Path, state_dir: Path, box: Mailbox, ticket_id: str, branch: str, target: str) -> str:
    """Remove the ticket's work folder and branch, only if nothing would be lost. Returns why they stay."""
    ticket = box.get(ticket_id)
    own = Path(ticket.worktree) if ticket.worktree else state_dir / "worktrees" / ticket.id
    exists = worktrees._git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[0] == 0
    if exists and not worktrees.is_merged(root, branch, target):
        return f"la rama {branch} tiene trabajo que no está en {target}: se queda, con su carpeta"
    if own.exists() and not worktrees.is_clean(own):
        return f"la carpeta de trabajo tiene cambios sin confirmar: se queda ({own})"
    try:
        if own.exists():
            worktrees.remove(root, own, state_dir)
    except OSError as exc:
        return f"no se pudo borrar la carpeta de trabajo ({exc}): bórrala luego con orq worktree prune"
    worktrees._git(root, "worktree", "prune")
    worktrees._git(root, "branch", "-D", branch)
    ticket = box.get(ticket_id)
    ticket.worktree = None
    box.save(ticket)
    return ""


async def integrate(sched: "Scheduler", ticket_id: str) -> None:
    hub = sched.hub
    profile, spec, root = hub.profile, hub.profile.integrate, hub.profile.root
    ticket = hub.mailbox.get(ticket_id)
    ticket.merge_requested = False              # whatever happens, it is not tried again on its own
    hub.mailbox.save(ticket)
    branch = branch_of(ticket)
    sched._move(ticket_id, M.MERGING, "integrando")
    folder = hub.state_dir / "worktrees" / f"{ticket.id}-integra"
    temp_branch = f"orq/integra-{ticket.id.lower()}"
    merged: str | None = ticket.merged_commit
    target = spec.branch

    def remember(commit: str | None) -> None:
        now = hub.mailbox.get(ticket_id)
        now.merged_commit = commit
        hub.mailbox.save(now)

    steps = Steps(hub.mailbox, ticket_id)
    steps.plan([("check", "Comprobar la rama del proyecto")])
    steps.run("check")
    try:
        current = await gitops.current_branch(root)
        target = spec.branch or current
        plan = [("check", "Comprobar la rama del proyecto"), ("squash", "Fusionar en una carpeta aparte")]
        plan += [(f"gate:{n}", f"Compuerta «{n}»") for n in spec.gates]
        plan += [("advance", f"Avanzar {target or 'la rama'}")]
        plan += [(f"after:{n}", f"Cierre «{n}»") for n in spec.after]
        if spec.agent:
            plan.append(("agent", "Agente de cierre"))
        if spec.cleanup:
            plan.append(("cleanup", "Borrar la rama y la carpeta del ticket"))
        if spec.push:
            plan.append(("publish", f"Publicar en {spec.remote or 'origin'}"))
        steps.plan(plan)
        skipped = [key for key, _ in plan if key in ("squash", "advance") or key.startswith("gate:")]
        if not target or target == "HEAD":
            raise Stop("la carpeta del proyecto no está en ninguna rama; di cuál recibe el trabajo en [integrate] branch")
        if current != target:
            raise Stop(f"la carpeta del proyecto está en la rama {current}, no en {target}")
        before = await gitops.rev_parse(root, target)
        if before is None:
            raise Stop(f"no existe la rama {target}")
        tip = await gitops.rev_parse(root, branch)
        shown = ticket.delivered_commit
        files: list[str] = []
        already = bool(merged) and (await gitops.git(root, "merge-base", "--is-ancestor", merged or "", target))[0] == 0
        if already and tip is not None and not await asyncio.to_thread(worktrees.is_merged, root, tip, target):
            already = False             # the branch grew after that integration: what is new goes in too
        if merged and not already:
            merged = None
            remember(None)
        if already:
            for key in skipped:
                steps.mark(key, "skip", f"ya estaba integrado como {(merged or '')[:7]}")
            hub.note(f"{ticket_id}: ya estaba integrado como {(merged or '')[:7]}; se repiten solo los pasos de cierre")
            files = await gitops.changed_files(root, f"{merged}~1", merged or "HEAD")
        else:
            if tip is None:
                raise Stop(f"no existe la rama {branch}")
            if shown and tip != shown:
                raise Stop(f"la rama {branch} cambió después de lo que se te entregó (era {shown[:7]}, ahora está en "
                           f"{tip[:7]}). Para integrarlo igualmente: orq ticket integrate {ticket_id} --accept-changes; "
                           f"para que se revise: orq ticket requeue {ticket_id}")
            wanted = shown or tip
            if await asyncio.to_thread(worktrees.is_merged, root, wanted, target):
                for key in skipped:
                    steps.mark(key, "skip", f"ya está en {target}")
                hub.note(f"{ticket_id}: lo que trae {branch} ya está en {target}; no hay nada que fusionar")
                merged = before
                remember(merged)
            else:
                code, out, _ = await gitops.git(root, "status", "--porcelain", "-uno")
                if code != 0 or out.strip():
                    raise Stop(f"la carpeta del proyecto tiene cambios sin confirmar:\n{out.strip()[:600]}")
                stale = await asyncio.to_thread(drop, root, hub.state_dir, folder, temp_branch)
                if stale:
                    raise Stop(f"queda sin limpiar una integración anterior ({stale}): cierra lo que la tenga abierta y repite")
                steps.run("squash")
                await gitops.add_worktree(root, folder, temp_branch, before)
                await asyncio.to_thread(worktrees.prepare, root, folder, hub.state_dir, profile.worktrees)
                code, out, err = await gitops.git(folder, "merge", "--squash", wanted, timeout=300)
                if code != 0:
                    _, clash, _ = await gitops.git(folder, "diff", "--name-only", "--diff-filter=U")
                    raise Stop(f"{branch} choca con {target} en: {', '.join(clash.split()) or (err or out).strip()[:300]}. "
                               f"Devuélvelo a su autor para que lo rehaga sobre {target}: "
                               f"orq ticket note {ticket_id} \"fusiona {target} en tu rama y resuelve\" y orq ticket requeue {ticket_id}")
                message = await squash_message(root, target, wanted, ticket.merge_message)
                with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
                    fh.write(message)
                try:
                    code, out, err = await gitops.git(folder, "commit", "-q", "-F", fh.name, timeout=300)
                finally:
                    os.unlink(fh.name)
                said = (err or out or "").lower()
                if code != 0 and ("user.email" in said or "tell me who you are" in said):
                    raise Stop("git no sabe con qué nombre firmar el commit de integración: configura user.name y "
                               "user.email en este repositorio (git config user.name ... / user.email ...) y repite")
                if code != 0:
                    raise Stop(f"git no aceptó el commit de integración (¿un hook del proyecto?):\n{(err or out).strip()[-800:]}\n"
                               f"Repite con otro mensaje: orq ticket integrate {ticket_id} --message \"tipo(ámbito): asunto\"")
                files = await gitops.changed_files(folder, before)
                steps.mark("squash", "ok")
                await _run_gates(sched, ticket_id, spec.gates, folder, before, files, "la compuerta de integración", steps)
                steps.run("advance")
                commit = await gitops.rev_parse(folder, "HEAD")
                # The gates may have taken long: the project folder must still be on the same branch, at the
                # same commit, or the fast-forward would move something else.
                now_branch, now_tip = await gitops.current_branch(root), await gitops.rev_parse(root, target)
                if now_branch != target or now_tip != before:
                    raise Stop(f"mientras corrían las compuertas la carpeta del proyecto cambió (ahora en la rama {now_branch}, "
                               f"{target} en {(now_tip or '?')[:7]}): no se movió nada. Repite la integración")
                code, out, err = await gitops.git(root, "merge", "--ff-only", commit or "", timeout=300)
                if code != 0:
                    raise Stop(f"{target} no pudo avanzar (¿cambió mientras tanto?): {(err or out).strip()[:400]}")
                merged = commit
                remember(merged)                # from here on it IS integrated, whatever fails next
                steps.mark("advance", "ok", f"{target} en {(merged or '')[:7]}")
                left = await asyncio.to_thread(drop, root, hub.state_dir, folder, temp_branch)
                hub.note(f"{ticket_id}: integrado en {target} como {(merged or '')[:7]}" + (f" ({left})" if left else ""))
        short = (merged or "")[:7]
        try:
            await _run_gates(sched, ticket_id, spec.after, root, before, files, "el paso de cierre", steps, "after")
        except Stop as exc:
            raise Stop(f"integrado en {target} como {short}, pero {exc}\nCuando esté resuelto, repite "
                       f"`orq ticket integrate {ticket_id}`: solo se repiten los pasos de cierre.") from None
        closing = ""
        if spec.agent:
            who, why = await closing_agent_for(spec, root, f"{merged}~1" if merged else before, merged or "HEAD", files)
            if who:
                steps.run("agent")
                if why:
                    steps.mark("agent", "run", why)
                closing = await _closing_agent(sched, ticket_id, target, short, who)
            else:
                steps.mark("agent", "skip", why)
        kept = ""
        if spec.cleanup:
            steps.run("cleanup")
            kept = await asyncio.to_thread(_cleanup, root, hub.state_dir, hub.mailbox, ticket_id, branch, target)
            if kept:
                steps.mark("cleanup", "ok", kept)
        if spec.push:
            steps.run("publish")
        published = await _publish(root, spec, target, hub)
        steps.finish()
        sched._move(ticket_id, M.DONE, f"integrado en {target} como {short}{closing}. {published}"
                                       + (f". Aviso: {kept}" if kept else ""))
    except Exception as exc:
        from .scheduler import TicketStopped

        await asyncio.to_thread(drop, root, hub.state_dir, folder, temp_branch)
        if isinstance(exc, TicketStopped):
            raise
        text = str(exc) if isinstance(exc, (Stop, gitops.GitError, OSError)) else f"error interno: {type(exc).__name__}: {exc}"
        if merged and not text.startswith("integrado en"):
            text = f"integrado en {target} como {merged[:7]}, pero después falló: {text}"
        steps.finish(failed=text)
        sched._move(ticket_id, M.AWAITING_HUMAN, text if text.startswith("integrado en") else f"no se integró: {text}")
    except BaseException:
        # Cut (Ctrl+C, the interface closing): nothing is left half way and the ticket waits again, saying
        # whether the branch had moved. Only synchronous steps: this task is being cancelled.
        drop(root, hub.state_dir, folder, temp_branch)
        steps.finish(failed="la integración se cortó")
        try:
            hub.mailbox.transition(ticket_id, M.AWAITING_HUMAN, "la integración se cortó; "
                                   + (f"ya estaba integrado como {merged[:7]}: repetirla solo repite el cierre" if merged
                                      else "la rama del proyecto no cambió: repítela con orq ticket integrate"))
        except MailboxError:
            pass
        raise


def _filled(brief: str, ticket_id: str, commit: str) -> str:
    """The project's own words for the closing agent, with ``{ticket}`` and ``{commit}`` put in."""
    return brief.strip().replace("{ticket}", ticket_id).replace("{commit}", commit)


async def _publish(root: Path, spec, target: str, hub) -> str:
    """Push the target branch if the project asks for it. Returns what to tell the person. Never forces, and
    never fails the integration: the work is already in the branch."""
    if not spec.push:
        return "orq no hace push: publícalo con `git push` cuando quieras"
    remote = spec.remote or "origin"
    try:
        code, out, err = await gitops.git(root, "push", remote, f"refs/heads/{target}:refs/heads/{target}", timeout=300)
    except (gitops.GitError, OSError) as exc:
        code, out, err = 1, "", str(exc)
    if code == 0:
        hub.note(f"{target} publicada en {remote}")
        return f"Publicado en {remote}"
    why = shorten((err or out).strip().replace("\n", " "), 300)
    hub.note(f"no se pudo publicar {target} en {remote}: {why}")
    return f"NO se pudo publicar en {remote} ({why}): hazlo con `git push {remote} {target}`"


async def closing_agent_for(spec, root: Path, base: str, head: str, files: list[str]) -> tuple[str, str]:
    """Which agent closes this integration, and why when it is not the usual one: none when the change touches
    nothing ``agent_when`` names, ``agent_small`` when it is small, ``agent`` otherwise."""
    if spec.agent_when and not any(_glob(f, pattern) for f in files for pattern in spec.agent_when):
        return "", "no toca nada que necesite al agente de cierre"
    if spec.agent_small and len(files) <= spec.small_files:
        code, out, _ = await gitops.git(root, "diff", "--numstat", f"{base}..{head}", timeout=120)
        lines = 0
        for row in out.splitlines() if code == 0 else []:
            added, _, rest = row.partition("\t")
            removed = rest.partition("\t")[0]
            lines += int(added) if added.isdigit() else 0
            lines += int(removed) if removed.isdigit() else 0
        if code == 0 and lines <= spec.small_lines:
            return spec.agent_small, f"cambio pequeño ({len(files)} archivos, {lines} líneas): {spec.agent_small}"
    return spec.agent, ""


async def _closing_agent(sched: "Scheduler", ticket_id: str, target: str, short: str, who: str = "") -> str:
    """The agent the project wants at the end of an integration, working in the project folder."""
    hub = sched.hub
    spec = hub.profile.integrate
    try:
        parsed = MaestroSpec.parse(who or spec.agent)
    except ValueError as exc:
        return f" (el agente de cierre no se lanzó: {exc})"
    if parsed is None:
        return ""
    ticket = hub.mailbox.get(ticket_id)
    req = AgentReq(engine=parsed.engine, model=parsed.model, effort=parsed.effort, role="integrador")
    brief = (f"# Cierre de la integración de {ticket.id}: {ticket.title}\n\n"
             f"El trabajo del ticket ya está en la rama `{target}` de esta carpeta como {short}, con las compuertas de "
             f"integración y los pasos de cierre del proyecto pasados.\n\n## Qué se pide\n"
             f"{_filled(spec.brief, ticket.id, short) or 'Deja constancia de la integración donde el proyecto lleva sus notas entre sesiones.'}\n\n"
             f"## Reglas\n- No hagas push ni cambies de rama.\n- No toques el código que se acaba de integrar: si ves un "
             f"problema, dilo en tu respuesta.\n- Si confirmas algo, que sea solo lo que este encargo te pide.\n\n"
             f"## Entrega\nTu respuesta final dice qué dejaste escrito y dónde, y qué queda abierto.\n")
    outcome = await sched._run_agent(ticket_id, req, brief, cwd=hub.profile.root, mode=MODE_AUTHOR)
    path = sched._deliveries() / f"{sched._free_stem(f'{ticket_id}-integrador', '.md')}.md"
    atomic_write_text(path, (outcome.text or outcome.error or "").strip() + "\n")
    return "" if outcome.ok else f" (el agente de cierre no terminó: {shorten(outcome.error or '', 120)})"
