"""What the gates proved, for the reviewer: results, not the author's claims.

A reviewer used to work almost blind of evidence: it did not see the gates' results and cannot run anything,
so many of its criteria came out NOT_CHECKED, although orq already had the tests' XML. Now each gate pass
leaves, per gate: whether it passed, how long it took, the test totals found in its output or in the
NUnit/JUnit XML it wrote, and the end of its log when it failed. The reviewer reads it in
``.orq/PRUEBAS.md`` next to the patch, and still never the author's report: blind to what the author says,
not to what the tests showed.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from xml.etree import ElementTree

#: test totals as tools print them: NUnit / Unity's JSON, pytest, dotnet, jest...
_TOTALS = [
    re.compile(r'"(?P<k>total|passed|failed|skipped|inconclusive)"\s*:\s*(?P<v>\d+)', re.IGNORECASE),
    re.compile(r"\b(?P<k>Passed|Failed|Skipped|Total)\s*[:=]\s*(?P<v>\d+)", re.IGNORECASE),
]
_PYTEST = re.compile(r"(?P<v>\d+) (?P<k>passed|failed|skipped|errors?)\b")
MAX_XML = 40


def totals_in_text(text: str) -> dict[str, int]:
    found: dict[str, int] = {}
    for pattern in _TOTALS:
        for m in pattern.finditer(text or ""):
            found[m["k"].lower()] = int(m["v"])
    if not found:
        for m in _PYTEST.finditer(text or ""):
            key = "failed" if m["k"].startswith("error") else m["k"]
            found[key] = found.get(key, 0) + int(m["v"])
    return found


def totals_in_xml(path: Path) -> tuple[dict[str, int], list[str]]:
    """Totals of an NUnit 3 (``test-run``) or JUnit (``testsuite(s)``) file, and the names of what failed."""
    try:
        root = ElementTree.parse(path).getroot()
    except (ElementTree.ParseError, OSError):
        return {}, []
    failed: list[str] = []
    if root.tag == "test-run":
        out = {k: int(root.get(k) or 0) for k in ("total", "passed", "failed", "skipped", "inconclusive") if root.get(k)}
        for case in root.iter("test-case"):
            if (case.get("result") or "").lower() == "failed":
                failed.append(case.get("fullname") or case.get("name") or "?")
        return out, failed
    if root.tag in ("testsuites", "testsuite"):
        suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
        total = sum(int(s.get("tests") or 0) for s in suites)
        bad = sum(int(s.get("failures") or 0) + int(s.get("errors") or 0) for s in suites)
        skipped = sum(int(s.get("skipped") or 0) for s in suites)
        for case in root.iter("testcase"):
            if case.find("failure") is not None or case.find("error") is not None:
                failed.append(f"{case.get('classname') or ''}.{case.get('name') or ''}".strip("."))
        return {"total": total, "failed": bad, "skipped": skipped, "passed": max(total - bad - skipped, 0)}, failed
    return {}, []


def new_xml(folder: Path, since: float) -> list[Path]:
    """Test result files a gate wrote in the ticket's folder while it ran."""
    out = []
    for path in folder.rglob("*.xml"):
        try:
            inner = path.relative_to(folder).parts
        except ValueError:
            continue
        if any(part in (".git", "Library", "node_modules", "Temp", "obj") for part in inner):
            continue
        try:
            if path.stat().st_mtime < since:
                continue
            head = path.read_text(encoding="utf-8", errors="replace")[:600]
        except OSError:
            continue
        if "<test-run" in head or "<testsuite" in head:
            out.append(path)
        if len(out) >= MAX_XML:
            break
    return out


def record(name: str, code: int, seconds: float, log_text: str, folder: Path, started: float, ok: bool) -> dict:
    """What one gate run proved."""
    item: dict = {"gate": name, "ok": ok, "code": code, "seconds": round(seconds, 1),
                  "totals": totals_in_text(log_text), "xml": [], "failed": []}
    for path in new_xml(folder, started):
        totals, failed = totals_in_xml(path)
        if totals:
            try:
                where = path.relative_to(folder).as_posix()
            except ValueError:
                where = path.name
            item["xml"].append({"file": where, **totals})
            item["failed"] += failed[:20]
    if not ok:
        item["tail"] = "\n".join((log_text or "").splitlines()[-40:])
    return item


def _retried(retry: dict) -> list[str]:
    """A gate that failed and was run again with its ``retry_cmd`` (core/reintento.py): what failed the first time,
    and with what it was repeated, so that the reviewer can tell what the retry proves."""
    if retry.get("refused"):
        lines = [f"- **Ningún reintento cuenta**: {retry['refused']}; lo que cuenta es el fallo del primer intento."]
    else:
        lines = [f"- **Hubo un reintento**: el primer intento falló (código {retry.get('code')}, "
                 f"{retry.get('seconds', 0):g} s) y orq ejecutó una vez, sin modelo, `{retry.get('command')}`. Lo que "
                 f"sigue a este bloque (totales, archivos) es del reintento, que puede no haber repetido la batería "
                 f"entera."]
    if retry.get("failed"):
        lines.append("- Falló la primera vez: " + "; ".join(retry["failed"]))
    if retry.get("totals"):
        lines.append("- Totales del primer intento: " + ", ".join(f"{k} {v}" for k, v in retry["totals"].items()))
    if retry.get("tail"):
        lines += ["", "Final de la salida del primer intento:", "```",
                  "\n".join(retry["tail"].splitlines()[-30:]), "```"]
    return lines


def render(items: list[dict], skipped: list[str]) -> str:
    """``.orq/PRUEBAS.md``: what the reviewer reads."""
    lines = ["# Lo que comprobaron las compuertas", "",
             "Resultados de las compuertas de orq sobre este mismo commit, antes de tu revisión. No es el informe del "
             "autor: son las salidas de los programas. Úsalos para los criterios que piden una prueba; lo que aquí no "
             "esté, sigue siendo `not_checked`.", ""]
    if not items and not skipped:
        lines.append("No corrió ninguna compuerta sobre este cambio.")
    for item in items:
        retry = item.get("retry")
        mark = "pasó" if item["ok"] else f"FALLÓ (código {item['code']})"
        if retry and retry.get("refused"):
            mark += " (sin reintento que valga)"
        elif retry:
            mark += " (inestable: pasó al reintentarla)" if item["ok"] else " (también al reintentarla)"
        lines.append(f"## {item['gate']}: {mark}, {item['seconds']:g} s")
        if retry:
            lines += _retried(retry)
        if item.get("reused"):
            # core/reuso.py: it passed on this same tree a moment ago, and that pass is what it shows
            lines.append(f"- No se repitió: {item['reused']}. Lo de abajo es lo que probó entonces.")
        if item.get("totals"):
            lines.append("- Totales en su salida: " + ", ".join(f"{k} {v}" for k, v in item["totals"].items()))
        for xml in item.get("xml") or []:
            numbers = ", ".join(f"{k} {v}" for k, v in xml.items() if k != "file")
            lines.append(f"- `{xml['file']}`: {numbers}")
        if item.get("failed"):
            lines.append("- Pruebas que fallaron: " + "; ".join(item["failed"][:20]))
        if item.get("tail"):
            lines += ["", "Final de su salida:", "```", item["tail"], "```"]
        lines.append("")
    if skipped:
        lines.append("No aplicaban a este cambio (no toca lo que miran): " + ", ".join(skipped) + ".")
    lines.append(f"\n_{time.strftime('%Y-%m-%d %H:%M')}_")
    return "\n".join(lines).rstrip() + "\n"
