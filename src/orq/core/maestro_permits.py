"""The Maestro answers the agents' permission requests, when the project lets it.

``[maestro] answer_permissions = true`` in the profile. Asked by a Maestro after a night of
«Permitir» on routine PowerShell from its authors. Then:

- each ``permiso`` decision an agent raises (``core/permissions.py``) is also sent to the Maestro as a notice
  of orq's, with how to answer it: ``orq permiso answer D-NNN permitir|rechazar --motivo "…"``;
- only ``permiso`` decisions: the questions of ``orq decision ask`` stay the person's, and so does
  «Permitir siempre» (the Maestro allows once, never a lasting rule);
- a fixed refusal list (``refusal``) the Maestro cannot get around: such a request stays for the person;
- every answer is the Maestro's on record (``answered_by``) and shows in the activity the phone sees
  («permitido por el Maestro»).

Off (the default), nothing changes.

With full power on (core/pleno.py) the Maestro gets every request whatever the profile says, and may allow what
``refusal`` lists (with a reason, marked in the trail) and «Permitir siempre» (a lasting rule, which the summary lists
as still in force after the power ends). Every answer it gives then is written in the trail first.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Callable

from .models import Decision
from .resultado import CITED, quoted_whole

ALLOW_WORDS = ("permitir", "allow", "si", "sí")
ALWAYS_WORDS = ("siempre", "permitir-siempre", "always")
DENY_WORDS = ("rechazar", "deny", "no")

_SHELLS = ("Bash", "PowerShell")
_NETWORK_TOOLS = ("WebFetch", "WebSearch")
_FILE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit", "Read")

#: (what it is, pattern on a shell command)
_COMMANDS = [
    ("git push/fetch/pull y remotos", r"\bgit\b[^\n]*?\b(push|fetch|pull|clone|remote|ls-remote|submodule)\b"),
    ("red", r"\b(curl|wget|Invoke-WebRequest|iwr|Invoke-RestMethod|irm|Start-BitsTransfer|ssh|scp|sftp|ftp|nc|ncat|"
            r"telnet|Test-NetConnection|Net\.WebClient|Net\.Http|HttpClient|DownloadFile|DownloadString)\b"),
    ("instalar paquetes", r"\b(npm|pnpm|yarn|bun)\s+(i|install|add|ci|update|upgrade)\b|\bnpx\b|\b(pip|pip3)\s+install\b|"
                          r"\buv\s+(add|pip\s+install|tool\s+install|sync)\b|\b(winget|choco|scoop|brew|apt|apt-get)\b|"
                          r"\bdotnet\s+(add|tool\s+install|restore)\b|\bInstall-(Module|Package|Script)\b|"
                          r"\bgem\s+install\b|\bcargo\s+install\b"),
    ("ajustes de Claude Code o de agy", r"settings(\.local)?\.json|\.agents[\\/]hooks\.json|\.claude[\\/]"),
    ("ProjectSettings de Unity", r"ProjectSettings[\\/]?"),
    ("el perfil o el estado de orq", r"\borq\.toml\b|[\\/]orq[\\/]state[\\/](?![^\s\"']*worktrees)|\.orq[\\/]"),
    ("claves y secretos", r"\.env\b|\.(pem|key|jks|keystore|p12|pfx)\b|id_(rsa|ed25519)|secrets?\b|credential|token"),
]
_COMPILED = [(why, re.compile(pattern, re.IGNORECASE)) for why, pattern in _COMMANDS]
_ADB = re.compile(r"\badb(\.exe)?\b", re.IGNORECASE)
#: absolute paths in a command (Windows or POSIX)
_ABS = re.compile(r"""(?:[A-Za-z]:[\\/]|\\\\|(?<![\w.])/(?:home|Users|tmp|var|mnt|opt|srv|etc|c|d)/)[^\s"'`,;|)]*""")


def _inside(path: str, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _adb_under_phone(command: str, shell: str) -> bool:
    """Whether every adb of a command runs under ``orq lock run --name phone``, which takes the lock for it. An
    ``orq telefono`` that only names adb (in the text it writes) takes it by itself."""
    from . import lanzamiento
    from .permissions import split_chain

    parts = split_chain(command, shell)
    if parts is None:
        return False
    for part in parts:
        if not _ADB.search(part):
            continue
        if (lanzamiento.argv_of(part, shell) or [])[:2] == ["orq", "telefono"]:
            continue
        try:
            order = lanzamiento.order_of(part)
        except lanzamiento.Unreadable:
            return False
        if order is None or "phone" not in order[1]:
            return False
    return True


def _read_again(command: str, shell: str) -> bool:
    """Whether some ``orq lock run`` of a command runs `cmd` or PowerShell with something it would take for another one."""
    from . import lanzamiento

    try:
        return any(map(lanzamiento.reads_again, lanzamiento.launches(command, shell)))
    except lanzamiento.Unreadable:
        return False                    # ``Permissions.ask`` does not even ask for it


def refusal(request: dict, phone_holder: str | None = None) -> str | None:
    """Why the Maestro may not allow this request (it stays for the person), or None.

    ``request``: ``{"tool", "input", "cwd", "ticket"}`` as ``Permissions.ask`` saved it."""
    tool = str(request.get("tool") or "")
    data = request.get("input") if isinstance(request.get("input"), dict) else {}
    cwd = Path(str(request.get("cwd") or ""))
    ticket = str(request.get("ticket") or "")
    if not str(request.get("cwd") or ""):
        return "no se sabe en qué carpeta trabaja quien lo pide"
    if tool in _NETWORK_TOOLS or tool.startswith("mcp__"):
        return "usa la red o un servidor externo"
    texts: list[str] = []
    if tool in _SHELLS:
        command = str(data.get("command") or "")
        texts.append(command)
        for why, pattern in _COMPILED:
            if pattern.search(command):
                return why
        if _ADB.search(command) and not (phone_holder and ticket and ticket in phone_holder) \
                and not _adb_under_phone(command, tool):
            return "usa adb sin tener el cerrojo phone"
        if _read_again(command, tool):
            return "lanza una consola con signos que volvería a leer como otra orden"
        for path in _ABS.findall(command):
            if not _inside(path, cwd):
                return f"toca una ruta fuera de la carpeta del ticket ({path})"
    elif tool in _FILE_TOOLS:
        path = str(data.get("file_path") or data.get("notebook_path") or data.get("path") or "")
        texts.append(path)
        if path and not _inside(path if Path(path).is_absolute() else str(cwd / path), cwd):
            return f"toca una ruta fuera de la carpeta del ticket ({path})"
        for why, pattern in _COMPILED[3:]:
            if pattern.search(path):
                return why
    else:
        return f"la herramienta {tool or '?'} no está entre las que el Maestro puede permitir"
    return None


def tell_text(decision: Decision, pleno: bool = False) -> str:
    # the command and its reason are the agent's words: whole, but never as lines of orq's (core/resultado.py)
    head = f"[aviso de orq] {decision.id}: un agente pide permiso.\n{quoted_whole(decision.question)}\n{CITED}\n\n"
    if pleno:
        return (f"{head}"
                f"Con el poder pleno lo contestas tú: `orq permiso answer {decision.id} permitir`, "
                f"`orq permiso answer {decision.id} siempre` (una regla que sigue después del poder pleno) o "
                f"`orq permiso answer {decision.id} rechazar --motivo \"…\"`. Lo que orq no te dejaría permitir sin el "
                f"poder pleno (red, instalar, push/fetch, fuera de la carpeta del ticket, ajustes, perfil, claves, adb sin "
                f"el cerrojo phone) lo puedes permitir con --motivo, y queda marcado en el rastro.")
    return (f"{head}"
            f"Puedes contestarlo tú (el proyecto lo permite): `orq permiso answer {decision.id} permitir` o "
            f"`orq permiso answer {decision.id} rechazar --motivo \"…\"`. Permite solo lo rutinario para el ticket; "
            f"lo que dudes, déjalo sin contestar y lo verá la persona. orq rechaza por su cuenta lo que nunca puedes "
            f"permitir (red, instalar, push/fetch, fuera de la carpeta del ticket, ajustes, perfil, claves, adb sin "
            f"el cerrojo phone). No hace falta que lo menciones si no tienes nada que añadir.")


def attach(hub, session: Callable[[], object | None]) -> None:
    """Sends each new permission request to the Maestro ``session()`` holds, when the profile lets it answer."""
    from .maestro import MAESTRO_ID

    def tell(decision: Decision) -> None:
        from . import pleno as P

        folder = getattr(hub.profile, "state_dir", None)
        full = folder is not None and P.active_in(folder) is not None
        if not (full or getattr(hub.profile, "maestro_answers_permissions", False)) or decision.asked_by == MAESTRO_ID:
            return
        if session() is None:
            return
        # if it cannot be passed on, the request is still the person's to answer (core/avisos.py says so)
        hub.avisos.add(tell_text(decision, full), at_once=True, decision=decision.id)

    hub.permissions.tell = tell


def lasting_rule(decision: Decision) -> str:
    """The rule «Permitir siempre» adds for this request, as ``Permissions.ask`` kept it in the request; or "".

    Never searched for in the whole question: its «Para qué» is the agent's own text and could name another rule.
    A request from before the rule was kept: only the question's last line, the one ``ask`` writes."""
    from .permissions import ALWAYS

    rule = (decision.request or {}).get("rule")
    if isinstance(rule, str) and rule.strip():
        return rule.strip()
    lines = (decision.question or "").splitlines()
    match = re.fullmatch("«" + re.escape(ALWAYS) + r"» añade la regla (.+)\.", lines[-1].strip()) if lines else None
    return match.group(1).strip() if match else ""


def answer(store, decision_id: str, verdict: str, reason: str = "", *, by: str, phone_holder: str | None = None,
           pleno=None, state_dir: Path | None = None) -> str:
    """Records an answer to a ``permiso`` decision. Returns what to print; raises ValueError when it may not.

    ``pleno``: the Maestro's full power (core/pleno.py). Then what ``refusal`` lists may be allowed with a
    ``reason``, «siempre» too, and the answer is written in the trail of ``state_dir`` before it counts."""
    from .permissions import ALLOW, ALWAYS, DENY

    decision = store.get(decision_id)
    if decision.kind != "permiso":
        raise ValueError(f"{decision.id} no es una petición de permiso: esa decisión es de la persona.")
    if decision.state != "asked":
        raise ValueError(f"{decision.id} ya está contestada ({decision.answer}).")
    word = verdict.strip().lower()
    full = pleno is not None and by == "maestro"
    why = ""
    if word in ALLOW_WORDS or word in ALWAYS_WORDS:
        if by == "maestro":
            why = refusal(decision.request or {}, phone_holder) or ""
            if why and not full:
                raise ValueError(f"{decision.id}: no puedes permitirlo porque {why}. Queda para la persona.")
            if why and not reason.strip():
                raise ValueError(f"{decision.id}: sin el poder pleno no podrías permitirlo ({why}). Con él puedes, pero di "
                                 f"por qué con --motivo \"…\": queda marcado en el rastro.")
        chosen = ALLOW
        if word in ALWAYS_WORDS:
            if by == "maestro" and not full:
                raise ValueError(f"{decision.id}: «Permitir siempre» deja una regla para siempre: es de la persona.")
            if ALWAYS not in (decision.options or []):
                raise ValueError(f"{decision.id}: esta petición no tiene una regla que dejar para siempre; contesta permitir.")
            chosen = ALWAYS
    elif word in DENY_WORDS:
        chosen = DENY
    else:
        raise ValueError("La respuesta es «permitir», «siempre» o «rechazar».")
    if full:
        from . import pleno as P

        rule = lasting_rule(decision) if chosen == ALWAYS else ""
        P.record(state_dir, pleno, "permiso", f"{decision.id} {chosen}: {decision.question.splitlines()[0][:200]}",
                 motivo=reason, refused=why, lasting=f"regla «Permitir siempre» {rule or '(la de la petición)'}" if chosen == ALWAYS else "",
                 decision=decision.id, ticket=str((decision.request or {}).get("ticket") or ""))
        by = P.BY
    decision.answer = chosen
    decision.answered_by = by
    decision.answer_note = reason.strip()[:500]
    decision.state = "answered"
    decision.updated = time.time()
    store.save(decision)
    whom = "el Maestro" if by == "maestro" else ("el Maestro con el poder pleno" if full else by)
    return f"{decision.id}: {chosen.lower()} ({whom})."
