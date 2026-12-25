"""An installer may start a second program and end. VNPM waits for that one, within the time limit,
and stops only what the installer started. The fake Proton is a shell script that starts real processes."""

import os
import subprocess
from pathlib import Path

import pytest

from tests.test_proton_staging import _apply, _kill_quietly, _library, _process_gone, _wait_gone, _write_script
from vnpatchmanager import wine_processes
from vnpatchmanager.exceptions import ProtonExecutionError
from vnpatchmanager.patch_execution import PatchExecutionEngine


@pytest.fixture
def pids(tmp_path):
    """Files the fake programs write their process ids to. What is left is ended after the test."""
    folder = tmp_path / "pids"
    folder.mkdir()
    yield folder
    for entry in folder.iterdir():
        _kill_quietly(int(entry.read_text()))


def pid_in(folder: Path, name: str) -> int:
    return int((folder / name).read_text())


def detached(pids: Path, body: str, name: str = "child") -> str:
    """Shell code that starts ``body`` in a session of its own, as a program that no longer belongs to the caller."""
    return f"setsid sh -c 'echo $$ > \"{pids}/{name}\"; {body}' \"$3\" > /dev/null 2>&1 &\n" \
           f"while [ ! -s \"{pids}/{name}\" ]; do sleep 0.01; done\n"


def prefix_of(lib: Path) -> Path:
    return lib / "steamapps" / "compatdata" / "900001"


@pytest.fixture
def stranger(pids):
    """Starts a program of the player's that runs in the prefix."""
    started = []

    def start(lib: Path, seconds: str = "60", **variables) -> subprocess.Popen:
        env = {**os.environ, **(variables or {"STEAM_COMPAT_DATA_PATH": str(prefix_of(lib))})}
        started.append(subprocess.Popen(["sleep", seconds], env=env, start_new_session=True))
        return started[-1]

    yield start
    for process in started:
        process.kill()
        process.wait()


@pytest.mark.parametrize("wineserver", [None, "files/bin", "files/bin-wow64"])
def test_the_files_of_a_second_program_are_waited_for(tmp_path, pids, wineserver):
    lib, game, proton, src = _library(
        tmp_path, detached(pids, 'sleep 0.6; echo done > "$0/late.txt"') + "exit 0\n"
    )
    calls = tmp_path / "wineserver.log"
    if wineserver:
        _write_script(
            proton.parent / wineserver / "wineserver",
            f'echo "$1 $WINEPREFIX" >> "{calls}"\n'
            f'[ "$1" = -w ] || exit 0\nwhile kill -0 $(cat "{pids}/child") 2> /dev/null; do sleep 0.05; done\n',
        )
    assert _apply(tmp_path, lib, game, src) is True
    assert (game / "late.txt").read_text() == "done\n"
    if wineserver:
        prefix = prefix_of(lib) / "pfx"
        assert calls.read_text().splitlines() == [f"-w {prefix}", f"-k {prefix}"]


@pytest.mark.parametrize("wineserver", [False, True])
def test_a_second_program_that_does_not_end_counts_against_the_time_limit(tmp_path, pids, monkeypatch, wineserver):
    lib, game, proton, src = _library(tmp_path, detached(pids, "exec sleep 60") + "exit 0\n")
    if wineserver:
        _write_script(proton.parent / "files" / "bin" / "wineserver", '[ "$1" = -w ] && exec sleep 60\nexit 0\n')
    monkeypatch.setattr(PatchExecutionEngine, "_PROTON_TIMEOUT", 1)
    with pytest.raises(ProtonExecutionError, match=r"timed out after 1 second.*Still running: .*sleep"):
        _apply(tmp_path, lib, game, src)
    assert _wait_gone(pid_in(pids, "child"))
    assert sorted(path.name for path in game.iterdir()) == ["data.xp3", "game.exe"]


def test_a_failed_installer_leaves_no_second_program_behind(tmp_path, pids):
    lib, game, _proton, src = _library(tmp_path, detached(pids, "exec sleep 60") + "exit 3\n")
    with pytest.raises(ProtonExecutionError, match="failed with code 3"):
        _apply(tmp_path, lib, game, src)
    assert _wait_gone(pid_in(pids, "child"))


@pytest.mark.parametrize("variable", ["STEAM_COMPAT_DATA_PATH", "WINEPREFIX"])
def test_the_installer_does_not_start_while_the_prefix_is_used(tmp_path, stranger, monkeypatch, variable):
    lib, game, proton, src = _library(tmp_path, f'touch "{tmp_path}/ran"\n')
    _write_script(proton.parent / "files" / "bin" / "wineserver", f'touch "{tmp_path}/ran"\n')
    monkeypatch.setattr(PatchExecutionEngine, "_PREFIX_IDLE_WAIT", 0)
    folder = prefix_of(lib) if variable == "STEAM_COMPAT_DATA_PATH" else f"{prefix_of(lib)}/pfx/"
    program = stranger(lib, **{variable: str(folder)})
    with pytest.raises(ProtonExecutionError, match="other programs are still running in the Proton prefix.*sleep"):
        _apply(tmp_path, lib, game, src)
    assert program.poll() is None
    assert not (tmp_path / "ran").exists()


def test_the_rest_of_a_game_that_was_just_closed_is_waited_for(tmp_path, stranger):
    lib, game, _proton, src = _library(tmp_path, 'echo x > "$3/new.txt"\n')
    program = stranger(lib, "0.5")
    # Its parent, this test, has to read the exit code before the process is gone; VNPM skips it before that.
    assert _apply(tmp_path, lib, game, src) is True
    assert program.poll() == 0


def test_another_prefix_does_not_matter(tmp_path, stranger, monkeypatch):
    lib, game, _proton, src = _library(tmp_path, 'echo x > "$3/new.txt"\n')
    monkeypatch.setattr(PatchExecutionEngine, "_PREFIX_IDLE_WAIT", 0)
    program = stranger(lib, STEAM_COMPAT_DATA_PATH=str(prefix_of(lib).with_name("900002")))
    assert _apply(tmp_path, lib, game, src) is True
    assert program.poll() is None


def test_a_program_the_installer_did_not_start_is_never_stopped(tmp_path, pids, monkeypatch):
    # Without the marker it is a program of the player's that was started meanwhile.
    lib, game, proton, src = _library(
        tmp_path,
        detached(pids, "exec sleep 60") + "unset VNPM_RUN\n" + detached(pids, "exec sleep 60", "player") + "sleep 60\n",
    )
    calls = tmp_path / "wineserver.log"
    _write_script(proton.parent / "files" / "bin" / "wineserver", f'echo "$1" >> "{calls}"\n')
    monkeypatch.setattr(PatchExecutionEngine, "_PROTON_TIMEOUT", 1)
    with pytest.raises(ProtonExecutionError, match="timed out"):
        _apply(tmp_path, lib, game, src)
    assert _wait_gone(pid_in(pids, "child"))
    assert not _process_gone(pid_in(pids, "player"))
    assert not calls.exists()  # wineserver -k would end it


def test_messages_leave_out_the_services_of_wine():
    def processes(*names):
        return [wine_processes.Process(1, name, 1, {}) for name in names]

    assert wine_processes.names(processes("services.exe", "setup.exe", "wineserver", "setup.exe")) == ["setup.exe"]
    assert wine_processes.names(processes("wineserver")) == ["wineserver"]
