"""A running Flatpak Steam is found although its pid file holds a number of its own sandbox."""

import os
import subprocess
from pathlib import Path

import pytest

from vnpatchmanager import steam_guard, steam_paths

SCRIPT = Path(__file__).resolve().parent.parent / "uninstall.sh"
HOST_PID = 4242
SANDBOX_PID = 17
STEAM_CGROUP = "0::/user.slice/user@1000.service/app.slice/app-flatpak-com.valvesoftware.Steam-99.scope\n"
OTHER_CGROUP = "0::/user.slice/user@1000.service/app.slice/app-flatpak-org.example.Other-99.scope\n"


@pytest.fixture
def proc(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "proc"
    root.mkdir()
    monkeypatch.setattr(steam_guard, "PROC_ROOT", root)
    return root


def _process(proc: Path, pid=HOST_PID, inner=SANDBOX_PID, name="steam", cgroup=None, info=None) -> Path:
    entry = proc / str(pid)
    (entry / "root").mkdir(parents=True)
    (entry / "comm").write_text(name + "\n", encoding="utf-8")
    (entry / "cmdline").write_bytes(b"/home/user/ubuntu12_32/" + name.encode() + b"\0-silent\0")
    (entry / "status").write_text(f"Name:\t{name}\nNSpid:\t{pid}\t{inner}\nThreads:\t1\n", encoding="utf-8")
    if cgroup is not None:
        (entry / "cgroup").write_text(cgroup, encoding="utf-8")
    if info is not None:
        (entry / "root" / ".flatpak-info").write_text(f"[Application]\nname={info}\n", encoding="utf-8")
    return entry


def _pid_file(text=str(SANDBOX_PID), flatpak=True) -> Path:
    base = Path.home() / steam_paths.FLATPAK_APP if flatpak else Path.home()
    path = base / ".steam" / "steam.pid"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _script_state(proc: Path) -> str:
    """What uninstall.sh finds without its Python helper, looking at the same process table."""
    text = SCRIPT.read_text(encoding="utf-8").replace("/proc/", f"{proc}/")
    text = text.rsplit("{ vnpm_uninstall", 1)[0] + '\nHELPER_PYTHON=""\nread_steam_state\necho "${STEAM_STATE}"\n'
    env = {"HOME": os.environ["HOME"], "PATH": "/usr/bin:/bin"}
    return subprocess.run(["bash"], input=text, env=env, capture_output=True, text=True, timeout=30).stdout.strip()


CASES = {
    "sandbox pid, cgroup": (dict(cgroup=STEAM_CGROUP), str(SANDBOX_PID), True),
    "sandbox pid, flatpak-info": (dict(cgroup="0::/x\n", info="com.valvesoftware.Steam"), str(SANDBOX_PID), True),
    "sandbox pid, owner unreadable": (dict(), str(SANDBOX_PID), True),
    "host pid": (dict(cgroup=STEAM_CGROUP), str(HOST_PID), True),
    "empty pid file": (dict(cgroup=STEAM_CGROUP), "", True),
    "stale file, steam of another app": (dict(cgroup=OTHER_CGROUP, info="org.example.Other"), str(SANDBOX_PID), False),
    "stale file, other program in Steam's sandbox": (dict(cgroup=STEAM_CGROUP, name="game"), str(SANDBOX_PID), False),
    "stale file, owner unreadable, other number": (dict(inner=18), str(SANDBOX_PID), False),
}


@pytest.mark.parametrize("case", CASES)
def test_flatpak_steam_is_found_by_owner_and_a_stale_file_does_not_block(proc, case):
    process, text, running = CASES[case]
    _process(proc, **process)
    _pid_file(text)
    assert steam_guard.is_steam_running() is running
    if running:
        assert steam_guard.running_steam_clients() == [steam_guard.SteamClient(HOST_PID, True)]
    assert (_script_state(proc) == "running") is running


def test_a_stale_flatpak_file_with_no_steam_process_does_not_block(proc):
    _pid_file()
    assert steam_guard.is_steam_running() is False
    assert _script_state(proc) == "unknown"


def test_an_unlistable_process_table_counts_as_running(proc, monkeypatch):
    monkeypatch.setattr(steam_guard, "PROC_ROOT", proc / "missing")
    assert steam_guard.is_steam_running() is False  # no Steam has ever run here
    _pid_file()
    assert steam_guard.is_steam_running() is True


def test_an_unusable_native_pid_file_is_answered_by_the_process_table(proc):
    _pid_file("", flatpak=False)
    assert steam_guard.is_steam_running() is False
    _process(proc, cgroup="0::/user.slice\n")
    assert steam_guard.running_steam_clients() == [steam_guard.SteamClient(HOST_PID, False)]


# ------------------------------------------------------------------ asking Steam to exit


def _tools(tmp_path: Path, monkeypatch, *names: str) -> Path:
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in names:
        (tools / name).write_text("#!/bin/sh\n", encoding="utf-8")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tools))
    return tools


def _shutdown(proc: Path) -> tuple:
    calls = []

    def run(command, **_kw):
        calls.append([Path(command[0]).name, *command[1:]])
        for entry in proc.iterdir():
            (entry / "comm").write_text("gone\n", encoding="utf-8")
            (entry / "cmdline").write_bytes(b"")

    stopped, message = steam_guard.shutdown_steam(runner=run, timeout=0, sleep=lambda _s: None)
    return stopped, message, calls


def test_the_flatpak_client_is_asked_although_native_steam_is_installed(proc, tmp_path, monkeypatch):
    _tools(tmp_path, monkeypatch, "steam", "flatpak")
    _process(proc, cgroup=STEAM_CGROUP)
    _pid_file()
    stopped, message, calls = _shutdown(proc)
    assert stopped is True, message
    assert calls == [["flatpak", "run", "com.valvesoftware.Steam", "-shutdown"]]


def test_a_running_native_client_is_never_asked_through_flatpak(proc, tmp_path, monkeypatch):
    _tools(tmp_path, monkeypatch, "flatpak")
    _process(proc, cgroup="0::/user.slice\n")
    _pid_file(str(HOST_PID), flatpak=False)
    stopped, message, calls = _shutdown(proc)
    assert stopped is False and "steam command" in message and calls == []


def test_both_clients_are_asked_when_both_run(proc, tmp_path, monkeypatch):
    _tools(tmp_path, monkeypatch, "steam", "flatpak")
    _process(proc, cgroup=STEAM_CGROUP)
    _process(proc, pid=4300, inner=4300, cgroup="0::/user.slice\n")
    _pid_file()
    _pid_file("4300", flatpak=False)
    stopped, _message, calls = _shutdown(proc)
    assert stopped is True
    assert calls == [["steam", "-shutdown"], ["flatpak", "run", "com.valvesoftware.Steam", "-shutdown"]]
