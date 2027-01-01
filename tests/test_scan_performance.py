"""Fewer patch-folder walks: a game action refreshes only that game, and a manual Scan ignores the offline window."""

import json
import time
from unittest.mock import MagicMock, patch

import pytest

from furokuya import ConfigManager, PatchRepository, FurokuyaApp
from furokuya.backup_manager import BackupManager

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
