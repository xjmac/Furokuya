"""VNPM does not change a game while Steam works on it, and does not lock anyone out because an update waits."""

import os
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tests._games import (
    APP_ID,
    apply,
    flushing,
    game_record,
    leftovers,
    make_game,
    make_patch,
    make_steam_game,
    snapshot,
    write_app_manifest,
)
from tests._window import body, open_window, pump
from vnpatchmanager import steam_app_state, steam_guard
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.exceptions import SteamBusyError, SteamUpdateUnfinishedError
from vnpatchmanager.gui import dialogs, jobs
from vnpatchmanager.ipc_service import (
    STEAM_UPDATE_UNFINISHED_ERROR_CODE,
    STEAM_UPDATING_ERROR_CODE,
    VNPMService,
)
from vnpatchmanager.patch_execution import PatchExecutionEngine

ACTIONS = ["patch", "restore", "steam restore"]


@pytest.fixture
def steam(monkeypatch):
    """Whether the Steam client runs."""
    state = {"running": True}
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kwargs: state["running"])
    return state


@pytest.fixture
def game(tmp_path):
    """A patched Steam game."""
    folder = make_steam_game(tmp_path)
    assert apply(tmp_path, folder, make_patch(tmp_path / "one", {"game.exe": b"PATCH-1"})) is True
    return folder


def _act(action: str, tmp_path: Path, game: Path, logs=None, **confirmed) -> bool:
    log = (logs if logs is not None else []).append
    if action == "patch":
        patch_data = make_patch(tmp_path / "two", {"game.exe": b"PATCH-2"})
        return PatchExecutionEngine.apply_patch(
            game_record(game), patch_data, MagicMock(config={"mode": "local"}), log, **confirmed
        )
    if action == "restore":
        return PatchExecutionEngine.rollback_patch(game_record(game), log, **confirmed)
    with patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=True):
        return PatchExecutionEngine.restore_via_steam(game_record(game), None, log)


def _refused(action, tmp_path, game, error) -> None:
    before = snapshot(game)
    with pytest.raises(error, match="Nothing was changed"):
        _act(action, tmp_path, game)
    assert snapshot(game) == before and leftovers(game.parent) == []


RUNNING = [2 | 1024, 4 | 1024, 6 | 256, 6 | 1048576, 4 | 131072, 6 | 512 | 4194304, 2048]


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("flags", RUNNING)
def test_nothing_happens_while_steam_works_on_the_game(tmp_path, steam, game, action, flags):
    write_app_manifest(game, flags=str(flags))
    _refused(action, tmp_path, game, SteamBusyError)


@pytest.mark.parametrize("action", ["patch", "restore"])
@pytest.mark.parametrize("running, flags", [
    *[(False, flags) for flags in RUNNING],  # Steam was closed in the middle of it
    (True, 2 | 512 | 1024), (True, 6 | 512), (True, 2), (True, 0), (True, 4 | 128), (True, 4 | 32),
])
def test_an_unfinished_game_needs_the_users_yes(tmp_path, steam, game, action, running, flags):
    steam["running"] = running
    write_app_manifest(game, flags=str(flags))
    _refused(action, tmp_path, game, SteamUpdateUnfinishedError)
    assert _act(action, tmp_path, game, ignore_update=True) is True


@pytest.mark.parametrize("flags", [2 | 512 | 1024, 2, 4 | 128])
def test_restore_via_steam_repairs_an_unfinished_game(tmp_path, steam, game, flags):
    write_app_manifest(game, flags=str(flags))
    assert _act("steam restore", tmp_path, game) is True


@pytest.mark.parametrize("action", ACTIONS)
def test_an_update_that_only_waits_does_not_stop_anything(tmp_path, steam, game, action):
    write_app_manifest(game, flags="6")
    logs = []
    assert _act(action, tmp_path, game, logs) is True
    assert any("Steam has an update waiting for Sample VN" in line for line in logs) is (action == "patch")


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("state", ["missing", "damaged", "no flags", "odd flags"])
def test_an_unknown_state_does_not_lock_anyone_out(tmp_path, steam, game, action, state):
    manifest = write_app_manifest(game, flags="many" if state == "odd flags" else "")
    if state == "missing":
        manifest.unlink()
    elif state == "damaged":
        manifest.write_text('"AppState" {{{')
    assert _act(action, tmp_path, game) is True


@pytest.mark.parametrize("action", ACTIONS)
def test_a_game_that_is_not_in_a_steam_library_is_not_looked_up(tmp_path, steam, action):
    game = make_game(tmp_path / "Own")
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"game.exe": b"PATCH-1"})) is True
    write_app_manifest(game, flags="1026")
    assert _act(action, tmp_path, game) is True


@pytest.mark.parametrize("action", ACTIONS)
def test_an_update_that_starts_meanwhile_stops_the_change(tmp_path, steam, game, action):
    """The manifest is read again right before the changed folder goes in."""
    real = BackupManager.make_staging_dir

    def steam_starts(install_dir):
        write_app_manifest(game, flags="1030")
        return real(install_dir)

    with patch.object(BackupManager, "make_staging_dir", side_effect=steam_starts):
        _refused(action, tmp_path, game, SteamBusyError)


@pytest.mark.parametrize("action", ACTIONS)
def test_an_update_that_starts_during_the_flush_stops_the_change(tmp_path, monkeypatch, steam, game, action):
    flushing(monkeypatch, lambda: write_app_manifest(game, flags="1030"))
    _refused(action, tmp_path, game, SteamBusyError)


def test_an_update_that_becomes_due_during_the_flush_is_mentioned(tmp_path, monkeypatch, steam, game):
    flushing(monkeypatch, lambda: write_app_manifest(game, flags="6"))
    logs = []
    assert _act("patch", tmp_path, game, logs) is True
    assert any("Steam has an update waiting for Sample VN" in line for line in logs)


def test_a_linked_game_is_looked_up_where_steam_has_it(tmp_path, steam, game):
    real = tmp_path / "Other drive" / "SampleVN"
    real.parent.mkdir()
    game.rename(real)
    game.symlink_to(real)
    write_app_manifest(game, flags="1026")
    with pytest.raises(SteamBusyError):
        _act("patch", tmp_path, game)


# ------------------------------------------------------------ a file check that VNPM asked for


@pytest.fixture
def asked(game):
    """VNPM just asked Steam to check the files, and Steam has written nothing yet."""
    manifest = write_app_manifest(game)
    os.utime(manifest, (time.time() - 600,) * 2)
    steam_app_state.remember_check(APP_ID, time.time())
    return manifest


@pytest.mark.parametrize("action", ACTIONS)
def test_a_check_vnpm_asked_for_counts_as_running(tmp_path, steam, game, asked, action):
    _refused(action, tmp_path, game, SteamBusyError)


def test_the_check_is_over_when_steam_says_so(tmp_path, steam, game, asked):
    write_app_manifest(game, flags="131076")
    os.utime(asked, (time.time() + 1,) * 2)
    _refused("patch", tmp_path, game, SteamBusyError)
    write_app_manifest(game)
    os.utime(asked, (time.time() + 2,) * 2)
    assert _act("patch", tmp_path, game) is True


def test_the_check_does_not_block_for_long(tmp_path, steam, game, asked):
    steam_app_state.remember_check(APP_ID, time.time() - steam_app_state.CHECK_SECONDS - 1)
    assert _act("patch", tmp_path, game) is True


def test_a_clock_that_was_set_back_does_not_block(tmp_path, steam, game, asked):
    steam_app_state.remember_check(APP_ID, time.time() + 5000)
    assert _act("patch", tmp_path, game) is True


# ------------------------------------------------------------ the service and the window


def test_the_service_names_both_cases(tmp_path, steam, game):
    service = VNPMService()
    patch_data = make_patch(tmp_path / "two", {"game.exe": b"PATCH-2"})
    write_app_manifest(game, flags="1026")
    for result in (
        service.apply_patch(APP_ID, game_data=game_record(game), patch_data=patch_data),
        service.restore_backup(APP_ID, game_data=game_record(game)),
        service.restore_via_steam(APP_ID, game_data=game_record(game)),
    ):
        assert result["success"] is False and result["error_code"] == STEAM_UPDATING_ERROR_CODE
        assert "actions" not in result
    steam["running"] = False
    result = service.apply_patch(APP_ID, game_data=game_record(game), patch_data=patch_data, ignore_space=True)
    assert result["error_code"] == STEAM_UPDATE_UNFINISHED_ERROR_CODE
    (action,) = result["actions"]
    assert action["params"] == {"app_id": APP_ID, "ignore_space": True, "ignore_update": True}
    result = service.restore_backup(APP_ID, game_data=game_record(game))
    assert result["actions"][0]["params"] == {"app_id": APP_ID, "ignore_update": True}
    assert service.restore_backup(APP_ID, game_data=game_record(game), ignore_update=True)["success"] is True


def test_the_window_asks_about_an_unfinished_game(tmp_path, steam, game):
    write_app_manifest(game, flags="2")
    with open_window() as app:
        app.run_rollback({**game_record(game), "is_installed": True})
        pump(app, lambda: dialogs.open_dialogs(app) and not jobs.running(app))
        (dialog,) = dialogs.open_dialogs(app)
        assert "Steam has not finished" in body(dialog)
        dialog.press("Try anyway")
        pump(app, lambda: not jobs.running(app))
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"
