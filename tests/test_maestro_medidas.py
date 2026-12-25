"""What orq measures of its Maestro (turns, tokens, cost), ``orq status``'s line about it, ``[maestro]
compact_tokens`` and the proposal of ``orq rsi`` to switch it on."""

from __future__ import annotations

import asyncio
import json
import time
import tomllib
from pathlib import Path

import pytest
from conftest import deliver_notices, fake_argv

from orq import cli
from orq.config import COMPACT_TOKENS, PROFILE_TEMPLATE, MaestroSpec, load_profile
from orq.core import events as E, pendientes, perfil, rsi
from orq.core.conversations import PERSON_TURN, ConversationStore, Stretch
from orq.core.events import Ev
from orq.core.hub import Hub
from orq.core.maestro import MAESTRO_ID, MaestroSession
from orq.core.models import Decision, Ticket
from orq.core.scheduler import COMPACT_GAP_S, COMPACT_GAP_TURNS, Scheduler

OPUS = "claude:opus@high"
NEON = "agy:gemini-4-neon@high"
SPARK = "codex:gpt-5.3-codex@high"


@pytest.fixture(autouse=True)
def no_real_quota_calls(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)


def new_hub(repo) -> tuple[Hub, list[str]]:
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "ok"})
    notes: list[str] = []
    hub.subscribe(lambda ev: notes.append(ev.summary) if ev.kind == E.STATUS and ev.data.get("orq") else None)
    return hub, notes


async def say(session: MaestroSession, text: str) -> None:
    await session.send(text)
    await session.run.wait_turn()


def status_line(repo, capsys) -> list[str]:
    assert cli.main(["status", "-C", str(repo)]) == 0
    return [line for line in capsys.readouterr().out.splitlines() if line.startswith("Maestro:")]


# -- measuring ---------------------------------------------------------------

async def test_a_conversation_counts_its_turns_tokens_and_cost_and_keeps_them_when_reopened(repo, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_INPUT_TOKENS", "180000")
    monkeypatch.setenv("FAKE_SESSION", "la-misma-sesion")
    assert status_line(repo, capsys) == []                              # nothing measured: no line
    hub, _ = new_hub(repo)
    maestro = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(maestro, "empieza")
    hub.avisos.add("T-001 te espera")
    await deliver_notices(hub)
    await maestro.run.wait_turn()
    hub.avisos.add("T-002 te espera")
    await say(maestro, "y ahora esto")             # the notice travels inside the person's message: their turn
    stretch = maestro.conversation.stretches[-1]
    assert (stretch.turns, stretch.notice_turns, stretch.person_turns) == (3, 1, 2)
    assert stretch.read_tokens == 3 * 180_000 and stretch.cache_tokens == 0
    assert stretch.cost_usd == pytest.approx(0.03)      # the CLI reports 0.01, 0.02, 0.03: the session's totals
    assert stretch.heavy_turns == 0 and stretch.peak_tokens == 180_000      # what it read on starting is not heavy
    maestro.detach()
    await maestro.close()

    monkeypatch.setenv("FAKE_COST_USD", "0.05")
    hub, _ = new_hub(repo)                              # orq closed and opened again
    back = MaestroSession(hub, MaestroSpec.parse(OPUS))
    await say(back, "sigo")
    saved = ConversationStore(hub.state_dir / "conversations").current().stretches[-1]
    assert (saved.turns, saved.person_turns) == (4, 3) and saved.cost_usd == pytest.approx(0.05)
    back.detach()
    await back.close()
    assert status_line(repo, capsys) == [
        "Maestro: 4 turnos (1 por avisos), lee 180 k por llamada, 0,05 USD; por quién abrió el turno: "
        "persona (3): 0,04 USD, entrada 540 k (0 de caché), salida 60 · "
        "avisos (1): 0,01 USD, entrada 180 k (0 de caché), salida 20"]


def test_claude_and_agy_report_running_totals_and_each_turn_counts_what_they_grew_by():
    claude = Stretch(engine="claude", model="opus")
    # one process: ``cost_usd`` is what was spent since it started, ``cost_total_usd`` the session's
    for spent, total in ((0.5, 0.5), (1.5, 1.5)):
        claude.measure({"ok": True, "cost_usd": spent, "cost_total_usd": total, "input_tokens": 1000,
                        "cache_read_tokens": 800}, opener=PERSON_TURN, context=900)
    assert claude.cost_usd == pytest.approx(1.5) and (claude.read_tokens, claude.cache_tokens) == (2000, 1600)

    agy = Stretch(engine="agy", model="gemini-4-neon")
    # agy: totals of the conversation, the cache left out of the input; the first of a resumed one brings its share
    agy.measure({"ok": True, "input_tokens": 100, "cache_read_tokens": 300, "input_total": 5000, "cache_total": 9000},
                opener="aviso", context=100)
    agy.measure({"ok": True, "input_tokens": 250, "cache_read_tokens": 700, "input_total": 5150, "cache_total": 9400},
                opener=None, context=100)
    assert (agy.read_tokens, agy.cache_tokens) == (400 + 550, 300 + 400) and agy.cost_usd == 0
    assert (agy.turns, agy.notice_turns, agy.person_turns) == (2, 1, 0)

    local = Stretch(engine="ollama", model="qwen3.8:27b")           # Claude Code prices it at a list rate: not money
    local.measure({"ok": True, "cost_usd": 0.0, "cost_total_usd": 3.0, "input_tokens": 10}, opener=None, context=10)
    assert local.cost_usd == 0 and local.read_tokens == 10

    failed = Stretch(engine="claude", model="opus")                  # a turn that failed is a turn, not a heavy one
    failed.measure({"ok": False}, opener=PERSON_TURN, context=900_000)
    assert (failed.turns, failed.heavy_turns) == (1, 0)


@pytest.mark.parametrize("spec, turns", [(OPUS, [PERSON_TURN]), (NEON, [PERSON_TURN, "aviso"])])
async def test_a_message_sent_mid_turn_is_its_own_turn_only_where_the_cli_opens_one(repo, spec, turns):
    hub, _ = new_hub(repo)
    maestro = MaestroSession(hub, MaestroSpec.parse(spec))
    hub.emit(Ev(E.USER, "hola", {"text": "hola"}, agent_id=MAESTRO_ID))
    hub.emit(Ev(E.USER, "aviso", {"text": "aviso", "internal": "aviso"}, agent_id=MAESTRO_ID))
    seen = []
    measure = Stretch.measure
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Stretch, "measure", lambda self, data, **kw: (seen.append(kw["opener"]), measure(self, data, **kw)))
        for _ in turns:
            hub.emit(Ev(E.RESULT, "turno terminado", {"ok": True}, agent_id=MAESTRO_ID))
    assert seen == turns and maestro._openers == []
    maestro.detach()


def test_the_line_leaves_out_what_the_engine_does_not_say(repo):
    store = ConversationStore(repo / "conversations")
    conversation = store.new("agy", "gemini-4-neon", None)
    conversation.stretches[-1].turns, conversation.context_tokens = 1, 80_000
    assert conversation.measured_line() == (
        "Maestro: 1 turno (0 por avisos), lee 80 k por llamada (sin contar la caché); por quién abrió el turno: sin medir")
    conversation.stretches[-1].engine = "codex"                     # its figure is a whole turn's sum
    assert conversation.measured_line() == "Maestro: 1 turno (0 por avisos); por quién abrió el turno: sin medir"


# -- compacting by size ------------------------------------------------------

@pytest.mark.parametrize("keys, tokens, causes", [
    ("compact_tokens = 150000", 150_001, ["compact_tokens = 150000"]),
    ("compact_tokens = 150000", 150_000, []),                                       # «more than»
    ("compact_at = 0.3\ncompact_tokens = 500000", 420_000, ["compact_at = 0.3"]),   # either one is enough
    ("compact_at = 0.9\ncompact_tokens = 150000", 420_000, ["compact_tokens = 150000"]),
    ("compact_at = 0.3\ncompact_tokens = 150000", 420_000, ["compact_at = 0.3", "compact_tokens = 150000"]),
    ("compact_at = 0.9\ncompact_tokens = 500000", 420_000, []),
    ("", 120_001, ["compact_tokens = 120000"]),                                     # orq's default
    ("", 120_000, []),
    ("compact_at = 0.9", 420_000, []),                                              # its own choice: only that one
    ("compact_reread_tokens = 90000000", 420_000, []),
    ("compact_tokens = 0", 990_000, []),
    ("compact_at = 0\ncompact_tokens = 0", 990_000, []),
])
async def test_a_maestro_is_compacted_in_a_pause_by_either_key(repo, monkeypatch, keys, tokens, causes):
    (repo / "orq.toml").write_text(f"[maestro]\n{keys}\n", encoding="utf-8")
    assert await compactions(repo, monkeypatch, OPUS, tokens) == causes


async def test_codex_is_not_compacted_by_size(repo, monkeypatch):
    (repo / "orq.toml").write_text("[maestro]\ncompact_tokens = 150000\n", encoding="utf-8")
    assert await compactions(repo, monkeypatch, SPARK, 900_000) == []


async def compactions(repo, monkeypatch, spec: str, tokens: int) -> list[str]:
    """What the note names as causes when an idle Maestro that reads ``tokens`` is looked at; [] if it is left."""
    hub, notes = new_hub(repo)
    scheduler = Scheduler(hub)
    maestro = MaestroSession(hub, MaestroSpec.parse(spec))
    await say(maestro, "empieza")
    asked = []

    async def compact():
        asked.append(True)
        return "hecho"

    monkeypatch.setattr(maestro, "compact_in_a_pause", compact)
    monkeypatch.setattr(maestro, "context", lambda: (tokens, 1_000_000))
    view = hub.fleet.agents[MAESTRO_ID]
    view.state, view.state_since = "LISTO", time.time() - 300
    scheduler._compact_in_a_pause()
    await asyncio.sleep(0.05)
    maestro.detach()
    await maestro.close()
    said = [n for n in notes if "y está libre: " in n]
    assert len(said) == len(asked) <= 1
    return [c.strip() for c in said[0].split("([maestro] ")[1].removesuffix(").").split(" y [maestro] ")] if said else []


def test_the_key_is_in_the_template_validated_and_the_maestros_to_change(repo):
    (repo / "orq.toml").write_text("[project]\nname = \"juego\"\n", encoding="utf-8")
    profile = load_profile(repo)
    assert profile.maestro_compact_tokens == COMPACT_TOKENS == 120_000
    assert f"# compact_tokens = {COMPACT_TOKENS} " in PROFILE_TEMPLATE and "Encendido con este valor" in PROFILE_TEMPLATE
    for wrong in (-1, "mucho", 1.5, True):
        with pytest.raises(perfil.PerfilError, match="maestro_compact_tokens"):
            perfil.change(profile, perfil.Change("set", "maestro.compact_tokens", wrong, why="una prueba del tope"),
                          "maestro")
    what = perfil.Change("set", "maestro.compact_tokens", 200_000, why="lee demasiado en cada llamada")
    assert not perfil.sensitive(what)
    perfil.change(profile, what, "maestro")
    assert load_profile(repo).maestro_compact_tokens == 200_000


@pytest.mark.parametrize("text, compact, warn", [
    ("", 120_000, 150_000),
    ("[maestro]\nmust_read = []\n[limits]\nstall_minutes = 5\n", 120_000, 150_000),
    ("[limits]\ncontext_warn_tokens = 90000\n", 120_000, 90_000),
    ("[limits]\ncontext_warn_tokens = 0\n", 120_000, 0),
    # a profile that says how to compact keeps what it had, the warning too
    ("[maestro]\ncompact_tokens = 250000\n", 250_000, 200_000),
    ("[maestro]\ncompact_tokens = 0\n", 0, 200_000),
    ("[maestro]\ncompact_at = 0.3\n", 0, 200_000),
    ("[maestro]\ncompact_reread_tokens = 9000000\n", 0, 200_000),
])
def test_compacting_is_on_by_default_and_a_profile_that_chose_keeps_its_choice(repo, text, compact, warn):
    (repo / "orq.toml").write_text(text, encoding="utf-8")
    profile = load_profile(repo)
    assert (profile.maestro_compact_tokens, profile.limits.context_warn_tokens) == (compact, warn)


def test_a_new_project_with_the_template_untouched_compacts(repo):
    (repo / "orq.toml").write_text(PROFILE_TEMPLATE.format(name="nuevo"), encoding="utf-8")
    profile = load_profile(repo)
    assert (profile.maestro_compact_tokens, profile.limits.context_warn_tokens) == (120_000, 150_000)


# -- how it is compacted ------------------------------------------------------

SUMMARY = "RESUMEN-DEL-SALIENTE: la persona quiere una calculadora y falta revisar la división."


@pytest.fixture
def heard(tmp_path, monkeypatch):
    """What the scripted CLI is sent, message by message."""
    path = tmp_path / "recibido.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(path))
    monkeypatch.setenv("FAKE_SUMMARY", SUMMARY)

    def messages() -> list[str]:
        return [json.loads(line)["text"] for line in path.read_text(encoding="utf-8").splitlines()]
    return messages


async def pause(scheduler: Scheduler) -> None:
    """The pause the scheduler waits for, and whatever it starts in it."""
    view = scheduler.hub.fleet.agents[MAESTRO_ID]
    view.state_since = time.time() - 300
    scheduler._compact_checked = 0.0
    before = asyncio.all_tasks()
    scheduler._compact_in_a_pause()
    started = asyncio.all_tasks() - before
    if started:
        await asyncio.wait(started, timeout=60)


async def big_maestro(repo, monkeypatch, spec: str) -> tuple[Scheduler, MaestroSession, list[str]]:
    monkeypatch.setenv("FAKE_INPUT_TOKENS", "180000")
    (repo / "orq.toml").write_text("[maestro]\ncompact_tokens = 150000\n", encoding="utf-8")
    hub, notes = new_hub(repo)
    scheduler = Scheduler(hub)
    maestro = MaestroSession(hub, MaestroSpec.parse(spec))
    await say(maestro, "empieza")
    return scheduler, maestro, notes


async def test_a_claude_maestro_compacts_its_own_session_once(repo, monkeypatch, heard):
    scheduler, maestro, notes = await big_maestro(repo, monkeypatch, OPUS)
    session = maestro.session_id
    await pause(scheduler)
    assert heard()[-1] == "/compact" and maestro.session_id == session
    assert len(maestro.conversation.stretches) == 1                              # no hand-over
    assert any("su CLI compacta la sesión ([maestro] compact_tokens = 150000)" in n for n in notes)
    assert maestro.context()[0] == 0 and maestro.conversation.context_tokens == 0
    stretch = maestro.stretch
    assert (stretch.turns, stretch.person_turns, stretch.heavy_turns) == (2, 1, 0)
    assert stretch.cost_usd == pytest.approx(0.02)                               # what compacting cost counts
    await pause(scheduler)
    assert heard().count("/compact") == 1                                        # the old figure is gone: no loop
    text = maestro.store.text(maestro.conversation.id)
    assert "contexto compactado por su CLI" in text and "/compact" not in text
    maestro.detach()
    await maestro.close()


async def test_a_claude_that_does_not_compact_is_handed_over_instead(repo, monkeypatch, heard):
    monkeypatch.setenv("FAKE_COMPACT", "fail")
    scheduler, maestro, notes = await big_maestro(repo, monkeypatch, OPUS)
    await pause(scheduler)
    assert [s.origin for s in maestro.conversation.stretches] == ["nueva", "compacta"]
    assert heard()[-2] == "/compact" and "[orq: relevo]" in heard()[-1] and maestro.conversation.handoff == SUMMARY
    assert any("no compactó su sesión" in n for n in notes)
    assert "Not enough messages" not in maestro.store.text(maestro.conversation.id)
    maestro.detach()
    await maestro.close()


async def test_a_compaction_that_ends_in_error_leaves_the_session_as_it_was(repo, monkeypatch, heard):
    monkeypatch.setenv("FAKE_COMPACT", "error")           # no quota, the API: a summary could not be asked for either
    scheduler, maestro, notes = await big_maestro(repo, monkeypatch, OPUS)
    await pause(scheduler)
    assert len(maestro.conversation.stretches) == 1 and heard()[-1] == "/compact"
    assert any("no llegó a compactar" in n for n in notes)
    maestro.detach()
    await maestro.close()


async def test_another_engine_is_handed_over_and_slash_compactar_still_is(repo, monkeypatch, heard):
    scheduler, maestro, _ = await big_maestro(repo, monkeypatch, NEON)
    await pause(scheduler)
    assert [s.origin for s in maestro.conversation.stretches] == ["nueva", "compacta"] and "/compact" not in heard()
    maestro.detach()
    await maestro.close()
    hub, _ = new_hub(repo)
    claude = MaestroSession(hub, MaestroSpec.parse(OPUS), resume=False)
    await say(claude, "empieza")
    await claude.compact()                                                       # /compactar, as before
    assert claude.stretch.origin == "compacta" and "/compact" not in heard()
    claude.detach()
    await claude.close()


@pytest.mark.parametrize("spec", [OPUS, NEON])
async def test_without_quota_nothing_is_compacted(repo, monkeypatch, heard, spec):
    scheduler, maestro, notes = await big_maestro(repo, monkeypatch, spec)
    monkeypatch.setattr(scheduler.hub.quota, "can_dispatch", lambda *a, **kw: (False, "sin cuota"))
    await pause(scheduler)
    assert len(heard()) == 1 and len(maestro.conversation.stretches) == 1
    assert not any("y está libre: " in n for n in notes)
    maestro.detach()
    await maestro.close()


@pytest.mark.parametrize("spec", [OPUS, NEON])
async def test_a_hand_over_carries_what_orq_knows_without_asking_the_model(repo, heard, spec):
    hub, _ = new_hub(repo)
    for n in range(1, 41):                                                       # more than the thirty lines of a start
        hub.mailbox.create(Ticket(id=f"T-{n:03d}", title=f"tarea {n}", brief="x"))
    closed = hub.mailbox.get("T-040")
    closed.state = "DONE"
    hub.mailbox.save(closed)
    hub.decisions.save(Decision(id="D-001", question="¿Se publica hoy?", options=["sí", "no"]))
    pendientes.put(hub.state_dir, ["Probar la calculadora", "Mirar D-001"], by="maestro")
    pendientes.mark(hub.state_dir, [1], by="humano")
    maestro = MaestroSession(hub, MaestroSpec.parse(spec))
    await say(maestro, "empieza")
    await maestro.compact()
    await say(maestro, "sigue")
    told = heard()[-1]
    assert SUMMARY in told and "## Estado en orq ahora" in told
    state = hub.mailbox.get("T-001").state_label()
    assert f"- T-001 {state}" in told and "- T-039" in told and "- T-040" not in told
    assert "decisión D-001 sin contestar: «¿Se publica hoy?»" in told
    assert "## Lo que la persona tiene pendiente (orq pendientes)\n2. Mirar D-001" in told
    assert "1. Probar la calculadora" not in told                                # done: no longer pending
    maestro.detach()
    await maestro.close()


# -- the proposal ------------------------------------------------------------

def measured(repo, heavy: int, keys: str = "") -> None:
    (repo / "orq.toml").write_text(f"[project]\nname = \"juego\"\n[maestro]\n{keys}\n", encoding="utf-8")
    store = ConversationStore(load_profile(repo).state_dir / "conversations")
    conversation = store.new("claude", "opus", "high")
    stretch = conversation.stretches[-1]
    stretch.turns, stretch.notice_turns, stretch.heavy_turns = 30, 18, heavy
    stretch.first_reads, stretch.heavy_at = [131_000, 140_000, 150_000], 262_000
    stretch.peak_tokens, stretch.read_tokens, stretch.cost_usd = 310_000, 5_400_000, 4.5
    store.save(conversation)
    store.set_current(conversation.id)


def test_rsi_proposes_compacting_with_the_measured_figures_and_does_not_do_it_itself(repo, capsys):
    measured(repo, heavy=20, keys="compact_tokens = 0")
    assert cli.main(["rsi", "-C", str(repo)]) == 0
    out = capsys.readouterr().out
    proposal = next(p for p in rsi.known(load_profile(repo)) if p.kind == "compactar")
    assert proposal.change == {"op": "set", "key": "maestro.compact_tokens", "value": 262_000}
    assert not proposal.person and proposal.state == "abierta" and "puede aplicarla el Maestro" in out
    assert proposal.why.startswith(
        "en C-001, 20 turnos del Maestro leyeron más de 262k tokens por llamada, el doble de lo que leía al empezar "
        "su tramo y no menos de 250k (el que más, 310k); lleva 30 turnos, 18 por avisos, 5.4M tokens leídos y 4.50 $.")
    assert load_profile(repo).maestro_compact_tokens == 0                       # only proposed: still off
    assert cli.main(["rsi", "aplicar", proposal.id, "-C", str(repo)]) == 0
    assert tomllib.loads((repo / "orq.toml").read_text(encoding="utf-8"))["maestro"]["compact_tokens"] == 262_000


@pytest.mark.parametrize("heavy, keys", [(19, "compact_tokens = 0"), (40, ""), (40, "compact_at = 0.3"), (40, "compact_tokens = 300000")])
def test_rsi_says_nothing_with_too_few_heavy_turns_or_compaction_on(repo, heavy, keys):
    measured(repo, heavy, keys)
    fresh, _ = rsi.analyse(load_profile(repo))
    assert [p for p in fresh if p.kind == "compactar"] == []


def test_the_tariff_of_the_cache_is_the_one_of_the_calls_measured():
    probes = Path(__file__).parent.parent / "sondas" / "2026-11-19"
    if not probes.is_dir():
        pytest.skip("la copia pública no trae las sondas")
    bills = [json.loads((probes / "claude-json-schema.json").read_text(encoding="utf-8"))]
    for line in (probes / "claude-stream-haiku.ndjson").read_text(encoding="utf-8").splitlines():
        if '"total_cost_usd"' in line:
            bills.append(json.loads(line))
    assert len(bills) == 2
    for bill in bills:
        use = bill["usage"]
        assert use["cache_creation"]["ephemeral_1h_input_tokens"] == use["cache_creation_input_tokens"] > 0
        weighed = (use["input_tokens"] + use["cache_read_input_tokens"] * rsi.CACHE_READ
                   + use["cache_creation_input_tokens"] * rsi.CACHE_WRITE + use["output_tokens"] * rsi.ANSWERED)
        assert weighed * 0.1 / 1_000_000 == pytest.approx(bill["total_cost_usd"], rel=1e-9)    # 0,10 USD per million


# -- the use by who opened the turn (T-105) -----------------------------------

def test_each_turn_is_put_down_to_who_opened_it():
    claude = Stretch(engine="claude", model="opus")
    for opener, total in ((PERSON_TURN, 0.5), ("aviso", 2.0), ("aviso", 2.5), ("compactar", 3.0), (None, 3.1)):
        claude.measure({"ok": True, "cost_usd": total, "cost_total_usd": total, "input_tokens": 1000,
                        "cache_read_tokens": 800, "output_tokens": 30}, opener=opener, context=900)
    person, notices, other = (claude.spent[k] for k in (PERSON_TURN, "aviso", "otros"))
    assert (person.turns, notices.turns, other.turns) == (1, 2, 2)
    assert [person.cost_usd, notices.cost_usd, other.cost_usd] == pytest.approx([0.5, 2.0, 0.6])
    assert (notices.input_tokens, notices.cache_tokens, notices.output_tokens) == (2000, 1600, 60)
    assert sum(u.cost_usd for u in claude.spent.values()) == pytest.approx(claude.cost_usd)


def test_agys_output_is_counted_by_what_its_total_grew_by():
    agy = Stretch(engine="agy", model="gemini-4-neon")
    agy.measure({"ok": True, "input_tokens": 100, "cache_read_tokens": 300, "output_tokens": 40,
                 "input_total": 5000, "cache_total": 9000, "output_total": 700}, opener="aviso", context=100)
    # the second turn of one process: its RESULT says what the process wrote, the total says what the turn did
    agy.measure({"ok": True, "input_tokens": 250, "cache_read_tokens": 700, "output_tokens": 90,
                 "input_total": 5150, "cache_total": 9400, "output_total": 750}, opener=PERSON_TURN, context=100)
    notices, person = agy.spent["aviso"], agy.spent[PERSON_TURN]
    assert (notices.input_tokens, notices.cache_tokens, notices.output_tokens) == (400, 300, 40)
    assert (person.input_tokens, person.cache_tokens, person.output_tokens) == (550, 400, 50)
    assert notices.cost_usd == person.cost_usd == 0


def test_a_stretch_saved_before_says_it_was_not_measured(repo):
    store = ConversationStore(repo / "conversations")
    conversation = store.new("claude", "opus", None)
    old = json.loads(store._path(conversation.id).read_text(encoding="utf-8"))
    for key in ("spent", "seen_output"):
        del old["stretches"][0][key]
    old["stretches"][0].update(turns=40, notice_turns=30, cost_usd=2.0)
    store._path(conversation.id).write_text(json.dumps(old), encoding="utf-8")

    loaded = store.get(conversation.id)
    assert loaded.measured_line() == "Maestro: 40 turnos (30 por avisos), 2,00 USD; por quién abrió el turno: sin medir"
    loaded.stretches[0].measure({"ok": True, "cost_usd": 0.25, "cost_total_usd": 2.25, "input_tokens": 1_500_000,
                                 "cache_read_tokens": 1_200_000, "output_tokens": 2500}, opener="aviso", context=0)
    assert loaded.measured_line() == (
        "Maestro: 41 turnos (31 por avisos), 2,25 USD; por quién abrió el turno: avisos (1): 0,25 USD, "
        "entrada 1,5 M (1,2 M de caché), salida 2 k · 40 turnos sin medir")


# -- compacting by what has been reread (T-115) -------------------------------

async def spender(repo, monkeypatch, spec: str = OPUS, keys: str = "compact_reread_tokens = 300000"):
    """A Maestro that reads 180.000 tokens a turn and has had one."""
    monkeypatch.setenv("FAKE_INPUT_TOKENS", "180000")
    (repo / "orq.toml").write_text(f"[maestro]\n{keys}\n", encoding="utf-8")
    hub, notes = new_hub(repo)
    scheduler = Scheduler(hub)
    maestro = MaestroSession(hub, MaestroSpec.parse(spec))
    await say(maestro, "empieza")
    return scheduler, maestro, notes


async def closing(maestro: MaestroSession) -> None:
    maestro.detach()
    await maestro.close()


async def test_a_maestro_is_compacted_by_what_it_reread_since_the_last_time(repo, monkeypatch, heard):
    scheduler, maestro, notes = await spender(repo, monkeypatch)
    await pause(scheduler)
    assert "/compact" not in heard()                                             # 180k reread: under the 300k
    await say(maestro, "sigue")
    await pause(scheduler)
    assert heard().count("/compact") == 1 and maestro.stretch.reread() == 0
    [note] = [n for n in notes if "y está libre: " in n]
    assert "lee 180k tokens en cada llamada" in note and "ha releído 360 k tokens en 2 turnos" in note
    assert note.endswith("([maestro] compact_reread_tokens = 300000).")
    saved = ConversationStore(scheduler.hub.state_dir / "conversations").current().stretches[-1]
    assert saved.read_at_compact == 360_000 and saved.reread() == 0              # kept if orq closes
    await closing(maestro)


async def test_with_the_key_off_what_it_reread_compacts_nothing(repo, monkeypatch, heard):
    scheduler, maestro, notes = await spender(repo, monkeypatch, keys="compact_tokens = 0")
    assert scheduler.hub.profile.maestro_compact_reread_tokens == 0
    maestro.stretch.read_tokens = 900_000_000
    await pause(scheduler)
    assert "/compact" not in heard() and not any("y está libre: " in n for n in notes)
    await closing(maestro)


async def test_codex_is_compacted_by_what_it_reread(repo, monkeypatch):
    # what one of its calls read is not known, but the sum of all of them is
    (repo / "orq.toml").write_text("[maestro]\ncompact_reread_tokens = 1000\n", encoding="utf-8")
    hub, _ = new_hub(repo)
    scheduler = Scheduler(hub)
    maestro = MaestroSession(hub, MaestroSpec.parse(SPARK))
    await say(maestro, "empieza")
    maestro.stretch.read_tokens, asked = 2000, []

    async def compact():
        asked.append(True)

    monkeypatch.setattr(maestro, "compact_in_a_pause", compact)
    await pause(scheduler)
    assert asked == [True]
    await closing(maestro)


async def test_a_ticket_at_work_does_not_stop_it_and_a_maestro_awaited_does(repo, monkeypatch, heard):
    scheduler, maestro, _ = await spender(repo, monkeypatch, keys="compact_reread_tokens = 100000")
    working = asyncio.create_task(asyncio.sleep(60))
    scheduler.active["T-001"] = working
    hub = scheduler.hub

    hub.avisos.add("T-002 te espera")                                            # urgent: it is told first
    await pause(scheduler)
    assert not scheduler._compact_tried
    hub.avisos._items.clear()
    async with maestro._lock:                                                    # a message on its way in
        await pause(scheduler)
    assert not scheduler._compact_tried
    with pytest.MonkeyPatch.context() as patch:                                  # a turn under way
        patch.setattr(MaestroSession, "busy", property(lambda session: True))
        await pause(scheduler)
    assert not scheduler._compact_tried and "/compact" not in heard()

    hub.avisos.add("un cerrojo quedó libre", urgent=False)                       # it asks for nothing: no wait
    await pause(scheduler)
    assert heard().count("/compact") == 1 and maestro.stretch.reread() == 0 and not working.done()
    working.cancel()
    await closing(maestro)


async def test_two_compactions_do_not_follow_each_other(repo, monkeypatch, heard):
    scheduler, maestro, _ = await spender(repo, monkeypatch, keys="compact_reread_tokens = 100000")
    await pause(scheduler)
    await say(maestro, "sigue")                                                  # past the threshold again
    await pause(scheduler)
    assert heard().count("/compact") == 1
    scheduler._compact_tried = 0.0                                               # the half hour went by: not the turns
    await pause(scheduler)
    assert heard().count("/compact") == 1
    maestro.stretch.turns = maestro.stretch.turns_at_compact + COMPACT_GAP_TURNS
    scheduler._compact_tried = time.time() - COMPACT_GAP_S + 60                  # the turns did: not the half hour
    await pause(scheduler)
    assert heard().count("/compact") == 1
    scheduler._compact_tried = time.time() - COMPACT_GAP_S - 1
    await pause(scheduler)
    assert heard().count("/compact") == 2
    await closing(maestro)


async def test_a_clean_session_waits_its_turns(repo, monkeypatch, heard):
    scheduler, maestro, _ = await spender(repo, monkeypatch, NEON, keys="compact_reread_tokens = 1")
    maestro.stretch.read_tokens = 900_000
    await pause(scheduler)
    assert maestro.stretch.origin == "compacta"
    await say(maestro, "sigue")
    maestro.stretch.read_tokens = 900_000
    scheduler._compact_tried = 0.0
    await pause(scheduler)
    assert len(maestro.conversation.stretches) == 2
    await closing(maestro)


async def test_a_failed_attempt_is_not_repeated_at_the_next_pause(repo, monkeypatch, heard):
    monkeypatch.setenv("FAKE_COMPACT", "error")
    scheduler, maestro, _ = await spender(repo, monkeypatch, keys="compact_reread_tokens = 100000")
    await pause(scheduler)
    await pause(scheduler)
    assert heard().count("/compact") == 1 and maestro.stretch.reread() > 100_000    # still to be compacted, later
    await closing(maestro)


async def test_a_compaction_the_cli_does_by_itself_counts_too(repo, monkeypatch, heard):
    scheduler, maestro, _ = await spender(repo, monkeypatch)
    compact = {"status": "compact"}
    scheduler.hub.emit(Ev(E.STATUS, "contexto compactado", compact, agent_id=MAESTRO_ID, run=object()))
    assert maestro.stretch.reread() == 180_000                                   # another process's
    scheduler.hub.emit(Ev(E.STATUS, "contexto compactado", compact, agent_id=MAESTRO_ID, run=maestro.run))
    assert maestro.stretch.reread() == 0 and maestro.stretch.from_compact()
    await closing(maestro)


def test_the_reread_key_is_validated_and_the_maestros_to_change(repo):
    (repo / "orq.toml").write_text("[project]\nname = \"juego\"\n", encoding="utf-8")
    profile = load_profile(repo)
    assert profile.maestro_compact_reread_tokens == 0 and "# compact_reread_tokens = " in PROFILE_TEMPLATE
    for wrong in (-1, "mucho", 1.5, True):
        with pytest.raises(perfil.PerfilError, match="maestro_compact_reread_tokens"):
            perfil.change(profile, perfil.Change("set", "maestro.compact_reread_tokens", wrong, why="una prueba del tope"),
                          "maestro")
    assert not perfil.sensitive(perfil.Change("set", "maestro.compact_reread_tokens", 9_000_000, why="relee mucho"))


def rereading(repo, *, turns: int = 89, start: int = 60_000, now: int = 146_000,
              keys: str = "compact_tokens = 0") -> None:
    """A Claude Maestro that reads ``now`` tokens a turn, in one call, and read ``start`` when its session began."""
    (repo / "orq.toml").write_text(f"[project]\nname = \"juego\"\n[maestro]\n{keys}\n", encoding="utf-8")
    store = ConversationStore(load_profile(repo).state_dir / "conversations")
    conversation = store.new("claude", "opus", "high")
    stretch = conversation.stretches[-1]
    for n in range(turns):
        stretch.measure({"ok": True, "cost_total_usd": 0.1 * (n + 1), "cost_usd": 0.1, "input_tokens": now,
                         "cache_read_tokens": now - 2000, "output_tokens": 600}, opener=PERSON_TURN,
                        context=start if n < 3 else now)
    conversation.context_tokens = now
    store.save(conversation)
    store.set_current(conversation.id)


def test_rsi_proposes_compacting_a_maestro_of_146k_after_89_turns(repo):
    rereading(repo)
    fresh, _ = rsi.analyse(load_profile(repo))
    [proposal] = [p for p in fresh if p.kind == "compactar"]
    assert proposal.change == {"op": "set", "key": "maestro.compact_reread_tokens", "value": 9_000_000}
    assert "lleva 89 turnos desde la última compactación" in proposal.why
    assert "ha releído 13,0 M tokens, 146 k por turno" in proposal.why and "al empezar leía 60 k" in proposal.why
    # 45 % less per call: 5,9 M at the tariff of the cache, less the compaction, at what this Maestro's tokens cost
    # (587.400 - 199.600 of 1.904.600 weighed tokens, of 8,90 USD)
    assert "releería unos 5,9 M menos, unos 1,81 USD descontado lo que cuesta compactar" in proposal.why
    assert not proposal.person
    rsi.propose(load_profile(repo), fresh)
    assert rsi.compact_proposals(load_profile(repo)) == []                       # asked once
    assert cli.main(["rsi", "aplicar", proposal.id, "-C", str(repo)]) == 0
    assert load_profile(repo).maestro_compact_reread_tokens == 9_000_000


@pytest.mark.parametrize("case", [
    {"turns": 59},                              # too soon
    {"start": 140_000},                         # a clean session would read as much
    {"keys": "compact_reread_tokens = 20000000"},
    {"keys": ""},                               # orq's default by size is on, and this key would turn it off
])
def test_rsi_does_not_propose_it_when_it_would_not_pay(repo, case):
    rereading(repo, **case)
    assert rsi.compact_proposals(load_profile(repo)) == []


def test_rsi_proposes_it_where_the_key_by_size_is_never_reached(repo):
    rereading(repo, keys="compact_tokens = 250000")
    [proposal] = rsi.compact_proposals(load_profile(repo))
    assert proposal.change["key"] == "maestro.compact_reread_tokens"
