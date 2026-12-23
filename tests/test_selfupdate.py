"""``orq self-update`` and the news a Maestro hears after it (core/selfupdate.py, core/novedades.py)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from conftest import deliver_notices
from test_sessions import NEON, OPUS, heard, messages, new_hub, say  # noqa: F401  (heard is a fixture)

from orq import __version__, cli, paths
from orq.config import MaestroSpec, load_profile
from orq.core import eventos, models as M, novedades, selfupdate
from orq.core.maestro import MaestroSession
from orq.core.mailbox import Mailbox
from orq.core.scheduler import Scheduler

NEWS = """# Novedades

## 0.3.0 (2026-12-05)
- tercera

## 0.2.0 (2026-12-01)
- segunda
  con dos líneas

## 0.1.5
- intermedia
"""


# -- the news ---------------------------------------------------------------------

def test_news_are_read_by_version_and_only_what_is_newer_is_told():
    found = novedades.entries(NEWS)
    assert [e.version for e in found] == ["0.3.0", "0.2.0", "0.1.5"]
    assert found[1].date == "2026-12-01" and found[1].text == "- segunda\n  con dos líneas"
    assert [e.version for e in novedades.since("0.1.5", "0.3.0", NEWS)] == ["0.3.0", "0.2.0"]
    # never what is not installed yet
    assert [e.version for e in novedades.since("0.1.0", "0.2.0", NEWS)] == ["0.2.0", "0.1.5"]
    assert novedades.since("0.3.0", "0.3.0", NEWS) == []
    text = novedades.render(novedades.since("0.1.5", "0.3.0", NEWS), "0.1.5")
    assert text.startswith("[novedades de orq]") and "0.1.5 → 0.3.0" in text and "orq novedades" in text


def test_every_version_of_orq_says_what_it_brings():
    """A version without its entry would update the Maestros without telling them anything."""
    assert novedades.entries()[0].version == __version__


def test_a_project_remembers_the_last_news_its_maestro_heard(tmp_path):
    assert novedades.seen(tmp_path) == novedades.BEFORE_NEWS
    novedades.mark_seen(tmp_path, "0.2.0")
    assert novedades.seen(tmp_path) == "0.2.0"
    # it keeps whatever else the file holds
    data = json.loads((tmp_path / "maestro.json").read_text(encoding="utf-8"))
    data["otra"] = 1
    (tmp_path / "maestro.json").write_text(json.dumps(data), encoding="utf-8")
    novedades.mark_seen(tmp_path, "0.3.0")
    assert json.loads((tmp_path / "maestro.json").read_text(encoding="utf-8")) == {"seen_version": "0.3.0", "otra": 1}


async def _resumed_after_an_update(repo, heard, spec):
    hub, _ = new_hub(repo)
    first = MaestroSession(hub, MaestroSpec.parse(spec))
    await say(first, "empieza")
    assert novedades.seen(hub.state_dir) == __version__        # a new conversation starts with today's instructions
    first.detach()
    await first.close()
    novedades.mark_seen(hub.state_dir, novedades.BEFORE_NEWS)   # orq was updated after that

    again = MaestroSession(hub, MaestroSpec.parse(spec))
    await say(again, "sigue con lo de antes")
    await say(again, "y ahora esto")
    again.detach()
    await again.close()
    texts = [m["text"] for m in messages(heard)]
    return hub, texts


async def test_a_maestro_resumed_after_an_update_hears_what_changed_once(repo, heard):
    hub, texts = await _resumed_after_an_update(repo, heard, OPUS)
    assert "[novedades de orq]" not in texts[0]
    told = [t for t in texts if "[novedades de orq]" in t]
    assert len(told) == 1 and told[0].endswith("sigue con lo de antes") and f"## {__version__}" in told[0]
    # Claude gets its instructions on every start: they are not sent again
    assert "[instrucciones de orq, actualizadas]" not in told[0]
    assert texts[-1] == "y ahora esto"
    assert novedades.seen(hub.state_dir) == __version__


async def test_a_gemini_maestro_resumed_after_an_update_also_gets_its_instructions_again(repo, heard):
    """agy has no way to extend its system prompt: what Claude gets on every start, Gemini gets here."""
    _, texts = await _resumed_after_an_update(repo, heard, NEON)
    told = [t for t in texts if "[novedades de orq]" in t]
    assert len(told) == 1 and "[instrucciones de orq, actualizadas]" in told[0] and "orq novedades" in told[0]
    assert told[0].endswith("sigue con lo de antes")


# -- self-update ----------------------------------------------------------------------

def _session(tmp_path, name="juego") -> selfupdate.Session:
    state = paths.ensure(tmp_path / "state" / f"{name}-abc")
    return selfupdate.Session(name, 4242, str(state), str(tmp_path / name), False)


def test_a_session_is_busy_while_an_agent_works_and_always_while_it_integrates(tmp_path):
    s = _session(tmp_path)
    state = Path(s.state_dir)
    assert selfupdate.busy(s) == []
    fleet = {"ts": time.time(), "agents": [{"number": "M", "role": "maestro", "state": "LISTO"},
                                           {"number": "1", "role": "autor", "state": "HERRAMIENTA"}]}
    (state / "fleet.json").write_text(json.dumps(fleet), encoding="utf-8")
    assert selfupdate.busy(s) == ["trabajando: 1 autor"]
    assert selfupdate.busy(s, now_too=True) == []
    # a fleet file nobody writes any more is a session that is not working
    fleet["ts"] = time.time() - 600
    (state / "fleet.json").write_text(json.dumps(fleet), encoding="utf-8")
    assert selfupdate.busy(s) == []
    box = Mailbox(state / "mailbox")
    box.create(M.Ticket(id="T-007", title="x", brief="b", state=M.MERGING))
    assert selfupdate.busy(s, now_too=True) == ["integrando T-007"]


def test_the_app_is_published_only_when_a_newer_one_was_built(tmp_path):
    repo = tmp_path / "repo"
    build = paths.ensure(repo / "android" / "build")
    assert selfupdate.app_to_publish(repo) is None
    (build / "orq.apk").write_bytes(b"apk")
    (build / "orq.apk.json").write_text(json.dumps({"code": 16, "name": "0.5.4"}), encoding="utf-8")
    assert selfupdate.app_to_publish(repo)[1]["code"] == 16
    selfupdate.remember_published({"code": 16, "name": "0.5.4"})
    assert selfupdate.app_to_publish(repo) is None


def _fake_worker(monkeypatch, log: list):
    monkeypatch.setattr(selfupdate, "stop_session", lambda pid, wait=15.0: log.append(("stop", pid)))
    monkeypatch.setattr(selfupdate, "reinstall", lambda repo: (log.append(("reinstall", str(repo))), (True, "ok"))[1])
    monkeypatch.setattr(selfupdate, "installed_version", lambda: "9.9.9")
    monkeypatch.setattr(selfupdate, "reopen", lambda s: (log.append(("reopen", s.name)), True)[1])
    monkeypatch.setattr(selfupdate, "publish_app", lambda apk: (log.append(("app", apk.name)), True)[1])
    monkeypatch.setattr(selfupdate, "_git", lambda repo, *args: "abc1234" if args[0] == "rev-parse" else "")


def test_the_worker_waits_for_the_work_then_closes_reinstalls_and_reopens(tmp_path, monkeypatch):
    log: list = []
    _fake_worker(monkeypatch, log)
    s = _session(tmp_path)
    box = Mailbox(Path(s.state_dir) / "mailbox")
    box.create(M.Ticket(id="T-001", title="x", brief="b", state=M.MERGING))
    repo = tmp_path / "repo"
    build = paths.ensure(repo / "android" / "build")
    (build / "orq.apk").write_bytes(b"apk")
    (build / "orq.apk.json").write_text(json.dumps({"code": 17, "name": "0.5.5"}), encoding="utf-8")

    def sleep(_):
        log.append(("sleep",))
        ticket = box.get("T-001")
        ticket.state = M.DONE                 # the integration ends while it waits
        box.save(ticket)

    status = selfupdate.run_worker(selfupdate.Plan(repo=str(repo), sessions=[s], now=True), sleep=sleep)
    assert [entry[0] for entry in log] == ["sleep", "stop", "reinstall", "reopen", "app"]
    assert status["ok"] and status["to_version"] == "9.9.9" and status["commit"] == "abc1234"
    assert status["reopened"] == ["juego"] and any("0.5.5" in n for n in status["notes"])
    assert selfupdate.last_status()["ok"]


def test_the_worker_gives_up_without_touching_anything_if_the_work_does_not_end(tmp_path, monkeypatch):
    log: list = []
    _fake_worker(monkeypatch, log)
    s = _session(tmp_path)
    Mailbox(Path(s.state_dir) / "mailbox").create(M.Ticket(id="T-001", title="x", brief="b", state=M.MERGING))
    status = selfupdate.run_worker(selfupdate.Plan(repo=str(tmp_path), sessions=[s], wait_min=0), sleep=lambda _: None)
    assert not status["ok"] and "integrando T-001" in status["notes"][0]
    assert log == []


def test_the_worker_reopens_sessions_with_the_installed_orq_not_the_repositorys(monkeypatch, tmp_path):
    """2026-12-01: run inside `uv run --project <repo>`, the worker found the repository's editable orq first."""
    import os

    venv = tmp_path / "repo" / ".venv"
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv("PATH", os.pathsep.join([str(venv / "Scripts"), str(tmp_path / "bin"), str(tmp_path / "otro" / ".venv" / "bin")]))
    env = selfupdate.clean_env()
    assert "VIRTUAL_ENV" not in env and env["PATH"].split(os.pathsep) == [str(tmp_path / "bin")]


IDENTITY = ("ORQ_MODE", "ORQ_ROLE", "ORQ_TICKET", "ORQ_AGENT", "ORQ_MODEL", "ORQ_PROJECT")


def test_sessions_are_reopened_as_the_person_also_when_the_maestro_asked_for_the_update(monkeypatch, tmp_path):
    """T-034 N1: `orq self-update` run by the Maestro (the session of `orq remote`) hands its identity to the worker;
    `orq rc` refuses the Maestro, so the sessions it closed would stay closed."""
    import subprocess
    from types import SimpleNamespace

    seen: list = []

    def fake_run(args, **kw):
        seen.append((args, kw.get("env")))
        return SimpleNamespace(returncode=0, stdout="abierta", stderr="")

    monkeypatch.setattr(selfupdate, "installed_orq", lambda: "orq")
    monkeypatch.setattr(subprocess, "run", fake_run)
    for key in IDENTITY:
        monkeypatch.setenv(key, "maestro" if key == "ORQ_MODE" else "x")
    assert selfupdate.reopen(_session(tmp_path))
    [(args, env)] = seen
    assert args[1] == "rc" and env is not None
    assert not [key for key in IDENTITY if key in env], env


def test_the_app_is_left_for_the_person_when_the_maestro_asked_for_the_update(tmp_path, monkeypatch):
    """T-034 N1: publishing the app stays the person's (`orq rc app`); the record says it is pending."""
    log: list = []
    _fake_worker(monkeypatch, log)
    monkeypatch.setenv("ORQ_MODE", "maestro")
    s = _session(tmp_path)
    repo = tmp_path / "repo"
    build = paths.ensure(repo / "android" / "build")
    (build / "orq.apk").write_bytes(b"apk")
    (build / "orq.apk.json").write_text(json.dumps({"code": 18, "name": "0.5.6"}), encoding="utf-8")
    status = selfupdate.run_worker(selfupdate.Plan(repo=str(repo), sessions=[s]), sleep=lambda _: None)
    assert [entry[0] for entry in log] == ["stop", "reinstall", "reopen"]          # no "app"
    pending = [n for n in status["notes"] if "0.5.6" in n]
    assert pending and "pendiente" in pending[0] and "orq rc app" in pending[0], status["notes"]


# -- the Maestro that launched it is woken (T-062) ----------------------------------------

def _as_maestro_of(monkeypatch, repo) -> None:
    monkeypatch.setenv("ORQ_MODE", "maestro")
    monkeypatch.setenv("ORQ_PROJECT", str(repo))


def test_the_maestro_that_asked_finds_the_result_in_its_inbox_after_its_session_was_closed(repo, tmp_path, monkeypatch):
    state = load_profile(repo).state_dir
    log: list = []
    _fake_worker(monkeypatch, log)
    monkeypatch.setattr(eventos, "post", lambda where, text, sender: log.append(("post", where, sender, text)))
    _as_maestro_of(monkeypatch, repo)
    status = selfupdate.run_worker(selfupdate.Plan(repo=str(tmp_path), sessions=[_session(tmp_path)]), sleep=lambda _: None)
    assert [entry[0] for entry in log] == ["stop", "reinstall", "reopen", "post"]
    _, where, sender, text = log[-1]
    assert where == state and sender == "orq" and status["ok"]
    assert "terminó bien" in text and "9.9.9" in text and "abc1234" in text and "Actualizado a orq 9.9.9." in text


def test_the_maestro_is_told_too_when_the_update_did_not_happen(repo, tmp_path, monkeypatch):
    log: list = []
    _fake_worker(monkeypatch, log)
    _as_maestro_of(monkeypatch, repo)
    s = _session(tmp_path)
    Mailbox(Path(s.state_dir) / "mailbox").create(M.Ticket(id="T-001", title="x", brief="b", state=M.MERGING))
    selfupdate.run_worker(selfupdate.Plan(repo=str(tmp_path), sessions=[s], wait_min=0), sleep=lambda _: None)
    [letter] = eventos.take(load_profile(repo).state_dir)
    assert "no se completó" in letter["text"] and "integrando T-001" in letter["text"]


@pytest.mark.parametrize("mode", [None, "author", "gate"])
def test_nobody_is_woken_when_the_maestro_did_not_ask(repo, tmp_path, monkeypatch, mode):
    _fake_worker(monkeypatch, [])
    if mode:
        monkeypatch.setenv("ORQ_MODE", mode)
        monkeypatch.setenv("ORQ_PROJECT", str(repo))
    assert selfupdate.run_worker(selfupdate.Plan(repo=str(tmp_path), sessions=[_session(tmp_path)]),
                                 sleep=lambda _: None)["ok"]
    assert eventos.take(load_profile(repo).state_dir) == []


async def test_the_reopened_maestro_wakes_with_the_result_and_the_news_without_a_word_from_the_person(
        repo, tmp_path, monkeypatch, heard):
    hub, _ = new_hub(repo)
    first = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(first, "actualiza orq y sigue")
    first.detach()
    await first.close()
    novedades.mark_seen(hub.state_dir, novedades.BEFORE_NEWS)       # what the update brings is not heard yet

    _fake_worker(monkeypatch, [])
    _as_maestro_of(monkeypatch, repo)
    selfupdate.run_worker(selfupdate.Plan(repo=str(tmp_path), sessions=[_session(tmp_path)]), sleep=lambda _: None)
    monkeypatch.delenv("ORQ_MODE")
    monkeypatch.delenv("ORQ_PROJECT")

    hub, _ = new_hub(repo)                                          # the session, open again
    again = MaestroSession(hub, MaestroSpec.parse(OPUS))
    Scheduler(hub)._tell_maestro()
    await deliver_notices(hub)
    await again.run.wait_turn()
    again.detach()
    await again.close()
    woken = messages(heard)[-1]["text"]
    assert "[mensaje de orq] La actualización de orq que lanzaste" in woken and "9.9.9" in woken
    assert "[novedades de orq]" in woken and f"## {__version__}" in woken
    assert eventos.take(hub.state_dir) == []


def test_the_command_tells_a_maestro_that_it_will_be_woken(repo, tmp_path, monkeypatch, capsys):
    (tmp_path / "codigo").mkdir()
    (tmp_path / "codigo" / "pyproject.toml").write_text("[project]\nname = 'orq'\n", encoding="utf-8")
    monkeypatch.setattr(selfupdate, "open_sessions", lambda: [])
    monkeypatch.setattr(selfupdate, "start_worker", lambda plan: None)
    argv = ["self-update", "--desde-repo", str(tmp_path / "codigo"), "-C", str(repo)]
    assert cli.main(argv) == 0
    assert "te llega un mensaje" not in capsys.readouterr().out
    _as_maestro_of(monkeypatch, repo)
    assert cli.main(argv) == 0
    assert "te llega un mensaje con el resultado" in capsys.readouterr().out


@pytest.mark.parametrize("step", ["reinstall", "reopen", "installed_version", "publish_app"])
def test_whatever_raises_or_runs_out_of_time_the_maestro_is_told(repo, tmp_path, monkeypatch, step):
    import subprocess

    log: list = []
    _fake_worker(monkeypatch, log)
    _as_maestro_of(monkeypatch, repo)
    monkeypatch.setattr(selfupdate, "asked_by_someone_else", lambda: False)
    build = paths.ensure(tmp_path / "android" / "build")
    (build / "orq.apk").write_bytes(b"apk")
    (build / "orq.apk.json").write_text(json.dumps({"code": 17, "name": "0.5.5"}), encoding="utf-8")

    def out_of_time(*args, **kw):
        raise subprocess.TimeoutExpired("orq", 120)

    monkeypatch.setattr(selfupdate, step, out_of_time)
    sessions = [_session(tmp_path), _session(tmp_path, "otra")]
    status = selfupdate.run_worker(selfupdate.Plan(repo=str(tmp_path), sessions=sessions), sleep=lambda _: None)
    assert not status["ok"] and not selfupdate.last_status()["ok"]
    [letter] = eventos.take(load_profile(repo).state_dir)
    assert "no se completó" in letter["text"] and "TimeoutExpired" in letter["text"]
    # what was closed is opened again, each session once
    if step != "reopen":
        assert [entry[1] for entry in log if entry[0] == "reopen"] == ["juego", "otra"]
