"""What Furokuya did with the user's files is told in the window and by the daemon, and only when it is true."""

from pathlib import Path
from unittest.mock import patch

import pytest

from tests._games import APP_ID, apply, game_record, make_game, make_patch, make_steam_game, snapshot
from tests._window import body, open_window, pump
from furokuya.backup_manager import BackupManager
from furokuya.exceptions import GameRunningError
from furokuya.gui import dialogs, jobs
from furokuya.ipc_service import BACKUP_DAMAGED_ERROR_CODE, GAME_RUNNING_ERROR_CODE, IPCServer, FurokuyaClient, FurokuyaService
from furokuya.patch_execution import PatchExecutionEngine
from furokuya.steam_scanner import SteamScanner
from furokuya.types import UserNote


def _patched(game: Path, tmp_path: Path) -> Path:
    """A patched game in which the user changed an original file and added one."""
    (game / "config.ini").write_bytes(b"volume=50")
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"game.exe": b"PATCH-1"})) is True
    (game / "config.ini").write_bytes(b"volume=80")
    (game / "mod.txt").write_bytes(b"MINE")
    return game


def _record(game: Path) -> dict:
    return {**game_record(game), "is_installed": True}


@pytest.fixture
def starts_at_the_end():
    """The game is started while the change is being prepared: the check before the swap finds it."""
    answers = [None, GameRunningError("The game is running. Nothing was changed.", ["game.exe"])]
    with patch.object(BackupManager, "require_game_closed", side_effect=answers):
        yield


@pytest.mark.parametrize("action", ["patch", "restore"])
def test_nothing_is_said_about_files_that_were_not_moved(tmp_path, action, starts_at_the_end):
    with patch.object(BackupManager, "require_game_closed"):
        game = _patched(make_game(tmp_path), tmp_path)
    before = snapshot(game)
    service, lines = FurokuyaService(), []
    if action == "restore":
        result = service.restore_backup(APP_ID, game_data=_record(game), log_callback=lines.append)
    else:
        patch_data = make_patch(tmp_path / "two", {"config.ini": b"volume=0"})
        result = service.apply_patch(APP_ID, game_data=_record(game), patch_data=patch_data, log_callback=lines.append)
    assert result["error_code"] == GAME_RUNNING_ERROR_CODE
    assert snapshot(game) == before
    assert "notes" not in result and not [line for line in lines if isinstance(line, UserNote)]


def test_the_daemon_result_names_the_files_and_where_they_are(tmp_path):
    game = _patched(make_steam_game(tmp_path), tmp_path)
    service = FurokuyaService()
    server = IPCServer(service=service, socket_path=tmp_path / "furokuya.sock")
    with patch.object(SteamScanner, "get_steam_root", return_value=tmp_path / "Steam"), \
         patch.object(service, "_include_in_library", return_value=True), \
         patch.object(service.repo, "refresh_patches"):
        server.start(background=True)
        try:
            client = FurokuyaClient(socket_path=tmp_path / "furokuya.sock")
            job = client.wait_job(client.restore_backup(APP_ID)["job_id"], timeout=20)
        finally:
            server.stop()
    assert job["status"] == "succeeded", job
    (aside,) = (game / BackupManager.MOVED_ASIDE_DIR_NAME).iterdir()
    changed, moved = job["result"]["notes"]
    assert "1 original file(s)" in changed and "config.ini" in changed and aside.name in changed
    assert "Moved 1 file(s)" in moved and aside.name in moved


def test_a_failed_restore_still_says_what_was_moved(tmp_path):
    game = _patched(make_game(tmp_path), tmp_path)
    with open_window() as app, patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=False):
        app.run_steam_restore(_record(game), None, APP_ID)
        pump(app, lambda: not jobs.running(app))
        notes, failure = dialogs.open_dialogs(app)
        assert "Steam could not be started" in body(failure)
        assert "mod.txt" in body(notes) and ".furokuya-moved-aside/" in body(notes)


def _two_different_copies(game: Path) -> None:
    old = game.with_name(f".{game.name}.furokuya-old")
    old.mkdir()
    (old / "game.exe").write_bytes(b"ANOTHER")


def test_a_refusal_still_says_that_a_copy_was_kept(tmp_path):
    game = _patched(make_game(tmp_path), tmp_path)
    (backup,) = (game / ".backup").iterdir()
    (backup / "files" / "game.exe").unlink()
    _two_different_copies(game)
    result = FurokuyaService().restore_backup(APP_ID, game_data=_record(game))
    assert result["error_code"] == BACKUP_DAMAGED_ERROR_CODE
    (note,) = result["notes"]
    assert ".furokuya-old-kept-" in note and "check your saves" in note


def test_the_window_shows_the_reason_and_the_note(tmp_path):
    game = _patched(make_game(tmp_path), tmp_path)
    (backup,) = (game / ".backup").iterdir()
    backup.rename(tmp_path / "gone")
    _two_different_copies(game)
    with open_window() as app:
        app.run_rollback(_record(game))
        pump(app, lambda: not jobs.running(app))
        texts = [body(dialog) for dialog in dialogs.open_dialogs(app)]
    assert "No valid backup found" in texts[-1]
    assert any(".furokuya-old-kept-" in text for text in texts)


def test_a_refusal_in_the_window_carries_the_note(tmp_path):
    refused = {"success": False, "error": "Close it.", "error_code": GAME_RUNNING_ERROR_CODE, "notes": ["Kept a copy."]}
    game = make_game(tmp_path)
    with open_window() as app:
        app.service.restore_backup = lambda *_a, **_k: refused
        app.run_rollback(_record(game))
        pump(app, lambda: not jobs.running(app))
        (dialog,) = dialogs.open_dialogs(app)
        assert "Close it." in body(dialog) and "Kept a copy." in body(dialog)


def test_the_reason_of_a_failure_is_not_a_note():
    result = {"success": False, "logs": ["Steam said no.", "A copy is left."], "notes": ["A copy is left."]}
    with open_window() as app:
        assert app._mutation_detail(result, "Failed") == "Steam said no."
