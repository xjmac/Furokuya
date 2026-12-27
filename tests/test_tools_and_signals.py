"""A signal from the terminal reaches Furokuya, and not the 7z or innoextract of a running job.

A separate Python process plays Furokuya, so that a whole process group can get the signal.
"""

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tests.test_daemon_lifecycle import _blocking_service, _wait_for
from tests.test_proton_staging import _kill_quietly, _wait_gone
from furokuya.ipc_service import IPCServer, FurokuyaClient, run_ipc_server
from furokuya.patch_execution import PatchExecutionEngine

SETUP = """
import os, signal, sys, threading, time
from pathlib import Path
from furokuya.patch_execution import PatchExecutionEngine as Engine
tool, folder = sys.argv[1], Path(sys.argv[2])
def proton():
    return Engine._run_proton([tool], {**os.environ, "STEAM_COMPAT_DATA_PATH": str(folder / "none")}, folder, Path(tool))
"""


@pytest.fixture
def play(tmp_path):
    """Runs Python code as Furokuya, with a shell script as its tool. What is left is ended after the test."""
    started = []

    def start(code: str, tool: str) -> subprocess.Popen:
        script = tmp_path / "tool"
        script.write_text(f'#!/bin/sh\necho $$ > "{tmp_path}/pid"\n{tool}\n')
        script.chmod(0o755)
        env = {**os.environ, "HOME": str(tmp_path), "PYTHONPATH": str(Path(__file__).parent.parent)}
        started.append(subprocess.Popen(
            [sys.executable, "-c", SETUP + code, str(script), str(tmp_path)],
            env=env, start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        ))
        assert _wait_for(lambda: (tmp_path / "pid").exists() and (tmp_path / "pid").read_text().strip(), 10)
        return started[-1]

    yield start
    for process in started:
        _kill_quietly(process.pid)
        process.communicate()
    if (tmp_path / "pid").exists():
        _kill_quietly(int((tmp_path / "pid").read_text()))


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGHUP])
def test_a_signal_to_the_group_does_not_end_the_tool(tmp_path, play, signum):
    process = play(
        f"signal.signal({int(signum)}, lambda *_: print('told', flush=True))\n"
        "result = Engine._run_tool([tool], 20)\nprint(result.returncode, result.stdout)\n",
        f'while [ ! -e "{tmp_path}/go" ]; do sleep 0.02; done; echo finished',
    )
    os.killpg(process.pid, signum)
    assert process.stdout.readline() == "told\n"
    (tmp_path / "go").touch()
    output, _ = process.communicate(timeout=20)
    assert output.split() == ["0", "finished"]


@pytest.mark.parametrize("run", ["Engine._run_tool([tool], 60)", "proton()"])
def test_a_tool_does_not_outlive_furokuya(tmp_path, play, run):
    process = play(
        f"threading.Thread(target=lambda: {run}, daemon=True).start()\n"
        "while not (folder / 'pid').exists(): time.sleep(0.02)\n",
        "sleep 60",
    )
    process.communicate(timeout=20)
    assert process.returncode == 0
    assert _wait_gone(int((tmp_path / "pid").read_text()))


def test_a_tool_that_runs_too_long_is_ended_with_its_children(tmp_path):
    tool = tmp_path / "tool"
    tool.write_text(f'#!/bin/sh\nsleep 60 &\necho $! > "{tmp_path}/child"\nwait\n')
    tool.chmod(0o755)
    with pytest.raises(subprocess.TimeoutExpired):
        PatchExecutionEngine._run_tool([str(tool)], 1)
    child = int((tmp_path / "child").read_text())
    try:
        assert _wait_gone(child)
    finally:
        _kill_quietly(child)


def test_closing_the_terminal_lets_the_daemon_finish_its_job(tmp_path):
    service, entered, release, finished = _blocking_service()[:4]
    socket_path = tmp_path / "d.sock"
    server = IPCServer(service=service, socket_path=socket_path)
    seen: dict = {}

    def close_the_terminal() -> None:
        try:
            _wait_for(socket_path.exists)
            FurokuyaClient(socket_path=socket_path).submit("apply_patch", {"app_id": "900001"})
            seen["running"] = entered.wait(5)
            os.kill(os.getpid(), signal.SIGHUP)
            time.sleep(0.1)
            seen["still there"] = socket_path.exists()
        finally:
            release.set()

    missed: list = []

    def fallback(signum, _frame):  # the default would end the tests; a mock would count as SIG_IGN
        missed.append(signum)

    previous = signal.signal(signal.SIGHUP, fallback)
    thread = threading.Thread(target=close_the_terminal, daemon=True)
    stopper = threading.Timer(3, server.stop)  # ends the test when the daemon missed the signal
    try:
        thread.start()
        stopper.start()
        assert run_ipc_server(server, euid=1000) == 0
        assert signal.getsignal(signal.SIGHUP) is fallback
    finally:
        stopper.cancel()
        signal.signal(signal.SIGHUP, previous)
        thread.join(5)
    assert missed == []
    assert seen == {"running": True, "still there": True}
    assert finished.is_set()
    assert not socket_path.exists()


def test_a_daemon_started_with_nohup_goes_on_ignoring_the_terminal(tmp_path):
    seen: list = []

    class Server(IPCServer):
        def start(self, background=True):
            seen.append(signal.getsignal(signal.SIGHUP))

    previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        run_ipc_server(Server(service=MagicMock(), socket_path=tmp_path / "d.sock"), euid=1000)
    finally:
        signal.signal(signal.SIGHUP, previous)
    assert seen == [signal.SIG_IGN]
