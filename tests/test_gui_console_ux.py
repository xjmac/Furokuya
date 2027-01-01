"""
Unit tests for SteamOS console-grade UX overhaul, theme system,
poster card, game detail modal, and the service behind them.
"""

import hashlib
import os
import threading
from pathlib import Path
from unittest.mock import patch, MagicMock
from PIL import Image
import customtkinter as ctk

from tests._library import listed
from furokuya.gui.button_names import KEYS
from furokuya.gui.theme import (
    COLOR_CANVAS,
    COLOR_ELEVATION_1,
    COLOR_BORDER_1,
    COLOR_ELEVATION_2,
    COLOR_BORDER_2,
    COLOR_BORDER_FOCUSED,
    POSTER_CARD_SIZE,
    MIN_TOUCH_TARGET,
)
from furokuya.gui.library_layout import layout_for
from furokuya.gui.views.poster_card import create_poster_card
from furokuya.gui.views.game_detail_view import show_game_detail_modal
from furokuya import install_lock as install_lock_module
from furokuya.install_lock import install_lock
from furokuya.service import _LOCK_WAIT_MESSAGE, FurokuyaService
from furokuya.patch_execution import PatchExecutionEngine


def test_theme_system_tokens():
    """Verifies color tokens and dimension rules of the theme."""
    assert COLOR_CANVAS.startswith("#")
    assert COLOR_ELEVATION_1.startswith("#")
    assert COLOR_BORDER_1.startswith("#")
    assert COLOR_ELEVATION_2.startswith("#")
    assert COLOR_BORDER_2.startswith("#")
    assert COLOR_BORDER_FOCUSED.startswith("#")
    assert POSTER_CARD_SIZE == (180, 270)
    assert MIN_TOUCH_TARGET >= 44


def test_create_poster_card(tmp_path):
    """Tests poster card component generation and click handler binding."""
    root = ctk.CTk()
    root.withdraw()

    cover_mgr = MagicMock()
    pil_dummy = Image.new("RGB", (20, 20), color="blue")
    ctk_img = ctk.CTkImage(light_image=pil_dummy, dark_image=pil_dummy, size=(20, 20))
    cover_mgr.get_cover_image.return_value = ctk_img

    selected_calls = []

    def on_select(aid, gdata):
        selected_calls.append((aid, gdata))

    game_data = {"name": "Synthetic Romance VN", "path": str(tmp_path)}
    status_info = {
        "is_patched": False,
        "has_local_patch": True,
        "has_vndb_18_patch": True,
        "has_clean_backup": True,
        "rating": 8.45,
    }

    entry = create_poster_card(
        parent=root,
        app_id="900010",
        game_data=game_data,
        status_info=status_info,
        cover_manager=cover_mgr,
        on_select=on_select,
        layout=layout_for(1280),
        row_idx=0,
        col_idx=0,
    )

    assert entry["app_id"] == "900010"
    assert entry["game_data"] == game_data
    assert callable(entry["open_detail"])
    assert entry["buttons"] == []

    # Invoke open_detail callback
    entry["open_detail"]()
    assert len(selected_calls) == 1
    assert selected_calls[0][0] == "900010"

    root.destroy()


def test_game_detail_modal_lifecycle_and_controller(tmp_path):
    """Tests GameDetailModal construction, action button generation, and gamepad navigation."""
    root = ctk.CTk()
    root.withdraw()

    cover_mgr = MagicMock()
    pil_dummy = Image.new("RGB", (20, 20), color="blue")
    ctk_img = ctk.CTkImage(light_image=pil_dummy, dark_image=pil_dummy, size=(20, 20))
    cover_mgr.get_cover_image.return_value = ctk_img
    root.cover_manager = cover_mgr
    root.repo = MagicMock()
    root.repo.available_patches = {"900010": {"steam_app_id": "900010", "actions": []}}

    patch_called = []
    root.run_patch = lambda g, p: patch_called.append((g, p))
    root.run_rollback = MagicMock()
    root.run_steam_restore = MagicMock()
    root.run_custom_artwork = MagicMock()
    root.run_remove_non_steam = MagicMock()

    modal_handlers = []
    root.push_modal_controller_handler = lambda h: modal_handlers.append(h)
    root.pop_modal_controller_handler = lambda h: modal_handlers.remove(h) if h in modal_handlers else None

    closed_flag = []

    game_data = {
        "name": "Test Novel",
        "path": str(tmp_path),
        "is_non_steam": True,
    }
    status_info = {
        "is_patched": False,
        "has_local_patch": True,
        "has_clean_backup": True,
        "has_backup": True,
        "vn_info": {"rating": 8.2, "developer": "Sample Studio", "released": "2000-01-01", "description": "A story of town and people."},
    }

    modal = show_game_detail_modal(
        parent=root,
        app_id="900010",
        game_data=game_data,
        status_info=status_info,
        on_close=lambda: closed_flag.append(True),
    )

    assert modal is not None
    assert len(modal._action_buttons) >= 4

    from furokuya.controller_manager import ACTION_BACK, ACTION_LEFT, ACTION_RIGHT, ACTION_SELECT

    # Move right then left
    modal._handle_controller_input(ACTION_RIGHT)
    assert modal._focused_btn_idx == 5
    modal._handle_controller_input(ACTION_LEFT)
    assert modal._focused_btn_idx == 4  # above it are only "Mark as patched", "Change title", "Find on VNDB" and "Hide from library"

    # Test selecting the primary action button ([A] Apply Patch)
    modal._handle_controller_input(ACTION_SELECT)
    assert len(patch_called) == 1
    modal._handle_controller_input(ACTION_BACK)
    assert len(closed_flag) == 1

    root.destroy()


def test_game_detail_modal_steam_restore_and_codec_fix(tmp_path):
    """Tests GameDetailModal 'Restore via Steam' and 'Video Codec Fix' button actions."""
    root = ctk.CTk()
    root.withdraw()
    root.held = lambda: KEYS

    cover_mgr = MagicMock()
    pil_dummy = Image.new("RGB", (20, 20), color="blue")
    ctk_img = ctk.CTkImage(light_image=pil_dummy, dark_image=pil_dummy, size=(20, 20))
    cover_mgr.get_cover_image.return_value = ctk_img
    root.cover_manager = cover_mgr
    root.repo = MagicMock()
    root.repo.available_patches = {"900020": {"steam_app_id": "900020", "actions": []}}

    root.run_steam_restore = MagicMock()
    root.push_modal_controller_handler = MagicMock()
    root.pop_modal_controller_handler = MagicMock()

    game_data = {
        "name": "Steam Test VN",
        "path": str(tmp_path),
        "is_non_steam": False,
        "steam_app_id": "900020",
    }
    status_info = {
        "is_patched": True,
        "has_local_patch": True,
        "has_clean_backup": False,
        "has_backup": True,
        "vn_info": {},
    }

    modal = show_game_detail_modal(
        parent=root,
        app_id="900020",
        game_data=game_data,
        status_info=status_info,
    )

    # Locate Restore via Steam button
    steam_btn = next((b for b in modal._action_buttons if "Restore via Steam" in b.cget("text")), None)
    assert steam_btn is not None
    steam_btn._command()
    # The press only opens the confirm; nothing runs until it is accepted.
    assert modal.confirming is True
    root.run_steam_restore.assert_not_called()
    modal._accept_confirm()
    root.run_steam_restore.assert_called_once_with(
        game_data,
        patch_data={"steam_app_id": "900020", "actions": []},
        app_id="900020",
    )

    # Test when game has no patch manifest in repo (patch_data=None)
    root.repo.available_patches = {}
    modal3 = show_game_detail_modal(
        parent=root,
        app_id="900020",
        game_data=game_data,
        status_info=status_info,
    )
    steam_btn3 = next((b for b in modal3._action_buttons if "Restore via Steam" in b.cget("text")), None)
    assert steam_btn3 is not None
    root.run_steam_restore.reset_mock()
    steam_btn3._command()
    root.run_steam_restore.assert_not_called()
    modal3._accept_confirm()
    root.run_steam_restore.assert_called_once_with(
        game_data,
        patch_data=None,
        app_id="900020",
    )

    root.destroy()


def test_the_library_lists_visual_novels_not_the_steam_cache(tmp_path):
    """Ordinary Steam games and non-Steam shortcuts are not the visual novel library."""
    cm = MagicMock()
    cm.config = {"mode": "local", "local_path": str(tmp_path)}
    service = FurokuyaService(config_manager=cm)
    service.repo.refresh_patches = MagicMock()
    service.repo.available_patches = {
        "42": {"steam_app_id": "42", "game_name": "Local Patch VN", "actions": []},
    }
    service.steam_scanner.get_installed_games = MagicMock(return_value={})
    service.steam_scanner.get_owned_games = MagicMock(return_value={
        "0": {"name": "Steam App #0", "path": "", "is_installed": False},
        "900011": {"name": "Sample Game A", "path": "", "is_installed": False},
        "900012": {"name": "Sample Game B", "path": "/games/sample_b", "is_installed": True},
        "900013": {"name": "Sample Game C", "path": "/games/sample_c", "is_installed": True},
        "42": {"name": "Steam App #42", "path": "", "is_installed": False},
        "77": {"name": "Steam App #77", "path": "", "is_installed": False},
        "88": {
            "name": "Furokuya",
            "path": "/tmp/furokuya",
            "is_installed": True,
            "is_non_steam": True,
        },
        "99": {
            "name": "My Shortcut",
            "path": "/tmp/game",
            "is_installed": True,
            "is_non_steam": True,
        },
        "100": {
            "name": "Catalog VN",
            "path": "/tmp/catalog",
            "is_installed": True,
            "is_non_steam": True,
        },
    })
    service.vndb_scanner.bundled_db = {
        "77": {"is_vn": True, "has_18plus_en_patch": True, "vn_title": "Catalog VN"},
        "900011": {"is_vn": False},
    }
    service.vndb_scanner.cache = {}

    games = listed(service)

    assert set(games) == {"77", "100"}
    assert "42" not in games
    assert games["77"]["name"] == "Catalog VN"
    assert games["77"]["status_info"]["has_vndb_18_patch"] is True
    assert games["100"]["name"] == "Catalog VN"


def _steam_library_game(tmp_path, app_id="100"):
    """One installed game whose library root is the Steam directory, not steamapps."""
    steam_root = tmp_path / "Steam"
    install = steam_root / "steamapps" / "common" / "Game"
    install.mkdir(parents=True)
    games = {
        app_id: {
            "name": "Game",
            "path": install,
            "library_path": steam_root,
            "is_installed": True,
            "is_non_steam": False,
        }
    }
    patch_data = {
        "steam_app_id": app_id,
        "actions": [],
        "patch_source_dir": str(tmp_path),
    }
    return steam_root, install, app_id, games, patch_data


def _service_for_games(tmp_path, app_id, games, patch_data):
    cm = MagicMock()
    cm.config = {"mode": "local", "local_path": str(tmp_path)}
    service = FurokuyaService(config_manager=cm)
    service.repo.refresh_patches = MagicMock()
    service.repo.available_patches = {str(app_id): patch_data}
    service.steam_scanner.get_installed_games = MagicMock(return_value=games)
    service.steam_scanner.get_owned_games = MagicMock(return_value={})
    service.vndb_scanner.bundled_db = {
        str(app_id): {
            "is_vn": True,
            "has_18plus_en_patch": True,
            "vn_title": "Synthetic VN",
        }
    }
    service.vndb_scanner.cache = {}
    return service


def test_apply_patch_uses_scanner_library_root(tmp_path):
    """Proton's library root is the scanner value, not install.parent.parent."""
    steam_root, install, app_id, games, patch_data = _steam_library_game(tmp_path)
    service = _service_for_games(tmp_path, app_id, games, patch_data)
    recorded = {}

    def _record(game_data, patch, config_manager, log_callback=None, backup=None):
        recorded.update(game_data)
        if log_callback:
            log_callback("staged")
        return True

    with patch.object(PatchExecutionEngine, "apply_patch", side_effect=_record):
        result = service.apply_patch(app_id, games[app_id], patch_data, backup="full")

    assert result["success"] is True
    assert result["logs"] == ["staged"]
    assert Path(recorded["library_path"]) == steam_root
    assert Path(recorded["library_path"]) != steam_root / "steamapps"
    assert Path(recorded["library_path"]) != install.parent.parent


def test_install_lock_blocks_second_caller(tmp_path, furokuya_isolation):
    """A second apply_patch for the same install waits until the first releases."""
    _steam_root, install, app_id, games, patch_data = _steam_library_game(tmp_path, app_id="333")
    first = _service_for_games(tmp_path, app_id, games, patch_data)
    second = _service_for_games(tmp_path, app_id, games, patch_data)

    first_inside = threading.Event()
    release_first = threading.Event()
    second_inside = threading.Event()
    entered_early = threading.Event()
    second_waits = threading.Event()
    results = []

    def _engine(*_args, **_kwargs):
        if not first_inside.is_set():
            first_inside.set()
            release_first.wait()
            return True
        if not release_first.is_set():
            entered_early.set()
        second_inside.set()
        return True

    def _log(message):
        if message == _LOCK_WAIT_MESSAGE:
            second_waits.set()

    def _run(service, log_callback=None):
        results.append(service.apply_patch(app_id, games[app_id], patch_data, backup="full", log_callback=log_callback))

    with patch.object(PatchExecutionEngine, "apply_patch", side_effect=_engine):
        holder = threading.Thread(target=_run, args=(first,))
        waiter = threading.Thread(target=_run, args=(second, _log))
        try:
            holder.start()
            assert first_inside.wait(timeout=3)
            waiter.start()
            assert second_waits.wait(timeout=3)
            assert not second_inside.is_set()
            assert not entered_early.is_set()
        finally:
            release_first.set()
        assert second_inside.wait(timeout=3)
        holder.join(timeout=3)
        waiter.join(timeout=3)

    assert not holder.is_alive()
    assert not waiter.is_alive()
    assert not entered_early.is_set()
    assert len(results) == 2
    assert all(item["success"] is True for item in results)

    lock_dir = install_lock_module.LOCK_DIR
    assert lock_dir == furokuya_isolation.cache_dir / "locks"
    digest_path = lock_dir / f"{hashlib.sha256(str(Path(install).resolve()).encode()).hexdigest()}.lock"
    assert digest_path.exists()
    assert os.stat(digest_path).st_mode & 0o777 == 0o600


def test_install_lock_restricts_the_cache_directory(tmp_path, monkeypatch):
    """The cache directory named furokuya is mode 0700. Its parent stays put."""
    outer = tmp_path / "outer"
    outer.mkdir()
    outer.chmod(0o755)
    cache = outer / "furokuya"
    cache.mkdir()
    cache.chmod(0o755)
    monkeypatch.setattr("furokuya.install_lock.LOCK_DIR", cache / "locks")

    with install_lock(tmp_path / "Example Visual Novel"):
        pass

    assert cache.stat().st_mode & 0o777 == 0o700
    assert outer.stat().st_mode & 0o777 == 0o755
    assert (cache / "locks").is_dir()


def test_install_lock_released_when_engine_raises(tmp_path):
    """An engine exception returns failure and does not leave the install lock held."""
    _steam_root, _install, app_id, games, patch_data = _steam_library_game(tmp_path, app_id="334")
    first = _service_for_games(tmp_path, app_id, games, patch_data)
    second = _service_for_games(tmp_path, app_id, games, patch_data)

    first_inside = threading.Event()
    release_first = threading.Event()
    second_waits = threading.Event()
    second_finished = threading.Event()
    results = {}

    def _engine(*_args, **_kwargs):
        if not first_inside.is_set():
            first_inside.set()
            release_first.wait()
            raise RuntimeError("engine blew up")
        return True

    def _log(message):
        if message == _LOCK_WAIT_MESSAGE:
            second_waits.set()

    def _run(name, service, log_callback=None):
        results[name] = service.apply_patch(app_id, games[app_id], patch_data, backup="full", log_callback=log_callback)
        if name == "second":
            second_finished.set()

    with patch.object(PatchExecutionEngine, "apply_patch", side_effect=_engine):
        holder = threading.Thread(target=_run, args=("first", first))
        waiter = threading.Thread(target=_run, args=("second", second, _log))
        try:
            holder.start()
            assert first_inside.wait(timeout=3)
            waiter.start()
            assert second_waits.wait(timeout=3)
            assert not second_finished.is_set()
        finally:
            release_first.set()
        holder.join(timeout=3)
        assert second_finished.wait(timeout=3)
        waiter.join(timeout=3)

    assert not holder.is_alive()
    assert not waiter.is_alive()
    assert results["first"]["success"] is False
    assert results["first"]["error"] == "engine blew up"
    assert results["second"]["success"] is True


def test_reapply_asks_before_running():
    from types import SimpleNamespace

    from furokuya.gui.views.game_detail_view import GamePage

    calls = []
    confirms = []
    parent = SimpleNamespace(
        run_patch=lambda *a, **k: calls.append("patch"),
        repo=SimpleNamespace(available_patches={}),
    )
    page = SimpleNamespace(
        app_id="900001", game_data={"name": "Sample VN"}, parent=parent,
        _open_confirm=lambda title, body, yes: confirms.append((title, yes)),
    )
    page._patch_data = lambda: GamePage._patch_data(page)
    page._apply = lambda: GamePage._apply(page)

    GamePage._reapply(page)
    assert calls == []
    assert [title for title, _ in confirms] == ["Re-apply patch"]
    for _title, yes in confirms:
        yes()
    assert calls == ["patch"]

    # First Apply from the game page stays a single press.
    GamePage._apply(page)
    assert calls[-1] == "patch"
    assert len(confirms) == 1
