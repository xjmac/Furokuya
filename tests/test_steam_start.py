"""Restore via Steam says that Steam restores the game only when Steam was really asked."""

import os
import time
from pathlib import Path

import pytest

from tests._games import APP_ID, game_record, make_steam_game
from vnpatchmanager import steam_app_state
from vnpatchmanager.exceptions import SteamBusyError
from vnpatchmanager.ipc_service import VNPMService
from vnpatchmanager.patch_execution import PatchExecutionEngine

URL = f"steam://validate/{APP_ID}"


@pytest.fixture
def programs(tmp_path, monkeypatch):
    """Makes ``steam`` and ``xdg-open`` on a PATH of their own. Each call is noted with its process id."""
    folder, calls = tmp_path / "bin", tmp_path / "calls"
    folder.mkdir()
    monkeypatch.setenv("PATH", str(folder))
    monkeypatch.setattr(PatchExecutionEngine, "_STEAM_START_SECONDS", 0.5)

    def make(**scripts):
        for name, script in scripts.items():
            path = folder / name.replace("_", "-")
            path.write_text(f'#!/bin/sh\necho "$$ ${{0##*/}} $1" >> "{calls}"\n{script}\n')
            path.chmod(0o755)

    def called() -> list:
        return [line.split(" ", 1)[1] for line in calls.read_text().splitlines()] if calls.exists() else []

    make.called = called
    make.pids = lambda: [int(line.split()[0]) for line in calls.read_text().splitlines()]
    return make


def test_steam_that_takes_the_request_is_enough(programs):
    programs(steam="exit 0", xdg_open="exit 0")
    assert PatchExecutionEngine._spawn_steam_validate(APP_ID) is True
    assert programs.called() == [f"steam {URL}"]


def test_steam_that_stays_in_the_foreground_is_not_started_twice(programs):
    programs(steam="exec /usr/bin/sleep 1", xdg_open="exit 0")
    start = time.monotonic()
    assert PatchExecutionEngine._spawn_steam_validate(APP_ID) is True
    assert time.monotonic() - start < 0.95  # does not wait for Steam to end
    assert programs.called() == [f"steam {URL}"]
    # Its exit status is collected, so no dead process stays behind.
    (pid,) = programs.pids()
    end = time.monotonic() + 5
    while Path(f"/proc/{pid}").exists():
        assert time.monotonic() < end, "a dead process stayed behind"
        time.sleep(0.02)


@pytest.mark.parametrize("steam", ["exit 1", "exit 127", "kill -9 $$", None])
def test_a_steam_that_fails_is_followed_by_the_desktop(programs, steam):
    programs(xdg_open="exit 0", **({"steam": steam} if steam else {}))
    assert PatchExecutionEngine._spawn_steam_validate(APP_ID) is True
    assert programs.called()[-1] == f"xdg-open {URL}"


@pytest.mark.parametrize("scripts", [{}, {"steam": "exit 1"}, {"steam": "exit 1", "xdg_open": "exit 3"}])
def test_when_nothing_opens_steam_the_restore_says_so(tmp_path, programs, scripts):
    programs(**scripts)
    game = make_steam_game(tmp_path)
    service = VNPMService()
    result = service.restore_via_steam(APP_ID, game_data=game_record(game))
    assert result["success"] is False and result["validate_started"] is False
    assert "Steam could not be started" in result["logs"][-1]
    assert len(programs.called()) == len(scripts)
    # Nothing is running, so the game may be patched or restored at once.
    assert steam_app_state.require_ready(game, APP_ID, "Sample VN") is False


def test_a_patch_right_after_the_restore_has_to_wait(tmp_path, programs):
    programs(steam="exit 0")
    game = make_steam_game(tmp_path)
    manifest = game.parent.parent / f"appmanifest_{APP_ID}.acf"
    os.utime(manifest, (time.time() - 600,) * 2)
    assert VNPMService().restore_via_steam(APP_ID, game_data=game_record(game))["validate_started"] is True
    with pytest.raises(SteamBusyError):
        steam_app_state.require_ready(game, APP_ID, "Sample VN")
