"""Away from the NAS or offline: saved library first, short connect waits,
and an unreachable share or VNDB remembered instead of retried every scan."""

import threading
import time
from unittest.mock import MagicMock, patch

import pytest
import requests

from vnpatchmanager import ConfigManager, PatchRepository, VNPatchManagerApp
from vnpatchmanager.patch_repository import SMB_CONNECT_TIMEOUT
from vnpatchmanager.vndb_scanner import VNDBScanner

OLD = {"900001": {"steam_app_id": "900001", "actions": []}}


def _smb_repo(password="pw"):
    cm = ConfigManager()
    cm.config.update(
        {
            "mode": "smb",
            "smb_server": "nas.example",
            "smb_share": "VNShare",
            "smb_username": "vnuser",
            "smb_password": password,
            "smb_path": "Patches",
        }
    )
    return cm, PatchRepository(cm)


# --- SMB ------------------------------------------------------------------------


def test_scan_uses_a_short_smb_connect_timeout(temp_config_dir):
    _cm, repo = _smb_repo()
    with patch("smbclient.register_session") as reg, patch("smbclient.listdir", return_value=[]), \
            patch("smbclient.open_file", side_effect=OSError(2, "none")):
        repo.refresh_patches()
    assert reg.call_args.kwargs["connection_timeout"] == SMB_CONNECT_TIMEOUT
    assert SMB_CONNECT_TIMEOUT <= 5


def test_unreachable_share_keeps_the_last_patch_map(temp_config_dir):
    _cm, repo = _smb_repo()
    repo.available_patches = dict(OLD)
    with patch("smbclient.register_session", side_effect=OSError("host down")):
        repo.refresh_patches()
    assert repo.smb_offline is True
    assert repo.available_patches == OLD


def test_unreachable_share_is_not_retried_on_the_next_scan(temp_config_dir):
    _cm, repo = _smb_repo()
    with patch("smbclient.register_session", side_effect=OSError("host down")) as reg:
        repo.refresh_patches()
        repo.refresh_patches()
        repo.refresh_patches()
    assert reg.call_count == 1
    assert repo.smb_offline is True


def test_new_login_or_elapsed_window_tries_the_share_again(temp_config_dir):
    cm, repo = _smb_repo()
    with patch("smbclient.register_session", side_effect=OSError("host down")) as reg:
        repo.refresh_patches()
        cm.config["smb_password"] = "other"
        repo.refresh_patches()
        assert reg.call_count == 2
        repo._smb_offline_mark = (time.monotonic() - 1000, repo._smb_offline_mark[1])
        repo.refresh_patches()
        assert reg.call_count == 3


def test_reachable_share_clears_the_offline_state(temp_config_dir):
    cm, repo = _smb_repo()
    with patch("smbclient.register_session", side_effect=OSError("host down")):
        repo.refresh_patches()
    cm.config["smb_password"] = "fixed"
    with patch("smbclient.register_session"), patch("smbclient.listdir", return_value=[]), \
            patch("smbclient.open_file", side_effect=OSError(2, "none")):
        repo.refresh_patches()
    assert repo.smb_offline is False
    assert repo._smb_offline_mark is None


# --- VNDB -----------------------------------------------------------------------


def _scanner(tmp_path, session):
    return VNDBScanner(cache_file=tmp_path / "cache.json", bundled_db_path=tmp_path / "none.json", session=session)


def test_vndb_queries_use_a_short_connect_timeout(tmp_path):
    session = MagicMock()
    session.post.return_value.status_code = 200
    session.post.return_value.json.return_value = {"results": []}
    scanner = _scanner(tmp_path, session)
    with patch("vnpatchmanager.vndb_scanner.time.sleep"):
        scanner._post_query({"filters": []})
    connect, read = session.post.call_args.kwargs["timeout"]
    assert connect <= 5
    assert read >= connect


def test_vndb_unreachable_is_remembered_and_skips_later_requests(tmp_path):
    session = MagicMock()
    session.post.side_effect = requests.exceptions.ConnectTimeout("no route")
    session.get.side_effect = requests.exceptions.ConnectionError("no route")
    scanner = _scanner(tmp_path, session)
    with patch("vnpatchmanager.vndb_scanner.time.sleep"):
        assert scanner._post_query({"filters": []}) is None
        assert scanner.is_offline() is True
        assert scanner._post_query({"filters": []}) is None
        assert scanner.sync_vndb_snapshot(force=True) is False
    assert session.post.call_count == 1
    assert session.get.call_count == 0


def test_vndb_tries_again_after_the_retry_window(tmp_path):
    session = MagicMock()
    session.post.side_effect = requests.exceptions.ConnectionError("no route")
    scanner = _scanner(tmp_path, session)
    with patch("vnpatchmanager.vndb_scanner.time.sleep"):
        scanner._post_query({"filters": []})
        scanner._offline_at = time.monotonic() - scanner.OFFLINE_RETRY_SECONDS - 1
        assert scanner.is_offline() is False
        scanner._post_query({"filters": []})
    assert session.post.call_count == 2


def test_vndb_read_timeout_is_not_treated_as_offline(tmp_path):
    session = MagicMock()
    session.post.side_effect = requests.exceptions.ReadTimeout("slow")
    scanner = _scanner(tmp_path, session)
    with patch("vnpatchmanager.vndb_scanner.time.sleep"):
        scanner._post_query({"filters": []})
    assert scanner.is_offline() is False


# --- GUI scan order ---------------------------------------------------------------


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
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


def _prepare(app, tmp_path):
    game = {"name": "Sample VN", "path": str(tmp_path / "game"), "is_installed": True}
    app.steam_scanner.get_installed_games = MagicMock(return_value={"900001": dict(game)})
    app.steam_scanner.get_owned_games = MagicMock(return_value={})
    app.vndb_scanner.cache["900001"] = {
        "is_vn": True,
        "has_18plus_en_patch": True,
        "vn_title": "Sample VN",
        "cached_at": time.time(),
    }
    app.vndb_scanner.sync_vndb_snapshot = MagicMock(return_value=False)
    app.vndb_scanner.check_app_ids = MagicMock(return_value={})
    app.cover_manager.download_cover = MagicMock(return_value=False)
    app.cover_manager.download_hero = MagicMock()
    app._folder_missing = lambda: False


def test_saved_library_is_shown_before_the_patch_share_answers(app, tmp_path):
    _prepare(app, tmp_path)
    gate = threading.Event()

    def slow_refresh():
        gate.wait(5)

    app.repo.refresh_patches = slow_refresh
    finished = MagicMock(wraps=app._rescan_finished)
    app._rescan_finished = finished

    app.refresh_data()
    assert _pump(app, lambda: "900001" in app._all_supported_games)
    # The scan is still waiting on the share: the saved view is up, actions not unblocked.
    assert app._scan_running is True
    assert app.lbl_status.cget("text") == "Checking the patch folder and VNDB"
    assert finished.call_count == 0

    gate.set()
    assert _pump(app, lambda: finished.call_count == 1 and not app._scan_running)
    assert "900001" in app._all_supported_games


def test_offline_scan_says_so_and_skips_cover_downloads(app, tmp_path):
    _prepare(app, tmp_path)

    def refresh():
        app.repo.smb_offline = True

    app.repo.refresh_patches = refresh
    app.refresh_data()
    assert _pump(app, lambda: not app._scan_running and "900001" in app._all_supported_games)
    assert _pump(app, lambda: "offline" in app.lbl_status.cget("text").lower())
    # SMB down alone does not block art; VNDB being down does.
    app.vndb_scanner._mark_offline()
    app.cover_manager.download_cover.reset_mock()
    app.repo.smb_offline = False
    app.refresh_data()
    assert _pump(app, lambda: not app._scan_running)
    assert app.cover_manager.download_cover.call_count == 0


def test_later_scans_do_not_redraw_a_saved_view(app, tmp_path):
    _prepare(app, tmp_path)
    app._all_supported_games = {"900001": {"name": "Sample VN"}}
    app.repo.refresh_patches = lambda: None
    shown = MagicMock()
    app._show_saved_library = shown
    app.refresh_data()
    assert _pump(app, lambda: not app._scan_running)
    assert shown.call_count == 0
