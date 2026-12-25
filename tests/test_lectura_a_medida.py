"""The reading lists of the profile give parts of files (``ruta#sección``, ``ruta:10-20``) as ``--context`` does, and an
author gets of a map of the project (``[context] maps``) only what names the files of its ticket."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from conftest import git
from test_contexto_partes import GUIDE, _brief, _new, _tickets
from test_harness import commit

from orq.config import PROFILE_TEMPLATE, load_profile
from orq.core import context, maestro
from orq.core.models import AgentReq, Scope, Ticket

MAP = """# Mapa
qué vive dónde

## Motor: `src/`
texto del motor

### Centro

| Archivo | Qué hace |
|---|---|
| `hub.py` | el centro |
| `cola.py` | la cola; llama a `hub.py` |
| `src/otra/hub2.py` | otro |

### Avisos
```
| `hub.py` | dentro de un bloque no es una fila |
|---|---|
```

### Sueltos
Aquí `suelto.py` se explica en prosa.
Segunda línea.

## Web

| Archivo | Qué hace |
|---|---|
| `app.js` | la entrada |
| `ficha.js` | la ficha |

## `raro.py`
todo lo suyo
### Detalle
más de lo suyo
## Consejos
usa `orq lanza` y nada más
"""
FILES = ["src/hub.py", "src/cola.py", "src/suelto.py", "src/raro.py", "src/lanza.py", "src/nada.py", "web/app.js", "web/ficha.js"]


def _profile(repo: Path, text: str) -> None:
    (repo / "orq.toml").write_text(text, encoding="utf-8")


@pytest.fixture
def guide(repo) -> Path:
    commit(repo, "guía", **{"docs/guia.md": GUIDE})
    return repo


@pytest.fixture
def mapped(repo) -> Path:
    commit(repo, "mapa", **{"docs/mapa.md": MAP, **{name: "x\n" for name in FILES}})
    _profile(repo, '[context]\nmaps = ["docs/mapa.md"]\n')
    return repo


def _read(repo: Path, *allow: str, kind: str = "author", role: str = "autor", **more) -> context.Reading:
    ticket = Ticket(id="T-1", title="x", scope=Scope(allowed_write_globs=list(allow)), **more)
    return context.reading_list(ticket, load_profile(repo), kind=kind, role=role, touched=list(allow))


def _map(repo: Path, *allow: str, **more) -> str:
    """The text an author gets of the map; "" when it is told to read it whole."""
    reading = _read(repo, *allow, **more)
    assert reading.files == ["docs/mapa.md"]
    return reading.parts[0].text if reading.parts else ""


# -- parts of files in the lists of the profile ------------------------------------------------------------------

@pytest.mark.parametrize("lists, kind, role", [
    ("always = [{0}]", "author", "autor"), ("author = [{0}]", "author", "autor"),
    ("research = [{0}]", "research", "x"), ("reviewer = [{0}]", "reviewer", "x"),
    ("[context.roles]\nauditor = [{0}]", "reviewer", "auditor"), ("[context.paths]\n'src/**' = [{0}]", "author", "autor"),
])
@pytest.mark.parametrize("entry, first, last", [("docs/guia.md#Usar", 10, 11), ("docs/guia.md:2-4", 2, 4)])
def test_every_list_of_the_profile_gives_a_part(guide, lists, kind, role, entry, first, last):
    _profile(guide, "[context]\n" + lists.format(f'"{entry}"') + "\n")
    reading = _read(guide, "src/a.py", kind=kind, role=role)
    assert reading.files == ["docs/guia.md"] and reading.consult == [] and reading.missing == []
    assert reading.parts[0].text == "\n".join(GUIDE.split("\n")[first - 1:last])
    assert reading.tokens == 0                                          # its text is in the brief
    assert reading.parts[0].text in context._context(Ticket(id="T-1", title="x"), reading)


def test_a_part_that_cannot_be_given_does_not_break_the_profile_and_is_said(guide, capsys):
    _profile(guide, '[maestro]\nmust_read = ["docs/guia.md#Nada"]\n[context]\nauthor = ["docs/guia.md#Notas", '
                    '"docs/no.md:1-2", "docs/guia.md#Usar"]\nmaps = ["docs/guia.md#Usar"]\n'
                    '[context.paths]\n"src/**" = ["docs/guia.md:9-99"]\n')
    load_profile(guide)
    assert _new(guide) == "" and len(_tickets(guide)) == 1
    said = capsys.readouterr().err
    assert "[maestro] must_read: docs/guia.md#Nada: no hay ninguna sección «Nada»" in said
    assert "[context] author: docs/guia.md#Notas: hay 2 secciones «Notas»" in said
    assert "[context] author: docs/no.md:1-2: docs/no.md no existe" in said
    assert "[context.paths] src/**: docs/guia.md:9-99: docs/guia.md tiene 15 líneas" in said
    assert "[context] maps: docs/guia.md#Usar: un mapa se declara entero" in said
    # at launch (the scheduler says what is in ``missing``) the agent starts with the rest
    reading = _read(guide, "src/a.py")
    assert reading.files == ["docs/guia.md"] and "línea de uso" in reading.parts[0].text
    assert any("docs/guia.md#Notas (hay 2 secciones" in name for name in reading.missing)
    assert any("docs/no.md:1-2 (docs/no.md no existe)" in name for name in reading.missing)


def test_a_good_profile_says_nothing(guide, capsys):
    _profile(guide, '[maestro]\nmust_read = ["docs/guia.md#Usar"]\n[context]\nauthor = ["docs/guia.md:1-2"]\n')
    assert _new(guide) == "" and "Aviso" not in capsys.readouterr().err
    assert "lee: docs/guia.md#Usar." in maestro.build_instructions(load_profile(guide), engine="claude")


def test_the_parts_of_the_profile_pass_the_same_safety_checks(repo, tmp_path):
    outside = tmp_path / "fuera.md"
    outside.write_text("# A\nSECRETO\n", encoding="utf-8")
    commit(repo, "claves", **{"clave.pem": "# A\nSECRETO\n"})
    (repo / ".git" / "nota.md").write_text("# A\nSECRETO\n", encoding="utf-8")
    entries = [f"{outside.as_posix()}#A", ".git/nota.md:1-2", "clave.pem#A"]
    _profile(repo, f"[context]\nalways = {entries!r}\n")
    for kind in ("author", "reviewer", "research"):
        reading = _read(repo, kind=kind)
        assert reading.files == [] and "SECRETO" not in _brief(repo, reading)
        assert len(reading.missing) == 2                                # the forbidden one is left out, as when whole
    problems = "\n".join(context.profile_problems(load_profile(repo)))
    assert "fuera de la carpeta del proyecto" in problems and "carpeta .git" in problems and "clave.pem" not in problems


# -- the map -----------------------------------------------------------------------------------------------------

def test_an_author_gets_the_introduction_and_the_rows_that_name_its_file(mapped):
    assert _map(mapped, "web/app.js") == ("# Mapa\nqué vive dónde\n\n## Web\n\n| Archivo | Qué hace |\n|---|---|\n"
                                          "| `app.js` | la entrada |")
    text = _map(mapped, "src/hub.py")
    assert "| `hub.py` | el centro |\n| `cola.py` | la cola; llama a `hub.py` |" in text
    assert "## Motor: `src/`\n\n### Centro\n" in text
    assert "hub2.py" not in text and "app.js" not in text and "texto del motor" not in text


def test_a_section_in_prose_or_with_the_file_in_its_heading_is_given_whole(mapped):
    text = _map(mapped, "src/suelto.py")
    assert "Aquí `suelto.py` se explica en prosa.\nSegunda línea." in text and "hub.py" not in text
    text = _map(mapped, "src/raro.py")
    assert text.endswith("## `raro.py`\ntodo lo suyo\n### Detalle\nmás de lo suyo")


def test_the_rest_of_the_map_is_cited_to_consult(mapped):
    reading = _read(mapped, "web/app.js", "web/nuevo.js")
    assert reading.consult == ["docs/mapa.md"] and reading.tokens == 0
    brief = _brief(mapped, reading)
    size = (mapped / "docs" / "mapa.md").stat().st_size // 4
    assert f"- docs/mapa.md, solo {context.MAP_PART} (~{reading.weights[0]} tokens): su texto está aquí debajo" in brief
    assert f"- docs/mapa.md (entero, ~{size} tokens; no tiene entrada propia para web/nuevo.js)" in brief
    assert "Es el mapa del proyecto" in brief and "la ficha" not in brief


def test_the_scope_is_the_allow_with_its_patterns_and_the_files_the_ticket_cites(mapped):
    assert "`ficha.js`" in _map(mapped, "web/**") and "`app.js`" in _map(mapped, "web/**")
    assert "`ficha.js`" in _map(mapped, "web") and "hub.py" not in _map(mapped, "web")
    cited = _map(mapped, brief="falla en src/cola.py:12")
    assert "`cola.py`" in cited and "app.js" not in cited
    both = _map(mapped, "web/app.js", acceptance_criteria=["`ficha.js` sigue igual"])
    assert "`app.js`" in both and "`ficha.js`" in both
    full = _map(mapped, brief=f"mira {mapped / 'src' / 'cola.py'}")
    assert "`cola.py`" in full and "app.js" not in full


def test_a_file_without_a_row_is_looked_for_by_its_module(mapped):
    assert _map(mapped, "src/lanza.py").endswith("## Consejos\nusa `orq lanza` y nada más")


@pytest.mark.parametrize("allow", [[], ["src/nada.py"], ["docs/mapa.md"], ["**"]])
def test_without_a_known_scope_or_a_match_the_map_is_given_whole(mapped, allow):
    reading = _read(mapped, *allow)
    if allow == ["**"]:                     # everything matches: what is left out is only what names no file
        assert "`app.js`" in reading.parts[0].text and "`hub.py`" in reading.parts[0].text
        return
    size = (mapped / "docs" / "mapa.md").stat().st_size // 4
    assert reading.files == ["docs/mapa.md"] and reading.parts == {} and reading.consult == []
    assert reading.weights == {0: size} and reading.tokens == size


def test_without_the_key_and_for_who_does_not_write_nothing_changes(mapped):
    _profile(mapped, '[context]\nauthor = ["docs/mapa.md"]\n')
    reading = _read(mapped, "web/app.js")
    assert reading.files == ["docs/mapa.md"] and reading.parts == {} and reading.consult == []
    _profile(mapped, '[context]\nalways = ["docs/mapa.md"]\nmaps = ["docs/mapa.md"]\n')
    assert _map(mapped, "web/app.js")
    for kind in ("research", "reviewer"):
        reading = _read(mapped, "web/app.js", kind=kind)
        assert reading.files == ["docs/mapa.md"] and reading.parts == {}
    _profile(mapped, '[context]\nmaps = ["docs/mapa.md"]\n')
    assert _read(mapped, "web/app.js", kind="research").files == []


def test_a_ticket_that_asks_for_the_map_gets_it_whole_and_a_part_of_it_is_added(mapped):
    assert _read(mapped, "web/app.js", context_files=["docs/mapa.md"]).parts == {}
    reading = _read(mapped, "web/app.js", context_files=["docs/mapa.md#Consejos"])
    assert [part.text.split("\n")[0] for part in reading.parts.values()] == ["# Mapa", "## Consejos"]


def test_the_map_is_read_as_the_base_of_the_ticket_has_it(mapped):
    base = git(mapped, "rev-parse", "HEAD")
    commit(mapped, "otro", **{"docs/mapa.md": MAP.replace("la entrada", "la NUEVA")})
    assert "la entrada" in _map(mapped, "web/app.js", base=base) and "la NUEVA" in _map(mapped, "web/app.js")


def test_ticket_new_weighs_what_is_really_given(mapped, capsys):
    (mapped / "docs" / "mapa.md").write_text(MAP + "x" * 40_000 + "\n", encoding="utf-8")
    commit(mapped, "grande")
    _profile(mapped, '[context]\nmaps = ["docs/mapa.md"]\nwarn_tokens = 5000\n')
    ticket = Ticket(id="T-1", title="x", kind="implement", author=AgentReq(role="autor", engine="claude", model="haiku"))
    assert "pesan unos" in context.weight_warning(ticket, load_profile(mapped))
    ticket.scope.allowed_write_globs = ["web/app.js"]
    assert context.weight_warning(ticket, load_profile(mapped)) is None


def test_the_template_names_the_key():
    assert "# maps" in PROFILE_TEMPLATE


# -- the map of orq ----------------------------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]


def test_the_map_of_orq_has_headings_for_its_groups_and_costs_an_author_little():
    text = (ROOT / "docs" / "arquitectura.md").read_text(encoding="utf-8")
    assert not re.findall(r"^\*\*[^*]+\*\*\s*$", text, re.MULTILINE)
    profile = load_profile(ROOT).model_copy(deep=True)
    profile.context = type(profile.context)(maps=["docs/arquitectura.md"])
    ticket = Ticket(id="T-1", title="x", scope=Scope(allowed_write_globs=["src/orq/core/rsi.py"]))
    reading = context.reading_list(ticket, profile, kind="author", role="autor", touched=["src/orq/core/rsi.py"])
    assert reading.parts and sum(reading.weights.values()) + reading.tokens < 8000
    assert context.estimate_tokens(text) > 15_000
