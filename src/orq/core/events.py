"""The one event shape the rest of orq consumes.

Each adapter turns its CLI's own stream into ``Ev`` objects. The interface, the
fleet tracker and the logs never look at a CLI-specific event.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

# Event kinds.
INIT = "init"                      # session started; data: session_id, model, permission_mode
STATUS = "status"                  # short free-form progress note
TEXT_DELTA = "text_delta"          # partial assistant text; data: text
TEXT = "text"                      # a complete assistant text block; data: text
THINKING = "thinking"              # the model is reasoning; data: tokens (optional)
TOOL_START = "tool_start"          # data: id, name, input, shell (bool)
TOOL_END = "tool_end"              # data: id, name, is_error, output (short)
SUBAGENT_START = "subagent_start"  # data: id, role, description
SUBAGENT_PROGRESS = "subagent_progress"  # data: id, description
SUBAGENT_END = "subagent_end"      # data: id, status
PERMISSION_DENIED = "permission_denied"  # data: tool, input (short), id
PERMISSION_ASK = "permission_ask"  # the agent waits for a permission; data: request_id, request (the CLI's)
RATE_LIMIT = "rate_limit"          # data: provider-specific quota info
RETRY = "retry"                    # data: attempt, error
USAGE = "usage"                    # data: input_tokens, output_tokens, context_tokens
RESULT = "result"                  # a turn finished; data: ok, text, turns, cost_usd, usage, ...
ERROR = "error"                    # something went wrong outside a result
STDERR = "stderr"                  # a line the CLI wrote to stderr
EXIT = "exit"                      # the process ended; data: code
USER = "user"                      # a message sent to the agent; data: text


@dataclass(slots=True)
class Ev:
    kind: str
    summary: str = ""
    data: dict = field(default_factory=dict)
    #: id of the native tool call that spawned the emitter, for a CLI's own subagents
    parent: str | None = None
    agent_id: str = ""
    ts: float = field(default_factory=time.time)
    #: the process that emitted it (core/runner.py), to tell apart two processes of one agent; never written down
    run: object | None = field(default=None, repr=False, compare=False)

    def to_dict(self) -> dict:
        return {
            "ts": round(self.ts, 3),
            "agent_id": self.agent_id,
            "kind": self.kind,
            "summary": self.summary,
            "parent": self.parent,
            "data": self.data,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, default=str)


class EventLog:
    """Append-only JSONL log of normalized events, rotated by size."""

    #: kinds too chatty to be worth keeping on disk
    SKIP = frozenset({TEXT_DELTA, THINKING})

    def __init__(self, path: Path, max_bytes: int = 20 * 1024 * 1024) -> None:
        self.path = path
        self.max_bytes = max_bytes
        path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, ev: Ev) -> None:
        if ev.kind in self.SKIP:
            return
        try:
            if self.path.exists() and self.path.stat().st_size > self.max_bytes:
                self.path.replace(self.path.with_suffix(self.path.suffix + ".1"))
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(ev.to_json() + "\n")
        except OSError:
            # Logging must never take an agent down.
            pass


_KEY = r"(?:access[-_]?token|refresh[-_]?token|token(?!s)|secret|passwd|password|api[-_]?key|access[-_]?key)"
#: a value that looks like a credential when it is not quoted: long, or with digits in it. A type name
#: (``password: string``) or a word (``token = None``) is left alone.
_BARE = r"(?:(?=[A-Za-z0-9+/_.-]*\d)[A-Za-z0-9+/_.-]{8,}|[A-Za-z0-9+/_.-]{20,})(?![\w(])"
_SECRETS = (
    # a private key, whole
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "<clave privada oculta>"),
    # https://user:password@host
    (re.compile(r"(://[^/\s:@]+:)[^@\s/]+(@)"), r"\g<1><oculto>\g<2>"),
    # Authorization: Basic ... / Bearer ...
    (re.compile(r"""(?i)(authorization["']?\s*[:=]\s*["']?(?:basic|bearer)\s+)[^\s"']+"""), r"\g<1><oculto>"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{12,}"), r"\g<1><oculto>"),
    # tokens with a shape of their own: GitHub, GitLab, Anthropic, OpenAI, Slack, AWS, Google
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{16,}"
                r"|sk-ant-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
                r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,})"), "<oculto>"),
    # -accessToken abc / --password "two words" (command lines, as Unity's CLI echoes its own)
    (re.compile(r"""(?i)(-{1,2}(?:access[-_]?token|token|password|passwd|api[-_]?key|secret)[= ]+)("[^"\n]*"|'[^'\n]*'|\S+)"""),
     r"\g<1><oculto>"),
    # "accessToken": "abc" / API_KEY = abc123456 / SECRET_KEY = '...'
    (re.compile(rf"""(?i)((?<![\w.-])["']?[\w.-]*{_KEY}[\w.-]*["']?\s*[:=]\s*)(?:(["'])[^"'\n]+\2|{_BARE})"""),
     lambda m: m.group(1) + (f"{m.group(2)}<oculto>{m.group(2)}" if m.group(2) else "<oculto>")),
)


def redact(text: str) -> str:
    """The output of a tool with what looks like a credential hidden. What orq keeps of a gate (its log,
    the lines it hands back to an author, a notice to a phone) must not carry one: build tools print
    their own tokens (Unity's CLI logs its ``-accessToken`` in clear). It goes by the shape of the text,
    so it is a net and not a guarantee: a secret with no telling name or shape passes."""
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return text


def shorten(text: object, limit: int = 80) -> str:
    """One line, at most ``limit`` characters."""
    s = " ".join(str(text).split())
    return s if len(s) <= limit else s[: limit - 1] + "…"
