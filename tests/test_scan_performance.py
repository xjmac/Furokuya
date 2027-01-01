"""A manual Scan ignores the offline window."""

import json
from unittest.mock import patch

from furokuya import ConfigManager, PatchRepository

APP_ID = "900001"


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


def _count_walks(monkeypatch, repo):
    """Count patch-folder walks."""
    walks = []
    original = repo._walk_patches

    def counting(source, root):
        walks.append(root)
        return original(source, root)

    monkeypatch.setattr(repo, "_walk_patches", counting)
    return walks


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
