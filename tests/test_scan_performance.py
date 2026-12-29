"""Fewer patch-folder walks: scans are single-flight for IPC callers, an IPC job
walks the patch folder once and looks at one game, a game action refreshes only
that game, and a manual Scan ignores the offline window."""

import json
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from furokuya import ConfigManager, PatchRepository, FurokuyaApp
from furokuya.backup_manager import BackupManager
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


@pytest.fixture
def app(temp_config_dir):
    with patch.object(FurokuyaApp, "refresh_data"):
        instance = FurokuyaApp()
    instance.withdraw()
    yield instance
    try:
        instance.destroy()
    except Exception:
        pass


def _pump(app, predicate, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_action_refresh_recomputes_one_game_without_a_library_scan(app, tmp_path):
    games = {}
    for app_id in (APP_ID, "900002"):
        path = tmp_path / app_id
        path.mkdir()
        games[app_id] = {"name": f"Sample {app_id}", "path": str(path), "is_installed": True}
    app.repo.available_patches = {APP_ID: {"steam_app_id": APP_ID, "actions": []}}
    app.repo.refresh_patches = MagicMock(side_effect=AssertionError("no patch-folder walk"))
    app.steam_scanner.get_installed_games = MagicMock(side_effect=AssertionError("no Steam scan"))
    app.vndb_scanner.check_app_ids = MagicMock(side_effect=AssertionError("no VNDB query"))
    for gdata in games.values():
        gdata["status_info"] = app._compute_status_info(str(gdata["path"]), gdata)
    app._populate_game_list(games)
    other_before = games["900002"]["status_info"]
    assert games[APP_ID]["status_info"]["has_backup"] is False

    app._rescan_pending = True
    app._mutation_succeeded("Patched Sample VN.", app_id=APP_ID)
    with patch.object(BackupManager, "has_backup", return_value=True):
        app._refresh_after_action()
        assert _pump(app, lambda: not app._scan_running and not app._rescan_pending)

    assert games[APP_ID]["status_info"]["has_backup"] is True
    assert games["900002"]["status_info"] is other_before
    assert app.lbl_status.cget("text") == "Patched Sample VN."


def test_action_refresh_falls_back_to_the_scan_without_a_library(app):
    app._all_supported_games = {}
    with patch.object(app, "refresh_data") as scan:
        app._refresh_after_action()
    scan.assert_called_once_with()


def test_action_refresh_queues_behind_a_running_scan(app):
    app._all_supported_games = {APP_ID: {"name": "Sample VN"}}
    app._scan_running = True
    app._refresh_after_action()
    assert app._scan_requested is True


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


def test_scan_button_and_pad_are_manual_scans(app):
    with patch.object(app, "refresh_data") as scan:
        app.manual_scan()
    scan.assert_called_once_with(manual=True)


def test_manual_scan_forgets_vndb_offline_and_tells_the_repo(app, tmp_path):
    app._folder_missing = lambda: False
    app.steam_scanner.get_installed_games = MagicMock(return_value={})
    app.steam_scanner.get_owned_games = MagicMock(return_value={})
    app.vndb_scanner.sync_vndb_snapshot = MagicMock(return_value=False)
    app.vndb_scanner.check_app_ids = MagicMock(return_value={})
    app.repo.refresh_patches = MagicMock()
    app.vndb_scanner._mark_offline()
    assert app.vndb_scanner.is_offline() is True

    app.manual_scan()
    assert _pump(app, lambda: not app._scan_running)

    app.repo.refresh_patches.assert_called_once_with(manual=True)
    assert app.vndb_scanner.is_offline() is False


def test_automatic_scan_keeps_the_offline_window(app):
    app._folder_missing = lambda: False
    app.steam_scanner.get_installed_games = MagicMock(return_value={})
    app.steam_scanner.get_owned_games = MagicMock(return_value={})
    app.vndb_scanner.sync_vndb_snapshot = MagicMock(return_value=False)
    app.vndb_scanner.check_app_ids = MagicMock(return_value={})
    app.repo.refresh_patches = MagicMock()
    app.vndb_scanner._mark_offline()

    app.refresh_data()
    assert _pump(app, lambda: not app._scan_running)

    app.repo.refresh_patches.assert_called_once_with()
    assert app.vndb_scanner.is_offline() is True


def test_a_manual_request_during_a_scan_stays_manual(app):
    app._scan_running = True
    app.manual_scan()
    assert app._scan_requested is True and app._scan_requested_manual is True
    app._scan_running = False
    with patch.object(app, "refresh_data") as scan:
        app._scan_worker_done()
    scan.assert_called_once_with(manual=True)
    assert app._scan_requested_manual is False
