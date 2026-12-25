"""The rules every author's brief carries, in every project (core/context.py ``_general_rules``): they used to live in
one project's ``author_rules``. Each appears only when it applies; the gates it names are the scheduler's own."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from conftest import git

from orq.config import load_profile
from orq.core import compuertas, context, maestro, models as M, rsi
from orq.core.hub import Hub
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler


def _profile(tmp_path: Path, toml: str = ""):
    (tmp_path / "orq.toml").write_text(toml, encoding="utf-8")
    return load_profile(tmp_path)


def _brief(profile, ticket: Ticket | None = None) -> str:
    ticket = ticket or Ticket(id="T-1", kind="implement", title="x", author=AgentReq(model="opus"))
    brief = context.author_brief(ticket, profile, "wt", "orq/t-1")
    return brief[brief.index("## Reglas"):brief.index("## Entrega")]


BACKGROUND = "No dejes nada corriendo en segundo plano ni termines tu turno con una orden a medias"
PRIVATE = "No copies valores privados (claves, tokens, contraseñas, datos personales)"
DOCS = "actualízala en el mismo cambio"


def test_every_brief_carries_the_fixed_rules_whatever_the_profile(tmp_path):
    rules = _brief(_profile(tmp_path))
    for text in (BACKGROUND, PRIVATE, DOCS, "Corre las pruebas en primer plano y espera su resultado"):
        assert text in rules
    # the three that were there stay first, and the rest of the brief is still there
    assert rules.index("No hagas push ni fusiones ramas") < rules.index(BACKGROUND) < rules.index(DOCS)


def test_the_gates_rule_is_there_only_when_the_ticket_will_have_gates(tmp_path):
    bare = _brief(_profile(tmp_path))
    assert "orq pasa estas compuertas" not in bare
    with_gates = _brief(_profile(tmp_path, "[gates.unit]\ncmd = 'x'\ndefault = true\n[gates.lint]\ncmd = 'y'\ndefault = true\n"))
    assert "orq pasa estas compuertas, en este orden: `unit`, `lint`." in with_gates
    assert "No las ejecutes enteras por tu cuenta: corre solo las pruebas de lo que tocaste y di en tu entrega cuáles" in with_gates
    # a validator is not given the profile's default gates: its tests do not compile yet
    validator = Ticket(id="T-2", kind="validator", title="v", author=AgentReq(model="opus"))
    assert "orq pasa estas compuertas" not in _brief(_profile(tmp_path, "[gates.unit]\ncmd = 'x'\ndefault = true\n"), validator)
    # a gate that is not a default and nobody asked for does not appear
    assert "orq pasa" not in _brief(_profile(tmp_path, "[gates.extra]\ncmd = 'x'\n"))


def test_the_gates_rule_says_when_a_gate_only_runs_for_some_changes(tmp_path):
    profile = _profile(tmp_path, "[gates.cs]\ncmd = 'x'\ndefault = true\nwhen = ['**/*.cs', 'tools/**']\n")
    assert "`cs` (solo si el cambio toca `**/*.cs`, `tools/**`)" in _brief(profile)


def test_the_gates_rule_adds_how_long_a_gate_usually_takes_when_orq_has_the_history(tmp_path):
    profile = _profile(tmp_path, "[gates.unit]\ncmd = 'x'\ndefault = true\n[gates.lint]\ncmd = 'y'\ndefault = true\n")
    lines = [json.dumps({"gates": [{"gate": "unit", "ok": True, "seconds": s}, {"gate": "lint", "ok": True, "seconds": 2}]})
             for s in (500, 540, 560)]
    lines.append(json.dumps({"gates": [{"gate": "unit", "ok": False, "seconds": 9999}]}))       # a failure does not count
    (profile.state_dir).mkdir(parents=True, exist_ok=True)
    (profile.state_dir / "retro.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    rules = _brief(profile)
    assert "`unit` (tarda unos 9 min)" in rules and "`lint` (tarda unos 2 s)" in rules
    # fewer than three passes say nothing: no figure from one lucky run
    (profile.state_dir / "retro.jsonl").write_text(lines[0] + "\n", encoding="utf-8")
    assert "tarda" not in _brief(profile)


def test_the_rule_for_catching_up_follows_the_profile(tmp_path):
    sentence = "orq pone tu rama al día sobre la rama del proyecto antes de las compuertas: no hagas rebase ni merge"
    assert sentence in _brief(_profile(tmp_path))                          # on by default
    assert sentence not in _brief(_profile(tmp_path, "[integrate]\ncatch_up = false\n"))


def test_the_rule_for_reserved_files_lists_them_and_only_appears_with_them(tmp_path):
    assert "los cambia solo la persona" not in _brief(_profile(tmp_path))
    rules = _brief(_profile(tmp_path, "[integrate]\nreserved = ['pyproject.toml', 'docs/NOVEDADES.md']\n"))
    assert ("Estos archivos los cambia solo la persona: `pyproject.toml`, `docs/NOVEDADES.md`. No los toques; si tu cambio "
            "los necesita (una versión, una línea de novedades), dilo en tu entrega con el texto que propones.") in rules


def test_a_profile_that_already_has_these_rules_in_author_rules_breaks_nothing(tmp_path):
    profile = _profile(tmp_path, f'[project]\nauthor_rules = ["{DOCS}.", "Regla propia del proyecto."]\n')
    rules = _brief(profile)
    assert "- Regla propia del proyecto.\n" in rules
    assert rules.count(DOCS) == 2                                          # repeated, harmless
    assert rules.index(DOCS) < rules.index("Regla propia del proyecto")    # the project's rules still come after


def test_the_rule_on_documentation_gives_way_to_what_the_brief_says(tmp_path):
    """In a batch the Maestro asks each author to leave the shared documents alone: the fixed rule must not fight it."""
    assert f"{DOCS}, salvo que el encargo diga otra cosa." in _brief(_profile(tmp_path))


def test_the_maestro_is_told_of_the_phone_and_how_long_informative_notices_wait(tmp_path):
    flat = " ".join(maestro.build_instructions(_profile(tmp_path)).split())
    assert "orq telefono <estado|captura|toca|desliza|escribe|tecla|instala|abre|registro|grabar>" in flat
    assert "Un autor lo usa si su ticket lleva --lock phone" in flat
    assert "solo salen solos sin tickets en marcha" in flat and "15 min" not in flat.split("orq rsi")[0]


def test_the_maestro_is_told_not_to_ask_authors_for_the_gates_nor_to_catch_up():
    flat = " ".join(maestro.INSTRUCTIONS.split())
    assert "No le pidas ejecutar las compuertas del proyecto ni la batería completa" in flat
    assert "orq las pasa al entregar y al integrar" in flat
    assert "Tampoco le pidas poner la rama al día" in flat


# -- context hygiene: what an agent reads stays in its conversation and is read again on every turn ----------------------

OUTPUTS = ("de pruebas y órdenes ruidosas pide la salida breve (modo silencioso, solo el final o filtrada por lo que "
           "buscas")


def test_every_brief_asks_for_short_outputs_whatever_the_profile_and_the_engine(tmp_path):
    ticket = Ticket(id="T-1", kind="implement", title="x", author=AgentReq(model="opus"))
    profile = _profile(tmp_path)
    for engine in ("claude", "agy", "codex", "ollama"):
        brief = context.author_brief(ticket, profile, "wt", "orq/t-1", engine=engine)
        assert OUTPUTS in brief
        assert "no vuelques archivos ni registros enteros: lee el trozo que necesitas" in brief


def _delivery(tmp_path: Path) -> str:
    brief = context.author_brief(Ticket(id="T-1", kind="implement", title="x", author=AgentReq(model="opus")),
                                 _profile(tmp_path), "wt", "orq/t-1")
    return brief[brief.index("## Entrega"):]


def test_the_delivery_asked_for_is_short_and_always_the_same_shape(tmp_path):
    asked = _delivery(tmp_path)
    titles = re.findall(r"^- `(## [^`]+)`", asked, re.M)
    assert titles == ["## Qué hice", "## Comprobado", "## Sin verificar", "## Decisiones y pendientes", "## Lecciones"]
    for text in ("unas 40 líneas como orientación", "2 o 3 líneas", "con cifras (comando y resultado)",
                 "qué queda abierto", "quien toque esta zona después", "una línea de novedades",
                 "No repitas el encargo ni describas el diff línea a línea", "No afirmes nada que no hayas comprobado"):
        assert text in asked
    assert f"la línea `{context.PERMISSION_MARK}`, va la primera, antes de los apartados" in asked


def test_orq_still_reads_from_a_delivery_of_that_shape_what_it_read_before(tmp_path):
    """The titles the brief asks for are the ones orq looks for: the lessons (orq rsi), what was left unchecked and
    the permission mark, which counts only on the first line."""
    lesson = "Las pruebas de texto del encargo se rompen al mover un título de sección."
    titles = re.findall(r"^- `(## [^`]+)`", _delivery(tmp_path), re.M)
    bodies = {"## Sin verificar": "- la suite entera no se ejecutó", "## Lecciones": f"- {lesson}"}
    report = "\n\n".join(f"{t}\n{bodies.get(t, 'Algo.')}" for t in titles) + "\n"
    assert context.unverified(report) == "la suite entera no se ejecutó"
    assert context.blocked_by(report, []) is None
    assert context.blocked_by(f"{context.PERMISSION_MARK} usar `npm` para probar\n\n{report}", []) == "usar `npm` para probar"
    profile = _profile(tmp_path)
    folder = profile.state_dir / "deliveries"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "T-007-autor-r0.md").write_text(report, encoding="utf-8")
    Mailbox(profile.state_dir / "mailbox").create(Ticket(id="T-007", title="x", state=M.DONE))    # only closed ones count
    assert [p.memory for p in rsi.lesson_proposals(profile)] == [f"Lección de T-007: {lesson}"]


def test_the_maestro_is_told_to_batch_small_changes_and_to_check_with_bounded_queries():
    flat = " ".join(maestro.INSTRUCTIONS.split())
    for text in ("Varios cambios pequeños y relacionados (misma zona, mismo riesgo) van en un solo ticket, no uno por cambio",
                 "compruébalo con consultas acotadas (el resumen de cambios, el archivo o la función clave, una búsqueda)",
                 "no volcando diffs ni registros enteros",
                 "para un cambio grande o de riesgo, encarga la auditoría y lee su veredicto"):
        assert text in flat
    # it says how to check for less, never to stop checking: rule 4 stands as it was
    assert ("4. Lo que afirma un agente no es un hecho hasta que lo respalda una prueba: pide evidencia y compruébala."
            in maestro.INSTRUCTIONS)


def test_the_maestro_is_told_one_author_by_default_contract_first_and_docs_at_the_end(tmp_path):
    """The three rules on splitting work, inside rule 2 of what the Maestro really receives, whatever its engine."""
    for engine in ("claude", "agy", "codex"):
        text = maestro.build_instructions(_profile(tmp_path), engine=engine)
        rule = text[text.index("\n2. "):text.index("\n3. ")]
        added = rule[rule.index("   Reparto: "):]
        assert len(added) <= 900                        # read again on every turn: each word costs
        one, rest = " ".join(added.split()).split(" Contrato primero: ")
        contract, docs = rest.split(" En una tanda de varios, ")
        for part, texts in (
            (one, ("por defecto, un solo autor", "de 2 a 4 como mucho", "solo si las partes caen en archivos o zonas distintas",
                   "lo que comparten cabe en un contrato escrito", "cada una se prueba por separado",
                   "el total es demasiado grande para un autor", "Leer, investigar y revisar sí se reparten siempre")),
            (contract, ("si dos o más", "un primer ticket fija solo eso", "estructuras de datos", "casos de ejemplo",
                        "una prueba que lo compruebe", "los demás, a la vez, con --despues-de ese")),
            (docs, ("el autor no toque la documentación compartida ni las novedades (README, docs, registro de cambios)",
                    "deje el texto propuesto en su informe",
                    "un ticket final los aplica contrastándolos con el código")),
        ):
            for said in texts:
                assert said in part


def test_the_maestro_starts_cheap_too_on_research_and_on_reviews_of_small_changes_without_preferring_a_laboratory():
    text = maestro.INSTRUCTIONS
    rule = " ".join(text[text.index("\n3. "):text.index("\n4. ")].split())
    cost = rule[rule.index("Coste:"):rule.index("{evaluation}")]
    added = cost[cost.index("Lo mismo en research"):]
    assert ("Lo mismo en research y en auditorías y revisiones de cambios pequeños fuera de rutas de riesgo: empieza por "
            "el modelo más barato de ese laboratorio; el más capaz queda para informes o auditorías de cambios grandes o "
            "de riesgo.") in added
    for name in ("anthropic", "google", "openai", "claude", "opus", "sonnet", "haiku", "gemini", "carbon", "neon",
                 "codex", "agy"):
        assert name not in added.lower()


# -- the list the author is told is the one the scheduler runs ----------------------------------------------------------

def _told(brief_rules: str) -> list[str]:
    line = re.search(r"orq pasa estas compuertas, en este orden: (.*?)\. No las ejecutes", brief_rules, re.S).group(1)
    return re.findall(r"`([\w-]+)`(?: \(|,|$)", line)


async def test_the_gates_told_to_the_author_are_exactly_those_the_scheduler_runs(repo, tmp_path):
    ran = tmp_path / "ran.txt"
    script = tmp_path / "g.py"
    script.write_text(f"import sys\nopen(r'{ran}', 'a').write(sys.argv[1] + '\\n')\n", encoding="utf-8")
    py = Path(sys.executable).as_posix()
    toml = "".join(f"[gates.{n}]\ncmd = '\"{py}\" \"{script.as_posix()}\" {n}'\n{extra}"
                   for n, extra in (("default-a", "default = true\n"), ("default-skipped", "default = true\n"),
                                    ("asked", ""), ("never-asked", ""),
                                    ("only-py", "default = true\nwhen = ['**/*.py']\n"),
                                    ("only-cs", "default = true\nwhen = ['**/*.cs']\n")))
    (repo / "orq.toml").write_text(toml, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "src" / "otro.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "cambio")
    hub = Hub(load_profile(repo))
    ticket = Ticket(id="T-001", kind="implement", title="x", author=AgentReq(model="opus"),
                    gates=["asked"], skip_gates=["default-skipped"])
    hub.mailbox.create(ticket)

    reason, _ = await Scheduler(hub)._gates(ticket, repo, base, catch_up=False)
    assert reason is None, reason
    ran_names = ran.read_text(encoding="utf-8").split()

    told = _told(_brief(hub.profile, ticket))
    # what the author is told: everything that may run, in order, with the ones that depend on the change marked
    assert told == compuertas.named(ticket, hub.profile.gates) == ["asked", "default-a", "only-py", "only-cs"]
    # what the scheduler ran is that list minus what the change does not touch: the same two functions decide it
    files = ["src/otro.py"]
    assert ran_names == [n for n in told if compuertas.applies(hub.profile.gates[n], files)] == ["asked", "default-a", "only-py"]
    rules = _brief(hub.profile, ticket)
    assert "`only-cs` (solo si el cambio toca `**/*.cs`)" in rules and "default-skipped" not in rules
