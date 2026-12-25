"""Restore via Steam is refused for a game that is not from Steam, so no message sends its owner only there."""

import json

import pytest

from tests._games import APP_ID, apply, game_record, make_game, make_patch
from vnpatchmanager import install_folder
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.ipc_service import VNPMService

REINSTALL = "install a game that is not from Steam again"


@pytest.fixture
def game(tmp_path):
    return make_game(tmp_path)


@pytest.fixture
def service(game):
    service = VNPMService()
    install_folder.remember_confirmed(service.config_manager, game)
    return service


def _restore(service, game):
    return service.restore_backup(APP_ID, game_data={**game_record(game), "is_non_steam": True})


def _backup(game):
    return next(folder for folder in (game / ".backup").iterdir() if (folder / "manifest.json").exists())


def _truncated(backup):
    (backup / "manifest.json").write_text("{")


def _one_file_changed(backup):
    (backup / "files" / "game.exe").write_bytes(b"ORIGINAL-EXF")


def _no_files(backup):
    manifest = json.loads((backup / "manifest.json").read_text())
    (backup / "manifest.json").write_text(json.dumps({**manifest, "files": {}, "links": {}}))


def _broken_list(backup):
    manifest = json.loads((backup / "manifest.json").read_text())
    (backup / "manifest.json").write_text(json.dumps({**manifest, "files": []}))


@pytest.mark.parametrize("damage", [_truncated, _one_file_changed, _no_files, _broken_list])
def test_a_damaged_backup_of_a_non_steam_game(service, tmp_path, game, damage):
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"})) is True
    damage(_backup(game))
    result = _restore(service, game)
    assert (result["success"], result["error_code"]) == (False, "backup_damaged")
    assert REINSTALL in result["error"]


def test_a_backup_of_a_patched_non_steam_game(service, tmp_path, game):
    (game / ".patch_applied.json").write_text('{"added_files": [], "replaced_files": ["game.exe"]}')
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCH-2"})) is True
    result = _restore(service, game)
    assert result["warning_code"] == "backup_not_original"
    assert result["warning_message"].endswith("Install the game again to get the original files.")
    assert [note for note in result["notes"] if "already held patched files" in note and REINSTALL in note]


def test_the_note_of_an_unclean_backup(game):
    said = []
    BackupManager.create_backup(game, APP_ID, "Sample VN", said.append, already_there=["game.exe"])
    assert [line for line in said if "Pre-existing patch file" in line and REINSTALL in line]
