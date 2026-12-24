"""The message box of the interface (tui/prompt.py): lines, history, draft and suggestions."""

from __future__ import annotations

import json

import pytest
from textual import events
from textual.widgets import RichLog

from orq.core import models as M
from orq.core.models import AgentReq, Ticket
from orq.tui.prompt import ORDERS, HISTORY, PromptBox, Suggestions, suggestions
from orq.tui.screens import HELP, HelpScreen, InboxScreen
from test_tui import SIZE, make_app, until


@pytest.fixture(autouse=True)
def no_real_quota_calls(monkeypatch):
    async def nothing():
        return None
    monkeypatch.setattr("orq.core.hub.fetch_agy_quota", nothing)
    monkeypatch.setattr("orq.tui.app.local_server_up", lambda: False)


def boxed(app) -> tuple[PromptBox, list[str]]:
    """The box, and what the interface gets to send, instead of asking who the Maestro is."""
    sent: list[str] = []

    class Session:
        busy = False

        async def send(self, text: str) -> None:
            sent.append(text)

        def context_notice(self) -> str:
            return ""

        def context(self) -> tuple[int, int]:
            return (0, 0)

        async def close(self) -> None:
            pass

        class conversation:
            id, title = "C-001", ""

    app.maestro = Session()
    return app.query_one("#prompt", PromptBox), sent


async def test_enter_sends_and_another_key_breaks_the_line(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        box, sent = boxed(app)
        height = box.size.height
        await pilot.press("a", "ctrl+j", "b", "shift+enter", "c")
        assert box.text == "a\nb\nc" and not sent
        await pilot.pause()
        assert box.size.height == height + 2                    # it grows with what is written
        await pilot.press("enter")
        await until(pilot, lambda: sent == ["a\nb\nc"])
        assert box.text == ""
        await pilot.press("space", "enter")                     # nothing to say, nothing sent
        await pilot.pause()
        assert box.text == "" and sent == ["a\nb\nc"]
    assert "Ctrl+J" in HELP


async def test_pasted_line_breaks_do_not_send(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        box, sent = boxed(app)
        await pilot.press("x")
        app.post_message(events.Paste("uno\r\ndos\rtres\n"))
        await until(pilot, lambda: box.text == "xuno\ndos\ntres\n")
        assert not sent
        await pilot.press("enter")
        await until(pilot, lambda: sent == ["xuno\ndos\ntres"])


async def test_the_arrows_bring_back_what_was_sent_and_then_what_was_being_written(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        box, sent = boxed(app)
        for keys in (("a",), ("b", "ctrl+j", "c"), ("b", "ctrl+j", "c")):
            await pilot.press(*keys, "enter")
        assert box.sent == ["a", "b\nc"]                        # the same one twice in a row is kept once
        await pilot.press("z", "up")
        assert box.text == "b\nc" and box.draft == "z"
        await pilot.press("up")                                 # inside its lines first
        assert box.text == "b\nc"
        await pilot.press("up")
        assert box.text == "a"
        await pilot.press("up")                                 # there is nothing older
        assert box.text == "a"
        await pilot.press("down", "down")
        assert box.text == "z"
        await pilot.press("up", "x")                            # edited, it is one's own text
        assert box.text == "b\ncx" and box.draft == "b\ncx"
        await pilot.press("down")
        assert box.text == "b\ncx"


async def test_the_draft_and_the_history_survive_a_dialog_the_other_view_and_closing(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        box, _ = boxed(app)
        store = app.hub.state_dir / "mensaje.json"
        await pilot.press("a", "enter", "b", "ctrl+j", "T", "minus")
        await pilot.press("f3")
        await until(pilot, lambda: isinstance(app.screen, InboxScreen))
        await until(pilot, lambda: store.is_file() and json.loads(store.read_text(encoding="utf-8"))["draft"] == "b\nT-")
        await pilot.press("escape", "f6")
        await pilot.pause()
        assert box.text == "b\nT-" and box.has_focus
        await pilot.press("9")                                  # and closing at once keeps the last key too
    again = make_app(repo, no_maestro=True)
    async with again.run_test(size=SIZE) as pilot:
        box = again.query_one("#prompt", PromptBox)
        await pilot.pause()
        assert box.text == "b\nT-9" and box.sent == ["a"]
        assert not again.query_one(Suggestions).display         # nobody is writing it


@pytest.mark.parametrize("content", ["", "[1, 2]", '{"draft": 3, "sent": "x"}', '{"draft": "ok", "sent": [1, "a"]}'])
async def test_a_damaged_file_does_not_break_the_box(repo, content):
    app = make_app(repo, no_maestro=True)
    (app.hub.state_dir / "mensaje.json").write_text(content, encoding="utf-8")
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        box = app.query_one("#prompt", PromptBox)
        assert (box.text, box.sent) == (("ok", ["a"]) if "ok" in content else ("", []))


async def test_the_history_has_a_limit(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        box, _ = boxed(app)
        box.sent = [str(n) for n in range(HISTORY)]
        await pilot.press("a", "enter")
        assert len(box.sent) == HISTORY and box.sent[-1] == "a" and box.sent[0] == "1"


async def test_orders_are_suggested_and_enter_still_sends_what_is_written(repo, monkeypatch):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        box, _ = boxed(app)
        panel, ran = app.query_one(Suggestions), []
        monkeypatch.setattr(app, "_command", ran.append)
        await pilot.press("slash", "m")
        assert panel.display and [i[0] for i in box._items][:2] == ["/memoria", "/maestro"]
        await pilot.press("enter")                              # no arrow chose anything
        await until(pilot, lambda: ran == ["/m"])
        assert not panel.display
        await pilot.press("slash", "m", "down", "down", "enter")
        assert box.text == "/maestro " and ran == ["/m"]
        await pilot.press("enter")
        await until(pilot, lambda: ran == ["/m", "/maestro"])
        await pilot.press("slash", "c", "l", "e", "tab")        # by another of its names
        assert box.text == "/nuevo " and box.has_focus


async def test_tickets_are_suggested_in_the_middle_of_a_text(repo):
    app = make_app(repo, no_maestro=True)
    for n, state in ((1, M.DONE), (2, M.AWAITING_HUMAN), (13, M.DRAFT)):
        app.hub.mailbox.create(Ticket(id=f"T-{n:03}", kind="research", title=f"tarea {n}", state=state,
                                      created=1000 + n, author=AgentReq(model="opus")))
    async with app.run_test(size=SIZE) as pilot:
        box, _ = boxed(app)
        await until(pilot, lambda: len(app._tickets) == 3)
        await pilot.press("m", "i", "r", "a", "space", "t", "minus")
        assert [i[0] for i in box._items] == ["T-013", "T-002", "T-001"]
        await pilot.press("0", "0", "up", "tab")                # up, from none, is the last one
        assert box.text == "mira T-001 "
        await pilot.press("T", "minus", "escape")               # Esc closes them and leaves the text
        assert not app.query_one(Suggestions).display and box.text == "mira T-001 T-" and box.has_focus
        await pilot.press("tab")                                # with none in sight, Tab moves on as always
        assert not box.has_focus and box.text == "mira T-001 T-"
        await pilot.press("escape")
        assert box.has_focus


async def test_the_function_keys_work_from_the_box(repo):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE) as pilot:
        box, _ = boxed(app)
        await pilot.press("h", "o", "y")
        view = app.orq_view
        await pilot.press("f6")
        assert app.orq_view != view and box.selection.is_empty  # TextArea's own F6 and F7 select text
        told: list[str] = []
        app.notify = lambda text, **_: told.append(text)
        await pilot.press("f7", "ctrl+k")
        assert any("nada pendiente" in t for t in told) and any("no está en marcha" in t for t in told)
        assert box.text == "hoy"
        await pilot.press("f1")
        await until(pilot, lambda: isinstance(app.screen, HelpScreen) and bool(app.screen.query(RichLog)))
        await pilot.press("escape")
        await until(pilot, lambda: len(app.screen_stack) == 1)
        assert box.text == "hoy" and box.has_focus


async def test_every_suggested_order_exists(repo, monkeypatch):
    app = make_app(repo, no_maestro=True)
    async with app.run_test(size=SIZE):
        told: list[str] = []
        app.notify = lambda text, **_: told.append(text)
        for name in ("action_pick_maestro", "action_new_conversation", "action_sessions", "action_compact", "action_context",
                     "action_memory", "action_refresh_quota", "_start_remote", "action_help", "action_request_quit"):
            monkeypatch.setattr(app, name, lambda *_: None)
        for name, _, more in ORDERS:
            for word in (name, *more):
                app._command(f"/{word}")
        assert not [t for t in told if "No conozco" in t]


def test_what_is_suggested():
    tickets = [("T-112", "a"), ("T-011", "b")]
    assert suggestions("/", True, tickets)[1][0][0] == "/nuevo"
    assert suggestions("/", False, tickets) == ("", [])         # an order opens the message
    assert suggestions("mira /me", True, tickets) == ("", [])
    assert suggestions("/init", True, tickets) == ("/init", [])
    assert suggestions("ve T-1", False, tickets) == ("T-1", [("T-112", "a")])
    assert suggestions("ve T-112", False, tickets) == ("T-112", [])
    assert suggestions("PORT-1", True, tickets) == ("", [])
