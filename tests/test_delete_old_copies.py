"""Copies Furokuya made are deleted also with read-only folders in them, and what is left is named."""

import os
import shutil
import stat
from pathlib import Path

import pytest

from tests._games import apply, leftovers, make_game, make_patch, steam_restore
from furokuya.backup_manager import BackupManager
from furokuya.exceptions import BackupError, PatchExtractionError
from furokuya.types import UserNote


def _game_with_read_only_folder(tmp_path: Path) -> Path:
    game = make_game(tmp_path)
    (game / "data" / "voice").mkdir()
    (game / "data" / "voice" / "a.ogg").write_bytes(b"VOICE")
    (game / "data" / "voice").chmod(0o555)
    return game


def _patch(tmp_path, name="one", contents=b"PATCH-1"):
    return make_patch(tmp_path / name, {"game.exe": contents})


def _notes(logs):
    return [line for line in logs if isinstance(line, UserNote)]


def test_the_previous_copy_is_deleted_with_a_read_only_folder_in_it(tmp_path):
    game = _game_with_read_only_folder(tmp_path)
    assert apply(tmp_path, game, _patch(tmp_path)) is True
    assert leftovers(tmp_path) == []
    assert not (game / BackupManager.SWAP_MARKER_NAME).exists()
    # The next actions work too. They used to fail with "Permission denied".
    assert apply(tmp_path, game, _patch(tmp_path, "two", b"PATCH-2")) is True
    assert BackupManager.restore_backup(game) is True
    assert steam_restore(game) is True
    assert leftovers(tmp_path) == []
    assert (game / "data" / "voice" / "a.ogg").read_bytes() == b"VOICE"


def test_an_abandoned_stage_with_a_read_only_folder_is_deleted(tmp_path):
    game = make_game(tmp_path)
    stage = tmp_path / ".SampleVN.furokuya-stage-dead"
    (stage / "data").mkdir(parents=True)
    (stage / "data" / "a.ogg").write_bytes(b"VOICE")
    (stage / "data").chmod(0o555)
    assert BackupManager.sweep_abandoned_stages(game) == []
    assert leftovers(tmp_path) == []


def test_steam_restore_deletes_abandoned_stages(tmp_path):
    game = make_game(tmp_path)
    (tmp_path / ".SampleVN.furokuya-stage-dead").mkdir()
    assert steam_restore(game) is True
    assert leftovers(tmp_path) == []


def test_deleting_does_not_change_files_that_the_game_shares(tmp_path):
    from furokuya.tree_files import remove_tree

    old, game, outside = tmp_path / "old", tmp_path / "game", tmp_path / "outside"
    for folder in (old, game, outside):
        folder.mkdir()
    (old / "sub").mkdir()
    (old / "sub" / "shared.dat").write_bytes(b"DATA")
    (old / "sub" / "shared.dat").chmod(0o444)
    os.link(old / "sub" / "shared.dat", game / "shared.dat")
    (outside / "keep.txt").write_text("keep")
    outside.chmod(0o555)
    (old / "sub" / "link").symlink_to(outside, target_is_directory=True)
    (old / "sub").chmod(0o555)

    assert remove_tree(old) == ""

    assert stat.S_IMODE((game / "shared.dat").stat().st_mode) == 0o444
    assert stat.S_IMODE(outside.stat().st_mode) == 0o555
    assert (outside / "keep.txt").read_text() == "keep"
    outside.chmod(0o755)


def test_what_cannot_be_deleted_is_named_and_the_next_action_says_so_too(tmp_path, monkeypatch):
    game = _game_with_read_only_folder(tmp_path)
    logs = []
    with monkeypatch.context() as locked:
        # Folders stay read-only: they belong to somebody else, or the drive cannot change modes.
        locked.setattr(os, "chmod", lambda *_a, **_k: None)
        assert apply(tmp_path, game, _patch(tmp_path), logs) is True
        (note,) = _notes(logs)
        assert ".SampleVN.furokuya-old" in note and "data/voice/a.ogg: Permission denied" in note
        assert leftovers(tmp_path) == [".SampleVN.furokuya-old"]

        before = (game / "game.exe").read_bytes()
        with pytest.raises(BackupError, match="data/voice/a.ogg: Permission denied.*Nothing was changed"):
            apply(tmp_path, game, _patch(tmp_path, "two", b"PATCH-2"))
        assert (game / "game.exe").read_bytes() == before

    assert apply(tmp_path, game, _patch(tmp_path, "two", b"PATCH-2")) is True
    assert leftovers(tmp_path) == []


def test_a_failed_patch_names_a_working_copy_that_stays(tmp_path, monkeypatch):
    game = make_game(tmp_path)
    data = make_patch(tmp_path, {"game.exe": b"PATCHED"}, [
        {"type": "copy_file", "source": "game.exe", "destination": "{game_dir}/"},
        {"type": "copy_file", "source": "missing", "destination": "{game_dir}/"},
    ])
    monkeypatch.setattr(shutil, "rmtree", lambda *_a, **_k: None)
    logs = []
    with pytest.raises(PatchExtractionError, match="does not exist"):
        apply(tmp_path, game, data, logs)
    (stage,) = leftovers(tmp_path)
    assert [stage in note and "could not be deleted" in note for note in _notes(logs)] == [True]


def test_a_file_that_appears_in_an_empty_install_is_not_deleted(tmp_path, monkeypatch):
    """Steam may write into the folder right when Furokuya puts the previous copy back."""
    install = tmp_path / "SampleVN"
    install.mkdir()
    old = tmp_path / ".SampleVN.furokuya-old"
    old.mkdir()
    (old / "game.exe").write_bytes(b"full copy")

    def nothing_yet(_root):
        (install / "steam.bin").write_bytes(b"new")
        return False

    monkeypatch.setattr(BackupManager, "_tree_has_files", staticmethod(nothing_yet))
    notes = BackupManager.recover_interrupted_swap(install)
    assert (install / "steam.bin").read_bytes() == b"new"
    (kept,) = BackupManager.kept_old_tree_paths(install)
    assert (kept / "game.exe").read_bytes() == b"full copy"
    assert kept.name in notes[0] and "check your saves" in notes[0]
