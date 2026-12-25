"""A patch or restore leaves the permissions of the game as they were, and takes none that are unsafe."""

import os
import shutil
import stat
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from tests._games import APP_ID, apply, leftovers, make_game, make_patch, steam_restore
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.patch_execution import PatchExecutionEngine


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _act(action: str, tmp_path: Path, game: Path) -> bool:
    if action == "patch":
        patch_data = make_patch(tmp_path / "two", {"game.exe": b"PATCH-2", "data/new.dat": b"NEW", "extra/x.dat": b"X"})
        return apply(tmp_path, game, patch_data)
    if action == "restore":
        return BackupManager.restore_backup(game, lambda _line: None)
    return steam_restore(game)


ACTIONS = ["patch", "restore", "steam restore"]


@pytest.mark.parametrize("action", ACTIONS)
def test_the_folders_keep_their_permissions(tmp_path, action):
    game = make_game(tmp_path)
    (game / "shared").mkdir()
    (game / "shared" / "a.dat").write_bytes(b"A")
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"game.exe": b"PATCH-1"})) is True
    modes = {game: 0o750, game / "data": 0o555, game / "shared": 0o2775}
    for folder, mode in modes.items():
        folder.chmod(mode)
    assert _act(action, tmp_path, game) is True
    assert {folder: oct(_mode(folder)) for folder in modes} == {folder: oct(mode) for folder, mode in modes.items()}
    if action == "patch":
        assert (game / "data" / "new.dat").read_bytes() == b"NEW"
        assert _mode(game / "extra") == 0o777 & ~_umask()
    # A read-only folder does not stop the next change either.
    assert _act("restore", tmp_path, game) is True
    assert _mode(game / "data") == 0o555
    assert not (game / "data" / "new.dat").exists()
    assert leftovers(tmp_path) == []


def _umask() -> int:
    mask = os.umask(0o022)
    os.umask(mask)
    return mask


def test_a_game_folder_that_was_read_only_stays_usable_for_vnpm(tmp_path):
    game = make_game(tmp_path)
    game.chmod(0o555)
    assert apply(tmp_path, game, make_patch(tmp_path, {"game.exe": b"PATCH"})) is True
    assert _mode(game) == 0o755
    assert BackupManager.restore_backup(game) is True
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


def _zip(path: Path, members: dict) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        for name, mode in members.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | mode) << 16 if mode else 0
            archive.writestr(info, name.encode())


def _tar(path: Path, members: dict) -> None:
    with tarfile.open(path, "w") as archive:
        for name, mode in members.items():
            source = path.with_name("member")
            source.write_bytes(name.encode())
            info = archive.gettarinfo(source, name)
            info.mode = mode
            with open(source, "rb") as handle:
                archive.addfile(info, handle)
            source.unlink()


def _archive_patch(tmp_path: Path, kind: str, members: dict) -> dict:
    source = tmp_path / "patches"
    source.mkdir()
    (_zip if kind == "zip" else _tar)(source / f"patch.{kind}", members)
    actions = [{"type": "extract_archive", "source": f"patch.{kind}", "destination": "{game_dir}"}]
    return {"steam_app_id": APP_ID, "patch_source_dir": str(source), "actions": actions}


@pytest.mark.parametrize("kind, manual", [("zip", False), ("tar", False), ("tar", True)])
def test_a_launcher_from_an_archive_can_be_started(tmp_path, kind, manual):
    game = make_game(tmp_path)
    members = {"run.sh": 0o755, "loose": 0o7777, "notes.txt": 0o644, "secret.txt": 0o4666}
    patch_data = _archive_patch(tmp_path, kind, members)
    real = tarfile.TarFile.extractall

    def old_python(self, *args, **kwargs):
        if manual:
            raise TypeError("extractall() got an unexpected keyword argument 'filter'")
        return real(self, *args, **kwargs)

    with patch.object(tarfile.TarFile, "extractall", old_python):
        assert apply(tmp_path, game, patch_data) is True
    modes = {name: _mode(game / name) for name in members}
    assert modes == {"run.sh": 0o755, "loose": 0o755, "notes.txt": 0o644, "secret.txt": 0o644}


@pytest.mark.parametrize("how", ["zip", "copy_file"])
def test_a_replaced_launcher_stays_executable(tmp_path, how):
    game = make_game(tmp_path)
    (game / "game.sh").write_bytes(b"ORIGINAL")
    (game / "game.sh").chmod(0o755)
    if how == "zip":
        patch_data = _archive_patch(tmp_path, "zip", {"game.sh": 0, "other.sh": 0})
    else:
        patch_data = make_patch(tmp_path, {"game.sh": b"game.sh", "other.sh": b"other.sh"})
    assert apply(tmp_path, game, patch_data) is True
    assert (game / "game.sh").read_bytes() == b"game.sh"
    assert _mode(game / "game.sh") == 0o755
    assert _mode(game / "other.sh") == 0o644
    assert BackupManager.restore_backup(game) is True
    assert (game / "game.sh").read_bytes() == b"ORIGINAL" and _mode(game / "game.sh") == 0o755


def test_files_of_a_patch_folder_do_not_bring_write_access_for_everyone(tmp_path):
    game = make_game(tmp_path)
    patch_data = make_patch(tmp_path, {"game.exe": b"PATCH", "tool": b"TOOL"})
    source = Path(patch_data["patch_source_dir"])
    (source / "game.exe").chmod(0o666)
    (source / "tool").chmod(0o4777)
    assert apply(tmp_path, game, patch_data) is True
    assert _mode(game / "game.exe") == 0o644 and _mode(game / "tool") == 0o755
    assert _mode(source / "game.exe") == 0o666


def test_the_live_game_keeps_its_permissions_when_the_patch_stops(tmp_path):
    game = make_game(tmp_path)
    (game / "game.exe").chmod(0o666)
    (game / "data").chmod(0o555)
    patch_data = make_patch(tmp_path, {"game.exe": b"PATCH"})
    with patch.object(BackupManager, "commit_directory_swap", side_effect=OSError("stopped")):
        with pytest.raises(OSError):
            apply(tmp_path, game, patch_data)
    assert _mode(game / "game.exe") == 0o666 and _mode(game / "data") == 0o555


@pytest.mark.parametrize("action", ACTIONS)
def test_a_drive_without_permissions_is_no_reason_to_stop(tmp_path, action):
    game = make_game(tmp_path)
    assert apply(tmp_path, game, make_patch(tmp_path / "one", {"game.exe": b"PATCH-1"})) is True
    (game / "data").chmod(0o750)
    real = os.chmod

    def refuse(path, mode, **kwargs):
        if str(game.parent) in str(path) and ".vnpm-stage-" in str(path):
            raise PermissionError(1, "Operation not permitted")
        real(path, mode, **kwargs)

    with patch("os.chmod", refuse), patch.object(shutil, "copystat", lambda *_a, **_k: None):
        assert _act(action, tmp_path, game) is True


def test_a_file_that_was_not_replaced_keeps_its_permissions(tmp_path):
    """The stage shares unchanged files with the live game, so a change there would change both."""
    game = make_game(tmp_path)
    stage = tmp_path / "stage"
    BackupManager._clone_tree(game, stage)
    (game / "game.exe").chmod(0o666)
    PatchExecutionEngine._set_installed_modes(game, stage, {"game.exe", "missing.dat"})
    assert _mode(game / "game.exe") == 0o666
