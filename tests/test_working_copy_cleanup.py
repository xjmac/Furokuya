"""The working copy of a patch is deleted, also when the patch holds read-only folders."""

import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

from tests._games import apply, make_game, make_patch
from tests.test_apply_source_staging import _FakeShare, _smb_apply
from vnpatchmanager.patch_execution import PatchExecutionEngine

WHOLE = [{"type": "copy_file", "source": ".", "destination": "{game_dir}/"}]


@pytest.fixture(autouse=True)
def writable_again(tmp_path):
    """pytest has to be able to delete its folders."""
    yield
    for root, dirs, _files in os.walk(tmp_path):
        for name in dirs:
            if not os.path.islink(os.path.join(root, name)):
                os.chmod(os.path.join(root, name), 0o755)


def lock(*paths: Path) -> None:
    for path in paths:
        path.chmod(0o555 if path.is_dir() else 0o444)


def cache(tmp_path: Path) -> list:
    return list((tmp_path / "cache" / "patch-sources").iterdir())


@pytest.mark.parametrize("smb", [False, True])
def test_a_patch_with_read_only_folders_leaves_nothing_in_the_cache(tmp_path, smb):
    game = make_game(tmp_path)
    data = make_patch(tmp_path, {"files/sub/a.txt": b"a"}, WHOLE)
    src = Path(data["patch_source_dir"])
    lock(src / "files" / "sub" / "a.txt", src / "files" / "sub", src / "files")
    if smb:  # copytree of smbclient copies the modes of folders as well
        assert _smb_apply(tmp_path, _FakeShare(src), game, WHOLE) is True
    else:
        assert apply(tmp_path, game, data) is True
    assert cache(tmp_path) == []
    assert (game / "files" / "sub" / "a.txt").stat().st_mode & stat.S_IWUSR  # the game may change it


@pytest.mark.skipif(shutil.which("7z") is None, reason="7z is not installed")
def test_an_archive_with_read_only_folders_leaves_nothing_in_the_cache(tmp_path):
    game = make_game(tmp_path)
    packed = tmp_path / "packed"
    (packed / "locked").mkdir(parents=True)
    (packed / "locked" / "a.txt").write_text("a")
    lock(packed / "locked")
    data = make_patch(tmp_path, {"x": b"x"}, [
        {"type": "extract_archive", "source": "a.7z", "destination": "{game_dir}/"},
    ])
    subprocess.run(["7z", "a", str(Path(data["patch_source_dir"]) / "a.7z"), "."], cwd=packed, check=True,
                   capture_output=True)
    assert apply(tmp_path, game, data) is True
    assert (game / "locked" / "a.txt").read_text() == "a"
    assert cache(tmp_path) == []


def test_old_copies_with_read_only_folders_are_swept_without_following_links(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    lock(outside / "keep.txt", outside)
    root = tmp_path / "patch-sources"
    job = root / "vnpatch_1_x"
    (job / "source" / "sub").mkdir(parents=True)
    (job / "source" / "sub" / "a.txt").write_text("a")
    (job / "source" / "sub" / "link").symlink_to(outside)
    (job / "source" / "sub" / "file").symlink_to(outside / "keep.txt")
    lock(job / "source" / "sub", job / "source", job)
    old = time.time() - PatchExecutionEngine.STALE_SOURCE_COPY_SECONDS - 60
    os.utime(job, (old, old))

    PatchExecutionEngine.sweep_stale_source_copies(root)

    assert list(root.iterdir()) == []
    assert (outside / "keep.txt").read_text() == "keep"
    assert stat.S_IMODE(outside.stat().st_mode) == 0o555
    assert stat.S_IMODE((outside / "keep.txt").stat().st_mode) == 0o444


def test_a_folder_that_cannot_be_deleted_is_logged(tmp_path, monkeypatch, caplog):
    def refuse(*_args, **_kwargs):
        raise PermissionError(1, "not permitted")

    (tmp_path / "vnpatch_1_x").mkdir()
    monkeypatch.setattr(shutil, "rmtree", refuse)
    PatchExecutionEngine._remove_copy(tmp_path / "vnpatch_1_x")
    assert "Could not delete the working folder vnpatch_1_x" in caplog.text
