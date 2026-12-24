"""Export the public copy of orq from one commit of this repository.

    uv run python tools/publico/exportar.py [--commit HEAD] [--destino DIR] [--prohibidos FILE]
                                            [--sin-pruebas] [--sin-gitleaks] [--procesos N] [--repo CLONE]
                                            [--publicar CLONE --mensaje MSG [--autor NAME] [--correo EMAIL] [--push]]

Export, never mirror: the files come from ``git archive <commit>`` (never from the working directory), only
what ``tools/publico/publico.allow`` of that same commit lists goes out, whatever is under ``publico/``
lands at the root, and the gates (gitleaks, forbidden terms, generic leftovers, and tests) stop the export
when they fail. With ``--repo`` the result is staged in a clone of the public repository; with ``--publicar``
all gates are mandatory, the commit is created with the configured organization identity (never global git
user.name/user.email) and without session lines, and ``--push`` pushes the current branch to its remote.
pytest runs in ``--procesos`` processes; what fails that way is repeated in series before the gate is lost.

Nothing this script prints may carry a forbidden term, so every line goes through ``Console``.
Standard library and git only.
"""

from __future__ import annotations

import argparse
import codecs
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ALLOW_FILE = "tools/publico/publico.allow"
PUBLIC_DIR = "publico/"
GITLEAKS_CONFIG = ".gitleaks.toml"
# The private file of this name never goes out, whatever the allow list says: only publico/ provides it.
ONLY_FROM_PUBLIC = {"README.md"}
TESTS = (("pytest", ["uv", "run", "python", "-m", "pytest", "-q"]),
         ("node", ["node", "--test", "relay/test/"]))
TEST_TIMEOUT = 60 * 60   # per suite, the serial repetition included; in series pytest alone takes over half of it
PROCESSES = 8            # pytest-xdist
LAST_FAILED = ".pytest_cache/v/cache/lastfailed"
IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".icns", ".svg", ".avif", ".tif", ".tiff"}
OPAQUE = (IMAGES - {".svg"}) | {".woff", ".woff2", ".ttf", ".otf", ".pdf", ".zip", ".gz", ".7z", ".jar", ".apk",
                                ".mp3", ".mp4", ".webm", ".wav", ".ogg", ".glb", ".bin", ".exe", ".dll"}
MAX_LISTED = 200


class Stop(Exception):
    """The export cannot go on; the message says why, in the words the person reads."""


# ---- forbidden terms --------------------------------------------------------------------------------

def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


class Terms:
    """The forbidden terms. They are matched without case and are never written anywhere."""

    def __init__(self, entries: list[tuple[int, str]]):
        self.entries = [(line, _nfc(term).casefold()) for line, term in entries]

    def __len__(self) -> int:
        return len(self.entries)

    def label(self, number: int) -> str:
        return f"término n.º {number}"

    def where(self, number: int) -> str:
        return f"{self.label(number)} (línea {self.entries[number - 1][0]} de la lista)"

    def found(self, text: str) -> list[int]:
        folded = _nfc(text).casefold()
        return [number for number, (_, term) in enumerate(self.entries, 1) if term in folded]

    def censor(self, text: str) -> str:
        text = _nfc(text)
        folded, owner = [], []                  # casefold may lengthen a character: keep who each one was
        for index, char in enumerate(text):
            piece = char.casefold()
            folded.append(piece)
            owner.extend([index] * len(piece))
        haystack = "".join(folded)
        spans = []
        for number, (_, term) in enumerate(self.entries, 1):
            start = haystack.find(term)
            while start >= 0:
                spans.append((owner[start], owner[start + len(term) - 1] + 1, number))
                start = haystack.find(term, start + 1)
        if not spans:
            return text
        merged: list[list] = []
        for start, end, number in sorted(spans):
            if merged and start < merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
                merged[-1][2].add(number)
            else:
                merged.append([start, end, {number}])
        out, done = [], 0
        for start, end, numbers in merged:
            out.append(text[done:start])
            out.append("«" + ", ".join(self.label(n) for n in sorted(numbers)) + "»")
            done = end
        return "".join(out) + text[done:]


def default_terms_file() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "orq" / "publico-prohibidos.txt"
    return Path.home() / ".config" / "orq" / "publico-prohibidos.txt"


def default_config_file() -> Path:
    override = os.environ.get("ORQ_HOME")
    if override:
        return Path(override) / "config.toml"
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "orq" / "config.toml"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "orq" / "config.toml"


def load_publish_identity(cli_author: str | None, cli_email: str | None,
                          config_path: Path | None = None) -> tuple[str, str]:
    """Commit author and email from CLI flags or ``[publico]`` in orq's config.toml; never git's globals."""
    author = (cli_author or "").strip()
    email = (cli_email or "").strip()
    path = config_path or default_config_file()
    if not author or not email:
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError:
            raw: dict = {}
        except UnicodeError:
            raise Stop(f"La configuración de orq no está en UTF-8: {shown(path)}") from None
        else:
            try:
                raw = tomllib.loads(text)
            except tomllib.TOMLDecodeError:     # never echo config contents: it may hold private tokens
                raise Stop(f"La configuración de orq no es TOML válido: {shown(path)}") from None
        section = raw.get("publico")
        if isinstance(section, dict):
            if not author and isinstance(section.get("autor"), str):
                author = section["autor"].strip()
            if not email and isinstance(section.get("correo"), str):
                email = section["correo"].strip()
    if not author or not email:
        missing = " y ".join(name for name, value in (("autor", author), ("correo", email)) if not value)
        raise Stop(
            f"--publicar: falta {missing}. Configura [publico] autor y correo en {shown(path)} "
            "o pásalos con --autor y --correo (nunca se usa la configuración global de git)."
        )
    if any(ch in author or ch in email for ch in ("\n", "\r")):
        raise Stop("--publicar: el autor y el correo deben ir en una sola línea.")
    return author, email


def load_terms(path: Path) -> Terms:
    try:
        data = path.read_bytes()
    except OSError:
        raise Stop(f"No puedo leer la lista de términos prohibidos: {shown(path)}\n"
                   "Créala fuera del repositorio (un término por línea, # para comentarios) o indica otra "
                   "con --prohibidos.") from None
    encoding = "utf-16" if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeError:                        # the exception would carry bytes of the list: say nothing of it
        raise Stop(f"La lista de términos prohibidos no está en UTF-8: {shown(path)}") from None
    entries = [(number, line.strip()) for number, line in enumerate(text.split("\n"), 1)
               if line.strip() and not line.strip().startswith("#")]
    if not entries:
        raise Stop(f"La lista de términos prohibidos no tiene ningún término: {shown(path)}")
    return Terms(entries)


# ---- output -----------------------------------------------------------------------------------------

class Console:
    def __init__(self):
        self.terms: Terms | None = None

    def __call__(self, text: str = "") -> None:
        print(self.terms.censor(text) if self.terms else text, flush=True)


def shown(path: Path) -> str:
    """A path without the user's folder in it: that is usually one of the forbidden terms."""
    path = Path(path).absolute()
    temp = "%TEMP%" if os.name == "nt" else "$TMPDIR"
    for base, name in ((Path(tempfile.gettempdir()), temp), (Path.home(), "~")):
        for candidate in (base.absolute(), base.resolve()):
            if path.is_relative_to(candidate):
                rest = path.relative_to(candidate)
                return name if rest == Path(".") else f"{name}{os.sep}{rest}"
    return str(path)


# ---- git --------------------------------------------------------------------------------------------

def git(repo: Path, *args: str, data: bytes | None = None, check: bool = True,
        env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True, env=env)
    except OSError as error:
        raise Stop(f"No puedo ejecutar git: {error.strerror}") from None
    if check and done.returncode:
        verb = next((a for a in args if not a.startswith("-") and "=" not in a), "")
        raise Stop(f"git {verb} falló en {shown(repo)}:\n{done.stderr.decode('utf-8', 'replace').strip()}")
    return done


def git_text(repo: Path, *args: str) -> str:
    return git(repo, *args).stdout.decode("utf-8", "replace").strip()


def git_paths(repo: Path, *args: str) -> list[str]:
    return [p for p in git(repo, *args).stdout.decode("utf-8", "surrogateescape").split("\0") if p]


def resolve_commit(origin: Path, name: str) -> str:
    done = git(origin, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}", check=False)
    if done.returncode:
        raise Stop(f"No existe el commit «{name}» en {shown(origin)}")
    return done.stdout.decode().strip()


@dataclass
class Entry:
    data: bytes
    executable: bool = False
    link: bool = False


def snapshot(origin: Path, sha: str) -> dict[str, Entry]:
    """Every file of the commit, as git stores it: no line-ending conversion, nothing from the disk."""
    raw = git(origin, "-c", "core.autocrlf=false", "-c", "core.eol=lf", "archive", "--format=tar", sha).stdout
    files: dict[str, Entry] = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:", encoding="utf-8") as tar:
        for member in tar:
            if member.isdir():
                continue
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts or "\\" in member.name or ":" in member.name:
                raise Stop(f"El commit tiene una ruta que no puedo exportar: {member.name}")
            if member.isfile():
                files[member.name] = Entry(tar.extractfile(member).read(), bool(member.mode & 0o100))
            else:
                files[member.name] = Entry(b"", link=True)
    return files


# ---- the allow list ---------------------------------------------------------------------------------

def glob_regex(pattern: str) -> re.Pattern:
    """``*`` and ``?`` stay inside one folder; ``**`` crosses them (``**/x`` also matches a root ``x``)."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] in "*?":
            out.append("[^/]*" if pattern[i] == "*" else "[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out), re.DOTALL)


class AllowList:
    def __init__(self, text: str):
        self.include: list[re.Pattern] = []
        self.exclude: list[re.Pattern] = []
        for line in text.split("\n"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            target = self.exclude if line.startswith("!") else self.include
            target.append(glob_regex(line.removeprefix("!").strip()))

    def excluded(self, path: str) -> bool:
        """An exclusion wins wherever it is written, and excluding a folder excludes what is inside it."""
        parts = path.split("/")
        prefixes = ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]
        return any(rule.fullmatch(prefix) for rule in self.exclude for prefix in prefixes)

    def allows(self, path: str) -> bool:
        return any(rule.fullmatch(path) for rule in self.include) and not self.excluded(path)


def plan(paths: list[str], allow: AllowList) -> tuple[dict[str, str], list[str]]:
    """What goes out, as {path in the copy: path in the commit}, and what stays."""
    chosen = {p: p for p in paths
              if not p.startswith(PUBLIC_DIR) and p not in ONLY_FROM_PUBLIC and allow.allows(p)}
    for path in paths:
        if path.startswith(PUBLIC_DIR):
            target = path[len(PUBLIC_DIR):]
            if not allow.excluded(target) and not target.startswith(PUBLIC_DIR):
                chosen[target] = path
    seen: dict[str, str] = {}
    for target in sorted(chosen):
        other = seen.setdefault(target.casefold(), target)
        if other != target:
            raise Stop(f"Dos archivos solo se distinguen por las mayúsculas: {other} y {target}")
    used = set(chosen.values())
    return dict(sorted(chosen.items())), sorted(p for p in paths if p not in used)


def write_copy(copy: Path, files: dict[str, Entry]) -> None:
    for path, entry in files.items():
        target = copy / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)
        if entry.executable:
            target.chmod(0o755)


# ---- the gates --------------------------------------------------------------------------------------

def find_gitleaks() -> str | None:
    found = shutil.which("gitleaks")
    if found or os.name != "nt":
        return found
    winget = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Microsoft" / "WinGet"
    candidates = [winget / "Links" / "gitleaks.exe", *winget.glob("Packages/Gitleaks.Gitleaks_*/gitleaks.exe")]
    return next((str(p) for p in candidates if p.is_file()), None)


def gate_gitleaks(say: Console, binary: str, copy: Path, report: Path) -> bool:
    if not (copy / GITLEAKS_CONFIG).is_file():
        say(f"gitleaks: la copia no lleva {GITLEAKS_CONFIG}.")
        return False
    version = subprocess.run([binary, "version"], capture_output=True, text=True, errors="replace").stdout
    numbers = re.search(r"(\d+)\.(\d+)", version)
    old = numbers is not None and (int(numbers[1]), int(numbers[2])) < (8, 19)
    command = [binary, *(["detect", "--no-git", "--source", "."] if old else ["dir", "."]),
               "--config", GITLEAKS_CONFIG, "--redact", "--no-banner", "--no-color", "--ignore-gitleaks-allow",
               "--exit-code", "3", "--report-format", "json", "--report-path", str(report)]
    done = subprocess.run(command, cwd=copy, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode == 0:
        return True
    if done.returncode != 3:
        say(f"gitleaks no pudo revisar la copia (salida {done.returncode}):")
        say("\n".join(done.stderr.strip().split("\n")[-10:]))
        return False
    findings = json.loads(report.read_text(encoding="utf-8"))
    say(f"gitleaks encontró {len(findings)} posible(s) secreto(s):")
    for finding in findings[:MAX_LISTED]:             # place and rule only: never the matched text
        name = str(finding.get("File", "")).replace("\\", "/")
        say(f"  {name}:{finding.get('StartLine')}  regla {finding.get('RuleID')}")
    if len(findings) > MAX_LISTED:
        say(f"  … y {len(findings) - MAX_LISTED} más")
    return False


def decode(data: bytes) -> str | None:
    """The text of a file, or None when it is binary and cannot be searched."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace")
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def gate_terms(say: Console, terms: Terms, files: dict[str, Entry], sources: dict[str, str]) -> bool:
    hits = []
    for path, entry in files.items():
        origin = f" (sale de {sources[path]})" if sources[path] != path else ""
        hits += [f"  nombre de archivo {path}{origin}: {terms.where(n)}" for n in terms.found(path)]
        text = decode(entry.data)
        if text is None:
            continue
        for line, content in enumerate(text.split("\n"), 1):
            hits += [f"  {path}:{line}{origin}: {terms.where(n)}" for n in terms.found(content)]
    if not hits:
        return True
    say(f"Términos prohibidos: {len(hits)} aparición(es) en la copia:")
    for hit in hits[:MAX_LISTED]:
        say(hit)
    if len(hits) > MAX_LISTED:
        say(f"  … y {len(hits) - MAX_LISTED} más")
    return False


# ---- generic leftovers gate («restos») --------------------------------------------------------------

# Example usernames allowed in user-home paths (matched case-insensitively).
ALLOWED_USERNAMES = frozenset({
    "usuario",
    "tu-usuario",
    "ejemplo",
    "user",
    "example",
    "a",
    "...",
    "…",
    "john smith",
    "jane doe",
})

_USER_WIN_BS = re.compile(
    r"(?<!\w)[A-Za-z]:\\+Users\\+"
    r"([^\s\\/\"`<>*?:|={};,\r\n]+(?: [^\s\\/\"`<>*?:|={};,\r\n]+){0,2})\\",
    re.IGNORECASE,
)
_USER_WIN_FS = re.compile(
    r"(?<!\w)[A-Za-z]:/Users/"
    r"([^\s\\/\"`<>*?:|={};,\r\n]+(?: [^\s\\/\"`<>*?:|={};,\r\n]+){0,2})/",
    re.IGNORECASE,
)
_USER_UNIX_HOME = re.compile(
    r"(?<![A-Za-z0-9_.-])/home/([^\s\\/\"'`<>*?:|={};,\r\n]+)/",
    re.IGNORECASE,
)
_USER_UNIX_USERS = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:/[A-Za-z])?/Users/"
    r"([^\s\\/\"`<>*?:|={};,\r\n]+(?: [^\s\\/\"`<>*?:|={};,\r\n]+){0,2})/",
    re.IGNORECASE,
)
_OTHER_DRIVE = re.compile(
    r"(?<!\w)(?<![.:-])[A-BD-Za-bd-z]:(?:\\+|/)(?![nrt](?:[^A-Za-z0-9_]|$))[A-Za-z0-9_.\-~]"
)
# Character classes like [O]rin keep this script from matching its own pattern definition.
_HARDWARE = re.compile(
    r"\b(?:"
    r"(?:RTX|GTX)\s*-?\s*\d{3,4}(?:\s*(?:Ti|Super))?"
    r"|Jetson\s+(?:[O]rin|[N]ano|AGX|[X]avier|TX\d|TK\d)"
    r"|[O]rin|[X]avier"
    r"|Pixel\s+\d+(?:\s*(?:a|Pro|XL|Fold))?"
    r"|Galaxy\s+S\d+(?:\s*(?:Ultra|Plus|FE))?"
    r"|iPhone\s+\d+(?:\s*(?:Pro|Max|Plus|Mini|e))?"
    r"|M[1-4]\s+(?:Pro|Max|Ultra)"
    r")\b",
    re.IGNORECASE,
)
_PERSONAL_MEASURE = re.compile(
    r"\b(?:"
    r"en\s+mi\s+(?:m[aá]quina|equipo|tarjeta|placa)"
    r"|medid[oa]\s+en\s+mi"
    r"|on\s+my\s+(?:machine|laptop|card)"
    r")\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RestosException:
    """A justified false positive for the «restos» gate, scoped by file glob, category, and matched value."""
    path: str
    category: str
    pattern: str
    reason: str


# Keep this list minimal: every entry must name a concrete, verified false positive.
RESTOS_EXCEPTIONS: tuple[RestosException, ...] = (
    RestosException(
        path="tests/test_sanear_fixtures.py",
        category="ruta-usuario",
        pattern=r"^(?:alice|bob|carol|dave|usuario smith|o'connor \(dev\))$",
        reason="Pruebas sintéticas del saneador de fixtures: usan rutas ficticias para verificar su reemplazo.",
    ),
    # The class [/] keeps this script from matching its own pattern, like [O]rin above.
    RestosException(
        path="docs/arquitectura.md",
        category="unidad-local",
        pattern=r"^D:[/]o$",
        reason="Ejemplo genérico de [worktrees] dir en otro disco (orq-worktrees/mi-proyecto): no es una ruta real.",
    ),
    RestosException(
        path="src/orq/config.py",
        category="unidad-local",
        pattern=r"^D:[/]o$",
        reason="El mismo ejemplo genérico de [worktrees] dir, en la plantilla comentada del perfil.",
    ),
)


def _is_placeholder_user(name: str) -> bool:
    folded = _nfc(name).strip().casefold()
    if folded in ALLOWED_USERNAMES:
        return True
    if (folded.startswith("%") and folded.endswith("%") and len(folded) > 2) or folded.startswith("$"):
        return True
    return False


def _restos_line_matches(line: str) -> list[tuple[str, str]]:
    """Return ``(category, value)`` pairs found on a single line (values are never printed)."""
    found: list[tuple[str, str]] = []
    win_fs_spans: list[tuple[int, int]] = []
    for rx in (_USER_WIN_BS, _USER_WIN_FS, _USER_UNIX_HOME, _USER_UNIX_USERS):
        for match in rx.finditer(line):
            if rx is _USER_WIN_FS:
                win_fs_spans.append(match.span())
            elif rx is _USER_UNIX_USERS and any(start <= match.start() < end for start, end in win_fs_spans):
                continue
            user = match.group(1).strip()
            if not _is_placeholder_user(user):
                found.append(("ruta-usuario", user))
    for category, rx in (("unidad-local", _OTHER_DRIVE), ("hardware", _HARDWARE),
                         ("medicion-personal", _PERSONAL_MEASURE)):
        for match in rx.finditer(line):
            found.append((category, match.group(0)))
    return found


def check_publish_metadata(terms: Terms, *, message: str, author: str, email: str) -> None:
    """Stop if the commit message, author, or email carries a forbidden term or generic leftover."""
    for label, text in (("--mensaje", message), ("autor", author), ("correo", email)):
        found_terms = terms.found(text)
        if found_terms:
            places = ", ".join(terms.where(n) for n in found_terms)
            raise Stop(f"--publicar: {label} contiene términos prohibidos ({places}).")
        categories = sorted({cat for line in text.split("\n") for cat, _ in _restos_line_matches(line)})
        if categories:
            raise Stop(f"--publicar: {label} no pasa la compuerta de restos (categoría: {', '.join(categories)}).")


def gate_restos(say: Console, files: dict[str, Entry], sources: dict[str, str],
                exceptions: tuple[RestosException, ...] = RESTOS_EXCEPTIONS) -> tuple[bool, int, int]:
    """Generic leftover check: reports ``file:line`` and category only, never the matched text."""
    compiled = [(glob_regex(exc.path), exc.category, re.compile(exc.pattern, re.IGNORECASE)) for exc in exceptions]
    hits: list[str] = []
    excepted = 0
    for path, entry in files.items():
        text = decode(entry.data)
        if text is None:
            continue
        origin = f" (sale de {sources[path]})" if sources[path] != path else ""
        file_exceptions = [(cat, val_rx) for path_rx, cat, val_rx in compiled if path_rx.fullmatch(path)]
        for lineno, content in enumerate(text.split("\n"), 1):
            seen_categories: set[str] = set()
            for category, value in _restos_line_matches(content):
                if any(exc_cat == category and val_rx.search(value) for exc_cat, val_rx in file_exceptions):
                    excepted += 1
                    continue
                if category not in seen_categories:
                    seen_categories.add(category)
                    hits.append(f"  {path}:{lineno}{origin}: categoría {category}")
    if not hits:
        return True, 0, excepted
    say(f"Restos: {len(hits)} coincidencia(s) en la copia:")
    for hit in hits[:MAX_LISTED]:
        say(hit)
    if len(hits) > MAX_LISTED:
        say(f"  … y {len(hits) - MAX_LISTED} más")
    return False, len(hits), excepted


def binaries(files: dict[str, Entry]) -> list[str]:
    return [path for path, entry in files.items()
            if PurePosixPath(path).suffix.lower() in IMAGES | OPAQUE or decode(entry.data) is None]


def run_suite(say: Console, name: str, command: list[str], cwd: Path, env: dict[str, str],
              deadline: float) -> subprocess.CompletedProcess | None:
    """One run of a suite, or None when its time is up."""
    say(f"pruebas ({name}): {' '.join(command)} …")
    try:
        return subprocess.run([shutil.which(command[0]), *command[1:]], cwd=cwd, env=env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=max(1.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        say(f"pruebas ({name}): no terminaron en {TEST_TIMEOUT // 60} minutos.")
        return None


def last_failed(folder: Path) -> list[str] | None:
    """What pytest wrote as failed in its last run, or None when that cannot be known."""
    try:
        found = json.loads((folder / LAST_FAILED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return sorted(found) if isinstance(found, dict) else None


def gate_tests(say: Console, copy: Path, scratch: Path, processes: int = PROCESSES) -> tuple[bool, str]:
    """The tests run in a second copy: they leave a .venv and caches behind that must not be published.

    Returns whether they pass and what the summary adds about a serial repetition."""
    shutil.copytree(copy, scratch)
    env = {k: v for k, v in os.environ.items()
           if k not in ("VIRTUAL_ENV", "UV_PROJECT", "UV_PROJECT_ENVIRONMENT", "PYTHONPATH", "PYTHONHOME")}
    passed, note = True, ""
    for name, command in TESTS:
        if not shutil.which(command[0]):
            say(f"pruebas ({name}): no encuentro «{command[0]}»; instálalo o usa --sin-pruebas.")
            passed = False
            continue
        parallel = name == "pytest" and processes > 1
        if parallel:
            (scratch / LAST_FAILED).unlink(missing_ok=True)        # only what this run writes counts
        deadline = time.monotonic() + TEST_TIMEOUT
        done = run_suite(say, name, [*command, "-n", str(processes)] if parallel else command, scratch, env, deadline)
        repeated = False
        # 1 is «some test failed»: interrupted, broken or without tests, there is nothing a repetition could prove
        if parallel and done is not None and done.returncode == 1 and (failed := last_failed(scratch)):
            repeated = True
            # xdist may give up on its processes and leave tests unrun without saying so under -q: then, all of them
            lost = "crashed while running" in done.stdout
            count = f"{len(failed)} repetida{'' if len(failed) == 1 else 's'} en serie"
            note = " (se perdió un proceso en paralelo: batería entera repetida en serie)" if lost else f" ({count})"
            say(f"pruebas ({name}): {len(failed)} fallan en paralelo; "
                + ("se perdió un proceso, repito la batería entera en serie:" if lost else "las repito en serie:"))
            for test in failed[:MAX_LISTED]:
                say(f"  {test}")
            again = command if lost else [*command, "--lf", "--lfnf=none"]
            done = run_suite(say, name, again, scratch, env, deadline)
        if done is None:
            passed = False
            continue
        tail = (done.stdout + done.stderr).strip().split("\n")
        # after a repetition, nothing may be left as failed: one that was not run again is still there
        if done.returncode or (repeated and last_failed(scratch) != []):
            say(f"pruebas ({name}): fallan (salida {done.returncode}). Últimas líneas:")
            say("\n".join(tail[-40:]))
            passed = False
        else:
            say("\n".join(tail[-8:]))
    return passed, note


# ---- the public clone -------------------------------------------------------------------------------

def check_clone(clone: Path, origin: Path, sha: str, *, flag: str = "--repo") -> None:
    """Syncing deletes files, so be sure of what is on the other side before doing anything."""
    if not clone.is_dir():
        raise Stop(f"{flag}: no existe la carpeta {shown(clone)}")
    top = git(clone, "rev-parse", "--show-toplevel", check=False)
    if top.returncode or Path(top.stdout.decode("utf-8", "replace").strip()).resolve() != clone.resolve():
        raise Stop(f"{flag}: {shown(clone)} no es la raíz de un clone de git")
    for root in git_text(origin, "rev-list", "--max-parents=0", sha).split():
        if git(clone, "cat-file", "-e", f"{root}^{{commit}}", check=False).returncode == 0:
            raise Stop(f"{flag}: {shown(clone)} comparte historial con el repositorio privado. "
                       "El público es un repositorio aparte, sin ese historial.")
    if git(clone, "status", "--porcelain", "--untracked-files=all").stdout.strip():
        raise Stop(f"{flag}: {shown(clone)} tiene cambios sin commit o archivos sin seguimiento. "
                   "Haz commit o descártalos antes de sincronizar.")


def clone_branch(clone: Path) -> str:
    done = git(clone, "symbolic-ref", "--short", "HEAD", check=False)
    branch = done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else ""
    if not branch:
        raise Stop(f"--push: {shown(clone)} está en HEAD desacoplado (sin rama actual).")
    return branch


def clone_remote(clone: Path, branch: str) -> str:
    configured = git(clone, "config", "--get", f"branch.{branch}.remote", check=False)
    name = configured.stdout.decode("utf-8", "replace").strip() if configured.returncode == 0 else ""
    if name:
        return name
    remotes = [r.strip() for r in git_text(clone, "remote").splitlines() if r.strip()]
    if "origin" in remotes:
        return "origin"
    if len(remotes) == 1:
        return remotes[0]
    if not remotes:
        raise Stop(f"--push: {shown(clone)} no tiene ningún remoto configurado.")
    raise Stop(
        f"--push: {shown(clone)} tiene varios remotos ({', '.join(remotes)}) y la rama «{branch}» no apunta a ninguno."
    )


NO_HOOKS_OR_SIGN = ("-c", "commit.gpgsign=false", "-c", "core.hooksPath=")


def commit_env(author: str, email: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "EMAIL"}
    env["GIT_AUTHOR_NAME"] = author
    env["GIT_AUTHOR_EMAIL"] = email
    env["GIT_COMMITTER_NAME"] = author
    env["GIT_COMMITTER_EMAIL"] = email
    return env


def stage_clone(clone: Path, files: dict[str, Entry], *, flag: str = "--repo") -> str:
    literal = (*NO_HOOKS_OR_SIGN, "-c", "core.autocrlf=false", "--literal-pathspecs")
    from_stdin = ("--pathspec-from-file=-", "--pathspec-file-nul")

    def nul(paths: list[str]) -> bytes:
        return "\0".join(paths).encode("utf-8", "surrogateescape")

    stale = [p for p in git_paths(clone, "ls-files", "-z") if p not in files]
    if stale:
        git(clone, *literal, "rm", "-q", "-f", *from_stdin, data=nul(stale))
    root = clone.resolve()
    for path, entry in files.items():
        target = clone / path
        if not target.parent.resolve().is_relative_to(root):
            raise Stop(f"{flag}: {path} saldría del clone a través de un enlace")
        if target.is_symlink():
            target.unlink()
        write_copy(clone, {path: entry})
    git(clone, *literal, "add", "-f", *from_stdin, data=nul(list(files)))     # -f: its .gitignore does not vote
    for path in (p for p, e in files.items() if e.executable):
        git(clone, *literal, "update-index", "--chmod=+x", "--", path)
    return git(clone, "status", "--short").stdout.decode("utf-8", "replace").rstrip()


def sync_clone(say: Console, clone: Path, files: dict[str, Entry]) -> None:
    status = stage_clone(clone, files, flag="--repo")
    say()
    say(f"git -C {shown(clone)} status --short")
    say(status or "(sin cambios)")
    say("Cambios preparados, sin commit ni push: revísalos y haz tú ambos.")


def _hint_push_target(clone: Path) -> tuple[str, str]:
    try:
        hint_branch = clone_branch(clone)
    except Stop:
        return "<remoto>", "<rama>"
    try:
        hint_remote = clone_remote(clone, hint_branch)
    except Stop:
        hint_remote = "<remoto>"
    return hint_remote, hint_branch


def publish_clone(say: Console, clone: Path, files: dict[str, Entry], *, author: str, email: str, message: str,
                  push: bool, branch: str | None = None, remote: str | None = None) -> None:
    status = stage_clone(clone, files, flag="--publicar")
    say()
    if not status:
        say("Sin cambios en el clon público: no se crea commit" + (" ni se hace push." if push else "."))
        return
    env = commit_env(author, email)
    tree = git_text(clone, *NO_HOOKS_OR_SIGN, "write-tree")
    parent_done = git(clone, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", check=False)
    parent = parent_done.stdout.decode("utf-8", "replace").strip() if parent_done.returncode == 0 else ""
    with tempfile.TemporaryDirectory(prefix="orq-msg-") as tmpdir:
        msg_file = Path(tmpdir) / "mensaje.txt"
        msg_file.write_bytes((message.rstrip("\n") + "\n").encode("utf-8"))
        commit_args = [*NO_HOOKS_OR_SIGN, "commit-tree", tree]
        if parent:
            commit_args += ["-p", parent]
        commit_args += ["-F", str(msg_file)]
        commit_sha = git(clone, *commit_args, env=env).stdout.decode("utf-8", "replace").strip()
    ref_done = git(clone, "symbolic-ref", "-q", "HEAD", check=False)
    target_ref = ref_done.stdout.decode("utf-8", "replace").strip() if ref_done.returncode == 0 else "HEAD"
    update_args = [*NO_HOOKS_OR_SIGN, "update-ref", "-m", "publicar", target_ref, commit_sha]
    if parent:
        update_args.append(parent)
    git(clone, *update_args, env=env)

    head_short = git_text(clone, "rev-parse", "--short", "HEAD")
    if parent:
        stat = git(clone, "diff", "--stat", parent, "HEAD").stdout.decode("utf-8", "replace").rstrip()
    else:
        stat = git(clone, "show", "--stat", "--format=", "HEAD").stdout.decode("utf-8", "replace").strip()
    say(f"Commit {head_short} creado en {shown(clone)}:")
    say(stat)
    if push:
        target_branch = branch or clone_branch(clone)
        target_remote = remote or clone_remote(clone, target_branch)
        git(clone, *NO_HOOKS_OR_SIGN, "push", "-u", target_remote, target_branch)
        say(f"Push hecho: rama «{target_branch}» subida a «{target_remote}».")
    else:
        shown_clone = shown(clone)
        hint_remote, hint_branch = _hint_push_target(clone)
        say("Commit creado, sin push. Para subirlo:")
        say(f"  git -C {shown_clone} push -u {hint_remote} {hint_branch}")


# ---- the export -------------------------------------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="exportar.py", description="Exporta la copia pública de orq desde un commit.")
    p.add_argument("--commit", default="HEAD", help="commit que se exporta (por defecto HEAD)")
    p.add_argument("--destino", type=Path, help="carpeta nueva o vacía para la copia (por defecto, un temporal)")
    p.add_argument("--prohibidos", type=Path, help="lista de términos prohibidos, fuera del repositorio")
    p.add_argument("--sin-pruebas", action="store_true", help="no correr las pruebas dentro de la copia")
    p.add_argument("--sin-gitleaks", action="store_true", help="no pasar gitleaks")
    p.add_argument("--procesos", type=int, default=PROCESSES, metavar="N",
                   help=f"procesos de pytest en paralelo (por defecto {PROCESSES}; 1 o 0, en serie)")
    p.add_argument("--repo", type=Path, help="clone del repositorio público donde dejar los cambios preparados")
    p.add_argument("--publicar", type=Path,
                   help="clone del repositorio público donde dejar los cambios y hacer commit (con todas las compuertas)")
    p.add_argument("--mensaje", help="mensaje del commit para --publicar (obligatorio, sin líneas de sesión)")
    p.add_argument("--autor", help="autor del commit para --publicar (si no, [publico] autor en config.toml)")
    p.add_argument("--correo", help="correo del commit para --publicar (si no, [publico] correo en config.toml)")
    p.add_argument("--push", action="store_true", help="junto a --publicar, hace push de la rama actual a su remoto")
    p.add_argument("--origen", type=Path, default=Path(__file__).resolve().parents[2],
                   help="repositorio del que se exporta (por defecto, el de este guion)")
    return p


def export(say: Console, args: argparse.Namespace) -> bool:
    say.terms = terms = load_terms(args.prohibidos or default_terms_file())
    if args.repo and args.publicar:
        raise Stop("Usa --repo o --publicar, no ambos a la vez.")
    if args.push and not args.publicar:
        raise Stop("--push solo puede usarse junto a --publicar.")
    if args.procesos < 0:
        raise Stop("--procesos no puede ser negativo.")
    if not args.publicar and any((args.mensaje, args.autor, args.correo)):
        raise Stop("--mensaje, --autor y --correo solo pueden usarse junto a --publicar.")
    author = email = message = ""
    if args.publicar:
        if args.sin_pruebas:
            raise Stop("--publicar no admite --sin-pruebas: publicar exige todas las compuertas.")
        if args.sin_gitleaks:
            raise Stop("--publicar no admite --sin-gitleaks: publicar exige todas las compuertas.")
        message = (args.mensaje or "").strip()
        if not message:
            raise Stop("--publicar exige --mensaje con el texto del commit.")
        author, email = load_publish_identity(args.autor, args.correo)
        check_publish_metadata(terms, message=message, author=author, email=email)

    gitleaks = None if args.sin_gitleaks else find_gitleaks()
    if not args.sin_gitleaks and not gitleaks:
        raise Stop("gitleaks no está instalado (en Windows: winget install gitleaks). "
                   "Para exportar sin esa compuerta, --sin-gitleaks.")
    origin = args.origen.resolve()
    sha = resolve_commit(origin, args.commit)
    destination = args.destino.absolute() if args.destino else None
    if destination and destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise Stop(f"--destino tiene que ser una carpeta nueva o vacía: {shown(destination)}")
    target_clone = args.publicar or args.repo
    clone_flag = "--publicar" if args.publicar else "--repo"
    push_branch = push_remote = None
    if target_clone:
        check_clone(target_clone, origin, sha, flag=clone_flag)
        if args.push:
            push_branch = clone_branch(target_clone)
            push_remote = clone_remote(target_clone, push_branch)

    tree = snapshot(origin, sha)
    if ALLOW_FILE not in tree:
        raise Stop(f"El commit {sha[:12]} no tiene {ALLOW_FILE}")
    sources, excluded = plan(list(tree), AllowList(tree[ALLOW_FILE].data.decode("utf-8-sig")))
    links = [source for source in sources.values() if tree[source].link]
    if links:
        raise Stop("No exporto enlaces simbólicos: " + ", ".join(links))
    files = {target: tree[source] for target, source in sources.items()}
    if not files:
        raise Stop("La lista blanca no deja salir ningún archivo")
    if target_clone and "README.md" not in files:
        raise Stop(f"{clone_flag}: el commit no tiene {PUBLIC_DIR}README.md y el clone público se quedaría sin README")

    work = Path(tempfile.mkdtemp(prefix="orq-publico-"))
    copy, scratch, report = work / "copia", work / "pruebas", work / "gitleaks.json"
    write_copy(copy, files)

    results: dict[str, str] = {}
    passed = True
    if gitleaks:
        ok = gate_gitleaks(say, gitleaks, copy, report)
        results["gitleaks"], passed = "pasa" if ok else "FALLA", ok
    else:
        results["gitleaks"] = "SALTADA (--sin-gitleaks)"
    ok = gate_terms(say, terms, files, sources)
    results["términos prohibidos"] = f"pasa ({len(terms)} términos)" if ok else "FALLA"
    passed = passed and ok
    ok, restos_hits, restos_excepted = gate_restos(say, files, sources)
    exc_label = "excepción" if restos_excepted == 1 else "excepciones"
    results["restos"] = (
        f"pasa (0 coincidencias, {restos_excepted} {exc_label})"
        if ok else f"FALLA ({restos_hits} coincidencia(s), {restos_excepted} {exc_label})"
    )
    passed = passed and ok

    opaque = binaries(files)
    if opaque:
        say("Imágenes y binarios exportados (no se pueden revisar con una búsqueda: míralos a ojo):")
        for path in opaque:
            say(f"  {path}")
    results["binarios"] = f"{len(opaque)} para revisión humana"

    if args.sin_pruebas:
        results["pruebas"] = "SALTADAS (--sin-pruebas)"
    elif not passed:
        results["pruebas"] = "no se corrieron (falló una compuerta anterior)"
    else:
        passed, note = gate_tests(say, copy, scratch, args.procesos)
        results["pruebas"] = ("pasan" if passed else "FALLAN") + note

    if passed:
        shutil.rmtree(scratch, ignore_errors=True)
        report.unlink(missing_ok=True)
        if destination:
            if destination.exists():
                destination.rmdir()
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(copy, destination)
            shutil.rmtree(work, ignore_errors=True)
            copy = destination

    say()
    say("== Resumen ==")
    say(f"commit: {sha[:12]}")
    renamed = sum(1 for target, source in sources.items() if target != source)
    say(f"archivos exportados: {len(files)} ({renamed} desde {PUBLIC_DIR})")
    say(f"excluidos por la lista blanca: {len(excluded)}")
    for path in excluded[:20]:
        say(f"  {path}")
    if len(excluded) > 20:
        say(f"  … y {len(excluded) - 20} más")
    say("compuertas:")
    for name, result in results.items():
        say(f"  {name}: {result}")
    if "README.md" not in files:
        say(f"AVISO: no hay {PUBLIC_DIR}README.md en el commit: la copia sale sin README.md.")

    if not passed:
        say()
        say(f"EXPORTACIÓN PARADA. La copia rechazada queda en {shown(copy)} para revisarla: NO la publiques.")
        return False
    say(f"copia: {shown(copy)}")
    if args.publicar:
        publish_clone(say, args.publicar, files, author=author, email=email, message=message,
                      push=args.push, branch=push_branch, remote=push_remote)
    elif args.repo:
        sync_clone(say, args.repo, files)
    return True


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    say = Console()
    try:
        return 0 if export(say, args) else 1
    except Stop as stop:
        say(f"EXPORTACIÓN PARADA. {stop}")
    except Exception as error:                  # a traceback would print paths and lines without censoring them
        say(f"EXPORTACIÓN PARADA. Error inesperado: {type(error).__name__}: {error}")
    return 1


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    sys.exit(main())
