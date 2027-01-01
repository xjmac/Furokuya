"""Which games run, and what ending one does. Small Python scripts stand in for the programs, under the names these have."""

import os
import signal
import subprocess
import sys
import time

import pytest

from furokuya import started_games, wine_processes
from tests.test_proton_staging import _kill_quietly

# Other tests run at the same time, and every program on the computer is looked at.
GAME, OTHER = f"9{os.getpid():08d}", str((3000000000 + os.getpid()) << 32 | 0x02000000)


def running():
    return started_games.running() & {GAME, OTHER}


def wait_for(done, seconds=10.0):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Starts a program with this name, in a session of its own, for a game of Steam. Returns its process id."""
    monkeypatch.setattr(started_games, "PATIENCE_SECONDS", 0.6)
    monkeypatch.setattr(started_games, "_CLOSING_SECONDS", 0.2)
    monkeypatch.setattr(started_games, "_LOOK_SECONDS", 0.02)
    monkeypatch.delenv(started_games.GAME_ID, raising=False)
    started, notes = [], tmp_path / "notes"
    notes.mkdir()

    def begin(name, code="signal.pause()", game=GAME, **variables):
        script = tmp_path / name
        script.write_text(
            f"#!{sys.executable}\nimport os, signal, subprocess, sys, time\nfrom pathlib import Path\nnotes = Path({str(notes)!r})\n"
            f"def ready(): (notes / {name!r}).write_text(str(os.getpid()))\n"
            + ("" if "ready()" in code else "ready()\n") + code + "\n")
        script.chmod(0o755)
        env = {**os.environ, **({started_games.GAME_ID: game} if game is not None else {}), **variables}
        process = subprocess.Popen([str(script)], env=env, start_new_session=True)
        started.append(process)
        wait_for(lambda: (notes / name).exists() and (notes / name).read_text())
        return process

    begin.notes, begin.folder = notes, tmp_path
    yield begin
    for note in notes.iterdir():
        if note.read_text().isdigit():
            _kill_quietly(int(note.read_text()))
    for process in started:
        process.kill()
        process.wait()


def opens(start, name, code="ready(); signal.pause()"):
    """Code that opens a second program."""
    script = start.folder / name
    script.write_text(
        f"#!{sys.executable}\nimport os, signal, time\nfrom pathlib import Path\n"
        f"def ready(): Path({str(start.notes / name)!r}).write_text(str(os.getpid()))\n{code}\n")
    script.chmod(0o755)
    return f"child = subprocess.Popen([{str(script)!r}], start_new_session=True)\nwhile not (notes / {name!r}).exists(): time.sleep(0.01)\n"


def test_a_game_runs_as_long_as_one_of_its_programs(start):
    launcher = start("launcher.exe", opens(start, "game.exe") + "ready()")
    launcher.wait()  # as some do, after they opened the game
    assert running() == {GAME}
    assert started_games.stop(GAME) == []
    assert running() == set()


def test_what_is_no_game(start):
    """Wine's services after the game, an installer of Furokuya, Steam itself, and a program without a number."""
    others = [
        start("wineserver"), start("setup.exe", **{wine_processes.MARKER: "mark"}), start("steamwebhelper"),
        start("tool.exe", game=""), start("other.exe", game=None, MySteamGameId=GAME),
    ]
    assert running() == set() and started_games.stop(GAME) == []
    assert all(process.poll() is None for process in others)


def test_only_this_game_is_ended(start):
    mine, other = start("mine.exe"), start("other.exe", game=OTHER)
    assert running() == {GAME, OTHER}
    assert started_games.stop(GAME) == []
    assert mine.wait(5) == -signal.SIGTERM and other.poll() is None
    assert running() == {OTHER}


def test_what_started_the_game_ends_by_itself(start):
    """It may have to tidy up, as LunaTranslator's script does."""
    script = start("script", opens(start, "game.exe") + "ready(); child.wait(); sys.exit(7)")
    assert started_games.stop(GAME) == []
    assert script.wait(5) == 7


def test_a_game_that_does_not_listen_is_killed(start):
    game = start("game.exe", "signal.signal(signal.SIGTERM, signal.SIG_IGN); ready()\nwhile True: signal.pause()")
    assert started_games.stop(GAME) == []
    assert game.wait(5) == -signal.SIGKILL


def test_wine_that_hangs_is_ended_in_the_way_that_saves_its_registry(start):
    server = opens(start, "wineserver", "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                   "signal.signal(signal.SIGINT, lambda *_: os._exit(5)); ready()\nwhile True: signal.pause()")
    proton = start("proton", server + "ready(); sys.exit(child.wait())")
    assert running() == {GAME}
    assert started_games.stop(GAME) == []
    assert proton.wait(5) == 5


def test_a_script_that_starts_the_game_again_is_ended_too(start):
    code = opens(start, "game.exe") + "ready()\nwhile True:\n    child.wait(); child = subprocess.Popen(child.args)"
    script = start("script", code)
    assert started_games.stop(GAME) == []
    assert script.wait(5) == -signal.SIGKILL


def test_what_cannot_be_ended_is_named(start, monkeypatch):
    start("game.exe")
    monkeypatch.setattr(started_games, "_send", lambda *_args: None)
    assert started_games.stop(GAME) == ["game.exe"]
