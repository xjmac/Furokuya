"""The Settings form: what is saved, what it says is missing, and that nothing typed is lost."""

from unittest.mock import MagicMock, patch

import pytest

from tests._window import body, footer, only_dialog, open_window
from vnpatchmanager import steam_guard
from vnpatchmanager.gui import dialogs
from vnpatchmanager.gui.settings_tab import share_error

SHARE = {"smb_server": "nas.example", "smb_share": "VNShare", "smb_username": "vnuser"}


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    with open_window() as window:
        window.refresh_data = MagicMock()
        window._open_settings()
        yield window


def fill(app, **fields):
    app._set_connection("smb")
    for key, text in fields.items():
        app.smb_entries[key].delete(0, "end")
        app.smb_entries[key].insert(0, text)


def shown(label):
    return label.cget("text") if label.grid_info() else ""


# ------------------------------------------------------------ the network share


@pytest.mark.parametrize("fields, said", [
    ({}, "Fill in Server and Share. Fill in Username, or turn on Guest login."),
    ({"smb_server": "nas.example", "smb_username": "vnuser"}, "Fill in Share."),
    ({"smb_share": "VNShare", "smb_username": "vnuser"}, "Fill in Server."),
    ({**SHARE, "smb_username": "  "}, "Fill in Username, or turn on Guest login."),
    (SHARE, ""),
    ({**SHARE, "smb_server": r"smb://nas.example/VNShare", "smb_share": ""}, ""),  # the scan takes it apart, too
])
def test_missing_share_fields_are_named(app, fields, said):
    fill(app, **fields)
    app.save_settings()
    assert shown(app.lbl_share_error) == said
    assert (said in footer(app)) and ("not complete" in footer(app)) is bool(said)
    # Also when Settings is opened again.
    app._close_settings()
    app.lbl_share_error.configure(text="")
    app._open_settings()
    assert shown(app.lbl_share_error) == said


def test_a_guest_login_needs_no_username(app):
    fill(app, smb_server="nas.example", smb_share="VNShare")
    app.switch_smb_guest.select()
    app.save_settings()
    assert shown(app.lbl_share_error) == ""


def test_a_local_folder_does_not_ask_for_a_share(app, tmp_path):
    fill(app)
    app.save_settings()
    app._set_connection("local")
    app.lbl_status.configure(text="")
    app.entry_local_path.insert(0, str(tmp_path))
    app.save_settings()
    assert shown(app.lbl_share_error) == "" and "share" not in footer(app)


def test_share_error_reads_a_config_without_the_keys():
    assert share_error({}).startswith("Fill in Server and Share.")


def test_spaces_around_the_fields_go_but_those_of_the_password_stay(app):
    fill(app, **{key: f"  {text} " for key, text in SHARE.items()}, smb_path=" Patches ", smb_password=" two words ")
    app.entry_sgdb_key.insert(0, " abc ")
    app.save_settings()
    saved = app.config_manager.config
    expected = {**SHARE, "smb_path": "Patches", "smb_password": " two words "}
    assert {key: saved[key] for key in expected} == expected
    assert {key: app.smb_entries[key].get() for key in expected} == expected
    assert saved["steamgriddb_api_key"] == app.entry_sgdb_key.get() == "abc"


def test_empty_fields_keep_their_hint(app):
    for _ in range(2):
        assert app.smb_entries["smb_username"]._entry.get() == "Required"
        app.save_settings()
        app._reset_settings_form()


@pytest.mark.parametrize("folder", ["~nosuchuser", "~nosuchuser/patches"])
def test_a_home_folder_of_nobody_can_be_saved_and_browsed(app, folder):
    app.entry_local_path.insert(0, folder)
    app.save_settings()
    assert app.config_manager.config["local_path"] == folder and "does not exist" in footer(app)
    app._browse_local_path()
    assert only_dialog(app).title == "Choose the patch folder"


# ------------------------------------------------------------ leaving Settings


def leave(app, answer):
    app._request_close_settings()
    only_dialog(app).press(answer)


def test_a_saved_form_is_not_edited(app):
    fill(app, **{key: f" {text} " for key, text in SHARE.items()}, smb_password=" x ")
    app.entry_sgdb_key.insert(0, " abc ")
    assert app.save_settings() is True
    assert not app._settings_has_unsaved_edits()
    app._request_close_settings()
    assert dialogs.open_dialogs(app) == [] and not app._settings_open


def test_a_refused_key_keeps_the_form_open(app):
    app.entry_sgdb_key.insert(0, "two words")
    fill(app, **SHARE)
    leave(app, "Save")
    assert "API key" in body(only_dialog(app)) and app._settings_open
    assert app.entry_sgdb_key.get() == "two words" and app._settings_has_unsaved_edits()
    assert app.config_manager.config["smb_server"] == "nas.example"  # the rest is saved


def test_a_failed_save_keeps_the_form_open_until_one_works(app):
    fill(app, **SHARE)
    with patch.object(app.config_manager, "save_config", return_value=False):
        leave(app, "Save")
    assert "could not be saved" in body(only_dialog(app)) and app._settings_open
    only_dialog(app).press("OK")
    assert app._settings_has_unsaved_edits()  # not on the disk
    leave(app, "Save")
    assert not app._settings_open and not app._settings_has_unsaved_edits()


def test_discard_ends_the_question_after_a_failed_save(app):
    fill(app, **SHARE)
    with patch.object(app.config_manager, "save_config", return_value=False):
        assert app.save_settings() is False
    only_dialog(app).press("OK")
    leave(app, "Discard")
    assert not app._settings_open and not app._settings_has_unsaved_edits()
