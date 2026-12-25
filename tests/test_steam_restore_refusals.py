"""Restore via Steam is only for games that Steam can bring back."""

from pathlib import Path
from unittest.mock import patch

import pytest

from tests._games import APP_ID, apply, flushing, game_record, leftovers, make_game, make_patch, snapshot
from tests._window import body, open_window, pump
from vnpatchmanager import install_folder
from vnpatchmanager.config_manager import ConfigManager
from vnpatchmanager.exceptions import NotASteamGameError
from vnpatchmanager.gui import dialogs, jobs
from vnpatchmanager.ipc_service import FOLDER_REFUSED_ERROR_CODE, NOT_A_STEAM_GAME_ERROR_CODE, VNPMService
from vnpatchmanager.patch_execution import PatchExecutionEngine


@pytest.fixture
def own_game(tmp_path):
    """A patched game that is not from Steam, although its patch names a Steam app id."""
    game = make_game(tmp_path / "Own")
    patch_data = make_patch(tmp_path, {"game.exe": b"PATCH", "adult.xp3": b"NEW"})
    assert apply(tmp_path, game, patch_data) is True
    return game, {**game_record(game), "is_non_steam": True}, patch_data


@pytest.fixture(autouse=True)
def steam_must_not_start():
    with patch.object(PatchExecutionEngine, "_spawn_steam_validate", side_effect=AssertionError("Steam was started")):
        yield


def test_the_engine_refuses_a_game_that_is_not_from_steam(own_game):
    game, record, patch_data = own_game
    before = snapshot(game)
    with pytest.raises(NotASteamGameError, match="Nothing was changed"):
        PatchExecutionEngine.restore_via_steam(record, patch_data)
    assert snapshot(game) == before and leftovers(game.parent) == []


def test_the_service_answers_with_its_own_code(own_game):
    game, record, patch_data = own_game
    install_folder.remember_confirmed(ConfigManager(), game)
    before = snapshot(game)
    result = VNPMService().restore_via_steam(APP_ID, game_data=record, patch_data=patch_data)
    assert result["success"] is False and result["error_code"] == NOT_A_STEAM_GAME_ERROR_CODE
    assert result["validate_started"] is False and "actions" not in result
    assert snapshot(game) == before


def test_the_service_says_that_a_new_save_stopped_it(tmp_path, monkeypatch):
    game = make_game(tmp_path)
    patch_data = make_patch(tmp_path, {"game.exe": b"PATCH"})
    assert apply(tmp_path, game, patch_data) is True
    flushing(monkeypatch, lambda: (game / "new.sav").write_bytes(b"PROGRESS"))
    result = VNPMService().restore_via_steam(APP_ID, game_data=game_record(game), patch_data=patch_data)
    assert result["success"] is False and result["validate_started"] is False
    assert "for example by a new save. Nothing was changed by VNPM. Close the game and try again." in result["error"]
    assert (game / "new.sav").read_bytes() == b"PROGRESS" and (game / "game.exe").read_bytes() == b"PATCH"


def test_a_game_in_a_shared_folder_stays_untouched(own_game, vnpm_isolation):
    game, record, patch_data = own_game
    downloads = vnpm_isolation.home / "Downloads"
    game.rename(downloads)
    (downloads / "taxes.pdf").write_bytes(b"not a game file")
    before = snapshot(downloads)
    record["path"] = str(downloads)
    result = VNPMService().restore_via_steam(APP_ID, game_data=record, patch_data=patch_data)
    assert result["error_code"] == FOLDER_REFUSED_ERROR_CODE
    with pytest.raises(NotASteamGameError):
        PatchExecutionEngine.restore_via_steam(record, patch_data)
    assert snapshot(downloads) == before


def test_the_window_says_why(own_game):
    game, record, patch_data = own_game
    install_folder.remember_confirmed(ConfigManager(), game)
    with open_window() as app:
        app.run_steam_restore({**record, "is_installed": True}, patch_data, APP_ID)
        pump(app, lambda: dialogs.open_dialogs(app) and not jobs.running(app))
        (dialog,) = dialogs.open_dialogs(app)
        assert "Steam cannot restore its files" in body(dialog)
        assert "nothing was changed" in app.lbl_status.cget("text")
    assert Path(game, "game.exe").read_bytes() == b"PATCH"
