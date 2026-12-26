"""Library scans are single-flight and the patch map is swapped in whole.

The GUI test runs the real worker thread (threading.Thread is not patched)."""

import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager import ConfigManager, PatchRepository, VNPatchManagerApp
from vnpatchmanager.patch_repository import FoundPatch
from vnpatchmanager.patch_titles import Match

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


def test_overlapping_refresh_runs_one_worker_then_one_more(app):
    gate = threading.Event()
    calls = []

    def blocking_refresh():
        calls.append(threading.current_thread().name)
        gate.wait(5)

    app.steam_scanner.get_installed_games = MagicMock(return_value={})
    app.steam_scanner.get_owned_games = MagicMock(return_value={})
    app.vndb_scanner.sync_vndb_snapshot = MagicMock()
    app.vndb_scanner.get_cached_vns = MagicMock(return_value={})
    app.repo.refresh_patches = blocking_refresh
    app._folder_missing = lambda: False
    app._populate_game_list = MagicMock()

    app.refresh_data()
    assert _pump(app, lambda: len(calls) == 1)
    app.refresh_data()
    app.refresh_data()
    app.update()
    assert len(calls) == 1  # no second worker while the first runs
    assert app._scan_requested is True

    gate.set()
    # Exactly one queued rescan follows, not one per request.
    assert _pump(app, lambda: len(calls) == 2 and not app._scan_running)
    time.sleep(0.2)
    app.update()
    assert len(calls) == 2
    assert app._rescan_pending is False
    assert app._scan_requested is False
