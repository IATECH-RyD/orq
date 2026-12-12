"""``orq pendientes``: the list of what the person has to do (core/pendientes.py), its permissions and limits,
its place at the top of ``orq status``, and the Maestro's instructions to publish it."""

from __future__ import annotations

import json

import pytest

from orq import cli
from orq.adapters import agy as agy_adapter, claude as claude_adapter
from orq.config import load_profile
from orq.core import caller, pendientes


def run(repo, *args: str) -> int:
    return cli.main([*args, "-C", str(repo)])


def state_of(repo):
    return load_profile(repo).state_dir


def as_maestro(monkeypatch) -> None:
    monkeypatch.setenv("ORQ_MODE", "maestro")


def as_agent(monkeypatch) -> None:
    monkeypatch.setenv("ORQ_MODE", "author")
    monkeypatch.setenv("ORQ_ROLE", "autor")


def put(repo, *steps: str) -> int:
    return run(repo, "pendientes", "poner", *steps)


# -- 1. poner replaces the list and keeps the order; ver prints it; hecho and deshacer mark ----------------------

def test_poner_replaces_the_whole_list_in_the_given_order(repo, capsys):
    assert put(repo, "Ahora: instala el APK", "Cuando te avise: prueba el login", "Mañana: revisa T-012") == 0
    lista = pendientes.load(state_of(repo))
    assert [s.text for s in lista.steps] == ["Ahora: instala el APK", "Cuando te avise: prueba el login",
                                            "Mañana: revisa T-012"]
    assert [s.n for s in lista.steps] == [1, 2, 3] and not any(s.done for s in lista.steps)
    assert all(s.by == "humano" and s.at > 0 for s in lista.steps)
    assert put(repo, "Solo esto") == 0                    # replaces: what no longer applies is gone
    assert [s.text for s in pendientes.load(state_of(repo)).steps] == ["Solo esto"]
    capsys.readouterr()


def test_ver_prints_it_numbered_with_what_is_done_marked(repo, capsys):
    put(repo, "uno", "dos", "tres")
    run(repo, "pendientes", "hecho", "2")
    capsys.readouterr()
    assert run(repo, "pendientes", "ver") == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["1. [ ] uno", "2. [x] dos", "3. [ ] tres"]
    assert run(repo, "pendientes") == 0                   # no action is ver
    assert capsys.readouterr().out.splitlines() == out


def test_ver_of_an_empty_list_says_so(repo, capsys):
    assert run(repo, "pendientes", "ver") == 0
    assert "nada pendiente" in capsys.readouterr().out


def test_hecho_marks_several_and_deshacer_takes_one_back(repo, capsys):
    put(repo, "a", "b", "c")
    assert run(repo, "pendientes", "hecho", "1", "3") == 0
    steps = pendientes.load(state_of(repo)).steps
    assert [s.done for s in steps] == [True, False, True]
    assert steps[0].done_by == "humano" and steps[0].done_at > 0 and steps[1].done_by == ""
    assert run(repo, "pendientes", "deshacer", "3") == 0
    steps = pendientes.load(state_of(repo)).steps
    assert [s.done for s in steps] == [True, False, False] and steps[2].done_at == 0
    out = capsys.readouterr().out
    assert "Paso 1 hecho: a" in out and "Paso 3 otra vez pendiente: c" in out
    assert run(repo, "pendientes", "hecho", "1") == 0     # already done: says so, changes nothing
    assert "Ya estaba así" in capsys.readouterr().out


def test_a_number_that_does_not_exist_marks_nothing(repo, capsys):
    put(repo, "a", "b")
    capsys.readouterr()
    for numbers in (["1", "5"], ["0"], ["x"], []):
        assert run(repo, "pendientes", "hecho", *numbers) == 2, numbers
    assert not any(s.done for s in pendientes.load(state_of(repo)).steps)
    err = capsys.readouterr().err
    assert "no hay un paso 5" in err and "no es un número" in err and "di qué paso" in err
    assert run(repo, "pendientes", "deshacer", "1", "2") == 2     # one at a time
    assert "de uno en uno" in capsys.readouterr().err


def test_marking_on_no_list_says_there_is_none(repo, capsys):
    assert run(repo, "pendientes", "hecho", "1") == 2
    assert "no hay lista" in capsys.readouterr().err


def test_limpiar_and_poner_without_steps_empty_the_list(repo, capsys):
    put(repo, "a", "b")
    assert run(repo, "pendientes", "limpiar") == 0
    assert pendientes.load(state_of(repo)).steps == []
    put(repo, "a")
    assert put(repo) == 0
    assert pendientes.load(state_of(repo)).steps == []
    assert run(repo, "pendientes", "limpiar", "algo") == 2        # limpiar takes no steps
    capsys.readouterr()


# -- limits: 12 steps, 300 characters, plain text -----------------------------------------------------------------

def test_twelve_steps_are_allowed_and_a_thirteenth_is_refused_with_a_clear_message(repo, capsys):
    assert put(repo, *[f"paso {i}" for i in range(1, 13)]) == 0
    capsys.readouterr()
    assert put(repo, *[f"otro {i}" for i in range(1, 14)]) == 2
    err = capsys.readouterr().err
    assert "demasiados pasos: 13" in err and "12" in err
    assert len(pendientes.load(state_of(repo)).steps) == 12      # the refused call changed nothing
    assert pendientes.load(state_of(repo)).steps[0].text == "paso 1"


def test_a_step_of_300_characters_is_allowed_and_one_of_301_is_refused(repo, capsys):
    assert put(repo, "x" * 300) == 0
    capsys.readouterr()
    assert put(repo, "ok", "y" * 301) == 2
    err = capsys.readouterr().err
    assert "el paso 2 tiene 301 caracteres" in err and "300" in err
    assert [s.text for s in pendientes.load(state_of(repo)).steps] == ["x" * 300]


def test_an_empty_step_is_refused(repo, capsys):
    assert put(repo, "ok", "   ") == 2
    assert "el paso 2 está vacío" in capsys.readouterr().err


def test_the_text_is_plain_nothing_in_it_is_interpreted(repo, capsys):
    nasty = "[bold red]hola[/] $(rm -rf /) `echo x` {0} \x1b[31mrojo\x1b[0m\nsegunda línea\tcon tab"
    assert put(repo, nasty) == 0
    text = pendientes.load(state_of(repo)).steps[0].text
    # kept as it is, except that control characters and line breaks are single spaces
    assert text.startswith("[bold red]hola[/] $(rm -rf /) `echo x` {0} ")
    assert "\x1b" not in text and "\n" not in text and "\t" not in text and "segunda línea con tab" in text
    capsys.readouterr()
    run(repo, "pendientes", "ver")
    assert "\x1b" not in capsys.readouterr().out
    run(repo, "status")
    assert "[bold red]hola[/]" in capsys.readouterr().out


# -- 2. who may do what ------------------------------------------------------------------------------------------

def test_the_maestro_puts_and_clears_but_does_not_mark_done(repo, monkeypatch, capsys):
    as_maestro(monkeypatch)
    assert put(repo, "a", "b") == 0
    assert all(s.by == "maestro" for s in pendientes.load(state_of(repo)).steps)
    assert run(repo, "pendientes", "ver") == 0
    capsys.readouterr()
    for action in ("hecho", "deshacer"):
        assert run(repo, "pendientes", action, "1") == 2
        err = capsys.readouterr().err
        assert "es de la persona" in err and "orq pendientes poner" in err
    assert not any(s.done for s in pendientes.load(state_of(repo)).steps)
    assert run(repo, "pendientes", "limpiar") == 0
    assert pendientes.load(state_of(repo)).steps == []


def test_the_maestro_with_full_power_still_does_not_mark_done(repo, monkeypatch, capsys):
    put(repo, "a")
    assert run(repo, "piloto", "pleno", "--objetivo", "cerrar lo entregado") == 0
    as_maestro(monkeypatch)
    assert run(repo, "pendientes", "hecho", "1") == 2
    assert "es de la persona" in capsys.readouterr().err
    assert not pendientes.load(state_of(repo)).steps[0].done
    assert put(repo, "b") == 0
    assert caller.pendientes_refusal("hecho", caller.MAESTRO) is not None


@pytest.mark.parametrize("action,extra", [("poner", ["a"]), ("limpiar", []), ("ver", []), ("hecho", ["1"]),
                                          ("deshacer", ["1"])])
def test_an_agent_of_a_ticket_can_do_nothing_with_it(repo, monkeypatch, capsys, action, extra):
    put(repo, "a", "b")
    before = (state_of(repo) / pendientes.FILE).read_text(encoding="utf-8")
    as_agent(monkeypatch)
    assert run(repo, "pendientes", action, *extra) == 2
    assert "no lo ejecuta un agente de un ticket" in capsys.readouterr().err
    assert (state_of(repo) / pendientes.FILE).read_text(encoding="utf-8") == before


def test_a_command_run_from_a_tickets_work_folder_is_an_agents(repo, monkeypatch, capsys):
    """Even with no ORQ_MODE: the folder gives it away (core/caller.py)."""
    work = state_of(repo) / "worktrees" / "T-001"
    work.mkdir(parents=True)
    monkeypatch.chdir(work)
    assert put(repo, "a") == 2
    assert "no lo ejecuta un agente de un ticket" in capsys.readouterr().err


def test_the_person_can_do_everything(repo, monkeypatch):
    for action, extra in (("poner", ["a", "b"]), ("hecho", ["1"]), ("deshacer", ["1"]), ("ver", []), ("limpiar", [])):
        assert run(repo, "pendientes", action, *extra) == 0, action
    assert caller.pendientes_refusal("hecho", caller.PERSON) is None


def test_every_engine_closes_the_command_to_the_agents_it_launches():
    assert "Bash(orq pendientes*)" in claude_adapter.AGENT_DENIED
    assert "PowerShell(orq pendientes*)" in claude_adapter.AGENT_DENIED
    assert "command(regex:^orq pendientes.*)" in agy_adapter.AUTHOR_DENY
    # and the Maestro's own rules do not close it
    assert "Bash(orq *)" in claude_adapter.MAESTRO_ALLOWED


# -- 3. orq status: «Te toca» on top, only with steps still to do -------------------------------------------------

def test_status_shows_te_toca_above_everything_with_numbers(repo, capsys):
    put(repo, "Ahora: instala el APK", "Cuando te avise: prueba el login")
    capsys.readouterr()
    assert run(repo, "status") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[:3] == ["Te toca:", "  1. Ahora: instala el APK", "  2. Cuando te avise: prueba el login"]
    assert out[3].startswith("Proyecto ")
    assert out.index("Agentes:") > 3 and out.index("Tickets:") > out.index("Agentes:")


def test_status_keeps_the_numbers_of_the_list_and_counts_what_is_done(repo, capsys):
    put(repo, "uno", "dos", "tres")
    run(repo, "pendientes", "hecho", "1")
    capsys.readouterr()
    run(repo, "status")
    out = capsys.readouterr().out.splitlines()
    assert out[:4] == ["Te toca:", "  2. dos", "  3. tres", "  (1 ya hecho: orq pendientes ver)"]


def test_status_shows_nothing_when_everything_is_done_or_there_is_no_list(repo, capsys):
    run(repo, "status")
    assert "Te toca" not in capsys.readouterr().out
    put(repo, "uno", "dos")
    run(repo, "pendientes", "hecho", "1", "2")
    capsys.readouterr()
    run(repo, "status")
    out = capsys.readouterr().out
    assert "Te toca" not in out and out.startswith("Proyecto ")
    put(repo)
    capsys.readouterr()
    run(repo, "status")
    assert capsys.readouterr().out.startswith("Proyecto ")


# -- 5. a corrupt or half-written file does not break anything ---------------------------------------------------

CORRUPT = ["", "   \n", '{"steps": [{"text": "a", "do', "[1, 2, 3]", "null", '{"steps": "nada"}',
           '{"steps": [{"done": true}]}', '{"steps": [{"text": "a", "done": "sí"}]}', "\x00\x01\x02",
           json.dumps({"steps": [{"text": "x"} for _ in range(13)]})]


@pytest.mark.parametrize("content", CORRUPT)
def test_a_corrupt_file_is_an_empty_list_with_a_note_and_status_still_works(repo, capsys, content):
    path = state_of(repo) / pendientes.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    lista = pendientes.load(state_of(repo))
    assert lista.steps == [] and lista.note
    assert run(repo, "status") == 0
    out = capsys.readouterr().out
    assert "Te toca" not in out and "Nota: la lista de pendientes" in out and "Proyecto " in out
    assert run(repo, "pendientes", "ver") == 0
    assert "Nota:" in capsys.readouterr().out
    assert run(repo, "pendientes", "hecho", "1") == 2             # nothing can be marked in what cannot be read
    assert "No se puede marcar nada" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == content            # reading never rewrites it
    assert put(repo, "ya sí") == 0                                # a new list writes a good file
    assert pendientes.load(state_of(repo)).note == ""


def test_a_file_of_bytes_that_are_not_text_is_a_note_too(repo, capsys):
    path = state_of(repo) / pendientes.FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe\xfa{")
    assert pendientes.load(state_of(repo)).note
    assert run(repo, "status") == 0
    capsys.readouterr()


def test_the_file_is_written_atomically_and_leaves_no_temporary_one(repo):
    put(repo, "a", "b")
    names = sorted(p.name for p in state_of(repo).iterdir() if "pendientes" in p.name)
    assert names == [pendientes.FILE]
    data = json.loads((state_of(repo) / pendientes.FILE).read_text(encoding="utf-8"))
    assert data["steps"][0].keys() >= {"n", "text", "done", "by", "at"}


def test_a_mark_made_on_a_list_that_has_been_replaced_is_not_applied(repo):
    put(repo, "a", "b")
    seen = pendientes.load(state_of(repo)).rev
    put(repo, "otra cosa", "y otra")            # the Maestro put a new list while the person looked at the old one
    with pytest.raises(pendientes.PendientesError, match="cambió"):
        pendientes.mark(state_of(repo), [2], by="humano", rev=seen)
    assert not any(s.done for s in pendientes.load(state_of(repo)).steps)


def test_named_tickets_and_decisions():
    assert pendientes.named_in("Revisa T-12 y contesta D-003; luego T-012 otra vez") == ["T-012", "D-003"]
    assert pendientes.named_in("sin nada, ni AT-1 ni T-") == []


# -- 4/5. what the Maestro is told ------------------------------------------------------------------------------

def test_the_maestro_is_told_to_publish_what_the_person_must_do(repo):
    from orq.core import maestro

    text = maestro.INSTRUCTIONS
    assert "orq pendientes poner" in text and "orq pendientes limpiar" in text and "orq pendientes ver" in text
    assert "un paso por argumento" in text and "en orden" in text
    assert "orq pendientes hecho" in text and "no lo marcas tú" in text
