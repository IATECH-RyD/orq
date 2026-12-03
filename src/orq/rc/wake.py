"""Switching this computer on from the phone (Wake-on-LAN), and opening ``orq rc`` by itself afterwards.

Two halves, both on this computer and both undone by ``orq rc wake off``:

- what the relay is told when the session connects: the MAC of the wired card that carries the default
  route and the broadcast address of its network (``wake.json`` in orq's data). The relay keeps it and,
  when a phone asks with every session of this computer offline, its ``wake`` service sends the magic
  packet onto the home's network (relay/src/wake.ts). Nothing secret: a MAC and a private address.
- a line in the user's Startup folder that opens ``orq rc home`` with no window when Windows starts the
  session. Without it the computer would wake and nobody would be listening.

What the firmware and Windows must allow (Wake-on-LAN in the BIOS, the card's «Activar en Magic Packet»,
signing in without a password) is the person's to switch on: ``orq rc wake status`` says what it sees.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .. import paths
from ..core.mailbox import atomic_write_text

RE_MAC = re.compile(r"^[0-9a-f]{12}$")

_DETECT = r"""
$route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Sort-Object { $_.RouteMetric + $_.InterfaceMetric } | Select-Object -First 1
if (-not $route) { exit 3 }
$nic = Get-NetAdapter -InterfaceIndex $route.ifIndex
$ip = Get-NetIPAddress -InterfaceIndex $route.ifIndex -AddressFamily IPv4 | Where-Object { $_.PrefixOrigin -ne 'WellKnown' } | Select-Object -First 1
$props = @{}
Get-NetAdapterAdvancedProperty -Name $nic.Name -ErrorAction SilentlyContinue | ForEach-Object { $props[$_.RegistryKeyword] = $_.DisplayValue }
[pscustomobject]@{
  name = $nic.Name; description = $nic.InterfaceDescription; mac = $nic.MacAddress
  media = [string]$nic.PhysicalMediaType; ip = $ip.IPAddress; prefix = $ip.PrefixLength
  magic = $props['*WakeOnMagicPacket']; ulp = $props['ULPMode']
} | ConvertTo-Json -Compress
"""


@dataclass
class Card:
    """The network card the computer reaches the world through, as Windows describes it."""

    name: str
    description: str
    mac: str
    to: str
    wired: bool
    magic: str = ""
    ulp: str = ""


def normal_mac(text: str) -> str:
    mac = re.sub(r"[^0-9a-fA-F]", "", text or "").lower()
    if not RE_MAC.match(mac) or mac == "0" * 12 or int(mac[:2], 16) & 1:
        raise ValueError(f"«{text}» no es la MAC de una tarjeta de red")
    return mac


def check_to(text: str) -> str:
    """The broadcast the relay will send to: a private network's, or 255.255.255.255."""
    if text == "255.255.255.255":
        return text
    try:
        address = ipaddress.IPv4Address(text)
    except ValueError as exc:
        raise ValueError(f"«{text}» no es una dirección IPv4") from exc
    if not address.is_private or address.is_loopback:
        raise ValueError(f"{text} no es de una red privada: el relé solo despierta equipos de la casa")
    return text


def detect() -> Card:
    """The card with the default route. Windows only: elsewhere, say it with --mac and --to."""
    if sys.platform != "win32":
        raise RuntimeError("detectar la tarjeta solo funciona en Windows: indícala con --mac y --to")
    flags = subprocess.CREATE_NO_WINDOW
    done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _DETECT],
                          capture_output=True, text=True, timeout=30, creationflags=flags)
    if done.returncode != 0 or not done.stdout.strip():
        raise RuntimeError("Windows no dijo por qué tarjeta sale a la red (¿hay red?)")
    raw = json.loads(done.stdout.strip().splitlines()[-1])
    network = ipaddress.IPv4Network(f"{raw['ip']}/{raw['prefix']}", strict=False)
    media = str(raw.get("media") or "")
    return Card(name=str(raw.get("name") or ""), description=str(raw.get("description") or ""),
                mac=normal_mac(str(raw.get("mac") or "")), to=check_to(str(network.broadcast_address)),
                wired="802.3" in media and "Wireless" not in str(raw.get("description") or ""),
                magic=str(raw.get("magic") or ""), ulp=str(raw.get("ulp") or ""))


# -- what the relay is told ------------------------------------------------------------------------

def _file() -> Path:
    return paths.data_dir() / "rc" / "wake.json"


def load() -> dict | None:
    """``{"mac", "to"}`` if this computer asked to be woken, else None."""
    try:
        raw = json.loads(_file().read_text(encoding="utf-8"))
        return {"mac": normal_mac(raw["mac"]), "to": check_to(raw["to"])}
    except (OSError, ValueError, TypeError, KeyError):
        return None


def save(mac: str, to: str) -> dict:
    data = {"mac": normal_mac(mac), "to": check_to(to)}
    _file().parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(_file(), json.dumps(data))
    return data


def clear() -> None:
    try:
        _file().unlink()
    except FileNotFoundError:
        pass


# -- opening orq rc when Windows starts ------------------------------------------------------------

#: written in every line orq leaves in the Startup folder: what tells ours from someone else's
MARK = "Lo escribio orq rc wake on"


def _startup() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def autostart_path() -> Path:
    # a script Windows runs with no window (wscript): the .cmd it replaces opened a console, minimised
    return _startup() / "orq-rc-inicio.vbs"


def autostarts() -> list[Path]:
    """The lines of ours in the Startup folder (an older orq left a .cmd, one per project)."""
    out = []
    try:
        for path in sorted([*_startup().glob("orq-rc-*.cmd"), *_startup().glob("orq-rc-*.vbs")]):
            try:
                if MARK in path.read_text(encoding="utf-8", errors="replace"):
                    out.append(path)
            except OSError:
                pass
    except OSError:
        pass
    return out


def autostart_on() -> Path:
    """A line in the Startup folder that opens ``orq rc home`` (the session «Inicio») with no window at
    sign-in: it writes to its log (``orq rc status`` says where) and ``orq rc stop home`` closes it. From it
    the phone opens whichever project; the older lines go."""
    from .projects import orq_command

    parts = orq_command("rc", "home", "--background")
    if any(bad in part for part in parts for bad in ('"', '\r', '\n')):
        raise ValueError("la ruta de orq tiene caracteres que no caben en el script de inicio")
    # VBScript: a quote inside a string is written twice; window style 0 hides it, False does not wait
    run = " ".join(f'""{part}""' if " " in part or i == 0 else part for i, part in enumerate(parts))
    text = (f"' {MARK}: abre la sesion Inicio de orq para el telefono al iniciar Windows, sin ventana.\r\n"
            "' Se quita con orq rc wake off.\r\n"
            f'CreateObject("WScript.Shell").Run "{run}", 0, False\r\n')
    for old in autostarts():
        if old != autostart_path():
            old.unlink(missing_ok=True)
    path = autostart_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:     # the CRLF above, as they are
        fh.write(text)
    return path


def autostart_off() -> bool:
    gone = False
    for path in autostarts():
        try:
            path.unlink()
            gone = True
        except OSError:
            pass
    return gone
