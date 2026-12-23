"""What a ticket may spend: by its difficulty, raised by the Maestro within a ceiling, learnt by ``orq rsi``.

Before, every ticket got the profile's ``[limits] ticket_budget_usd``; in a batch of cleanup tickets the person
had to raise three of them by hand. Now:

- **By difficulty.** A ticket's default budget is the profile's times ``[limits] budget_factor`` of its
  difficulty (the one declared with ``--difficulty`` or, without one, orq's prior): S ×1, M ×2, L ×3 by default
  (``config.BUDGET_FACTOR``). A ticket without either keeps the profile's (×1). The same goes for tokens. A
  budget set by hand (``orq ticket budget``, ``--budget``) wins. ``orq ticket show`` and the app say where it
  comes from («4 $ × 3 por L»).
- **The Maestro raises it.** ``orq ticket budget`` is the person's and the Maestro's, never an author's or a
  reviewer's (``adapters.base.MAESTRO_ONLY``). The Maestro only raises, always with ``--motivo``, and up to
  ``[limits] maestro_budget_max`` times the ticket's default; above that it is told to ask the person. Its raise
  stays in the history («el Maestro subió el presupuesto a N $: motivo»), which the app shows.
- **At 80 %** orq already told the person; the Maestro is told too, with the exact command to raise it.
- **orq rsi** reads every raise (``presupuesto.jsonl``: who, the ticket's kind and difficulty): when most of the
  last tickets of one kind and difficulty needed one, it proposes the factor (or the base) that would have done.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from pathlib import Path

from ..config import BUDGET_FACTOR, Limits
from . import models as M
# the shadow reviewer's runs are orq's measurement, never the ticket's spending
from .exploracion import SHADOW_ROLE

BANDS = tuple(BUDGET_FACTOR)
#: orq rsi looks at the last this many tickets of one kind and difficulty...
WINDOW = 5
#: ...and proposes a change when at least this many of them needed a raise
RAISES = 3


def _money(value: float) -> str:
    return f"{value:g} $"


def _tokens(value: int) -> str:
    return f"{value:,} tokens".replace(",", ".")


def band_of(ticket: M.Ticket) -> tuple[str | None, str]:
    """The difficulty its budget goes by, and where it comes from: ``declarada``, ``previa`` or ``""``."""
    if ticket.difficulty in BANDS:
        return ticket.difficulty, "declarada"
    prior = (ticket.prior or {}).get("band")
    if prior in BANDS:
        return prior, "previa"
    return None, ""


def factor_of(limits: Limits, band: str | None) -> float:
    if band is None:
        return 1.0
    return float((limits.budget_factor or {}).get(band, BUDGET_FACTOR[band]))


@dataclass
class Budget:
    """What one ticket may spend now, and why."""

    usd: float                  # what counts: by hand, or the default; 0 is no limit
    tokens: int
    default_usd: float          # the profile's times its factor
    default_tokens: int
    base_usd: float             # the profile's
    base_tokens: int
    factor: float
    band: str | None
    where: str                  # declarada | previa | ""
    manual_usd: bool
    manual_tokens: bool
    maestro_max: float

    @property
    def ceiling_usd(self) -> float:
        """The most the Maestro may raise it to, in dollars (0: it may not)."""
        return round(self.default_usd * self.maestro_max, 2)

    @property
    def ceiling_tokens(self) -> int:
        return int(self.default_tokens * self.maestro_max)

    def why_default(self) -> str:
        """«4 $ × 3 por L»: where the default comes from."""
        if not self.base_usd and not self.base_tokens:
            return "sin límite en el perfil"
        base = _money(self.base_usd) if self.base_usd else _tokens(self.base_tokens)
        if self.band is None:
            return f"{base} del perfil (sin dificultad: × 1)"
        return f"{base} × {self.factor:g} por {self.band}" + (" (previa de orq)" if self.where == "previa" else "")

    def source(self) -> str:
        """Where the dollars it may spend come from, in one phrase."""
        if self.manual_usd:
            return (f"{_money(self.usd)}, puesto a mano"
                    + (f" (sin eso serían {_money(self.default_usd)}: {self.why_default()})" if self.default_usd else ""))
        if not self.usd:
            return "sin límite" + (f" en dólares ({self.why_default()})" if self.tokens else "")
        return f"{_money(self.usd)} ({self.why_default()})"

    def line(self) -> str:
        """Dollars and tokens, for ``orq ticket show`` and ``orq ticket budget``."""
        out = self.source()
        if self.tokens:
            out += f"; {_tokens(self.tokens)}" + (" puestos a mano" if self.manual_tokens else "")
        return out


def of(ticket: M.Ticket, limits: Limits) -> Budget:
    band, where = band_of(ticket)
    factor = factor_of(limits, band)
    base_usd, base_tokens = float(limits.ticket_budget_usd or 0), int(limits.ticket_budget_tokens or 0)
    default_usd, default_tokens = round(base_usd * factor, 2), int(base_tokens * factor)
    return Budget(usd=float(ticket.budget_usd or default_usd), tokens=int(ticket.budget_tokens or default_tokens),
                  default_usd=default_usd, default_tokens=default_tokens, base_usd=base_usd, base_tokens=base_tokens,
                  factor=factor, band=band, where=where, manual_usd=bool(ticket.budget_usd),
                  manual_tokens=bool(ticket.budget_tokens), maestro_max=float(limits.maestro_budget_max or 0))


def spent(ticket: M.Ticket) -> tuple[float, int]:
    """Dollars and tokens the ticket's own runs spent (not its shadow reviewer's)."""
    own = [r for r in ticket.runs if r.role != SHADOW_ROLE]
    return (sum(r.cost_usd or 0 for r in own), sum((r.tokens_in or 0) + (r.tokens_out or 0) for r in own))


def against(ticket: M.Ticket, limits: Limits, usd: float, used: int) -> str:
    """What was spent against what may be spent, in one line (core/resultado.py)."""
    b = of(ticket, limits)
    out = f"coste: {_money(usd)}" + (f" de {_money(b.usd)} de presupuesto" if b.usd else " (sin límite en dólares)")
    if b.tokens:
        out += f"; {_tokens(used)} de {_tokens(b.tokens)}"
    return out


def view(ticket: M.Ticket, limits: Limits) -> dict:
    """For the app: what it may spend, where that comes from and how far the Maestro may raise it."""
    b = of(ticket, limits)
    usd, _ = spent(ticket)
    return {"usd": b.usd, "tokens": b.tokens, "default_usd": b.default_usd, "manual": b.manual_usd,
            "band": b.band, "factor": b.factor, "source": b.source(), "why": b.why_default(),
            "maestro_max_usd": b.ceiling_usd, "spent_usd": round(usd, 4)}


# -- raising it ------------------------------------------------------------------------------------------------

def _log(state_dir: Path) -> Path:
    return Path(state_dir) / "presupuesto.jsonl"


def raises(state_dir: Path) -> list[dict]:
    try:
        lines = _log(state_dir).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def record_raise(state_dir: Path, ticket: M.Ticket, before: Budget, after: Budget, by: str, reason: str = "") -> dict | None:
    """One raise on record, for orq rsi; nothing when it was not one."""
    # from no limit to one is a limit set, not a raise
    more_usd = bool(before.usd) and after.usd > before.usd
    more_tokens = bool(before.tokens) and after.tokens > before.tokens
    if not (more_usd or more_tokens):
        return None
    entry = {"ts": time.time(), "ticket": ticket.id, "kind": ticket.kind, "band": before.band, "where": before.where,
             "by": by, "before_usd": before.usd, "after_usd": after.usd, "default_usd": before.default_usd,
             "before_tokens": before.tokens, "after_tokens": after.tokens, "reason": " ".join(reason.split())[:300]}
    path = _log(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def change(box, profile, ticket_id: str, *, usd: float | None, tokens: int | None, by: str, reason: str = "",
           pleno=None) -> str:
    """``orq ticket budget <id> --usd N [--tokens N] [--motivo …]``: what to print. Raises SystemExit when it may not.

    ``pleno``: the Maestro's full power (core/pleno.py): it sets the budget as the person may, past its ceiling, always
    with ``--motivo``, written in the trail first."""
    from . import caller

    ticket = box.get(ticket_id)
    limits = profile.limits
    before = of(ticket, limits)
    reason = " ".join((reason or "").split())
    if by not in (caller.PERSON, caller.MAESTRO):
        raise SystemExit("`orq ticket budget` es de la persona y del Maestro: un agente de un ticket no lo cambia. "
                         "Si te falta presupuesto, dilo en tu informe.")
    if (usd is not None and usd < 0) or (tokens is not None and tokens < 0):
        raise SystemExit("el presupuesto no puede ser negativo")
    new_usd = before.usd if usd is None else (float(usd) or before.default_usd)
    new_tokens = before.tokens if tokens is None else (int(tokens) or before.default_tokens)
    if by == caller.MAESTRO and pleno is None:
        _maestro_may(ticket, before, usd, tokens, new_usd, new_tokens, reason)
    elif by == caller.MAESTRO:
        from . import pleno as P

        if not reason:
            raise SystemExit("di por qué con --motivo \"…\": queda en el historial del ticket y en el rastro del poder pleno")
        try:
            P.record(profile.state_dir, pleno, "presupuesto", f"{ticket.id}: {usd if usd is not None else '-'} $ / "
                     f"{tokens if tokens is not None else '-'} tokens", motivo=reason, ticket=ticket.id,
                     skipped=_maestro_unmet(before, usd, tokens, new_usd, new_tokens))
        except P.TrailError as exc:
            raise SystemExit(str(exc)) from exc
    if usd is not None:
        ticket.budget_usd = float(usd)
    if tokens is not None:
        ticket.budget_tokens = int(tokens)
    after = of(ticket, limits)
    if by == caller.MAESTRO:
        what = " y ".join(x for x in (_money(after.usd) if usd is not None else "",
                                       _tokens(after.tokens) if tokens is not None else "") if x)
        note = f"el Maestro {'cambió (poder pleno)' if pleno is not None else 'subió'} el presupuesto a {what}: {reason}"
    else:
        note = f"presupuesto: {after.line()}" + (f". Motivo: {reason}" if reason else "")
    if pleno is not None and by == caller.MAESTRO:
        from .pleno import BY
        by_note = BY
    else:
        by_note = by
    ticket.history.append(M.HistoryItem(state=ticket.state, by=by_note, note=note))
    box.save(ticket)
    record_raise(profile.state_dir, ticket, before, after, by, reason)
    return (f"{ticket.id}: presupuesto {after.line()}."
            + (" Para que siga: orq ticket requeue " + ticket.id if ticket.state == M.ESCALATED else ""))


def _maestro_unmet(before: Budget, usd, tokens, new_usd: float, new_tokens: int) -> list[str]:
    """What ``_maestro_may`` would refuse (but the reason): the conditions the Maestro goes past with full power."""
    out = []
    if usd is not None:
        if new_usd <= before.usd:
            out.append("baja el presupuesto en dólares o lo deja igual (el Maestro solo lo sube)")
        elif not before.ceiling_usd:
            out.append("sin presupuesto por defecto del que partir (subirlo es de la persona)")
        elif new_usd > before.ceiling_usd + 1e-9:
            out.append("pasa del techo del Maestro")
    if tokens is not None:
        if new_tokens <= before.tokens:
            out.append("baja los tokens o los deja igual (el Maestro solo los sube)")
        elif not before.ceiling_tokens or new_tokens > before.ceiling_tokens:
            out.append("pasa del techo de tokens del Maestro")
    return out


def _maestro_may(ticket: M.Ticket, before: Budget, usd, tokens, new_usd: float, new_tokens: int, reason: str) -> None:
    ask = "Si hace falta más, pídeselo a la persona (orq decision ask) y di por qué."
    if not reason:
        raise SystemExit(f"di por qué lo subes con --motivo \"…\" (qué le falta a {ticket.id} y por qué con eso basta): "
                         "queda en su historial y la persona lo ve")
    if usd is not None:
        if new_usd <= before.usd:
            raise SystemExit(f"{ticket.id} ya tiene {before.source()}: tú solo puedes subirlo, no bajarlo ni dejarlo igual.")
        if not before.ceiling_usd:
            raise SystemExit(f"{ticket.id} no tiene presupuesto por defecto del que partir ({before.why_default()}), así "
                             f"que no puedes subirlo tú. {ask}")
        if new_usd > before.ceiling_usd + 1e-9:
            raise SystemExit(f"{_money(new_usd)} pasa de tu techo para {ticket.id}: {_money(before.ceiling_usd)} "
                             f"({before.maestro_max:g} × {_money(before.default_usd)}, su presupuesto por defecto: "
                             f"{before.why_default()}). {ask}")
    if tokens is not None:
        if new_tokens <= before.tokens:
            raise SystemExit(f"{ticket.id} ya puede gastar {_tokens(before.tokens)}: tú solo puedes subirlo.")
        if not before.ceiling_tokens or new_tokens > before.ceiling_tokens:
            raise SystemExit(f"{_tokens(new_tokens)} pasa de tu techo para {ticket.id}: "
                             f"{_tokens(before.ceiling_tokens) if before.ceiling_tokens else 'no tiene tokens por defecto'}. "
                             f"{ask}")


def show(ticket: M.Ticket, limits: Limits, by: str = "") -> str:
    """``orq ticket budget <id>`` without a value."""
    b = of(ticket, limits)
    usd, used = spent(ticket)
    out = (f"{ticket.id}: lleva {usd:.2f} $ y {_tokens(used)}. Presupuesto: {b.source()}"
           + (f"; {_tokens(b.tokens)}" if b.tokens else "; tokens sin límite") + ".")
    if by == "maestro":
        out += (f" Puedes subirlo hasta {_money(b.ceiling_usd)} con --motivo." if b.ceiling_usd
                else " No tiene presupuesto por defecto: subirlo es de la persona.")
    return out


# -- telling the Maestro at 80 % ------------------------------------------------------------------------------

def near_text(ticket: M.Ticket, b: Budget, usd: float, used: int) -> str:
    """The 80 % notice for the Maestro, with the exact command to raise it (or why it cannot). It speaks of the
    limit that is near, dollars or tokens or both: a ticket of agy spends tokens and no dollars."""
    usd_share = usd / b.usd if b.usd else 0.0
    tok_share = used / b.tokens if b.tokens else 0.0
    near_usd, near_tok = usd_share >= 0.8, tok_share >= 0.8
    if not (near_usd or near_tok):              # called before 80 %: the one nearer
        near_usd, near_tok = (usd_share >= tok_share and bool(b.usd)), (tok_share > usd_share or not b.usd)
    where = []
    if near_usd:
        where.append(f"{usd:.2f} $ de {_money(b.usd)}: " + ("puesto a mano" if b.manual_usd else b.why_default()))
    if near_tok:
        where.append(f"{_tokens(used)} de {_tokens(b.tokens)}"
                     + (" puestos a mano" if b.manual_tokens else f" ({b.why_default()})" if not near_usd else ""))
    text = (f"[aviso de orq] {ticket.id} lleva el {max(usd_share, tok_share) * 100:.0f} % de su presupuesto "
            f"({'; '.join(where)}). ")
    flags, ceilings, stuck = [], [], []
    if near_usd:
        if b.ceiling_usd > b.usd:
            flags.append(f"--usd {min(b.ceiling_usd, float(math.ceil(b.usd * 1.5))):g}")
            ceilings.append(_money(b.ceiling_usd))
        else:
            stuck.append("dólares")
    if near_tok:
        if b.ceiling_tokens > b.tokens:
            flags.append(f"--tokens {min(b.ceiling_tokens, int(b.tokens * 1.5))}")
            ceilings.append(_tokens(b.ceiling_tokens))
        else:
            stuck.append("tokens")
    if flags:
        text += (f"Si avanza bien y le falta poco, súbelo (tu techo para él: {' y '.join(ceilings)}): "
                 f"`orq ticket budget {ticket.id} {' '.join(flags)} --motivo \"<qué le falta y por qué con eso basta>\"`. ")
    if stuck:
        text += (f"En {' y '.join(stuck)} ya está en tu techo: si de verdad le hace falta más, pídeselo a la persona. ")
    return text + ("Si da vueltas sin avanzar, no lo subas: cambia de enfoque (una nota, partirlo) o pregunta a la "
                   "persona. Al agotarlo se para y espera a la persona.")


def warn_maestro(hub, ticket: M.Ticket, b: Budget, usd: float, used: int, told: set) -> bool:
    """Sends the 80 % notice to the Maestro once per ticket and budget; False when there is no Maestro to tell."""
    key = (ticket.id, b.usd, b.tokens)
    if key in told:
        return False
    maestro = getattr(hub, "maestro_session", None)
    if maestro is None or getattr(maestro, "run", None) is None:
        return False
    told.add(key)
    hub.avisos.add(near_text(ticket, b, usd, used))
    return True


# -- orq rsi: when the default keeps falling short ------------------------------------------------------------

def proposals(profile) -> list:
    """A budget_factor (or ticket_budget_usd) that would have done, when most of the last tickets of one kind and
    difficulty needed a raise (core/rsi.py)."""
    from .mailbox import Mailbox
    from .rsi import Proposal, _pid

    limits = profile.limits
    if not limits.ticket_budget_usd:
        return []
    raised: dict[str, list[dict]] = {}
    for entry in raises(profile.state_dir):
        if float(entry.get("after_usd") or 0) > float(entry.get("before_usd") or 0):
            raised.setdefault(str(entry.get("ticket")), []).append(entry)
    if not raised:
        return []
    try:
        tickets = Mailbox(profile.state_dir / "mailbox").list()
    except Exception:
        return []
    groups: dict[tuple[str, str], list[M.Ticket]] = {}
    for ticket in tickets:
        band = band_of(ticket)[0]
        if band and (ticket.runs or ticket.id in raised):
            groups.setdefault((ticket.kind, band), []).append(ticket)
    out = []
    wanted: dict[str, tuple[float, str]] = {}           # band -> (dollars that would have done, why)
    for (kind, band), group in sorted(groups.items()):
        last = sorted(group, key=lambda t: t.created)[-WINDOW:]
        hit = [t for t in last if t.id in raised]
        if len(hit) < RAISES:
            continue
        needs = []
        for t in hit:
            usd, _ = spent(t)
            final = max(float(e.get("after_usd") or 0) for e in raised[t.id])
            needs.append(usd if t.state in M.TERMINAL_STATES and usd else final)
        need = max(needs)
        why = (f"de los últimos {len(last)} tickets {kind} de dificultad {band}, a {len(hit)} hubo que subirles el "
               f"presupuesto ({', '.join(t.id for t in hit)}); el que más necesitó, {need:.2f} $")
        if need > wanted.get(band, (0.0, ""))[0]:
            wanted[band] = (need, why)
    for band, (need, why) in sorted(wanted.items()):
        factor = factor_of(limits, band)
        if band == "S" or factor <= 1:
            # S is the unit: a bigger factor for it would make it an M. What falls short is the base
            base = float(math.ceil(need / factor - 1e-9))
            if base <= limits.ticket_budget_usd:
                continue
            change = {"op": "set", "key": "limits.ticket_budget_usd", "value": int(base)}
            title = f"Presupuesto base por ticket de {int(base)} $ (hoy {limits.ticket_budget_usd:g} $)"
            why += f"; con {int(base)} $ de base (× {factor:g} por {band}) habría bastado"
        else:
            new = math.ceil(need / limits.ticket_budget_usd - 1e-9)
            if new <= factor:
                continue
            change = {"op": "set", "key": f"limits.budget_factor.{band}", "value": new}
            title = f"Presupuesto de los tickets {band}: × {new} en lugar de × {factor:g}"
            why += f"; con × {new} ({new * limits.ticket_budget_usd:g} $) habría bastado"
        out.append(Proposal(_pid(f"presupuesto:{change['key']}:{change['value']}"), "presupuesto", title, why, change))
    return out
