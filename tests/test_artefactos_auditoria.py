"""What the audit of the computer's side of artefacts (T-041) found, each with the case that showed it:
a junction inside a published folder, an id used twice, never_read and case, another project's Maestro,
titles without Latin letters, two publications at once, ``.git``, a file that goes away, ids past three
digits, a slow pattern, the note on every row, and what the Maestro is told about paths."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from orq import cli
from orq.config import load_profile
from orq.core import artefactos
from orq.core.maestro import INSTRUCTIONS


def run(*args: str) -> int:
    try:
        return cli.main(list(args))
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1


def state(repo: Path) -> Path:
    return load_profile(repo).state_dir


def doc(repo: Path, name: str = "docs/plan.md", text: str = "# Plan\n") -> Path:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# -- A1: a junction inside a published folder -----------------------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="una unión (junction) es de Windows; un enlace ya se rechaza")
def test_a_junction_inside_a_published_folder_is_not_followed(repo, tmp_path):
    import _winapi

    outside = tmp_path / "fuera"
    outside.mkdir()
    (outside / "id_rsa").write_text("CLAVE PRIVADA", encoding="utf-8")      # not a never_read name
    site = repo / "preview"
    site.mkdir()
    (site / "index.html").write_text("<h1>hola</h1>", encoding="utf-8")
    _winapi.CreateJunction(str(outside), str(site / "vendor"))
    assert (site / "vendor" / "id_rsa").is_file()                          # the junction is real
    with pytest.raises(artefactos.ArtefactError, match="enlace"):
        artefactos.publish(state(repo), repo, [site], "Preview", never_read=[])
    assert artefactos.published(state(repo)) == []


# -- M1: an id is never used twice ----------------------------------------------------------------------

def test_taking_away_the_last_one_does_not_free_its_id(repo):
    plan = doc(repo)
    first = artefactos.publish(state(repo), repo, [plan], "Plan")
    second = artefactos.publish(state(repo), repo, [plan], "Otro")
    assert (first.id, second.id) == ("A-001", "A-002")
    artefactos.remove(state(repo), "A-002")
    third = artefactos.publish(state(repo), repo, [plan], "Tercero")
    assert third.id == "A-003"
    artefactos.remove(state(repo), "A-001")
    artefactos.remove(state(repo), "A-003")
    assert artefactos.publish(state(repo), repo, [plan], "Cuarto").id == "A-004"


# -- M2: never_read compares without case -----------------------------------------------------------------

@pytest.mark.parametrize("name, pattern", [(".ENV", "**/.env*"), ("claves/Clave.PEM", "**/*.pem"),
                                           ("X.KEYSTORE", "**/*.keystore"), ("Credentials.json", "**/credentials*.json")])
def test_never_read_does_not_mind_case(repo, name, pattern):
    path = doc(repo, name, "SECRETO=1")
    with pytest.raises(artefactos.ArtefactError, match="de no leer"):
        artefactos.publish(state(repo), repo, [path], "No", never_read=[pattern])
    (repo / "kit").mkdir()
    doc(repo, "kit/leeme.md")
    doc(repo, "kit/" + name.rsplit("/", 1)[-1], "SECRETO=1")
    with pytest.raises(artefactos.ArtefactError, match="de no leer"):
        artefactos.publish(state(repo), repo, [repo / "kit"], "Kit", never_read=[pattern])


# -- B1: the Maestro of another project -------------------------------------------------------------------

def test_the_maestro_of_another_project_may_not_publish_here(repo, tmp_path, monkeypatch, capsys):
    other = tmp_path / "otro"
    other.mkdir()
    monkeypatch.setenv("ORQ_MODE", "maestro")
    monkeypatch.setenv("ORQ_PROJECT", str(other))
    plan = doc(repo)
    assert run("artefacto", "add", str(plan), "--titulo", "Plan", "-C", str(repo)) == 2
    assert "otro proyecto" in capsys.readouterr().err
    assert artefactos.published(state(repo)) == []
    # its own project, yes
    monkeypatch.setenv("ORQ_PROJECT", str(repo))
    assert run("artefacto", "add", str(plan), "--titulo", "Plan", "-C", str(repo)) == 0


# -- B2: titles without Latin letters ----------------------------------------------------------------------

def test_titles_without_latin_letters_are_series_of_their_own(repo):
    plan = doc(repo)
    a = artefactos.publish(state(repo), repo, [plan], "計画")
    b = artefactos.publish(state(repo), repo, [plan], "Привет")
    c = artefactos.publish(state(repo), repo, [plan], "計画")
    assert (a.version, b.version, c.version) == (1, 1, 2)
    assert b.title == "Привет"
    assert artefactos.find(state(repo), "Привет").id == b.id
    assert artefactos.find(state(repo), "計画").id == c.id
    assert artefactos.find(state(repo), "計画 v01").id == a.id


# -- B3: two at once with the same title -------------------------------------------------------------------

def test_two_publications_at_once_with_the_same_title_are_v01_and_v02(repo, monkeypatch):
    plan = doc(repo)
    real_copy = artefactos.shutil.copyfile

    def slow_copy(src, dst):
        time.sleep(0.3)                     # the window in which the other one looks at the versions
        return real_copy(src, dst)

    monkeypatch.setattr(artefactos.shutil, "copyfile", slow_copy)
    done, errors = [], []

    def publish():
        try:
            done.append(artefactos.publish(state(repo), repo, [plan], "Plan de implementación"))
        except Exception as exc:            # noqa: BLE001 - the test says what went wrong
            errors.append(exc)

    threads = [threading.Thread(target=publish) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors
    assert sorted(a.version for a in done) == [1, 2]
    assert len({a.id for a in done}) == 2


# -- B4: .git, and a file that goes away -------------------------------------------------------------------

@pytest.mark.parametrize("given", [".git/config", ".git", "src/../.git/config"])
def test_anything_inside_git_is_refused(repo, given):
    with pytest.raises(artefactos.ArtefactError, match=r"\.git"):
        artefactos.publish(state(repo), repo, [repo / given], "Git")
    assert artefactos.published(state(repo)) == []


def test_a_file_that_goes_away_while_gathering_is_said_not_a_crash(repo, monkeypatch):
    (repo / "kit").mkdir()
    doc(repo, "kit/leeme.md")
    real_walk = os.walk

    def walk(top, **kw):
        for current, dirs, files in real_walk(top, **kw):
            yield current, dirs, files + ["se-fue.md"]

    monkeypatch.setattr(artefactos.os, "walk", walk)
    with pytest.raises(artefactos.ArtefactError, match="se-fue.md"):
        artefactos.publish(state(repo), repo, [repo / "kit"], "Kit")


# -- B5 ------------------------------------------------------------------------------------------------------

async def test_the_mark_follows_ids_past_three_digits(repo):
    from test_rc import bridge_for

    bridge, _, _ = bridge_for(repo)
    base = artefactos.folder(state(repo))
    base.mkdir(parents=True)
    for number in (998, 999, 1000):
        (base / f"A-{number:03d}.json").write_text("{}", encoding="utf-8")
    assert bridge._artifacts_mark()["last"] == "A-1000"


def test_finding_by_a_title_with_a_long_run_of_spaces_is_quick(repo):
    plan = doc(repo)
    artefactos.publish(state(repo), repo, [plan], "Plan")
    hostile = "Plan" + " " * 40_000 + "x"
    started = time.perf_counter()
    with pytest.raises(artefactos.ArtefactError):
        artefactos.find(state(repo), hostile)
    assert time.perf_counter() - started < 1.0


def test_the_note_goes_once_on_the_main_row(repo):
    plan = doc(repo)
    image = repo / "docs" / "esquema.png"
    image.write_bytes(b"\x89PNG")
    artefactos.publish(state(repo), repo, [plan, image], "Plan", note="confírmalo")
    rows = artefactos.index(state(repo), [])
    main = next(r for r in rows if r["origin"]["main"])
    rest = [r for r in rows if not r["origin"]["main"]]
    assert main["origin"]["note"] == "confírmalo"
    assert rest and all("note" not in r["origin"] for r in rest)


def test_the_maestro_is_told_to_give_absolute_paths():
    part = INSTRUCTIONS[INSTRUCTIONS.index("orq artefacto add"):][:900]
    assert "ruta absoluta" in part or "rutas absolutas" in part
