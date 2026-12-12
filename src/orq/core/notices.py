"""What a notice on the phone says: written for a person who is somewhere else, not for a terminal.

Notices used to carry the note orq writes in a ticket's history, which is meant for whoever is
at the keyboard: paths (``rama orq/t-012 en C:\\Users\\...``), commands (``orq ticket integrate T-012``),
labels of engines (``auditor (agy:gemini-4-neon@medium)``), raw verdicts (``veredicto APPROVE: 1 hallazgos,
1 con cita verificada``) and Markdown. The person asked for them to be polished. The rules here:

- the title says what happened and to what, with the ticket's own title, not its code;
- the text is one line with the reason; the code goes last, as a reference;
- never a path, a command for the terminal, an engine's label or Markdown;
- every notice says how urgent it is (``level``) and what it replaces (``group``): a ticket has one
  notice at a time, which changes, instead of a pile.

Used by the bridge to the phone (``rc/bridge.py``) and by ``[notify]`` (``core/notify.py``), so both read
the same.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import Decision, Ticket
from .permissions import ALLOW, DENY
from .review import NOT_INDEPENDENT

URGENT = "urgente"      # someone is stopped, or something broke: it sounds
NORMAL = "normal"       # it can wait: it arrives quietly

TITLE_MAX = 70
TEXT_MAX = 160


@dataclass
class Notice:
    event: str
    title: str
    text: str
    level: str = NORMAL
    #: what this notice replaces on the phone: the ticket, the question, the Maestro's reply...
    group: str = ""
    ticket: str = ""
    #: a decision the phone may answer from the notice itself: its id, the answers offered as buttons
    #: (a permission) or as suggestions (a question), and whether a text of one's own is welcome
    decision: str = ""
    answers: tuple[str, ...] = ()
    free: bool = False
    #: an artefact the notice opens (core/artefactos.py): its id and its main file, as the index names it
    artifact: str = ""
    artifact_name: str = ""


def cut(text: str, limit: int) -> str:
    """At most ``limit`` characters, ending on a word, with an ellipsis and nothing else."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    short = text[: limit - 1]
    space = short.rfind(" ")
    if space > limit * 0.6:
        short = short[:space]
    return short.rstrip(" ,;:.") + "…"


_PATH = re.compile(r"""(?:[A-Za-z]:[\\/]|\\\\|/(?:home|Users|tmp|var|mnt)/)[^\s"'`«»,;)]*""")
_MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_LABEL = re.compile(r"\b(?:claude|agy|codex|ollama):([A-Za-z0-9._:-]+?)(?:@[a-z]+)?(?=[\s),.;]|$)")


def plain(text: str) -> str:
    """Markdown and line breaks out: what is left reads as a sentence."""
    text = _MARKDOWN_LINK.sub(r"\1", str(text or ""))
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"^\s{0,3}(?:#{1,6}|[-*+]|\d+[.)])\s+", "", text, flags=re.M)
    text = re.sub(r"(\*\*|__|\*|_|`)", "", text)
    return " ".join(text.split())


def model_name(model: str) -> str:
    """``agy:gemini-4-neon@medium`` -> ``gemini-4-neon``; ``sonnet`` stays."""
    name = str(model or "").strip()
    name = name.split(":", 1)[1] if re.match(r"^(claude|agy|codex|ollama):", name) else name
    return name.split("@", 1)[0]


#: what a ticket that repeated only its gates says of the notes its author has not read (core/scheduler.py)
_UNREAD = re.compile(r"Quedan? \d+ notas? para el autor sin leer")


def reason(note: str) -> str:
    """A history note as a person reads it: no paths, no commands, no engine labels."""
    text = str(note or "")
    text = re.sub(r"Para integrarlo:.*$", "", text, flags=re.S)
    text = re.sub(r"(?:listo para que lo revises|informe en|rama \S+ en)[^.]*", "", text) if _PATH.search(text) else text
    text = _PATH.sub("", text)
    text = _LABEL.sub(lambda m: m.group(1), text)
    text = re.sub(r"\borq (?:ticket|run|decision|worktree)\b[^.;]*", "", text)
    rounds = re.match(r"tras (\d+) rondas? de corrección sigue fallando: (.*)", text.strip(), flags=re.S)
    if rounds:
        what = "El revisor sigue pidiendo cambios" if "pide cambios" in rounds[2] else cut(rounds[2], 90).rstrip(".")
        return f"{what} tras {rounds[1]} ronda{'s' if rounds[1] != '1' else ''}. Decide tú."
    text = re.sub(r"^compuerta (\S+):\s*", lambda m: f"Prueba {m.group(1)}: ", text.strip())
    text = re.sub(r"^el autor pide permiso:\s*", "Al autor le falta un permiso: ", text)
    text = re.sub(r"^el autor no pudo corregirlo:\s*", "El autor no pudo corregirlo: ", text)
    text = re.sub(r"\(\s*\)", "", text)
    text = " ".join(text.split()).strip(" :;,-")
    if text and text[0].islower():
        text = text[0].upper() + text[1:]
    if text and text[-1] not in ".!?…":
        text += "."
    return text


def _verdict_line(ticket: Ticket) -> str:
    last = ticket.verdicts[-1] if ticket.verdicts else None
    if not last:
        return ""
    who = model_name(str(last.get("reviewer") or "")) or "el revisor"
    # a same-lab audit says so wherever its verdict is told: it is no independent review
    mark = f" en una auditoría {NOT_INDEPENDENT}" if ticket.same_lab_audit else ""
    verified = int(last.get("verified") or 0)
    if last.get("verdict") == "APPROVE":
        left = "" if not verified else (", queda 1 hallazgo menor" if verified == 1 else f", quedan {verified} hallazgos menores")
        return f"Aprobado por {who}{mark}{left}."
    if last.get("verdict") == "REQUEST_CHANGES":
        return f"{who} pide cambios{mark}."
    return ""


def _with_code(text: str, code: str) -> str:
    text = cut(text, TEXT_MAX)
    return f"{text} · {code}" if text else code


def for_ticket(ticket: Ticket, note: str = "") -> Notice | None:
    """The notice of a ticket that has just changed to a state the person cares about."""
    name = cut(ticket.title, TITLE_MAX - 22)
    state = ticket.state
    if state == "AWAITING_HUMAN":
        verdict = _verdict_line(ticket)
        approved = verdict.startswith("Aprobado")
        integrated = "integrado en" in (note or "")
        if integrated or "no se integró" in (note or ""):
            return Notice("awaiting", f"{'Integrado' if integrated else 'No se integró'}: {name}",
                          _with_code(reason(note), ticket.id), NORMAL if integrated else URGENT, ticket.id, ticket.id)
        title = f"Listo para integrar: {name}" if approved and ticket.kind in ("implement", "spike") else f"Te espera: {name}"
        text = verdict or reason(note)
        unread = _UNREAD.search(note or "")
        if unread and unread[0] not in text:
            text = f"{text} {unread[0]}." if text else f"{unread[0]}."      # after a repetition of its gates
        return Notice("awaiting", title, _with_code(text, ticket.id), NORMAL, ticket.id, ticket.id)
    if state == "ESCALATED":
        permission = "pide permiso" in (note or "")
        title = f"Falta un permiso: {name}" if permission else f"Atascado: {name}"
        return Notice("escalated", title, _with_code(reason(note) or "Necesita que decidas.", ticket.id), URGENT, ticket.id, ticket.id)
    if state == "FAILED":
        return Notice("failed", f"Falló: {name}", _with_code(reason(note) or "No terminó.", ticket.id), URGENT, ticket.id, ticket.id)
    if state == "DONE":
        text = "El informe está listo." if ticket.kind == "research" else (reason(note) if "integrado" in (note or "") else "")
        return Notice("done", f"Terminado: {name}", _with_code(text, ticket.id), NORMAL, ticket.id, ticket.id)
    return None


_ASKS = re.compile(r"^(?P<who>.+?) \((?P<label>[^)]*)\) pide usar (?P<tool>\w+): (?P<what>.*?)(?:\nPara qué: (?P<why>.*?))?(?:\n«.*)?$", re.S)
_VERB = {"Bash": "Ejecutar", "PowerShell": "Ejecutar", "Write": "Escribir", "Edit": "Editar", "Read": "Leer",
         "WebFetch": "Abrir", "WebSearch": "Buscar en la web"}


_SEP = re.compile(r"[\\/]+")


def _last_part(path: str) -> str:
    parts = [p for p in _SEP.split(path) if p]
    return parts[-1] if parts else path


def short_action(tool: str, what: str) -> str:
    """What is asked, in two or three words: ``Ejecutar npm pack``, ``Editar notas.txt``, ``Abrir github.com``.
    The whole request (the command, its paths, what for) stays in Te esperan."""
    from .permissions import _ABS, OUTSIDE, SHELLS, _shell_head

    verb = _VERB.get(tool, f"Usar {tool}")
    what = str(what or "").strip()
    if tool in SHELLS:
        head = _shell_head(_ABS.sub(lambda m: _last_part(m.group(0)), what))
        return f"{verb} {cut(head, 30)}".strip()
    if tool in ("Write", "Edit", "Read", "NotebookEdit"):
        return f"{verb} {cut(_last_part(what.replace(OUTSIDE, '')), 40)}".strip()
    if tool == "WebFetch":
        host = re.match(r"^\w+://([^/?#]+)", what)
        return f"{verb} {host[1] if host else cut(what, 30)}".strip()
    return verb


def for_decision(decision: Decision, wait_minutes: int = 30) -> Notice:
    """A question of the Maestro's, or a permission an agent waits for (``kind == "permiso"``).

    A permission says who asks and, in a few words, for what: the whole command with its paths is too long
    to read on a notice, and «el Maestro pide un permiso» is enough."""
    ticket = decision.tickets[0] if decision.tickets else ""
    if decision.kind == "permiso":
        found = _ASKS.match(decision.question.strip())
        if found:
            asker = found["who"].strip()
            model = model_name(found["label"]).capitalize() or "Un agente"
            role = asker.split(" de ", 1)[0].strip() if " de " in asker else ""
            if "maestro" in asker.lower():
                who = "El Maestro pide un permiso"
            else:
                who = f"{model} ({role}) pide un permiso" if role else f"{model} pide un permiso"
            text = short_action(found["tool"], found["what"])
        else:
            who, text = "Un agente pide un permiso", ""
        # «Permitir siempre» stays in the app, where the rule it would write can be read first
        buttons = tuple(o for o in (ALLOW, DENY) if o in decision.options)
        return Notice("decision", cut(who, TITLE_MAX), _with_code(text, ticket) if ticket else text, URGENT, decision.id, ticket,
                      decision=decision.id, answers=buttons)
    going = decision.interim or decision.recommended
    text = cut(plain(decision.question), TEXT_MAX - (len(str(going)) + 14 if going else 0))
    if going:
        text += f" Sigue con «{cut(str(going), 40)}»."
    return Notice("decision", "El Maestro pregunta", text, NORMAL, decision.id, ticket,
                  decision=decision.id, answers=tuple(cut(o, 60) for o in decision.options[:5] if o == cut(o, 60)), free=True)


def for_reply(text: str) -> Notice:
    """The Maestro answered while nobody was looking: its first words, as plain text."""
    return Notice("reply", "Maestro", cut(plain(text), TEXT_MAX), NORMAL, "reply")


def for_artifact(artefact) -> Notice:
    """Something was left for the person to read: its name, and what is expected of the person if it says so."""
    whom = "El Maestro te deja" if artefact.by == "maestro" else "Publicado"
    text = cut(plain(artefact.note), TEXT_MAX) if artefact.note else "Ábrelo en Artefactos."
    return Notice("artifact", cut(f"{whom}: {artefact.label}", TITLE_MAX), text, NORMAL, artefact.id,
                  artifact=artefact.id, artifact_name=artefact.main)


def for_pleno(kind: str, device_name: str, until_text: str, objective: str) -> Notice:
    """A phone switched full power on or extended it (core/pleno.py): every phone hears it, and it sounds."""
    done = "encendido" if kind == "encendido" else "alargado"
    text = f"Desde «{device_name}», hasta el {until_text}." + (f" Objetivo: {objective}" if objective else "")
    return Notice("pleno", cut(f"Poder pleno {done}", TITLE_MAX), cut(plain(text), TEXT_MAX), URGENT, "pleno")


def for_quota(moment: str, title: str, text: str, pool: str = "") -> Notice:
    """Quota ran out, or work went on by itself (``core/resume.py`` writes these already for people)."""
    return Notice(moment, cut(title, TITLE_MAX), cut(plain(text), TEXT_MAX + 40), NORMAL, f"cuota-{pool}" if pool else "cuota")
