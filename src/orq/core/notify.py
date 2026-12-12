"""Telling the person, wherever they are, that something waits for them.

Nothing leaves this computer unless the profile says where (``[notify]``): a URL that takes a POST the
way ntfy does (the person's own server, or any service they choose), a command of their own, or a
toast on this computer. A notice says which project and ticket and why; it never carries code.
"""

from __future__ import annotations

import base64
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request

from ..config import NotifySpec, Profile

#: moment -> the tag ntfy shows as an emoji
TAGS = {"awaiting": "white_check_mark", "escalated": "warning", "failed": "x", "decision": "question", "test": "bell",
        "quota": "hourglass_flowing_sand", "resumed": "arrow_forward", "done": "checkered_flag", "pleno": "zap"}
#: moments told whatever ``[notify] events`` lists: a test, and the end of full power (core/pleno.py), whose summary
#: is the only control the person keeps over what the Maestro did with it
ALWAYS_TOLD = ("test", "pleno")

_TOAST = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$texts = $xml.GetElementsByTagName('text')
$texts.Item(0).AppendChild($xml.CreateTextNode($env:ORQ_NOTIFY_TITLE)) > $null
$texts.Item(1).AppendChild($xml.CreateTextNode($env:ORQ_NOTIFY_BODY)) > $null
$id = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($id).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is refused. urllib would repeat the request as a GET without its body (the notice would
    never be published, and the test would look fine) and carry the Authorization header to wherever it
    was sent."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"la dirección redirige a {newurl}: pon en [notify] la final",
                                     headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)


def _header(text: str) -> str:
    """A header value: plain when it can be, RFC 2047 when it has accents (ntfy decodes it)."""
    try:
        text.encode("ascii")
        return text
    except UnicodeEncodeError:
        return "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def deliver(spec: NotifySpec, event: str, title: str, body: str, ticket: str = "") -> list[str]:
    """Send one notice by every way the profile names. Returns what went wrong, if anything."""
    errors: list[str] = []
    env = {**os.environ, "ORQ_NOTIFY_TITLE": title, "ORQ_NOTIFY_BODY": body, "ORQ_NOTIFY_EVENT": event,
           "ORQ_NOTIFY_TICKET": ticket}
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    if spec.url:
        try:
            headers = {"Title": _header(title), "Tags": TAGS.get(event, "bell"), "Content-Type": "text/plain; charset=utf-8"}
            headers.update({str(k): str(v) for k, v in spec.headers.items()})
            request = urllib.request.Request(spec.url, data=body.encode("utf-8"), headers=headers, method="POST")
            with _OPENER.open(request, timeout=8) as response:  # the person's own URL
                response.read()
        except Exception as exc:  # a notice must never stop the work
            errors.append(f"url: {exc}")
    if spec.cmd:
        try:
            done = subprocess.run(spec.cmd, shell=True, env=env, capture_output=True, timeout=30, creationflags=flags)  # noqa: S602
            if done.returncode != 0:
                errors.append(f"cmd: código {done.returncode}")
        except Exception as exc:
            errors.append(f"cmd: {exc}")
    if spec.desktop and sys.platform == "win32":
        try:
            done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _TOAST], env=env,
                                  capture_output=True, timeout=20, creationflags=flags)
            if done.returncode != 0:
                errors.append(f"desktop: código {done.returncode}")
        except Exception as exc:
            errors.append(f"desktop: {exc}")
    return errors


def send(profile: Profile, event: str, title: str, body: str, ticket: str = "", wait: bool = False) -> None:
    """Tell the person, if the profile asks for this kind of moment. Never raises and, unless ``wait``,
    never makes the caller wait for a network."""
    spec = profile.notify
    if not spec.active or (event not in ALWAYS_TOLD and event not in spec.events):
        return
    from .events import redact
    full, body = f"orq · {profile.name}: {title}", redact(body)
    if wait:
        deliver(spec, event, full, body, ticket)
        return
    # Not a daemon: `orq run` ends right after the move that causes the notice, and a daemon thread would die
    # with it before the request left. The wait is bounded by the timeouts of each way of telling.
    threading.Thread(target=deliver, args=(spec, event, full, body, ticket), daemon=False).start()
