"""What Restore via Steam takes out of the game folder, and what it leaves alone."""

import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from tests._games import (
    APP_ID,
    apply,
    game_record,
    leftovers,
    make_game,
    make_patch,
    make_steam_game,
    snapshot,
    steam_restore,
    without_backup,
    write_app_manifest,
)
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.types import UserNote

MOVED = BackupManager.MOVED_ASIDE_DIR_NAME


def _moved(game: Path) -> list:
    root = game / MOVED
    return sorted(p.relative_to(root).as_posix().split("/", 1)[1] for p in root.rglob("*") if p.is_file())


# ------------------------------------------------------------ after a Steam update


@pytest.mark.parametrize("linked", [False, True])
def test_the_files_of_a_steam_update_stay(tmp_path, linked):
    game = make_steam_game(tmp_path)
    if linked:
        real = tmp_path / "Other drive" / "SampleVN"
        real.parent.mkdir()
        game.rename(real)
        game.symlink_to(real)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCH", "extra.dat": b"PATCH"})) is True
    (game / "data" / "update.dat").write_bytes(b"NEW IN 222")
    write_app_manifest(game, build="222")
    assert steam_restore(game) is True
    assert (game / "data" / "update.dat").read_bytes() == b"NEW IN 222"
    assert not (game / "extra.dat").exists()
    assert not (game / MOVED).exists()


def test_without_an_update_files_the_backup_does_not_know_are_moved(tmp_path):
    game = make_steam_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCH"})) is True
    (game / "notes.txt").write_bytes(b"MINE")
    assert steam_restore(game) is True
    assert _moved(game) == ["notes.txt"]


# ------------------------------------------------------------ a game without a record of a patch


def _archive_patch(tmp_path: Path, members: dict) -> dict:
    source = tmp_path / "patches"
    source.mkdir(exist_ok=True)
    with zipfile.ZipFile(source / "patch.zip", "w") as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    actions = [{"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}"}]
    return {"steam_app_id": APP_ID, "patch_source_dir": str(source), "actions": actions}


def _patch_of(kind: str, tmp_path: Path, files: dict) -> dict:
    if kind == "zip":
        return _archive_patch(tmp_path, files)
    if kind == "folder":
        return make_patch(tmp_path, {f"all/{rel}": payload for rel, payload in files.items()}, [
            {"type": "copy_file", "source": "all", "destination": "{game_dir}"},
        ])
    return make_patch(tmp_path, files)


KINDS = ["files", "folder", "zip"]


@pytest.mark.parametrize("backup", [False, True])
@pytest.mark.parametrize("kind", KINDS)
def test_a_game_that_was_never_patched_stays_as_it_is(tmp_path, kind, backup):
    """The patch is only known, not installed. The game has files of its own at the places it would write to."""
    game = make_game(tmp_path)
    (game / "patch.xp3").write_bytes(b"AN OFFICIAL UPDATE")
    if backup:
        BackupManager.create_backup(game, APP_ID, "Sample VN")
    before = snapshot(game)
    patch_data = _patch_of(kind, tmp_path, {"data/script.dat": b"PATCHED", "patch.xp3": b"PATCHED", "new.dat": b"NEW"})
    patch_data["actions"].append({"type": "extract_inno_setup", "source": "setup.exe", "destination": "{game_dir}"})
    logs = []
    assert steam_restore(game, patch_data, logs) is True
    assert snapshot(game) == before
    assert not any("may still be" in line for line in logs)


def test_an_original_file_stays_when_a_patch_was_copied_in_by_hand(tmp_path):
    game = make_game(tmp_path)
    (game / "patch.xp3").write_bytes(b"AN OFFICIAL UPDATE")
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    (game / "adult.xp3").write_bytes(b"BY HAND")
    patch_data = make_patch(tmp_path, {"data/script.dat": b"PATCHED", "adult.xp3": b"BY HAND"})
    assert steam_restore(game, patch_data) is True
    assert _moved(game) == ["adult.xp3"]
    assert (game / "patch.xp3").exists() and (game / "data" / "script.dat").read_bytes() == b"ORIGINAL-SCRIPT"


@pytest.mark.parametrize("build", ["111", "222"])
def test_a_patch_of_an_older_vnpm_is_cleaned_up_but_no_original(tmp_path, build):
    """Its record has no file list."""
    game = make_steam_game(tmp_path)
    (game / "patch.exe").write_bytes(b"THE PUBLISHER'S UPDATER")
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    patch_data = make_patch(tmp_path, {"data/script.dat": b"PATCHED", "data/new.dat": b"NEW", "HPatch.exe": b"TOOL"})
    for rel in ("data/script.dat", "data/new.dat", "HPatch.exe"):
        (game / rel).write_bytes(b"older version of the patch")
    (game / BackupManager.TRACKING_FILE_NAME).write_text(json.dumps({"status": "success"}))
    write_app_manifest(game, build=build)
    assert steam_restore(game, patch_data) is True
    assert _moved(game) == ["HPatch.exe", "data/new.dat"]
    # Steam repairs this one.
    assert (game / "data" / "script.dat").exists() and (game / "patch.exe").exists()


@pytest.mark.parametrize("kind", KINDS)
def test_a_patch_that_was_copied_in_by_hand_is_recognised(tmp_path, kind):
    game = make_game(tmp_path)
    files = {"data/new.dat": b"NEW", "data/more.dat": b"MORE", "savedata/slot.dat": b"SHIPPED SAVE"}
    patch_data = _patch_of(kind, tmp_path, files)
    for rel, payload in files.items():
        (game / rel).parent.mkdir(exist_ok=True)
        (game / rel).write_bytes(payload)
    (game / "savedata" / "slot.dat").write_bytes(b"MY SAVE")
    assert steam_restore(game, patch_data) is True
    assert _moved(game) == ["data/more.dat", "data/new.dat"]
    assert (game / "savedata" / "slot.dat").read_bytes() == b"MY SAVE"


@pytest.mark.parametrize("kind", KINDS)
def test_a_patch_that_only_partly_matches_is_named_and_not_moved(tmp_path, kind):
    game = make_game(tmp_path)
    (game / "data" / "new.dat").write_bytes(b"NEW")
    before = snapshot(game)
    logs = []
    patch_data = _patch_of(kind, tmp_path, {"data/new.dat": b"NEW", "data/script.dat": b"PATCHED"})
    assert steam_restore(game, patch_data, logs) is False
    assert snapshot(game) == before
    assert "data/new.dat" in logs[-1] and "script.dat" not in logs[-1]


def test_an_archive_that_makes_the_game_look_patched_is_named(tmp_path):
    game = make_game(tmp_path)
    (game / "root.pfs.040").write_bytes(b"A PATCH OR AN UPDATE")
    assert PatchExecutionEngine.get_patch_status(game) is True
    logs = []
    assert steam_restore(game, None, logs) is False
    assert (game / "root.pfs.040").exists() and "root.pfs.040" in logs[-1]


# ------------------------------------------------------------ a backup that does not hold the original game


def _unclean_backup(game: Path) -> dict:
    made = BackupManager.create_backup(game, APP_ID, "Sample VN", original=False)
    (game / ".backup" / "of the game").mkdir()
    (game / ".backup" / "of the game" / "a.txt").write_bytes(b"A")
    return snapshot(made)


def _damaged_backup(game: Path) -> dict:
    made = BackupManager.create_backup(game, APP_ID, "Sample VN")
    (made / "manifest.json").write_text((made / "manifest.json").read_text()[:100])
    (game / ".backup" / "of the game").mkdir()
    (game / ".backup" / "of the game" / "a.txt").write_bytes(b"A")
    return snapshot(made)


@pytest.mark.parametrize("make", [_unclean_backup, _damaged_backup])
def test_a_backup_of_no_use_stays_until_steam_has_started(tmp_path, make):
    game = make_game(tmp_path)
    contents = make(game)
    before = snapshot(game)
    with patch.object(PatchExecutionEngine, "_spawn_steam_validate", return_value=False):
        assert PatchExecutionEngine.restore_via_steam(game_record(game)) is False
    assert snapshot(game) == before

    seen = []

    def start(_app_id):
        seen.append(snapshot(game))
        return True

    logs = []
    with patch.object(PatchExecutionEngine, "_spawn_steam_validate", side_effect=start):
        assert PatchExecutionEngine.restore_via_steam(game_record(game), None, logs.append) is True
    assert seen == [before]
    (moved,) = (game / MOVED).glob("*/.backup/*")
    assert snapshot(moved) == contents
    assert [p.name for p in (game / ".backup").iterdir()] == ["of the game"]
    (note,) = [line for line in logs if isinstance(line, UserNote)]
    assert "did not hold the original files" in note and f"{MOVED}/{moved.parent.parent.name}" in note
    assert leftovers(tmp_path) == []


def test_a_clean_backup_stays_in_use(tmp_path):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCH"})) is True
    backup = snapshot(game / ".backup")
    assert steam_restore(game) is True
    assert snapshot(game / ".backup") == backup
    assert "game.exe" in without_backup(snapshot(game))


def test_a_backup_that_cannot_be_moved_does_not_undo_the_restore(tmp_path):
    game = make_game(tmp_path)
    _unclean_backup(game)
    before = snapshot(game)
    with patch("os.rename", side_effect=PermissionError(13, "Permission denied")):
        assert steam_restore(game) is True
    assert snapshot(game / ".backup") == {
        rel.removeprefix(".backup/"): entry for rel, entry in before.items() if rel.startswith(".backup/")
    }
