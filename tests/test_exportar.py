"""tools/publico/exportar.py on throwaway repositories: what goes out, what stays, and what stops it.

The forbidden terms here are invented: the real list lives outside the repository.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from conftest import QUIET, settle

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


def made(repo: Path, files: dict[str, str]) -> Path:
    """A new repository with one commit."""
    repo.mkdir()
    git(repo, "init", "-q")
    settle(repo, QUIET)
    commit(repo, files)
    return repo


@pytest.fixture(scope="session")
def private_template(tmp_path_factory) -> Path:
    """The repository behind ``private``, made once per worker: a test gets a copy."""
    return made(tmp_path_factory.mktemp("plantilla-exportar") / "privado", {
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


@pytest.fixture
def private(tmp_path: Path, private_template: Path) -> Path:
    return shutil.copytree(private_template, tmp_path / "privado")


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


#: a «pytest» that only writes down how it was launched
RECORDS = "import json, sys; open({log!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n'); sys.exit({code})"


@pytest.mark.parametrize(("option", "added"), [
    ((), ["-n", "8"]), (("--procesos", "3"), ["-n", "3"]), (("--procesos", "1"), []), (("--procesos", "0"), [])])
def test_pytest_runs_in_as_many_processes_as_asked(private, terms, tmp_path, monkeypatch, option, added):
    log = tmp_path / "ordenes.txt"
    code = RECORDS.format(log=str(log), code=0)
    monkeypatch.setattr(exportar, "TESTS", (("pytest", [sys.executable, "-c", code]),
                                            ("node", [sys.executable, "-c", code, "relay"])))
    assert run(private, terms, *option, gates=("--sin-gitleaks",)) == 0
    assert [json.loads(line) for line in log.read_text().splitlines()] == [added, ["relay"]]      # node, as it was


def test_a_negative_number_of_processes_stops_the_export(private, terms, capsys):
    assert run(private, terms, "--procesos", "-1") == 1
    assert "--procesos" in capsys.readouterr().out


def test_a_failure_that_says_of_no_test_is_not_repeated(private, terms, tmp_path, capsys, monkeypatch):
    log = tmp_path / "ordenes.txt"
    monkeypatch.setattr(exportar, "TESTS",
                        (("pytest", [sys.executable, "-c", RECORDS.format(log=str(log), code=1)]),))
    assert run(private, terms, gates=("--sin-gitleaks",)) == 1
    assert len(log.read_text().splitlines()) == 1
    assert "pruebas: FALLAN\n" in capsys.readouterr().out


#: a suite for a real pytest inside the copy. Each test leaves a file of its own every time it runs: two that write
#: to the same one at once lose a line on Windows
SUITE = """import os, tempfile

def seen(name):
    os.close(tempfile.mkstemp(prefix=name + '-', dir=os.environ['CORRIDAS'])[0])

def test_bien():
    seen('bien')

def test_otra():
    seen('otra')
    {body}
"""


@pytest.fixture
def real_pytest(private, tmp_path, monkeypatch):
    """Commit a small suite and run it with the real pytest and xdist; returns the names of what ran, in order."""
    for name in ("PYTEST_ADDOPTS", "PYTEST_XDIST_WORKER", "PYTEST_XDIST_WORKER_COUNT"):
        monkeypatch.delenv(name, raising=False)                   # those of the run this test is part of
    monkeypatch.setattr(exportar, "TESTS", (("pytest", [sys.executable, "-m", "pytest", "-q"]),))
    ran = tmp_path / "corridas"
    ran.mkdir()
    monkeypatch.setenv("CORRIDAS", str(ran))     # not in the suite: a path of this computer is a leftover

    def with_body(body: str):
        commit(private, {"tools/publico/publico.allow": ALLOW + "tests/**\npytest.ini\n", "pytest.ini": "[pytest]\n",
                         "tests/test_suelta.py": SUITE.format(body=body)})
        return lambda: sorted(path.name.split("-")[0] for path in ran.iterdir())
    return with_body


@pytest.mark.parametrize(("body", "processes", "code", "summary", "ran"), [
    # fails only beside others: repeated in series, alone
    ("assert 'PYTEST_XDIST_WORKER' not in os.environ", "2", 0, "pasan (1 repetida en serie)", ["bien", "otra", "otra"]),
    ("assert False", "2", 1, "FALLAN (1 repetida en serie)", ["bien", "otra", "otra"]),
    # asked to run in series, there is nothing to repeat
    ("assert False", "1", 1, "FALLAN", ["bien", "otra"]),
    # a process that dies may leave tests unrun: everything again
    ("if 'PYTEST_XDIST_WORKER' in os.environ: os._exit(1)", "2", 0, "batería entera repetida en serie",
     ["bien", "bien", "otra", "otra"]),
])
def test_what_fails_in_parallel_is_repeated_in_series(private, terms, capsys, real_pytest, body, processes, code,
                                                      summary, ran):
    names = real_pytest(body)
    assert run(private, terms, "--procesos", processes, gates=("--sin-gitleaks",)) == code
    said = capsys.readouterr().out
    assert summary in said.split("== Resumen ==")[1], said
    assert names() == ran, said
    if "repetida" in summary:
        assert "  tests/test_suelta.py::test_otra" in said


def test_a_destination_with_things_in_it_is_left_alone(private, terms, tmp_path):
    put(tmp_path, {"ocupada/mio.txt": "mío\n"})
    assert run(private, terms, "--destino", str(tmp_path / "ocupada")) == 1
    assert contents(tmp_path / "ocupada") == {"mio.txt": "mío\n"}


@pytest.fixture(scope="session")
def clone_template(tmp_path_factory) -> Path:
    return made(tmp_path_factory.mktemp("plantilla-clon") / "publico-clone",
                {"src/viejo.py": "ya no existe\n", "src/a.py": "antes\n", ".gitignore": "docs/\n"})


@pytest.fixture
def clone(tmp_path: Path, clone_template: Path) -> Path:
    return shutil.copytree(clone_template, tmp_path / "publico-clone")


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


# ---- --publicar and --push --------------------------------------------------------------------------

@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch):
    """Isolate orq config (ORQ_HOME) and global git config so tests never touch real user settings."""
    orq_home = tmp_path / "orq-home"
    orq_home.mkdir()
    monkeypatch.setenv("ORQ_HOME", str(orq_home))
    global_git = tmp_path / "global.gitconfig"
    global_git.write_text(
        "[user]\n"
        "\tname = Persona Global\n"
        "\temail = persona.global@example.invalid\n"
        "[commit]\n"
        "\tgpgsign = false\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_git))
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(var, raising=False)
    return orq_home


@pytest.fixture
def fast_gates(monkeypatch):
    """Stub gitleaks and the nested test suite so --publicar tests exercise all gates quickly."""
    monkeypatch.setattr(exportar, "find_gitleaks", lambda: "fake-gitleaks")
    monkeypatch.setattr(exportar, "gate_gitleaks", lambda say, binary, copy, report: True)
    monkeypatch.setattr(exportar, "TESTS", (("falsas", [sys.executable, "-c", "pass"]),))


@pytest.fixture(scope="session")
def remote_template(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("plantilla-remoto")
    made(folder / "publico-remoto-clone", {"src/viejo.py": "ya no existe\n", "src/a.py": "antes\n"})
    git(folder, "init", "--bare", "-q", str(folder / "remoto.git"))
    return folder


@pytest.fixture
def clone_and_remote(tmp_path: Path, remote_template: Path) -> tuple[Path, Path]:
    bare = shutil.copytree(remote_template / "remoto.git", tmp_path / "remoto.git")
    repo = shutil.copytree(remote_template / "publico-remoto-clone", tmp_path / "publico-remoto-clone")
    git(repo, "remote", "add", "origin", str(bare))
    return repo, bare


def test_publicar_uses_configured_author_not_global(private, terms, clone, isolated_env, fast_gates, capsys):
    (isolated_env / "config.toml").write_text(
        '[publico]\nautor = "Organizacion Demo"\ncorreo = "pub@org-demo.invalid"\n',
        encoding="utf-8",
    )
    code = run(private, terms, "--publicar", str(clone), "--mensaje", "Publica versión 1.0", gates=())
    assert code == 0
    said = capsys.readouterr().out
    assert "files changed" in said or "file changed" in said
    assert "sin push" in said.casefold()
    assert "git -C" in said and "push" in said

    meta = git(clone, "log", "-1", "--format=%an|%ae|%cn|%ce").strip()
    assert meta == "Organizacion Demo|pub@org-demo.invalid|Organizacion Demo|pub@org-demo.invalid"
    assert "Persona Global" not in meta
    body = git(clone, "log", "-1", "--format=%B").strip()
    assert body == "Publica versión 1.0"
    assert "Claude-Session:" not in body

    # CLI flags --autor and --correo override config.toml without touching git's global identity.
    commit(private, {"src/a.py": "print('segunda')\n"})
    code = run(
        private, terms, "--publicar", str(clone), "--mensaje", "Actualiza a.py",
        "--autor", "Equipo Publico", "--correo", "equipo@org-demo.invalid", gates=(),
    )
    assert code == 0
    meta2 = git(clone, "log", "-1", "--format=%an|%ae|%cn|%ce").strip()
    assert meta2 == "Equipo Publico|equipo@org-demo.invalid|Equipo Publico|equipo@org-demo.invalid"


def test_publicar_refuses_without_author_without_message_or_with_skipped_gates(
    private, terms, clone, isolated_env, fast_gates, capsys,
):
    head = git(clone, "rev-parse", "HEAD")

    # Missing author/email (global gitconfig has user.name/user.email, which must NEVER be used).
    assert run(private, terms, "--publicar", str(clone), "--mensaje", "hola", gates=()) == 1
    assert "falta autor y correo" in capsys.readouterr().out.casefold()
    assert git(clone, "rev-parse", "HEAD") == head

    # Only author, missing email.
    assert run(private, terms, "--publicar", str(clone), "--mensaje", "hola", "--autor", "Org", gates=()) == 1
    assert "falta correo" in capsys.readouterr().out.casefold()

    # Configure author & email for the remaining refusal checks.
    (isolated_env / "config.toml").write_text(
        '[publico]\nautor = "Org"\ncorreo = "pub@org.invalid"\n',
        encoding="utf-8",
    )

    # Missing --mensaje.
    assert run(private, terms, "--publicar", str(clone), gates=()) == 1
    assert "--mensaje" in capsys.readouterr().out
    assert git(clone, "rev-parse", "HEAD") == head

    # Refuses --sin-pruebas.
    assert run(private, terms, "--publicar", str(clone), "--mensaje", "hola", gates=("--sin-pruebas",)) == 1
    assert "--sin-pruebas" in capsys.readouterr().out
    assert git(clone, "rev-parse", "HEAD") == head

    # Refuses --sin-gitleaks.
    assert run(private, terms, "--publicar", str(clone), "--mensaje", "hola", gates=("--sin-gitleaks",)) == 1
    assert "--sin-gitleaks" in capsys.readouterr().out
    assert git(clone, "rev-parse", "HEAD") == head

    # Refuses --push without --publicar.
    assert run(private, terms, "--repo", str(clone), "--push") == 1
    assert "--push" in capsys.readouterr().out

    # Refuses --repo together with --publicar.
    assert run(private, terms, "--repo", str(clone), "--publicar", str(clone), "--mensaje", "hola", gates=()) == 1
    assert "no ambos" in capsys.readouterr().out.casefold()


def test_publicar_without_push_does_not_push_and_skips_when_unchanged(
    private, terms, clone_and_remote, isolated_env, fast_gates, capsys,
):
    repo, bare = clone_and_remote
    (isolated_env / "config.toml").write_text(
        '[publico]\nautor = "Org Publica"\ncorreo = "pub@org.invalid"\n',
        encoding="utf-8",
    )
    branch = git(repo, "symbolic-ref", "--short", "HEAD").strip()
    initial_local = git(repo, "rev-parse", "HEAD").strip()
    assert not git(bare, "for-each-ref").strip()

    # Without --push: commit is created locally, bare remote stays untouched, and prints real push -u command.
    assert run(private, terms, "--publicar", str(repo), "--mensaje", "Primera entrega", gates=()) == 0
    said = capsys.readouterr().out
    assert "sin push" in said.casefold()
    assert f"git -C {exportar.shown(repo)} push -u origin {branch}" in said
    local_after_first = git(repo, "rev-parse", "HEAD").strip()
    assert local_after_first != initial_local
    assert not git(bare, "for-each-ref").strip()

    # Running again with no changes makes no new commit.
    assert run(private, terms, "--publicar", str(repo), "--mensaje", "Sin cambios", gates=()) == 0
    assert "sin cambios" in capsys.readouterr().out.casefold()
    assert git(repo, "rev-parse", "HEAD").strip() == local_after_first


def test_publicar_uses_plumbing_ignoring_hooks_and_gpgsign(
    private, terms, clone, isolated_env, fast_gates, tmp_path,
):
    (isolated_env / "config.toml").write_text(
        '[publico]\nautor = "Org Publica"\ncorreo = "pub@org.invalid"\n',
        encoding="utf-8",
    )
    hooks = tmp_path / "ganchos"
    hooks.mkdir()
    prepare = hooks / "prepare-commit-msg"
    prepare.write_text('#!/bin/sh\necho "" >> "$1"\necho "Linea-Gancho: inyectada" >> "$1"\n', encoding="utf-8")
    prepare.chmod(0o755)
    commit_msg = hooks / "commit-msg"
    commit_msg.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    commit_msg.chmod(0o755)

    git(clone, "config", "commit.gpgsign", "true")
    git(clone, "config", "core.hooksPath", str(hooks))

    assert run(private, terms, "--publicar", str(clone), "--mensaje", "Mensaje exacto", gates=()) == 0
    raw_commit = git(clone, "cat-file", "-p", "HEAD")
    assert "gpgsig" not in raw_commit
    assert "Linea-Gancho" not in raw_commit
    assert git(clone, "log", "-1", "--format=%B").strip() == "Mensaje exacto"
    assert not git(clone, "status", "--porcelain")


def test_publicar_with_push_pushes_to_local_bare_remote(
    private, terms, clone_and_remote, isolated_env, fast_gates, capsys,
):
    repo, bare = clone_and_remote
    (isolated_env / "config.toml").write_text(
        '[publico]\nautor = "Org Publica"\ncorreo = "pub@org.invalid"\n',
        encoding="utf-8",
    )
    branch = git(repo, "symbolic-ref", "--short", "HEAD").strip()
    assert not git(bare, "for-each-ref").strip()

    assert run(private, terms, "--publicar", str(repo), "--mensaje", "Entrega con push", "--push", gates=()) == 0
    said = capsys.readouterr().out
    assert "push hecho" in said.casefold()
    local_head = git(repo, "rev-parse", "HEAD").strip()
    assert git(bare, "rev-parse", f"refs/heads/{branch}").strip() == local_head
    assert git(repo, "config", "--get", f"branch.{branch}.remote").strip() == "origin"


def test_publicar_with_push_refuses_clone_without_remote(
    private, terms, clone, isolated_env, fast_gates, capsys,
):
    (isolated_env / "config.toml").write_text(
        '[publico]\nautor = "Org Publica"\ncorreo = "pub@org.invalid"\n',
        encoding="utf-8",
    )
    head = git(clone, "rev-parse", "HEAD").strip()
    assert run(private, terms, "--publicar", str(clone), "--mensaje", "Sin remoto", "--push", gates=()) == 1
    assert "ningún remoto" in capsys.readouterr().out.casefold()
    assert git(clone, "rev-parse", "HEAD").strip() == head


def test_publicar_failed_gate_leaves_clone_and_remote_untouched(
    private, terms, clone_and_remote, isolated_env, fast_gates, capsys,
):
    repo, bare = clone_and_remote
    (isolated_env / "config.toml").write_text(
        '[publico]\nautor = "Org Publica"\ncorreo = "pub@org.invalid"\n',
        encoding="utf-8",
    )
    before_local = git(repo, "rev-parse", "HEAD").strip()

    commit(private, {"src/a.py": "# " + "RTX " + "4090\n"})
    assert run(private, terms, "--publicar", str(repo), "--mensaje", "No debe salir", "--push", gates=()) == 1
    said = capsys.readouterr().out
    assert "EXPORTACIÓN PARADA" in said
    assert git(repo, "rev-parse", "HEAD").strip() == before_local
    assert not git(bare, "for-each-ref").strip()
    assert not git(repo, "status", "--porcelain")


@pytest.mark.parametrize(
    ("extra", "expected", "secret"),
    [
        (["--mensaje", "Corrige bug en ZAFIRO-Inventado"], "términos prohibidos", "zafiro-inventado"),
        (["--mensaje", "Probado " + "en mi " + "máquina"], "medicion-personal", "máquina"),
        (["--mensaje", "Ruta C:\\Users\\" + "fulano\\repo"], "ruta-usuario", "fulano"),
        (["--mensaje", "Limpio", "--autor", "Equipo ZAFIRO-Inventado"], "términos prohibidos", "zafiro-inventado"),
        (["--mensaje", "Limpio", "--autor", "Autor " + "RTX " + "4090"], "hardware", "RTX"),
        (["--mensaje", "Limpio", "--correo", "zafiro-inventado@org.invalid"], "términos prohibidos", "zafiro-inventado"),
        (["--mensaje", "Limpio", "--correo", "build@D:" + "/privado.invalid"], "unidad-local", "privado"),
    ],
)
def test_publicar_rejects_forbidden_terms_and_restos_in_metadata(
    private, terms, clone, isolated_env, fast_gates, capsys, extra, expected, secret,
):
    (isolated_env / "config.toml").write_text(
        '[publico]\nautor = "Org Publica"\ncorreo = "pub@org.invalid"\n',
        encoding="utf-8",
    )
    head = git(clone, "rev-parse", "HEAD").strip()
    assert run(private, terms, "--publicar", str(clone), *extra, gates=()) == 1
    said = "".join(capsys.readouterr())
    assert "EXPORTACIÓN PARADA" in said
    assert expected in said
    assert secret.casefold() not in said.casefold()
    assert git(clone, "rev-parse", "HEAD").strip() == head
    assert not git(clone, "status", "--porcelain")


# ---- «restos» gate ----------------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("category", "payload", "secret_fragment"),
    [
        ("ruta-usuario", "ruta = r'C:\\Users\\" + "fulano\\proyecto\\a.py'\n", "fulano"),
        ("ruta-usuario", "ruta = r'C:\\\\\\\\Users\\\\\\\\" + "fulano\\\\\\\\proyecto\\\\\\\\a.py'\n", "fulano"),
        ("ruta-usuario", "ruta = 'C:/Users/" + "fulano/proyecto/a.py'\n", "fulano"),
        ("ruta-usuario", "ruta = '/home/" + "fulano/proyecto'\n", "fulano"),
        ("ruta-usuario", "env = 'PATH=/usr/bin:/home/" + "fulano/bin'\n", "fulano"),
        ("ruta-usuario", "scp = 'host:/home/" + "fulano/proyecto'\n", "fulano"),
        ("ruta-usuario", "ruta = '/Users/" + "fulano/proyecto'\n", "fulano"),
        ("ruta-usuario", "env = 'PATH=/usr/bin:/c/Users/" + "fulano/bin'\n", "fulano"),
        ("unidad-local", "datos = r'D:" + "\\privado\\archivo.txt'\n", "privado"),
        ("unidad-local", "datos = r'D:" + "\\\\\\\\datos\\\\\\\\archivo.txt'\n", "datos"),
        ("unidad-local", "datos = 'E:" + "/modelos/pesos.bin'\n", "modelos"),
        ("hardware", "gpu = '" + "RTX " + "4090'\n", "RTX"),
        ("hardware", "gpu = '" + "GTX " + "1080'\n", "GTX"),
        ("hardware", "placa = '" + "Jetson " + "Or" + "in'\n", "Or" + "in"),
        ("hardware", "placa = '" + "Jetson " + "Nano'\n", "Nano"),
        ("hardware", "placa = '" + "Jetson " + "AGX'\n", "AGX"),
        ("hardware", "placa = '" + "Jetson " + "Xav" + "ier'\n", "Xav" + "ier"),
        ("hardware", "placa = 'en la " + "Or" + "in va rápido'\n", "Or" + "in"),
        ("hardware", "movil = '" + "Pixel " + "8'\n", "Pixel"),
        ("hardware", "movil = '" + "Galaxy " + "S24'\n", "Galaxy"),
        ("hardware", "movil = '" + "iPhone " + "15'\n", "iPhone"),
        ("hardware", "portatil = '" + "M3 " + "Max'\n", "M3"),
        ("medicion-personal", "# tardó 2 s " + "en mi " + "máquina\n", "máquina"),
        ("medicion-personal", "# probado " + "en mi " + "equipo\n", "equipo"),
        ("medicion-personal", "# corre " + "en mi " + "tarjeta\n", "tarjeta"),
        ("medicion-personal", "# probado " + "en mi " + "placa\n", "placa"),
        ("medicion-personal", "# valor " + "medido " + "en mi escritorio\n", "medido"),
        ("medicion-personal", "# benchmark " + "on my " + "machine\n", "machine"),
        ("medicion-personal", "# tested " + "on my " + "laptop\n", "laptop"),
        ("medicion-personal", "# fps " + "on my " + "card\n", "card"),
    ],
)
def test_restos_gate_detects_each_category_without_printing_text(
    private, terms, tmp_path, capsys, category, payload, secret_fragment,
):
    commit(private, {"src/nota.py": "primera = 1\n" + payload})
    assert run(private, terms, "--destino", str(tmp_path / "copia")) == 1
    said = "".join(capsys.readouterr())
    assert f"src/nota.py:2: categoría {category}" in said
    assert "restos: FALLA" in said
    assert secret_fragment.casefold() not in said.casefold()
    assert not (tmp_path / "copia").exists()


def test_restos_gate_allows_authoring_and_safe_examples(private, terms, tmp_path, capsys):
    safe_content = (
        "STATE = 'AUTHORING'\n"
        "lower = 'authoring'\n"
        "win_ok = r'C:\\Users\\usuario\\Documents\\mi-proyecto'\n"
        "win_json4_ok = '{\"p\": \"C:\\\\\\\\Users\\\\\\\\usuario\\\\\\\\a.txt\"}'\n"
        "doc_ok = 'C:/Users/tu-usuario/proyectos'\n"
        "short_ok = r'C:\\Users\\a\\x.txt'\n"
        "example_ok = r'C:\\Users\\John Smith\\Documents\\nota.txt'\n"
        "ellipsis_ok = r'C:\\Users\\...\\proyecto\\a.py'\n"
        "c_drive_ok = r'C:\\repos\\orq'\n"
        "accent_nl = 'espera tu aprobación:\\n\\nplan'\n"
        "generic_hw = 'NVIDIA Jetson (L4T R36) y iPhone como PWA'\n"
        "url_ok = 'https://ejemplo.net/home/panel/vista'\n"
    )
    commit(private, {"src/seguro.py": safe_content})
    assert run(private, terms, "--destino", str(tmp_path / "copia")) == 0
    said = capsys.readouterr().out
    assert "restos: pasa (0 coincidencias, 0 excepciones)" in said


def test_restos_gate_respects_scoped_exceptions(capsys):
    files = {
        "tests/sintetico.py": exportar.Entry(("x = r'C:\\Users\\" + "alice\\docs'\n").encode("utf-8")),
    }
    sources = {"tests/sintetico.py": "tests/sintetico.py"}
    exc = (
        exportar.RestosException(
            path="tests/sintetico.py",
            category="ruta-usuario",
            pattern=r"^alice$",
            reason="dato de prueba",
        ),
    )
    ok, hits, excepted = exportar.gate_restos(exportar.Console(), files, sources, exceptions=exc)
    assert ok is True and hits == 0 and excepted == 1

    # A non-excepted username in the same file still fails.
    files["tests/sintetico.py"] = exportar.Entry(("x = r'C:\\Users\\" + "fulano\\docs'\n").encode("utf-8"))
    ok2, hits2, excepted2 = exportar.gate_restos(exportar.Console(), files, sources, exceptions=exc)
    assert ok2 is False and hits2 == 1 and excepted2 == 0
    said = capsys.readouterr().out
    assert "tests/sintetico.py:1: categoría ruta-usuario" in said
    assert "fulano" not in said.casefold()
