"""The graphics card: local work waits while Unity, another reservation or another program uses it."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from conftest import fake_argv

from orq import cli
from orq.config import MaestroSpec, load_profile
from orq.core import events as E, gpu, locks, models as M
from orq.core.hub import Hub, LaunchRefused
from orq.core.maestro import MaestroSession
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler
from orq.tui import render

#: the real one (conftest replaces it in every test)
FIND_BLOCKERS = gpu.find_blockers
UNITY = gpu.Blocker("Unity", 4242, "en batch, ejecutando tests, proyecto Plataformas3D")
QWEN = AgentReq(engine="ollama", model="qwen3.8:27b", effort="low", role="investigador")


def scripted(repo) -> tuple[Hub, Scheduler, list[str]]:
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "ok"})
    notes: list[str] = []
    hub.subscribe(lambda ev: notes.append(ev.summary) if ev.kind == E.STATUS and ev.data.get("orq") else None)
    return hub, Scheduler(hub), notes


def test_unity_a_reservation_or_a_full_card_make_local_work_wait(card):
    assert gpu.can_use("orq x", 18 * 1024) == (True, "")
    card.blockers = [UNITY]
    free, why = gpu.can_use("orq x")
    assert not free and "Unity (en batch, ejecutando tests" in why
    # The person running Unity said it would stay idle: then it does not count.
    assert gpu.reserve("orq x", "prueba", 30, unity_agreed=True)[0]
    assert gpu.can_use("orq x") == (True, "")
    assert not gpu.can_use("orq y")[0]                                 # but someone else still waits for the holder
    gpu.release("orq x")
    card.blockers = []
    card.used_mb = 20000                                               # a game or another program fills the card
    free, why = gpu.can_use("orq x", 18 * 1024)
    assert not free and "quedan 4.5 GB libres" in why
    card.loaded = [("qwen3.8:27b", 16000)]                             # ...unless what fills it is our own model
    assert gpu.can_use("orq x", 18 * 1024)[0]


def test_a_reservation_belongs_to_its_holder_and_expires():
    assert gpu.reserve("estudio", "unity", 30)[0]
    ok, why = gpu.reserve("comfyui", "prueba")
    assert not ok and "reservada por estudio para unity" in why
    assert not gpu.can_use("comfyui")[0] and gpu.can_use("estudio")[0]
    assert not gpu.release("comfyui") and gpu.read_lease().holder == "estudio"     # only its holder gives it back
    assert gpu.reserve("comfyui", "prueba", force=True)[0] and gpu.read_lease().holder == "comfyui"
    gpu.reserve("comfyui", "prueba", minutes=-1, force=True)
    assert gpu.read_lease() is None                                    # past its time
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    gpu.reserve("orq x", "agente", pid=child.pid, force=True)
    assert gpu.read_lease() is None                                    # its process is gone: orq crashed mid-run


async def test_a_local_ticket_waits_for_the_card_and_starts_when_it_is_free(repo, card):
    hub, scheduler, notes = scripted(repo)
    card.blockers = [UNITY]
    hub.mailbox.create(Ticket(id="T-001", kind="research", title="mirar", author=QWEN))
    scheduler.tick()
    assert not scheduler.active and hub.mailbox.get("T-001").state == M.QUEUED
    assert any("T-001 espera la tarjeta gráfica: la tarjeta está en uso por Unity" in note for note in notes)
    # A cloud ticket is not held back by the card.
    hub.mailbox.create(Ticket(id="T-002", kind="research", title="mirar", author=AgentReq(model="opus", role="investigador")))
    scheduler.tick()
    assert "T-002" in scheduler.active and "T-001" not in scheduler.active
    card.blockers = []
    gpu.clear_cache()
    scheduler.tick()
    assert "T-001" in scheduler.active
    seen: list[str | None] = []
    hub.subscribe(lambda ev: seen.append(gpu.read_lease() and gpu.read_lease().holder) if ev.kind == E.INIT else None)
    while scheduler.active:
        await scheduler.active[next(iter(scheduler.active))]
    assert hub.mailbox.get("T-001").state == M.DONE
    assert f"orq {hub.profile.name}" in seen                            # held while it ran
    await hub.stop_all()
    assert gpu.read_lease() is None and card.unloaded == 1              # given back and emptied when it ended


async def test_a_local_maestro_says_it_is_waiting_for_the_card(repo, card):
    hub, _, _ = scripted(repo)
    card.blockers = [UNITY]
    session = MaestroSession(hub, MaestroSpec.parse("ollama:qwen3.8:27b@low"))
    try:
        await session.send("hola")
        raise AssertionError("debía esperar la tarjeta")
    except LaunchRefused as exc:
        assert "el Maestro local espera la tarjeta gráfica" in str(exc) and "F2" in str(exc)
    cloud = MaestroSession(hub, MaestroSpec.parse("claude:opus@high"), resume=False)
    await cloud.send("hola")                                            # a cloud Maestro does not need it
    await cloud.run.wait_turn()
    await cloud.close()


async def test_orq_warns_when_something_takes_the_card_while_a_local_model_works(repo, card, monkeypatch):
    monkeypatch.setenv("FAKE_SLEEP", "3")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "slow"})
    notes: list[str] = []
    hub.subscribe(lambda ev: notes.append(ev.summary) if ev.kind == E.STATUS and ev.data.get("orq") else None)
    from orq.adapters import RunSpec

    run = await hub.spawn(RunSpec(agent_id="a1", engine="ollama", model="qwen3.8:27b", cwd=repo, role="autor"), "hola")
    card.blockers = [UNITY]
    gpu.clear_cache()
    hub.gpu_watch()
    hub.gpu_watch()
    assert sum("empezó a usar la tarjeta mientras trabaja un modelo local" in note for note in notes) == 1
    await run.wait()
    await hub.stop_all()


def test_respect_can_be_turned_off_for_a_project(repo, card):
    (repo / "orq.toml").write_text("[gpu]\nrespect = false\n", encoding="utf-8")
    hub = Hub(load_profile(repo))
    card.blockers = [UNITY]
    assert hub.gpu_free("ollama") == (True, "") and hub.gpu_free("claude") == (True, "")


def test_gpu_command_for_people_and_other_sessions(repo, card, capsys):
    where = ["-C", str(repo)]
    card.blockers = [UNITY]
    assert cli.main(["gpu", *where]) == 0
    out = capsys.readouterr().out
    assert "en uso por Unity" in out and "Un modelo local esperaría" in out
    assert cli.main(["gpu", "reserve", "--by", "comfyui", "--for", "prueba de recursos", "--minutes", "60",
                     "--unity-agreed", *where]) == 0
    assert cli.main(["gpu", "reserve", "--by", "otro", *where]) == 1
    assert "ya está reservada por comfyui" in capsys.readouterr().err
    assert cli.main(["gpu", "status", "--by", "comfyui", *where]) == 0
    assert "Un modelo local podría arrancar ahora" in capsys.readouterr().out          # Unity was ceded to it
    card.loaded = [("qwen3.8:27b", 16000)]
    assert cli.main(["gpu", "release", "--by", "comfyui", "--unload", *where]) == 0
    assert "Descargados de la tarjeta: qwen3.8:27b" in capsys.readouterr().out
    card.blockers = []
    started = time.time()
    assert cli.main(["gpu", "wait", "--timeout-min", "0.1", *where]) == 0 and time.time() - started < 5
    card.blockers = [UNITY]
    assert cli.main(["gpu", "wait", "--timeout-min", "0.02", *where]) == 2


def test_comfyui_starts_only_with_a_free_card_and_holds_it_while_up(tmp_path, card, monkeypatch, capsys):
    from orq.core import comfy

    root = tmp_path / "ComfyUI"
    (root / ".venv" / "Scripts").mkdir(parents=True)
    # A stand-in server: answers /system_stats until it is killed.
    (root / "main.py").write_text(
        "import sys, http.server, json\n"
        "port = int(sys.argv[sys.argv.index('--port') + 1])\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        body = json.dumps({'system': {'comfyui_version': '0.46.0', 'python_version': '3.13'}, 'devices': []}).encode()\n"
        "        self.send_response(200); self.end_headers(); self.wfile.write(body)\n"
        "    def log_message(self, *a): pass\n"
        "http.server.HTTPServer(('127.0.0.1', port), H).serve_forever()\n", encoding="utf-8")
    monkeypatch.setattr(comfy.ComfyInfo, "python", property(lambda self: Path(sys.executable)))
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    info = comfy.ComfyInfo(root, port)
    card.blockers = [UNITY]
    ok, why = comfy.start(info)
    assert not ok and "Unity" in why and not comfy.answering(info)
    card.blockers = []
    gpu.clear_cache()
    ok, how = comfy.start(info, wait_s=30)
    try:
        assert ok and comfy.answering(info) and gpu.read_lease().holder == comfy.HOLDER
        assert not gpu.can_use("orq x")[0]                              # a local agent of orq now waits for it
        assert comfy.start(info)[0]                                     # already up: nothing to do
    finally:
        message = comfy.stop(info)
    assert "detenido" in message and gpu.read_lease() is None
    for _ in range(50):
        if not comfy.answering(info, timeout=0.2):
            break
        time.sleep(0.1)
    assert not comfy.answering(info, timeout=0.2)


def test_header_says_who_has_the_card():
    free = gpu.GpuState(used_mb=2000, total_mb=24564)
    assert render.gpu_summary(free, "orq x") == "libre (22 GB disponibles)"
    busy = gpu.GpuState(blockers=[UNITY], used_mb=2000, total_mb=24564)
    assert render.gpu_summary(busy, "orq x").startswith("ocupada: Unity (en batch")
    held = gpu.GpuState(lease=gpu.Lease(holder="comfyui", purpose="prueba"))
    assert render.gpu_summary(held, "orq x") == "reservada por comfyui para prueba"
    ours = gpu.GpuState(lease=gpu.Lease(holder="orq x", unity_agreed=True))
    assert render.gpu_summary(ours, "orq x") == "en uso por un modelo local de orq (Unity cedido)"


def test_a_request_makes_everyone_else_wait_and_reserve_wait_takes_the_card(repo, card, capsys):
    gpu.request("estudio", "unity")
    free, why = gpu.can_use("orq comfyui")
    assert not free and "estudio (para unity) pidió la tarjeta" in why
    assert gpu.can_use("estudio")[0]                                   # not for whoever asked
    assert any("estudio" in line for line in gpu.state().lines())
    gpu.withdraw("estudio")
    assert gpu.can_use("orq comfyui")[0]
    # With the card free, --wait takes it at once and leaves no request behind.
    assert cli.main(["gpu", "reserve", "--by", "estudio", "--for", "unity", "--wait", "-C", str(repo)]) == 0
    assert gpu.read_lease().holder == "estudio" and not gpu.pending_requests()


def test_a_unity_without_graphics_keeps_nobody_from_the_card_but_is_an_open_unity(repo, card, capsys, monkeypatch):
    exe = "C:/Program Files/Unity/Hub/Editor/6000.0/Editor/Unity.exe"
    running = [(1, exe, f"{exe} -batchmode -nographics -projectPath C:/p/Juego -runTests")]
    monkeypatch.setattr(gpu, "_processes", lambda: running)
    monkeypatch.setattr(gpu, "find_blockers", FIND_BLOCKERS)
    assert gpu.can_use("orq x") == (True, "") and gpu.state().blockers == []
    assert cli.main(["gpu", "-C", str(repo)]) == 0
    said = capsys.readouterr().out
    assert "Unity (en batch, ejecutando tests, proyecto Juego): sin gráficos, no usa la tarjeta" in said
    assert "podría arrancar ahora" in said and "en uso por" not in said
    assert "sin reserva" in locks._outside_holder("unity")             # the lock is of the project, not of the card
    running.append((2, exe, f"{exe} -batchmode -projectPath C:/p/Otro"))
    gpu.clear_cache()
    free, why = gpu.can_use("orq x")
    assert not free and "Otro" in why and "Juego" not in why
    running[:] = [(3, exe, f"{exe} -projectPath C:/p/Juego -NoGraphics")]          # an Editor with its window
    gpu.clear_cache()
    assert not gpu.can_use("orq x")[0] and gpu.state().idle == []
