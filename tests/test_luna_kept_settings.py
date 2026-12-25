"""Settings of LunaTranslator that a removal kept can be deleted later, with a question of their own."""

from unittest.mock import MagicMock

import pytest

from tests._window import body, footer, only_dialog, open_window, pump
from vnpatchmanager import luna, steam_guard
from vnpatchmanager.gui import dialogs, jobs


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    # Steam's files are not touched, so a running Steam does not matter.
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    with open_window() as window:
        yield window


@pytest.fixture
def install():
    """An installed LunaTranslator with settings."""
    exe = luna.luna_exe_path()
    for path in (exe, exe.parent / "userconfig" / "history.db", exe.parent / "cache" / "model.bin"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    return luna.luna_install_dir()


def remove_and_keep(app):
    luna.remove_luna(config=app.config_manager.config)
    app._open_settings()
    app.update()


def test_what_counts_as_kept(install):
    assert not luna.has_kept_settings()  # still installed
    luna.remove_luna()
    assert luna.has_kept_settings()
    luna.remove_luna(wipe_userconfig=True)
    assert not luna.has_kept_settings()


@pytest.mark.parametrize("name", ["lunatranslator-userconfig.vnpm-keep", "lunatranslator-settings.vnpm-found"])
def test_settings_beside_the_install_folder_count(name):
    folder = luna.luna_install_dir().parent / name
    folder.mkdir(parents=True)
    assert luna.has_kept_settings()
    luna.remove_luna(wipe_userconfig=True)
    assert not folder.exists() and not luna.has_kept_settings()


def test_the_button_deletes_kept_settings_after_its_own_question(app, install):
    remove_and_keep(app)
    button = app._btn_luna_remove
    assert (button.cget("text"), button.cget("state")) == ("Delete settings", "normal")
    assert "still kept" in app.lbl_luna_status.cget("text")
    wrapper = luna.luna_wrapper_path().read_bytes()

    button.invoke()
    dialog = only_dialog(app)
    assert dialog.title == "Delete LunaTranslator settings?" and "translation history too" in body(dialog)
    assert dialog.button_texts() == ["Cancel", "Delete settings"] and dialog.focus_index == 0
    dialog.press("Cancel")
    assert luna.has_kept_settings()

    button.invoke()
    only_dialog(app).press("Delete settings")
    pump(app, lambda: not jobs.running(app))
    assert not install.exists() and "settings deleted" in footer(app)
    assert (button.cget("text"), button.cget("state")) == ("Remove", "disabled")
    assert "luna" not in app.config_manager.config and dialogs.open_dialogs(app) == []
    assert luna.luna_wrapper_path().read_bytes() == wrapper  # a launch option that still names it works


def test_a_failure_is_shown_and_keeps_the_button(app, install, monkeypatch):
    remove_and_keep(app)
    monkeypatch.setattr(luna, "luna_is_running", lambda *_a: True)
    app.run_luna_delete_settings()
    pump(app, lambda: not jobs.running(app))
    assert "running" in body(only_dialog(app)) and install.exists()
    assert app._btn_luna_remove.cget("state") == "normal"


def test_a_new_install_is_not_deleted(app, install, monkeypatch):
    app.run_luna_delete_settings()
    pump(app, lambda: not jobs.running(app))
    assert "installed again" in footer(app) and luna.luna_is_installed()


def test_an_installed_one_still_asks_to_remove_it(app, install):
    app.run_luna_remove = MagicMock()
    app._open_settings()
    assert app._btn_luna_remove.cget("text") == "Remove"
    app._btn_luna_remove.invoke()
    assert only_dialog(app).title == "Remove LunaTranslator?"
