"""The Maestro hears without asking, and sessions write to each other (core/eventos.py)."""

from __future__ import annotations

import time

from orq.config import load_profile
from orq.core import eventos, locks
from orq.core.mailbox import DecisionStore
from orq.core.models import Decision


def test_an_inbox_hands_each_message_once(tmp_path):
    eventos.post(tmp_path, "¿terminó la CI?", "el Maestro de Inicio")
    eventos.post(tmp_path, "otra", "la persona")
    letters = eventos.take(tmp_path)
    assert [x["text"] for x in letters] == ["¿terminó la CI?", "otra"] and eventos.take(tmp_path) == []
    text = eventos.message(["el cerrojo «unity» quedó libre"], letters[:1])
    assert text.startswith("[mensaje de el Maestro de Inicio] ¿terminó la CI?") and "[aviso de orq] el cerrojo" in text


def test_the_maestro_hears_when_someone_elses_lock_is_free_and_a_permission_waits_too_long(repo):
    profile = load_profile(repo)
    watcher = eventos.Watcher(profile.name)
    locks.reserve("unity", "ci", "gates de 300e91c")
    locks.reserve("main", f"orq {profile.name} T-001", "integrando")
    assert watcher.events(profile.state_dir) == []                 # the first look only learns what is held
    locks.release("unity")
    locks.release("main")
    [event] = watcher.events(profile.state_dir)
    assert "«unity» quedó libre" in event and "ci" in event and "gates de 300e91c" in event   # not its own ticket's
    store = DecisionStore(profile.state_dir / "decisions")
    store.save(Decision(id="D-001", question="autor de T-001 pide usar Bash: npm test", options=["Permitir", "Rechazar"],
                        kind="permiso"))
    assert watcher.events(profile.state_dir) == []
    later = time.time() + eventos.PERMISSION_STALE_S + 5
    [event] = watcher.events(profile.state_dir, later)
    assert event.startswith("D-001 lleva") and watcher.events(profile.state_dir, later) == []


def test_say_reaches_an_open_session_through_its_inbox(repo, monkeypatch, capsys):
    from orq import cli

    monkeypatch.setattr(cli, "_interface_open", lambda profile: True)
    monkeypatch.setattr(cli, "_holder_kind", lambda profile: "rc")
    assert cli.main(["say", "mira", "T-003", "-C", str(repo)]) == 0
    assert "buzón" in capsys.readouterr().out
    [letter] = eventos.take(load_profile(repo).state_dir)
    assert letter["text"] == "mira T-003"
