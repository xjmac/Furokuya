"""What Furokuya did with the user's files is told in the window and by the daemon, and only when it is true."""

from pathlib import Path
from unittest.mock import patch

import pytest

from tests._games import APP_ID, apply, game_record, make_game, make_patch, make_steam_game, snapshot
from furokuya.backup_manager import BackupManager
from furokuya.exceptions import GameRunningError
from furokuya.ipc_service import BACKUP_DAMAGED_ERROR_CODE, GAME_RUNNING_ERROR_CODE, IPCServer, FurokuyaClient, FurokuyaService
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
