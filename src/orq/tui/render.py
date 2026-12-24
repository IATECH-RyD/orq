"""How things look: every piece of text the interface draws is built here."""

from __future__ import annotations

import time

from rich.console import RenderableType
from rich.markdown import Markdown
from rich.text import Text

from ..config import MaestroSpec
from ..core import despues, events as E, fleet as F, models as M
from ..core.catalog import model_tag
from ..core.events import Ev, shorten
from ..core.fleet import AgentView, fmt_age, fmt_tokens
from ..core.labs import LABS, UNKNOWN, lab_color, lab_name, lab_of
from ..core.maestro import MAESTRO_ID, split_registro
from ..core.models import Decision, Ticket
from ..core.quota import POOL_ANTHROPIC, POOL_LABEL, POOL_LOCAL, QuotaBoard, fmt_remaining
from ..core.review import NOT_INDEPENDENT
from . import brand

STATE_STYLE = {
    F.STARTING: "grey62",
    F.THINKING: "white",
    F.TOOL: "cyan",
    F.WAIT_PROCESS: "yellow",
    F.WAIT_LOCK: "yellow",
    F.SUBAGENT: "plum1",
    F.RETRY: "yellow",
    F.QUOTA: "bold yellow",
    F.SILENT: "bold red",
    F.LOOPING: "bold red",
    F.IDLE: "green",
    F.DELIVERED: "green",
    F.FAILED: "bold red",
    F.STOPPED: "grey50",
}

TICKET_STYLE = {
    M.AWAITING_HUMAN: "bold yellow",
    M.ESCALATED: "bold yellow",
    M.FAILED: "bold red",
    M.INTERRUPTED: "red",
    M.PAUSED_QUOTA: "yellow",
    M.DONE: "green",
    M.CANCELLED: "grey50",
    M.QUEUED: "grey70",
}

#: ticket states that need the user
NEEDS_HUMAN = (M.AWAITING_HUMAN, M.ESCALATED, M.INTERRUPTED, M.FAILED)


def needs_person(ticket: Ticket) -> bool:
    """Whether a ticket waits for the person, as the phone counts it (rc/bridge.py ``ticket_summary``): one whose
    integration was already asked for waits for orq."""
    return ticket.state in NEEDS_HUMAN and not ticket.merge_requested


def ago(ts: float, now: float | None = None) -> str:
    """How long ago something happened, in a few characters."""
    seconds = max(0, int((now or time.time()) - ts))
    if seconds < 3600:
        return f"hace {max(1, seconds // 60)} min"
    if seconds < 86400:
        return f"hace {seconds // 3600} h"
    return f"hace {seconds // 86400} d"


def lab_badge(lab: str) -> Text:
    letter, _, color = LABS.get(lab, LABS[UNKNOWN])
    return Text(f"[{letter}]", style=f"bold {color}")


def bar(used: float, width: int = 10) -> str:
    filled = max(0, min(width, round(used * width)))
    return "#" * filled + "." * (width - filled)


def _pct_style(used: float) -> str:
    if used >= 0.85:
        return "bold red"
    if used >= 0.70:
        return "yellow"
    return "green"


def gpu_summary(state, holder: str) -> str:
    """The card in a few words, for the header: free, busy and with what, or held by whom."""
    lease = state.lease
    if lease is not None and lease.holder == holder:
        text = "en uso por un modelo local de orq"
        return text + (" (Unity cedido)" if lease.unity_agreed else "")
    if lease is not None:
        return "reservada por " + lease.holder + (f" para {lease.purpose}" if lease.purpose else "")
    if state.blockers:
        return "ocupada: " + ", ".join(b.describe() for b in state.blockers)
    if state.free_mb is not None:
        return f"libre ({state.free_mb / 1024:.0f} GB disponibles)"
    return "sin datos"


def gpu_text(summary: str) -> Text:
    text = Text("Tarjeta ", style="bold")
    style = "green" if summary.startswith("libre") else ("grey62" if summary == "sin datos" else "yellow")
    text.append(summary, style=style)
    return text


def quota_lines(board: QuotaBoard, gpu: str = "") -> list[Text]:
    """Two lines of usage: the Anthropic account, then everything that has its own allowance."""
    if not board.pools:
        second = gpu_text(gpu) if gpu else Text("")
        return [Text("Cuotas: sin datos todavía (se miden con la primera ejecución de cada motor)", style="grey62"), second]
    now = time.time()
    lines = [Text(), Text()]
    for key, pool in board.pools.items():
        live = {k: w for k, w in pool.windows.items() if w.resets_at is None or w.resets_at > now}
        if not live and key != POOL_LOCAL:
            continue
        line = lines[0] if key == POOL_ANTHROPIC else lines[1]
        if line.plain:
            line.append("   |   ", style="grey42")
        line.append(POOL_LABEL.get(key, key) + " ", style="bold")
        if key == POOL_LOCAL:
            line.append("sin límite de cuota", style="green")
            continue
        for name in sorted(live):
            window = live[name]
            line.append(f"{name} ")
            if name == "5h":
                line.append(f"[{bar(window.used)}] ", style=_pct_style(window.used))
            line.append(f"{window.used:.0%}", style=_pct_style(window.used))
            if name == "5h" and window.resets_at:
                line.append(f" ({fmt_remaining(window.resets_in())})", style="grey62")
            line.append(" ")
    if board.billing_risk:
        lines[0].append("  CLAUDE PUEDE ESTAR FACTURANDO EXCEDENTE", style="bold white on red")
    if gpu:
        if lines[1].plain:
            lines[1].append("   |   ", style="grey42")
        lines[1].append_text(gpu_text(gpu))
    filled = [line for line in lines if line.plain]
    return (filled + [Text(""), Text("")])[:2]


def context_text(tokens: int, window: int) -> Text:
    """How full a context is: ``ctx 18k de 64k (28 %)``, coloured as it fills."""
    if not tokens:
        return Text("")
    if not window:
        return Text(f"ctx {fmt_tokens(tokens)}", style="grey62")
    share = min(1.0, tokens / window)
    return Text(f"ctx {fmt_tokens(tokens)} de {fmt_tokens(window)} ({share:.0%})", style=_pct_style(share))


def header_text(project: str, maestro: MaestroSpec | None, board: QuotaBoard, *, live: int, open_tickets: int,
                waiting: int, clock: str, tick: int = 0, notice: str = "", gpu_text: str = "", conversation: str = "",
                context: tuple[int, int] = (0, 0), spend: tuple[float, float] | None = None) -> Text:
    """The five lines at the top: the star on the left, and beside it the project, the usage of
    each account, what is running and the last thing orq had to say."""
    # The star twinkles while agents are working and rests when nothing is running.
    mark = brand.mark_lines(tick if live else None)
    title = Text()
    title.append("orq", style="bold white")
    title.append("  ")
    title.append_text(brand.wordmark())
    title.append(f"   {project}", style="bold")
    title.append("    Maestro: ")
    if maestro is None:
        title.append("ninguno (F2 para elegir)", style="grey62")
    else:
        title.append(f"{maestro.engine} ", style="grey62")
        title.append(model_tag(maestro.model, maestro.effort), style=f"bold {lab_color(maestro.lab)}")
        if conversation:
            title.append(f"  {conversation}", style="grey62")
        usage = context_text(*context)
        if usage.plain:
            title.append("  ")
            title.append_text(usage)
    title.append(f"    {clock}", style="grey62")
    counts = Text()
    counts.append(f"Agentes en marcha: {live}", style="bold" if live else "grey62")
    counts.append(f"    Tickets abiertos: {open_tickets}", style="grey70")
    counts.append("    ")
    if waiting:
        counts.append(f" TE ESPERAN: {waiting} (F3) ", style="bold black on yellow")
    else:
        counts.append("Nada te espera", style="grey62")
    if spend is not None and (spend[0] or spend[1]):
        # What the CLIs report each run would have cost by API: with a subscription nothing is charged,
        # but it is the one figure that compares models and tickets.
        counts.append(f"    7 días: ${spend[0]:.2f} aquí", style="grey70")
        if spend[1] > spend[0]:
            counts.append(f" · ${spend[1]:.2f} en todo", style="grey62")
        counts.append(" (equiv. API)", style="grey50")
    last = Text(shorten(notice, 170), style="grey50")
    text = Text()
    for index, row in enumerate([title, *quota_lines(board, gpu_text), counts, last]):
        if index:
            text.append("\n")
        text.append(" ")
        text.append_text(mark[index])
        text.append("  ")
        text.append_text(row)
    return text


# -- fleet ----------------------------------------------------------------

FLEET_COLUMNS = [("#", 4), ("Lab", 3), ("Vía", 6), ("Rol", 20), ("Modelo", 20), ("Ticket", 8),
                 ("Estado", 17), ("Desde", 6), ("Ctx", 4), ("Tok ent/sal", 11), ("Haciendo ahora", None)]

def tokens_cell(view: AgentView) -> str:
    """Tokens read and written so far, as ``412k/9k``."""
    if not view.input_tokens and not view.output_tokens:
        return ""
    return f"{fmt_tokens(view.input_tokens)}/{fmt_tokens(view.output_tokens)}"


def fleet_row(view: AgentView, now: float, stall_s: float, activity_width: int = 90) -> list[Text]:
    state = view.shown_state(now, stall_s)
    style = STATE_STYLE.get(state, "white")
    role = ("  +- " if view.parent_id else "") + view.role
    model = view.model if view.model != "-" else ""
    if view.effort:
        model += f" {view.effort}"
    done = state in F.DONE_STATES
    age = (view.ended or now) - view.started if done else now - view.state_since
    ctx = f"{view.context_pct:.0%}" if view.context_pct is not None else ("" if not view.context_tokens else fmt_tokens(view.context_tokens))
    activity = view.shown_activity
    if view.looping():
        activity = f"(repite la misma llamada, {view.same_calls} seguidas) " + activity
    if view.denials and not done:
        activity = f"[{view.denials} denegados] " + activity
    dim = "grey50" if done else ""
    return [
        Text(view.number, style="bold" if not view.parent_id else "grey62"),
        lab_badge(view.lab) if view.engine != "-" else Text(" - ", style="grey50"),
        Text(view.engine, style=dim),
        Text(shorten(role, 20), style=dim),
        Text(shorten(model, 20), style=dim or lab_color(view.lab)),
        Text(view.ticket_id or "-", style=dim),
        Text(state, style=style),
        Text(fmt_age(age), style="grey62"),
        Text(ctx, style="grey62"),
        Text(tokens_cell(view), style="grey62"),
        Text(shorten(activity, activity_width), style=dim or "white"),
    ]


def agent_title(view: AgentView | None, now: float) -> Text:
    if view is None:
        return Text(" Actividad general", style="bold")
    text = Text(" ")
    text.append(f"{view.number} ", style="bold")
    text.append_text(lab_badge(view.lab))
    text.append(f" {view.role}", style="bold")
    text.append(f" · {view.engine} {view.model}" + (f" {view.effort}" if view.effort else ""))
    if view.ticket_id:
        text.append(f" · {view.ticket_id}")
    parts = []
    if view.session_id:
        parts.append(f"sesión {view.session_id[:8]}")
    if view.turns:
        parts.append(f"{view.turns} turnos")
    if view.tool_calls:
        parts.append(f"{view.tool_calls} herramientas")
    if view.context_pct is not None:
        parts.append(f"contexto {view.context_pct:.0%}")
    if view.input_tokens or view.output_tokens:
        parts.append(f"tokens {fmt_tokens(view.input_tokens)} leídos, {fmt_tokens(view.output_tokens)} escritos")
    if view.cost_usd:
        parts.append(f"${view.cost_usd:.2f}")
    if view.denials:
        parts.append(f"{view.denials} denegados")
    if parts:
        text.append("  ·  " + " · ".join(parts), style="grey62")
    return text


def agent_facts(view: AgentView | None) -> Text:
    """The lasting facts about an agent: where it works, how to resume it, what it touched."""
    text = Text()
    if view is None:
        return Text("Este agente ya no está en la flota.", style="grey62")

    def row(label: str, value: str, style: str = "") -> None:
        if text.plain:
            text.append(chr(10))
        text.append(f"{label:<12}", style="grey50")
        text.append(value, style=style)

    if view.cwd:
        row("carpeta", view.cwd, "grey82")
    if view.session_id and view.engine in ("claude", "agy"):
        # A session belongs to the folder it ran in: that is where it has to be resumed from.
        how = f"claude --resume {view.session_id}" if view.engine == "claude" else f"agy --conversation {view.session_id}"
        row("retomar", how + "   (desde su carpeta)", "#5fd7ff")
    elif view.session_id:
        row("sesión", view.session_id, "grey70")
    if view.skills:
        row("skills", ", ".join(reversed(view.skills[-8:])), "#d7afff")
    if view.files_written:
        row("editados", f"{len(view.files_written)}: " + ", ".join(reversed(view.files_written[-10:])))
    if view.files_read:
        row("leídos", f"{len(view.files_read)}: " + ", ".join(reversed(view.files_read[-10:])), "grey70")
    if view.error:
        row("error", view.error, "#ff5f5f")
    return text


# -- activity log ----------------------------------------------------------

def event_lines(ev: Ev, child_number: str | None = None) -> list[RenderableType]:
    """Lines to append to an agent's activity log for one event."""
    stamp = time.strftime("%H:%M:%S", time.localtime(ev.ts))
    who = f"{child_number} " if child_number else ""
    pad = "    " if child_number else ""
    kind = ev.kind

    def line(body: str, style: str = "") -> Text:
        text = Text()
        text.append(f"{stamp} ", style="grey42")
        text.append(pad + who, style="grey62")
        text.append(body, style=style)
        return text

    if kind == E.USER:
        body = ev.data.get("text", "")
        internal = ev.data.get("internal")
        if internal == "relevo":
            return [line("— orq pide al Maestro un resumen para el relevo", "italic orchid")]
        if internal == "compactar":
            return [line("— orq pide a la CLI del Maestro que compacte su sesión", "italic orchid")]
        shown = body if len(body) <= 600 else body[:600] + f"… ({len(body)} caracteres)"
        if internal:
            return [line("orq> " + shown.removeprefix("[aviso de orq] "), "orchid")]
        return [line("tú> " + shown, "bold cyan")]
    if kind == E.TEXT:
        text = ev.data.get("text", "").rstrip()
        if ev.agent_id == MAESTRO_ID and not child_number:
            said, log = split_registro(text)
            if log and not said:        # the Maestro's own log: in sight, but dim
                return [line(shorten(" · ".join(log), 600), "grey50")]
        if child_number or "\n" not in text and len(text) < 160:
            return [line(text)]
        return [line("responde:", "grey62"), Markdown(text)]
    if kind == E.TOOL_START:
        return [line("> " + ev.summary, "cyan")]
    if kind == E.TOOL_END and ev.data.get("is_error"):
        return [line("< " + shorten(ev.data.get("output") or ev.summary, 200), "red")]
    if kind == E.SUBAGENT_START:
        return [line(f"+ subagente {ev.data.get('role')}: {ev.data.get('description')}", "plum1")]
    if kind == E.SUBAGENT_END:
        return [line(f"- subagente terminado ({ev.data.get('status')})", "plum1")]
    if kind == E.PERMISSION_DENIED:
        return [line("! " + ev.summary, "yellow")]
    if kind in (E.ERROR, E.RETRY):
        return [line("! " + ev.summary, "bold red")]
    if kind == E.STATUS and ev.data.get("orq"):
        return [line("— " + ev.summary, "italic orchid")]
    if kind == E.STATUS and ev.data.get("status") == "compact":
        return [line("— contexto compactado", "grey62")]
    if kind == E.RATE_LIMIT:
        status = (ev.data.get("info") or {}).get("status")
        if status not in (None, "allowed"):
            return [line(f"! cuota: {status}", "bold yellow")]
        return []
    if kind == E.INIT:
        model = ev.data.get("model")
        return [line(f"· {ev.summary}" + (f" · {model}" if model else ""), "grey62")]
    if kind == E.RESULT:
        return [line("· " + ev.summary, "grey62" if ev.data.get("ok") else "bold red")]
    if kind == E.EXIT and not ev.data.get("ok", True):
        return [line("· " + ev.summary + (f": {ev.data.get('error')}" if ev.data.get("error") else ""), "red")]
    return []


# -- tickets ---------------------------------------------------------------

def _tag(model: str, effort: str | None) -> Text:
    """Model and effort, coloured by the lab that trained the model."""
    return Text(model_tag(model, effort), style=lab_color(lab_of(model)))


def who_text(ticket: Ticket) -> Text:
    """Who does a ticket: model and effort of the author, then of whoever reviews it."""
    text = Text()
    reviewers = Text(", ").join(_tag(r.model, r.effort) for r in ticket.reviews)
    if ticket.kind == "asset" and ticket.asset is not None:
        text.append("genera ", style="grey50")
        text.append_text(_tag(ticket.asset.generator, None))
        text.append(f" {ticket.asset.type}", style="grey62")
        if ticket.reviews:
            text.append("  revisa ", style="grey50")
            text.append_text(reviewers)
        return text
    if ticket.kind in ("audit_only", "spec_review"):
        text.append("revisa ", style="grey50")
        text.append_text(reviewers if ticket.reviews else Text("?"))
        if ticket.reviewed_model:
            text.append(" lo de ", style="grey50")
            text.append_text(_tag(ticket.reviewed_model, None))
        return text
    if ticket.author:
        text.append("hace " if ticket.kind == "research" else "escribe ", style="grey50")
        text.append_text(_tag(ticket.author.model, ticket.author.effort))
    if ticket.reviews:
        text.append("  revisa ", style="grey50")
        text.append_text(reviewers)
    return text


def ticket_row(ticket: Ticket, lock_wait: str = "") -> list[Text]:
    """Two lines per ticket: what it is, then who does it, or why it does not move on and since when
    (``Ticket.wait_line``). ``lock_wait``: its place in the queue of a lock (``locks.Wait.text``)."""
    style = TICKET_STYLE.get(ticket.state, "white")
    what = Text(shorten(ticket.title, 80))
    what.append(chr(10))
    # what it waits for the person for is said only when «TE ESPERA» would hide it: a reviewer that asked for changes
    held = "" if ticket.waits_on else ticket.wait_line(lock_wait)
    if not held and (standing := ticket.waiting_for() or {}).get("kind") == "unverified":
        held = standing["label"]
    if held:
        what.append(held, style="yellow")
    else:
        what.append_text(who_text(ticket))
    state = Text(ticket.state_label() + (f" r{ticket.round}" if ticket.round else ""), style=style)
    if ticket.waits_on:             # «--despues-de»: queued because another has to go first
        state.append(chr(10) + despues.line(ticket.waits_on), style="#ffd75f")
    return [
        Text(ticket.id, style="bold"),
        state,
        what,
    ]


def ticket_card(ticket: Ticket) -> list[RenderableType]:
    out: list[RenderableType] = []
    head = Text()
    head.append(f"{ticket.id} ", style="bold")
    head.append(ticket.state_label(), style=TICKET_STYLE.get(ticket.state, "white"))
    head.append(f"  {ticket.kind}  ronda {ticket.round}/{ticket.max_rounds}", style="grey62")
    out.append(head)
    out.append(Text(ticket.title, style="bold"))
    standing = ticket.standing_line()
    if standing:
        out.append(Text(standing, style="#ffd75f"))
    if ticket.author:
        t = Text("autor:    ")
        t.append_text(lab_badge(ticket.author.lab))
        t.append(f" {ticket.author.label()} ({ticket.author.role})")
        out.append(t)
    for review in ticket.reviews:
        t = Text("revisor:  ")
        t.append_text(lab_badge(review.lab))
        t.append(f" {review.label()} ({review.mode})")
        out.append(t)
    if ticket.same_lab_audit:
        out.append(Text(f"independencia: {NOT_INDEPENDENT}. Pedida con --mismo-laboratorio: no cuenta como revisión "
                        f"de otro laboratorio ni como aprobación", style="bold yellow"))
    if ticket.target or ticket.base:
        out.append(Text(f"objetivo: {ticket.target or '-'}   base: {(ticket.base or '-')[:12]}", style="grey70"))
    if ticket.worktree:
        out.append(Text(f"carpeta:  {ticket.worktree}   rama: {ticket.scope.branch}", style="grey70"))
    if ticket.acceptance_criteria:
        out.append(Text("criterios:", style="grey62"))
        out.extend(Text(f"  - {c}") for c in ticket.acceptance_criteria)
    for v in ticket.verdicts:
        # a same-lab audit's approval is no approval: never green, and said on the same line
        style = "green" if v.get("verdict") == "APPROVE" and not ticket.same_lab_audit else "yellow"
        t = Text("veredicto ")
        t.append(str(v.get("verdict")), style=f"bold {style}")
        if ticket.same_lab_audit:
            t.append(f" ({NOT_INDEPENDENT})", style="bold yellow")
        t.append(f" de {v.get('reviewer')}: {v.get('findings')} hallazgos, {v.get('verified')} con cita verificada")
        out.append(t)
        if v.get("summary"):
            out.append(Text("  " + str(v["summary"]), style="grey70"))
    if ticket.runs:
        cost = sum(r.cost_usd or 0 for r in ticket.runs)
        out.append(Text(f"coste:    ${cost:.2f} en {len(ticket.runs)} ejecuciones (equivalente a API)", style="grey70"))
    if ticket.merged_commit:
        out.append(Text(f"integrado: {ticket.merged_commit[:12]}", style="green"))
    elif ticket.merge_requested:
        out.append(Text("integración pedida: espera su turno o sus cerrojos", style="yellow"))
    if ticket.result_summary:
        out.append(Text("resumen:  " + ticket.result_summary, style="grey70"))
    if ticket.delivery:
        out.append(Text("entrega:  " + ticket.delivery, style="cyan"))
    for v in ticket.verdicts[-1:]:
        if v.get("independence"):
            sure = str(v["independence"]).startswith(("comprobada", "deducida"))
            out.append(Text("independencia: " + str(v["independence"]), style="grey70" if sure else "bold yellow"))
    if ticket.runs:
        out.append(Text("ejecuciones (tokens leídos/escritos; encargo = lo que orq le dio a leer):", style="grey62"))
        for run in ticket.runs[-6:]:
            mark = "ok" if run.ok else ("en marcha" if run.ok is None else "falló")
            brief = f"  encargo ~{fmt_tokens(run.brief_tokens)}" if run.brief_tokens else ""
            out.append(Text(f"  {run.role:<12} {model_tag(run.model, run.effort):<16} {mark:<9} {run.turns} turnos  "
                            f"{fmt_tokens(run.tokens_in)}/{fmt_tokens(run.tokens_out)}  ${run.cost_usd:.2f}{brief}  "
                            f"sesión {(run.session_id or '-')[:8]}  {run.note}"))
    out.append(Text("historial:", style="grey62"))
    for item in ticket.history[-10:]:
        stamp = time.strftime("%H:%M:%S", time.localtime(item.ts))
        out.append(Text(f"  {stamp} {M.STATE_LABEL.get(item.state, item.state):<15} {item.note}"))
    return out


def pendientes_panel(lista) -> Text:
    """The panel «Te toca» (core/pendientes.py): what the person has to do, each step with its number in the list
    (what ``orq pendientes hecho <n>`` takes). Built from ``Text``, never from markup: a step is plain text."""
    pending = lista.pending()
    done = lista.done_count()
    head = Text()
    head.append(" TE TOCA ", style="bold black on #d7a000")
    head.append(f"  {len(pending)} por hacer", style="bold")
    if done:
        head.append(f" · {done} hecho{'s' if done > 1 else ''}", style="grey62")
    head.append("   F7: marcar o abrir", style="grey62")
    out = Text()
    out.append_text(head)
    for step in pending:
        out.append("\n")
        out.append(f" {step.n:>2}. ", style="bold #d7a000")
        out.append(step.text)
    return out


def pendientes_option(step) -> Text:
    """One line of the dialog that marks steps: done ones struck through."""
    label = Text()
    label.append("[x] " if step.done else "[ ] ", style="#5fd787" if step.done else "bold #d7a000")
    label.append(f"{step.n}. ", style="grey62")
    label.append(step.text, style="strike grey62" if step.done else "")
    return label


def decision_line(decision: Decision) -> str:
    return f"Decisión {decision.id}: {shorten(decision.question, 90)}"


def ticket_inbox_line(ticket: Ticket, label: str = "") -> str:
    """``label``: why it is there, when the ticket itself does not say it (another laboratory has quota)."""
    label = label or ticket.standing_line()
    return f"Ticket {ticket.id} {ticket.state_label()}: {shorten(ticket.title, 70)}" + (f" · {label}" if label else "")


def pool_hint(board: QuotaBoard, engine: str, model: str) -> str:
    """One line on the usage pool a model draws from, for the picker."""
    from ..core.quota import pool_for

    key = pool_for(engine, model)
    pool = board.pools.get(key)
    label = POOL_LABEL.get(key, key)
    if pool is None or not pool.windows:
        return f"Cuota: {label} (sin datos todavía)"
    parts = [f"{name} {w.used:.0%} usado" for name, w in sorted(pool.windows.items())]
    return f"Cuota: {label} · " + " · ".join(parts)


def lab_line(model: str) -> str:
    from ..core.labs import lab_of

    return f"Laboratorio: {lab_name(lab_of(model))}"
