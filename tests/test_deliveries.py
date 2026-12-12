"""Attachments an author leaves for the person, and opening what a ticket delivered from the interface."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from conftest import fake_argv, git
from test_tui import SIZE, make_app, until

from orq import cli
from orq.config import load_profile
from orq.core import context, deliveries, models as M
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler
from orq.tui import render
from orq.tui.screens import ConfirmScreen, DeliveriesScreen, InboxScreen, TextScreen, TicketScreen


@pytest.fixture(autouse=True)
def no_real_quota_calls(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)
    monkeypatch.setattr("orq.tui.app.local_server_up", lambda: False)


async def test_what_an_author_leaves_for_the_person_is_collected_and_never_enters_git(repo, monkeypatch, capsys):
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="captura", author=AgentReq(model="opus", role="autor"),
                              max_rounds=0))
    original = scheduler._run_agent

    async def with_attachments(ticket_id, req, brief, **kw):
        assert ".orq-adjuntos/" in brief                      # the author is told where to leave them
        outcome = await original(ticket_id, req, brief, **kw)
        folder = kw["cwd"] / ".orq-adjuntos" / "calima"
        folder.mkdir(parents=True)
        (folder / "tres-modos.png").write_bytes(b"\x89PNG fake")
        (kw["cwd"] / ".orq-adjuntos" / "medidas.md").write_text("| a | b |\n", encoding="utf-8")
        return outcome
    monkeypatch.setattr(scheduler, "_run_agent", with_attachments)
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note      # untracked attachments did not dirty the tree
    worktree = hub.state_dir / "worktrees" / "T-001"
    assert not (worktree / ".orq-adjuntos").exists()
    names = [deliveries.describe(p, hub.state_dir) for p in deliveries.files_of(hub.state_dir, "T-001")]
    assert names[0].startswith("T-001-autor-r0.md  (informe")
    assert any(n.startswith("T-001-adjuntos/calima/tres-modos.png  (imagen") for n in names)
    assert any(n.startswith("T-001-adjuntos/medidas.md") for n in names)
    assert "orq-adjuntos" not in git(repo, "ls-tree", "-r", "--name-only", "orq/t-001")
    assert "/.orq-adjuntos/" in (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert cli.main(["ticket", "show", "T-001", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "entregas y adjuntos (3)" in out and "tres-modos.png" in out


def test_collecting_never_follows_a_link_out_of_the_attachments_folder(tmp_path):
    from orq.core import worktrees

    outside = tmp_path / "documentos"
    outside.mkdir()
    (outside / "privado.txt").write_text("no es un adjunto\n", encoding="utf-8")
    work = tmp_path / "wt"
    box = work / ".orq-adjuntos"
    box.mkdir(parents=True)
    (box / "captura.png").write_bytes(b"png")
    worktrees._make_link(outside.resolve(), box / "enlace")           # what a careless or hostile agent could leave
    state = tmp_path / "estado"
    moved = deliveries.collect(work, ".orq-adjuntos", state, "T-001")
    assert [p.name for p in moved] == ["captura.png"]
    assert (outside / "privado.txt").read_text(encoding="utf-8") == "no es un adjunto\n"       # untouched, not moved
    assert not (deliveries.attachments_dir(state, "T-001") / "enlace").exists()
    assert not box.exists()
    # a folder that is itself a link, or a path that climbs out, is not collected at all
    worktrees._make_link(outside.resolve(), work / "ligada")
    assert deliveries.collect(work, "ligada", state, "T-002") == [] and (outside / "privado.txt").exists()
    assert deliveries.collect(work, "../documentos", state, "T-003") == [] and (outside / "privado.txt").exists()


def test_only_things_that_are_looked_at_open_by_themselves_and_an_odd_exclude_file_is_no_problem(repo):
    for name in ("captura.PNG", "demo.gif", "video.mp4", "informe.pdf"):
        assert deliveries.opens_by_itself(Path(name)), name
    for name in ("instala.bat", "x.cmd", "x.ps1", "x.exe", "acceso.lnk", "pagina.html", "x.hta", "x.js", "x.vbs", "modelo.glb"):
        assert not deliveries.opens_by_itself(Path(name)), name
    script = repo / "instala.bat"
    script.write_text("echo no\n", encoding="utf-8")
    assert deliveries.open_with_system(script) == "ese tipo de archivo no se abre desde orq"
    # the repository's own exclude file may be in any encoding: a line is added, the rest is not touched
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_bytes("# cosas de José\nnotas/\n".encode("cp1252"))
    deliveries.keep_out_of_git(repo, ".orq-adjuntos")
    deliveries.keep_out_of_git(repo, ".orq-adjuntos")                  # twice: one line
    data = exclude.read_bytes()
    assert data.startswith("# cosas de José\nnotas/\n".encode("cp1252")) and data.count(b"/.orq-adjuntos/") == 1
    deliveries.keep_out_of_git(repo, "../fuera")                       # a path that climbs out is ignored
    assert b"fuera" not in exclude.read_bytes()


def test_a_project_that_already_ignores_the_folder_is_left_alone_and_it_can_be_turned_off(repo):
    (repo / ".gitignore").write_text("Logs/\n", encoding="utf-8")
    deliveries.keep_out_of_git(repo, "Logs/orq-adjuntos")
    exclude = repo / ".git" / "info" / "exclude"
    assert "orq-adjuntos" not in (exclude.read_text(encoding="utf-8") if exclude.is_file() else "")
    (repo / "orq.toml").write_text('[project]\nattachments_dir = ""\n', encoding="utf-8")
    profile = load_profile(repo)
    ticket = Ticket(id="T-1", kind="implement", title="x", author=AgentReq(model="opus"))
    assert "orq lo recoge" not in context.author_brief(ticket, profile, str(repo), "orq/t-1")
    assert deliveries.collect(repo, "", profile.state_dir, "T-1") == []


def asked_to_integrate(hub: Hub, ticket_id: str) -> list[str]:
    """Who asked to integrate the ticket, from its history. ``merge_requested`` is no good to wait for:
    the scheduler takes the request on its next pass and sets it back to False."""
    return [h.by for h in hub.mailbox.get(ticket_id).history if h.note == "integración pedida"]


async def test_deliveries_open_from_the_ticket_and_it_can_be_integrated_from_there(repo, monkeypatch):
    opened: list[Path] = []
    shown: list[Path] = []
    monkeypatch.setattr(deliveries, "open_with_system", lambda path: opened.append(Path(path)))
    monkeypatch.setattr(deliveries, "reveal", lambda path: shown.append(Path(path)))
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        folder = deliveries.folder(app.hub.state_dir)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "T-001-autor-r0.md").write_text("# Informe\nTodo en verde.\n", encoding="utf-8")
        extra = deliveries.attachments_dir(app.hub.state_dir, "T-001")
        extra.mkdir(parents=True)
        (extra / "captura.png").write_bytes(b"png")
        (extra / "instalar [ya].bat").write_text("echo algo que un agente dejó\n", encoding="utf-8")
        app.hub.mailbox.create(Ticket(id="T-001", kind="implement", title="listo", author=AgentReq(model="opus"),
                                      state=M.AWAITING_HUMAN))
        await pilot.press("f3")
        await until(pilot, lambda: isinstance(app.screen, InboxScreen))
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(app.screen, TicketScreen))
        await pilot.press("enter")                      # first action: its deliveries
        await until(pilot, lambda: isinstance(app.screen, DeliveriesScreen))
        await pilot.press("enter")                      # the report is read inside the interface
        await until(pilot, lambda: isinstance(app.screen, TextScreen))
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(app.screen, DeliveriesScreen))
        await pilot.press("down", "enter")              # the image opens with the system's program
        await until(pilot, lambda: opened == [extra / "captura.png"])
        await pilot.press("down", "enter")              # a script an agent left is shown in its folder, never started
        await until(pilot, lambda: shown == [extra / "instalar [ya].bat"])
        assert opened == [extra / "captura.png"]
        await pilot.press("down", "enter")              # and the folder itself
        await until(pilot, lambda: opened[-1] == extra)
        await pilot.press("escape")
        app.open_ticket("T-001")
        await until(pilot, lambda: isinstance(app.screen, TicketScreen))
        await pilot.press("down", "down", "enter")      # third action: integrate... which asks first
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("enter")                      # a reflex Enter says no
        await until(pilot, lambda: not isinstance(app.screen, ConfirmScreen))
        assert asked_to_integrate(app.hub, "T-001") == []
        app.open_ticket("T-001")
        await until(pilot, lambda: isinstance(app.screen, TicketScreen))
        await pilot.press("down", "down", "enter")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("down", "enter")              # yes
        await until(pilot, lambda: asked_to_integrate(app.hub, "T-001") == ["humano"])      # once: only the yes asked


def test_the_header_shows_the_week_and_a_ticket_its_cost(repo):
    hub = Hub(load_profile(repo))
    week_ago = time.time() - 8 * 86400
    hub.usage.record(project=hub.profile.name, cost_usd=3.5)
    hub.usage.record(project="otro", cost_usd=1.25)
    hub.usage.record(project=hub.profile.name, cost_usd=40.0, ts=week_ago)      # older than the week
    since = time.time() - 7 * 86400
    assert hub.usage.spent(since, hub.profile.name) == 3.5 and hub.usage.spent(since) == 4.75
    text = render.header_text("p", None, hub.quota, live=0, open_tickets=0, waiting=0, clock="12:00", spend=(3.5, 4.75)).plain
    assert "7 días: $3.50 aquí · $4.75 en todo (equiv. API)" in text
    ticket = Ticket(id="T-1", kind="implement", title="x", author=AgentReq(model="opus"), merged_commit="abcdef1234567890")
    ticket.runs.append(M.RunRecord(agent_id="a", role="autor", engine="claude", model="opus", cost_usd=2.0))
    ticket.runs.append(M.RunRecord(agent_id="b", role="auditor", engine="agy", model="gemini-4-neon", cost_usd=0.0))
    card = "\n".join(getattr(item, "plain", str(item)) for item in render.ticket_card(ticket))
    assert "coste:    $2.00 en 2 ejecuciones" in card and "integrado: abcdef123456" in card
