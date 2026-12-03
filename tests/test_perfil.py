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
