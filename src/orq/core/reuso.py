"""Not running a gate again on exactly the same content (``[integrate] reuse_gates``).

A ticket passes its gates (a suite of a quarter of an hour) and, when it is integrated, the integration gates ran
again on the merged commit. When the ticket's branch was up to date on the project's branch, that commit's tree is,
byte for byte, the one the gate passed on minutes before. So each good pass is written down, and a later run of the
same gate on the same tree, within a time limit, is skipped and says why.

- **What is written** (``remember``): the gate's name, its fingerprint (``fingerprint``), the git tree it ran on
  (``HEAD^{tree}``), the commit, when, for which ticket and where (ticket or integration). Only good passes, and
  only when the folder had nothing uncommitted in files git follows when the gate started (``clean_tree``): what
  ran was then exactly that tree.
- **What is looked up** (``find``): the same gate, the same fingerprint, the same tree, not older than
  ``reuse_gates_minutes`` (nor from the future). Anything else, or anything that cannot be read, is no record:
  the gate runs.
- **Which gates** (``GateSpec.may_reuse``): by default those that declare no ``locks`` nor ``needs``. One that
  needs Unity or a device depends on something outside the tree; the profile may say otherwise per gate
  (``reusable``).
- **What it does not see**: the fingerprint holds no environment variable, no file git ignores (a generated or
  copied file, what ``[worktrees]`` links or copies), no version of a tool. And reusing at integration time drops the
  one run in a clean folder: a gate that passed in the ticket's folder thanks to an ignored or generated file is
  not caught there. That is the price of switching it on.
- **After the run** the folder is looked at again: a gate that changed a file git follows, or moved ``HEAD``, checked
  something other than the tree it started on, and is not written.

One small file per (gate, fingerprint, tree), written atomically: two orq writing at once replace each other's
file whole, never mix it, and a file cut half way or broken by hand is ignored. Nothing here raises: at worst the
gate runs, as it did before this existed.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from pathlib import Path

from . import gitops
from .mailbox import atomic_write_text

#: folder of the state where the passes are kept
FOLDER = "compuertas-pasadas"
#: records older than this are removed when a new one is written (the limit itself is at most a week)
KEEP_S = 8 * 24 * 3600
#: a record dated this far in the future (another clock, a hand edit) is not trusted
SKEW_S = 120.0
#: the version of a record; one written by another version is no record
VERSION = 1
#: temporary files an orq closed mid-write leaves (``atomic_write_text``) are removed past this age
TMP_KEEP_S = 3600


def fingerprint(gate, command: str) -> str:
    """What decides what a gate checks: its command as it runs (``{base}`` already put in: a gate that looks at
    the change since a commit checks something else from another commit) and the exit codes that count as
    passing. Not its timeout, its ``when`` or its locks: they decide whether and when it runs, not what a pass
    means. ``{wt}`` and ``{root}`` stay as written: they are where the tree is, not what it holds."""
    data = {"cmd": command, "ok_exit": sorted({int(c) for c in gate.ok_exit})}
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:32]


def _path(state_dir: Path, name: str, fp: str, tree: str) -> Path:
    key = hashlib.sha256(f"{name}\x00{fp}\x00{tree}".encode("utf-8")).hexdigest()[:40]
    return state_dir / FOLDER / f"{key}.json"


async def clean_tree(folder: Path) -> tuple[str, str] | None:
    """``(tree, commit)`` of the folder's HEAD when nothing git follows is changed or staged in it; None otherwise,
    or when git cannot say."""
    try:
        code, out, _ = await gitops.git(folder, "status", "--porcelain", "-uno", timeout=60)
        if code != 0 or out.strip():
            return None
        code, tree, _ = await gitops.git(folder, "rev-parse", "--verify", "--quiet", "HEAD^{tree}", timeout=20)
        code2, commit, _ = await gitops.git(folder, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", timeout=20)
    except (gitops.GitError, OSError):
        return None
    tree, commit = tree.strip(), commit.strip()
    if code != 0 or code2 != 0 or len(tree) < 40 or len(commit) < 40:
        return None
    return tree, commit


def find(state_dir: Path, name: str, fp: str, tree: str, minutes: float, now: float | None = None) -> dict | None:
    """The good pass of this gate, with this definition, on this tree, within ``minutes``; None otherwise."""
    now = time.time() if now is None else now
    try:
        data = json.loads(_path(state_dir, name, fp, tree).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("v") != VERSION or data.get("gate") != name or data.get("fingerprint") != fp \
            or data.get("tree") != tree or data.get("ok") is not True:
        return None
    at = data.get("at")
    if not isinstance(at, (int, float)) or isinstance(at, bool) or not math.isfinite(at):
        return None
    if "evidence" in data and not _evidence_ok(data["evidence"]):
        return None
    if at > now + SKEW_S or now - at > minutes * 60:
        return None
    return data


def _evidence_ok(evidence: object) -> bool:
    """What the reviewer is shown of a pass (core/evidencia.py ``record``): a mapping with the shape it renders."""
    return (isinstance(evidence, dict) and isinstance(evidence.get("seconds", 0), (int, float))
            and isinstance(evidence.get("totals", {}), dict) and isinstance(evidence.get("xml", []), list)
            and isinstance(evidence.get("failed", []), list))


def remember(state_dir: Path, name: str, fp: str, tree: str, commit: str, ticket: str, where: str,
             evidence: dict | None = None) -> None:
    """Write down a good pass. Never raises: a pass that cannot be written is only run again later.
    A pass without evidence (the integration's) does not replace one with it: the reviewer would be shown an empty
    pass where there was a real one; the older one is kept, with its own time."""
    record: dict = {"v": VERSION, "gate": name, "fingerprint": fp, "tree": tree, "commit": commit, "ok": True,
                    "at": time.time(), "ticket": ticket, "where": where}
    if evidence and _evidence_ok(evidence):
        record["evidence"] = {k: v for k, v in evidence.items() if k != "tail"}
    try:
        path = _path(state_dir, name, fp, tree)
        if "evidence" not in record:
            old = find(state_dir, name, fp, tree, KEEP_S / 60)
            if old is not None and old.get("evidence"):
                return
        atomic_write_text(path, json.dumps(record, ensure_ascii=False))
    except OSError:
        return
    _prune(state_dir / FOLDER)


def _prune(folder: Path) -> None:
    """Records older than ``KEEP_S``, and the temporary files of a write cut half way older than ``TMP_KEEP_S``
    (a fresh one may be another orq writing right now)."""
    now = time.time()
    try:
        for pattern, limit in (("*.json", now - KEEP_S), (".*.tmp", now - TMP_KEEP_S), ("*.tmp", now - TMP_KEEP_S)):
            for path in folder.glob(pattern):
                try:
                    if path.stat().st_mtime < limit:
                        path.unlink(missing_ok=True)
                except OSError:
                    continue
    except OSError:
        pass


def said(record: dict, now: float | None = None) -> str:
    """«ya pasó sobre este mismo contenido (T-001, hace 12 min)»"""
    now = time.time() if now is None else now
    try:
        at = float(record.get("at") or now)
    except (TypeError, ValueError):
        at = now
    minutes = max(0, int((now - at) // 60)) if math.isfinite(at) else 0
    return f"ya pasó sobre este mismo contenido ({record.get('ticket') or '?'}, hace {minutes} min)"
