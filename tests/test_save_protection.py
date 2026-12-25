"""The player's saves survive a patch that ships saves, and a restore."""

import shutil
import zipfile
from pathlib import Path

import pytest

from tests._games import apply, make_game, make_patch, snapshot, steam_restore
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.types import UserNote

MOVED = BackupManager.MOVED_ASIDE_DIR_NAME


# ------------------------------------------------------------ which files are saves

SAVES = [
    "game/saves/1-1-LT1.save",
    "game/saves/persistent",
    "savedata/data0001.bmp",  # KiriKiri writes saves as pictures
    "SaveData/slot.dat",
    "save_data/slot.dat",
    "Save Data/slot.dat",
    "save-data/slot.dat",
    "savegame/1.bin",
    "SaveGames/1.bin",
    "www/save/file1.rpgsave",
    "save/file1.rmmzsave",
    "novel_save.lsv",
    "Save01.rvdata2",
    "Save1.rvdata",
    "Save12.rxdata",
    "Save01.lsd",
    "save1.dat",
    "gloval.sav",
    "sav/slot1.dat",
    "UserData/config.dat",
    "user_data/config.dat",
    "data/slot1.sav",
    "envdata",
    "NScrflog.dat",
    "NScrllog.dat",
    "kidoku.dat",
]

NOT_SAVES = [
    "game/gui/save/slot_idle_background.png",
    "game/images/save/frame.webp",
    "data/image/config/save/button.png",
    "scenario/save/save_menu.ks",
    "game/gui/saved_overlay.png",
    "Data/Scripts.rvdata2",
    "Data/Map001.lsd",
    "data/save1.dat",  # NScripter only looks in the game folder itself
    "save.xp3",
    "autosave_help.txt",
    "game/script.rpy",
]


@pytest.mark.parametrize("path", SAVES)
def test_save_names_are_protected(path):
    assert BackupManager.is_protected_save_path(path)


@pytest.mark.parametrize("path", NOT_SAVES)
def test_game_files_are_not_taken_for_saves(path):
    assert not BackupManager.is_protected_save_path(path)


def test_restore_keeps_saves_in_place_and_brings_interface_art_back(tmp_path):
    game = make_game(tmp_path)
    art = "game/gui/save/slot.png"
    (game / art).parent.mkdir(parents=True)
    (game / art).write_bytes(b"ORIGINAL-ART")
    assert apply(tmp_path, game, make_patch(tmp_path, {art: b"TRANSLATED-ART"})) is True
    saves = {
        "Save Data/slot1.dat": b"one",
        "savegame/slot2.dat": b"two",
        "Save01.rvdata2": b"three",
        "save1.dat": b"four",
        "chapter.lsv": b"five",
    }
    for rel, payload in saves.items():
        (game / rel).parent.mkdir(exist_ok=True)
        (game / rel).write_bytes(payload)

    assert BackupManager.restore_backup(game) is True

    assert {rel: (game / rel).read_bytes() for rel in saves} == saves
    assert (game / art).read_bytes() == b"ORIGINAL-ART"
    assert not (game / MOVED).exists()


# ------------------------------------------------------------ patches that ship saves

PLAYER_SAVES = ["savedata/global.dat", "game/saves/persistent", "sav/global.sav", "UserData/config.dat"]


def game_with_saves(tmp_path):
    game = make_game(tmp_path)
    for rel in PLAYER_SAVES:
        (game / rel).parent.mkdir(parents=True, exist_ok=True)
        (game / rel).write_bytes(b"the player's progress")
    return game


def patch_with_saves(tmp_path, action_type):
    files = {rel: b"the patch's save" for rel in PLAYER_SAVES + ["savedata/extra.dat"]}
    files["game.exe"] = b"PATCHED"
    if action_type == "copy_file":
        return make_patch(tmp_path, files)
    if action_type == "copy folder":
        return make_patch(
            tmp_path,
            {f"payload/{rel}": payload for rel, payload in files.items()},
            [{"type": "copy_file", "source": "payload", "destination": "{game_dir}"}],
        )
    data = make_patch(
        tmp_path, {}, [{"type": "extract_archive", "source": "patch.zip", "destination": "{game_dir}"}]
    )
    archive = Path(data["patch_source_dir"]) / "patch.zip"
    archive.parent.mkdir(parents=True)
    with zipfile.ZipFile(archive, "w") as zf:
        for rel, payload in files.items():
            zf.writestr(rel, payload)
    return data


@pytest.mark.parametrize("action_type", ["copy_file", "copy folder", "extract_archive"])
def test_a_patch_never_overwrites_the_players_saves(tmp_path, action_type):
    game = game_with_saves(tmp_path)
    logs = []

    assert apply(tmp_path, game, patch_with_saves(tmp_path, action_type), logs) is True

    for rel in PLAYER_SAVES:
        assert (game / rel).read_bytes() == b"the player's progress"
    # A save the player does not have is installed, and so is the rest.
    assert (game / "savedata" / "extra.dat").read_bytes() == b"the patch's save"
    assert (game / "game.exe").read_bytes() == b"PATCHED"
    record = BackupManager.read_file_record(game)
    assert record["added"] == {"savedata/extra.dat"}
    assert record["replaced"] == {"game.exe"}
    assert any("Kept your own save files" in line and "and 1 more" in line for line in logs)

    assert BackupManager.restore_backup(game) is True
    for rel in PLAYER_SAVES:
        assert (game / rel).read_bytes() == b"the player's progress"


def test_an_installer_that_rewrites_or_removes_saves_does_not_change_them(tmp_path):
    game = game_with_saves(tmp_path)
    (game / "savedata" / "linked.dat").symlink_to("/nonexistent/card/linked.dat")
    baseline = BackupManager.fingerprint_tree(game)
    stage = tmp_path / "stage"
    BackupManager._clone_tree(game, stage, link_files=False)
    (stage / "sav" / "global.sav").unlink()
    (stage / "savedata" / "linked.dat").unlink()
    shutil.rmtree(stage / "game" / "saves")
    (stage / "game" / "saves").write_bytes(b"a file where the save folder was")
    (stage / "UserData" / "config.dat").write_bytes(b"rewritten")

    kept = PatchExecutionEngine._keep_live_saves(game, stage, baseline)

    assert sorted(kept) == [
        "UserData/config.dat", "game/saves/persistent", "sav/global.sav", "savedata/linked.dat"
    ]
    assert snapshot(stage) == snapshot(game)


def test_a_save_the_patch_shipped_and_the_player_used_is_not_deleted(tmp_path):
    game = make_game(tmp_path)
    data = make_patch(tmp_path, {"sav/global.sav": b"100% save", "savedata/slot.dat": b"slot"})
    assert apply(tmp_path, game, data) is True
    (game / "sav" / "global.sav").write_bytes(b"played on")
    (game / "savedata" / "slot.dat").write_bytes(b"played on")

    assert BackupManager.restore_backup(game) is True

    assert (game / "savedata" / "slot.dat").read_bytes() == b"played on"
    assert (game / "sav" / "global.sav").read_bytes() == b"played on"
    assert not (game / MOVED).exists()


def test_steam_restore_does_not_delete_a_save_the_patch_shipped(tmp_path):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path, {"sav/global.sav": b"100% save"})) is True
    (game / "sav" / "global.sav").write_bytes(b"played on")
    assert steam_restore(game) is True
    assert (game / "sav" / "global.sav").read_bytes() == b"played on"
    assert not (game / MOVED).exists()


def test_restore_brings_back_saves_an_older_version_let_a_patch_overwrite(tmp_path):
    game = make_game(tmp_path)
    (game / "savedata").mkdir()
    (game / "savedata" / "global.dat").write_bytes(b"the player's progress")
    (game / "savedata" / "slot.dat").write_bytes(b"slot")
    BackupManager.create_backup(game, "900001", "Sample VN")
    (game / "savedata" / "global.dat").write_bytes(b"the patch's save")
    (game / ".patch_applied.json").write_text(
        '{"added_files": [], "replaced_files": ["savedata/global.dat"], "file_list_complete": true}'
    )
    logs = []

    assert BackupManager.restore_backup(game, logs.append) is True

    assert (game / "savedata" / "global.dat").read_bytes() == b"the patch's save"
    aside = next((game / MOVED).iterdir())
    assert snapshot(aside) == {
        "savedata": ("dir",), "savedata/global.dat": ("file", b"the player's progress")
    }
    assert any(isinstance(line, UserNote) and "savedata/global.dat" in line for line in logs)
