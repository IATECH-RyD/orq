"""Putting a ticket's branch on top of the project's branch (``Scheduler._catch_up``) without losing a clash that was
already solved with a merge, and without losing without a word what a stacked branch undoes or taking as its own the
work of the ticket it was built on."""

from __future__ import annotations

from pathlib import Path

from conftest import git

from orq.config import load_profile
from orq.core import gitops
from orq.core.hub import Hub
from orq.core.integrate import request, squash_message
from orq.core.models import AgentReq, Ticket
from orq.core.reassign import branch_signed_labs
from orq.core.scheduler import Scheduler


def _commit(where: Path, name: str, text: str | None, message: str) -> str:
    if text is None:
        (where / name).unlink()
    else:
        (where / name).write_text(text, encoding="utf-8")
    git(where, "add", "-A")
    git(where, "commit", "-q", "-m", message)
    return git(where, "rev-parse", "HEAD")


def _ticket_branch(repo: Path, tmp_path: Path, ticket_id: str = "T-001", start: str = "main"
                   ) -> tuple[Hub, Scheduler, Ticket, Path, str]:
    """A ticket with its branch and work folder, started at ``start``; its base is that commit."""
    hub = Hub(load_profile(repo))
    folder = tmp_path / ticket_id
    branch = f"orq/{ticket_id.lower()}"
    git(repo, "worktree", "add", "-q", "-b", branch, str(folder), start)
    base = git(folder, "rev-parse", "HEAD")
    ticket = Ticket(id=ticket_id, kind="implement", title="cambio", base=base, worktree=str(folder),
                    author=AgentReq(model="opus", role="autor"))
    ticket.scope.branch = branch
    hub.mailbox.create(ticket)
    return hub, Scheduler(hub), ticket, folder, base


def _changed(where: Path, base: str) -> list[str]:
    return git(where, "diff", "--name-only", f"{base}..HEAD").split()


def _clean(where: Path) -> bool:
    merging = Path(git(where, "rev-parse", "--git-path", "MERGE_HEAD"))
    merging = merging if merging.is_absolute() else where / merging
    return git(where, "status", "--porcelain") == "" and not merging.exists()


def _solve_by_merging(folder: Path, tip: str, name: str, text: str) -> None:
    """What an author did to solve a clash: merge the project's branch and commit the resolution."""
    import subprocess

    done = subprocess.run(["git", "-C", str(folder), "merge", "--no-edit", tip], capture_output=True)
    assert done.returncode != 0, "tenía que chocar"
    _commit(folder, name, text, "resuelve el choque")


async def test_a_branch_with_a_clash_already_solved_by_a_merge_is_put_up_to_date_without_clashing(repo, tmp_path):
    _commit(repo, "tema.txt", "uno\n", "tema")
    hub, scheduler, ticket, folder, base = _ticket_branch(repo, tmp_path)
    _commit(folder, "tema.txt", "lo del ticket\n", "feat: cambia el tema")
    first = _commit(repo, "tema.txt", "lo de main\n", "main cambia el tema")
    _solve_by_merging(folder, first, "tema.txt", "lo de main y lo del ticket\n")
    tip = _commit(repo, "otro.txt", "de main\n", "main sigue")

    clash, moved = await scheduler._catch_up(ticket, folder, base)

    assert clash == "" and moved == tip and hub.mailbox.get("T-001").base == tip
    assert (folder / "tema.txt").read_text(encoding="utf-8") == "lo de main y lo del ticket\n"
    assert _changed(folder, tip) == ["tema.txt"] and _clean(folder)
    # the one commit it becomes when integrated tells what the ticket did, not the merges it took
    message = await squash_message(repo, "main", "orq/t-001")
    assert message.splitlines()[0] == "feat: cambia el tema" and "Merge" not in message and "al día" not in message


async def test_a_linear_branch_whose_rebase_clashes_but_whose_merge_does_not_is_merged(repo, tmp_path):
    _commit(repo, "tema.txt", "uno\n", "tema")
    hub, scheduler, ticket, folder, base = _ticket_branch(repo, tmp_path)
    _commit(folder, "tema.txt", "dos\n", "primer paso")
    _commit(folder, "tema.txt", "tres\n", "segundo paso")
    _commit(folder, "nuevo.txt", "del ticket\n", "archivo")
    tip = _commit(repo, "tema.txt", "tres\n", "main llega a lo mismo")

    clash, moved = await scheduler._catch_up(ticket, folder, base)

    assert clash == "" and moved == tip and hub.mailbox.get("T-001").base == tip
    assert git(folder, "merge-base", "--is-ancestor", tip, "HEAD") == ""
    assert _changed(folder, tip) == ["nuevo.txt"] and _clean(folder)


async def test_when_the_merge_clashes_too_the_files_are_named_and_the_folder_stays_clean(repo, tmp_path):
    _commit(repo, "tema.txt", "uno\n", "tema")
    hub, scheduler, ticket, folder, base = _ticket_branch(repo, tmp_path)
    _commit(folder, "tema.txt", "lo del ticket\n", "cambia el tema")
    first = _commit(repo, "tema.txt", "lo de main\n", "main cambia el tema")
    _solve_by_merging(folder, first, "tema.txt", "los dos\n")
    _commit(repo, "tema.txt", "otra vuelta de main\n", "main cambia otra vez lo mismo")
    head = git(folder, "rev-parse", "HEAD")

    clash, moved = await scheduler._catch_up(ticket, folder, base)

    assert moved is None and "tema.txt" in clash and "choca" in clash
    assert git(folder, "rev-parse", "HEAD") == head and _clean(folder) and hub.mailbox.get("T-001").base == base


def _stacked(repo: Path, tmp_path: Path) -> tuple[Hub, Scheduler, Ticket, Path, str]:
    """T-002 built on the work of T-001, which then went into main as one commit."""
    _commit(repo, "tema.txt", "uno\n", "tema")
    git(repo, "checkout", "-q", "-b", "orq/t-001")
    delivered = _commit(repo, "tema.txt", "lo de T-001\n", "T-001")
    git(repo, "checkout", "-q", "main")
    return (*_ticket_branch(repo, tmp_path, "T-002", delivered),)


def _squash_first(repo: Path, hub: Hub, delivered: str) -> None:
    git(repo, "merge", "-q", "--squash", delivered)
    git(repo, "commit", "-q", "-m", "T-001 integrado")
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="primero", state="DONE", delivered_commit=delivered,
                              merged_commit=git(repo, "rev-parse", "HEAD")))


def _merge_an_earlier_main(repo: Path, folder: Path) -> None:
    """A merge commit in the branch from before T-001 went in."""
    earlier = _commit(repo, "antes.txt", "de main\n", "main antes de T-001")
    git(folder, "merge", "-q", "--no-edit", earlier)


async def test_a_stacked_branch_with_a_merge_is_merged_when_nothing_is_lost(repo, tmp_path):
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    _commit(folder, "nuevo.txt", "de T-002\n", "T-002")
    _merge_an_earlier_main(repo, folder)
    _squash_first(repo, hub, delivered)
    tip = git(repo, "rev-parse", "HEAD")

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert clash == "" and moved == tip and _changed(folder, tip) == ["nuevo.txt"] and _clean(folder)


async def test_a_stacked_branch_whose_merge_would_lose_what_it_undoes_takes_its_own_commits(repo, tmp_path):
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    _commit(folder, "tema.txt", "uno\n", "T-002 deshace lo de T-001")
    _merge_an_earlier_main(repo, folder)
    _squash_first(repo, hub, delivered)
    tip = git(repo, "rev-parse", "HEAD")

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert clash == "" and moved == tip and (folder / "tema.txt").read_text(encoding="utf-8") == "uno\n"
    assert _clean(folder)


async def test_a_stacked_linear_branch_whose_rebase_clashes_is_merged_knowing_what_went_in(repo, tmp_path):
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    _commit(folder, "tema.txt", "uno\n", "T-002 deshace lo de T-001")
    _commit(folder, "otro.txt", "dos\n", "un paso")
    _commit(folder, "otro.txt", "tres\n", "otro paso")
    _squash_first(repo, hub, delivered)
    tip = _commit(repo, "otro.txt", "tres\n", "main llega a lo mismo")

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert clash == "" and moved == tip and _changed(folder, tip) == ["tema.txt"] and _clean(folder)
    assert (folder / "tema.txt").read_text(encoding="utf-8") == "uno\n"       # what it undoes stays undone


async def test_a_stacked_branch_that_really_clashes_is_said_and_nothing_is_lost(repo, tmp_path):
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    _commit(folder, "tema.txt", "lo de T-002\n", "T-002")
    _squash_first(repo, hub, delivered)
    _commit(repo, "tema.txt", "otra cosa de main\n", "main cambia lo mismo")
    head = git(folder, "rev-parse", "HEAD")

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert moved is None and "tema.txt" in clash and "choca" in clash
    assert git(folder, "rev-parse", "HEAD") == head and _clean(folder) and hub.mailbox.get("T-002").base == delivered


async def test_a_stacked_branch_with_a_merge_that_changes_the_same_as_the_first_does_not_clash(repo, tmp_path):
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    _commit(folder, "tema.txt", "lo de T-002\n", "T-002")
    _merge_an_earlier_main(repo, folder)
    _squash_first(repo, hub, delivered)
    tip = git(repo, "rev-parse", "HEAD")

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert clash == "" and moved == tip and _changed(folder, tip) == ["tema.txt"] and _clean(folder)
    assert (folder / "tema.txt").read_text(encoding="utf-8") == "lo de T-002\n"


async def test_what_main_undid_of_a_merged_commit_is_not_brought_back_as_the_tickets(repo, tmp_path):
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    _commit(folder, "tema.txt", "uno\n", "T-002 deshace lo de T-001")
    _merge_an_earlier_main(repo, folder)
    _commit(repo, "antes.txt", None, "main lo revierte")
    _squash_first(repo, hub, delivered)
    tip = git(repo, "rev-parse", "HEAD")

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert clash == "" and moved == tip and _changed(folder, tip) == ["tema.txt"] and _clean(folder)
    assert not (folder / "antes.txt").exists()


async def test_what_the_author_changed_inside_a_merge_commit_is_kept(repo, tmp_path):
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    _commit(folder, "tema.txt", "uno\n", "T-002 deshace lo de T-001")
    earlier = _commit(repo, "antes.txt", "de main\n", "main antes de T-001")
    git(folder, "merge", "-q", "--no-commit", "--no-ff", earlier)
    _commit(folder, "adaptado.txt", "adaptado a main\n", "fusiona main y se adapta")
    _squash_first(repo, hub, delivered)
    tip = git(repo, "rev-parse", "HEAD")

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert clash == "" and moved == tip and _clean(folder)
    assert sorted(_changed(folder, tip)) == ["adaptado.txt", "tema.txt"]


async def test_the_commits_of_the_ticket_it_was_built_on_do_not_count_as_its_own(repo, tmp_path):
    """Neither in the message of the commit it becomes nor in who signed the branch (the rule of laboratories)."""
    _commit(repo, "tema.txt", "uno\n", "tema")
    git(repo, "checkout", "-q", "-b", "orq/t-001")
    delivered = _commit(repo, "tema.txt", "lo de T-001\n", "T-001\n\nCo-Authored-By: Gemini <a@example.com>")
    git(repo, "checkout", "-q", "main")
    hub, scheduler, ticket, folder, _ = _ticket_branch(repo, tmp_path, "T-002", delivered)
    _commit(folder, "nuevo.txt", "de T-002\n", "T-002\n\nCo-Authored-By: Claude <b@example.com>")
    _commit(folder, "mas.txt", "de T-002\n", "T-002 sigue")
    _merge_an_earlier_main(repo, folder)
    _squash_first(repo, hub, delivered)

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert clash == "" and moved
    message = await squash_message(repo, "main", "orq/t-002")
    assert message.splitlines()[0] == "T-002" and "- T-002 sigue" in message and "Claude" in message
    assert "T-001" not in message and "Gemini" not in message
    assert list(branch_signed_labs(repo, hub.mailbox.get("T-002"), head="orq/t-002", base=moved)) == ["anthropic"]


async def test_a_stacked_branch_already_on_the_tip_gets_it_as_base_and_only_its_own_commits(repo, tmp_path):
    """Its author merged the project's branch to solve a clash after the first one went in, or orq was cut before
    keeping the base: what came from the project's branch is not the ticket's."""
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    _commit(folder, "nuevo.txt", "de T-002\n", "T-002")
    _commit(repo, "ajeno.txt", "de otro ticket\n", "otro ticket")
    _squash_first(repo, hub, delivered)
    tip = git(repo, "rev-parse", "HEAD")
    git(folder, "merge", "-q", "--no-edit", tip)

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert clash == "" and moved == tip and hub.mailbox.get("T-002").base == tip
    assert _changed(folder, tip) == ["nuevo.txt"] and _clean(folder)
    assert git(folder, "log", "--format=%s", f"{tip}..HEAD").splitlines() == ["T-002"]
    head = git(folder, "rev-parse", "HEAD")
    assert await scheduler._catch_up(ticket, folder, delivered) == ("", tip)     # again: nothing else to do
    assert git(folder, "rev-parse", "HEAD") == head


async def test_a_ticket_that_grew_after_going_in_and_undoes_part_of_it_keeps_what_it_undoes(repo, tmp_path):
    _commit(repo, "tema.txt", "uno\n", "tema")
    hub, scheduler, ticket, folder, base = _ticket_branch(repo, tmp_path)
    went_in = _commit(folder, "tema.txt", "dos\n", "lo que entró")
    earlier = _commit(repo, "antes.txt", "de main\n", "main")
    git(repo, "merge", "-q", "--squash", went_in)
    git(repo, "commit", "-q", "-m", "T-001 integrado")
    merged = git(repo, "rev-parse", "HEAD")
    _commit(folder, "tema.txt", "uno\n", "lo deshace")
    git(folder, "merge", "-q", "--no-edit", earlier)
    grown = _commit(folder, "nuevo.txt", "más\n", "y añade")
    tip = _commit(repo, "luego.txt", "de main\n", "main sigue")
    now = hub.mailbox.get("T-001")
    # delivered again since: the commit that went in is no longer the one the ticket names
    now.merged_commit, now.delivered_commit = merged, grown
    hub.mailbox.save(now)

    clash, moved = await scheduler._catch_up(now, folder, base)

    assert clash == "" and moved == tip and _clean(folder)
    assert sorted(_changed(folder, tip)) == ["nuevo.txt", "tema.txt"]
    assert (folder / "tema.txt").read_text(encoding="utf-8") == "uno\n"


async def test_a_rebase_that_cannot_be_undone_is_said_and_nothing_is_merged_on_top(repo, tmp_path, monkeypatch):
    _commit(repo, "tema.txt", "uno\n", "tema")
    hub, scheduler, ticket, folder, base = _ticket_branch(repo, tmp_path)
    _commit(folder, "tema.txt", "dos\n", "primer paso")
    _commit(folder, "tema.txt", "tres\n", "segundo paso")
    _commit(repo, "tema.txt", "tres\n", "main llega a lo mismo")
    real, asked = gitops.git, []

    async def git_without_abort(root, *args, **kw):
        asked.append(args[0])
        if "--abort" in args:
            return 128, "", "fatal: index.lock"
        return await real(root, *args, **kw)

    monkeypatch.setattr(gitops, "git", git_without_abort)
    clash, moved = await scheduler._catch_up(ticket, folder, base)

    assert moved is None and "a medias" in clash and "git rebase --abort" in clash
    assert "merge" not in asked and hub.mailbox.get("T-001").base == base


async def test_a_stacked_linear_branch_still_takes_only_its_own_commits(repo, tmp_path):
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    _commit(folder, "tema.txt", "uno\n", "T-002 deshace lo de T-001")
    _squash_first(repo, hub, delivered)
    tip = git(repo, "rev-parse", "HEAD")

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert clash == "" and moved == tip and (folder / "tema.txt").read_text(encoding="utf-8") == "uno\n"
    assert git(folder, "rev-parse", "HEAD~1") == tip


async def test_a_single_commit_a_hook_changed_is_still_the_work_it_was_built_on(repo, tmp_path):
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    _commit(folder, "tema.txt", "uno\n", "T-002 deshace lo de T-001")
    _merge_an_earlier_main(repo, folder)
    git(repo, "merge", "-q", "--squash", delivered)
    tip = _commit(repo, "generado.txt", "del hook\n", "T-001 integrado")
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="primero", state="DONE", delivered_commit=delivered,
                              merged_commit=tip))

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert clash == "" and moved == tip and _changed(folder, tip) == ["tema.txt"] and _clean(folder)
    assert (folder / "tema.txt").read_text(encoding="utf-8") == "uno\n"


async def test_when_git_cannot_tell_what_went_in_it_is_a_decision_and_not_a_failure(repo, tmp_path, monkeypatch):
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    _commit(folder, "nuevo.txt", "de T-002\n", "T-002")
    _merge_an_earlier_main(repo, folder)
    _squash_first(repo, hub, delivered)
    head, real = git(folder, "rev-parse", "HEAD"), gitops.git

    async def broken(root, *args, **kw):
        if "--ignore-missing" in args:
            return 128, "", "fatal: roto"
        return await real(root, *args, **kw)

    monkeypatch.setattr(gitops, "git", broken)
    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert moved is None and "fatal: roto" in clash
    assert git(folder, "rev-parse", "HEAD") == head and _clean(folder)


def _steps_that_only_fit_one_by_one(repo: Path, folder: Path) -> None:
    """Merged at once it clashes (main made the first of its two steps); step by step it does not."""
    _commit(folder, "pasos.txt", "dos\n", "primer paso")
    _commit(folder, "pasos.txt", "tres\n", "segundo paso")
    _commit(repo, "pasos.txt", "dos\n", "main da el primer paso")


async def test_a_stacked_branch_with_a_merge_that_clashes_takes_its_own_commits_one_by_one(repo, tmp_path):
    _commit(repo, "pasos.txt", "uno\n", "pasos")
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    _merge_an_earlier_main(repo, folder)
    _commit(repo, "antes.txt", None, "main lo revierte")
    _steps_that_only_fit_one_by_one(repo, folder)
    _squash_first(repo, hub, delivered)
    tip = git(repo, "rev-parse", "HEAD")

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert clash == "" and moved == tip and _clean(folder)
    assert _changed(folder, tip) == ["pasos.txt"]          # nothing of main came back as the ticket's
    assert (folder / "pasos.txt").read_text(encoding="utf-8") == "tres\n"
    assert git(folder, "log", "--format=%s", f"{tip}..HEAD").splitlines() == ["segundo paso"]


async def test_its_commits_are_not_taken_one_by_one_when_a_merge_holds_work_of_its_own(repo, tmp_path):
    _commit(repo, "pasos.txt", "uno\n", "pasos")
    hub, scheduler, ticket, folder, delivered = _stacked(repo, tmp_path)
    earlier = _commit(repo, "antes.txt", "de main\n", "main antes de T-001")
    git(folder, "merge", "-q", "--no-commit", "--no-ff", earlier)
    _commit(folder, "adaptado.txt", "adaptado a main\n", "fusiona main y se adapta")
    _steps_that_only_fit_one_by_one(repo, folder)
    _squash_first(repo, hub, delivered)
    head = git(folder, "rev-parse", "HEAD")

    clash, moved = await scheduler._catch_up(ticket, folder, delivered)

    assert moved is None and "pasos.txt" in clash and "fusión" in clash and "cambios propios" in clash
    assert git(folder, "rev-parse", "HEAD") == head and _clean(folder)


async def test_integrating_a_stacked_branch_never_put_up_to_date_does_not_name_the_first_ones_commits(repo, tmp_path,
                                                                                                       monkeypatch):
    seen: list[str] = []
    _commit(repo, "tema.txt", "uno\n", "tema")
    git(repo, "checkout", "-q", "-b", "orq/t-001")
    delivered = _commit(repo, "tema.txt", "lo de T-001\n", "T-001\n\nCo-Authored-By: Gemini <a@example.com>")
    git(repo, "checkout", "-q", "main")
    hub, scheduler, ticket, folder, _ = _ticket_branch(repo, tmp_path, "T-002", delivered)
    ticket.delivered_commit = _commit(folder, "nuevo.txt", "de T-002\n", "T-002")
    ticket.state = "AWAITING_HUMAN"
    hub.mailbox.save(ticket)
    _squash_first(repo, hub, delivered)
    # the early look when it is asked for judges that same message, not one led by the first one's subject
    monkeypatch.setattr("orq.core.integrate._commit_msg_hook", lambda root, message: seen.append(message) or "")
    request(hub.profile, hub.mailbox, "T-002")
    assert seen and seen[0].splitlines()[0] == "T-002" and "T-001" not in seen[0] and "Gemini" not in seen[0]

    await scheduler._guard("T-002")

    assert hub.mailbox.get("T-002").state == "DONE", hub.mailbox.get("T-002").history[-1].note
    message = git(repo, "log", "-1", "--format=%B")
    assert message.splitlines()[0] == "T-002" and "T-001" not in message and "Gemini" not in message
