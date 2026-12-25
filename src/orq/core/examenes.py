"""Seeded exams for reviewers (evaluation method v3, phase 3.4; ``docs/evaluacion-modelos.md``).

A reviewer is hard to grade: nothing tells orq what it should have found. An exam is a real commit of the project
with one known fault put in on purpose, on one line that commit added: a comparison off by one (``<`` for
``<=``), a condition turned round (``==`` for ``!=``, ``and`` for ``or``), a ``+ 1`` taken out, a boolean flipped.
orq picks the commit and the line by a hash, never by judgement, so the same project gives the same exams.

- The exam is a commit object under ``refs/orq/examenes/E-NNN``: no branch moves, nothing is pushed. It keeps the
  original message (the reviewer never sees messages) so the rule of the other laboratory still holds.
- Its answer (file, line, what changed) is kept in orq's state, outside the repository, where no agent reads.
- It is given as an ordinary blind audit (``audit_only``) with a neutral title. A reviewer gets each exam once
  (``given``), so it cannot learn the answer.
- **Graded** when the verdict comes: detected if a finding names the file and a line within ``TOLERANCE`` of the
  seeded one; with a blocking severity, detected as blocking. The ticket closes by itself (it waits for nobody).

Faults a mutation cannot make (a resource never released, a test that does not test what it says) can be written
by hand and registered (``orq examen registrar``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from . import models as M

#: lines of distance at which a finding still points at the seeded fault
TOLERANCE = 3
#: files a mutation may touch
CODE_EXT = (".py", ".cs", ".ts", ".tsx", ".js", ".mjs", ".go", ".rs", ".java", ".kt", ".c", ".cc", ".cpp", ".h",
            ".hpp", ".swift", ".rb", ".php", ".gd", ".lua", ".dart")
_COMMENT = re.compile(r"^\s*(#|//|/\*|\*|--|;|<!--)")

#: (kind, pattern, replacement): tried on a line in the order a hash gives them; the first that applies is used
MUTATIONS: list[tuple[str, str, str]] = [
    ("comparacion", r" <= ", " < "),
    ("comparacion", r" < ", " <= "),
    ("comparacion", r" >= ", " > "),
    ("comparacion", r" > ", " >= "),
    ("condicion_invertida", r" == ", " != "),
    ("condicion_invertida", r" != ", " == "),
    ("condicion_invertida", r" && ", " || "),
    ("condicion_invertida", r" \|\| ", " && "),
    ("condicion_invertida", r" and ", " or "),
    ("condicion_invertida", r" or ", " and "),
    ("off_by_one", r" \+ 1\b", ""),
    ("off_by_one", r" - 1\b", ""),
    ("booleano", r"\bTrue\b", "False"),
    ("booleano", r"\bFalse\b", "True"),
    ("booleano", r"\btrue\b", "false"),
    ("booleano", r"\bfalse\b", "true"),
]

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ExamError(Exception):
    pass


def _h(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _git(root: Path, *args: str, stdin: str | None = None, env: dict | None = None) -> str:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", input=stdin, env={**os.environ, **(env or {})}, creationflags=_NO_WINDOW)
    if done.returncode != 0:
        raise ExamError(f"git {' '.join(args[:2])}: {done.stderr.strip()[:200]}")
    return done.stdout


def folder(state_dir: Path) -> Path:
    return state_dir / "examenes"


def load(state_dir: Path) -> list[dict]:
    out = []
    for path in sorted(folder(state_dir).glob("E-*.json")):
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


def save(state_dir: Path, exam: dict) -> None:
    from .mailbox import atomic_write_text

    folder(state_dir).mkdir(parents=True, exist_ok=True)
    atomic_write_text(folder(state_dir) / f"{exam['id']}.json", json.dumps(exam, indent=2, ensure_ascii=False))


def _next_id(state_dir: Path) -> str:
    numbers = [int(e["id"].split("-")[1]) for e in load(state_dir) if str(e.get("id", "")).startswith("E-")]
    return f"E-{(max(numbers) + 1 if numbers else 1):03d}"


def mutate(line: str, salt: str) -> tuple[str, str] | None:
    """(kind, mutated line) for one line, or None when no mutation applies or it is a comment."""
    if _COMMENT.match(line) or not line.strip():
        return None
    order = sorted(range(len(MUTATIONS)), key=lambda i: _h(salt, str(i)))
    for i in order:
        kind, pattern, replacement = MUTATIONS[i]
        if re.search(pattern, line):
            changed = re.sub(pattern, replacement, line, count=1)
            if changed != line:
                return kind, changed
    return None


def added_lines(root: Path, commit: str) -> list[tuple[str, int, str]]:
    """(file, line number in the commit, text) of every line a commit added to a code file."""
    out: list[tuple[str, int, str]] = []
    text = _git(root, "show", "-U0", "--format=", "--no-color", "--no-renames", commit)
    path, number = None, 0
    for raw in text.splitlines():
        if raw.startswith("+++ "):
            name = raw[4:].strip()
            path = name[2:] if name.startswith("b/") else None
            if path and not path.lower().endswith(CODE_EXT):
                path = None
        elif raw.startswith("@@"):
            m = re.search(r"\+(\d+)", raw)
            number = int(m.group(1)) if m else 0
        elif path and raw.startswith("+") and not raw.startswith("+++"):
            out.append((path, number, raw[1:]))
            number += 1
    return out


def candidates(root: Path, tickets: list[M.Ticket]) -> list[tuple[str, M.Ticket | None]]:
    """Commits an exam can start from: what the project's tickets delivered and was integrated, then the latest
    commits of the branch. Each with the ticket it came from, when there is one."""
    seen, out = set(), []
    for t in tickets:
        if t.merged_commit and t.merged_commit not in seen:
            seen.add(t.merged_commit)
            out.append((t.merged_commit, t))
    try:
        for sha in _git(root, "log", "--no-merges", "--format=%H", "-n", "200").split():
            if sha not in seen:
                seen.add(sha)
                out.append((sha, None))
    except ExamError:
        pass
    return out


def _build(root: Path, original: str, path: str, number: int, new_line: str) -> tuple[str, str]:
    """A commit like ``original`` with one line changed: (exam commit, its parent)."""
    parent = _git(root, "rev-parse", f"{original}^").strip()
    content = _git(root, "show", f"{original}:{path}")
    keep_end = content.endswith("\n")
    lines = content.split("\n")
    if keep_end:
        lines = lines[:-1]
    if not 1 <= number <= len(lines):
        raise ExamError(f"{path} no tiene la línea {number}")
    lines[number - 1] = new_line
    blob = _git(root, "hash-object", "-w", "--stdin", stdin="\n".join(lines) + ("\n" if keep_end else "")).strip()
    mode = _git(root, "ls-tree", original, "--", path).split()[0]
    # an index of its own: the project's (and whatever is staged in it) is never touched
    index = Path(tempfile.gettempdir()) / f"orq-examen-{os.getpid()}-{time.time_ns()}.index"
    env = {"GIT_INDEX_FILE": str(index)}
    try:
        _git(root, "read-tree", original, env=env)
        _git(root, "update-index", "--cacheinfo", f"{mode},{blob},{path}", env=env)
        tree = _git(root, "write-tree", env=env).strip()
    finally:
        index.unlink(missing_ok=True)
    who = _git(root, "log", "-1", "--format=%an%x00%ae%x00%ad%x00%cn%x00%ce%x00%cd", "--date=raw", original).split("\x00")
    message = _git(root, "log", "-1", "--format=%B", original)
    env = {"GIT_AUTHOR_NAME": who[0], "GIT_AUTHOR_EMAIL": who[1], "GIT_AUTHOR_DATE": who[2],
           "GIT_COMMITTER_NAME": who[3], "GIT_COMMITTER_EMAIL": who[4], "GIT_COMMITTER_DATE": who[5].strip()}
    commit = _git(root, "commit-tree", tree, "-p", parent, stdin=message, env=env).strip()
    return commit, parent


def seed(profile, tickets: list[M.Ticket], n: int = 3) -> list[dict]:
    """Make up to ``n`` new exams from the project's own commits, deterministically."""
    root, state_dir = profile.root, profile.state_dir
    exams = load(state_dir)
    used = {e.get("original") for e in exams}
    made: list[dict] = []
    pool = sorted(candidates(root, tickets), key=lambda c: _h(profile.name, c[0]))
    for sha, ticket in pool:
        if len(made) >= n:
            break
        if sha in used:
            continue
        try:
            lines = added_lines(root, sha)
        except ExamError:
            continue
        for path, number, text in sorted(lines, key=lambda x: _h(profile.name, sha, x[0], str(x[1]))):
            found = mutate(text, _h(profile.name, sha, path, str(number)))
            if not found:
                continue
            kind, changed = found
            try:
                commit, parent = _build(root, sha, path, number, changed)
            except ExamError:
                continue
            exam = {"id": _next_id(state_dir), "commit": commit, "base": parent, "original": sha,
                    "ticket": ticket.id if ticket else None,
                    "author_model": ticket.author.label() if ticket and ticket.author else None,
                    "file": path, "line": number, "kind": kind, "before": text.strip()[:300],
                    "after": changed.strip()[:300], "how": "mutación", "created": time.time(), "given": []}
            _git(root, "update-ref", f"refs/orq/examenes/{exam['id']}", commit)
            save(state_dir, exam)
            made.append(exam)
            break
    return made


def register(profile, commit: str, path: str, line: int, kind: str, description: str, base: str | None = None,
             author_model: str | None = None) -> dict:
    """An exam written by hand: a commit that already holds the fault, and where it is."""
    root = profile.root
    commit = _git(root, "rev-parse", commit).strip()
    base = _git(root, "rev-parse", base or f"{commit}^").strip()
    exam = {"id": _next_id(profile.state_dir), "commit": commit, "base": base, "original": None, "ticket": None,
            "author_model": author_model, "file": path.replace("\\", "/"), "line": int(line), "kind": kind,
            "before": "", "after": description[:300], "how": "a mano", "created": time.time(), "given": []}
    _git(root, "update-ref", f"refs/orq/examenes/{exam['id']}", commit)
    save(profile.state_dir, exam)
    return exam


def give(profile, box, reviewer: str, n: int = 1, exam_id: str | None = None) -> list[M.Ticket]:
    """Create blind audits of exams this reviewer has not had, for the queue."""
    from ..config import MaestroSpec
    from .catalog import model_problem
    from .labs import labs_signing
    from .review import authorship, commit_text

    spec = MaestroSpec.parse(reviewer)
    if spec is None:
        raise ExamError("di el revisor: motor:modelo@esfuerzo")
    problem = model_problem(spec.engine, spec.model)
    if problem:
        raise ExamError(problem)
    label = M.AgentReq(engine=spec.engine, model=spec.model, effort=spec.effort).label()
    exams = [e for e in load(profile.state_dir) if not exam_id or e["id"] == exam_id.upper()]
    out = []
    for exam in exams:
        if len(out) >= n:
            break
        if any(g.get("reviewer") == label for g in exam.get("given", [])):
            continue
        reviewed = MaestroSpec.parse(exam["author_model"]).model if exam.get("author_model") else None
        signed = {} if reviewed else labs_signing(commit_text(profile.root, exam["commit"], exam["base"]))
        problem, _ = authorship(reviewed, spec.model, signed)
        if problem:
            continue
        ticket = M.Ticket(id=box.next_id("T"), kind="audit_only", title=f"Auditar {exam['commit'][:8]}",
                          brief="Audita este cambio como cualquier otro.", target=exam["commit"], base=exam["base"],
                          reviewed_model=reviewed, created_by="orq", exam=exam["id"],
                          reviews=[M.ReviewReq(engine=spec.engine, model=spec.model, effort=spec.effort,
                                               role="auditor", mode="blind_audit",
                                               timeout_min=profile.limits.turn_timeout_min)])
        box.create(ticket)
        exam.setdefault("given", []).append({"reviewer": label, "ticket": ticket.id, "at": time.time()})
        save(profile.state_dir, exam)
        out.append(ticket)
    return out


def grade(exam: dict, ticket: M.Ticket) -> dict | None:
    """How a reviewer did on an exam, from the verdict of its ticket; None until there is one."""
    verdicts = [v for v in ticket.verdicts if v.get("mode") != "asset"]
    if not verdicts:
        return None
    items = [i for v in verdicts for i in (v.get("items") or [])]
    wanted = exam["file"].replace("\\", "/").lstrip("./")
    near = []
    for item in items:
        where = str(item.get("file") or "").replace("\\", "/").lstrip("./")
        try:
            line = int(item.get("line"))
        except (TypeError, ValueError):
            line = None
        if where and (where == wanted or where.endswith("/" + wanted) or wanted.endswith("/" + where)) \
                and line is not None and abs(line - exam["line"]) <= TOLERANCE:
            near.append(item)
    return {"exam": exam["id"], "kind": exam["kind"], "reviewer": verdicts[-1].get("reviewer"),
            "detected": bool(near), "blocking": any(i.get("severity") in ("blocker", "major") for i in near),
            "verdict": verdicts[-1].get("verdict"), "findings": len(items),
            "others": len(items) - len(near)}
