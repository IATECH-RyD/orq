"""``orq rsi``: orq learns from its own use and proposes how the project should work.

*Recursive self-improvement*, at the project's level: what orq records while a project is worked (tickets'
cards, permissions asked and answered, briefs and notes, the lessons in the authors' reports, the reviews)
is read without any model, and each thing worth changing becomes a proposal with its numbers. Nothing changes
by itself:

- a proposal that only tunes the flow (an author rule, a budget, a lesson for the memory) the Maestro may
  apply (``orq rsi aplicar P-n``), and the person is told;
- one that widens what agents may do (a permission rule) is a decision for the person, with «Aplicar»
  recommended; once answered, the Maestro applies it;
- a proposal set aside is not proposed again.

Every change goes through ``orq perfil`` (backup, record, revert), so it can be undone.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..config import Profile

#: a command allowed once this many times becomes a proposed rule
PERMISSION_REPEATS = 3
#: a sentence in this many briefs or notes becomes a proposed author rule
RULE_REPEATS = 3
MAX_LESSONS = 6


@dataclass
class Proposal:
    id: str
    kind: str                       # permiso | regla | presupuesto | leccion
    title: str
    why: str
    change: dict = field(default_factory=dict)      # for orq perfil: op, key, value
    memory: str = ""                                # for a lesson: the fact to keep
    person: bool = False                            # widens what agents may do: the person decides
    state: str = "abierta"                          # abierta | aplicada | descartada | decidida
    decision: str = ""
    ts: float = field(default_factory=time.time)

    def fingerprint(self) -> str:
        return self.kind + ":" + json.dumps(self.change or self.memory, sort_keys=True, ensure_ascii=False)


def _file(profile: Profile) -> Path:
    return profile.state_dir / "rsi.jsonl"


def known(profile: Profile) -> list[Proposal]:
    try:
        lines = _file(profile).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    latest: dict[str, Proposal] = {}
    for line in lines:
        try:
            data = json.loads(line)
            latest[data["id"]] = Proposal(**data)
        except (ValueError, KeyError, TypeError):
            continue
    return list(latest.values())


def _save(profile: Profile, proposal: Proposal) -> None:
    path = _file(profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(asdict(proposal), ensure_ascii=False, default=str) + "\n")


def _pid(fingerprint: str) -> str:
    return "P-" + hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()[:6]


# -- 1. permissions allowed one by one -----------------------------------------------------------------------

_QUESTION = re.compile(r"^(?P<who>.*?) \((?P<model>.*?)\) pide usar (?P<tool>\w+): (?P<what>.*)$")


def _requests(profile: Profile) -> list[tuple[str, str, Path, str]]:
    """(tool, command, the agent's folder, answer) for every shell permission request of the project."""
    out = []
    folder = profile.state_dir / "decisions"
    for path in sorted(folder.glob("D-*.json")) if folder.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("kind") != "permiso":
            continue
        request = data.get("request") or {}
        tool = request.get("tool")
        command = (request.get("input") or {}).get("command")
        cwd = request.get("cwd")
        if command and not request.get("ticket"):
            continue                        # the Maestro's own: rules for authors are learnt from authors
        if not command:
            found = _QUESTION.match((data.get("question") or "").splitlines()[0] if data.get("question") else "")
            if not found:
                continue
            tool, command = found["tool"], found["what"]
            ticket = re.search(r"de (T-\d+)", found["who"])
            if not ticket:
                continue                    # the Maestro's own
            cwd = str(profile.state_dir / "worktrees" / ticket[1])
        if tool in ("Bash", "PowerShell") and not command.endswith("…"):
            out.append((tool, command, Path(cwd or profile.root), str(data.get("answer") or "")))
    return out


def permission_proposals(profile: Profile) -> list[Proposal]:
    from . import permissions as P
    from .scheduler import AUTHOR_GIT_TOOLS

    rules = list(AUTHOR_GIT_TOOLS) + list(profile.author_allowed_tools) + P.Permissions(profile.state_dir, None).rules()
    counts: Counter = Counter()
    examples: dict[str, str] = {}
    for tool, command, cwd, answer in _requests(profile):
        if not answer.startswith("Permitir"):
            continue
        plain = P.plain_commands(command, cwd, [cwd, profile.state_dir / "worktrees"]) or [command]
        for one in plain:
            if any(P.matches(rule, tool, {"command": one}, split=True) for rule in rules):
                continue
            rule = P.rule_for(tool, {"command": one})
            if rule:
                counts[rule] += 1
                examples.setdefault(rule, one)
    out = []
    for rule, n in counts.most_common():
        if n < PERMISSION_REPEATS:
            break
        change = {"op": "add", "key": "agents.author_allowed_tools", "value": rule}
        why = (f"se pidió y se permitió una a una {n} veces (p. ej. «{examples[rule][:90]}»); con la regla, los autores "
               f"no esperan a nadie para eso")
        out.append(Proposal(_pid("permiso:" + rule), "permiso", f"Permitir siempre {rule} a los autores", why, change,
                            person=True))
    return out


# -- 2. a budget per ticket --------------------------------------------------------------------------------

def budget_proposals(profile: Profile, cards: list[dict]) -> list[Proposal]:
    if profile.limits.ticket_budget_usd:
        return []
    done = sorted(c["cost_usd"] for c in cards if c.get("state") == "DONE" and (c.get("cost_usd") or 0) > 0)
    if len(done) < 5:
        return []
    p75 = done[int(len(done) * 0.75) - 1]
    budget = max(round(p75 * 2), 1)
    change = {"op": "set", "key": "limits.ticket_budget_usd", "value": budget}
    why = (f"de {len(done)} tickets aprobados, tres de cada cuatro costaron {p75:.2f} $ o menos; con el doble de "
           f"eso, uno que se dispara se para a preguntar en vez de seguir gastando")
    return [Proposal(_pid(f"presupuesto:{budget}"), "presupuesto", f"Presupuesto por ticket de {budget} $", why, change)]


# -- 3. rules repeated in every brief --------------------------------------------------------------------

def _sentences(text: str) -> list[str]:
    out = []
    for line in (text or "").splitlines():
        if line.strip().startswith("#") or line.strip().endswith(":"):
            continue                        # a heading of the brief's template, not a rule
        line = line.strip().lstrip("-*•0123456789. ").strip()
        for piece in re.split(r"(?<=[.;])\s+", line):
            piece = piece.strip()
            if 25 <= len(piece) <= 220:
                out.append(piece)
    return out


def _norm(text: str) -> str:
    return re.sub(r"[^\w ]+", "", text.lower()).strip()


def rule_proposals(profile: Profile) -> list[Proposal]:
    from .mailbox import Mailbox

    try:
        tickets = Mailbox(profile.state_dir / "mailbox").list()
    except Exception:
        return []
    seen: dict[str, set[str]] = defaultdict(set)
    original: dict[str, str] = {}
    for ticket in tickets:
        for sentence in set(_sentences(ticket.brief)):
            key = _norm(sentence)
            seen[key].add(ticket.id)
            original.setdefault(key, sentence)
    have = {_norm(r) for r in profile.author_rules}
    out = []
    for key, ids in sorted(seen.items(), key=lambda kv: -len(kv[1])):
        if len(ids) < RULE_REPEATS or key in have or any(key in h or h in key for h in have if h):
            continue
        text = original[key]
        change = {"op": "add", "key": "project.author_rules", "value": text}
        why = (f"se repite en {len(ids)} encargos ({', '.join(sorted(ids)[:5])}{'…' if len(ids) > 5 else ''}); en "
               f"author_rules llega a todos los autores sin escribirla cada vez")
        out.append(Proposal(_pid("regla:" + key), "regla", f"Regla de autor: «{text[:80]}»", why, change))
        if len(out) >= 5:
            break
    return out


# -- 5. lessons from the authors' reports --------------------------------------------------------------------

_LESSONS = re.compile(r"^#{2,3}\s*Lecciones[^\n]*\n(?P<body>.*?)(?=^#{1,3}\s|\Z)", re.IGNORECASE | re.MULTILINE | re.DOTALL)


def lesson_proposals(profile: Profile) -> list[Proposal]:
    from . import memory

    folder = profile.state_dir / "deliveries"
    kept = " ".join(_norm(e) for e in memory.entries(profile))
    out = []
    for path in sorted(folder.glob("*-autor-r*.md"), key=lambda p: p.stat().st_mtime, reverse=True) if folder.is_dir() else []:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for block in _LESSONS.finditer(text):
            for line in block["body"].splitlines():
                if not re.match(r"^\s*(?:[-*•]|\d+\.)\s", line):
                    continue                # only the section's bullets: what follows it is something else
                lesson = line.strip().lstrip("-*•0123456789. ").strip()
                if len(lesson) < 30 or _norm(lesson)[:60] in kept:
                    continue
                ticket = path.name.split("-autor")[0]
                out.append(Proposal(_pid("leccion:" + _norm(lesson)), "leccion", f"A la memoria: «{lesson[:80]}»",
                                    f"lección del informe del autor de {ticket}", memory=f"Lección de {ticket}: {lesson}"))
                if len(out) >= MAX_LESSONS:
                    return out
    return out


# -- 6. how the reviewers do -------------------------------------------------------------------------------

def reviewer_notes(profile: Profile) -> list[str]:
    from .mailbox import Mailbox

    stats: dict[str, Counter] = defaultdict(Counter)
    try:
        tickets = Mailbox(profile.state_dir / "mailbox").list()
    except Exception:
        return []
    for ticket in tickets:
        if ticket.same_lab_audit:           # not independent: no measure of a reviewer
            continue
        for v in ticket.verdicts:
            if v.get("mode") == "asset":
                continue
            s = stats[str(v.get("reviewer"))]
            s["revisiones"] += 1
            s["hallazgos"] += int(v.get("findings") or 0)
            s["verificados"] += int(v.get("verified") or 0)
    out = []
    for reviewer, s in sorted(stats.items(), key=lambda kv: -kv[1]["revisiones"]):
        if s["revisiones"] < 3:
            continue
        share = s["verificados"] / s["hallazgos"] if s["hallazgos"] else 1.0
        out.append(f"{reviewer}: {s['revisiones']} revisiones, {s['hallazgos']} hallazgos, {share:.0%} con cita verificada")
    return out


# -- the whole pass ------------------------------------------------------------------------------------------

def analyse(profile: Profile) -> tuple[list[Proposal], list[str]]:
    """New proposals (never one already set aside or applied) and what is worth knowing."""
    from . import presupuesto
    from .retro import cards as read_cards

    cards = read_cards(profile.state_dir)
    found = (permission_proposals(profile) + rule_proposals(profile) + budget_proposals(profile, cards)
             # a default that keeps falling short for one kind and difficulty (core/presupuesto.py)
             + presupuesto.proposals(profile)
             + lesson_proposals(profile))
    old = {p.id: p for p in known(profile)}
    fresh = [p for p in found if p.id not in old]
    notes = reviewer_notes(profile)
    if cards:
        waited = sum(c.get("permission_wait_min") or 0 for c in cards)
        notes.insert(0, f"{len(cards)} tickets cerrados con ficha; {waited:.0f} min esperando permisos en total")
    return fresh, notes


def propose(profile: Profile, proposals: list[Proposal]) -> list[Proposal]:
    """Record new proposals; those for the person become decisions with «Aplicar» recommended."""
    from .mailbox import DecisionStore
    from .models import Decision

    store = DecisionStore(profile.state_dir / "decisions")
    for p in proposals:
        if p.person:
            decision = Decision(id=store.next_id("D"), kind="rsi", asked_by="orq rsi",
                                question=f"orq propone: {p.title}.\nPor qué: {p.why}.",
                                options=["Aplicar", "Descartar"], recommended="Aplicar",
                                request={"rsi": p.id})
            store.save(decision)
            p.decision = decision.id
        _save(profile, p)
    return proposals


def _person_answered(profile: Profile, proposal: Proposal) -> bool:
    """Whether the person already answered this proposal's decision (an answer of the Maestro's is not theirs)."""
    from .mailbox import DecisionStore

    try:
        decision = DecisionStore(profile.state_dir / "decisions").get(proposal.decision)
    except Exception:
        return False
    return (decision.state != "asked" and bool(decision.answer)
            and not str(decision.answered_by or "").startswith("maestro"))


def apply(profile: Profile, pid: str, by: str, pleno=None) -> str:
    """``pleno``: the Maestro's full power (core/pleno.py). Then it applies a proposal that is the person's as the
    person would, on the trail first (raises ``pleno.TrailError`` when it cannot be written) and listed as still in
    force after the power ends."""
    from . import memory, perfil

    proposal = next((p for p in known(profile) if p.id.upper() == pid.upper()), None)
    if proposal is None:
        raise perfil.PerfilError(f"no hay ninguna propuesta {pid} (orq rsi las lista)")
    if proposal.state != "abierta":
        raise perfil.PerfilError(f"{proposal.id} ya está {proposal.state}")
    if proposal.person and pleno is not None and by == "maestro" and not _person_answered(profile, proposal):
        # what the person already answered is theirs and is respected below; this is only for what still waits
        from . import pleno as P
        from .mailbox import DecisionStore

        c = proposal.change or {}
        what = (f"memoria: {proposal.memory[:120]}" if proposal.memory
                else f"perfil: {c.get('key')} ({c.get('op')} {perfil.value_text(c.get('value'))})")
        # a memory stays in force after the power ends just as a key of the profile does
        P.record(profile.state_dir, pleno, "rsi", f"aplica {proposal.id}: {what}"[:300], motivo=proposal.why,
                 decision=proposal.decision or "", lasting=what[:300])
        by = P.BY
        store = DecisionStore(profile.state_dir / "decisions")
        try:
            decision = store.get(proposal.decision)
            if decision.state == "asked":
                decision.answer, decision.answered_by, decision.state = "Aplicar", P.BY, "applied"
                decision.answer_note = "aplicada con el poder pleno"
                store.save(decision)
        except Exception:
            pass                        # the proposal is applied all the same; the trail says so
    elif proposal.person:
        from .mailbox import DecisionStore

        decision = DecisionStore(profile.state_dir / "decisions").get(proposal.decision)
        if not decision.answer or str(decision.answered_by or "").startswith("maestro"):
            raise perfil.PerfilError(f"{proposal.id} es de la persona ({proposal.decision}); espera su respuesta")
        if not decision.answer.lower().startswith("aplicar"):
            proposal.state = "descartada"
            _save(profile, proposal)
            return f"{proposal.id}: la persona contestó «{decision.answer}»; queda descartada"
        by = "humano"
    if proposal.memory:
        memory.add(profile, proposal.memory)
        done = f"guardado en la memoria del proyecto: {proposal.memory[:100]}"
    else:
        c = proposal.change
        record = perfil.change(profile, perfil.Change(c["op"], c["key"], c.get("value"), why=f"orq rsi {proposal.id}: {proposal.why}"), by)
        done = perfil.describe(record)
    proposal.state = "aplicada"
    _save(profile, proposal)
    return f"{proposal.id} aplicada: {done}"


def discard(profile: Profile, pid: str) -> str:
    proposal = next((p for p in known(profile) if p.id.upper() == pid.upper()), None)
    if proposal is None:
        return f"no hay ninguna propuesta {pid}"
    proposal.state = "descartada"
    _save(profile, proposal)
    return f"{proposal.id} descartada: no se volverá a proponer"


def render(open_ones: list[Proposal], notes: list[str]) -> str:
    lines = []
    if not open_ones:
        lines.append("Nada que proponer ahora.")
    for p in open_ones:
        who = f"la persona decide ({p.decision})" if p.person else "puede aplicarla el Maestro"
        lines.append(f"{p.id}  {p.title}\n      por qué: {p.why}\n      {who}: orq rsi aplicar {p.id} · orq rsi descartar {p.id}")
    if notes:
        lines += ["", "Para saber:"] + [f"  {n}" for n in notes]
    return "\n".join(lines) + "\n"
