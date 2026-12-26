"""After waiting Steam changes were applied the library is read again, and the result stays readable."""

import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager import VNPatchManagerApp, steam_guard
from vnpatchmanager.gui import dialogs
from vnpatchmanager.gui.action_state import game_action_blocked

CLEAR = {"kind": "clear_luna", "wrapper_path": "/w/luna-launch"}
APPLIED = "Applied 1 pending Steam change(s)."


@pytest.fixture
def app(temp_config_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(steam_guard, "default_handlers", lambda *_a: {"clear_luna": lambda change: (True, "")})
    # The window also does both by itself soon after it opens. On a busy computer that is in the middle of a test.
    with patch.object(VNPatchManagerApp, "refresh_data"), \
         patch.object(VNPatchManagerApp, "_apply_pending_steam_changes"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    game = {"name": "Sample VN", "path": str(tmp_path / "game"), "is_installed": True}
    instance.steam_scanner.get_steam_root = lambda: None
    instance.steam_scanner.get_installed_games = MagicMock(return_value={"900001": game})
    instance.steam_scanner.get_owned_games = MagicMock(return_value={})
    instance.vndb_scanner.cache["900001"] = {
        "is_vn": True, "has_18plus_en_patch": True, "vn_title": "Sample VN", "cached_at": time.time(),
    }
    instance.vndb_scanner.sync_vndb_snapshot = MagicMock(return_value=False)
    instance.vndb_scanner.check_app_ids = MagicMock(return_value={})
    instance.cover_manager.download_cover = MagicMock(return_value=False)
    instance.cover_manager.download_hero = MagicMock()
    instance.repo.refresh_patches = lambda *_a, **_kw: None
    instance._folder_missing = lambda: False
    yield instance
    for dialog in dialogs.open_dialogs(instance):
        dialog.close()
    instance.destroy()


def _pump(app, predicate, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.update()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _scans(app) -> int:
    return app.steam_scanner.get_installed_games.call_count


def _settled(app) -> bool:
    return not app._scan_running and not app._mutation_in_flight and app._gui_queue.empty()


def _footer(app) -> str:
    return app.lbl_status.cget("text")


def test_the_start_scan_is_repeated_after_waiting_changes_were_applied(app):
    first, second = threading.Event(), threading.Event()
    gates = [first, second]
    app.repo.refresh_patches = lambda *_a, **_kw: gates.pop(0).wait(10)
    steam_guard.queue_change(CLEAR)
    app.refresh_data()
    # The saved library is shown before the patches are read, and has its own footer line.
    assert _pump(app, lambda: _scans(app) == 1 and bool(app._all_supported_games))

    app._apply_pending_steam_changes()
    assert _pump(app, lambda: _footer(app) == APPLIED)
    first.set()
    # The first scan may have read the old shortcuts, so actions wait for the second.
    assert _pump(app, lambda: _scans(app) == 2)
    assert game_action_blocked(app) is True
    second.set()
    assert _pump(app, lambda: _settled(app) and _footer(app) == APPLIED)
    assert _scans(app) == 2 and game_action_blocked(app) is False


def test_the_result_is_not_replaced_by_the_offline_note(app):
    app.repo.refresh_patches = lambda *_a, **_kw: setattr(app.repo, "smb_offline", True)
    steam_guard.queue_change(CLEAR)
    app._apply_pending_steam_changes()
    assert _pump(app, lambda: _scans(app) == 1 and _settled(app))
    app.update()
    assert _footer(app) == APPLIED


def test_nothing_is_scanned_when_nothing_was_applied(app, monkeypatch):
    monkeypatch.setattr(steam_guard, "default_handlers", lambda *_a: {"clear_luna": lambda change: (False, "No")})
    steam_guard.queue_change(CLEAR)
    app._apply_pending_steam_changes()
    assert _pump(app, lambda: dialogs.open_dialogs(app))
    assert _pump(app, lambda: _settled(app)) and _scans(app) == 0


@pytest.mark.parametrize("older", [True, False])
def test_a_direct_change_scans_again_when_an_older_one_was_applied_first(app, older):
    if older:
        steam_guard.queue_change(CLEAR)
    app.non_steam_manager = MagicMock()
    app.non_steam_manager.remove_non_steam_game.return_value = (False, "No such shortcut")
    app.run_remove_non_steam("5", {"name": "Sample VN"})
    assert _pump(app, lambda: _settled(app) and "No such shortcut" in _footer(app))
    assert _pump(app, lambda: _settled(app) and _scans(app) == int(older))
    assert "No such shortcut" in _footer(app) and game_action_blocked(app) is False
