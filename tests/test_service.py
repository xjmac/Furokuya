"""What the window does to a game: one action at a time, each with the settings it began with. And which games are listed."""

import hashlib
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tests._games import APP_ID, make_patch, make_steam_game
from tests._library import listed
from furokuya import install_lock as install_lock_module
from furokuya import service as service_module
from furokuya.config_manager import ConfigManager
from furokuya.install_lock import install_lock
from furokuya.patch_execution import PatchExecutionEngine
from furokuya.service import _LOCK_WAIT_MESSAGE, FurokuyaService


@contextmanager
def _busy(folder):
    """Another Furokuya works on the game until ``release`` is set."""
    holding, release = threading.Event(), threading.Event()

    def hold():
        with install_lock(folder):
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert holding.wait(5)
        yield release
    finally:
        release.set()
        holder.join(5)


def test_an_action_gives_up_on_a_game_that_stays_busy(tmp_path, monkeypatch):
    monkeypatch.setattr(service_module, "_LOCK_WAIT_SECONDS", 0.3)
    with _busy(tmp_path):
        result = FurokuyaService()._run_mutation(
            str(tmp_path), None, lambda _log: pytest.fail("the engine ran without the lock")
        )
    assert result["success"] is False
    assert result["error_code"] == "install_busy"
    assert any("Waiting" in line for line in result["logs"])


def test_settings_changed_while_an_action_waits_do_not_reach_it(tmp_path):
    """The patch was then copied as from another source."""
    game = make_steam_game(tmp_path)
    service = FurokuyaService()
    service.config_manager.config["mode"] = "local"

    with _busy(game) as release:
        def change_settings(message):
            if message == service_module._LOCK_WAIT_MESSAGE:
                ConfigManager().update_and_save({"mode": "smb", "smb_server": "nas.example", "smb_share": "VNShare"})
                service.config_manager.load_config()
                assert service.config_manager.config["mode"] == "smb"
                release.set()

        result = service.apply_patch(
            APP_ID, {"name": "Sample VN", "path": str(game), "steam_app_id": APP_ID, "library_path": str(tmp_path / "Steam")},
            make_patch(tmp_path, {"game.exe": b"PATCHED"}), backup="full", log_callback=change_settings,
        )
    assert result["success"] is True, result
    assert (game / "game.exe").read_bytes() == b"PATCHED"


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
