"""``orq doctor --costes``: what each Claude run really cost, recomputed from the session totals saved before.

Until orq 0.2, the cost of a run was Claude's ``total_cost_usd``, which is the whole session's total: a
ticket that resumed its author's session three times counted the first run four times (and showed more than
twice what its work cost). The total is still in the records, so each run's share is that total
minus the one before it in the same session (``adapters.claude.run_cost``).

Nothing is written without ``aplicar``; when it is, the usage database and every ticket changed are copied
first. Running it twice changes nothing more: a run that already has its total is left as it is.
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..adapters.claude import run_cost
from .mailbox import atomic_write_text
from .models import Ticket


@dataclass
class TicketFix:
    project: str
    ticket: str
    title: str
    before: float
    after: float


@dataclass
class Report:
    usage_before: float = 0.0
    usage_after: float = 0.0
    usage_rows: int = 0
    #: tickets whose runs only gain the session total they lacked: their cost does not change
    unchanged: int = 0
    tickets: list[TicketFix] = field(default_factory=list)
    backups: list[Path] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.usage_rows or self.tickets or self.unchanged)


def _shares(items: list[tuple[float, float]]) -> list[tuple[float, float] | None]:
    """For one session's runs in order, as (cost, total) with total 0 when not kept: the (cost, total) each
    legacy run should have, or None for a run that is already right."""
    out: list[tuple[float, float] | None] = []
    before = 0.0
    for cost, total in items:
        if total > 0:                       # written by orq 0.2 or later, or already fixed
            out.append(None)
            before = total
        elif cost > 0:                      # legacy: the cost is the session total
            out.append((run_cost(cost, before), cost))
            before = cost
        else:
            out.append(None)
    return out


def fix_usage(db_path: Path, apply: bool, report: Report) -> None:
    if not db_path.exists():
        return
    db = sqlite3.connect(db_path, timeout=10)
    try:
        columns = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
        if "cost_total" not in columns:
            db.execute("ALTER TABLE runs ADD COLUMN cost_total REAL")
        rows = list(db.execute(
            "SELECT id, session_id, COALESCE(cost_usd, 0), COALESCE(cost_total, 0) FROM runs "
            "WHERE engine = 'claude' AND session_id IS NOT NULL AND session_id != '' ORDER BY session_id, ts, id"))
        sessions: dict[str, list[tuple[int, float, float]]] = {}
        for row_id, session, cost, total in rows:
            sessions.setdefault(session, []).append((row_id, float(cost), float(total)))
        updates: list[tuple[float, float, int]] = []
        for runs in sessions.values():
            for (row_id, cost, _), fixed in zip(runs, _shares([(c, t) for _, c, t in runs])):
                report.usage_before += cost
                if fixed is None:
                    report.usage_after += cost
                    continue
                report.usage_after += fixed[0]
                updates.append((fixed[0], fixed[1], row_id))
        report.usage_rows = len(updates)
        if apply and updates:
            backup = db_path.with_name(f"{db_path.name}.bak-costes-{time.strftime('%Y%m%d-%H%M%S')}")
            db.commit()
            shutil.copy2(db_path, backup)
            report.backups.append(backup)
            db.executemany("UPDATE runs SET cost_usd = ?, cost_total = ? WHERE id = ?", updates)
            db.commit()
    finally:
        db.close()


def fix_project(state_dir: Path, apply: bool, report: Report, stamp: str) -> None:
    folder = state_dir / "mailbox"
    if not folder.is_dir():
        return
    tickets: dict[Path, Ticket] = {}
    for path in sorted(folder.glob("*.json")):
        try:
            tickets[path] = Ticket.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception:
            continue                        # an unreadable ticket is left alone
    sessions: dict[str, list[tuple[Path, int]]] = {}
    for path, ticket in tickets.items():
        for i, run in enumerate(ticket.runs):
            if run.engine == "claude" and run.session_id:
                sessions.setdefault(run.session_id, []).append((path, i))
    before = {path: sum(r.cost_usd or 0 for r in t.runs) for path, t in tickets.items()}
    touched: set[Path] = set()
    for refs in sessions.values():
        refs.sort(key=lambda ref: tickets[ref[0]].runs[ref[1]].started)
        runs = [tickets[p].runs[i] for p, i in refs]
        for (path, _), run, fixed in zip(refs, runs, _shares([(r.cost_usd or 0, r.cost_total_usd or 0) for r in runs])):
            if fixed is not None:
                run.cost_usd, run.cost_total_usd = fixed
                touched.add(path)
    project = state_dir.name.rsplit("-", 1)[0]
    for path in sorted(touched):
        ticket = tickets[path]
        after = sum(r.cost_usd or 0 for r in ticket.runs)
        if before[path] - after >= 0.005:   # a ticket whose sessions never resumed only gains its totals
            report.tickets.append(TicketFix(project, ticket.id, ticket.title, before[path], after))
        else:
            report.unchanged += 1
        if apply:
            backup = state_dir / "backups" / f"costes-{stamp}"
            backup.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backup / path.name)
            if backup not in report.backups:
                report.backups.append(backup)
            # written as it is, without touching ``updated``: the ticket did not change, only its accounts
            atomic_write_text(path, ticket.model_dump_json(indent=2))


def recompute(data_dir: Path, apply: bool = False) -> Report:
    report = Report()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    fix_usage(data_dir / "usage.sqlite", apply, report)
    states = data_dir / "state"
    if states.is_dir():
        for state_dir in sorted(p for p in states.iterdir() if p.is_dir()):
            fix_project(state_dir, apply, report, stamp)
    return report


def render(report: Report, applied: bool) -> str:
    if not report.changed:
        return "Los costes ya están bien: ninguna ejecución de Claude guarda el total de su sesión como su coste.\n"
    lines = ["Coste de cada ejecución de Claude, contado como la diferencia con la anterior de su sesión:", ""]
    if report.usage_rows:
        lines.append(f"  usage.sqlite: {report.usage_rows} ejecuciones; {report.usage_before:,.2f} $ → "
                     f"{report.usage_after:,.2f} $")
    if report.tickets:
        before = sum(t.before for t in report.tickets)
        after = sum(t.after for t in report.tickets)
        lines.append(f"  tickets:      {len(report.tickets)}; {before:,.2f} $ → {after:,.2f} $")
        lines.append("")
        for fix in sorted(report.tickets, key=lambda t: t.before - t.after, reverse=True)[:15]:
            lines.append(f"  {fix.project:<14} {fix.ticket:<7} {fix.before:>8.2f} $ → {fix.after:>7.2f} $  {fix.title[:60]}")
        if len(report.tickets) > 15:
            lines.append(f"  … y {len(report.tickets) - 15} más")
    if report.unchanged:
        lines.append(f"  ({report.unchanged} tickets más solo guardan el total de su sesión: su coste no cambia)")
    lines.append("")
    if applied:
        lines.append("Hecho. Copias de lo que había:")
        lines += [f"  {path}" for path in report.backups]
    else:
        lines.append("No se ha cambiado nada. Para guardarlo: orq doctor --costes --aplicar "
                     "(mejor con las sesiones de orq cerradas)")
    return "\n".join(lines) + "\n"
