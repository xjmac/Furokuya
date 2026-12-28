"""A light backup: only the originals of what the patches replace or delete, used up by a restore."""

import errno
import json
from unittest.mock import patch

import pytest

from tests._games import (
    game_record, leftovers, make_game, make_patch, make_steam_game, snapshot, steam_restore, write_app_manifest,
)
from furokuya import patch_execution
from furokuya.backup_manager import BackupManager
from furokuya.exceptions import BackupBuildMismatchError, BackupError, NotEnoughSpaceError
from furokuya.patch_execution import PatchExecutionEngine
from furokuya.steam_scanner import SteamScanner

PATCH = {"game.exe": b"PATCHED", "extra/new.xp3": b"NEW"}


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources")


def run(game, patch_data, backup="light", logs=None, **options):
    settings = type("Settings", (), {"config": {"mode": "local"}})()
    return PatchExecutionEngine.apply_patch(
        game_record(game), patch_data, settings, (logs if logs is not None else []).append, backup=backup, **options
    )


def the_backup(game):
    folder, manifest = BackupManager.get_latest_backup(game)
    assert BackupManager.is_light(manifest)
    return folder, manifest


def test_it_holds_only_what_the_patch_replaced_and_brings_the_game_back(tmp_path):
    game = make_game(tmp_path)
    (game / "empty").mkdir()
    original = snapshot(game)
    inode = (game / "game.exe").stat().st_ino
    run(game, make_patch(tmp_path, PATCH))
    folder, manifest = the_backup(game)
    assert snapshot(folder / "files") == {"game.exe": ("file", b"ORIGINAL-EXE")}
    assert manifest["added_files"] == ["extra/new.xp3"] and BackupManager.has_clean_backup(game)
    assert (folder / "files" / "game.exe").stat().st_ino == inode  # no copy, so it took no new space
    BackupManager.restore_backup(game)
    assert snapshot(game) == original  # and no backup, no record
    assert leftovers(tmp_path) == []


def test_a_patch_that_only_adds_files_can_be_undone(tmp_path):
    game = make_game(tmp_path)
    original = snapshot(game)
    run(game, make_patch(tmp_path, {"extra/new.xp3": b"NEW"}))
    assert the_backup(game)[1]["files"] == {}
    BackupManager.restore_backup(game)
    assert snapshot(game) == original


def test_a_second_patch_adds_its_originals_to_the_same_backup(tmp_path):
    game = make_game(tmp_path)
    original = snapshot(game)
    run(game, make_patch(tmp_path / "1", PATCH))
    first, _manifest = the_backup(game)
    run(game, make_patch(tmp_path / "2", {
        "game.exe": b"AGAIN", "extra/new.xp3": b"NEWER", "data/script.dat": b"SECOND", "more.xp3": b"M",
    }), backup="none")  # one that is there stays in use whatever the answer
    folder, _manifest = the_backup(game)
    assert folder == first
    assert {rel: entry[1] for rel, entry in snapshot(folder / "files").items() if entry[0] == "file"} == {
        "game.exe": b"ORIGINAL-EXE", "data/script.dat": b"ORIGINAL-SCRIPT",
    }
    BackupManager.restore_backup(game)
    assert snapshot(game) == original


def test_saves_and_the_users_own_files_stay_as_they_are(tmp_path):
    game = make_game(tmp_path)
    (game / "savedata").mkdir()
    (game / "savedata" / "slot1.sav").write_bytes(b"OLD")
    run(game, make_patch(tmp_path, PATCH))
    mine = {"savedata/slot1.sav": b"NEW SAVE", "extra/mine.txt": b"MINE", "data/script.dat": b"CHANGED BY ME"}
    for rel, payload in mine.items():
        (game / rel).write_bytes(payload)
    BackupManager.restore_backup(game)
    assert {rel: (game / rel).read_bytes() for rel in mine} == mine
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE" and not (game / "extra" / "new.xp3").exists()


def test_a_patch_file_written_through_a_link_can_be_undone(tmp_path):
    game = make_game(tmp_path)
    (game / "start.exe").symlink_to("game.exe")
    (game / "speech").symlink_to("data", target_is_directory=True)
    original = snapshot(game)
    run(game, make_patch(tmp_path, {"start.exe": b"PATCHED", "speech/script.dat": b"PATCHED", "speech/new.dat": b"N"}))
    assert set(the_backup(game)[1]["files"]) == {"game.exe", "data/script.dat"}
    BackupManager.restore_backup(game)
    assert snapshot(game) == original


def test_what_an_installer_changed_deleted_or_replaced_comes_back(tmp_path):
    game = make_game(tmp_path)
    (game / "start.exe").symlink_to("game.exe")
    (game / "voice").mkdir()
    (game / "voice" / "a.ogg").write_bytes(b"A")
    original = snapshot(game)
    proton = tmp_path / "steamapps" / "common" / "Proton 9.0" / "proton"
    proton.parent.mkdir(parents=True)
    proton.write_text(
        '#!/bin/sh\ncd "$3"\nprintf MORE >> game.exe\nrm start.exe data/script.dat\nprintf X > start.exe\n'
        'rm -r voice\nprintf V > voice\n'
    )
    proton.chmod(0o755)
    data = make_patch(tmp_path, {"setup.exe": b"MZ"}, [
        {"type": "run_proton_executable", "source": "setup.exe", "args": ["{game_dir}"]},
    ])
    record = {**game_record(game), "library_path": str(tmp_path)}
    with patch.object(SteamScanner, "get_steam_root", return_value=tmp_path), \
         patch("tests.test_light_backup.game_record", lambda _game: record):
        run(game, data)
    assert (game / "start.exe").read_bytes() == b"X" and (game / "voice").is_file()
    _folder, manifest = the_backup(game)
    assert set(manifest["files"]) == {"game.exe", "data/script.dat", "voice/a.ogg"}
    assert manifest["links"] == {"start.exe": "game.exe"}
    BackupManager.restore_backup(game)
    assert snapshot(game) == original


def test_what_a_patch_deleted_or_replaced_is_found_by_comparing(tmp_path):
    game = make_game(tmp_path)
    (game / "savedata").mkdir()
    (game / "savedata" / "slot1.sav").write_bytes(b"SAVE")
    baseline = BackupManager.fingerprint_tree(game)
    stage = make_game(tmp_path / "stage")  # without the save
    (stage / "data" / "script.dat").unlink()
    assert BackupManager.files_lost(stage, baseline, {"game.exe"}) == {"game.exe", "data/script.dat"}


def test_a_failed_patch_leaves_no_backup(tmp_path):
    game = make_game(tmp_path)
    before = snapshot(game)
    patch_data = make_patch(tmp_path, PATCH)
    patch_data["actions"].append({"type": "copy_file", "source": "missing.dat", "destination": "{game_dir}"})
    with pytest.raises(Exception):
        run(game, patch_data)
    assert snapshot(game) == before and leftovers(tmp_path) == []


def test_a_damaged_one_is_not_used(tmp_path):
    game = make_game(tmp_path)
    run(game, make_patch(tmp_path, PATCH))
    folder, _manifest = the_backup(game)
    (folder / "files" / "game.exe").write_bytes(b"BROKEN")
    before = snapshot(game)
    with pytest.raises(BackupError):
        BackupManager.restore_backup(game)
    assert snapshot(game) == before and leftovers(tmp_path) == []


def test_a_game_with_a_patch_in_it_gets_none(tmp_path):
    game = make_game(tmp_path)
    run(game, make_patch(tmp_path / "1", PATCH), backup="none")
    logs = []
    run(game, make_patch(tmp_path / "2", {"data/script.dat": b"SECOND"}), logs=logs)
    assert not (game / ".backup").exists()
    assert any("its original files cannot be saved any more" in line for line in logs)


def test_it_never_goes_over_a_newer_version(tmp_path):
    game = make_steam_game(tmp_path)
    run(game, make_patch(tmp_path, PATCH))
    write_app_manifest(game, build="222")
    before = snapshot(game)
    for anyway in (False, True):
        with pytest.raises(BackupBuildMismatchError) as refused:
            BackupManager.restore_backup(game, allow_build_mismatch=anyway)
        assert not refused.value.can_overrule and "anyway" not in str(refused.value)
    assert snapshot(game) == before


def test_restore_via_steam_deletes_it_and_moves_no_file_of_the_game(tmp_path):
    game = make_steam_game(tmp_path)
    run(game, make_patch(tmp_path, PATCH))
    assert steam_restore(game)
    assert (game / "data" / "script.dat").read_bytes() == b"ORIGINAL-SCRIPT"
    assert not (game / ".backup").exists() and not (game / "extra" / "new.xp3").exists()


@pytest.mark.parametrize("backup", ["none", "light", "full"])
def test_one_that_was_left_over_is_set_aside_with_its_reason(tmp_path, backup):
    game = make_game(tmp_path)
    run(game, make_patch(tmp_path, PATCH))
    old, _manifest = the_backup(game)
    manifest = json.loads((old / "manifest.json").read_text())
    manifest["timestamp"] = 1
    (old / "manifest.json").write_text(json.dumps(manifest))
    (game / ".patch_applied.json").unlink()
    logs = []
    run(game, make_patch(tmp_path, PATCH), backup, logs)
    assert len(list((game / ".furokuya-moved-aside").rglob("manifest.json"))) == 1
    assert any("left over from an earlier patch" in line for line in logs)


def no_hardlinks():
    return patch("os.link", side_effect=OSError(errno.EPERM, "Operation not permitted"))


def test_a_drive_without_hardlinks_gets_copies_if_they_fit(tmp_path, monkeypatch):
    game = make_game(tmp_path)
    original = snapshot(game)
    with no_hardlinks():
        run(game, make_patch(tmp_path, PATCH))
        BackupManager.restore_backup(game)
    assert snapshot(game) == original
    monkeypatch.setattr("shutil.disk_usage", lambda _path: _Full())
    with no_hardlinks(), pytest.raises(NotEnoughSpaceError):
        run(game, make_patch(tmp_path, PATCH))
    assert snapshot(game) == original


class _Full:
    total, used, free = 100, 100, 0
