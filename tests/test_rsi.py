"""``orq rsi``: proposals learnt from the project's own records, never applied by themselves (core/rsi.py)."""

from __future__ import annotations

import json
import time
import tomllib

import pytest

from orq import cli
from orq.config import load_profile
from orq.core import memory, models as M, rsi
from orq.core.mailbox import DecisionStore, Mailbox
from orq.core.models import Decision, Ticket


@pytest.fixture
def proyecto(repo):
    (repo / "orq.toml").write_text("[project]\nname = \"juego\"\n", encoding="utf-8")
    profile = load_profile(repo)
    store = DecisionStore(profile.state_dir / "decisions")
    wt = profile.state_dir / "worktrees" / "T-001"
    for n in range(4):
        store.save(Decision(id=store.next_id("D"), question=f"autor de T-001 (claude:opus) pide usar Bash: cd \"{wt}\" && sed -n {n},9p a.cs",
                            options=["Permitir", "Rechazar"], kind="permiso", answer="Permitir", state="applied"))
    store.save(Decision(id=store.next_id("D"), question="maestro (claude:opus) pide usar Bash: orq status",
                        options=["Permitir", "Rechazar"], kind="permiso", answer="Permitir", state="applied"))
    box = Mailbox(profile.state_dir / "mailbox")
    for i in range(3):
        box.create(Ticket(id=f"T-00{i + 2}", title="x", brief="## Encargo\nHaz lo tuyo.\n- Una orden por llamada, sin cd ni &&, y commits en español.\n",
                          state=M.DONE if i == 0 else M.QUEUED))        # lessons are read from closed tickets
    deliveries = profile.state_dir / "deliveries"
    deliveries.mkdir(parents=True)
    (deliveries / "T-002-autor-r0.md").write_text(
        "# Informe\n\n## Lecciones para quien toque esta zona\n\n- Los tests de escena deben cargarla sin el rig de pruebas.\n\n"
        "Nombre propuesto para guardar este informe: `x.md`.\n", encoding="utf-8")
    return repo


def test_what_repeats_becomes_a_proposal_with_its_numbers(proyecto):
    fresh, _ = rsi.analyse(load_profile(proyecto))
    by_kind = {p.kind: p for p in fresh}
    assert by_kind["permiso"].change == {"op": "add", "key": "agents.author_allowed_tools", "value": "Bash(sed*)"}
    assert by_kind["permiso"].person and "4 veces" in by_kind["permiso"].why
    assert by_kind["regla"].change["value"] == "Una orden por llamada, sin cd ni &&, y commits en español."
    assert not by_kind["regla"].person
    assert [p.memory for p in fresh if p.kind == "leccion"] == ["Lección de T-002: Los tests de escena deben cargarla sin el rig de pruebas."]
    assert not any("orq" in str(p.change.get("value")) for p in fresh)          # the Maestro's own requests are not learnt


def test_the_maestro_applies_what_tunes_the_flow_and_the_person_decides_what_widens_permissions(proyecto, monkeypatch, capsys):
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert cli.main(["rsi", "-C", str(proyecto)]) == 0
    out = capsys.readouterr().out
    profile = load_profile(proyecto)
    proposals = {p.kind: p for p in rsi.known(profile)}
    assert "propuesta(s) nueva(s)" in out and proposals["permiso"].decision
    # an author rule: the Maestro applies it, through orq perfil
    assert cli.main(["rsi", "aplicar", proposals["regla"].id, "-C", str(proyecto)]) == 0
    rules = tomllib.loads((proyecto / "orq.toml").read_text(encoding="utf-8"))["project"]["author_rules"]
    assert rules == ["Una orden por llamada, sin cd ni &&, y commits en español."]
    # a lesson goes to the memory
    lesson = next(p for p in rsi.known(profile) if p.kind == "leccion")
    assert cli.main(["rsi", "aplicar", lesson.id, "-C", str(proyecto)]) == 0
    assert any("rig de pruebas" in e for e in memory.entries(load_profile(proyecto)))
    # a permission waits for the person
    with pytest.raises(SystemExit, match="es de la persona"):
        cli.main(["rsi", "aplicar", proposals["permiso"].id, "-C", str(proyecto)])
    store = DecisionStore(profile.state_dir / "decisions")
    decision = store.get(proposals["permiso"].decision)
    decision.answer, decision.state = "Aplicar", "answered"
    store.save(decision)
    assert cli.main(["rsi", "aplicar", proposals["permiso"].id, "-C", str(proyecto)]) == 0
    allowed = tomllib.loads((proyecto / "orq.toml").read_text(encoding="utf-8"))["agents"]["author_allowed_tools"]
    assert allowed == ["Bash(sed*)"]
    # nothing applied or set aside is proposed again
    assert cli.main(["rsi", "-C", str(proyecto)]) == 0
    assert "propuesta(s) nueva(s)" not in capsys.readouterr().out
    history = [json.loads(line) for line in (profile.state_dir / "perfil.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [h["by"] for h in history] == ["maestro", "humano"] and all("orq rsi" in h["why"] for h in history)


# -- lessons: only of what was closed since the last look, and none the project already has ------------------------

def _closed(repo, ticket_id: str, days_ago: float, *lessons: str) -> None:
    profile = load_profile(repo)
    when = time.time() - days_ago * 86400
    Mailbox(profile.state_dir / "mailbox").create(Ticket(
        id=ticket_id, title="x", state=M.DONE, history=[M.HistoryItem(ts=when, state=M.DONE, note="cerrado")]))
    folder = profile.state_dir / "deliveries"
    folder.mkdir(parents=True, exist_ok=True)
    body = "".join(f"- {lesson}\n" for lesson in lessons)
    (folder / f"{ticket_id}-autor-r0.md").write_text(f"# Informe\n\n## Lecciones\n\n{body}", encoding="utf-8")


def _lessons(repo) -> list[str]:
    fresh, _ = rsi.analyse(load_profile(repo))
    rsi.propose(load_profile(repo), fresh)
    return [p.memory for p in fresh if p.kind == "leccion"]


OLD = "Una lección antigua que ya no conviene proponer a nadie."
RECENT = "La cola de integración se prueba con dos tickets a la vez."
NEW = "El cerrojo del ticket se toma antes de leerlo del buzón."


def test_only_lessons_of_tickets_closed_since_the_last_look(repo):
    _closed(repo, "T-001", 30, OLD)
    _closed(repo, "T-002", 3, RECENT)
    assert _lessons(repo) == [f"Lección de T-002: {RECENT}"]                  # the first time, the last 14 days
    _closed(repo, "T-003", 1, "Otra de antes de mirar, que ya pasó la marca.")   # closed before the last look
    _closed(repo, "T-004", -0.001, NEW)
    assert _lessons(repo) == [f"Lección de T-004: {NEW}"]
    # a ticket still open gives none, however new its report
    Mailbox(load_profile(repo).state_dir / "mailbox").create(Ticket(id="T-005", title="x", state=M.AWAITING_HUMAN))
    (load_profile(repo).state_dir / "deliveries" / "T-005-autor-r0.md").write_text(
        "## Lecciones\n- De un ticket que todavía te espera, sin cerrar.\n", encoding="utf-8")
    assert _lessons(repo) == []


def test_what_does_not_fit_in_one_pass_waits_for_the_next(repo):
    for n in range(1, 9):
        _closed(repo, f"T-{n:03d}", 9 - n, f"Lección número {n}, con texto suficiente para contar.")
    first, second = _lessons(repo), _lessons(repo)
    assert len(first) == rsi.MAX_LESSONS and len(second) == 2 and not set(first) & set(second)


@pytest.mark.parametrize("manual, profile", [
    ("CLAUDE.md", ""), ("AGENTS.md", ""),
    ("docs/reglas.md", "[context]\nalways = [\"docs/reglas.md\"]\n"),
    ("docs/maestro.md", "[maestro]\nmust_read = [\"docs/maestro.md\"]\n"),
    ("docs/manual/zona.md", "[rsi]\nmanuals = [\"docs/manual/**/*.md\"]\n"),
])
def test_a_lesson_a_manual_already_says_is_not_proposed(repo, manual, profile):
    (repo / "orq.toml").write_text(profile, encoding="utf-8")
    (repo / manual).parent.mkdir(parents=True, exist_ok=True)
    # said in the manual with its own line breaks, capitals and punctuation
    (repo / manual).write_text("# Reglas\n\n* La **cola** de integración se prueba\n  con dos tickets a la vez\n",
                               encoding="utf-8")
    _closed(repo, "T-001", 1, RECENT, NEW)
    assert _lessons(repo) == [f"Lección de T-001: {NEW}"]


def test_discarding_the_lessons_closes_them_all_at_once(repo, capsys):
    _closed(repo, "T-001", 1, RECENT, NEW)
    assert len(_lessons(repo)) == 2
    assert cli.main(["rsi", "descartar", "--lecciones", "-C", str(repo)]) == 0
    assert "2 lección(es) descartada(s)" in capsys.readouterr().out
    assert [p.state for p in rsi.known(load_profile(repo)) if p.kind == "leccion"] == ["descartada", "descartada"]
    with pytest.raises(SystemExit, match="--lecciones va solo con descartar"):
        cli.main(["rsi", "aplicar", "--lecciones", "-C", str(repo)])
