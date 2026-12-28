"""Which game a job is about: not installed and not listed are two things, and settings hold for one job."""

import json
import threading

import pytest

from tests._games import APP_ID, make_patch, make_steam_game
from furokuya import ipc_service
from furokuya.backup_manager import BackupManager
from furokuya.config_manager import ConfigManager
from furokuya.install_lock import install_lock
from furokuya.ipc_service import GAME_NOT_INSTALLED_ERROR_CODE, GAME_NOT_LISTED_ERROR_CODE, FurokuyaService
from furokuya.patch_execution import PatchExecutionEngine
from furokuya.steam_scanner import SteamScanner

LISTED = {APP_ID: {"is_vn": True, "has_18plus_en_patch": True}}
JOBS = ("apply_patch", "restore_backup", "restore_via_steam", "fix_codecs")


@pytest.fixture
def game(tmp_path):
    return make_steam_game(tmp_path)


@pytest.fixture
def service(tmp_path, game, monkeypatch):
    """The real service on an invented Steam library with one listed game and its patch."""
    (tmp_path / "Steam" / "userdata").mkdir()
    service = FurokuyaService()
    monkeypatch.setattr(service.steam_scanner, "get_steam_root", lambda: tmp_path / "Steam")
    monkeypatch.setattr(type(service.steam_scanner), "get_steam_root", staticmethod(lambda: tmp_path / "Steam"))
    monkeypatch.setattr(PatchExecutionEngine, "_spawn_steam_validate", staticmethod(lambda *_a, **_kw: True))
    service.vndb_scanner.bundled_db = LISTED
    patch_data = make_patch(tmp_path, {"game.exe": b"PATCHED"})

    def refresh(**_kwargs):
        service.repo.available_patches = {APP_ID: patch_data}

    monkeypatch.setattr(service.repo, "refresh_patches", refresh)
    service.patch_data = patch_data
    return service


@pytest.mark.parametrize("job", JOBS)
def test_a_game_steam_does_not_have(service, job):
    service.repo.refresh_patches = lambda **_kw: None
    service.repo.available_patches = {"900002": service.patch_data}
    result = getattr(service, job)("900002")
    assert (result["success"], result["error_code"]) == (False, GAME_NOT_INSTALLED_ERROR_CODE)
    assert result["error"] == "Game 900002 is not installed"


@pytest.mark.parametrize("job", JOBS)
def test_a_game_whose_folder_was_deleted(service, game, job):
    game.rename(game.with_name("elsewhere"))
    assert getattr(service, job)(APP_ID)["error_code"] == GAME_NOT_INSTALLED_ERROR_CODE


@pytest.mark.parametrize("job", ["apply_patch", "fix_codecs"])
def test_a_game_the_library_leaves_out(service, game, job):
    service.vndb_scanner.bundled_db = {}
    result = getattr(service, job)(APP_ID)
    assert (result["success"], result["error_code"]) == (False, GAME_NOT_LISTED_ERROR_CODE)
    assert "Sample VN is installed, but Furokuya does not list it" in result["error"]
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


@pytest.mark.parametrize("job", ["restore_backup", "restore_via_steam"])
def test_a_patched_game_that_vndb_no_longer_lists_can_be_restored(service, game, job):
    assert service.apply_patch(APP_ID, full_backup=True)["success"] is True
    assert (game / "game.exe").read_bytes() == b"PATCHED"
    service.vndb_scanner.bundled_db = {}
    entry = service.scan_games()[APP_ID]
    assert (entry["is_patched"], entry["has_backup"], entry["has_vndb_18_patch"]) == (True, True, False)
    result = getattr(service, job)(APP_ID)
    assert result["success"] is True, result
    if job == "restore_backup":  # the other one leaves the replaced file to Steam
        assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE"


def test_a_withdrawn_game_is_listed_by_its_marker_or_its_backup(service, game):
    service.vndb_scanner.bundled_db = {}
    assert service.scan_games() == {}
    marker = game / ".patch_applied.json"
    marker.write_text("{}")
    assert list(service.scan_games()) == [APP_ID]
    marker.unlink()
    BackupManager.create_backup(game, APP_ID, "Sample VN")
    entry = service.scan_games()[APP_ID]
    assert (entry["is_patched"], entry["has_backup"]) == (False, True)


def test_a_listed_game_is_never_called_not_listed(service, game):
    """The jobs take every game the list shows."""
    assert service.apply_patch(APP_ID, full_backup=True)["success"] is True
    service.vndb_scanner.bundled_db = {}
    for job in JOBS:
        assert getattr(service, job)(APP_ID).get("error_code") != GAME_NOT_LISTED_ERROR_CODE, job


# ------------------------------------------------------------ one set of settings per job


def _patches_in(folder):
    (folder / "one").mkdir(parents=True)
    (folder / "one" / "game.exe").write_bytes(b"PATCHED")
    (folder / "one" / "patch.json").write_text(json.dumps({
        "steam_app_id": APP_ID,
        "actions": [{"type": "copy_file", "source": "game.exe", "destination": "{game_dir}/game.exe"}],
    }))


@pytest.fixture
def configured(tmp_path, game, monkeypatch, furokuya_isolation):
    """The real service with a real patch folder in its settings."""
    (tmp_path / "Steam" / "userdata").mkdir()
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: tmp_path / "Steam"))
    folder = tmp_path / "patches"
    _patches_in(folder)
    window = ConfigManager()
    window.update_and_save({"mode": "local", "local_path": str(folder)})
    service = FurokuyaService()
    service.vndb_scanner.bundled_db = LISTED
    service.window = window
    return service


def test_settings_changed_while_the_job_waits_do_not_reach_it(configured, game):
    """``get_status`` reads the settings again at any time. The patch was then copied as from another source."""
    def change_settings(message):
        if message == ipc_service._LOCK_WAIT_MESSAGE:
            configured.window.update_and_save({"mode": "smb", "smb_server": "nas.example", "smb_share": "VNShare"})
            assert configured.get_status()["mode"] == "smb"
            release.set()

    release, holding = threading.Event(), threading.Event()

    def hold():
        with install_lock(game):
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(5)
    result = configured.apply_patch(APP_ID, full_backup=True, log_callback=change_settings)
    holder.join(5)
    assert result["success"] is True, result
    assert (game / "game.exe").read_bytes() == b"PATCHED"


def test_settings_changed_during_the_scan_do_not_reach_it_either(configured, monkeypatch):
    seen = []
    publish = configured.repo._publish

    def publish_and_change(found):
        publish(found)
        configured.config_manager.config["mode"] = "smb"

    monkeypatch.setattr(configured.repo, "_publish", publish_and_change)
    monkeypatch.setattr(
        PatchExecutionEngine, "apply_patch",
        staticmethod(lambda _game, _patch, settings, log_callback, full_backup: seen.append(settings.config["mode"]) or True),
    )
    assert configured.apply_patch(APP_ID, full_backup=True)["success"] is True
    assert seen == ["local"]
