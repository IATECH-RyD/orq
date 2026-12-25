"""The figures orq writes by hand, sized for large projects and long sessions: the examples of the profile, the
default waits, and what a Maestro is handed."""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

from orq import cli
from orq.config import (PROFILE_TEMPLATE, ContextSpec, EvaluacionSpec, GateSpec, Limits, MaestroSpec,
                        load_profile)
from orq.core import events as E, gpu, kit, locks, maestro as M, models, rsi, salud
from orq.core.conversations import ConversationStore, Stretch
from orq.core.events import Ev
from orq.core.hub import Hub
from orq.core.models import Decision, Ticket
from orq.ordenes import cerrojos, grafica

README = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
OTHER_README = "este README no trae ese apartado (el de la copia pública es otro documento)"


def _example(key: str, text: str = PROFILE_TEMPLATE) -> int:
    """The value ``key`` is given in the commented example of the template (or of the README)."""
    [value] = re.findall(rf"^(?:# )?{key} = (\d+)", text, re.MULTILINE)
    return int(value)


# -- the examples of the profile -------------------------------------------------------------------------------

def test_no_example_suggests_a_threshold_a_new_session_already_reads():
    with pytest.raises(ValueError) as said:
        Limits(fresh_correction_at=-1)
    [suggested] = re.findall(r"por ejemplo (\d+)", str(said.value))
    assert min(int(suggested), _example("fresh_correction_at")) >= 200_000
    assert "por encima de lo que lee una sesión nueva" in str(said.value)
    if "fresh_correction_at = " not in README:
        pytest.skip(OTHER_README)
    assert _example("fresh_correction_at", README) >= 200_000


def test_the_token_budget_example_allows_for_what_the_sum_counts():
    assert _example("ticket_budget_tokens") >= 50_000_000
    assert "incluye la caché" in PROFILE_TEMPLATE


def test_the_size_warned_about_is_the_same_in_the_default_the_template_and_the_readme():
    assert ContextSpec().warn_tokens == 25_000 == _example("warn_tokens")
    if "[context] warn_tokens" not in README:
        pytest.skip(OTHER_README)
    assert "pasan de 25.000 tokens (`[context] warn_tokens`)" in README


# -- the default waits -----------------------------------------------------------------------------------------

def test_a_gate_without_a_timeout_of_its_own_has_an_hour():
    assert GateSpec(cmd="pytest").timeout_min == 60 == _example("timeout_min")


@pytest.mark.parametrize("argv, name, value", [
    (["self-update"], "esperar", 120),
    (["ask", "--agent", "claude:haiku", "hola"], "timeout", 3600),
])
def test_the_waits_of_self_update_and_ask(argv, name, value):
    assert getattr(cli.build_parser().parse_args(argv), name) == value


@pytest.mark.parametrize("argv, said", [
    (["self-update"], "por defecto 120"),
    (["ask"], "3600 por defecto"),
    (["lock"], "estos minutos (90)"),
    (["gpu", "reserve"], "estos minutos (90)"),
])
def test_the_help_says_the_wait_it_applies(argv, said, capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args([*argv, "--help"])
    assert said in " ".join(capsys.readouterr().out.split())


class Clock:
    """``time`` as the command sees it: each pause is a minute."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def time(self) -> float:
        return self.now

    def sleep(self, _seconds: float) -> None:
        self.now += 60


@pytest.mark.parametrize("what", ["lock", "gpu"])
def test_waiting_for_a_lock_or_the_card_gives_up_after_an_hour_and_a_half(repo, monkeypatch, capsys, what):
    if what == "lock":
        locks.reserve("unity", "otro", "lo usa")
        argv = ["lock", "reserve", "--by", "yo", "--name", "unity", "--wait"]
    else:
        gpu.reserve("otro", "lo usa")
        argv = ["gpu", "reserve", "--by", "yo", "--wait"]
    clock = Clock()
    started = clock.now
    monkeypatch.setattr(cerrojos, "time", clock)
    monkeypatch.setattr(grafica, "time", clock)
    assert cli.main([*argv, "-C", str(repo)]) == 2
    assert 90 * 60 < clock.now - started <= 92 * 60
    assert "Tiempo de espera agotado" in capsys.readouterr().err


# -- the window that gathers notices -----------------------------------------------------------------------------

class Reader:
    """An idle Maestro whose last call read ``tokens``: what core/avisos.py needs of a session."""

    def __init__(self, tokens: int) -> None:
        self.tokens, self.run = tokens, object()
        self.sent: list[str] = []

    def context(self) -> tuple[int, int]:
        return self.tokens, 1_000_000

    async def send(self, text: str, internal: str | None = None) -> None:
        self.sent.append(text)


def _reader(repo, tokens: int) -> tuple[Hub, Reader]:
    hub = Hub(load_profile(repo))
    hub.maestro_session = session = Reader(tokens)
    return hub, session


async def _tick(hub: Hub, now: float) -> None:
    hub.avisos.tick(now)
    if hub.avisos._task is not None:
        await hub.avisos._task


async def test_a_maestro_that_reads_much_gets_what_arrives_within_a_minute_in_one_message(repo):
    hub, maestro = _reader(repo, 100_001)
    now = time.time()
    hub.avisos.add("T-001 te espera", now=now)
    await _tick(hub, now + 30)
    assert maestro.sent == []
    hub.avisos.add("T-002 te espera", now=now + 30)
    await _tick(hub, now + 59)
    assert maestro.sent == []
    await _tick(hub, now + 61)
    assert maestro.sent == ["[aviso de orq]\nT-001 te espera\nT-002 te espera"]


async def test_one_that_reads_little_keeps_the_three_seconds(repo):
    hub, maestro = _reader(repo, 100_000)
    now = time.time()
    hub.avisos.add("T-001 te espera", now=now)
    await _tick(hub, now + 2.5)
    assert maestro.sent == []
    await _tick(hub, now + 3.5)
    assert maestro.sent == ["[aviso de orq] T-001 te espera"]


@pytest.mark.parametrize("tokens", [20_000, 400_000])
async def test_a_permission_request_goes_at_once_whatever_the_maestro_reads(repo, tokens):
    hub, maestro = _reader(repo, tokens)
    now = time.time()
    hub.avisos.add("un agente pide permiso", at_once=True, now=now)
    await _tick(hub, now)
    assert maestro.sent == ["[aviso de orq] un agente pide permiso"]


# -- what counts as a heavy turn of the Maestro ------------------------------------------------------------------

def _turns(stretch: Stretch, *reads: int) -> Stretch:
    for read in reads:
        stretch.measure({"ok": True}, opener="persona", context=read)
    return stretch


def test_a_turn_is_heavy_by_what_the_stretch_read_on_starting():
    stretch = _turns(Stretch(engine="claude", model="opus"), 100_000, 100_000, 100_000, 200_000)
    assert stretch.heavy_turns == 0 and stretch.heavy_threshold() == 250_000        # never under the floor
    assert _turns(stretch, 250_001).heavy_turns == 1
    large = _turns(Stretch(engine="claude", model="opus"), 180_000, 190_000, 200_000, 350_000, 360_001)
    assert large.heavy_threshold() == 360_000 and large.heavy_turns == 1            # twice the first ones
    later = _turns(Stretch(engine="claude", model="opus", turns=40, heavy_turns=30), 400_000)
    assert later.first_reads == [] and later.heavy_turns == 1       # measured by an earlier version: counted anew


def test_rsi_proposes_compacting_where_the_maestro_of_this_project_gets_heavy(repo):
    (repo / "orq.toml").write_text('[project]\nname = "juego"\n[maestro]\ncompact_tokens = 0\n', encoding="utf-8")
    profile = load_profile(repo)
    store = ConversationStore(profile.state_dir / "conversations")
    conversation = store.new("claude", "opus", "high")
    _turns(conversation.stretches[-1], 180_000, 180_000, 180_000, *[400_000] * 20)
    store.save(conversation)
    store.set_current(conversation.id)
    [proposal] = rsi.compact_proposals(profile)
    assert proposal.change["value"] == 360_000 and "más de 360k" in proposal.why
    rsi.propose(profile, [proposal])
    _turns(conversation.stretches[-1], 500_000)
    store.save(conversation)
    assert rsi.compact_proposals(profile) == []                     # asked once, whatever the number is now


# -- what a new stretch of the Maestro is handed -------------------------------------------------------------------

def test_the_handover_summary_may_be_1200_words():
    assert "Hasta 1200 palabras" in M.HANDOFF_PROMPT and "300 palabras" not in M.HANDOFF_PROMPT


@pytest.mark.parametrize("spec, most", [("claude:opus@high", 30_000), ("agy:gemini-4-neon@high", 30_000),
                                        ("ollama:qwen3.8:27b@low", 2500)])
def test_the_end_of_the_dialogue_goes_word_for_word_to_the_new_stretch(repo, spec, most):
    hub = Hub(load_profile(repo))
    session = M.MaestroSession(hub, MaestroSpec.parse(spec))
    for n in range(400):
        hub.conversations.append(session.conversation.id, Ev(E.TEXT, "x", {"text": f"{n:03d} " + "y" * 190}))
    session.stretch.origin = "compacta"
    told = session._opening("sigue")
    tail = told.split("## Lo último que se dijo, literal\n")[1].split("\nSi te falta un detalle de antes")[0].strip()
    assert most - 300 < len(tail) <= most and tail.endswith("399 " + "y" * 190)
    session.detach()


@pytest.mark.parametrize("engine", ["claude", "agy"])
def test_a_long_memory_index_keeps_its_last_lines_and_says_there_are_more(repo, tmp_path, monkeypatch, engine):
    index = tmp_path / "MEMORY.md"
    index.write_text("".join(f"- hecho {n:04d} " + "z" * 90 + "\n" for n in range(500)), encoding="utf-8")
    monkeypatch.setattr(kit, "session_notes", lambda profile: ([], index))
    assert M.INDEX_CHARS[engine] == 12_000
    told = M.claude_memory_index(load_profile(repo), M.INDEX_CHARS[engine])
    body = [line for line in told.splitlines() if line.startswith("- hecho")]
    assert body[-1].startswith("- hecho 0499") and not any("hecho 0000" in line for line in body)
    assert 11_800 < sum(len(line) + 1 for line in body) <= 12_000
    assert f"(hay {500 - len(body)} líneas más antes de estas, en el archivo)" in told


def test_a_new_conversation_opens_with_every_unanswered_decision_and_says_how_many_tickets_it_leaves_out(repo):
    hub = Hub(load_profile(repo))
    for n in range(1, 41):
        hub.mailbox.create(Ticket(id=f"T-{n:03d}", title=f"tarea {n}", brief="x"))
    for n in (1, 2):
        hub.decisions.save(Decision(id=f"D-00{n}", question=f"¿Pregunta {n}?", options=["sí", "no"]))
    lines = M.project_state(hub).splitlines()
    assert [line.split()[2] for line in lines[:2]] == ["D-001", "D-002"]
    assert sum(line.startswith("- T-") for line in lines) == 28
    assert lines[-1] == "- y 12 tickets más (`orq status` los da todos)" and len(lines) == 31
    everything = M.project_state(hub, everything=True)
    assert "- T-040" in everything and "tickets más" not in everything


# -- the instructions ----------------------------------------------------------------------------------------------

def _told(repo, **evaluation) -> str:
    profile = load_profile(repo)
    profile.evaluacion = EvaluacionSpec(**evaluation)
    return " ".join(M.build_instructions(profile).split())


def test_the_instructions_take_the_exploration_figures_from_the_profile(repo):
    usual = _told(repo)
    assert "como mucho 2 a la vez" in usual and "Revisor sombra: en la mitad de los tickets" in usual
    other = _told(repo, max_abiertos=5, sombra=0.25)
    assert "como mucho 5 a la vez" in other and "Revisor sombra: en un 25 % de los tickets" in other
    assert "Revisor sombra: en todos los tickets" in _told(repo, sombra=1)


@pytest.mark.parametrize("off, gone, kept", [
    ({"max_abiertos": 0}, "Exploración:", "Revisor sombra:"),
    ({"explorar": 0}, "Exploración:", "Revisor sombra:"),
    ({"sombra": 0}, "Revisor sombra:", "Exploración:"),
])
def test_what_is_off_is_not_told(repo, off, gone, kept):
    told = _told(repo, **off)
    assert gone not in told and kept in told and "4. Lo que afirma un agente" in told


def test_no_generation_times_nor_suite_figures_are_left(repo):
    told = _told(repo)
    assert not re.search(r"~\s?\d+ s\b", told) and "~80 s" not in told
    design = (Path(__file__).parent.parent / "docs" / "proposito-y-diseno.md").read_text(encoding="utf-8")
    assert "610 pruebas" not in design and "9 minutos" not in design


# -- a lock held for long ----------------------------------------------------------------------------------------

def _long_lock(repo, holder: str, minutes: float, state: str = models.AUTHORING, integrate=None) -> bool:
    profile = load_profile(repo)
    hub = Hub(profile)
    if not hub.mailbox.list():
        hub.mailbox.create(Ticket(id="T-005", title="x", state=state, gates=["suite"]))
    gates = {"suite": GateSpec(cmd="pytest", timeout_min=40), "lint": GateSpec(cmd="lint", timeout_min=10, default=True),
             "otra": GateSpec(cmd="otra", timeout_min=500), "cierre": GateSpec(cmd="c", timeout_min=30)}
    locks.reserve("unity", holder.format(project=profile.name), "")
    try:
        problems = salud.outside_checks(hub.state_dir, profile.name, time.time() + minutes * 60, gates, integrate)
        return any(p.key.startswith("lock-long:") for p in problems)
    finally:
        locks.release("unity")


@pytest.mark.parametrize("state", [models.AUTHORING, models.WAITING_LOCK])
def test_a_working_ticket_may_hold_a_lock_as_long_as_its_gates_and_two_hours(repo, state):
    # its gates: the one it names (40) and the default one (10); the other two are not its own
    assert not _long_lock(repo, "orq {project} T-005", 40 + 10 + 120 - 1, state)
    assert _long_lock(repo, "orq {project} T-005", 40 + 10 + 120 + 1, state)


def test_while_it_integrates_the_gates_of_the_integration_count_too(repo):
    assert not _long_lock(repo, "orq {project} T-005", 40 + 10 + 30 + 120 - 1, models.MERGING, ["cierre"])
    assert _long_lock(repo, "orq {project} T-005", 40 + 10 + 30 + 120 + 1, models.MERGING, ["cierre"])


def test_anyone_else_is_pointed_out_at_an_hour_and_a_half_when_it_is_waited_for(repo):
    Hub(load_profile(repo)).mailbox.create(Ticket(id="T-005", title="x", state=models.QUEUED, locks=["unity"]))
    assert not _long_lock(repo, "ci", 89)
    assert _long_lock(repo, "ci", 91) and _long_lock(repo, "orq otro T-005", 91)


# -- the base budget orq rsi proposes ------------------------------------------------------------------------------

def test_the_proposed_base_budget_takes_each_cost_down_to_difficulty_s(repo):
    (repo / "orq.toml").write_text('[project]\nname = "juego"\n', encoding="utf-8")
    profile = load_profile(repo)
    hub = Hub(profile)
    hub.mailbox.create(Ticket(id="T-001", title="x", prior={"band": "L"}))          # no declared difficulty
    done = [{"ticket": "T-001", "state": "DONE", "cost_usd": 12.0}]                 # L by the prior: 12 / 3
    done += [{"ticket": f"T-{n:03d}", "state": "DONE", "cost_usd": 8.0, "declared_difficulty": "M"} for n in (2, 3)]
    done += [{"ticket": f"T-{n:03d}", "state": "DONE", "cost_usd": 4.0} for n in (4, 5)]
    [proposal] = rsi.budget_proposals(profile, done)
    # every one of them comes to 4 $ at difficulty S: twice that. Undivided, the base would have been 16 $
    assert proposal.change == {"op": "set", "key": "limits.ticket_budget_usd", "value": 8}
    assert "dividido por el factor de su dificultad" in proposal.why and "4.00 $" in proposal.why
