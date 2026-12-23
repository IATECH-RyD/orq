"""What orq's own records say about the harness: where agents were held back, and where work was wasted.

``orq doctor --historial`` reads, without asking any model, what orq already keeps for every project
(``state/<project>/``): each agent's raw stream (``logs/runs``), the tickets (``mailbox``) and the
interface's notes (``logs/events.jsonl``). It looks for failures already seen in real use, so that they show
up before the next ticket runs into them:

- a tool denied to an agent (Claude Code's ``permission_denied``; agy's "Permission denied" step errors);
- a reviewer who judged the same commit again in another round (a correction that changed nothing);
- a research ticket that asked for files, captures or running something (it only reads);
- a file the ticket told the agent to read that orq could not find;
- an agent repeating the same call over and over;
- tickets that escalated or failed, with their reason.

From the denied commands it suggests the narrow permissions a project's authors keep needing.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .context import needs_writer

#: a run file is named <ticket>-<role>-<time>-<n>.ndjson, or maestro.ndjson
_RUN = re.compile(r"^(?P<ticket>[A-Z]+-\d+)-(?P<role>.+?)-\d{6}-\d+$")
#: how many identical calls in a row count as a loop
LOOP = 3


@dataclass
class Denial:
    project: str
    ticket: str
    role: str
    engine: str
    tool: str
    detail: str
    readonly: bool = False      # a reviewer or a researcher: it only reads, and is not to be given commands


@dataclass
class Finding:
    kind: str           # denegado, misma-revision, research-escritor, falta-contexto, bucle, escalado, fallido
    project: str
    ticket: str
    text: str


@dataclass
class ProjectReport:
    name: str
    folder: str
    runs: int = 0
    tickets: int = 0
    runs_with_denials: int = 0
    denials: list[Denial] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)


def _lines(path: Path):
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
    except OSError:
        return


def _short(value: object, size: int = 140) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= size else text[: size - 1] + "…"


def _detail(tool: str, data: dict) -> str:
    for key in ("command", "CommandLine", "file_path", "Path", "path", "pattern", "url"):
        if data.get(key):
            return _short(data[key])
    return _short(json.dumps(data, ensure_ascii=False)) if data else ""


def scan_run(path: Path) -> tuple[str, list[tuple[str, str]], list[str]]:
    """``(engine, denied (tool, detail), loops)`` of one agent's raw stream."""
    engine = "?"
    calls: dict[str, tuple[str, dict]] = {}
    sequence: list[tuple[str, str]] = []
    denied: list[tuple[str, str]] = []
    seen_steps: set[tuple[str, int]] = set()
    for event in _lines(path):
        if event.get("type") == "assistant":
            engine = "claude"
            for block in (event.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    data = block.get("input") or {}
                    calls[block.get("id", "")] = (block.get("name", "?"), data)
                    sequence.append((block.get("name", "?"), json.dumps(data, sort_keys=True, ensure_ascii=False)))
        elif event.get("type") == "system" and event.get("subtype") == "permission_denied":
            engine = "claude"
            tool, data = calls.get(event.get("tool_use_id", ""), (event.get("tool_name", "?"), {}))
            denied.append((tool, _detail(tool, data)))
        elif event.get("event") == "step_update":
            engine = "agy"
            step = event.get("step_update") or {}
            info = step.get("tool_info") or {}
            if not info:
                continue
            key = (str(step.get("conversation_id", "")), int(step.get("step_index") or 0))
            params = info.get("parameters") or {}
            if step.get("state") == "ACTIVE" and key not in seen_steps:
                seen_steps.add(key)
                sequence.append((info.get("name", "?"), json.dumps(params, sort_keys=True, ensure_ascii=False)))
            message = str((info.get("error") or {}).get("message") or "")
            if step.get("state") == "ERROR" and "permission denied" in message.lower():
                denied.append((info.get("name", "?"), _detail(info.get("name", "?"), params)))
    loops: list[str] = []
    run = 1
    for i in range(1, len(sequence) + 1):
        if i < len(sequence) and sequence[i] == sequence[i - 1]:
            run += 1
            continue
        if run >= LOOP:
            tool, data = sequence[i - 1]
            loops.append(f"{tool} {run} veces seguidas: {_short(data, 100)}")
        run = 1
    return engine, denied, loops


def _project_name(folder: Path) -> str:
    return re.sub(r"-[0-9a-f]{8}$", "", folder.name)


def _readers(mailbox: Path) -> set[tuple[str, str]]:
    """(ticket, role) of the agents that only read: reviewers, and anyone on a read-only ticket ("*")."""
    out: set[tuple[str, str]] = set()
    for path in sorted(mailbox.glob("*.json")) if mailbox.is_dir() else []:
        try:
            ticket = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        tid = str(ticket.get("id") or path.stem)
        if ticket.get("kind") in ("research", "audit_only", "spec_review", "asset"):
            out.add((tid, "*"))
        for review in ticket.get("reviews") or []:
            out.add((tid, str(review.get("role") or "")))
    return out


def scan_project(folder: Path) -> ProjectReport:
    report = ProjectReport(name=_project_name(folder), folder=str(folder))
    runs = sorted((folder / "logs" / "runs").glob("*.ndjson")) if (folder / "logs" / "runs").is_dir() else []
    report.runs = len(runs)
    readers = _readers(folder / "mailbox")
    for path in runs:
        match = _RUN.match(path.stem)
        ticket, role = (match["ticket"], match["role"]) if match else ("-", path.stem)
        engine, denied, loops = scan_run(path)
        if denied:
            report.runs_with_denials += 1
        readonly = (ticket, role) in readers or (ticket, "*") in readers
        for tool, detail in denied:
            report.denials.append(Denial(report.name, ticket, role, engine, tool, detail, readonly))
        for loop in loops:
            report.findings.append(Finding("bucle", report.name, ticket, f"{role} ({engine}): {loop}"))
    mailbox = folder / "mailbox"
    tickets = sorted(mailbox.glob("*.json")) if mailbox.is_dir() else []
    report.tickets = len(tickets)
    for path in tickets:
        try:
            ticket = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        tid = str(ticket.get("id") or path.stem)
        by_commit: dict[tuple[str, str], list[int]] = {}
        for verdict in ticket.get("verdicts") or []:
            commit = str(verdict.get("commit") or "")
            if commit:
                by_commit.setdefault((str(verdict.get("reviewer")), commit), []).append(int(verdict.get("round") or 0))
        for (reviewer, commit), rounds in by_commit.items():
            if len(rounds) > 1:
                report.findings.append(Finding(
                    "misma-revision", report.name, tid,
                    f"{reviewer} revisó {len(rounds)} veces el mismo commit {commit[:7]} (rondas {', '.join(map(str, rounds))}): "
                    "las correcciones no cambiaron nada"))
        if ticket.get("kind") == "research":
            words = needs_writer("\n".join([str(ticket.get("title") or ""), str(ticket.get("brief") or ""),
                                            *map(str, ticket.get("acceptance_criteria") or [])]))
            if words:
                report.findings.append(Finding(
                    "research-escritor", report.name, tid,
                    f"research (solo lee) que pedía: {', '.join(words[:6])}"))
        history = [h for h in ticket.get("history") or [] if not h.get("aside")]
        last = history[-1] if history else {}
        if ticket.get("state") in ("ESCALATED", "FAILED") and last:
            kind = "escalado" if ticket.get("state") == "ESCALATED" else "fallido"
            report.findings.append(Finding(kind, report.name, tid, _short(last.get("note") or "sin motivo", 200)))
    for event in _lines(folder / "logs" / "events.jsonl"):
        text = str(event.get("summary") or "")
        if "empieza sin ello" in text:
            ticket = (re.match(r"([A-Z]+-\d+)", text) or [None, "-"])[1]
            report.findings.append(Finding("falta-contexto", report.name, ticket, _short(text, 200)))
    return report


def scan(state_root: Path) -> list[ProjectReport]:
    if not state_root.is_dir():
        return []
    return [scan_project(folder) for folder in sorted(state_root.iterdir()) if folder.is_dir()]


def _command_head(detail: str) -> str:
    """``npm pack simple-icons`` -> ``npm pack``; ``& 'C:\\...\\msedge.exe' --headless`` -> ``msedge.exe``."""
    parts = [part.strip() for part in re.split(r"&&|;|\|", detail) if part.strip()]
    useful = [part for part in parts if not re.match(r"(?i)^(cd|set-location|pushd)\b", part)
              and not re.match(r"^[A-Za-z_]+=", part)]
    text = (useful or parts or [""])[0].lstrip("&").strip().strip("'\"")
    first = re.split(r"\s+", text)
    if not first or not first[0]:
        return ""
    exe = re.split(r"[\\/]", first[0].strip("'\""))[-1]
    if exe.lower() in ("npm", "npx", "git", "uv", "python", "py", "bun", "cargo", "dotnet") and len(first) > 1 \
            and not first[1].startswith("-"):
        return f"{exe} {first[1]}"
    return exe


def suggestions(reports: list[ProjectReport]) -> list[str]:
    """Narrow permissions a project's agents keep needing, from the commands they were denied."""
    out: list[str] = []
    for report in reports:
        readers = [d for d in report.denials if d.readonly]
        if readers:
            roles = Counter(f"{d.role} ({d.engine})" for d in readers)
            out.append(f"{report.name}: {len(readers)} denegación(es) a agentes que solo leen ("
                       + ", ".join(f"{r}: {n}" for r, n in roles.most_common(4)) + "). No les falta un permiso: "
                       "intentan ejecutar comandos (listar carpetas, abrir imágenes) que su papel no permite, y su "
                       "encargo debe decirles qué herramientas tienen.")
        heads = Counter()
        for denial in report.denials:
            if denial.readonly:
                continue
            if denial.tool in ("Bash", "PowerShell", "run_command"):
                head = _command_head(denial.detail)
                if head:
                    heads[head] += 1
        reads = sum(1 for d in report.denials if not d.readonly and d.tool in ("Read", "Glob", "Grep", "read_file", "list_dir"))
        if heads:
            common = [f"{head} ({n})" for head, n in heads.most_common(8)]
            out.append(f"{report.name}: comandos denegados a sus autores: {', '.join(common)}. Los que sean de fiar van "
                       "en [agents] author_allowed_tools del perfil, p. ej. "
                       + ", ".join(f'"Bash({h}*)"' for h, _ in heads.most_common(3)) + " (y su forma PowerShell(...)).")
        if reads:
            out.append(f"{report.name}: {reads} lectura(s) denegada(s), casi siempre fuera de la carpeta del agente: "
                       "pasa esos archivos con --context (orq abre su carpeta) o cópialos al proyecto.")
    return out


def render(reports: list[ProjectReport]) -> str:
    active = [r for r in reports if r.runs or r.tickets]
    lines = ["Historial de orq: dónde se frenaron los agentes y dónde se gastó trabajo", ""]
    lines.append(f"{'proyecto':<26}{'ejecuciones':>12}{'con denegación':>16}{'denegaciones':>14}{'tickets':>9}")
    for r in active:
        lines.append(f"{r.name:<26}{r.runs:>12}{r.runs_with_denials:>16}{len(r.denials):>14}{r.tickets:>9}")
    for r in active:
        if not (r.denials or r.findings):
            continue
        lines += ["", f"## {r.name}"]
        if r.denials:
            lines.append("Denegaciones:")
            for d in r.denials[:40]:
                lines.append(f"  {d.ticket:<7} {d.role:<14} {d.engine:<6} {d.tool:<12} {d.detail}")
            if len(r.denials) > 40:
                lines.append(f"  … y {len(r.denials) - 40} más (--json las trae todas)")
        order = ["misma-revision", "research-escritor", "falta-contexto", "bucle", "escalado", "fallido"]
        titles = {"misma-revision": "Revisiones repetidas sin cambios", "research-escritor": "Research que pedía escribir",
                  "falta-contexto": "Archivos de contexto que no estaban", "bucle": "Llamadas repetidas en bucle",
                  "escalado": "Escalados", "fallido": "Fallidos"}
        for kind in order:
            items = [f for f in r.findings if f.kind == kind]
            if items:
                lines.append(f"{titles[kind]}:")
                lines += [f"  {f.ticket:<7} {f.text}" for f in items[:25]]
    tips = suggestions(active)
    if tips:
        lines += ["", "## Sugerencias"] + [f"- {t}" for t in tips]
    return "\n".join(lines) + "\n"


def as_json(reports: list[ProjectReport]) -> str:
    return json.dumps([asdict(r) for r in reports if r.runs or r.tickets], ensure_ascii=False, indent=2)


AUDIT_BRIEF = """Auditoría del propio arnés de orq: qué en orq hace que sus agentes se atasquen, repitan trabajo o gasten de más.

Partida: el informe `{report}` (de `orq doctor --historial`) resume lo que orq registró en todos sus proyectos: herramientas
denegadas a los agentes, revisiones repetidas del mismo commit, research que pedía escribir, contexto que faltaba, bucles,
escalados y fallos. Es la evidencia: parte de ella y de los registros que cita, no de suposiciones.

Qué hacer: para cada patrón que veas en el informe, encuentra en el código de orq (src/orq) la causa que lo permite y
propón el cambio más pequeño que lo evitaría. Revisa en particular, con esta lista:
1. Los permisos que reciben el Maestro, los autores, los revisores y los investigadores de cada motor (adapters/*.py,
   core/scheduler.py) frente a lo que sus encargos les piden hacer.
2. Lo que cada encargo dice al agente sobre sus herramientas y sobre cómo pedir un permiso (core/context.py).
3. Las instrucciones del Maestro sobre qué tipo de ticket elegir (core/maestro.py) frente a los tickets mal elegidos.
4. El bucle de autor y revisión (core/scheduler.py): rondas que no avanzan, revisiones que no aportan, escalados tardíos.
5. Las rutas: carpetas de trabajo, archivos de contexto fuera del proyecto, la carpeta de datos de orq.
Qué queda fuera: no cambies nada; esto es un informe. No propongas reescrituras grandes.

Entrega: una tabla de hallazgos (patrón, evidencia del informe, causa en archivo:línea, cambio propuesto, prioridad),
ordenada por cuánto trabajo o cuántos tokens ahorraría. Termina con «Sin verificar»."""
