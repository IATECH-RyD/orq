"""Sanitizes captured CLI session fixtures for public publication.

Rewrites ``tests/fixtures/*.ndjson`` and ``tests/fixtures/*.json`` deterministically
and idempotently using only the Python standard library and shape-based regular
expressions (no hardcoded private values).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any

NAMESPACE = uuid.uuid5(uuid.NAMESPACE_DNS, "orq.publico.sanear-fixtures.v1")

FIXED_SIGNATURE = "sig-fixture"
FIXED_USER = "usuario"
FIXED_PROJECT = "mi-proyecto"
FIXED_RESET_5H_ISO = "2026-01-01T05:00:00Z"
FIXED_RESET_7D_ISO = "2026-01-08T00:00:00Z"
FIXED_RESET_5H_EPOCH = 1767243600
FIXED_RESET_7D_EPOCH = 1767830400
FIXED_CREDENTIAL_EXPIRES_ISO = "2026-01-01T00:00:00.000Z"
# Event times are shifted, not fixed: the earliest one in a fixture lands on this anchor and every
# other keeps its distance to it, so order and gaps survive while the capture's real date and hour do not.
FIXED_TIMES_ANCHOR_ISO = "2026-01-01T00:00:00.000Z"
TIME_SHIFT_KEYS = frozenset({"timestamp", "start_time", "end_time"})

ACCOUNT_ID_KEYS = frozenset({
    "account_id",
    "accountId",
    "user_id",
    "userId",
    "org_id",
    "orgId",
    "organization_id",
    "organizationId",
    "email",
    "user_email",
    "subscription_id",
    "subscriptionId",
})

AGENT_ID_KEYS = frozenset({"task_id", "agent_id", "agentId"})

_SAN_UUID_RE = re.compile(r"^[0-9a-f]{8}-0000-5000-8000-[0-9a-f]{12}$", re.IGNORECASE)
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)

_MSG_ID_RE = re.compile(r"\bmsg_[A-Za-z0-9]{16,}\b")
_REQ_ID_RE = re.compile(r"\breq_[A-Za-z0-9]{16,}\b")
_TOOLU_ID_RE = re.compile(r"\btoolu_[A-Za-z0-9]{16,}\b")
_CC_MSG_PIPE_RE = re.compile(r"\bcc-msg-[0-9a-fA-F]{16,}\b")

_SAN_AGENT_RE = re.compile(r"^agent-f-[0-9a-f]{8}$")
_SAN_RUN_RE = re.compile(r"^run-f-[0-9a-f]{8}$")
_SAN_HASH_RE = re.compile(r"^hash-f-[0-9a-f]{8}$")

# Paths with local Windows / POSIX / MSYS / encoded Claude user segments.
_SEG_WITH_SPACES = r"[^\\/\"'`\s<>|)\]:;,&=]+(?: [^\\/\"'`\s<>|)\]:;,&=]+){0,3}"
_SEG_NO_SPACES = r"[^\\/\"'`\s<>|)\]]+"
_SEP = r"(?:\\\\|\\|/)"
_USER_SEG = rf"(?:{_SEG_WITH_SPACES}(?={_SEP})|{_SEG_NO_SPACES})"
_PATH_SEG_WHOLE = r"[^\\/\"\r\n\t<>|]+"

_WIN_USER_RE = re.compile(
    rf"([A-Za-z]:{_SEP}Users{_SEP})({_USER_SEG})",
    re.IGNORECASE,
)
_MSYS_USER_RE = re.compile(
    rf"((?<![A-Za-z0-9_.-])/[A-Za-z]/Users/)({_USER_SEG})",
    re.IGNORECASE,
)
_WIN_USER_PATH_RE = re.compile(
    rf"([A-Za-z]:{_SEP}Users{_SEP})({_PATH_SEG_WHOLE})(?={_SEP}|$)",
    re.IGNORECASE,
)
_MSYS_USER_PATH_RE = re.compile(
    rf"((?<![A-Za-z0-9_.-])/[A-Za-z]/Users/)({_PATH_SEG_WHOLE})(?=/|$)",
    re.IGNORECASE,
)
_ENCODED_ROOTS = (
    r"AppData|Documents|Documentos|Desktop|Escritorio|Projects|Proyectos|"
    r"Repos|Source|Code|Work|Workspace|Dev|Downloads|Descargas|-claude|-gemini"
)
_ENCODED_END = r"(?=-|$|[/\\\"'`\s<>|)\],.;:])"
_ENCODED_USER_ROOT_RE = re.compile(
    rf"([A-Za-z]--Users-)([^-\\/\"'`\s<>|)\]]+(?:-[^-\\/\"'`\s<>|)\]]+)*?)(?=-(?:{_ENCODED_ROOTS}){_ENCODED_END})",
    re.IGNORECASE,
)
_ENCODED_USER_RE = re.compile(
    rf"([A-Za-z]--Users-)([^-\\/\"'`\s<>|)\],;:]+(?<!\.)){_ENCODED_END}",
    re.IGNORECASE,
)

# Private project folder names under standard user workspace roots.
_PROJECT_ROOT_PREFIX = (
    r"((?:[A-Za-z]:|(?<![A-Za-z0-9_.-])/[A-Za-z])(?:\\\\|\\|/)Users(?:\\\\|\\|/)"
    + re.escape(FIXED_USER)
    + r"(?:\\\\|\\|/)(?:Documents|Documentos|Desktop|Escritorio|Projects|Proyectos|"
    r"Repos|Source|Code|Work|Workspace|Dev))"
)
_USER_PROJECT_ROOT_INLINE_RE = re.compile(
    rf"{_PROJECT_ROOT_PREFIX}({_SEP})((?:{_SEG_WITH_SPACES}\2)+(?:{_SEG_NO_SPACES})?|{_SEG_NO_SPACES})",
    re.IGNORECASE,
)
_USER_PROJECT_ROOT_PATH_RE = re.compile(
    rf"{_PROJECT_ROOT_PREFIX}({_SEP})([^\r\n\t\"<>|]+)$",
    re.IGNORECASE,
)
_KNOWN_FILE_EXT_RE = re.compile(
    r"\.(?:txt|md|json|ndjson|toml|yaml|yml|xml|csv|log|pdf|docx?|xlsx?|pptx?|"
    r"png|jpe?g|gif|svg|zip|tar|gz|py|js|ts|cs|cpp|h|rs|go|java|sh|ps1|bat|cmd|"
    r"exe|dll|ini|cfg|conf|env|sql|db|sqlite)$",
    re.IGNORECASE,
)
_ORQ_STATE_PROJECT_RE = re.compile(
    rf"(AppData{_SEP}Local{_SEP}orq{_SEP}state{_SEP})({_USER_SEG})",
    re.IGNORECASE,
)
_ORQ_STATE_PROJECT_PATH_RE = re.compile(
    rf"(AppData{_SEP}Local{_SEP}orq{_SEP}state{_SEP})({_PATH_SEG_WHOLE})(?={_SEP}|$)",
    re.IGNORECASE,
)
_ENCODED_PROJECT_RE = re.compile(
    r"([A-Za-z]--Users-"
    + re.escape(FIXED_USER)
    + r"-(?:Documents|Documentos|Desktop|Escritorio|Projects|Proyectos|"
    r"Repos|Source|Code|Work|Workspace|Dev|AppData-Local-orq-state)-)"
    r"([^\\/\"'`\s<>|)\],;:]+(?<!\.))",
    re.IGNORECASE,
)

DIR_PATH_KEYS = frozenset({"cwd", "original_cwd", "DirectoryPath", "SearchDirectory"})
PATH_KEYS = DIR_PATH_KEYS | frozenset({
    "file_path",
    "filePath",
    "path",
    "Path",
    "AbsolutePath",
    "TargetFile",
    "notebook_path",
    "output_file",
})

# Claude Code temp directory project hash (16 hex chars) and task output filenames.
_CLAUDE_TEMP_HASH_RE = re.compile(
    r"([Tt]emp(?:\\\\|\\|/)claude(?:\\\\|\\|/))([0-9a-fA-F]{16})(?=(?:\\\\|\\|/))",
)
_ENCODED_CLAUDE_TEMP_HASH_RE = re.compile(
    r"(-[Tt]emp-claude-)([0-9a-fA-F]{16})(?=-)",
)
_CLAUDE_TASK_OUTPUT_RE = re.compile(
    r"((?:\\\\|\\|/)tasks(?:\\\\|\\|/))([0-9a-fA-F]{12,})(\.output)\b",
)


def _short_hash(kind: str, value: str, length: int = 8) -> str:
    return uuid.uuid5(NAMESPACE, f"{kind}:{value}").hex[:length]


def map_uuid(value: str) -> str:
    if _SAN_UUID_RE.match(value):
        return value.lower()
    h = uuid.uuid5(NAMESPACE, f"uuid:{value.lower()}").hex
    return f"{h[:8]}-0000-5000-8000-{h[20:32]}"


def map_msg_id(value: str) -> str:
    return f"msg-f-{_short_hash('msg', value)}"


def map_req_id(value: str) -> str:
    return f"req-f-{_short_hash('req', value)}"


def map_toolu_id(value: str) -> str:
    return f"tool-f-{_short_hash('toolu', value)}"


def map_agent_id(value: str) -> str:
    if _SAN_AGENT_RE.match(value):
        return value
    return f"agent-f-{_short_hash('agent', value)}"


def map_run_id(value: str) -> str:
    if _SAN_RUN_RE.match(value):
        return value
    return f"run-f-{_short_hash('run', value)}"


def map_section_hash(value: str) -> str:
    if _SAN_HASH_RE.match(value):
        return value
    return f"hash-f-{_short_hash('hash', value)}"


def extract_known_users(text: str, *, is_path: bool = False) -> frozenset[str]:
    """Collect raw unencoded usernames seen in Windows/MSYS paths (excluding ``usuario``)."""
    users: set[str] = set()
    patterns = (_WIN_USER_PATH_RE, _MSYS_USER_PATH_RE) if is_path else (_WIN_USER_RE, _MSYS_USER_RE)
    for pattern in patterns:
        for match in pattern.finditer(text):
            user = match.group(2).strip()
            if user and user.lower() != FIXED_USER:
                users.add(user)
    return frozenset(users)


def _extract_users_from_obj(obj: Any, *, key: str | None = None) -> set[str]:
    users: set[str] = set()
    if isinstance(obj, str):
        users.update(extract_known_users(obj, is_path=key in PATH_KEYS))
    elif isinstance(obj, list):
        for item in obj:
            users.update(_extract_users_from_obj(item))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            users.update(_extract_users_from_obj(v, key=k if isinstance(k, str) else None))
    return users


def _replace_user_project(match: re.Match[str], *, is_dir: bool = False) -> str:
    prefix, sep1, tail = match.groups()
    trailing_sep = tail.endswith(sep1)
    segs = [s for s in re.split(r"\\\\|\\|/", tail) if s]
    if not segs:
        return match.group(0)
    if not is_dir and not trailing_sep and _KNOWN_FILE_EXT_RE.search(segs[-1]):
        if len(segs) == 1:
            return f"{prefix}{sep1}{segs[0]}"
        return f"{prefix}{sep1}{FIXED_PROJECT}{sep1}{segs[-1]}"
    suffix = sep1 if trailing_sep else ""
    return f"{prefix}{sep1}{FIXED_PROJECT}{suffix}"


def sanitize_text(
    text: str,
    *,
    known_users: frozenset[str] = frozenset(),
    is_dir: bool = False,
    is_path: bool = False,
) -> str:
    """Deterministically and idempotently sanitize IDs, UUIDs, and local paths in text."""
    whole_path = is_path or is_dir
    local_users = known_users | extract_known_users(text, is_path=whole_path)
    win_re = _WIN_USER_PATH_RE if whole_path else _WIN_USER_RE
    msys_re = _MSYS_USER_PATH_RE if whole_path else _MSYS_USER_RE
    out = win_re.sub(rf"\g<1>{FIXED_USER}", text)
    out = msys_re.sub(rf"\g<1>{FIXED_USER}", out)
    for raw_user in sorted(local_users, key=len, reverse=True):
        encoded = re.sub(r"[^A-Za-z0-9_]", "-", raw_user)
        if encoded:
            out = re.sub(
                rf"([A-Za-z]--Users-){re.escape(encoded)}{_ENCODED_END}",
                rf"\g<1>{FIXED_USER}",
                out,
                flags=re.IGNORECASE,
            )
    out = _ENCODED_USER_ROOT_RE.sub(rf"\g<1>{FIXED_USER}", out)
    out = _ENCODED_USER_RE.sub(rf"\g<1>{FIXED_USER}", out)

    proj_re = _USER_PROJECT_ROOT_PATH_RE if whole_path else _USER_PROJECT_ROOT_INLINE_RE
    out = proj_re.sub(lambda m: _replace_user_project(m, is_dir=is_dir), out)
    orq_state_re = _ORQ_STATE_PROJECT_PATH_RE if whole_path else _ORQ_STATE_PROJECT_RE
    out = orq_state_re.sub(rf"\g<1>{FIXED_PROJECT}", out)
    out = _ENCODED_PROJECT_RE.sub(rf"\g<1>{FIXED_PROJECT}", out)

    out = _CLAUDE_TEMP_HASH_RE.sub(
        lambda m: f"{m.group(1)}proj-{_short_hash('claude-proj', m.group(2).lower())}",
        out,
    )
    out = _ENCODED_CLAUDE_TEMP_HASH_RE.sub(
        lambda m: f"{m.group(1)}proj-{_short_hash('claude-proj', m.group(2).lower())}",
        out,
    )
    out = _CLAUDE_TASK_OUTPUT_RE.sub(
        lambda m: f"{m.group(1)}{map_agent_id(m.group(2))}{m.group(3)}",
        out,
    )

    out = _UUID_RE.sub(lambda m: map_uuid(m.group(0)), out)
    out = _MSG_ID_RE.sub(lambda m: map_msg_id(m.group(0)), out)
    out = _REQ_ID_RE.sub(lambda m: map_req_id(m.group(0)), out)
    out = _TOOLU_ID_RE.sub(lambda m: map_toolu_id(m.group(0)), out)
    out = _CC_MSG_PIPE_RE.sub(
        lambda m: f"cc-msg-f-{_short_hash('cc-msg', m.group(0))}",
        out,
    )
    return out


def _round_fraction(value: float) -> float:
    clamped = max(0.0, min(1.0, float(value)))
    return round(round(clamped * 20.0) / 20.0, 2)


def _filter_builtin_tools(tools: Any) -> list[str]:
    if not isinstance(tools, list):
        return []
    return [t for t in tools if isinstance(t, str) and not t.startswith("mcp__")]


def _sanitize_claude_init(
    obj: dict[str, Any], *, known_users: frozenset[str] = frozenset()
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "type": "system",
        "subtype": "init",
        "cwd": sanitize_text(str(obj.get("cwd") or ""), known_users=known_users, is_dir=True),
        "session_id": sanitize_text(str(obj.get("session_id") or ""), known_users=known_users),
        "model": obj.get("model"),
        "permissionMode": obj.get("permissionMode"),
        "tools": _filter_builtin_tools(obj.get("tools")),
        "mcp_servers": [],
        "skills": [],
        "plugins": [],
    }
    if "apiKeySource" in obj:
        out["apiKeySource"] = obj["apiKeySource"]
    if "uuid" in obj and isinstance(obj["uuid"], str):
        out["uuid"] = sanitize_text(obj["uuid"], known_users=known_users)
    return out


def _sanitize_claude_commands_changed(
    obj: dict[str, Any], *, known_users: frozenset[str] = frozenset()
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "type": "system",
        "subtype": "commands_changed",
        "commands": [],
    }
    if "uuid" in obj and isinstance(obj["uuid"], str):
        out["uuid"] = sanitize_text(obj["uuid"], known_users=known_users)
    if "session_id" in obj and isinstance(obj["session_id"], str):
        out["session_id"] = sanitize_text(obj["session_id"], known_users=known_users)
    return out


def _sanitize_agy_init(
    obj: dict[str, Any], *, known_users: frozenset[str] = frozenset()
) -> dict[str, Any]:
    raw_init = obj.get("init") if isinstance(obj.get("init"), dict) else {}
    clean_init: dict[str, Any] = {
        "model": raw_init.get("model"),
        "cwd": sanitize_text(str(raw_init.get("cwd") or ""), known_users=known_users, is_dir=True),
        "tools": _filter_builtin_tools(raw_init.get("tools")),
        "permission_mode": raw_init.get("permission_mode"),
    }
    for empty_key in ("skills", "plugins", "mcp_servers"):
        if empty_key in raw_init:
            clean_init[empty_key] = []
    out: dict[str, Any] = {
        "event": "init",
        "conversation_id": sanitize_text(str(obj.get("conversation_id") or ""), known_users=known_users),
        "init": clean_init,
    }
    return out


def _sanitize_rate_limit_info(info: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    limit_type = info.get("rateLimitType")
    for k, v in info.items():
        if k in ACCOUNT_ID_KEYS:
            continue
        if k == "resetsAt":
            out[k] = FIXED_RESET_5H_EPOCH if limit_type == "five_hour" else FIXED_RESET_7D_EPOCH
        elif k == "unifiedWindows" and isinstance(v, dict):
            windows: dict[str, Any] = {}
            for wkey, wval in v.items():
                if not isinstance(wval, dict):
                    windows[wkey] = sanitize_obj(wval)
                    continue
                clean_w: dict[str, Any] = {}
                for wk, wv in wval.items():
                    if wk in ACCOUNT_ID_KEYS:
                        continue
                    if wk == "utilization" and isinstance(wv, (int, float)):
                        clean_w[wk] = _round_fraction(wv)
                    elif wk == "resetsAt":
                        clean_w[wk] = FIXED_RESET_5H_EPOCH if wkey == "five_hour" else FIXED_RESET_7D_EPOCH
                    else:
                        clean_w[wk] = sanitize_obj(wv, key=wk)
                windows[wkey] = clean_w
            out[k] = windows
        else:
            out[k] = sanitize_obj(v, key=k)
    return out


def _is_agy_quota_payload(obj: dict[str, Any]) -> bool:
    cmd = obj.get("command")
    if not isinstance(cmd, dict):
        return False
    data = cmd.get("data")
    return isinstance(data, dict) and isinstance(data.get("groups"), list)


def _sanitize_agy_quota(obj: dict[str, Any]) -> dict[str, Any]:
    out = sanitize_obj({k: v for k, v in obj.items() if k not in ACCOUNT_ID_KEYS and k != "command"})
    cmd = obj["command"]
    data = cmd["data"]
    clean_groups: list[dict[str, Any]] = []
    response_lines: list[str] = []

    for group in data.get("groups") or []:
        if not isinstance(group, dict):
            continue
        clean_group: dict[str, Any] = {}
        for gk, gv in group.items():
            if gk in ACCOUNT_ID_KEYS:
                continue
            if gk == "buckets" and isinstance(gv, list):
                clean_buckets: list[dict[str, Any]] = []
                for bucket in gv:
                    if not isinstance(bucket, dict):
                        continue
                    window = bucket.get("window")
                    reset_iso = FIXED_RESET_5H_ISO if window == "5h" else FIXED_RESET_7D_ISO
                    clean_bucket: dict[str, Any] = {}
                    for bk, bv in bucket.items():
                        if bk in ACCOUNT_ID_KEYS:
                            continue
                        if bk == "remaining_fraction" and isinstance(bv, (int, float)):
                            clean_bucket[bk] = _round_fraction(bv)
                        elif bk == "reset_time":
                            clean_bucket[bk] = reset_iso
                        elif bk == "description" and isinstance(bv, str):
                            clean_bucket[bk] = (
                                "Five-hour quota window." if window == "5h" else "Weekly quota window."
                            )
                        else:
                            clean_bucket[bk] = sanitize_obj(bv, key=bk)
                    clean_buckets.append(clean_bucket)
                    frac = clean_bucket.get("remaining_fraction")
                    pct = f"{round(float(frac) * 100)}%" if isinstance(frac, (int, float)) else "100%"
                    response_lines.append(
                        f"{group.get('name', '')}\t{clean_bucket.get('name', '')}\t{pct}\t{reset_iso}"
                    )
                clean_group["buckets"] = clean_buckets
            else:
                clean_group[gk] = sanitize_obj(gv, key=gk)
        clean_groups.append(clean_group)

    clean_data = {
        k: sanitize_obj(v, key=k)
        for k, v in data.items()
        if k not in ACCOUNT_ID_KEYS and k != "groups"
    }
    clean_data["groups"] = clean_groups

    clean_cmd = {
        k: sanitize_obj(v, key=k)
        for k, v in cmd.items()
        if k not in ACCOUNT_ID_KEYS and k != "data"
    }
    clean_cmd["data"] = clean_data

    out["command"] = clean_cmd
    if "response" in out:
        out["response"] = "\n".join(response_lines) + ("\n" if response_lines else "")
    return out


def sanitize_obj(
    obj: Any,
    *,
    key: str | None = None,
    _defer_deltas: bool = False,
    known_users: frozenset[str] = frozenset(),
) -> Any:
    """Recursively sanitize a parsed JSON value."""
    if isinstance(obj, str):
        if key == "signature" and obj:
            return FIXED_SIGNATURE
        if key == "credential_expires_at" and obj:
            return FIXED_CREDENTIAL_EXPIRES_ISO
        if key in AGENT_ID_KEYS and obj:
            return map_agent_id(obj)
        if key == "run_id" and obj:
            return map_run_id(obj)
        if key == "harnessSectionHash" and obj:
            return map_section_hash(obj)
        return sanitize_text(
            obj,
            known_users=known_users,
            is_dir=key in DIR_PATH_KEYS,
            is_path=key in PATH_KEYS,
        )

    if isinstance(obj, list):
        return [
            sanitize_obj(item, _defer_deltas=_defer_deltas, known_users=known_users)
            for item in obj
        ]

    if isinstance(obj, dict):
        if obj.get("type") == "system" and obj.get("subtype") == "init":
            return _sanitize_claude_init(obj, known_users=known_users)
        if obj.get("type") == "system" and obj.get("subtype") == "commands_changed":
            return _sanitize_claude_commands_changed(obj, known_users=known_users)
        if obj.get("event") == "init" and isinstance(obj.get("init"), dict):
            return _sanitize_agy_init(obj, known_users=known_users)
        if _is_agy_quota_payload(obj):
            return _sanitize_agy_quota(obj)

        defer_text_delta = _defer_deltas and obj.get("step_type") == "agent_response"
        defer_partial_json = _defer_deltas and obj.get("type") == "input_json_delta"
        defer_claude_text = _defer_deltas and obj.get("type") == "text_delta"

        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k in ACCOUNT_ID_KEYS:
                continue
            new_k = sanitize_text(k, known_users=known_users) if isinstance(k, str) else k
            if k == "rate_limit_info" and isinstance(v, dict):
                out[new_k] = _sanitize_rate_limit_info(v)
            elif defer_text_delta and k == "text_delta" and isinstance(v, str):
                out[new_k] = v
            elif defer_partial_json and k == "partial_json" and isinstance(v, str):
                out[new_k] = v
            elif defer_claude_text and k == "text" and isinstance(v, str):
                out[new_k] = v
            else:
                out[new_k] = sanitize_obj(
                    v,
                    key=k,
                    _defer_deltas=_defer_deltas,
                    known_users=known_users,
                )
        return out

    return obj


def _redistribute_chunks(text: str, orig_lengths: list[int]) -> list[str]:
    """Split ``text`` deterministically across ``len(orig_lengths)`` slots."""
    count = len(orig_lengths)
    if count == 0:
        return []
    if count == 1:
        return [text]

    total_orig = sum(orig_lengths) or count
    total_new = len(text)
    if total_new == 0:
        return [""] * count

    chunks: list[str] = []
    pos = 0
    for i, orig_len in enumerate(orig_lengths[:-1]):
        remaining_slots = count - i - 1
        remaining_chars = total_new - pos
        if remaining_chars <= remaining_slots:
            size = 1 if remaining_chars > 0 else 0
        else:
            est = round(total_new * (orig_len / total_orig))
            size = max(1, min(est, remaining_chars - remaining_slots))
        chunks.append(text[pos : pos + size])
        pos += size
    chunks.append(text[pos:])
    return chunks


def _split_ndjson_lines(text: str) -> list[str]:
    """Split strictly on LF (ignoring Unicode line separators like U+2028/U+2029/U+0085)."""
    if not text:
        return []
    body = text[:-1] if text.endswith("\n") else text
    return [line.rstrip("\r") for line in body.split("\n")]


def _dumps_json(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
        .replace("\u0085", "\\u0085")
    )


def _sanitize_agy_text_deltas(
    records: list[Any], *, known_users: frozenset[str] = frozenset()
) -> None:
    """Reassemble split agy ``text_delta`` streams so cross-chunk paths/UUIDs get sanitized."""
    i = 0
    n = len(records)
    while i < n:
        rec = records[i]
        if not (
            isinstance(rec, dict)
            and rec.get("event") == "step_update"
            and isinstance(rec.get("step_update"), dict)
            and rec["step_update"].get("step_type") == "agent_response"
            and isinstance(rec["step_update"].get("text_delta"), str)
        ):
            i += 1
            continue

        step_index = rec["step_update"].get("step_index")
        group: list[dict[str, Any]] = []
        while i < n:
            cur = records[i]
            if (
                isinstance(cur, dict)
                and cur.get("event") == "step_update"
                and isinstance(cur.get("step_update"), dict)
                and cur["step_update"].get("step_type") == "agent_response"
                and cur["step_update"].get("step_index") == step_index
                and isinstance(cur["step_update"].get("text_delta"), str)
            ):
                group.append(cur["step_update"])
                i += 1
            else:
                break

        joined = "".join(step["text_delta"] for step in group)
        cleaned = sanitize_text(joined, known_users=known_users)
        if cleaned == joined:
            continue

        # Keep a trailing DONE "\n" intact when present.
        if (
            len(group) > 1
            and group[-1].get("state") == "DONE"
            and group[-1]["text_delta"] == "\n"
            and cleaned.endswith("\n")
        ):
            active = group[:-1]
            body = cleaned[:-1]
            lengths = [len(s["text_delta"]) for s in active]
            for step, piece in zip(active, _redistribute_chunks(body, lengths)):
                step["text_delta"] = piece
        else:
            lengths = [len(s["text_delta"]) for s in group]
            for step, piece in zip(group, _redistribute_chunks(cleaned, lengths)):
                step["text_delta"] = piece


def _sanitize_claude_stream_deltas(
    records: list[Any], *, known_users: frozenset[str] = frozenset()
) -> None:
    """Reassemble split Claude ``input_json_delta`` / ``text_delta`` blocks before sanitization."""
    open_blocks: dict[tuple[str, int], tuple[str, list[dict[str, Any]]]] = {}
    finished_blocks: list[tuple[str, list[dict[str, Any]]]] = []

    for rec in records:
        if not isinstance(rec, dict) or rec.get("type") != "stream_event":
            continue
        ev = rec.get("event")
        if not isinstance(ev, dict):
            continue
        msg_id = str(rec.get("api_message_id") or "")
        ev_type = ev.get("type")
        idx = ev.get("index")
        if not isinstance(idx, int):
            continue
        key = (msg_id, idx)

        if ev_type == "content_block_start":
            if key in open_blocks:
                finished_blocks.append(open_blocks.pop(key))
        elif ev_type == "content_block_delta":
            delta = ev.get("delta")
            if not isinstance(delta, dict):
                continue
            dtype = delta.get("type")
            if dtype in ("input_json_delta", "text_delta"):
                if key not in open_blocks:
                    open_blocks[key] = (dtype, [])
                open_blocks[key][1].append(delta)
        elif ev_type == "content_block_stop":
            if key in open_blocks:
                finished_blocks.append(open_blocks.pop(key))

    finished_blocks.extend(open_blocks.values())

    for dtype, deltas in finished_blocks:
        field = "partial_json" if dtype == "input_json_delta" else "text"
        non_empty = [d for d in deltas if isinstance(d.get(field), str) and d[field] != ""]
        if not non_empty:
            continue
        joined = "".join(d[field] for d in non_empty)
        if dtype == "input_json_delta":
            try:
                parsed = json.loads(joined)
            except ValueError:
                cleaned = sanitize_text(joined, known_users=known_users)
                if cleaned == joined:
                    continue
            else:
                cleaned_obj = sanitize_obj(parsed, known_users=known_users)
                if cleaned_obj == parsed and sanitize_text(joined, known_users=known_users) == joined:
                    continue
                cleaned = json.dumps(cleaned_obj, ensure_ascii=False)
        else:
            cleaned = sanitize_text(joined, known_users=known_users)
            if cleaned == joined:
                continue

        lengths = [len(d[field]) for d in non_empty]
        for delta, piece in zip(non_empty, _redistribute_chunks(cleaned, lengths)):
            delta[field] = piece


_ISO_TIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?(Z|[+-]\d{2}:\d{2})$"
)
_EPOCH = _dt.datetime(1970, 1, 1, tzinfo=_dt.timezone.utc)


def _parse_time_us(value: Any) -> int | None:
    """Microseconds since the epoch of an ISO-8601 string or an epoch number (ms or s); None otherwise."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if value >= 1e11:  # epoch milliseconds
            return round(value * 1000)
        if value >= 1e8:  # epoch seconds
            return round(value * 1_000_000)
        return None
    if isinstance(value, str):
        m = _ISO_TIME_RE.match(value)
        if not m:
            return None
        frac = (m.group(3) or "").ljust(6, "0")
        tz = "+00:00" if m.group(4) == "Z" else m.group(4)
        moment = _dt.datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}.{frac}{tz}")
        return (moment - _EPOCH) // _dt.timedelta(microseconds=1)
    return None


def _format_time_like(original: Any, us: int) -> Any:
    """``us`` written in the shape of ``original``: UTC ISO with the same fractional digits, or the same epoch unit."""
    if isinstance(original, str):
        m = _ISO_TIME_RE.match(original)
        assert m is not None
        moment = _EPOCH + _dt.timedelta(microseconds=us)
        digits = len(m.group(3) or "")
        frac = ("." + f"{moment.microsecond:06d}"[:digits]) if digits else ""
        return moment.strftime("%Y-%m-%dT%H:%M:%S") + frac + "Z"
    if isinstance(original, float):
        return us / 1000 if original >= 1e11 else us / 1_000_000
    return us // 1000 if original >= 1e11 else us // 1_000_000


def _time_nodes(obj: Any):
    """Every (container, key) that holds an event time under one of TIME_SHIFT_KEYS."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in TIME_SHIFT_KEYS and _parse_time_us(v) is not None:
                yield obj, k
            else:
                yield from _time_nodes(v)
    elif isinstance(obj, list):
        for item in obj:
            yield from _time_nodes(item)


def shift_event_times(records: list[Any]) -> None:
    """Moves every event time in ``records`` by one delta so the earliest lands on FIXED_TIMES_ANCHOR_ISO.

    Deterministic (the delta depends only on the content) and idempotent (a second pass finds the
    earliest time already on the anchor and moves nothing). Order and gaps between events are kept."""
    nodes = list(_time_nodes(records))
    if not nodes:
        return
    earliest = min(_parse_time_us(container[key]) for container, key in nodes)
    delta = _parse_time_us(FIXED_TIMES_ANCHOR_ISO) - earliest
    if not delta:
        return
    for container, key in nodes:
        container[key] = _format_time_like(container[key], _parse_time_us(container[key]) + delta)


def sanitize_ndjson_text(text: str) -> str:
    """Sanitize a multi-line NDJSON fixture."""
    raw_lines = _split_ndjson_lines(text)
    records: list[Any] = []
    is_json: list[bool] = []
    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            records.append("")
            is_json.append(False)
            continue
        try:
            records.append(json.loads(stripped))
            is_json.append(True)
        except ValueError:
            records.append(line)
            is_json.append(False)

    known_users = set(extract_known_users(text))
    for rec, parsed_ok in zip(records, is_json):
        if parsed_ok:
            known_users.update(_extract_users_from_obj(rec))
    frozen_users = frozenset(known_users)

    # Pass 1: sanitize each JSON object, deferring split delta text/JSON to Pass 2.
    sanitized_records: list[Any] = [
        sanitize_obj(rec, _defer_deltas=True, known_users=frozen_users)
        if parsed_ok
        else (sanitize_text(rec, known_users=frozen_users) if rec else "")
        for rec, parsed_ok in zip(records, is_json)
    ]

    # Pass 2: reassemble and sanitize cross-chunk deltas without splitting regex matches.
    _sanitize_agy_text_deltas(sanitized_records, known_users=frozen_users)
    _sanitize_claude_stream_deltas(sanitized_records, known_users=frozen_users)
    # Pass 3: move the capture's event times to an invented date, keeping their gaps.
    shift_event_times([rec for rec, parsed_ok in zip(sanitized_records, is_json) if parsed_ok])

    out_lines: list[str] = []
    for rec, parsed_ok in zip(sanitized_records, is_json):
        if parsed_ok:
            out_lines.append(_dumps_json(rec))
        else:
            out_lines.append(rec)

    return "\n".join(out_lines) + ("\n" if out_lines else "")


def sanitize_json_text(text: str) -> str:
    """Sanitize a single-document JSON fixture."""
    data = json.loads(text)
    known_users = extract_known_users(text) | frozenset(_extract_users_from_obj(data))
    clean = sanitize_obj(data, known_users=known_users)
    shift_event_times([clean])
    return _dumps_json(clean) + "\n"


def sanitize_content(suffix: str, text: str) -> str:
    if suffix.lower() == ".ndjson":
        return sanitize_ndjson_text(text)
    if suffix.lower() == ".json":
        return sanitize_json_text(text)
    return sanitize_text(text)


def sanitize_file(path: Path, *, check: bool = False) -> bool:
    """Sanitize one fixture file. Returns True when the file content changes."""
    raw_bytes = path.read_bytes()
    eol = "\r\n" if b"\r\n" in raw_bytes else "\n"
    original_text = raw_bytes.decode("utf-8-sig")
    sanitized_text = sanitize_content(path.suffix, original_text)
    if eol == "\r\n":
        sanitized_text = sanitized_text.replace("\n", "\r\n")
    new_bytes = sanitized_text.encode("utf-8")
    changed = new_bytes != raw_bytes
    if changed and not check:
        path.write_bytes(new_bytes)
    return changed


def sanitize_directory(root: Path, *, check: bool = False) -> list[Path]:
    """Sanitize all ``.ndjson`` and ``.json`` fixtures under ``root``."""
    changed: list[Path] = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix.lower() in {".ndjson", ".json"}:
            if sanitize_file(path, check=check):
                changed.append(path)
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sanitize captured CLI session fixtures deterministically and idempotently."
    )
    parser.add_argument(
        "targets",
        nargs="*",
        type=Path,
        help="Fixture files or directories (defaults to tests/fixtures).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Do not modify files; exit 1 if any fixture would change.",
    )
    args = parser.parse_args(argv)
    targets = args.targets or [Path(__file__).resolve().parents[2] / "tests" / "fixtures"]

    changed: list[Path] = []
    for target in targets:
        if target.is_dir():
            changed.extend(sanitize_directory(target, check=args.check))
        elif target.is_file():
            if sanitize_file(target, check=args.check):
                changed.append(target)
        else:
            print(f"error: path not found: {target}", file=sys.stderr)
            return 2

    action = "would change" if args.check else "sanitized"
    for path in changed:
        print(f"{action}: {path}")
    if args.check and changed:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
