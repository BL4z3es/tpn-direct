"""Cleaning up after a session that crashed or was killed."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time

import pytest

from tpn import host
from tpn.config import Settings
from tpn.prefs import PrefsStore
from tpn.proc import CmdResult
from tpn.service.acl import FileSecurity
from tpn.service.core import Service
from tpn.service.factory import recover_unclean_stop, unclean_stop
from tpn.state import StateStore
from tpn.tailscale import TailscaleClient

from .conftest import FakeRunner


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.delenv("TPN_AUTH_KEY", raising=False)
    return Settings(state_dir=tmp_path, daemon_mode="managed", control_port=0)


class Controller:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.shutdowns = 0

    def apply(self, proxy):  # pragma: no cover - not used here
        raise AssertionError

    def shutdown(self) -> None:
        self.shutdowns += 1
        if self.fail:
            raise RuntimeError("registry is locked")


def dead(pid: int) -> bool:
    return False


def alive(pid: int) -> bool:
    return True


@pytest.mark.parametrize(
    ("state", "pid_alive", "expected"),
    [
        (None, dead, False),
        ({"phase": "disconnected", "pid": 4242}, dead, False),
        ({"phase": "connected", "pid": 4242}, alive, False),
        ({"phase": "connected", "pid": 4242}, dead, True),
        ({"phase": "tor_ready", "pid": 4242}, dead, True),
        ({"phase": "failed", "pid": 4242}, dead, True),
        ({"phase": "connected", "pid": "junk"}, dead, True),
        ({"phase": "connected", "pid": os.getpid()}, dead, False),
    ],
)
def test_unclean_stop(state, pid_alive, expected):
    assert unclean_stop(state, pid_alive) is expected


def test_recovery_clears_the_exit_node_and_the_proxy(settings):
    runner = FakeRunner()
    controller = Controller()
    store = StateStore(settings.state_file)
    store.write({"phase": "connected", "pid": 4242, "server": "vpn-1"})
    recover_unclean_stop(settings, TailscaleClient(runner), store, controller=controller)
    assert [
        "tailscale",
        "set",
        "--exit-node=",
        "--exit-node-allow-lan-access=false",
    ] in runner.calls
    assert controller.shutdowns == 1
    state = store.read()
    assert state["phase"] == "disconnected" and state["server"] is None
    assert state["pid"] == os.getpid()


def test_recovery_keeps_going_when_a_step_fails(settings):
    runner = FakeRunner(lambda args: CmdResult(1, "", "tailscaled is not running"))
    controller = Controller(fail=True)
    store = StateStore(settings.state_file)
    recover_unclean_stop(settings, TailscaleClient(runner), store, controller=controller)
    assert controller.shutdowns == 1
    assert store.read()["phase"] == "disconnected"


def make_service(settings, *, pid_alive, recovered):
    return Service(
        settings,
        prefs_store=PrefsStore(settings.prefs_file),
        ts=TailscaleClient(FakeRunner()),
        security=FileSecurity(FakeRunner(), is_windows=False),
        pid_alive=pid_alive,
        recover=lambda: recovered.append(True),
    )


def test_daemon_start_recovers_only_after_an_unclean_stop(settings):
    store = StateStore(settings.state_file)
    store.write({"phase": "connected", "pid": 4242})

    recovered: list[bool] = []
    make_service(settings, pid_alive=alive, recovered=recovered).start()
    assert recovered == []  # a foreground `tpn connect` still owns it

    make_service(settings, pid_alive=dead, recovered=recovered).start()
    assert recovered == [True]

    store.write({"phase": "disconnected", "pid": 4242})
    make_service(settings, pid_alive=dead, recovered=recovered).start()
    assert recovered == [True]


# -- Windows: children die with the process ------------------------------------------------


def test_kill_children_on_exit_is_windows_only():
    if not host.IS_WINDOWS:
        assert host.kill_children_on_exit() is False


@pytest.mark.skipif(not host.IS_WINDOWS, reason="Windows job objects")
def test_job_limit_struct_matches_the_windows_layout():
    import ctypes

    expected = 144 if ctypes.sizeof(ctypes.c_void_p) == 8 else 112
    assert ctypes.sizeof(host._job_limit_info()) == expected


@pytest.mark.skipif(not host.IS_WINDOWS, reason="Windows job objects")
def test_a_killed_parent_takes_its_children_with_it(tmp_path):
    """The parent stands in for the tpn service, the child for tor.exe."""
    pid_file = tmp_path / "child.pid"
    parent = textwrap.dedent(
        f"""
        import os, subprocess, sys, time
        from tpn import host
        assert host.kill_children_on_exit()
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        open({str(pid_file)!r}, "w").write(str(child.pid))
        time.sleep(120)
        """
    )
    proc = subprocess.Popen([sys.executable, "-c", parent])
    try:
        deadline = time.monotonic() + 30
        while not pid_file.exists() or not pid_file.read_text():
            assert proc.poll() is None, "the parent exited early"
            assert time.monotonic() < deadline, "the child never started"
            time.sleep(0.1)
        child_pid = int(pid_file.read_text())
        assert host.pid_alive(child_pid)
    finally:
        proc.kill()  # TerminateProcess: no cleanup code runs, like a crash
        proc.wait()
    deadline = time.monotonic() + 10
    while host.pid_alive(child_pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not host.pid_alive(child_pid)
