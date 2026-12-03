"""Local record of what every run cost, to see which role or stage spends the most."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from .. import paths

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    project TEXT, ticket TEXT, agent_id TEXT, role TEXT,
    engine TEXT, lab TEXT, model TEXT, effort TEXT,
    session_id TEXT,
    turns INTEGER, input_tokens INTEGER, output_tokens INTEGER,
    thinking_tokens INTEGER, cache_read_tokens INTEGER,
    duration_s REAL, cost_usd REAL,
    ok INTEGER, end_reason TEXT
);
CREATE INDEX IF NOT EXISTS runs_ts ON runs (ts);
CREATE INDEX IF NOT EXISTS runs_session ON runs (session_id);
"""


class UsageDB:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (paths.data_dir() / "usage.sqlite")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript(_SCHEMA)
            columns = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
            if "cost_total" not in columns:
                # the session total the CLI reported (Claude), next to what the run cost: see session_total
                db.execute("ALTER TABLE runs ADD COLUMN cost_total REAL")
            for column in ("input_total", "output_total", "cache_total", "thinking_total"):
                if column not in columns:
                    # the conversation's tokens the CLI reported (agy), next to this run's: see session_tokens
                    db.execute(f"ALTER TABLE runs ADD COLUMN {column} INTEGER")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def record(self, **row: object) -> None:
        row.setdefault("ts", time.time())
        columns = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        try:
            with self._connect() as db:
                db.execute(f"INSERT INTO runs ({columns}) VALUES ({marks})", list(row.values()))
        except sqlite3.Error:
            pass  # accounting must never stop the work

    def session_total(self, session_id: str | None) -> float:
        """The last total a session's CLI reported: what a resumed Claude session had already cost.

        Rows written before orq kept ``cost_total`` hold that total in ``cost_usd`` (Claude's total was
        taken as the run's cost); ``orq doctor --costes --aplicar`` moves it to ``cost_total``."""
        if not session_id:
            return 0.0
        try:
            with self._connect() as db:
                row = db.execute(
                    "SELECT COALESCE(cost_total, cost_usd) FROM runs WHERE session_id = ? "
                    "AND COALESCE(cost_total, cost_usd) > 0 ORDER BY ts DESC, id DESC LIMIT 1", (session_id,)).fetchone()
        except sqlite3.Error:
            return 0.0
        return float(row[0]) if row else 0.0

    def session_tokens(self, session_id: str | None) -> tuple[int, int, int, int]:
        """The last tokens read, written, read from cache and spent thinking an agy conversation reported, for a
        run that resumes it.

        Rows written before orq kept ``input_total`` hold those totals in ``input_tokens`` and its neighbours:
        agy's usage counted the whole conversation and orq took it as the run's own."""
        if not session_id:
            return (0, 0, 0, 0)
        try:
            with self._connect() as db:
                row = db.execute(
                    "SELECT COALESCE(input_total, input_tokens), COALESCE(output_total, output_tokens), "
                    "COALESCE(cache_total, cache_read_tokens), COALESCE(thinking_total, thinking_tokens) FROM runs "
                    "WHERE session_id = ? AND engine = 'agy' ORDER BY ts DESC, id DESC LIMIT 1", (session_id,)).fetchone()
        except sqlite3.Error:
            return (0, 0, 0, 0)
        return tuple(int(x or 0) for x in row) if row else (0, 0, 0, 0)

    def by_agent(self) -> dict[str, dict]:
        """Every run's row by agent id: what the mailbox did not keep of old runs (cache, thinking)."""
        try:
            with self._connect() as db:
                db.row_factory = sqlite3.Row
                rows = db.execute("SELECT agent_id, session_id, engine, ts, input_tokens, output_tokens, "
                                  "cache_read_tokens, thinking_tokens, cache_total, thinking_total FROM runs "
                                  "WHERE agent_id IS NOT NULL ORDER BY ts, id").fetchall()
        except sqlite3.Error:
            return {}
        return {row["agent_id"]: dict(row) for row in rows}

    def recent(self, limit: int = 20, project: str | None = None, since: float = 0.0) -> list[dict]:
        """The latest runs, newest first."""
        query = ("SELECT ts, project, ticket, role, engine, lab, model, effort, turns, input_tokens, output_tokens, "
                 "cost_usd, duration_s, ok, end_reason FROM runs WHERE ts >= ?")
        args: list[object] = [since]
        if project:
            query += " AND project = ?"
            args.append(project)
        query += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        try:
            with self._connect() as db:
                db.row_factory = sqlite3.Row
                return [dict(row) for row in db.execute(query, args)]
        except sqlite3.Error:
            return []

    def spent(self, since: float = 0.0, project: str | None = None) -> float:
        """What the runs since a moment would have cost by API, as their CLIs reported it."""
        query = "SELECT COALESCE(SUM(cost_usd),0) FROM runs WHERE ts >= ?"
        args: list[object] = [since]
        if project:
            query += " AND project = ?"
            args.append(project)
        try:
            with self._connect() as db:
                return float(db.execute(query, args).fetchone()[0] or 0.0)
        except sqlite3.Error:
            return 0.0

    def totals(self, since: float = 0.0, project: str | None = None) -> list[tuple]:
        """(lab, model, runs, input, output, cost) since a moment, largest spender first."""
        query = (
            "SELECT lab, model, COUNT(*), COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0), "
            "COALESCE(SUM(cost_usd),0) FROM runs WHERE ts >= ?"
        )
        args: list[object] = [since]
        if project:
            query += " AND project = ?"
            args.append(project)
        query += " GROUP BY lab, model ORDER BY SUM(output_tokens) DESC"
        try:
            with self._connect() as db:
                return list(db.execute(query, args))
        except sqlite3.Error:
            return []
