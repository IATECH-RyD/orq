"""The project's memory: what a Maestro should know before its first reply.

It is orq's counterpart of a ``CLAUDE.md``: a short file of facts about the project that outlives
every conversation. The Maestro cannot edit files, so it writes here through ``orq memory add``;
a person can also edit the file by hand. It lives outside the repository unless the profile sets
``memory_file``.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from ..config import Profile
from .mailbox import atomic_write_text

HEADER = ("# Memoria de orq: {name}\n\n"
          "Lo que un Maestro debe saber de este proyecto antes de empezar. Un hecho por línea.\n"
          "Se añade con `orq memory add \"...\"` o editando este archivo.\n\n")

_ENTRY = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")
_DATE = re.compile(r"^\(\d{4}-\d{2}-\d{2}\)\s*")


def read(profile: Profile) -> str:
    try:
        return profile.memory_path().read_text(encoding="utf-8")
    except OSError:
        return ""


def entries(profile: Profile) -> list[str]:
    """The facts, in the order they were written."""
    return [m.group(1) for m in (_ENTRY.match(line) for line in read(profile).splitlines()) if m]


def _same(a: str, b: str) -> bool:
    def norm(text: str) -> str:
        return " ".join(_DATE.sub("", text).lower().split())
    return norm(a) == norm(b)


def add(profile: Profile, text: str) -> tuple[int, bool]:
    """Add one fact. Returns its number and whether it was new."""
    fact = " ".join(str(text).split())
    if not fact:
        raise ValueError("no hay nada que guardar")
    existing = entries(profile)
    for index, known in enumerate(existing, start=1):
        if _same(known, fact):
            return index, False
    body = read(profile) or HEADER.format(name=profile.name)
    if not body.endswith("\n"):
        body += "\n"
    body += f"- ({time.strftime('%Y-%m-%d')}) {fact}\n"
    path: Path = profile.memory_path()
    atomic_write_text(path, body)
    return len(existing) + 1, True


def remove(profile: Profile, number: int) -> str:
    """Remove the fact with that number (as ``orq memory show`` lists them) and return it."""
    lines = read(profile).splitlines()
    seen = 0
    for index, line in enumerate(lines):
        m = _ENTRY.match(line)
        if not m:
            continue
        seen += 1
        if seen == number:
            del lines[index]
            atomic_write_text(profile.memory_path(), "\n".join(lines) + "\n")
            return m.group(1)
    raise ValueError(f"no hay ningún hecho con el número {number}")


def for_prompt(profile: Profile, chars: int = 8000) -> str:
    """The facts as they are handed to a Maestro, cut to ``chars`` keeping the most recent."""
    facts = entries(profile)
    if not facts:
        return ""
    kept: list[str] = []
    used = 0
    for fact in reversed(facts):
        if used + len(fact) + 3 > chars and kept:
            break
        kept.append(f"- {fact}")
        used += len(fact) + 3
    dropped = len(facts) - len(kept)
    text = "\n".join(reversed(kept))
    if dropped:
        text = f"(faltan los {dropped} hechos más antiguos; `orq memory show` los da todos)\n" + text
    return text
