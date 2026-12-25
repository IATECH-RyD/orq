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

import glob
import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from itertools import chain
from pathlib import Path

from ..config import Profile
from . import models as M

#: a command allowed once this many times becomes a proposed rule
PERMISSION_REPEATS = 3
#: a sentence in this many briefs or notes becomes a proposed author rule
RULE_REPEATS = 3
#: lessons one look proposes at most: in all, and from the reports of one ticket
MAX_LESSONS = 6
LESSONS_PER_REPORT = 3
#: the first time lessons are looked for, only the tickets closed in this many days count
FIRST_LESSON_DAYS = 14
#: a gate or a test that passed only on the retry this many times becomes a proposal to look at it
UNSTABLE_REPEATS = 2
MAX_UNSTABLE = 6
#: this many heavy turns of the Maestro (``conversations.Stretch.heavy_threshold``) propose compacting it
HEAVY_TURNS = 20
#: a Maestro below that size is proposed ``compact_reread_tokens`` after this many turns with no compaction, at what
#: it reads in as many: each compaction loses detail, so not more often than that
REREAD_TURNS = 60
#: only when a compacted session would read at least this much less per call: what it read on starting, plus the
#: summary and what it has to read again (a guess, on the high side)
REREAD_SAVING = 0.25
AFTER_COMPACT_EXTRA = 20_000
REREAD_KEY = "maestro.compact_reread_tokens"
#: Claude's tariff relative to a token read without cache: read from cache, written to it, answered. Writing is that of
#: the one-hour cache, the one Claude Code used in both calls measured (sondas/2026-11-19: their bills come out exact
#: with these three); in the five-minute one it would be 1.25. And what the summary of a compaction takes to write
CACHE_READ, CACHE_WRITE, ANSWERED = 0.1, 2.0, 5.0
SUMMARY_TOKENS = 5_000


@dataclass
class Proposal:
    id: str
    kind: str                       # permiso | regla | presupuesto | compactar | leccion | inestable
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
    from .mailbox import Mailbox
    from .worktrees import base_dir

    out = []
    worked = {t.id: t.worktree for t in Mailbox(profile.state_dir / "mailbox").list() if t.worktree}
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
            cwd = worked.get(ticket[1]) or str(base_dir(profile) / ticket[1])
        if tool in ("Bash", "PowerShell") and not command.endswith("…"):
            out.append((tool, command, Path(cwd or profile.root), str(data.get("answer") or "")))
    return out


def permission_proposals(profile: Profile) -> list[Proposal]:
    from . import permissions as P
    from .scheduler import AUTHOR_GIT_TOOLS
    from .worktrees import bases

    rules = list(AUTHOR_GIT_TOOLS) + list(profile.author_allowed_tools) + P.Permissions(profile.state_dir, None).rules()
    counts: Counter = Counter()
    examples: dict[str, str] = {}
    for tool, command, cwd, answer in _requests(profile):
        if not answer.startswith("Permitir"):
            continue
        plain = P.plain_commands(command, cwd, [cwd, *bases(profile)], tool) or [command]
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

def _factors(profile: Profile, cards: list[dict]) -> list[float]:
    """The budget factor of each card's ticket (core/presupuesto.py): by the declared difficulty or, while the ticket
    is still in the mailbox, orq's prior."""
    from . import presupuesto
    from .mailbox import Mailbox

    try:
        tickets = {t.id: t for t in Mailbox(profile.state_dir / "mailbox").list()}
    except Exception:
        tickets = {}
    out = []
    for card in cards:
        ticket = tickets.get(card.get("ticket"))
        band = presupuesto.band_of(ticket)[0] if ticket else card.get("declared_difficulty")
        out.append(presupuesto.factor_of(profile.limits, band if band in presupuesto.BANDS else None))
    return out


def budget_proposals(profile: Profile, cards: list[dict]) -> list[Proposal]:
    if profile.limits.ticket_budget_usd:
        return []
    approved = [c for c in cards if c.get("state") == "DONE" and (c.get("cost_usd") or 0) > 0]
    if len(approved) < 5:
        return []
    # the base is what a ticket of difficulty S may spend: each cost is taken down to it before comparing
    done = sorted(c["cost_usd"] / factor for c, factor in zip(approved, _factors(profile, approved)))
    p75 = done[int(len(done) * 0.75) - 1]
    budget = max(round(p75 * 2), 1)
    change = {"op": "set", "key": "limits.ticket_budget_usd", "value": budget}
    why = (f"de {len(done)} tickets aprobados, con cada coste dividido por el factor de su dificultad, tres de cada "
           f"cuatro costaron {p75:.2f} $ o menos; con el doble de eso como base, uno que se dispara se para a preguntar "
           f"en vez de seguir gastando")
    return [Proposal(_pid(f"presupuesto:{budget}"), "presupuesto", f"Presupuesto por ticket de {budget} $", why, change)]


# -- 3. a Maestro that reads too much on every call ----------------------------------------------------------

def compact_proposals(profile: Profile) -> list[Proposal]:
    """Compacting the Maestro by the size of its calls when that is large, else by what it has reread."""
    return _compact_by_size(profile) or _compact_by_reread(profile)


def _compact_by_reread(profile: Profile) -> list[Proposal]:
    """``[maestro] compact_reread_tokens``, when the current session has gone ``REREAD_TURNS`` turns uncompacted and
    compacting it would have saved more than it costs. Without what it read on starting (codex, a session measured by
    an earlier version) the saving is not known, and nothing is proposed."""
    from .conversations import ConversationStore, _count, _usd

    if profile.maestro_compact_reread_tokens or "maestro_compact_tokens" not in profile.model_fields_set:
        return []               # orq's default by size is on, and naming another key would turn it off
    if any(p.kind == "compactar" and (p.state == "abierta" or p.change.get("key") == REREAD_KEY) for p in known(profile)):
        return []               # asked once, and not while the one by size waits for an answer
    folder = profile.state_dir / "conversations"
    conversation = ConversationStore(folder).current() if folder.is_dir() else None
    stretch = conversation.current if conversation is not None else None
    if stretch is None or not stretch.first_reads or not conversation.context_tokens:
        return []
    turns, reread, now = stretch.turns_since_compact(), stretch.reread(), conversation.context_tokens
    after = min(stretch.first_reads) + AFTER_COMPACT_EXTRA
    share = 1 - after / now
    if turns < REREAD_TURNS or share < REREAD_SAVING:
        return []
    # both sessions grow alike from here on, so the distance between them is what each call saves
    saved = int(reread * share)
    net = saved * CACHE_READ - (now * CACHE_READ + SUMMARY_TOKENS * ANSWERED + after * CACHE_WRITE)
    if net <= 0:
        return []
    per_turn = reread / turns
    value = max(round(per_turn * REREAD_TURNS / 1_000_000), 1) * 1_000_000
    # what a token costs this Maestro, from its own bill: only Claude Code gives one
    fresh = stretch.read_tokens - stretch.cache_tokens
    written = sum(s.output_tokens for s in stretch.spent.values())
    weighed = fresh * CACHE_WRITE + stretch.cache_tokens * CACHE_READ + written * ANSWERED
    money = net * stretch.cost_usd / weighed if weighed else 0.0
    cost = (f", unos {_usd(money)} descontado lo que cuesta compactar" if money >= 0.005
            else " (su motor no da el coste en dinero)" if not stretch.cost_usd else "")
    change = {"op": "set", "key": REREAD_KEY, "value": value}
    why = (f"en {conversation.id}, el Maestro lleva {turns} turnos desde la última compactación (o desde que empezó su "
           f"sesión) y ha releído {_count(reread)} tokens, {_count(round(per_turn))} por turno; su última llamada leyó "
           f"{_count(now)} y al empezar leía {_count(min(stretch.first_reads))}. Compactado, en otros tantos turnos "
           f"releería unos {_count(saved)} menos{cost} (estimación). El valor es lo que lee en unos {REREAD_TURNS} "
           f"turnos: al compactar pierde detalle, y más a menudo no compensa. Se hace con el Maestro libre, aunque haya "
           f"tickets en marcha")
    return [Proposal(_pid("compactar:releido"), "compactar",
                     f"Compactar al Maestro cada {_count(value)} tokens releídos", why, change)]


def _compact_by_size(profile: Profile) -> list[Proposal]:
    """``[maestro] compact_tokens``, when the current conversation has enough heavy turns and nothing compacts it."""
    from .conversations import HEAVY_FLOOR, ConversationStore

    if profile.maestro_compact_at or profile.maestro_compact_tokens or profile.maestro_compact_reread_tokens:
        return []
    if any(p.kind == "compactar" and (p.state == "abierta" or p.change.get("key") != REREAD_KEY) for p in known(profile)):
        return []               # proposed once: the number changes with the conversation, the question does not
    folder = profile.state_dir / "conversations"
    conversation = ConversationStore(folder).current() if folder.is_dir() else None
    if conversation is None:
        return []
    stretches = conversation.stretches
    measured = [s for s in stretches if s.heavy_at]     # not those counted with the fixed threshold of before
    heavy = sum(s.heavy_turns for s in measured)
    if heavy < HEAVY_TURNS:
        return []
    threshold = measured[-1].heavy_threshold()
    turns, notices = sum(s.turns for s in stretches), sum(s.notice_turns for s in stretches)
    peak, read = max(s.peak_tokens for s in stretches), sum(s.read_tokens for s in stretches)
    cost = sum(s.cost_usd for s in stretches)
    spent = f" y {cost:.2f} $" if cost >= 0.005 else ""
    change = {"op": "set", "key": "maestro.compact_tokens", "value": threshold}
    why = (f"en {conversation.id}, {heavy} turnos del Maestro leyeron más de {threshold // 1000}k tokens por llamada, el "
           f"doble de lo que leía al empezar su tramo y no menos de {HEAVY_FLOOR // 1000}k (el "
           f"que más, {peak // 1000}k); lleva {turns} turnos, {notices} por avisos, {read / 1_000_000:.1f}M tokens "
           f"leídos{spent}. Con compact_tokens se compacta en una pausa del Maestro (Claude Code, su propia sesión; los "
           f"demás, en una limpia con un resumen)")
    return [Proposal(_pid(f"compactar:{threshold}"), "compactar",
                     f"Compactar al Maestro al pasar de {threshold} tokens por llamada", why, change)]


# -- 4. rules repeated in every brief --------------------------------------------------------------------

def _sentences(text: str) -> list[str]:
    out = []
    for line in (text or "").splitlines():
        if line.strip().startswith("#") or line.strip().endswith(":"):
            continue                        # a heading of the brief's template, not a rule
        line = line.strip().lstrip("-*•0123456789. ").strip()
        for piece in re.split(r"(?<=\.)\s+", line):      # not at a semicolon: what it joins is one rule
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


def _flat(text: str) -> str:
    """``_norm`` with every run of blanks and line breaks as one space, to find a sentence inside a manual."""
    return " ".join(_norm(" ".join(text.split())).split())


def _manual_text(profile: Profile) -> str:
    """What the project's manuals already say: what the profile gives to read, the root's ``CLAUDE.md`` and
    ``AGENTS.md``, and the files ``[rsi] manuals`` names."""
    spec = profile.context
    names = [*profile.maestro_must_read, *spec.always, *spec.author, *spec.reviewer, *spec.research,
             *chain.from_iterable(spec.roles.values()), *chain.from_iterable(spec.paths.values()),
             "CLAUDE.md", "AGENTS.md", *profile.rsi.manuals]
    texts, seen = [], set()
    for name in names:
        path = profile.root / name                  # a name given in full stays as it is
        if not path.is_file() and any(char in name for char in "*?["):
            found = [Path(p) for p in glob.glob(os.path.join(glob.escape(str(profile.root)), name), recursive=True)]
        else:
            found = [path]
        for path in found:
            if path in seen:
                continue
            seen.add(path)
            try:
                texts.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    return "\n\n".join(texts)


def _closed_tickets(profile: Profile) -> dict[str, float]:
    """When each closed ticket was closed: from its history, or from its card when the mailbox no longer has it."""
    from .mailbox import Mailbox
    from .retro import cards

    closed = {str(c.get("ticket")): float(c.get("closed") or 0) for c in cards(profile.state_dir)}
    try:
        tickets = Mailbox(profile.state_dir / "mailbox").list()
    except Exception:
        tickets = []
    for ticket in tickets:
        if ticket.state not in M.TERMINAL_STATES:
            closed.pop(ticket.id, None)
            continue
        when = ticket.created
        for item in reversed(ticket.history):       # the first line of its last stay in a closed state
            if item.aside:
                continue
            if item.state not in M.TERMINAL_STATES:
                break
            when = item.ts
        closed[ticket.id] = when
    return closed


def _lessons_mark(profile: Profile) -> Path:
    return profile.state_dir / "rsi-lecciones.json"


def lesson_proposals(profile: Profile) -> list[Proposal]:
    """The new lessons of the authors' reports of the tickets closed since the last look (the first time, in the last
    ``FIRST_LESSON_DAYS`` days) that were never proposed and that neither the memory nor the manuals have."""
    return _new_lessons(profile)[0]


def _lesson_key(proposal: Proposal) -> str:
    """The text of a proposed lesson without its «Lección de T-n:», to compare it however it was written."""
    return _flat(re.sub(r"^Lección de [^:]+:", "", proposal.memory))


def _new_lessons(profile: Profile) -> tuple[list[Proposal], int]:
    """What ``lesson_proposals`` gives and how many new lessons were left out: ``LESSONS_PER_REPORT`` per ticket and
    ``MAX_LESSONS`` in all, one of each ticket before a second of any, the ticket closed last first. Moves the mark of
    the last look up to now: a report is looked at once, and what was left out does not come back."""
    from . import memory
    from .mailbox import atomic_write_text

    started = time.time()
    before = [p for p in known(profile) if p.kind == "leccion"]
    try:
        mark = float(json.loads(_lessons_mark(profile).read_text(encoding="utf-8"))["ts"])
    except (OSError, ValueError, KeyError, TypeError):
        mark = started - FIRST_LESSON_DAYS * 86400
    # an earlier version left the mark at the first ticket whose lessons did not fit: the latest lesson it proposed
    # says when it really looked
    mark = max([mark, *(p.ts for p in before)])
    closed = _closed_tickets(profile)
    folder = profile.state_dir / "deliveries"
    reports: dict[str, list[Path]] = defaultdict(list)
    for path in folder.glob("*-autor-r*.md") if folder.is_dir() else []:
        ticket = path.name.split("-autor")[0]
        if closed.get(ticket, 0) > mark:
            reports[ticket].append(path)
    kept = " ".join(_flat(e) for e in memory.entries(profile))
    manuals = _flat(_manual_text(profile)) if reports else ""
    seen = {_lesson_key(p) for p in before}             # open, applied or set aside, whatever ticket it came from
    found: list[tuple[int, float, str, str]] = []       # (place among its ticket's, -closed, ticket, lesson)
    left = 0
    for ticket in sorted(reports, key=lambda t: (-closed[t], t)):
        taken = 0
        for lesson in _lessons_of(reports[ticket]):
            key = _flat(lesson)
            if len(lesson) < 30 or key in seen or key[:60] in kept or key in manuals:
                continue
            seen.add(key)
            if taken < LESSONS_PER_REPORT:
                found.append((taken, -closed[ticket], ticket, lesson))
                taken += 1
            else:
                left += 1
    found.sort()
    left += max(len(found) - MAX_LESSONS, 0)
    out = [Proposal(_pid("leccion:" + _norm(lesson)), "leccion", f"A la memoria: «{lesson[:80]}»",
                    f"lección del informe del autor de {ticket}", memory=f"Lección de {ticket}: {lesson}", ts=started)
           for _, _, ticket, lesson in sorted(found[:MAX_LESSONS], key=lambda f: (-f[1], f[2], f[0]))]
    if out and left:
        out[0].title += f" (y {left} más sin proponer)"  # a title, for the notice to the Maestro to carry it
    path = _lessons_mark(profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({"ts": max([started, *(closed[t] for t in reports)])}))
    return out, left


def _lessons_of(paths: list[Path]):
    """The bullets under «Lecciones» of a ticket's reports, the newest report first."""
    for path in sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for block in _LESSONS.finditer(text):
            for line in block["body"].splitlines():
                if re.match(r"^\s*(?:[-*•]|\d+\.)\s", line):      # only the section's bullets: the rest is something else
                    yield line.strip().lstrip("-*•0123456789. ").strip()


# -- 4. gates and tests that pass only when run again ------------------------------------------------------

def unstable_proposals(profile: Profile, cards: list[dict]) -> list[Proposal]:
    """What passed only on the retry (``retry_cmd``, core/reintento.py) twice or more: each test by name, or the gate
    itself when none of its tests repeats. From the cards of closed tickets and from the tickets still in the mailbox."""
    from .mailbox import Mailbox

    events: dict[tuple, list[str]] = {}         # (ticket, gate, when) -> tests: the same one is in both places
    for card in cards:
        for gate in card.get("gates") or []:
            for event in gate.get("unstable") or []:
                events[(str(card.get("ticket")), str(gate.get("gate")), event.get("at"))] = event.get("tests") or []
    try:
        tickets = Mailbox(profile.state_dir / "mailbox").list()
    except Exception:
        tickets = []
    for ticket in tickets:
        for event in ticket.unstable:
            events[(ticket.id, str(event.get("gate")), event.get("at"))] = event.get("tests") or []
    gates: dict[str, list[str]] = defaultdict(list)             # one ticket id per time
    tests: dict[tuple[str, str], list[str]] = defaultdict(list)
    for (ticket_id, gate, _), names in events.items():
        gates[gate].append(ticket_id)
        for name in names:
            tests[(gate, name)].append(ticket_id)
    found = [(gate, name, ids) for (gate, name), ids in tests.items() if len(ids) >= UNSTABLE_REPEATS]
    named = {gate for gate, _, _ in found}
    found += [(gate, "", ids) for gate, ids in gates.items() if len(ids) >= UNSTABLE_REPEATS and gate not in named]
    out = []
    for gate, name, ids in sorted(found, key=lambda f: (-len(f[2]), f[0], f[1]))[:MAX_UNSTABLE]:
        what = f"la prueba «{name}» de la compuerta «{gate}»" if name else f"la compuerta «{gate}»"
        where = ", ".join(sorted(set(ids)))
        why = f"falló y pasó al repetirla {len(ids)} veces ({where}): el reintento la tapa, pero sigue ahí"
        out.append(Proposal(_pid(f"inestable:{gate}:{name}"), "inestable", f"Mirar {what}, inestable", why,
                            memory=f"Inestable: {what} falló y pasó al repetirla ({where}). Arreglarla en un ticket."))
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


# -- 7. clashes between tickets ------------------------------------------------------------------------------

def clash_note(cards: list[dict]) -> str:
    """How often the closed tickets clashed with what others had put in the project's branch; "" when none did. A card
    without the measure (``clashes`` missing or None) is counted apart, never as a ticket without clashes."""
    from .retro import BY_AUTHOR, JOINED, TEXT

    last = {c.get("ticket"): c for c in cards}      # a ticket reopened and closed again has several cards
    measured = [c["clashes"] for c in last.values() if isinstance(c.get("clashes"), list)]
    if not any(measured):
        return ""
    text = [[k for k in clashes if k.get("kind") == TEXT] for clashes in measured]
    clashed = [clashes for clashes in text if clashes]
    # once per ticket: one that clashed twice in the same file does not make it a worse one for the rest
    files = Counter(f for clashes in clashed for f in {f for k in clashes for f in k.get("files") or []})
    top = sorted(files.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    back = sum(1 for clashes in clashed if any(k.get("outcome") == BY_AUTHOR for k in clashes))
    apart = sum(1 for clashes in measured if any(k.get("kind") == JOINED for k in clashes))
    line = f"choques: {len(clashed)} de {len(measured)} tickets cerrados con dato ({len(clashed) / len(measured):.0%})"
    if top:
        line += "; donde más: " + ", ".join(f"{name} ({n})" for name, n in top)
    line += f"; {back} volvieron al autor" if back != 1 else "; 1 volvió al autor"
    if apart:
        line += f"; {apart} con una compuerta que falló solo al juntar"
    unknown = len(last) - len(measured)
    return line + (f". Sin dato: {unknown}" if unknown else "")


# -- the whole pass ------------------------------------------------------------------------------------------

def analyse(profile: Profile) -> tuple[list[Proposal], list[str]]:
    """New proposals (never one already set aside or applied) and what is worth knowing."""
    from . import presupuesto
    from .retro import cards as read_cards

    cards = read_cards(profile.state_dir)
    lessons, left = _new_lessons(profile)
    # the notice to the Maestro names only the first proposals: the one that says how many lessons were left goes there
    first = lessons[:1] if left else []
    found = (first + permission_proposals(profile) + rule_proposals(profile) + budget_proposals(profile, cards)
             + compact_proposals(profile)
             # a default that keeps falling short for one kind and difficulty (core/presupuesto.py)
             + presupuesto.proposals(profile)
             + unstable_proposals(profile, cards)
             + lessons[len(first):])
    old = {p.id: p for p in known(profile)}
    fresh = [p for p in found if p.id not in old]
    notes = reviewer_notes(profile)
    if left:
        notes.append(f"{left} lección(es) quedaron sin proponer (como mucho {LESSONS_PER_REPORT} por informe y "
                     f"{MAX_LESSONS} por búsqueda): siguen en los informes de sus tickets, que no se vuelven a mirar")
    clashes = clash_note(cards)
    if clashes:
        notes.insert(0, clashes)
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


def discard_lessons(profile: Profile) -> str:
    """Set aside every open lesson at once (``orq rsi descartar --lecciones``)."""
    lessons = [p for p in known(profile) if p.kind == "leccion" and p.state == "abierta"]
    for proposal in lessons:
        proposal.state = "descartada"
        _save(profile, proposal)
    if not lessons:
        return "no hay ninguna lección abierta"
    return f"{len(lessons)} lección(es) descartada(s): {', '.join(p.id for p in lessons)}; no se volverán a proponer"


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
