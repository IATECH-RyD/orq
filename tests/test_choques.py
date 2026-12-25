"""The clashes between a ticket's branch and the project's: what the ticket keeps (``Ticket.clashes``), its card and the
line of ``orq rsi``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import git
from test_integrate import _approved, _deliver, _refusal_of, _script
from test_ponerse_al_dia import _commit, _ticket_branch

from orq import cli
from orq.config import load_profile
from orq.core import models as M, retro, rsi, worktrees
from orq.core.models import Ticket


def _clashes(hub, ticket_id: str = "T-001") -> list[dict]:
    return hub.mailbox.get(ticket_id).clashes


# -- what the ticket keeps ------------------------------------------------------------------------------------

async def test_a_clash_when_put_up_to_date_keeps_the_files_and_with_which_ticket(repo, tmp_path):
    _commit(repo, "año.txt", "uno\n", "tema")
    hub, scheduler, ticket, folder, base = _ticket_branch(repo, tmp_path)
    _commit(folder, "año.txt", "lo del ticket\n", "cambia el tema")
    _commit(repo, "ajeno.txt", "x\n", "feat: otra cosa (T-008)")
    named = _commit(repo, "año.txt", "lo de main\n", "feat: cambia el tema (T-007, auditoría T-005)")
    _commit(repo, "año.txt", "lo de main, más\n", "sin ticket en el asunto")
    tip = _commit(repo, "año.txt", "lo de main, y más\n", "lo que se integró sin decir su ticket")
    hub.mailbox.create(Ticket(id="T-009", title="otro", state=M.DONE, merged_commit=tip))
    assert named != tip

    clash, moved = await scheduler._catch_up(ticket, folder, base)

    assert clash and moved is None
    [item] = _clashes(hub)
    assert item["kind"] == "texto" and item["where"] == "compuertas" and item["files"] == ["año.txt"]
    assert item["with"] == ["T-009", "T-007"] and len(item["commits"]) == 1 and item["target"] == tip
    assert item["outcome"] == "escaló" and item["rounds"] == 0 and not item["settled"]

    # the same clash found again, with nothing new, is the same one
    await scheduler._catch_up(ticket, folder, base)
    assert _clashes(hub) == [item]


async def test_a_clash_orq_gets_past_by_itself_says_so(repo, tmp_path):
    _commit(repo, "tema.txt", "uno\n", "tema")
    hub, scheduler, ticket, folder, base = _ticket_branch(repo, tmp_path)
    _commit(folder, "tema.txt", "dos\n", "primer paso")
    _commit(folder, "tema.txt", "tres\n", "segundo paso")
    tip = _commit(repo, "tema.txt", "tres\n", "main llega a lo mismo (T-007)")

    assert await scheduler._catch_up(ticket, folder, base) == ("", tip)

    [item] = _clashes(hub)
    assert (item["outcome"], item["files"], item["with"], item["rounds"]) == ("orq", ["tema.txt"], ["T-007"], 0)
    assert item["settled"] and hub.mailbox.get("T-001").base == tip


async def test_without_a_clash_nothing_is_asked_nor_written(repo, tmp_path, monkeypatch):
    hub, scheduler, ticket, folder, base = _ticket_branch(repo, tmp_path)
    _commit(folder, "nuevo.txt", "del ticket\n", "archivo")
    tip = _commit(repo, "otro.txt", "de main\n", "main sigue")

    def never(*_a, **_k):
        raise AssertionError("no hay choque: nada que preguntar a git")

    monkeypatch.setattr(worktrees, "unmerged_files", never)
    monkeypatch.setattr(worktrees, "came_in", never)
    assert await scheduler._catch_up(ticket, folder, base) == ("", tip) and not _clashes(hub)


async def test_a_clash_that_cannot_be_written_down_stops_nothing(repo, tmp_path, monkeypatch):
    _commit(repo, "tema.txt", "uno\n", "tema")
    hub, scheduler, ticket, folder, base = _ticket_branch(repo, tmp_path)
    _commit(folder, "tema.txt", "dos\n", "primer paso")
    _commit(folder, "tema.txt", "tres\n", "segundo paso")
    tip = _commit(repo, "tema.txt", "tres\n", "main llega a lo mismo")
    said: list[str] = []
    monkeypatch.setattr(hub, "note", lambda text, *_a: said.append(text))

    def broken(*_a, **_k):
        raise OSError("disco lleno")

    monkeypatch.setattr(worktrees, "came_in", broken)
    assert await scheduler._catch_up(ticket, folder, base) == ("", tip)
    assert any("no se pudo anotar el choque" in s and "disco lleno" in s for s in said) and not _clashes(hub)


async def test_a_refused_integration_that_goes_back_to_its_author_counts_its_rounds(repo):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    assert _clashes(hub) == []                              # joined and nothing clashed: measured
    _commit(repo, "nuevo_1.txt", "otra cosa en main\n", "main se movió (T-007)")
    assert "choca con main" in _refusal_of(repo)
    _refusal_of(repo)                                       # asked for again: the same clash
    [item] = _clashes(hub)
    assert (item["where"], item["files"], item["with"], item["outcome"]) == (
        "integración", ["nuevo_1.txt"], ["T-007"], "escaló")

    hub.mailbox.transition("T-001", M.QUEUED, "vuelve a su autor")
    await scheduler.run_ticket("T-001")
    item = _clashes(hub)[0]
    assert item["outcome"] == "autor" and item["rounds"] >= 1


async def test_a_clash_found_while_integrating_is_kept_too(repo):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])     # asked for while it still fits
    _commit(repo, "nuevo_1.txt", "otra cosa en main\n", "main se movió (T-007)")
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN and "choca con main" in final.history[-1].note
    [item] = final.clashes
    assert (item["where"], item["files"], item["with"]) == ("integración", ["nuevo_1.txt"], ["T-007"])


# -- a gate that fails only once joined -----------------------------------------------------------------------

def _gate(tmp_path: Path, body: str) -> str:
    cmd = _script(tmp_path, "mira.py", body)
    return f"[gates.junta]\ncmd = '{cmd}'\ndefault = true\n[integrate]\ngates = ['junta']\n"


async def _integrated_after(repo: Path, tmp_path: Path, body: str, moves: bool = True) -> list[dict]:
    hub, scheduler = _approved(repo, _gate(tmp_path, body))
    await _deliver(hub, scheduler)
    if moves:
        _commit(repo, "ajeno.txt", "x\n", "feat: lo ajeno (T-007)")
    (tmp_path / "integrando").write_text("", encoding="utf-8")
    cli.main(["ticket", "integrate", "T-001", "-C", str(repo)])
    await scheduler._guard("T-001")
    final = hub.mailbox.get("T-001")
    assert final.state == M.AWAITING_HUMAN and "«junta» falló" in final.history[-1].note
    return final.clashes


async def test_a_gate_that_passed_on_the_branch_and_fails_once_joined_is_a_mismatch(repo, tmp_path):
    [item] = await _integrated_after(repo, tmp_path, "import os, sys\nsys.exit(3 if os.path.exists('ajeno.txt') else 0)\n")
    assert item["kind"] == "al juntar" and item["gate"] == "junta" and item["files"] == []
    assert item["with"] == ["T-007"] and item["outcome"] == "escaló" and item["where"] == "integración"


async def test_a_gate_that_fails_with_nothing_of_others_is_no_mismatch(repo, tmp_path):
    flag = (tmp_path / "integrando").as_posix()
    body = f"import os, sys\nsys.exit(3 if os.path.exists(r'{flag}') else 0)\n"
    assert await _integrated_after(repo, tmp_path, body, moves=False) == []


@pytest.mark.parametrize("change", ["otro commit", "nunca pasó", "inestable", "sin tiempo"])
def test_what_cannot_be_told_apart_is_not_called_a_mismatch(repo, change):
    from orq.core.integrate import GateFailed, _failed_by_joining

    wanted = git(repo, "rev-parse", "HEAD")
    _commit(repo, "ajeno.txt", "x\n", "main sigue")
    ticket = Ticket(id="T-001", title="x", evidence=[{"gate": "junta", "ok": True, "head": wanted}])
    assert _failed_by_joining(ticket, repo, wanted, GateFailed("falló", "junta", 3))
    if change == "otro commit":
        ticket.evidence[0]["head"] = "0" * 40
    elif change == "nunca pasó":
        ticket.evidence[0]["ok"] = False
    elif change == "inestable":
        ticket.unstable = [{"gate": "junta"}]
    code = 124 if change == "sin tiempo" else 3
    assert not _failed_by_joining(ticket, repo, wanted, GateFailed("falló", "junta", code))


# -- the rounds and the card ----------------------------------------------------------------------------------

def _clash(files=("a.py",), outcome="escaló", kind="texto", **more) -> dict:
    return {"at": 1.0, "kind": kind, "where": "compuertas", "files": list(files), "with": [], "commits": [],
            "target": "abc", "outcome": outcome, "rounds": 0, "settled": 0.0, **more}


def test_the_rounds_of_a_clash_end_when_its_gates_pass(tmp_path):
    ticket = Ticket(id="T-001", title="x", clashes=[_clash(outcome="orq", settled=1.0), _clash()])
    retro.author_turn(ticket)
    retro.author_turn(ticket)
    retro.settle(ticket)
    retro.author_turn(ticket)               # a correction for its reviewer: not for the clash
    card = retro.card(ticket, tmp_path)
    assert [(c["outcome"], c["rounds"]) for c in card["clashes"]] == [("orq", 0), ("autor", 2)]
    assert card["clash_rounds"] == 2 and json.dumps(card["clashes"], ensure_ascii=False)


def test_an_old_ticket_reads_as_not_measured_and_not_as_without_clashes(tmp_path):
    old = Ticket(id="T-001", title="x").model_dump(mode="json")
    del old["clashes"]
    ticket = Ticket.model_validate(old)
    retro.author_turn(ticket)
    retro.settle(ticket)
    card = retro.card(ticket, tmp_path)
    assert ticket.clashes is None and card["clashes"] is None and card["clash_rounds"] is None


def test_a_name_git_quotes_is_the_one_on_disk():
    assert worktrees.unquoted('"docs/a\\303\\261o.md"') == "docs/año.md"
    assert worktrees.unquoted('"docs/a/303/261o.md"') == "docs/año.md"
    assert worktrees.unquoted("src/a.py") == "src/a.py"


# -- the line of orq rsi --------------------------------------------------------------------------------------

def _said(repo: Path, *cards: dict) -> list[str]:
    profile = load_profile(repo)
    profile.state_dir.mkdir(parents=True, exist_ok=True)
    (profile.state_dir / "retro.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cards), encoding="utf-8")
    proposals, notes = rsi.analyse(profile)
    assert not notes or all(n in rsi.render(proposals, notes) for n in notes)
    return [n for n in notes if n.startswith("choques")]


def test_rsi_sums_the_clashes_up_and_counts_apart_what_was_not_measured(repo):
    assert _said(repo,
                 {"ticket": "T-001"},                                                       # an older card
                 {"ticket": "T-002", "clashes": None},
                 {"ticket": "T-003", "clashes": []},
                 {"ticket": "T-004", "clashes": []},                                        # closed twice: the last one
                 {"ticket": "T-004", "clashes": [_clash(["a.py", "b.py"], "autor"), _clash(["a.py"])]},
                 {"ticket": "T-005", "clashes": [_clash(["a.py", "c.py", "d.py"], "orq")]},
                 {"ticket": "T-006", "clashes": [_clash([], kind="al juntar", outcome="autor")]},
                 ) == ["choques: 2 de 4 tickets cerrados con dato (50%); donde más: a.py (2), b.py (1), c.py (1); "
                       "1 volvió al autor; 1 con una compuerta que falló solo al juntar. Sin dato: 2"]


def test_rsi_says_nothing_without_clashes(repo):
    assert _said(repo) == [] and _said(repo, {"ticket": "T-001"}, {"ticket": "T-002", "clashes": []}) == []


async def test_a_refusal_that_cannot_be_written_down_is_the_same_refusal_and_says_it(repo, monkeypatch):
    hub, scheduler = _approved(repo)
    await _deliver(hub, scheduler)
    _commit(repo, "nuevo_1.txt", "otra cosa en main\n", "main se movió")

    def broken(*_a, **_k):
        raise OSError("disco lleno")

    monkeypatch.setattr(worktrees, "came_in", broken)
    said = _refusal_of(repo)
    assert "choca con main" in said and "No se pudo anotar el choque" in said and _clashes(hub) == []
