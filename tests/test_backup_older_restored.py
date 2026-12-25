"""After "Restore older backup anyway" the game has old files, although Steam says it has the new build.

Until Steam repaired it, those files must not be stored as the originals of the new build.
"""

import json
from pathlib import Path

import pytest

from tests._games import APP_ID, apply, make_game, make_patch
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.exceptions import BackupBuildMismatchError
from vnpatchmanager.types import UserNote

NEW = {"game.exe": b"EXE-V2", "data/script.dat": b"SCRIPT-V2", "new-in-v2.bin": b"ADDED"}
MOVED = BackupManager.MOVED_ASIDE_DIR_NAME


def _set_build(game: Path, build: str) -> None:
    (game.parent.parent / f"appmanifest_{APP_ID}.acf").write_text(
        f'"AppState"\n{{\n"appid" "{APP_ID}"\n"installdir" "SampleVN"\n"StateFlags" "4"\n"buildid" "{build}"\n}}\n'
    )


def _steam_writes(game: Path, files: dict) -> None:
    for rel, contents in files.items():
        (game / rel).unlink(missing_ok=True)
        (game / rel).write_bytes(contents)


@pytest.fixture
def older(tmp_path):
    """Patched on build 111, updated by Steam to 222, then the old backup restored anyway."""
    game = make_game(tmp_path / "Library" / "steamapps" / "common")
    (game / "config.ini").write_bytes(b"volume=50")
    _set_build(game, "111")
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"patch.xp3": b"PATCH"})) is True
    (game / "config.ini").write_bytes(b"volume=80")
    _steam_writes(game, NEW)
    _set_build(game, "222")
    assert BackupManager.restore_backup(game, allow_build_mismatch=True) is True
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE" and not (game / "new-in-v2.bin").exists()
    return game


def _second_patch(tmp_path, game, logs=None):
    assert apply(tmp_path, game, make_patch(tmp_path / "two", {"game.exe": b"PATCH-2"}), logs) is True
    _, manifest = BackupManager.get_latest_backup(game)
    return manifest


def test_the_old_files_are_not_stored_as_the_new_build(tmp_path, older):
    manifest = _second_patch(tmp_path, older)
    assert manifest["steam_build_id"] == "111"
    # The way back leads to the same old files, and needs no second question.
    assert BackupManager.restore_backup(older) is True
    assert (older / "game.exe").read_bytes() == b"ORIGINAL-EXE"


def test_after_steam_repaired_the_game_a_clean_backup_of_the_new_build_is_made(tmp_path, older):
    _steam_writes(older, NEW)  # the settings file has the old contents in both builds and stays so
    logs = []
    manifest = _second_patch(tmp_path, older, logs)
    assert (manifest["steam_build_id"], manifest["is_clean_original"]) == ("222", True)
    assert not [line for line in logs if isinstance(line, UserNote)]
    assert BackupManager.restore_backup(older) is True
    assert (older / "game.exe").read_bytes() == b"EXE-V2"


def test_a_game_steam_repaired_only_in_part_gets_no_clean_backup(tmp_path, older):
    _steam_writes(older, {"game.exe": b"EXE-V2"})
    logs = []
    manifest = _second_patch(tmp_path, older, logs)
    assert (manifest["steam_build_id"], manifest["is_clean_original"]) == ("222", False)
    assert any("only repaired some of the files" in line for line in logs if isinstance(line, UserNote))
    (kept,) = (older / MOVED).glob("*/.backup/*")
    assert json.loads((kept / "manifest.json").read_text())["steam_build_id"] == "111"


def test_after_the_repair_the_old_backup_is_refused_again(older):
    _steam_writes(older, NEW)
    with pytest.raises(BackupBuildMismatchError):
        BackupManager.restore_backup(older)


def test_another_update_alone_does_not_count_as_a_repair(tmp_path, older):
    """Steam replaces only what changed between its two builds, so old files stay."""
    _set_build(older, "333")
    manifest = _second_patch(tmp_path, older)
    assert manifest["steam_build_id"] == "111"


def test_an_edit_by_the_player_does_not_count_as_a_repair(tmp_path, older):
    (older / "config.ini").write_bytes(b"volume=10")
    assert _second_patch(tmp_path, older)["steam_build_id"] == "111"


def test_a_repair_shows_in_a_file_the_patch_had_replaced(tmp_path):
    """The update changed only the file that the patch had replaced as well."""
    game = make_game(tmp_path / "Library" / "steamapps" / "common")
    _set_build(game, "111")
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"game.exe": b"PATCH-1"})) is True
    _steam_writes(game, {"game.exe": b"EXE-V2"})
    _set_build(game, "222")
    assert BackupManager.restore_backup(game, allow_build_mismatch=True) is True
    _, manifest = BackupManager.get_latest_backup(game)
    assert BackupManager.stale_build(manifest, game) is None
    _steam_writes(game, {"game.exe": b"EXE-V2"})
    assert BackupManager.stale_build(manifest, game) == ("111", "222")


def test_the_live_manifest_is_not_written_when_the_restore_stops(tmp_path, monkeypatch):
    game = make_game(tmp_path / "Library" / "steamapps" / "common")
    _set_build(game, "111")
    backup = BackupManager.create_backup(game, APP_ID, "Sample VN")
    _steam_writes(game, NEW)
    _set_build(game, "222")
    before = (backup / "manifest.json").read_bytes()

    def refuse(_stage, _install, _last_check):
        raise OSError("disk error")

    monkeypatch.setattr(BackupManager, "commit_directory_swap", staticmethod(refuse))
    with pytest.raises(OSError, match="disk error"):
        BackupManager.restore_backup(game, allow_build_mismatch=True)
    assert (backup / "manifest.json").read_bytes() == before
