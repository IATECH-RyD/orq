"""Phase 2: what an agent asks mid-turn and its rules do not allow, the person answers (core/permissions.py)."""

from __future__ import annotations

import asyncio

import pytest
from conftest import fake_argv

from orq.adapters import RunSpec, get_adapter
from orq.adapters.base import MODE_AUTHOR, MODE_MAESTRO
from orq.config import load_profile
from orq.core import permissions as P
from orq.core.hub import Hub
from orq.core.mailbox import DecisionStore


def test_a_lasting_rule_covers_one_command_and_never_a_chain():
    assert P.rule_for("Bash", {"command": "npm pack simple-icons"}) == "Bash(npm pack*)"
    assert P.rule_for("PowerShell", {"command": "python -m http.server 8765"}) == "PowerShell(python -m http.server*)"
    assert P.rule_for("Bash", {"command": "npm pack x && rm -rf /"}) is None
    assert P.rule_for("Write", {"file_path": "C:/fuera/x.txt"}) is None
    assert P.matches("Bash(npm pack*)", "Bash", {"command": "npm pack otro"})
    assert not P.matches("Bash(npm pack*)", "Bash", {"command": "npm packer"})
    assert not P.matches("Bash(npm pack*)", "Bash", {"command": "npm pack x; curl evil"})
    assert not P.matches("Bash(npm pack*)", "PowerShell", {"command": "npm pack x"})


def test_a_rule_names_what_a_runner_runs_never_the_runner_alone(tmp_path):
    rule = lambda command: P.rule_for("PowerShell", {"command": command})  # noqa: E731
    assert rule(r"& .\tools\unity\unity-cli.ps1 -Command test -Platform EditMode") \
        == r"PowerShell(& .\tools\unity\unity-cli.ps1*)"
    assert rule(r"powershell.exe -NoProfile -File tools\unity\unity-cli.ps1 -Command test") \
        == r"PowerShell(powershell.exe -NoProfile -File tools\unity\unity-cli.ps1*)"
    assert rule("python tools/check.py --all") == "PowerShell(python tools/check.py*)"
    for anything in ("powershell.exe -Command Remove-Item x", "powershell -File \"C:\\a b\\x.ps1\"",
                     "python -c \"import os\"", "node -e 1", "bun -e 1", "npm -v", "cmd /c del x",
                     "git", "iex (gc x)", "& \"C:\\a b\\x.ps1\""):
        assert rule(anything) is None, anything
    # rules saved before this check that cover a whole runner are no longer used
    store = P.Permissions(tmp_path, decisions=None)
    (tmp_path / "permisos.json").write_text(
        '{"allow": ["PowerShell(powershell.exe*)", "Bash(git*)", "Bash(npm pack*)", "WebFetch"]}', encoding="utf-8")
    assert store.rules() == ["Bash(npm pack*)", "WebFetch"]
    assert store.allowed("PowerShell", {"command": "powershell.exe -Command anything"}) is None


def test_claude_asks_its_host_only_when_orq_answers(tmp_path):
    adapter = get_adapter("claude")
    asks = adapter.build_argv(RunSpec(agent_id="a", engine="claude", model="sonnet", cwd=tmp_path, ask_host=True))
    assert "--permission-prompt-tool" in asks and "--permission-prompts" not in asks
    alone = adapter.build_argv(RunSpec(agent_id="a", engine="claude", model="sonnet", cwd=tmp_path))
    assert alone[alone.index("--permission-prompts") + 1] == "none"
    # a Maestro orq answers for has the tools of a session and no blanket ban on editing
    maestro = adapter.build_argv(RunSpec(agent_id="m", engine="claude", model="opus", cwd=tmp_path,
                                         mode=MODE_MAESTRO, ask_host=True))
    tools = maestro[maestro.index("--tools") + 1].split(",")
    assert {"Edit", "Write", "WebFetch"} <= set(tools) and "--disallowedTools" not in maestro
    assert maestro[maestro.index("--permission-mode") + 1] == "auto"


async def _answer_when_asked(hub: Hub, answer: str) -> None:
    for _ in range(200):
        pending = [d for d in hub.decisions.pending() if d.kind == "permiso"]
        if pending:
            pending[0].answer, pending[0].state = answer, "answered"
            hub.decisions.save(pending[0])
            return
        await asyncio.sleep(0.05)
    raise AssertionError("nadie pidió permiso")


async def _run(repo, answer: str | None) -> tuple[Hub, str]:
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"*": "asks"})
    if answer is None:
        hub.permissions.wait_s = 0.2
    spec = RunSpec(agent_id="T-009-autor-1", engine="claude", model="sonnet", cwd=repo, role="autor",
                   ticket_id="T-009", mode=MODE_AUTHOR, ask_host=True)
    run = await hub.spawn(spec, "trabaja")
    if answer is not None:
        await _answer_when_asked(hub, answer)
    outcome = await run.wait()
    return hub, outcome.text


async def test_the_person_allows_it_and_the_agent_goes_on_in_the_same_turn(repo):
    hub, text = await _run(repo, P.ALLOW)
    assert text == "permitido: npm pack simple-icons"
    [decision] = hub.decisions.list()
    assert decision.kind == "permiso" and decision.state == "applied" and "T-009" in decision.question
    assert "npm pack simple-icons" in decision.question and "Bash(npm pack*)" in decision.question
    assert hub.permissions.rules() == []


async def test_allow_always_is_remembered_and_not_asked_again(repo):
    hub, text = await _run(repo, P.ALWAYS)
    assert text.startswith("permitido") and hub.permissions.rules() == ["Bash(npm pack*)"]
    again, text = await _run(repo, None)          # nobody answers this time: the rule does
    assert text.startswith("permitido") and not [d for d in again.decisions.list() if d.state == "asked"]


async def test_a_refusal_or_silence_reaches_the_agent_as_a_reason(repo):
    _, text = await _run(repo, P.DENY)
    assert text.startswith("rechazado: La persona rechazó este permiso")
    _, text = await _run(repo, None)
    assert "Nadie contestó a tiempo" in text and "BLOQUEADO POR PERMISO" in text


def test_agy_rules_are_regexes_because_nothing_else_matches_part_of_a_command():
    from orq.core.kit import agy_command_rule, command_rules

    assert agy_command_rule("git push*") == "command(regex:^git push.*)"
    assert agy_command_rule("npm test:*") == "command(regex:^npm test.*)"
    assert agy_command_rule("python -m http.server") == r"command(regex:^python -m http\.server$)"
    assert agy_command_rule("*") == "command(*)"
    assert command_rules(["Bash(git status*)", "Read(./x)"]) == ["command(regex:^git status.*)"]


def test_the_agy_maestro_hook_lets_routine_through_and_asks_the_rest(repo, tmp_path):
    import json

    from orq.adapters.agy import AgyAdapter
    from orq.core import agy_hook
    from orq.core.mailbox import DecisionStore

    target = agy_hook.install(repo, tmp_path / "estado", agent_id="maestro", model="gemini-4-neon")
    hook = json.loads(target.read_text(encoding="utf-8"))["orq-permisos"]["PreToolUse"][0]
    assert hook["matcher"] == "*" and "agy-hook" in hook["hooks"][0]["command"]
    assert ".agents/hooks.json" in (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    call = lambda name, **args: {"toolCall": {"name": name, "args": args}, "cwd": str(repo)}  # noqa: E731
    decide = lambda payload: agy_hook.decide(payload, state_dir=tmp_path / "estado", agent_id="maestro",  # noqa: E731
                                             model="gemini-4-neon")
    assert decide(call("read_file", Path="a.txt")) == {"decision": "allow"}
    assert decide(call("run_command", CommandLine="orq status")) == {"decision": "allow"}
    # a rule granted "always" earlier answers without asking; a chain never rides on it
    P.Permissions(tmp_path / "estado", DecisionStore(tmp_path / "estado" / "decisions")).grant("PowerShell(npm view*)")
    P.Permissions(tmp_path / "estado", DecisionStore(tmp_path / "estado" / "decisions")).grant("Bash(npm view*)")
    assert decide(call("run_command", CommandLine="npm view left-pad version")) == {"decision": "allow"}
    # the Maestro's agy keeps only the hard limits; the hook asks the rest
    argv = AgyAdapter().build_argv(RunSpec(agent_id="m", engine="agy", model="gemini-4-neon", cwd=repo,
                                           mode=MODE_MAESTRO, ask_host=True))
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings["permissions"]["deny"] == ["command(regex:^git push.*)", "command(regex:^git reset --hard.*)"]
    agy_hook.uninstall(target)
    assert not target.exists()
    # a project's own hooks stay as they are: orq's goes next to them and leaves with the Maestro
    (repo / ".agents").mkdir(exist_ok=True)
    (repo / ".agents" / "hooks.json").write_text('{"suyo": {"PreToolUse": []}}', encoding="utf-8")
    target = agy_hook.install(repo, tmp_path / "estado", agent_id="maestro", model="x")
    assert set(json.loads(target.read_text(encoding="utf-8"))) == {"suyo", "orq-permisos"}
    agy_hook.uninstall(target)
    assert json.loads(target.read_text(encoding="utf-8")) == {"suyo": {"PreToolUse": []}}


def test_autopilot_runs_an_author_in_auto_mode_with_its_writes_kept_in(tmp_path):
    import json as _json
    from pathlib import Path as _Path

    adapter = get_adapter("claude")
    base = dict(agent_id="a", engine="claude", model="opus", cwd=tmp_path, mode=MODE_AUTHOR, ask_host=True)
    plain = adapter.build_argv(RunSpec(**base))
    assert plain[plain.index("--permission-mode") + 1] == "acceptEdits" and "--settings" in plain   # guarded too
    pilot = adapter.build_argv(RunSpec(**base, autopilot=True))
    assert pilot[pilot.index("--permission-mode") + 1] == "auto"
    assert any("orq decision answer" in rule for rule in pilot[pilot.index("--disallowedTools") + 1:])
    hook = _json.loads(_Path(pilot[pilot.index("--settings") + 1]).read_text(encoding="utf-8"))
    command = hook["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "orq.core.write_guard" in command and "\\" not in command   # bash runs it: no backslashes


def test_the_write_guard_refuses_a_write_outside_the_worktree(tmp_path):
    from orq.core import write_guard

    inside = {"tool_name": "Write", "tool_input": {"file_path": "a/b.txt"}, "cwd": str(tmp_path)}
    outside = {"tool_name": "Edit", "tool_input": {"file_path": str(tmp_path.parent / "x.txt")}, "cwd": str(tmp_path)}
    assert write_guard.verdict(inside, []) is None
    assert "fuera" in write_guard.verdict(outside, [])
    assert write_guard.verdict(outside, [str(tmp_path.parent)]) is None
    assert write_guard.verdict({"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": str(tmp_path)}, []) is None


def test_with_autopilot_the_agy_hook_says_nothing(tmp_path):
    from orq.core import agy_hook

    (tmp_path / "session.json").write_text('{"autopilot": true}', encoding="utf-8")
    call = {"toolCall": {"name": "run_command", "args": {"CommandLine": "npm test"}}, "cwd": str(tmp_path)}
    assert agy_hook.decide(call, state_dir=tmp_path, agent_id="m", model="neon") is None


def test_only_the_person_switches_the_autopilot():
    from orq.core import caller

    assert "piloto" in caller.PERSON_ONLY
    assert caller.refusal("piloto", "agente:carpeta de un ticket")
    assert caller.refusal("piloto", caller.MAESTRO)


def test_slash_commands_are_read_from_the_start_of_a_message():
    from orq.core import slash

    assert slash.parse("/plan añadir el HUD") == ("plan", "añadir el HUD")
    assert slash.parse("/objetivo los tests pasan") == ("goal", "los tests pasan")
    assert slash.parse("/goal") == ("goal", "")
    assert slash.parse("/compactar") == (None, "/compactar")
    assert slash.parse("haz el /plan") == (None, "haz el /plan")


def test_leaving_plan_mode_is_the_persons_approval(tmp_path):
    from orq.core import slash
    from orq.core.mailbox import DecisionStore

    store = DecisionStore(tmp_path / "decisions")
    perms = P.Permissions(tmp_path, store)
    perms.wait_s = 5
    spec = RunSpec(agent_id="m", engine="claude", model="opus", cwd=tmp_path, role="maestro", mode=MODE_MAESTRO)

    async def run(answer):
        task = asyncio.create_task(perms.ask(spec, {"tool_name": "ExitPlanMode", "input": {"plan": "1. Hacer X"}}))
        for _ in range(100):
            await asyncio.sleep(0.02)
            asked = [d for d in store.pending() if d.kind == "plan"]
            if asked:
                break
        decision = asked[0]
        assert "1. Hacer X" in decision.question and decision.options == [slash.APPROVE, slash.KEEP_PLANNING]
        decision.answer, decision.state = answer, "answered"
        store.save(decision)
        return await task

    assert asyncio.run(run(slash.APPROVE))["behavior"] == "allow"
    refused = asyncio.run(run("quita el paso 2"))
    assert refused["behavior"] == "deny" and "quita el paso 2" in refused["message"]
    assert P.Permissions(tmp_path, store).rules() == []        # a plan never leaves a rule


def test_the_claude_adapter_can_switch_to_plan_mode():
    import json as _json

    line = _json.loads(get_adapter("claude").mode_request("r1", "plan"))
    assert line == {"type": "control_request", "request_id": "r1",
                    "request": {"subtype": "set_permission_mode", "mode": "plan"}}


def test_an_agy_author_cannot_write_outside_its_worktree(tmp_path):
    import json as _json
    import subprocess as _sp

    from orq.core import write_guard

    work = tmp_path / "wt"
    work.mkdir()
    _sp.run(["git", "init", "-q", str(work)], check=True)
    call = lambda name, path: {"toolCall": {"name": name, "args": {"Path": path}}, "cwd": str(work)}  # noqa: E731
    assert write_guard.agy_verdict(call("write_file", str(tmp_path / "fuera.txt")), [])
    assert write_guard.agy_verdict(call("edit_file", str(work / "a.txt")), []) is None
    assert write_guard.agy_verdict(call("read_file", str(tmp_path / "fuera.txt")), []) is None
    hook = write_guard.install_agy(work)
    assert "orq.core.write_guard" in _json.loads(hook.read_text(encoding="utf-8"))["orq-escritura"]["PreToolUse"][0]["hooks"][0]["command"]
    assert ".agents/hooks.json" in (work / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    # with a hook file of the project's own, orq's guard goes next to its hooks
    hook.write_text('{"suyo": {}}', encoding="utf-8")
    assert set(_json.loads(write_guard.install_agy(work).read_text(encoding="utf-8"))) == {"suyo", "orq-escritura"}


def test_switching_the_autopilot_reaches_the_claude_authors_already_working(tmp_path):
    from orq.core import autopilot

    class Run:
        def __init__(self, engine, mode):
            self.spec = RunSpec(agent_id="x", engine=engine, model="m", cwd=tmp_path, mode=mode)
            self.running, self.modes = True, []

        async def set_mode(self, mode):
            self.modes.append(mode)
            return True

    author, maestro, agy = Run("claude", MODE_AUTHOR), Run("claude", MODE_MAESTRO), Run("agy", MODE_AUTHOR)

    class Hub:
        runs = {"a": author, "m": maestro, "g": agy}

    assert asyncio.run(autopilot.apply_to_running(Hub, True)) == 1
    assert author.modes == ["auto"] and author.spec.autopilot and not maestro.modes and not agy.modes
    assert asyncio.run(autopilot.apply_to_running(Hub, True)) == 0
    assert asyncio.run(autopilot.apply_to_running(Hub, False)) == 1 and author.modes[-1] == "acceptEdits"


def test_a_ticket_waiting_to_be_integrated_cannot_be_approved_unmerged(tmp_path):
    import pytest

    from orq.core import models as M
    from orq.core.mailbox import Mailbox, MailboxError
    from orq.rc.bridge import ticket_actions, ticket_summary

    box = Mailbox(tmp_path / "mailbox")
    ticket = box.save(M.Ticket(id="T-001", title="x", kind="implement"))
    ticket.state, ticket.merge_requested = M.AWAITING_HUMAN, True
    box.save(ticket)
    assert "approve" not in ticket_actions(ticket) and "integrate" not in ticket_actions(ticket)
    assert ticket.state_label() == "POR INTEGRAR"
    assert ticket_summary(ticket, tmp_path)["needs_human"] is False
    with pytest.raises(MailboxError):
        box.transition("T-001", M.DONE, "aprobado")
    assert box.transition("T-001", M.CANCELLED, "cancelado").state == M.CANCELLED


def test_the_maestro_may_allow_the_routine_but_never_what_the_list_refuses(tmp_path):
    from orq.core import maestro_permits as MP

    work = tmp_path / "wt"
    work.mkdir()
    ask = lambda command, tool="PowerShell": {"tool": tool, "input": {"command": command}, "cwd": str(work),  # noqa: E731
                                              "ticket": "T-101"}
    assert MP.refusal(ask(f'cd "{work}" ; grep -o "x" tests.xml')) is None
    assert MP.refusal(ask(r"& .\tools\unity\unity-cli.ps1 -Command test")) is None
    for bad in ("git push origin main", "git -C x fetch", "curl https://x", "Invoke-WebRequest https://x",
                "npm install left-pad", "pip install x", "winget install x", "notepad .claude/settings.json",
                "Get-Content ProjectSettings/ProjectSettings.asset", "type orq.toml", "cat .env",
                "copy a C:/Windows/x", "adb devices"):
        assert MP.refusal(ask(bad)), bad
    assert MP.refusal(ask("adb devices"), phone_holder="orq mi-juego T-101") is None
    assert MP.refusal({"tool": "WebFetch", "input": {"url": "x"}, "cwd": str(work)})
    assert MP.refusal({"tool": "Write", "input": {"file_path": str(tmp_path / "fuera.txt")}, "cwd": str(work)})
    assert MP.refusal({"tool": "Write", "input": {"file_path": "Assets/a.cs"}, "cwd": str(work)}) is None


def test_the_maestros_answer_is_on_record_and_only_for_permissions(tmp_path):
    import pytest

    from orq.core import maestro_permits as MP
    from orq.core.mailbox import DecisionStore
    from orq.core.models import Decision

    store = DecisionStore(tmp_path / "decisions")
    work = str(tmp_path)
    store.save(Decision(id="D-001", question="q", kind="permiso", options=[P.ALLOW, P.DENY],
                        request={"tool": "PowerShell", "input": {"command": "git status"}, "cwd": work, "ticket": "T-1"}))
    store.save(Decision(id="D-002", question="¿producto?", options=["a", "b"]))
    store.save(Decision(id="D-003", question="q", kind="permiso",
                        request={"tool": "PowerShell", "input": {"command": "git push"}, "cwd": work, "ticket": "T-1"}))
    MP.answer(store, "D-001", "permitir", by="maestro")
    done = store.get("D-001")
    assert (done.answer, done.answered_by, done.state) == (P.ALLOW, "maestro", "answered")
    with pytest.raises(ValueError):
        MP.answer(store, "D-002", "permitir", by="maestro")          # the person's question
    with pytest.raises(ValueError):
        MP.answer(store, "D-003", "permitir", by="maestro")          # on the refusal list
    MP.answer(store, "D-003", "rechazar", "no se publica", by="maestro")   # refusing is always possible
    assert store.get("D-003").answer_note == "no se publica"


def test_the_maestro_hears_of_a_request_only_when_the_project_lets_it_answer(tmp_path):
    from orq.core import maestro_permits as MP
    from orq.core.models import Decision

    told = []

    class Notices:
        def add(self, text, urgent=True, **how):
            told.append((text, urgent, how))

    class Profile:
        maestro_answers_permissions = False

    class Perms:
        tell = None

    class Hub:
        profile, permissions, avisos = Profile(), Perms(), Notices()

    MP.attach(Hub, lambda: object())
    decision = Decision(id="D-009", question="backend-engineer de T-1 pide usar PowerShell: x", kind="permiso",
                        asked_by="backend-engineer-T-1")

    Hub.permissions.tell(decision)
    Profile.maestro_answers_permissions = True
    Hub.permissions.tell(decision)
    Hub.permissions.tell(decision.model_copy(update={"asked_by": "maestro"}))
    assert len(told) == 1 and "orq permiso answer D-009" in told[0][0] and told[0][1] is True
    assert told[0][2] == {"at_once": True, "decision": "D-009"}      # an agent waits: not after the turn


# -- a command that only says where it runs (a large share of an author's requests look like this) ------

def _spec(tmp_path, role="autor", allowed=("Bash(grep*)", "Bash(git status*)", "Bash(git log*)", "Bash(git add*)"),
          denied=("Bash(git push*)",)):
    wt = tmp_path / "state" / "worktrees" / "T-098"
    (wt / "src" / "app").mkdir(parents=True)
    return RunSpec(agent_id="a", engine="claude", model="opus", cwd=wt, role=role,
                   allowed_tools=list(allowed), denied_tools=list(denied))


def test_cd_into_its_own_folder_and_git_dash_c_on_it_are_read_as_the_plain_command(tmp_path):
    spec = _spec(tmp_path)
    store = P.Permissions(tmp_path / "state", decisions=None)
    wt = str(spec.cwd).replace("\\", "/")
    ok = lambda command: store.allowed("Bash", {"command": command}, spec)  # noqa: E731
    # as an author writes them
    assert ok(f'cd "{wt}/src/app" && grep -n -i "cancelar" modules/pagos/domain/') == "Bash(grep*)"
    assert ok(f'cd "{wt}" && grep -rn "x" . ; grep -n "y" a.cs') == "Bash(grep*)"
    assert ok('git -C "T-098" status --short | head') == "Bash(git status*)"
    assert ok(f"git -C {wt} log --oneline -5 && git -C {wt} status") == "Bash(git log*) + Bash(git status*)"
    assert ok('cd "src"; grep -n x y.cs') == "Bash(grep*)"                       # relative, still inside
    assert ok(f'cd "{wt}" && git status | Select-String -NotMatch ".cs$"') == "Bash(git status*)"
    # Git Bash spelling of the same folder
    drive, rest = wt.split(":", 1)
    assert ok(f"cd /{drive.lower()}{rest} && grep -n x a.cs") == "Bash(grep*)"


def test_what_a_rule_would_not_cover_is_still_asked(tmp_path):
    spec = _spec(tmp_path)
    store = P.Permissions(tmp_path / "state", decisions=None)
    wt = str(spec.cwd).replace("\\", "/")
    no = lambda command: store.allowed("Bash", {"command": command}, spec) is None  # noqa: E731
    assert no(f'cd "{tmp_path}/otro" && grep x y')                    # somewhere else
    assert no('cd .. && grep x y')                                     # up and out
    assert no('cd ../T-099 && git status')                             # another ticket's folder
    assert no('git -C ../T-099 status')
    assert no(f'cd "{wt}" && grep x y && rm -rf build')               # one command without a rule
    assert no(f'cd "{wt}" && git push origin main')                   # denied, whatever the rules say
    assert no(f'cd "{wt}" && grep x y > salida.txt')                  # writes a file
    assert no(f'cd "{wt}" && grep "$(cat secreto)" y')                # cannot be read
    assert no(f"cd \"{wt}\" && uv run --no-project python - <<'PY'\nprint(1)\nPY")
    assert no('cd $HOME && grep x y')
    assert no(f'cd "{wt}" && grep x y | head /etc/passwd')            # a filter that names a file
    assert not no(f'cd "{wt}" && grep x y 2>/dev/null | head -20')


def test_the_maestro_may_name_the_tickets_folders_as_its_own(tmp_path):
    root = tmp_path / "reservas"
    root.mkdir()
    store = P.Permissions(tmp_path / "state", decisions=None)
    wt = tmp_path / "state" / "worktrees" / "T-097"
    wt.mkdir(parents=True)
    maestro = RunSpec(agent_id="M", engine="claude", model="opus", cwd=root, role="maestro",
                      allowed_tools=["PowerShell(git log*)"])
    assert store.allowed("PowerShell", {"command": f"git -C {wt} log --oneline fb95cfe..HEAD"}, maestro)
    author = RunSpec(agent_id="a", engine="claude", model="opus", cwd=tmp_path / "state" / "worktrees" / "T-098",
                     role="autor", allowed_tools=["PowerShell(git log*)"])
    assert store.allowed("PowerShell", {"command": f"git -C {wt} log --oneline"}, author) is None


def test_allow_always_on_a_cd_chain_remembers_the_command_not_the_folder(tmp_path):
    spec = _spec(tmp_path)
    wt = str(spec.cwd)
    assert P.rule_for("Bash", {"command": f'cd "{wt}" && npm test'}, spec.cwd, [spec.cwd]) == "Bash(npm test*)"
    assert P.rule_for("Bash", {"command": f'cd "{wt}" && npm test && npm pack'}, spec.cwd, [spec.cwd]) is None
    assert P.rule_for("Bash", {"command": 'cd /tmp && npm test'}, spec.cwd, [spec.cwd]) is None


def test_a_profile_rule_with_a_star_inside_covers_the_unity_command_and_an_assignment_runs_nothing(tmp_path):
    spec = _spec(tmp_path, allowed=("PowerShell(powershell*tools/unity/unity-cli.ps1*)", "Bash(grep*)"))
    store = P.Permissions(tmp_path / "state", decisions=None)
    ok = lambda tool, command: store.allowed(tool, {"command": command}, spec)  # noqa: E731
    unity = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File tools/unity/unity-cli.ps1 -Command compile -Json"
    assert ok("PowerShell", unity)
    assert ok("PowerShell", unity.replace("tools/unity/", r"tools\unity" + "\\"))
    assert ok("PowerShell", f"$r = {unity}; $r | Select-String error")
    assert not ok("PowerShell", "powershell.exe -Command Remove-Item tools/unity/unity-cli.ps1")
    assert not ok("PowerShell", "powershell.exe -File otro.ps1 tools/unity/unity-cli.ps1x")
    assert ok("Bash", 'f="medida.md"; grep -E "^x" "$f"')
    assert not ok("Bash", 'f="medida.md"; rm "$f"')


# -- where one command ends (T-088) ---------------------------------------------------------------------------------

HERE = "git commit -F - <<'EOF'\ntítulo & más\n\nrm x; \"y\nEOF"
PS_HERE = "git commit -m @'\nit's \"x\nrm y & z\n'@"


@pytest.mark.parametrize("shell, command, parts", [
    ("", "npm test 2>&1", ["npm test 2>&1"]), ("", "npm test >&2 && ls", ["npm test >&2", "ls"]),
    ("Bash", "npm test &> x.txt", ["npm test &> x.txt"]), ("", "npm test |& tail -3", ["npm test", "tail -3"]),
    ("", "npm test & rm x", ["npm test", "rm x"]), ("", "npm test&rm x", ["npm test", "rm x"]),
    ("", "npm test\nrm x\r\nls", ["npm test", "rm x", "ls"]), ("", "npm test |\n  tail -3", ["npm test", "tail -3"]),
    ("Bash", "npm test \\\n  --watch", ["npm test   --watch"]), ("PowerShell", "npm test \\\nrm x", ["npm test \\", "rm x"]),
    ("", 'git commit -m "uno\n\ndos & tres"', ['git commit -m "uno\n\ndos & tres"']),
    ("Bash", 'git commit -m "usa \\"x; y\\" ya"', ['git commit -m "usa \\"x; y\\" ya"']),
    ("", '& "C:/a b/x.exe" 1; $r = & "x.exe" 2', ['& "C:/a b/x.exe" 1', '$r = & "x.exe" 2']),
    ("PowerShell", 'cd "C:\\a b\\"; ls', ['cd "C:\\a b\\"', "ls"]), ("PowerShell", PS_HERE + "; ls", [PS_HERE, "ls"]),
    ("", "# don't\nnpm test # it's\nrm x", ["npm test", "rm x"]), ("Bash", "find . -name x \\; ls", ["find . -name x \\; ls"]),
    # a quote that is a letter for one shell and opens a text for another
    ("", 'npm test \\" ; rm x ; \\"', None), ("", 'npm test ^" & rm x & ^"', None), ("", "npm test \\' ; rm x ; \\'", None),
    ("", 'npm test "a\\"" ; rm x ; echo "b\\""', None), ("", "npm test “\"” ” ; rm x ; “ \"", None),
    ("", "npm test <# ' #>\nrm x\n# '", None), ("Bash", "npm test \\>& rm x", ["npm test \\>", "rm x"]),
    # what ends or opens somewhere else than it seems (T-091; each one ran `rm x` in a real shell, or would in one that
    # keeps the CR)
    ("Bash", "npm test \\\r\nrm x", None), ("Bash", "npm test \r# ; rm x", None), ("Bash", "npm test $'\\'' ; rm x #'", None),
    ("Bash", 'npm test $"a"', None), ("Bash", "npm test $\\\n'\\'' ; rm x #'", None), ("", "npm test <(rm x)", None),
    ("", "npm test >(rm x)", None), ("Bash", """npm test "${x#'"'}" ; rm x #'""", None), ("", "npm test ${x:- # } ; rm x", None),
    ("PowerShell", "npm test --% '\nrm x #'", None), ("PowerShell", "git log --% --format=%H; ls", ["git log --% --format=%H", "ls"]),
    ("", 'npm test "${x}" ${x#*/} "a$" \'$"<(\' ; ls', ['npm test "${x}" ${x#*/} "a$" \'$"<(\'', "ls"]),
    ("Bash", "npm test \\\n# ' ; rm x", ["npm test"]), ("Bash", "npm test\\\n# ; rm x", ["npm test#", "rm x"]),
])
def test_a_command_ends_where_its_shell_ends_it(shell, command, parts):
    assert P.split_chain(command, shell) == parts


@pytest.mark.parametrize("word, end, ok", [
    ("E", "E", True), ("'E'", "E", True), ('"E" 2>&1', "E", True), ("E>x.txt", "E", True), ("E\r", "E\r", True), ('E"x"', "Ex", False),
    ("'E'x", "Ex", False), ("E\\x", "Ex", False), ("E$x", "E$x", False), ("E'x'", "Ex", False), ("E\r#", "E\r#", False),
    ("E\\\nx", "Ex", False), ("E\x0bx", "E\x0bx", False),
])
def test_a_here_document_ends_at_its_whole_word(word, end, ok):
    """T-091: bash runs what comes after ``end``; for the reader it was still the text, up to the `E`."""
    command = f"git status <<{word}\n{end}\ncalc\nE" if not ok else f"git status <<{word}\ncalc\n{end}"
    assert P.one_command(command, "Bash") == ok
    assert P.matches("Bash(git status*)", "Bash", {"command": command}) == ok


def test_the_usual_commands_of_an_author_are_still_allowed(tmp_path):
    spec = RunSpec(agent_id="a", engine="claude", model="m", cwd=tmp_path, allowed_tools=[
        f"{tool}({text}*)" for tool in ("Bash", "PowerShell") for text in ("git ", "uv run ", "npm ", "grep")])
    allowed = P.Permissions(tmp_path, DecisionStore(tmp_path / "decisions")).allowed
    for tool, command in [
        *((t, c) for t in ("Bash", "PowerShell") for c in (
            "git status --short", "git diff HEAD~1 -- src/x.py | head -40", 'git commit -m "fix(x): it\'s ${ya} $5 (T-001)"',
            "uv run python -m pytest -q -n 8 tests/test_x.py 2>&1 | tail -5", "npm test && npm run build", "git add a.py\ngit status",
            f'cd "{tmp_path.as_posix()}" && git log --oneline -3', "grep -nE 'a$|<(b)|\\d+' src/x.py", "uv run pytest -k 'a and not b'",
            "git show HEAD:src/x.py", f"git diff > {'/dev/null' if t == 'Bash' else '$null'}", "npm test\r\nnpm run build")),
        ("Bash", "git commit -F - <<'EOF'\nfeat: it's $x\n\n<(a) & más\nEOF"), ("Bash", "git commit -F - <<EOF\nuno\nEOF\n"),
        ("Bash", "uv run pytest \\\n  -q \\\n  tests"), ("Bash", 'grep "${PATRON}" ${x%.*}.py'),
        ("PowerShell", "git commit -m @'\nit's $x\n'@"), ("PowerShell", "git commit -m @'\nfeat(x): uno {y} (T-001)\n'@"),
        *((t, c) for t in ("Bash", "PowerShell") for c in (
            'git commit -m "fix (x)"', "git commit -m 'fix (x): {a} y @(b)'", 'git add "C:/Program Files (x86)/a b/x.py"',
            "git show 'stash@{0}'", "uv run pytest -k 'a and (b or c)'", 'grep -n "def (a|b)" src/x.py')),
        ("PowerShell", '$m = "fix (x)"; git commit -m $m'), ("PowerShell", "$r = git status --short; $r"),
        ("Bash", 'm="fix (x)"; git commit -m "$m"'), ("Bash", "git show stash@{0}"), ("Bash", "grep -n x src/{a,b}.py"),
    ]:
        assert allowed(tool, {"command": command}, spec), (tool, command)


@pytest.mark.parametrize("tool, command, ok", [
    ("Bash", HERE.replace(";", ","), True), ("Bash", HERE.replace(";", ",") + "\nrm x", False), ("PowerShell", PS_HERE, True),
    ("PowerShell", PS_HERE + "\nrm x", False), ("Bash", 'git commit -m "a\nb"', True), ("Bash", "git commit -m a\nrm x", False),
    ("Bash", "git commit -m a & rm x", False), ("Bash", "git commit -m a 2>&1", True), ("Bash", "git commit \\\n -m a", True),
    ("Bash", 'git commit -m "usa \\"x\\""', True), ("Bash", 'git commit -m \\" & rm x \\"', False),
    ("Bash", "cd .\ngit commit -m a\ngit commit -m b", True), ("Bash", "PATH=/x; git commit -m a", False),
])
def test_a_rule_covers_one_command_of_several_lines_and_nothing_after_it(tmp_path, tool, command, ok):
    spec = RunSpec(agent_id="a", engine="claude", model="m", cwd=tmp_path, allowed_tools=[f"{tool}(git commit*)"])
    found = P.Permissions(tmp_path, DecisionStore(tmp_path / "decisions")).allowed(tool, {"command": command}, spec)
    assert bool(found) == ok
    if not ok:
        assert P.rule_for(tool, {"command": command}, tmp_path) is None or command.startswith("PATH")
