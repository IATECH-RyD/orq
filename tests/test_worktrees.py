"""A worktree shares the project's notes and role memory through links, and removing it never touches them."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

from orq.config import WorktreeSpec
from orq.core import gitops, kit as K, worktrees


def _git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "reservas"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    (root / ".gitignore").write_text(".claude/relevo/\n.claude/agent-memory/\nCLAUDE.local.md\n", encoding="utf-8")
    (root / "CLAUDE.md").write_text("# Juego\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "inicial")
    (root / ".claude" / "relevo" / "informes").mkdir(parents=True)
    (root / ".claude" / "relevo" / "RELEVO.md").write_text("estado\n", encoding="utf-8")
    (root / ".claude" / "relevo" / "informes" / "20260101-x-backend.md").write_text("informe\n", encoding="utf-8")
    (root / ".claude" / "agent-memory" / "backend").mkdir(parents=True)
    (root / ".claude" / "agent-memory" / "backend" / "MEMORY.md").write_text("recuerdo\n", encoding="utf-8")
    (root / "CLAUDE.local.md").write_text("rutas\n", encoding="utf-8")
    (root / "unity" / "Library" / "PackageCache" / "com.x").mkdir(parents=True)
    (root / "unity" / "Library" / "PackageCache" / "com.x" / "package.json").write_text("{}", encoding="utf-8")
    return root


def test_a_worktree_shares_notes_and_memory_and_removing_it_leaves_them_intact(tmp_path):
    root = _project(tmp_path)
    state = tmp_path / "estado"
    wt = state / "worktrees" / "T-001"
    asyncio.run(gitops.add_worktree(root, wt, "orq/t-001", "HEAD"))
    spec = WorktreeSpec(link=[".claude/relevo", ".claude/agent-memory/backend"], copy_files=["CLAUDE.local.md"],
                        seed=["unity/Library/PackageCache"])
    done = worktrees.prepare(root, wt, state, spec)
    assert len(done) == 4 and worktrees.is_link(wt / ".claude" / "relevo")
    # what an agent writes in the worktree lands in the real folder
    (wt / ".claude" / "relevo" / "informes" / "20260102-y-autor.md").write_text("nuevo\n", encoding="utf-8")
    assert (root / ".claude" / "relevo" / "informes" / "20260102-y-autor.md").read_text(encoding="utf-8") == "nuevo\n"
    assert (wt / "CLAUDE.local.md").is_file() and not worktrees.is_link(wt / "CLAUDE.local.md")
    assert (wt / "unity" / "Library" / "PackageCache" / "com.x" / "package.json").is_file()
    # a link orq did not record is also taken away safely
    worktrees._make_link((root / ".claude" / "agent-memory").resolve(), wt / "otro-enlace")
    out = worktrees.remove(root, wt, state)
    assert not wt.exists() and any("quita el enlace" in line for line in out)
    assert (root / ".claude" / "relevo" / "RELEVO.md").read_text(encoding="utf-8") == "estado\n"
    assert len(list((root / ".claude" / "relevo" / "informes").iterdir())) == 2
    assert (root / ".claude" / "agent-memory" / "backend" / "MEMORY.md").is_file()
    assert (root / "unity" / "Library" / "PackageCache" / "com.x" / "package.json").is_file()
    assert "T-001" not in subprocess.run(["git", "worktree", "list"], cwd=root, capture_output=True, text=True).stdout


def test_adopting_proposes_the_links_and_the_seed(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    root = _project(tmp_path)
    (root / "unity" / "ProjectSettings").mkdir(parents=True)
    (root / "unity" / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.3.1f1\n", encoding="utf-8")
    (root / ".claude" / "agents").mkdir(parents=True)
    (root / ".claude" / "agents" / "backend.md").write_text("---\nname: backend\nmodel: opus\n---\n", encoding="utf-8")
    found = K.scan(root)
    assert worktrees.proposals(root, found) == {"link": [".claude/relevo", ".claude/agent-memory/backend"],
                                                "copy": ["CLAUDE.local.md"], "seed": ["unity/Library/PackageCache"]}
    changes = K.adoption_changes(found, K.offered(found), "ahora")
    assert changes["worktrees"]["seed"] == ["unity/Library/PackageCache"]
    assert "**/*.anim" in changes["review"]["exclude"]
