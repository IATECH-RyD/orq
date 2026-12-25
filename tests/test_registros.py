"""The raw logs of agents and gates stay small: partial messages are not kept, closed tickets' logs are
compressed, the Maestro's rotates, and whoever reads them takes both forms (core/salud.py)."""

from __future__ import annotations

import gzip
import json
import os
import sys
import time
from pathlib import Path

import pytest
from conftest import FAKE_CLI, fake_argv, fixture_cwd, fixture_lines

from orq import cli
from orq.adapters import RunSpec, get_adapter
from orq.config import load_profile
from orq.core import catalog, historial, models as M, salud
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.runner import AgentRun
from orq.core.usage import UsageDB

DAY = 24 * 3600


def _write(path: Path, text: str, days_old: float = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    then = time.time() - days_old * DAY
    os.utime(path, (then, then))
    return path


def _gz(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(text.encode("utf-8")))
    return path


def _events(*events: dict) -> str:
    return "".join(json.dumps(e) + "\n" for e in events)


def _ticket(ticket_id: str, state: str, days_old: float) -> Ticket:
    ticket = Ticket(id=ticket_id, kind="implement", title="x", author=AgentReq(model="opus"), state=state)
    ticket.history = [M.HistoryItem(state=state, ts=time.time() - days_old * DAY)]
    return ticket


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


# -- partial messages ---------------------------------------------------------------------------

async def test_partial_messages_are_shown_live_and_not_kept(tmp_path):
    name = "claude_tools_partials.ndjson"
    lines = fixture_lines(name)
    spec = RunSpec(agent_id="a", engine="claude", model="opus", cwd=fixture_cwd(name))
    seen = []
    run = AgentRun(spec, seen.append, raw_log=tmp_path / "raw.ndjson")
    run._raw_fh = run.raw_log.open("a", encoding="utf-8")
    for line in lines:
        run._on_stdout(line)
    run._raw_fh.close()
    kept = (tmp_path / "raw.ndjson").read_text(encoding="utf-8").splitlines()
    partial = [line for line in lines if json.loads(line)["type"] == "stream_event"]
    assert partial and kept == [line for line in lines if line not in partial]
    assert any(json.loads(line)["type"] == "assistant" for line in kept)
    # what is shown live is what the parser says of every line, partial ones included
    parser = get_adapter("claude").parser(spec)
    shown = [ev.kind for line in lines for ev in parser.feed(line)]
    assert "text_delta" in shown
    assert [ev.kind for ev in seen] == shown


def test_a_line_that_only_mentions_a_partial_message_is_kept():
    adapter = get_adapter("claude")
    said = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": '"stream_event"'}]}})
    quoted = json.dumps({"type": "user", "stream_event": 1})
    assert not adapter.partial_line(said) and not adapter.partial_line(quoted)
    assert not adapter.partial_line('algo "stream_event" que no es JSON')
    assert get_adapter("ollama").partial_line('{"type": "stream_event", "event": {}}')
    assert not hasattr(get_adapter("agy"), "partial_line")      # agy's deltas are the only copy of its text


# -- compression --------------------------------------------------------------------------------

def test_only_logs_whose_time_has_come_are_compressed(tmp_path):
    runs, gates, assets = (tmp_path / "logs" / name for name in ("runs", "gates", "assets"))
    _write(runs / "T-001-autor-101010-1.ndjson", "uno\n", days_old=30)
    _write(gates / "T-001-gate-pytest-101010-2.log", "compuerta\n", days_old=30)
    _write(assets / "T-002-comfy-prop-101010-3.log", "recurso\n", days_old=30)
    _write(runs / "x-ask-101010-4.ndjson", "suelto\n", days_old=30)
    _write(runs / "maestro-20260101-101010.ndjson", "apartado\n")           # nobody writes it: at once
    stays = [
        _write(runs / "T-001-autor-202020-5.ndjson", "en marcha\n", days_old=30),
        _write(runs / "T-001-autor-303030-6.ndjson", "escrito hace poco\n", days_old=1),
        _write(runs / "T-003-autor-101010-7.ndjson", "cerrado hace poco\n", days_old=30),
        _write(runs / "T-004-autor-101010-8.ndjson", "abierto\n", days_old=30),
        _write(runs / "T-099-autor-101010-9.ndjson", "sin ticket en el buzón\n", days_old=30),
        _write(runs / "maestro.ndjson", "la conversación\n", days_old=30),
        _write(runs / "x-ask-202020-10.ndjson", "suelto reciente\n", days_old=1),
    ]
    tickets = [_ticket("T-001", M.DONE, 10), _ticket("T-002", M.FAILED, 10), _ticket("T-003", M.CANCELLED, 2),
               _ticket("T-004", M.AWAITING_HUMAN, 30)]
    assert salud.compress_closed(tmp_path, tickets, {"T-001-autor-202020-5"}) is False
    assert all(path.is_file() for path in stays)
    assert _names(gates) == ["T-001-gate-pytest-101010-2.log.gz"]
    assert _names(assets) == ["T-002-comfy-prop-101010-3.log.gz"]
    packed = [p for p in _names(runs) if p.endswith(".gz")]
    assert packed == ["T-001-autor-101010-1.ndjson.gz", "maestro-20260101-101010.ndjson.gz",
                      "x-ask-101010-4.ndjson.gz"]
    assert len(_names(runs)) == len(stays) + len(packed)                    # no original left, nothing lost
    assert gzip.decompress((runs / packed[0]).read_bytes()) == b"uno\n"
    assert time.time() - (runs / packed[0]).stat().st_mtime > 29 * DAY      # it keeps the time of the run


def test_an_id_that_comes_back_is_added_to_what_was_compressed(tmp_path):
    log = _gz(tmp_path / "T-001-autor-101010-1.ndjson.gz", "antes\n").with_name("T-001-autor-101010-1.ndjson")
    _write(log, "después\n")
    assert salud.compress_log(log)
    assert list(salud.log_lines(log.with_name(log.name + ".gz"))) == ["antes\n", "después\n"]
    assert _names(tmp_path) == [log.name + ".gz"]


def test_a_log_that_cannot_be_compressed_stays_as_it_was(tmp_path, monkeypatch):
    log = _write(tmp_path / "T-001-autor-101010-1.ndjson", "entero\n")

    def full(*_args):
        raise OSError("no queda sitio")

    monkeypatch.setattr(salud.os, "replace", full)
    assert not salud.compress_log(log)
    assert _names(tmp_path) == [log.name] and log.read_text(encoding="utf-8") == "entero\n"


@pytest.mark.skipif(sys.platform != "win32", reason="solo Windows impide renombrar un archivo abierto")
def test_a_log_a_process_has_open_is_left_alone(tmp_path):
    log = _write(tmp_path / "T-001-autor-101010-1.ndjson", "a medias\n")
    with log.open("a", encoding="utf-8"):
        assert not salud.compress_log(log)
        assert salud.rotate_log(log, max_bytes=1) is None
    assert _names(tmp_path) == [log.name]


def test_a_pass_that_was_cut_is_done_again_and_one_stops_at_its_budget(tmp_path):
    runs = tmp_path / "logs" / "runs"
    _write(runs / "T-001-autor-101010-1.ndjson.part", "cortado\n", days_old=30)
    _write(runs / "T-001-autor-202020-2.ndjson", "otro\n", days_old=30)
    tickets = [_ticket("T-001", M.DONE, 30)]
    assert salud.compress_closed(tmp_path, tickets, set(), budget=1) is True
    assert _names(runs) == ["T-001-autor-101010-1.ndjson.gz", "T-001-autor-202020-2.ndjson"]
    assert salud.compress_closed(tmp_path, tickets, set(), budget=1) is False
    assert _names(runs) == ["T-001-autor-101010-1.ndjson.gz", "T-001-autor-202020-2.ndjson.gz"]


def test_the_health_pass_of_a_session_compresses_once_an_hour(repo):
    hub = Hub(load_profile(repo))
    hub.mailbox.create(_ticket("T-001", M.DONE, 30))
    log = _write(hub.state_dir / "logs" / "runs" / "T-001-autor-101010-1.ndjson", "uno\n", days_old=30)
    salud.session_checks(hub)
    hub._logs_thread.join(30)
    assert not log.exists() and log.with_name(log.name + ".gz").is_file()
    assert salud.keep_logs(hub) is None                     # looked at just now
    hub._logs_looked -= salud.COMPRESS_EVERY_S + 1
    thread = salud.keep_logs(hub)
    assert thread is not None
    thread.join(30)


# -- the Maestro's ------------------------------------------------------------------------------

def test_the_maestro_log_is_set_aside_past_its_size(tmp_path):
    log = _write(tmp_path / "maestro.ndjson", "x" * 100)
    assert salud.rotate_log(log, max_bytes=100) is None and log.is_file()
    first = salud.rotate_log(log, max_bytes=99)
    assert first is not None and not log.exists() and salud._ROTATED.match(first.stem)
    salud.compress_log(first)
    second = salud.rotate_log(_write(log, "y" * 100), max_bytes=99)
    assert second is not None and second != first           # never over an earlier piece


async def test_a_new_maestro_process_starts_a_new_log_when_the_old_one_is_big(repo, monkeypatch):
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "ok"})
    runs = hub.state_dir / "logs" / "runs"
    _write(runs / "maestro.ndjson", "x" * (salud.ROTATE_BYTES + 1))
    run = await hub.spawn(RunSpec(agent_id="maestro", engine="claude", model="opus", cwd=repo, role="maestro"), "hola")
    await run.wait()
    assert (runs / "maestro.ndjson").stat().st_size < 100_000
    [aside] = [p for p in runs.iterdir() if p.name.startswith("maestro-")]
    assert aside.stat().st_size == salud.ROTATE_BYTES + 1


# -- readers ------------------------------------------------------------------------------------

DENIED = _events(
    {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "npm pack x"}}]}},
    {"type": "system", "subtype": "permission_denied", "tool_name": "Bash", "tool_use_id": "t1"})


@pytest.mark.parametrize("packed", [False, True])
def test_the_history_reads_both_forms(tmp_path, packed):
    runs = tmp_path / "state" / "juego-0123abcd" / "logs" / "runs"
    for name in ("T-002-autor-120823-2.ndjson", "maestro.ndjson", "maestro-20260101-101010.ndjson"):
        _gz(runs / f"{name}.gz", DENIED) if packed else _write(runs / name, DENIED)
    [report] = historial.scan(tmp_path / "state")
    assert report.runs == 2                                 # the Maestro's pieces are one run
    assert sorted((d.ticket, d.role, d.detail) for d in report.denials) == [
        ("-", "maestro", "npm pack x"), ("-", "maestro", "npm pack x"), ("T-002", "autor", "npm pack x")]


def test_the_history_reads_what_was_compressed_and_what_came_after(tmp_path):
    runs = tmp_path / "state" / "juego-0123abcd" / "logs" / "runs"
    first, second = DENIED.splitlines(keepends=True)
    _gz(runs / "T-002-autor-120823-2.ndjson.gz", first)
    _write(runs / "T-002-autor-120823-2.ndjson", second)    # the denial names the call of the compressed part
    [report] = historial.scan(tmp_path / "state")
    assert report.runs == 1 and [d.detail for d in report.denials] == ["npm pack x"]


def test_a_broken_compressed_log_does_not_stop_the_history(tmp_path):
    runs = tmp_path / "state" / "juego-0123abcd" / "logs" / "runs"
    _write(runs / "T-001-autor-101010-1.ndjson.gz", "esto no es gzip\n")
    _gz(runs / "T-001-autor-202020-2.ndjson.gz", DENIED).write_bytes(gzip.compress(DENIED.encode())[:-12])
    [report] = historial.scan(tmp_path / "state")
    assert report.runs == 2


@pytest.mark.parametrize("agent, file", [
    ("T-001-autor-101010-1", "T-001-autor-101010-1.ndjson"),
    ("T-001-autor-101010-1", "T-001-autor-101010-1.ndjson.gz"),
    ("maestro", "maestro-20260101-101010.ndjson"),
    ("maestro", "maestro-20260101-101010.ndjson.gz"),
])
def test_the_catalog_reads_the_model_in_both_forms(orq_home, agent, file):
    UsageDB().record(project="p", ticket=None, agent_id=agent, role="r", engine="claude", lab="anthropic",
                     model="sonnet", ok=1)
    path = orq_home / "state" / "p-0123abcd" / "logs" / "runs" / file
    init = _events({"type": "system", "subtype": "init", "model": "claude-sonnet-5-6"})
    _gz(path, init) if file.endswith(".gz") else _write(path, init)
    assert catalog.served_claude_models() == {"sonnet": "5.6"}


# -- orq status ---------------------------------------------------------------------------------

def test_status_says_what_the_logs_take(repo, capsys):
    logs = load_profile(repo).state_dir / "logs"
    _write(logs / "runs" / "T-001-autor-101010-1.ndjson", "x" * (2 * 1024 * 1024))
    assert cli.main(["status", "-C", str(repo)]) == 0
    [line] = [x for x in capsys.readouterr().out.splitlines() if x.startswith("Registros:")]
    assert "2.0 MB" in line


# -- the paths a ticket's history names -----------------------------------------


def test_a_note_names_a_compressed_log_as_it_is_now(tmp_path, repo, capsys):
    from orq.core import reintento
    from orq.core.scheduler import Scheduler, logs_as_they_are

    hub = Hub(load_profile(repo))
    state = hub.state_dir
    gates = state / "logs" / "gates"
    first = _write(gates / "T-001-gate-pytest-101010-1.log", "primero\n", days_old=30)
    last = _write(gates / "T-001-gate-pytest-101010-2.log", "segundo\n", days_old=30)
    # the notes as orq writes them
    scheduler = Scheduler(hub)
    scheduler._gate_failed["T-001"] = [("pytest", last, str(first))]
    notes = [scheduler._gates_again_failed("T-001", "la compuerta «pytest» falló (código 1)"),
             reintento.history_line("pytest", {"code": 1, "again_code": 1, "log": str(first), "failed": []}, "en T-001")]
    assert [logs_as_they_are(n, state) for n in notes] == notes                  # still there: said as they were
    ticket = _ticket("T-001", M.DONE, 10)
    ticket.history = [M.HistoryItem(state=M.DONE, ts=time.time() - 10 * DAY, note=n) for n in notes]
    hub.mailbox.create(ticket)
    assert salud.compress_closed(state, [hub.mailbox.get("T-001")], set()) is False
    assert not first.exists() and not last.exists()

    assert cli.main(["ticket", "show", "T-001", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert f"Registro: {last}.gz. " in out and f"Registro del primer intento: {first}.gz. Para que" in out
    assert f"Registro del primer intento: {first}.gz.\n" in out
    assert cli.main(["wait", "T-001", "-C", str(repo)]) == 0
    assert f"Registro del primer intento: {first}.gz." in capsys.readouterr().out
    assert [h.note for h in hub.mailbox.get("T-001").history] == notes            # what is saved does not change


def test_only_the_projects_own_logs_are_renamed(tmp_path):
    state = tmp_path / "mi estado"                                                # a path with spaces
    own = _gz(state / "logs" / "gates" / "T-001-gate-t-1.log.gz", "x").with_suffix("")
    other = _gz(tmp_path / "otra" / "x.log.gz", "x").with_suffix("")
    from orq.core.scheduler import logs_as_they_are

    assert logs_as_they_are(f"falló. Registro: {own}. Sigue", state) == f"falló. Registro: {own}.gz. Sigue"
    assert logs_as_they_are(f"Registro: {own}.gz.", state) == f"Registro: {own}.gz."
    assert logs_as_they_are(f"Registro: {other}.", state) == f"Registro: {other}."
    gone = own.with_name("T-002-gate-t-1.log")                                    # neither: nothing to say instead
    assert logs_as_they_are(f"Registro: {gone}.", state) == f"Registro: {gone}."
