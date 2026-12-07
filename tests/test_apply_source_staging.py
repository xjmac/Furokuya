"""Apply copies and hashes only the patch files its actions use, not the whole
patch folder, for local folders and SMB shares alike."""

import json
import os
import shutil
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager import patch_execution
from vnpatchmanager.exceptions import PatchSecurityError
from vnpatchmanager.patch_execution import (
    PatchExecutionEngine,
    _LocalPatchSource,
)

SHARE_ROOT = r"\\nas.example\VNShare\Patches"


def _game(tmp_path: Path) -> Path:
    game = tmp_path / "Library" / "steamapps" / "common" / "SampleVN"
    game.mkdir(parents=True)
    (game / "game.exe").write_bytes(b"ORIGINAL-EXE")
    return game


def _zip(path: Path, member: str, payload: bytes) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(member, payload)


def _flat_folder(root: Path) -> Path:
    """A flat folder of patch archives for several games, plus clutter."""
    root.mkdir(parents=True)
    _zip(root / "Sample VN Patch.zip", "script.dat", b"PATCHED")
    _zip(root / "Other Game Patch.zip", "other.dat", b"OTHER")
    (root / "Another Game Patch.7z").write_bytes(b"7z-bytes")
    (root / "notes").mkdir()
    (root / "notes" / "readme.txt").write_text("notes")
    return root


def _extract_action(name: str) -> dict:
    return {"type": "extract_archive", "source": name, "destination": "{game_dir}/"}


def _plan(root: Path, *actions: dict):
    return PatchExecutionEngine._plan_source_copy(list(actions), _LocalPatchSource(str(root)))


# ---------------------------------------------------------------- local apply


def test_local_apply_copies_and_hashes_only_the_used_archive(tmp_path):
    game = _game(tmp_path)
    folder = _flat_folder(tmp_path / "patches")
    copied: list = []
    real_copy2 = shutil.copy2
    real_copytree = shutil.copytree

    def spy_copy2(src, dst, *args, **kwargs):
        copied.append(Path(src).name)
        return real_copy2(src, dst, *args, **kwargs)

    def spy_copytree(src, dst, *args, **kwargs):
        copied.append(f"tree:{Path(src).name}")
        return real_copytree(src, dst, *args, **kwargs)

    patch_data = {
        "steam_app_id": "900001",
        "patch_source_dir": str(folder),
        "actions": [_extract_action("Sample VN Patch.zip")],
    }
    cm = MagicMock(config={"mode": "local"})
    with patch.object(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources"), \
            patch.object(patch_execution.shutil, "copy2", side_effect=spy_copy2), \
            patch.object(patch_execution.shutil, "copytree", side_effect=spy_copytree):
        assert PatchExecutionEngine.apply_patch(
            {"name": "Sample VN", "path": str(game), "steam_app_id": "900001"},
            patch_data,
            cm,
            lambda m: None,
        )

    assert (game / "script.dat").read_bytes() == b"PATCHED"
    meta = json.loads((game / ".patch_applied.json").read_text())
    assert set(meta["source_files"]) == {"Sample VN Patch.zip"}
    assert "Other Game Patch.zip" not in copied
    assert "Another Game Patch.7z" not in copied
    assert "tree:patches" not in copied
    assert "tree:notes" not in copied
    assert not (game / "notes").exists()


def test_local_apply_does_not_read_unrelated_files(tmp_path):
    """An unreadable file for another game no longer stops the apply."""
    game = _game(tmp_path)
    folder = _flat_folder(tmp_path / "patches")
    blocked = folder / "Other Game Patch.zip"
    blocked.chmod(0)
    try:
        patch_data = {
            "steam_app_id": "900001",
            "patch_source_dir": str(folder),
            "actions": [_extract_action("Sample VN Patch.zip")],
        }
        cm = MagicMock(config={"mode": "local"})
        with patch.object(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources"):
            assert PatchExecutionEngine.apply_patch(
                {"name": "Sample VN", "path": str(game), "steam_app_id": "900001"},
                patch_data,
                cm,
                lambda m: None,
            )
    finally:
        blocked.chmod(0o644)
    assert (game / "script.dat").read_bytes() == b"PATCHED"


# ---------------------------------------------------------------- copy plan


def test_plan_takes_the_named_file_only(tmp_path):
    folder = _flat_folder(tmp_path / "patches")
    assert _plan(folder, _extract_action("Sample VN Patch.zip")) == [("Sample VN Patch.zip", "file")]


def test_plan_takes_every_volume_of_a_split_rar_or_7z(tmp_path):
    folder = tmp_path / "patches"
    folder.mkdir()
    for name in (
        "Sample.part1.rar", "Sample.part2.rar", "Sample.r00", "Other.rar",
        "Big.7z", "Big.7z.001", "Bigger.7z", "readme.txt",
    ):
        (folder / name).write_bytes(b"x")
    assert _plan(folder, _extract_action("Sample.part1.rar")) == [
        ("Sample.part1.rar", "file"),
        ("Sample.part2.rar", "file"),
        ("Sample.r00", "file"),
    ]
    assert _plan(folder, _extract_action("Big.7z")) == [("Big.7z", "file"), ("Big.7z.001", "file")]
    # A zip has no volumes.
    (folder / "Single.zip").write_bytes(b"x")
    (folder / "Single.zip.bak").write_bytes(b"x")
    assert _plan(folder, _extract_action("Single.zip")) == [("Single.zip", "file")]


@pytest.mark.parametrize("action_type", ["extract_inno_setup", "run_proton_executable"])
def test_plan_takes_the_installers_own_folder(tmp_path, action_type):
    folder = _flat_folder(tmp_path / "patches")
    (folder / "installer").mkdir()
    (folder / "installer" / "setup.exe").write_bytes(b"MZ")
    (folder / "installer" / "setup-1.bin").write_bytes(b"bin")
    action = {"type": action_type, "source": "installer/setup.exe"}
    assert _plan(folder, action) == [("installer", "dir")]


def test_plan_takes_a_folder_subtree_and_drops_entries_inside_it(tmp_path):
    folder = _flat_folder(tmp_path / "patches")
    (folder / "data").mkdir()
    (folder / "data" / "a.bin").write_bytes(b"a")
    copy_dir = {"type": "copy_file", "source": "data", "destination": "{game_dir}/data"}
    copy_file = {"type": "copy_file", "source": "data/a.bin", "destination": "{game_dir}/a.bin"}
    assert _plan(folder, copy_file, copy_dir) == [("data", "dir")]


@pytest.mark.parametrize("source", ["", ".", "./"])
def test_plan_takes_the_whole_folder_for_a_dot_source(tmp_path, source):
    folder = _flat_folder(tmp_path / "patches")
    action = {"type": "copy_file", "source": source, "destination": "{game_dir}/"}
    other = _extract_action("Sample VN Patch.zip")
    assert _plan(folder, other, action) == [("", "dir")]


def test_plan_skips_missing_sources_and_unknown_steps(tmp_path):
    folder = _flat_folder(tmp_path / "patches")
    assert _plan(folder, _extract_action("missing.zip"), {"type": "mystery", "source": "x"}) == []


@pytest.mark.parametrize("source", ["../secret.txt", "data/../../secret.txt", "/etc/passwd"])
def test_plan_refuses_a_source_outside_the_folder(tmp_path, source):
    folder = _flat_folder(tmp_path / "patches")
    (tmp_path / "secret.txt").write_text("private")
    with pytest.raises(PatchSecurityError, match="outside the patch folder"):
        _plan(folder, {"type": "copy_file", "source": source, "destination": "{game_dir}/"})


def test_plan_refuses_a_link_that_leaves_the_folder(tmp_path):
    folder = _flat_folder(tmp_path / "patches")
    (tmp_path / "secret.txt").write_text("private")
    (folder / "link.txt").symlink_to(tmp_path / "secret.txt")
    with pytest.raises(PatchSecurityError, match="outside the patch folder"):
        _plan(folder, {"type": "copy_file", "source": "link.txt", "destination": "{game_dir}/"})


# ---------------------------------------------------------------- SMB apply


class _FakeShare:
    """smbclient calls answered from a folder under tmp_path."""

    def __init__(self, local_root: Path) -> None:
        self.local_root = local_root
        self.copied: list = []
        self.listed: list = []

    def local(self, unc: str) -> Path:
        assert unc.startswith(SHARE_ROOT), unc
        rest = unc[len(SHARE_ROOT):].lstrip("\\")
        return self.local_root / rest.replace("\\", "/") if rest else self.local_root

    def stat(self, unc, *args, **kwargs):
        return os.stat(self.local(unc))

    def listdir(self, unc, *args, **kwargs):
        self.listed.append(unc)
        return os.listdir(self.local(unc))

    def copyfile(self, src, dst, *args, **kwargs):
        self.copied.append(src)
        shutil.copyfile(self.local(src), dst)

    def copytree(self, src, dst, *args, **kwargs):
        self.copied.append(src)
        shutil.copytree(self.local(src), dst)


def _smb_apply(tmp_path: Path, share: _FakeShare, game: Path, actions: list) -> bool:
    cm = MagicMock(config={
        "mode": "smb",
        "smb_server": "nas.example",
        "smb_share": "VNShare",
        "smb_username": "vnuser",
        "smb_password": "placeholder",
    })
    patch_data = {"steam_app_id": "900001", "patch_source_dir": SHARE_ROOT, "actions": actions}
    with patch.object(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources"), \
            patch("smbclient.register_session"), \
            patch("smbclient.stat", side_effect=share.stat), \
            patch("smbclient.listdir", side_effect=share.listdir), \
            patch("smbclient.shutil.copyfile", side_effect=share.copyfile), \
            patch("smbclient.shutil.copytree", side_effect=share.copytree):
        return PatchExecutionEngine.apply_patch(
            {"name": "Sample VN", "path": str(game), "steam_app_id": "900001"},
            patch_data,
            cm,
            lambda m: None,
        )


def test_smb_apply_copies_only_the_used_archive(tmp_path):
    game = _game(tmp_path)
    share = _FakeShare(_flat_folder(tmp_path / "share"))

    assert _smb_apply(tmp_path, share, game, [_extract_action("Sample VN Patch.zip")])

    assert share.copied == [SHARE_ROOT + r"\Sample VN Patch.zip"]
    assert (game / "script.dat").read_bytes() == b"PATCHED"
    meta = json.loads((game / ".patch_applied.json").read_text())
    assert set(meta["source_files"]) == {"Sample VN Patch.zip"}


def test_smb_apply_copies_a_named_subfolder_only(tmp_path):
    game = _game(tmp_path)
    root = _flat_folder(tmp_path / "share")
    (root / "data").mkdir()
    (root / "data" / "voice.ogg").write_bytes(b"ogg")
    share = _FakeShare(root)

    action = {"type": "copy_file", "source": "data", "destination": "{game_dir}/data"}
    assert _smb_apply(tmp_path, share, game, [action])

    assert share.copied == [SHARE_ROOT + r"\data"]
    assert (game / "data" / "voice.ogg").read_bytes() == b"ogg"
    assert not (game / "notes").exists()


def test_smb_apply_with_a_dot_source_still_copies_the_folder(tmp_path):
    game = _game(tmp_path)
    root = tmp_path / "share"
    root.mkdir()
    (root / "patch.xp3").write_bytes(b"xp3")
    (root / "movie").mkdir()
    (root / "movie" / "op.mpg").write_bytes(b"mpg")
    share = _FakeShare(root)

    action = {"type": "copy_file", "source": ".", "destination": "{game_dir}/"}
    assert _smb_apply(tmp_path, share, game, [action])

    assert (game / "patch.xp3").read_bytes() == b"xp3"
    assert (game / "movie" / "op.mpg").read_bytes() == b"mpg"
