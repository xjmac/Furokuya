"""Proton installer runs: no write-through into the live install, and a full stop on timeout.

Covers A3-H1, A3-M6 and the test gap A4-M5. The fake Proton is a real shell
script under tmp_path, so the process handling is exercised for real.
"""

import errno
import os
import shutil
import signal
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager import patch_execution
from vnpatchmanager.backup_manager import BackupManager
from vnpatchmanager.exceptions import ProtonExecutionError
from vnpatchmanager.patch_execution import PatchExecutionEngine
from vnpatchmanager.steam_scanner import SteamScanner


def _write_script(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


def _library(tmp_path: Path, proton_body: str):
    lib = tmp_path / "Library"
    game = lib / "steamapps" / "common" / "SampleVN"
    game.mkdir(parents=True)
    (game / "game.exe").write_bytes(b"ORIGINAL-EXE")
    (game / "data.xp3").write_bytes(b"ORIGINAL-DATA")
    proton = lib / "steamapps" / "common" / "Proton 9.0" / "proton"
    _write_script(proton, proton_body)
    (lib / "steamapps" / "compatdata" / "900001" / "pfx").mkdir(parents=True)
    src = tmp_path / "patches" / "sample"
    src.mkdir(parents=True)
    (src / "installer.exe").write_bytes(b"MZ")
    return lib, game, proton, src


def _apply(tmp_path: Path, lib: Path, game: Path, src: Path):
    patch_data = {
        "steam_app_id": "900001",
        "patch_source_dir": str(src),
        "actions": [
            {"type": "run_proton_executable", "source": "installer.exe", "args": ["{game_dir}"]}
        ],
    }
    game_data = {
        "name": "Sample VN",
        "path": str(game),
        "library_path": str(lib),
        "steam_app_id": "900001",
    }
    cm = MagicMock(config={"mode": "local"})
    with patch.object(patch_execution, "PATCH_SOURCE_ROOT", tmp_path / "cache" / "patch-sources"), \
         patch.object(SteamScanner, "get_steam_root", return_value=lib):
        return PatchExecutionEngine.apply_patch(game_data, patch_data, cm, lambda m: None)


def _stage_siblings(game: Path):
    return [p for p in game.parent.iterdir() if p.name.startswith(f".{game.name}.vnpm-")]


def _process_gone(pid: int) -> bool:
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return True
    return text.rsplit(")", 1)[1].split()[0] in ("Z", "X")


def _wait_gone(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _process_gone(pid):
            return True
        time.sleep(0.05)
    return _process_gone(pid)


def _kill_quietly(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


# ---------------------------------------------------------------- A3-H1


def test_clone_tree_copy_mode_does_not_share_inodes(tmp_path):
    live = tmp_path / "live"
    (live / "data").mkdir(parents=True)
    (live / "game.exe").write_bytes(b"ORIGINAL")
    (live / "data" / "script.bin").write_bytes(b"SCRIPT")
    stage = tmp_path / "stage"

    BackupManager._clone_tree(live, stage, link_files=False)

    for rel in ("game.exe", "data/script.bin"):
        assert (stage / rel).stat().st_ino != (live / rel).stat().st_ino
        assert (live / rel).stat().st_nlink == 1
    with open(stage / "game.exe", "r+b") as handle:  # in-place write, like a binary patcher
        handle.write(b"PATCHED!")
    assert (live / "game.exe").read_bytes() == b"ORIGINAL"
    assert (stage / "data" / "script.bin").read_bytes() == b"SCRIPT"


def test_clone_tree_falls_back_to_copies_when_hardlinks_are_refused(tmp_path, monkeypatch):
    live = tmp_path / "live"
    live.mkdir()
    (live / "game.exe").write_bytes(b"ORIGINAL")
    stage = tmp_path / "stage"

    def refuse(*_args, **_kwargs):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(os, "link", refuse)
    BackupManager._clone_tree(live, stage)

    assert (stage / "game.exe").read_bytes() == b"ORIGINAL"
    assert (stage / "game.exe").stat().st_ino != (live / "game.exe").stat().st_ino


def test_clone_tree_out_of_space_raises_and_leaves_the_source_alone(tmp_path, monkeypatch):
    live = tmp_path / "live"
    live.mkdir()
    (live / "game.exe").write_bytes(b"ORIGINAL")
    stage = tmp_path / "stage"

    def full_disk(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copy2", full_disk)
    with pytest.raises(OSError) as exc:
        BackupManager._clone_tree(live, stage, link_files=False)

    assert exc.value.errno == errno.ENOSPC
    assert (live / "game.exe").read_bytes() == b"ORIGINAL"
    assert not (stage / "game.exe").exists()
    assert not list(stage.rglob("*.vnpm-partial"))


def test_proton_in_place_write_never_reaches_live_install(tmp_path):
    # The installer appends to the staged game.exe in place (same inode).
    lib, game, _proton, src = _library(
        tmp_path,
        'stage="$3"\nprintf "+PATCH" >> "$stage/game.exe"\nexit 0\n',
    )
    seen = []
    real_require = PatchExecutionEngine._require_live_unchanged

    def record_live(install_dir, baseline):
        seen.append((Path(install_dir) / "game.exe").read_bytes())
        return real_require(install_dir, baseline)

    with patch.object(PatchExecutionEngine, "_require_live_unchanged", side_effect=record_live):
        assert _apply(tmp_path, lib, game, src) is True

    # The live file kept its original bytes through every check before the swap.
    assert seen and all(content == b"ORIGINAL-EXE" for content in seen)
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE+PATCH"
    assert (game / ".patch_applied.json").exists()
    assert _stage_siblings(game) == []
    # The first-patch backup holds the unpatched file and restores it.
    assert BackupManager.restore_backup(game) is True
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


def test_failed_first_proton_patch_leaves_live_install_intact(tmp_path):
    lib, game, _proton, src = _library(
        tmp_path,
        'stage="$3"\nprintf "+HALF" >> "$stage/game.exe"\necho "installer crashed" >&2\nexit 1\n',
    )

    with pytest.raises(ProtonExecutionError, match="failed with code 1"):
        _apply(tmp_path, lib, game, src)

    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    assert (game / "data.xp3").read_bytes() == b"ORIGINAL-DATA"
    assert not (game / ".backup").exists()
    assert not (game / ".patch_applied.json").exists()
    assert _stage_siblings(game) == []


# ---------------------------------------------------------------- A3-M6


def test_proton_timeout_stops_installer_group_and_wineserver(tmp_path, monkeypatch):
    child_pid_file = tmp_path / "child.pid"
    marker = tmp_path / "wineserver.log"
    lib, game, proton, src = _library(
        tmp_path,
        f'sleep 60 &\necho $! > "{child_pid_file}"\nsleep 60\n',
    )
    _write_script(
        proton.parent / "files" / "bin" / "wineserver",
        f'echo "$1 $WINEPREFIX" > "{marker}"\n',
    )
    monkeypatch.setattr(PatchExecutionEngine, "_PROTON_TIMEOUT", 1)

    child_pid = None
    try:
        with pytest.raises(ProtonExecutionError, match="timed out after 1 second"):
            _apply(tmp_path, lib, game, src)
        child_pid = int(child_pid_file.read_text().strip())
        assert _wait_gone(child_pid), "installer child survived the timeout"
    finally:
        if child_pid is None and child_pid_file.exists():
            child_pid = int(child_pid_file.read_text().strip())
        if child_pid is not None:
            _kill_quietly(child_pid)

    prefix = lib / "steamapps" / "compatdata" / "900001" / "pfx"
    assert marker.read_text().split() == ["-k", str(prefix)]
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"
    assert not (game / ".patch_applied.json").exists()
    assert _stage_siblings(game) == []


def test_proton_leftover_processes_stopped_before_commit(tmp_path):
    child_pid_file = tmp_path / "child.pid"
    lib, game, _proton, src = _library(
        tmp_path,
        f'sleep 60 &\necho $! > "{child_pid_file}"\nexit 0\n',
    )
    child_pid = None
    try:
        assert _apply(tmp_path, lib, game, src) is True
        child_pid = int(child_pid_file.read_text().strip())
        assert _wait_gone(child_pid), "installer helper still running after the swap"
    finally:
        if child_pid is not None:
            _kill_quietly(child_pid)


def test_proton_wineserver_lookup_prefers_proton_build(tmp_path):
    proton = tmp_path / "Proton 9.0" / "proton"
    _write_script(proton, "exit 0\n")
    assert PatchExecutionEngine._proton_wineserver(proton) is None
    dist = proton.parent / "dist" / "bin" / "wineserver"
    _write_script(dist, "exit 0\n")
    assert PatchExecutionEngine._proton_wineserver(proton) == dist
    files = proton.parent / "files" / "bin" / "wineserver"
    _write_script(files, "exit 0\n")
    assert PatchExecutionEngine._proton_wineserver(proton) == files
