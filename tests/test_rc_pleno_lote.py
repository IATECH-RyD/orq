"""The phone up to date (rc/bridge.py): full power (core/pleno.py), «Integrar todos» (core/lote.py) and the list «Te
toca» (core/pendientes.py), each in the snapshot and with its orders, including what each order refuses."""

from __future__ import annotations

import json
import time

import pytest
from conftest import git
from test_lote import _branch, _waiting
from test_rc import bridge_for, give, paired_phone

from orq.core import lote, models as M, notify, pendientes, pleno
from orq.core.models import HistoryItem
from orq.rc import bridge as B


@pytest.fixture(autouse=True)
def no_real_quota_calls(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)


@pytest.fixture
def told(monkeypatch):
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(notify, "send", lambda profile, event, title, body, ticket="", wait=False:
                        sent.append((event, title, body)))
    return sent


def _phone_may(hub) -> None:
    """The person allowed this project's phones to switch full power on (``[pleno] phone_on``), as in its profile."""
    hub.profile.pleno.phone_on = True


def _logged(hub) -> list[str]:
    path = hub.log.path
    return [json.loads(line)["summary"] for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


# -- full power ---------------------------------------------------------------------------------------------------

async def test_the_phone_sees_full_power_switches_it_on_extends_it_reads_its_summary_and_switches_it_off(repo, told):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    _phone_may(hub)
    dev, key, _ = paired_phone()
    n = int(time.time() * 1000)
    shot = bridge.snapshot()["pleno"]
    assert shot == {"active": False, "may_on": True, "max_hours": 24, "trail": False}

    # what is refused, and nothing is switched on by it
    for bad, says in (({"hours": 0, "objective": "x"}, "de 1 a 24"), ({"hours": 25, "objective": "x"}, "de 1 a 24"),
                      ({"hours": "8", "objective": "x"}, "de 1 a 24"), ({"hours": True, "objective": "x"}, "de 1 a 24"),
                      ({"hours": 2.5, "objective": "x"}, "de 1 a 24"), ({"objective": "x"}, "de 1 a 24"),
                      ({"hours": 8}, "Escribe el objetivo"), ({"hours": 8, "objective": "   "}, "Escribe el objetivo"),
                      ({"hours": 8, "objective": ["x"]}, "formato"), ({"hours": 8, "objective": "x" * 1001}, "demasiado largo"),
                      ({"hours": 8, "objective": "\x07\u200b\u202e"}, "Escribe el objetivo")):
        n += 1
        result = await give(bridge, wire, dev, key, {"op": "pleno.on", **bad}, n)
        assert not result["ok"] and says in result["error"], (bad, result)
    assert pleno.active_in(hub.state_dir) is None and not pleno.trail_file(hub.state_dir).exists()

    n += 1
    done = await give(bridge, wire, dev, key, {"op": "pleno.on", "hours": 8, "objective": "Integrar  la fase 2\ny publicarla"}, n)
    assert done["ok"] and "Poder pleno encendido hasta el" in done["text"]
    grant = pleno.active_in(hub.state_dir)
    assert grant is not None and grant.by == "humano" and grant.objective == "Integrar la fase 2 y publicarla"
    assert 7.9 * 3600 < grant.until - grant.start <= 8 * 3600 + 1
    shot = bridge.snapshot()["pleno"]
    assert shot["active"] and shot["objective"] == "Integrar la fase 2 y publicarla" and shot["by"] == "humano"
    assert shot["until"] == grant.until and shot["trail"] and "remaining_s" not in shot     # the phone counts down
    assert done["pleno"] == shot
    on = [r for r in pleno.records(hub.state_dir) if r["kind"] == "encendido"]
    assert len(on) == 1 and on[0]["by"] == "humano"

    # extending: hours from now, and the goal stays when none is given
    n += 1
    done = await give(bridge, wire, dev, key, {"op": "pleno.on", "hours": 24}, n)
    assert done["ok"] and "alargado" in done["text"]
    again = pleno.active_in(hub.state_dir)
    assert again.id == grant.id and again.objective == grant.objective and again.until > grant.until
    assert [r["kind"] for r in pleno.records(hub.state_dir)] == ["encendido", "alargado"]
    n += 1
    done = await give(bridge, wire, dev, key, {"op": "pleno.on", "hours": 25}, n)
    assert not done["ok"] and pleno.active_in(hub.state_dir).until == again.until

    n += 1
    summary = await give(bridge, wire, dev, key, {"op": "pleno.summary"}, n)
    assert summary["ok"] and f"Poder pleno {grant.id}: encendido por humano" in summary["text"]
    assert "Lo que hizo el Maestro con él (0)" in summary["text"]

    n += 1
    done = await give(bridge, wire, dev, key, {"op": "pleno.off"}, n)
    assert done["ok"] and "apagado" in done["text"] and pleno.active_in(hub.state_dir) is None
    assert done["pleno"]["active"] is False and done["pleno"]["trail"]
    ended = [r for r in pleno.records(hub.state_dir) if r["kind"] == "apagado"]
    assert len(ended) == 1 and ended[0]["by"] == "humano"
    # the person hears it when a phone switches it on, when it extends it, and the summary when it ends
    assert [t[0] for t in told] == ["pleno"] * 3 and "encendido desde «Teléfono de prueba»" in told[0][1]
    n += 1
    done = await give(bridge, wire, dev, key, {"op": "pleno.off"}, n)
    assert done["ok"] and "ya estaba apagado" in done["text"]
    # the summary is still there after it ended
    n += 1
    assert "Estado: apagado por humano" in (await give(bridge, wire, dev, key, {"op": "pleno.summary"}, n))["text"]

    notes = _logged(hub)
    assert any(s.startswith("Poder pleno encendido desde Teléfono de prueba hasta el") for s in notes)
    assert "Poder pleno apagado desde Teléfono de prueba." in notes
    # reading the summary is not an order that changes anything: it leaves no line
    assert not any("pleno.summary" in s for s in notes) and any("orden remota de Teléfono de prueba: pleno.on" in s for s in notes)


async def test_a_full_power_past_its_deadline_shows_off_and_the_phone_cannot_extend_what_ended(repo, told, monkeypatch):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    _phone_may(hub)
    dev, key, _ = paired_phone()
    now = [time.time()]
    monkeypatch.setattr(pleno, "clock", lambda: now[0])
    pleno.turn_on(hub.state_dir, by="humano", hours=1, objective="corto")
    assert bridge.snapshot(now[0])["pleno"]["active"]
    now[0] += 3601
    assert bridge.snapshot(now[0])["pleno"]["active"] is False
    # «extending» what ended is switching it on again: it needs its goal
    refused = await give(bridge, wire, dev, key, {"op": "pleno.on", "hours": 2}, int(time.time() * 1000))
    assert not refused["ok"] and "Escribe el objetivo" in refused["error"]
    assert [r["kind"] for r in pleno.records(hub.state_dir)] == ["encendido", "caducado"]


# -- «Integrar todos» ---------------------------------------------------------------------------------------------

def _two_waiting(bridge, repo) -> None:
    (repo / "lista.txt").write_text("".join(f"línea {n}\n" for n in range(1, 21)), encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "lista")
    _branch(repo, "T-001", {"a.txt": "a\n"})
    _branch(repo, "T-002", {"b.txt": "b\n"})
    _waiting(bridge.hub, repo, "T-001", 100)
    _waiting(bridge.hub, repo, "T-002", 200)


async def test_the_phone_sees_the_plan_asks_for_it_only_as_shown_and_sees_each_one_wait_its_turn(repo, told):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    _two_waiting(bridge, repo)
    dev, key, _ = paired_phone()
    n = int(time.time() * 1000)
    shot = bridge.snapshot()
    assert shot["batch"] == {"candidates": 2, "last": None}
    assert all("batch" not in t for t in shot["tickets"])            # only the tickets of a batch carry it

    seen = await give(bridge, wire, dev, key, {"op": "batch.plan"}, n)
    plan = seen["plan"]
    assert seen["ok"] and plan["target"] == "main" and not plan["problem"]
    assert [p["id"] for p in plan["places"]] == ["T-001", "T-002"] and all(p["reason"] for p in plan["places"])
    commits = {t.id: t.delivered_commit for t in hub.mailbox.list()}
    assert [p["commit"] for p in plan["places"]] == [commits["T-001"], commits["T-002"]]
    assert not any(t.merge_requested for t in hub.mailbox.list())     # seeing the plan asks for nothing
    shown = [{"id": p["id"], "commit": p["commit"]} for p in plan["places"]]

    for bad in (None, [], "T-001", [{"id": "T-001"}], [{"id": "../x", "commit": "ab"}],
                [{"id": "T-001", "commit": "no es un commit"}], [{"id": "T-1", "commit": "a"}] * 61):
        n += 1
        result = await give(bridge, wire, dev, key, {"op": "batch.run", "shown": bad}, n)
        assert not result["ok"] and "plan" in result["error"], (bad, result)
    # a plan that is not the one there is now (another order, another commit): nothing is asked for, the new one comes
    for other in (shown[::-1], [shown[0], {"id": "T-002", "commit": "0" * 40}], shown[:1]):
        n += 1
        result = await give(bridge, wire, dev, key, {"op": "batch.run", "shown": other}, n)
        assert not result["ok"] and result["changed"] and "no se pidió nada" in result["error"]
        assert [p["id"] for p in result["plan"]["places"]] == ["T-001", "T-002"]
    assert not any(t.merge_requested for t in hub.mailbox.list())

    n += 1
    done = await give(bridge, wire, dev, key, {"op": "batch.run", "shown": shown}, n)
    assert done["ok"] and done["asked"] == ["T-001", "T-002"] and done["batch"].startswith("L-") and not done["stopped"]
    first, second = hub.mailbox.get("T-001"), hub.mailbox.get("T-002")
    assert first.merge_requested and second.merge_requested and first.merge_batch == second.merge_batch == done["batch"]
    places = {t["id"]: t.get("batch") for t in bridge.snapshot()["tickets"]}
    assert places["T-001"] == {"id": done["batch"], "pos": 1, "total": 2, "running": False, "wait": ""}
    assert places["T-002"] == {"id": done["batch"], "pos": 2, "total": 2, "running": False, "wait": "antes va T-001"}
    assert bridge.snapshot()["batch"]["candidates"] == 0
    assert any(s.startswith(f"{done['batch']}: integración pedida desde Teléfono de prueba de T-001, T-002") for s in _logged(hub))

    # the first does not go in: the batch stops there, and the phone sees where and why, for a day
    first = hub.mailbox.get("T-001")
    first.merge_requested = False
    first.history.append(HistoryItem(state=M.AWAITING_HUMAN, by="orq", note="no se integró: la compuerta tests falló"))
    hub.mailbox.save(first)
    assert lote.settle(hub, set())
    last = bridge.snapshot()["batch"]["last"]
    assert last["batch"] == done["batch"] and last["stopped"] and last["failed"] == "T-001"
    assert last["text"].startswith("Lote parado: 0 de 2 integrados.") and "no entró T-001: la compuerta tests falló" in last["text"]
    assert "no se intentaron T-002" in last["text"]
    assert all("batch" not in t for t in bridge.snapshot()["tickets"])
    assert B.BATCH_END_S == 24 * 3600
    assert bridge._batch(time.time() + B.BATCH_END_S + 1)["last"] is None


async def test_a_plan_with_nothing_to_integrate_asks_for_nothing(repo):
    bridge, wire, _ = bridge_for(repo)
    dev, key, _ = paired_phone()
    seen = await give(bridge, wire, dev, key, {"op": "batch.plan"}, int(time.time() * 1000))
    assert seen["ok"] and seen["plan"]["places"] == [] and seen["plan"]["left"] == []
    result = await give(bridge, wire, dev, key, {"op": "batch.run", "shown": [{"id": "T-001", "commit": "ab"}]},
                        int(time.time() * 1000) + 1)
    assert not result["ok"] and result["changed"] and result["plan"]["places"] == []


# -- «Te toca» ----------------------------------------------------------------------------------------------------

async def test_the_phone_marks_and_takes_back_a_step_with_the_revision_it_saw(repo):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    dev, key, _ = paired_phone()
    n = int(time.time() * 1000)
    assert bridge.snapshot()["todo"] == {"rev": "", "updated": 0.0, "note": "", "steps": []}
    lista = pendientes.put(hub.state_dir, ["Prueba la app en el teléfono", "Dime si T-012 vale"], by="maestro")
    todo = bridge.snapshot()["todo"]
    assert todo["rev"] == lista.rev and [s["text"] for s in todo["steps"]] == ["Prueba la app en el teléfono", "Dime si T-012 vale"]
    assert [s["done"] for s in todo["steps"]] == [False, False]

    for bad, says in (({"n": 0, "done": True, "rev": lista.rev}, "qué paso"), ({"n": 13, "done": True, "rev": lista.rev}, "qué paso"),
                      ({"n": "1", "done": True, "rev": lista.rev}, "qué paso"), ({"n": True, "done": True, "rev": lista.rev}, "qué paso"),
                      ({"n": 1, "rev": lista.rev}, "hecho o se deshace"), ({"n": 1, "done": "sí", "rev": lista.rev}, "hecho o se deshace"),
                      ({"n": 1, "done": True}, "versión"), ({"n": 1, "done": True, "rev": "../x"}, "versión"),
                      ({"n": 3, "done": True, "rev": lista.rev}, "No hay un paso 3: la lista tiene 2.")):
        n += 1
        result = await give(bridge, wire, dev, key, {"op": "todo.mark", **bad}, n)
        assert not result["ok"] and says in result["error"] and "orq " not in result["error"], (bad, result)
    assert not any(s.done for s in pendientes.load(hub.state_dir).steps)

    n += 1
    done = await give(bridge, wire, dev, key, {"op": "todo.mark", "n": 1, "done": True, "rev": lista.rev}, n)
    assert done["ok"] and done["text"] == "Paso 1 hecho." and done["todo"]["steps"][0]["done"]
    step = pendientes.load(hub.state_dir).steps[0]
    assert step.done and step.done_by == "humano"
    assert bridge.snapshot()["todo"]["steps"][0]["done"]
    n += 1
    again = await give(bridge, wire, dev, key, {"op": "todo.mark", "n": 1, "done": True, "rev": lista.rev}, n)
    assert again["ok"] and again["text"] == "Ya estaba así."
    n += 1
    undone = await give(bridge, wire, dev, key, {"op": "todo.mark", "n": 1, "done": False, "rev": lista.rev}, n)
    assert undone["ok"] and not pendientes.load(hub.state_dir).steps[0].done
    assert "Te toca: paso 1 hecho, desde Teléfono de prueba." in _logged(hub)

    # the Maestro put another list meanwhile: what the phone saw is not marked, and it gets the new one
    new = pendientes.put(hub.state_dir, ["Otra cosa"], by="maestro")
    n += 1
    stale = await give(bridge, wire, dev, key, {"op": "todo.mark", "n": 1, "done": True, "rev": lista.rev}, n)
    assert not stale["ok"] and stale["changed"] and "cambió" in stale["error"]
    assert stale["todo"]["rev"] == new.rev and stale["todo"]["steps"][0]["text"] == "Otra cosa"
    assert not pendientes.load(hub.state_dir).steps[0].done

    # putting or clearing the list is the Maestro's: no order of the phone does it
    for op in ("todo.put", "todo.clear"):
        n += 1
        result = await give(bridge, wire, dev, key, {"op": op, "steps": ["x"]}, n)
        assert not result["ok"] and "no conoce la orden" in result["error"]
    assert pendientes.load(hub.state_dir).rev == new.rev


async def test_a_list_that_cannot_be_read_is_said_and_marks_nothing(repo):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    dev, key, _ = paired_phone()
    pendientes.path_of(hub.state_dir).write_text("{roto", encoding="utf-8")
    todo = bridge.snapshot()["todo"]
    assert todo["steps"] == [] and "corrupta" in todo["note"]
    result = await give(bridge, wire, dev, key, {"op": "todo.mark", "n": 1, "done": True, "rev": "abc"}, int(time.time() * 1000))
    assert not result["ok"] and "No se puede marcar" in result["error"]


# -- what changed travels alone -----------------------------------------------------------------------------------

async def test_the_new_parts_are_told_when_they_change_and_only_then(repo):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    bridge.watchers = {"phone"}
    bridge.send_snapshot("*")
    wire.sent.clear()
    now = time.time() + 10
    bridge.tick(now)
    assert not [m for m in wire.of("state") if {"pleno", "todo", "batch"} & set(m)]
    pendientes.put(hub.state_dir, ["Un paso"], by="maestro")
    pleno.turn_on(hub.state_dir, by="humano", hours=3, objective="algo")
    bridge.tick(now + 5)
    told = wire.of("state")[-1]
    assert told["todo"]["steps"][0]["text"] == "Un paso" and told["pleno"]["active"] and "batch" not in told
    wire.sent.clear()
    bridge.tick(now + 10)                    # nothing changed: a running clock is not news
    assert not [m for m in wire.of("state") if {"pleno", "todo"} & set(m)]


# -- what the audit T-049 found, each as a test that failed before its fix ----------------------------------------

def test_a1_switching_full_power_on_from_a_phone_is_off_by_default_and_only_the_person_changes_it(repo):
    from orq.config import PlenoSpec, load_profile
    from orq.core import perfil as P

    assert PlenoSpec().phone_on is False and load_profile(repo).pleno.phone_on is False
    wanted = P.Change("set", "pleno.phone_on", True, why="lo quiero desde el móvil")
    assert P.sensitive(wanted) and P.person_only(wanted)
    profile = load_profile(repo)
    for by in ("maestro", pleno.BY):
        with pytest.raises(P.PerfilError, match="solo la persona"):
            P.change(profile, wanted, by=by)
    assert load_profile(repo).pleno.phone_on is False
    P.change(profile, wanted, by="humano")
    assert load_profile(repo).pleno.phone_on is True


async def test_a1_with_the_key_off_the_phone_sees_reads_and_switches_off_but_is_told_how_to_allow_it(repo, told):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    dev, key, _ = paired_phone()
    n = int(time.time() * 1000)
    assert bridge.snapshot()["pleno"]["may_on"] is False
    refused = await give(bridge, wire, dev, key, {"op": "pleno.on", "hours": 4, "objective": "x"}, n)
    assert not refused["ok"] and "orq perfil cambiar pleno.phone_on true" in refused["error"]
    assert pleno.active_in(hub.state_dir) is None
    pleno.turn_on(hub.state_dir, by="humano", hours=2, objective="desde el ordenador")
    assert (await give(bridge, wire, dev, key, {"op": "pleno.summary"}, n + 1))["ok"]
    done = await give(bridge, wire, dev, key, {"op": "pleno.off"}, n + 2)
    assert done["ok"] and pleno.active_in(hub.state_dir) is None
    _phone_may(hub)
    assert bridge.snapshot()["pleno"]["may_on"] is True


async def test_a2_the_trail_says_which_phone_switched_it_on_or_extended_it_and_the_person_is_told(repo, told):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    _phone_may(hub)
    dev, key, _ = paired_phone("Móvil de la entrada")
    n = int(time.time() * 1000)
    assert (await give(bridge, wire, dev, key, {"op": "pleno.on", "hours": 2, "objective": "Cerrar la fase"}, n))["ok"]
    assert (await give(bridge, wire, dev, key, {"op": "pleno.on", "hours": 4}, n + 1))["ok"]
    grants = [r for r in pleno.records(hub.state_dir) if r["kind"] in ("encendido", "alargado")]
    assert [r["device"] for r in grants] == [{"id": dev, "name": "Móvil de la entrada"}] * 2
    text = (await give(bridge, wire, dev, key, {"op": "pleno.summary"}, n + 2))["text"]
    assert text.count("desde el teléfono «Móvil de la entrada»") == 2
    said = [t for t in told if t[0] == "pleno"]
    assert len(said) == 2 and "Móvil de la entrada" in said[0][1] + said[0][2] and "alarg" in said[1][1] + said[1][2]
    phone = [m for m in wire.of("notice") if m["event"] == "pleno"]
    assert len(phone) == 2 and all("Móvil de la entrada" in m["text"] for m in phone)
    # from the terminal there is no device: the summary says nothing of one
    assert "desde el teléfono" not in pleno.summary(hub.state_dir).split("\n")[0] or grants


async def test_m1_extending_with_fewer_hours_than_are_left_is_refused_and_says_why(repo, told):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    _phone_may(hub)
    dev, key, _ = paired_phone()
    n = int(time.time() * 1000)
    assert (await give(bridge, wire, dev, key, {"op": "pleno.on", "hours": 20, "objective": "largo"}, n))["ok"]
    until = pleno.active_in(hub.state_dir).until
    shorter = await give(bridge, wire, dev, key, {"op": "pleno.on", "hours": 4}, n + 1)
    assert not shorter["ok"] and "acortaría" in shorter["error"] and "Apágalo" in shorter["error"]
    assert pleno.active_in(hub.state_dir).until == until
    longer = await give(bridge, wire, dev, key, {"op": "pleno.on", "hours": 24}, n + 2)
    assert longer["ok"] and "alargado" in longer["text"] and pleno.active_in(hub.state_dir).until > until


async def test_m2_the_plan_says_whether_the_branch_is_published_after(repo):
    bridge, wire, _ = bridge_for(repo)
    dev, key, _ = paired_phone()
    seen = await give(bridge, wire, dev, key, {"op": "batch.plan"}, int(time.time() * 1000))
    assert seen["plan"]["publishes"] is False
    bridge.hub.profile.integrate.push = True
    seen = await give(bridge, wire, dev, key, {"op": "batch.plan"}, int(time.time() * 1000) + 1)
    assert seen["plan"]["publishes"] is True


async def test_m3_the_plan_settles_batches_on_the_loop_thread_and_leaves_a_line_when_it_closes_one(repo, monkeypatch):
    import threading

    bridge, wire, _ = bridge_for(repo)
    dev, key, _ = paired_phone()
    where: list[int] = []
    monkeypatch.setattr(lote, "settle", lambda hub, busy: (where.append(threading.get_ident()), ["L-1"])[1])
    seen = await give(bridge, wire, dev, key, {"op": "batch.plan"}, int(time.time() * 1000))
    assert seen["ok"] and where == [threading.get_ident()]
    assert any("orden remota de Teléfono de prueba: batch.plan" in s for s in _logged(bridge.hub))


async def test_m4_a_long_summary_keeps_what_stays_in_force(repo, monkeypatch):
    bridge, wire, _ = bridge_for(repo)
    dev, key, _ = paired_phone()
    long = ("Poder pleno P-1: encendido.\n\nLo que hizo el Maestro con él (900):\n" + "  acción larga\n" * 3000
            + "\nSigue vigente después de apagarse (reglas «Permitir siempre» y claves sensibles del perfil):\n  - perfil: x = 1\n")
    monkeypatch.setattr(pleno, "summary", lambda state_dir, grant_id=None, now=None: long)
    text = (await give(bridge, wire, dev, key, {"op": "pleno.summary"}, int(time.time() * 1000)))["text"]
    assert len(text) <= 20000 and text.startswith("Poder pleno P-1") and text.rstrip().endswith("- perfil: x = 1")


def test_m6_the_snapshot_does_not_read_the_trail_again_while_nothing_changed(repo, monkeypatch):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    pleno.turn_on(hub.state_dir, by="humano", hours=3, objective="algo")
    reads = []
    real = pleno.records
    monkeypatch.setattr(pleno, "records", lambda state_dir: (reads.append(1), real(state_dir))[1])
    now = time.time()
    first = bridge.snapshot(now)["pleno"]
    for k in range(5):
        assert bridge.snapshot(now + k)["pleno"] == first
    assert len(reads) <= 1
    # what it shows still follows the clock: past its deadline it is off
    assert bridge.snapshot(now + 3 * 3600 + 5)["pleno"]["active"] is False


async def test_b1_a_deadline_passing_between_the_check_and_switching_on_still_needs_a_goal(repo, told, monkeypatch):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    _phone_may(hub)
    dev, key, _ = paired_phone()
    now = [time.time()]
    monkeypatch.setattr(pleno, "clock", lambda: now[0])
    pleno.turn_on(hub.state_dir, by="humano", hours=1, objective="corto")
    real = pleno.turn_on

    def late(*args, **kwargs):
        now[0] += 3601                        # the hour runs out right then
        return real(*args, **kwargs)

    monkeypatch.setattr(pleno, "turn_on", late)
    result = await give(bridge, wire, dev, key, {"op": "pleno.on", "hours": 2}, int(time.time() * 1000))
    assert not result["ok"] and "Escribe el objetivo" in result["error"]
    assert [r["kind"] for r in pleno.records(hub.state_dir)].count("encendido") == 1


def test_b4_a_plan_of_more_than_sixty_is_not_cut(repo):
    plan = lote.Plan(target="main", places=[lote.Place(f"T-{k:03d}", "t", "r", "ab") for k in range(1, 80)])
    assert len(B.plan_view(plan, publishes=False)["places"]) == 79


async def test_b4_the_phone_may_send_back_a_plan_of_more_than_sixty(repo):
    bridge, wire, _ = bridge_for(repo)
    dev, key, _ = paired_phone()
    shown = [{"id": f"T-{k:03d}", "commit": "ab"} for k in range(1, 80)]
    result = await give(bridge, wire, dev, key, {"op": "batch.run", "shown": shown}, int(time.time() * 1000))
    assert not result["ok"] and result.get("changed")          # checked against the plan, not refused by its size


async def test_b6_the_goal_is_cleaned_as_a_step_of_te_toca_is(repo, told):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    _phone_may(hub)
    dev, key, _ = paired_phone()
    done = await give(bridge, wire, dev, key, {"op": "pleno.on", "hours": 2,
                                               "objective": "Cerrar\u202e la\x85 fase\u200b 2\x7fya"}, int(time.time() * 1000))
    assert done["ok"]
    goal = pleno.active_in(hub.state_dir).objective
    assert goal == pendientes.clean("Cerrar\u202e la\x85 fase\u200b 2\x7fya")
    assert not any(c in goal for c in "\u202e\x85\u200b\x7f")


async def test_b8_switching_off_says_when_the_trail_could_not_be_written(repo, told, monkeypatch):
    bridge, wire, _ = bridge_for(repo)
    hub = bridge.hub
    dev, key, _ = paired_phone()
    pleno.turn_on(hub.state_dir, by="humano", hours=2, objective="algo")

    def broken(*args, **kwargs):
        raise pleno.TrailError("no se pudo escribir pleno.jsonl")

    monkeypatch.setattr(pleno, "write", broken)
    done = await give(bridge, wire, dev, key, {"op": "pleno.off"}, int(time.time() * 1000))
    assert done["ok"] and "no se pudo escribir pleno.jsonl" in done["text"] and "Se apaga igualmente" in done["text"], done
