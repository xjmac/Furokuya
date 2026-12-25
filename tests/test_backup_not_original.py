"""A backup made while a patch is in the game is not called the original, and nothing says it is."""

import io
import json
import zipfile
from unittest.mock import MagicMock

import pytest

from tests._games import APP_ID, apply, game_record, make_game, make_patch
from tests._window import footer, only_dialog, open_window, pump
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.ipc_service import VNPMService
from vnpatchmanager.types import UserNote

MOVED = BackupManager.MOVED_ASIDE_DIR_NAME


def _steam_game(tmp_path, build="111"):
    game = make_game(tmp_path / "Library" / "steamapps" / "common")
    _set_build(game, build)
    return game


def _set_build(game, build):
    (game.parent.parent / f"appmanifest_{APP_ID}.acf").write_text(
        f'"AppState"\n{{\n"appid" "{APP_ID}"\n"installdir" "SampleVN"\n"StateFlags" "4"\n"buildid" "{build}"\n}}\n'
    )


def _notes(logs):
    return [line for line in logs if isinstance(line, UserNote)]


@pytest.mark.parametrize("record", ["{}", '{"added_files": ["patch.xp3"], "replaced_files": []}', "damaged"])
def test_a_missing_backup_of_a_patched_game_is_replaced_by_an_unclean_one(tmp_path, record):
    """The user deleted .backup by hand, and an earlier patch is still in the game."""
    game = make_game(tmp_path)
    (game / ".patch_applied.json").write_text(record)
    logs = []
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCH-2"}), logs) is True
    assert BackupManager.has_backup(game) and not BackupManager.has_clean_backup(game)
    assert any("earlier patch is still in the game folder" in note for note in _notes(logs))


def test_a_stale_backup_of_a_patched_game_is_kept_beside_an_unclean_one(tmp_path):
    game = _steam_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"game.exe": b"PATCH-1"})) is True
    _set_build(game, "222")
    logs = []

    assert apply(tmp_path, game, make_patch(tmp_path / "two", {"game.exe": b"PATCH-2"}), logs) is True

    assert not BackupManager.has_clean_backup(game)
    (kept,) = (game / MOVED).glob("*/.backup/*")
    assert (kept / "files" / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    assert json.loads((kept / "manifest.json").read_text())["steam_build_id"] == "111"
    notes = _notes(logs)
    assert any("earlier patch is still in the game folder" in note for note in notes)
    assert any("older version of the game" in note and MOVED in note for note in notes)


def test_a_fresh_backup_of_an_unpatched_game_is_clean_and_says_nothing(tmp_path):
    game = _steam_game(tmp_path)
    logs = []
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"}), logs) is True
    assert BackupManager.has_clean_backup(game)
    assert _notes(logs) == []


def _patched_without_backup(tmp_path):
    game = make_game(tmp_path)
    (game / ".patch_applied.json").write_text('{"added_files": [], "replaced_files": ["game.exe"]}')
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCH-2"})) is True
    return game


def test_a_restore_from_an_unclean_backup_does_not_claim_the_original_game(tmp_path):
    game = _patched_without_backup(tmp_path)
    result = VNPMService().restore_backup(APP_ID, game_data=game_record(game))
    assert result["success"] is True
    assert (result["warning"], result["warning_code"]) == (True, "backup_not_original")
    assert "Restore via Steam" in result["warning_message"]
    assert not any("Original game restored" in line for line in result["logs"])
    assert any("already held patched files" in note for note in result["notes"])


def test_a_restore_from_a_clean_backup_has_no_warning(tmp_path):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"})) is True
    result = VNPMService().restore_backup(APP_ID, game_data=game_record(game))
    assert result["success"] is True and "warning" not in result
    assert any("Original game restored" in line for line in result["logs"])


def test_the_window_does_not_claim_the_original_files_either(temp_config_dir, tmp_path):
    game = _patched_without_backup(tmp_path)
    with open_window() as app:
        app._refresh_after_action = MagicMock()
        app.run_rollback(dict(game_record(game), is_installed=True))
        pump(app, lambda: not app._mutation_in_flight and app._job is None)
        assert footer(app) == "Restored the backup of Sample VN, which already held patched files."
        assert only_dialog(app)


# ------------------------------------------------------------ was the game patched already?


def _clean_after(tmp_path, game, files, actions=None):
    logs = []
    assert apply(tmp_path, game, make_patch(tmp_path, files, actions), logs) is True
    clean = BackupManager.has_clean_backup(game)
    assert any("Pre-existing patch file(s)" in note for note in _notes(logs)) is not clean
    return clean


def test_a_file_the_patch_ships_unchanged_does_not_spoil_the_backup(tmp_path):
    """Restore backup was hidden then, and Restore via Steam deleted the good backup."""
    game = make_game(tmp_path)
    assert _clean_after(tmp_path, game, {"data/script.dat": b"ORIGINAL-SCRIPT", "game.exe": b"PATCHED"})
    assert BackupManager.restore_backup(game) is True
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


def test_empty_files_do_not_spoil_the_backup(tmp_path):
    game = make_game(tmp_path)
    (game / "empty.log").write_bytes(b"")
    (game / "data" / "keep").write_bytes(b"")
    assert _clean_after(tmp_path, game, {"new.log": b"", "data/keep": b"", "patch.xp3": b"PATCH"})


def test_a_save_the_patch_ships_too_does_not_spoil_the_backup(tmp_path):
    game = make_game(tmp_path)
    (game / "savedata").mkdir()
    (game / "savedata" / "system.dat").write_bytes(b"all routes open")
    assert _clean_after(tmp_path, game, {"savedata/system.dat": b"all routes open", "patch.xp3": b"PATCH"})


@pytest.mark.parametrize("how", ["files", "archive"])
def test_a_game_patched_by_hand_is_still_recognised(tmp_path, how):
    game = make_game(tmp_path)
    (game / "game.exe").write_bytes(b"PATCHED")
    (game / "new.dat").write_bytes(b"NEW")
    if how == "files":
        assert not _clean_after(tmp_path, game, {"game.exe": b"PATCHED", "new.dat": b"NEW"})
        return
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("game.exe", b"PATCHED")
        archive.writestr("new.dat", b"NEW")
    action = {"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}"}
    assert not _clean_after(tmp_path, game, {"patch.zip": packed.getvalue()}, [action])


def test_a_file_only_patches_have_shows_an_older_version_of_the_patch(tmp_path):
    game = make_game(tmp_path)
    (game / "adult.xp3").write_bytes(b"ADULT")
    assert not _clean_after(tmp_path, game, {"adult.xp3": b"ADULT", "game.exe": b"PATCHED V2"})
