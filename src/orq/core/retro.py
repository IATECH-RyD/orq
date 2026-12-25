"""The card of a closed ticket: what it cost and where it stuck, for ``orq rsi`` to learn from.

When a ticket ends (done, cancelled or failed) one line goes to ``state/<proyecto>/retro.jsonl`` with what orq
already knows of it, gathered in one place: rounds and how the blocking findings evolved, the corrected cost
and tokens per role, which corrections of its author started in a clean session, why it escalated, notes, minutes waiting for permissions, gates that failed and how long
each took, the models of each role, and the clashes of its branch with the project's (``Ticket.clashes``) with the
corrections they cost. Nothing is asked of any model. A ticket that is reopened and closed
again gets a new card.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import worktrees
from .models import TERMINAL_STATES, Ticket

FILE = "retro.jsonl"
_GATE_FAIL = re.compile(r"la compuerta «([^»]+)» falló")


#: what a clash is: of text (git), or of behaviour (an integration gate that passed before joining both branches)
TEXT, JOINED = "texto", "al juntar"
#: how it ended: orq put both together by itself, it waits for whoever leads, or its author had to correct it
BY_ORQ, ESCALATED, BY_AUTHOR = "orq", "escaló", "autor"
_TICKET = re.compile(r"\bT-\d+\b")
MAX_FILES = 50


# -- clashes with the project's branch (``Ticket.clashes``) ------------------------------------------------

def clash(box, ticket_id: str, root: Path, ours: str, theirs: str, *, where: str, outcome: str = ESCALATED,
          files: list[str] | None = None, gate: str = "") -> str:
    """Write down on the ticket that its branch (``ours``) clashed with the project's (``theirs``), and with which
    tickets: those whose work, not in ``ours``, touches the same ``files``. ``gate``: no text clashed, but that
    integration gate failed once joined; then, all that came in. Only a measure: it never raises, and returns why it
    could not be written ("" when it was)."""
    try:
        files = [worktrees.unquoted(name) for name in files or []][:MAX_FILES]
        kind = JOINED if gate else TEXT
        still = _open(box.get(ticket_id))
        if still and (still["kind"], still["files"], still["target"], still.get("gate", "")) == (kind, files, theirs, gate):
            return ""                   # the same one, found again: nobody has solved it yet
        with_, commits = _with(box, ticket_id, worktrees.came_in(root, ours, theirs, files))
        item = {"at": time.time(), "kind": kind, "where": where, "files": files, "with": with_, "commits": commits,
                "target": theirs, "outcome": outcome, "rounds": 0, "settled": 0.0}
        if gate:
            item["gate"] = gate
        ticket = box.get(ticket_id)
        if outcome == BY_ORQ:
            item["settled"] = item["at"]
        else:
            settle(ticket)              # what there is to solve now is this one: a correction is counted once
        ticket.clashes = [*(ticket.clashes or []), item]
        box.save(ticket)
        return ""
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"


def _with(box, ticket_id: str, came: list[tuple[str, str]]) -> tuple[list[str], list[str]]:
    """The tickets behind those commits (by the commit each became, else by the T-NNN in its subject), and the short
    hashes of those that say none."""
    merged = {t.merged_commit: t.id for t in box.list() if t.merged_commit} if came else {}
    tickets: list[str] = []
    commits: list[str] = []
    for sha, subject in came:
        named = _TICKET.search(subject)
        who = merged.get(sha) or (named[0] if named else "")
        if not who:
            commits.append(sha[:9])
        elif who != ticket_id and who not in tickets:
            tickets.append(who)
    return tickets[:10], commits[:5]


def _open(ticket: Ticket) -> dict | None:
    """The clash not solved yet, if there is one (never more: ``clash``)."""
    return next((c for c in ticket.clashes or [] if not c.get("settled")), None)


def author_turn(ticket: Ticket) -> None:
    """Its author worked with a clash to solve: it went back to its author, and that turn is what it cost."""
    item = _open(ticket)
    if item is not None:
        item["outcome"] = BY_AUTHOR
        item["rounds"] = int(item.get("rounds") or 0) + 1


def settle(ticket: Ticket) -> None:
    """Both branches are together and the gates pass: the author's turns from now on are not for that clash."""
    item = _open(ticket)
    if item is not None:
        item["settled"] = time.time()


def joined(ticket: Ticket) -> None:
    """orq put the ticket's branch together with the project's: from now on, no clash written means none."""
    if ticket.clashes is None:
        ticket.clashes = []


def _permission_waits(state_dir: Path, ticket_id: str) -> tuple[int, float]:
    count, seconds = 0, 0.0
    folder = state_dir / "decisions"
    for path in folder.glob("D-*.json") if folder.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("kind") != "permiso" or ticket_id not in (data.get("tickets") or []):
            continue
        count += 1
        seconds += max(0.0, float(data.get("updated") or 0) - float(data.get("created") or 0))
    return count, seconds


def _notes(state_dir: Path, ticket_id: str) -> int:
    folder = state_dir / "notes"
    total = 0
    for path in folder.glob(f"{ticket_id}*.jsonl") if folder.is_dir() else []:
        try:
            total += sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
        except OSError:
            continue
    return total


def _gates(ticket: Ticket) -> list[dict]:
    """The gates of its last pass and, under ``unstable``, every time one of them passed only when run again
    (``retry_cmd``), whenever that was; one that was unstable only in the integration gets its own entry. A pass that
    needed a retry has no duration (it adds up two runs: not how long the gate usually takes,
    ``compuertas.usual_seconds``)."""
    out = [{"gate": g.get("gate"), "ok": g.get("ok"), "seconds": None if g.get("retry") else g.get("seconds")}
           for g in ticket.evidence]
    for event in ticket.unstable:
        entry = next((g for g in out if g["gate"] == event.get("gate")), None)
        if entry is None:
            entry = {"gate": event.get("gate"), "ok": True, "seconds": None}
            out.append(entry)
        entry.setdefault("unstable", []).append({k: event.get(k) for k in ("tests", "code", "where", "at")})
    return out


def card(ticket: Ticket, state_dir: Path) -> dict:
    from .review import blocking_by_round

    by_role: dict[str, dict] = {}
    for run in ticket.runs:
        role = by_role.setdefault(run.role, {"runs": 0, "cost_usd": 0.0, "tokens": 0, "models": []})
        role["runs"] += 1
        role["cost_usd"] = round(role["cost_usd"] + (run.cost_usd or 0), 4)
        role["tokens"] += (run.tokens_in or 0) + (run.tokens_out or 0)
        label = f"{run.engine}:{run.model}" + (f"@{run.effort}" if run.effort else "")
        if label not in role["models"]:
            role["models"].append(label)
    severities: dict[str, int] = {}
    resolved = 0
    for verdict in ticket.verdicts:
        for item in verdict.get("items") or []:
            severities[item.get("severity") or "?"] = severities.get(item.get("severity") or "?", 0) + 1
            resolved += 1 if item.get("resolved") else 0
    escalations = [h.note for h in ticket.events if h.state == "ESCALATED"]
    waits, waited = _permission_waits(state_dir, ticket.id)
    closed = ticket.history[-1].ts if ticket.history else time.time()
    return {
        "ticket": ticket.id, "kind": ticket.kind, "title": ticket.title[:120], "state": ticket.state,
        "created": ticket.created, "closed": closed, "hours": round((closed - ticket.created) / 3600, 2),
        "rounds": ticket.round, "max_rounds": ticket.max_rounds,
        "author": ticket.author.label() if ticket.author else None,
        "reviewers": [r.label() for r in ticket.reviews],
        "cost_usd": round(sum(r.cost_usd or 0 for r in ticket.runs), 4),
        "tokens": sum((r.tokens_in or 0) + (r.tokens_out or 0) for r in ticket.runs),
        "by_role": by_role,
        "verdicts": [str(v.get("verdict")) for v in ticket.verdicts if v.get("mode") != "asset"],
        "blocking_by_round": blocking_by_round(ticket.verdicts),
        "findings": severities, "resolved": resolved,
        "escalations": escalations[-5:],
        "gate_failures": sorted({m for h in ticket.events for m in _GATE_FAIL.findall(h.note or "")}),
        "gates": _gates(ticket),
        # None: not measured, which is not the same as none
        "clashes": None if ticket.clashes is None else [dict(c) for c in ticket.clashes],
        "clash_rounds": None if ticket.clashes is None else sum(int(c.get("rounds") or 0) for c in ticket.clashes),
        "notes": _notes(state_dir, ticket.id),
        "permission_requests": waits, "permission_wait_min": round(waited / 60, 1),
        "merge_steps": [{"step": s.get("key"), "state": s.get("state"),
                         "seconds": round(float(s.get("end") or 0) - float(s.get("start") or 0), 1)
                         if s.get("start") and s.get("end") else None} for s in ticket.merge_steps],
        "merged": ticket.merged_commit,
        # what the evaluation of models reads (core/evaluacion.py), kept here too in case the mailbox goes
        "declared_difficulty": ticket.difficulty, "created_by": ticket.created_by,
        "created_by_model": ticket.created_by_model, "fixes": list(ticket.fixes),
        "cancel_reason": ticket.cancel_reason, "diff": ticket.diff,
        "criteria": len(ticket.acceptance_criteria),
        # corrections of its author that started in a clean session ([limits] fresh_correction_at), to compare what
        # correcting cost that way with resuming (each run says which it was and how much its calls read at the end)
        "fresh_corrections": sum(1 for r in ticket.runs if r.fresh),
        "runs": [{"role": r.role, "label": f"{r.engine}:{r.model}" + (f"@{r.effort}" if r.effort else ""),
                  "round": r.round,
                  "minutes": round(max(0.0, (r.ended or r.started) - r.started - r.lock_wait_s) / 60, 2),
                  "tokens_in": r.tokens_in, "tokens_out": r.tokens_out, "cost_usd": r.cost_usd, "ok": r.ok,
                  "fresh": r.fresh, "context_tokens": r.context_tokens}
                 for r in ticket.runs],
    }


def write(state_dir: Path, ticket: Ticket) -> None:
    """Append the card of a ticket that just closed. Never raises: a card must not stop the work."""
    try:
        line = json.dumps(card(ticket, state_dir), ensure_ascii=False, default=str)
        with (state_dir / FILE).open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def on_save(state_dir: Path, ticket: Ticket) -> None:
    """Called by the mailbox on every save: the card once per close."""
    if ticket.state in TERMINAL_STATES:
        if not ticket.retro_at:
            ticket.retro_at = time.time()
            write(state_dir, ticket)
    elif ticket.retro_at:
        ticket.retro_at = 0.0           # reopened: its next close gets a new card


def cards(state_dir: Path) -> list[dict]:
    try:
        lines = (state_dir / FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out
