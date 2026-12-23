"""A ticket's budget by its difficulty, raised by the Maestro within a ceiling, learnt by ``orq rsi`` (core/presupuesto.py)."""

from __future__ import annotations

import asyncio
import json

import pytest
from conftest import deliver_notices

from orq import cli
from orq.config import Limits, load_profile
from orq.core import perfil, presupuesto, rsi
from orq.core import models as M
from orq.core.hub import Hub
from orq.core.mailbox import Mailbox
from orq.core.models import RunRecord, Ticket
from orq.core.scheduler import Scheduler


@pytest.fixture
def proyecto(repo):
    (repo / "orq.toml").write_text("[project]\nname = \"demo\"\n\n[limits]\nticket_budget_usd = 4\n", encoding="utf-8")
    return repo


def box_of(repo) -> Mailbox:
    return Mailbox(load_profile(repo).state_dir / "mailbox")


def as_maestro(monkeypatch) -> None:
    monkeypatch.setenv("ORQ_MODE", "maestro")
    monkeypatch.setenv("ORQ_ROLE", "maestro")


def as_author(monkeypatch) -> None:
    monkeypatch.setenv("ORQ_MODE", "author")
    monkeypatch.setenv("ORQ_ROLE", "autor")


def as_person(monkeypatch) -> None:
    monkeypatch.delenv("ORQ_MODE", raising=False)
    monkeypatch.delenv("ORQ_ROLE", raising=False)


def budget(repo, *argv) -> int:
    return cli.main(["ticket", "budget", *argv, "-C", str(repo)])


# -- 1. by difficulty --------------------------------------------------------------------------------------------

def test_the_default_goes_by_the_difficulty_declared_or_orq_s_prior():
    limits = Limits(ticket_budget_usd=4, ticket_budget_tokens=1000)
    assert presupuesto.of(Ticket(id="T-1", title="x", difficulty="S"), limits).usd == 4
    assert presupuesto.of(Ticket(id="T-2", title="x", difficulty="M"), limits).usd == 8
    large = presupuesto.of(Ticket(id="T-3", title="x", difficulty="L"), limits)
    assert large.usd == 12 and large.tokens == 3000
    assert large.why_default() == "4 $ × 3 por L"
    # without a declared one, orq's prior; the declared one wins over it
    prior = presupuesto.of(Ticket(id="T-4", title="x", prior={"band": "M"}), limits)
    assert prior.usd == 8 and "previa de orq" in prior.why_default()
    assert presupuesto.of(Ticket(id="T-5", title="x", difficulty="S", prior={"band": "L"}), limits).usd == 4
    # neither: the profile's, × 1
    plain = presupuesto.of(Ticket(id="T-6", title="x"), limits)
    assert plain.usd == 4 and "sin dificultad" in plain.why_default()


def test_the_factors_come_from_the_profile_and_what_it_leaves_out_keeps_its_default(proyecto):
    (proyecto / "orq.toml").write_text("[project]\nname = \"demo\"\n\n[limits]\nticket_budget_usd = 4\n"
                                       "budget_factor = { L = 5 }\n", encoding="utf-8")
    limits = load_profile(proyecto).limits
    assert limits.budget_factor == {"S": 1.0, "M": 2.0, "L": 5.0}
    assert presupuesto.of(Ticket(id="T-1", title="x", difficulty="L"), limits).usd == 20
    with pytest.raises(ValueError):
        Limits(budget_factor={"XL": 4})
    with pytest.raises(ValueError):
        Limits(budget_factor={"M": 0})


def test_a_budget_set_by_hand_wins_and_show_says_where_it_comes_from(proyecto, monkeypatch, capsys):
    as_person(monkeypatch)
    box = box_of(proyecto)
    box.create(Ticket(id="T-001", title="x", difficulty="L"))
    assert cli.main(["ticket", "show", "T-001", "-C", str(proyecto)]) == 0
    assert "presupuesto: 12 $ (4 $ × 3 por L)" in capsys.readouterr().out
    assert budget(proyecto, "T-001", "--usd", "5") == 0                 # the person may lower it too
    capsys.readouterr()
    assert presupuesto.of(box.get("T-001"), load_profile(proyecto).limits).usd == 5
    assert cli.main(["ticket", "show", "T-001", "-C", str(proyecto)]) == 0
    assert "5 $, puesto a mano (sin eso serían 12 $: 4 $ × 3 por L)" in capsys.readouterr().out
    view = presupuesto.view(box.get("T-001"), load_profile(proyecto).limits)
    assert view["manual"] and view["usd"] == 5 and view["default_usd"] == 12 and view["maestro_max_usd"] == 36


# -- 2. the Maestro raises it ---------------------------------------------------------------------------------

def test_the_maestro_raises_it_up_to_its_ceiling_with_a_reason(proyecto, monkeypatch, capsys):
    box = box_of(proyecto)
    box.create(Ticket(id="T-001", title="x", difficulty="M"))           # 8 $; ceiling 3 × 8 = 24 $
    as_maestro(monkeypatch)
    assert budget(proyecto, "T-001", "--usd", "12", "--motivo", "le falta un test y va bien") == 0
    ticket = box.get("T-001")
    assert ticket.budget_usd == 12
    assert ticket.history[-1].by == "maestro"
    assert ticket.history[-1].note == "el Maestro subió el presupuesto a 12 $: le falta un test y va bien"
    capsys.readouterr()
    # above the ceiling it is refused and told to ask the person
    with pytest.raises(SystemExit, match="pídeselo a la persona"):
        budget(proyecto, "T-001", "--usd", "25", "--motivo", "más")
    assert box.get("T-001").budget_usd == 12
    # exactly the ceiling is allowed
    assert budget(proyecto, "T-001", "--usd", "24", "--motivo", "el último paso") == 0
    # it only raises
    with pytest.raises(SystemExit, match="solo puedes subirlo"):
        budget(proyecto, "T-001", "--usd", "10", "--motivo", "menos")
    # what it sees without a value says how far it may go
    capsys.readouterr()
    assert budget(proyecto, "T-001") == 0
    assert "hasta 24 $" in capsys.readouterr().out


def test_the_maestro_must_say_why(proyecto, monkeypatch):
    box = box_of(proyecto)
    box.create(Ticket(id="T-001", title="x", difficulty="S"))
    as_maestro(monkeypatch)
    with pytest.raises(SystemExit, match="--motivo"):
        budget(proyecto, "T-001", "--usd", "6")
    with pytest.raises(SystemExit, match="--motivo"):
        budget(proyecto, "T-001", "--usd", "6", "--motivo", "   ")
    assert box.get("T-001").budget_usd == 0


def test_without_a_default_the_maestro_may_not_raise_it(repo, monkeypatch):
    (repo / "orq.toml").write_text("[project]\nname = \"demo\"\n", encoding="utf-8")   # no budget in the profile
    box_of(repo).create(Ticket(id="T-001", title="x", difficulty="S"))
    as_maestro(monkeypatch)
    with pytest.raises(SystemExit, match="pídeselo a la persona"):
        budget(repo, "T-001", "--usd", "6", "--motivo", "va bien")


def test_an_author_or_a_reviewer_may_not_touch_it(proyecto, monkeypatch, capsys):
    from orq.adapters import agy as agy_adapter, claude as claude_adapter
    from orq.adapters.base import MAESTRO_ONLY, PERSON_ONLY
    from orq.core import caller

    box_of(proyecto).create(Ticket(id="T-001", title="x", difficulty="S"))
    as_author(monkeypatch)
    assert budget(proyecto, "T-001", "--usd", "6", "--motivo", "me falta") == 2
    assert "es de la persona" in capsys.readouterr().err
    assert box_of(proyecto).get("T-001").budget_usd == 0
    monkeypatch.setenv("ORQ_ROLE", "revisor")
    assert budget(proyecto, "T-001", "--usd", "6", "--motivo", "me falta") == 2
    # and every engine's deny rules for its agents close it
    assert "ticket budget" in MAESTRO_ONLY and "ticket budget" in PERSON_ONLY
    assert "Bash(orq ticket budget*)" in claude_adapter.AGENT_DENIED
    assert any("ticket budget" in rule for rule in agy_adapter.AUTHOR_DENY)
    assert caller.refusal("ticket budget", "agente:autor") is not None
    # even called directly, the module refuses an agent
    profile = load_profile(proyecto)
    with pytest.raises(SystemExit, match="un agente"):
        presupuesto.change(box_of(proyecto), profile, "T-001", usd=6, tokens=None, by="agente:autor", reason="x")


def test_the_maestro_may_not_raise_its_own_ceiling_through_the_profile():
    assert perfil.sensitive(perfil.Change("set", "limits.maestro_budget_max", 50))
    assert not perfil.sensitive(perfil.Change("set", "limits.budget_factor.L", 4))


# -- the 80 % notice reaches the Maestro --------------------------------------------------------------------

class FakeMaestro:
    def __init__(self) -> None:
        self.run = object()
        self.sent: list[tuple[str, str | None]] = []

    async def send(self, text: str, internal: str | None = None) -> None:
        self.sent.append((text, internal))


async def test_at_80_percent_the_maestro_is_told_the_exact_command(proyecto):
    hub = Hub(load_profile(proyecto))
    maestro = FakeMaestro()
    hub.maestro_session = maestro
    run = RunRecord(agent_id="a", role="autor", engine="claude", model="sonnet", cost_usd=7.0)
    hub.mailbox.create(Ticket(id="T-001", title="x", difficulty="M", runs=[run]))      # 7 of 8 $
    scheduler = Scheduler(hub)
    scheduler._check_budget("T-001")
    scheduler._check_budget("T-001")                                   # once per ticket and budget
    await deliver_notices(hub)
    assert len(maestro.sent) == 1
    text, internal = maestro.sent[0]
    assert internal == "aviso" and "T-001 lleva el 88 % de su presupuesto" in text
    assert 'orq ticket budget T-001 --usd 12 --motivo "' in text and "tu techo para él: 24 $" in text
    assert "da vueltas sin avanzar" in text


async def test_below_80_percent_nobody_is_told(proyecto):
    hub = Hub(load_profile(proyecto))
    maestro = FakeMaestro()
    hub.maestro_session = maestro
    run = RunRecord(agent_id="a", role="autor", engine="claude", model="sonnet", cost_usd=2.0)
    hub.mailbox.create(Ticket(id="T-001", title="x", difficulty="M", runs=[run]))
    Scheduler(hub)._check_budget("T-001")
    await deliver_notices(hub)
    assert maestro.sent == []


def test_at_its_ceiling_the_notice_says_to_ask_the_person():
    limits = Limits(ticket_budget_usd=4)
    ticket = Ticket(id="T-001", title="x", difficulty="S", budget_usd=12)
    text = presupuesto.near_text(ticket, presupuesto.of(ticket, limits), 11.0, 0)
    assert "pídeselo a la persona" in text and "--usd" not in text


# -- 3. orq rsi learns from the raises ---------------------------------------------------------------------------

def _worked(box: Mailbox, tid: str, difficulty: str, cost: float, kind: str = "implement", state: str = M.DONE) -> None:
    run = RunRecord(agent_id="a", role="autor", engine="claude", model="sonnet", cost_usd=cost)
    box.create(Ticket(id=tid, title="x", kind=kind, difficulty=difficulty, runs=[run], state=state))


def test_every_raise_is_recorded_with_kind_and_difficulty_and_one_that_was_not_needed_proposes_nothing(proyecto, monkeypatch):
    profile = load_profile(proyecto)
    box = box_of(proyecto)
    for n, cost in enumerate((10.0, 4.0, 11.0, 5.0, 10.5)):
        _worked(box, f"T-00{n + 1}", "L", cost)
    as_person(monkeypatch)
    for tid in ("T-001", "T-003"):
        assert budget(proyecto, tid, "--usd", "14") == 0                 # the person raised two from 12 $
    as_maestro(monkeypatch)
    assert budget(proyecto, "T-005", "--usd", "14", "--motivo", "le falta poco") == 0
    log = presupuesto.raises(profile.state_dir)
    assert [(e["ticket"], e["by"], e["kind"], e["band"], e["before_usd"], e["after_usd"]) for e in log] == [
        ("T-001", "humano", "implement", "L", 12, 14), ("T-003", "humano", "implement", "L", 12, 14),
        ("T-005", "maestro", "implement", "L", 12, 14)]
    # three of the last five L were raised, but all of them ended within the 12 $ they had: × 3 already did
    assert not [p for p in rsi.analyse(load_profile(proyecto))[0] if p.kind == "presupuesto"]


def test_rsi_proposal_rounds_up_to_what_would_have_done(proyecto, monkeypatch):
    profile = load_profile(proyecto)
    box = box_of(proyecto)
    for n, cost in enumerate((13.0, 4.0, 15.5, 5.0, 14.0)):
        _worked(box, f"T-00{n + 1}", "L", cost)
    as_person(monkeypatch)
    for tid in ("T-001", "T-003", "T-005"):
        assert budget(proyecto, tid, "--usd", "16") == 0
    fresh, _ = rsi.analyse(load_profile(proyecto))
    found = [p for p in fresh if p.kind == "presupuesto"]
    assert len(found) == 1
    assert found[0].change == {"op": "set", "key": "limits.budget_factor.L", "value": 4}        # ceil(15.5 / 4)
    assert "T-001, T-003, T-005" in found[0].why
    # it is applied like every other rsi proposal, through orq perfil
    rsi.propose(profile, fresh)
    as_maestro(monkeypatch)
    assert cli.main(["rsi", "aplicar", found[0].id, "-C", str(proyecto)]) == 0
    assert load_profile(proyecto).limits.budget_factor == {"S": 1.0, "M": 2.0, "L": 4.0}
    # and once applied it is not proposed again
    assert not [p for p in rsi.analyse(load_profile(proyecto))[0] if p.kind == "presupuesto"]


def test_rsi_proposes_the_base_when_s_tickets_fall_short(proyecto, monkeypatch):
    box = box_of(proyecto)
    for n, cost in enumerate((5.2, 5.6, 4.6)):
        _worked(box, f"T-00{n + 1}", "S", cost, kind="research")
    as_person(monkeypatch)
    for n in range(3):
        assert budget(proyecto, f"T-00{n + 1}", "--usd", "6") == 0
    found = [p for p in rsi.analyse(load_profile(proyecto))[0] if p.kind == "presupuesto"]
    assert [p.change for p in found] == [{"op": "set", "key": "limits.ticket_budget_usd", "value": 6}]


def test_without_a_pattern_rsi_proposes_nothing(proyecto, monkeypatch):
    box = box_of(proyecto)
    for n, cost in enumerate((13.0, 4.0, 15.5, 5.0, 6.0)):
        _worked(box, f"T-00{n + 1}", "L", cost)
    _worked(box, "T-006", "M", 9.0)
    as_person(monkeypatch)
    # two of five L, and one M: not enough of one kind and difficulty
    for tid in ("T-001", "T-003", "T-006"):
        assert budget(proyecto, tid, "--usd", "16") == 0
    # a raise of one of another kind does not count with these
    _worked(box, "T-007", "L", 14.0, kind="research")
    assert budget(proyecto, "T-007", "--usd", "16") == 0
    assert not [p for p in rsi.analyse(load_profile(proyecto))[0] if p.kind == "presupuesto"]
    # setting a limit where there was none is not a raise
    (proyecto / "orq.toml").write_text("[project]\nname = \"demo\"\n", encoding="utf-8")
    _worked(box, "T-008", "L", 1.0)
    assert budget(proyecto, "T-008", "--usd", "16") == 0
    assert [e["ticket"] for e in presupuesto.raises(load_profile(proyecto).state_dir)] == ["T-001", "T-003", "T-006", "T-007"]


def test_a_raise_from_the_phone_is_recorded_too(proyecto):
    profile = load_profile(proyecto)
    ticket = Ticket(id="T-001", title="x", difficulty="M")
    before = presupuesto.of(ticket, profile.limits)
    ticket.budget_usd = 10
    entry = presupuesto.record_raise(profile.state_dir, ticket, before, presupuesto.of(ticket, profile.limits), "humano")
    assert entry and entry["before_usd"] == 8 and entry["after_usd"] == 10
    line = json.loads((profile.state_dir / "presupuesto.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert line["band"] == "M" and line["by"] == "humano"


def test_with_dollars_and_tokens_the_notice_speaks_of_the_limit_that_is_near():
    # a project with Claude and agy: a ticket of agy spends tokens and no dollars
    limits = Limits(ticket_budget_usd=4, ticket_budget_tokens=1_000_000)
    ticket = Ticket(id="T-001", title="x", difficulty="M")                 # 8 $ and 2.000.000 tokens
    b = presupuesto.of(ticket, limits)
    text = presupuesto.near_text(ticket, b, 0.0, 1_700_000)
    assert "lleva el 85 %" in text and "1.700.000 tokens de 2.000.000 tokens" in text and "0.00 $" not in text
    assert "`orq ticket budget T-001 --tokens 3000000 --motivo" in text and "--usd" not in text
    # dollars near, tokens not: --usd only
    text = presupuesto.near_text(ticket, b, 7.0, 100)
    assert "7.00 $ de 8 $" in text and "--usd 12 --motivo" in text and "--tokens" not in text
    # both near: both, in one command
    text = presupuesto.near_text(ticket, b, 7.0, 1_700_000)
    assert "--usd 12 --tokens 3000000 --motivo" in text
    # tokens near and already at the ceiling: ask the person for them
    at_top = Ticket(id="T-002", title="x", difficulty="M", budget_tokens=6_000_000)
    text = presupuesto.near_text(at_top, presupuesto.of(at_top, limits), 0.0, 5_000_000)
    assert "En tokens ya está en tu techo" in text and "--tokens" not in text and "--usd" not in text


async def test_an_agy_ticket_near_its_tokens_tells_the_maestro_to_raise_tokens(proyecto):
    (proyecto / "orq.toml").write_text("[project]\nname = \"demo\"\n\n[limits]\nticket_budget_usd = 4\n"
                                       "ticket_budget_tokens = 1000000\n", encoding="utf-8")
    hub = Hub(load_profile(proyecto))
    maestro = FakeMaestro()
    hub.maestro_session = maestro
    run = RunRecord(agent_id="a", role="autor", engine="agy", model="gemini", cost_usd=0.0, tokens_in=850_000, tokens_out=50_000)
    hub.mailbox.create(Ticket(id="T-001", title="x", difficulty="S", runs=[run]))
    Scheduler(hub)._check_budget("T-001")
    await deliver_notices(hub)
    assert len(maestro.sent) == 1 and "--tokens 1500000" in maestro.sent[0][0] and "--usd" not in maestro.sent[0][0]
