"""Notices for a person away from the screen: only where the profile says, and only for the moments it names."""

from __future__ import annotations

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from conftest import fake_argv

from orq import cli
from orq.config import load_profile
from orq.core import models as M, notify
from orq.core.hub import Hub
from orq.core.models import AgentReq, Ticket
from orq.core.scheduler import Scheduler


@pytest.fixture
def inbox():
    """A local server that takes notices the way ntfy does."""
    got: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8")
            got.append({"title": self.headers.get("Title"), "tags": self.headers.get("Tags"),
                        "auth": self.headers.get("Authorization"), "body": body})
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/orq", got
    server.shutdown()


def _title(item: dict) -> str:
    """The title as the phone shows it: ntfy decodes RFC 2047 headers."""
    from email.header import decode_header, make_header

    return str(make_header(decode_header(item["title"])))


def _wait(got: list, count: int) -> None:
    end = time.time() + 10
    while len(got) < count and time.time() < end:
        time.sleep(0.05)
    assert len(got) >= count, got


async def test_a_ticket_that_waits_or_fails_tells_the_person(repo, inbox):
    url, got = inbox
    (repo / "orq.toml").write_text(f'[notify]\nurl = "{url}"\nheaders = {{ Authorization = "Bearer abc" }}\n', encoding="utf-8")
    hub = Hub(load_profile(repo))
    hub.argv_factory = fake_argv({"autor": "author"})
    scheduler = Scheduler(hub)
    hub.mailbox.create(Ticket(id="T-001", kind="implement", title="mirar el diseño", max_rounds=0,
                              author=AgentReq(model="opus", role="autor")))
    final = await scheduler.run_ticket("T-001")
    assert final.state == M.AWAITING_HUMAN
    _wait(got, 1)
    assert got[0]["auth"] == "Bearer abc" and got[0]["tags"] == "white_check_mark"
    # written for a person (core/notices.py): what and which, the code last, no path and no command
    assert _title(got[0]) == "orq · proyecto: Te espera: mirar el diseño" and got[0]["body"].endswith("T-001")
    assert "orq ticket integrate" not in got[0]["body"] and ":\\" not in got[0]["body"]
    hub.mailbox.create(Ticket(id="T-002", kind="research", title="otro", author=AgentReq(model="opus")))
    scheduler._fail("T-002", "no se pudo lanzar")
    _wait(got, 2)
    assert got[1]["tags"] == "x" and got[1]["body"] == "No se pudo lanzar. · T-002"


def test_a_question_for_the_person_is_told_and_accents_survive_the_header(repo, inbox, capsys):
    url, got = inbox
    (repo / "orq.toml").write_text(f'[project]\nname = "mi-juego"\n[notify]\nurl = "{url}"\nevents = ["decision"]\n', encoding="utf-8")
    assert cli.main(["decision", "ask", "--question", "¿Calima con refracción?", "--option", "sí", "--option", "no",
                     "--recommended", "no", "-C", str(repo)]) == 0
    assert len(got) == 1 and got[0]["title"].startswith("=?UTF-8?B?")           # RFC 2047: ntfy decodes it
    assert _title(got[0]) == "orq · mi-juego: El Maestro pregunta"
    assert got[0]["body"] == "¿Calima con refracción? Sigue con «no»."
    # only the moments the profile names
    notify.send(load_profile(repo), "awaiting", "T-1 te espera", "x", wait=True)
    assert len(got) == 1


def test_a_redirect_is_an_error_and_a_projects_own_address_does_not_get_the_persons_token(repo, tmp_path, monkeypatch):
    got: list[tuple] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            got.append(("POST", self.path, self.headers.get("Authorization")))
            # read what was sent, as a real server does: answering before it makes Windows abort the
            # connection under the client now and then (WinError 10053; the flaky test of 2026-12-01)
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/otro")
            self.end_headers()

        def do_GET(self):  # noqa: N802
            got.append(("GET", self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        from orq.config import NotifySpec

        spec = NotifySpec(url=f"http://127.0.0.1:{server.server_port}/redir", headers={"Authorization": "Bearer s3cr3t"})
        errors = notify.deliver(spec, "test", "t", "cuerpo")
        assert len(errors) == 1 and "redirige" in errors[0]
        assert got == [("POST", "/redir", "Bearer s3cr3t")]            # no silent GET carrying the token elsewhere
    finally:
        server.shutdown()
    # the person's headers for their own server stay with that server
    home = tmp_path / "orq-home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text('[notify]\nurl = "https://mi-servidor.example/orq"\nheaders = { Authorization = "Bearer mío" }\n',
                                      encoding="utf-8")
    assert load_profile(repo).notify.headers == {"Authorization": "Bearer mío"}
    (repo / "orq.toml").write_text('[notify]\nurl = "https://de-otro.example/x"\n', encoding="utf-8")
    profile = load_profile(repo)
    assert profile.notify.url == "https://de-otro.example/x" and profile.notify.headers == {}


def test_nothing_is_sent_unless_the_profile_says_where(repo, capsys, tmp_path):
    profile = load_profile(repo)
    assert not profile.notify.active
    notify.send(profile, "awaiting", "T-1 te espera", "x", wait=True)            # silent, no error
    assert cli.main(["notify", "-C", str(repo)]) == 1
    assert "no avisa a ningún sitio" in capsys.readouterr().out
    # a command of the person's own gets the notice in its environment
    seen = tmp_path / "aviso.txt"
    script = tmp_path / "avisa.py"
    script.write_text("import os, sys\nopen(sys.argv[1], 'w', encoding='utf-8').write(os.environ['ORQ_NOTIFY_TITLE'] + '|' "
                      "+ os.environ['ORQ_NOTIFY_BODY'])\n", encoding="utf-8")
    command = f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}" "{seen.as_posix()}"'
    (repo / "orq.toml").write_text(f"[notify]\ncmd = '{command}'\n", encoding="utf-8")
    assert cli.main(["notify", "hola", "-C", str(repo)]) == 0
    assert seen.read_text(encoding="utf-8").endswith("prueba|hola")
