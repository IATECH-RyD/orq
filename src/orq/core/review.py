"""Cross-lab review: the independence rule, the verdict shape and the citation check."""

from __future__ import annotations

import time

import bisect
import fnmatch
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .labs import UNKNOWN, lab_name, lab_of, same_lab

VERDICT_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["APPROVE", "REQUEST_CHANGES", "ESCALATE"]},
        "summary": {"type": "string"},
        "criteria": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "criterion": {"type": "string"},
                    "status": {"type": "string", "enum": ["PASS", "FAIL", "NOT_CHECKED"]},
                    "evidence": {"type": "string"},
                },
                "required": ["criterion", "status"],
            },
        },
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "line": {"type": "integer"},
                    "quote": {"type": "string"},
                    "severity": {"type": "string", "enum": ["blocker", "major", "minor"]},
                    "problem": {"type": "string"},
                    "fix": {"type": "string"},
                },
                "required": ["file", "line", "quote", "severity", "problem"],
            },
        },
        "not_checked": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "summary", "findings"],
}


_DECLARE_HINT = ("Si lo conoces, decláralo en la sección [labs] de orq.toml o del config.toml de orq "
                 '(por ejemplo: "{prefix}" = "nombre-del-laboratorio").')


def lab_rule_violation(written_by: str | None, reviewer_model: str) -> str | None:
    """Why this reviewer is not independent of the author, or ``None`` when it is.

    ``None`` with no ``written_by`` only means the rule could not be applied here: the caller
    decides what an undeclared author means (see ``authorship``).
    """
    if not written_by:
        return None
    for role, model in (("revisor", reviewer_model), ("autor", written_by)):
        if lab_of(model) == UNKNOWN:
            return (f"no sé qué laboratorio entrenó al {role} ({model}), así que no puedo garantizar que la revisión "
                    f"sea independiente. " + _DECLARE_HINT.format(prefix=model.split(":")[0].lower()))
    if same_lab(written_by, reviewer_model):
        return (
            f"el revisor ({reviewer_model}) es del mismo laboratorio que el autor ({written_by}): "
            f"{lab_name(lab_of(reviewer_model))}. Elige un modelo de otro laboratorio."
        )
    return None


def commit_text(root: Path, target: str | None, base: str | None = None, path: str | None = None, limit: int = 40) -> str:
    """Messages of the commits under review, read straight from git. Empty when git cannot say."""
    exe = shutil.which("git")
    if not exe:
        return ""
    argv = [exe, "-C", str(root), "log", f"-{limit}", "--format=%B%n"]
    if path:
        argv += [base or "HEAD", "--", path]              # everyone who touched the document
    elif base:
        argv.append(f"{base}..{target or 'HEAD'}")
    else:
        argv[4] = "-1"
        argv.append(target or "HEAD")
    try:
        done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                              creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout if done.returncode == 0 else ""


def authorship(reviewed_model: str | None, reviewer_model: str, signed: dict[str, str]) -> tuple[str | None, str]:
    """Apply the independence rule to a review of something that already exists.

    ``signed`` is what ``labs_signing`` found in the commits. Returns ``(problem, independence)``:
    ``problem`` is why the ticket must be refused, or ``None``; ``independence`` is the sentence
    the verdict carries about how sure orq is that author and reviewer come from different labs.
    """
    reviewer_lab = lab_of(reviewer_model)
    if reviewed_model:
        problem = lab_rule_violation(reviewed_model, reviewer_model)
        return problem, (f"comprobada: escribió {reviewed_model} ({lab_name(lab_of(reviewed_model))}), "
                         f"revisa {reviewer_model} ({lab_name(reviewer_lab)})")
    if reviewer_lab == UNKNOWN:
        return lab_rule_violation(reviewer_model, reviewer_model), "sin comprobar"
    if reviewer_lab in signed:
        return (f"el commit lleva la firma de un modelo de {lab_name(reviewer_lab)} («{signed[reviewer_lab]}») y el revisor "
                f"({reviewer_model}) es de ese mismo laboratorio. Elige un revisor de otro laboratorio, o indica quién lo "
                f"escribió de verdad con --reviewed-model."), "sin comprobar"
    if signed:
        names = ", ".join(lab_name(lab) for lab in signed)
        return None, f"deducida de la firma de los commits ({names}); revisa {reviewer_model} ({lab_name(reviewer_lab)})"
    return None, ("SIN COMPROBAR: nadie declaró qué modelo escribió esto (--reviewed-model) y los commits no llevan firma "
                  "de ningún modelo")


#: an audit by a model of the author's own laboratory (``orq ticket new --mismo-laboratorio``), as it is shown
NOT_INDEPENDENT = "NO independiente (mismo laboratorio)"
#: the only kinds it may be asked for; the --review of an implement or a spike always needs another lab
SAME_LAB_KINDS = ("audit_only", "spec_review")


def same_lab_independence(written_by: str | None, reviewer_model: str, signed: dict[str, str]) -> str:
    """The independence line of a same-lab audit: it is never independent, and it says why and who. It says «del
    mismo laboratorio» only when orq knows they are; after a reassignment, or when nobody knows who wrote it, the
    audit is still marked, but the line does not claim what it cannot tell."""
    reviewer_lab = lab_of(reviewer_model)
    if written_by:
        who = f"escribió {written_by} ({lab_name(lab_of(written_by))})"
        known = UNKNOWN not in (lab_of(written_by), reviewer_lab)
        same = known and same_lab(written_by, reviewer_model)
        apart = " de laboratorios distintos" if known and not same else ""
    elif signed:
        who = "los commits llevan la firma de " + ", ".join(lab_name(lab) for lab in signed)
        same, apart = reviewer_lab != UNKNOWN and reviewer_lab in signed, ""
    else:
        who, same, apart = "no se sabe qué modelo lo escribió", False, ""
    auditor = f"audita {reviewer_model} ({lab_name(reviewer_lab)})"
    if same:
        return f"{NOT_INDEPENDENT}: auditoría del mismo laboratorio pedida con --mismo-laboratorio; {who}, {auditor}"
    return f"NO independiente: auditoría marcada con --mismo-laboratorio; {who}, {auditor}{apart}"


def audit_independence(same_lab: bool, written_by: str | None, reviewer_model: str,
                       signed: dict[str, str]) -> tuple[str | None, str]:
    """``authorship`` for an audit_only or spec_review ticket: a same-lab audit is never refused, and is never
    independent."""
    if same_lab:
        return None, same_lab_independence(written_by, reviewer_model, signed)
    return authorship(written_by, reviewer_model, signed)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


#: letters and digits a quote needs before orq trusts it to find its own line (a quote near the line it gave needs
#: none). Punctuation does not count: ``});`` is everywhere. Measured on orq's own code: a fragment with 8 to 11 of
#: them also turns up exactly once in some unrelated file 7-13% of the time; from 12 on, 1-4%, and it keeps falling.
MIN_RELOCATE = 12


def _places(quote: str, lines: list[str]) -> list[tuple[int, bool]]:
    """The line where each appearance of a normalized quote starts, over the whole file compared as ``_norm`` does, and
    whether it is there in its own right: not as a piece of a longer word or identifier."""

    def word(chars: str) -> bool:
        return chars.isalnum() or chars == "_"

    rows = [(number, clean) for number, line in enumerate(lines, start=1) if (clean := _norm(line))]
    text, starts, size = " ".join(clean for _, clean in rows), [], 0
    for _, clean in rows:
        starts.append(size)
        size += len(clean) + 1
    found, at = [], text.find(quote)
    while at >= 0:
        end = at + len(quote)
        cut = (word(quote[0]) and word(text[at - 1:at])) or (word(quote[-1]) and word(text[end:end + 1]))
        found.append((rows[bisect.bisect_right(starts, at) - 1][0], not cut))
        at = text.find(quote, at + 1)
    return found


def verify_findings(findings: list[dict], snapshot: Path, window: int = 3) -> list[dict]:
    """Check each finding's citation against the files, without any model.

    Adds ``citation`` to every finding: ``ok``, or the reason it does not hold. A quote that is not near the line
    the reviewer gave, but appears exactly once in that file, not as a piece of a longer word, and is long enough
    (``MIN_RELOCATE``), holds too: the text is there and names one place. The line given must at least be one the file
    has. ``line`` is then the real one, and ``line_given`` (only present in that case)
    the reviewer's.
    A finding whose quote cannot be found is not thrown away here; the caller
    decides, but it must never go back to an author as if it were verified.
    """
    checked = []
    for finding in findings:
        item = dict(finding)
        item.pop("line_given", None)            # orq's note, never the reviewer's
        item["citation"], line = _check_one(item, snapshot, window)
        if line is not None and line != item.get("line"):
            item["line_given"], item["line"] = item.get("line"), line
        checked.append(item)
    return checked


def _check_one(finding: dict, snapshot: Path, window: int) -> tuple[str, int | None]:
    """``ok`` or why the citation does not hold; and the line of the quote when it is not where the reviewer said."""
    rel = str(finding.get("file") or "").strip().replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    if not rel:
        return "sin archivo", None
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        return "ruta fuera del repositorio", None
    path = (snapshot / rel)
    try:
        path.resolve().relative_to(snapshot.resolve())
    except ValueError:
        return "ruta fuera del repositorio", None
    if not path.is_file():
        return "el archivo no existe en ese commit", None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "no se pudo leer el archivo", None
    line = int(finding.get("line") or 0)
    if not 1 <= line <= max(len(lines), 1):
        return f"línea {line} fuera de rango (el archivo tiene {len(lines)})", None
    quote = _norm(str(finding.get("quote") or ""))
    if quote:
        lo, hi = max(0, line - 1 - window), min(len(lines), line + window)
        if quote in _norm(" ".join(lines[lo:hi])):
            return "ok", None
    places = _places(quote, lines) if quote else []
    long_enough = sum(c.isalnum() for c in quote) >= MIN_RELOCATE
    if len(places) == 1 and places[0][1] and long_enough:
        return "ok", places[0][0]
    if not quote:
        return "sin cita literal", None
    if not places:
        return "la cita no aparece en el archivo", None
    why = (f"aparece {len(places)} veces" if len(places) > 1 else "es demasiado corta" if not long_enough
           else "solo coincide dentro de una palabra más larga")
    return f"la cita está en la línea {places[0][0]}, no en la {line}; no se recoloca porque {why}", None


def out_of_scope(files: list[str], allowed: list[str], forbidden: list[str]) -> list[str]:
    """Changed files that break the ticket's scope."""
    bad = []
    for name in files:
        posix = name.replace("\\", "/")
        if any(_glob(posix, pattern) for pattern in forbidden):
            bad.append(f"{posix} (ruta prohibida)")
        elif allowed and not any(_glob(posix, pattern) for pattern in allowed):
            bad.append(f"{posix} (fuera de lo permitido)")
    return bad


def _glob(path: str, pattern: str) -> bool:
    pattern = pattern.replace("\\", "/")
    if fnmatch.fnmatchcase(path, pattern):
        return True
    # "dir/**" should match everything below dir, and "**/x" at any depth including the root.
    if pattern.endswith("/**") and (path == pattern[:-3] or path.startswith(pattern[:-2])):
        return True
    if pattern.startswith("**/") and fnmatch.fnmatchcase(path, pattern[3:]):
        return True
    return False


def render_verdict(ticket_title: str, reviewer: str, verdict: dict, checked: list[dict], independence: str = "",
                   marked: bool = False) -> str:
    """Markdown report of a verdict, with the citation check next to each finding. ``marked``: a same-lab audit,
    said next to the verdict so that an APPROVE never reads as an independent approval."""
    ok = [f for f in checked if f.get("citation") == "ok"]
    moved = sum(1 for f in ok if "line_given" in f)
    reviewer_model = reviewer.split(":", 1)[-1].split("@")[0]
    lines = [
        f"# Veredicto: {verdict.get('verdict', '?')}" + (f" · auditoría {NOT_INDEPENDENT}" if marked else ""),
        "",
        f"- Ticket: {ticket_title}",
        f"- Revisor: {reviewer} ({lab_name(lab_of(reviewer_model))})",
        *([f"- Independencia entre laboratorios: {independence}"] if independence else []),
        f"- Hallazgos: {len(checked)}; con cita verificada: {len(ok)}"
        + (f" (con la línea recolocada: {moved})" if moved else "") + f"; con cita que no se sostiene: {len(checked) - len(ok)}",
        "",
        str(verdict.get("summary") or "").strip(),
        "",
    ]
    criteria = verdict.get("criteria") or []
    if criteria:
        lines += ["## Criterios", ""]
        for c in criteria:
            lines.append(f"- **{c.get('status', '?')}** {c.get('criterion', '')}" + (f": {c['evidence']}" if c.get("evidence") else ""))
        lines.append("")
    if checked:
        lines += ["## Hallazgos", ""]
        for i, f in enumerate(checked, start=1):
            mark = "cita verificada" if f.get("citation") == "ok" else f"CITA NO VERIFICADA: {f.get('citation')}"
            if "line_given" in f:
                mark += f"; línea recolocada: el revisor dio la {f['line_given']}"
            lines += [
                f"### {i}. [{f.get('severity', '?')}] {f.get('file')}:{f.get('line')} ({mark})",
                "",
                f"> {str(f.get('quote') or '').strip()}",
                "",
                str(f.get("problem") or "").strip(),
            ]
            if f.get("fix"):
                lines += ["", f"Arreglo propuesto: {str(f['fix']).strip()}"]
            lines.append("")
    not_checked = verdict.get("not_checked") or []
    if not_checked:
        lines += ["## Sin comprobar", ""] + [f"- {x}" for x in not_checked] + [""]
    return "\n".join(lines)


# -- findings that block, and findings set aside ------------------------------------------------------
#
# A minor wording finding could stop the Maestro from integrating a ticket, with a fix it had checked in
# the code; the person ended up integrating what did not need their judgment. Each verdict keeps its findings
# numbered within the round, with their severity; only a blocker or a major still open blocks, and a finding
# can be set aside with its reason (``orq ticket resolve``): a minor by the Maestro, the rest by the person.

BLOCKING = ("blocker", "major")
SEVERITIES = ("blocker", "major", "minor")


def finding_items(findings: list[dict], start: int = 0) -> list[dict]:
    """What a ticket keeps of each finding: its number in the round, severity, place and a short problem."""
    out = []
    for i, f in enumerate(findings):
        severity = str(f.get("severity") or "").lower()
        out.append({"n": start + i + 1, "severity": severity if severity in SEVERITIES else "major",
                    "file": str(f.get("file") or "")[:200], "line": f.get("line"),
                    "problem": " ".join(str(f.get("problem") or "").split())[:240],
                    "citation": str(f.get("citation") or ""),
                    **({"line_given": f["line_given"]} if "line_given" in f else {})})
    return out


def open_items(verdict: dict) -> list[dict]:
    """The findings of a verdict nobody set aside. A verdict saved before findings were kept one by one
    counts as one open major for each finding, as before."""
    items = verdict.get("items")
    if isinstance(items, list):
        return [i for i in items if isinstance(i, dict) and not i.get("resolved")]
    return [{"n": None, "severity": "major"}] * int(verdict.get("findings") or 0)


def blocking(verdict: dict) -> list[dict]:
    return [i for i in open_items(verdict) if i.get("severity") in BLOCKING]


def round_verdicts(verdicts: list[dict], round_no: int | None = None) -> list[dict]:
    """The reviews of one round (the last one by default), without the reviews of assets."""
    reviews = [v for v in verdicts if v.get("mode") != "asset"]
    if round_no is None:
        round_no = max((int(v.get("round") or 0) for v in reviews), default=0)
    return [v for v in reviews if int(v.get("round") or 0) == round_no]


def next_number(verdicts: list[dict], round_no: int) -> int:
    return sum(len(v.get("items") or []) for v in round_verdicts(verdicts, round_no))


class ResolveError(Exception):
    pass


def resolve(verdicts: list[dict], n: int, why: str, by: str, round_no: int | None = None,
            may_block: bool = True) -> dict:
    """Set aside finding ``n`` of a round with its reason. ``may_block``: whoever resolves it may also set
    aside a blocker or a major (the person); the Maestro sets aside only minors."""
    why = " ".join((why or "").split())
    if len(why) < 8:
        raise ResolveError("di por qué no hace falta arreglarlo (--why), con algo que otro pueda comprobar")
    for verdict in round_verdicts(verdicts, round_no):
        for item in verdict.get("items") or []:
            if item.get("n") != n:
                continue
            if item.get("resolved"):
                raise ResolveError(f"el hallazgo {n} ya está resuelto: {item['resolved'].get('why')}")
            if item.get("severity") in BLOCKING and not may_block:
                raise ResolveError(f"el hallazgo {n} es {item.get('severity')}: lo da por resuelto la persona, no el "
                                   f"Maestro. Enséñaselo con tu motivo, o devuélvelo al autor con una nota")
            item["resolved"] = {"why": why[:600], "by": by, "ts": time.time()}
            return item
    raise ResolveError(f"no hay hallazgo {n} en esa ronda: `orq ticket show` los numera")


def blocking_by_round(verdicts: list[dict]) -> list[int]:
    """How many blockers and majors with a verified citation each round's reviews found, round 0 first."""
    reviews = [v for v in verdicts if v.get("mode") != "asset"]
    last = max((int(v.get("round") or 0) for v in reviews), default=-1)
    out = []
    for r in range(last + 1):
        count = 0
        for v in round_verdicts(reviews, r):
            items = v.get("items")
            if isinstance(items, list):
                count += sum(1 for i in items if i.get("severity") in BLOCKING and i.get("citation") in ("ok", ""))
            else:
                count += int(v.get("findings") or 0)
        out.append(count)
    return out


def stalled(counts: list[int]) -> bool:
    """Two rounds in a row that did not lower the blocking findings (each round finds as many new ones)."""
    return len(counts) >= 3 and counts[-3] <= counts[-2] <= counts[-1] and counts[-1] > 0
