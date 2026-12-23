"""The one retry of a failed gate (``[gates.<name>] retry_cmd``, core/reintento.py)."""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq import cli
from orq.config import load_profile
from orq.core import context, evidencia, models as M, perfil, reintento, retro, reuso, rsi, salud
from orq.core.hub import Hub
from orq.core.mailbox import DecisionStore
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler

PY = Path(sys.executable).as_posix()


def _script(tmp_path: Path, name: str, fails: int, code: int = 5) -> tuple[str, Path]:
    """A command that fails its first ``fails`` runs, each with a line pytest would print, and then passes."""
    calls = tmp_path / f"{name}.txt"
    script = tmp_path / f"{name}.py"
    script.write_text(
        "import pathlib, sys\n"
        f"calls = pathlib.Path(r'{calls}')\n"
        "n = len(calls.read_text().splitlines()) if calls.exists() else 0\n"
        "with calls.open('a') as fh: fh.write('x\\n')\n"
        f"if n < {fails}:\n"
        f"    print(f'FAILED tests/test_red.py::test_{name} - intento {{n + 1}}')\n"
        "    print('1 failed, 8 passed')\n"
        f"    sys.exit({code})\n"
        "print('1 passed')\n", encoding="utf-8")
    return f'"{PY}" "{script.as_posix()}"', calls


def _runs(calls: Path) -> int:
    return len(calls.read_text(encoding="utf-8").splitlines()) if calls.exists() else 0


def _gate(name: str, cmd: str, retry: str = "", more: str = "") -> str:
    return f"[gates.{name}]\ncmd = '{cmd}'\n" + (f"retry_cmd = '{retry}'\n" if retry else "") + more


def _project(repo: Path, toml: str, max_rounds: int = 0) -> tuple[Hub, Scheduler]:
    (repo / "orq.toml").write_text(toml, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author"})
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"), max_rounds=max_rounds))
    return hub, Scheduler(hub)


def _authors(ticket: Ticket) -> int:
    return sum(1 for r in ticket.runs if r.role == "autor")


async def _integrate(repo: Path, hub: Hub, scheduler: Scheduler) -> Ticket:
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await scheduler._guard("T-001")
    return hub.mailbox.get("T-001")


# -- it passes on the retry: no author, no round, and it is written down -------------------------------------------

async def test_a_gate_that_passes_on_its_retry_goes_on_with_no_round_and_is_said_everywhere(repo, tmp_path):
    cmd, calls = _script(tmp_path, "flaky", fails=1)
    hub, scheduler = _project(repo, _gate("t", cmd, cmd, "default = true\n") + "[integrate]\nreuse_gates = true\n")
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert final.round == 0 and _authors(final) == 1 and _runs(calls) == 2
    assert not [h for h in final.history if h.state == M.REWORK]
    [line] = [h.note for h in final.history if "inestable" in h.note]
    assert "compuerta «t»" in line and "código 5" in line and "tests/test_red.py::test_flaky" in line
    [event] = final.unstable
    assert event["gate"] == "t" and event["tests"] == ["tests/test_red.py::test_flaky"] and event["code"] == 5
    [item] = final.evidence
    assert item["ok"] and item["retry"]["passed"] and item["retry"]["totals"] == {"failed": 1, "passed": 8}
    proof = evidencia.render(final.evidence, final.evidence_skipped)
    assert "Hubo un reintento" in proof and "Falló la primera vez: tests/test_red.py::test_flaky" in proof
    assert "1 failed, 8 passed" in proof
    [gate] = retro.card(final, hub.state_dir)["gates"]
    assert gate["ok"] and gate["unstable"][0]["tests"] == ["tests/test_red.py::test_flaky"]
    assert retro.card(final, hub.state_dir)["gate_failures"] == []          # not counted as a correction
    # the same tree both failed and passed: never written as a pass for another run
    assert not list((hub.state_dir / reuso.FOLDER).glob("*.json"))


async def test_a_clean_pass_of_a_gate_with_retry_cmd_is_still_written_for_reuse(repo, tmp_path):
    cmd, calls = _script(tmp_path, "sana", fails=0)
    hub, scheduler = _project(repo, _gate("t", cmd, cmd, "default = true\n") + "[integrate]\nreuse_gates = true\n")
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and _runs(calls) == 1 and not final.unstable
    assert len(list((hub.state_dir / reuso.FOLDER).glob("*.json"))) == 1


async def test_each_flaky_gate_of_a_pass_gets_its_own_retry(repo, tmp_path):
    one, first = _script(tmp_path, "uno", fails=1)
    two, second = _script(tmp_path, "dos", fails=1)
    hub, scheduler = _project(repo, _gate("a", one, one, "default = true\n") + _gate("b", two, two, "default = true\n"))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN and _runs(first) == _runs(second) == 2
    assert [e["gate"] for e in final.unstable] == ["a", "b"]


# -- it fails again, or must not be retried --------------------------------------------------------------------------

async def test_when_the_retry_fails_too_the_author_gets_both_outputs(repo, tmp_path, monkeypatch):
    cmd, calls = _script(tmp_path, "rota", fails=9, code=3)
    again, repeats = _script(tmp_path, "otra", fails=9, code=4)
    told = []
    real = context.rework_message
    monkeypatch.setattr(context, "rework_message", lambda reason, details: told.append((reason, details)) or
                        real(reason, details))
    hub, scheduler = _project(repo, _gate("t", cmd, again, "default = true\n"), max_rounds=1)
    await scheduler.run_ticket("T-001")
    reason, details = told[0]
    assert reason == "la compuerta «t» falló (código 4), también al reintentarla"
    assert "test_otra - intento 1" in details and "test_rota - intento 1" in details
    assert "Salida del primer intento (código 3)" in details
    final = hub.mailbox.get("T-001")
    assert final.round == 1 and not final.unstable
    assert any(h.state == M.REWORK and h.note == reason for h in final.history)
    assert retro.card(final, hub.state_dir)["gate_failures"] == ["t"]
    assert "también al reintentarla" in evidencia.render(final.evidence, [])


async def test_it_is_retried_once_per_pass_and_never_after_a_timeout_or_without_retry_cmd(repo, tmp_path):
    slow = tmp_path / "lenta.py"
    slow.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    cut, cut_calls = _script(tmp_path, "cortada", fails=9, code=124)
    bad, bad_calls = _script(tmp_path, "mala", fails=9)
    plain, plain_calls = _script(tmp_path, "sin", fails=9)
    fine, fine_calls = _script(tmp_path, "vale", fails=9, code=3)
    retry, repeats = _script(tmp_path, "repite", fails=9)
    hub, scheduler = _project(repo, "".join([
        _gate("lenta", f'"{PY}" "{slow.as_posix()}"', retry, "timeout_min = 0.02\n"),
        _gate("cortada", cut, retry), _gate("mala", bad, retry), _gate("sin", plain),
        _gate("vale", fine, retry, "ok_exit = [0, 3]\n")]))
    gates = hub.profile.gates

    async def run(name: str) -> int:
        gate = gates[name]
        code, _ = await scheduler._run_gate("T-001", name, gate.cmd, repo, gate.timeout_min * 60,
                                            retry=gate.retry_cmd, ok_exit=gate.ok_exit)
        return code

    assert await run("lenta") == 124 and await run("cortada") == 124 and _runs(repeats) == 0
    assert await run("sin") == 5 and _runs(plain_calls) == 1 and _runs(repeats) == 0
    assert await run("vale") == 3 and _runs(repeats) == 0                   # it passed: nothing to repeat
    assert await run("mala") == 5 and _runs(bad_calls) == 1 and _runs(repeats) == 1


# -- the integration's gates and «orq ticket compuertas» -------------------------------------------------------------

async def test_an_integration_gate_is_retried_and_its_step_says_it_but_a_closing_step_is_not(repo, tmp_path):
    cmd, calls = _script(tmp_path, "integra", fails=1)
    after, closing = _script(tmp_path, "cierre", fails=9)
    hub, scheduler = _project(repo, _gate("i", cmd, cmd) + _gate("c", after, after)
                              + "[integrate]\ngates = ['i']\nafter = ['c']\nreuse_gates = true\n")
    await scheduler.run_ticket("T-001")
    final = await _integrate(repo, hub, scheduler)
    assert _runs(calls) == 2 and _runs(closing) == 1            # the closing step ran once
    assert final.merged_commit
    step = next(s for s in final.merge_steps if s["key"] == "gate:i")
    assert step["state"] == "ok" and "inestable" in step["detail"] and "test_integra" in step["detail"]
    assert any("compuerta «i» inestable (integración)" in h.note for h in final.history)
    assert final.unstable[0]["where"] == "integración"
    assert not list((hub.state_dir / reuso.FOLDER).glob("*.json"))


async def test_an_integration_gate_that_fails_twice_stops_with_both_outputs(repo, tmp_path):
    cmd, calls = _script(tmp_path, "integra", fails=9)
    hub, scheduler = _project(repo, _gate("i", cmd, cmd) + "[integrate]\ngates = ['i']\n")
    await scheduler.run_ticket("T-001")
    before = git(repo, "rev-parse", "HEAD")
    final = await _integrate(repo, hub, scheduler)
    note = final.history[-1].note
    assert final.state == M.AWAITING_HUMAN and git(repo, "rev-parse", "HEAD") == before and _runs(calls) == 2
    assert "intento 2" in note and "intento 1" in note and "también al reintentarla" in note


async def test_repeating_only_the_gates_retries_them_too(repo, tmp_path):
    cmd, calls = _script(tmp_path, "mano", fails=3)
    hub, scheduler = _project(repo, _gate("t", cmd, cmd, "default = true\n"))
    failed = await scheduler.run_ticket("T-001")
    assert failed.state == M.ESCALATED and _runs(calls) == 2
    assert cli.main(["ticket", "compuertas", "T-001", "-C", str(repo)]) == 0
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert _runs(calls) == 4 and _authors(final) == 1 and len(final.unstable) == 1


async def test_repeated_gates_that_fail_twice_point_to_both_logs(repo, tmp_path):
    cmd, calls = _script(tmp_path, "mano", fails=9)
    hub, scheduler = _project(repo, _gate("t", cmd, cmd, "default = true\n"))
    await scheduler.run_ticket("T-001")
    assert cli.main(["ticket", "compuertas", "T-001", "-C", str(repo)]) == 0
    final = await scheduler.run_ticket("T-001")
    note = final.history[-1].note
    assert final.state == M.ESCALATED and _runs(calls) == 4 and _authors(final) == 1
    assert note.startswith("Repetir compuertas: «t» volvió a fallar (código 5), también al reintentarla")
    logs = [Path(note.split(mark, 1)[1].split(".log", 1)[0] + ".log") for mark in (" Registro: ", "primer intento: ")]
    assert "intento 4" in logs[0].read_text(encoding="utf-8") and "intento 3" in logs[1].read_text(encoding="utf-8")


# -- who may change it, orq rsi, health ------------------------------------------------------------------------------

def test_retry_cmd_is_the_persons_to_change_and_the_rest_of_a_gate_is_still_the_maestros(repo, monkeypatch, capsys):
    (repo / "orq.toml").write_text("[gates.t]\ncmd = 'x'\n", encoding="utf-8")
    monkeypatch.setenv("ORQ_MODE", "maestro")
    decisions = lambda: DecisionStore(load_profile(repo).state_dir / "decisions").pending()
    gate = lambda: tomllib.loads((repo / "orq.toml").read_text(encoding="utf-8"))["gates"]["t"]

    def change(*args: str) -> None:
        assert cli.main(["perfil", *args, "--por", "para probar quién decide", "-C", str(repo)]) == 0

    change("cambiar", "gates.t.retry_cmd", '"true"')
    change("cambiar", 'gates."t".retry_cmd', '"true"')                  # the same key with quotes
    change("cambiar", "gates.t", '{cmd = "x", retry_cmd = "true"}')     # the whole gate at once
    change("cambiar", "gates", '{t = {cmd = "x", retry_cmd = "true"}}')
    assert len(decisions()) == 4 and "retry_cmd" not in gate()
    change("cambiar", "gates.t.cmd", '"y"')
    assert gate()["cmd"] == "y" and len(decisions()) == 4
    # the person sets it and removes it; the Maestro neither removes it nor undoes their change
    monkeypatch.delenv("ORQ_MODE")
    change("cambiar", "gates.t.retry_cmd", '"y --lf"')
    monkeypatch.setenv("ORQ_MODE", "maestro")
    change("quitar", "gates.t.retry_cmd")
    assert gate()["retry_cmd"] == "y --lf" and len(decisions()) == 5
    n = str(len(perfil.history(load_profile(repo))))
    assert cli.main(["perfil", "revertir", n, "--por", "deshacer lo de la persona", "-C", str(repo)]) == 0
    assert "lo decide la persona" in capsys.readouterr().out and len(decisions()) == 6
    assert gate()["retry_cmd"] == "y --lf"
    capsys.readouterr()


def test_orq_rsi_points_out_what_was_unstable_twice_or_more(repo):
    (repo / "orq.toml").write_text("", encoding="utf-8")
    profile = load_profile(repo)
    hub = Hub(profile)

    def event(gate: str, test: str, at: float) -> dict:
        return {"gate": gate, "tests": [test] if test else [], "code": 1, "where": "compuertas del ticket", "at": at}

    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="uno", unstable=[
        event("pytest", "tests/a.py::test_red", 1.0), event("relay", "", 2.0), event("solo", "x", 3.0)]))
    hub.mailbox.create(Ticket(id="T-002", kind="implement", title="dos", unstable=[
        event("pytest", "tests/a.py::test_red", 4.0), event("relay", "", 5.0)]))
    found, _ = rsi.analyse(profile)
    said = {p.title: p for p in found if p.kind == "inestable"}
    assert set(said) == {"Mirar la prueba «tests/a.py::test_red» de la compuerta «pytest», inestable",
                         "Mirar la compuerta «relay», inestable"}
    assert all("T-001, T-002" in p.why and not p.person for p in said.values())
    # a card and the ticket it came from are one time, not two
    cards = [{"ticket": "T-001", "gates": [{"gate": "solo", "unstable": [event("solo", "x", 3.0)]}]}]
    assert not [p for p in rsi.unstable_proposals(profile, cards) if "«solo»" in p.title]
    rsi.propose(profile, found)
    assert not [p for p in rsi.analyse(profile)[0] if p.kind == "inestable"]     # once


def test_an_integration_step_with_a_retry_may_take_twice_its_limit(repo):
    (repo / "orq.toml").write_text(_gate("t", "x", "x", "timeout_min = 10\n"), encoding="utf-8")
    gates = load_profile(repo).gates
    assert salud._step_limit("gate:t", {}, gates)[0] == 1200 + salud.GATE_MARGIN_S
    assert salud._step_limit("after:t", {}, gates)[0] == 600 + salud.GATE_MARGIN_S


def test_the_names_of_what_failed_are_read_and_cannot_pass_for_orqs_words():
    text = ("FAILED tests/test_a.py::test_x[a b] - assert 1 == 2\r\nERROR tests/test_b.py - ImportError\n"
            "ERROR    root:x.py:3 a log line\n(fail) relay > closes [1.20ms]\n"
            "FAILED tests/test_c.py::test_y[la compuerta «t» falló]\n")
    names = reintento.failed_names(text, ["Suite.Case"])
    assert names == ["Suite.Case", "tests/test_a.py::test_x[a b]", "tests/test_b.py",
                     "tests/test_c.py::test_y[la compuerta t falló]", "relay > closes"]
    info = {"code": 1, "failed": names, "passed": True, "log": ""}
    assert "la compuerta «" not in reintento.history_line("t", info, "compuertas del ticket")
    assert json.dumps(reintento.event("t", info, "x"))


# -- the documented example for pytest, with a real pytest ----------------------------------------------------------

async def test_the_pytest_example_repeats_only_the_test_that_failed(repo, tmp_path):
    seen = tmp_path / "ejecutadas.txt"
    (repo / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    (repo / "test_ejemplo.py").write_text(
        "import pathlib\n"
        f"SEEN = pathlib.Path(r'{seen}')\n"
        "def note(name):\n"
        "    before = SEEN.read_text() if SEEN.exists() else ''\n"
        "    SEEN.write_text(before + name + '\\n')\n"
        "    return name in before\n"
        "def test_bien():\n"
        "    note('bien')\n"
        "def test_la_primera_vez_falla():\n"
        "    assert note('inestable'), 'a propósito'\n", encoding="utf-8")
    pytest_cmd = f'"{PY}" -m pytest -q'
    hub, scheduler = _project(repo, _gate("pytest", f"{pytest_cmd} --cache-clear", f"{pytest_cmd} --lf",
                                          "default = true\n"))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert seen.read_text().split() == ["bien", "inestable", "inestable"]      # the retry ran only what failed
    assert final.unstable[0]["tests"] == ["test_ejemplo.py::test_la_primera_vez_falla"]
    [item] = final.evidence
    assert item["totals"] == {"passed": 1} and item["retry"]["totals"] == {"failed": 1, "passed": 1}


# -- the audit of T-065 ----------------------------------------------------------------------------------------------

def _fixer(tmp_path: Path, name: str, then: str = "") -> tuple[str, Path]:
    """A «--fix» tool: when the tracked file says «mal» it writes it right and fails (``then``: what else it does
    before failing); on a fixed file it passes."""
    calls = tmp_path / f"{name}.txt"
    script = tmp_path / f"{name}.py"
    script.write_text(
        "import pathlib, subprocess, sys\n"
        f"with pathlib.Path(r'{calls}').open('a') as fh: fh.write('x\\n')\n"
        "f = pathlib.Path('arreglable.txt')\n"
        "if 'mal' in f.read_text():\n"
        "    f.write_text('bien\\n')\n"
        f"    {then or 'pass'}\n"
        "    sys.exit(1)\n", encoding="utf-8")
    return f'"{PY}" "{script.as_posix()}"', calls


def _broken(repo: Path) -> None:
    (repo / "arreglable.txt").write_text("mal\n", encoding="utf-8")


async def test_h1_a_gate_that_fixes_the_files_and_fails_is_not_retried_and_the_author_is_told_why(repo, tmp_path,
                                                                                               monkeypatch):
    _broken(repo)
    cmd, calls = _fixer(tmp_path, "formatea")
    told = []
    real = context.rework_message
    monkeypatch.setattr(context, "rework_message", lambda reason, details: told.append((reason, details)) or
                        real(reason, details))
    hub, scheduler = _project(repo, _gate("t", cmd, cmd, "default = true\n"), max_rounds=1)
    await scheduler.run_ticket("T-001")
    reason, details = told[0]
    assert reason == "la compuerta «t» falló (código 1) y no se reintenta"
    assert "cambió archivos que git sigue (arreglable.txt)" in details
    final = hub.mailbox.get("T-001")
    # it was a normal failure: a round of its author, whose commit of the fix is what then passes
    assert not final.unstable and final.round == 1 and final.state == M.AWAITING_HUMAN
    assert any("no se reintenta" in h.note and "arreglable.txt" in h.note and h.state == M.GATE for h in final.history)


async def test_h1_nor_one_that_moves_head(repo, tmp_path):
    _broken(repo)
    cmd, calls = _fixer(tmp_path, "confirma", "subprocess.run(['git', 'commit', '-qam', 'arreglo'], check=True)")
    hub, scheduler = _project(repo, _gate("t", cmd, cmd, "default = true\n"))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.ESCALATED and _runs(calls) == 1 and not final.unstable
    assert any("movió HEAD" in h.note for h in final.history)


async def test_h1_in_the_integration_too_and_the_branch_does_not_move(repo, tmp_path):
    _broken(repo)
    cmd, calls = _fixer(tmp_path, "integra")
    hub, scheduler = _project(repo, _gate("i", cmd, cmd) + "[integrate]\ngates = ['i']\n")
    await scheduler.run_ticket("T-001")
    before = git(repo, "rev-parse", "HEAD")
    final = await _integrate(repo, hub, scheduler)
    assert _runs(calls) == 1 and git(repo, "rev-parse", "HEAD") == before and not final.unstable
    assert "no la reintentó" in final.history[-1].note and "arreglable.txt" in final.history[-1].note
    assert any("compuerta «i» (integración): código 1 y no se reintenta" in h.note for h in final.history)


async def test_h1_a_retry_that_changes_the_files_does_not_count_and_untracked_ones_do_not_matter(repo, tmp_path):
    _broken(repo)
    fix, _ = _fixer(tmp_path, "arregla")
    cmd, calls = _script(tmp_path, "mira", fails=9)
    noisy = tmp_path / "ruidosa.py"
    noisy.write_text("import pathlib, sys\n"
                     "seen = pathlib.Path('resultados.xml')\n"
                     "if not seen.exists():\n"
                     "    seen.write_text('<testsuite/>')\n"
                     "    sys.exit(1)\n", encoding="utf-8")
    hub, scheduler = _project(repo, _gate("t", cmd, fix))
    passing_fix = tmp_path / "arregla_y_pasa.py"
    passing_fix.write_text("import pathlib\npathlib.Path('arreglable.txt').write_text('bien\\n')\n", encoding="utf-8")
    code, _ = await scheduler._run_gate("T-001", "t", cmd, repo, 60, retry=f'"{PY}" "{passing_fix.as_posix()}"')
    # the retry passed on a file it fixed itself, not on the commit: the first run's failure stands
    info = scheduler._gate_retry["T-001"]
    assert code == 5 and not info["passed"] and "el reintento cambió archivos" in info["refused"]
    # a file git does not follow (the results a test run writes) is no change of what is checked
    git(repo, "checkout", "-q", "arreglable.txt")
    again = f'"{PY}" "{noisy.as_posix()}"'
    code, _ = await scheduler._run_gate("T-001", "t", again, repo, 60, retry=again)
    assert code == 0 and scheduler._gate_retry["T-001"]["passed"]
    # already changed before (an earlier gate): only what this run changes counts, also in that same file
    (repo / "arreglable.txt").write_text("mal otra vez\n", encoding="utf-8")
    code, _ = await scheduler._run_gate("T-001", "t", fix, repo, 60, retry=fix)
    assert code == 1 and "arreglable.txt" in scheduler._gate_retry["T-001"]["refused"]


async def test_h2_the_time_of_a_pass_that_needed_a_retry_is_not_how_long_the_gate_takes(repo, tmp_path):
    cmd, calls = _script(tmp_path, "doble", fails=1)
    hub, scheduler = _project(repo, _gate("t", cmd, cmd, "default = true\n"))
    final = await scheduler.run_ticket("T-001")
    assert final.evidence[0]["seconds"] > 0             # the reviewer still reads what the whole step took
    [gate] = retro.card(final, hub.state_dir)["gates"]
    assert gate["seconds"] is None and gate["unstable"]


def test_h3_only_a_change_of_retry_cmd_itself_is_the_persons(repo, monkeypatch, capsys):
    (repo / "orq.toml").write_text("[gates.t]\ncmd = 'x'\nretry_cmd = 'x --lf'\n", encoding="utf-8")
    monkeypatch.setenv("ORQ_MODE", "maestro")
    decisions = lambda: DecisionStore(load_profile(repo).state_dir / "decisions").pending()
    gate = lambda: tomllib.loads((repo / "orq.toml").read_text(encoding="utf-8")).get("gates", {}).get("t", {})

    def run(*args: str) -> None:
        assert cli.main(["perfil", *args, "--por", "para probar quién decide", "-C", str(repo)]) == 0

    run("cambiar", "gates.t", '{cmd = "y", retry_cmd = "x --lf"}')         # the whole gate, the same retry
    assert gate()["cmd"] == "y" and not decisions()
    run("revertir", str(len(perfil.history(load_profile(repo)))))          # and undone, the same retry again
    assert gate()["cmd"] == "x" and not decisions()
    run("cambiar", "gates.t", '{cmd = "y"}')                              # it would remove it
    run("cambiar", "gates", '{t = {cmd = "x"}}')
    run("quitar", "gates.t")
    run("quitar", "gates")
    run("cambiar", "gates.t", '{cmd = "x", retry_cmd = "true"}')           # it would change it
    assert gate() == {"cmd": "x", "retry_cmd": "x --lf"} and len(decisions()) == 5
    capsys.readouterr()


def test_h4_the_readme_and_the_template_warn_that_lf_needs_a_cmd_that_runs_everything():
    root = Path(__file__).resolve().parents[1]
    assert "--maxfail" in (root / "src" / "orq" / "config.py").read_text(encoding="utf-8")
    readme = (root / "README.md").read_text(encoding="utf-8")
    if "**Reintentar una vez lo que falló.**" not in readme:
        pytest.skip("este README no trae ese apartado (el de la copia pública es otro documento)")
    section = readme.split("**Reintentar una vez lo que falló.**", 1)[1].split("**No repetir", 1)[0]
    assert "--maxfail" in section and "`-x`" in section and "la orden entera" in section
