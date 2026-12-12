"""Artefacts: what the Maestro (or the person) leaves for the person to read, next to what tickets deliver.

``orq artefacto add/lista/ver/quitar`` and ``orq decision ask --artefacto`` (core/artefactos.py, cli.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from orq import cli
from orq.config import load_profile
from orq.core import artefactos, caller, deliveries
from orq.core.conversations import ConversationStore
from orq.core.mailbox import DecisionStore, Mailbox
from orq.core.models import AgentReq, Ticket


def run(*args: str) -> int:
    try:
        return cli.main(list(args))
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1


def as_maestro(monkeypatch) -> None:
    monkeypatch.setenv("ORQ_MODE", "maestro")


def as_agent(monkeypatch) -> None:
    monkeypatch.setenv("ORQ_MODE", "author")
    monkeypatch.setenv("ORQ_ROLE", "autor")


def as_person(monkeypatch) -> None:
    for key in ("ORQ_MODE", "ORQ_ROLE"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def plan(repo: Path) -> Path:
    path = repo / "docs" / "plan.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Plan de implementación\n\n- [ ] paso uno\n", encoding="utf-8")
    return path


def state(repo: Path) -> Path:
    return load_profile(repo).state_dir


def test_publishing_keeps_a_copy_with_its_record(repo, plan, monkeypatch, capsys):
    as_maestro(monkeypatch)
    talks = ConversationStore(state(repo) / "conversations")
    talks.set_current(talks.new("claude", "opus", None).id)
    assert run("artefacto", "add", str(plan), "--titulo", "Plan de implementación", "--nota", "confírmalo", "-C", str(repo)) == 0
    out = capsys.readouterr().out
    assert "A-001" in out and "«Plan de implementación v01»" in out and "--artefacto A-001" in out
    record = json.loads((state(repo) / "deliveries" / "maestro" / "A-001.json").read_text(encoding="utf-8"))
    assert record["title"] == "Plan de implementación" and record["version"] == 1 and record["note"] == "confírmalo"
    assert record["by"] == "maestro" and record["conversation"] == "C-001" and record["created"] > 0
    assert record["files"] == [{"name": "maestro/A-001/plan.md", "bytes": plan.stat().st_size, "source": "docs/plan.md"}]
    copy = state(repo) / "deliveries" / "maestro" / "A-001" / "plan.md"
    # a snapshot: what the person reads does not change when the original does
    plan.write_text("otra cosa", encoding="utf-8")
    assert copy.read_text(encoding="utf-8").startswith("# Plan de implementación")
    # the conversation says it, with what the phone needs to open it
    marks = [e for e in talks.events("C-001") if e.data.get("artifact")]
    assert marks and marks[-1].data["artifact"] == {"id": "A-001", "title": "Plan de implementación", "version": 1,
                                                    "name": "maestro/A-001/plan.md"}
    # and the folder is not mistaken for any ticket's deliveries
    assert deliveries.files_of(state(repo), "A-001") == []


def test_the_same_title_again_is_a_new_version_and_the_old_one_stays(repo, plan, monkeypatch, capsys):
    as_maestro(monkeypatch)
    assert run("artefacto", "add", str(plan), "--titulo", "Plan de implementación", "-C", str(repo)) == 0
    plan.write_text("# Plan v2\n", encoding="utf-8")
    assert run("artefacto", "add", str(plan), "--titulo", "plan de IMPLEMENTACION", "-C", str(repo)) == 0
    every = artefactos.published(state(repo))
    assert [(a.id, a.version, a.title) for a in every] == [("A-002", 2, "Plan de implementación"),
                                                          ("A-001", 1, "Plan de implementación")]
    assert artefactos.find(state(repo), "Plan de implementación v01").id == "A-001"
    assert artefactos.find(state(repo), "Plan de implementación").id == "A-002"          # the latest
    assert artefactos.find(state(repo), "a-001").id == "A-001"
    v1 = artefactos.files_of(state(repo), every[1])[0]
    assert v1.read_text(encoding="utf-8").startswith("# Plan de implementación")
    capsys.readouterr()
    assert run("artefacto", "ver", "Plan de implementación v01", "--no-abrir", "-C", str(repo)) == 0
    out = capsys.readouterr().out
    assert "A-001  Plan de implementación v01" in out and "otras versiones: Plan de implementación v02 (A-002)" in out


def test_a_folder_is_published_whole_with_its_images(repo, monkeypatch):
    as_maestro(monkeypatch)
    site = repo / "preview"
    (site / "img").mkdir(parents=True)
    (site / "index.html").write_text("<h1>hola</h1>", encoding="utf-8")
    (site / "img" / "a.png").write_bytes(b"\x89PNG")
    assert run("artefacto", "add", str(site), "--titulo", "Preview", "-C", str(repo)) == 0
    a = artefactos.find(state(repo), "Preview")
    assert [f["name"] for f in a.files] == ["maestro/A-001/preview/index.html", "maestro/A-001/preview/img/a.png"]


@pytest.mark.parametrize("make, said", [
    (lambda repo, tmp: repo / ".env", "de no leer"),
    (lambda repo, tmp: repo / "claves" / "firma.keystore", "de no leer"),
    (lambda repo, tmp: tmp / "fuera" / "x.md", "fuera de la carpeta del proyecto"),
])
def test_what_must_not_be_read_or_lives_elsewhere_is_refused(repo, tmp_path, monkeypatch, capsys, make, said):
    as_maestro(monkeypatch)
    path = make(repo, tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("SECRETO=1", encoding="utf-8")
    assert run("artefacto", "add", str(path), "--titulo", "No", "-C", str(repo)) == 2
    assert said in capsys.readouterr().err
    assert artefactos.published(state(repo)) == []
    assert not (state(repo) / "deliveries" / "maestro").exists() or not any((state(repo) / "deliveries" / "maestro").iterdir())


def test_a_secret_inside_a_published_folder_is_refused_too(repo, monkeypatch, capsys):
    as_maestro(monkeypatch)
    (repo / "kit").mkdir()
    (repo / "kit" / "leeme.md").write_text("x", encoding="utf-8")
    (repo / "kit" / ".env.local").write_text("x", encoding="utf-8")
    assert run("artefacto", "add", str(repo / "kit"), "--titulo", "Kit", "-C", str(repo)) == 2
    assert "de no leer" in capsys.readouterr().err and artefactos.published(state(repo)) == []


def test_too_big_is_refused_and_says_the_limit(repo, plan, monkeypatch, capsys):
    as_maestro(monkeypatch)
    monkeypatch.setattr(artefactos, "MAX_BYTES", 10)
    assert run("artefacto", "add", str(plan), "--titulo", "Plan", "-C", str(repo)) == 2
    err = capsys.readouterr().err
    assert "el tope es" in err and artefactos.published(state(repo)) == []


def test_an_agent_may_not_publish_and_the_maestro_may_not_take_away(repo, plan, monkeypatch, capsys):
    as_agent(monkeypatch)
    assert run("artefacto", "add", str(plan), "--titulo", "Plan", "-C", str(repo)) == 2
    assert "adjuntos" in capsys.readouterr().err and artefactos.published(state(repo)) == []
    as_person(monkeypatch)
    assert run("artefacto", "add", str(plan), "--titulo", "Plan", "-C", str(repo)) == 0
    assert artefactos.find(state(repo), "Plan").by == caller.PERSON
    as_maestro(monkeypatch)
    capsys.readouterr()
    assert run("artefacto", "quitar", "A-001", "-C", str(repo)) == 2
    assert "de la persona" in capsys.readouterr().err and artefactos.get(state(repo), "A-001") is not None
    # with full power too: what was left for the person to read is the person's to take away
    assert caller.refusal("artefacto quitar", caller.MAESTRO, pleno=True) is not None
    as_agent(monkeypatch)
    assert run("artefacto", "quitar", "A-001", "-C", str(repo)) == 2
    as_person(monkeypatch)
    assert run("artefacto", "quitar", "A-001", "-C", str(repo)) == 0
    assert artefactos.published(state(repo)) == [] and not (state(repo) / "deliveries" / "maestro" / "A-001").exists()


def test_every_engine_closes_publishing_to_its_agents():
    from orq.adapters.agy import AUTHOR_DENY
    from orq.adapters.base import MAESTRO_ONLY, PERSON_ONLY
    from orq.adapters.claude import AGENT_DENIED
    from orq.core.kit import agy_command_rule

    assert "artefacto add" in MAESTRO_ONLY and "artefacto quitar" in PERSON_ONLY
    # Claude Code: its deny rules
    assert "Bash(orq artefacto add*)" in AGENT_DENIED and "Bash(orq artefacto quitar*)" in AGENT_DENIED
    # Antigravity: its own deny rules, written as regex (adapters/agy.py)
    for command in ("artefacto add", "artefacto quitar"):
        assert agy_command_rule(f"orq {command}*") in AUTHOR_DENY, command


def test_the_list_holds_tickets_and_maestro_and_finds_without_accents(repo, plan, monkeypatch, capsys):
    st = state(repo)
    Mailbox(st / "mailbox").create(Ticket(id="T-007", kind="implement", title="Textos del mundo",
                                          author=AgentReq(model="opus", role="autor")))
    (deliveries.folder(st)).mkdir(parents=True, exist_ok=True)
    (deliveries.folder(st) / "T-007-autor-r0.md").write_text("# informe", encoding="utf-8")
    attach = deliveries.attachments_dir(st, "T-007")
    attach.mkdir(parents=True)
    (attach / "guia_de-estilo-preview.html").write_text("<p>x</p>", encoding="utf-8")
    as_maestro(monkeypatch)
    assert run("artefacto", "add", str(plan), "--titulo", "Plan de implementación", "-C", str(repo)) == 0
    rows = artefactos.index(st, Mailbox(st / "mailbox").list())
    assert rows[0]["origin"]["kind"] == "maestro"                           # the most recent first
    names = {r["name"] for r in rows}
    assert names == {"maestro/A-001/plan.md", "T-007-autor-r0.md", "T-007-adjuntos/guia_de-estilo-preview.html"}
    assert [r["name"] for r in artefactos.search(rows, "guia estilo")] == ["T-007-adjuntos/guia_de-estilo-preview.html"]
    assert [r["name"] for r in artefactos.search(rows, "IMPLEMENTACION")] == ["maestro/A-001/plan.md"]
    assert {r["name"] for r in artefactos.search(rows, "t-007")} == names - {"maestro/A-001/plan.md"}
    report = next(r for r in rows if r["name"] == "T-007-autor-r0.md")
    assert report["title"] == "Informe del autor · ronda 0" and report["origin"]["title"] == "Textos del mundo"
    capsys.readouterr()
    assert run("artefacto", "lista", "--buscar", "implementacion", "-C", str(repo)) == 0
    out = capsys.readouterr().out
    assert "A-001" in out and "Plan de implementación v01" in out and "T-007" not in out
    assert run("artefacto", "lista", "--buscar", "nada parecido", "-C", str(repo)) == 0
    assert "ningún artefacto" in capsys.readouterr().out


def test_a_question_keeps_the_artefacts_it_is_about(repo, plan, monkeypatch, capsys):
    as_maestro(monkeypatch)
    assert run("artefacto", "add", str(plan), "--titulo", "Plan de implementación", "-C", str(repo)) == 0
    assert run("decision", "ask", "--question", "¿Seguimos con el plan?", "--option", "sí", "--option", "no",
               "--artefacto", "Plan de implementación v01", "--artefacto", "A-001", "-C", str(repo)) == 0
    assert "Enlazada a A-001" in capsys.readouterr().out
    d = DecisionStore(state(repo) / "decisions").get("D-001")
    assert d.artifacts == ["A-001"]
    assert run("decision", "ask", "--question", "¿Y esto?", "--artefacto", "no existe", "-C", str(repo)) == 2
    assert "no hay ningún artefacto" in capsys.readouterr().err


def test_fold_and_matches():
    assert artefactos.fold("Plan de Implementación_v01") == "plan de implementacion v01"
    assert artefactos.matches("guia estilo", "guia_de-estilo-preview.html")
    assert artefactos.matches("ÁRBOL", "arbol.png") and not artefactos.matches("árbol rojo", "arbol.png")
    assert artefactos.report_label("T-012-revisor-r1.md") == "Veredicto del revisor · ronda 1"


def test_a_record_windows_refuses_for_a_moment_is_still_listed(repo, plan, monkeypatch):
    """An antivirus or the indexer holding a record just written open made its publication drop out of the
    index without a word; a record that is missing or is not one is still given up at the first reading."""
    artefactos.publish(state(repo), repo, [plan], "Plan de implementación", by="maestro")
    record = state(repo) / "deliveries" / "maestro" / "A-001.json"
    real = Path.read_text
    reads: list[str] = []
    refusals = {record.name: 1}

    def flaky(self, *args, **kwargs):
        reads.append(self.name)
        if refusals.get(self.name, 0) > 0:
            refusals[self.name] -= 1
            raise PermissionError(13, "el archivo está abierto en otro proceso", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(artefactos.time, "sleep", lambda s: None)
    monkeypatch.setattr(Path, "read_text", flaky)
    assert [a.id for a in artefactos.published(state(repo))] == ["A-001"]
    assert reads.count(record.name) == 2
    assert [r["name"] for r in artefactos.index(state(repo), [])] == ["maestro/A-001/plan.md"]
    # refused every time: unreadable, after a few tries
    reads.clear()
    refusals[record.name] = 99
    assert artefactos.published(state(repo)) == [] and reads.count(record.name) == artefactos.READ_TRIES
    # missing, or not a record: once
    refusals.clear()
    reads.clear()
    assert artefactos.get(state(repo), "A-002") is None and reads == ["A-002.json"]
    record.write_text("{ no es json", encoding="utf-8")
    reads.clear()
    assert artefactos.get(state(repo), "A-001") is None and reads == ["A-001.json"]
