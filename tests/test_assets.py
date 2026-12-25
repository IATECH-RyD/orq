"""Asset tickets: orq, not the models, decides when ComfyUI may use the card, runs it and frees it."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from conftest import fake_argv

from orq import cli
from orq.config import load_profile
from orq.core import comfy, events as E, gpu, models as M
from orq.core.hub import Hub
from orq.core.maestro import build_instructions
from orq.core.models import AssetSpec, ReviewReq, Ticket
from orq.core.scheduler import Scheduler

UNITY = gpu.Blocker("Unity", 4242, "en batch, proyecto Plataformas3D")

FAKE_JOB = r'''
import json, sys
from pathlib import Path
job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
out = Path(job["out_dir"])
mode = job.get("negative") or "ok"
if job.get("prompt") == "pide la tarjeta":
    from orq.core import gpu
    gpu.request("estudio", "unity")
print("PASO textura 1 de 1", flush=True)
if mode == "falla":
    print("RESULTADO " + json.dumps({"ok": False, "error": "faltan modelos en ComfyUI/models"}), flush=True)
    sys.exit(1)
(out / "imagen_recibida.txt").write_text(str(job.get("image")), encoding="utf-8")
(out / "semilla.txt").write_text(str(job.get("seed")), encoding="utf-8")
if job["type"] == "concept":
    for i in (1, 2):
        (out / f"{job['name']}_concepto_{i:02d}.png").write_bytes(b"png")
for s in ("BC", "N", "MS"):
    (out / f"{job['name']}_v01_{s}.png").write_bytes(b"png")
(out / f"{job['name']}_v01_mosaico.jpg").write_bytes(b"jpg")
result = {"ok": True, "type": job["type"], "name": job["name"], "generator": "sdxl-base-1.0",
          "variants": [{"variant": "v01", "files": [f"{job['name']}_v01_{s}.png" for s in ("BC", "N", "MS")],
                        "seam": {"x": 1.02, "y": 0.98}}],
          "review_images": [f"{job['name']}_v01_mosaico.jpg"], "total_seconds": 7.1, "vram_peak_mb": 9100,
          "notes": ["Normal y MS calculados del color."]}
(out / "resultado.json").write_text(json.dumps(result), encoding="utf-8")
print("RESULTADO " + json.dumps(result), flush=True)
'''

APPROVE = json.dumps({"verdict": "APPROVE", "summary": "Piedra fría sin costura visible.", "best": "T_Env_Stone_v01_mosaico.jpg",
                      "items": [{"file": "T_Env_Stone_v01_mosaico.jpg", "usable": True, "reason": "repite sin costura"}]})


@pytest.fixture
def staged(repo, tmp_path, monkeypatch):
    """A hub whose ComfyUI and asset job are scripted, and a record of what orq did with the server."""
    script = tmp_path / "trabajo_falso.py"
    script.write_text(FAKE_JOB, encoding="utf-8")
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "verdict"})
    scheduler = Scheduler(hub)
    calls: list[str] = []
    server = {"up": False}

    def start(info):                    # like comfy.start: a server that already answers is left alone
        calls.append("start")
        if server["up"]:
            return True, "ComfyUI ya responde"
        free, why = gpu.can_use(comfy.HOLDER)
        if not free:
            return False, why
        gpu.reserve(comfy.HOLDER, "servidor de ComfyUI", pid=gpu.own_pid())
        server["up"] = True
        return True, "ComfyUI en marcha"

    def stop(info):
        calls.append("stop")
        server["up"] = False
        gpu.release(comfy.HOLDER)
        return "ComfyUI detenido; la tarjeta queda libre"

    scheduler.comfy_starter, scheduler.comfy_stopper = start, stop
    scheduler.asset_argv = lambda job_file: [sys.executable, str(script), str(job_file)]
    notes: list[str] = []
    hub.subscribe(lambda ev: notes.append(ev.summary) if ev.kind == E.STATUS and ev.data.get("orq") else None)
    return hub, scheduler, calls, notes


def texture_ticket(ticket_id="T-001", negative="", reviews=True) -> Ticket:
    return Ticket(id=ticket_id, kind="asset", title="Piedra de muro",
                  asset=AssetSpec(type="texture", name="T_Env_Stone", prompt="cold grey cathedral stone wall",
                                  negative=negative, variants=1),
                  acceptance_criteria=["sin negro puro ni violeta"],
                  reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high", role="revisor de arte")] if reviews else [],
                  created_by="maestro")


async def run_all(scheduler: Scheduler) -> None:
    while scheduler.active:
        await scheduler.active[next(iter(scheduler.active))]


async def test_an_asset_waits_for_the_card_then_orq_runs_comfyui_and_frees_it(staged, card):
    hub, scheduler, calls, notes = staged
    card.blockers = [UNITY]
    hub.mailbox.create(texture_ticket())
    scheduler.tick()
    assert not scheduler.active and calls == [] and hub.mailbox.get("T-001").state == M.QUEUED
    assert any("T-001 espera la tarjeta gráfica" in note and "Unity" in note for note in notes)

    card.blockers = []
    gpu.clear_cache()
    scheduler.tick()
    await run_all(scheduler)
    ticket = hub.mailbox.get("T-001")
    assert ticket.state == M.AWAITING_HUMAN, ticket.history[-1].note
    assert [h.state for h in ticket.history][1:] == [M.PREPARING, M.AUTHORING, M.REVIEW, M.AWAITING_HUMAN]
    assert calls == ["start", "stop"] and gpu.read_lease() is None          # the card is given back at once
    delivery = Path(ticket.delivery)
    assert delivery.name == "ENTREGA.md" and "salto en la costura 1.02" in delivery.read_text(encoding="utf-8")
    assert (delivery.parent / "T_Env_Stone_v01_BC.png").exists()
    verdict = ticket.verdicts[0]
    assert verdict["verdict"] == "APPROVE" and verdict["independence"].startswith("comprobada: generó sdxl-base-1.0")
    assert "Mejor variante" in Path(verdict["report"]).read_text(encoding="utf-8")
    # The generation shows in the fleet as a job of the ticket, with the lab that made it.
    job = next(v for v in hub.fleet.agents.values() if v.engine == "comfy")
    assert job.ticket_id == "T-001" and job.model == "sdxl-base-1.0" and job.lab == "stability"
    await hub.stop_all()


async def test_if_the_card_is_taken_while_starting_the_asset_goes_back_to_wait(staged, card):
    hub, scheduler, calls, _ = staged
    hub.mailbox.create(texture_ticket(reviews=False))
    gpu.reserve("estudio", "unity")                          # someone takes it between the check and the start
    scheduler._card_free_for_assets = lambda: (True, "")
    scheduler.tick()
    await run_all(scheduler)
    assert hub.mailbox.get("T-001").state == M.WAITING_LOCK and calls == ["start"]
    del scheduler._card_free_for_assets
    gpu.release("estudio")
    scheduler.tick()                                           # free again: back to the queue, then it runs
    assert hub.mailbox.get("T-001").state == M.QUEUED
    scheduler.tick()
    await run_all(scheduler)
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN and calls[-1] == "stop"


async def test_two_assets_share_one_server_and_run_one_after_the_other(staged):
    hub, scheduler, calls, _ = staged
    hub.mailbox.create(texture_ticket("T-001", reviews=False))
    hub.mailbox.create(texture_ticket("T-002", reviews=False))
    scheduler.tick()
    assert list(scheduler.active) == ["T-001"]                 # one generation at a time
    await run_all(scheduler)
    assert calls == ["start"]                                  # T-002 waits: the server stays up for it
    scheduler.tick()
    await run_all(scheduler)
    assert calls == ["start", "start", "stop"] and gpu.read_lease() is None
    assert {hub.mailbox.get(t).state for t in ("T-001", "T-002")} == {M.AWAITING_HUMAN}


async def test_in_a_batch_the_next_asset_generates_while_the_last_is_reviewed(staged, monkeypatch):
    hub, scheduler, calls, _ = staged
    monkeypatch.setenv("FAKE_SLEEP", "2")
    hub.argv_factory = fake_argv({"*": "verdict"})
    hub.mailbox.create(texture_ticket("T-001"))
    hub.mailbox.create(texture_ticket("T-002"))
    await scheduler._guard("T-001")
    assert hub.mailbox.get("T-001").state == M.REVIEW and scheduler.background      # its review goes on
    await scheduler._guard("T-002")
    assert calls == ["start", "start", "stop"] and gpu.read_lease() is None       # card freed after the last generation
    await scheduler.drain()
    assert {hub.mailbox.get(t).state for t in ("T-001", "T-002")} == {M.AWAITING_HUMAN}
    assert all(hub.mailbox.get(t).verdicts for t in ("T-001", "T-002"))
    await hub.stop_all()


async def test_if_unity_starts_mid_batch_the_server_stops_and_the_rest_waits(staged, card):
    hub, scheduler, calls, notes = staged
    hub.mailbox.create(texture_ticket("T-001", reviews=False))
    hub.mailbox.create(texture_ticket("T-002", reviews=False))
    await scheduler._guard("T-001")
    assert calls == ["start"] and hub.mailbox.get("T-001").state == M.AWAITING_HUMAN   # up for the next one
    card.blockers = [UNITY]                                     # Unity starts between two tickets of the batch
    gpu.clear_cache()
    await scheduler._guard("T-002")
    assert hub.mailbox.get("T-002").state == M.WAITING_LOCK and calls == ["start", "start", "stop"]
    assert gpu.read_lease() is None and any("Unity" in note and "detenido" in note for note in notes)


async def test_a_failed_generation_fails_the_ticket_and_still_frees_the_card(staged):
    hub, scheduler, calls, _ = staged
    hub.mailbox.create(texture_ticket(negative="falla"))
    scheduler.tick()
    await run_all(scheduler)
    ticket = hub.mailbox.get("T-001")
    assert ticket.state == M.FAILED and "faltan modelos" in ticket.result_summary
    assert calls == ["start", "stop"] and gpu.read_lease() is None


def test_creating_asset_tickets_from_the_command_line(repo, capsys, monkeypatch):
    from orq.core import catalog

    monkeypatch.setattr(catalog, "ollama_choices", lambda: [])     # never what this computer's Ollama has installed
    where = ["-C", str(repo)]
    assert cli.main(["ticket", "new", "--kind", "asset", "--title", "Columna", "--asset-type", "prop",
                     "--name", "SM_Env_Column_A", "--image", "concepto.png", "--faces", "3000", "--height", "4",
                     "--review", "claude:opus@high", *where]) == 0
    ticket = Hub(load_profile(repo)).mailbox.get("T-001")
    assert ticket.asset.type == "prop" and ticket.asset.faces == 3000 and ticket.asset.variants == 1
    assert ticket.author is None and ticket.reviews[0].model == "opus"
    # The reviewer must come from another lab than the model that generates: Z-Image is Alibaba's, like Qwen.
    with pytest.raises(SystemExit) as refused:
        cli.main(["ticket", "new", "--kind", "asset", "--title", "x", "--asset-type", "concept", "--name", "C",
                  "--prompt", "a column", "--review", "ollama:qwen3.8:27b@low", *where])
    assert "mismo laboratorio" in str(refused.value)
    with pytest.raises(SystemExit) as missing:
        cli.main(["ticket", "new", "--kind", "asset", "--title", "x", "--asset-type", "texture", "--name", "T", *where])
    assert "--prompt" in str(missing.value)
    assert cli.main(["ticket", "new", "--kind", "asset", "--title", "Cornisa", "--asset-type", "trim",
                     "--name", "T_Env_Cornice_01", "--prompt", "gothic cornice", "--luminance", "0.22", *where]) == 0
    trim = Hub(load_profile(repo)).mailbox.get("T-002").asset
    assert trim.type == "trim" and trim.size == 2048 and trim.luminance == 0.22 and trim.generator == "sdxl-base-1.0"
    assert cli.main(["ticket", "new", "--kind", "asset", "--title", "Columna", "--asset-type", "prop", "--name", "SM_X",
                     "--image", "c.png", "--segmenter", "adaptive", *where]) == 0
    assert Hub(load_profile(repo)).mailbox.get("T-003").asset.segmenter == "adaptive"
    with pytest.raises(SystemExit) as no_agent:
        cli.main(["ticket", "new", "--kind", "research", "--title", "x", *where])
    assert "--agent" in str(no_agent.value)


def test_the_maestro_is_told_never_to_touch_the_card_itself(repo):
    (repo / "orq.toml").write_text("[comfy]\nport = 8188\n", encoding="utf-8")
    text = build_instructions(load_profile(repo))
    assert "--asset-type texture" in text and "La tarjeta gráfica es de Unity primero" in text
    assert "Nunca arranques ComfyUI ni Ollama" in text and "`orq gpu`" in text


def test_orq_installs_its_comfyui_nodes(tmp_path):
    root = tmp_path / "ComfyUI"
    (root / "custom_nodes").mkdir(parents=True)
    info = comfy.ComfyInfo(root)
    assert comfy.install_nodes(info) == ["orq_seamless/__init__.py"]
    assert "OrqSeamlessModel" in (root / "custom_nodes" / "orq_seamless" / "__init__.py").read_text(encoding="utf-8")
    assert comfy.install_nodes(info) == []                     # already there and up to date


REJECT = json.dumps({"verdict": "REQUEST_CHANGES", "summary": "Torre hueca: no es un pilar macizo.", "best": "",
                     "items": [{"file": "x.png", "usable": False, "reason": "hueca"}]})


async def test_a_rejected_asset_is_generated_again_with_another_seed_once(staged, monkeypatch):
    hub, scheduler, calls, _ = staged
    monkeypatch.setenv("FAKE_VERDICT", REJECT)
    hub.mailbox.create(texture_ticket())
    await scheduler._guard("T-001")
    await scheduler.drain()
    ticket = hub.mailbox.get("T-001")
    assert ticket.state == M.QUEUED and ticket.round == 1 and "intento 2" in ticket.history[-1].note
    first = Path(hub.profile.state_dir) / "deliveries" / "T-001"
    assert (first / "semilla.txt").read_text() == "7"
    await scheduler._guard("T-001")
    await scheduler.drain()
    ticket = hub.mailbox.get("T-001")
    assert ticket.state == M.AWAITING_HUMAN and len(ticket.verdicts) == 2      # a second rejection goes to the person
    assert (first / "intento-2" / "semilla.txt").read_text() == "1007"           # the first attempt is kept
    await hub.stop_all()


async def test_a_prop_starts_from_the_concept_its_reviewer_picked(staged, monkeypatch):
    hub, scheduler, calls, notes = staged
    monkeypatch.setenv("FAKE_VERDICT", APPROVE.replace("T_Env_Stone_v01_mosaico.jpg", "SM_Pilar_concepto_02.png"))
    review = [ReviewReq(engine="agy", model="gemini-4-neon-high", role="revisor de arte")]
    hub.mailbox.create(Ticket(id="T-001", kind="asset", title="Concepto", created_by="maestro", reviews=review,
                              asset=AssetSpec(type="concept", name="SM_Pilar", prompt="solid stone pillar")))
    hub.mailbox.create(Ticket(id="T-002", kind="asset", title="Pilar", created_by="maestro",
                              asset=AssetSpec(type="prop", name="SM_Pilar", prompt="pillar", image="ticket:T-001")))
    scheduler.tick()
    assert list(scheduler.active) == ["T-001"]
    await run_all(scheduler)
    scheduler.tick()                                   # the concept is still being reviewed: the prop waits
    assert "T-002" not in scheduler.active and any("T-002 espera al concepto de T-001" in n for n in notes)
    await scheduler.drain()
    scheduler.tick()
    await run_all(scheduler)
    got = (Path(hub.profile.state_dir) / "deliveries" / "T-002" / "imagen_recibida.txt").read_text(encoding="utf-8")
    assert got.endswith("SM_Pilar_concepto_02.png") and "T-001" in got
    await hub.stop_all()


async def test_a_prop_fails_when_its_concept_was_rejected(staged, monkeypatch):
    hub, scheduler, *_ = staged
    monkeypatch.setenv("FAKE_VERDICT", REJECT)
    review = [ReviewReq(engine="agy", model="gemini-4-neon-high", role="revisor de arte")]
    hub.mailbox.create(Ticket(id="T-001", kind="asset", title="Concepto", created_by="maestro", reviews=review,
                              asset=AssetSpec(type="concept", name="SM_Pilar", prompt="pillar", retries=0)))
    hub.mailbox.create(Ticket(id="T-002", kind="asset", title="Pilar", created_by="maestro",
                              asset=AssetSpec(type="prop", name="SM_Pilar", prompt="pillar", image="ticket:T-001")))
    await scheduler._guard("T-001")
    await scheduler.drain()
    scheduler.tick()
    ticket = hub.mailbox.get("T-002")
    assert ticket.state == M.FAILED and "rechazó los conceptos de T-001" in ticket.history[-1].note
    await hub.stop_all()


def _prop(ticket_id: str, **extra) -> Ticket:
    return Ticket(id=ticket_id, kind="asset", title="Pilar", created_by="maestro",
                  asset=AssetSpec(type="prop", name="SM_Pilar", prompt="pillar", image="ticket:T-001"), **extra)


def test_an_asset_that_waits_for_another_ticket_keeps_no_server_up(repo):
    profile = load_profile(repo)
    hub = Hub(profile)
    box = hub.mailbox
    concept = texture_ticket("T-001")
    box.create(concept)

    def waiting(**kw) -> bool:
        return comfy.other_requests_waiting(box, "T-009", profile, **kw)

    def concept_is(state: str, verdict: str = "") -> None:
        now = box.get("T-001")
        now.state = state
        now.verdicts = [{"mode": "asset", "verdict": verdict}] if verdict else []
        box.save(now)

    concept_is(M.REVIEW)
    box.create(_prop("T-002"))
    assert not waiting()                                    # its concept is still being reviewed
    assert waiting(blocked_too=True)
    concept_is(M.AWAITING_HUMAN, "REJECT")                  # it will never generate
    assert not waiting()
    concept_is(M.AWAITING_HUMAN, "APPROVE")
    assert waiting()

    # --despues-de: nothing of it starts until what it names is resolved
    box.create(Ticket(id="T-003", title="antes", kind="research", created_by="maestro"))
    now = box.get("T-002")
    now.after = ["T-003"]
    box.save(now)
    assert not waiting()
    before = box.get("T-003")
    before.state = M.DONE
    box.save(before)
    assert waiting()


def test_what_starts_from_the_concept_just_made_keeps_the_server_up_unless_it_is_reviewed(repo):
    profile = load_profile(repo)
    box = Hub(profile).mailbox
    concept = texture_ticket("T-001", reviews=False)
    concept.state = M.AUTHORING
    box.create(concept)
    box.create(_prop("T-002"))
    assert comfy.other_requests_waiting(box, "T-001", profile, made=True)       # it can go on at once
    assert not comfy.other_requests_waiting(box, "T-001", profile)              # it failed: it never will
    reviewed = box.get("T-001")
    reviewed.reviews = texture_ticket().reviews
    box.save(reviewed)
    assert not comfy.other_requests_waiting(box, "T-001", profile, made=True)


async def test_the_server_stops_while_the_concept_a_queued_prop_waits_for_is_reviewed(staged):
    hub, scheduler, calls, _ = staged
    hub.mailbox.create(texture_ticket("T-001"))
    hub.mailbox.create(_prop("T-002"))
    scheduler.tick()
    await run_all(scheduler)
    assert calls == ["start", "stop"] and gpu.read_lease() is None
    await scheduler.drain()
    await hub.stop_all()


async def test_when_another_session_asks_for_the_card_comfyui_lets_go_after_the_current_piece(staged):
    hub, scheduler, calls, notes = staged
    hub.mailbox.create(texture_ticket("T-001", reviews=False))
    hub.mailbox.create(texture_ticket("T-002", reviews=False))
    first = texture_ticket("T-001", reviews=False)
    first.asset.prompt = "pide la tarjeta"             # the game asks for the card while T-001 is generating
    hub.mailbox.save(first)
    await scheduler._guard("T-001")
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN
    assert calls == ["start", "stop"] and gpu.read_lease() is None
    scheduler.tick()                                   # the rest of the batch waits for them
    assert not scheduler.active and any("pidió la tarjeta" in n for n in notes)
    gpu.withdraw("estudio")
    scheduler.tick()
    await run_all(scheduler)
    assert hub.mailbox.get("T-002").state == M.AWAITING_HUMAN


def test_orq_work_runs_the_queue_until_it_is_empty(repo, monkeypatch, capsys):
    monkeypatch.setattr(Hub, "argv_factory", fake_argv({"*": "ok"}), raising=False)
    where = ["-C", str(repo)]
    assert cli.main(["ticket", "new", "--kind", "research", "--title", "Lee el GDD", "--agent", "claude:sonnet@low",
                     *where]) == 0
    assert cli.main(["work", "--until-empty", *where]) == 0
    out = capsys.readouterr().out
    assert "Cola vacía" in out


async def test_an_unattended_restart_resumes_reviews_and_regenerates_the_rest(staged):
    hub, scheduler, calls, _ = staged
    hub.mailbox.create(texture_ticket("T-001"))
    hub.mailbox.create(texture_ticket("T-002"))
    await scheduler._guard("T-001")                        # generated; its review is cut by a restart
    for task in list(scheduler.background):
        task.cancel()
    hub.mailbox.transition("T-002", M.PREPARING, "arranca")  # cut while starting to generate
    fresh = Scheduler(hub)
    interrupted = fresh.reconcile()
    assert set(interrupted) == {"T-001", "T-002"}
    assert set(fresh.resume_assets(interrupted)) == {"T-001", "T-002"}
    assert hub.mailbox.get("T-001").state == M.REVIEW and fresh.background
    assert hub.mailbox.get("T-002").state == M.QUEUED
    await fresh.drain()
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN and hub.mailbox.get("T-001").verdicts
    await hub.stop_all()
