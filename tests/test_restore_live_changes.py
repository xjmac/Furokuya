"""A restore keeps what the player did after the backup: saves, edits, their own folders."""

import json
import os
from unittest.mock import patch

import pytest

from tests._games import APP_ID, apply, leftovers, make_game, make_patch, snapshot, steam_restore
from furokuya.backup_manager import BackupManager
from furokuya.exceptions import BackupError
from furokuya.types import UserNote

MOVED = BackupManager.MOVED_ASIDE_DIR_NAME


# ------------------------------------------------------------ linked save folders


def test_restore_keeps_a_linked_save_folder(tmp_path):
    game = make_game(tmp_path)
    card = tmp_path / "sd-card" / "saves"
    card.mkdir(parents=True)
    (card / "slot1.dat").write_bytes(b"progress")
    (game / "savedata").symlink_to(card, target_is_directory=True)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"})) is True

    assert BackupManager.restore_backup(game) is True

    assert os.readlink(game / "savedata") == str(card)
    assert (game / "savedata" / "slot1.dat").read_bytes() == b"progress"
    assert not (game / MOVED).exists()


def test_restore_keeps_a_save_folder_the_player_replaced_by_a_link(tmp_path):
    # The backup lists plain save files; the folder was moved to a card later.
    game = make_game(tmp_path)
    (game / "savedata").mkdir()
    (game / "savedata" / "slot1.dat").write_bytes(b"old progress")
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    card = tmp_path / "sd-card"
    (game / "savedata").rename(card)
    (card / "slot1.dat").write_bytes(b"new progress")
    (game / "savedata").symlink_to(card, target_is_directory=True)

    assert BackupManager.restore_backup(game) is True

    assert (game / "savedata").is_symlink()
    assert (card / "slot1.dat").read_bytes() == b"new progress"


def test_restore_works_with_a_dangling_link_inside_a_save_folder(tmp_path):
    game = make_game(tmp_path)
    (game / "savedata").mkdir()
    (game / "savedata" / "slot1.dat").write_bytes(b"progress")
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    (game / "savedata" / "cloud.dat").symlink_to("/nonexistent/cloud.dat")

    assert BackupManager.restore_backup(game) is True

    assert os.readlink(game / "savedata" / "cloud.dat") == "/nonexistent/cloud.dat"
    assert (game / "savedata" / "slot1.dat").read_bytes() == b"progress"


def test_restore_keeps_an_empty_save_folder(tmp_path):
    game = make_game(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    (game / "savedata").mkdir()
    assert BackupManager.restore_backup(game) is True
    assert (game / "savedata").is_dir()


# ------------------------------------------------------------ changes during a restore


def test_a_save_written_during_a_restore_is_not_lost(tmp_path):
    game = make_game(tmp_path)
    (game / "savedata").mkdir()
    (game / "savedata" / "slot1.dat").write_bytes(b"old progress")
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"})) is True
    real_overlay = BackupManager._overlay_live_saves

    def save_while_restoring(install_dir, staging):
        real_overlay(install_dir, staging)
        (game / "savedata" / "slot1.dat").write_bytes(b"new progress")
        (game / "savedata" / "slot2.dat").write_bytes(b"another slot")

    with patch.object(BackupManager, "_overlay_live_saves", side_effect=save_while_restoring):
        with pytest.raises(BackupError, match="changed while the restore was being prepared"):
            BackupManager.restore_backup(game)

    assert (game / "savedata" / "slot1.dat").read_bytes() == b"new progress"
    assert (game / "savedata" / "slot2.dat").read_bytes() == b"another slot"
    assert (game / "game.exe").read_bytes() == b"PATCHED"
    assert leftovers(tmp_path) == []
    # Once nothing writes any more, the same restore works.
    assert BackupManager.restore_backup(game) is True
    assert (game / "savedata" / "slot1.dat").read_bytes() == b"new progress"
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


# ------------------------------------------------------------ files changed after the backup


def _aside(game):
    folders = list((game / MOVED).iterdir())
    assert len(folders) == 1
    return folders[0]


def test_restore_keeps_a_copy_of_an_original_file_the_player_changed(tmp_path):
    game = make_game(tmp_path)
    (game / "config.ini").write_bytes(b"volume=50")
    (game / "keys.cfg").write_bytes(b"default keys")
    (game / "sav").mkdir()
    (game / "sav" / "global.sav").write_bytes(b"0% read")
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"})) is True
    (game / "config.ini").write_bytes(b"volume=80")  # same size as the original
    (game / "keys.cfg").write_bytes(b"my keys")
    (game / "sav" / "global.sav").write_bytes(b"100% read")
    logs = []

    assert BackupManager.restore_backup(game, logs.append) is True

    aside = _aside(game)
    assert (aside / "config.ini").read_bytes() == b"volume=80"
    assert (aside / "keys.cfg").read_bytes() == b"my keys"
    # A save is not put back to the old state: it stays where it is.
    assert (game / "sav" / "global.sav").read_bytes() == b"100% read"
    assert not (aside / "sav").exists()
    # The file the patch replaced is not the player's: only the original is left.
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    assert not (aside / "game.exe").exists()
    assert (game / "config.ini").read_bytes() == b"volume=50"
    notes = [line for line in logs if isinstance(line, UserNote)]
    assert len(notes) == 1
    assert "config.ini, keys.cfg" in notes[0] and aside.name in notes[0]


def test_restore_without_a_patch_record_keeps_every_changed_file(tmp_path):
    # .patch_applied.json from an older Furokuya does not say what the patch changed.
    game = make_game(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    (game / ".patch_applied.json").write_text('{"status": "success"}')
    (game / "game.exe").write_bytes(b"PATCHED OR EDITED")

    assert BackupManager.restore_backup(game) is True

    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    assert (_aside(game) / "game.exe").read_bytes() == b"PATCHED OR EDITED"
    assert not (_aside(game) / "data").exists()


def test_restore_keeps_a_link_the_player_changed(tmp_path):
    game = make_game(tmp_path)
    (game / "voices").symlink_to("data", target_is_directory=True)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    (game / "voices").unlink()
    (game / "voices").symlink_to("/nonexistent/hd-voices")

    assert BackupManager.restore_backup(game) is True

    assert os.readlink(game / "voices") == "data"
    assert os.readlink(_aside(game) / "voices") == "/nonexistent/hd-voices"


def test_restore_of_an_untouched_game_moves_nothing_aside(tmp_path):
    game = make_game(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    before = snapshot(game)
    logs = []
    assert BackupManager.restore_backup(game, logs.append) is True
    assert snapshot(game) == before
    assert not [line for line in logs if isinstance(line, UserNote)]


# ------------------------------------------------------------ a .backup folder that is not Furokuya's


def game_with_its_own_backup_folder(tmp_path):
    game = make_game(tmp_path)
    own = game / ".backup"
    (own / "slots").mkdir(parents=True)
    (own / "slots" / "autosave.dat").write_bytes(b"the game's own save backup")
    (own / "slots" / "manifest.json").write_text("{}")  # not a Furokuya manifest
    (own / "index.txt").write_text("1")
    return game, snapshot(own)


def test_apply_and_restore_keep_a_backup_folder_furokuya_did_not_make(tmp_path):
    game, own = game_with_its_own_backup_folder(tmp_path)
    assert not BackupManager.has_backup(game)

    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"})) is True

    assert own.items() <= snapshot(game / ".backup").items()
    assert BackupManager.has_clean_backup(game)
    assert BackupManager.restore_backup(game) is True
    assert own.items() <= snapshot(game / ".backup").items()
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


def test_a_renamed_backup_is_still_used(tmp_path):
    game = make_game(tmp_path)
    made = BackupManager.create_backup(game, APP_ID, "Sample VN")
    made.rename(made.with_name("before the patch"))
    (game / "game.exe").write_bytes(b"PATCHED")
    assert BackupManager.has_backup(game)
    assert BackupManager.restore_backup(game) is True
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


def test_steam_restore_keeps_a_backup_folder_furokuya_did_not_make(tmp_path):
    game, own = game_with_its_own_backup_folder(tmp_path)
    # Next to it, a Furokuya backup taken while an older patch was still in place.
    made = BackupManager.create_backup(game, APP_ID, "Sample VN")
    manifest = json.loads((made / "manifest.json").read_text())
    manifest["is_clean_original"] = False
    (made / "manifest.json").write_text(json.dumps(manifest))

    assert steam_restore(game) is True

    assert snapshot(game / ".backup") == own


@pytest.mark.parametrize("kind", ["file", "link"])
def test_apply_moves_a_backup_file_or_link_out_of_the_way(tmp_path, kind):
    game = make_game(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("keep")
    if kind == "file":
        (game / ".backup").write_bytes(b"a file of the game")
    else:
        (game / ".backup").symlink_to(elsewhere, target_is_directory=True)
    logs = []

    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"}), logs) is True

    assert BackupManager.has_clean_backup(game) and not (game / ".backup").is_symlink()
    moved = _aside(game) / ".backup"
    if kind == "file":
        assert moved.read_bytes() == b"a file of the game"
    else:
        assert os.readlink(moved) == str(elsewhere)
    assert snapshot(elsewhere) == {"keep.txt": ("file", b"keep")}
    assert any(isinstance(line, UserNote) and _aside(game).name in line for line in logs)


# ------------------------------------------------------------ a second patch on top of the first


def test_a_second_patch_keeps_a_copy_of_files_the_player_changed(tmp_path):
    game = make_game(tmp_path)
    (game / "config.ini").write_bytes(b"volume=50")
    (game / "stock.dat").write_bytes(b"stock")
    first = make_patch(tmp_path / "one", {"game.exe": b"PATCH-1", "font.ttf": b"FONT-1"})
    assert apply(tmp_path, game, first) is True
    (game / "config.ini").write_bytes(b"volume=80")
    (game / "mod.dat").write_bytes(b"added by the player")
    logs = []

    second = make_patch(
        tmp_path / "two",
        {rel: b"PATCH-2" for rel in ("game.exe", "font.ttf", "config.ini", "stock.dat", "mod.dat")},
    )
    assert apply(tmp_path, game, second, logs) is True

    # Only what no backup holds and no patch installed is kept.
    kept = {rel: entry for rel, entry in snapshot(_aside(game)).items() if entry[0] == "file"}
    assert kept == {"config.ini": ("file", b"volume=80"), "mod.dat": ("file", b"added by the player")}
    notes = [line for line in logs if isinstance(line, UserNote)]
    assert len(notes) == 1 and "config.ini, mod.dat" in notes[0]
    assert (game / "config.ini").read_bytes() == b"PATCH-2"
    # The restore still goes back to the state before the first patch.
    assert BackupManager.restore_backup(game) is True
    assert (game / "config.ini").read_bytes() == b"volume=50"
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    assert (game / "stock.dat").read_bytes() == b"stock"


def test_the_same_patch_twice_keeps_no_copies(tmp_path):
    game = make_game(tmp_path)
    data = make_patch(tmp_path, {"game.exe": b"PATCH-1", "font.ttf": b"FONT-1"})
    assert apply(tmp_path, game, data) is True
    data = make_patch(tmp_path, {"game.exe": b"PATCH-2", "font.ttf": b"FONT-2"})
    assert apply(tmp_path, game, data) is True
    assert not (game / MOVED).exists()
