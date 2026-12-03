"""A project started with other agent tools: orq finds what it uses, says so, adopts it and hands each
engine only what it cannot load by itself."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from conftest import fake_argv

from orq import cli
from orq.adapters.agy import AgyAdapter
from orq.adapters.base import MODE_AUTHOR, RunSpec
from orq.config import load_profile
from orq.core import context, gpu, kit as K, locks, models as M
from orq.core.hub import Hub
from orq.core.maestro import build_instructions
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler

ROLE = """---
name: tech-artist
description: Artista tecnico. Shaders, materiales y exportacion de Blender.
tools: Read, Edit, Write, Bash
model: opus
effort: high
skills: blender-export
---

Eres el artista tecnico del proyecto. Nunca toques escenas sin el cerrojo de Unity.
"""
SKILL = """---
name: blender-export
description: Exporta un FBX listo para Unity con Blender sin interfaz.
---

1. Ejecuta tools/blender/export.ps1
"""
RULE = """---
paths:
  - "unity/**/*.shader"
---

# Reglas de shaders
- Nada de geometry shaders.
"""


@pytest.fixture
def claude_project(repo, tmp_path, monkeypatch):
    """The test repository dressed as a Claude Code project, with a user home of its own."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    (repo / "CLAUDE.md").write_text("# Proyecto\nCompila con tools/build.ps1\n", encoding="utf-8")
    for folder, name, text in ((".claude/agents", "tech-artist.md", ROLE), (".claude/skills/blender-export", "SKILL.md", SKILL),
                               (".claude/rules", "shaders.md", RULE), (".claude/relevo", "RELEVO.md", "# Relevo\nIba por el pilar.\n")):
        (repo / folder).mkdir(parents=True, exist_ok=True)
        (repo / folder / name).write_text(text, encoding="utf-8")
    (repo / ".claude" / "agent-memory" / "tech-artist").mkdir(parents=True)
    settings = {"permissions": {"allow": ["Bash(unity *)", "PowerShell(adb *)", "Bash(git status*)"],
                                "deny": ["Bash(git push --force*)", "Read(./.env*)"]},
                "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "powershell -File tools/compile.ps1"}]}]}}
    (repo / ".claude" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    (repo / "unity" / "ProjectSettings").mkdir(parents=True)
    (repo / "unity" / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.3.1f1\n", encoding="utf-8")
    K.forget()
    yield repo
    K.forget()


def test_the_scan_finds_what_the_project_already_uses(claude_project):
    found = K.scan(claude_project)
    assert found.tools == ["Claude Code"]
    assert ("CLAUDE.md", "Claude Code") in found.instructions
    role = found.role("TECH-ARTIST")
    assert role and role.model == "opus" and role.effort == "high" and role.skills == ["blender-export"]
    assert role.memory_dir == ".claude/agent-memory/tech-artist"
    assert [s.name for s in found.skills] == ["blender-export"]
    assert found.rules[0].globs == ["unity/**/*.shader"]
    assert [h.event for h in found.hooks] == ["Stop"]
    assert ("Unity", "unity (Editor 6000.3.1f1)") in found.resources and found.locks == ["unity", "adb", "phone"]
    text = "\n".join(K.describe(found))
    assert "Roles (agentes con nombre): 1: tech-artist [opus]" in text and "relevo entre sesiones" in text


def test_adopting_writes_the_choice_in_orqs_registry_not_in_the_project(claude_project, capsys):
    where = ["-C", str(claude_project)]
    assert cli.main(["adopt", "--dry-run", *where]) == 0
    assert "Cómo lo usaría orq" in capsys.readouterr().out
    assert not load_profile(claude_project).kit.adopted
    assert cli.main(["adopt", "--yes", "--skip", "mcp", *where]) == 0
    out = capsys.readouterr().out
    assert "Adoptado" in out
    profile = load_profile(claude_project)
    assert profile.kit.adopted and profile.kit.roles and profile.kit.permissions
    assert {"Skill", "Task"} <= set(profile.extra_tools) and profile.locks == ["unity", "adb", "phone"]
    assert profile.source.startswith("registro") and not (claude_project / "orq.toml").exists()
    assert "git status" not in json.dumps(load_profile(claude_project).model_dump(mode="json")["author_allowed_tools"])


def test_each_engine_gets_only_what_it_cannot_load_by_itself(claude_project):
    cli.main(["adopt", "--yes", "-C", str(claude_project)])
    profile = load_profile(claude_project)
    ticket = Ticket(id="T-001", kind="implement", title="shader", author=AgentReq(engine="agy", model="gemini-4-neon", role="autor"))
    shader = ["unity/Assets/Fold.shader"]
    gemini = context.reading_list(ticket, profile, kind="author", role="autor", engine="agy", touched=shader, persona="tech-artist")
    assert gemini.files == ["CLAUDE.md", ".claude/rules/shaders.md", ".claude/agents/tech-artist.md"]
    assert "Tu rol en este proyecto: tech-artist" in gemini.notes and "**blender-export**" in gemini.notes
    assert "## Skills del proyecto" in context.author_brief(ticket, profile, "wt", "rama", gemini)
    # Claude loads CLAUDE.md, its rules, roles and skills by itself: nothing to add
    claude = context.reading_list(ticket, profile, kind="author", role="autor", engine="claude", touched=shader, persona="tech-artist")
    assert claude.files == [] and claude.notes == ""
    # the shader rule only for whoever touches shaders; notes from earlier sessions for research
    other = context.reading_list(ticket, profile, kind="author", role="autor", engine="agy", touched=["unity/Assets/A.cs"])
    assert ".claude/rules/shaders.md" not in other.files
    research = context.reading_list(ticket, profile, kind="research", role="investigador", engine="agy")
    assert ".claude/relevo/RELEVO.md" in research.files
    # the Maestro knows the roles and the locks
    text = build_instructions(profile)
    assert "Roles para `--as`" in text and "- tech-artist [opus]" in text and "Cerrojos de este proyecto: unity, adb, phone" in text


def test_gemini_writes_code_with_the_projects_command_rules_translated(tmp_path):
    spec = RunSpec(agent_id="a1", engine="agy", model="gemini-4-neon", cwd=tmp_path, mode=MODE_AUTHOR,
                   allowed_tools=["Bash(git status*)", "PowerShell(unity *)", "Read(./x)"],
                   denied_tools=["Bash(git push --force*)"], add_dirs=[tmp_path / "repo" / ".git"])
    argv = AgyAdapter().build_argv(spec)
    settings = json.loads(argv[argv.index("--settings") + 1])
    # measured on agy 1.5.20: only regex rules match a part of a command (the * of "git push*" is literal)
    assert settings["permissions"]["allow"] == ["command(regex:^git status.*)", "command(regex:^unity.*)"]
    deny = settings["permissions"]["deny"]
    assert "command(regex:^git push --force.*)" in deny and "command(regex:^git push.*)" in deny
    assert "--mode" not in argv and str(tmp_path / "repo" / ".git") in argv


def test_an_author_can_fetch_but_never_push(tmp_path):
    """agy's deny rules did not stop a push on Windows: every author's git refuses to push by itself."""
    import os
    import subprocess

    from orq.core.runner import no_push_env

    origin, work = tmp_path / "origen", tmp_path / "trabajo"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    for args in (["config", "user.email", "t@t"], ["config", "user.name", "t"], ["commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", *args], cwd=work, check=True)
    env = dict(os.environ)
    env.update(no_push_env(env))
    pushed = subprocess.run(["git", "push", "-q", "origin", "HEAD"], cwd=work, env=env, capture_output=True, text=True)
    assert pushed.returncode != 0 and "orq-push-prohibido" in pushed.stderr
    assert subprocess.run(["git", "fetch", "-q", "origin"], cwd=work, env=env).returncode == 0
    assert subprocess.run(["git", "push", "-q", "origin", "HEAD"], cwd=work, capture_output=True).returncode == 0  # without it, it can


def test_a_role_ticket_from_the_command_line(claude_project, capsys):
    where = ["-C", str(claude_project)]
    cli.main(["adopt", "--yes", *where])
    assert cli.main(["ticket", "new", "--kind", "implement", "--title", "shader", "--as", "tech-artist",
                     "--lock", "unity", "--review", "agy:gemini-4-neon@high", *where]) == 0
    ticket = Hub(load_profile(claude_project)).mailbox.get("T-001")
    assert ticket.author.engine == "claude" and ticket.author.model == "opus" and ticket.author.effort == "high"
    assert ticket.author.native_agent == "tech-artist" and ticket.author.role == "tech-artist" and ticket.locks == ["unity"]
    with pytest.raises(SystemExit):
        cli.main(["ticket", "new", "--kind", "research", "--title", "x", "--as", "nadie", *where])


def test_named_locks_between_sessions(claude_project, card, capsys):
    where = ["-C", str(claude_project)]
    assert cli.main(["lock", "reserve", "--name", "unity", "--by", "estudio", "--for", "probar", *where]) == 0
    ok, why = locks.can_take("unity", "orq otro")
    assert not ok and "estudio para probar" in why
    assert cli.main(["lock", "reserve", "--name", "unity", "--by", "otro", *where]) == 1
    assert cli.main(["lock", "release", "--name", "unity", "--by", "estudio", *where]) == 0
    assert locks.can_take("unity", "orq otro")[0]
    # an open Unity Editor counts as holding the unity lock
    card.blockers = [gpu.Blocker("Unity", 4242, "Editor, proyecto Juego")]
    gpu.clear_cache()
    ok, why = locks.can_take("unity", "orq otro")
    assert not ok and "Unity" in why
    card.blockers = []
    gpu.clear_cache()
    assert locks.take_all(["adb", "phone"], "orq x", "T-9")[0] and not locks.can_take("phone", "orq y")[0]
    locks.release_all(["adb", "phone"], "orq x")
    assert locks.status(["adb"]) == ["adb: libre"]


async def test_a_ticket_waits_for_its_lock_holds_it_and_gives_it_back(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SLEEP", "2")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "slow"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar el telefono", locks=["phone"],
                              author=AgentReq(engine="claude", model="haiku", role="investigador")))
    try:
        locks.reserve("phone", "estudio", "probar la APK")
        scheduler.tick()
        assert not scheduler.active and hub.mailbox.get("T-001").state == M.QUEUED
        locks.release("phone", "estudio")
        scheduler.tick()
        task = scheduler.active["T-001"]
        await asyncio.sleep(0.8)
        assert not locks.can_take("phone", "estudio")[0]          # held while it works
        await asyncio.wait_for(task, 60)
        ticket = hub.mailbox.get("T-001")
        assert ticket.state == M.DONE, ticket.history[-1].note
        assert locks.can_take("phone", "estudio")[0]
    finally:
        await hub.stop_all()


def test_orq_run_waits_for_a_busy_lock_instead_of_skipping_the_ticket(repo, monkeypatch, capsys):
    import threading

    monkeypatch.setenv("ORQ_LOCK_POLL", "0.2")
    original = Hub.__init__

    def with_fake_agents(self, *a, **k):
        original(self, *a, **k)
        self.argv_factory = fake_argv({"*": "ok"})
    monkeypatch.setattr(Hub, "__init__", with_fake_agents)
    Hub(load_profile(repo)).mailbox.create(Ticket(id="T-001", kind="research", title="mirar el telefono", locks=["phone"],
                                                  author=AgentReq(engine="claude", model="haiku", role="investigador")))
    locks.reserve("phone", "estudio", "probar la APK")
    timer = threading.Timer(1.0, locks.release, args=("phone", "estudio"))
    timer.start()
    try:
        assert cli.main(["run", "T-001", "-C", str(repo)]) == 0
    finally:
        timer.cancel()
        locks.release("phone", "estudio")
    out = capsys.readouterr().out
    assert "T-001 espera: cerrojo phone tomado por" in out and "T-001: HECHO" in out.upper()
    assert locks.can_take("phone", "estudio")[0]


async def test_opening_orq_in_such_a_project_asks_once_and_adopts(claude_project):
    from textual.widgets import OptionList

    from orq.core.catalog import claude_choices
    from orq.tui.app import OrqApp
    from orq.tui.screens import AdoptScreen

    profile = load_profile(claude_project)
    hub = Hub(profile)
    hub.argv_factory = fake_argv({"*": "ok"})
    app = OrqApp(profile, hub=hub, choices=claude_choices(), no_maestro=True)
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause(0.5)
        assert isinstance(app.screen, AdoptScreen)
        options = app.screen.query_one(OptionList)
        options.highlighted = 0                        # "Sí, úsalo todo"
        await pilot.press("enter")
        await pilot.pause(0.5)
        assert not isinstance(app.screen, AdoptScreen)
        assert app.profile.kit.adopted and app.profile.locks == ["unity", "adb", "phone"]
        assert hub.profile is app.profile and "Skill" in hub.profile.extra_tools
    assert load_profile(claude_project).kit.adopted
    K.forget()
    assert not K.should_offer(load_profile(claude_project))       # never asked twice


def test_declining_is_remembered(claude_project):
    profile = load_profile(claude_project)
    assert K.should_offer(profile)
    K.decline(profile)
    assert not K.should_offer(load_profile(claude_project))
    assert cli.main(["adopt", "--yes", "-C", str(claude_project)]) == 0      # adopting by hand still works
    assert load_profile(claude_project).kit.adopted


def test_a_note_split_by_powershell_is_kept_whole(repo, capsys):
    Hub(load_profile(repo)).mailbox.create(Ticket(id="T-001", kind="research", title="x", author=AgentReq(model="opus")))
    # what PowerShell 5.1 passes for a note with "a quoted phrase" inside: several arguments, no quotes
    assert cli.main(["ticket", "note", "T-001", "la decisión sin", "código hasta Gate 2", "es de progresión.\nFin.",
                     "--by", "Juego-agente1", "-C", str(repo)]) == 0
    assert "partida en 3 trozos" in capsys.readouterr().err
    from orq.core.scheduler import take_notes
    notes = take_notes(load_profile(repo).state_dir, "T-001")
    assert [n["text"] for n in notes] == ["la decisión sin código hasta Gate 2 es de progresión.\nFin."]
    assert notes[0]["by"] == "Juego-agente1"


def test_the_maestro_gets_the_handoff_and_claude_codes_own_memory_of_the_project(claude_project, capsys):
    import re

    from orq.core.maestro import _memory_dirs, claude_memory_index

    slug = re.sub(r"[^A-Za-z0-9]", "-", str(claude_project))
    memory_dir = Path.home() / ".claude" / "projects" / slug / "memory"
    memory_dir.mkdir(parents=True)
    (memory_dir / "MEMORY.md").write_text("- [Push](push.md) — el push es una autorización puntual de la persona\n", encoding="utf-8")
    assert cli.main(["adopt", "--yes", "-C", str(claude_project)]) == 0
    K.forget()
    profile = load_profile(claude_project)
    text = build_instructions(profile)
    assert "Antes de tu primera respuesta lee: .claude/relevo/RELEVO.md." in text
    assert "no lo haces\n   tú: se encarga con un ticket" in text                  # the project's own orchestration rules
    assert "orq ticket integrate" in text
    index = claude_memory_index(profile)
    assert "el push es una autorización puntual" in index and str(memory_dir) in index
    assert _memory_dirs(profile) == [memory_dir]                                # so the Maestro can open each memory
    # without adopting the memories, nothing of this is handed over
    profile.kit.memories = False
    assert claude_memory_index(profile) == "" and _memory_dirs(profile) == []
