"""Switching the computer on from the phone: what this computer tells the relay, and orq rc at sign-in."""

from __future__ import annotations

import pytest

from orq.rc import wake


def test_a_mac_is_one_card_and_the_broadcast_a_private_network(tmp_path, monkeypatch):
    assert wake.normal_mac("02-00-5E-10-00-01") == "02005e100001"
    for bad in ("01-00-5e-00-00-01", "00:00:00:00:00:00", "02005e1000", "zz"):
        with pytest.raises(ValueError):
            wake.normal_mac(bad)
    assert wake.check_to("192.168.1.255") == "192.168.1.255"
    assert wake.check_to("255.255.255.255") == "255.255.255.255"
    for bad in ("8.8.8.8", "127.0.0.1", "nada"):
        with pytest.raises(ValueError):
            wake.check_to(bad)


def test_what_is_saved_is_what_the_relay_is_told_and_off_forgets_it(tmp_path, monkeypatch):
    monkeypatch.setenv("ORQ_HOME", str(tmp_path))
    assert wake.load() is None
    wake.save("02-00-5E-10-00-01", "192.168.1.255")
    assert wake.load() == {"mac": "02005e100001", "to": "192.168.1.255"}
    wake.clear()
    wake.clear()
    assert wake.load() is None


def test_windows_start_opens_the_home_session_and_replaces_the_old_per_project_lines(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    startup = tmp_path / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup.mkdir(parents=True)
    old = startup / "orq-rc-proyecto.cmd"
    old.write_text("@echo off\r\nrem Lo escribio orq rc wake on: abre la sesion\r\n", encoding="utf-8")
    foreign = startup / "orq-rc-otra-cosa.cmd"
    foreign.write_text("@echo off\r\nrem de otra persona\r\n", encoding="utf-8")

    path = wake.autostart_on()
    raw = path.read_bytes()
    # 2026-11-29: a script Windows runs with no window, in place of a .cmd that opened a minimised console
    assert path.name == "orq-rc-inicio.vbs" and b"\r\r\n" not in raw
    text = raw.decode("utf-8")
    assert 'CreateObject("WScript.Shell").Run ""' in text and text.rstrip().endswith('rc home --background", 0, False')
    assert wake.MARK in text
    assert not old.exists() and foreign.exists()          # what orq did not write is not orq's to remove
    assert wake.autostarts() == [path]
    assert wake.autostart_off() and not path.exists() and foreign.exists()
    assert not wake.autostart_off()
