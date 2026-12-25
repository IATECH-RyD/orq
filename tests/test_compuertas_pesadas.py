"""Heavy gates: how many run at once on the whole computer, which ones are, the priority of a gate's processes and the
git of their environment (core/compuertas.py, ``Scheduler._ask_place``)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import git

from orq import cli
from orq.config import Limits, load_profile
from orq.core import compuertas, locks, models as M
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.retro import FILE
from orq.core.scheduler import Scheduler

PY = Path(sys.executable).as_posix()
QUICK = f'"{PY}" -c "print(1)"'
ME = os.getpid()
windows = pytest.mark.skipif(sys.platform != "win32", reason="solo en Windows")
#: only so that a broken test ends, never what is checked: a gate runs below the normal priority, so on a busy computer
#: its command takes long to start
SAFETY = 300


@pytest.fixture(autouse=True)
def quick_looks(monkeypatch):
    monkeypatch.setenv("ORQ_LOCK_POLL", "0.05")
    monkeypatch.setattr(locks, "_outside_holder", lambda name: None)


def _session(repo: Path, toml: str, *tickets: str, state: str = M.GATE) -> Scheduler:
    (repo / "orq.toml").write_text(toml, encoding="utf-8")
    hub = Hub(load_profile(repo))
    for ticket_id in tickets:
        hub.mailbox.create(Ticket(id=ticket_id, kind="implement", title="algo", state=state,
                                  author=AgentReq(model="opus", role="autor")))
    return Scheduler(hub)


def _heavy(limits: str = "", more: str = "", cmd: str = QUICK) -> str:
    return f"[limits]\n{limits}\n[gates.g]\ncmd = '{cmd}'\nheavy = true\n{more}\n[gates.corta]\ncmd = '{QUICK}'\n"


def _take(name: str, holder: str, clase: int = locks.GATE, pid: int = ME) -> None:
    assert locks.ask([name], holder, holder, pid=pid, clase=clase, project="otro").ok


def _place(n: int) -> str:
    return f"{compuertas.QUEUE}-{n}"


async def _until(true, seconds: float = SAFETY) -> None:
    end = time.time() + seconds
    while not true():
        assert time.time() < end, "no llegó a pasar"
        await asyncio.sleep(0.02)


# -- which are heavy -----------------------------------------------------------------------------------------------

def _history(scheduler: Scheduler, **seconds: float) -> None:
    path = scheduler.hub.state_dir / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    card = json.dumps({"gates": [{"gate": g, "ok": True, "seconds": s} for g, s in seconds.items()]})
    path.write_text(f"{card}\n" * 3, encoding="utf-8")


def test_what_a_gate_usually_takes_says_whether_it_is_heavy_unless_the_profile_does(repo):
    scheduler = _session(repo, "".join(f"[gates.{g}]\ncmd = 'x'\n{more}\n" for g, more in (
        ("larga", ""), ("corta", ""), ("nueva", ""), ("marcada", "heavy = true"), ("libre", "heavy = false"))))
    _history(scheduler, larga=121, corta=119, marcada=1, libre=900)
    profile = scheduler.hub.profile
    assert [g for g in profile.gates if compuertas.heavy(g, profile)] == ["larga", "marcada"]
    profile.limits.heavy_gate_min = 0
    assert [g for g in profile.gates if compuertas.heavy(g, profile)] == ["marcada"]
    profile.limits.max_heavy_gates = 0
    assert not any(compuertas.heavy(g, profile) for g in profile.gates)
    assert (Limits().max_heavy_gates, Limits().heavy_gate_min, Limits().gate_low_priority) == (2, 2, True)


async def test_a_short_gate_does_not_wait_with_every_place_taken(repo):
    scheduler = _session(repo, _heavy(), "T-001")
    _history(scheduler, corta=5)
    _take(_place(1), "a")
    _take(_place(2), "b")
    said: list[str] = []            # why it waits, if it does: that says it, not how long the command takes
    run = asyncio.create_task(scheduler._run_gate("T-001", "corta", QUICK, repo, SAFETY, on_wait=said.append))
    await _until(lambda: said or run.done())
    assert not said
    code, _ = await run
    assert code == 0 and locks.waits() == []


# -- the places ----------------------------------------------------------------------------------------------------

async def test_no_more_than_the_top_run_at_once_and_the_others_say_why_they_wait(repo, tmp_path):
    # each run has a file of its own in ``inside`` while it lasts, and writes in another of its own how many it saw there:
    # two that append to the same file at once lose what one of them wrote
    inside, seen, go = tmp_path / "dentro", tmp_path / "vistas", tmp_path / "seguid"
    inside.mkdir(), seen.mkdir()
    script = tmp_path / "g.py"
    script.write_text(f"import os, time, uuid\nme = uuid.uuid4().hex\nmine = os.path.join(r'{inside}', me)\n"
                      f"open(mine, 'x').close()\n"
                      f"while not os.path.exists(r'{go}'):\n    time.sleep(0.05)\ntime.sleep(0.2)\n"
                      f"with open(os.path.join(r'{seen}', me), 'x') as f:\n    f.write(str(len(os.listdir(r'{inside}'))))\n"
                      f"os.remove(mine)\n", encoding="utf-8")
    ids = [f"T-00{n}" for n in range(1, 6)]
    scheduler = _session(repo, _heavy(), *ids)              # the default top: 2
    runs = [asyncio.create_task(scheduler._run_gate(i, "g", f'"{PY}" "{script.as_posix()}"', repo, 300)) for i in ids]
    await _until(lambda: len(locks.waits()) == 3 and all(scheduler.hub.mailbox.get(i).wait for i in ids[2:]))
    waits = [scheduler.hub.mailbox.get(i).wait for i in ids]
    assert waits[:2] == [None, None] and {w.kind for w in waits[2:]} == {"lock"}
    assert "tope de compuertas pesadas a la vez en el ordenador (2)" in waits[2].why and "T-001" in waits[2].why
    assert "va delante en la cola" in waits[3].why
    # having a place is not having started: without waiting for both, the first could end before the second began
    await _until(lambda: len(list(inside.iterdir())) == 2, 120)
    go.write_text("ya", encoding="utf-8")
    assert [code for code, _ in await asyncio.gather(*runs)] == [0] * 5
    counts = [int(f.read_text()) for f in seen.iterdir()]
    assert len(counts) == 5 and max(counts) <= 2 and not list(inside.iterdir())
    assert locks.waits() == [] and locks.snapshot()["tomados"] == []
    assert all(scheduler.hub.mailbox.get(i).wait is None for i in ids)


async def test_an_integration_goes_before_a_ticket_that_came_first(repo):
    scheduler = _session(repo, _heavy("max_heavy_gates = 1"), "T-001")
    scheduler.hub.mailbox.create(Ticket(id="T-002", kind="implement", title="algo", state=M.MERGING,
                                        author=AgentReq(model="opus", role="autor")))
    _take(_place(1), "otra sesión")
    order: list[str] = []

    async def gate(ticket_id: str) -> None:
        taken = await scheduler._gate_locks(ticket_id, "g")
        order.append(ticket_id)
        assert taken == [_place(1)]
        await asyncio.sleep(0.2)
        scheduler._give_back(ticket_id, taken, "{}")

    first = asyncio.create_task(gate("T-001"))
    await _until(lambda: len(locks.waits()) == 1)
    second = asyncio.create_task(gate("T-002"))
    await _until(lambda: len(locks.waits()) == 2)
    assert locks.release(_place(1), "otra sesión")
    await asyncio.wait_for(asyncio.gather(first, second), 30)
    assert order == ["T-002", "T-001"]


async def test_the_gates_of_an_integration_and_those_of_a_ticket_take_a_place(repo, tmp_path):
    """The way through ``integrate._run_gates``, whole: each run sees its own place taken."""
    from conftest import fake_argv

    seen, script = tmp_path / "vistos.txt", tmp_path / "mira.py"
    script.write_text(f"import json, os\nheld = json.load(open(r'{locks.locks_file()}', encoding='utf-8'))['holds']\n"
                      f"open(r'{seen}', 'a').write(os.environ['ORQ_ROLE'] + ' ' + ' '.join(sorted(held)) + '\\n')\n",
                      encoding="utf-8")
    (repo / "orq.toml").write_text(f"[gates.g]\ncmd = '\"{PY}\" \"{script.as_posix()}\"'\nheavy = true\ndefault = true\n"
                                   "[integrate]\ngates = ['g']\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo",
                              author=AgentReq(model="opus", role="autor"), max_rounds=0))
    await scheduler.run_ticket("T-001")
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    await scheduler._guard("T-001")
    assert hub.mailbox.get("T-001").state == M.DONE, hub.mailbox.get("T-001").history[-1].note
    assert seen.read_text().splitlines() == [f"compuerta {_place(1)}", f"integrador {_place(1)} main"]


def test_a_project_with_a_lower_top_counts_the_places_of_the_others(repo):
    _take(_place(3), "a")
    assert compuertas.places(1, "yo", "p") == ([], ["a"])
    assert compuertas.places(2, "yo", "p") == ([_place(1), _place(2)], ["a"])
    assert compuertas.places(3, "a", "otro") == ([_place(1), _place(2), _place(3)], [])      # its own is not another's


# -- with the locks the gate declares ------------------------------------------------------------------------------

async def test_who_waits_for_a_declared_lock_keeps_no_place_and_who_waits_for_a_place_keeps_no_lock(repo):
    scheduler = _session(repo, _heavy("max_heavy_gates = 1", "locks = ['adb']") + "[gates.otra]\ncmd = 'x'\nheavy = true\n",
                         "T-001", "T-002")
    _take("adb", "otra sesión")
    first = asyncio.create_task(scheduler._gate_locks("T-001", "g"))
    await _until(lambda: scheduler.waiting.get("T-001", "").startswith("cerrojo adb tomado"))
    await asyncio.sleep(0.1)
    assert await asyncio.wait_for(scheduler._gate_locks("T-002", "otra"), 10) == [_place(1)]
    await _until(lambda: "tope de compuertas" in scheduler.waiting["T-001"])
    locks.release("adb", "otra sesión")
    await asyncio.sleep(0.3)
    assert locks.holder_of("adb") is None and not first.done()
    # nor does it stand in the way of a short one that wants that lock
    assert locks.ask(["adb"], "corta", pid=ME, clase=locks.OTHER, project="otro", join=False).ok
    locks.release("adb", "corta")
    scheduler._give_back("T-002", [_place(1)], "{}")
    assert await asyncio.wait_for(first, 10) == ["adb", _place(1)]


async def test_a_ticket_that_holds_what_the_first_one_wants_is_not_stuck_behind_it(repo, monkeypatch):
    """T-002 has ``adb`` for all its work and asks for a place; T-001, first and so old that it keeps its turn, wants
    both."""
    monkeypatch.setattr(locks, "aging_min", lambda: 0.0001)
    scheduler = _session(repo, _heavy("max_heavy_gates = 1", "locks = ['adb']") + "[gates.otra]\ncmd = 'x'\nheavy = true\n",
                         "T-001", "T-002")
    assert locks.ask(["adb"], scheduler._lock_holder("T-002"), pid=ME, project=scheduler.hub.profile.name).ok
    first = asyncio.create_task(scheduler._gate_locks("T-001", "g"))
    await _until(lambda: scheduler.waiting.get("T-001", "").startswith("cerrojo adb tomado"))
    await asyncio.sleep(0.1)
    assert await asyncio.wait_for(scheduler._gate_locks("T-002", "otra"), 10) == [_place(1)]
    scheduler._give_back("T-002", ["adb", _place(1)], "{}")
    assert await asyncio.wait_for(first, 10) == ["adb", _place(1)]


BOTH = _heavy("max_heavy_gates = 1", "locks = ['adb']") + "[gates.otra]\ncmd = 'x'\nheavy = true\n"


async def test_one_that_has_waited_for_long_keeps_its_turn_for_a_place_and_its_locks_at_once(repo, monkeypatch):
    """With others always passing it would never find both free: it keeps the free one while the other is taken."""
    monkeypatch.setattr(locks, "aging_min", lambda: 0.0001)
    scheduler = _session(repo, BOTH, "T-001", "T-002")
    _take("adb", "otra sesión")
    first = asyncio.create_task(scheduler._gate_locks("T-001", "g"))
    await _until(lambda: scheduler.waiting.get("T-001", "").startswith("cerrojo adb tomado"))
    await asyncio.sleep(0.1)
    second = asyncio.create_task(scheduler._gate_locks("T-002", "otra"))    # the place is free, and it wants only that
    await _until(lambda: "T-002" in scheduler.waiting or second.done())
    assert not second.done() and "T-001" in scheduler.waiting["T-002"]
    # now the other way round: the lock free and the place taken
    _take(_place(1), "otra")
    locks.release("adb", "otra sesión")
    await _until(lambda: "tope de compuertas" in scheduler.waiting["T-001"])
    short = locks.ask(["adb"], "corta", pid=ME, clase=locks.GATE, project="otro", join=False)
    assert not short.ok and "va delante" in short.why
    assert locks.holder_of("adb") is None                       # it keeps its turn, it takes nothing yet
    locks.release(_place(1), "otra")
    assert await asyncio.wait_for(first, 10) == ["adb", _place(1)]
    assert not second.done()
    scheduler._give_back("T-001", ["adb", _place(1)], "{}")
    assert await asyncio.wait_for(second, 10) == [_place(1)]


async def test_an_old_wait_does_not_stop_what_it_waits_for(repo, monkeypatch):
    """The gate that has the place asks for the lock from inside (``orq lock run``): that one goes first."""
    monkeypatch.setattr(locks, "aging_min", lambda: 0.0001)
    scheduler = _session(repo, BOTH, "T-001")
    _take(_place(1), "otra")
    first = asyncio.create_task(scheduler._gate_locks("T-001", "g"))
    await _until(lambda: any(_place(1) in w.entry.names for w in locks.waits()))
    assert not locks.ask(["adb"], "ajena", pid=ME, project="otro", join=False).ok
    inner = locks.ask(["adb"], "otra run", pid=ME, project="otro", run=True, within={_place(1)})
    assert inner.ok, inner.why
    locks.release("adb", "otra run")
    locks.release(_place(1), "otra")
    assert await asyncio.wait_for(first, 10) == ["adb", _place(1)]


async def test_an_old_wait_does_not_block_an_integration_that_holds_main(repo, monkeypatch):
    """It waits for ``adb``, whose holder waits for ``main``, whose holder asks for a place."""
    monkeypatch.setattr(locks, "aging_min", lambda: 0.0001)
    scheduler = _session(repo, BOTH, "T-001", "T-002")
    me = scheduler.hub.profile.name
    [main] = scheduler.hub.profile.lock_keys(["main"])
    _take("adb", "agente")
    assert locks.ask([main], scheduler._lock_holder("T-002"), pid=ME, project=me, clase=locks.CLOSING).ok
    first = asyncio.create_task(scheduler._gate_locks("T-001", "g"))
    await _until(lambda: scheduler.waiting.get("T-001", "").startswith("cerrojo adb tomado"))
    await asyncio.sleep(0.1)
    assert not locks.ask([main], "agente", pid=ME, project="otro", clase=locks.CLOSING).ok
    assert await asyncio.wait_for(scheduler._gate_locks("T-002", "otra"), 10) == [_place(1)]
    scheduler._give_back("T-002", [main, _place(1)], "{}")
    locks.withdraw("agente", ME)
    locks.release("adb", "agente")
    assert await asyncio.wait_for(first, 10) == ["adb", _place(1)]


# -- time, and sessions that die -----------------------------------------------------------------------------------

def _clocks_jump(monkeypatch, seconds: float) -> None:
    """``seconds`` go by at once, both for what reads the date and for asyncio's time limits."""
    for name in ("time", "monotonic"):
        real = getattr(time, name)
        monkeypatch.setattr(time, name, lambda real=real: real() + seconds)


async def test_waiting_for_a_place_counts_neither_in_its_time_nor_in_what_it_took(repo, tmp_path, monkeypatch):
    # its limit (600 s) is far above what the command takes on a busy computer: the wait is made longer than it by
    # moving the clocks, not by sleeping
    (repo / "orq.toml").write_text(_heavy("max_heavy_gates = 1", "timeout_min = 10\ndefault = true", "echo hecho"), encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "perfil")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "nuevo.txt").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "cambio")
    hub = Hub(load_profile(repo))
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="algo", state=M.GATE, base=base,
                              author=AgentReq(model="opus", role="autor")))
    scheduler = Scheduler(hub)
    _take(_place(1), "otra sesión")
    run = asyncio.create_task(scheduler._gates(hub.mailbox.get("T-001"), repo, base, catch_up=False))
    await _until(lambda: len(locks.waits()) == 1 or run.done())
    _clocks_jump(monkeypatch, 3600)                         # more than its whole ``timeout_min``
    await asyncio.sleep(0.3)
    assert not run.done()
    locks.release(_place(1), "otra sesión")
    assert await asyncio.wait_for(run, SAFETY) == (None, "")
    [proved] = hub.mailbox.get("T-001").evidence
    assert proved["ok"] and proved["seconds"] < 600


async def test_two_sessions_share_the_places_and_one_that_dies_leaves_its_own(repo, tmp_path):
    other = tmp_path / "otro-proyecto"
    shutil.copytree(repo, other)
    script = tmp_path / "sesion.py"
    script.write_text(
        "import asyncio, sys\nfrom pathlib import Path\n"
        "from orq.config import load_profile\nfrom orq.core.hub import Hub\nfrom orq.core.scheduler import Scheduler\n"
        "from orq.core.models import AgentReq, Ticket\n"
        "async def main():\n"
        "    hub = Hub(load_profile(Path(sys.argv[1])))\n"
        "    hub.mailbox.create(Ticket(id='T-009', kind='implement', title='x', author=AgentReq(model='opus', role='autor')))\n"
        "    await Scheduler(hub)._gate_locks('T-009', 'g')\n"
        "    print('tomada', flush=True)\n"
        "    await asyncio.sleep(120)\n"
        "asyncio.run(main())\n", encoding="utf-8")
    toml = _heavy("max_heavy_gates = 1")
    (other / "orq.toml").write_text(toml, encoding="utf-8")
    scheduler = _session(repo, toml, "T-001")
    proc = subprocess.Popen([sys.executable, str(script), str(other)], stdout=subprocess.PIPE, text=True,
                            env={**os.environ, "PYTHONPATH": str(Path(cli.__file__).parents[1])})
    try:
        assert proc.stdout.readline().strip() == "tomada"
        mine = asyncio.create_task(scheduler._gate_locks("T-001", "g"))
        await _until(lambda: "T-009" in scheduler.waiting.get("T-001", ""))
        assert not mine.done()
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()
    assert await asyncio.wait_for(mine, 30) == [_place(1)]


# -- the priority --------------------------------------------------------------------------------------------------

async def test_a_gate_and_what_it_starts_run_below_the_normal_priority_unless_turned_off(repo, tmp_path, monkeypatch):
    child = tmp_path / "hijo.py"
    child.write_text("import psutil\nprint(int(psutil.Process().nice()))\n", encoding="utf-8")
    parent = tmp_path / "padre.py"
    parent.write_text(f"import subprocess, sys\nexec(open(r'{child}').read(), {{}})\nsys.stdout.flush()\n"
                      f"subprocess.run([sys.executable, r'{child}'])\n", encoding="utf-8")
    scheduler = _session(repo, _heavy(), "T-001")
    import psutil

    mine = int(psutil.Process().nice())
    low = int(psutil.BELOW_NORMAL_PRIORITY_CLASS) if sys.platform == "win32" else min(19, mine + compuertas.NICE)
    cmd = f'"{PY}" "{parent.as_posix()}"'
    assert (await scheduler._run_gate("T-001", "corta", cmd, repo, SAFETY))[1].split() == [str(low)] * 2
    real, asked = asyncio.create_subprocess_shell, []

    async def spy(command, **kw):
        asked.append((command, kw["creationflags"]))
        return await real(command, **kw)

    monkeypatch.setattr(asyncio, "create_subprocess_shell", spy)
    await scheduler._run_gate("T-001", "corta", QUICK, repo, SAFETY)
    scheduler.hub.profile.limits.gate_low_priority = False
    await scheduler._run_gate("T-001", "corta", QUICK, repo, SAFETY)
    assert asked == [compuertas.low_priority(QUICK), (QUICK, 0)] and asked[0] != asked[1]


def test_outside_windows_it_is_asked_for_with_nice(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    assert compuertas.low_priority("a && b 'c'") == ("exec nice -n 10 /bin/sh -c 'a && b '\"'\"'c'\"'\"''", 0)


# -- the git of its environment ------------------------------------------------------------------------------------

def _installation(root: Path, *folders: str) -> dict[str, str]:
    for folder in ("cmd", *folders):
        (root / folder).mkdir(parents=True)
        (root / folder / ("sh.exe" if folder == "usr/bin" else "git.exe")).write_bytes(b"MZ")
    return {"Path": os.pathsep.join([str(root / "cmd"), "C:\\otra"]), "X": "1"}


@windows
def test_the_real_git_goes_first_and_its_tools_last_only_when_it_has_both(tmp_path, monkeypatch):
    env = _installation(tmp_path / "Git", "mingw64/bin", "usr/bin")
    out = compuertas.git_first(env)
    assert out["Path"].split(os.pathsep) == [str(tmp_path / "Git" / "mingw64" / "bin"),
                                             *env["Path"].split(os.pathsep), str(tmp_path / "Git" / "usr" / "bin")]
    assert out["X"] == "1" and set(out) == {"Path", "X"}
    alone = _installation(tmp_path / "Solo", "mingw64/bin")
    assert compuertas.git_first(alone) == alone
    (tmp_path / "Solo" / "usr" / "bin").mkdir(parents=True)             # without its sh, as if it were not there
    compuertas._git_folders.cache_clear()
    assert compuertas.git_first(alone) == alone
    without = {"PATH": str(tmp_path / "nada")}
    assert compuertas.git_first(without) == without and compuertas.git_first({"X": "1"}) == {"X": "1"}
    monkeypatch.setattr(sys, "platform", "linux")
    assert compuertas.git_first(env) == env


@windows
def test_what_was_before_git_in_the_path_is_not_hidden(tmp_path):
    root = tmp_path / "Git"
    _installation(root, "mingw64/bin", "usr/bin")
    mine = tmp_path / "herramientas"
    mine.mkdir()
    for folder in (mine, root / "mingw64" / "bin"):
        (folder / "curl.exe").write_bytes(b"MZ")
    before, after = [str(mine), "C:\\una"], [str(root / "cmd") + "\\", "C:\\otra"]
    path = compuertas.git_first({"PATH": os.pathsep.join(before + after)})["PATH"]
    assert path.split(os.pathsep) == [*before, str(root / "mingw64" / "bin"), *after, str(root / "usr" / "bin")]
    assert Path(shutil.which("curl", path=path)).parent == mine
    assert Path(shutil.which("git", path=path)).parent == root / "mingw64" / "bin"


@windows
async def test_a_push_and_a_hook_of_git_work_with_that_path(repo, tmp_path, monkeypatch):
    remote, said = tmp_path / "remoto.git", tmp_path / "gancho.txt"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", remote.as_posix())
    (repo / ".git" / "hooks").mkdir(exist_ok=True)
    for hook in ("pre-commit", "pre-push"):
        (repo / ".git" / "hooks" / hook).write_text(f"#!/bin/sh\necho {hook} | cat >> '{said.as_posix()}'\n",
                                                    encoding="utf-8", newline="\n")
    scheduler = _session(repo, _heavy(), "T-001")
    folders = compuertas._git_folders(shutil.which("git"))
    if not folders:
        pytest.skip("el git de este ordenador no tiene esas dos carpetas")
    # as in a console of Windows, whatever launches the tests: only the launcher, and no tool of git's own
    system = Path(os.environ["SystemRoot"]) / "System32"
    monkeypatch.setenv("PATH", os.pathsep.join([str(Path(folders[0]).parents[1] / "cmd"), str(system)]))
    path = next(v for k, v in scheduler._gate_env("T-001").items() if k.upper() == "PATH").split(os.pathsep)
    assert (path[0], path[-1]) == folders and len(path) == 4
    code, tail = await scheduler._run_gate("T-001", "corta", "where sort", repo, 60)
    assert code == 0 and tail.splitlines()[0].lower() == str(system / "sort.exe").lower()
    cmd = "where git && git commit -q --allow-empty -m gancho && git push -q origin main"
    code, tail = await scheduler._run_gate("T-001", "corta", cmd, repo, 120)
    assert code == 0, tail
    assert tail.splitlines()[0].lower() == str(Path(path[0]) / "git.exe").lower()
    assert said.read_text().split() == ["pre-commit", "pre-push"]
    assert git(remote, "rev-parse", "main") == git(repo, "rev-parse", "HEAD")
