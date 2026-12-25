"""A lock of a project (``main``, by default those of ``[integrate]``) is that project's: another one does not wait for
it, one that says no project is of all, and those of the computer stay one for everybody (core/locks.py, keys)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq import cli
from orq.config import load_profile
from orq.core import eventos, locks, models as M, pleno, publicar, salud
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler

ME = os.getpid()
OLD_FIELDS = {"holder", "purpose", "since", "until", "pid"}
FIELDS = {"nombre", "quien", "proyecto", "proyecto_cerrojo", "ticket", "clase", "clase_efectiva", "para", "desde", "hasta",
          "pid", "puesto"}
#: the main of two repositories, for what needs none
UNO, DOS = locks.key("main", "uno-1", "Uno"), locks.key("main", "dos-2", "Dos")


@pytest.fixture(autouse=True)
def no_real_unity(monkeypatch):
    monkeypatch.setattr(locks, "_outside_holder", lambda name: None)


@pytest.fixture
def two(repo, tmp_path) -> tuple[Path, Path]:
    """Two repositories, each a project."""
    out = []
    for name in ("Uno", "Dos"):
        shutil.copytree(repo, tmp_path / name)
        git(tmp_path / name, "update-index", "-q", "--refresh")
        out.append(tmp_path / name)
    return out[0], out[1]


def lock(where: Path, *args: str) -> int:
    return cli.main(["lock", *args, "-C", str(where)])


def reserve(where: Path, name: str = "main", by: str = "ci") -> int:
    return lock(where, "reserve", "--name", name, "--by", by)


def main_of(root: Path) -> str:
    """The key of its main."""
    [key] = load_profile(root).lock_keys(["main"])
    return key


def integration(root: Path) -> tuple[Hub, Scheduler, Ticket]:
    """A ticket of that project that waits to be integrated."""
    hub = Hub(load_profile(root))
    ticket = hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", state=M.AWAITING_HUMAN,
                                       merge_requested=True, author=AgentReq(model="opus", role="autor")))
    return hub, Scheduler(hub), ticket


def written() -> dict:
    return json.loads(locks.locks_file().read_text(encoding="utf-8"))


# -- what was asked for --------------------------------------------------------------------------------------------

async def test_two_projects_integrate_at_the_same_time(two, tmp_path):
    """Each one's gate ends well only if the other's is running too."""
    # only so that two that take turns end: on a busy computer one reaches its gate long after the other
    alone_s = 300
    probe = tmp_path / "coinciden.py"
    probe.write_text("import pathlib, sys, time\nhere, other = map(pathlib.Path, sys.argv[1:])\nhere.write_text('x')\n"
                     f"end = time.time() + {alone_s}\nwhile not other.exists():\n    time.sleep(0.05)\n"
                     "    if time.time() > end: sys.exit(1)\n", encoding="utf-8")
    seen = [(tmp_path / "uno.txt").as_posix(), (tmp_path / "dos.txt").as_posix()]
    started = []
    for root, (here, other) in zip(two, (seen, seen[::-1])):
        (root / "orq.toml").write_text(
            f"[gates.junto]\ncmd = '\"{Path(sys.executable).as_posix()}\" \"{probe.as_posix()}\" \"{here}\" \"{other}\"'\n"
            "[integrate]\ngates = ['junto']\nlocks = ['main']\n", encoding="utf-8")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "perfil")
        hub = Hub(load_profile(root))
        hub.argv_factory = fake_argv({"autor": "author", "integrador": "ok"})
        hub.mailbox.create(Ticket(id="T-001", kind="implement", title="añadir archivo",
                                  author=AgentReq(model="opus", role="autor"), max_rounds=0))
        started.append((root, hub, Scheduler(hub)))
    await asyncio.gather(*(scheduler.run_ticket("T-001") for _, _, scheduler in started))
    for root, _, _ in started:
        assert cli.main(["ticket", "integrate", "T-001", "-C", str(root)]) == 0
    await asyncio.wait_for(asyncio.gather(*(scheduler._guard("T-001") for _, _, scheduler in started)), 2 * alone_s)
    for _, hub, _ in started:
        final = hub.mailbox.get("T-001")
        assert final.state == M.DONE, final.history[-1].note
    assert locks.holder_of("main") is None


async def test_two_takes_of_main_in_a_project_exclude_each_other(two):
    hub, scheduler, ticket = integration(two[0])
    profile = hub.profile
    assert locks.take_all(profile.lock_keys(["main"]), "orq Uno T-009", "otra sesión", project="Uno")[0]
    ok, why = scheduler.locks_ready(ticket)
    assert not ok and "cerrojo main tomado por orq Uno T-009" in why and "@" not in why
    with pytest.raises(publicar.Refused, match="cerrojo main tomado por orq Uno T-009"):
        await publicar.publish(profile, caller="humano")
    assert reserve(two[0]) == 1
    locks.release_all(profile.lock_keys(["main"]), "orq Uno T-009")
    assert scheduler.locks_ready(ticket)[0]


def test_ci_reserves_the_main_of_its_project_only(two, capsys):
    one, other = integration(two[0]), integration(two[1])
    assert reserve(two[0]) == 0
    assert not one[1].locks_ready(one[2])[0] and other[1].locks_ready(other[2])[0]
    capsys.readouterr()
    assert lock(two[1], "release", "--name", "main", "--by", "ci") == 0
    assert "Nadie tenía el cerrojo main del proyecto Dos" in capsys.readouterr().out
    assert not one[1].locks_ready(one[2])[0]                    # that was not its main
    assert lock(two[0], "release", "--name", "main", "--by", "ci") == 0 and one[1].locks_ready(one[2])[0]


@pytest.mark.parametrize("how", ["-C", "ORQ_PROJECT", "ORQ_LOCK_PROJECT", "carpeta", "worktree", "agente"])
def test_every_way_of_being_in_a_project_says_its_main(two, tmp_path, monkeypatch, how):
    scheduler, ticket = integration(two[0])[1:]
    argv = ["lock", "reserve", "--name", "main", "--by", "ci"]
    monkeypatch.chdir(tmp_path)
    if how == "-C":
        argv += ["-C", str(two[0])]
    elif how == "ORQ_PROJECT":
        monkeypatch.setenv("ORQ_MODE", "maestro")
        monkeypatch.setenv("ORQ_PROJECT", str(two[0]))
    elif how == "ORQ_LOCK_PROJECT":                             # launched by an orq that says nothing else
        monkeypatch.setenv("ORQ_TICKET", "T-002")
        monkeypatch.setenv("ORQ_LOCK_PROJECT", "Uno")
    elif how == "carpeta":
        monkeypatch.chdir(two[0] / "src")
    elif how == "worktree":
        git(two[0], "worktree", "add", "-q", str(tmp_path / "cierre"))
        monkeypatch.chdir(tmp_path / "cierre")
    else:
        for key, value in scheduler._gate_env("T-001").items():
            if key.startswith("ORQ_"):
                monkeypatch.setenv(key, value)
        assert json.loads(os.environ["ORQ_LOCK_OWN"]) == {main_of(two[0]): "Uno"}
    assert cli.main(argv) == 0
    [row] = locks.snapshot()["tomados"]
    assert (row["nombre"], row["proyecto"]) == ("main", "Uno")
    assert row["proyecto_cerrojo"] == (None if how == "ORQ_LOCK_PROJECT" else "Uno")
    assert not scheduler.locks_ready(ticket)[0]


def test_a_maestro_that_names_another_project_asks_for_that_main_as_itself(two, monkeypatch):
    monkeypatch.setenv("ORQ_MODE", "maestro")
    monkeypatch.setenv("ORQ_PROJECT", str(two[0]))
    assert reserve(two[1], by="maestro") == 0
    [row] = locks.snapshot()["tomados"]
    assert (row["proyecto"], row["proyecto_cerrojo"]) == ("Uno", "Dos")         # who has it, and whose it is
    assert "main (proyecto Dos): tomado por maestro, desde" in (line := locks.status()[0]) and "(proyecto Uno)" in line
    assert locks.holder_of(main_of(two[0])) is None


def test_a_main_that_says_no_project_makes_every_project_wait(two, tmp_path, capsys):
    outside = tmp_path / "suelta"
    outside.mkdir()
    both = [integration(root) for root in two]
    assert reserve(outside) == 0
    for _, scheduler, ticket in both:
        ok, why = scheduler.locks_ready(ticket)
        assert not ok and "vale para todos los proyectos" in why
        scheduler.leave_queue()
    capsys.readouterr()
    assert lock(two[0], "status") == 0 and "main (todos los proyectos): tomado por ci" in capsys.readouterr().out
    assert lock(two[0], "status", "--json") == 0
    [row] = json.loads(capsys.readouterr().out)["tomados"]
    assert (row["nombre"], row["proyecto"], row["proyecto_cerrojo"]) == ("main", None, None)
    assert lock(outside, "release", "--name", "main", "--by", "ci") == 0
    assert all(scheduler.locks_ready(ticket)[0] for _, scheduler, ticket in both)
    for _, scheduler, _ in both:
        scheduler.leave_queue()
    # and the other way round: it waits for that of any project
    assert reserve(two[1]) == 0 and reserve(outside, by="otro") == 1


def test_what_the_computer_has_one_of_is_still_one_for_everybody(two):
    (two[0] / "orq.toml").write_text("[project]\nlocks = ['simulador', 'main']\n[locks]\nper_launch = ['banco']\n"
                                     "[gates.g]\ncmd = 'x'\nlocks = ['horno']\n"
                                     "[integrate]\nlocks = ['main', 'unity', 'simulador', 'banco']\n", encoding="utf-8")
    profile = load_profile(two[0])
    # the integration takes Unity as well: that does not make another Unity of it
    assert profile.own_locks() == ["main"]
    assert profile.lock_keys(["Main", "unity", "horno"]) == [main_of(two[0]), "unity", "horno"]
    for name in ("unity", "adb", "phone", "simulador", "banco", "horno"):
        assert reserve(two[0], name) == 0 and reserve(two[1], name, "otra") == 1, name


def test_a_profile_declares_more_locks_of_its_own(two):
    for root in two:
        (root / "orq.toml").write_text("[locks]\nper_project = ['Entrega']\n", encoding="utf-8")
        assert load_profile(root).own_locks() == ["entrega", "main"]
        assert reserve(root, "entrega") == 0
    assert reserve(two[0], "entrega", "otra") == 1


def test_the_json_keeps_its_fields_and_says_whose_each_main_is(two, capsys):
    for root in two:
        assert reserve(root) == 0
    locks.ask([main_of(two[1]), "unity"], "orq Dos T-003", pid=ME, project="Dos", ticket="T-003")
    capsys.readouterr()
    assert lock(two[0], "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["version"] == 1 and set(data) == {"version", "ahora", "tomados", "cola", "sin_reserva"}
    assert all(set(row) == FIELDS for row in data["tomados"] + data["cola"])
    assert [(r["nombre"], r["proyecto"]) for r in data["tomados"]] == [("main", "Dos"), ("main", "Uno")]
    assert [(r["nombre"], r["proyecto"], r["proyecto_cerrojo"], r["puesto"]) for r in data["cola"]] == [
        ("main", "Dos", "Dos", 1), ("unity", "Dos", None, 1)]
    assert lock(two[0]) == 0
    text = capsys.readouterr().out
    assert "main (proyecto Uno): tomado por ci, desde" in text and "main (proyecto Dos): tomado por ci" in text


# -- the queue, with both kinds ------------------------------------------------------------------------------------

def test_the_queue_is_one_for_the_main_of_a_project_and_that_of_all():
    held = locks.ask([UNO], "a", pid=ME, project="Uno")
    assert held.taken == [UNO]
    now = time.time()
    everyone = locks.ask(["main"], "todos", pid=ME, clase=locks.CLOSING, since=now - 60)
    late = locks.ask([UNO], "b", pid=ME, project="Uno", clase=locks.CLOSING, since=now - 30)
    assert (everyone.ok, everyone.place, late.ok, late.place) == (False, 1, False, 2)
    # it cannot move while Uno has its own: until it grows old it does not keep that of the others
    assert locks.ask([DOS], "c", pid=ME, project="Dos", clase=locks.CLOSING).ok
    locks.release(UNO, "a")
    locks.release(DOS, "c")
    assert "todos va delante" in locks.ask([UNO], "b", pid=ME, project="Uno", clase=locks.CLOSING).why
    assert locks.ask(["main"], "todos", pid=ME, clase=locks.CLOSING).ok


def test_who_holds_its_main_does_not_wait_behind_who_waits_for_that_of_all():
    assert locks.ask([UNO], "orq Uno T-001", pid=ME, project="Uno", clase=locks.CLOSING).ok
    old = time.time() - 50 * 60                                 # it keeps what it wants from whoever is behind
    assert not locks.ask(["main", "unity"], "ci", pid=ME, clase=locks.CLOSING, since=old).ok
    assert locks.ask(["unity"], "orq Uno T-001", pid=ME, project="Uno", clase=locks.CLOSING).ok


def test_several_are_all_or_none_and_a_name_covers_that_of_its_project():
    assert locks.ask(["unity"], "ci", pid=ME).ok
    assert not locks.take_all([UNO, "unity"], "orq Uno T-001", "x", ME, project="Uno")[0]
    assert locks.holder_of(UNO) is None
    assert locks.ask(["main"], "maestro", pid=ME).ok
    again = locks.ask([UNO], "maestro", pid=ME, project="Uno")       # it already has it, by the one of all
    assert again.ok and again.taken == [] and locks.covered(UNO, {"main"}) and not locks.covered("main", {UNO})
    assert locks.release(UNO, "maestro", "Uno") and locks.holder_of("main") is None


def test_force_and_renew_reach_only_the_main_of_the_project(two, monkeypatch, capsys):
    for root in two:
        assert lock(root, "reserve", "--name", "main", "--by", "ci", "--minutes", "5") == 0
    until = locks.holder_of(main_of(two[1])).until
    assert lock(two[0], "reserve", "--name", "main", "--by", "ci", "--renew", "--minutes", "50") == 0
    assert locks.holder_of(main_of(two[0])).until > until + 60 and locks.holder_of(main_of(two[1])).until == until
    assert lock(two[0], "reserve", "--name", "main", "--by", "yo", "--force") == 0
    assert (locks.holder_of(main_of(two[0])).holder, locks.holder_of(main_of(two[1])).holder) == ("yo", "ci")
    # with full power, the Maestro does not take away one that is of every project
    locks.release(main_of(two[0]))
    locks.release(main_of(two[1]))
    locks.reserve("main", "alguien")
    pleno.turn_on(load_profile(two[0]).state_dir, by="humano", hours=1, objective="probar")
    monkeypatch.setenv("ORQ_MODE", "maestro")
    monkeypatch.setenv("ORQ_PROJECT", str(two[0]))
    capsys.readouterr()
    assert lock(two[0], "reserve", "--name", "main", "--by", "maestro", "--force") == 1
    assert "no dice de qué proyecto es" in capsys.readouterr().err and locks.holder_of("main").holder == "alguien"


def test_lock_run_takes_the_main_of_its_project(two, tmp_path):
    assert reserve(two[1]) == 0                                 # another project's: it does not wait
    out = tmp_path / "vio.json"
    code = ("import os, pathlib, shutil; "
            f"shutil.copy(pathlib.Path(os.environ['ORQ_HOME'], 'locks.json'), {out.as_posix()!r})")
    assert cli.main(["lock", "run", "--name", "main", "--timeout-min", "0", "-C", str(two[0]),
                     "--", sys.executable, "-c", code]) == 0
    assert set(json.loads(out.read_text(encoding="utf-8"))["proyectos"]) == {main_of(two[0]), main_of(two[1])}
    assert locks.holder_of(main_of(two[0])) is None
    assert reserve(two[0]) == 0
    assert cli.main(["lock", "run", "--name", "main", "--timeout-min", "0", "-C", str(two[0]),
                     "--", sys.executable, "-c", "pass"]) == 2


async def test_a_gate_with_main_uses_the_one_its_integration_holds(two):
    (two[0] / "orq.toml").write_text("[gates.g]\ncmd = 'x'\nlocks = ['main', 'adb']\n", encoding="utf-8")
    hub, scheduler, ticket = integration(two[0])
    turn = scheduler._ask_locks(ticket, scheduler.locks_needed(ticket), "integrar")
    assert turn.taken == [main_of(two[0])]
    assert await asyncio.wait_for(scheduler._gate_locks("T-001", "g"), 20) == ["adb"]
    scheduler._give_back("T-001", ["main", "adb"], "{}")
    assert locks.snapshot()["tomados"] == []


def test_the_clock_of_an_agent_stops_for_the_main_of_its_project(two, monkeypatch):
    hub, scheduler, ticket = integration(two[0])
    declared = scheduler._declared_locks(ticket)
    locks.reserve(main_of(two[1]), "ci", project="Dos")
    child = ME + 1
    monkeypatch.setattr(locks, "_alive", lambda pid, started: True)
    locks.ask([main_of(two[0])], "autor", pid=child, project="Uno", ticket="T-001", agent="a", take=False)
    assert locks.agent_wait("Uno", "T-001", "a", declared)[1] is False      # nobody has it: that of Dos is another
    locks.reserve(main_of(two[0]), "ci", project="Uno", force=True)
    wait, stops = locks.agent_wait("Uno", "T-001", "a", declared)
    assert stops and wait.text.startswith("espera cerrojo main (")


# -- one repository, several folders -------------------------------------------------------------------------------

def test_every_worktree_of_a_repository_shares_its_main(two, tmp_path):
    """Also one with a profile of its own (a tracked ``orq.toml``), and those of a bare repository."""
    (two[0] / "orq.toml").write_text("[integrate]\nlocks = ['main']\n", encoding="utf-8")
    git(two[0], "add", "-A")
    git(two[0], "commit", "-q", "-m", "perfil")
    git(two[0], "worktree", "add", "-q", str(tmp_path / "cierre"))
    assert load_profile(tmp_path / "cierre").source == "orq.toml"
    assert main_of(tmp_path / "cierre") == main_of(two[0]) != main_of(two[1])
    bare = tmp_path / "caja" / ".bare"
    git(two[1], "clone", "-q", "--bare", str(two[1]), str(bare))
    for name in ("a", "b"):
        git(bare, "worktree", "add", "-q", "-b", name, str(tmp_path / "caja" / name))
    assert main_of(tmp_path / "caja" / "a") == main_of(tmp_path / "caja" / "b") != main_of(two[1])
    assert locks.project_name(main_of(tmp_path / "caja" / "a")) == "caja"


def test_a_submodule_is_a_repository_of_its_own(two):
    git(two[0], "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(two[1]), "libs/dos")
    assert (two[0] / "libs" / "dos" / ".git").is_file()
    assert len({main_of(two[0] / "libs" / "dos"), *map(main_of, two)}) == 3
    git(two[0] / "libs" / "dos", "worktree", "add", "-q", str(two[0].parent / "otra"))
    assert main_of(two[0].parent / "otra") == main_of(two[0] / "libs" / "dos")


@pytest.mark.parametrize("folders", [(".", "tools"), ("app", "web")], ids=["subcarpeta", "monorepo"])
def test_every_profile_of_a_repository_shares_its_main(two, tmp_path, capsys, folders):
    """A profile in a subfolder has a name of its own, and guards the same branch."""
    one, other = (two[0] / folder for folder in folders)
    for number, folder in enumerate((one, other)):
        folder.mkdir(exist_ok=True)
        (folder / "orq.toml").write_text(f"[project]\nname = 'perfil-{number}'\n", encoding="utf-8")
    git(two[0], "add", "-A")
    git(two[0], "commit", "-q", "-m", "perfiles")
    git(two[0], "worktree", "add", "-q", str(tmp_path / "cierre"))
    assert load_profile(one).root != load_profile(other).root
    assert reserve(one) == 0
    capsys.readouterr()
    for folder in (other, tmp_path / "cierre" / folders[0], tmp_path / "cierre" / folders[1]):
        assert reserve(folder, by="otra") == 1, folder
        assert "cerrojo main tomado por ci" in capsys.readouterr().err
    assert reserve(other) == 1                                  # nor the «ci» of the other profile: it is not the same
    assert reserve(two[1]) == 0
    assert lock(one, "release", "--name", "main", "--by", "ci") == 0 and reserve(other) == 0


def test_a_profile_renamed_or_broken_meanwhile_keeps_its_main(two, tmp_path):
    before = main_of(two[0])
    git(two[0], "worktree", "add", "-q", str(tmp_path / "cierre"))
    (two[0] / "orq.toml").write_text("[project]\nname = 'Nuevo'\n", encoding="utf-8")
    assert main_of(two[0]) == before == main_of(tmp_path / "cierre")
    assert locks.project_name(main_of(tmp_path / "cierre")) == "Nuevo"
    (tmp_path / "cierre" / "orq.toml").write_text("", encoding="utf-8")
    (two[0] / "orq.toml").write_text("[project\n", encoding="utf-8")
    assert main_of(tmp_path / "cierre") == before


def test_two_repositories_whose_folders_are_called_the_same_do_not_share_it(two, tmp_path):
    (tmp_path / "otra").mkdir()
    same = Path(shutil.copytree(two[0], tmp_path / "otra" / "Uno"))
    assert reserve(two[0]) == 0 and reserve(same) == 0


# -- how a key is written ------------------------------------------------------------------------------------------

def test_the_project_of_a_key_is_compared_in_any_case_and_shown_as_it_is_written(two, monkeypatch, capsys):
    assert locks.key("Main", "UNO-1") == UNO == locks.norm("MAIN@Proyecto:Uno-1")
    upper = main_of(two[0]).upper()
    assert reserve(two[0]) == 0
    monkeypatch.chdir(two[1])
    capsys.readouterr()
    assert cli.main(["lock", "reserve", "--name", upper, "--by", "otra"]) == 1
    assert "main (proyecto Uno): tomado por ci" in locks.status()[0]


def test_a_repository_in_another_case_is_the_same(two, monkeypatch):
    """A disk that tells no cases apart, outside Windows: the folder comes as it was typed."""
    profile = load_profile(two[0])
    typed = profile.model_copy(update={"root": two[0].with_name("UNO"), "name": "UNO"})
    monkeypatch.setattr("orq.config.repository", lambda folder: (folder / ".git", folder))
    assert typed.lock_keys(["main"]) == profile.lock_keys(["main"])


def test_a_name_with_an_at_is_a_name_like_the_rest(two):
    """One a profile had before there were keys: of the computer, compared whole, without a copy for an older orq."""
    for root in two:
        (root / "orq.toml").write_text("[project]\nlocks = ['sim@Host']\n", encoding="utf-8")
    assert reserve(two[0], "sim@Host") == 0
    data = written()
    assert set(data["holds"]) == {"sim@host"} and "proyectos" not in data
    [row] = locks.snapshot()["tomados"]
    assert (row["nombre"], row["proyecto"], row["proyecto_cerrojo"]) == ("sim@host", "Uno", None)
    assert reserve(two[1], "SIM@host", "otra") == 1
    assert reserve(two[1], "sim@otro", "otra") == 0 and reserve(two[1], "sim", "otra") == 0
    # and of the project when it says so
    (two[0] / "orq.toml").write_text("[locks]\nper_project = ['Mesa@Host']\n", encoding="utf-8")
    assert reserve(two[0], "mesa@host") == 0 and locks.snapshot()["tomados"][0]["proyecto_cerrojo"] == "Uno"


async def test_a_lock_by_launch_may_be_of_the_project(two):
    """The same name in ``per_launch`` and ``per_project``: no ticket holds it while it works, and another project's
    commands do not wait for it."""
    for root in two:
        (root / "orq.toml").write_text("[locks]\nper_launch = ['banco']\nper_project = ['banco']\n"
                                       "[integrate]\nlocks = ['main', 'banco']\n", encoding="utf-8")
    hub, scheduler, ticket = integration(two[0])
    assert hub.profile.own_locks() == ["banco", "main"] and hub.profile.held_locks(["banco", "adb"]) == ["adb"]
    working = Ticket(id="T-002", kind="implement", title="x", locks=["banco"], author=AgentReq(model="opus", role="autor"))
    assert "banco" not in scheduler.locks_needed(working)
    run = ["lock", "run", "--name", "banco", "--timeout-min", "0", "-C", str(two[0]), "--", sys.executable, "-c", "pass"]
    assert reserve(two[1], "banco") == 0 and cli.main(run) == 0
    assert reserve(two[0], "banco") == 0 and cli.main(run) == 2


# -- an orq of before, still open ----------------------------------------------------------------------------------

def test_an_older_orq_reads_the_file_and_waits_for_the_main_of_any_project(two):
    for root in two:
        assert reserve(root) == 0
    data = written()
    assert set(data["holds"]) == {"main"} and set(data["holds"]["main"]) == OLD_FIELDS      # it does ``Hold(**raw)``
    assert [(r["nombre"], r["proyecto"]) for r in locks.snapshot()["tomados"]] == [("main", "Dos"), ("main", "Uno")]
    assert locks.release(main_of(two[0]), "ci")
    assert set(written()["holds"]) == {"main"}                  # that of Dos is still held
    assert locks.release(main_of(two[1]), "ci") and written()["holds"] == {} and "proyectos" not in written()


@pytest.mark.parametrize("first, then", [
    (["--minutes", "1"], []),                                   # one that ends by itself, and one that does not
    (["--minutes", "1"], ["--minutes", "30"]),
], ids=["sin hora", "más tarde"])
def test_an_older_orq_sees_the_main_that_lasts_longest(two, first, then):
    """It drops what its time is up and nobody writes the file then: the copy must be of the last one to end."""
    assert lock(two[1], "reserve", "--name", "main", "--by", "ci", *first) == 0
    assert lock(two[0], "reserve", "--name", "main", "--by", "ci", *then) == 0
    data = written()
    assert data["holds"]["main"]["until"] == data["proyectos"][main_of(two[0])]["until"]
    assert data["holds"]["main"]["since"] == data["proyectos"][main_of(two[0])]["since"]
    # that of Dos is given more time than the other: now it is the one
    if then:
        assert lock(two[1], "reserve", "--name", "main", "--by", "ci", "--renew", "--minutes", "90") == 0
        assert written()["holds"]["main"]["until"] == written()["proyectos"][main_of(two[1])]["until"]
        assert written()["holds"]["main"]["until"] > data["holds"]["main"]["until"] + 3000
    assert len(locks.snapshot()["tomados"]) == 2                # the copy is of nobody here


def test_the_copy_prefers_what_no_process_ends():
    def copied(**raws) -> str:
        holds = {locks.key("main", who): {"holder": who, "since": 1, "until": None, "pid": None, **raw}
                 for who, raw in raws.items()}
        return locks._mirrored(holds)["main"]["holder"]
    assert copied(a={"pid": 7}, b={"since": 2}, c={"until": 99}) == "b"
    assert copied(a={"until": 99}, b={"since": 2, "pid": 7}) == "b"             # it may work for longer than that
    assert copied(a={"until": 99, "pid": 7}, b={"since": 2, "until": 99}) == "b"
    assert copied(a={}, b={"since": 2}) == "a"


async def test_an_agent_of_a_session_of_before_takes_the_main_that_session_gives_back(two, monkeypatch):
    """It has no ``ORQ_LOCK_OWN``, and its session only looks for ``main`` in ``holds`` when the turn ends."""
    for name, value in {"ORQ_MODE": "author", "ORQ_ROLE": "autor", "ORQ_TICKET": "T-005", "ORQ_AGENT": "autor-1",
                        "ORQ_LOCK_PROJECT": "Uno"}.items():
        monkeypatch.setenv(name, value)
    assert reserve(two[0], by="autor") == 0
    data = written()
    assert set(data["holds"]) == {"main"} and "proyectos" not in data
    assert (data["detalles"]["main"]["agent"], data["detalles"]["main"]["ticket"]) == ("autor-1", "T-005")
    for name in ("ORQ_MODE", "ORQ_ROLE", "ORQ_TICKET", "ORQ_AGENT", "ORQ_LOCK_PROJECT"):
        monkeypatch.delenv(name)
    assert reserve(two[0]) == 1                                 # and it still keeps the project's out
    del data["holds"]["main"]                                   # what that session does (``end_turn``)
    locks.locks_file().write_text(json.dumps(data), encoding="utf-8")
    assert reserve(two[0]) == 0


def test_what_an_older_orq_takes_is_of_every_project(two):
    assert reserve(two[0]) == 0
    data = written()
    # it does not see the main of Uno (someone forced it there): it writes its own, and keeps what it does not know
    data["holds"]["main"] = {"holder": "orq Dos T-007", "purpose": "", "since": time.time() + 1, "until": None, "pid": ME}
    locks.locks_file().write_text(json.dumps(data), encoding="utf-8")
    for root in two:
        _, scheduler, ticket = integration(root)
        assert not scheduler.locks_ready(ticket)[0]
    assert locks.holder_of(main_of(two[1])).holder == "orq Dos T-007" and locks.holder_of(main_of(two[0])).holder == "ci"


# -- what each project is told -------------------------------------------------------------------------------------

def _aged(seconds: float) -> None:
    data = locks._load()
    for raw in data["holds"].values():
        raw["since"] -= seconds
    locks._save(data)


def test_health_says_nothing_of_the_main_of_another_project(two, tmp_path):
    hub = integration(two[0])[0]                                # it waits to be integrated: its main matters to it
    checks = lambda: salud.session_checks(hub)  # noqa: E731
    assert reserve(two[1]) == 0
    _aged(3 * 3600)
    assert checks() == []
    assert reserve(two[0]) == 0
    _aged(3 * 3600)
    [problem] = checks()
    assert problem.key.startswith("lock-long:main:ci:") and "@" not in problem.text
    assert lock(two[0], "release", "--name", "main", "--by", "ci") == 0
    assert lock(two[1], "release", "--name", "main", "--by", "ci") == 0
    locks.reserve("main", "alguien")                            # of every project: it waits for it too
    _aged(3 * 3600)
    assert "alguien" in checks()[0].text


def test_the_maestro_hears_only_of_a_main_it_may_wait_for(two):
    hub, scheduler, _ = integration(two[0])
    wanted = eventos.relevant_locks(hub.profile, hub.mailbox.list(), scheduler.locks_needed)
    watcher = eventos.Watcher(hub.profile.name)

    def freed(key: str) -> list[str]:
        locks.reserve(key, "ci")
        assert watcher.freed_locks(wanted) == []
        locks.release(key)
        return watcher.freed_locks(wanted)
    assert freed(main_of(two[1])) == []
    for key in (main_of(two[0]), "main"):
        [event] = freed(key)
        assert event.startswith("el cerrojo «main» quedó libre (lo tenía ci")
    # given back and taken at once by someone else: it is not free
    locks.reserve("main", "ci")
    watcher.freed_locks(wanted)
    locks.release("main")
    locks.reserve(main_of(two[0]), "otra")
    assert watcher.freed_locks(wanted) == []
