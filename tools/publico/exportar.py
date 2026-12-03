"""Export the public copy of orq from one commit of this repository.

    uv run python tools/publico/exportar.py [--commit HEAD] [--destino DIR] [--prohibidos FILE]
                                            [--sin-pruebas] [--sin-gitleaks] [--repo CLONE]

Export, never mirror: the files come from ``git archive <commit>`` (never from the working directory), only
what ``tools/publico/publico.allow`` of that same commit lists goes out, whatever is under ``publico/``
lands at the root, and the gates stop the export when they fail. With ``--repo`` the result is staged in a
clone of the public repository; the commit and the push are a person's to make.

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
TEST_TIMEOUT = 30 * 60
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

def git(repo: Path, *args: str, data: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess:
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True)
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


def binaries(files: dict[str, Entry]) -> list[str]:
    return [path for path, entry in files.items()
            if PurePosixPath(path).suffix.lower() in IMAGES | OPAQUE or decode(entry.data) is None]


def gate_tests(say: Console, copy: Path, scratch: Path) -> bool:
    """The tests run in a second copy: they leave a .venv and caches behind that must not be published."""
    shutil.copytree(copy, scratch)
    env = {k: v for k, v in os.environ.items()
           if k not in ("VIRTUAL_ENV", "UV_PROJECT", "UV_PROJECT_ENVIRONMENT", "PYTHONPATH", "PYTHONHOME")}
    passed = True
    for name, command in TESTS:
        program = shutil.which(command[0])
        if not program:
            say(f"pruebas ({name}): no encuentro «{command[0]}»; instálalo o usa --sin-pruebas.")
            passed = False
            continue
        say(f"pruebas ({name}): {' '.join(command)} …")
        try:
            done = subprocess.run([program, *command[1:]], cwd=scratch, env=env, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=TEST_TIMEOUT)
        except subprocess.TimeoutExpired:
            say(f"pruebas ({name}): no terminaron en {TEST_TIMEOUT // 60} minutos.")
            passed = False
            continue
        tail = (done.stdout + done.stderr).strip().split("\n")
        if done.returncode:
            say(f"pruebas ({name}): fallan (salida {done.returncode}). Últimas líneas:")
            say("\n".join(tail[-40:]))
            passed = False
        else:
            say("\n".join(tail[-8:]))
    return passed


# ---- the public clone -------------------------------------------------------------------------------

def check_clone(clone: Path, origin: Path, sha: str) -> None:
    """Syncing deletes files, so be sure of what is on the other side before doing anything."""
    if not clone.is_dir():
        raise Stop(f"--repo: no existe la carpeta {shown(clone)}")
    top = git(clone, "rev-parse", "--show-toplevel", check=False)
    if top.returncode or Path(top.stdout.decode("utf-8", "replace").strip()).resolve() != clone.resolve():
        raise Stop(f"--repo: {shown(clone)} no es la raíz de un clone de git")
    for root in git_text(origin, "rev-list", "--max-parents=0", sha).split():
        if git(clone, "cat-file", "-e", f"{root}^{{commit}}", check=False).returncode == 0:
            raise Stop(f"--repo: {shown(clone)} comparte historial con el repositorio privado. "
                       "El público es un repositorio aparte, sin ese historial.")
    if git(clone, "status", "--porcelain", "--untracked-files=all").stdout.strip():
        raise Stop(f"--repo: {shown(clone)} tiene cambios sin commit o archivos sin seguimiento. "
                   "Haz commit o descártalos antes de sincronizar.")


def sync_clone(say: Console, clone: Path, files: dict[str, Entry]) -> None:
    literal = ("-c", "core.autocrlf=false", "--literal-pathspecs")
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
            raise Stop(f"--repo: {path} saldría del clone a través de un enlace")
        if target.is_symlink():
            target.unlink()
        write_copy(clone, {path: entry})
    git(clone, *literal, "add", "-f", *from_stdin, data=nul(list(files)))     # -f: its .gitignore does not vote
    for path in (p for p, e in files.items() if e.executable):
        git(clone, *literal, "update-index", "--chmod=+x", "--", path)
    say()
    say(f"git -C {shown(clone)} status --short")
    status = git(clone, "status", "--short").stdout.decode("utf-8", "replace").rstrip()
    say(status or "(sin cambios)")
    say("Cambios preparados, sin commit ni push: revísalos y haz tú ambos.")


# ---- the export -------------------------------------------------------------------------------------

def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="exportar.py", description="Exporta la copia pública de orq desde un commit.")
    p.add_argument("--commit", default="HEAD", help="commit que se exporta (por defecto HEAD)")
    p.add_argument("--destino", type=Path, help="carpeta nueva o vacía para la copia (por defecto, un temporal)")
    p.add_argument("--prohibidos", type=Path, help="lista de términos prohibidos, fuera del repositorio")
    p.add_argument("--sin-pruebas", action="store_true", help="no correr las pruebas dentro de la copia")
    p.add_argument("--sin-gitleaks", action="store_true", help="no pasar gitleaks")
    p.add_argument("--repo", type=Path, help="clone del repositorio público donde dejar los cambios preparados")
    p.add_argument("--origen", type=Path, default=Path(__file__).resolve().parents[2],
                   help="repositorio del que se exporta (por defecto, el de este guion)")
    return p


def export(say: Console, args: argparse.Namespace) -> bool:
    say.terms = terms = load_terms(args.prohibidos or default_terms_file())
    gitleaks = None if args.sin_gitleaks else find_gitleaks()
    if not args.sin_gitleaks and not gitleaks:
        raise Stop("gitleaks no está instalado (en Windows: winget install gitleaks). "
                   "Para exportar sin esa compuerta, --sin-gitleaks.")
    origin = args.origen.resolve()
    sha = resolve_commit(origin, args.commit)
    destination = args.destino.absolute() if args.destino else None
    if destination and destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise Stop(f"--destino tiene que ser una carpeta nueva o vacía: {shown(destination)}")
    if args.repo:
        check_clone(args.repo, origin, sha)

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
    if args.repo and "README.md" not in files:
        raise Stop(f"--repo: el commit no tiene {PUBLIC_DIR}README.md y el clone público se quedaría sin README")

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
        passed = gate_tests(say, copy, scratch)
        results["pruebas"] = "pasan" if passed else "FALLAN"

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
    if args.repo:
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
