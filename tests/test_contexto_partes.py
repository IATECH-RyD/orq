"""``--context ruta#sección`` and ``ruta:10-20``: the agent gets only that part, is told so, and each reading says what
it weighs; the Maestro is told about ComfyUI only in a project that generates assets."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from conftest import git
from test_harness import commit, heard, scripted

from orq import cli
from orq.config import load_profile
from orq.core import context, evaluacion, exploracion, maestro, models as M
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, AssetSpec, Ticket

GUIDE = """# Guía
entrada
## Instalar
paso uno
```bash
# esto no es un encabezado
```
### Windows
con `winget`
## Usar
línea de uso
## Notas
a
## Notas
b
"""


@pytest.fixture
def guide(repo) -> Path:
    commit(repo, "guía", **{"docs/guia.md": GUIDE})
    return repo


def _new(repo: Path, *extra: str, kind: str = "research") -> str:
    """"" when the ticket was created; what it said otherwise."""
    try:
        code = cli.main(["ticket", "new", "--kind", kind, "--title", "x", "--agent", "claude:haiku", "--brief", "lee",
                         "-C", str(repo), *extra])
    except SystemExit as exc:
        return str(exc.code)
    assert code == 0
    return ""


def _tickets(repo: Path) -> list[Ticket]:
    return Mailbox(load_profile(repo).state_dir / "mailbox").list()


def _read(repo: Path, *names: str, kind: str = "author", **more) -> context.Reading:
    ticket = Ticket(id="T-1", title="x", context_files=list(names), **more)
    return context.reading_list(ticket, load_profile(repo), kind=kind, role="autor")


def _brief(repo: Path, reading: context.Reading) -> str:
    return context.author_brief(Ticket(id="T-1", title="x"), load_profile(repo), "C:/wt", "orq/t-1", reading)


# -- creating the ticket ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", [
    "docs/guia.md", "docs/guia.md#Instalar", "docs/guia.md#instalar", "docs/guia.md### Windows", "docs/guia.md#Windows",
    "docs/guia.md:2-4", "docs/guia.md:15-15", "docs\\guia.md#Usar", "https://ejemplo.invalid/doc#parte",
])
def test_the_whole_path_a_section_and_a_range_are_accepted(guide, name):
    assert _new(guide, "--context", name) == "", name
    assert _tickets(guide)[-1].context_files == [name]


def test_a_full_path_with_a_part_is_accepted(guide):
    assert _new(guide, "--context", f"{guide / 'docs' / 'guia.md'}#Usar") == ""


@pytest.mark.parametrize("name, said", [
    ("docs/guia.md#Instalacion", "¿querías decir «Instalar»?"),
    ("docs/guia.md#esto no es un encabezado", "no hay ninguna sección"),
    ("docs/guia.md#Notas", "hay 2 secciones «Notas»: di cuál por sus líneas (docs/guia.md:12-13, docs/guia.md:14-15)"),
    ("docs/guia.md#", "falta el nombre de la sección"),
    ("docs/guia.md:10-99", "tiene 15 líneas"),
    ("docs/guia.md:8-3", "el inicio antes que el fin"),
    ("docs/guia.md:0-3", "de 1 en adelante"),
    ("docs#Usar", "de un archivo, y docs no lo es"),
    ("docs/nada.md#Usar", "estas rutas no existen"),
    ("docs/gia.md:1-2", "(¿querías decir docs/guia.md?)"),
    ("docs/guia.md:12", "estas rutas no existen"),
])
def test_a_part_that_cannot_be_given_is_refused_and_no_ticket_is_made(guide, name, said):
    assert said in _new(guide, "--context", name)
    assert _tickets(guide) == []


def test_a_part_of_a_file_that_is_not_text_is_refused(repo):
    (repo / "dato.bin").write_bytes(b"\x00\x01\n\x02\n")
    assert "no es un archivo de texto" in _new(repo, "--context", "dato.bin:1-2")
    assert _new(repo, "--context", "dato.bin") == ""


def test_a_part_of_a_file_only_in_the_base_is_checked_there(guide):
    git(guide, "checkout", "-q", "-b", "otra")
    commit(guide, "otra", **{"solo.md": "\n\n# Uno\nx\n"})
    git(guide, "checkout", "-q", "-")
    assert "estas rutas no existen" in _new(guide, "--context", "solo.md#Uno")
    assert "tiene 4 líneas" in _new(guide, "--context", "solo.md:1-5", "--base", "otra")
    assert _new(guide, "--context", "solo.md#Uno", "--base", "otra") == ""
    reading = _read(guide, "solo.md:3-4", base="otra")
    assert reading.parts[0].text == "# Uno\nx"                  # the blank lines at the top still count


def test_a_hash_in_the_name_of_a_file_is_not_a_section(repo):
    commit(repo, "c", **{"C#.md": "# A\nb\n"})
    assert context.split_part(repo, "C#.md") == ("C#.md", None)
    assert context.split_part(repo, "C#.md#A") == ("C#.md", "A")
    assert context.split_part(repo, "C#.md:1-1") == ("C#.md", (1, 1))


# -- what the agent gets ---------------------------------------------------------------------------------------

def test_an_author_gets_only_the_section_and_knows_it_is_a_part(guide):
    reading = _read(guide, "docs/guia.md#Instalar")
    text = "## Instalar\npaso uno\n```bash\n# esto no es un encabezado\n```\n### Windows\ncon `winget`"
    assert reading.files == ["docs/guia.md"] and reading.parts[0].text == text
    assert reading.weights == {0: len(text) // 4} and reading.tokens == 0    # its text is in the brief already
    brief = _brief(guide, reading)
    assert (f"- docs/guia.md, solo sección «Instalar» (líneas 3-9) (~{len(text) // 4} tokens): su texto está aquí "
            f"debajo") in brief
    assert f"### Parte de docs/guia.md: sección «Instalar» (líneas 3-9)\n````\n{text}\n````\n" in brief
    assert "está en tu copia, consúltalo solo si lo necesitas" in brief
    assert "línea de uso" not in brief and "entrada\n" not in brief


def test_an_author_gets_only_the_range_and_several_parts_of_a_file(guide):
    reading = _read(guide, "docs/guia.md:10-11", "docs/guia.md#Windows", "docs/guia.md:10-11")
    assert reading.files == ["docs/guia.md", "docs/guia.md"]
    brief = _brief(guide, reading)
    assert "### Parte de docs/guia.md: líneas 10-11\n```\n## Usar\nlínea de uso\n```\n" in brief
    assert "### Windows\ncon `winget`" in brief and "paso uno" not in brief


def test_a_whole_reading_says_its_weight_and_wins_over_its_parts(guide):
    reading = _read(guide, "docs/guia.md", "docs/guia.md#Usar")
    size = (guide / "docs" / "guia.md").stat().st_size // 4
    assert reading.files == ["docs/guia.md"] and reading.parts == {} and reading.tokens == size
    brief = _brief(guide, reading)
    assert f"- docs/guia.md (~{size} tokens)\n" in brief and "### Parte de" not in brief


def test_a_reviewer_is_pointed_at_the_part_to_consult(guide):
    reading = _read(guide, "docs/guia.md#Usar", kind="reviewer")
    assert reading.files == [] and reading.consult == ["docs/guia.md"] and reading.tokens == 0
    assert reading.consult_notes == {0: " (solo sección «Usar» (líneas 10-11), ~5 tokens)"}
    assert "línea de uso" not in context._context(Ticket(id="T-1", title="x"), reading)
    whole = _read(guide, "docs/guia.md", kind="reviewer")
    assert whole.consult_notes[0].startswith(" (~") and whole.consult == ["docs/guia.md"]


def test_a_section_that_is_gone_at_launch_is_said_and_the_file_is_not_read_whole(guide):
    reading = _read(guide, "docs/guia.md#Borrada")
    brief = _brief(guide, reading)
    assert "- docs/guia.md: solo sección «Borrada», que orq no encuentra ahora en el archivo" in brief
    assert "paso uno" not in brief and reading.tokens == 0 and reading.weights == {}


def test_a_part_of_a_forbidden_file_stays_forbidden(repo):
    commit(repo, "claves", **{"sub/clave.pem": "# A\nSECRETO\n", "Otra.PEM": "SECRETO\n", "bien.md": "x\n"})
    for name in ("sub/clave.pem#A", "sub/clave.pem:1-2", "Otra.PEM:1-1", "sub/../sub/clave.pem:1-2",
                 str(repo / "sub" / "clave.pem") + ":1-2"):
        for kind in ("author", "reviewer", "research"):
            reading = _read(repo, name, kind=kind)
            assert reading.files == [] and reading.consult == [] and "SECRETO" not in _brief(repo, reading), name
    # nor is it opened to check the part: the ticket is accepted as when the file is named whole
    assert _new(repo, "--context", "sub/clave.pem#NoEsta") == ""


def _delivery(repo: Path) -> Path:
    report = load_profile(repo).state_dir / "deliveries" / "T-009-auditor-r0.md"
    report.parent.mkdir(parents=True)
    report.write_text("# A\nuno\n# B\ndos\n", encoding="utf-8")
    return report


def test_a_report_of_orqs_deliveries_is_accepted_whole_and_in_part(repo):
    report = _delivery(repo)
    for name in (str(report), f"{report}#B", f"{report}:1-2"):
        assert _new(repo, "--context", name) == "", name
    assert _read(repo, str(report)).files == [report.as_posix()]
    assert _read(repo, f"{report}:1-2").parts[0].text == "# A\nuno"


def test_a_delivery_gives_its_part_and_opens_its_folder(repo):
    report = _delivery(repo)
    ticket = Ticket(id="T-1", title="x", context_files=[f"{report}#B"])
    assert context.outside_dirs(ticket, repo) == [report.parent.resolve()]
    reading = _read(repo, f"{report}#B")
    assert reading.files == [report.as_posix()] and reading.parts[0].text == "# B\ndos"
    reading.files = [".orq/contexto/informe.md"]                 # what the scheduler does for an agy agent
    assert "### Parte de .orq/contexto/informe.md: sección «B» (líneas 3-4)" in _brief(repo, reading)


# -- orq reads a part itself: only from the project and its deliveries, never from .git --------------------------

def _link(link: Path, target: Path) -> None:
    """A folder that leads to another: a junction on Windows, where a symbolic link asks for a privilege."""
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.fixture
def outside(repo, tmp_path) -> Path:
    """A folder next to the project, with a file whose name says nothing."""
    folder = tmp_path / "fuera"
    folder.mkdir()
    (folder / "nota.md").write_text("# A\nSECRETO\n", encoding="utf-8")
    return folder


def _refused(repo: Path, name: str, said: str) -> None:
    """Refused when the ticket is created, and again when a ticket that already has it is launched."""
    for part in ("#A", ":1-2"):
        assert said in _new(repo, "--context", name + part), name + part
        for kind in ("author", "reviewer", "research"):
            reading = _read(repo, name + part, kind=kind)
            assert (reading.files, reading.consult, reading.parts) == ([], [], {}), name + part
            brief = _brief(repo, reading)
            assert "SECRETO" not in brief and "## Lectura que falta" in brief and said in brief
        assert context.outside_dirs(Ticket(id="T-1", title="x", context_files=[name + part]), repo) == []
    assert _tickets(repo) == []


def test_a_part_of_a_file_outside_the_project_is_refused(repo, outside):
    said = "fuera de la carpeta del proyecto y de la de entregas de orq"
    up = os.path.relpath(outside / "nota.md", repo)
    assert up.startswith("..")
    for name in (up, up.replace(os.sep, "/"), str(outside / "nota.md"), (outside / "nota.md").as_posix()):
        _refused(repo, name, said)
    # the rest of orq's own folder is not its deliveries
    state = load_profile(repo).state_dir
    (state / "otra.md").parent.mkdir(parents=True, exist_ok=True)
    (state / "otra.md").write_text("# A\nSECRETO\n", encoding="utf-8")
    _refused(repo, str(state / "otra.md"), said)
    _refused(repo, str(state / "deliveries" / ".." / "otra.md"), said)


def test_a_part_reached_through_a_link_that_leads_outside_is_refused(repo, outside):
    _link(repo / "enlace", outside)
    assert (repo / "enlace" / "nota.md").is_file()
    for name in ("enlace/nota.md", str(repo / "enlace" / "nota.md")):
        _refused(repo, name, "fuera de la carpeta del proyecto")
    deliveries = load_profile(repo).state_dir / "deliveries"
    deliveries.mkdir(parents=True)
    _link(deliveries / "T-001", outside)
    _refused(repo, str(deliveries / "T-001" / "nota.md"), "fuera de la carpeta del proyecto")


def test_a_part_reached_through_a_symbolic_link_to_a_file_is_refused(repo, outside):
    try:
        (repo / "nota.md").symlink_to(outside / "nota.md")
    except OSError:
        pytest.skip("este Windows no deja crear enlaces simbólicos sin privilegio")
    _refused(repo, "nota.md", "fuera de la carpeta del proyecto")


def test_a_part_of_a_file_in_git_is_refused(repo):
    (repo / ".git" / "nota.md").write_text("# A\nSECRETO\n", encoding="utf-8")
    (repo / "docs").mkdir(exist_ok=True)
    _link(repo / "docs" / "g", repo / ".git")
    assert "carpeta .git" in _new(repo, "--context", ".git/config:1-2")
    names = [".git/nota.md", "docs/../.git/nota.md", str(repo / ".git" / "nota.md"), "docs/g/nota.md"]
    if sys.platform == "win32":
        names += [".GIT/nota.md", ".git\\nota.md"]
    for name in names:
        _refused(repo, name, "pasa por una carpeta .git")


def test_a_link_that_changes_after_the_ticket_was_created_gives_nothing(repo, outside):
    inside = repo / "docs"
    inside.mkdir(exist_ok=True)
    (inside / "nota.md").write_text("# A\nbien\n", encoding="utf-8")
    _link(repo / "enlace", inside)                                       # a link that stays in the project is fine
    assert _new(repo, "--context", "enlace/nota.md#A") == ""
    ticket = _tickets(repo)[0]

    def brief() -> str:
        return _brief(repo, context.reading_list(ticket, load_profile(repo), kind="author", role="autor"))

    assert "bien" in brief()
    os.rmdir(repo / "enlace") if sys.platform == "win32" else (repo / "enlace").unlink()
    _link(repo / "enlace", outside)
    assert "SECRETO" not in brief() and "fuera de la carpeta del proyecto" in brief()


@pytest.mark.skipif(sys.platform != "win32", reason="en Windows las rutas no distinguen mayúsculas")
def test_the_place_of_a_part_does_not_mind_case_on_windows(guide):
    assert _new(guide, "--context", str(guide / "docs" / "guia.md").upper() + "#Usar") == ""
    assert _new(guide, "--context", str(_delivery(guide)).upper() + "#B") == ""


def test_a_whole_file_outside_the_project_is_still_only_named(repo, outside):
    name = str(outside / "nota.md")
    assert _new(repo, "--context", name) == ""
    reading = _read(repo, name)
    assert reading.files == [Path(name).as_posix()] and "SECRETO" not in _brief(repo, reading)


async def test_the_brief_that_reaches_the_agent_carries_only_the_part(guide, tmp_path, monkeypatch):
    log = tmp_path / "visto.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    hub, scheduler, _ = scripted(guide)
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar", context_files=["docs/guia.md#Usar"],
                              author=AgentReq(model="opus", role="investigador")))
    final = await scheduler.run_ticket("T-001")
    brief = heard(log)[-1]["text"]
    assert "línea de uso" in brief and "paso uno" not in brief
    assert final.runs[0].brief_tokens == len(brief) // 4         # the part is counted once
    await hub.stop_all()


def test_ticket_new_warns_of_the_total(guide, capsys):
    (guide / "orq.toml").write_text("[context]\nwarn_tokens = 2000\n", encoding="utf-8")
    (guide / "grande.md").write_text("# A\n" + "x" * 40_000 + "\n# B\ncorto\n", encoding="utf-8")
    assert _new(guide, "--context", "grande.md#B") == ""
    assert "pesan unos" not in capsys.readouterr().err
    for name in ("grande.md", "grande.md#A"):
        assert _new(guide, "--context", name) == ""
        assert "y su lectura pesan unos" in capsys.readouterr().err, name


# -- the Maestro and ComfyUI -----------------------------------------------------------------------------------

#: the safety sentence of rule 6, which every Maestro is told whether or not its project generates assets
CARD_RULE = ("\n6. La tarjeta gráfica es de Unity primero. Nunca arranques ComfyUI ni Ollama, ni llames a su API, ni pidas "
             "a un\n   agente que lo haga")


def test_the_maestro_hears_of_asset_tickets_only_where_they_are_used(repo):
    plain = maestro.build_instructions(load_profile(repo))
    for word in ("--asset-type", "ticket asset", "Lo generado no entra"):
        assert word not in plain
    assert CARD_RULE + ".\n7. Cuando" in plain and "`orq gpu`" in plain
    (repo / "orq.toml").write_text("[comfy]\nport = 8188\n", encoding="utf-8")
    using = maestro.build_instructions(load_profile(repo))
    # each piece where it was: among the ticket types, and after the safety sentence
    assert "no integrarla)\n" + maestro.ASSET_TYPES + "    opciones: --criteria" in using
    assert CARD_RULE + maestro.ASSET_RULE + "\n7. Cuando" in using
    # and nothing else changes between the two
    assert using.replace(maestro.ASSET_TYPES, "").replace(maestro.ASSET_RULE, ".") == plain
    for text in (plain, using):
        rules = text.split("\nReglas:\n")[1]
        assert [n for n in range(1, 12) if f"\n{n}. " in "\n" + rules] == list(range(1, 12))
        assert "--context <ruta[#sección|:inicio-fin]> (repetible)" in text


def test_the_section_orq_init_writes_does_not_count_but_an_asset_ticket_does(repo):
    (repo / "orq.toml").write_text("[comfy]\n# port = 8188\n", encoding="utf-8")
    profile = load_profile(repo)
    assert not maestro.uses_assets(profile)
    Mailbox(profile.state_dir / "mailbox").create(Ticket(
        id="T-001", kind="asset", title="losa", state=M.DONE, asset=AssetSpec(type="texture", name="T_A", prompt="p")))
    assert maestro.uses_assets(load_profile(repo))
    assert "--asset-type texture" in maestro.build_instructions(load_profile(repo))


# -- who else reads the paths of --context ---------------------------------------------------------------------

@pytest.mark.parametrize("part", ["src/calc.py:1-1", "docs/guia.md#Usar", "docs/guia.md:2-4"])
@pytest.mark.parametrize("part_first", [False, True])
def test_the_overlap_of_two_tickets_is_seen_through_the_part(guide, capsys, part, part_first):
    path = context.split_part(guide, part)[0]
    pair = [("--context", part), ("--allow", path)]
    for args in pair if part_first else pair[::-1]:
        capsys.readouterr()
        assert _new(guide, *args, "--sin-revision", "--no-explorar", "--by", "humano", kind="implement") == ""
    assert f"T-002 toca lo mismo que T-001 «x» (en cola): {path}." in capsys.readouterr().err


def test_a_document_with_a_part_does_not_count_as_code_in_the_prior_difficulty(guide):
    ticket = Ticket(id="T-1", title="x", context_files=["docs/guia.md#Usar", "docs/guia.md:1-2"])
    assert evaluacion.prior_band(ticket, root=guide)["paths"] == 0
    assert _new(guide, "--context", "docs/guia.md#Usar") == ""              # and so does orq ticket new
    assert _tickets(guide)[-1].prior["paths"] == 0
    code = Ticket(id="T-2", title="x", context_files=["src/calc.py:1-1", "src/calc.py"])
    assert evaluacion.prior_band(code, root=guide)["paths"] == 1            # a file and its part are one


@pytest.mark.parametrize("name", ["pyproject.toml:1-5", "pyproject.toml#project", "pyproject.toml"])
def test_a_part_of_a_reserved_file_is_still_reserved_for_the_exploration(repo, name):
    (repo / "pyproject.toml").write_text("# project\n" * 6, encoding="utf-8")
    (repo / "orq.toml").write_text('[integrate]\nreserved = ["pyproject.toml"]\n', encoding="utf-8")
    ticket = Ticket(id="T-1", kind="implement", title="x", context_files=[name])
    assert exploracion.forbidden_by(ticket, load_profile(repo)) == "pyproject.toml cae en pyproject.toml"
