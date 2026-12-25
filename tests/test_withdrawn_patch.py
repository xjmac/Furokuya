"""A game stays in the window's library when VNDB withdraws the patch it was patched with."""

from unittest.mock import patch

import pytest

from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager.backup_manager import BackupManager

APP_ID = "900001"


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    yield instance
    instance.destroy()


def _install(folder):
    folder.mkdir()
    (folder / "data.bin").write_bytes(b"game")
    return {"name": "Sample VN", "path": str(folder), "is_installed": True}


@pytest.mark.parametrize("record", [{"is_vn": True, "vn_title": "Sample VN"}, {"is_vn": False}])
@pytest.mark.parametrize("state, listed", [("patched", True), ("backup", True), ("untouched", False)])
def test_a_game_that_vnpm_changed_stays_in_the_library(app, tmp_path, record, state, listed):
    game = _install(tmp_path / "game")
    if state == "patched":
        (tmp_path / "game" / ".patch_applied.json").write_text("{}")
    if state == "backup":
        BackupManager.create_backup(tmp_path / "game", APP_ID, "Sample VN")
    app.vndb_scanner.bundled_db, app.vndb_scanner.cache = {}, {APP_ID: record}
    games = app._build_supported_games({APP_ID: game, "900002": {"name": "Not installed", "path": ""}})
    assert list(games) == ([APP_ID] if listed else [])
    if listed:
        status = games[APP_ID]["status_info"]
        assert (status["is_patched"], status["has_backup"]) == (state == "patched", state == "backup")
