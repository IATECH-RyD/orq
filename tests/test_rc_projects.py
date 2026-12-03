"""Opening other projects of the computer from the phone, and the session «Inicio» to open them from."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from orq import paths
from orq.config import load_rc
from orq.rc import projects
from test_rc import bridge_for, give, paired_phone


def _config(projects_dir: Path) -> None:
    file = paths.global_config_file()
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(f'[rc]\nprojects = ["{projects_dir.as_posix()}"]\n', encoding="utf-8")


@pytest.fixture
def shelf(tmp_path) -> Path:
    base = tmp_path / "proyectos"
    for name, repo in (("tienda", True), ("api", True), ("notas-sueltas", False), (".oculto", True)):
        folder = base / name
        folder.mkdir(parents=True)
        if repo:
            (folder / ".git").mkdir()
    (base / "con-perfil").mkdir()
    (base / "con-perfil" / "orq.toml").write_text('[project]\nname = "con-perfil"\n', encoding="utf-8")
    _config(base)
    return base


def test_the_projects_are_the_repositories_under_the_folders_the_person_named(shelf):
    spec = load_rc()
    assert projects.roots(spec) == [shelf.resolve()]
    names = [p.name for p in projects.listing(spec)]
    assert sorted(names) == ["api", "con-perfil", "tienda"]          # no plain folder, nothing hidden
    home = projects.home()
    assert home.name == projects.HOME_NAME and projects.is_home(home)
    assert all(not projects.is_home(p.root) for p in projects.listing(spec))
    one = projects.listing(spec)[0]
    assert projects.find(spec, one.id).root == one.root and projects.find(spec, "../../etc") is None


def test_a_new_project_is_an_empty_folder_with_its_repository_and_a_bad_name_is_refused(shelf):
    folder = projects.create(shelf, "reservas web")
    assert folder.is_dir() and folder.parent == shelf
    if os.environ.get("PATH") and __import__("shutil").which("git"):
        assert (folder / ".git").exists()
    for bad in ("../fuera", "a/b", "con:dos", "", "x" * 61, "acaba.", "reservas web"):
        with pytest.raises(ValueError):
            projects.create(shelf, bad)


async def test_a_phone_lists_opens_and_makes_projects_by_id_never_by_path(repo, shelf, monkeypatch):
    launched: list[Path] = []
    monkeypatch.setattr(projects, "launch", lambda root: launched.append(root))
    monkeypatch.setattr(projects, "wait_open", lambda root, seconds=20.0: True)
    bridge, wire, _host = bridge_for(repo)
    dev, key, _ = paired_phone()
    n = int(time.time() * 1000)

    listed = await give(bridge, wire, dev, key, {"op": "project.list"}, n)
    assert listed["ok"] and listed["roots"][0]["path"] == str(shelf.resolve())
    tienda = next(p for p in listed["projects"] if p["name"] == "tienda")
    assert tienda["open"] is False and tienda["here"] is False

    opened = await give(bridge, wire, dev, key, {"op": "project.open", "id": tienda["id"]}, n + 1)
    assert opened["ok"] and opened["opened"] and launched == [(shelf / "tienda").resolve()]

    # a path is not an id: nothing outside the list is ever opened
    refused = await give(bridge, wire, dev, key, {"op": "project.open", "id": str(shelf / "tienda")}, n + 2)
    assert not refused["ok"] and len(launched) == 1

    made = await give(bridge, wire, dev, key, {"op": "project.new", "name": "agenda", "root": "0"}, n + 3)
    assert made["ok"] and (shelf / "agenda").is_dir() and launched[-1] == shelf.resolve() / "agenda"
    for bad in ({"op": "project.new", "name": "../x"}, {"op": "project.new", "name": "ok", "root": "7"}):
        n += 10
        result = await give(bridge, wire, dev, key, bad, n)
        assert not result["ok"] and result["error"], bad
    assert len(launched) == 2


async def test_a_project_already_open_is_not_opened_twice(repo, shelf, monkeypatch):
    launched: list[Path] = []
    monkeypatch.setattr(projects, "launch", lambda root: launched.append(root))
    monkeypatch.setattr(projects, "is_open", lambda root: True)
    bridge, wire, _host = bridge_for(repo)
    dev, key, _ = paired_phone()
    listed = await give(bridge, wire, dev, key, {"op": "project.list"}, int(time.time() * 1000))
    target = listed["projects"][0]
    result = await give(bridge, wire, dev, key, {"op": "project.open", "id": target["id"]}, int(time.time() * 1000) + 1)
    assert result["ok"] and result["opened"] is False and launched == []


def test_a_session_runs_with_no_window_and_is_closed_from_the_command_line(tmp_path, monkeypatch):
    """`orq rc --background` and `orq rc stop`, with a stand-in for orq that only holds the project's lock."""
    import sys
    import textwrap

    from orq.core.lock import InstanceLock

    monkeypatch.setenv("ORQ_HOME", str(tmp_path / "home"))
    root = tmp_path / "juego"
    root.mkdir()
    holder = tmp_path / "holder.py"
    holder.write_text(textwrap.dedent(f"""
        import sys, time
        from pathlib import Path
        from orq.core.lock import InstanceLock
        lock = InstanceLock(Path(r"{paths.state_dir(root)}") / "orq.lock")
        assert lock.acquire() is None
        print("abierta", sys.argv[1:], flush=True)
        time.sleep(120)
    """), encoding="utf-8")
    monkeypatch.setattr(projects, "orq_command", lambda *args: [sys.executable, str(holder), *args])
    paths.ensure(paths.state_dir(root))

    pid = projects.background(root, ["--new"])
    assert projects.wait_open(root, 20.0)
    [(name, found, folder)] = projects.running()
    # on Windows the launcher starts Python as a child: whoever holds the lock is the session
    assert (name, folder) == ("juego", paths.state_dir(root)) and pid

    log = projects.log_file(root).read_text(encoding="utf-8")
    assert "orq rc --new" in log and "abierta ['rc', '--new']" in log       # what it would have shown, kept
    assert projects.stop(found)
    deadline = time.time() + 10
    while InstanceLock(paths.state_dir(root) / "orq.lock").holder() and time.time() < deadline:
        time.sleep(0.2)
    assert projects.running() == []
