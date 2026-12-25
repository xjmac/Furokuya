"""The changed game is on the drive before the old copy goes: a power loss leaves one of the two complete."""

import errno
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from tests._games import apply, flushing, leftovers, make_game, make_patch, snapshot, steam_restore
from vnpatchmanager import backup_manager
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.exceptions import BackupError, PatchExtractionError
from vnpatchmanager.types import UserNote


def _patched(tmp_path: Path) -> Path:
    game = make_game(tmp_path)
    (game / "big.pak").write_bytes(b"UNCHANGED")
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"game.exe": b"PATCH-1"})) is True
    return game


def _act(action: str, tmp_path: Path, game: Path, logs: list) -> bool:
    if action == "patch":
        return apply(tmp_path, game, make_patch(tmp_path / "two", {"game.exe": b"PATCH-2"}), logs)
    if action == "restore":
        return BackupManager.restore_backup(game, logs.append)
    return steam_restore(game, logs=logs)


ACTIONS = ["patch", "restore", "steam restore"]


class _Drive:
    """Notes what is flushed, renamed and deleted, in order. ``fail`` names what cannot be flushed."""

    def __init__(self, fail=None):
        self.events: list = []
        self.fail = fail
        self._fsync, self._replace, self._rmdir = os.fsync, os.replace, os.rmdir

    def fsync(self, fd):
        path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if self.fail is not None and self.fail(path):
            raise OSError(errno.EIO, "Input/output error", str(path))
        self.events.append(("flush", path))
        self._fsync(fd)

    def replace(self, src, dst, **kwargs):
        self._replace(src, dst, **kwargs)
        self.events.append(("rename", Path(dst)))

    def __enter__(self):
        self._patches = [patch("os.fsync", self.fsync), patch("os.replace", self.replace)]
        for item in self._patches:
            item.start()
        return self

    def __exit__(self, *_exc):
        for item in self._patches:
            item.stop()


@pytest.mark.parametrize("action", ACTIONS)
def test_new_files_and_folders_are_flushed_before_the_first_rename(tmp_path, action):
    game = _patched(tmp_path)
    with _Drive() as drive:
        assert _act(action, tmp_path, game, []) is True
    first = drive.events.index(("rename", tmp_path / ".SampleVN.vnpm-old"))
    second = drive.events.index(("rename", game))
    flushed = {path for what, path in drive.events[:first] if what == "flush"}
    (stage,) = {path for path in flushed if path.name.startswith(".SampleVN.vnpm-stage-")}
    assert {stage / "data", stage / BackupManager.SWAP_MARKER_NAME} <= flushed
    if action != "steam restore":
        assert stage / "game.exe" in flushed
        (manifest,) = (game / ".backup").glob("*/manifest.json")
        assert manifest.is_file()
    # The renames are flushed too, before the old copy is deleted.
    assert ("flush", tmp_path) in drive.events[second:]


def test_unchanged_files_of_the_game_are_not_flushed(tmp_path):
    game = _patched(tmp_path)
    with _Drive() as drive:
        assert _act("patch", tmp_path, game, []) is True
    names = [path.name for what, path in drive.events if what == "flush"]
    assert "game.exe" in names and "big.pak" not in names and "script.dat" not in names


def test_on_a_drive_without_hardlinks_every_file_is_flushed(tmp_path):
    game = _patched(tmp_path)
    with patch("os.link", side_effect=OSError(errno.EPERM, "Operation not permitted")), _Drive() as drive:
        assert _act("patch", tmp_path, game, []) is True
    assert "big.pak" in [path.name for what, path in drive.events if what == "flush"]


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("what", ["a new file", "the filesystem"])
def test_a_failed_flush_stops_before_anything_is_renamed(tmp_path, monkeypatch, action, what):
    game = _patched(tmp_path)
    before = snapshot(game)
    if what == "the filesystem":
        def broken(folder):
            raise OSError(errno.EIO, "Input/output error", str(folder))

        monkeypatch.setattr("vnpatchmanager.tree_files._sync_filesystem", broken)
        drive = _Drive()
    else:
        drive = _Drive(fail=lambda path: path.name == BackupManager.SWAP_MARKER_NAME)
    with drive, pytest.raises(BackupError, match="could not store the changed game: Input/output error"):
        _act(action, tmp_path, game, [])
    assert snapshot(game) == before
    assert leftovers(tmp_path) == []


@pytest.mark.parametrize("action", ACTIONS)
def test_the_old_copy_stays_when_the_renames_cannot_be_flushed(tmp_path, action):
    game = _patched(tmp_path)
    logs = []
    with _Drive(fail=lambda path: path == tmp_path):
        assert _act(action, tmp_path, game, logs) is True
    assert leftovers(tmp_path) == [".SampleVN.vnpm-old"]
    assert (tmp_path / ".SampleVN.vnpm-old" / "big.pak").read_bytes() == b"UNCHANGED"
    assert any("previous copy was not deleted" in line for line in logs if isinstance(line, UserNote))
    # The next action knows that the swap was finished.
    assert _act("patch", tmp_path, game, []) is True
    assert leftovers(tmp_path) == []


def test_a_system_without_syncfs_flushes_each_file(tmp_path, monkeypatch):
    game = _patched(tmp_path)
    monkeypatch.setattr("vnpatchmanager.tree_files.ctypes.CDLL", lambda *_a, **_k: object())
    with _Drive() as drive:
        assert _act("patch", tmp_path, game, []) is True
    assert "game.exe" in [path.name for what, path in drive.events if what == "flush"]


def test_a_drive_that_cannot_flush_folders_is_fine(tmp_path):
    game = _patched(tmp_path)
    real_fsync = os.fsync

    def no_folders(fd):
        if os.path.isdir(f"/proc/self/fd/{fd}"):
            raise OSError(errno.EINVAL, "Invalid argument")
        real_fsync(fd)

    with patch("os.fsync", no_folders):
        assert _act("patch", tmp_path, game, []) is True
    assert leftovers(tmp_path) == []


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("save", ["new", "existing"])
def test_a_save_written_during_the_flush_is_kept(tmp_path, monkeypatch, action, save):
    """The flush can take minutes on a slow drive, long enough to start the game and save."""
    game = _patched(tmp_path)
    (game / "savedata").mkdir()
    (game / "savedata" / "slot1.dat").write_bytes(b"OLD PROGRESS")
    slot = game / "savedata" / ("slot1.dat" if save == "existing" else "slot2.dat")
    saved = []

    def save_the_game():
        # Many games write a new file and rename it over the save.
        (game / "savedata" / "slot.tmp").write_bytes(b"NEW PROGRESS")
        (game / "savedata" / "slot.tmp").rename(slot)
        saved.append(snapshot(game))

    flushing(monkeypatch, save_the_game)
    if action == "steam restore":
        logs = []
        assert _act(action, tmp_path, game, logs) is False
        assert any("modified during staging" in line for line in logs)
    else:
        with pytest.raises((BackupError, PatchExtractionError), match="changed while the restore|modified during staging"):
            _act(action, tmp_path, game, [])
    assert slot.read_bytes() == b"NEW PROGRESS"
    assert [snapshot(game)] == saved
    assert leftovers(tmp_path) == []


@pytest.mark.parametrize("action", ACTIONS)
def test_an_old_copy_that_goes_right_before_the_swap_is_no_change_of_the_game(tmp_path, monkeypatch, action):
    """The marker of the earlier swap goes with it, after the game folder was looked at."""
    game = _patched(tmp_path)
    old = tmp_path / ".SampleVN.vnpm-old"
    with _Drive(fail=lambda path: path == tmp_path):
        assert _act("patch", tmp_path, game, []) is True
    assert old.is_dir() and (game / BackupManager.SWAP_MARKER_NAME).is_file()
    real_remove = backup_manager.remove_tree
    tries = []

    def busy_at_first(folder):
        if folder == old:
            tries.append(folder)
            if len(tries) == 1:
                return "big.pak"
        return real_remove(folder)

    monkeypatch.setattr(backup_manager, "remove_tree", busy_at_first)
    assert _act(action, tmp_path, game, []) is True
    assert len(tries) > 1
    assert leftovers(tmp_path) == []
