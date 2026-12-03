"""What orq's own hooks refused to an agent, kept until its run ends.

Claude Code reports what was denied in its result (``permission_denials``); agy reports nothing. The hooks
orq installs for agy (core/agy_hook.py) know what they refused: they write it here, one file per agent,
and the scheduler adds it to the run's ``denials``, so a permission escalates from what was really denied
whatever lab the agent is from (core/context.blocked_by).
"""

from __future__ import annotations

import json
import time
from pathlib import Path


def _file(state_dir: Path, agent_id: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in agent_id) or "agente"
    return Path(state_dir) / "denials" / f"{safe}.jsonl"


def record(state_dir: Path, agent_id: str, tool: str, what: str, reason: str = "") -> None:
    path = _file(state_dir, agent_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.time(), "tool": tool, "what": what[:300], "reason": reason[:300]},
                                ensure_ascii=False) + "\n")
    except OSError:
        pass                                # a record must never stop the work


def take(state_dir: Path, agent_id: str) -> list[dict]:
    """What was refused to this agent since the last time, and forget it."""
    path = _file(state_dir, agent_id)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        path.unlink()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append({"tool": item.get("tool"), "what": item.get("what"), "reason": item.get("reason")})
    return out
