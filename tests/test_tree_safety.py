"""Stages and backups hold the whole game, or the action stops with nothing changed."""

import json
import os
from pathlib import Path

import pytest

from tests._games import (
    APP_ID,
    apply,
    leftovers,
    make_game,
    make_patch,
    make_unreadable,
    snapshot,
    steam_restore,
    without_backup,
)
from furokuya.backup_manager import BackupManager
from furokuya.exceptions import BackupError, PatchExtractionError

# ------------------------------------------------------------ unreadable folders


def test_apply_stops_when_a_game_folder_cannot_be_read(tmp_path, monkeypatch):
    game = make_game(tmp_path)
    before = snapshot(game)
    patch_data = make_patch(tmp_path, {"patch.xp3": b"PATCH"})
    with monkeypatch.context() as broken:
        make_unreadable(broken, game / "data")
        with pytest.raises(BackupError, match="Cannot read the folder 'data'"):
            apply(tmp_path, game, patch_data)
    assert snapshot(game) == before
    assert leftovers(tmp_path) == []


def test_backup_stops_when_a_game_folder_cannot_be_read(tmp_path, monkeypatch):
    game = make_game(tmp_path)
    make_unreadable(monkeypatch, game / "data")
    with pytest.raises(BackupError, match="Cannot read the folder 'data'"):
        BackupManager.create_backup(game, APP_ID, "Sample VN", backup_parent=tmp_path / "stage")


def test_restore_stops_when_a_live_folder_cannot_be_read(tmp_path, monkeypatch):
    game = make_game(tmp_path)
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    (game / "savedata").mkdir()
    (game / "savedata" / "slot1.dat").write_bytes(b"progress")
    before = snapshot(game)
    with monkeypatch.context() as broken:
        make_unreadable(broken, game / "savedata")
        with pytest.raises(BackupError, match="Cannot read the folder 'savedata'"):
            BackupManager.restore_backup(game)
    assert snapshot(game) == before
    assert leftovers(tmp_path) == []


def test_steam_restore_stops_when_a_live_folder_cannot_be_read(tmp_path, monkeypatch):
    game = make_game(tmp_path)
    before = snapshot(game)
    with monkeypatch.context() as broken:
        make_unreadable(broken, game / "data")
        with pytest.raises(BackupError, match="Cannot read the folder 'data'"):
            steam_restore(game)
    assert snapshot(game) == before
    assert leftovers(tmp_path) == []


def test_recovery_does_not_take_an_unreadable_install_for_an_empty_one(tmp_path, monkeypatch):
    install = tmp_path / "SampleVN"
    (install / "data").mkdir(parents=True)
    (install / "data" / "live.bin").write_bytes(b"live")
    old = BackupManager._old_tree_path(install)
    old.mkdir()
    (old / "game.exe").write_bytes(b"previous")
    with monkeypatch.context() as broken:
        make_unreadable(broken, install / "data")
        BackupManager.recover_interrupted_swap(install)
    assert (install / "data" / "live.bin").read_bytes() == b"live"
    assert (BackupManager.kept_old_tree_paths(install)[0] / "game.exe").read_bytes() == b"previous"


# ------------------------------------------------------------ installs reached through a link


def linked_game(tmp_path: Path) -> tuple[Path, Path]:
    """A game on another drive, linked into the Steam library. Returns (link, real folder)."""
    drive = tmp_path / "other-drive"
    drive.mkdir()
    real = make_game(drive)
    common = tmp_path / "Library" / "steamapps" / "common"
    common.mkdir(parents=True)
    (common.parent / f"appmanifest_{APP_ID}.acf").write_text(
        f'"AppState"\n{{\n\t"appid"\t\t"{APP_ID}"\n\t"installdir"\t\t"SampleVN"\n\t"buildid"\t\t"111"\n}}\n'
    )
    link = common / "SampleVN"
    link.symlink_to(real, target_is_directory=True)
    return link, real


def test_apply_and_restore_work_on_an_install_reached_through_a_link(tmp_path):
    link, real = linked_game(tmp_path)
    before = snapshot(real)
    patch_data = make_patch(tmp_path, {"data/script.dat": b"TRANSLATED", "patch.xp3": b"PATCH"})

    assert apply(tmp_path, link, patch_data) is True

    # The link is still the same link and the whole game is still behind it.
    assert link.is_symlink() and os.readlink(link) == str(real)
    assert (real / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    assert (real / "data" / "script.dat").read_bytes() == b"TRANSLATED"
    _, manifest = BackupManager.get_latest_backup(link)
    assert sorted(manifest["files"]) == ["data/script.dat", "game.exe"]
    assert manifest[BackupManager.BUILD_ID_KEY] == "111"

    assert BackupManager.restore_backup(link) is True
    assert link.is_symlink()
    restored = {rel: entry for rel, entry in snapshot(real).items() if not rel.startswith(".backup")}
    assert restored == before
    assert leftovers(real.parent) == [] and leftovers(link.parent) == []


def test_steam_restore_works_on_an_install_reached_through_a_link(tmp_path):
    link, real = linked_game(tmp_path)
    (real / ".patch_applied.json").write_text('{"added_files": ["patch.xp3"], "replaced_files": []}')
    (real / "patch.xp3").write_bytes(b"PATCH")
    assert steam_restore(link) is True
    assert link.is_symlink()
    assert (real / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    assert not (real / "patch.xp3").exists()


def test_clone_tree_raises_when_it_would_copy_nothing(tmp_path):
    game = make_game(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(game, target_is_directory=True)
    stage = tmp_path / "stage"
    stage.mkdir()
    with pytest.raises(BackupError, match="nothing was copied"):
        BackupManager._clone_tree(link, stage)
    with pytest.raises(BackupError, match="does not exist"):
        BackupManager._clone_tree(tmp_path / "missing", stage)


def test_swap_refuses_a_linked_install(tmp_path):
    link, real = linked_game(tmp_path)
    stage = tmp_path / "stage"
    stage.mkdir()
    with pytest.raises(BackupError, match="is a link"):
        BackupManager.commit_directory_swap(stage, link)
    assert link.is_symlink()
    assert (real / "game.exe").exists()


# ------------------------------------------------------------ long file names


def test_the_longest_file_name_can_be_backed_up_patched_and_restored(tmp_path):
    game = make_game(tmp_path)
    long_name = "音" * 83 + ".ks"  # 252 bytes of the 255 a name may have
    (game / long_name).write_bytes(b"ORIGINAL")
    patch_data = make_patch(tmp_path, {long_name: b"TRANSLATED"})
    assert apply(tmp_path, game, patch_data) is True
    assert (game / long_name).read_bytes() == b"TRANSLATED"
    assert BackupManager.restore_backup(game) is True
    assert (game / long_name).read_bytes() == b"ORIGINAL"
    assert not list(game.rglob("*.furokuya-partial"))


# ------------------------------------------------------------ a patch file named like a folder


def test_a_patch_file_named_like_a_game_folder_does_not_delete_the_folder(tmp_path):
    game = make_game(tmp_path)
    before = snapshot(game)
    patch_data = make_patch(
        tmp_path,
        {"payload/data": b"a file, not a folder"},
        [{"type": "copy_file", "source": "payload", "destination": "{game_dir}"}],
    )
    with pytest.raises(BackupError, match="'data' has the same name as a game folder"):
        apply(tmp_path, game, patch_data)
    assert snapshot(game) == before
    assert leftovers(tmp_path) == []


def test_a_patch_file_may_take_the_place_of_an_empty_folder(tmp_path):
    game = make_game(tmp_path)
    (game / "movie").mkdir()
    patch_data = make_patch(
        tmp_path,
        {"payload/movie": b"movie file"},
        [{"type": "copy_file", "source": "payload", "destination": "{game_dir}"}],
    )
    assert apply(tmp_path, game, patch_data) is True
    assert (game / "movie").read_bytes() == b"movie file"


# ------------------------------------------------------------ unusual file names


ODD_NAMES = ["voice\\line1.ogg", " leading.txt", "trailing.txt ", "C:x", "c:\\temp\\log.txt", " "]


def test_files_with_unusual_names_come_back_on_restore(tmp_path):
    game = make_game(tmp_path)
    for name in ODD_NAMES:
        (game / name).write_bytes(b"ORIGINAL " + name.encode())
    (game / "data " / "sub").mkdir(parents=True)
    (game / "data " / "sub" / "a.txt").write_bytes(b"ORIGINAL")
    before = snapshot(game)
    patch_data = make_patch(tmp_path, {"game.exe": b"PATCHED"})
    assert apply(tmp_path, game, patch_data) is True

    assert BackupManager.restore_backup(game) is True

    restored = {rel: entry for rel, entry in snapshot(game).items() if not rel.startswith(".backup")}
    assert restored == before


def test_a_name_that_could_not_be_restored_is_refused_when_the_backup_is_made(tmp_path):
    game = make_game(tmp_path)
    (game / "C:").mkdir()
    (game / "C:" / "log.txt").write_bytes(b"log")
    before = snapshot(game)
    with pytest.raises(BackupError, match="could not put back"):
        apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"}))
    assert snapshot(game) == before


# ------------------------------------------------------------ empty and damaged backups


def test_an_install_without_game_files_is_not_backed_up_or_patched(tmp_path):
    game = tmp_path / "SampleVN"
    (game / "empty").mkdir(parents=True)
    (game / ".patch_applied.json").write_text("{}")
    with pytest.raises(BackupError, match="nothing to back up"):
        BackupManager.create_backup(game, APP_ID, "Sample VN")
    assert not (game / ".backup").exists()
    with pytest.raises(BackupError, match="nothing to back up"):
        apply(tmp_path, game, make_patch(tmp_path, {"patch.xp3": b"PATCH"}))
    assert not (game / "patch.xp3").exists()


@pytest.mark.parametrize(
    "files, message",
    [
        ({}, "holds no files"),
        (None, "damaged"),
        (["game.exe"], "damaged"),
        ({"game.exe": None}, "damaged"),
        ({"game.exe": {"size": 12}}, "damaged"),
    ],
)
def test_restore_refuses_a_backup_with_an_empty_or_damaged_file_list(tmp_path, files, message):
    game = make_game(tmp_path)
    backup = BackupManager.create_backup(game, APP_ID, "Sample VN")
    manifest = json.loads((backup / "manifest.json").read_text())
    if files is None:
        del manifest["files"]
    else:
        manifest["files"] = files
    (backup / "manifest.json").write_text(json.dumps(manifest))
    before = snapshot(game)

    with pytest.raises(BackupError, match=message):
        BackupManager.restore_backup(game)

    assert snapshot(game) == before
    assert leftovers(tmp_path) == []


# ------------------------------------------------------------ links and empty folders


def game_with_links(tmp_path: Path) -> Path:
    game = make_game(tmp_path)
    shared = tmp_path / "shared-voices"
    shared.mkdir()
    (shared / "voice.pak").write_bytes(b"SHARED")
    (game / "voices").symlink_to(shared, target_is_directory=True)  # link to a folder outside
    (game / "engine.dll").symlink_to("game.exe")  # link to a file inside
    (game / "data" / "missing.cfg").symlink_to("/nonexistent/missing.cfg")  # dangling link
    (game / "movie").mkdir()  # empty folder
    (game / "data" / "cache" / "tmp").mkdir(parents=True)
    return game


def test_links_and_empty_folders_survive_a_patch_and_a_restore(tmp_path):
    game = game_with_links(tmp_path)
    before = snapshot(game)
    # The patch puts plain files where the game had a link and an empty folder.
    patch_data = make_patch(
        tmp_path,
        {"payload/engine.dll": b"PATCHED-DLL", "payload/movie/op.mpg": b"MOVIE", "payload/game.exe": b"PATCHED"},
        [{"type": "copy_file", "source": "payload", "destination": "{game_dir}"}],
    )
    assert apply(tmp_path, game, patch_data) is True
    assert (game / "engine.dll").read_bytes() == b"PATCHED-DLL"
    assert (game / "voices").is_symlink()

    assert BackupManager.restore_backup(game) is True

    assert without_backup(snapshot(game)) == before
    assert (tmp_path / "shared-voices" / "voice.pak").read_bytes() == b"SHARED"


def test_steam_restore_leaves_the_games_own_links_in_place(tmp_path):
    game = game_with_links(tmp_path)
    before = snapshot(game)
    assert apply(tmp_path, game, make_patch(tmp_path, {"patch.xp3": b"PATCH"})) is True
    assert steam_restore(game) is True
    assert without_backup(snapshot(game)) == before


def make_older_backup(game: Path) -> Path:
    """A backup as older Furokuya versions wrote it: no links or empty folders listed,
    linked files stored as plain copies."""
    backup = BackupManager.create_backup(game, APP_ID, "Sample VN")
    manifest = json.loads((backup / "manifest.json").read_text())
    links = manifest.pop("links")
    manifest.pop("empty_dirs")
    for rel in links:
        target = game / rel
        if target.is_file():
            (backup / "files" / rel).parent.mkdir(parents=True, exist_ok=True)
            (backup / "files" / rel).write_bytes(target.read_bytes())
            manifest["files"][rel] = {
                "sha256": BackupManager.compute_sha256(target), "size": target.stat().st_size
            }
    (backup / "manifest.json").write_text(json.dumps(manifest))
    return backup


def test_an_older_backup_restores_without_moving_folder_links_aside(tmp_path):
    game = game_with_links(tmp_path)
    make_older_backup(game)
    (game / "game.exe").write_bytes(b"PATCHED")
    (game / "patch.xp3").write_bytes(b"PATCH")
    (game / ".patch_applied.json").write_text(
        '{"added_files": ["patch.xp3"], "replaced_files": ["game.exe"], "file_list_complete": true}'
    )

    assert BackupManager.restore_backup(game) is True

    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    assert not (game / "patch.xp3").exists()
    assert (game / "voices").is_symlink()
    assert (game / "data" / "missing.cfg").is_symlink()
    assert (game / "movie").is_dir()
    assert not (game / ".furokuya-moved-aside").exists()


def test_steam_restore_with_an_older_backup_leaves_folder_links_in_place(tmp_path):
    game = game_with_links(tmp_path)
    make_older_backup(game)
    (game / ".patch_applied.json").write_text(
        '{"added_files": [], "replaced_files": [], "file_list_complete": true}'
    )
    assert steam_restore(game) is True
    assert (game / "voices").is_symlink()
    assert not (game / ".furokuya-moved-aside").exists()


# ------------------------------------------------------------ the live install before the swap


def test_a_second_patch_that_fails_at_the_swap_leaves_the_live_record_alone(tmp_path, monkeypatch):
    # The staged .patch_applied.json is a hardlink of the live one.
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"first.xp3": b"ONE"})) is True
    before = snapshot(game)

    def refuse(_stage, _install, _last_check):
        raise OSError("disk error")

    monkeypatch.setattr(BackupManager, "commit_directory_swap", staticmethod(refuse))
    with pytest.raises(OSError, match="disk error"):
        apply(tmp_path, game, make_patch(tmp_path / "two", {"second.xp3": b"TWO"}))

    assert snapshot(game) == before
    assert BackupManager.read_file_record(game)["added"] == {"first.xp3"}


# ------------------------------------------------------------ an install below a folder named .backup


def test_an_install_below_a_backup_folder_gets_a_correct_record(tmp_path):
    game = make_game(tmp_path / ".backup")
    patch_data = make_patch(tmp_path, {"game.exe": b"PATCHED", "patch.xp3": b"PATCH"})
    assert apply(tmp_path, game, patch_data) is True
    record = BackupManager.read_file_record(game)
    assert (record["added"], record["replaced"]) == ({"patch.xp3"}, {"game.exe"})


def test_an_install_below_a_backup_folder_is_checked_for_changes(tmp_path, monkeypatch):
    game = make_game(tmp_path / ".backup")
    real_replace = BackupManager.replace_stage_backup

    def save_meanwhile(*args, **kwargs):
        real_replace(*args, **kwargs)
        (game / "savedata").mkdir()
        (game / "savedata" / "slot.dat").write_bytes(b"progress")

    monkeypatch.setattr(BackupManager, "replace_stage_backup", staticmethod(save_meanwhile))
    with pytest.raises(PatchExtractionError, match="The game folder changed while Furokuya was preparing its new copy.*Nothing was changed by Furokuya"):
        apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCHED"}))
    assert (game / "savedata" / "slot.dat").read_bytes() == b"progress"
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"
