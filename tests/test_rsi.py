"""``orq rsi``: proposals learnt from the project's own records, never applied by themselves (core/rsi.py)."""

from __future__ import annotations

import json
import time
import tomllib
from types import SimpleNamespace

import pytest

from orq import cli
from orq.config import load_profile
from orq.core import memory, models as M, rsi
from orq.core.mailbox import DecisionStore, Mailbox
from orq.core.models import Decision, Ticket
from orq.core.scheduler import Scheduler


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


def _numbered(ticket: int, count: int) -> list[str]:
    return [f"Lección número {n} del ticket {ticket}, con texto suficiente." for n in range(1, count + 1)]


def _notes(repo) -> list[str]:
    fresh, notes = rsi.analyse(load_profile(repo))
    rsi.propose(load_profile(repo), fresh)
    return [n for n in notes if "sin proponer" in n]


def test_a_ticket_already_looked_at_gives_nothing_more(repo):
    _closed(repo, "T-001", 2, *_numbered(1, 12))
    assert len(_lessons(repo)) == 3                  # neither applied nor discarded: its other nine do not come either
    assert _lessons(repo) == []
    _closed(repo, "T-002", -0.001, NEW)
    assert _lessons(repo) == [f"Lección de T-002: {NEW}"]


def test_one_report_gives_three_lessons_and_says_how_many_were_left(repo):
    _closed(repo, "T-001", 2, *_numbered(1, 12))
    fresh, notes = rsi.analyse(load_profile(repo))
    assert [p.memory for p in fresh] == [f"Lección de T-001: {t}" for t in _numbered(1, 3)]      # the first ones
    assert "9 más sin proponer" in fresh[0].title and not any("sin proponer" in p.title for p in fresh[1:])
    assert any(n.startswith("9 lección(es) quedaron sin proponer") for n in notes)


def test_a_pass_has_a_top_too_shared_among_its_tickets(repo):
    for n in range(1, 9):
        _closed(repo, f"T-{n:03d}", 9 - n, *_numbered(n, 2))
    fresh, notes = rsi.analyse(load_profile(repo))
    # one of each before a second of any, the ticket closed last first
    assert sorted(p.memory.split(":")[0] for p in fresh) == [f"Lección de T-{n:03d}" for n in range(3, 9)]
    assert len(fresh) == rsi.MAX_LESSONS and any(n.startswith("10 lección(es)") for n in notes)
    rsi.propose(load_profile(repo), fresh)
    assert _lessons(repo) == []


def test_the_notice_to_the_maestro_says_how_many_lessons_were_left(repo):
    (repo / "orq.toml").write_text("[project]\nname = \"juego\"\n", encoding="utf-8")
    for n in range(1, 6):
        _closed(repo, f"T-{n:03d}", 6 - n, *_numbered(n, 4))
    store = DecisionStore(load_profile(repo).state_dir / "decisions")
    for n in range(rsi.PERMISSION_REPEATS):           # other proposals go first in the pass: the count is still said
        for tool in ("sed", "awk", "jq", "rg"):
            store.save(Decision(id=store.next_id("D"), question=f"autor de T-001 (claude:opus) pide usar Bash: {tool} -n {n}",
                                options=["Permitir", "Rechazar"], kind="permiso", answer="Permitir", state="applied"))
    notices = []
    profile = load_profile(repo)
    hub = SimpleNamespace(state_dir=profile.state_dir, profile=profile, note=notices.append,
                          maestro_session=SimpleNamespace(run=object()),
                          avisos=SimpleNamespace(add=lambda text, urgent: notices.append(text)))
    Scheduler._learn(SimpleNamespace(hub=hub))
    assert len(notices) == 2 and all("14 más sin proponer" in text for text in notices)


KNOWN = "La cola de integración se prueba con dos tickets a la vez - nunca con uno."
SAME = "la  cola de **integración** se prueba con dos tickets a la vez  -  nunca con uno"


@pytest.mark.parametrize("how", ["propuesta", "aplicada", "descartada", "memoria"])
def test_a_lesson_already_known_with_the_same_text_does_not_come_back(repo, how):
    if how == "memoria":
        memory.add(load_profile(repo), SAME)
        _closed(repo, "T-001", 2, KNOWN)
        assert _lessons(repo) == []
    else:
        _closed(repo, "T-001", 2, KNOWN)
        assert len(_lessons(repo)) == 1
        [proposal] = rsi.known(load_profile(repo))
        if how == "aplicada":
            rsi.apply(load_profile(repo), proposal.id, by="maestro")
            memory.remove(load_profile(repo), 1)        # not even when its fact is no longer in the memory
        elif how == "descartada":
            rsi.discard(load_profile(repo), proposal.id)
    _closed(repo, "T-002", -0.001, SAME, NEW)
    assert _lessons(repo) == [f"Lección de T-002: {NEW}"]


def test_a_mark_held_back_by_an_earlier_version_does_not_bring_the_old_tickets_back(repo):
    """An earlier version left the mark at the first ticket whose lessons did not fit: the last look is when its latest
    lessons were proposed."""
    _closed(repo, "T-001", 9, *_numbered(1, 8))
    _closed(repo, "T-002", 8, RECENT)
    profile = load_profile(repo)
    rsi.propose(profile, [rsi.Proposal("P-aaaaaa", "leccion", "A la memoria: «x»", "lección del informe del autor de T-001",
                                       memory=f"Lección de T-001: {_numbered(1, 1)[0]}", state="descartada",
                                       ts=time.time() - 5 * 86400)])
    (profile.state_dir / "rsi-lecciones.json").write_text(json.dumps({"ts": time.time() - 9.5 * 86400}), encoding="utf-8")
    _closed(repo, "T-003", 1, NEW)
    assert _lessons(repo) == [f"Lección de T-003: {NEW}"]
    assert [p.state for p in rsi.known(load_profile(repo))] == ["descartada", "abierta"]


def test_a_rule_with_a_semicolon_is_one_rule(repo):
    rule = "Los commits van en español y en una línea; el cuerpo solo cuando haga falta."
    box = Mailbox(load_profile(repo).state_dir / "mailbox")
    for n in range(rsi.RULE_REPEATS):
        box.create(Ticket(id=f"T-00{n + 1}", title="x", brief=f"## Encargo\nHaz lo tuyo.\n- {rule}\n"))
    assert [p.change["value"] for p in rsi.rule_proposals(load_profile(repo))] == [rule]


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
