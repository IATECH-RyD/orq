"""``orq ticket tiempo`` and ``[limits] turn_timeout_min``: how long a turn of a ticket's agents may take."""

from __future__ import annotations

import pytest
from conftest import fake_argv

from orq import cli
from orq.config import PROFILE_TEMPLATE, Limits, load_profile
from orq.core import models as M, pleno
from orq.core.hub import Hub
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, ReviewReq, Ticket
from orq.core.scheduler import Scheduler
from orq.ordenes import comun, ticket_ajustes


def _box(repo) -> Mailbox:
    return Mailbox(load_profile(repo).state_dir / "mailbox")


def _ticket(repo, **changes) -> Ticket:
    base = dict(id="T-001", kind="implement", title="exportar", author=AgentReq(model="opus", role="autor"),
                reviews=[ReviewReq(engine="agy", model="gemini-4-neon", role="revisor")])
    return _box(repo).create(Ticket(**{**base, **changes}))


def _time(repo, *args: str) -> int:
    return cli.main(["ticket", "tiempo", "T-001", *args, "-C", str(repo)])


def _minutes(repo) -> list[float]:
    ticket = _box(repo).get("T-001")
    return [req.timeout_min for req in (ticket.author, *ticket.reviews) if req]


def test_it_says_it_and_changes_it_for_the_author_and_the_reviewers_and_the_history_keeps_it(repo, capsys):
    _ticket(repo)
    assert _time(repo) == 0
    assert "autor 120 min, revisor 120 min" in capsys.readouterr().out
    assert _time(repo, "--min", "240", "--motivo", "compila durante horas") == 0
    assert "antes: autor 120 min" in capsys.readouterr().out
    assert _minutes(repo) == [240, 240]
    line = _box(repo).get("T-001").history[-1]
    assert line.aside and line.by == "humano" and "240 min" in line.note and "compila durante horas" in line.note
    lines = len(_box(repo).get("T-001").history)
    assert _time(repo, "--min", "240", "--motivo", "otra vez") == 0
    assert "no cambia nada" in capsys.readouterr().out and len(_box(repo).get("T-001").history) == lines
    assert cli.main(["ticket", "show", "T-001", "-C", str(repo)]) == 0
    assert "tiempo por turno: autor 240 min" in capsys.readouterr().out


@pytest.mark.parametrize("minutes", ("0", "-5", "nan", "inf"))
def test_a_time_that_makes_no_sense_is_refused(repo, capsys, minutes):
    _ticket(repo)
    assert _time(repo, f"--min={minutes}", "--motivo", "x") == 2
    assert "no vale" in capsys.readouterr().err and _minutes(repo) == [120, 120]


@pytest.mark.parametrize("state", (M.DONE, M.CANCELLED, M.MERGING))
def test_not_once_closed_nor_while_it_is_integrated(repo, capsys, state):
    _ticket(repo, state=state)
    assert _time(repo, "--min", "60") == 2 and "Error:" in capsys.readouterr().err
    assert _minutes(repo) == [120, 120]


def test_a_ticket_agent_never_may_and_the_maestro_may_saying_why(repo, monkeypatch, capsys):
    _ticket(repo)
    for mode in ("author", "readonly", "gate"):
        monkeypatch.setenv("ORQ_MODE", mode)
        for args in ((), ("--min", "600", "--motivo", "quiero más")):
            assert _time(repo, *args) == 2
            assert "un agente de un ticket no cambia el tiempo" in capsys.readouterr().err
    monkeypatch.setenv("ORQ_MODE", "maestro")
    assert _time(repo, "--min", "200") == 2 and "--motivo" in capsys.readouterr().err
    assert _minutes(repo) == [120, 120]
    assert _time(repo, "--min", "200", "--motivo", "tarda") == 0
    assert _minutes(repo) == [200, 200] and _box(repo).get("T-001").history[-1].by == "maestro"


def test_with_full_power_it_is_written_in_its_trail(repo, monkeypatch):
    _ticket(repo)
    seen = []
    monkeypatch.setenv("ORQ_MODE", "maestro")
    for module in (cli, comun, ticket_ajustes):
        monkeypatch.setattr(module, "_pleno_for", lambda args, who=None: {"id": "p"})
    monkeypatch.setattr(pleno, "record", lambda *a, **kw: seen.append((a[3], kw)))
    assert _time(repo, "--min", "200", "--motivo", "tarda") == 0
    assert seen == [("orq ticket tiempo T-001 --min 200", {"motivo": "tarda", "ticket": "T-001"})]


async def test_a_turn_under_way_keeps_its_time_and_the_next_one_has_the_new(repo, monkeypatch, capsys):
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author"})
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="x", max_rounds=0,
                              author=AgentReq(model="opus", role="autor")))
    real, seen = hub.spawn, []

    async def spawn(spec, message=None, **kw):
        seen.append(spec.turn_s)
        run = await real(spec, message, **kw)
        if len(seen) == 1:                      # its author is at work, and its pass read the ticket long ago
            assert _box(repo).get("T-001").state == M.AUTHORING
            assert _time(repo, "--min", "300", "--motivo", "tarda") == 0
            assert "vale desde el siguiente" in capsys.readouterr().out
            assert cli.main(["ticket", "note", "T-001", "revisa esto", "-C", str(repo)]) == 0
            assert run.spec.turn_s == 120 * 60 and run.running
        return run

    monkeypatch.setattr(hub, "spawn", spawn)
    final = await Scheduler(hub).run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN, final.history[-1].note
    assert seen == [120 * 60, 300 * 60]         # the note gave it a second turn in the same pass
    assert final.author.timeout_min == 300


def _new(repo, *args: str) -> list[float]:
    assert cli.main(["ticket", "new", "--kind", "research", "--title", "mirar", "--id", "T-001", "--agent", "claude:haiku", "--brief", "mira",
                     *args, "-C", str(repo)]) == 0
    return _minutes(repo)


@pytest.mark.parametrize("toml, args, minutes", (
    ("", (), 120), ("[limits]\nturn_timeout_min = 300\n", (), 300),
    ("[limits]\nturn_timeout_min = 300\n", ("--timeout-min", "45"), 45)))
def test_a_new_ticket_takes_the_profiles_unless_told(repo, toml, args, minutes):
    if toml:
        (repo / "orq.toml").write_text(toml, encoding="utf-8")
    assert _new(repo, *args) == [minutes]


def test_the_key_its_default_and_its_line_in_the_template():
    assert Limits().turn_timeout_min == 120 and "# turn_timeout_min = 120 " in PROFILE_TEMPLATE


@pytest.mark.parametrize("value", ("0", "-3", "nan"))
def test_the_key_refuses_what_makes_no_sense(repo, value):
    (repo / "orq.toml").write_text("[limits]\nmax_agents_per_lab = 2\n", encoding="utf-8")
    with pytest.raises(SystemExit) as refused:
        cli.main(["perfil", "cambiar", "limits.turn_timeout_min", value, "--por", "probar un valor inválido", "-C", str(repo)])
    assert "turn_timeout_min" in str(refused.value)
