"""Restore deletes only the files a patch added; other unknown files are moved aside."""

import json
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from vnpatchmanager import patch_execution
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.patch_execution import PatchExecutionEngine

MOVED = BackupManager.MOVED_ASIDE_DIR_NAME


def _game(tmp_path: Path) -> Path:
    game = tmp_path / "SampleVN"
    (game / "data").mkdir(parents=True)
    (game / "game.exe").write_bytes(b"ORIGINAL-EXE")
    (game / "data" / "script.dat").write_bytes(b"ORIGINAL-SCRIPT")
    return game


def _source(tmp_path: Path) -> Path:
    src = tmp_path / "patches" / "sample"
    src.mkdir(parents=True)
    (src / "patch.xp3").write_bytes(b"NEW-ARCHIVE")
    (src / "script.dat").write_bytes(b"TRANSLATED-SCRIPT")
    with zipfile.ZipFile(src / "extra.zip", "w") as zf:
        zf.writestr("data/sub/patched.bin", b"nested member")
    return src


def _patch_data(src: Path) -> dict:
    return {
        "steam_app_id": "900001",
        "patch_source_dir": str(src),
        "actions": [
            {"type": "copy_file", "source": "patch.xp3", "destination": "{game_dir}/patch.xp3"},
            {"type": "copy_file", "source": "script.dat", "destination": "{game_dir}/data/script.dat"},
            {"type": "extract_archive", "source": "extra.zip", "destination": "{game_dir}"},
        ],
    }


def _apply(tmp_path: Path, game: Path, patch_data: dict) -> None:
    game_data = {"name": "Sample VN", "path": str(game), "steam_app_id": "900001"}
    cm = MagicMock(config={"mode": "local"})
    with patch.object(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources"):
        assert PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None) is True


def _tracking(game: Path) -> dict:
    return json.loads((game / ".patch_applied.json").read_text())


def _only_aside_dir(game: Path) -> Path:
    dirs = list((game / MOVED).iterdir())
    assert len(dirs) == 1
    return dirs[0]


# ------------------------------------------------------------ apply records files

def test_apply_records_added_and_replaced_files(tmp_path):
    game = _game(tmp_path)
    _apply(tmp_path, game, _patch_data(_source(tmp_path)))

    meta = _tracking(game)
    assert meta["added_files"] == ["data/sub/patched.bin", "patch.xp3"]
    assert meta["replaced_files"] == ["data/script.dat"]
    assert meta["file_list_complete"] is True
    record = BackupManager.read_file_record(game)
    assert record == {
        "added": {"data/sub/patched.bin", "patch.xp3"},
        "replaced": {"data/script.dat"},
        "complete": True,
    }


def test_second_patch_keeps_the_first_patch_list(tmp_path):
    game = _game(tmp_path)
    src = _source(tmp_path)
    _apply(tmp_path, game, _patch_data(src))
    (src / "bonus.txt").write_text("bonus")
    (src / "patch.xp3").write_bytes(b"NEWER-ARCHIVE")
    second = {
        "steam_app_id": "900001",
        "patch_source_dir": str(src),
        "actions": [
            {"type": "copy_file", "source": "bonus.txt", "destination": "{game_dir}/bonus.txt"},
            # Overwrites a file the first patch added: it stays an added file.
            {"type": "copy_file", "source": "patch.xp3", "destination": "{game_dir}/patch.xp3"},
        ],
    }
    _apply(tmp_path, game, second)

    meta = _tracking(game)
    assert meta["added_files"] == ["bonus.txt", "data/sub/patched.bin", "patch.xp3"]
    assert meta["replaced_files"] == ["data/script.dat"]
    assert meta["file_list_complete"] is True


def test_patch_over_an_unrecorded_older_patch_marks_the_list_incomplete(tmp_path):
    game = _game(tmp_path)
    (game / ".patch_applied.json").write_text('{"status": "success"}')
    _apply(tmp_path, game, _patch_data(_source(tmp_path)))

    meta = _tracking(game)
    assert meta["file_list_complete"] is False
    assert BackupManager.read_file_record(game)["complete"] is False


def test_unchanged_real_copies_are_not_recorded_as_replaced(tmp_path):
    # A Proton installer gets real copies, not hardlinks. Untouched copies keep
    # the original size and mtime and must not count as replaced.
    live = _game(tmp_path)
    baseline = PatchExecutionEngine._fingerprint_install(live)
    stage = tmp_path / "stage"
    BackupManager._clone_tree(live, stage, link_files=False)
    (stage / "game.exe").write_bytes(b"PATCHED-EXE!")  # same size, new mtime and bytes
    (stage / "new.dll").write_bytes(b"added")

    added, replaced = PatchExecutionEngine._stage_changes(live, stage, baseline)

    assert added == {"new.dll"}
    assert replaced == {"game.exe"}


def test_backup_skips_the_moved_aside_folder(tmp_path):
    game = _game(tmp_path)
    (game / MOVED / "20260101_000000").mkdir(parents=True)
    (game / MOVED / "20260101_000000" / "old.sav").write_bytes(b"old")
    bdir = BackupManager.create_backup(game, "900001", "Sample VN")
    manifest = json.loads((bdir / "manifest.json").read_text())
    assert sorted(manifest["files"]) == ["data/script.dat", "game.exe"]


# ------------------------------------------------------------ restore from backup

def test_restore_deletes_only_added_files_and_moves_user_files_aside(tmp_path):
    game = _game(tmp_path)
    _apply(tmp_path, game, _patch_data(_source(tmp_path)))
    # User data created after the patch.
    (game / "notes.txt").write_bytes(b"user file")
    (game / "sav").mkdir()
    (game / "sav" / "slot1.sav").write_bytes(b"progress")
    (game / "UserData").mkdir()
    (game / "UserData" / "system.dat").write_bytes(b"settings")
    (game / "savedata").mkdir()
    (game / "savedata" / "slot.dat").write_bytes(b"kept in place")
    logs = []

    assert BackupManager.restore_backup(game, logs.append) is True

    # Added files are gone, the replaced file is the original again.
    assert not (game / "patch.xp3").exists()
    assert not (game / "data" / "sub" / "patched.bin").exists()
    assert (game / "data" / "script.dat").read_bytes() == b"ORIGINAL-SCRIPT"
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    assert not (game / ".patch_applied.json").exists()
    # Unknown files are moved aside, never deleted. Allowlisted saves stay put.
    aside = _only_aside_dir(game)
    assert (aside / "notes.txt").read_bytes() == b"user file"
    assert (game / "sav" / "slot1.sav").read_bytes() == b"progress"
    assert (game / "UserData" / "system.dat").read_bytes() == b"settings"
    assert not (aside / "sav").exists()
    assert (game / "savedata" / "slot.dat").read_bytes() == b"kept in place"
    assert not (aside / "patch.xp3").exists()
    assert any(MOVED in line for line in logs)


def test_restore_of_an_unrecorded_patch_moves_unknown_files_aside(tmp_path):
    # Ported from the audit repro: the old restore deleted sav/slot1.sav and
    # UserData/system.dat because they were outside the save allowlist.
    game = tmp_path / "SampleVN"
    game.mkdir()
    (game / "game.exe").write_bytes(b"EXE")
    BackupManager.create_backup(game, "900001", "Sample VN")
    (game / ".patch_applied.json").write_text('{"status": "success"}')
    (game / "adult.xp3").write_bytes(b"patch from an older VNPM")
    (game / "sav").mkdir()
    (game / "sav" / "slot1.sav").write_bytes(b"progress")
    (game / "UserData").mkdir()
    (game / "UserData" / "system.dat").write_bytes(b"settings")
    (game / "savedata").mkdir()
    (game / "savedata" / "slot.dat").write_bytes(b"kept")

    assert BackupManager.restore_backup(game) is True

    aside = _only_aside_dir(game)
    assert (game / "sav" / "slot1.sav").read_bytes() == b"progress"
    assert (game / "UserData" / "system.dat").read_bytes() == b"settings"
    # Without a record the patch file is not known to be the patch's: kept aside.
    assert (aside / "adult.xp3").read_bytes() == b"patch from an older VNPM"
    assert not (game / "adult.xp3").exists()
    assert (game / "savedata" / "slot.dat").read_bytes() == b"kept"
    assert (game / "game.exe").read_bytes() == b"EXE"


def test_restore_keeps_earlier_moved_aside_folders(tmp_path):
    game = _game(tmp_path)
    BackupManager.create_backup(game, "900001", "Sample VN")
    earlier = game / MOVED / "20260101_000000"
    earlier.mkdir(parents=True)
    (earlier / "old.sav").write_bytes(b"old")
    (game / "new.txt").write_bytes(b"new")

    assert BackupManager.restore_backup(game) is True

    folders = sorted(p.name for p in (game / MOVED).iterdir())
    assert len(folders) == 2 and folders[0] == "20260101_000000"
    assert (earlier / "old.sav").read_bytes() == b"old"
    assert (game / MOVED / folders[1] / "new.txt").read_bytes() == b"new"


# ------------------------------------------------------------ restore via Steam

def _steam_restore(game: Path, patch_data, logs=None):
    order = []
    real_swap = BackupManager.commit_directory_swap

    def spawn(app_id):
        order.append("validate")
        return True

    def swap(stage, install, last_check):
        order.append("swap")
        return real_swap(stage, install, last_check)

    with patch.object(PatchExecutionEngine, "_spawn_steam_validate", side_effect=spawn), \
         patch.object(BackupManager, "commit_directory_swap", side_effect=swap):
        ok = PatchExecutionEngine.restore_via_steam(
            {"name": "Sample VN", "path": str(game), "steam_app_id": "900001"},
            patch_data,
            (logs.append if logs is not None else None),
        )
    return ok, order


def test_steam_restore_removes_recorded_files_including_nested_and_7z_output(tmp_path):
    game = tmp_path / "SampleVN"
    (game / "data" / "sub").mkdir(parents=True)
    (game / "game.exe").write_bytes(b"PATCHED-EXE")
    (game / "data" / "sub" / "patched.bin").write_bytes(b"from zip, nested")
    (game / "from7z.bin").write_bytes(b"from 7z")
    (game / "notes.txt").write_text("user file")
    (game / ".patch_applied.json").write_text(json.dumps({
        "added_files": ["data/sub/patched.bin", "from7z.bin"],
        "replaced_files": ["game.exe"],
        "file_list_complete": True,
    }))

    ok, order = _steam_restore(game, None)

    assert ok is True
    assert order == ["swap", "validate"]
    assert not (game / "data" / "sub" / "patched.bin").exists()
    assert not (game / "data" / "sub").exists()
    assert not (game / "from7z.bin").exists()
    assert not (game / ".patch_applied.json").exists()
    # Replaced files are left for Steam to repair; unrelated files stay put.
    assert (game / "game.exe").read_bytes() == b"PATCHED-EXE"
    assert (game / "notes.txt").read_text() == "user file"
    assert not (game / MOVED).exists()


def test_steam_restore_refuses_a_recorded_path_outside_the_install(tmp_path):
    game = tmp_path / "SampleVN"
    game.mkdir()
    (game / "game.exe").write_bytes(b"EXE")
    (game / ".patch_applied.json").write_text(json.dumps({"added_files": ["../outside.txt"]}))
    outside = tmp_path / "outside.txt"
    outside.write_text("not ours")
    logs = []

    ok, _order = _steam_restore(game, None, logs)

    assert ok is False
    assert outside.read_text() == "not ours"
    assert "../outside.txt" in logs[-1]


def test_steam_restore_with_recorded_list_and_clean_backup_moves_unknown_aside(tmp_path):
    game = _game(tmp_path)
    _apply(tmp_path, game, _patch_data(_source(tmp_path)))
    (game / "sav").mkdir()
    (game / "sav" / "slot1.sav").write_bytes(b"progress")
    (game / "notes.txt").write_bytes(b"user file")
    logs = []

    ok, order = _steam_restore(game, None, logs)

    assert ok is True
    assert order == ["swap", "validate"]
    assert not (game / "patch.xp3").exists()
    assert not (game / "data" / "sub" / "patched.bin").exists()
    aside = _only_aside_dir(game)
    assert (aside / "notes.txt").read_bytes() == b"user file"
    assert (game / "sav" / "slot1.sav").read_bytes() == b"progress"
    assert not (aside / "patch.xp3").exists()
    assert any(MOVED in line for line in logs)


def test_steam_restore_without_a_record_moves_guesses_aside_and_reports_leftovers(tmp_path):
    # Ported from the audit repro: a nested zip member and 7z output stayed in
    # the game folder and the restore still reported success.
    game = tmp_path / "SampleVN"
    (game / "data" / "sub").mkdir(parents=True)
    (game / "game.exe").write_bytes(b"EXE")
    (game / "patched.bin").write_bytes(b"stock file sharing the member's name")
    (game / "data" / "sub" / "patched.bin").write_bytes(b"from zip, nested")
    (game / "from7z.bin").write_bytes(b"from 7z")
    (game / ".patch_applied.json").write_text("{}")
    src = tmp_path / "patches" / "sample"
    src.mkdir(parents=True)
    with zipfile.ZipFile(src / "patch.zip", "w") as zf:
        zf.writestr("data/sub/patched.bin", b"from zip, nested")
    (src / "patch.7z").write_bytes(b"7z placeholder")
    patch_data = {
        "steam_app_id": "900001",
        "patch_source_dir": str(src),
        "actions": [
            {"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}"},
            {"type": "extract_archive", "source": "patch.7z", "destination": "{game_dir}"},
        ],
    }
    logs = []

    ok, order = _steam_restore(game, patch_data, logs)

    assert ok is False
    assert order == ["swap", "validate"]
    assert not (game / ".patch_applied.json").exists()
    # The nested member is found by its full path and moved aside, not deleted.
    assert not (game / "data" / "sub" / "patched.bin").exists()
    aside = _only_aside_dir(game)
    assert (aside / "data" / "sub" / "patched.bin").read_bytes() == b"from zip, nested"
    # A root file that only shares the member's base name is left alone.
    assert (game / "patched.bin").read_bytes() == b"stock file sharing the member's name"
    # 7z members cannot be listed here: the restore says so.
    assert (game / "from7z.bin").exists()
    assert "patch.7z" in logs[-1]
