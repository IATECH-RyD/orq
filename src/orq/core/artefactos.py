"""Artefacts: everything left for the person to read or look at, in one place.

Two origins share it. What a ticket delivers (reports, verdicts, attachments) lives where it always did
(``core/deliveries.py``). What the Maestro, or the person, leaves for the person to read (an implementation
plan, a preview, a document to confirm) is *published* with ``orq artefacto add``: orq keeps a copy, a
snapshot, so what the person reads does not change when the original does.

On disk, under the session's deliveries folder::

    deliveries/maestro/A-001.json     its record: title, note, who, when, conversation, version, files
    deliveries/maestro/A-001/...      the copied files
    deliveries/maestro/.ultimo        the last id given: an id is never given twice, not even after removing
    deliveries/maestro/.publicando/   held while one publishes (two at once would both be v01)

The record is written last: a publication half copied is never listed. Publishing again under the same
title (compared without accents, case or punctuation) is a new version (v02, v03…) with its own id; the
earlier ones stay.

``index`` is the one list of every artefact of the session, tickets and Maestro, a row per file, the most
recent first: ``orq artefacto lista`` prints it and the phone receives it (``rc/bridge.py``).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import deliveries
from .worktrees import is_link

#: one publication, all its files together: what a phone still opens comfortably (it opens up to 256 MB in
#: memory, protocol §6) and what is reasonable to copy into orq's state
MAX_BYTES = 100 * 1024 * 1024
#: files in one publication (a folder with a page and its images is fine; a whole tree is not a document)
MAX_FILES = 200
MAX_TITLE = 160
MAX_NOTE = 2000

_ID = re.compile(r"^A-(\d{3,})$")
_VERSIONED = re.compile(r"^(.*?)\s*[·\-–—,]?\s*v(\d{1,3})$", re.IGNORECASE)


class ArtefactError(ValueError):
    """Why something cannot be published, found or removed, written for the person."""


@dataclass
class Artefact:
    id: str
    title: str
    version: int
    note: str = ""
    by: str = "maestro"
    created: float = field(default_factory=time.time)
    conversation: str = ""
    #: ``[{"name": "maestro/A-001/plan.md", "bytes": 1234, "source": "docs/plan.md"}]``: the first is the main one
    files: list[dict] = field(default_factory=list)

    @property
    def label(self) -> str:
        """``Plan de implementación v01``: how the person and the Maestro name it."""
        return f"{self.title} v{self.version:02d}"

    @property
    def main(self) -> str:
        return self.files[0]["name"] if self.files else ""


# -- names and search ---------------------------------------------------------------------------------------

def fold(text: str) -> str:
    """``Plan de Implementación_v01`` → ``plan de implementacion v01``: no accents, no case, words only. Words of
    any script (``計画``, ``привет``), as the phone's search does (relay/web/artefactos.js)."""
    plain = unicodedata.normalize("NFKD", str(text or ""))
    plain = "".join(ch for ch in plain if not unicodedata.combining(ch)).casefold()
    return " ".join(re.split(r"[\W_]+", plain)).strip()


def matches(query: str, *fields: str) -> bool:
    """Whether every word of ``query`` is in one of ``fields`` (folded): «guia estilo» finds
    ``guia_de-estilo-preview.html``."""
    words = fold(query).split()
    if not words:
        return True
    hay = " ".join(fold(f) for f in fields if f)
    return all(word in hay for word in words)


# -- where they live ---------------------------------------------------------------------------------------

def folder(state_dir: Path) -> Path:
    return deliveries.folder(state_dir) / "maestro"


def _record(state_dir: Path, artefact_id: str) -> Path:
    return folder(state_dir) / f"{artefact_id}.json"


#: reading a record just written can be refused for a moment on Windows (an antivirus or the indexer holding it
#: open): tried this many times, with a short wait, before taking it as unreadable
READ_TRIES = 5


def _read(path: Path) -> str:
    for attempt in range(READ_TRIES):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if attempt == READ_TRIES - 1:
                raise
            time.sleep(0.03 * (attempt + 1))
    raise AssertionError("unreachable")


def _load(path: Path) -> Artefact | None:
    """The record, or None when it is missing or not a record. A refusal to read it that lasts is also None:
    one that passes (``READ_TRIES``) does not make a publication drop silently out of the index."""
    try:
        data = json.loads(_read(path))
        return Artefact(id=str(data["id"]), title=str(data["title"]), version=int(data["version"]),
                        note=str(data.get("note") or ""), by=str(data.get("by") or ""),
                        created=float(data.get("created") or 0), conversation=str(data.get("conversation") or ""),
                        files=[dict(f) for f in data.get("files") or [] if isinstance(f, dict) and f.get("name")])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def published(state_dir: Path) -> list[Artefact]:
    """Every publication, the most recent first."""
    base = folder(state_dir)
    if not base.is_dir():
        return []
    found = [a for p in base.glob("A-*.json") if _ID.match(p.stem) and (a := _load(p)) is not None and a.id == p.stem]
    return sorted(found, key=lambda a: (a.created, a.id), reverse=True)


def get(state_dir: Path, artefact_id: str) -> Artefact | None:
    artefact_id = str(artefact_id or "").strip().upper()
    if not _ID.match(artefact_id):
        return None
    found = _load(_record(state_dir, artefact_id))
    return found if found is not None and found.id == artefact_id else None


def find(state_dir: Path, what: str) -> Artefact:
    """By id (``A-003``), by its label (``Plan de implementación v01``) or by title (its latest version)."""
    what = " ".join(str(what or "").split())
    if not what:
        raise ArtefactError("di qué artefacto: su id (A-001) o su título")
    if len(what) > MAX_TITLE + 16:          # no title is that long (and the patterns below stay short)
        raise ArtefactError(f"no hay ningún artefacto con un título tan largo ({len(what)} caracteres).")
    by_id = get(state_dir, what)
    if by_id is not None:
        return by_id
    every = published(state_dir)
    wanted = fold(what)
    for artefact in every:
        if fold(artefact.label) == wanted:
            return artefact
    same = [a for a in every if fold(a.title) == wanted]
    if same:
        return max(same, key=lambda a: a.version)
    versioned = _VERSIONED.match(what)
    if versioned:
        for artefact in every:
            if fold(artefact.title) == fold(versioned.group(1)) and artefact.version == int(versioned.group(2)):
                return artefact
    near = [a.label for a in every if matches(what, a.title)][:5]
    hint = f" ¿Quizá {', '.join(f'«{n}»' for n in near)}?" if near else " `orq artefacto lista` los enseña."
    raise ArtefactError(f"no hay ningún artefacto «{what}».{hint}")


def files_of(state_dir: Path, artefact: Artefact) -> list[Path]:
    """The copied files of a publication that are still there, as real files inside its folder."""
    base = deliveries.folder(state_dir).resolve()
    own = (folder(state_dir) / artefact.id).resolve()
    out = []
    for item in artefact.files:
        path = deliveries.folder(state_dir) / item["name"]
        try:
            real = path.resolve()
        except OSError:
            continue
        if path.is_file() and not path.is_symlink() and own in real.parents and base in real.parents:
            out.append(path)
    return out


# -- publishing ---------------------------------------------------------------------------------------------

def _inside(base: Path, path: Path) -> bool:
    return path == base or base in path.parents


def _forbidden(rel: str, never_read: list[str]) -> str | None:
    from .review import _glob

    rel = rel.replace("\\", "/").lower()               # `.ENV` and `Clave.PEM` are what `.env*` and `*.pem` mean
    for pattern in never_read:
        lowered = pattern.lower()
        if _glob(rel, lowered) or _glob(rel.rsplit("/", 1)[-1], lowered):
            return pattern
    return None


def _gather(paths: list[str | Path], root: Path, state_dir: Path, never_read: list[str],
            cwd: Path) -> list[tuple[Path, str, str]]:
    """``(file, name in the publication, where it came from)`` for each file given, or why not."""
    roots = [(root.resolve(), "proyecto"), (state_dir.resolve(), "estado")]
    out: list[tuple[Path, str, str]] = []
    for given in paths:
        raw = Path(given)
        path = raw if raw.is_absolute() else cwd / raw
        try:
            real = path.resolve(strict=True)
        except (OSError, RuntimeError):
            raise ArtefactError(f"no existe: {given}") from None
        base = next((b for b, _ in roots if _inside(b, real)), None)
        if base is None:
            raise ArtefactError(f"{given} está fuera de la carpeta del proyecto y de la de orq: solo se publica "
                                f"lo que está dentro de una de las dos.")
        rel = real.relative_to(base).as_posix() if real != base else ""
        if ".git" in (part.lower() for part in Path(rel).parts):
            raise ArtefactError(f"{given} está dentro de .git: su configuración puede llevar credenciales; no se publica.")
        if rel and (pattern := _forbidden(rel, never_read)):
            raise ArtefactError(f"{given} es de lo que el proyecto marca como de no leer ({pattern}): no se publica.")
        if real.is_file():
            out.append((real, real.name, rel or real.name))
            continue
        if not real.is_dir():
            raise ArtefactError(f"{given} no es un archivo ni una carpeta.")
        for current, dirs, files in os.walk(real, followlinks=False):
            here = Path(current)
            dirs[:] = sorted(d for d in dirs if d.lower() != ".git")
            for name in dirs:
                # a symbolic link or a Windows junction (which os.walk would follow): what it points to is elsewhere
                if is_link(here / name):
                    inner = (here / name).relative_to(real).as_posix()
                    raise ArtefactError(f"{given}/{inner} es un enlace: no se publica lo que apunta a otra parte.")
            for name in sorted(files):
                item = here / name
                inner = item.relative_to(real).as_posix()
                try:
                    where = item.resolve(strict=True)
                except (OSError, RuntimeError):
                    raise ArtefactError(f"{given}/{inner} ya no está (¿lo movió o borró algo mientras se publicaba?): "
                                        f"vuelve a probar.") from None
                if is_link(item) or not _inside(real, where):
                    raise ArtefactError(f"{given}/{inner} es un enlace: no se publica lo que apunta a otra parte.")
                full_rel = f"{rel}/{inner}" if rel else inner
                if pattern := _forbidden(full_rel, never_read):
                    raise ArtefactError(f"{given}/{inner} es de lo que el proyecto marca como de no leer ({pattern}): "
                                        f"no se publica.")
                out.append((item, f"{real.name}/{inner}", full_rel))
            if len(out) > MAX_FILES:
                break
    if not out:
        raise ArtefactError("no hay ningún archivo que publicar.")
    if len(out) > MAX_FILES:
        raise ArtefactError(f"son más de {MAX_FILES} archivos: publica el documento y lo que necesita, no una carpeta entera.")
    total = 0
    for path, name, _ in out:
        try:
            total += path.stat().st_size
        except OSError:
            raise ArtefactError(f"{name} ya no está (¿lo movió o borró algo mientras se publicaba?): vuelve a probar.") from None
    if total > MAX_BYTES:
        raise ArtefactError(f"ocupa {total / 1048576:.0f} MB y el tope es {MAX_BYTES // 1048576} MB por publicación: "
                            f"publica algo más pequeño (un extracto, una captura, un vídeo más corto).")
    return out


def _counter(state_dir: Path) -> Path:
    return folder(state_dir) / ".ultimo"


def _next_id(state_dir: Path) -> int:
    """One more than any id ever given: the counter keeps the ones whose publication was taken away."""
    base = folder(state_dir)
    numbers = [int(m.group(1)) for p in base.iterdir() if (m := _ID.match(p.stem))] if base.is_dir() else []
    try:
        numbers.append(int(_counter(state_dir).read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        pass
    return max(numbers, default=0) + 1


#: how long one waits for another publication to finish, and when a lock left behind no longer counts
LOCK_WAIT_S = 120.0
LOCK_STALE_S = 900.0


@contextmanager
def _publishing(state_dir: Path):
    """One publication at a time in a session: the version and the id are decided and kept while holding it."""
    from .lock import pid_alive

    held = folder(state_dir) / ".publicando"
    held.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            held.mkdir()
            break
        except FileExistsError:
            try:
                owner = int((held / "pid").read_text(encoding="utf-8").strip() or 0)
            except (OSError, ValueError):
                owner = 0
            try:
                age = time.time() - held.stat().st_mtime
            except OSError:
                continue                                   # it was just let go
            if age > LOCK_STALE_S or (owner and not pid_alive(owner)):
                shutil.rmtree(held, ignore_errors=True)    # left behind by one that died
                continue
            if time.monotonic() > deadline:
                raise ArtefactError("otra publicación sigue en curso: prueba otra vez en un momento.") from None
            time.sleep(0.05)
    try:
        (held / "pid").write_text(str(os.getpid()), encoding="utf-8")
        yield
    finally:
        shutil.rmtree(held, ignore_errors=True)


def publish(state_dir: Path, root: Path, paths: list[str | Path], title: str, *, note: str = "", by: str = "maestro",
            conversation: str = "", never_read: list[str] | None = None, cwd: Path | None = None) -> Artefact:
    """Copy ``paths`` (files or folders) as a new publication and return it."""
    title = " ".join(str(title or "").split())
    if not title:
        raise ArtefactError("falta el título (--titulo): es el nombre con el que la persona lo busca.")
    if len(title) > MAX_TITLE:
        raise ArtefactError(f"el título pasa de {MAX_TITLE} caracteres: dilo más corto y lo demás en --nota.")
    note = str(note or "").strip()
    if len(note) > MAX_NOTE:
        raise ArtefactError(f"la nota pasa de {MAX_NOTE} caracteres: lo largo va en el propio documento.")
    found = _gather(paths, root, state_dir, list(never_read or []), (cwd or Path.cwd()))
    with _publishing(state_dir):
        return _publish_held(state_dir, found, title, note, by, conversation)


def _publish_held(state_dir: Path, found: list[tuple[Path, str, str]], title: str, note: str, by: str,
                  conversation: str) -> Artefact:
    from .mailbox import atomic_write_text

    earlier = [a for a in published(state_dir) if fold(a.title) == fold(title)]
    if earlier:                         # a new version keeps the name its series already has
        title = max(earlier, key=lambda a: a.version).title
    version = 1 + max((a.version for a in earlier), default=0)
    base = folder(state_dir)
    base.mkdir(parents=True, exist_ok=True)
    number = _next_id(state_dir)
    while True:                         # the folder is the claim (and an orq without the lock, older, too)
        own = base / f"A-{number:03d}"
        try:
            own.mkdir()
            break
        except FileExistsError:
            number += 1
    atomic_write_text(_counter(state_dir), str(number))
    artefact = Artefact(id=own.name, title=title, version=version, note=note, by=by, conversation=conversation)
    taken: set[str] = set()
    try:
        for source, name, origin in found:
            name = _unique(name, taken)
            target = own / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            artefact.files.append({"name": f"maestro/{own.name}/{name}", "bytes": target.stat().st_size, "source": origin})
        atomic_write_text(_record(state_dir, artefact.id), json.dumps(asdict(artefact), ensure_ascii=False, indent=1))
    except OSError as exc:
        shutil.rmtree(own, ignore_errors=True)
        raise ArtefactError(f"no se pudo copiar: {exc}") from exc
    return artefact


def _unique(name: str, taken: set[str]) -> str:
    candidate, n = name, 2
    while candidate.lower() in taken:
        stem, dot, suffix = name.rpartition(".")
        candidate = f"{stem}-{n}.{suffix}" if dot and stem else f"{name}-{n}"
        n += 1
    taken.add(candidate.lower())
    return candidate


def remove(state_dir: Path, artefact_id: str) -> Artefact:
    artefact = get(state_dir, artefact_id)
    if artefact is None:
        raise ArtefactError(f"no hay ningún artefacto {artefact_id}.")
    _record(state_dir, artefact.id).unlink(missing_ok=True)       # unlisted first, then its files
    shutil.rmtree(folder(state_dir) / artefact.id, ignore_errors=True)
    return artefact


# -- the index ----------------------------------------------------------------------------------------------

_REPORT = re.compile(r"^T-\d+-(.+?)-r(\d+)\.md$")
_ROLE = {"autor": "Informe del autor", "author": "Informe del autor", "revisor": "Veredicto del revisor",
         "auditor": "Veredicto del auditor", "sombra": "Veredicto del revisor sombra"}


def report_label(name: str) -> str:
    """``T-012-revisor-r1.md`` → ``Veredicto del revisor · ronda 1``; anything else, its own name."""
    found = _REPORT.match(name)
    if not found:
        return name
    role = found.group(1)
    said = _ROLE.get(role) or ("Veredicto" if "revis" in role or "audit" in role else "Informe") + f" ({role})"
    return f"{said} · ronda {found.group(2)}"


def _stamp(path: Path) -> tuple[int, float]:
    try:
        stat = path.stat()
        return stat.st_size, stat.st_mtime
    except OSError:
        return 0, 0.0


def index(state_dir: Path, tickets) -> list[dict]:
    """Every file left for the person in this session, the most recent first, as the phone and
    ``orq artefacto lista`` show it. ``tickets``: the session's tickets (``Mailbox.list()``)."""
    from ..rc.bridge import file_kind

    base = deliveries.folder(state_dir)
    rows: list[dict] = []
    for ticket in tickets:
        for path in deliveries.files_of(state_dir, ticket.id):
            try:
                name = path.relative_to(base).as_posix()
            except ValueError:
                continue
            size, mtime = _stamp(path)
            rows.append({"name": name, "file": path.name, "title": report_label(path.name), "type": file_kind(path)[0],
                         "bytes": size, "at": mtime, "version": 0,
                         "attachment": path.parent != base,
                         "origin": {"kind": "ticket", "id": ticket.id, "title": str(ticket.title or "")[:200]}})
    for artefact in published(state_dir):
        for k, path in enumerate(files_of(state_dir, artefact)):
            size, _ = _stamp(path)
            rows.append({"name": path.relative_to(base).as_posix(), "file": path.name, "title": artefact.title,
                         "type": file_kind(path)[0], "bytes": size, "at": artefact.created,
                         "version": artefact.version, "attachment": k > 0,
                         "origin": {"kind": "maestro", "id": artefact.id, "title": artefact.title, "by": artefact.by,
                                    "main": k == 0, **({"note": artefact.note[:600]} if k == 0 else {})}})
    rows.sort(key=lambda r: r["at"], reverse=True)       # stable: a publication keeps its main file first
    for row in rows:
        row["at"] = round(row["at"], 1)
    return rows


def search(rows: list[dict], query: str) -> list[dict]:
    """The rows whose file name, title, origin id or origin title hold every word of ``query``."""
    return [r for r in rows if matches(query, r["name"], r["file"], r["title"], r["origin"]["id"], r["origin"]["title"])]
