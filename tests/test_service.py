"""One action at a time on a game, each with the settings it began with."""

import threading
from contextlib import contextmanager

import pytest

from tests._games import APP_ID, make_patch, make_steam_game
from furokuya import service as service_module
from furokuya.config_manager import ConfigManager
from furokuya.install_lock import install_lock
from furokuya.service import FurokuyaService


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
