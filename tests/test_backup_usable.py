"""A backup counts only when it can really be restored, and a damaged one is never deleted."""

import errno
import json
import os
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tests._games import APP_ID, apply, game_record, leftovers, make_game, make_patch, snapshot
from tests._library import listed
from furokuya.backup_manager import BackupManager
from furokuya.exceptions import BackupDamagedError, BackupError, BackupUnreadableError
from furokuya.service import FurokuyaService
from furokuya.types import UserNote

MOVED = BackupManager.MOVED_ASIDE_DIR_NAME


def _backup_dirs(game: Path) -> list:
    return sorted((game / ".backup").iterdir())


def _truncate_manifest(backup: Path) -> None:
    text = (backup / "manifest.json").read_text()
    (backup / "manifest.json").write_text(text[: len(text) // 2])


def _lose_a_file(backup: Path) -> None:
    (backup / "files" / "game.exe").unlink()


def _cut_a_file(backup: Path) -> None:
    (backup / "files" / "game.exe").write_bytes(b"ORIG")


def _lose_the_manifest(backup: Path) -> None:
    (backup / "manifest.json").unlink()


DAMAGES = [_truncate_manifest, _lose_a_file, _cut_a_file, _lose_the_manifest]


def _steam_library(tmp_path: Path, build: str = "111") -> Path:
    game = make_game(tmp_path / "Library" / "steamapps" / "common")
    _set_build(game, build)
    return game


def _set_build(game: Path, build: str) -> None:
    (game.parent.parent / f"appmanifest_{APP_ID}.acf").write_text(
        f'"AppState"\n{{\n"appid" "{APP_ID}"\n"installdir" "SampleVN"\n"StateFlags" "4"\n"buildid" "{build}"\n}}\n'
    )


# ------------------------------------------------------------ a damaged backup before a patch


@pytest.mark.parametrize("damage", DAMAGES)
def test_a_patch_on_top_of_another_stops_when_the_backup_is_damaged(tmp_path, damage):
    """It used to report success, and there was no way back."""
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"game.exe": b"PATCH-1"})) is True
    damage(_backup_dirs(game)[0])
    before = snapshot(game)

    with pytest.raises(BackupDamagedError, match="Nothing was changed.*Get the original files back"):
        apply(tmp_path, game, make_patch(tmp_path / "two", {"game.exe": b"PATCH-2"}))

    assert snapshot(game) == before
    assert leftovers(tmp_path) == []


@pytest.mark.parametrize("damage", DAMAGES)
def test_an_unpatched_game_gets_a_fresh_backup_and_keeps_the_damaged_one(tmp_path, damage):
    game = make_game(tmp_path)
    old = BackupManager.create_backup(game, APP_ID, "Sample VN")
    damage(old)
    damaged = snapshot(old)
    logs = []

    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"}), logs) is True

    aside = list((game / MOVED).glob("*/.backup/*"))
    assert [snapshot(folder) for folder in aside] == [damaged]
    notes = [line for line in logs if isinstance(line, UserNote)]
    assert len(notes) == 1 and "damaged" in notes[0] and f"{MOVED}/{aside[0].parent.parent.name}" in notes[0]
    assert len(_backup_dirs(game)) == 1
    assert BackupManager.restore_backup(game) is True
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


@pytest.mark.parametrize("damage", DAMAGES)
def test_a_restore_from_a_damaged_backup_changes_nothing_and_says_what_to_do(tmp_path, damage):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"})) is True
    damage(_backup_dirs(game)[0])
    before = snapshot(game)
    with pytest.raises(BackupDamagedError, match="Nothing was changed. Use Restore via Steam instead"):
        BackupManager.restore_backup(game)
    assert snapshot(game) == before


def test_a_file_with_the_right_size_and_other_contents_is_found_by_the_restore(tmp_path):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"})) is True
    (_backup_dirs(game)[0] / "files" / "game.exe").write_bytes(b"ORIGINAL-EXF")
    before = snapshot(game)
    with pytest.raises(BackupDamagedError, match="checksum mismatch"):
        BackupManager.restore_backup(game)
    assert snapshot(game) == before


def test_the_service_names_a_damaged_backup_with_a_code(tmp_path):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"})) is True
    _truncate_manifest(_backup_dirs(game)[0])
    result = FurokuyaService().restore_backup(APP_ID, game_data=game_record(game))
    assert (result["success"], result["error_code"]) == (False, "backup_damaged")
    assert "manifest.json is damaged" in result["error"]


# ------------------------------------------------------------ an older backup beside the damaged one


def _two_backups(tmp_path: Path, second_build: str = "111") -> tuple:
    game = _steam_library(tmp_path)
    with patch("furokuya.backup_manager.time.time", side_effect=[1000.0]):
        older = BackupManager.create_backup(game, APP_ID, "Sample VN")
    _set_build(game, second_build)
    with patch("furokuya.backup_manager.time.time", side_effect=[2000.0]):
        newer = BackupManager.create_backup(game, APP_ID, "Sample VN")
    return game, older, newer


@pytest.mark.parametrize("damage", DAMAGES)
def test_an_older_backup_of_the_installed_build_takes_over(tmp_path, damage):
    game, older, newer = _two_backups(tmp_path)
    damage(newer)
    (game / "game.exe").write_bytes(b"PATCH-1")
    (game / ".patch_applied.json").write_text('{"added_files": [], "replaced_files": ["game.exe"]}')

    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCH-2"})) is True

    assert [folder.name for folder in _backup_dirs(game)] == [older.name]
    assert [folder.name for folder in (game / MOVED).glob("*/.backup/*")] == [newer.name]
    assert BackupManager.restore_backup(game) is True
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


def test_an_older_backup_of_another_build_is_named_but_not_used(tmp_path):
    game, older, newer = _two_backups(tmp_path, second_build="222")
    _truncate_manifest(newer)
    (game / "game.exe").write_bytes(b"PATCHED")
    before = snapshot(game)
    with pytest.raises(BackupDamagedError, match=f"An older backup is in .backup/{older.name}.*{newer.name}"):
        BackupManager.restore_backup(game)
    assert snapshot(game) == before


# ------------------------------------------------------------ writing a backup


def test_a_copy_that_differs_from_the_game_file_stops_the_backup(tmp_path):
    game = make_game(tmp_path)
    before = snapshot(game)
    real_copy = shutil.copy2

    def short_copy(src, dst, **kwargs):
        real_copy(src, dst, **kwargs)
        if ".backup" in str(dst) and Path(dst).name == "game.exe":
            Path(dst).write_bytes(b"ORIG")  # the drive wrote less than it was given
        return dst

    with patch("shutil.copy2", side_effect=short_copy):
        with pytest.raises(BackupError, match="copy of 'game.exe' does not match"):
            apply(tmp_path, game, make_patch(tmp_path, {"data/new.dat": b"PATCH"}))
    assert snapshot(game) == before
    assert leftovers(tmp_path) == []


def test_the_manifest_appears_only_when_it_is_complete(tmp_path):
    game = make_game(tmp_path)

    def no_space(_fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    with patch("os.fsync", side_effect=no_space), pytest.raises(OSError, match="No space"):
        BackupManager.create_backup(game, APP_ID, "Sample VN")
    folder = _backup_dirs(game)[0]
    assert sorted(path.name for path in folder.iterdir()) == ["files"]
    assert not BackupManager.has_backup(game)


def test_two_backups_in_one_second_do_not_share_a_folder(tmp_path):
    game = make_game(tmp_path)
    with patch("furokuya.backup_manager.time.time", return_value=1000.0):
        first = BackupManager.create_backup(game, APP_ID, "Sample VN")
        second = BackupManager.create_backup(game, APP_ID, "Sample VN")
    assert first != second
    assert json.loads((first / "manifest.json").read_text())["files"]


# ------------------------------------------------------------ a backup that cannot be read


def _deny(monkeypatch, target: Path) -> None:
    """Reading ``target`` fails, as on a drive with errors."""
    real_listdir, real_read = os.listdir, Path.read_bytes

    def listdir(path="."):
        if Path(path) == target:
            raise OSError(errno.EIO, "Input/output error", str(path))
        return real_listdir(path)

    def read_bytes(self):
        if self == target:
            raise OSError(errno.EIO, "Input/output error", str(self))
        return real_read(self)

    monkeypatch.setattr(os, "listdir", listdir)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)


@pytest.mark.parametrize("what", ["folder", "manifest"])
def test_a_backup_that_cannot_be_read_is_not_taken_for_none(tmp_path, monkeypatch, what):
    game = make_game(tmp_path)
    backup = BackupManager.create_backup(game, APP_ID, "Sample VN")
    before = snapshot(game)
    with monkeypatch.context() as broken:
        _deny(broken, game / ".backup" if what == "folder" else backup / "manifest.json")
        with pytest.raises(BackupUnreadableError, match="Input/output error.*nothing was changed"):
            apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"}))
        result = FurokuyaService().restore_backup(APP_ID, game_data=game_record(game))
    assert (result["success"], result["error_code"]) == (False, "backup_unreadable")
    assert snapshot(game) == before
    assert leftovers(tmp_path) == []


# ------------------------------------------------------------ scans


def _library(tmp_path: Path) -> tuple:
    """Two games of one library, and the records a scan finds for them."""
    first, second = make_game(tmp_path / "a"), make_game(tmp_path / "b")
    for game in (first, second):
        BackupManager.create_backup(game, APP_ID, "Sample VN")
    return first, {
        APP_ID: {"name": "Sample VN", "path": str(first), "is_installed": True},
        "900002": {"name": "Other VN", "path": str(second), "is_installed": True},
    }


def _service_with(games: dict) -> FurokuyaService:
    service = FurokuyaService()
    service.steam_scanner = MagicMock()
    service.steam_scanner.get_installed_games.return_value = games
    service.steam_scanner.get_owned_games.return_value = {}
    service.vndb_scanner.bundled_db = {
        app_id: {"is_vn": True, "has_18plus_en_patch": True, "vn_title": game["name"]} for app_id, game in games.items()
    }
    service.vndb_scanner.cache = {}
    return service


def test_a_backup_that_cannot_be_read_does_not_change_the_list_of_games(tmp_path, monkeypatch):
    first, games = _library(tmp_path)
    _deny(monkeypatch, first / ".backup")
    found = {app_id: game["status_info"] for app_id, game in listed(_service_with(games)).items()}
    assert sorted(found) == [APP_ID, "900002"]
    assert (found[APP_ID]["has_backup"], found[APP_ID]["backup_unreadable"]) == (False, True)
    assert found["900002"]["has_clean_backup"] is True and not found["900002"]["backup_unreadable"]


def test_a_swap_during_a_scan_is_waited_out(tmp_path, monkeypatch):
    """The first look comes while another process has the game folder renamed."""
    game = make_game(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    away = tmp_path / ".SampleVN.furokuya-old"
    game.rename(away)
    monkeypatch.setattr("furokuya.backup_manager.time.sleep", lambda _s: away.exists() and away.rename(game))
    assert BackupManager.backup_status(game) == (True, True, False)


def test_a_damaged_backup_is_not_offered(tmp_path):
    game = make_game(tmp_path)
    _truncate_manifest(BackupManager.create_backup(game, APP_ID, "Sample VN"))
    assert BackupManager.backup_status(game) == (False, False, False)
