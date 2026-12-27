"""Backups after a Steam update, swap recovery, and sweeping leftovers."""

import os
import time
from pathlib import Path

import pytest

from furokuya.backup_manager import BackupManager
from furokuya.exceptions import BackupBuildMismatchError, BackupError
from furokuya.ipc_service import BUILD_MISMATCH_ERROR_CODE, FurokuyaClient, FurokuyaService
from furokuya.patch_execution import PatchExecutionEngine


def _steam_game(tmp_path: Path, build: str = "111") -> Path:
    """A Steam library under tmp_path with one installed game and its app manifest."""
    steamapps = tmp_path / "Library" / "steamapps"
    game = steamapps / "common" / "SampleVN"
    game.mkdir(parents=True)
    (game / "game.exe").write_bytes(b"EXE-v1")
    (game / "data.bin").write_bytes(b"DATA-v1")
    _set_build(game, build)
    return game


def _set_build(game: Path, build: str) -> None:
    acf = game.parent.parent / "appmanifest_900001.acf"
    acf.write_text(
        '"AppState"\n{\n\t"appid"\t\t"900001"\n\t"name"\t\t"Sample VN"\n'
        f'\t"installdir"\t\t"SampleVN"\n\t"buildid"\t\t"{build}"\n}}\n',
        encoding="utf-8",
    )


# ------------------------------------------------------------ swap recovery


def test_recover_swap_puts_old_tree_back_when_install_folder_is_empty(tmp_path):
    """Steam recreated an empty folder after a crash: the full copy must survive."""
    install = tmp_path / "SampleVN"
    old = BackupManager._old_tree_path(install)
    old.mkdir()
    (old / "game.exe").write_bytes(b"full copy")
    install.mkdir()
    (install / "empty-subdir").mkdir()

    BackupManager.recover_interrupted_swap(install)

    assert not old.exists()
    assert (install / "game.exe").read_bytes() == b"full copy"
    assert not (install / "empty-subdir").exists()


def test_recover_swap_never_deletes_old_tree_when_install_has_unproven_files(tmp_path):
    install = tmp_path / "SampleVN"
    old = BackupManager._old_tree_path(install)
    old.mkdir()
    (old / "game.exe").write_bytes(b"full copy")
    install.mkdir()
    (install / "steam-partial.bin").write_bytes(b"partial")

    BackupManager.recover_interrupted_swap(install)
    BackupManager.recover_interrupted_swap(install)  # idempotent

    assert (install / "steam-partial.bin").read_bytes() == b"partial"
    kept = BackupManager.kept_old_tree_paths(install)
    assert len(kept) == 1
    assert (kept[0] / "game.exe").read_bytes() == b"full copy"
    # A kept copy is not mistaken for a stage and swept.
    BackupManager.sweep_abandoned_stages(install)
    assert kept[0].is_dir()


def test_recover_swap_removes_old_tree_after_a_swap_that_finished(tmp_path):
    """A crash after the second rename: the install holds the marker."""
    install = tmp_path / "SampleVN"
    install.mkdir()
    (install / "game.exe").write_bytes(b"new")
    (install / BackupManager.SWAP_MARKER_NAME).write_text("")
    old = BackupManager._old_tree_path(install)
    old.mkdir()
    (old / "game.exe").write_bytes(b"previous")

    BackupManager.recover_interrupted_swap(install)

    assert not old.exists()
    assert (install / "game.exe").read_bytes() == b"new"
    assert not (install / BackupManager.SWAP_MARKER_NAME).exists()
    assert BackupManager.kept_old_tree_paths(install) == []


def test_commit_swap_leaves_no_marker_and_backup_ignores_it(tmp_path):
    install = tmp_path / "SampleVN"
    install.mkdir()
    (install / "game.exe").write_bytes(b"old")
    stage = BackupManager.make_staging_dir(install)
    (stage / "game.exe").write_bytes(b"new")

    BackupManager.commit_directory_swap(stage, install)

    assert (install / "game.exe").read_bytes() == b"new"
    assert not (install / BackupManager.SWAP_MARKER_NAME).exists()
    assert not BackupManager._old_tree_path(install).exists()

    # A marker left by a failed cleanup is not a game file.
    (install / BackupManager.SWAP_MARKER_NAME).write_text("")
    BackupManager.create_backup(install, "900001", "Sample VN")
    _, manifest = BackupManager.get_latest_backup(install)
    assert BackupManager.SWAP_MARKER_NAME not in manifest["files"]
    assert BackupManager.is_furokuya_entry(BackupManager.SWAP_MARKER_NAME)


def test_commit_swap_refuses_when_an_unproven_old_tree_is_in_the_way(tmp_path, monkeypatch):
    install = tmp_path / "SampleVN"
    install.mkdir()
    (install / "game.exe").write_bytes(b"live")
    old = BackupManager._old_tree_path(install)
    old.mkdir()
    (old / "game.exe").write_bytes(b"only copy")
    stage = tmp_path / "stage"
    stage.mkdir()
    # Recovery could not move it aside.
    monkeypatch.setattr(BackupManager, "recover_interrupted_swap", staticmethod(lambda _p: None))

    with pytest.raises(BackupError, match="previous copy"):
        BackupManager.commit_directory_swap(stage, install)

    assert (old / "game.exe").read_bytes() == b"only copy"
    assert (install / "game.exe").read_bytes() == b"live"


# ------------------------------------------------------------ Steam build id


def test_backup_records_steam_build_id(tmp_path):
    game = _steam_game(tmp_path, build="111")
    BackupManager.create_backup(game, "900001", "Sample VN")
    _, manifest = BackupManager.get_latest_backup(game)
    assert manifest[BackupManager.BUILD_ID_KEY] == "111"


def test_backup_build_id_is_none_outside_a_steam_library(tmp_path):
    game = tmp_path / "SampleVN"
    game.mkdir()
    (game / "game.exe").write_bytes(b"EXE")
    BackupManager.create_backup(game, "900001", "Sample VN")
    _, manifest = BackupManager.get_latest_backup(game)
    assert manifest[BackupManager.BUILD_ID_KEY] is None
    assert BackupManager.stale_build(manifest, game) is None


def test_restore_refuses_backup_from_an_older_build_and_changes_nothing(tmp_path):
    game = _steam_game(tmp_path, build="111")
    BackupManager.create_backup(game, "900001", "Sample VN")
    # Steam updates the game.
    (game / "game.exe").write_bytes(b"EXE-v2")
    (game / "new-in-v2.bin").write_bytes(b"NEW")
    _set_build(game, "222")

    with pytest.raises(BackupBuildMismatchError) as info:
        BackupManager.restore_backup(game)

    assert info.value.backup_build == "111"
    assert info.value.installed_build == "222"
    assert "Restore via Steam" in str(info.value)
    assert (game / "game.exe").read_bytes() == b"EXE-v2"
    assert (game / "new-in-v2.bin").read_bytes() == b"NEW"


def test_restore_older_build_after_explicit_confirm(tmp_path):
    game = _steam_game(tmp_path, build="111")
    BackupManager.create_backup(game, "900001", "Sample VN")
    (game / "game.exe").write_bytes(b"EXE-v2")
    _set_build(game, "222")
    logs = []

    assert BackupManager.restore_backup(game, logs.append, allow_build_mismatch=True) is True

    assert (game / "game.exe").read_bytes() == b"EXE-v1"
    assert any("as confirmed" in line for line in logs)


def test_restore_same_build_is_not_refused(tmp_path):
    game = _steam_game(tmp_path, build="111")
    BackupManager.create_backup(game, "900001", "Sample VN")
    (game / "game.exe").write_bytes(b"PATCHED")
    assert BackupManager.restore_backup(game) is True
    assert (game / "game.exe").read_bytes() == b"EXE-v1"


def test_apply_after_steam_update_takes_a_fresh_backup(tmp_path):
    game = _steam_game(tmp_path, build="111")
    BackupManager.create_backup(game, "900001", "Sample VN")
    (game / "game.exe").write_bytes(b"EXE-v2")
    _set_build(game, "222")
    stage = tmp_path / "stage"
    stage.mkdir()
    logs = []

    BackupManager.replace_stage_backup(stage, game, "900001", "Sample VN", log_callback=logs.append)

    _, manifest = BackupManager.get_latest_backup(stage)
    assert manifest[BackupManager.BUILD_ID_KEY] == "222"
    backup_dirs = [p for p in (stage / BackupManager.BACKUP_DIR_NAME).iterdir() if p.is_dir()]
    assert len(backup_dirs) == 1  # the stale backup is not carried over
    import hashlib

    assert manifest["files"]["game.exe"]["sha256"] == hashlib.sha256(b"EXE-v2").hexdigest()
    assert any("Steam updated Sample VN" in line for line in logs)


def test_apply_with_same_build_reuses_the_backup(tmp_path):
    game = _steam_game(tmp_path, build="111")
    first = BackupManager.create_backup(game, "900001", "Sample VN")
    stage = tmp_path / "stage"
    stage.mkdir()

    BackupManager.replace_stage_backup(stage, game, "900001", "Sample VN")

    latest, manifest = BackupManager.get_latest_backup(stage)
    assert latest.name == Path(first).name
    assert manifest[BackupManager.BUILD_ID_KEY] == "111"


# ------------------------------------------------------------ service and IPC


def test_service_reports_build_mismatch_with_an_error_code(tmp_path):
    game = _steam_game(tmp_path, build="111")
    BackupManager.create_backup(game, "900001", "Sample VN")
    (game / "game.exe").write_bytes(b"EXE-v2")
    _set_build(game, "222")
    service = FurokuyaService.__new__(FurokuyaService)
    game_data = {"name": "Sample VN", "path": str(game), "steam_app_id": "900001"}
    service._use_provided_game = lambda data: data  # type: ignore[method-assign]

    result = service.restore_backup("900001", game_data=game_data)

    assert result["success"] is False
    assert result["error_code"] == BUILD_MISMATCH_ERROR_CODE
    assert (result["backup_build"], result["installed_build"]) == ("111", "222")
    assert (game / "game.exe").read_bytes() == b"EXE-v2"

    confirmed = service.restore_backup("900001", game_data=game_data, allow_build_mismatch=True)
    assert confirmed["success"] is True
    assert (game / "game.exe").read_bytes() == b"EXE-v1"


def test_ipc_passes_the_confirm_flag_only_when_true():
    client = FurokuyaClient.__new__(FurokuyaClient)
    sent = []
    client.submit = lambda method, params=None: sent.append((method, params)) or {}  # type: ignore[method-assign]

    client.restore_backup("900001")
    client.restore_backup("900001", allow_build_mismatch=True)

    assert sent == [
        ("restore_backup", {"app_id": "900001"}),
        ("restore_backup", {"app_id": "900001", "allow_build_mismatch": True}),
    ]


# ------------------------------------------------------------ leftovers


def test_restore_sweeps_abandoned_stages(tmp_path):
    game = tmp_path / "SampleVN"
    game.mkdir()
    (game / "game.exe").write_bytes(b"EXE")
    BackupManager.create_backup(game, "900001", "Sample VN")
    dead = tmp_path / ".SampleVN.furokuya-stage-dead"
    dead.mkdir()
    (dead / "big.bin").write_bytes(b"x")

    assert BackupManager.restore_backup(game) is True

    assert not dead.exists()


def test_sweep_stale_source_copies_removes_only_old_copies(tmp_path):
    root = tmp_path / "patch-sources"
    root.mkdir()
    now = time.time()
    stale = root / "furokuya_900002_abc"
    stale.mkdir()
    (stale / "patch.zip").write_bytes(b"zip")
    fresh = root / "furokuya_900001_def"
    fresh.mkdir()
    other = root / "keep-me"
    other.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "marker.txt").write_text("safe")
    link = root / "furokuya_link"
    link.symlink_to(outside, target_is_directory=True)
    old_time = now - PatchExecutionEngine.STALE_SOURCE_COPY_SECONDS - 60
    for path in (stale, other):
        os.utime(path, (old_time, old_time))
    os.utime(link, (old_time, old_time), follow_symlinks=False)

    PatchExecutionEngine.sweep_stale_source_copies(root, now=now)

    assert not stale.exists()
    assert fresh.is_dir()
    assert other.is_dir()
    assert not link.is_symlink()
    assert (outside / "marker.txt").read_text() == "safe"


def test_sweep_stale_source_copies_tolerates_a_missing_root(tmp_path):
    PatchExecutionEngine.sweep_stale_source_copies(tmp_path / "missing")
