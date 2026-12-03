"""Checks for tools/publico/sanear_fixtures.py and the committed fixtures."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

from conftest import FIXTURES

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "tools" / "publico" / "sanear_fixtures.py"

_USER_SEG = (
    r"(?:[^\\/\"'`\s<>|)\]:;,&=]+(?: [^\\/\"'`\s<>|)\]:;,&=]+){0,3}(?=(?:\\\\|\\|/))|"
    r"[^\\/\"'`\s<>|)\]]+)"
)
_PATH_SEG_WHOLE = r"[^\\/\"\r\n\t<>|]+"
_WIN_USER = re.compile(rf"[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)({_USER_SEG})", re.IGNORECASE)
_MSYS_USER = re.compile(rf"(?<![A-Za-z0-9_.-])/[A-Za-z]/Users/({_USER_SEG})", re.IGNORECASE)
_WIN_USER_PATH = re.compile(
    rf"[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)({_PATH_SEG_WHOLE})(?=(?:\\\\|\\|/)|$)",
    re.IGNORECASE,
)
_MSYS_USER_PATH = re.compile(
    rf"(?<![A-Za-z0-9_.-])/[A-Za-z]/Users/({_PATH_SEG_WHOLE})(?=/|$)",
    re.IGNORECASE,
)
_PATH_FIELD_KEYS = frozenset({
    "cwd", "original_cwd", "DirectoryPath", "SearchDirectory",
    "file_path", "filePath", "path", "Path", "AbsolutePath",
    "TargetFile", "notebook_path", "output_file",
})
_ENCODED_ROOTS = (
    r"AppData|Documents|Documentos|Desktop|Escritorio|Projects|Proyectos|"
    r"Repos|Source|Code|Work|Workspace|Dev|Downloads|Descargas|-claude|-gemini"
)
_ENCODED_END = r"(?=-|$|[/\\\"'`\s<>|)\],.;:])"
_ENCODED_USER = re.compile(
    rf"[A-Za-z]--Users-(?:([^-\\/\"'`\s<>|)\]]+(?:-[^-\\/\"'`\s<>|)\]]+)*?)(?=-(?:{_ENCODED_ROOTS}){_ENCODED_END})|"
    rf"([^-\\/\"'`\s<>|)\],;:]+(?<!\.)){_ENCODED_END})",
    re.IGNORECASE,
)
_REAL_API_MSG_ID = re.compile(r"\bmsg_[A-Za-z0-9]{16,}\b")
_REAL_REQ_ID = re.compile(r"\breq_[A-Za-z0-9]{16,}\b")
_REAL_TOOLU_ID = re.compile(r"\btoolu_[A-Za-z0-9]{16,}\b")
_REAL_CLAUDE_TEMP_HASH = re.compile(r"[Tt]emp(?:\\\\|\\|/)claude(?:\\\\|\\|/)[0-9a-fA-F]{16}(?:\\\\|\\|/)")


def _load_sanitizer():
    spec = importlib.util.spec_from_file_location("sanear_fixtures", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _iter_fixture_files() -> list[Path]:
    files = sorted(p for p in FIXTURES.rglob("*") if p.is_file() and p.suffix.lower() in {".ndjson", ".json"})
    assert files, "expected fixture files in tests/fixtures"
    return files


def _reassembled_streams(path: Path) -> list[str]:
    """Reassemble split agy text_delta and Claude input_json_delta/text_delta chunks."""
    if path.suffix.lower() != ".ndjson":
        return []
    out: list[str] = []
    agy_buf: dict[int, list[str]] = {}
    claude_buf: dict[tuple[str, int, str], list[str]] = {}
    for line in path.read_text(encoding="utf-8").split("\n"):
        line = line.rstrip("\r")
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("event") == "step_update":
            su = rec.get("step_update") or {}
            if su.get("step_type") == "agent_response" and isinstance(su.get("text_delta"), str):
                agy_buf.setdefault(int(su.get("step_index") or 0), []).append(su["text_delta"])
        elif rec.get("type") == "stream_event":
            ev = rec.get("event") or {}
            if ev.get("type") == "content_block_delta":
                delta = ev.get("delta") or {}
                dtype = delta.get("type")
                if dtype == "input_json_delta" and isinstance(delta.get("partial_json"), str):
                    key = (str(rec.get("api_message_id") or ""), int(ev.get("index") or 0), dtype)
                    claude_buf.setdefault(key, []).append(delta["partial_json"])
                elif dtype == "text_delta" and isinstance(delta.get("text"), str):
                    key = (str(rec.get("api_message_id") or ""), int(ev.get("index") or 0), dtype)
                    claude_buf.setdefault(key, []).append(delta["text"])
    out.extend("".join(parts) for parts in agy_buf.values())
    out.extend("".join(parts) for parts in claude_buf.values())
    return out


def _walk_json(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk_json(v)
    elif isinstance(obj, list):
        for item in obj:
            yield from _walk_json(item)


def test_sanitizer_is_idempotent_on_committed_fixtures():
    mod = _load_sanitizer()
    assert mod.sanitize_directory(FIXTURES, check=True) == []
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--check", str(FIXTURES)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_sanitizer_is_deterministic_and_idempotent_on_synthetic_input(tmp_path):
    mod = _load_sanitizer()
    sample = tmp_path / "sample.ndjson"
    sid = "12345678-1234-4234-8234-123456789abc"
    mid = "msg_01AbCdEfGhIjKlMnOpQrStUv"
    tid = "toolu_01ZyXwVuTsRqPoNmLkJiHgFe"
    rid = "req_01AaBbCcDdEeFfGgHhIiJjKk"
    lines = [
        json.dumps({
            "type": "system",
            "subtype": "init",
            "cwd": r"C:\Users\alice\Documents\ProyectoPrivado",
            "session_id": sid,
            "model": "claude-haiku-5-5",
            "permissionMode": "default",
            "apiKeySource": "none",
            "tools": ["Read", "Write", "mcp__personal__secret"],
            "mcp_servers": [{"name": "personal", "status": "connected"}],
            "skills": ["my-private-skill"],
            "plugins": [{"name": "my-plugin"}],
            "messaging_socket_path": r"\\.\pipe\LOCAL\cc-msg-0123456789abcdef0123456789abcdef",
            "memory_paths": {"auto": r"C:\Users\alice\.claude\projects\C--Users-alice-Documents-ProyectoPrivado\memory"},
            "uuid": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        }),
        json.dumps({
            "type": "stream_event",
            "event": {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": tid, "name": "Read", "input": {}}},
            "session_id": sid,
            "api_message_id": mid,
        }),
        json.dumps({
            "type": "stream_event",
            "event": {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"file_path": "C:\\\\Users\\\\al'}},
            "session_id": sid,
            "api_message_id": mid,
        }),
        json.dumps({
            "type": "stream_event",
            "event": {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": 'ice\\\\Documents\\\\ProyectoPrivado\\\\a.txt"}'}},
            "session_id": sid,
            "api_message_id": mid,
        }),
        json.dumps({
            "type": "stream_event",
            "event": {"type": "content_block_stop", "index": 1},
            "session_id": sid,
            "api_message_id": mid,
        }),
        json.dumps({
            "type": "assistant",
            "message": {
                "id": mid,
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "", "signature": "CAQS" + "A" * 400},
                    {"type": "tool_use", "id": tid, "name": "Read", "input": {"file_path": "/c/Users/bob/Projects/OtroPrivado/a.txt"}},
                ],
            },
            "session_id": sid,
            "request_id": rid,
            "wire_tool_inputs": {tid: {"file_path": "C:/Users/carol/Desktop/AppPrivada/a.txt"}},
        }),
        json.dumps({
            "type": "rate_limit_event",
            "rate_limit_info": {
                "status": "allowed",
                "resetsAt": 1799999999,
                "rateLimitType": "five_hour",
                "account_id": "acct-secret",
                "unifiedWindows": {
                    "five_hour": {"utilization": 0.37, "resetsAt": 1799999999, "status": "allowed"},
                    "seven_day": {"utilization": 0.12, "resetsAt": 1800000000, "status": "allowed"},
                },
            },
            "session_id": sid,
        }),
    ]
    raw = "\n".join(lines) + "\n"
    sample.write_bytes(raw.encode("utf-8"))

    # First pass changes the file; second pass is a no-op.
    assert mod.sanitize_file(sample) is True
    first_pass = sample.read_bytes()
    assert mod.sanitize_file(sample) is False
    assert sample.read_bytes() == first_pass

    # Running from scratch on another copy gives the exact same output (deterministic).
    copy = tmp_path / "copy.ndjson"
    copy.write_bytes(raw.encode("utf-8"))
    mod.sanitize_file(copy)
    assert copy.read_bytes() == first_pass

    # CRLF checkout on Windows must also be idempotent.
    crlf_copy = tmp_path / "crlf.ndjson"
    crlf_copy.write_bytes(first_pass.replace(b"\n", b"\r\n"))
    assert mod.sanitize_file(crlf_copy, check=True) is False

    recs = [json.loads(line) for line in first_pass.decode("utf-8").splitlines()]
    init, start, d1, d2, _stop, assistant, rate = recs

    assert init["cwd"] == r"C:\Users\usuario\Documents\mi-proyecto"
    assert init["mcp_servers"] == [] and init["skills"] == [] and init["plugins"] == []
    assert "mcp__personal__secret" not in init["tools"]
    assert "messaging_socket_path" not in init and "memory_paths" not in init

    # Cross-references match across events and no real ID shapes remain.
    assert init["session_id"] == assistant["session_id"] == rate["session_id"]
    assert init["session_id"] != sid
    assert start["api_message_id"] == assistant["message"]["id"]
    assert not _REAL_API_MSG_ID.search(start["api_message_id"])
    new_tid = start["event"]["content_block"]["id"]
    assert new_tid == assistant["message"]["content"][1]["id"]
    assert new_tid in assistant["wire_tool_inputs"]

    # Split input_json_delta was reconstructed and sanitized.
    reassembled = json.loads(d1["event"]["delta"]["partial_json"] + d2["event"]["delta"]["partial_json"])
    assert reassembled["file_path"] == r"C:\Users\usuario\Documents\mi-proyecto\a.txt"

    # Other path styles & signature & quota.
    assert assistant["message"]["content"][0]["signature"] == mod.FIXED_SIGNATURE
    assert assistant["message"]["content"][1]["input"]["file_path"] == "/c/Users/usuario/Projects/mi-proyecto/a.txt"
    assert assistant["wire_tool_inputs"][new_tid]["file_path"] == "C:/Users/usuario/Desktop/mi-proyecto/a.txt"
    assert "account_id" not in rate["rate_limit_info"]
    assert rate["rate_limit_info"]["unifiedWindows"]["five_hour"]["utilization"] == 0.35
    assert rate["rate_limit_info"]["unifiedWindows"]["seven_day"]["utilization"] == 0.1


def _find_leaked_users(blob: str, *, is_path: bool = False) -> list[str]:
    patterns = (_WIN_USER_PATH, _MSYS_USER_PATH, _ENCODED_USER) if is_path else (_WIN_USER, _MSYS_USER, _ENCODED_USER)
    found: list[str] = []
    for pattern in patterns:
        for match in pattern.finditer(blob):
            user = next(g for g in match.groups() if g is not None).strip()
            if user.lower() != "usuario":
                found.append(f"{match.group(0)!r} -> {user!r}")
    return found


def test_no_fixture_contains_windows_user_other_than_usuario():
    for path in _iter_fixture_files():
        text = path.read_text(encoding="utf-8-sig")
        blobs = [text, *_reassembled_streams(path)]
        for blob in blobs:
            leaked = _find_leaked_users(blob)
            assert not leaked, f"{path.name} contains local user path: {leaked}"
        docs = (
            [json.loads(line) for line in text.split("\n") if line.strip()]
            if path.suffix == ".ndjson"
            else [json.loads(text)]
        )
        for doc in docs:
            for node in _walk_json(doc):
                for key, value in node.items():
                    if key in _PATH_FIELD_KEYS and isinstance(value, str):
                        leaked = _find_leaked_users(value, is_path=True)
                        assert not leaked, f"{path.name} field {key!r} contains local user path: {leaked}"


def test_sanitizer_edge_cases_unicode_breaks_spaces_dots_encoded_and_msys(tmp_path):
    mod = _load_sanitizer()
    # 1. Unicode line separators (U+2028, U+2029, U+0085) must not corrupt NDJSON or break idempotency.
    ndjson = tmp_path / "edge.ndjson"
    raw_lines = [
        json.dumps({
            "type": "system",
            "subtype": "init",
            "cwd": r"C:\Users\John Smith\Documents\Mi.Juego",
            "session_id": "12345678-1234-4234-8234-123456789abc",
            "model": "claude-haiku-5-5",
            "permissionMode": "default",
            "tools": ["Read"],
        }),
        '{"type":"assistant","text":"a\u2028b\u2029c\u0085d"}',
        json.dumps({
            "type": "assistant",
            "text": (
                r"win=C:\Users\John Smith\Documents\Mi.Juego\a.txt "
                r"file=C:\Users\John Smith\Documents\nota.txt "
                "path=PATH=/usr/bin:/c/Users/John Smith/bin "
                "uri=file:///c/Users/alice/a.txt "
                "arr=[/c/Users/bob/a.txt],/c/Users/carol/a.txt>/c/Users/dave/a.txt "
                "enc1=C--Users-John-Smith-CustomDir "
                "enc2=C--Users-jane-doe-Documents-OtroProyecto "
                "enc3=C--Users-jane-doe--claude-projects "
                "enc4='C--Users-erin' enc5=C--Users-frank, ok"
            ),
        }),
    ]
    ndjson.write_bytes(("\n".join(raw_lines) + "\n").encode("utf-8"))

    assert mod.sanitize_file(ndjson) is True
    first = ndjson.read_bytes()
    assert mod.sanitize_file(ndjson) is False
    assert ndjson.read_bytes() == first

    # Must remain valid NDJSON with 3 lines even under splitlines() and preserve the Unicode chars.
    text = first.decode("utf-8")
    assert "\u2028" not in text and "\u2029" not in text and "\u0085" not in text
    parsed_lines = text.splitlines()
    assert len(parsed_lines) == 3
    init_rec, uni_rec, paths_rec = [json.loads(line) for line in parsed_lines]

    assert uni_rec["text"] == "a\u2028b\u2029c\u0085d"
    assert init_rec["cwd"] == r"C:\Users\usuario\Documents\mi-proyecto"

    out_text = paths_rec["text"]
    assert r"win=C:\Users\usuario\Documents\mi-proyecto\a.txt" in out_text
    assert r"file=C:\Users\usuario\Documents\nota.txt" in out_text
    assert "path=PATH=/usr/bin:/c/Users/usuario/bin" in out_text
    assert "uri=file:///c/Users/usuario/a.txt" in out_text
    assert "arr=[/c/Users/usuario/a.txt],/c/Users/usuario/a.txt>/c/Users/usuario/a.txt" in out_text
    assert "enc1=C--Users-usuario-CustomDir" in out_text
    assert "enc2=C--Users-usuario-Documents-mi-proyecto" in out_text
    assert "enc3=C--Users-usuario--claude-projects" in out_text
    assert "enc4='C--Users-usuario'" in out_text
    assert "enc5=C--Users-usuario, ok" in out_text

    # Confirm the test's own user-leak detectors catch spaces, MSYS delimiters, and hyphenated encoded users.
    for leaked in (
        r"C:\Users\usuario Smith\Documents\X",
        "PATH=/usr/bin:/c/Users/alice/bin",
        "file:///c/Users/alice/a.txt",
        "C--Users-usuario-smith-Documents-X",
        "ver C--Users-alice aqui",
    ):
        assert _find_leaked_users(leaked), f"detector missed {leaked!r}"
    for leaked_path in (
        r"C:\Users\usuario Smith",
        "/c/Users/usuario Doe",
    ):
        assert _find_leaked_users(leaked_path, is_path=True), f"path detector missed {leaked_path!r}"


def test_sanitizer_spaces_in_project_containers_and_user_home_cwd(tmp_path):
    mod = _load_sanitizer()
    ndjson = tmp_path / "paths.ndjson"
    raw_lines = [
        json.dumps({
            "type": "system",
            "subtype": "init",
            "cwd": r"C:\Users\John Smith",
            "session_id": "12345678-1234-4234-8234-123456789abc",
            "model": "claude-haiku-5-5",
            "permissionMode": "default",
            "tools": ["Read"],
        }),
        json.dumps({
            "type": "system",
            "subtype": "init",
            "cwd": r"C:\Users\John Smith\Documents\Mi Juego Secreto",
            "session_id": "12345678-1234-4234-8234-123456789abc",
            "model": "claude-haiku-5-5",
            "permissionMode": "default",
            "tools": ["Read"],
        }),
        json.dumps({
            "type": "system",
            "subtype": "init",
            "cwd": r"C:\Users\John Smith\Documents\GitHub\JuegoSecreto",
            "session_id": "12345678-1234-4234-8234-123456789abc",
            "model": "claude-haiku-5-5",
            "permissionMode": "default",
            "tools": ["Read"],
        }),
        json.dumps({
            "type": "system",
            "subtype": "init",
            "cwd": r"C:\Users\John Smith\AppData\Local\orq\state\Mi Juego Secreto-a3c9e1d4",
            "session_id": "12345678-1234-4234-8234-123456789abc",
            "model": "claude-haiku-5-5",
            "permissionMode": "default",
            "tools": ["Read"],
        }),
        json.dumps({
            "type": "assistant",
            "file_path": r"C:\Users\John Smith\Documents\Unity\Juego Secreto\Assets\Main.cs",
            "Path": "/c/Users/Jane Doe",
            "text": (
                r"a=C:\Users\John Smith\Documents\Mi Juego Secreto\a.txt "
                r"b=C:\Users\John Smith\Documents\GitHub\JuegoSecreto\README.md "
                r"c=C:\Users\John Smith\Documents\GitLab\OtroRepo\src\app.py "
                r"d=C:\Users\John Smith\AppData\Local\orq\state\Mi Juego Secreto-a3c9e1d4\worktrees\T-005 "
                "e=C--Users-John-Smith-CustomDir"
            ),
        }),
    ]
    ndjson.write_bytes(("\n".join(raw_lines) + "\n").encode("utf-8"))

    assert mod.sanitize_file(ndjson) is True
    first = ndjson.read_bytes()
    assert mod.sanitize_file(ndjson) is False
    assert ndjson.read_bytes() == first

    recs = [json.loads(line) for line in first.decode("utf-8").splitlines()]
    init_home, init_spaces, init_github, init_state, msg = recs

    assert init_home["cwd"] == r"C:\Users\usuario"
    assert init_spaces["cwd"] == r"C:\Users\usuario\Documents\mi-proyecto"
    assert init_github["cwd"] == r"C:\Users\usuario\Documents\mi-proyecto"
    assert init_state["cwd"] == r"C:\Users\usuario\AppData\Local\orq\state\mi-proyecto"
    assert msg["file_path"] == r"C:\Users\usuario\Documents\mi-proyecto\Main.cs"
    assert msg["Path"] == "/c/Users/usuario"

    text = msg["text"]
    assert r"a=C:\Users\usuario\Documents\mi-proyecto\a.txt" in text
    assert r"b=C:\Users\usuario\Documents\mi-proyecto\README.md" in text
    assert r"c=C:\Users\usuario\Documents\mi-proyecto\app.py" in text
    assert r"d=C:\Users\usuario\AppData\Local\orq\state\mi-proyecto\worktrees\T-005" in text
    assert "e=C--Users-usuario-CustomDir" in text
    for forbidden in ("John", "Smith", "Jane", "Doe", "Secreto", "JuegoSecreto", "OtroRepo", "GitHub", "GitLab", "Unity"):
        assert forbidden not in first.decode("utf-8")


def test_sanitizer_full_path_special_windows_chars_and_encoded_orq_state(tmp_path):
    mod = _load_sanitizer()
    ndjson = tmp_path / "special_paths.ndjson"
    raw_lines = [
        json.dumps({
            "type": "system",
            "subtype": "init",
            "cwd": r"C:\Users\alice\Documents\Mi Juego (copia)",
            "session_id": "12345678-1234-4234-8234-123456789abc",
            "model": "claude-haiku-5-5",
            "permissionMode": "default",
            "tools": ["Read"],
        }),
        json.dumps({
            "type": "system",
            "subtype": "init",
            "cwd": r"C:\Users\O'Connor (dev)\AppData\Local\orq\state\Mi Juego (copia) [v1]",
            "session_id": "12345678-1234-4234-8234-123456789abc",
            "model": "claude-haiku-5-5",
            "permissionMode": "default",
            "tools": ["Read"],
        }),
        json.dumps({
            "type": "system",
            "subtype": "init",
            "cwd": r"C:\Users\O'Connor [dev]",
            "session_id": "12345678-1234-4234-8234-123456789abc",
            "model": "claude-haiku-5-5",
            "permissionMode": "default",
            "tools": ["Read"],
        }),
        json.dumps({
            "type": "assistant",
            "file_path": r"C:\Users\alice\Documents\Mi Juego (copia)\Foo (1).png",
            "Path": r"C:\Users\alice\Documents\O'Connor [v2]\datos [final].json",
            "TargetFile": r"C:\Users\alice\Documents\Proyecto's [2026]\nota's (1).txt",
            "text": (
                "s1=C--Users-alice-AppData-Local-orq-state-ProyectoSecreto-a3c9e1d4 "
                r"s2=C:\Users\alice\.claude\projects\C--Users-alice-AppData-Local-orq-state-ProyectoSecreto-a3c9e1d4-worktrees-T-005\memory"
            ),
        }),
    ]
    ndjson.write_bytes(("\n".join(raw_lines) + "\n").encode("utf-8"))

    assert mod.sanitize_file(ndjson) is True
    first = ndjson.read_bytes()
    assert mod.sanitize_file(ndjson) is False
    assert ndjson.read_bytes() == first

    recs = [json.loads(line) for line in first.decode("utf-8").splitlines()]
    init_copy, init_state, init_user, msg = recs

    assert init_copy["cwd"] == r"C:\Users\usuario\Documents\mi-proyecto"
    assert init_state["cwd"] == r"C:\Users\usuario\AppData\Local\orq\state\mi-proyecto"
    assert init_user["cwd"] == r"C:\Users\usuario"
    assert msg["file_path"] == r"C:\Users\usuario\Documents\mi-proyecto\Foo (1).png"
    assert msg["Path"] == r"C:\Users\usuario\Documents\mi-proyecto\datos [final].json"
    assert msg["TargetFile"] == r"C:\Users\usuario\Documents\mi-proyecto\nota's (1).txt"
    assert "s1=C--Users-usuario-AppData-Local-orq-state-mi-proyecto" in msg["text"]
    assert (
        r"s2=C:\Users\usuario\.claude\projects\C--Users-usuario-AppData-Local-orq-state-mi-proyecto\memory"
        in msg["text"]
    )
    for forbidden in ("alice", "O'Connor", "copia", "ProyectoSecreto", "a3c9e1d4", "Proyecto's"):
        assert forbidden not in first.decode("utf-8")


def test_no_fixture_contains_real_api_message_id_or_secrets_shapes():
    mod = _load_sanitizer()
    for path in _iter_fixture_files():
        text = path.read_text(encoding="utf-8-sig")
        assert not _REAL_API_MSG_ID.search(text), f"{path.name} contains real-looking msg_ ID"
        assert not _REAL_REQ_ID.search(text), f"{path.name} contains real-looking req_ ID"
        assert not _REAL_TOOLU_ID.search(text), f"{path.name} contains real-looking toolu_ ID"
        assert not _REAL_CLAUDE_TEMP_HASH.search(text), f"{path.name} contains unsanitized Claude temp project hash"

        docs = (
            [json.loads(line) for line in text.split("\n") if line.strip()]
            if path.suffix == ".ndjson"
            else [json.loads(text)]
        )
        for doc in docs:
            for node in _walk_json(doc):
                if "api_message_id" in node:
                    assert re.match(r"^msg-f-[0-9a-f]{8}$", str(node["api_message_id"])), (
                        f"{path.name} has unexpected api_message_id: {node['api_message_id']!r}"
                    )
                if "signature" in node and node["signature"]:
                    assert node["signature"] == mod.FIXED_SIGNATURE, f"{path.name} has unsanitized thinking signature"
                if node.get("type") == "system" and node.get("subtype") == "init":
                    assert node.get("mcp_servers") == []
                    assert node.get("skills") == []
                    assert node.get("plugins") == []
                    assert not any(str(t).startswith("mcp__") for t in node.get("tools") or [])
                if node.get("type") == "system" and node.get("subtype") == "commands_changed":
                    assert node.get("commands") == []


def test_event_times_move_to_an_invented_date_keeping_order_and_gaps(tmp_path):
    mod = _load_sanitizer()
    sample = tmp_path / "times.ndjson"
    lines = [
        {"type": "system", "subtype": "status", "timestamp": "2031-07-14T21:37:05.250Z"},
        {"type": "assistant", "timestamp": "2031-07-14T21:37:07.000Z"},
        {"type": "system", "subtype": "task_updated", "patch": {"status": "completed", "end_time": 1941831430500}},
        {"type": "result", "timestamp": "2031-07-14T21:37:12.75Z", "duration_ms": 7500},
    ]
    sample.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    assert mod.sanitize_file(sample)
    first = sample.read_bytes()
    assert not mod.sanitize_file(sample)                       # idempotent
    assert sample.read_bytes() == first
    copy = tmp_path / "copy.ndjson"
    copy.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    mod.sanitize_file(copy)
    assert copy.read_bytes() == first                          # deterministic
    out = [json.loads(line) for line in first.decode("utf-8").splitlines()]
    assert "2031" not in first.decode("utf-8") and "21:37" not in first.decode("utf-8")
    assert out[0]["timestamp"] == mod.FIXED_TIMES_ANCHOR_ISO   # the earliest lands on the anchor
    assert out[1]["timestamp"] == "2026-01-01T00:00:01.750Z"   # every other keeps its distance
    assert out[2]["patch"]["end_time"] == 1767225605250        # epoch ms in the same frame
    assert out[3]["timestamp"] == "2026-01-01T00:00:07.50Z"    # same fractional digits as before
    assert out[3]["duration_ms"] == 7500                        # durations are not times


def test_no_committed_fixture_keeps_its_capture_date():
    mod = _load_sanitizer()
    for path in _iter_fixture_files():
        text = path.read_text(encoding="utf-8-sig")
        docs = (
            [json.loads(line) for line in text.split("\n") if line.strip()]
            if path.suffix == ".ndjson"
            else [json.loads(text)]
        )
        times = [mod._parse_time_us(node[key]) for doc in docs for node in _walk_json(doc)
                 for key in mod.TIME_SHIFT_KEYS if key in node and mod._parse_time_us(node[key]) is not None]
        if times:
            assert min(times) == mod._parse_time_us(mod.FIXED_TIMES_ANCHOR_ISO), path.name
