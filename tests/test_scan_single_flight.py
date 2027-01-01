"""Library scans are single-flight and the patch map is swapped in whole.

The GUI test runs the real worker thread (threading.Thread is not patched)."""

from unittest.mock import patch

import pytest

from furokuya import ConfigManager, PatchRepository
from furokuya.patch_repository import FoundPatch
from furokuya.patch_titles import Match

OLD = {"900001": {"steam_app_id": "900001", "actions": []}}


def test_patch_map_is_never_empty_while_a_scan_runs(temp_config_dir):
    cm = ConfigManager()
    cm.config["mode"] = "local"
    repo = PatchRepository(cm)
    repo.available_patches = dict(OLD)
    seen = {}

    def fake_scan():
        # A reader on another code path sees the previous map mid-scan.
        seen["during"] = dict(repo.available_patches)
        repo._found(FoundPatch("sample", "sample", {"steam_app_id": "900002"}, Match("900002", None)))
        seen["during_after_find"] = dict(repo.available_patches)

    with patch.object(repo, "_scan_local", side_effect=fake_scan):
        repo.refresh_patches()

    assert seen["during"] == OLD
    assert seen["during_after_find"] == OLD
    assert set(repo.available_patches) == {"900002"}


def test_failed_scan_keeps_the_previous_map(temp_config_dir):
    cm = ConfigManager()
    cm.config["mode"] = "local"
    repo = PatchRepository(cm)
    repo.available_patches = dict(OLD)

    with patch.object(repo, "_scan_local", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            repo.refresh_patches()

    assert repo.available_patches == OLD
    assert repo._building_patches is None
