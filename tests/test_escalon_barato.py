"""S and M start on a cheaper model than the top of a ladder: the Maestro's rule and the reminder of ``orq ticket new``."""

from __future__ import annotations

from pathlib import Path

import pytest

from orq import cli
from orq.config import DEFAULT_LADDERS, load_profile
from orq.core import exploracion as X
from orq.core import maestro
from orq.core import models as M
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, HistoryItem, RunRecord, Ticket
from test_exploracion import ids_in

CLAUDE = ["claude:opus@high", "claude:opus@medium", "claude:sonnet@high"]
AGY = ["agy:gemini-4-carbon@high", "agy:gemini-4-carbon@medium", "agy:gemini-4-neon@high"]
CODEX = ["codex:codex@high", "codex:codex@medium", "codex:codex-mini@high"]


@pytest.fixture
def proyecto(repo, monkeypatch):
    monkeypatch.delenv("ORQ_MODE", raising=False)
    ladders = ", ".join("[" + ", ".join(f'"{x}"' for x in ladder) + "]" for ladder in (CLAUDE, AGY, CODEX))
    (repo / "orq.toml").write_text('[project]\nname = "juego"\n\n[integrate]\nrisky = ["src/nucleo/**"]\n'
                                   'reserved = ["ProjectSettings/**"]\n\n[evaluacion]\nnunca = ["docs/legal/**"]\n'
                                   f'escalones = [{ladders}]\n', encoding="utf-8")
    return repo


def new(repo: Path, capsys, *extra: str, agent: str = CLAUDE[0], difficulty: str = "S", kind: str = "implement",
        explored: bool = False) -> tuple[Ticket, str]:
    """Create a ticket whose bucket is outside (or inside) the explored share: (the ticket, what was printed)."""
    tid = ids_in("juego", inside=explored)[0]
    argv = ["ticket", "new", "--kind", kind, "--title", "cambio", "--id", tid, "--agent", agent,
            "--brief", "Toca src/calc.py", "-C", str(repo)]
    if difficulty:
        argv += ["--difficulty", difficulty]
    if kind == "validator":             # it writes the tests of an implement
        Mailbox(load_profile(repo).state_dir / "mailbox").create(Ticket(id="T-9000", kind="implement", title="x"))
        argv += ["--for", "T-9000"]
    assert cli.main([*argv, *extra]) == 0
    return Mailbox(load_profile(repo).state_dir / "mailbox").get(tid), capsys.readouterr().out


def reminder(out: str) -> str | None:
    return next((line for line in out.splitlines() if line.startswith("Coste:")), None)


def test_the_maestro_starts_small_and_medium_work_on_a_cheaper_model_without_preferring_a_laboratory():
    text = maestro.INSTRUCTIONS
    rule = " ".join(text[text.index("\n3. "):text.index("\n4. ")].split())
    cost = rule[rule.index("Coste:"):rule.index("{evaluation}")]
    assert "en implement y validator de dificultad S o M que no tocan rutas reservadas ni de riesgo" in cost
    assert "empieza por el primer escalón de un modelo más barato que el más capaz de ese laboratorio" in cost
    assert "El más capaz queda para L, para rutas reservadas o de riesgo" in cost
    assert "cuando un intento con el escalón barato falló o acumuló correcciones" in cost
    assert "orq ranking" in cost
    low = cost.lower()
    for name in ("anthropic", "google", "openai", "claude", "opus", "sonnet", "haiku", "gemini", "carbon", "neon",
                 "codex", "agy"):
        assert name not in low


@pytest.mark.parametrize("kind", ["implement", "validator"])
@pytest.mark.parametrize("difficulty", ["S", "M"])
@pytest.mark.parametrize("ladder", [CLAUDE, AGY, CODEX], ids=["claude", "agy", "codex"])
@pytest.mark.parametrize("rung", [0, 1], ids=["alto", "medio"])
def test_the_top_model_of_any_ladder_gets_the_reminder_and_the_ticket_is_created_as_asked(proyecto, capsys, rung,
                                                                                          ladder, difficulty, kind):
    ticket, out = new(proyecto, capsys, agent=ladder[rung], difficulty=difficulty, kind=kind)
    assert ticket.author.label() == ladder[rung] and ticket.state == M.QUEUED and ticket.explored is None
    line = reminder(out)
    assert line and f"se empieza por {ladder[2]}," in line
    assert line.endswith(f"orq ticket reasignar {ticket.id} --agent {ladder[2]}")
    assert "$" not in line and "orq ranking" not in line        # no data: no figures


def test_the_cheaper_model_is_the_first_rung_of_another_model():
    assert X.below_top(DEFAULT_LADDERS, "claude:opus@high") == "claude:sonnet@high"
    assert X.below_top(DEFAULT_LADDERS, "claude:claude-opus-5-5@medium") == "claude:sonnet@high"
    assert X.below_top(DEFAULT_LADDERS, "claude:opus") == "claude:sonnet@high"                  # any effort
    assert X.below_top(DEFAULT_LADDERS, "agy:gemini-4-carbon-medium") == "agy:gemini-4-neon@high"
    assert X.below_top(DEFAULT_LADDERS, "claude:sonnet@high") is None                           # not the top model
    assert X.below_top([["codex:codex@high", "codex:codex@medium"]], "codex:codex@high") is None  # one model only


@pytest.mark.parametrize("extra, kwargs", [
    ([], {"difficulty": "L"}),
    ([], {"difficulty": ""}),
    (["--context", "src/nucleo/motor.py"], {}),             # risky
    (["--brief", "Toca ProjectSettings/Input.asset"], {}),  # reserved
    (["--brief", "Toca docs/legal/licencia.md"], {}),       # [evaluacion] nunca
    ([], {"kind": "spike"}),
    ([], {"kind": "research"}),
    (["--no-explorar"], {}),
    (["--no-explorar"], {"explored": True}),
    ([], {"agent": CLAUDE[2]}),                             # already the cheaper model
    ([], {"agent": "claude:haiku@medium"}),                 # not on a ladder
])
def test_no_reminder_where_the_rule_does_not_apply(proyecto, capsys, extra, kwargs):
    (proyecto / "src" / "nucleo").mkdir(parents=True, exist_ok=True)
    (proyecto / "src" / "nucleo" / "motor.py").write_text("x = 1\n", encoding="utf-8")   # --context must exist
    _, out = new(proyecto, capsys, *extra, **kwargs)
    assert reminder(out) is None and "ticket reasignar" not in out


def test_no_reminder_when_orq_already_gave_the_ticket_to_the_rung_below(proyecto, capsys):
    ticket, out = new(proyecto, capsys, explored=True)
    assert ticket.author.label() == CLAUDE[1] and X.why_line(ticket.explored)[1:] in out
    assert reminder(out) is None and "ticket reasignar" not in out


def closed(repo: Path, tid: str, label: str, cost: float) -> None:
    """A ticket of this project that ``label`` delivered clean, for that money."""
    engine, rest = label.split(":")
    model, effort = rest.split("@")
    run = RunRecord(agent_id=f"a-{tid}", role="autor", engine=engine, model=model, effort=effort, started=0, ended=60,
                    tokens_in=1000, tokens_out=100, cost_usd=cost, ok=True)
    Mailbox(load_profile(repo).state_dir / "mailbox").create(Ticket(
        id=tid, kind="implement", title="x", difficulty="S", state=M.DONE, runs=[run],
        author=AgentReq(engine=engine, model=model, effort=effort, role="autor"),
        history=[HistoryItem(state=M.DONE)]))


def test_the_reminder_quotes_what_each_rung_cost_per_success_when_ranking_knows_both(proyecto, capsys):
    closed(proyecto, "T-9001", CLAUDE[0], 12.0)
    closed(proyecto, "T-9002", CLAUDE[2], 2.0)
    closed(proyecto, "T-9003", CLAUDE[2], 1.0)
    _, out = new(proyecto, capsys)
    line = reminder(out)
    assert f"{CLAUDE[0]}, $12.00 por éxito en 1 ticket; {CLAUDE[2]}, $1.50 por éxito en 2 tickets." in line


@pytest.mark.parametrize("known", [CLAUDE[0], CLAUDE[2]])
def test_the_reminder_quotes_no_figure_when_ranking_knows_only_one_rung(proyecto, capsys, known):
    closed(proyecto, "T-9001", known, 12.0)
    _, out = new(proyecto, capsys)
    assert reminder(out) and "$" not in reminder(out)


def test_a_failure_reading_the_figures_still_creates_the_ticket(proyecto, capsys, monkeypatch):
    from orq.core import evaluacion

    def broken(*args, **kwargs):
        raise OSError("sin datos")
    monkeypatch.setattr(evaluacion, "evaluate", broken)
    ticket, out = new(proyecto, capsys)
    assert ticket.state == M.QUEUED and reminder(out) and "$" not in reminder(out)


def test_the_command_in_the_reminder_changes_the_author(proyecto, capsys):
    ticket, out = new(proyecto, capsys)
    command = reminder(out)[reminder(out).index("orq ticket reasignar"):].split()[1:]
    assert cli.main([*command, "-C", str(proyecto)]) == 0
    assert Mailbox(load_profile(proyecto).state_dir / "mailbox").get(ticket.id).author.label() == CLAUDE[2]
