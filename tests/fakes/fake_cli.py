"""A scripted stand-in for ``claude``, ``agy`` and ``codex`` in stream-json mode.

Usage: fake_cli.py <claude|agy|codex> <scenario>

For every user message read from stdin it prints the events of one turn in the
real CLI's format. Scenarios:
  ok        answers with a short text
  fail      ends the turn with an error
  verdict   answers with a structured verdict taken from FAKE_VERDICT (JSON)
  author    creates a file in the working folder, commits it, then answers
  dirty     creates a file and leaves it uncommitted
  quota     reports a tripped usage limit and fails
  loop      makes the same call FAKE_LOOP_TIMES times and stays there; resumed, it does its work
  slow      waits FAKE_SLEEP seconds before answering
  linger    answers, then stays alive after its input ends (a command it left running in the background)
  switch    each turn takes the scenario written in FAKE_SCENARIO (ok, fail, quota or busy-quota: a tool, then cut)

Environment, all optional:
  FAKE_LOG           file where every message received is appended, one JSON object per line
  FAKE_LS            with FAKE_LOG, also record the files under the working folder and .orq/DIFF.patch
  FAKE_SCENARIO      file the ``switch`` scenario reads before every turn
  FAKE_SUMMARY       what to answer when orq asks for a handover summary
  FAKE_COMPACT       "fail": ``/compact`` answers that there is nothing to compact; "error": its turn ends in error
                     (claude)
  FAKE_INPUT_TOKENS  context size to report on each reply
  FAKE_DIE_FILE      if this file exists, delete it and exit with an error before reading anything
                     (a session that cannot be resumed)
  FAKE_START_SLEEP   seconds it takes to start: nothing is read before (a CLI still loading)
  FAKE_ON_RESUME     what Claude Code says by itself on --resume, before reading anything: "notice", the empty
                     result of a background command left unfinished; "unknown", the error result of a session it
                     does not have, and it exits; "startup", an error result of a start that failed for something
                     else, and it exits. A process started without --resume says none of it
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid

sys.stdin.reconfigure(encoding="utf-8")        # the real CLIs read UTF-8, whatever the console's code page
engine, scenario = sys.argv[1], sys.argv[2]
session = os.environ.get("FAKE_SESSION") or str(uuid.uuid4())
turn = 0
READ = int(os.environ.get("FAKE_INPUT_TOKENS") or 120)
WRITTEN = int(os.environ.get("FAKE_OUTPUT_TOKENS") or 20)
CACHED = int(os.environ.get("FAKE_CACHE_TOKENS") or 0)
THOUGHT = int(os.environ.get("FAKE_THINKING_TOKENS") or 0)

die = os.environ.get("FAKE_DIE_FILE")
if die and os.path.exists(die):
    os.remove(die)
    sys.stderr.write("No conversation found with that session ID\n")
    sys.exit(1)


def out(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def received(line: str) -> str:
    """The text of one user message, whatever the dialect."""
    try:
        content = (json.loads(line).get("message") or {}).get("content")
    except ValueError:
        return line
    return content if isinstance(content, str) else json.dumps(content)


def remember(text: str) -> None:
    path = os.environ.get("FAKE_LOG")
    if not path:
        return
    entry = {"engine": engine, "session": session, "turn": turn, "text": text, "cwd": os.getcwd()}
    if os.environ.get("FAKE_LS"):
        # What an agent could read from where it stands: the files, and the patch it was handed.
        files = []
        for folder, _, names in os.walk("."):
            if ".git" in folder.replace("\\", "/").split("/"):
                continue
            files += [os.path.join(folder, name).replace("\\", "/")[2:] for name in names]
        entry["files"] = sorted(files)[:400]
        try:
            with open(os.path.join(".orq", "DIFF.patch"), encoding="utf-8") as fh:
                entry["patch"] = fh.read()
        except OSError:
            entry["patch"] = None
        try:
            with open(os.path.join(".orq", "CAMBIOS.patch"), encoding="utf-8") as fh:
                entry["changes_patch"] = fh.read()
        except OSError:
            entry["changes_patch"] = None
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def claude_turn(text: str, ok: bool = True, structured=None, tools=()) -> None:
    out({"type": "system", "subtype": "init", "session_id": session,
         "model": os.environ.get("FAKE_MODEL", "claude-fake"), "cwd": os.getcwd(),
         "permissionMode": "acceptEdits", "tools": ["Read"], "apiKeySource": "none"})
    for i, (name, tool_input) in enumerate(tools):
        tid = f"toolu_{turn}_{i}"
        out({"type": "assistant", "parent_tool_use_id": None,
             "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": tool_input}],
                         "usage": {"input_tokens": 100, "output_tokens": 10}}})
        out({"type": "user", "parent_tool_use_id": None,
             "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}})
    if ok:
        out({"type": "assistant", "parent_tool_use_id": None,
             "message": {"content": [{"type": "text", "text": text}], "usage": {"input_tokens": READ, "output_tokens": 20}}})
    cost = float(os.environ["FAKE_COST_USD"]) if os.environ.get("FAKE_COST_USD") else 0.01 * turn
    result = {"type": "result", "subtype": "success" if ok else "error_during_execution", "is_error": not ok,
              "result": text if ok else "", "session_id": session, "num_turns": turn, "total_cost_usd": cost,
              "usage": {"input_tokens": READ, "output_tokens": WRITTEN}, "terminal_reason": "completed" if ok else "error",
              "modelUsage": {"claude-fake": {"contextWindow": 200000}}, "permission_denials": []}
    if structured is not None:
        result["structured_output"] = structured
    out(result)


def claude_compact(ok: bool) -> None:
    """``/compact`` in print mode, as Claude Code 2.1.346 reports it: a boundary, then a result with no turns, no
    text and no usage. When it cannot, the result is not an error either."""
    error = "Not enough messages to compact."
    init = {"type": "system", "subtype": "init", "session_id": session, "model": "claude-fake", "cwd": os.getcwd(),
            "permissionMode": "acceptEdits", "tools": ["Read"], "apiKeySource": "none"}
    out({"type": "system", "subtype": "status", "status": "compacting"})
    out({"type": "system", "subtype": "status", "status": None,
         **({"compact_result": "success"} if ok else {"compact_result": "failed", "compact_error": error})})
    out(init)
    zero = {"input_tokens": 0, "output_tokens": 0}
    if ok:
        out({"type": "system", "subtype": "compact_boundary", "session_id": session,
             "compact_metadata": {"trigger": "manual", "pre_tokens": READ, "post_tokens": 1700}})
        out({"type": "user", "isSynthetic": True, "parent_tool_use_id": None,
             "message": {"role": "user", "content": "This session is being continued from a previous conversation."}})
        out({"type": "user", "isReplay": True, "parent_tool_use_id": None,
             "message": {"role": "user", "content": "<local-command-stdout>Compacted </local-command-stdout>"}})
    else:
        out({"type": "assistant", "parent_tool_use_id": None,
             "message": {"model": "<synthetic>", "content": [{"type": "text", "text": error}], "usage": zero}})
    out({"type": "result", "subtype": "success", "is_error": False, "result": "" if ok else error,
         "session_id": session, "num_turns": 0, "total_cost_usd": 0.01 * turn, "usage": zero,
         "permission_denials": []})


def agy_turn(text: str, ok: bool = True, structured=None, tools=()) -> None:
    out({"event": "init", "conversation_id": session, "init": {"model": "gemini-fake", "cwd": os.getcwd(),
                                                              "tools": [], "permission_mode": "request-review"}})
    step = 1
    for name, params in tools:
        out({"event": "step_update", "step_update": {"step_index": step, "state": "ACTIVE", "step_type": "tool",
                                                    "tool_name": name, "tool_info": {"name": name, "parameters": params}}})
        out({"event": "step_update", "step_update": {"step_index": step, "state": "DONE", "step_type": "tool",
                                                    "tool_name": name, "tool_info": {"name": name, "parameters": params, "output": "ok"}}})
        step += 1
    if ok:
        out({"event": "step_update", "step_update": {"step_index": step, "state": "ACTIVE", "step_type": "agent_response", "text_delta": text}})
        out({"event": "step_update", "step_update": {"step_index": step, "state": "DONE", "step_type": "agent_response",
                                                    "usage": {"input_tokens": READ, "output_tokens": 20}}})
    usage = {"input_tokens": READ, "output_tokens": WRITTEN}
    if CACHED:
        usage["cache_read_tokens"] = CACHED
    if THOUGHT:
        usage["thinking_tokens"] = THOUGHT
    result = {"conversation_id": session, "status": "SUCCESS" if ok else "ERROR", "response": text if ok else "",
              "num_turns": turn, "usage": usage}
    if structured is not None:
        result["structured_output"] = structured
    out({"event": "result", "result": result})


def codex_turn(text: str, ok: bool = True, structured=None, tools=()) -> None:
    out({"type": "thread.started", "thread_id": session})
    out({"type": "turn.started"})
    if ok:
        out({"type": "item.completed", "item": {"id": f"item_{turn}", "type": "agent_message", "text": text}})
        out({"type": "turn.completed", "usage": {"input_tokens": READ, "cached_input_tokens": CACHED,
                                                 "output_tokens": WRITTEN, "reasoning_output_tokens": THOUGHT}})
    else:
        out({"type": "turn.failed", "error": {"message": text or "error"}})


def emit(text: str, **kw) -> None:
    if engine == "claude":
        claude_turn(text, **kw)
    elif engine == "codex":
        codex_turn(text, **kw)
    else:
        agy_turn(text, **kw)


def git(*args: str) -> None:
    subprocess.run(["git", *args], check=True, capture_output=True)


def _messages():
    if engine == "codex":
        body = sys.stdin.read()
        if body.strip():
            yield body
        return
    for line in sys.stdin:
        if line.strip():
            yield line


def on_resume(said: str, resumed: str) -> None:
    """As measured on Claude Code 2.1.355 with nothing written to it (sondas/2026-12-23); the fields of the error
    that the probe left out, on the same version: the id is the one asked for, ``errors`` and
    ``startup_failure_reason``."""
    empty = {"type": "result", "num_turns": 0, "duration_api_ms": 0, "result": "", "session_id": session,
             "usage": {"input_tokens": 0, "output_tokens": 0}, "permission_denials": []}
    if said in ("unknown", "startup"):
        failed = {**empty, "subtype": "error_during_execution", "is_error": True, "session_id": resumed}
        if said == "unknown":
            error = f"No conversation found with session ID: {resumed}"
            sys.stderr.write(error + "\n")
            failed.update(errors=[error], startup_failure_reason="resume_target_not_found")
        out(failed)
        sys.exit(1)
    out({"type": "system", "subtype": "init", "session_id": session, "model": "claude-fake", "cwd": os.getcwd(),
         "permissionMode": "acceptEdits", "tools": ["Read"], "apiKeySource": "none"})
    out({**empty, "subtype": "success", "is_error": False, "origin": {"kind": "task-notification"}})


time.sleep(float(os.environ.get("FAKE_START_SLEEP") or 0))
if os.environ.get("FAKE_ON_RESUME") and "--resume" in sys.argv:
    on_resume(os.environ["FAKE_ON_RESUME"], sys.argv[sys.argv.index("--resume") + 1])

for line in _messages():
    turn += 1
    said = line if engine == "codex" else received(line)
    remember(said)
    if sys.argv[2] == "switch":
        with open(os.environ["FAKE_SCENARIO"], encoding="utf-8") as fh:
            scenario = fh.read().strip()
    if scenario == "busy-quota":
        if engine == "claude":
            out({"type": "assistant", "parent_tool_use_id": None, "message": {
                "content": [{"type": "tool_use", "id": f"tool-{turn}", "name": "Bash", "input": {"command": "orq status"}}]}})
        scenario = "quota"
    if engine == "claude" and said == "/compact" and os.environ.get("FAKE_COMPACT") == "error":
        emit("", ok=False)
    elif engine == "claude" and said == "/compact":
        claude_compact(os.environ.get("FAKE_COMPACT") != "fail")
    elif "[orq: relevo]" in said and os.environ.get("FAKE_SUMMARY"):
        emit(os.environ["FAKE_SUMMARY"])
    elif scenario == "ok":
        emit(f"respuesta {turn}")
    elif scenario == "fail":
        emit("", ok=False)
    elif scenario == "verdict":
        verdict = json.loads(os.environ["FAKE_VERDICT"])
        emit(json.dumps(verdict), structured=verdict)
    elif scenario == "author":
        # A resumed session is a new process: count what is already on disk, not turns.
        where = os.environ.get("FAKE_AUTHOR_DIR") or "."        # a subfolder, for tests about which paths a ticket touches
        os.makedirs(where, exist_ok=True)
        n = len([f for f in os.listdir(where) if f.startswith("nuevo_")]) + 1
        name = f"nuevo_{n}.txt" if where == "." else f"{where}/nuevo_{n}.txt"
        with open(name, "w", encoding="utf-8") as fh:
            fh.write(f"contenido {n}\n")
        git("add", "-A")
        git("-c", "user.email=a@b.c", "-c", "user.name=Autor", "-c", "commit.gpgsign=false", "commit", "-q", "-m", f"cambio {n}")
        tool = ("Write", {"file_path": os.path.join(os.getcwd(), name)}) if engine == "claude" else ("write_file", {"Path": os.path.join(os.getcwd(), name)})
        emit(f"hecho en la ronda {n}", tools=[tool])
    elif scenario == "asks":
        # Claude Code with --permission-prompt-tool stdio: asks its host and waits, mid-turn, for the answer
        out({"type": "control_request", "request_id": f"req-{turn}", "request": {
            "subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "npm pack simple-icons"},
            "description": "Descargar los iconos"}})
        answer = json.loads(sys.stdin.readline())
        response = answer["response"]["response"]
        assert answer["response"]["request_id"] == f"req-{turn}"
        emit(f"permitido: {response['updatedInput']['command']}" if response["behavior"] == "allow"
             else f"rechazado: {response['message']}")
    elif scenario == "replan":
        # commits something each time; answers FAKE_REPLAN the first FAKE_REPLAN_TIMES times, then delivers
        n = len([f for f in os.listdir(".") if f.startswith("parte_")]) + 1
        with open(f"parte_{n}.txt", "w", encoding="utf-8") as fh:
            fh.write(f"parte {n}\n")
        git("add", "-A")
        git("-c", "user.email=a@b.c", "-c", "user.name=Autor", "-c", "commit.gpgsign=false", "commit", "-q", "-m", f"parte {n}")
        emit(os.environ["FAKE_REPLAN"] if n <= int(os.environ.get("FAKE_REPLAN_TIMES") or 1) else "hecho")
    elif scenario in ("once", "blocked", "stuck"):
        # once: commits only the first time, then answers without changing anything (T-002's author);
        # blocked: commits, then says which permission it lacks
        def turn_marker_exists() -> bool:
            return os.path.exists("una_vez.txt") and not first

        first = not os.path.exists("una_vez.txt")
        if first:
            with open("una_vez.txt", "w", encoding="utf-8") as fh:
                fh.write("hecho\n")
            git("add", "-A")
            git("-c", "user.email=a@b.c", "-c", "user.name=Autor", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "una vez")
        if scenario == "stuck" and turn_marker_exists():
            emit("## SIN CAMBIOS: sigue faltando la red para bajar los iconos")
        elif scenario == "blocked":
            emit("**BLOQUEADO POR PERMISO:** ejecutar `npm pack simple-icons` para descargar los iconos\n\nLo demás está hecho.")
        else:
            emit("no puedo corregirlo sin red")
    elif scenario in ("unrelated", "unrelated_commits", "unrelated_dirty"):
        # commits its work once; asked to correct it, answers that the failure is not its own. ``unrelated`` touches
        # nothing; the others commit something, or leave it uncommitted, before saying so
        if not os.path.exists("trabajo.txt"):
            with open("trabajo.txt", "w", encoding="utf-8") as fh:
                fh.write("hecho\n")
            git("add", "-A")
            git("-c", "user.email=a@b.c", "-c", "user.name=Autor", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "trabajo")
            emit("hecho")
        else:
            if scenario != "unrelated":
                with open("intento.txt", "w", encoding="utf-8") as fh:
                    fh.write("un intento\n")
            if scenario == "unrelated_commits":
                git("add", "-A")
                git("-c", "user.email=a@b.c", "-c", "user.name=Autor", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "intento")
            emit("## SIN CAMBIOS: " + os.environ.get("FAKE_SAYS", "es una prueba inestable, ajena a mi cambio"))
    elif scenario == "dirty":
        if not os.path.exists("suelto.txt"):
            with open("suelto.txt", "w", encoding="utf-8") as fh:
                fh.write("sin commit\n")
            emit("lo dejé sin commit")
        else:
            git("add", "-A")
            git("-c", "user.email=a@b.c", "-c", "user.name=Autor", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "ahora sí")
            emit("confirmado")
    elif scenario == "quota":
        out({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour",
                                                             "resetsAt": time.time() + 3600, "overageStatus": "rejected"}})
        emit("", ok=False)
    elif scenario == "loop":
        # makes the same call FAKE_LOOP_TIMES times and stays there; resumed, it works (or loops again: FAKE_LOOP_ALWAYS)
        if "--resume" in sys.argv and not os.environ.get("FAKE_LOOP_ALWAYS"):
            with open("nuevo_1.txt", "w", encoding="utf-8") as fh:
                fh.write("hecho\n")
            git("add", "-A")
            git("-c", "user.email=a@b.c", "-c", "user.name=Autor", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "tras el corte")
            emit("hecho tras cambiar de enfoque")
        else:
            out({"type": "system", "subtype": "init", "session_id": session, "model": "claude-fake", "cwd": os.getcwd(),
                 "permissionMode": "acceptEdits", "tools": ["Bash"], "apiKeySource": "none"})
            for i in range(int(os.environ.get("FAKE_LOOP_TIMES") or 12)):
                out({"type": "assistant", "parent_tool_use_id": None, "message": {"content": [
                    {"type": "tool_use", "id": f"toolu_{i}", "name": "Bash",
                     "input": {"command": os.environ.get("FAKE_LOOP_CMD") or "npm test"}}]}})
                out({"type": "user", "parent_tool_use_id": None, "message": {"content": [
                    {"type": "tool_result", "tool_use_id": f"toolu_{i}", "content": "falla igual"}]}})
            if os.environ.get("FAKE_LOOP_ENDS"):
                emit("hecho")
            else:
                time.sleep(60)
    elif scenario == "slow":
        time.sleep(float(os.environ.get("FAKE_SLEEP", "30")))
        emit("tarde")
    elif scenario == "linger":
        emit("hecho")
        sys.stdout.flush()
        time.sleep(120)
