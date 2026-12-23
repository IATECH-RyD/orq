"""The one retry of a failed gate (``[gates.<name>] retry_cmd``).

A gate that fails for nothing of the change (a flaky test, a loaded machine) used to send the ticket back to its
author: a whole turn and a round to hear «it was not mine». With ``retry_cmd``, orq runs it once, with no model, before
calling anyone (``Scheduler._run_gate``: the path of the ticket's gates, of the integration's and of ``orq ticket
compuertas``; never the closing steps). Never after a timeout (124), never twice.

A gate that passes on the retry is *unstable*: the chain goes on, and it is written everywhere it can be read — the
ticket's history, what the reviewer reads (core/evidencia.py), the integration's step, ``Ticket.unstable`` and the
card (core/retro.py), from where ``orq rsi`` points out what keeps coming back. A retried pass is never written down as
a pass on that tree (core/reuso.py): the same tree both failed and passed.

Nothing counts after a run that changed a file git follows or moved ``HEAD`` (``what_changed``): after the first run
there is no retry, and a retry that did it does not pass.

This module is that check and what is said about a retry. The names of what failed are read from the NUnit/JUnit XML the first run
wrote and from the lines pytest and bun print; they are text from the project, so they are cut and cleaned before
they go into the history, which the evaluation of models reads as orq's words (core/evaluacion.py).
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from . import evidencia, gitops

#: names of what failed kept of one retry, and shown in one line of the history
MAX_NAMES = 20
SHOWN_NAMES = 5
_PRINTED = [
    re.compile(r"^(?:FAILED|ERROR) (?P<name>\S.*?\.py(?:::.*?)?)(?: - .*)?$", re.MULTILINE),    # pytest
    re.compile(r"^\(fail\) (?P<name>.+?)(?: \[[\d.]+m?s\])?$", re.MULTILINE),                     # bun
]


def clean(name: str) -> str:
    """One line, short, and without «»: no test name can read like a message of orq's («la compuerta «x» falló»)."""
    return " ".join(str(name).replace("«", "").replace("»", "").split())[:160]


def failed_names(text: str, from_xml: list[str]) -> list[str]:
    found = list(from_xml)
    text = (text or "").replace("\r", "")
    for pattern in _PRINTED:
        found += [m["name"] for m in pattern.finditer(text)]
    return list(dict.fromkeys(n for n in map(clean, found) if n))[:MAX_NAMES]


def first_run(name: str, code: int, text: str, tail: str, folder: Path, started: float) -> dict:
    """What the failed first run showed. Read before the retry runs: it may write the same XML file again."""
    proved = evidencia.record(name, code, time.time() - started, text, folder, started, False)
    return {"code": code, "seconds": proved["seconds"], "totals": proved["totals"],
            "failed": failed_names(text, proved["failed"]), "tail": tail}


def _what(info: dict) -> str:
    names = info.get("failed") or []
    if not names:
        return "su salida no nombra pruebas"
    more = f" y {len(names) - SHOWN_NAMES} más" if len(names) > SHOWN_NAMES else ""
    return "falló: " + "; ".join(names[:SHOWN_NAMES]) + more


async def tracked_state(folder: Path) -> tuple[str, str, str] | None:
    """What a gate checks, as git sees it: ``(commit, changed files, what they hold)`` of the files git follows (the
    diff carries the hash of each one's content); None when git cannot say. Files git does not follow are not in it:
    a test run writes its results there."""
    try:
        head = await gitops.rev_parse(folder, "HEAD")
        code, status, _ = await gitops.git(folder, "status", "--porcelain", "-uno", timeout=60)
        code2, diff, _ = await gitops.git(folder, "diff", "HEAD", "--full-index", "--no-ext-diff", "--no-textconv",
                                          "--no-color", timeout=120)
    except (gitops.GitError, OSError):
        return None
    if not head or code != 0 or code2 != 0:
        return None
    return head, status, diff


def what_changed(before: tuple[str, str, str] | None, after: tuple[str, str, str] | None) -> str:
    """What a run did to the files git follows or to ``HEAD``, in words; "" when nothing. A run that changed them
    left something other than the commit for the next one to check, so no retry counts after it: a formatter with
    ``--fix`` fails, and then passes on what it rewrote. Not knowing is not «nothing»."""
    if before is None or after is None:
        return "git no puede decir si cambió archivos que git sigue"
    if before == after:
        return ""
    if before[0] != after[0]:
        return "movió HEAD"
    old, new = before[1].splitlines(), after[1].splitlines()
    # the same list as before means more was written in a file that was already changed
    lines = [line for line in new if line not in old] or new or old
    names = [clean(line.strip().split(" ", 1)[-1]) for line in lines]
    more = f" y {len(names) - SHOWN_NAMES} más" if len(names) > SHOWN_NAMES else ""
    return "cambió archivos que git sigue (" + ", ".join(names[:SHOWN_NAMES]) + more + ")"


def refusal_text(info: dict) -> str:
    """For whoever reads why a gate with ``retry_cmd`` failed although a retry was due: the author, the integration."""
    if info.get("command"):
        head = f"orq la reintentó una vez (`retry_cmd`) y pasó, pero el reintento no vale: {info['refused']}."
    else:
        head = f"orq no la reintentó: {info['refused']}."
    return (head + " Repetirla comprobaría esos cambios, no lo que hay confirmado: es un fallo normal. Si quedaron "
                   "archivos sin confirmar en la carpeta, míralos y confírmalos o descártalos.")


def step_detail(info: dict) -> str:
    """The detail of an integration step that passed on the retry."""
    return f"inestable: pasó al reintentarla; la primera vez {_what(info)}"


def history_line(name: str, info: dict, place: str) -> str:
    """Never «la compuerta «x» falló»: that is how a correction is counted (core/evaluacion.py, core/retro.py)."""
    if info.get("refused"):
        head = (f"compuerta «{name}» ({place}): código {info['code']} y "
                + ("el reintento no vale" if info.get("command") else "no se reintenta") + f": {info['refused']}")
    elif info.get("passed"):
        head = f"compuerta «{name}» inestable ({place}): código {info['code']} y, al reintentarla una vez, pasó"
    else:
        head = (f"compuerta «{name}» ({place}): código {info['code']} y, al reintentarla una vez, código "
                f"{info['again_code']}")
    log = f" Registro del primer intento: {info['log']}." if info.get("log") else ""
    return f"{head}. La primera vez {_what(info)}.{log}"


def event(name: str, info: dict, place: str) -> dict:
    """What ``Ticket.unstable`` and the card keep of a gate that passed on the retry."""
    return {"gate": name, "tests": list(info.get("failed") or []), "code": info["code"], "where": place,
            "at": round(time.time(), 3)}
