"""Integrating everything that waits at once (``orq ticket integrate --todos``): the plan, the batch and its end.

The person used to integrate the tickets that waited for them one by one, knowing by themselves in which order:
nothing said that a branch was made on top of another, that two touched the same lines, or which one should go
first; and when one integration failed, the next ones in the queue went on. Here orq works the order out, shows
it before anything starts, asks for every ticket of it through ``integrate.request`` (the rules of who asks,
the trail of full power included) and, if one does not end integrated, does not try the ones left.

1. **Candidates** (``candidates``): ``implement`` tickets that wait for the person, with a delivered commit whose
   branch exists and with no integration asked for yet. What whoever asks could not integrate on its own (the
   Maestro with ``[integrate] by = "maestro"``: only what is approved and clean; a branch that moved after it was
   delivered...) is left out, named, with the same words ``request`` would say. So is, whoever asks, one whose
   reviewer asks for changes with grave findings none of which has a verified citation: that is decided one by one;
   and one whose branch git could not check, with git's error: it is neither integrated nor pending until it can.
2. **Order** (``arrange``, pure): first the real dependencies (a ticket whose branch shares work, not yet in the
   project's branch, with another goes after it; one that shares it with a ticket out of the plan stays out);
   then the one that came to wait for the person first, then the lower id.
3. **Rehearsal** with git (``Rehearsal``), without touching the project folder, its index, its branches or any
   reference: first what is already asked for outside the plan, then every candidate in turn, onto what the ones
   before it left, starting from the tip of the project's branch, with ``git merge-tree --write-tree`` (git 2.38
   or later); what entered becomes a loose commit object (``git commit-tree``) that nothing points to. One that
   does not enter cleanly in its turn is tried again after the next one enters; one that enters in no place is
   left out, with the files it clashes in and with whom. With an older git there is no rehearsal: the plan says
   so and orders by dependency and arrival only (a clash shows when that integration runs, and stops the batch).
4. **Stacked branches** (``stacked_loss``): once a branch went in as a single commit, the branch made on it still
   forks from before it, and a plain three-way merge silently loses what the second undoes or renames of the
   first. Both the plan and ``integrate()`` compare that merge with one based on the shared commit
   (``merge-tree --merge-base``, git 2.40) and, if they differ, do not integrate it and say so.
5. **The batch** (``request_all``): every ticket of the plan is asked for in order with the same batch id and
   its place in it (``merge_batch``, ``merge_batch_pos``). The scheduler integrates them strictly one by one, in
   that order and only after every earlier one is integrated (``turn_wait``); while one of a batch integrates,
   no other integration starts. ``settle`` looks at each batch with nothing integrating: if one did not end
   integrated (a clash, a gate, any ``Stop``, cut when orq closed, sent back, cancelled, closed by hand), the ones
   not started are no longer asked for and say why in their history (``close``); the person gets one notice
   with the whole batch.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from ..config import Profile
from . import models as M, worktrees
from .integrate import Stop, _unmet, branch_of, check_left_out, request
from .mailbox import Mailbox, MailboxError

#: the first git whose ``merge-tree`` writes the merged tree (``--write-tree``)
MERGE_TREE_SINCE = worktrees.MERGE_TREE_SINCE
#: the first git whose ``merge-tree --write-tree`` takes the base of the merge (``--merge-base``)
MERGE_BASE_SINCE = (2, 40)
#: how many branches one git is asked about: a command line has its limit (32767 characters in Windows)
TIPS_AT_ONCE = 100
#: the longest one git command of the plan may take, in seconds
GIT_TIMEOUT = 60


# -- git, read-only ---------------------------------------------------------------------------------------------

def _git(root: Path, *args: str, timeout: float | None = None) -> tuple[int, str]:
    """Like ``worktrees._git``, but the output keeps its lines (``merge-tree`` lists files after the tree), and
    a git that hangs gives up after ``timeout`` (``GIT_TIMEOUT``) seconds with code 124."""
    limit = GIT_TIMEOUT if timeout is None else timeout
    try:
        done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", creationflags=getattr(worktrees, "_NO_WINDOW", 0), timeout=limit)
    except subprocess.TimeoutExpired:
        return 124, f"git {args[0] if args else ''} tardó más de {limit:g} s"
    except OSError as exc:
        return 127, f"no se pudo ejecutar git: {exc}"
    return done.returncode, (done.stdout or "").strip()


#: the version of each git program asked in this process: it does not change while orq runs
_versions: dict[str, tuple[int, ...]] = {}


def git_version(root: Path) -> tuple[int, ...]:
    """The version of git, asked once per process; (0, 0) when it does not say, which is not kept."""
    program = shutil.which("git") or ""
    if program not in _versions:
        code, out = _git(root, "version")
        found = re.search(r"(\d+)\.(\d+)", out) if code == 0 else None
        if not found:
            return 0, 0
        _versions[program] = (int(found[1]), int(found[2]))
    return _versions[program]


def has_merge_tree(root: Path) -> bool:
    return git_version(root) >= MERGE_TREE_SINCE


def _commit(root: Path, ref: str) -> str:
    code, out = _git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return out if code == 0 and out else ""


def _tips(root: Path, branches: list[str]) -> dict[str, str]:
    """``_commit`` of several branches: in one process while all of them are there, else one by one."""
    out: dict[str, str] = {}
    for at in range(0, len(branches), TIPS_AT_ONCE):
        some = branches[at:at + TIPS_AT_ONCE]
        said = worktrees.resolved(root, *(f"refs/heads/{b}^{{commit}}" for b in some)) if len(some) > 1 else None
        out.update(zip(some, said) if said else ((b, _commit(root, f"refs/heads/{b}")) for b in some))
    return out


def _is_ancestor(root: Path, older: str, newer: str) -> bool:
    return _git(root, "merge-base", "--is-ancestor", older, newer)[0] == 0


def _fork(root: Path, one: str, other: str) -> str:
    code, out = _git(root, "merge-base", one, other)
    return out.splitlines()[0].strip() if code == 0 and out else ""


def _own(root: Path, commit: str, base: str) -> frozenset[str]:
    """The commits a commit brings that the project's branch (``base``) does not have yet: one git call. Two
    tickets share work not yet integrated when theirs meet; one is built on another when it holds its commit."""
    code, out = _git(root, "rev-list", "--max-count=5000", commit, f"^{base}")
    if code != 0:
        # not knowing what a branch brings is not knowing whether it is safe: say it, never skip the checks
        raise Stop(f"git no pudo ver qué trae {commit[:7]}: {out[:200] or f'código {code}'}")
    return frozenset(_names(out))


def _files(root: Path, target: str, commit: str) -> set[str]:
    """What a commit changes against where it forked from the target branch."""
    code, out = _git(root, "diff", "--name-only", f"{target}...{commit}")
    return {line.strip().replace("\\", "/") for line in out.splitlines() if line.strip()} if code == 0 else set()


def _names(text: str) -> list[str]:
    return [line.strip().replace("\\", "/") for line in text.splitlines() if line.strip()]


def _merged_tree(root: Path, ours: str, theirs: str, base: str = "") -> tuple[int, str, list[str]]:
    """``merge-tree --write-tree``: (0, tree, []) when it is clean, (1, tree, files) when it clashes."""
    args = ["merge-tree", "--write-tree", "--name-only", "--no-messages"]
    if base:
        args.append(f"--merge-base={base}")
    code, out = _git(root, *args, ours, theirs)
    lines = _names(out)
    if code in (0, 1) and lines:
        return code, lines[0], lines[1:]
    raise Stop(f"git no pudo ensayar la fusión: {out[:300] or f'código {code}'}")


def stacked_loss(root: Path, ours: str, theirs: str, shared: str) -> list[str]:
    """What merging ``theirs`` onto ``ours`` would silently get wrong because ``theirs`` was built on ``shared``,
    work that went into ``ours`` as a single commit (its fork point is still before it): the files where a plain
    merge and one based on ``shared`` differ, or where the latter clashes. Empty when nothing is lost.

    Without ``--merge-base`` (git before 2.40) it cannot be compared: then any file the branch changes on top of
    ``shared`` that ``shared`` itself had changed counts, so as not to integrate what might be lost."""
    if git_version(root) < MERGE_BASE_SINCE:
        fork = _fork(root, ours, theirs)
        if not fork:
            return []
        mine = set(_names(_git(root, "diff", "--name-only", shared, theirs)[1]))
        before = set(_names(_git(root, "diff", "--name-only", fork, shared)[1]))
        return sorted(mine & before)
    plain_code, plain, _ = _merged_tree(root, ours, theirs)
    if plain_code != 0:
        return []                       # a clash: whoever merges it is told already
    code, right, clash = _merged_tree(root, ours, theirs, shared)
    if code != 0:
        return sorted(clash)
    if right == plain:
        return []
    return sorted(_names(_git(root, "diff", "--name-only", plain, right)[1])) or ["(el árbol)"]


def stacked_losses(root: Path, tickets: list[M.Ticket], ticket_id: str, ours: str, theirs: str) -> tuple[str, list[str]]:
    """For ``integrate()``: whether ``theirs`` is built on a ticket already integrated as a single commit, and
    merging it would lose something (``stacked_loss``). Returns ``(that ticket, files)``, or ``("", [])``."""
    mine = _own(root, theirs, ours)
    for other in tickets:
        if other.id == ticket_id or not other.merged_commit or other.delivered_commit not in mine:
            continue
        if _is_ancestor(root, other.merged_commit, theirs):
            continue                    # the branch is already on top of it: the plain merge is the right one
        lost = stacked_loss(root, ours, theirs, other.delivered_commit or "")
        if lost:
            return other.id, lost
    return "", []


def loss_text(ticket_id: str, other: str, files: list[str], target: str, went_in: bool = True) -> str:
    """What to say of a stacked branch a merge would get wrong, and the way out: back to the queue, where orq puts
    its own commits on top of the project's branch (``Scheduler._catch_up``) before its gates and review. A merge
    of the project's branch into it would bring the loss back, and an author may not merge anyway."""
    head = (f"su rama está hecha sobre {other}, que {'entró' if went_in else 'entra antes'} en {target} como un solo "
            f"commit: fusionarla así perdería sin avisar lo que cambia del trabajo de {other} ({_some(files, 5)}). ")
    if went_in:
        return head + (f"Devuélvelo a la cola: orq ticket requeue {ticket_id}. Al volver, orq pone sus propios commits "
                       f"encima de {target} antes de las compuertas y la revisión; después se puede integrar")
    return head + (f"Cuando {other} esté integrado, devuélvelo a la cola (orq ticket requeue {ticket_id}): orq pondrá "
                   f"sus propios commits encima de {target}")


def clash_text(ticket_id: str, target: str, files: str, after: str = "") -> str:
    """The way out for a branch that clashes with the project's branch: an author may not merge or rebase, so it is a
    note saying what to redo and back to the queue. ``after``: the ticket of the plan it clashes with, which has to
    be in the project's branch first (until then the author would not see the clash)."""
    first = f"Cuando entre {after}, devuélvelo" if after else "Devuélvelo"
    return (f"{first} a su autor con una nota de qué resolver: orq ticket note {ticket_id} \"{target} cambió {files} "
            f"después de que empezaras: rehaz tu cambio para que encaje con lo que hay ahora en {target}\" y "
            f"orq ticket requeue {ticket_id}")


class Rehearsal:
    """The candidates merged one after another onto the tip of the project's branch, in objects only.

    ``fits(placed, candidate)`` says whether the candidate enters cleanly on top of the ones placed, in that order:
    ``None`` if it does, or the files it clashes in. Each placed prefix is a loose commit made with
    ``commit-tree``, kept here by prefix: no branch, tag, index or folder is touched, and nothing points to it."""

    def __init__(self, root: Path, base: str, commits: dict[str, str]) -> None:
        self.root, self.base, self.commits = root, base, commits
        self._acc: dict[tuple[str, ...], str] = {(): base}
        self._tree: dict[tuple[tuple[str, ...], str], str] = {}
        self._clash: dict[tuple[tuple[str, ...], str], list[str]] = {}

    def _merge(self, placed: tuple[str, ...], candidate: str) -> None:
        key = (placed, candidate)
        if key in self._tree or key in self._clash:
            return
        try:
            code, tree, clash = _merged_tree(self.root, self.acc(placed), self.commits[candidate])
        except Stop as exc:
            raise Stop(f"{candidate}: {exc}") from None
        if code == 0:
            self._tree[key] = tree
        else:
            self._clash[key] = clash or ["(no se pudo saber cuáles)"]

    def _commit_tree(self, tree: str, parent: str, what: str) -> str:
        code, out = _git(self.root, "-c", "user.name=orq", "-c", "user.email=orq@localhost", "commit-tree",
                         "--no-gpg-sign", tree, "-p", parent, "-m", f"ensayo de {what}")
        if code != 0 or not out:
            raise Stop(f"git no pudo ensayar {what}: {out[:300] or f'código {code}'}")
        return out.splitlines()[0].strip()

    def ahead(self, commits: list[tuple[str, str]]) -> list[str]:
        """What is already asked for outside the plan goes first: the rehearsal starts after it. Returns the ones
        that enter cleanly (one that does not will fail on its own, and is not counted)."""
        taken = []
        for ticket_id, commit in commits:
            code, tree, _ = _merged_tree(self.root, self.base, commit)
            if code == 0:
                self.base = self._commit_tree(tree, self.base, ticket_id)
                taken.append(ticket_id)
        self._acc = {(): self.base}
        return taken

    def acc(self, placed: tuple[str, ...]) -> str:
        """The commit the project's branch would be at with these placed, in this order."""
        if placed not in self._acc:
            before, last = placed[:-1], placed[-1]
            self._merge(before, last)
            tree = self._tree.get((before, last))
            if tree is None:
                raise Stop(f"{last} no entra limpio en ese orden")
            self._acc[placed] = self._commit_tree(tree, self.acc(before), last)
        return self._acc[placed]

    def fits(self, placed: tuple[str, ...], candidate: str) -> list[str] | None:
        self._merge(placed, candidate)
        return self._clash.get((placed, candidate))


# -- the plan ---------------------------------------------------------------------------------------------------

@dataclass
class Place:
    """A ticket in the plan, and why it is in that place, in a short sentence."""

    id: str
    title: str
    reason: str
    commit: str = ""


@dataclass
class Left:
    """A ticket that waits but does not enter the plan, and why."""

    id: str
    title: str
    reason: str
    files: list[str] = field(default_factory=list)
    #: who it clashes with: the project's branch by name, or ticket ids of the plan
    clashes_with: list[str] = field(default_factory=list)
    #: git could not say whether its branch is integrated
    unsure: bool = False


@dataclass
class Plan:
    target: str
    places: list[Place] = field(default_factory=list)
    left: list[Left] = field(default_factory=list)
    #: False when git has no ``merge-tree --write-tree``: the order is by dependency and arrival only
    rehearsed: bool = True
    #: why there is no plan at all (the project folder on no branch...), empty otherwise
    problem: str = ""
    #: integrations already asked for outside the plan: they go first, and the rehearsal starts after them
    ahead: list[str] = field(default_factory=list)

    def ids(self) -> list[str]:
        return [p.id for p in self.places]

    def lines(self) -> list[str]:
        """The plan as the person reads it, in the terminal or in the dialog."""
        if self.problem:
            return [f"No hay plan: {self.problem}"]
        out: list[str] = []
        if self.ahead:
            out.append(f"Ya pedido antes, va primero y el ensayo cuenta con ello: {', '.join(self.ahead)}.")
        if self.places:
            out.append(f"Orden para integrar en {self.target} ({len(self.places)}):")
            out += [f"  {n}. {p.id} {_short(p.title)}: {p.reason}" for n, p in enumerate(self.places, 1)]
        else:
            out.append(f"No hay nada que integrar en {self.target} de una vez.")
        if self.left:
            out.append(f"Quedan fuera ({len(self.left)}):")
            out += [f"  - {item.id} {_short(item.title)}: {item.reason}" for item in self.left]
        if not self.rehearsed:
            out.append("Sin ensayo: este git no trae `merge-tree --write-tree` (llegó en git 2.38), así que el orden va "
                       "por dependencias y llegada y no se ve antes si dos chocan; si una choca, el lote se para ahí.")
        return out


def same_plan(shown: Plan, now: Plan) -> bool:
    """Whether the plan about to be asked for is the one the person saw: the same tickets, in the same order, each
    with the same commit (one that went back to its author and returned is other work)."""
    return [(p.id, p.commit) for p in shown.places] == [(p.id, p.commit) for p in now.places]


def _short(title: str, limit: int = 50) -> str:
    title = " ".join(str(title or "").split())
    return f"«{title if len(title) <= limit else title[:limit - 1] + '…'}»"


def _some(names: Iterable[str], limit: int = 3) -> str:
    names = sorted(names)
    return ", ".join(names[:limit]) + ("…" if len(names) > limit else "")


def awaiting_since(ticket: M.Ticket) -> float:
    """When the ticket last came to wait for the person: an integration that failed does not count as coming again."""
    since = 0.0
    previous = ""
    for item in ticket.history:
        if item.state == M.AWAITING_HUMAN and previous not in (M.AWAITING_HUMAN, M.MERGING):
            since = item.ts
        previous = item.state
    return since or ticket.updated


def number(ticket_id: str) -> int:
    found = re.search(r"(\d+)\s*$", ticket_id)
    return int(found[1]) if found else 0


def _refused(profile: Profile, ticket: M.Ticket, tip: str, caller: str, pleno) -> str:
    """What ``integrate.request`` would refuse for this candidate asked by ``caller``, without writing anything."""
    if caller == "maestro" and pleno is not None:
        unmet = [what for what, _ in _unmet(profile, ticket, False)]
        if unmet:
            return (f"con el poder pleno se puede integrar aunque {'; '.join(unmet)}, pero saltarse una condición se "
                    f"pide de uno en uno y con su motivo: orq ticket integrate {ticket.id} --motivo \"…\"")
    elif caller == "maestro" and profile.integrate.by == "maestro":
        unmet = _unmet(profile, ticket, False)
        if unmet:
            return unmet[0][1]
    shown = ticket.delivered_commit or ""
    if tip and shown and tip != shown:
        return (f"la rama {branch_of(ticket)} cambió después de lo que se entregó (era {shown[:7]}, ahora está en "
                f"{tip[:7]}): eso no pasó por el revisor. Para integrarlo igualmente, suelto: orq ticket integrate "
                f"{ticket.id} --accept-changes. Para que se revise: orq ticket requeue {ticket.id}")
    return ""


def _doubted(ticket: M.Ticket) -> str:
    """Why a ticket the person has to decide on does not go in with the rest: its reviewer asks for changes with
    grave findings none of which orq could verify (``Ticket.waiting_for``), so nobody has settled them."""
    if (ticket.waiting_for() or {}).get("kind") != "unverified":
        return ""
    return (f"el revisor pide cambios con hallazgos graves sin cita verificada: decídelo antes. Si no aplican: orq "
            f"ticket resolve {ticket.id} <n> --why \"…\" (o intégralo suelto); si aplican, devuélvelo a su autor")


def _unchecked(ticket: M.Ticket, why: str) -> Left:
    """A ticket whose branch git could not check: out of the batch, and not said to be pending."""
    return Left(ticket.id, ticket.title, f"no se pudo comprobar su rama {branch_of(ticket)} ({why}): ni se integra ni se da "
                                         f"por integrada; vuelve a pedir el plan", unsure=True)


def candidates(profile: Profile, tickets: list[M.Ticket], *, caller: str = "humano",
               pleno=None) -> tuple[list[M.Ticket], list[Left]]:
    """The tickets the batch could take, and those that wait but stay out: whoever asks could not integrate them on
    their own, a review still has to be decided on (``_doubted``), or git could not say where their branch is."""
    found: list[M.Ticket] = []
    left: list[Left] = []
    waiting = [t for t in tickets if t.kind == "implement" and t.state == M.AWAITING_HUMAN and not t.merge_requested
               and t.delivered_commit]
    tips = _tips(profile.root, [branch_of(t) for t in waiting])
    for ticket in waiting:
        tip = tips[branch_of(ticket)]
        if not tip:
            exists, why = worktrees.check_branch(profile.root, branch_of(ticket))
            if exists is not False:
                left.append(_unchecked(ticket, why or "git no dijo en qué commit está"))
            continue
        why = _refused(profile, ticket, tip, caller, pleno) or _doubted(ticket)
        if why:
            left.append(Left(ticket.id, ticket.title, why))
        else:
            found.append(ticket)
    return found, left


def count(profile: Profile, tickets: list[M.Ticket], caller: str = "humano", pleno=None) -> int:
    """How many tickets «Integrar todos» would look at: the candidates, before the rehearsal."""
    try:
        return len(candidates(profile, tickets, caller=caller, pleno=pleno)[0])
    except Exception:
        return 0


Fits = Callable[[tuple[str, ...], str], "list[str] | None"]


def arrange(order: list[str], deps: dict[str, set[str]], files: dict[str, set[str]], fits: Fits,
            target: str = "la rama del proyecto", outside: dict[str, str] | None = None, against: str = ""
            ) -> tuple[list[tuple[str, str]], list[tuple[str, str, list[str], list[str]]]]:
    """The order of the batch, from the candidates by arrival (``order``), which tickets each one's branch is
    built on (``deps``; ``outside`` names those that are not candidates, with why), what each changes (``files``)
    and whether one enters cleanly after some others (``fits``). ``against``: how to name what the plan starts
    from when it is more than the project's branch (what is already asked for).

    Each pass places the first candidate, by arrival, whose dependencies are all placed and that enters cleanly
    on top of what is placed; after each one placed, those that did not enter before are tried again. Returns
    ``[(id, reason)]`` in order, and ``[(id, reason, files, clashes_with)]`` for what enters in no place."""
    outside = outside or {}
    against = against or target
    placed: list[str] = []
    reasons: dict[str, str] = {}
    first_clash: dict[str, tuple[int, list[str]]] = {}
    remaining = list(order)
    moved = True
    while moved and remaining:
        moved = False
        for candidate in remaining:
            if deps.get(candidate, set()) - set(placed):
                continue
            clash = fits(tuple(placed), candidate)
            if clash is not None:
                first_clash.setdefault(candidate, (len(placed), clash))
                continue
            reasons[candidate] = _reason(candidate, placed, order, deps, files, first_clash, against, fits)
            placed.append(candidate)
            remaining.remove(candidate)
            moved = True
            break
    out: list[tuple[str, str, list[str], list[str]]] = []
    for candidate in remaining:
        missing = sorted(deps.get(candidate, set()) - set(placed),
                         key=lambda i: (i not in order, order.index(i) if i in order else 0, i))
        if missing:
            named = ", ".join(f"{i} ({outside[i]})" if i in outside else i for i in missing)
            if all(outside.get(i, "").startswith("ya pedido") for i in missing):
                out.append((candidate, f"su rama está hecha sobre {named}: espera a que "
                                       f"{'entre' if len(missing) == 1 else 'entren'} y vuelve a pedirlo",
                            [], missing))
            else:
                out.append((candidate, f"su rama está hecha sobre {named}, que queda fuera del plan: va con "
                                       f"{'él' if len(missing) == 1 else 'ellos'}", [], missing))
            continue
        clash = fits(tuple(placed), candidate) or []
        if fits((), candidate) is not None:
            whom = [against]
        else:                           # the first of the plan after which it no longer enters
            whom = [next((placed[k - 1] for k in range(1, len(placed) + 1) if fits(tuple(placed[:k]), candidate)
                          is not None), against)]
        after = whom[0] if whom[0] != against else ""
        out.append((candidate, f"choca con {whom[0]} en {_some(clash, 5)}. "
                               f"{clash_text(candidate, target, _some(clash, 5), after)}", sorted(clash), whom))
    return [(p, reasons[p]) for p in placed], out


def _reason(candidate: str, placed: list[str], order: list[str], deps: dict[str, set[str]], files: dict[str, set[str]],
            first_clash: dict[str, tuple[int, list[str]]], target: str, fits: Fits) -> str:
    own = sorted(deps.get(candidate, set()), key=order.index)
    if own:
        return f"su rama está hecha sobre {', '.join(own)}"
    if candidate in first_clash:
        at, clash = first_clash[candidate]
        # the one placed since that made it enter: the first prefix it enters cleanly after
        helped = next((placed[k - 1] for k in range(at + 1, len(placed) + 1)
                       if fits(tuple(placed[:k]), candidate) is None), placed[-1])
        alone = fits((), candidate) is not None
        before = f"antes chocaba con {target}" if alone else "antes chocaba"
        return f"solo entra limpio después de {helped} ({before} en {_some(clash)})"
    shared = [(p, files.get(p, set()) & files.get(candidate, set())) for p in placed]
    shared = [(p, f) for p, f in shared if f]
    if shared:
        p, together = shared[-1]
        return f"va después de {p} porque tocan {_some(together)}"
    later = [o for o in order if candidate in deps.get(o, set()) and order.index(o) < order.index(candidate)]
    if later:
        return f"va antes de {', '.join(later)}, cuya rama está hecha sobre la suya"
    earlier = [o for o in order[:order.index(candidate)] if o not in placed]
    if earlier:
        return f"va antes de {', '.join(earlier)}, que llegó antes pero aún no entra limpio"
    return "llegó antes" if not placed else "por orden de llegada"


def target_of(profile: Profile) -> str:
    return profile.integrate.branch or worktrees.current_branch(profile.root) or ""


def _target_at(profile: Profile) -> tuple[str, str, str]:
    """``(target_of, its commit, its tree)`` in one process. Without the tree when something was missing and it was asked
    one by one; the name or the commit is empty when there is none."""
    given = profile.integrate.branch
    at = f"refs/heads/{given}" if given else "HEAD"
    said = worktrees.resolved(profile.root, f"{at}^{{commit}}", f"{at}^{{tree}}",
                              *([] if given else ["--abbrev-ref=loose", "HEAD"]))
    if said and (given or said[-1] != "HEAD"):
        return given or said[-1], said[0], said[1]
    target = target_of(profile)
    return target, _commit(profile.root, f"refs/heads/{target}") if target else "", ""


def _work_of(root: Path, ticket: M.Ticket) -> str:
    """The commit a ticket's work is at: what was delivered, or the tip of its branch."""
    return ticket.delivered_commit or _commit(root, f"refs/heads/{branch_of(ticket)}")


def _first(one: M.Ticket, one_own: frozenset[str], other: M.Ticket, other_own: frozenset[str]) -> bool:
    """Of two tickets whose branches share work neither has all of, whether ``one`` goes first: the other's work
    started inside it (``Ticket.base``, the commit its folder was made from) and not the other way round. Two made
    from the same commit (siblings) do not go one before the other; without a base nothing is guessed."""
    return bool(other.base and other.base in one_own and not (one.base and one.base in other_own))


def _shares(one: frozenset[str], other: frozenset[str], thirds: list[frozenset[str]]) -> bool:
    """Whether two branches share work of their own, not counting what is a third ticket's (the delivered commit
    both were made on, with its history)."""
    shared = one & other
    for third in thirds:
        shared -= third
    return bool(shared)


def _no_work(root: Path, ticket: M.Ticket, commit: str, delivered: set[str]) -> bool:
    """A branch that has nothing of its own yet: its tip is where it started, or what another ticket delivered."""
    return commit == ticket.base or (commit in delivered and commit != ticket.delivered_commit)


def _wants(ticket: M.Ticket) -> bool:
    return ticket.state == M.AWAITING_HUMAN and ticket.merge_requested


def plan(profile: Profile, tickets: list[M.Ticket], *, caller: str = "humano", pleno=None) -> Plan:
    """The plan of «Integrar todos» as it is now. Reads git and the tickets; changes nothing but loose objects."""
    target, base, tree = _target_at(profile)
    out = Plan(target=target or "?")
    if not target:
        out.problem = "la carpeta del proyecto no está en ninguna rama; di cuál recibe el trabajo en [integrate] branch"
        return out
    if not base:
        out.problem = f"no existe la rama {target}"
        return out
    try:
        return _plan(profile, tickets, out, target, base, tree, caller, pleno)
    except Stop as exc:
        out.places, out.problem = [], str(exc)
        return out


def _plan(profile: Profile, tickets: list[M.Ticket], out: Plan, target: str, base: str, tree: str, caller: str,
          pleno) -> Plan:
    root = profile.root
    waiting, out.left = candidates(profile, tickets, caller=caller, pleno=pleno)
    found: list[M.Ticket] = []
    inside: set[str] = set()            # what they bring is already in the project's branch: asking only closes them
    for t in waiting:
        # its branch is at what it delivered: ``candidates`` leaves out one that moved
        pending, why = check_left_out(profile, t, (t.delivered_commit or "", base, tree) if tree else None)
        if pending is None:
            out.left.append(_unchecked(t, why))
            continue
        found.append(t)
        if not pending:
            inside.add(t.id)
    unsure = {item.id for item in out.left if item.unsure}
    found.sort(key=lambda t: (awaiting_since(t), number(t.id), t.id))
    order = [t.id for t in found]
    by_id = {t.id: t for t in found}
    commits = {t.id: t.delivered_commit or "" for t in found}
    # only to say which of two goes first because of what both touch
    files = {t.id: _files(root, target, commits[t.id]) for t in found} if len(found) > 1 else {}
    # already asked for outside the plan (alone, or another batch): it goes first
    ahead = sorted((t for t in tickets if t.id not in by_id and (_wants(t) or t.state == M.MERGING)),
                   key=lambda t: (t.merge_requested_at, t.merge_batch_pos, t.id))
    ahead_commits = [(t.id, _work_of(root, t)) for t in ahead]
    ahead_commits = [(i, c) for i, c in ahead_commits if c]
    # which commits each one brings that the project's branch has not: one git call each
    own = {i: _own(root, commits[i], base) for i in order}
    # what other tickets delivered: the commit two branches were both made on is that ticket's work, not theirs
    delivered = {t.delivered_commit for t in tickets if t.delivered_commit}
    owns_of: dict[str, frozenset[str]] = {}

    def thirds(a: frozenset[str], b: frozenset[str], mine: set[str]) -> list[frozenset[str]]:
        out_ = []
        for c in sorted(delivered - mine):
            if c in a and c in b:
                if c not in owns_of:
                    owns_of[c] = _own(root, c, base)
                out_.append(owns_of[c])
        return out_

    deps: dict[str, set[str]] = {i: set() for i in order}
    for i in order:
        for o in order:
            if o == i or commits[o] == commits[i]:
                continue
            if commits[o] in own[i]:
                deps[i].add(o)                  # built on it
            elif (commits[i] not in own[o] and _first(by_id[o], own[o], by_id[i], own[i])
                  and _shares(own[i], own[o], thirds(own[i], own[o], {commits[i], commits[o]}))):
                deps[i].add(o)                  # they share work neither has all of (one did another round)
    for a, b in [(a, b) for a in order for b in order if order.index(a) < order.index(b) and commits[a] == commits[b]]:
        deps[b].add(a)                  # two tickets delivered the very same commit: the later one after the first
    # what is not in the project's branch and not on its way there: a branch built on it would bring that work in
    # (escalated, back with its author, a spike, one that whoever asks may not integrate, closed without integrating)
    left_ids = {item.id for item in out.left}
    ahead_ids = {t.id for t in ahead}
    outside: dict[str, str] = {}
    for t in tickets:
        if t.id in by_id or (t.merged_commit and t.id not in unsure) or t.kind not in ("implement", "spike"):
            continue
        if t.id in ahead_ids:
            why = "ya pedido, aún sin integrar"
        elif t.id in unsure:
            why = "no se pudo comprobar"
        else:
            why = "no la puedes integrar en el lote" if t.id in left_ids else t.state_label().lower()
        if t.state in M.TERMINAL_STATES:
            # closed: only what it delivered, and only if a candidate holds it (no git call)
            holders = [i for i in order if t.delivered_commit and t.delivered_commit in own[i]]
        else:
            commit = _work_of(root, t)
            if not commit or _no_work(root, t, commit, delivered):
                continue
            try:
                theirs = _own(root, commit, base)
            except Stop as exc:         # nor, then, which of the others are built on it
                raise Stop(f"{t.id}: {exc}") from None
            holders = [i for i in order if commit != commits[i] and commits[i] not in theirs and
                       (commit in own[i] or (_first(t, theirs, by_id[i], own[i]) and
                                             _shares(own[i], theirs, thirds(own[i], theirs, {commits[i], commit}))))]
        for i in holders:
            deps[i].add(t.id)
            outside[t.id] = why
    ahead_commits_of = dict(ahead_commits)
    # integrated ones a candidate holds the work of; not when the candidate is already on top of what went in
    integrated = {t.id: t.delivered_commit for t in tickets if t.merged_commit and t.delivered_commit}
    on_top = {(t.id, i) for t in tickets if t.id in integrated for i in order
              if integrated[t.id] in own[i] and _is_ancestor(root, t.merged_commit, commits[i])}
    out.rehearsed = has_merge_tree(root)
    losses: dict[str, tuple[str, list[str], bool]] = {}
    if out.rehearsed:
        rehearsal = Rehearsal(root, base, commits)
        out.ahead = rehearsal.ahead(ahead_commits)

        def fits(placed: tuple[str, ...], candidate: str) -> list[str] | None:
            clash = rehearsal.fits(placed, candidate)
            if clash is not None:
                return clash
            ours = rehearsal.acc(placed)
            stacked = [(d, _fork(root, commits[d], commits[candidate]), False) for d in sorted(deps[candidate])
                       if d in placed]
            stacked += [(d, c, d not in ahead_commits_of) for d, c in {**integrated, **ahead_commits_of}.items()
                        if c in own[candidate] and (d, candidate) not in on_top]
            for who, shared, went_in in stacked:
                lost = stacked_loss(root, ours, commits[candidate], shared) if shared else []
                if lost:
                    losses[candidate] = (who, lost, went_in)
                    return lost
            losses.pop(candidate, None)
            return None
    else:
        out.ahead = [i for i, _ in ahead_commits]

        def fits(placed, candidate):   # noqa: ARG001 - without a rehearsal everything "enters"
            return None
    against = f"{target} con lo ya pedido ({', '.join(out.ahead)})" if out.ahead else target
    placed, left = arrange(order, deps, files, fits, target, outside, against)
    out.places = [Place(i, by_id[i].title, why + (f"; lo que trae ya está en {target}: solo falta cerrarlo"
                                                  if i in inside else ""), commits[i]) for i, why in placed]
    for i, why, files_, whom in left:
        if i in losses and not (deps[i] - {p for p, _ in placed}):
            who, lost, went_in = losses[i]
            why, files_, whom = loss_text(i, who, lost, target, went_in), lost, [who]
        out.left.append(Left(i, by_id[i].title, why, files_, whom))
    return out


# -- integrating one on its own: what it should know first -----------------------------------------------------

def warnings_for(profile: Profile, tickets: list[M.Ticket], ticket_id: str) -> list[str]:
    """Before integrating one ticket on its own: whether its branch carries the work of another that waits, or
    another that waits touches the same files. It never stops anything; empty when there is nothing to say."""
    try:
        return _warnings(profile, tickets, ticket_id)
    except Exception:
        return []


def _warnings(profile: Profile, tickets: list[M.Ticket], ticket_id: str) -> list[str]:
    root = profile.root
    mine = next((t for t in tickets if t.id == ticket_id.upper()), None)
    if mine is None or not any(t.id != mine.id and t.kind in ("implement", "spike")
                               and t.state in (M.AWAITING_HUMAN, M.ESCALATED) for t in tickets):
        return []
    target, base, _ = _target_at(profile)
    if not base:
        return []
    own = _work_of(root, mine)
    if not own:
        return []
    others = []
    for other in tickets:
        if other.id == mine.id or other.kind not in ("implement", "spike"):
            continue
        if other.state not in (M.AWAITING_HUMAN, M.ESCALATED):
            continue
        commit = _work_of(root, other)
        # one built on this ticket is no reason to wait: this one goes first anyway
        if commit and commit != own and not _is_ancestor(root, commit, target) and not _is_ancestor(root, own, commit):
            others.append((other, commit))
    if not others:
        return []
    told: list[str] = []
    inside = [o.id for o, commit in others if _is_ancestor(root, commit, own)]
    for other_id in inside:
        told.append(f"{mine.id} trae dentro el trabajo de {other_id}, que aún no está integrado: intégralo antes, o "
                    f"usa --todos")
    files = _files(root, target, own)
    for other, commit in others:
        if other.id in inside:
            continue
        together = files & _files(root, target, commit)
        if together:
            told.append(f"{other.id}, que también te espera, toca lo mismo que {mine.id} ({_some(together)}): "
                        f"`orq ticket integrate --todos --plan` da el orden")
    return told


# -- the batch --------------------------------------------------------------------------------------------------

def new_id() -> str:
    return "L-" + time.strftime("%Y%m%d-%H%M%S")


def request_all(profile: Profile, box: Mailbox, the_plan: Plan, *, by: str = "humano", caller: str = "humano",
                pleno=None) -> tuple[str, list[str], str]:
    """Ask for every ticket of the plan, in its order, as one batch. Each goes through ``integrate.request``, with
    the rules of whoever asks. Returns ``(batch id, asked for, what stopped it)``: if one cannot be asked for, the
    ones after it are not either (they may be built on it)."""
    batch = new_id()
    asked: list[str] = []
    total = len(the_plan.places)
    for pos, place in enumerate(the_plan.places, 1):
        try:
            request(profile, box, place.id, by=by, caller=caller, pleno=pleno, batch=(batch, pos, total))
        except (Stop, MailboxError) as exc:
            _write_record(profile, batch, asked)
            return batch, asked, f"{place.id}: {exc}"
        asked.append(place.id)
    _write_record(profile, batch, asked)
    return batch, asked, ""


# -- what a batch was: its members (one that vanishes is missed) and whether it was told ---------------------------

def _record_dir(profile: Profile) -> Path:
    return Path(profile.state_dir) / "lotes"


def _write_record(profile: Profile, batch: str, ids: list[str]) -> None:
    if not ids:
        return
    try:
        folder = _record_dir(profile)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{batch}.json").write_text(json.dumps({"ids": ids}), encoding="utf-8")
    except OSError:
        pass                            # without it a member that vanishes from the top is not missed; gaps still are


def _record(profile: Profile, batch: str) -> list[str]:
    try:
        ids = json.loads((_record_dir(profile) / f"{batch}.json").read_text(encoding="utf-8")).get("ids") or []
        return [str(i) for i in ids]
    except (OSError, ValueError, AttributeError):
        return []


def _first_to_tell(profile: Profile, batch: str) -> bool:
    """Whether this one tells the batch: the first to create its mark does (another orq, or a second close after a
    save that failed, does not). If the mark cannot be written it tells: twice is better than never."""
    try:
        folder = _record_dir(profile)
        folder.mkdir(parents=True, exist_ok=True)
        os.close(os.open(folder / f"{batch}.avisado", os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except FileExistsError:
        return False
    except OSError:
        return True


#: how a batch ended, next to its record: ``lotes/<batch>.fin.json`` (a file of its own, so that the folder's time
#: changes when one ends and a reader need not open every record to see whether there is news)
END_SUFFIX = ".fin.json"


def _write_end(profile: Profile, batch: str, text: str, failed: str, *, stopped: bool) -> None:
    """Keep how a batch ended (the summary the person is told), for a screen that was not looking when it was told
    (the phone, rc/bridge.py). Once: a second close of the same batch does not move its time."""
    try:
        folder = _record_dir(profile)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{batch}{END_SUFFIX}"
        if path.exists():
            return
        path.write_text(json.dumps({"batch": batch, "at": round(time.time(), 1), "text": text, "failed": failed,
                                    "stopped": stopped}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass                            # the notice and the log still say it


def last_end(state_dir: Path) -> dict | None:
    """How the most recent batch ended: ``{"batch", "at", "text", "failed", "stopped"}``, or None."""
    folder = Path(state_dir) / "lotes"
    best: dict | None = None
    try:
        paths = list(folder.glob(f"*{END_SUFFIX}"))
    except OSError:
        return None
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("at"), (int, float)):
            continue
        if best is None or data["at"] > best["at"]:
            best = data
    if best is None:
        return None
    return {"batch": str(best.get("batch") or ""), "at": float(best["at"]), "text": str(best.get("text") or ""),
            "failed": str(best.get("failed") or ""), "stopped": bool(best.get("stopped"))}


def _gaps(members: list[M.Ticket]) -> list[str]:
    """Places of the batch below the last one there that no ticket holds: deleted, or a file that cannot be read."""
    there = {t.merge_batch_pos for t in members}
    return [f"el puesto {k}" for k in range(1, max(there, default=0)) if k not in there]


def _gone(profile: Profile, box: Mailbox, batch: str, members: list[M.Ticket]) -> list[str]:
    ids = {t.id for t in members}
    out = _gaps(members)
    for i in _record(profile, batch):
        if i in ids:
            continue
        try:
            box.get(i)
        except (MailboxError, OSError, ValueError):
            out.append(i)
    return out


def integrated(ticket: M.Ticket) -> bool:
    """Ended integrated: done, with the commit it became. One closed by hand without it is not."""
    return ticket.state == M.DONE and bool(ticket.merged_commit)


def _integrating(ticket: M.Ticket, busy: set[str]) -> bool:
    """An integration under way: moving the branch, or just started by an orq (``busy``) and not moving yet."""
    return ticket.state == M.MERGING or (ticket.id in busy and _wants(ticket))


def turn_wait(ticket: M.Ticket, tickets: list[M.Ticket], busy: set[str]) -> str:
    """Why a ticket of a batch may not start its integration now, or "" if it may: no integration of the project
    is under way, and every ticket before it in its batch is integrated. ``busy``: the tickets some orq works on."""
    for other in tickets:
        if other.id == ticket.id:
            continue
        if _integrating(other, busy):
            return f"{other.id} figura integrando" if other.id not in busy else f"se integra {other.id}"
        if other.merge_batch == ticket.merge_batch and other.merge_batch_pos < ticket.merge_batch_pos \
                and not integrated(other):
            return f"antes va {other.id}"
    gaps = _gaps([t for t in tickets if t.merge_batch == ticket.merge_batch and
                  t.merge_batch_pos <= ticket.merge_batch_pos])
    if gaps:
        return f"falta {gaps[0]} del lote (borrado o ilegible)"
    return ""


def its_turn(ticket: M.Ticket, tickets: list[M.Ticket], busy: set[str]) -> bool:
    return not turn_wait(ticket, tickets, busy)


def batch_integrating(tickets: list[M.Ticket], busy: set[str]) -> str:
    """The ticket of a batch whose integration is under way, if any: nothing else integrates meanwhile."""
    return next((t.id for t in tickets if t.merge_batch and _integrating(t, busy)), "")


def orphan_text(ticket_id: str, busy: set[str]) -> str:
    """What to say of an integration that figures as under way but no orq runs (``busy``), or ""."""
    return "" if ticket_id in busy else f"{ticket_id} figura integrando"


def _not_tried(ticket: M.Ticket) -> bool:
    return ticket.last_note.startswith("no se intentó:")


def _why(ticket: M.Ticket) -> str:
    """Why a ticket of the batch did not end integrated, in one line, from its history."""
    if ticket.state == M.CANCELLED:
        return "se canceló"
    if ticket.state == M.DONE and not ticket.merged_commit:
        return "se cerró sin integrar"
    if ticket.state not in (M.AWAITING_HUMAN, M.MERGING):
        return f"volvió a {ticket.state_label()}"
    note = ticket.last_note or ticket.state_label()
    note = note.strip().splitlines()[0] if note.strip() else ticket.state_label()
    note = re.sub(r"^no se integró:\s*", "", note)
    note = re.sub(r"^integrado en \S+ como \w+, pero (después falló:\s*)?", "", note)
    note = re.sub(r"\s*\((?:con:\s*)?`?orq [^)]*\)", "", note).strip()      # a command in brackets is for the terminal
    return note if len(note) <= 240 else note[:239] + "…"


def settle(hub, busy: set[str], tickets: list[M.Ticket] | None = None) -> list[str]:
    """Look at every batch with no integration under way: if one of its tickets did not end integrated (or no
    longer waits to be), the batch is closed (``close``). Returns what it told. ``busy``: the tickets some orq
    works on now; ``tickets``: the mailbox as just read, if the caller has it (nothing is written unless a batch
    ends)."""
    return settle_box(hub.profile, hub.mailbox, busy, tickets, note=hub.note)


def settle_box(profile: Profile, box: Mailbox, busy: set[str], tickets: list[M.Ticket] | None = None,
               note: Callable[[str], None] | None = None) -> list[str]:
    """``settle`` without a hub: before a plan, so that a batch that already stopped lets go of its tickets."""
    told: list[str] = []
    batches: dict[str, list[M.Ticket]] = {}
    for ticket in (tickets if tickets is not None else box.list()):
        if ticket.merge_batch:
            batches.setdefault(ticket.merge_batch, []).append(ticket)
    for batch, members in batches.items():
        if any(_integrating(t, busy) for t in members):
            continue
        pending = [t for t in members if _wants(t)]
        failed = [t for t in members if not _wants(t) and not integrated(t)]
        if pending and not failed and not _gaps(members):
            continue                                    # still going, in order
        text = close(profile, box, batch, note=note)
        if text:
            told.append(text)
    return told


def close(profile: Profile, box: Mailbox, batch: str, note: Callable[[str], None] | None = None) -> str:
    """End a batch: the ones still asked for are not tried (they say why, and the full power they were asked with
    writes that they were not done); then one notice with the whole batch, and every ticket leaves it. If one of
    them cannot be saved, nothing else is done now: the next look tries again, and the batch is told once.
    Returns the summary, or "" when it is left for the next look."""
    from . import pleno as P

    members = sorted((t for t in box.list() if t.merge_batch == batch), key=lambda t: (t.merge_batch_pos, t.id))
    failed = [t for t in members if not _wants(t) and not integrated(t)]
    culprit = next((t for t in failed if not _not_tried(t)), failed[0] if failed else None)
    gone = _gone(profile, box, batch, members)
    stuck = False
    for ticket in members:
        if not _wants(ticket):
            continue
        if culprit is not None:
            why = f"no se intentó: {culprit.id}, del mismo lote, no se integró: {_why(culprit)}"
        elif gone:
            why = f"no se intentó: falta {gone[0]} del mismo lote (borrado o ilegible)"
        else:
            why = "no se intentó: el lote se paró"
        try:
            now = box.get(ticket.id)
            grant = now.merge_pleno
            now.merge_requested, now.merge_pleno, now.merge_publish = False, None, False
            now.history.append(M.HistoryItem(state=now.state, by="orq", note=why))
            box.save(now)
        except (MailboxError, OSError):
            stuck = True
            continue
        if grant:
            try:
                P.write(profile.state_dir, P.NOT_DONE, id=grant, by="orq", what=f"integrar {ticket.id}",
                        ticket=ticket.id, motivo=why)
            except Exception:
                pass
    if stuck:
        return ""
    members = [box.get(t.id) for t in members]
    text = summary(members, culprit, gone)
    for ticket in members:
        try:
            ticket.merge_batch, ticket.merge_batch_pos = "", 0
            box.save(ticket)
        except (MailboxError, OSError):
            continue                    # the next look closes it again, without telling it again
    _write_end(profile, batch, text, culprit.id if culprit is not None else "", stopped=culprit is not None or bool(gone))
    if _first_to_tell(profile, batch):
        _tell(profile, note, batch, members, culprit, text)
    return text


def _unpublished(ticket: M.Ticket) -> bool:
    """Integrated, but the push it was asked with did not happen (its notice may be silenced inside a batch)."""
    return any(h.note.startswith(("NO se", "integrado en")) and ("NO se pudo publicar" in h.note or
                                                                   "NO se publicó" in h.note)
               for h in ticket.events[-3:])


def summary(members: list[M.Ticket], failed: M.Ticket | None, gone: list[str] | None = None) -> str:
    gone = gone or []
    went_in = [t for t in members if t.merged_commit]
    done = [t for t in members if integrated(t)]
    skipped = [t.id for t in members if not t.merged_commit and _not_tried(t)]
    parts = []
    if done:
        parts.append("entraron " + ", ".join(f"{t.id} ({(t.merged_commit or '')[:7]})" for t in done))
    if failed is not None:
        if failed.merged_commit:
            parts.append(f"{failed.id} quedó integrado como {failed.merged_commit[:7]}, pero {_why(failed)}")
        else:
            parts.append(f"no entró {failed.id}: {_why(failed)}")
        others = [t.id for t in members if t.id != failed.id and not integrated(t) and t.id not in skipped]
        if others:
            parts.append("tampoco terminaron " + ", ".join(others))
    if skipped:
        parts.append("no se intentaron " + ", ".join(skipped))
    if gone:
        parts.append(f"falta {', '.join(gone)} (borrado o ilegible)")
    unpublished = [t.id for t in members if t.merged_commit and _unpublished(t)]
    if unpublished:
        parts.append("sin publicar: " + ", ".join(unpublished))
    total = len(members) + len(gone)
    head = (f"Lote integrado: {len(went_in)} de {total}" if failed is None and not gone
            else f"Lote parado: {len(went_in)} de {total} integrados")
    return head + ". " + "; ".join(parts) + "."


def _tell(profile: Profile, note, batch: str, members: list[M.Ticket], failed: M.Ticket | None, text: str) -> None:
    """The one notice of a batch: in orq's log, and to the person away from the screen ([notify]). Always as a
    ticket that waits for the person («awaiting», on by default): whatever happened, the batch is theirs again."""
    from . import notices, notify

    if note is not None:
        try:
            note(f"{batch}: {text}")
        except Exception:
            pass
    head, _, rest = text.partition(". ")
    try:
        notify.send(profile, "awaiting", head, notices.reason(rest) if rest else head,
                    ticket=(failed.id if failed is not None else members[-1].id if members else ""))
    except Exception:
        pass
