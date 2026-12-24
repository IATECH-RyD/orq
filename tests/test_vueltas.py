"""An agent that goes round in circles (core/fleet.py, ``Scheduler._loop_watch``), and every failed gate at once
(``Scheduler._gates``)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq import cli
from orq.config import PROFILE_TEMPLATE, Limits, load_profile
from orq.core import events as E, fleet as F, models as M
from orq.core.evaluacion import rework_count
from orq.core.events import Ev
from orq.core.fleet import Fleet
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler
from orq.rc.bridge import agent_view
from orq.tui.render import fleet_row

PY = Path(sys.executable).as_posix()


# -- what counts as the same call ------------------------------------------------------------------------------------

def _fleet() -> tuple[Fleet, F.AgentView]:
    fleet = Fleet()
    return fleet, fleet.register("a", role="autor", engine="claude", model="opus", ticket_id="T-001")


def _call(fleet: Fleet, name: str = "Bash", summary: str = "", **args) -> None:
    shell = name in ("Bash", "PowerShell")
    data = {"id": str(time.perf_counter_ns()), "name": name, "shell": shell, "input": args}
    if name == "Read":
        data |= {"op": "read", "file": args.get("file_path")}
    fleet.apply(Ev(E.TOOL_START, summary or f"{name}: {next(iter(args.values()), '')}"[:70], data, agent_id="a"))


def _streak(calls: list[dict]) -> int:
    fleet, view = _fleet()
    for call in calls:
        _call(fleet, **call)
    return view.same_calls


def test_only_identical_calls_in_a_row_count():
    test = {"command": "npm test"}
    assert _streak([test] * 5) == 5
    assert _streak([test] * 4 + [{"command": "git status"}] + [test]) == 1
    # the description is the model's words, not the call
    assert _streak([{"command": "npm test", "description": f"intento {n}"} for n in range(5)]) == 5
    # two commands that look the same in the one line that is shown are not the same
    long = "x" * 100
    assert _streak([{"command": f"{long} {n}"} for n in range(5)]) == 1
    # what an adapter cut to log it cannot be told to be the same, nor a tool that says no input
    assert _streak([{"command": "y" * 400 + "…"}] * 5) == 0
    assert _streak([{"name": "servidor:leer", "summary": "servidor:leer"}] * 5) == 0


@pytest.mark.parametrize("command", [
    "orq lock reserve unity --wait", "uv run orq lock run --name unity -- npm test", "sleep 30; cat salida.txt",
    "Start-Sleep 5", "tasklist | findstr node", "Get-Process node", "gh run watch 12", "orq ticket show T-002",
    "orq status", "ps aux", "kill -0 1234", "cd app && sleep 5", "docker logs web",
])
def test_a_wait_does_not_count(command):
    assert _streak([{"command": command}] * 12) == 0


@pytest.mark.parametrize("command", ["npm test", "npm test | tail -5", "cat salida.log", "timeout 60 npm test",
                                     "git log -- sleep.py", "curl localhost:8000", "python wait_all.py"])
def test_what_is_not_a_wait_counts(command):
    assert _streak([{"command": command}] * 12) == 12


def test_looking_at_what_it_left_running_is_a_wait_and_only_then():
    start = {"command": "npm run build > build.log", "run_in_background": True}
    for look in ({"command": "tail -5 build.log"}, {"command": "curl -s localhost:3000"},
                 {"name": "Read", "file_path": "build.log"}, {"name": "BashOutput", "bash_id": "1"}):
        assert _streak([start] + [look] * 12) == 0, look
    assert _streak([start] + [{"command": "npm test"}] * 12) == 12
    assert _streak([start] + [{"name": "Read", "file_path": "src/a.py"}] * 12) == 12


# -- where it is seen ----------------------------------------------------------------------------------------------------

def test_it_is_marked_in_the_terminal_the_status_and_the_phone_and_a_new_message_clears_it():
    fleet, view = _fleet()
    for _ in range(4):
        _call(fleet, command="npm test")
    now = time.time()
    assert view.shown_state(now) != F.LOOPING and agent_view(view, now, 600)["loop"] is None
    _call(fleet, command="npm test")
    assert view.shown_state(now) == F.LOOPING               # what both writers of fleet.json give ``orq status``
    row = " ".join(cell.plain for cell in fleet_row(view, now, 600))
    assert "DA VUELTAS" in row and "repite la misma llamada, 5 seguidas" in row
    photo = agent_view(view, now, 600)
    assert photo["state"] == "DA VUELTAS" and photo["loop"] == {"times": 5, "call": "Bash: npm test"}
    fleet.apply(Ev(E.USER, "otra cosa", {}, agent_id="a"))
    assert not view.looping() and agent_view(view, now, 600)["loop"] is None


def test_orq_status_prints_the_mark(repo, capsys):
    from orq.rc.session import Session

    hub = Hub(load_profile(repo))
    hub.fleet.register("a", role="autor", engine="claude", model="opus", ticket_id="T-001")
    for _ in range(5):
        _call(hub.fleet, command="npm test")
    session = type("S", (), {"hub": hub, "profile": hub.profile})()
    Session._write_fleet_file(session, time.time())
    assert cli.main(["status", "-C", str(repo)]) == 0
    assert "DA VUELTAS" in capsys.readouterr().out


def test_the_threshold_is_the_profiles_and_zero_turns_it_off():
    fleet, view = _fleet()
    for _ in range(6):
        _call(fleet, command="npm test")
    fleet.set_loop_warn(0)
    assert not view.looping()
    fleet.set_loop_warn(6)
    assert view.looping() and fleet.register("b", role="x", engine="claude", model="opus").loop_warn == 6


# -- what orq does ---------------------------------------------------------------------------------------------------------

class Notices:
    def __init__(self) -> None:
        self.told: list[tuple[str, bool]] = []

    def add(self, text: str, *, urgent: bool = True, **_) -> None:
        self.told.append((text, urgent))

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


def _looping(repo: Path, monkeypatch, tmp_path: Path, times: int = 12, limits: str = "", **env) -> tuple[Hub, Scheduler, Path]:
    log = tmp_path / "visto.jsonl"
    for key, value in {"FAKE_LOG": log, "FAKE_LOOP_TIMES": times, "FAKE_SESSION": "sesion-1", **env}.items():
        monkeypatch.setenv(key, str(value))
    if limits:
        (repo / "orq.toml").write_text(f"[limits]\n{limits}\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "perfil")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "loop"})
    hub.avisos = Notices()
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"), max_rounds=0))
    return hub, Scheduler(hub), log


def _seen(log: Path) -> list[str]:
    return [json.loads(line)["text"] for line in log.read_text(encoding="utf-8").splitlines()]


async def test_at_twelve_orq_cuts_the_turn_and_resumes_the_session_saying_which_call(repo, tmp_path, monkeypatch):
    hub, scheduler, log = _looping(repo, monkeypatch, tmp_path)
    began = time.time()
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert time.time() - began < 45                         # the fake would have stayed a minute
    first, second = final.runs
    assert first.ok is False and first.note.startswith("da vueltas: 12 veces") and "npm test" in first.note
    assert second.ok and first.session_id == second.session_id == "sesion-1"
    message = _seen(log)[1]
    assert "12 veces seguidas" in message and "> Bash: npm test" in message and "Cambia de enfoque" in message
    # one notice in all, on one marked line, and it opens no turn by itself: orq is acting
    assert len(hub.avisos.told) == 1
    text, urgent = hub.avisos.told[0]
    assert "  > Bash: npm test" in text.splitlines() and "5 veces seguidas" in text and not urgent


async def test_the_second_time_in_the_ticket_it_escalates(repo, tmp_path, monkeypatch, capsys):
    hub, scheduler, log = _looping(repo, monkeypatch, tmp_path, FAKE_LOOP_ALWAYS=1)
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and len(final.runs) == 2
    note = final.history[-1].note
    assert note.startswith("autor da vueltas: orq ya había cortado") and "npm test" not in note
    assert len(hub.avisos.told) == 1
    assert cli.main(["ticket", "show", "T-001", "-C", str(repo)]) == 0
    assert "cortada: da vueltas: 12 veces seguidas la misma llamada: Bash: npm test" in capsys.readouterr().out
    # also after going back to the queue: it is the same ticket
    hub.mailbox.transition("T-001", M.QUEUED, "otra vez")
    again = await scheduler.run_ticket("T-001")
    assert again.state == M.ESCALATED and len(again.runs) == 3


async def test_a_reader_is_cut_and_resumed_too_and_one_that_cannot_be_resumed_escalates(repo, tmp_path, monkeypatch):
    """The same for whoever only reads: its session goes on, in the format asked for."""
    hub, scheduler, log = _looping(repo, monkeypatch, tmp_path)
    hub.argv_factory = fake_argv({"explorador": "loop"})
    for tid in ("T-002", "T-003"):
        hub.mailbox.create(Ticket(id=tid, kind="research", title="mirar", author=AgentReq(model="opus", role="explorador")))
    done = await scheduler.run_ticket("T-002")
    assert done.state == M.DONE and len(done.runs) == 2, done.history[-1].note
    assert "en el formato que se te pidió" in _seen(log)[1]
    monkeypatch.setattr("orq.core.scheduler.RESUMABLE_REVIEW_ENGINES", frozenset())
    stopped = await scheduler.run_ticket("T-003")
    assert stopped.state == M.ESCALATED and len(stopped.runs) == 1
    assert "no hay sesión que retomar" in stopped.history[-1].note


async def test_a_wait_repeated_twelve_times_is_neither_told_nor_cut(repo, tmp_path, monkeypatch):
    hub, scheduler, log = _looping(repo, monkeypatch, tmp_path, FAKE_LOOP_CMD="orq lock reserve unity",
                                   FAKE_LOOP_ENDS=1)
    final = await scheduler.run_ticket("T-001")
    assert len(final.runs) == 1 and final.runs[0].ok and not hub.avisos.told


async def test_with_the_cut_off_the_maestro_is_told_at_once_and_the_turn_goes_on(repo, tmp_path, monkeypatch):
    hub, scheduler, log = _looping(repo, monkeypatch, tmp_path, times=20, limits="loop_cut_at = 0", FAKE_LOOP_ENDS=1)
    final = await scheduler.run_ticket("T-001")
    assert len(final.runs) == 1 and final.runs[0].ok
    assert len(hub.avisos.told) == 1 and hub.avisos.told[0][1]


# -- every failed gate at once -------------------------------------------------------------------------------------------

def _gates(repo: Path, tmp_path: Path, gates: dict[str, tuple[str, str]], limits: str = "") -> tuple[Hub, Scheduler]:
    """``gates``: name -> (the script's body, more keys). Each one writes down that it ran."""
    text = f"[limits]\n{limits}\n" if limits else ""
    for name, (body, keys) in gates.items():
        script = tmp_path / f"{name}.py"
        script.write_text(f"import sys\nopen(r'{tmp_path / 'corridas.txt'}', 'a').write('{name} ')\n{body}\n", encoding="utf-8")
        text += f"[gates.{name}]\ncmd = '\"{PY}\" \"{script.as_posix()}\"'\ndefault = true\n{keys}\n"
    (repo / "orq.toml").write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author"})
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"), max_rounds=1))
    return hub, Scheduler(hub)


def _ran(tmp_path: Path) -> list[str]:
    return (tmp_path / "corridas.txt").read_text(encoding="utf-8").split()


QUICK = "timeout_min = 2"
FAILS_A = ("print('FAILED tests/test_a.py::test_uno - AssertionError')\nsys.exit(1)", QUICK)
FAILS_B = ("print('(fail) relé > cierra [1.2ms]')\nsys.exit(3)", QUICK)
PASSES = ("print('3 passed')", QUICK)


async def test_the_author_gets_every_failure_with_its_tests_in_one_correction(repo, tmp_path, monkeypatch):
    log = tmp_path / "visto.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    hub, scheduler = _gates(repo, tmp_path, {
        "a": FAILS_A, "b": FAILS_B, "c": PASSES,
        "con_cerrojo": ("sys.exit(9)", QUICK + '\nlocks = ["unity"]'),
        "con_needs": ("sys.exit(9)", QUICK + '\nneeds = ["unity"]'),
        "larga": ("sys.exit(9)", "timeout_min = 40"), "sin_decir": ("sys.exit(9)", "")})
    final = await scheduler.run_ticket("T-001")
    assert _ran(tmp_path) == ["a", "b", "c"] * 2            # once per round; the other four, never after a failure
    message = _seen(log)[1]
    assert "Fallaron 2 compuertas" in message
    assert "- tests/test_a.py::test_uno" in message and "- relé > cierra" in message
    assert "«con_cerrojo» (toma cerrojos)" in message and "«con_needs» (necesita unity)" in message
    assert "«larga» (puede tardar hasta 40 min)" in message
    rework = next(h.note for h in final.history if h.state == M.REWORK)
    assert rework == "la compuerta «a» falló (código 1); también falló «b»"
    assert final.state == M.ESCALATED and final.round == 1 and not final.delivered_commit
    assert [(e["gate"], e["ok"]) for e in final.evidence] == [("a", False), ("b", False), ("c", True)]
    assert final.evidence_skipped == []
    assert rework_count(final, []) == 2                     # two passes that failed, not four gates


async def test_a_pass_after_a_failure_does_not_save_it(repo, tmp_path):
    hub, scheduler = _gates(repo, tmp_path, {"a": FAILS_A, "c": PASSES})
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and "«a» falló" in final.history[-1].note


async def test_it_can_be_turned_off(repo, tmp_path):
    hub, scheduler = _gates(repo, tmp_path, {"a": FAILS_A, "b": FAILS_B}, limits="gate_after_fail_max_min = 0")
    await scheduler.run_ticket("T-001")
    assert _ran(tmp_path) == ["a", "a"]


async def test_nothing_else_runs_on_what_a_failed_gate_changed(repo, tmp_path):
    formatter = ("open('orq.toml', 'a').write('# formateado\\n')\nsys.exit(1)", QUICK)
    hub, scheduler = _gates(repo, tmp_path, {"formato": formatter, "b": FAILS_B})
    await scheduler.run_ticket("T-001")
    assert "b" not in _ran(tmp_path)


# -- the keys --------------------------------------------------------------------------------------------------------------

def test_the_keys_and_their_defaults():
    limits = Limits()
    assert (limits.loop_warn_at, limits.loop_cut_at, limits.gate_after_fail_max_min) == (5, 12, 10)
    for key in ("loop_warn_at", "loop_cut_at", "gate_after_fail_max_min"):
        assert f"# {key} = " in PROFILE_TEMPLATE
    assert Limits(loop_warn_at=0, loop_cut_at=0).loop_cut_at == 0
    assert Limits(loop_warn_at=0, loop_cut_at=3).loop_cut_at == 3


@pytest.mark.parametrize("key,value,said", [
    ("loop_warn_at", "-1", "llamadas idénticas"), ("loop_cut_at", "1", "llamadas idénticas"),
    ("loop_cut_at", "5", "mayor que loop_warn_at"), ("gate_after_fail_max_min", "-2", "gate_after_fail_max_min")])
def test_orq_perfil_refuses_what_makes_no_sense(repo, key, value, said):
    (repo / "orq.toml").write_text("[limits]\nmax_agents_per_lab = 2\n", encoding="utf-8")
    with pytest.raises(SystemExit) as refused:
        cli.main(["perfil", "cambiar", f"limits.{key}", value, "--por", "probar un valor inválido", "-C", str(repo)])
    assert "no sería válido" in str(refused.value) and said in str(refused.value)
