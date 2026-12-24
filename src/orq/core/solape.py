"""A new ticket that names files another open ticket names, or has already changed in its branch: said on creating it.

Otherwise the clash only shows when integrating (core/lote.py), and each one costs a round of correction. It is only a
warning, with ``--despues-de`` as the suggestion: nothing about what can be created changes.

Only concrete files of the new ticket (``--allow``, and the ``--context`` it may write) are compared, so a wide
pattern (``tests/**``) or a folder never warns on its own. Git is only read, locally and within ``BUDGET_S``;
whatever fails here leaves the ticket created, with less (or nothing) said.
"""

from __future__ import annotations

import posixpath
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from ..config import Profile
from . import despues, lote, models as M
from .context import _inside_project, split_part
from .integrate import branch_of
from .mailbox import Mailbox
from .review import _glob

#: the kinds that write code: only these clash, on either side
KINDS = ("implement", "spike", "validator")
#: the longest all the git looks at the branches may take, in seconds
BUDGET_S = 5.0
#: how many of them run at the same time
GIT_AT_ONCE = 8
#: how many files of one ticket are named
SHOWN = 8


@dataclass
class Overlap:
    ticket: M.Ticket
    files: list[str]
    #: those of ``files`` its branch has already changed
    changed: set[str]


def concrete(root: Path, names: list[str]) -> set[str]:
    """The files of the project that a list of ``--allow`` and ``--context`` names one by one: no pattern, no folder,
    nothing outside the project. A file that does not exist yet counts."""
    out = set()
    for name in names:
        text = str(name).strip().replace("\\", "/")
        if not text or "://" in text or text.endswith("/"):
            continue
        if any(char in text for char in "*?[") and not (root / text).is_file():
            continue                        # a pattern; a file really called «[id].py» is one file
        text = posixpath.normpath(_inside_project(text, root).replace("\\", "/"))
        if Path(text).is_absolute() or text.split("/")[0] in (".", "..") or (root / text).is_dir():
            continue
        out.add(text)
    return out


def _named(root: Path, ticket: M.Ticket) -> set[str]:
    """The concrete files a ticket names and may write: those of its ``--allow``, and those of its ``--context`` that
    the ``--allow`` lets it write (all of them without one). A file only read clashes with nobody: most tickets are
    given the same documents."""
    allowed = ticket.scope.allowed_write_globs
    read = concrete(root, [split_part(root, name, ticket.base)[0] for name in ticket.context_files])
    if allowed:
        read = {name for name in read if any(_glob(name, pattern) for pattern in allowed)}
    return concrete(root, allowed) | read


def _waited(ticket: M.Ticket, open_ones: dict[str, M.Ticket]) -> set[str]:
    """What the ticket will wait for: what it names, and what those that have not started wait for in turn."""
    seen: set[str] = set()
    queue = list(ticket.after)
    while queue:
        ticket_id = queue.pop()
        if ticket_id in seen:
            continue
        seen.add(ticket_id)
        named = open_ones.get(ticket_id)
        if named is not None and not despues.started(named):
            queue += named.after
    return seen


def _branch_files(profile: Profile, others: list[M.Ticket], wanted: set[str]) -> tuple[dict[str, set[str]], bool]:
    """Which of ``wanted`` each ticket's branch has already changed against the project's branch, and whether every
    branch could be looked at."""
    deadline = time.monotonic() + BUDGET_S

    def git(*args: str) -> str | None:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        code, out = lote._git(profile.root, *args, timeout=left)
        return out if code == 0 else None

    found: dict[str, set[str]] = {}
    complete = True
    try:
        target = lote.target_of(profile)
        refs = git("for-each-ref", "--format=%(objectname) %(refname)", "refs/heads")
        tips = {ref: commit for commit, _, ref in (line.partition(" ") for line in (refs or "").splitlines())}
        base = tips.get(f"refs/heads/{target}")
        if not base:
            return found, False
        heads = {other.id: tips.get(f"refs/heads/{branch_of(other)}") for other in others}
        # not started, or nothing of its own: not asked
        heads = {ticket_id: tip for ticket_id, tip in heads.items() if tip and tip != base}

        def changed(tip: str) -> str | None:
            # --no-renames: the old name of a renamed file clashes too
            return git("-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", f"{base}...{tip}")

        # one git call per branch: side by side, so that many open tickets do not add up
        with ThreadPoolExecutor(max_workers=GIT_AT_ONCE) as pool:
            asked = list(set(heads.values()))
            said = dict(zip(asked, pool.map(changed, asked)))
        for ticket_id, tip in heads.items():
            if said[tip] is None:
                complete = False
            else:
                found[ticket_id] = wanted & set(lote._names(said[tip]))
    except Exception:
        return found, False
    return found, complete


def overlaps(profile: Profile, tickets: list[M.Ticket], ticket: M.Ticket) -> tuple[list[Overlap], bool]:
    """The open tickets the new one clashes with and does not wait for, and whether their branches were all seen."""
    wanted = _named(profile.root, ticket) if ticket.kind in KINDS else set()
    if not wanted:
        return [], True
    open_ones = {t.id: t for t in tickets if t.id != ticket.id and t.state not in M.TERMINAL_STATES}
    waited = _waited(ticket, open_ones)
    others = [t for t in open_ones.values() if t.kind in KINDS and t.id not in waited
              # a validator and the ticket whose tests it writes are meant to work on the same
              and t.id != ticket.validates and t.validates != ticket.id
              # integrated, with only a closing step left: nobody would have to wait for it
              and not (t.merged_commit and not despues.standing(profile, t))]
    if not others:
        return [], True
    changed, complete = _branch_files(profile, others, wanted)
    out = []
    for other in sorted(others, key=lambda t: (lote.number(t.id), t.id)):
        in_branch = changed.get(other.id, set())
        together = in_branch | (wanted & _named(profile.root, other))
        if together:
            out.append(Overlap(other, sorted(together), in_branch))
    return out, complete


def warning(profile: Profile, box: Mailbox, ticket: M.Ticket) -> list[str]:
    """The lines to say after creating ``ticket``; empty when there is nothing to say or it could not be looked at."""
    try:
        found, complete = overlaps(profile, box.list(), ticket)
        lines = []
        for item in found:
            files = [f"{name} (ya cambiado en su rama)" if name in item.changed else name for name in item.files[:SHOWN]]
            more = f" y {len(item.files) - SHOWN} más" if len(item.files) > SHOWN else ""
            lines.append(f"Aviso: {ticket.id} toca lo mismo que {item.ticket.id} {lote._short(item.ticket.title)} "
                         f"({item.ticket.state_label().lower()}): {', '.join(files)}{more}.")
        if found:
            ids = [item.ticket.id for item in found]
            lines.append(f"Si debe ir detrás: {' '.join(f'--despues-de {i}' for i in ids)} al crearlo; como ya está "
                         f"creado, orq ticket despues {ticket.id} {' '.join(f'--de {i}' for i in ids)} antes de que "
                         f"arranque.")
        if not complete:
            lines.append("Aviso: no se pudieron mirar todas las ramas de los tickets abiertos: el solape puede estar "
                         "incompleto.")
        return lines
    except Exception:
        return []                           # a warning never gets in the way of the ticket
