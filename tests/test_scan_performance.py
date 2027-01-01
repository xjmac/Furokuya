"""Fewer patch-folder walks: scans are single-flight for IPC callers, an IPC job
walks the patch folder once and looks at one game, a game action refreshes only
that game, and a manual Scan ignores the offline window."""

import json
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from furokuya import ConfigManager, PatchRepository
from furokuya.ipc_service import FurokuyaService
from furokuya.patch_execution import PatchExecutionEngine

APP_ID = "900001"
# A scan reads the whole list of visual novels: seconds with coverage, far more on a busy computer.
LONG = 30


def _patch_folder(tmp_path):
    root = tmp_path / "patches"
    folder = root / "Sample VN patch"
    folder.mkdir(parents=True)
    (folder / "patch.json").write_text(json.dumps({"steam_app_id": APP_ID, "actions": []}))
    return root


def _local_repo(tmp_path):
    cm = ConfigManager()
    cm.config.update({"mode": "local", "local_path": str(_patch_folder(tmp_path))})
    return cm, PatchRepository(cm)


def _count_walks(monkeypatch, repo, gate=None, entered=None):
    """Count patch-folder walks; the first one waits on ``gate`` when given."""
    walks = []
    original = repo._walk_patches

    def counting(source, root):
        walks.append(root)
        if entered is not None:
            entered.set()
        if gate is not None and len(walks) == 1:
            gate.wait(LONG)
        return original(source, root)

    monkeypatch.setattr(repo, "_walk_patches", counting)
    return walks


# --- single flight for IPC / daemon callers -------------------------------------------


def test_concurrent_ipc_scans_share_one_walk(temp_config_dir, tmp_path, monkeypatch):
    _cm, repo = _local_repo(tmp_path)
    gate, entered = threading.Event(), threading.Event()
    walks = _count_walks(monkeypatch, repo, gate=gate, entered=entered)

    results = []
    first = threading.Thread(target=lambda: results.append(repo.refresh_patches(join_running=True)))
    first.start()
    assert entered.wait(LONG)
    second = threading.Thread(target=lambda: results.append(repo.refresh_patches(join_running=True)))
    second.start()
    time.sleep(0.2)
    assert second.is_alive()  # waiting for the running scan, not walking
    gate.set()
    first.join(LONG)
    second.join(LONG)

    assert not first.is_alive() and not second.is_alive()
    assert len(walks) == 1
    assert APP_ID in repo.available_patches


def test_a_plain_refresh_still_scans_again(temp_config_dir, tmp_path, monkeypatch):
    """The window's own scans are guarded by its single-flight flag and always walk."""
    _cm, repo = _local_repo(tmp_path)
    walks = _count_walks(monkeypatch, repo)
    repo.refresh_patches()
    repo.refresh_patches()
    assert len(walks) == 2


def test_a_failed_scan_is_not_joined_as_fresh(temp_config_dir, tmp_path, monkeypatch):
    _cm, repo = _local_repo(tmp_path)

    def boom(source, root):
        raise RuntimeError("scan failed")

    with monkeypatch.context() as broken:
        broken.setattr(repo, "_walk_patches", boom)
        with pytest.raises(RuntimeError):
            repo.refresh_patches(join_running=True)
    walks = _count_walks(monkeypatch, repo)
    repo.refresh_patches(join_running=True)
    assert len(walks) == 1


# --- an IPC job walks the patch folder once, and looks at one game ---------------------


def _service(tmp_path, monkeypatch):
    cm, _repo = _local_repo(tmp_path)
    service = FurokuyaService(cm)
    game_dir = tmp_path / "SampleVN"
    game_dir.mkdir()
    installed = {APP_ID: {"name": "Sample VN", "path": str(game_dir), "is_installed": True}}
    service.steam_scanner = MagicMock()
    service.steam_scanner.get_installed_games.return_value = installed
    service.steam_scanner.get_owned_games.side_effect = AssertionError("the owned library is not needed")
    service.vndb_scanner.bundled_db = {
        APP_ID: {"is_vn": True, "has_18plus_en_patch": True, "vn_title": "Sample VN"}
    }
    service.vndb_scanner.cache = {}
    return service, game_dir


def test_ipc_apply_walks_the_patch_folder_once(temp_config_dir, tmp_path, monkeypatch):
    service, game_dir = _service(tmp_path, monkeypatch)
    walks = _count_walks(monkeypatch, service.repo)
    applied = []
    monkeypatch.setattr(
        PatchExecutionEngine,
        "apply_patch",
        staticmethod(lambda game, patch_data, cm, log_callback=None, backup=None: applied.append(game["path"]) or True),
    )

    result = service.apply_patch(APP_ID, backup="full")

    assert result["success"] is True
    assert applied == [str(game_dir)]
    assert len(walks) == 1


def test_ipc_restore_looks_at_one_game_not_the_whole_library(temp_config_dir, tmp_path, monkeypatch):
    service, game_dir = _service(tmp_path, monkeypatch)
    statuses = []
    real = PatchExecutionEngine.get_patch_status
    monkeypatch.setattr(
        PatchExecutionEngine,
        "get_patch_status",
        staticmethod(lambda *a, **k: statuses.append(a[0]) or real(*a, **k)),
    )
    game = service._scanned_game(APP_ID)
    assert game is not None and game["path"] == str(game_dir)
    # One game's status was computed, and the owned-games list was never read.
    assert statuses == [str(game_dir)]
    assert service._scanned_game("900002") is None


def test_scan_games_still_lists_the_library(temp_config_dir, tmp_path, monkeypatch):
    service, game_dir = _service(tmp_path, monkeypatch)
    service.steam_scanner.get_owned_games.side_effect = None
    service.steam_scanner.get_owned_games.return_value = {}
    summary = service.scan_games()
    assert list(summary) == [APP_ID]
    assert summary[APP_ID]["has_local_patch"] is True
    assert summary[APP_ID]["path"] == str(game_dir)


# --- the window's narrow refresh after a game action ----------------------------------


# --- a manual Scan ignores the offline window ------------------------------------------


def _smb_repo():
    cm = ConfigManager()
    cm.config.update(
        {
            "mode": "smb",
            "smb_server": "nas.example",
            "smb_share": "VNShare",
            "smb_username": "vnuser",
            "smb_password": "pw",
            "smb_path": "Patches",
        }
    )
    return cm, PatchRepository(cm)


def test_manual_scan_retries_an_offline_share_at_once(temp_config_dir):
    _cm, repo = _smb_repo()
    with patch("smbclient.register_session", side_effect=OSError("host down")) as reg:
        repo.refresh_patches()
        repo.refresh_patches()  # automatic: inside the window, no connect
        assert reg.call_count == 1
        repo.refresh_patches(manual=True)
        assert reg.call_count == 2
        repo.refresh_patches()  # the window is back to normal afterwards
        assert reg.call_count == 2
    assert repo._manual_scan is False


def test_manual_scan_reaches_a_share_that_came_back(temp_config_dir):
    _cm, repo = _smb_repo()
    with patch("smbclient.register_session", side_effect=OSError("host down")):
        repo.refresh_patches()
    assert repo.smb_offline is True
    with patch("smbclient.register_session"), patch("smbclient.listdir", return_value=[]), \
            patch("smbclient.open_file", side_effect=OSError(2, "none")):
        repo.refresh_patches(manual=True)
    assert repo.smb_offline is False
