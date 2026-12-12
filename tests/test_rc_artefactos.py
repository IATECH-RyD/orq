"""Artefacts seen from the phone: the whole index in one order, ``file.get`` of a Maestro's artefact, the notice
when one is published and the artefacts a question is about (rc/bridge.py, core/artefactos.py)."""

from __future__ import annotations

import time

import pytest
from test_rc import bridge_for, give, paired_phone

from orq.core import artefactos, deliveries, models as M
from orq.core.conversations import ConversationStore
from orq.core.models import AgentReq, Decision, Ticket
from orq.rc import bridge as B


@pytest.fixture(autouse=True)
def no_real_quota_calls(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)


def _delivered(hub) -> None:
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="Leer el motor", author=AgentReq(model="haiku"),
                              state=M.AWAITING_HUMAN))
    hub.mailbox.create(Ticket(id="T-002", kind="research", title="Otro", author=AgentReq(model="haiku"),
                              state=M.AWAITING_HUMAN))
    base = deliveries.folder(hub.state_dir)
    extra = deliveries.attachments_dir(hub.state_dir, "T-001")
    extra.mkdir(parents=True)
    (base / "T-001-autor-r0.md").write_text("# Informe\n", encoding="utf-8")
    (extra / "captura.png").write_bytes(b"\x89PNG....")
    (base / "T-002-autor-r0.md").write_text("# Otro\n", encoding="utf-8")


def _publish(hub, repo, title="Plan de implementación", body="# Plan\n", note="confírmalo") -> artefactos.Artefact:
    doc = repo / "docs" / "plan.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_bytes(body.encode("utf-8"))
    image = repo / "docs" / "esquema.png"
    image.write_bytes(b"\x89PNG..")
    return artefactos.publish(hub.state_dir, repo, [doc, image], title, note=note, by="maestro", conversation="C-001")


async def test_the_index_holds_tickets_and_maestro_with_every_field(repo):
    bridge, wire, host = bridge_for(repo)
    dev, key, _ = paired_phone()
    hub = bridge.hub
    _delivered(hub)
    a = _publish(hub, repo)
    n = int(time.time() * 1000)
    got = await give(bridge, wire, dev, key, {"op": "artifact.list"}, n)
    assert got["ok"], got
    assert got["total"] == 5, got
    assert got["next"] is None, got
    assert got["capped"] is False, got
    rows = got["artifacts"]
    assert {r["name"] for r in rows} == {"T-001-autor-r0.md", "T-001-adjuntos/captura.png", "T-002-autor-r0.md",
                                         "maestro/A-001/plan.md", "maestro/A-001/esquema.png"}
    for row in rows:
        assert set(row) >= {"name", "file", "title", "type", "bytes", "at", "version", "attachment", "origin"}, row
    plan = next(r for r in rows if r["name"] == "maestro/A-001/plan.md")
    assert plan == {"name": "maestro/A-001/plan.md", "file": "plan.md", "title": "Plan de implementación", "type": "text",
                    "bytes": 7, "at": round(a.created, 1), "version": 1, "attachment": False,
                    "origin": {"kind": "maestro", "id": "A-001", "title": "Plan de implementación", "by": "maestro",
                               "note": "confírmalo", "main": True}}
    image = next(r for r in rows if r["name"] == "maestro/A-001/esquema.png")
    assert image["type"] == "image" and image["attachment"] is True and image["origin"]["main"] is False
    shot = next(r for r in rows if r["name"] == "T-001-adjuntos/captura.png")
    assert shot["origin"] == {"kind": "ticket", "id": "T-001", "title": "Leer el motor"} and shot["attachment"] is True
    assert shot["type"] == "image" and shot["version"] == 0 and shot["bytes"] == 8
    report = next(r for r in rows if r["name"] == "T-001-autor-r0.md")
    assert report["title"] == "Informe del autor · ronda 0" and report["attachment"] is False
    assert got["mark"]["last"] == "A-001"
    # a page at a time
    first = await give(bridge, wire, dev, key, {"op": "artifact.list", "limit": 2}, n + 1)
    assert len(first["artifacts"]) == 2 and first["next"] == 2
    second = await give(bridge, wire, dev, key, {"op": "artifact.list", "offset": 4, "limit": 2}, n + 2)
    assert len(second["artifacts"]) == 1 and second["next"] is None
    # refused by what they say, each with its own order number (a repeated one would be refused for that)
    for k, bad in enumerate(({"offset": -1}, {"offset": "0"}, {"limit": 0}, {"limit": True}, {"offset": 1.5})):
        refused = await give(bridge, wire, dev, key, {"op": "artifact.list", **bad}, n + 10 + k)
        assert not refused["ok"] and refused["error"] == "A la orden le falta un dato.", (bad, refused)


async def test_two_thousand_files_go_in_pages_and_past_the_cap_the_oldest_are_left_out(repo, monkeypatch):
    bridge, wire, host = bridge_for(repo)
    dev, key, _ = paired_phone()
    hub = bridge.hub
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="Muchas capturas", author=AgentReq(model="haiku"),
                              state=M.AWAITING_HUMAN))
    extra = deliveries.attachments_dir(hub.state_dir, "T-001")
    extra.mkdir(parents=True)
    for k in range(2000):
        (extra / f"c{k:04d}.png").write_bytes(b"x")
    built = []
    real_index = artefactos.index
    monkeypatch.setattr(artefactos, "index", lambda *a, **kw: built.append(1) or real_index(*a, **kw))
    n, seen, offset = int(time.time() * 1000), 0, 0
    while offset is not None:
        page = await give(bridge, wire, dev, key, {"op": "artifact.list", "offset": offset}, n)
        n += 1
        assert len(page["artifacts"]) <= B.INDEX_PAGE and page["total"] == 2000
        seen += len(page["artifacts"])
        offset = page["next"]
    # four pages, one index: the pages come from a copy kept a few seconds, not from building it again each time
    assert seen == 2000
    assert len(built) == 1, f"el índice se construyó {len(built)} veces para 4 páginas"
    monkeypatch.setattr(B, "INDEX_MAX", 1500)
    capped = await give(bridge, wire, dev, key, {"op": "artifact.list", "offset": 1000}, n + 1)
    assert capped["capped"] is True and capped["total"] == 2000 and len(capped["artifacts"]) == 500 and capped["next"] is None


async def test_file_get_serves_an_artefact_of_the_maestro_picked_from_its_own_list(repo, tmp_path):
    bridge, wire, host = bridge_for(repo)
    dev, key, _ = paired_phone()
    hub = bridge.hub
    _delivered(hub)
    _publish(hub, repo)
    secret = tmp_path / "secreto.txt"
    secret.write_text("no es una entrega", encoding="utf-8")
    n = int(time.time() * 1000)
    got = (await give(bridge, wire, dev, key, {"op": "file.get", "artifact": "A-001", "name": "maestro/A-001/plan.md"}, n))["file"]
    assert got["type"] == "text" and got["mime"] == "text/plain; charset=utf-8" and got["bytes"] == 7
    assert wire.files[got["key"]] == deliveries.folder(hub.state_dir) / "maestro" / "A-001" / "plan.md"
    image = (await give(bridge, wire, dev, key, {"op": "file.get", "artifact": "a-001", "name": "maestro/A-001/esquema.png"}, n + 1))["file"]
    assert image["mime"] == "image/png"
    refused = [
        {"artifact": "A-001", "name": "maestro/A-001/../A-001.json"},
        {"artifact": "A-001", "name": "maestro/A-001.json"},
        {"artifact": "A-001", "name": "../secreto.txt"},
        {"artifact": "A-001", "name": str(secret)},
        {"artifact": "A-001", "name": "T-001-autor-r0.md"},               # another origin's
        {"artifact": "A-002", "name": "maestro/A-001/plan.md"},            # one that does not exist
        {"artifact": "../A-001", "name": "maestro/A-001/plan.md"},
        {"ticket": "T-002", "name": "maestro/A-001/plan.md"},              # a ticket cannot reach the Maestro's
        {"ticket": "T-002", "name": "T-001-autor-r0.md"},                  # nor another ticket's
        {"ticket": "T-001", "name": "maestro/A-001/plan.md"},
    ]
    for k, body in enumerate(refused):
        result = await give(bridge, wire, dev, key, {"op": "file.get", **body}, n + 10 + k)
        assert not result["ok"], body
    assert len(wire.files) == 2


async def test_a_publication_is_told_once_and_shows_in_the_conversation(repo):
    bridge, wire, host = bridge_for(repo)
    hub = bridge.hub
    bridge.watchers.add("phone")
    old = _publish(hub, repo, title="Ya estaba")
    bridge._baseline()
    bridge.tick(time.time() + 3)
    assert wire.of("notice") == []                                         # what was already there is not news
    talks = ConversationStore(hub.state_dir / "conversations")
    talks.set_current(talks.new("claude", "opus", None).id)
    new = _publish(hub, repo)
    bridge.tick(time.time() + 6)
    bridge.tick(time.time() + 9)
    told = wire.of("notice")
    assert len(told) == 1 and told[0]["event"] == "artifact" and told[0]["artifact"] == new.id
    assert told[0]["title"] == "El Maestro te deja: Plan de implementación v01" and told[0]["text"] == "confírmalo"
    assert told[0]["name"] == "maestro/A-002/plan.md" and old.id != new.id
    bridge._flush_events()
    live = [m["ev"] for m in wire.of("ev") if m["ev"]["data"].get("artifact")]
    assert live and live[-1]["agent_id"] == "orq" and live[-1]["data"]["artifact"] == {
        "id": "A-002", "title": "Plan de implementación", "version": 1, "name": "maestro/A-002/plan.md"}
    marks = [m for _, m in wire.sent if m["t"] in ("state", "snapshot") and "artifacts" in m]
    assert marks and marks[-1]["artifacts"]["last"] == "A-002"


async def test_a_question_carries_the_artefacts_it_is_about(repo):
    bridge, wire, host = bridge_for(repo)
    hub = bridge.hub
    a = _publish(hub, repo)
    hub.decisions.save(Decision(id="D-001", question="¿Seguimos con el plan?", options=["sí", "no"], artifacts=[a.id, "A-099"]))
    shot = bridge.snapshot()
    assert shot["decisions"][0]["artifacts"] == [{"id": "A-001", "title": "Plan de implementación", "version": 1,
                                                  "name": "maestro/A-001/plan.md"}]
