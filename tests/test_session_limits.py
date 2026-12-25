"""What the session chose (from the phone) wins over the profile: agents per lab and how far each quota is spent."""

from __future__ import annotations

import json
import shutil

import pytest

from orq.config import load_profile
from orq.core import catalog
from orq.core.hub import Hub
from orq.core.quota import POOL_ANTHROPIC, Pool, Window
from orq.ordenes import estado


def test_without_a_choice_the_profile_says_and_the_defaults_stay(repo):
    profile = load_profile(repo)
    assert profile.agents_per_lab() == 2 and profile.stop_for("claude") == 0.85 and profile.stop_for("codex") == 0.85
    assert profile.session_limits() == {} and estado.session_limit_lines(profile) == []


def test_what_the_session_chose_wins_over_the_profile(repo):
    (repo / "orq.toml").write_text("[limits]\nmax_agents_per_lab = 3\nstop_at_engine = { claude = 1.0 }\n", encoding="utf-8")
    profile = load_profile(repo)
    assert profile.agents_per_lab() == 3 and profile.stop_for("claude") == 1.0 and profile.stop_for("agy") == 0.85

    profile.save_session_limits(agents=5, stop_at={"agy": 0.9})
    again = load_profile(repo)                      # another process reads the same choice
    assert again.agents_per_lab() == 5 and again.stop_for("agy") == 0.9
    assert again.stop_for("claude") == 1.0 and again.stop_for("codex") == 0.85      # what was not chosen: the profile

    profile.save_session_limits(stop_at={"claude": 0.6})
    assert profile.stop_for("claude") == 0.6 and profile.stop_for("agy") == 0.9 and profile.agents_per_lab() == 5
    assert profile.load_session()["stop_at_engine"] == {"agy": 0.9, "claude": 0.6}
    assert estado.session_limit_lines(profile) == ["Límites de esta sesión:",
                                                "  agentes por laboratorio: 5 (elegido en la sesión)",
                                                "  cuota de Antigravity (Gemini, y Claude/GPT por agy): hasta el 90 % (elegido en la sesión)",
                                                "  cuota de Claude Code: hasta el 60 % (elegido en la sesión)"]
    profile.save_session_limits(stop_at={"claude": 1.0})
    assert "  cuota de Claude Code: sin límite (elegido en la sesión)" in estado.session_limit_lines(profile)


@pytest.mark.parametrize("agents, stop_at", [
    (0, None), (9, None), (True, None), (2.5, None), ("3", None),
    (None, {"claude": 0.49}), (None, {"claude": 1.01}), (None, {"claude": "0.9"}), (None, {"claude": True}),
    (None, {"claude": float("nan")}), (None, {"ollama": 0.9}), (None, {"gemini": 0.9}),
])
def test_values_out_of_range_are_refused_and_nothing_changes(repo, agents, stop_at):
    profile = load_profile(repo)
    profile.save_session_limits(agents=4, stop_at={"claude": 0.7})
    with pytest.raises(ValueError):
        profile.save_session_limits(agents=agents, stop_at=stop_at)
    assert profile.agents_per_lab() == 4 and profile.stop_for("claude") == 0.7


def test_the_edges_are_accepted(repo):
    profile = load_profile(repo)
    profile.save_session_limits(agents=1, stop_at={"claude": 0.5, "codex": 1})
    assert profile.agents_per_lab() == 1 and profile.stop_for("claude") == 0.5 and profile.stop_for("codex") == 1.0
    profile.save_session_limits(agents=8)
    assert profile.agents_per_lab() == 8


def test_a_session_file_edited_by_hand_with_bad_values_falls_back_to_the_profile(repo):
    profile = load_profile(repo)
    profile.save_session(max_agents_per_lab=50, stop_at_engine={"claude": 2, "agy": "mucho", "ollama": 0.9, "codex": 0.95})
    assert profile.agents_per_lab() == 2 and profile.stop_for("claude") == 0.85 and profile.stop_for("agy") == 0.85
    assert profile.stop_for("codex") == 0.95
    profile.save_session(stop_at_engine="todo")
    assert profile.stop_for("codex") == 0.85
    assert json.loads(profile.session_file().read_text(encoding="utf-8"))["max_agents_per_lab"] == 50


def test_the_hub_launches_by_what_the_session_chose(repo):
    hub = Hub(load_profile(repo))
    assert hub.load("claude", "opus")[1] == 2
    hub.profile.save_session_limits(agents=6)
    assert hub.load("claude", "opus")[1] == 6
    assert hub.load("ollama", "qwen3")[1] == hub.profile.limits.max_local_agents       # the card's own cap is not this

    # the Anthropic window at 90 %: the profile's 85 % stops it, the session's 95 % lets it go on
    hub.quota.pools[POOL_ANTHROPIC] = Pool(POOL_ANTHROPIC, windows={"5h": Window(0.90, None, "allowed")})
    ok, why = hub.can_launch("claude", "opus")
    assert not ok and "90" in why
    hub.profile.save_session_limits(stop_at={"claude": 0.95})
    assert hub.can_launch("claude", "opus") == (True, "")
    hub.profile.save_session_limits(stop_at={"claude": 0.9})
    assert not hub.can_launch("claude", "opus")[0]


def test_the_engines_offered_are_the_ones_doctor_finds(monkeypatch):
    seen = []

    def which(name, *a, **k):
        seen.append(name)
        return f"C:/bin/{name}.exe" if name in ("claude", "codex") else None

    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setattr(catalog, "_installed", (0.0, []))
    assert catalog.installed_quota_engines() == ["claude", "codex"]
    asked = len(seen)
    assert catalog.installed_quota_engines() == ["claude", "codex"] and len(seen) == asked      # kept a while
    assert "ollama" not in seen
