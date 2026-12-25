"""LunaTranslator, waiting Steam changes, shortcuts and settings: a failure is said in a dialog and in the footer."""

import json
from unittest.mock import MagicMock

import pytest

from tests._window import APP_ID, body, footer, make_game, only_dialog, open_window, pump
from vnpatchmanager import luna, steam_guard, steam_launch_options
from vnpatchmanager.gui import dialogs, jobs
from vnpatchmanager.gui.app_window import CONFIG_NOT_SAVED_NOTE
from vnpatchmanager.gui.theme import COLOR_STATUS_PATCHED

CLEAR = {"kind": "clear_luna", "wrapper_path": "/w/luna-launch"}


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(luna, "luna_is_running", lambda *_a: False)
    with open_window() as window:
        yield window


def _fails(message):
    return MagicMock(side_effect=OSError(message))


def _finished(app):
    pump(app, lambda: not jobs.busy(app))


# ------------------------------------------------------------ LunaTranslator


@pytest.mark.parametrize("action", ["install_luna", "update_luna"])
def test_a_download_that_fails(app, monkeypatch, action):
    monkeypatch.setattr(luna, action, _fails("No space left on device"))
    app.config_manager.update_and_save = MagicMock(return_value=True)
    app.run_luna_install() if action == "install_luna" else app.run_luna_update()
    _finished(app)
    assert only_dialog(app).title == "LunaTranslator" and "No space left on device" in body(only_dialog(app))
    assert "No space left on device" in footer(app)
    app.config_manager.update_and_save.assert_not_called()


def test_an_install_that_works_but_is_not_remembered(app, monkeypatch):
    monkeypatch.setattr(luna, "install_luna", lambda **_kw: {"version": "v9"})
    app.config_manager.update_and_save = MagicMock(return_value=False)
    app.run_luna_install()
    _finished(app)
    assert footer(app) == "LunaTranslator v9 installed." + CONFIG_NOT_SAVED_NOTE
    assert app.lbl_status.cget("text_color") != COLOR_STATUS_PATCHED


def test_a_removal_that_fails(app, monkeypatch):
    monkeypatch.setattr(luna, "remove_luna", _fails("Read-only file system"))
    app.run_luna_remove(wipe_userconfig=False)
    _finished(app)
    assert "Read-only file system" in body(only_dialog(app)) and "Read-only file system" in footer(app)


def test_luna_started_while_the_removal_was_getting_ready(app, monkeypatch):
    remove = MagicMock()
    monkeypatch.setattr(luna, "remove_luna", remove)
    answers = iter([False, True])
    monkeypatch.setattr(luna, "luna_is_running", lambda *_a: next(answers, True))
    app.run_luna_remove(wipe_userconfig=True)
    _finished(app)
    remove.assert_not_called()
    assert "Close it before removing it" in body(only_dialog(app)) and "Close it before removing it" in footer(app)


def test_a_removal_whose_launch_options_stay(app, monkeypatch):
    """LunaTranslator goes all the same: a stub in its place starts the games."""
    monkeypatch.setattr(steam_launch_options, "clear_luna_launch_options", _fails("localconfig.vdf is locked"))
    remove = MagicMock(return_value={"removed": True})
    monkeypatch.setattr(luna, "remove_luna", remove)
    app.run_luna_remove(wipe_userconfig=False)
    _finished(app)
    remove.assert_called_once()
    assert "localconfig.vdf is locked" in body(only_dialog(app))
    assert "1 Steam file(s) could not be cleared" in footer(app) and "keeps those games launching" in footer(app)


def test_a_removal_that_is_not_remembered(app, monkeypatch):
    cleared = {"success": True, "changed": 1, "errors": []}
    monkeypatch.setattr(steam_launch_options, "clear_luna_launch_options", lambda **_kw: cleared)
    monkeypatch.setattr(luna, "remove_luna", lambda **_kw: {"removed": True})
    app.config_manager.update_and_save = MagicMock(return_value=False)
    app.run_luna_remove(wipe_userconfig=False)
    _finished(app)
    assert footer(app) == "LunaTranslator removed." + CONFIG_NOT_SAVED_NOTE


# ------------------------------------------------------------ waiting Steam changes


def test_waiting_changes_that_cannot_be_applied(app, monkeypatch):
    steam_guard.queue_change(CLEAR)
    monkeypatch.setattr(steam_guard, "apply_pending_changes", _fails("the disk is gone"))
    app._apply_pending_steam_changes()
    _finished(app)
    said = "The pending Steam changes could not be applied: the disk is gone"
    assert only_dialog(app).title == "Pending Steam changes" and said in body(only_dialog(app))
    assert footer(app) == said
    assert len(steam_guard.load_pending()) == 1


def test_a_waiting_change_that_fails(app, monkeypatch):
    steam_guard.queue_change(CLEAR)
    monkeypatch.setattr(steam_guard, "default_handlers", lambda *_a: {"clear_luna": lambda _change: (False, "file is damaged")})
    app._apply_pending_steam_changes()
    _finished(app)
    assert "file is damaged" in body(only_dialog(app)) and "1 pending Steam change(s) failed." in footer(app)


# ------------------------------------------------------------ shortcuts


@pytest.mark.parametrize("how", ["refused", "crashed"])
def test_a_shortcut_that_cannot_be_removed(app, tmp_path, how):
    problem = "shortcuts.vdf cannot be read"
    app.non_steam_manager.remove_non_steam_game = (
        _fails(problem) if how == "crashed" else MagicMock(return_value=(False, problem))
    )
    app.refresh_data = MagicMock()
    app.run_remove_non_steam("3000000001", {**make_game(tmp_path), "is_non_steam": True})
    _finished(app)
    assert only_dialog(app).title == "Could not remove the shortcut" and problem in body(only_dialog(app))
    assert problem in footer(app) and app.lbl_status.cget("text_color") != COLOR_STATUS_PATCHED
    app.refresh_data.assert_not_called()  # the library is the same
    assert not app._rescan_pending


# ------------------------------------------------------------ settings


def test_settings_that_cannot_be_read(vnpm_isolation):
    """The file is there, but reading it fails. It must not be taken for no settings at all."""
    settings = vnpm_isolation.config_file
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.mkdir()
    with open_window() as app:
        pump(app, lambda: app.config_banner.grid_info())
        shown = app.lbl_config_warning.cget("text")
        assert "will not save them over it unless you save Settings" in shown
        assert not dialogs.open_dialogs(app)
        app.btn_dismiss_config_warning.invoke()
        assert not app.config_banner.grid_info()
    assert settings.is_dir()


def test_damaged_settings(vnpm_isolation):
    settings = vnpm_isolation.config_file
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text("{broken", encoding="utf-8")
    with open_window() as app:
        pump(app, lambda: app.config_banner.grid_info())
        assert "was damaged" in app.lbl_config_warning.cget("text")
    (moved,) = settings.parent.glob("config.json.corrupt-*")
    assert moved.read_text(encoding="utf-8") == "{broken"
    assert not settings.exists() or json.loads(settings.read_text(encoding="utf-8"))


def test_a_game_removed_meanwhile_is_no_crash(app, tmp_path):
    game = make_game(tmp_path)
    (tmp_path / f"game_{APP_ID}").rmdir()
    app.run_steam_restore(game)
    assert only_dialog(app).title == "Game not installed"
