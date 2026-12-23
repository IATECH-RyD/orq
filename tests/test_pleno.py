"""Full power («poder pleno», core/pleno.py): for at most 24 hours the Maestro may do with orq what the person may,
except switching it on, extending it or changing its goal. Every test injects the clock (``pleno.clock``)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from conftest import git
from orq import cli
from orq.config import load_profile
from orq.core import autopilot, caller, eventos, models as M, notify, pleno
from orq.core.mailbox import DecisionStore
from orq.core.models import Decision
from test_integrate import _approved, _deliver, _reviewed

H = 3600.0


@pytest.fixture
def clock(monkeypatch):
    """The clock every check reads: ``clock[0]`` is now."""
    now = [time.time()]
    monkeypatch.setattr(pleno, "clock", lambda: now[0])
    return now


@pytest.fixture
def told(monkeypatch):
    """What [notify] was asked to send: (event, title, text)."""
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(notify, "send", lambda profile, event, title, body, ticket="", wait=False:
                        sent.append((event, title, body)))
    return sent


def run(*args: str) -> tuple[int, str]:
    """``orq <args>``: its exit code and what it said (a SystemExit's text counts as code 1)."""
    try:
        return cli.main(list(args)), ""
    except SystemExit as exc:
        return (exc.code if isinstance(exc.code, int) else 1), str(exc.code)


def person(monkeypatch) -> None:
    for key in ("ORQ_MODE", "ORQ_ROLE"):
        monkeypatch.delenv(key, raising=False)


def maestro(monkeypatch) -> None:
    monkeypatch.setenv("ORQ_MODE", "maestro")


def agent(monkeypatch) -> None:
    monkeypatch.setenv("ORQ_MODE", "author")
    monkeypatch.setenv("ORQ_ROLE", "autor")


def on(repo: Path, monkeypatch, *extra: str) -> pleno.Grant:
    person(monkeypatch)
    assert cli.main(["piloto", "pleno", *extra, "-C", str(repo)]) == 0
    grant = pleno.active_of(load_profile(repo))
    assert grant is not None
    return grant


def actions(repo: Path) -> list[dict]:
    return [r for r in pleno.records(load_profile(repo).state_dir) if r.get("kind") == "accion"]


# -- 1. switching it on is the person's; 24 hours at most; a state the trail does not back is not active ----------

def test_only_the_person_switches_it_on_extends_it_or_changes_its_goal(repo, monkeypatch, capsys, clock):
    for who in (maestro, agent):
        who(monkeypatch)
        assert cli.main(["piloto", "pleno", "-C", str(repo)]) == 2
        assert "de la persona" in capsys.readouterr().err
    assert pleno.active_of(load_profile(repo)) is None
    grant = on(repo, monkeypatch, "--objetivo", "cerrar la cola")
    assert grant.until - grant.start == pytest.approx(pleno.DEFAULT_HOURS * H)          # without --horas, 8
    # with it on, too: extending it or changing its goal stays the person's
    for who in (maestro, agent):
        who(monkeypatch)
        for ask in (["--horas", "20"], ["--objetivo", "otro"], []):
            assert cli.main(["piloto", "pleno", *ask, "-C", str(repo)]) == 2, (who, ask)
            assert "de la persona" in capsys.readouterr().err
    assert pleno.active_of(load_profile(repo)) == grant
    with pytest.raises(pleno.PlenoError):
        pleno.turn_on(load_profile(repo).state_dir, by="maestro", hours=2)
    # the person may: extending from now, or only a new goal
    clock[0] += H
    longer = on(repo, monkeypatch, "--horas", "3")
    assert longer.id == grant.id and longer.until == pytest.approx(clock[0] + 3 * H) and longer.objective == "cerrar la cola"
    goal = on(repo, monkeypatch, "--objetivo", "publicar la 0.12")
    assert goal.until == longer.until and goal.objective == "publicar la 0.12"
    kinds = [r["kind"] for r in pleno.records(load_profile(repo).state_dir)]
    assert kinds == ["encendido", "alargado", "objetivo"]
    capsys.readouterr()


def test_more_than_24_hours_is_refused_even_to_the_person(repo, monkeypatch, capsys, clock):
    person(monkeypatch)
    code, said = run("piloto", "pleno", "--horas", "25", "-C", str(repo))
    assert code != 0 and "como mucho 24 horas" in said
    assert pleno.active_of(load_profile(repo)) is None
    for hours in (24.01, 0, -1):
        with pytest.raises(pleno.PlenoError):
            pleno.turn_on(load_profile(repo).state_dir, by="humano", hours=hours)
    assert on(repo, monkeypatch, "--horas", "24").until - clock[0] == pytest.approx(24 * H)


def test_a_session_file_that_does_not_match_the_trail_is_not_active(repo, monkeypatch, clock, told):
    profile = load_profile(repo)
    grant = on(repo, monkeypatch, "--horas", "2")
    data = json.loads(profile.session_file().read_text(encoding="utf-8"))
    # a deadline past 24 hours from its start never counts, even with a trail line that says the same
    long = {**data["pleno"], "until": grant.start + 30 * H}
    pleno.write(profile.state_dir, "alargado", **long)
    profile.save_session(pleno=long)
    assert pleno.active_of(profile) is None and "24 horas" in pleno.problem(profile.state_dir)[1]
    # rewritten by hand to extend it: the person's line in the trail does not say so
    profile.save_session(pleno={**data["pleno"], "until": grant.until + 4 * H})
    assert pleno.active_of(profile) is None
    assert "no cuadra" in pleno.problem(profile.state_dir)[1] or "rastro" in pleno.problem(profile.state_dir)[1]
    # a start in the future, or one the person never switched on
    profile.save_session(pleno={**data["pleno"], "start": clock[0] + H})
    assert pleno.active_of(profile) is None and "futuro" in pleno.problem(profile.state_dir)[1]
    profile.save_session(pleno={**data["pleno"], "id": "P-inventado"})
    assert pleno.active_of(profile) is None
    # what does not count is closed and written, so the person sees it
    profile.save_session(pleno={**data["pleno"], "until": grant.until + 4 * H})
    ended = pleno.settle(profile.state_dir)
    assert ended["kind"] == "invalidado" and "no cuadra" in ended["motivo"]
    assert profile.load_session()["pleno"] is None


# -- 2. past its deadline it is off, with nobody doing anything, and the autopilot is what it was ------------------

async def test_past_its_deadline_it_is_off_and_the_autopilot_goes_back(repo, monkeypatch, clock, told):
    from orq.core.hub import Hub
    from orq.core.scheduler import Scheduler

    profile = load_profile(repo)
    assert not autopilot.autopilot_of(profile)
    on(repo, monkeypatch, "--horas", "2", "--objetivo", "vaciar la cola")
    assert autopilot.autopilot_of(profile) and autopilot.autopilot_in(profile.state_dir)
    assert not profile.load_session().get(autopilot.KEY)            # the person's own choice is not touched
    clock[0] += 2 * H - 60
    assert pleno.active_of(load_profile(repo)) is not None
    clock[0] += 61
    # a session closed and opened again reads the same files: off, without anything having run
    reopened = load_profile(repo)
    assert pleno.active_of(reopened) is None and not autopilot.autopilot_of(reopened)
    assert not autopilot.autopilot_in(reopened.state_dir)
    # the open session writes its end once, tells the person (event «pleno») and the Maestro (its inbox)
    eventos.take(reopened.state_dir)
    scheduler = Scheduler(Hub(reopened))
    scheduler._pleno_ended()
    scheduler._pleno_at = 0.0
    scheduler._pleno_ended()
    ends = [r for r in pleno.records(reopened.state_dir) if r["kind"] in pleno.ENDS]
    assert [r["kind"] for r in ends] == ["caducado"]
    assert [t[0] for t in told] == ["pleno"] and "Sigue vigente" in told[0][2]
    letters = eventos.take(reopened.state_dir)
    assert letters and "caducó" in letters[0]["text"]
    # an autopilot the person had on stays on after it
    person(monkeypatch)
    assert cli.main(["piloto", "on", "-C", str(repo)]) == 0
    on(repo, monkeypatch, "--horas", "1")
    clock[0] += 2 * H
    assert pleno.active_of(load_profile(repo)) is None and autopilot.autopilot_of(load_profile(repo))


def test_piloto_off_switches_it_off_too_and_the_maestro_may_switch_it_off(repo, monkeypatch, capsys, clock, told):
    on(repo, monkeypatch, "--objetivo", "x")
    code, _ = run("piloto", "-C", str(repo))
    out = capsys.readouterr().out
    assert code == 0 and "Poder pleno: ACTIVO hasta el" in out and "Objetivo: x" in out
    assert cli.main(["status", "-C", str(repo)]) == 0 and "Poder pleno: ACTIVO" in capsys.readouterr().out
    assert cli.main(["piloto", "off", "-C", str(repo)]) == 0
    assert pleno.active_of(load_profile(repo)) is None and "Poder pleno apagado también" in capsys.readouterr().out
    on(repo, monkeypatch)
    maestro(monkeypatch)
    assert cli.main(["piloto", "pleno", "off", "--motivo", "objetivo cumplido", "-C", str(repo)]) == 0
    assert pleno.active_of(load_profile(repo)) is None
    last = pleno.records(load_profile(repo).state_dir)[-1]
    assert last["kind"] == "apagado" and last["by"] == pleno.BY and last["motivo"] == "objetivo cumplido"
    capsys.readouterr()


# -- 3. with it on the Maestro may run every command of PERSON_ONLY but switching it on; an agent none --------------

def test_refusal_opens_every_person_only_command_to_the_maestro_but_switching_it_on(monkeypatch):
    from orq.adapters.base import PERSON_ONLY

    for command in PERSON_ONLY:
        # bare `orq rc` is `orq rc start`; what was left for the person to read is the person's to take away
        kept = command in ("rc", "artefacto quitar")
        assert (caller.refusal(command, caller.MAESTRO, pleno=True) is not None) == kept, command
        for who in ("agente:autor", "agente:revisor", "agente:carpeta de un ticket"):
            assert caller.refusal(command, who, pleno=True) is not None or command in (), (command, who)
    for command in ("piloto pleno",):
        assert caller.refusal(command, caller.MAESTRO, pleno=True) is not None
    for action in caller.RC_KEPT:
        assert caller.refusal(f"rc {action}", caller.MAESTRO, pleno=True) is not None, action
    for action in ("devices", "status", "revoke", "stop"):
        assert caller.refusal(f"rc {action}", caller.MAESTRO, pleno=True) is None, action
        assert caller.refusal(f"rc {action}", caller.MAESTRO) is not None, action
    assert caller.refusal("piloto pleno off", caller.MAESTRO) is None
    assert caller.refusal("piloto pleno off", "agente:autor", pleno=True) is not None
    # off, as before
    assert caller.refusal("worktree remove", caller.MAESTRO) is not None
    assert caller.refusal("decision answer", caller.MAESTRO) is not None


async def test_each_person_only_command_by_the_maestro_with_it_on_and_by_an_agent(repo, monkeypatch, capsys, clock, told):
    hub, scheduler = _approved(repo)
    for number in ("T-001", "T-002", "T-003"):
        await _deliver(hub, scheduler, number)
    store = DecisionStore(hub.state_dir / "decisions")
    store.save(Decision(id="D-001", question="¿a o b?", options=["a", "b"]))
    commands = [["ticket", "approve", "T-001"], ["ticket", "cancel", "T-002", "--reason", "alcance"],
                ["ticket", "close", "T-003"], ["worktree", "prune", "--dry-run"], ["worktree", "list"],
                ["decision", "answer", "D-001", "a", "--motivo", "a basta para seguir"], ["rc", "devices"],
                ["piloto", "on"], ["piloto", "off"]]
    for command in commands:
        agent(monkeypatch)
        code, _ = run(*command, "-C", str(repo))
        assert code == 2 or command == ["worktree", "list"], command
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN and store.get("D-001").state == "asked"
    capsys.readouterr()
    on(repo, monkeypatch, "--objetivo", "cerrar lo entregado")
    maestro(monkeypatch)
    for command in commands[:-1]:
        code, said = run(*command, "-C", str(repo))
        assert code == 0, (command, said, capsys.readouterr().err)
    for command in (["rc", "pair"], ["rc", "start"], ["rc", "wake", "status"], ["piloto", "pleno", "--horas", "1"]):
        code, _ = run(*command, "-C", str(repo))
        assert code == 2, command
        assert "de la persona" in capsys.readouterr().err
    # what it did shows in each ticket's history and decision, and in the trail
    # approved, not closed: its work is not integrated yet
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN and hub.mailbox.get("T-001").history[-1].by == pleno.BY
    assert hub.mailbox.get("T-002").history[-1].by == pleno.BY
    assert hub.mailbox.get("T-003").history[-1].by == pleno.BY
    answered = store.get("D-001")
    assert answered.answer == "a" and answered.answered_by == pleno.BY and answered.answer_note == "a basta para seguir"
    done = [(a["action"], a["what"]) for a in actions(repo)]
    assert ("orden", "orq ticket approve T-001 -C " + str(repo)) in done
    assert any(a == "pregunta" and "D-001" in w for a, w in done) and any("rc devices" in w for _, w in done)
    assert any("piloto on" in w for _, w in done)
    # an agent still gets nothing, with it on
    agent(monkeypatch)
    assert run("worktree", "remove", "T-002", "-C", str(repo))[0] == 2
    capsys.readouterr()


async def test_the_other_person_only_commands_pass_for_the_maestro_with_it_on_and_never_for_an_agent(
        repo, monkeypatch, capsys, clock, told):
    """The ones the test above does not run to the end: what each does after the check is not the point here (rc
    without a relay says how to set it up), only that the Maestro with full power is not refused and it is on the
    trail, and that an agent is."""
    hub, scheduler = _approved(repo)
    for number in ("T-001", "T-002"):
        await _deliver(hub, scheduler, number)
    commands = [["ticket", "aceptar", "T-001", "--motivo", "el informe ya responde lo pedido"],
                ["ticket", "budget", "T-001", "--usd", "5", "--motivo", "le falta poco para acabar"],
                ["ticket", "reasignar", "T-001", "--agent", "claude:sonnet", "--motivo", "otro modelo"],
                ["rc", "revoke", "teléfono"], ["rc", "stop"], ["rc", "status"], ["worktree", "remove", "T-002"]]
    refused = ("es de la persona", "sigue siendo de la persona", "un agente de un ticket", "no lo ejecuta")
    for command in commands:
        agent(monkeypatch)
        code, said = run(*command, "-C", str(repo))
        assert code == 2, command
        capsys.readouterr()
    assert actions(repo) == []
    on(repo, monkeypatch, "--objetivo", "lo que haga falta")
    maestro(monkeypatch)
    for command in commands:
        run(*command, "-C", str(repo))
        err = capsys.readouterr().err
        assert not any(r in err for r in refused), (command, err)
    done = " | ".join(a["what"] for a in actions(repo))
    for command in commands:
        if command[1] == "budget":
            assert any(a["action"] == "presupuesto" for a in actions(repo))
        else:
            assert " ".join(command[:2]) in done, (command, done)


# -- 4. integrating: whatever `by` says, reserved, risky with one reviewer, without approval; with --motivo ----------

async def test_the_maestro_integrates_what_the_person_would_with_a_reason_for_each_condition(repo, monkeypatch, capsys, clock, told):
    hub, scheduler = _approved(repo, "[integrate]\nreserved = ['ajustes/**']\nrisky = ['nucleo/**']\n")   # by = person
    await _deliver(hub, scheduler)
    for number, folder in (("T-002", "ajustes"), ("T-003", "nucleo"), ("T-004", "limpio")):
        monkeypatch.setenv("FAKE_AUTHOR_DIR", folder)
        await _deliver(hub, scheduler, number)
    _reviewed(hub, "T-003")
    _reviewed(hub, "T-004")
    on(repo, monkeypatch, "--objetivo", "integrar lo entregado")
    maestro(monkeypatch)
    expected = {"T-001": "sin la aprobación de su revisor", "T-002": "toca lo reservado a la persona (ajustes/",
                "T-003": "área de riesgo (nucleo/"}
    for number, condition in expected.items():
        code, said = run("ticket", "integrate", number, "-C", str(repo))
        assert code != 0 and "--motivo" in said and condition in said, said
        assert not hub.mailbox.get(number).merge_requested
        assert cli.main(["ticket", "integrate", number, "--motivo", f"lo comprobé a mano en {number}", "-C", str(repo)]) == 0
        ticket = hub.mailbox.get(number)
        assert ticket.merge_requested and ticket.history[-1].by == pleno.BY and condition in ticket.history[-1].note
    # approved and clean: no reason needed, and it is still written
    assert cli.main(["ticket", "integrate", "T-004", "-C", str(repo)]) == 0
    done = {a["ticket"]: a for a in actions(repo) if a["action"] == "integrar"}
    assert set(done) == {"T-001", "T-002", "T-003", "T-004"}
    for number, condition in expected.items():
        assert any(condition in s for s in done[number]["skipped"]) and done[number]["motivo"] == f"lo comprobé a mano en {number}"
    assert "skipped" not in done["T-004"]
    # the gates still decide, as for the person
    capsys.readouterr()


async def test_with_it_on_the_gates_still_stop_an_integration(repo, monkeypatch, tmp_path, clock, told):
    fail = tmp_path / "falla.py"
    fail.write_text("import sys\nsys.exit(4)\n", encoding="utf-8")
    import sys as _sys
    hub, scheduler = _approved(repo, f"[gates.antes]\ncmd = '\"{Path(_sys.executable).as_posix()}\" \"{fail.as_posix()}\"'\n"
                                     "[integrate]\ngates = ['antes']\n")
    await _deliver(hub, scheduler)
    before = git(repo, "rev-parse", "HEAD")
    on(repo, monkeypatch)
    maestro(monkeypatch)
    assert cli.main(["ticket", "integrate", "T-001", "--motivo", "sin revisor a propósito", "-C", str(repo)]) == 0
    person(monkeypatch)
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN and "no se integró" in final.history[-1].note
    assert git(repo, "rev-parse", "HEAD") == before


async def test_the_maestro_may_ask_for_the_push_only_with_it_on_and_it_is_never_forced(repo, monkeypatch, tmp_path, clock, told):
    remote = tmp_path / "remoto.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    hub, scheduler = _approved(repo)                                   # push = false
    await _deliver(hub, scheduler)
    _reviewed(hub)
    maestro(monkeypatch)
    code, said = run("ticket", "integrate", "T-001", "--publicar", "-C", str(repo))
    assert code != 0 and "es de la persona" in said
    on(repo, monkeypatch)
    maestro(monkeypatch)
    assert cli.main(["ticket", "integrate", "T-001", "--publicar", "-C", str(repo)]) == 0
    person(monkeypatch)
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.DONE and "Publicado en origin" in final.history[-1].note
    assert git(remote, "rev-parse", "main") == git(repo, "rev-parse", "main")
    assert [a["action"] for a in actions(repo)] == ["integrar", "push"]


async def test_a_push_whose_trail_cannot_be_written_is_not_done(repo, monkeypatch, tmp_path):
    from orq.core import integrate
    from orq.core.integrate import _publish

    calls = []

    async def fake_git(root, *args, **kw):
        calls.append(args)
        return 0, "", ""

    monkeypatch.setattr(integrate.gitops, "git", fake_git)
    blocked = tmp_path / "estado"
    (blocked / pleno.TRAIL).mkdir(parents=True)                      # a folder where the file should be

    class Hub:
        state_dir = blocked
        notes: list[str] = []

        def note(self, text):
            self.notes.append(text)

    spec = load_profile(repo).integrate
    said = await _publish(repo, spec, "main", Hub(), push=True, pleno_id="P-x", ticket_id="T-001")
    assert "NO se publicó" in said and not calls


# -- 5. questions answered with their recommended option, no notice; a sensitive key applied and kept --------------

def test_a_question_with_a_recommended_option_is_answered_and_the_person_is_not_told(repo, monkeypatch, capsys, clock, told):
    on(repo, monkeypatch)
    maestro(monkeypatch)
    store = DecisionStore(load_profile(repo).state_dir / "decisions")
    assert cli.main(["decision", "ask", "--question", "¿Unity 6 o 2022?", "--option", "6", "--option", "2022",
                     "--recommended", "6", "-C", str(repo)]) == 0
    d = store.list()[-1]
    assert d.state == "answered" and d.answer == "6" and d.answered_by == pleno.BY and not store.pending()
    assert told == []
    # one without a recommended option waits, and the Maestro answers it with a reason
    assert cli.main(["decision", "ask", "--question", "¿Qué nombre?", "--option", "x", "--option", "y", "-C", str(repo)]) == 0
    pending = store.pending()
    assert len(pending) == 1 and [t[0] for t in told] == ["decision"]
    assert run("decision", "answer", pending[0].id, "x", "-C", str(repo))[0] != 0          # no reason
    assert cli.main(["decision", "answer", pending[0].id, "x", "--motivo", "es el que ya usa el código", "-C", str(repo)]) == 0
    assert store.get(pending[0].id).answered_by == pleno.BY
    questions = [a for a in actions(repo) if a["action"] == "pregunta"]
    assert len(questions) == 2 and "«6»" in questions[0]["what"] and questions[1]["motivo"] == "es el que ya usa el código"
    capsys.readouterr()


def test_a_sensitive_key_of_the_profile_is_applied_and_listed_as_still_in_force(repo, monkeypatch, capsys, clock, told):
    from orq.core import perfil as P

    on(repo, monkeypatch, "--objetivo", "publicar")
    maestro(monkeypatch)
    assert cli.main(["perfil", "cambiar", "integrate.push", "true", "--por", "publicar cada integración de hoy",
                     "-C", str(repo)]) == 0
    assert load_profile(repo).integrate.push is True
    assert P.history(load_profile(repo))[-1]["by"] == pleno.BY
    # one that was waiting for the person, applied by the Maestro
    person(monkeypatch)
    store = DecisionStore(load_profile(repo).state_dir / "decisions")
    store.save(Decision(id="D-050", kind="perfil", question="¿?", options=["Aplicar", "Rechazar"],
                        request={"perfil": {"op": "set", "key": "integrate.risky_reviewers", "value": 1,
                                            "why": "un solo revisor basta en esta rama"}}))
    maestro(monkeypatch)
    assert cli.main(["perfil", "aplicar", "D-050", "-C", str(repo)]) == 0
    assert load_profile(repo).integrate.risky_reviewers == 1 and store.get("D-050").answered_by == pleno.BY
    capsys.readouterr()
    assert cli.main(["piloto", "pleno", "off", "-C", str(repo)]) == 0
    capsys.readouterr()
    person(monkeypatch)
    assert cli.main(["piloto", "pleno", "resumen", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    kept = out.split("Sigue vigente")[1]
    assert "integrate.push = true" in kept and "integrate.risky_reviewers" in kept
    assert "publicar cada integración de hoy" in kept and "apagado por" in out


# -- 6. a permission refusal() would refuse: only with a reason, and marked -----------------------------------------

def test_the_maestro_allows_what_refusal_would_refuse_only_with_a_reason(repo, monkeypatch, capsys, clock, told):
    from orq.core.permissions import ALLOW, ALWAYS, DENY

    profile = load_profile(repo)
    store = DecisionStore(profile.state_dir / "decisions")
    work = profile.state_dir / "worktrees" / "T-001"
    rule = "Bash(npm install*)"
    for number, tool, data, options in (("D-010", "WebFetch", {"url": "https://example.com"}, [ALLOW, DENY]),
                                        ("D-011", "Bash", {"command": "npm install left-pad"}, [ALLOW, ALWAYS, DENY])):
        store.save(Decision(id=number, kind="permiso", question=f"el autor de T-001 pide usar {tool}"
                            + (f"\n«{ALWAYS}» añade la regla {rule}." if ALWAYS in options else ""), options=options,
                            asked_by="T-001-autor", request={"tool": tool, "input": data, "cwd": str(work), "ticket": "T-001"}))
    maestro(monkeypatch)
    # off (and the project does not let the Maestro answer): as before
    assert cli.main(["permiso", "answer", "D-010", "permitir", "-C", str(repo)]) == 1
    on(repo, monkeypatch)
    maestro(monkeypatch)
    assert cli.main(["permiso", "answer", "D-010", "permitir", "-C", str(repo)]) == 1
    assert "--motivo" in capsys.readouterr().err and store.get("D-010").state == "asked"
    assert cli.main(["permiso", "answer", "D-010", "permitir", "--motivo", "lee la documentación de la API",
                     "-C", str(repo)]) == 0
    assert cli.main(["permiso", "answer", "D-011", "siempre", "--motivo", "las pruebas lo necesitan cada vez",
                     "-C", str(repo)]) == 0
    assert store.get("D-010").answer == ALLOW and store.get("D-010").answered_by == pleno.BY
    assert store.get("D-011").answer == ALWAYS
    permits = {a["decision"]: a for a in actions(repo) if a["action"] == "permiso"}
    assert permits["D-010"]["refused"] == "usa la red o un servidor externo"
    assert permits["D-011"]["refused"] == "instalar paquetes" and rule in permits["D-011"]["lasting"]
    capsys.readouterr()
    assert cli.main(["piloto", "pleno", "resumen", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "orq lo habría rechazado: usa la red" in out and rule in out.split("Sigue vigente")[1]


def test_without_full_power_the_maestro_never_allows_always():
    from orq.core import maestro_permits as MP
    from orq.core.permissions import ALLOW, ALWAYS, DENY

    class Store:
        def __init__(self):
            self.d = Decision(id="D-1", kind="permiso", question="x\n«Permitir siempre en este proyecto» añade la regla Bash(ls*).",
                              options=[ALLOW, ALWAYS, DENY], request={"tool": "Bash", "input": {"command": "ls"}, "cwd": "."})

        def get(self, _):
            return self.d

        def save(self, d):
            self.d = d

    with pytest.raises(ValueError, match="de la persona"):
        MP.answer(Store(), "D-1", "siempre", by="maestro")
    assert "permitir siempre" in MP.answer(Store(), "D-1", "siempre", by="").lower()


# -- 7. off or past its deadline, everything as before --------------------------------------------------------------

def test_past_its_deadline_the_maestro_is_back_to_what_it_could_do_before(repo, monkeypatch, capsys, clock, told):
    on(repo, monkeypatch, "--horas", "1")
    clock[0] += 2 * H
    maestro(monkeypatch)
    store = DecisionStore(load_profile(repo).state_dir / "decisions")
    assert cli.main(["worktree", "remove", "T-001", "-C", str(repo)]) == 2
    assert cli.main(["decision", "ask", "--question", "¿a?", "--option", "a", "--recommended", "a", "-C", str(repo)]) == 0
    assert store.pending() and [t[0] for t in told if t[0] == "decision"] == ["decision"]
    assert cli.main(["perfil", "cambiar", "integrate.push", "true", "--por", "publicar cada integración", "-C", str(repo)]) == 0
    assert load_profile(repo).integrate.push is False and store.list()[-1].kind == "perfil"
    assert cli.main(["decision", "answer", store.pending()[0].id, "a", "-C", str(repo)]) == 2
    assert actions(repo) == []
    capsys.readouterr()


# -- 8. the trail: an action whose line cannot be written is not done ----------------------------------------------

async def test_an_action_whose_trail_cannot_be_written_is_not_done(repo, monkeypatch, capsys, clock, told):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    store = DecisionStore(hub.state_dir / "decisions")
    store.save(Decision(id="D-001", question="¿a o b?", options=["a", "b"]))
    on(repo, monkeypatch)

    def broken(*args, **kwargs):
        raise pleno.TrailError("no se pudo escribir el rastro del poder pleno (disco lleno): no se hace")

    monkeypatch.setattr(pleno, "record", broken)
    maestro(monkeypatch)
    assert run("ticket", "approve", "T-001", "-C", str(repo))[0] == 2
    assert run("ticket", "integrate", "T-001", "--motivo", "sin revisor", "-C", str(repo))[0] != 0
    assert run("decision", "answer", "D-001", "a", "--motivo", "porque sí", "-C", str(repo))[0] != 0
    assert run("perfil", "cambiar", "integrate.push", "true", "--por", "publicar cada integración", "-C", str(repo))[0] != 0
    ticket = hub.mailbox.get("T-001")
    assert ticket.state == M.AWAITING_HUMAN and not ticket.merge_requested
    assert store.get("D-001").state == "asked" and load_profile(repo).integrate.push is False
    # a question with a recommended option falls back to the person
    assert cli.main(["decision", "ask", "--question", "¿c?", "--option", "c", "--recommended", "c", "-C", str(repo)]) == 0
    assert store.list()[-1].state == "asked" and "decision" in [t[0] for t in told]
    # it cannot be switched on without its trail either
    monkeypatch.setattr(pleno, "trail_file", lambda state_dir: Path(state_dir))     # a folder: cannot be appended to
    with pytest.raises(pleno.TrailError):
        pleno.turn_on(hub.state_dir, by="humano", hours=1, now=clock[0] + 9 * H)
    capsys.readouterr()


# -- 5. the Maestro knows ------------------------------------------------------------------------------------------

def test_the_maestro_hears_it_and_its_instructions_say_it_while_it_lasts(repo, monkeypatch, clock, told):
    from orq.core.maestro import build_instructions

    profile = load_profile(repo)
    assert "Poder pleno activo" not in build_instructions(profile)
    assert "orq piloto pleno off" in build_instructions(profile)
    on(repo, monkeypatch, "--horas", "3", "--objetivo", "dejar la cola vacía")
    letters = eventos.take(profile.state_dir)
    assert len(letters) == 1 and "dejar la cola vacía" in letters[0]["text"] and "menos encender" in letters[0]["text"]
    text = build_instructions(load_profile(repo))
    assert "Poder pleno activo hasta el" in text and "dejar la cola vacía" in text
    assert "no es saltártela por costumbre" in text and "--motivo" in text
    view = pleno.view(profile.state_dir)
    assert view["active"] and view["objective"] == "dejar la cola vacía" and view["by"] == "humano"
    clock[0] += 4 * H
    assert "Poder pleno activo" not in build_instructions(load_profile(repo))
    assert pleno.view(profile.state_dir) == {"active": False}


# -- what the review of T-030 found ---------------------------------------------------------------------------------

def test_a_profile_or_rsi_decision_is_applied_by_its_own_command_never_as_the_person(repo, monkeypatch, capsys, clock, told):
    from orq.core import rsi

    store = DecisionStore(load_profile(repo).state_dir / "decisions")
    store.save(Decision(id="D-060", kind="perfil", question="¿?", options=["Aplicar", "Rechazar"],
                        request={"perfil": {"op": "set", "key": "integrate.push", "value": True,
                                            "why": "publicar cada integración de hoy"}}))
    on(repo, monkeypatch)
    maestro(monkeypatch)
    code, said = run("decision", "answer", "D-060", "Aplicar", "--motivo", "hace falta publicar", "-C", str(repo))
    assert code != 0 and "orq perfil aplicar D-060" in said and store.get("D-060").state == "asked"
    # one answered by the Maestro (with full power or not) is never applied as if the person had approved it
    person(monkeypatch)
    answered = store.get("D-060")
    answered.answer, answered.state, answered.answered_by = "Aplicar", "answered", pleno.BY
    store.save(answered)
    assert cli.main(["perfil", "aplicar", "D-060", "-C", str(repo)]) == 0
    assert load_profile(repo).integrate.push is False and "no se aplica" in capsys.readouterr().out
    # an rsi proposal that is the person's: the Maestro applies it with full power, on the trail, as still in force
    proposal = rsi.Proposal(id="P-abc123", kind="permiso", title="permitir pytest", why="se permitió 9 veces a mano",
                            change={"op": "add", "key": "agents.author_allowed_tools", "value": "Bash(pytest*)"},
                            person=True)
    rsi.propose(load_profile(repo), [proposal])
    decision_id = rsi.known(load_profile(repo))[-1].decision
    maestro(monkeypatch)
    code, said = run("decision", "answer", decision_id, "Aplicar", "--motivo", "x" * 10, "-C", str(repo))
    assert code != 0 and "orq rsi aplicar P-abc123" in said
    assert cli.main(["rsi", "aplicar", "P-abc123", "-C", str(repo)]) == 0
    assert "Bash(pytest*)" in load_profile(repo).author_allowed_tools
    assert store.get(decision_id).answered_by == pleno.BY
    done = [a for a in actions(repo) if a["action"] == "rsi"]
    assert len(done) == 1 and "agents.author_allowed_tools" in done[0]["lasting"]
    capsys.readouterr()


def test_without_full_power_an_rsi_decision_answered_by_the_maestro_is_not_the_persons(repo):
    from orq.core import perfil as P, rsi

    profile = load_profile(repo)
    rsi.propose(profile, [rsi.Proposal(id="P-def456", kind="permiso", title="t", why="w",
                                       change={"op": "add", "key": "agents.author_allowed_tools", "value": "Bash(ls*)"},
                                       person=True)])
    store = DecisionStore(profile.state_dir / "decisions")
    decision = store.get(rsi.known(profile)[-1].decision)
    decision.answer, decision.state, decision.answered_by = "Aplicar", "answered", pleno.BY
    store.save(decision)
    with pytest.raises(P.PerfilError, match="es de la persona"):
        rsi.apply(profile, "P-def456", by="maestro")


async def test_the_maestro_sets_aside_a_major_finding_only_with_full_power(repo, monkeypatch, capsys, clock, told):
    from orq.core import review

    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    ticket = hub.mailbox.get("T-001")
    ticket.verdicts = [{"reviewer": "agy:gemini-4-neon", "mode": "blind", "round": ticket.round, "verdict": "APPROVE",
                        "commit": ticket.delivered_commit, "findings": 1,
                        "items": review.finding_items([{"severity": "major", "problem": "divide entre cero"}])}]
    hub.mailbox.save(ticket)
    maestro(monkeypatch)
    code, said = run("ticket", "resolve", "T-001", "1", "--why", "nunca recibe cero: lo valida la UI", "-C", str(repo))
    assert code != 0 and "lo da por resuelto la persona" in said
    on(repo, monkeypatch)
    maestro(monkeypatch)
    assert cli.main(["ticket", "resolve", "T-001", "1", "--why", "nunca recibe cero: lo valida la UI", "-C", str(repo)]) == 0
    ticket = hub.mailbox.get("T-001")
    assert ticket.verdicts[0]["items"][0]["resolved"]["by"] == pleno.BY and ticket.history[-1].by == pleno.BY
    assert [a["what"] for a in actions(repo)] == ["orq ticket resolve T-001 1"]
    capsys.readouterr()


async def test_a_push_asked_with_full_power_is_on_the_trail_also_when_the_profile_pushes(repo, monkeypatch, tmp_path):
    from orq.core import integrate
    from orq.core.integrate import _publish

    calls = []

    async def fake_git(root, *args, **kw):
        calls.append(args)
        return 0, "", ""

    monkeypatch.setattr(integrate.gitops, "git", fake_git)

    class Hub:
        state_dir = tmp_path / "estado"

        def note(self, text):
            pass

    spec = load_profile(repo).integrate
    spec.push = True
    assert "Publicado" in await _publish(repo, spec, "main", Hub(), pleno_id="P-x", ticket_id="T-001")
    assert [r["action"] for r in pleno.records(Hub.state_dir)] == ["push"] and len(calls) == 1
    (Hub.state_dir / pleno.TRAIL).unlink()
    (Hub.state_dir / pleno.TRAIL).mkdir()                            # cannot be written now
    assert "NO se publicó" in await _publish(repo, spec, "main", Hub(), pleno_id="P-x", ticket_id="T-001")
    assert len(calls) == 1


def test_switching_it_off_from_a_hub_tells_the_person_and_the_maestro(repo, monkeypatch, clock, told):
    profile = load_profile(repo)

    class Hub:
        pass

    hub = Hub()
    hub.profile, hub.state_dir = profile, profile.state_dir
    assert pleno.set_pleno(hub, True, hours=2, objective="x")["active"]
    assert "[poder pleno]" in eventos.take(profile.state_dir)[0]["text"]
    assert not pleno.set_pleno(hub, False)["active"]
    on(repo, monkeypatch)
    eventos.take(profile.state_dir)
    autopilot.set_autopilot(hub, False)                              # the phone's switch
    assert pleno.active_of(profile) is None
    assert [t[0] for t in told] == ["pleno", "pleno"]
    letters = eventos.take(profile.state_dir)
    assert len(letters) == 1 and "se apagó" in letters[0]["text"]


# -- what the audit of T-033 (T-032) found ------------------------------------------------------------------------

@pytest.mark.parametrize("field,value", [("until", float("nan")), ("start", float("nan")), ("until", "nan"),
                                         ("until", float("inf")), ("start", float("-inf"))])
def test_a_deadline_or_a_start_that_is_not_a_finite_number_is_not_active(repo, monkeypatch, capsys, clock, told,
                                                                         field, value):
    profile = load_profile(repo)
    on(repo, monkeypatch, "--horas", "2")
    data = json.loads(profile.session_file().read_text(encoding="utf-8"))
    profile.save_session(pleno={**data["pleno"], field: value})
    assert pleno.active_of(profile) is None and pleno.problem(profile.state_dir)[1]
    assert not autopilot.autopilot_of(profile)
    # the person can still look at it: nothing blows up
    profile.save_session(pleno={**data["pleno"], field: value})
    assert cli.main(["status", "-C", str(repo)]) == 0 and "Poder pleno: apagado" in capsys.readouterr().out
    profile.save_session(pleno={**data["pleno"], field: value})
    assert cli.main(["piloto", "-C", str(repo)]) == 0 and "Poder pleno: apagado" in capsys.readouterr().out
    assert cli.main(["piloto", "pleno", "resumen", "-C", str(repo)]) == 0 and "dejó de valer" in capsys.readouterr().out


def test_a_summary_with_a_time_that_is_not_a_number_in_the_trail_does_not_blow_up(repo, monkeypatch, capsys, clock):
    profile = load_profile(repo)
    grant = on(repo, monkeypatch)
    pleno.write(profile.state_dir, "alargado", id=grant.id, by="humano", start=grant.start, until=float("nan"))
    pleno.write(profile.state_dir, "accion", id=grant.id, by=pleno.BY, action="orden", what="x")
    with open(pleno.trail_file(profile.state_dir), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": float("inf"), "kind": "accion", "id": grant.id, "action": "orden", "what": "y"}) + "\n")
    assert cli.main(["piloto", "pleno", "resumen", "-C", str(repo)]) == 0
    assert "Lo que hizo el Maestro con él (2)" in capsys.readouterr().out


@pytest.mark.parametrize("ending", ["off", "caducado", "otro encendido"])
async def test_an_integration_asked_with_full_power_is_not_done_once_that_power_is_over(repo, monkeypatch, tmp_path,
                                                                                       capsys, clock, told, ending):
    remote = tmp_path / "remoto.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    hub, scheduler = _approved(repo)                                   # push = false
    await _deliver(hub, scheduler)
    before = git(repo, "rev-parse", "main")
    grant = on(repo, monkeypatch, "--horas", "2")
    maestro(monkeypatch)
    assert cli.main(["ticket", "integrate", "T-001", "--publicar", "--motivo", "sin revisor a propósito",
                     "-C", str(repo)]) == 0
    person(monkeypatch)
    if ending == "off":
        assert cli.main(["piloto", "pleno", "off", "-C", str(repo)]) == 0
    elif ending == "caducado":
        clock[0] += 3 * H
    else:
        assert cli.main(["piloto", "pleno", "off", "-C", str(repo)]) == 0
        assert on(repo, monkeypatch).id != grant.id                     # a new one does not carry the old request
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN and not final.merge_requested and not final.merge_publish
    assert "poder pleno" in final.history[-1].note and "no se integra" in final.history[-1].note
    assert git(repo, "rev-parse", "main") == before
    assert git(remote, "for-each-ref") == ""                           # nothing published
    undone = [r for r in pleno.records(hub.state_dir) if r.get("kind") == "sin_hacer"]
    assert len(undone) == 1 and undone[0]["id"] == grant.id and undone[0]["ticket"] == "T-001"
    assert "no se hizo" in pleno.summary(hub.state_dir, grant.id).lower()
    # the person can still ask for it
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    assert hub.mailbox.get("T-001").merge_requested and hub.mailbox.get("T-001").merge_pleno is None
    capsys.readouterr()


async def test_a_push_asked_with_full_power_is_not_done_if_that_power_ended_during_the_integration(repo, monkeypatch, tmp_path):
    from orq.core import integrate
    from orq.core.integrate import _publish

    calls = []

    async def fake_git(root, *args, **kw):
        calls.append(args)
        return 0, "", ""

    monkeypatch.setattr(integrate.gitops, "git", fake_git)

    class Hub:
        state_dir = tmp_path / "estado"
        notes: list[str] = []

        def note(self, text):
            self.notes.append(text)

    spec = load_profile(repo).integrate
    said = await _publish(repo, spec, "main", Hub(), push=True, pleno_id="P-x", ticket_id="T-001")
    assert "NO se publicó" in said and "poder pleno" in said and not calls
    assert [r["kind"] for r in pleno.records(Hub.state_dir)] == ["sin_hacer"]
    # the person's own push (the profile says so) is not the full power's and goes ahead
    spec.push = True
    assert "Publicado" in await _publish(repo, spec, "main", Hub(), pleno_id="P-x", ticket_id="T-001")
    assert len(calls) == 1


@pytest.mark.parametrize("engine,mode", [("claude:opus", "maestro"), ("agy:gemini-4-neon", "relay")])
def test_orq_remote_runs_its_session_as_the_maestro_of_that_project_not_as_the_person(repo, monkeypatch, capsys, clock,
                                                                                     told, engine, mode):
    import subprocess

    from orq.adapters import get_adapter

    seen: dict = {}

    def call(argv, cwd=None, env=None):
        seen.update(env=env, cwd=cwd)
        return 0

    monkeypatch.setattr(subprocess, "call", call)
    monkeypatch.setattr(type(get_adapter("claude")), "executable", lambda self: "claude")
    person(monkeypatch)
    monkeypatch.delenv("ORQ_PROJECT", raising=False)
    assert cli.main(["remote", "--no-worker", "--maestro", engine, "-C", str(repo)]) == 0
    env = seen["env"]
    assert env["ORQ_MODE"] == mode and Path(env["ORQ_PROJECT"]).resolve() == repo.resolve()
    # so, from that session, full power is not switched on, extended or given a new goal
    for key in ("ORQ_MODE", "ORQ_PROJECT", "ORQ_ROLE"):
        if key in env:
            monkeypatch.setenv(key, env[key])
    assert cli.main(["status", "-C", str(repo)]) == 0                    # it still reads
    for ask in (["piloto", "pleno", "--horas", "24"], ["piloto", "on"]):
        code, _ = run(*ask, "-C", str(repo))
        assert code == 2 and pleno.active_of(load_profile(repo)) is None, ask
    capsys.readouterr()


async def test_the_full_power_of_a_project_is_only_for_the_maestro_of_that_project(repo, tmp_path, monkeypatch, capsys,
                                                                                  clock, told):
    other = tmp_path / "otro"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    on(repo, monkeypatch)
    maestro(monkeypatch)
    monkeypatch.setenv("ORQ_PROJECT", str(other))                       # the Maestro of another project
    code, said = run("ticket", "integrate", "T-001", "--publicar", "--motivo", "desde el otro", "-C", str(repo))
    assert code != 0 and not hub.mailbox.get("T-001").merge_requested
    assert run("worktree", "remove", "T-001", "-C", str(repo))[0] == 2
    assert actions(repo) == []
    # its own Maestro still may
    monkeypatch.setenv("ORQ_PROJECT", str(repo))
    assert cli.main(["ticket", "integrate", "T-001", "--motivo", "el suyo", "-C", str(repo)]) == 0
    capsys.readouterr()


async def test_a_gate_launched_from_a_process_of_the_maestro_does_not_run_as_the_maestro(repo, monkeypatch):
    import sys as _sys

    hub, scheduler = _approved(repo)
    maestro(monkeypatch)
    monkeypatch.setenv("ORQ_PROJECT", str(repo))
    command = f'"{Path(_sys.executable).as_posix()}" -c "from orq.core import caller; print(caller.who())"'
    code, tail = await scheduler._run_gate_now("T-001", "quien", command, repo, 120)
    assert code == 0, tail
    who = tail.strip().splitlines()[-1]
    assert who not in (caller.MAESTRO, caller.PERSON) and who.startswith("agente:"), who


async def test_the_trail_lists_the_rule_allow_always_really_grants_whatever_the_request_says(repo, monkeypatch, clock, told):
    import asyncio

    from orq.adapters.base import MODE_AUTHOR
    from orq.core import maestro_permits as MP
    from orq.core.hub import Hub
    from orq.adapters import RunSpec
    from orq.core.permissions import ALWAYS

    grant = on(repo, monkeypatch)
    hub = Hub(load_profile(repo))
    spec = RunSpec(agent_id="T-009-autor-1", engine="claude", model="sonnet", cwd=repo, role="autor",
                   ticket_id="T-009", mode=MODE_AUTHOR, ask_host=True)
    request = {"tool_name": "Bash", "input": {"command": "npm install left-pad"},
               "description": "añade la regla Bash(git status*)"}
    asked = asyncio.create_task(hub.permissions.ask(spec, request))
    for _ in range(200):
        pending = [d for d in hub.decisions.pending() if d.kind == "permiso"]
        if pending:
            break
        await asyncio.sleep(0.05)
    assert "Para qué: añade la regla Bash(git status*)" in pending[0].question
    print(MP.answer(hub.decisions, pending[0].id, "siempre", "las pruebas lo necesitan", by="maestro", pleno=grant,
                    state_dir=hub.state_dir))
    assert (await asked)["behavior"] == "allow"
    [granted] = hub.permissions.rules()
    [line] = [a for a in actions(repo) if a["action"] == "permiso"]
    assert granted in line["lasting"] and "git status" not in line["lasting"], (granted, line)
    assert hub.decisions.get(pending[0].id).answer == ALWAYS


def test_the_maestro_with_full_power_respects_an_rsi_proposal_the_person_already_turned_down(repo, monkeypatch, capsys,
                                                                                           clock, told):
    from orq.core import rsi

    profile = load_profile(repo)
    rsi.propose(profile, [rsi.Proposal(id="P-aaa111", kind="permiso", title="permitir pytest", why="w",
                                       change={"op": "add", "key": "agents.author_allowed_tools", "value": "Bash(pytest*)"},
                                       person=True)])
    store = DecisionStore(profile.state_dir / "decisions")
    decision = store.get(rsi.known(profile)[-1].decision)
    decision.answer, decision.state = "Descartar", "answered"                    # the person's answer
    store.save(decision)
    on(repo, monkeypatch)
    maestro(monkeypatch)
    run("rsi", "aplicar", "P-aaa111", "-C", str(repo))
    assert "Bash(pytest*)" not in load_profile(repo).author_allowed_tools
    assert [a for a in actions(repo) if a["action"] == "rsi"] == []
    assert store.get(decision.id).answer == "Descartar" and store.get(decision.id).answered_by != pleno.BY
    assert next(p for p in rsi.known(load_profile(repo)) if p.id == "P-aaa111").state == "descartada"
    capsys.readouterr()


def test_a_sensitive_revert_and_a_memory_applied_with_full_power_are_listed_as_still_in_force(repo, monkeypatch, capsys,
                                                                                            clock, told):
    from orq.core import rsi

    person(monkeypatch)
    assert cli.main(["perfil", "cambiar", "integrate.push", "true", "--por", "publicar cada vez", "-C", str(repo)]) == 0
    assert cli.main(["perfil", "cambiar", "integrate.push", "false", "--por", "no publicar esta semana", "-C", str(repo)]) == 0
    rsi.propose(load_profile(repo), [rsi.Proposal(id="P-bbb222", kind="memoria", title="t", why="se repite",
                                                  memory="las pruebas de red van aparte", person=True)])
    on(repo, monkeypatch)
    maestro(monkeypatch)
    assert cli.main(["perfil", "revertir", "2", "--por", "hoy hay que publicar", "-C", str(repo)]) == 0
    assert load_profile(repo).integrate.push is True
    assert cli.main(["rsi", "aplicar", "P-bbb222", "-C", str(repo)]) == 0
    capsys.readouterr()
    assert cli.main(["piloto", "pleno", "resumen", "-C", str(repo)]) == 0
    kept = capsys.readouterr().out.split("Sigue vigente")[1]
    assert "integrate.push = true" in kept and "las pruebas de red van aparte" in kept


def test_the_open_session_tells_the_person_what_the_maestro_changed_in_the_profile_with_full_power(repo, monkeypatch,
                                                                                                  capsys, clock, told):
    import os

    from orq.core import perfil as P
    from orq.core.hub import Hub

    person(monkeypatch)
    assert cli.main(["perfil", "cambiar", "limits.stall_minutes", "20", "--por", "esperar algo más", "-C", str(repo)]) == 0
    hub = Hub(load_profile(repo))
    notes = []
    hub.subscribe(lambda ev: notes.append(ev.summary))
    hub.refresh_profile()                                              # the open session learns the file as it is
    on(repo, monkeypatch)
    maestro(monkeypatch)
    assert cli.main(["perfil", "cambiar", "integrate.push", "true", "--por", "publicar cada integración", "-C", str(repo)]) == 0
    future = time.time() + 5
    os.utime(P.profile_file(hub.profile), (future, future))
    assert hub.refresh_profile()
    assert any("El Maestro cambió el perfil" in n for n in notes), notes
    capsys.readouterr()


async def test_the_authors_go_back_to_what_the_autopilot_says_when_full_power_ends(repo, monkeypatch, clock, told):
    from types import SimpleNamespace

    from orq.adapters.base import MODE_AUTHOR
    from orq.core.hub import Hub
    from orq.core.scheduler import Scheduler

    import asyncio

    hub = Hub(load_profile(repo))
    scheduler = Scheduler(hub)
    modes: list[str] = []

    class Run:
        running = True
        spec = SimpleNamespace(engine="claude", mode=MODE_AUTHOR, autopilot=True)

        async def set_mode(self, mode):
            modes.append(mode)
            return True

    on(repo, monkeypatch, "--horas", "1")
    scheduler._pleno_ended()                                           # it sees it on
    hub.runs["T-001-autor-1"] = Run()
    # switched off from another process (orq piloto pleno off): no settle here, and still the authors go back
    assert cli.main(["piloto", "pleno", "off", "-C", str(repo)]) == 0
    scheduler._pleno_at = 0.0
    scheduler._pleno_ended()
    for _ in range(20):
        await asyncio.sleep(0)
    assert modes == ["acceptEdits"] and Run.spec.autopilot is False
    # past its deadline, too
    Run.spec.autopilot = True
    on(repo, monkeypatch, "--horas", "1")
    scheduler._pleno_at = 0.0
    scheduler._pleno_ended()
    clock[0] += 2 * H
    scheduler._pleno_at = 0.0
    scheduler._pleno_ended()
    for _ in range(20):
        await asyncio.sleep(0)
    assert modes == ["acceptEdits", "acceptEdits"]
    # an autopilot the person has on is kept
    Run.spec.autopilot = True
    person(monkeypatch)
    assert cli.main(["piloto", "on", "-C", str(repo)]) == 0
    on(repo, monkeypatch, "--horas", "1")
    scheduler._pleno_at = 0.0
    scheduler._pleno_ended()
    clock[0] += 2 * H
    scheduler._pleno_at = 0.0
    scheduler._pleno_ended()
    for _ in range(20):
        await asyncio.sleep(0)
    assert modes == ["acceptEdits", "acceptEdits"]


def test_a_half_written_line_in_the_trail_does_not_swallow_the_next(repo, monkeypatch, clock):
    profile = load_profile(repo)
    grant = on(repo, monkeypatch)
    with open(pleno.trail_file(profile.state_dir), "a", encoding="utf-8") as fh:
        fh.write('{"ts": 1, "kind": "accion", "id": "' + grant.id + '", "what": "a med')      # a full disk
    pleno.record(profile.state_dir, grant, "orden", "orq ticket approve T-001")
    assert [a["what"] for a in actions(repo)] == ["orq ticket approve T-001"]


async def test_a_budget_change_marks_every_condition_of_the_maestro_it_went_past(repo, monkeypatch, capsys, clock, told):
    hub, scheduler = _approved(repo, "[limits]\nticket_budget_usd = 10\nticket_budget_tokens = 1000000\n")
    await _deliver(hub, scheduler)
    on(repo, monkeypatch)
    maestro(monkeypatch)
    assert cli.main(["ticket", "budget", "T-001", "--tokens", "999999999", "--motivo", "le falta mucho", "-C", str(repo)]) == 0
    assert cli.main(["ticket", "budget", "T-001", "--usd", "0.01", "--motivo", "que pare pronto", "-C", str(repo)]) == 0
    tokens, usd = [a for a in actions(repo) if a["action"] == "presupuesto"]
    assert tokens.get("skipped") and any("tokens" in s for s in tokens["skipped"]), tokens
    assert usd.get("skipped") and any("baja" in s for s in usd["skipped"]), usd
    capsys.readouterr()


async def test_worktree_prune_by_the_maestro_says_who_closed_it(repo, monkeypatch, capsys, clock, told):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    monkeypatch.setenv("FAKE_AUTHOR_DIR", "otra")
    await _deliver(hub, scheduler, "T-002")
    git(repo, "merge", "-q", "--no-edit", "orq/t-001")
    maestro(monkeypatch)
    assert cli.main(["worktree", "prune", "-C", str(repo)]) == 0
    assert hub.mailbox.get("T-001").state == M.DONE and hub.mailbox.get("T-001").history[-1].by == caller.MAESTRO
    git(repo, "merge", "-q", "--no-edit", "orq/t-002")
    on(repo, monkeypatch)
    maestro(monkeypatch)
    assert cli.main(["worktree", "prune", "-C", str(repo)]) == 0
    assert hub.mailbox.get("T-002").state == M.DONE and hub.mailbox.get("T-002").history[-1].by == pleno.BY
    capsys.readouterr()


# -- what the second audit of T-033 (T-034) found -----------------------------------------------------------------

IDENTITY = ("ORQ_MODE", "ORQ_ROLE", "ORQ_PROJECT", "ORQ_TICKET", "ORQ_AGENT", "ORQ_MODEL")


def _turned_off_during_the_gates(repo, monkeypatch, scheduler) -> None:
    """The integration gates run while the person switches full power off (from another process)."""
    async def gate(ticket_id, name, command, where, timeout, on_wait=None, **_):
        person(monkeypatch)
        assert cli.main(["piloto", "pleno", "off", "-C", str(repo)]) == 0
        return 0, "bien"

    monkeypatch.setattr(scheduler, "_run_gate", gate)


@pytest.mark.parametrize("push", [False, True])
async def test_an_integration_under_way_is_not_merged_once_its_full_power_is_over(repo, monkeypatch, tmp_path, capsys,
                                                                                  clock, told, push):
    """N2: switched off (or past its deadline) while the integration gates run: the branch does not move."""
    remote = tmp_path / "remoto.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    hub, scheduler = _approved(repo, "[gates.antes]\ncmd = 'python -c pass'\n[integrate]\ngates = ['antes']\n"
                               + ("push = true\n" if push else ""))
    await _deliver(hub, scheduler)
    before = git(repo, "rev-parse", "main")
    grant = on(repo, monkeypatch, "--horas", "2")
    maestro(monkeypatch)
    assert cli.main(["ticket", "integrate", "T-001", "--publicar", "--motivo", "sin revisor a propósito",
                     "-C", str(repo)]) == 0
    _turned_off_during_the_gates(repo, monkeypatch, scheduler)
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN and final.merged_commit is None, final.history[-1].note
    assert "poder pleno" in final.history[-1].note and "no se integr" in final.history[-1].note
    assert git(repo, "rev-parse", "main") == before
    assert git(remote, "for-each-ref") == ""                           # nothing published either
    undone = [r for r in pleno.records(hub.state_dir) if r.get("kind") == pleno.NOT_DONE]
    assert len(undone) == 1 and undone[0]["id"] == grant.id and undone[0]["ticket"] == "T-001"
    assert not [a for a in actions(repo) if a["action"] == "push"]
    assert git(repo, "branch", "--list", "orq/integra-*") == ""          # nothing left half way
    capsys.readouterr()


def test_a_trail_cut_inside_an_accented_character_is_still_read(repo, monkeypatch, capsys, clock, told):
    """N3: a full disk in the middle of «é» must not leave the trail (and switching it off) unreadable."""
    profile = load_profile(repo)
    grant = on(repo, monkeypatch, "--objetivo", "acabar el menú")
    with open(pleno.trail_file(profile.state_dir), "ab") as fh:
        fh.write('{"ts": 1, "kind": "accion", "id": "x", "what": "café'.encode("utf-8")[:-1])
    assert pleno.active_of(profile) == grant
    assert cli.main(["status", "-C", str(repo)]) == 0 and "Poder pleno: ACTIVO" in capsys.readouterr().out
    assert cli.main(["piloto", "pleno", "resumen", "-C", str(repo)]) == 0 and "acabar el menú" in capsys.readouterr().out
    assert cli.main(["piloto", "pleno", "off", "-C", str(repo)]) == 0
    assert pleno.active_of(profile) is None
    assert [r["kind"] for r in pleno.records(profile.state_dir)][-1] == "apagado"


def test_orq_run_brings_the_authors_back_when_full_power_ends(repo, monkeypatch, capsys, clock, told):
    """N4: `orq run` never calls tick(): it looks at full power by itself while its tickets work."""
    import asyncio

    from orq.core import scheduler as S
    from orq.core.models import AgentReq, Ticket

    hub, _ = _approved(repo)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", author=AgentReq(model="opus", role="autor")))
    switched: list[bool] = []

    async def back(hub, on):
        switched.append(on)
        return 1

    async def guard(self, ticket_id):
        await asyncio.sleep(0.2)                                       # its author works in the automatic mode
        pleno.turn_off(self.hub.state_dir, by="humano")                # the person, from another process
        for _ in range(100):
            if switched:
                return
            await asyncio.sleep(0.05)

    monkeypatch.setattr(autopilot, "apply_to_running", back)
    monkeypatch.setattr(S, "PLENO_LOOK_S", 0.05, raising=False)
    monkeypatch.setattr(S.Scheduler, "_guard", guard)
    on(repo, monkeypatch)
    cli.main(["run", "T-001", "-C", str(repo)])
    assert switched == [False]
    capsys.readouterr()


def test_orq_work_whose_owner_is_gone_still_looks_at_full_power(repo, monkeypatch, capsys):
    """N4: once the `orq remote` that owns it is gone, `orq work` stops calling tick(), not looking at full power."""
    import subprocess
    import sys

    from orq.core.scheduler import Scheduler

    looked: list[int] = []
    monkeypatch.setattr(Scheduler, "_pleno_ended", lambda self: looked.append(1))
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    assert cli.main(["work", "--while-pid", str(gone.pid), "-C", str(repo)]) == 0
    assert looked
    capsys.readouterr()


async def test_an_author_launched_with_full_power_goes_back_even_if_it_ended_between_two_looks(repo, monkeypatch, clock,
                                                                                              told):
    """N4: switched on and off between two looks of the open session, its authors still go back."""
    import asyncio
    from types import SimpleNamespace

    from orq.adapters.base import MODE_AUTHOR

    hub, scheduler = _approved(repo)
    on(repo, monkeypatch, "--horas", "1")
    await _deliver(hub, scheduler)                                     # its author starts in the automatic mode
    modes: list[str] = []

    class Run:
        running = True
        spec = SimpleNamespace(engine="claude", mode=MODE_AUTHOR, autopilot=True)

        async def set_mode(self, mode):
            modes.append(mode)
            return True

    hub.runs["T-001-autor-9"] = Run()
    assert cli.main(["piloto", "pleno", "off", "-C", str(repo)]) == 0
    scheduler._pleno_ended()                                           # the first look: it is already off
    for _ in range(20):
        await asyncio.sleep(0)
    assert modes == ["acceptEdits"]


def test_a_profile_change_that_will_not_be_made_is_not_listed_as_still_in_force(repo, monkeypatch, capsys, clock, told):
    """N5: a revert (or a change) refused by its reason or because it changes nothing is not written in the trail."""
    person(monkeypatch)
    for value, why in (("true", "publicar cada vez"), ("false", "no publicar esta semana"), ("true", "otra vez sí")):
        assert cli.main(["perfil", "cambiar", "integrate.push", value, "--por", why, "-C", str(repo)]) == 0
    on(repo, monkeypatch)
    maestro(monkeypatch)
    assert run("perfil", "revertir", "3", "--por", "ya", "-C", str(repo))[0] != 0          # too short a reason
    assert run("perfil", "revertir", "2", "--por", "vuelve a lo de antes", "-C", str(repo))[0] != 0   # changes nothing
    assert run("perfil", "cambiar", "integrate.push", "true", "--por", "publicar sin falta", "-C", str(repo))[0] != 0
    assert load_profile(repo).integrate.push is True
    assert [a for a in actions(repo) if a["action"] == "perfil"] == []
    capsys.readouterr()
    assert cli.main(["piloto", "pleno", "resumen", "-C", str(repo)]) == 0
    assert "(nada)" in capsys.readouterr().out.split("Sigue vigente")[1]


async def test_an_integration_the_maestro_could_ask_for_without_full_power_is_not_tied_to_it(repo, monkeypatch, capsys,
                                                                                            clock, told):
    """N6: `[integrate] by = "maestro"`, approved, clean and not published: it does not need full power."""
    hub, scheduler = _approved(repo, "[integrate]\nby = 'maestro'\n")
    await _deliver(hub, scheduler)
    _reviewed(hub)
    before = git(repo, "rev-parse", "main")
    on(repo, monkeypatch, "--horas", "1")
    maestro(monkeypatch)
    assert cli.main(["ticket", "integrate", "T-001", "-C", str(repo)]) == 0
    assert hub.mailbox.get("T-001").merge_pleno is None
    clock[0] += 2 * H                                                  # over before the lock was free
    await scheduler._guard("T-001")
    assert hub.mailbox.get("T-001").state == M.DONE and git(repo, "rev-parse", "main") != before
    capsys.readouterr()


@pytest.mark.parametrize("when", ["esperando", "compuertas"])
async def test_an_escalated_ticket_accepted_with_full_power_goes_back_to_escalated_if_it_is_not_integrated(
        repo, monkeypatch, capsys, clock, told, when):
    """N7: accepted as it was with full power, and the integration not done: nobody approved it."""
    hub, scheduler = _approved(repo, "[gates.antes]\ncmd = 'python -c pass'\n[integrate]\ngates = ['antes']\n")
    await _deliver(hub, scheduler)
    hub.mailbox.transition("T-001", M.REWORK, "el revisor pide cambios")
    hub.mailbox.transition("T-001", M.ESCALATED, "no converge: 3 → 3 hallazgos")
    on(repo, monkeypatch, "--horas", "1")
    maestro(monkeypatch)
    assert cli.main(["ticket", "integrate", "T-001", "--motivo", "lo que queda es menor", "-C", str(repo)]) == 0
    assert hub.mailbox.get("T-001").state == M.AWAITING_HUMAN
    if when == "esperando":
        clock[0] += 2 * H
    else:
        _turned_off_during_the_gates(repo, monkeypatch, scheduler)
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.ESCALATED and final.merged_commit is None, final.history[-1].note
    assert "escalado" in final.history[-1].note and final.waiting_for()["kind"] != "ready"
    # approving it still warns that its branch would be left out
    person(monkeypatch)
    assert cli.main(["ticket", "approve", "T-001", "-C", str(repo)]) == 2
    assert "rama sin integrar" in capsys.readouterr().err


def test_the_maestro_of_another_project_may_not_accept_leaning_on_this_projects_full_power(repo, tmp_path, monkeypatch,
                                                                                         capsys, clock, told):
    """N8: `orq ticket aceptar -C <this>` by the Maestro of another project counts only the person's autopilot."""
    from test_escalados import aceptar, box_of, escalated

    other = tmp_path / "otro"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    escalated(repo)
    on(repo, monkeypatch)                                              # the person's autopilot stays off
    maestro(monkeypatch)
    monkeypatch.setenv("ORQ_PROJECT", str(other))
    assert aceptar(repo) == 2 and "piloto automático está apagado" in capsys.readouterr().err
    assert box_of(repo).get("T-001").state == M.ESCALATED and actions(repo) == []
    # its own Maestro may, with full power, and it is on the trail
    monkeypatch.setenv("ORQ_PROJECT", str(repo))
    assert aceptar(repo) == 0
    assert box_of(repo).get("T-001").history[-1].by == pleno.BY
    assert any("ticket aceptar" in a["what"] for a in actions(repo))
    capsys.readouterr()


@pytest.mark.parametrize("field", ["until", "start"])
def test_a_huge_whole_number_as_a_time_is_not_active_and_nothing_blows_up(repo, monkeypatch, capsys, clock, told, field):
    """N9: float() of a whole number of 400 digits raises OverflowError, not ValueError."""
    profile = load_profile(repo)
    grant = on(repo, monkeypatch, "--horas", "2")
    data = json.loads(profile.session_file().read_text(encoding="utf-8"))
    profile.save_session(pleno={**data["pleno"], field: 10 ** 400})
    assert pleno.active_of(profile) is None
    assert cli.main(["status", "-C", str(repo)]) == 0 and "Poder pleno: apagado" in capsys.readouterr().out
    profile.save_session(pleno={**data["pleno"], field: 10 ** 400})
    assert cli.main(["piloto", "pleno", "off", "-C", str(repo)]) == 0
    # in the trail too
    grant = on(repo, monkeypatch, "--horas", "2")
    pleno.write(profile.state_dir, "alargado", id=grant.id, by="humano", start=grant.start, until=10 ** 400)
    assert pleno.active_of(profile) is None
    capsys.readouterr()


def test_no_test_inherits_the_identity_of_the_process_that_runs_the_suite():
    """N10: the suite run as a gate (ORQ_MODE=gate) or from an agent's shell: every test starts as the person."""
    import os

    assert [key for key in IDENTITY if key in os.environ] == []


async def test_reassigning_with_full_power_says_so(repo, monkeypatch, capsys, clock, told):
    from orq.core.models import AgentReq, Ticket

    hub, _ = _approved(repo)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", author=AgentReq(model="opus", role="autor")))
    on(repo, monkeypatch)
    maestro(monkeypatch)
    assert cli.main(["ticket", "reasignar", "T-001", "--agent", "claude:sonnet", "--motivo", "otro modelo",
                     "-C", str(repo)]) == 0
    ticket = hub.mailbox.get("T-001")
    assert ticket.history[-1].by == pleno.BY and ticket.reassigned["by"] == pleno.BY
    capsys.readouterr()
