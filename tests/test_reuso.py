"""Not running a gate again on exactly the same content (``[integrate] reuse_gates``, core/reuso.py)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq import cli
from orq.config import GateSpec, IntegrateSpec, load_profile
from orq.core import models as M, reuso
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler


def _counter(tmp_path: Path, name: str = "cuenta") -> tuple[str, Path]:
    """A gate that writes a line each time it runs, and fails while ``<name>.falla`` exists."""
    calls = tmp_path / f"{name}.txt"
    script = tmp_path / f"{name}.py"
    script.write_text("import os, sys\n"
                      f"open(r'{calls}', 'a').write('x\\n')\n"
                      f"sys.exit(5 if os.path.exists(r'{calls}.falla') else 0)\n", encoding="utf-8")
    return f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}"', calls


def _runs(calls: Path) -> int:
    return len(calls.read_text(encoding="utf-8").splitlines()) if calls.exists() else 0


def _project(repo: Path, toml: str, author: str = "author") -> tuple[Hub, Scheduler]:
    (repo / "orq.toml").write_text(toml, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": author, "integrador": "ok"})
    return hub, Scheduler(hub)


async def _deliver(hub: Hub, scheduler: Scheduler, ticket_id: str = "T-001") -> Ticket:
    hub.mailbox.create(Ticket(id=ticket_id, kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"), max_rounds=0))
    final = await scheduler.run_ticket(ticket_id)
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    return final


async def _integrate(repo: Path, hub: Hub, scheduler: Scheduler, ticket_id: str = "T-001") -> Ticket:
    assert cli.main(["ticket", "integrate", ticket_id, "-C", str(repo)]) == 0
    await scheduler._guard(ticket_id)
    return hub.mailbox.get(ticket_id)


def _toml(cmd: str, reuse: bool = True, extra_gate: str = "", gates: str = "['t']") -> str:
    return (f"{extra_gate}[gates.t]\ncmd = '{cmd}'\ndefault = true\n"
            f"[integrate]\ngates = {gates}\nreuse_gates = {'true' if reuse else 'false'}\n")


def _records(hub: Hub) -> list[Path]:
    return sorted((hub.state_dir / reuso.FOLDER).glob("*.json"))


# -- 1. the merged commit of an up-to-date branch is the tree the ticket's gate passed on --------------------------

async def test_with_reuse_on_an_integration_gate_that_passed_on_the_same_tree_is_not_run_and_says_why(repo, tmp_path):
    cmd, calls = _counter(tmp_path)
    hub, scheduler = _project(repo, _toml(cmd))
    await _deliver(hub, scheduler)
    assert _runs(calls) == 1 and len(_records(hub)) == 1
    final = await _integrate(repo, hub, scheduler)
    assert final.state == M.DONE, final.history[-1].note
    assert _runs(calls) == 1                                    # the gate's command was not called again
    step = next(s for s in final.merge_steps if s["key"] == "gate:t")
    assert step["state"] == "skip" and "ya pasó sobre este mismo contenido (T-001, hace 0 min)" in step["detail"]
    assert any("compuerta «t»: ya pasó sobre este mismo contenido (T-001" in h.note for h in final.history)
    assert git(repo, "rev-parse", "HEAD") == final.merged_commit


async def test_reuse_is_off_by_default_and_then_the_gate_runs_as_before(repo, tmp_path):
    cmd, calls = _counter(tmp_path)
    hub, scheduler = _project(repo, f"[gates.t]\ncmd = '{cmd}'\ndefault = true\n[integrate]\ngates = ['t']\n")
    assert hub.profile.integrate.reuse_gates is False and hub.profile.integrate.reuse_gates_minutes == 240
    await _deliver(hub, scheduler)
    final = await _integrate(repo, hub, scheduler)
    assert final.state == M.DONE and _runs(calls) == 2
    assert next(s for s in final.merge_steps if s["key"] == "gate:t")["state"] == "ok"
    assert not _records(hub)                                    # nothing written either: as before


# -- 2. never another tree, another definition, an old pass, a failure, a dirty folder, a gate with locks -----------

async def test_when_the_project_branch_moved_the_merged_tree_is_another_and_the_gate_runs(repo, tmp_path):
    cmd, calls = _counter(tmp_path)
    hub, scheduler = _project(repo, _toml(cmd))
    await _deliver(hub, scheduler)
    (repo / "otro.txt").write_text("main avanzó\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "main avanza")
    final = await _integrate(repo, hub, scheduler)
    assert final.state == M.DONE and _runs(calls) == 2


async def test_when_the_gate_definition_changed_it_runs(repo, tmp_path):
    cmd, calls = _counter(tmp_path)
    hub, scheduler = _project(repo, _toml(cmd))
    await _deliver(hub, scheduler)
    hub.profile.gates["t"].ok_exit = [0, 3]                     # what counts as passing is another thing now
    final = await _integrate(repo, hub, scheduler)
    assert final.state == M.DONE and _runs(calls) == 2


def test_the_fingerprint_is_the_command_as_run_and_its_exit_codes_not_its_timeout_or_locks():
    one = GateSpec(cmd="pytest {base}")
    assert reuso.fingerprint(one, "pytest abc") != reuso.fingerprint(one, "pytest def")      # another {base}
    assert reuso.fingerprint(one, "pytest abc") != reuso.fingerprint(GateSpec(cmd="x", ok_exit=[0, 1]), "pytest abc")
    same = GateSpec(cmd="pytest {base}", timeout_min=99, when=["src/**"], locks=["unity"], ok_exit=[0, 0])
    assert reuso.fingerprint(one, "pytest abc") == reuso.fingerprint(same, "pytest abc")


async def test_when_the_pass_is_older_than_the_limit_the_gate_runs(repo, tmp_path):
    cmd, calls = _counter(tmp_path)
    hub, scheduler = _project(repo, _toml(cmd) + "reuse_gates_minutes = 30\n")
    await _deliver(hub, scheduler)
    [path] = _records(hub)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["at"] = time.time() - 31 * 60
    path.write_text(json.dumps(data), encoding="utf-8")
    final = await _integrate(repo, hub, scheduler)
    assert final.state == M.DONE and _runs(calls) == 2


async def test_a_failure_is_never_written_nor_reused(repo, tmp_path):
    cmd, calls = _counter(tmp_path, "integra")
    hub, scheduler = _project(repo, f"[gates.i]\ncmd = '{cmd}'\n[integrate]\ngates = ['i']\nreuse_gates = true\n")
    await _deliver(hub, scheduler)
    (tmp_path / "integra.txt.falla").write_text("x", encoding="utf-8")
    failed = await _integrate(repo, hub, scheduler)
    assert failed.state == M.AWAITING_HUMAN and "código 5" in failed.history[-1].note
    assert not _records(hub)
    (tmp_path / "integra.txt.falla").unlink()
    final = await _integrate(repo, hub, scheduler)
    assert final.state == M.DONE and _runs(calls) == 2           # it ran again: the failure stood for nothing


async def test_a_gate_that_started_on_a_folder_with_uncommitted_changes_is_not_written_and_runs_later(repo, tmp_path):
    cmd, calls = _counter(tmp_path)
    dirty = tmp_path / "ensucia.py"
    dirty.write_text("open('src/calc.py', 'a').write('# tocado\\n')\n", encoding="utf-8")
    hub, scheduler = _project(repo, _toml(
        cmd, extra_gate=f"[gates.ensucia]\ncmd = '\"{Path(sys.executable).as_posix()}\" \"{dirty.as_posix()}\"'\n"
                        "default = true\n"))
    await _deliver(hub, scheduler)
    assert _runs(calls) == 1
    # «t» ran after «ensucia» changed a file git follows: what it saw was not the commit's tree
    assert not _records(hub)       # «ensucia» changed a followed file while it ran (F10): neither is written
    final = await _integrate(repo, hub, scheduler)
    assert final.state == M.DONE and _runs(calls) == 2


@pytest.mark.parametrize("reusable, runs", [("", 2), ("reusable = false\n", 2), ("reusable = true\n", 1)])
async def test_a_gate_with_locks_is_reused_only_if_the_profile_says_so(repo, tmp_path, reusable, runs):
    cmd, calls = _counter(tmp_path)
    hub, scheduler = _project(repo, f"[gates.t]\ncmd = '{cmd}'\ndefault = true\nlocks = ['unity']\n{reusable}"
                                    "[integrate]\ngates = ['t']\nreuse_gates = true\n")
    await _deliver(hub, scheduler)
    final = await _integrate(repo, hub, scheduler)
    assert final.state == M.DONE, final.history[-1].note
    assert _runs(calls) == runs


def test_a_gate_without_locks_is_reusable_unless_it_says_otherwise():
    assert GateSpec(cmd="x").may_reuse()
    assert not GateSpec(cmd="x", reusable=False).may_reuse()
    assert not GateSpec(cmd="x", locks=["adb"]).may_reuse()
    assert GateSpec(cmd="x", locks=["adb"], reusable=True).may_reuse()


# -- 3. a broken, half or mixed results file is no record ---------------------------------------------------------

@pytest.mark.parametrize("damage", ["corrupto", "a medias", "dos a la vez", "otro árbol", "del futuro", "fallo"])
async def test_a_damaged_results_file_is_ignored_and_the_gate_runs(repo, tmp_path, damage):
    cmd, calls = _counter(tmp_path)
    hub, scheduler = _project(repo, _toml(cmd))
    await _deliver(hub, scheduler)
    [path] = _records(hub)
    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    broken = {"corrupto": "\x00\x01 no es json",
              "a medias": text[: len(text) // 2],
              "dos a la vez": text + text[:20],
              "otro árbol": json.dumps({**data, "tree": "0" * 40}),
              "del futuro": json.dumps({**data, "at": time.time() + 3600}),
              "fallo": json.dumps({**data, "ok": False})}[damage]
    path.write_text(broken, encoding="utf-8")
    final = await _integrate(repo, hub, scheduler)
    assert final.state == M.DONE, final.history[-1].note
    assert _runs(calls) == 2


# -- the ticket's own flow: a requeue where the author changed nothing -----------------------------------------------

async def test_a_requeue_where_the_author_changed_nothing_does_not_run_the_gate_again(repo, tmp_path):
    cmd, calls = _counter(tmp_path)
    hub, scheduler = _project(repo, _toml(cmd), author="once")
    await _deliver(hub, scheduler)
    assert _runs(calls) == 1
    hub.mailbox.transition("T-001", M.QUEUED, "vuelve a la cola", by="humano")
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert _runs(calls) == 1
    assert any(h.state == M.GATE and "ya pasó sobre este mismo contenido" in h.note for h in final.history)
    # the reviewer still reads what that pass proved
    [item] = final.evidence
    assert item["gate"] == "t" and item["ok"] and "ya pasó" in item["reused"]


# -- the profile -----------------------------------------------------------------------------------------------------

def test_the_profile_validates_the_new_keys():
    with pytest.raises(ValueError):
        IntegrateSpec(reuse_gates_minutes=0)
    with pytest.raises(ValueError):
        IntegrateSpec(reuse_gates="quizá")
    with pytest.raises(ValueError):
        GateSpec(cmd="x", reusable="a veces")


def test_orq_perfil_switches_reuse_on_and_the_maestro_may_do_it_itself(repo, monkeypatch, capsys):
    (repo / "orq.toml").write_text("[gates.t]\ncmd = 'x'\n[integrate]\ngates = ['t']\n", encoding="utf-8")
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert cli.main(["perfil", "cambiar", "integrate.reuse_gates", "true", "--por",
                     "la suite tarda 15 min y se repetía al integrar", "-C", str(repo)]) == 0
    assert cli.main(["perfil", "cambiar", "integrate.reuse_gates_minutes", "120", "--por",
                     "dos horas bastan para este proyecto", "-C", str(repo)]) == 0
    profile = load_profile(repo)
    assert profile.integrate.reuse_gates is True and profile.integrate.reuse_gates_minutes == 120
    assert "lo decide la persona" not in capsys.readouterr().out
    with pytest.raises(SystemExit, match="no sería válido"):
        cli.main(["perfil", "cambiar", "integrate.reuse_gates_minutes", "0", "--por", "nunca vale un paso", "-C", str(repo)])


# -- the corrections of the audit T-046 ------------------------------------------------------------------------------

def _write_record(state_dir: Path, **changes) -> Path:
    data = {"v": 1, "gate": "t", "fingerprint": "f", "tree": "a", "commit": "c", "ok": True, "at": time.time(),
            "ticket": "T-001", "where": "ticket"}
    data.update(changes)
    path = reuso._path(state_dir, "t", "f", "a")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_f8_find_reads_each_text_where_it_looks_and_never_raises(tmp_path):
    _write_record(tmp_path)
    assert reuso.find(tmp_path, "t", "f", "a", 240) is not None          # the path find reads: the test is not empty
    path = reuso._path(tmp_path, "t", "f", "a")
    for text in ["[]", "null", '{"gate": "t"}', "\x00 roto", '{"v":1,"gate":"t","fingerprint":"f","tree":"a","ok":true,"at":"ayer"}']:
        path.write_text(text, encoding="utf-8")
        assert reuso.find(tmp_path, "t", "f", "a", 240) is None, text


@pytest.mark.parametrize("changes", [{"at": float("nan")}, {"at": float("inf")}, {"v": 2}, {"v": None},
                                     {"evidence": "texto"}, {"evidence": ["x"]}], ids=str)
def test_f9_nan_another_version_or_a_strange_evidence_is_no_record(tmp_path, changes):
    path = _write_record(tmp_path)
    text = path.read_text(encoding="utf-8")
    data = {**json.loads(text), **changes}
    path.write_text(json.dumps(data), encoding="utf-8")            # json writes NaN and Infinity as Python reads them
    assert reuso.find(tmp_path, "t", "f", "a", 240) is None
    assert "hace" in reuso.said(data)                               # never raises


def test_f9_a_record_without_evidence_does_not_replace_one_with_it(tmp_path):
    reuso.remember(tmp_path, "t", "f", "a", "c", "T-001", "ticket", {"gate": "t", "ok": True, "code": 0, "seconds": 9,
                                                                      "totals": {"passed": 3}, "xml": [], "failed": []})
    reuso.remember(tmp_path, "t", "f", "a", "c2", "T-001", "integración")
    found = reuso.find(tmp_path, "t", "f", "a", 240)
    assert found["evidence"]["totals"] == {"passed": 3}


async def test_f10_a_gate_that_changes_what_git_follows_or_moves_head_is_not_written(repo, tmp_path):
    cmd, calls = _counter(tmp_path)
    moves = tmp_path / "mueve.py"
    moves.write_text("import subprocess\nopen('otro.txt', 'w').write('x')\n"
                     "subprocess.run(['git', 'add', '-A'])\n"
                     "subprocess.run(['git', '-c', 'user.email=a@b.c', '-c', 'user.name=g', 'commit', '-q', '-m', 'g'])\n",
                     encoding="utf-8")
    dirty = tmp_path / "ensucia.py"
    dirty.write_text("open('src/calc.py', 'a').write('# tocado\\n')\n", encoding="utf-8")
    py = Path(sys.executable).as_posix()
    hub, scheduler = _project(repo, _toml(cmd, extra_gate=(
        f"[gates.ensucia]\ncmd = '\"{py}\" \"{dirty.as_posix()}\"'\ndefault = true\n"
        f"[gates.mueve]\ncmd = '\"{py}\" \"{moves.as_posix()}\"'\ndefault = true\n")))
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"), max_rounds=0))
    await scheduler.run_ticket("T-001")
    names = {json.loads(p.read_text(encoding="utf-8"))["gate"] for p in _records(hub)}
    assert "ensucia" not in names and "mueve" not in names


def test_f12_old_temporary_files_are_removed(tmp_path):
    import os

    folder = tmp_path / reuso.FOLDER
    folder.mkdir()
    old, new = folder / ".abc.json.123.tmp", folder / ".def.json.456.tmp"
    for path in (old, new):
        path.write_text("{", encoding="utf-8")
    os.utime(old, (time.time() - 3 * 3600, time.time() - 3 * 3600))
    reuso.remember(tmp_path, "t", "f", "a", "c", "T-001", "ticket")
    assert not old.exists() and new.exists()                       # a fresh one may be another orq's, being written


def test_f4_a_gate_that_needs_something_outside_the_tree_is_not_reusable_unless_it_says_so():
    assert not GateSpec(cmd="x", needs=["unity"]).may_reuse()
    assert GateSpec(cmd="x", needs=["unity"], reusable=True).may_reuse()


# -- the tests the audit missed ------------------------------------------------------------------------------------

async def test_closing_steps_are_never_reused(repo, tmp_path):
    cmd, calls = _counter(tmp_path)
    hub, scheduler = _project(repo, f"[gates.t]\ncmd = '{cmd}'\ndefault = true\n"
                                    "[integrate]\ngates = ['t']\nafter = ['t']\nreuse_gates = true\n")
    await _deliver(hub, scheduler)
    final = await _integrate(repo, hub, scheduler)
    assert final.state == M.DONE, final.history[-1].note
    steps = {s["key"]: s["state"] for s in final.merge_steps}
    assert steps["gate:t"] == "skip" and steps["after:t"] == "ok" and _runs(calls) == 2


async def test_a_pass_of_one_ticket_stands_for_another_with_the_same_tree(repo, tmp_path):
    cmd, calls = _counter(tmp_path)
    hub, scheduler = _project(repo, _toml(cmd))
    await _deliver(hub, scheduler, "T-001")
    second = await _deliver(hub, scheduler, "T-002")       # the same author writes the same file: the same tree
    assert git(repo, "rev-parse", "orq/t-001^{tree}") == git(repo, "rev-parse", "orq/t-002^{tree}")
    assert _runs(calls) == 1
    assert any("ya pasó sobre este mismo contenido (T-001" in h.note for h in second.history)


async def test_a_batch_of_integrar_todos_with_reuse_on(repo, tmp_path, monkeypatch):
    cmd, calls = _counter(tmp_path)
    hub, scheduler = _project(repo, _toml(cmd))
    monkeypatch.setenv("FAKE_AUTHOR_DIR", "a")
    await _deliver(hub, scheduler, "T-001")
    monkeypatch.setenv("FAKE_AUTHOR_DIR", "b")
    await _deliver(hub, scheduler, "T-002")
    assert _runs(calls) == 2
    assert cli.main(["ticket", "integrate", "--todos", "-C", str(repo)]) == 0
    for _ in range(6):
        scheduler.tick()
        tasks = list(scheduler.active.values())
        if not tasks:
            break
        import asyncio

        await asyncio.gather(*tasks)
    one, two = hub.mailbox.get("T-001"), hub.mailbox.get("T-002")
    assert one.state == two.state == M.DONE, (one.history[-1].note, two.history[-1].note)
    # the first goes onto the tip it was made on: its tree is the one its gate passed on; the second's is new
    assert {s["key"]: s["state"] for s in one.merge_steps}["gate:t"] == "skip"
    assert {s["key"]: s["state"] for s in two.merge_steps}["gate:t"] == "ok"
    assert _runs(calls) == 3
