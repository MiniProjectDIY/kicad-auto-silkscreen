"""Telling a leftover or second KiCad on the API address from our own."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid

import pytest

from auto_silkscreen import api_owner, cli, kicad_io

windows = pytest.mark.skipif(sys.platform != "win32", reason="named pipes are only shared on Windows")
SOCKET = "ipc://C:\\Temp\\kicad\\api.sock"


@pytest.fixture
def owners(monkeypatch):
    """Pretend KiCad `ours` started the plugin and `server` answers at the address."""
    def set_owners(ours, server):
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(api_owner, "_parent_kicad", lambda: ours)
        monkeypatch.setattr(api_owner, "_pipe_server", lambda path: server)
    return set_owners


@pytest.mark.parametrize("ours, server, other", [
    (10, 20, 20),
    (10, 10, None),
    (None, 20, None),                   # not started by KiCad: any KiCad is fine
    (10, None, None),
])
def test_other_kicad(owners, ours, server, other):
    owners(ours, server)
    assert api_owner.other_kicad(SOCKET) == other
    assert api_owner.other_kicad(None) is None


def test_failing_check_is_no_conflict(owners, monkeypatch):
    owners(10, 20)

    def busy(path):
        raise OSError("all pipe instances are busy")
    monkeypatch.setattr(api_owner, "_pipe_server", busy)
    assert api_owner.other_kicad(SOCKET) is None


@pytest.mark.parametrize("processes, expected", [
    ({1: (2, "python.exe"), 2: (3, "pythonw.exe"), 3: (4, "KiCad.exe"), 4: (0, "explorer.exe")}, 3),
    ({1: (2, "python.exe"), 2: (3, "pcbnew.exe"), 3: (0, "kicad.exe")}, 2),      # the nearest one
    ({1: (2, "python.exe"), 2: (0, "cmd.exe")}, None),
    ({1: (2, "python.exe"), 2: (1, "python.exe")}, None),                        # reused ids can form a loop
])
def test_parent_kicad(monkeypatch, processes, expected):
    monkeypatch.setattr(os, "getpid", lambda: 1)
    monkeypatch.setattr(api_owner, "_processes", lambda: processes)
    assert api_owner._parent_kicad() == expected


def test_place_names_the_process_to_end(owners, monkeypatch, tmp_path):
    pytest.importorskip("kipy")
    owners(10, 20)
    shown = []
    monkeypatch.setenv("KICAD_API_SOCKET", SOCKET)
    monkeypatch.setattr(cli, "PLUGIN_ROOT", tmp_path)
    monkeypatch.setattr(cli, "_notify", lambda title, message, error=False: shown.append((message, error)))
    assert cli.main([]) == 3
    (message, error), = shown
    assert error and "PID 20" in message and "restart KiCad" in message and "Timed out" not in message


@windows
def test_processes():
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert api_owner._processes()[child.pid][0] == os.getpid()
    finally:
        child.communicate(b"\n")


@windows
def test_pipe_server_leaves_the_connection_usable():
    pynng = pytest.importorskip("pynng")
    address = f"ipc://auto-silkscreen-test-{uuid.uuid4().hex}"
    with pytest.raises(OSError):
        api_owner._pipe_server(address)
    with pynng.Rep0(listen=address, recv_timeout=3000, send_timeout=3000) as server:
        for _ in range(5):
            assert api_owner._pipe_server(address) == os.getpid()
            with pynng.Req0(dial=address, block_on_dial=True, recv_timeout=3000, send_timeout=3000) as client:
                client.send(b"ping")
                assert server.recv() == b"ping"
                server.send(b"pong")
                assert client.recv() == b"pong"
    assert kicad_io.other_kicad is api_owner.other_kicad
