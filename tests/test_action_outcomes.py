"""The window asks for a non-Steam folder once, says when a game is running, and
names the files a patch or restore moved. All of it works with a controller."""

import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest

from tests._games import APP_ID, make_game, make_patch
from tests._window import body
from furokuya import FurokuyaApp, install_folder
from furokuya.backup_manager import BackupManager
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_BACK, ACTION_RIGHT, ACTION_SELECT
from furokuya.gui import dialogs
from furokuya.patch_execution import PatchExecutionEngine


def _sync_thread(target, daemon=None):
    target()
    return MagicMock()


@pytest.fixture
def app(temp_config_dir):
    with patch.object(FurokuyaApp, "refresh_data"):
        instance = FurokuyaApp()
    instance.geometry("1280x800")
    with patch("threading.Thread", side_effect=_sync_thread), patch.object(instance, "_refresh_after_action"):
        yield instance
    try:
        instance.destroy()
    except Exception:
        pass


def _non_steam(game):
    return {
        "name": "Sample VN", "path": game, "library_path": game, "exe_path": str(game / "game.exe"),
        "is_installed": True, "is_non_steam": True,
    }


def _steam(game):
    return {"name": "Sample VN", "path": str(game), "steam_app_id": APP_ID, "is_installed": True}


def _only_dialog(app):
    app._process_gui_queue()
    app.update()
    (dialog,) = dialogs.open_dialogs(app)
    return dialog


def _fits(app, dialog):
    return (
        dialog.card.winfo_reqwidth() <= app.winfo_width() and dialog.card.winfo_reqheight() <= app.winfo_height()
    )


# ------------------------------------------------------------ the folder question


def test_the_window_asks_for_the_folder_once_and_then_patches(app, tmp_path):
    game = make_game(tmp_path)
    patch_data = make_patch(tmp_path, {"game.exe": b"PATCHED"})

    app.run_patch(_non_steam(game), patch_data, full_backup=True)

    dialog = _only_dialog(app)
    assert str(game) in body(dialog) and "Sample VN" in body(dialog)
    assert _fits(app, dialog)
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    # Cancel has the focus, so a hasty A press agrees to nothing.
    app._handle_controller_action(ACTION_SELECT)
    app._process_gui_queue()
    assert dialogs.open_dialogs(app) == []
    assert "nothing was changed" in app.lbl_status.cget("text")
    assert not install_folder.is_confirmed(ConfigManager().config, game)

    app.run_patch(_non_steam(game), patch_data, full_backup=True)
    _only_dialog(app)
    app._handle_controller_action(ACTION_RIGHT)
    app._handle_controller_action(ACTION_SELECT)
    app._process_gui_queue()
    assert (game / "game.exe").read_bytes() == b"PATCHED"
    assert app.lbl_status.cget("text") == "Patched Sample VN."
    # Remembered on disk, for the next start and for the daemon.
    assert install_folder.is_confirmed(ConfigManager().config, game)

    app._rescan_pending = False
    app.run_rollback(_non_steam(game))
    app._process_gui_queue()
    assert dialogs.open_dialogs(app) == []
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


def test_the_window_refuses_a_shared_folder_without_a_question(app, furokuya_isolation, tmp_path):
    downloads = furokuya_isolation.home / "Downloads"
    downloads.mkdir()
    (downloads / "game.exe").write_bytes(b"ORIGINAL-EXE")
    app.run_patch(_non_steam(downloads), make_patch(tmp_path, {"game.exe": b"PATCHED"}))
    dialog = _only_dialog(app)
    assert dialog.button_texts() == ["OK"]
    assert "Downloads" in body(dialog) and _fits(app, dialog)
    assert (downloads / "game.exe").read_bytes() == b"ORIGINAL-EXE"


# ------------------------------------------------------------ a running game


@pytest.mark.parametrize("action", ["patch", "restore", "steam restore"])
def test_the_window_says_that_the_game_is_running(app, tmp_path, action):
    game = make_game(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=game)
    try:
        if action == "patch":
            app.run_patch(_steam(game), make_patch(tmp_path, {"game.exe": b"PATCHED"}))
        elif action == "restore":
            app.run_rollback(_steam(game))
        else:
            app.run_steam_restore(_steam(game), app_id=APP_ID)
        dialog = _only_dialog(app)
    finally:
        process.kill()
        process.wait()
    assert dialog.title == "Close the game first"
    assert "running" in body(dialog) and _fits(app, dialog)
    assert app._mutation_in_flight is False
    app._handle_controller_action(ACTION_BACK)
    assert dialogs.open_dialogs(app) == []
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


# ------------------------------------------------------------ moved files


def test_the_window_names_the_files_a_restore_moved(app, tmp_path):
    game = make_game(tmp_path)
    (game / "config.ini").write_bytes(b"volume=50")
    app.run_patch(_steam(game), make_patch(tmp_path, {"game.exe": b"PATCHED"}), full_backup=True)
    app._process_gui_queue()
    assert dialogs.open_dialogs(app) == []  # nothing to say
    (game / "config.ini").write_bytes(b"volume=80")
    app._rescan_pending = False

    app.run_rollback(_steam(game))

    dialog = _only_dialog(app)
    assert "config.ini" in body(dialog) and ".furokuya-moved-aside/" in body(dialog)
    assert _fits(app, dialog)
    assert app.lbl_status.cget("text").startswith("Restored the original files")
    app._handle_controller_action(ACTION_SELECT)
    assert dialogs.open_dialogs(app) == []


def test_the_window_names_the_files_a_steam_restore_moved(app, tmp_path):
    game = make_game(tmp_path)
    app.run_patch(_steam(game), make_patch(tmp_path, {"game.exe": b"PATCHED"}), full_backup=True)
    app._process_gui_queue()
    (game / "notes.txt").write_bytes(b"my notes")
    app._rescan_pending = False
    with patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=True):
        app.run_steam_restore(_steam(game), app_id=APP_ID)
    dialog = _only_dialog(app)
    assert "notes.txt" in body(dialog) and ".furokuya-moved-aside/" in body(dialog)
