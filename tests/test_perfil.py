"""``orq perfil``: the Maestro of any project tunes its profile safely (core/perfil.py)."""

from __future__ import annotations

import tomllib

import pytest

from orq import cli
from orq.config import load_profile
from orq.core import perfil as P
from orq.core.hub import Hub
from orq.core.mailbox import DecisionStore

PROFILE = """# Perfil del juego: cada línea con su porqué
[project]
name = "juego"

# Compuertas
[gates.compila]
cmd = "compila.ps1"   # abre Unity
default = true

[gates.cierre-gate1]
cmd = "gate1.ps1"

[integrate]
after = ["cierre-gate1", "cierre-gate15"]
locks = ["main", "unity"]
by = "maestro"

[agents]
author_rules = ["una orden por llamada"]
"""


@pytest.fixture
def juego(repo):
    (repo / "orq.toml").write_text(PROFILE, encoding="utf-8")
    return repo


def run(repo, *args, maestro=True, monkeypatch=None):
    try:
        code = cli.main([*args, "-C", str(repo)])
    except SystemExit as exc:
        return f"exit {exc}"
    return f"ok {code}"


def test_the_maestro_changes_what_makes_work_flow_keeping_comments_a_backup_and_a_record(juego, monkeypatch, capsys):
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert run(juego, "perfil", "cambiar", "integrate.locks", '["main"]', "--por",
               "unity lo toma ahora cada compuerta que lo abre").startswith("ok 0")
    assert run(juego, "perfil", "cambiar", "gates.compila.locks", '["unity"]', "--por",
               "compila abre el editor de Unity").startswith("ok 0")
    assert run(juego, "perfil", "quitar", "integrate.after", "cierre-gate1", "--por",
               "el Gate 1.5 cubre el Gate 1 y tarda 422 s").startswith("ok 0")
    assert run(juego, "perfil", "añadir", "agents.author_rules", "commits en español", "--por",
               "se repetía en todos los encargos").startswith("ok 0")
    text = (juego / "orq.toml").read_text(encoding="utf-8")
    assert "# Perfil del juego: cada línea con su porqué" in text and "# abre Unity" in text   # comments kept
    data = tomllib.loads(text)
    assert data["integrate"]["locks"] == ["main"] and data["gates"]["compila"]["locks"] == ["unity"]
    assert data["integrate"]["after"] == ["cierre-gate15"]
    assert data["agents"]["author_rules"] == ["una orden por llamada", "commits en español"]
    assert len(list(juego.glob("orq.toml.bak-*"))) >= 1
    records = P.history(load_profile(juego))
    assert [r["by"] for r in records] == ["maestro"] * 4 and records[0]["before"] == ["main", "unity"]
    # undone like any change
    assert run(juego, "perfil", "revertir", "1", "--por", "volvamos a probar").startswith("ok 0")
    assert tomllib.loads((juego / "orq.toml").read_text(encoding="utf-8"))["integrate"]["locks"] == ["main", "unity"]
    capsys.readouterr()


def test_nothing_invalid_is_written_and_a_reason_is_required(juego, monkeypatch):
    monkeypatch.setenv("ORQ_MODE", "maestro")
    before = (juego / "orq.toml").read_text(encoding="utf-8")
    assert "no sería válido" in run(juego, "perfil", "cambiar", "integrate.by", '"nadie"', "--por", "probar algo raro")
    assert "por qué" in run(juego, "perfil", "cambiar", "limits.max_agents_per_lab", "3", "--por", "más")
    assert "no sería válido" in run(juego, "perfil", "cambiar", "limits.max_agents_per_lab", '"muchos"', "--por",
                                    "más agentes a la vez")
    assert (juego / "orq.toml").read_text(encoding="utf-8") == before


def test_what_loosens_safety_or_review_is_the_persons_decision(juego, monkeypatch, capsys):
    monkeypatch.setenv("ORQ_MODE", "maestro")
    out = run(juego, "perfil", "añadir", "agents.author_allowed_tools", "Bash(npm test*)", "--por",
              "los autores piden npm test una y otra vez")
    assert out.startswith("ok 0") and "lo decide la persona" in capsys.readouterr().out
    store = DecisionStore(load_profile(juego).state_dir / "decisions")
    [decision] = store.pending()
    assert decision.kind == "perfil" and "npm test" in decision.question
    assert "sigue esperando" in run(juego, "perfil", "aplicar", decision.id)
    decision.answer, decision.state, decision.answered_by = "Aplicar", "answered", ""
    store.save(decision)
    assert run(juego, "perfil", "aplicar", decision.id).startswith("ok 0")
    assert tomllib.loads((juego / "orq.toml").read_text(encoding="utf-8"))["agents"]["author_allowed_tools"] == \
        ["Bash(npm test*)"]
    # the person changes anything directly, and taking a permission away is never sensitive
    monkeypatch.delenv("ORQ_MODE")
    assert run(juego, "perfil", "cambiar", "integrate.by", '"person"', "--por", "lo integro yo esta semana").startswith("ok 0")
    assert not P.sensitive(P.Change("drop", "agents.author_allowed_tools", "Bash(npm test*)"))
    # an agent of a ticket changes nothing
    monkeypatch.setenv("ORQ_MODE", "author")
    monkeypatch.setenv("ORQ_ROLE", "autor")
    assert "no un agente" in run(juego, "perfil", "cambiar", "limits.stall_minutes", "20", "--por", "esperar más")
    capsys.readouterr()


def test_the_open_session_takes_the_change_and_tells_the_person(juego, monkeypatch, capsys):
    hub = Hub(load_profile(juego))
    notes = []
    hub.subscribe(lambda ev: notes.append(ev.summary))
    hub.refresh_profile()
    assert hub.profile.integrate.locks == ["main", "unity"]
    monkeypatch.setenv("ORQ_MODE", "maestro")
    import os
    import time

    run(juego, "perfil", "cambiar", "integrate.locks", '["main"]', "--por", "unity lo toman las compuertas")
    future = time.time() + 5
    os.utime(juego / "orq.toml", (future, future))           # a file system with coarse times
    assert hub.refresh_profile()
    assert hub.profile.integrate.locks == ["main"]
    assert any("El Maestro cambió el perfil" in n and "revertir 1" in n for n in notes)
    capsys.readouterr()


def test_who_may_switch_full_power_on_from_a_phone_is_the_persons_alone_even_against_full_power(juego, monkeypatch, capsys):
    """Audit T-049 (A1): ``[pleno] phone_on`` widens who grants full power; the Maestro never changes it."""
    from orq.core import pleno

    state = load_profile(juego).state_dir
    monkeypatch.setenv("ORQ_MODE", "maestro")
    said = run(juego, "perfil", "cambiar", "pleno.phone_on", "true", "--por", "para encenderlo desde el móvil")
    assert "solo la persona" in said and not DecisionStore(state / "decisions").pending()
    pleno.turn_on(state, by="humano", hours=2, objective="todo")
    assert "solo la persona" in run(juego, "perfil", "cambiar", "pleno.phone_on", "true", "--por", "para encenderlo desde el móvil")
    assert load_profile(juego).pleno.phone_on is False and not pleno.records(state)[1:]     # nothing on the trail
    # the person does it, and the Maestro cannot undo it either
    monkeypatch.delenv("ORQ_MODE")
    assert run(juego, "perfil", "cambiar", "pleno.phone_on", "true", "--por", "lo enciendo desde el móvil").startswith("ok 0")
    assert load_profile(juego).pleno.phone_on is True
    monkeypatch.setenv("ORQ_MODE", "maestro")
    n = P.history(load_profile(juego))[-1]["n"]
    assert "solo la persona" in run(juego, "perfil", "revertir", str(n), "--por", "mejor apagarlo de nuevo")
    assert load_profile(juego).pleno.phone_on is True
    capsys.readouterr()


def _data(repo):
    return tomllib.loads((repo / "orq.toml").read_text(encoding="utf-8"))


def _pending(repo):
    return DecisionStore(load_profile(repo).state_dir / "decisions").pending()


def test_a_whole_section_with_another_sensitive_value_is_the_persons_decision(juego, monkeypatch, capsys):
    """T-082: what is sensitive is what changes inside, not the key the order names."""
    monkeypatch.setenv("ORQ_MODE", "maestro")
    before = (juego / "orq.toml").read_text(encoding="utf-8")
    other_by = '{after = ["cierre-gate1", "cierre-gate15"], locks = ["main", "unity"], by = "person"}'
    for n, args in enumerate([("cambiar", "integrate", other_by),
                              ("cambiar", "integrate", '{locks = ["main"]}'),          # by disappears
                              ("quitar", "integrate"),
                              ("cambiar", "agents", '{author_rules = [], all_tools = true}'),
                              ("cambiar", "project", '{name = "juego", never_read = ["x/**"], root = "otro"}')], 1):
        assert run(juego, "perfil", *args, "--por", "la sección entera de una vez").startswith("ok 0")
        assert len(_pending(juego)) == n, args
    assert (juego / "orq.toml").read_text(encoding="utf-8") == before
    assert "lo decide la persona" in capsys.readouterr().out
    # the same sensitive values with another, not sensitive, one are applied
    same_by = '{after = ["cierre-gate15"], locks = ["main"], by = "maestro"}'
    assert run(juego, "perfil", "cambiar", "integrate", same_by, "--por", "cierre-gate15 ya cubre al otro").startswith("ok 0")
    assert _data(juego)["integrate"] == {"after": ["cierre-gate15"], "locks": ["main"], "by": "maestro"}
    assert len(_pending(juego)) == 5
    capsys.readouterr()


def test_taking_paths_out_of_never_read_is_the_persons_whatever_the_order(juego, monkeypatch, capsys):
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert run(juego, "perfil", "cambiar", "project.never_read", '["a/**", "b/**"]', "--por",
               "son registros que no hace falta leer").startswith("ok 0")
    assert not _pending(juego)                                      # adding never loosens
    for args in [("cambiar", "project.never_read", '["a/**"]'), ("cambiar", "project", '{name = "juego"}')]:
        run(juego, "perfil", *args, "--por", "ya no hace falta protegerlos")
    assert len(_pending(juego)) == 2 and _data(juego)["project"]["never_read"] == ["a/**", "b/**"]
    capsys.readouterr()


def test_the_maestro_reverting_a_sensitive_change_is_the_persons_decision(juego, monkeypatch, capsys):
    assert run(juego, "perfil", "cambiar", "integrate.by", '"person"', "--por", "lo integro yo esta semana").startswith("ok 0")
    assert run(juego, "perfil", "cambiar", "integrate.locks", '["main"]', "--por", "unity ya no hace falta").startswith("ok 0")
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert run(juego, "perfil", "revertir", "1", "--por", "quiero volver a integrar yo").startswith("ok 0")
    assert "lo decide la persona" in capsys.readouterr().out
    assert _data(juego)["integrate"]["by"] == "person"
    [decision] = _pending(juego)
    assert decision.kind == "perfil" and "revertir el cambio 1" in decision.question
    # one that touched nothing sensitive is applied
    assert run(juego, "perfil", "revertir", "2", "--por", "unity vuelve a hacer falta").startswith("ok 0")
    assert _data(juego)["integrate"]["locks"] == ["main", "unity"] and len(_pending(juego)) == 1
    # answered by the person, the Maestro applies the undo
    decision.answer, decision.state, decision.answered_by = "Aplicar", "answered", ""
    DecisionStore(load_profile(juego).state_dir / "decisions").save(decision)
    assert run(juego, "perfil", "aplicar", decision.id).startswith("ok 0")
    assert _data(juego)["integrate"]["by"] == "maestro"
    capsys.readouterr()


def test_with_full_power_a_whole_section_is_applied_and_listed_as_still_in_force(juego, monkeypatch, capsys):
    from orq.core import pleno

    state = load_profile(juego).state_dir
    monkeypatch.setenv("ORQ_MODE", "maestro")
    pleno.turn_on(state, by="humano", hours=2, objective="todo")
    assert run(juego, "perfil", "cambiar", "integrate", '{by = "person"}', "--por",
               "esta semana integra la persona").startswith("ok 0")
    assert _data(juego)["integrate"] == {"by": "person"} and not _pending(juego)
    assert [r for r in pleno.records(state) if str(r.get("lasting", "")).startswith("perfil: integrate")]
    capsys.readouterr()


def test_an_approval_is_applied_once_and_does_not_bring_back_what_the_person_undid(juego, monkeypatch, capsys):
    monkeypatch.setenv("ORQ_MODE", "maestro")
    run(juego, "perfil", "cambiar", "integrate.by", '"person"', "--por", "esta semana integra la persona")
    [decision] = _pending(juego)
    decision.answer, decision.state, decision.answered_by = "Aplicar", "answered", ""
    DecisionStore(load_profile(juego).state_dir / "decisions").save(decision)
    assert run(juego, "perfil", "aplicar", decision.id).startswith("ok 0")
    monkeypatch.delenv("ORQ_MODE")
    assert run(juego, "perfil", "cambiar", "integrate.by", '"maestro"', "--por", "vuelve a integrar el Maestro").startswith("ok 0")
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert "ya está cerrada" in run(juego, "perfil", "aplicar", decision.id)
    assert _data(juego)["integrate"]["by"] == "maestro"
    capsys.readouterr()
