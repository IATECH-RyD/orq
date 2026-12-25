"""An audit by the author's own laboratory (T-045, ``orq ticket new --mismo-laboratorio``).

When no other laboratory is available, the Maestro may ask for an audit_only or spec_review whose auditor is of
the author's lab. It runs with the blind audit's harness (snapshot, fixed verdict, citation check) but is marked,
for good, as NOT independent: it says so everywhere, never counts as an approval and never scores."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from conftest import fake_argv, git

from orq import cli
from orq.config import load_profile
from orq.core import autopilot, catalog, evaluacion as ev, integrate, models as M, notices, reassign as R, rsi
from orq.core.hub import Hub
from orq.core.mailbox import Mailbox
from orq.core.models import AgentReq, HistoryItem, ReviewReq, RunRecord, Ticket
from orq.core.quota import POOL_ANTHROPIC, POOL_ARGON, POOL_GEMINI, Pool, Window, QuotaBoard
from orq.core.review import NOT_INDEPENDENT, render_verdict, same_lab_independence
from orq.core.scheduler import Scheduler
from orq.ordenes import ticket_crear
from orq.rc.bridge import ticket_full, ticket_summary
from orq.tui.render import ticket_card
from orq.tui.schema import column_foot, column_head

from test_escalados import BLOCKED
from test_integrate import _approved, _deliver
from test_pleno import clock, maestro, on, person, run, told  # noqa: F401  (fixtures)

APPROVE = json.dumps({"verdict": "APPROVE", "summary": "bien", "findings": []})
LATER = time.time() + 40 * 86400
CLAUDE_AUDITOR = ReviewReq(engine="agy", model="claude-opus-5-5-high", role="auditor")


def _box(repo: Path) -> Mailbox:
    return Mailbox(load_profile(repo).state_dir / "mailbox")


def _new(repo: Path, *extra: str) -> int:
    return cli.main(["ticket", "new", "--title", "auditar", "-C", str(repo), *extra])


def _plain(renderables) -> str:
    return "\n".join(getattr(r, "plain", str(r)) for r in renderables)


def _marked(tid: str = "T-001", **over) -> Ticket:
    fields = dict(id=tid, kind="audit_only", title="auditar", target="HEAD", reviewed_model="opus",
                  reviews=[CLAUDE_AUDITOR], same_lab_audit=True)
    fields.update(over)
    return Ticket(**fields)


# -- creating it ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind,target", [("audit_only", "HEAD"), ("spec_review", "src/calc.py")])
def test_a_same_lab_audit_is_refused_as_today_and_created_with_the_option(repo, capsys, kind, target):
    ask = ["--kind", kind, "--target", target, "--agent", "claude:sonnet@high", "--reviewed-model", "opus"]
    with pytest.raises(SystemExit) as refused:
        _new(repo, *ask)
    assert str(refused.value).startswith("Ticket rechazado: el revisor (sonnet) es del mismo laboratorio que el autor")
    assert _box(repo).list() == []

    assert _new(repo, *ask, "--mismo-laboratorio") == 0
    err = capsys.readouterr().err
    assert NOT_INDEPENDENT in err and "díselo a la persona" in err
    made = _box(repo).list()[0]
    assert made.same_lab_audit and made.kind == kind and made.state == M.QUEUED and made.shadow is None
    first = made.history[0].note
    assert first.startswith(f"creado como auditoría {NOT_INDEPENDENT}") and "--mismo-laboratorio" in first
    assert "escribió opus (Anthropic)" in first and "audita sonnet (Anthropic)" in first


def test_with_the_option_neither_an_unknown_lab_nor_the_commit_signature_refuses_it(repo, capsys):
    (repo / "src" / "resta.py").write_text("def resta(a, b):\n    return a - b\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "feat: resta\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>")
    signed = ["--kind", "audit_only", "--target", "HEAD", "--agent", "claude:sonnet@high"]
    unknown = ["--kind", "audit_only", "--target", "HEAD", "--agent", "claude:sonnet@high",
               "--reviewed-model", "modelo-de-casa:7b"]
    for ask, why in ((signed, "firma"), (unknown, "no sé qué laboratorio")):
        with pytest.raises(SystemExit, match=why):
            _new(repo, *ask)
        assert _new(repo, *ask, "--mismo-laboratorio") == 0
    made = sorted(_box(repo).list(), key=lambda t: t.id)
    assert [t.same_lab_audit for t in made] == [True, True]
    assert "los commits llevan la firma de Anthropic" in made[0].history[0].note
    assert "escribió modelo-de-casa:7b (Desconocido)" in made[1].history[0].note


@pytest.mark.parametrize("kind,extra", [
    ("implement", ["--agent", "claude:opus@high", "--review", "agy:gemini-4-neon@high"]),
    ("spike", ["--agent", "claude:opus@high"]),
    ("validator", ["--agent", "claude:opus@high", "--for", "T-009"]),
    ("research", ["--agent", "claude:opus@high", "--brief", "lee"]),
    ("asset", ["--asset-type", "concept", "--name", "C_x", "--prompt", "una torre"]),
])
def test_the_option_is_refused_for_every_other_kind(repo, kind, extra):
    with pytest.raises(SystemExit) as refused:
        _new(repo, "--kind", kind, *extra, "--mismo-laboratorio")
    said = str(refused.value)
    assert said.startswith("--mismo-laboratorio es solo para --kind audit_only o spec_review") and f"ticket {kind}" in said
    assert _box(repo).list() == []


def test_the_review_of_an_implement_by_the_same_lab_is_still_refused(repo):
    ask = ["--kind", "implement", "--agent", "claude:opus@high", "--review", "claude:sonnet@high"]
    with pytest.raises(SystemExit, match="Ticket rechazado: el revisor .* mismo laboratorio"):
        _new(repo, *ask)
    with pytest.raises(SystemExit, match="--mismo-laboratorio es solo para"):
        _new(repo, *ask, "--mismo-laboratorio")
    assert _box(repo).list() == []


def test_a_ticket_saved_before_the_mark_existed_still_reads_as_not_marked(repo):
    box = _box(repo)
    box.create(Ticket(id="T-001", kind="audit_only", title="x", target="HEAD"))
    path = box._path("T-001")
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("same_lab_audit")
    path.write_text(json.dumps(data), encoding="utf-8")
    assert box.get("T-001").same_lab_audit is False


# -- running it ----------------------------------------------------------------------------------------------------


def _scheduler(repo: Path) -> tuple[Hub, Scheduler]:
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "verdict"})
    return hub, Scheduler(hub)


async def test_a_marked_audit_runs_whole_and_its_verdict_says_it_is_not_independent(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    hub, scheduler = _scheduler(repo)
    hub.mailbox.create(_marked("T-001", same_lab_audit=False))
    refused = await scheduler.run_ticket("T-001")                       # without the mark: refused as today
    assert refused.state == M.FAILED and "mismo laboratorio" in refused.result_summary

    hub.mailbox.create(_marked("T-002"))
    done = await scheduler.run_ticket("T-002")
    assert [h.state for h in done.history] == [M.QUEUED, M.PREPARING, M.REVIEW, M.AWAITING_HUMAN]
    assert done.same_lab_audit
    verdict = done.verdicts[0]
    assert verdict["verdict"] == "APPROVE"
    assert verdict["independence"] == (f"{NOT_INDEPENDENT}: auditoría del mismo laboratorio pedida con "
                                       f"--mismo-laboratorio; escribió opus (Anthropic), audita claude-opus-5-5-high "
                                       f"(Anthropic)")
    report = Path(verdict["report"]).read_text(encoding="utf-8")
    assert f"Independencia entre laboratorios: {NOT_INDEPENDENT}: auditoría del mismo laboratorio" in report
    kept = json.loads(Path(verdict["report"]).with_suffix(".json").read_text(encoding="utf-8"))
    assert kept["independence"].startswith(NOT_INDEPENDENT)
    assert f"veredicto APPROVE ({NOT_INDEPENDENT})" in done.history[-1].note
    assert not (hub.state_dir / "snapshots" / "T-002-auditor").exists()       # the same harness: the copy is gone
    # the phone's notice says it too
    told_ = notices.for_ticket(done, done.history[-1].note)
    assert told_ is not None and NOT_INDEPENDENT in told_.text and told_.title.startswith("Te espera")
    await hub.stop_all()


async def test_a_marked_spec_review_runs_whole(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    hub, scheduler = _scheduler(repo)
    hub.mailbox.create(_marked("T-001", kind="spec_review", target="src/calc.py", reviewed_model=None,
                               reviews=[ReviewReq(engine="agy", model="claude-opus-5-5-high", mode="spec_review")]))
    done = await scheduler.run_ticket("T-001")
    assert done.state == M.AWAITING_HUMAN
    # nobody said who wrote the document: it is marked, without claiming the labs are the same
    assert done.verdicts[0]["independence"] == ("NO independiente: auditoría marcada con --mismo-laboratorio; no se "
                                                "sabe qué modelo lo escribió, audita claude-opus-5-5-high (Anthropic)")
    await hub.stop_all()


# -- seen everywhere -----------------------------------------------------------------------------------------------


def test_show_status_the_card_and_the_phone_say_not_independent(repo, capsys):
    box = _box(repo)
    box.create(_marked("T-001", verdicts=[{"reviewer": "agy:claude-opus-5-5-high", "mode": "blind_audit", "round": 0,
                                           "verdict": "APPROVE", "findings": 0, "verified": 0, "report": "",
                                           "independence": f"{NOT_INDEPENDENT}: auditoría del mismo laboratorio"}]))
    box.create(Ticket(id="T-002", kind="audit_only", title="otra", target="HEAD", reviewed_model="opus",
                      reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high")]))
    capsys.readouterr()
    assert cli.main(["ticket", "show", "T-001", "-C", str(repo)]) == 0
    shown = capsys.readouterr().out
    assert f"independencia: {NOT_INDEPENDENT}" in shown and "no cuenta como revisión de otro laboratorio" in shown
    assert cli.main(["ticket", "show", "T-002", "-C", str(repo)]) == 0
    assert NOT_INDEPENDENT not in capsys.readouterr().out
    assert cli.main(["status", "-C", str(repo)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any("T-001" in line and NOT_INDEPENDENT in line for line in lines)
    assert not any("T-002" in line and NOT_INDEPENDENT in line for line in lines)

    marked, plain = box.get("T-001"), box.get("T-002")
    assert f"independencia: {NOT_INDEPENDENT}" in _plain(ticket_card(marked))
    assert NOT_INDEPENDENT not in _plain(ticket_card(plain))
    assert "NO independiente" in column_head(marked).plain and "NO independiente" not in column_head(plain).plain

    state_dir = load_profile(repo).state_dir
    assert ticket_summary(marked, state_dir)["same_lab_audit"] is True
    assert ticket_summary(plain, state_dir)["same_lab_audit"] is False
    assert ticket_full(marked, state_dir)["reviews"][0]["independence"].startswith(NOT_INDEPENDENT)


# -- reassigning it ------------------------------------------------------------------------------------------------


def test_reassigning_keeps_the_mark_and_admits_an_auditor_of_any_lab(repo, monkeypatch):
    monkeypatch.setattr(catalog, "model_problem", lambda engine, model: None)
    profile, box = load_profile(repo), _box(repo)
    box.create(_marked("T-001"))
    box.create(_marked("T-002", same_lab_audit=False, reviews=[ReviewReq(engine="agy", model="gemini-4-neon-high")]))
    with pytest.raises(R.ReassignError, match="mismo laboratorio"):            # unmarked: as today
        R.reassign(profile, box, "T-002", "claude:sonnet@high", motivo="sin cuota de Gemini")

    R.reassign(profile, box, "T-001", "claude:sonnet@high", motivo="sin cuota")
    moved = box.get("T-001")
    assert moved.same_lab_audit and moved.reviews[0].label() == "claude:sonnet@high"
    assert f"sigue siendo una auditoría {NOT_INDEPENDENT}" in moved.history[-1].note
    R.reassign(profile, box, "T-001", "agy:gemini-4-neon@high", motivo="ya hay cuota de Gemini")
    assert box.get("T-001").same_lab_audit                                     # another lab does not take it off


# -- never an approval ---------------------------------------------------------------------------------------------


def _approving_marked_audit_of(box: Mailbox, ticket_id: str, tid: str = "T-009") -> None:
    """A same-lab audit of ``ticket_id``'s branch that approved it, as the scheduler leaves it."""
    box.create(_marked(tid, target=f"orq/{ticket_id.lower()}", state=M.AWAITING_HUMAN,
                               verdicts=[{"reviewer": "agy:claude-opus-5-5-high", "mode": "blind_audit", "round": 0,
                                          "verdict": "APPROVE", "findings": 0, "verified": 0, "items": [],
                                          "independence": f"{NOT_INDEPENDENT}: ..."}]))


async def test_a_marked_audit_is_not_something_to_integrate(repo):
    box = _box(repo)
    box.create(_marked("T-001", state=M.AWAITING_HUMAN))
    with pytest.raises(integrate.Stop, match="solo se integra lo que un autor escribió"):
        integrate.request(load_profile(repo), box, "T-001", caller="maestro")


async def test_the_maestro_integrating_on_its_own_does_not_take_a_marked_audit_as_approval(repo, monkeypatch):
    hub, scheduler = _approved(repo, "[integrate]\nby = 'maestro'\n")
    await _deliver(hub, scheduler)
    _approving_marked_audit_of(hub.mailbox, "T-001")
    monkeypatch.setenv("ORQ_MODE", "maestro")
    with pytest.raises(SystemExit, match="no tiene la aprobación de su revisor"):
        cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    assert not hub.mailbox.get("T-001").merge_requested
    unmet = [what for what, _ in integrate._unmet(load_profile(repo), hub.mailbox.get("T-001"), False)]
    assert "sin la aprobación de su revisor en esta ronda" in unmet


async def test_full_power_does_not_take_a_marked_audit_as_approval(repo, monkeypatch, clock, told):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    _approving_marked_audit_of(hub.mailbox, "T-001")
    on(repo, monkeypatch, "--objetivo", "integrar lo entregado")
    maestro(monkeypatch)
    code, said = run("ticket", "integrate", "T-001", "-C", str(repo))
    assert code != 0 and "sin la aprobación de su revisor" in said and "--motivo" in said
    assert not hub.mailbox.get("T-001").merge_requested
    person(monkeypatch)


async def test_a_same_lab_audit_of_its_branch_leaves_a_code_ticket_without_review_still_without_review(repo, capsys):
    box = _box(repo)
    assert cli.main(["ticket", "new", "--kind", "implement", "--title", "x", "--agent", "claude:opus@high",
                     "--sin-revision", "-C", str(repo)]) == 0
    _approving_marked_audit_of(box, "T-001")
    capsys.readouterr()
    assert cli.main(["ticket", "show", "T-001", "-C", str(repo)]) == 0
    assert "revisor: sin revisión (pedido con --sin-revision)" in capsys.readouterr().out


# -- never scored --------------------------------------------------------------------------------------------------


def _closed_audit(tid: str, reviewer: ReviewReq, marked: bool) -> Ticket:
    return Ticket(id=tid, kind="audit_only", title="auditar", target="HEAD", reviewed_model="opus", reviews=[reviewer],
                  state=M.DONE, same_lab_audit=marked, history=[HistoryItem(state=M.DONE, ts=time.time() - 30 * 86400)],
                  verdicts=[{"reviewer": reviewer.label(), "mode": "blind_audit", "round": 0, "verdict": "REQUEST_CHANGES",
                             "findings": 1, "verified": 0,
                             "items": [{"n": 1, "severity": "blocker", "citation": "la cita no aparece"}]}],
                  runs=[RunRecord(agent_id=f"a-{tid}", role="auditor", engine=reviewer.engine, model=reviewer.model,
                                  effort=reviewer.effort, started=time.time() - 31 * 86400,
                                  ended=time.time() - 31 * 86400 + 60, ok=True)])


def test_orq_ranking_does_not_score_a_marked_audit_and_counts_it_apart(repo):
    profile, box = load_profile(repo), _box(repo)
    sonnet = ReviewReq(engine="claude", model="sonnet", effort="high", role="auditor")
    neon = ReviewReq(engine="agy", model="gemini-4-neon", effort="high", role="auditor")
    for n in range(1, 4):
        box.create(_closed_audit(f"T-00{n}", sonnet, marked=True))
    box.create(_closed_audit("T-004", neon, marked=False))
    result = ev.evaluate([profile], cut_off=LATER, usage={})
    labels = {r["label"] for rows in result.cells.values() for r in rows}
    assert "claude:sonnet@high" not in labels and "agy:gemini-4-neon@high" in labels
    assert result.not_independent == 3 and result.tickets == 1 and result.scored_reviews == 1
    assert "sin autor" in result.unscored and result.unscored["sin autor"] == 1
    assert not any(f["ticket"].startswith("T-00") and f["ticket"] != "T-004" for f in result.facts)
    text = ev.render(result)
    assert "Auditorías NO independientes (mismo laboratorio, --mismo-laboratorio): 3" in text
    # nor in what orq tells the Maestro about its reviewers
    assert not any("sonnet" in line for line in rsi.reviewer_notes(profile))


def test_a_marked_audit_is_never_graded_as_an_exam(repo, monkeypatch):
    from orq.core import examenes

    profile, box = load_profile(repo), _box(repo)
    box.create(_closed_audit("T-001", ReviewReq(engine="claude", model="sonnet", effort="high", role="auditor"),
                             marked=True).model_copy(update={"exam": "E-001"}))
    monkeypatch.setattr(examenes, "load", lambda state_dir: [{"id": "E-001", "kind": "x"}])
    monkeypatch.setattr(examenes, "grade", lambda exam, ticket: {"reviewer": "claude:sonnet@high", "detected": True,
                                                                 "blocking": True, "findings": 1, "others": 0,
                                                                 "kind": "x"})
    assert ev.evaluate([profile], cut_off=LATER, usage={}).exams == {}


# -- after the audit T-047 ----------------------------------------------------------------------------------------


def _styles_at(text, word: str) -> set[str]:
    """The styles a rich Text gives the first occurrence of ``word``."""
    at = text.plain.index(word)
    return {str(span.style) for span in text.spans if span.start <= at < span.end}


def _approved_marked(tid: str = "T-001") -> Ticket:
    return _marked(tid, state=M.AWAITING_HUMAN,
                   verdicts=[{"reviewer": "agy:claude-opus-5-5-high", "mode": "blind_audit", "round": 0,
                              "verdict": "APPROVE", "findings": 0, "verified": 0, "items": [], "report": ""}])


def test_1a_the_tui_never_shows_a_marked_approval_green_and_says_so_on_the_same_line():
    marked = _approved_marked()
    plain = marked.model_copy(update={"same_lab_audit": False})
    foot = column_foot(marked, [], [], 60)
    line = next(l for l in foot.plain.splitlines() if l.startswith("veredicto"))
    assert "APPROVE" in line and "NO independiente" in line
    assert not any("#5fd787" in style for style in _styles_at(foot, "APPROVE"))
    assert any("#5fd787" in style for style in _styles_at(column_foot(plain, [], [], 60), "APPROVE"))   # as before

    card = next(t for t in ticket_card(marked) if getattr(t, "plain", "").startswith("veredicto "))
    assert NOT_INDEPENDENT in card.plain
    assert not any("green" in style for style in _styles_at(card, "APPROVE"))
    plain_card = next(t for t in ticket_card(plain) if getattr(t, "plain", "").startswith("veredicto "))
    assert any("green" in style for style in _styles_at(plain_card, "APPROVE"))


def test_1b_the_report_says_it_in_its_first_line():
    verdict = {"verdict": "APPROVE", "summary": "bien", "findings": []}
    first = render_verdict("T-001 x", "agy:claude-opus-5-5-high", verdict, [], "NO independiente: ...",
                           marked=True).splitlines()[0]
    assert first.startswith("# Veredicto: APPROVE") and NOT_INDEPENDENT in first
    assert render_verdict("T-001 x", "agy:gemini-4-neon-high", verdict, [], "comprobada").splitlines()[0] == \
        "# Veredicto: APPROVE"


async def test_1b_the_scheduler_writes_the_mark_in_the_first_line_of_the_report(repo, monkeypatch):
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    hub, scheduler = _scheduler(repo)
    hub.mailbox.create(_marked("T-001"))
    done = await scheduler.run_ticket("T-001")
    first = Path(done.verdicts[0]["report"]).read_text(encoding="utf-8").splitlines()[0]
    assert first == f"# Veredicto: APPROVE · auditoría {NOT_INDEPENDENT}"
    await hub.stop_all()


def test_1c_the_readme_does_not_say_the_app_shows_the_mark():
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    if "**Auditoría del mismo laboratorio.**" not in readme:
        pytest.skip("este README no trae ese apartado (el de la copia pública es otro documento)")
    start = readme.index("**Auditoría del mismo laboratorio.**")
    paragraph = readme[start:readme.index("\n\n", start)]
    assert "el aviso y la app" not in paragraph and "la app la mostrará" in paragraph


def _labs(monkeypatch, installed: set[str], no_session: set[str] = frozenset()) -> None:
    monkeypatch.setattr(ticket_crear, "_engine_installed", lambda engine: engine in installed)
    monkeypatch.setattr(catalog, "model_problem", lambda engine, model: None)
    monkeypatch.setattr(catalog, "signed_out", lambda engines: set(no_session))


ASK = ["--kind", "audit_only", "--target", "HEAD", "--agent", "claude:sonnet@high", "--reviewed-model", "opus",
       "--mismo-laboratorio"]


def test_2_the_history_says_who_really_ran_it_not_the_default_of_by(repo, monkeypatch):
    _labs(monkeypatch, {"claude"})
    person(monkeypatch)
    assert _new(repo, *ASK) == 0                                   # --by defaults to "maestro"
    made = _box(repo).get("T-001")
    assert made.history[0].by == "humano" and made.created_by == "humano"
    maestro(monkeypatch)
    assert _new(repo, *ASK, "--by", "otra-cosa") == 0
    made = _box(repo).get("T-002")
    assert made.history[0].by == "maestro" and made.created_by == "maestro"


def test_2_an_agent_of_a_ticket_may_not_ask_for_it(repo, monkeypatch):
    monkeypatch.setenv("ORQ_MODE", "author")
    monkeypatch.setenv("ORQ_ROLE", "autor")
    with pytest.raises(SystemExit, match="--mismo-laboratorio lo piden solo la persona o el Maestro"):
        _new(repo, *ASK)
    assert _box(repo).list() == []


def test_2_the_history_says_whether_another_lab_could_have_audited(repo, monkeypatch):
    person(monkeypatch)
    _labs(monkeypatch, {"claude", "agy"})
    assert _new(repo, *ASK) == 0
    note = _box(repo).get("T-001").history[0].note
    assert "había otro laboratorio instalado y con sesión que podía auditar (agy:gemini-4-carbon@high)" in note
    _labs(monkeypatch, {"claude", "agy"}, no_session={"agy"})
    assert _new(repo, *ASK) == 0
    note = _box(repo).get("T-002").history[0].note
    assert "no había otro laboratorio instalado y con sesión que pudiera auditar" in note and "agy" in note
    _labs(monkeypatch, {"claude"})
    assert _new(repo, *ASK) == 0
    assert "no había otro laboratorio instalado y con sesión" in _box(repo).get("T-003").history[0].note


def _gemini_quota(used: float, resets_at: float | None) -> None:
    """What the quota board on disk says of both of agy's Gemini pools."""
    board = QuotaBoard()
    for name in (POOL_GEMINI, POOL_ARGON):
        board.pools[name] = Pool(name, windows={"7d": Window(used, resets_at)})
    board._save()


@pytest.mark.parametrize("used", [1.0, 0.9])                       # spent, and past the profile's stop limit
def test_a_lab_with_a_session_but_no_quota_could_not_have_audited(repo, monkeypatch, capsys, used):
    person(monkeypatch)
    _labs(monkeypatch, {"claude", "agy"})
    back = time.time() + 3 * 86400
    _gemini_quota(used, back)
    assert _new(repo, *ASK) == 0
    note = _box(repo).get("T-001").history[0].note
    assert "podía auditar" not in note and "no había otro laboratorio" in note
    assert f"Google sin cuota, vuelve el {time.strftime('%d/%m a las %H:%M', time.localtime(back))}" in note
    assert note.split("; ", 1)[1] in capsys.readouterr().err
    _gemini_quota(used, None)                                      # nothing says when
    assert _new(repo, *ASK) == 0
    assert "Google sin cuota, no se sabe cuándo vuelve" in _box(repo).get("T-002").history[0].note


def test_a_lab_with_quota_left_could_have_audited_as_before(repo, monkeypatch):
    person(monkeypatch)
    _labs(monkeypatch, {"claude", "agy"})
    for resets_at, used in [(time.time() + 3600, 0.5), (time.time() - 60, 1.0)]:     # margin, and a window reset since
        _gemini_quota(used, resets_at)
        assert _new(repo, *ASK) == 0
    for ticket in _box(repo).list():
        assert "había otro laboratorio instalado y con sesión que podía auditar (agy:gemini-4-carbon@high)" in \
            ticket.history[0].note


def test_3_a_marked_audit_that_says_it_fixes_a_ticket_does_not_count_against_it(repo):
    profile, box = load_profile(repo), _box(repo)
    opus = AgentReq(engine="claude", model="opus", effort="high", role="autor")
    neon = ReviewReq(engine="agy", model="gemini-4-neon", effort="high", role="auditor")
    old = time.time() - 30 * 86400
    box.create(Ticket(id="T-001", kind="implement", title="x", author=opus, reviews=[neon], state=M.DONE,
                      verdicts=[{"reviewer": "agy:gemini-4-neon@high", "mode": "blind_audit", "round": 0,
                                 "verdict": "APPROVE", "findings": 0, "verified": 0, "items": []}],
                      runs=[RunRecord(agent_id="a", role="autor", engine="claude", model="opus", effort="high",
                                      started=old - 600, ended=old - 300, ok=True)],
                      history=[HistoryItem(state=M.DONE, ts=old)]))
    box.create(_closed_audit("T-002", ReviewReq(engine="claude", model="sonnet", effort="high", role="auditor"),
                             marked=True).model_copy(update={"fixes": ["T-001"]}))
    result = ev.evaluate([profile], cut_off=LATER, usage={})
    facts = next(f for f in result.facts if f["ticket"] == "T-001")
    assert facts["fixed_by"] == [] and facts["author_outcome"]["why"] != "corregido después"
    assert all(not r["false_approval"] for r in facts["reviewer_outcomes"])


def test_3_fixes_and_the_option_together_are_refused(repo, monkeypatch):
    person(monkeypatch)
    with pytest.raises(SystemExit, match="--fixes no va con --mismo-laboratorio"):
        _new(repo, *ASK, "--fixes", "T-009")
    assert _box(repo).list() == []


def test_4_the_mark_only_holds_on_an_audit_when_a_ticket_is_read(repo):
    box = _box(repo)
    box.create(Ticket(id="T-001", kind="implement", title="x", author=AgentReq(model="opus")))
    path = box._path("T-001")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["same_lab_audit"] = True
    path.write_text(json.dumps(data), encoding="utf-8")
    assert box.get("T-001").same_lab_audit is False
    assert Ticket(id="T-002", kind="implement", title="x", same_lab_audit=True).same_lab_audit is False
    assert Ticket(id="T-003", kind="spec_review", title="x", same_lab_audit=True).same_lab_audit is True
    # and so the implement stays in the ranking
    box.save(box.get("T-001").model_copy(update={"state": M.DONE}))
    result = ev.evaluate([load_profile(repo)], cut_off=LATER, usage={})
    assert result.not_independent == 0 and any(f["ticket"] == "T-001" for f in result.facts)


def test_5_the_line_does_not_say_same_lab_when_the_labs_differ_or_are_unknown():
    same = same_lab_independence("opus", "claude-sonnet-5-5-high", {})
    assert same.startswith(f"{NOT_INDEPENDENT}: auditoría del mismo laboratorio")
    for line in (same_lab_independence("opus", "gemini-4-neon-high", {}),
                 same_lab_independence(None, "gemini-4-neon-high", {}),
                 same_lab_independence("modelo-de-casa:7b", "claude-sonnet-5-5-high", {}),
                 same_lab_independence(None, "gemini-4-neon-high", {"anthropic": "Co-Authored-By: Claude"})):
        assert line.startswith("NO independiente: auditoría marcada con --mismo-laboratorio")
        assert "mismo laboratorio" not in line.replace("--mismo-laboratorio", "")
    assert "de laboratorios distintos" in same_lab_independence("opus", "gemini-4-neon-high", {})
    assert "audita gemini-4-neon-high (Google)" in same_lab_independence("opus", "gemini-4-neon-high", {})
    signed = same_lab_independence(None, "claude-sonnet-5-5-high", {"anthropic": "Co-Authored-By: Claude"})
    assert signed.startswith(f"{NOT_INDEPENDENT}: auditoría del mismo laboratorio")


async def test_5_reassigned_to_another_lab_its_verdict_does_not_say_same_lab(repo, monkeypatch):
    monkeypatch.setattr(catalog, "model_problem", lambda engine, model: None)
    monkeypatch.setenv("FAKE_VERDICT", APPROVE)
    hub, scheduler = _scheduler(repo)
    hub.mailbox.create(_marked("T-001"))
    R.reassign(hub.profile, hub.mailbox, "T-001", "agy:gemini-4-neon@high", motivo="ya hay cuota de Gemini")
    done = await scheduler.run_ticket("T-001")
    line = done.verdicts[0]["independence"]
    assert done.same_lab_audit and line.startswith("NO independiente: auditoría marcada con --mismo-laboratorio")
    assert "de laboratorios distintos" in line
    await hub.stop_all()


# -- tests the audit asked for ------------------------------------------------------------------------------------


def _paused_audit(tid: str, marked: bool, now: float) -> Ticket:
    ago = now - 3 * 86400
    return Ticket(id=tid, kind="audit_only", title="auditar", target="HEAD", reviewed_model="gemini-4-neon",
                  state=M.PAUSED_QUOTA, same_lab_audit=marked,
                  reviews=[ReviewReq(engine="claude", model="opus", effort="high", role="auditor")],
                  runs=[RunRecord(agent_id=f"r-{tid}", role="auditor", engine="claude", model="opus", effort="high",
                                  started=ago - 60, ended=ago, ok=False, note="rate limit")],
                  history=[HistoryItem(ts=ago - 60, state=M.REVIEW), HistoryItem(ts=ago, state=M.PAUSED_QUOTA)])


def test_the_quota_suggestion_admits_the_authors_lab_only_on_a_marked_audit(repo, monkeypatch):
    monkeypatch.setattr(catalog, "model_problem", lambda engine, model: None)
    profile, hub, now = load_profile(repo), Hub(load_profile(repo)), time.time()
    hub.quota.pools[POOL_GEMINI] = Pool(POOL_GEMINI, windows={"5h": Window(0.20, now + 3600, "allowed")})
    hub.quota.pools[POOL_ANTHROPIC] = Pool(POOL_ANTHROPIC, windows={"5h": Window(0.95, now + 3600, "allowed")})
    plain, marked = _paused_audit("T-001", False, now), _paused_audit("T-002", True, now)
    # Gemini wrote it: an unmarked audit has no auditor to move to with only claude and agy here
    assert R.quota_suggestion(plain, profile, hub.quota, installed_engines=["claude", "agy"], now=now) is None
    sug = R.quota_suggestion(marked, profile, hub.quota, installed_engines=["claude", "agy"], now=now)
    assert sug is not None and sug.target == "review" and sug.agent.startswith("agy:gemini")


def test_the_notice_of_a_marked_audit_that_asks_for_changes_says_it_too():
    ticket = _approved_marked().model_copy(update={"verdicts": [{"reviewer": "agy:claude-opus-5-5-high",
                                                                 "verdict": "REQUEST_CHANGES", "verified": 1}]})
    told_ = notices.for_ticket(ticket, "veredicto")
    assert told_ is not None and f"pide cambios en una auditoría {NOT_INDEPENDENT}" in told_.text
    assert not told_.title.startswith("Listo para integrar")


def test_an_open_marked_audit_is_counted_apart_and_scores_nobody(repo):
    profile, box = load_profile(repo), _box(repo)
    box.create(_marked("T-001", state=M.REVIEW))
    box.create(_closed_audit("T-002", ReviewReq(engine="claude", model="sonnet", effort="high", role="auditor"),
                             marked=True))
    result = ev.evaluate([profile], cut_off=LATER, usage={})
    assert result.not_independent == 2 and result.tickets == 0 and result.facts == [] and result.unscored == {}
    assert result.cells == {}


def test_with_the_autopilot_the_maestro_may_close_a_marked_audit_escalated_for_a_permission(repo, monkeypatch, capsys):
    """What the autopilot does with it: the same as with any read-only ticket stopped by a permission whose report
    is enough. Closing it is not approving anything (no path reads an audit's verdict for another ticket) and the
    mark stays on the closed ticket."""
    profile, box = load_profile(repo), _box(repo)
    path = profile.state_dir / "deliveries" / "T-001.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(BLOCKED, encoding="utf-8")
    box.create(_marked("T-001", delivery=str(path)))
    box.transition("T-001", M.REVIEW)
    box.transition("T-001", M.ESCALATED, f"informe en {path}; pide permiso: ejecutar `git ls-files`")
    maestro(monkeypatch)
    assert autopilot.may_accept(profile, box.get("T-001"), "maestro") is not None          # autopilot off
    profile.save_session(autopilot=True)
    assert autopilot.may_accept(profile, box.get("T-001"), "maestro") is None
    assert cli.main(["ticket", "aceptar", "T-001", "--motivo", "el informe responde; git ls-files sobraba",
                     "-C", str(repo)]) == 0
    closed = box.get("T-001")
    assert closed.state == M.DONE and closed.same_lab_audit
