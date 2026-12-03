"""tools/publico/exportar.py on throwaway repositories: what goes out, what stays, and what stops it.

The forbidden terms here are invented: the real list lives outside the repository.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("exportar", ROOT / "tools" / "publico" / "exportar.py")
exportar = importlib.util.module_from_spec(spec)
sys.modules["exportar"] = exportar                          # dataclass looks its module up here
spec.loader.exec_module(exportar)

ALLOW = """# lista de prueba
src/**
docs/capturas/**
!docs/capturas/propuesta-*
docs/uno.md
!**/.env
tools/publico/publico.allow
"""


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=prueba", "-c", "user.email=prueba@example.invalid",
                           "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
                          capture_output=True, text=True, encoding="utf-8", check=True)
    return done.stdout


def put(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))


def commit(repo: Path, files: dict[str, str]) -> None:
    put(repo, files)
    git(repo, "add", "-A", "-f")
    git(repo, "commit", "-q", "-m", "cambio")


@pytest.fixture(autouse=True)
def own_temp(tmp_path: Path, monkeypatch):
    """A rejected copy is kept in the temporary folder: keep it inside the test's own."""
    (tmp_path / "temporal").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temporal"))


@pytest.fixture
def private(tmp_path: Path) -> Path:
    repo = tmp_path / "privado"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, {
        "tools/publico/publico.allow": ALLOW,
        "README.md": "el README privado\n",
        "LICENSE": "no está en la lista de prueba\n",
        "src/a.py": "print('a')\n",
        "src/hondo/b.py": "print('b')\n",
        "src/.env": "SECRETO=1\n",
        "sondas/captura.json": "{}\n",
        "docs/uno.md": "uno\n",
        "docs/dos.md": "dos\n",
        "docs/capturas/inicio.svg": "<svg/>\n",
        "docs/capturas/propuesta-x/1.svg": "<svg/>\n",
        "publico/README.md": "el README público\n",
        "publico/SECURITY.md": "seguridad\n",
        "publico/docs/uno.md": "uno, para el público\n",
    })
    return repo


@pytest.fixture
def terms(tmp_path: Path) -> Path:
    path = tmp_path / "prohibidos.txt"
    path.write_text("# términos inventados\nzafiro-inventado\n\nQuimera Ñandú\n", encoding="utf-8")
    return path


def run(private: Path, terms: Path, *extra: str, gates: tuple = ("--sin-pruebas", "--sin-gitleaks")) -> int:
    return exportar.main(["--origen", str(private), "--prohibidos", str(terms), *gates, *extra])


def contents(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): p.read_text(encoding="utf-8")
            for p in folder.rglob("*") if p.is_file() and ".git" not in p.relative_to(folder).parts}


def test_only_what_the_allow_list_names_goes_out(private, terms, tmp_path, capsys):
    assert run(private, terms, "--destino", str(tmp_path / "copia")) == 0
    assert sorted(contents(tmp_path / "copia")) == [
        "README.md", "SECURITY.md", "docs/capturas/inicio.svg", "docs/uno.md", "src/a.py", "src/hondo/b.py",
        "tools/publico/publico.allow"]
    said = capsys.readouterr().out
    assert "archivos exportados: 7" in said and "excluidos por la lista blanca: 7" in said
    assert "sondas/captura.json" in said and "src/.env" in said
    assert "docs/capturas/inicio.svg" in said.split("== Resumen ==")[0]       # images are listed to be looked at


def test_publico_lands_at_the_root_and_replaces_the_private_file(private, terms, tmp_path):
    assert run(private, terms, "--destino", str(tmp_path / "copia")) == 0
    out = contents(tmp_path / "copia")
    assert out["README.md"] == "el README público\n"
    assert out["docs/uno.md"] == "uno, para el público\n"
    assert out["SECURITY.md"] == "seguridad\n"
    assert not (tmp_path / "copia" / "publico").exists()


def test_the_private_readme_never_goes_out_even_if_listed(private, terms, tmp_path, capsys):
    git(private, "rm", "-q", "-r", "publico")
    commit(private, {"tools/publico/publico.allow": ALLOW + "README.md\n"})
    assert run(private, terms, "--destino", str(tmp_path / "copia")) == 0
    assert "README.md" not in contents(tmp_path / "copia")
    assert "AVISO: no hay publico/README.md" in capsys.readouterr().out


def test_a_new_file_nobody_listed_stays_in(private, terms, tmp_path, capsys):
    commit(private, {"notas/nuevo.md": "recién llegado\n", "docs/tres.md": "tres\n"})
    assert run(private, terms, "--destino", str(tmp_path / "copia")) == 0
    out = contents(tmp_path / "copia")
    assert "notas/nuevo.md" not in out and "docs/tres.md" not in out
    assert "notas/nuevo.md" in capsys.readouterr().out


def test_the_working_directory_is_never_read(private, terms, tmp_path):
    put(private, {"src/a.py": "print('sin commit')\n",                       # modified
                  "src/sin_seguimiento.py": "print('nuevo')\n",              # untracked
                  "tools/publico/publico.allow": ALLOW + "sondas/**\n",      # not even the allow list
                  "publico/EXTRA.md": "sin commit\n"})
    put(private, {"src/preparado.py": "print('en el índice')\n"})
    git(private, "add", "src/preparado.py")                                  # staged is not committed either
    assert run(private, terms, "--destino", str(tmp_path / "copia")) == 0
    out = contents(tmp_path / "copia")
    assert out["src/a.py"] == "print('a')\n"
    assert not {"src/sin_seguimiento.py", "src/preparado.py", "sondas/captura.json", "EXTRA.md"} & set(out)


def test_an_older_commit_can_be_exported(private, terms, tmp_path):
    before = git(private, "rev-parse", "HEAD").strip()
    commit(private, {"src/a.py": "print('después')\n"})
    assert run(private, terms, "--commit", before, "--destino", str(tmp_path / "copia")) == 0
    assert contents(tmp_path / "copia")["src/a.py"] == "print('a')\n"


def test_a_forbidden_term_stops_the_export_without_being_said(private, terms, tmp_path, capsys):
    commit(private, {"src/c.py": "uno\n# el proyecto ZAFIRO-Inventado\n",
                     "src/quimera ñandú.txt": "nada\n"})
    assert run(private, terms, "--destino", str(tmp_path / "copia")) == 1
    said = "".join(capsys.readouterr())
    assert "zafiro-inventado" not in said.casefold() and "quimera ñandú" not in said.casefold()
    assert "src/c.py:2: término n.º 1 (línea 2 de la lista)" in said
    assert "nombre de archivo src/«término n.º 2».txt" in said and "término n.º 2 (línea 4 de la lista)" in said
    assert "EXPORTACIÓN PARADA" in said
    assert not (tmp_path / "copia").exists()


def test_a_term_in_an_excluded_path_is_censored_in_the_summary(private, terms, tmp_path, capsys):
    commit(private, {"aaa/Zafiro-Inventado.md": "fuera de la lista\n"})
    assert run(private, terms, "--destino", str(tmp_path / "copia")) == 0
    said = "".join(capsys.readouterr())
    assert "zafiro-inventado" not in said.casefold() and "aaa/«término n.º 1».md" in said


def test_censoring_survives_overlaps_and_case_folding():
    terms = exportar.Terms([(1, "abcd"), (2, "cdef"), (3, "straße")])
    assert terms.censor("x ABCDEF y STRASSE z") == "x «término n.º 1, término n.º 2» y «término n.º 3» z"
    assert terms.found("Straße") == [3]


@pytest.mark.parametrize("text", [None, "# solo comentarios\n\n"])
def test_without_a_list_of_terms_nothing_is_exported(private, tmp_path, capsys, text):
    path = tmp_path / "lista.txt"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    assert run(private, path, "--destino", str(tmp_path / "copia")) == 1
    assert "EXPORTACIÓN PARADA" in capsys.readouterr().out
    assert not (tmp_path / "copia").exists()


def test_without_gitleaks_installed_it_stops(private, terms, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(exportar, "find_gitleaks", lambda: None)
    assert run(private, terms, "--destino", str(tmp_path / "copia"), gates=("--sin-pruebas",)) == 1
    assert "gitleaks no está instalado" in capsys.readouterr().out
    assert not (tmp_path / "copia").exists()


def test_the_tests_run_in_a_second_copy_and_stop_the_export_when_they_fail(private, terms, tmp_path, capsys,
                                                                           monkeypatch):
    litter = "open('basura.txt', 'w').write('x')"
    monkeypatch.setattr(exportar, "TESTS", (("falsas", [sys.executable, "-c", litter]),))
    assert run(private, terms, "--destino", str(tmp_path / "bien"), gates=("--sin-gitleaks",)) == 0
    assert "basura.txt" not in contents(tmp_path / "bien")
    monkeypatch.setattr(exportar, "TESTS", (("falsas", [sys.executable, "-c", "raise SystemExit(3)"]),))
    assert run(private, terms, "--destino", str(tmp_path / "mal"), gates=("--sin-gitleaks",)) == 1
    assert "pruebas: FALLAN" in capsys.readouterr().out
    assert not (tmp_path / "mal").exists()


def test_a_destination_with_things_in_it_is_left_alone(private, terms, tmp_path):
    put(tmp_path, {"ocupada/mio.txt": "mío\n"})
    assert run(private, terms, "--destino", str(tmp_path / "ocupada")) == 1
    assert contents(tmp_path / "ocupada") == {"mio.txt": "mío\n"}


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    repo = tmp_path / "publico-clone"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, {"src/viejo.py": "ya no existe\n", "src/a.py": "antes\n", ".gitignore": "docs/\n"})
    return repo


def test_a_public_clone_is_synced_and_left_staged(private, terms, clone, capsys):
    commit(private, {"publico/.gitignore": "docs/\n"})                      # it ignores something that is exported
    head = git(clone, "rev-parse", "HEAD")
    assert run(private, terms, "--repo", str(clone)) == 0
    out = contents(clone)
    assert "src/viejo.py" not in out and out[".gitignore"] == "docs/\n"
    assert out["src/a.py"] == "print('a')\n" and out["README.md"] == "el README público\n"
    assert git(clone, "rev-parse", "HEAD") == head                                    # no commit
    status = git(clone, "status", "--porcelain", "--untracked-files=all").splitlines()
    assert "D  src/viejo.py" in status and "A  docs/uno.md" in status                 # even if its .gitignore says no
    assert all(line[1] == " " for line in status)                                     # everything is staged
    assert "status --short" in capsys.readouterr().out


def test_a_clone_with_pending_work_is_not_touched(private, terms, clone, capsys):
    put(clone, {"apunte.txt": "a medias\n"})
    assert run(private, terms, "--repo", str(clone)) == 1
    assert "cambios sin commit" in capsys.readouterr().out
    assert contents(clone)["src/viejo.py"] == "ya no existe\n"


def test_the_private_repository_or_a_clone_of_it_is_refused(private, terms, tmp_path, capsys):
    twin = tmp_path / "gemelo"
    subprocess.run(["git", "clone", "-q", str(private), str(twin)], check=True, capture_output=True)
    for target in (private, twin):
        assert run(private, terms, "--repo", str(target)) == 1
        assert "comparte historial" in capsys.readouterr().out
        assert (target / "sondas" / "captura.json").is_file()


def test_a_failed_gate_leaves_the_clone_as_it_was(private, terms, clone):
    commit(private, {"src/c.py": "zafiro-inventado\n"})
    assert run(private, terms, "--repo", str(clone)) == 1
    assert not git(clone, "status", "--porcelain")


def test_the_real_allow_list():
    allow = exportar.AllowList((ROOT / exportar.ALLOW_FILE).read_text(encoding="utf-8"))
    for path in ("src/orq/cli.py", "tests/fakes/fake_cli.py", "relay/.env.example", "relay/.dockerignore",
                 "relay/test/e2e/recorrido.mjs", "android/build.ps1", "marca/logo/orq-logo-dark.svg",
                 "docs/iphone.md", "docs/capturas/orq-inicio.png", "pyproject.toml", "uv.lock", "LICENSE",
                 ".gitleaks.toml", "tools/publico/exportar.py"):
        assert allow.allows(path), path
    for path in ("README.md", "NOTAS-internas.md", "borradores/sesion-1/cuota.json", "relay/.env",
                 "relay/data/clave.json", "android/build/orq.apk", "android/firma.keystore",
                 "docs/plan-ejemplo.md", "docs/propuesta-ejemplo.md",
                 "docs/capturas/propuesta-ejemplo/1.png", "marca/muestra.png",
                 "marca/escena/capturas/nova.png", "src/orq/__pycache__/cli.pyc", "otra/cosa.txt"):
        assert not allow.allows(path), path
