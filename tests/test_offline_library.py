"""Away from the NAS or offline: saved library first, short connect waits,
and an unreachable share or VNDB remembered instead of retried every scan."""

import time
from unittest.mock import MagicMock, patch

import requests

from furokuya import ConfigManager, PatchRepository
from furokuya.patch_repository import SMB_CONNECT_TIMEOUT
from furokuya.vndb_scanner import VNDBScanner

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
    with patch("furokuya.vndb_scanner.time.sleep"):
        scanner._post_query({"filters": []})
    connect, read = session.post.call_args.kwargs["timeout"]
    assert connect <= 5
    assert read >= connect


def test_vndb_unreachable_is_remembered_and_skips_later_requests(tmp_path):
    session = MagicMock()
    session.post.side_effect = requests.exceptions.ConnectTimeout("no route")
    session.get.side_effect = requests.exceptions.ConnectionError("no route")
    scanner = _scanner(tmp_path, session)
    with patch("furokuya.vndb_scanner.time.sleep"):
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
    with patch("furokuya.vndb_scanner.time.sleep"):
        scanner._post_query({"filters": []})
        scanner._offline_at = time.monotonic() - scanner.OFFLINE_RETRY_SECONDS - 1
        assert scanner.is_offline() is False
        scanner._post_query({"filters": []})
    assert session.post.call_count == 2


def test_vndb_read_timeout_is_not_treated_as_offline(tmp_path):
    session = MagicMock()
    session.post.side_effect = requests.exceptions.ReadTimeout("slow")
    scanner = _scanner(tmp_path, session)
    with patch("furokuya.vndb_scanner.time.sleep"):
        scanner._post_query({"filters": []})
    assert scanner.is_offline() is False


# --- GUI scan order ---------------------------------------------------------------
