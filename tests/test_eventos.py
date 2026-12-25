"""The Maestro hears without asking, and sessions write to each other (core/eventos.py)."""

from __future__ import annotations

import time

from conftest import deliver_notices

from orq.config import GateSpec, load_profile
from orq.core import avisos, eventos, locks, models as M
from orq.core.hub import Hub
from orq.core.mailbox import DecisionStore
from orq.core.models import Decision, Ticket
from orq.core.scheduler import Scheduler


def _heard(hub: Hub, *released: tuple[str, str]) -> list[str]:
    """What the Watcher tells after others take and give back those locks, with what the project cares about."""
    watcher = eventos.Watcher(hub.profile.name)
    for name, holder in released:
        locks.reserve(name, holder)
    wanted = eventos.relevant_locks(hub.profile, hub.mailbox.list(), Scheduler(hub).locks_needed)
    watcher.events(hub.state_dir, wanted=wanted)
    for name, holder in released:
        locks.release(name, holder)
    return watcher.events(hub.state_dir, wanted=wanted)


def test_an_inbox_hands_each_message_once(tmp_path):
    eventos.post(tmp_path, "¿terminó la CI?", "el Maestro de Inicio")
    eventos.post(tmp_path, "otra", "la persona")
    letters = eventos.take(tmp_path)
    assert [x["text"] for x in letters] == ["¿terminó la CI?", "otra"] and eventos.take(tmp_path) == []
    assert eventos.letter_text(letters[0]) == "[mensaje de el Maestro de Inicio] ¿terminó la CI?"


def test_the_maestro_hears_when_someone_elses_lock_is_free_and_a_permission_waits_too_long(repo):
    profile = load_profile(repo)
    watcher = eventos.Watcher(profile.name)
    wanted = {"unity", "main"}
    locks.reserve("unity", "ci", "gates de 300e91c")
    locks.reserve("main", f"orq {profile.name} T-001", "integrando")
    assert watcher.events(profile.state_dir, wanted=wanted) == []  # the first look only learns what is held
    locks.release("unity")
    locks.release("main")
    [event] = watcher.events(profile.state_dir, wanted=wanted)
    assert "«unity» quedó libre" in event and "ci" in event and "gates de 300e91c" in event   # not its own ticket's
    store = DecisionStore(profile.state_dir / "decisions")
    store.save(Decision(id="D-001", question="autor de T-001 pide usar Bash: npm test", options=["Permitir", "Rechazar"],
                        kind="permiso"))
    assert watcher.events(profile.state_dir, wanted=wanted) == []
    later = time.time() + eventos.PERMISSION_STALE_S + 5
    [event] = watcher.events(profile.state_dir, later, wanted=set())   # permissions do not depend on locks
    assert event.startswith("D-001 lleva") and watcher.events(profile.state_dir, later, wanted=set()) == []


def test_a_project_with_no_locks_and_no_open_tickets_hears_nothing_of_other_peoples_locks(repo):
    hub = Hub(load_profile(repo))
    assert _heard(hub, ("unity", "ci"), ("main", "orq otro-proyecto T-001")) == []


def test_a_lock_the_project_declares_is_told_with_the_same_text(repo):
    hub = Hub(load_profile(repo))
    hub.profile.locks = ["Unity"]
    [event] = _heard(hub, ("unity", "ci"), ("adb", "ci"))
    since = event.split("desde las ")[1].rstrip(").")
    assert event == f"el cerrojo «unity» quedó libre (lo tenía ci desde las {since})."


def test_a_lock_of_one_of_the_projects_gates_is_told(repo):
    hub = Hub(load_profile(repo))
    hub.profile.gates = {"pruebas": GateSpec(cmd="true", locks=["unity"])}
    [event] = _heard(hub, ("unity", "ci"))
    assert event.startswith("el cerrojo «unity» quedó libre (lo tenía ci desde las ")


def test_a_lock_an_open_ticket_names_is_told_until_the_ticket_closes(repo):
    hub = Hub(load_profile(repo))
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="probar en el aparato", locks=["adb"]))
    [event] = _heard(hub, ("adb", "ci"), ("unity", "ci"))
    assert "«adb» quedó libre" in event
    for closed in (M.DONE, M.CANCELLED):
        ticket = hub.mailbox.get("T-001")
        ticket.state = closed
        hub.mailbox.save(ticket)
        assert _heard(hub, ("adb", "ci")) == []


def test_main_is_told_only_to_a_project_with_a_ticket_waiting_to_be_integrated(repo):
    hub = Hub(load_profile(repo))
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="entregado"))
    ticket = hub.mailbox.get("T-001")
    ticket.state = M.AWAITING_HUMAN                 # delivered, but nobody asked to integrate it
    hub.mailbox.save(ticket)
    assert _heard(hub, ("main", "orq otro-proyecto T-001")) == []
    ticket = hub.mailbox.get("T-001")
    ticket.merge_requested = True
    hub.mailbox.save(ticket)
    [event] = _heard(hub, ("main", "orq otro-proyecto T-001"))
    assert "«main» quedó libre" in event and "orq otro-proyecto T-001" in event


async def test_the_scheduler_hands_the_maestro_only_the_releases_its_project_cares_about(repo):
    hub = Hub(load_profile(repo))
    hub.profile.locks = ["unity"]
    sent: list[str] = []

    class Maestro:
        run = object()

        async def send(self, text, internal=None):
            sent.append(text)

    hub.maestro_session = Maestro()
    scheduler = Scheduler(hub)
    locks.reserve("unity", "ci")
    locks.reserve("adb", "ci")
    scheduler._tell_maestro()
    locks.release("unity")
    locks.release("adb")
    scheduler._events_at = 0.0                      # the next look, without waiting its 10 s
    scheduler._tell_maestro()
    await deliver_notices(hub, after=avisos.MAX_WAIT_S + 60)     # a lock is not urgent
    [text] = sent
    assert "«unity» quedó libre" in text and "adb" not in text


def test_locks_that_cannot_be_read_are_not_locks_let_go(repo, monkeypatch):
    """On Windows the file cannot be read while another process replaces it: that is not an empty file."""
    watcher = eventos.Watcher("x")
    locks.reserve("unity", "ci")
    assert watcher.freed_locks({"unity"}) == []
    with monkeypatch.context() as broken:
        def unreadable():
            raise PermissionError("en uso")
        broken.setattr(locks, "_read", unreadable)
        assert watcher.freed_locks({"unity"}) == []
    assert watcher.freed_locks({"unity"}) == []             # still held
    locks.release("unity")
    [event] = watcher.freed_locks({"unity"})                # and what was known before the failure is not forgotten
    assert "«unity» quedó libre" in event


def test_say_reaches_an_open_session_through_its_inbox(repo, monkeypatch, capsys):
    from orq import cli
    from orq.ordenes import sesion

    monkeypatch.setattr(sesion, "_interface_open", lambda profile: True)
    monkeypatch.setattr(sesion, "_holder_kind", lambda profile: "rc")
    assert cli.main(["say", "mira", "T-003", "-C", str(repo)]) == 0
    assert "buzón" in capsys.readouterr().out
    [letter] = eventos.take(load_profile(repo).state_dir)
    assert letter["text"] == "mira T-003"
