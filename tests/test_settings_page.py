"""The settings page: every change is saved at once, and what is wrong is said where it can be put right."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests._window import APP_ID, body, footer, make_game, only_dialog, open_window, pump, setting, texts
from furokuya import luna, steam_guard
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_NEXT_TAB,
    ACTION_PREV_TAB,
    ACTION_RIGHT,
    ACTION_SCROLL_DOWN,
    ACTION_SELECT,
    ACTION_UP,
)
from furokuya.gui import dialogs
from furokuya.gui.file_picker import PathPicker, ShareFolder
from furokuya.gui.picker_parts import share_error
from furokuya.scan_status import COMPLETE, FAILED, ScanStatus
from furokuya.steamos_helper import SteamOSHelper

SHARE = {"smb_server": "nas.example", "smb_share": "VNShare", "smb_path": "Patches/EN", "smb_username": "vnuser"}


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    with open_window() as window:
        window.refresh_data = MagicMock()
        window._pad_in_hand = True
        yield window


def press(app, *actions):
    for action in actions:
        app._handle_controller_action(action)


def opened(app, section="patches", **config):
    app.config_manager.config.update(config)
    app._open_settings(section)
    app.update()
    return app._settings_page


def saved(key):
    return ConfigManager().config[key]


def names(page):
    return [item.name for item in page.items]


def said(page):
    return " ".join(texts(page._side))


# ------------------------------------------------------------ the patches


def test_without_a_folder_it_asks_for_one(app):
    page = opened(app)
    assert "Where are your patches?" in said(page) and names(page) == ["Choose a folder", "Use a network share"]
    press(app, ACTION_SELECT)
    assert only_dialog(app).title == "Where are your patches?"
    only_dialog(app).cancel()
    press(app, ACTION_RIGHT, ACTION_SELECT)
    assert only_dialog(app).place.name == "Network share"


def test_a_folder_that_is_chosen_is_saved_and_scanned(app, tmp_path):
    opened(app)
    press(app, ACTION_SELECT)
    only_dialog(app).finish(tmp_path)
    assert saved("local_path") == str(tmp_path) and saved("mode") == "local"
    app.refresh_data.assert_called_once()
    assert app._settings_page.card.name == tmp_path.name
    press(app, ACTION_SELECT)  # it starts in the folder Furokuya uses now
    assert only_dialog(app).folder == tmp_path
    only_dialog(app).cancel()
    app.refresh_data.assert_called_once()


def test_a_share_that_is_chosen_is_saved_with_its_login(app):
    page = opened(app, local_path="/home/user/patches")
    page.items[0].press()
    answer = {**SHARE, "smb_guest": False}
    answer.update({"smb_password": " two words "})
    only_dialog(app).finish(ShareFolder(answer))
    assert saved("mode") == "smb" and {key: saved(key) for key in answer} == answer
    assert saved("local_path") == "/home/user/patches"  # for the way back
    assert page.card.name == "EN" and "nas.example / VNShare / Patches" in said(page)
    assert "Signed in as vnuser." in said(page)
    assert names(page) == ["Choose another folder", "Change login", "Scan again"]


def test_changing_the_login_starts_with_the_questions_for_it(app):
    page = opened(app, mode="smb", **SHARE)
    with patch("furokuya.gui.file_picker.list_share_folder", return_value=([], [])):
        setting(app, "Change login").press()
        picker = only_dialog(app)
        assert picker._form is not None and picker._form.entries["smb_username"].get() == "vnuser"
        picker.cancel()
        page.items[0].press()
        picker = only_dialog(app)
        pump(app, lambda: picker._work is None)
        assert picker._form is None and picker.folder.as_posix() == "/Patches/EN"


@pytest.mark.parametrize("missing, told", [
    ({"smb_server": "", "smb_share": "", "smb_username": ""},
     "Fill in Server and Share. Fill in Username, or turn on Guest login."),
    ({"smb_share": ""}, "Fill in Share."),
    ({"smb_username": "  "}, "Fill in Username, or turn on Guest login."),
    ({"smb_username": "", "smb_guest": True}, ""),
    ({"smb_server": r"smb://nas.example/VNShare", "smb_share": ""}, ""),  # the scan takes it apart, too
])
def test_what_the_share_still_needs_is_named(app, missing, told):
    page = opened(app, mode="smb", **{**SHARE, **missing})
    assert ("The network share is not complete." in said(page)) is bool(told) and told in said(page)


def test_share_error_reads_a_config_without_the_keys():
    assert share_error({}).startswith("Fill in Server and Share.")


def test_a_guest_is_called_one(app):
    assert "Signed in as a guest." in said(opened(app, mode="smb", **{**SHARE, "smb_guest": True}))


@pytest.mark.parametrize("found, note", [(0, "No patches found"), (1, "1 patch found"), (9, "9 patches found")])
def test_the_number_of_patches_follows_the_scan(app, found, note):
    app.repo.scan_status = ScanStatus()
    page = opened(app, local_path="/home/user/patches")
    assert "found" not in said(page)
    app._begin_scan()
    app._refresh_settings("patches")
    assert "Looking for patches…" in said(page)
    app.repo.available_patches = {str(number): {} for number in range(found)}
    app.repo.scan_status = ScanStatus(COMPLETE)
    press(app, ACTION_RIGHT)
    app._scan_worker_done()
    assert note in said(page) and page.focused().name == "Scan again"  # the focus stays


def test_a_folder_the_scan_could_not_read_is_named(app):
    message = "The patch folder /home/user/patches was not found."
    app.repo.scan_status = ScanStatus(FAILED, "folder_missing", message)
    page = opened(app, local_path="/home/user/patches")
    assert message in said(page) and "found " not in said(page).replace(message, "")
    app.manual_scan = MagicMock()
    page.go_back()
    app._open_settings()
    setting(app, "Scan again").press()
    app.manual_scan.assert_called_once_with()


@pytest.mark.parametrize("folder", ["~nosuchuser", "~nosuchuser/patches", "relative"])
def test_a_folder_that_cannot_be_opened_can_be_changed(app, folder):
    page = opened(app, local_path=folder)
    assert page.card.name == Path(folder).name
    page.items[0].press()
    assert isinstance(only_dialog(app), PathPicker)


# ------------------------------------------------------------ the pictures


def typed(app, key):
    """The user types this into the field, which has the keyboard then."""
    page = opened(app, "artwork")
    page.entry_key.delete(0, "end")
    page.entry_key.insert(0, key)
    return page


def test_the_key_is_saved_when_its_field_is_left(app):
    app.steamgriddb_client.set_api_key = MagicMock()
    typed(app, " abc ").entry_key._entry.event_generate("<FocusOut>")
    assert saved("steamgriddb_api_key") == "abc"
    app.steamgriddb_client.set_api_key.assert_called_once_with("abc")
    app.refresh_data.assert_not_called()  # the library follows when the page closes
    press(app, ACTION_BACK)
    assert app._settings_page is None
    app.refresh_data.assert_called_once_with()


@pytest.mark.parametrize("leave", [
    lambda app: press(app, ACTION_BACK), lambda app: app._settings_page.strip.buttons[0].invoke(),
    lambda app: press(app, ACTION_NEXT_TAB), lambda app: app.tk.eval(app.protocol("WM_DELETE_WINDOW")),
], ids=["back", "done", "another section", "closing Furokuya"])
def test_no_way_out_loses_a_typed_key(app, leave):
    typed(app, "abc")
    leave(app)
    assert saved("steamgriddb_api_key") == "abc"


def test_a_key_that_cannot_be_one_is_refused_and_the_stored_one_stays(app):
    app.steamgriddb_client.set_api_key = MagicMock()
    app.config_manager.update_and_save({"steamgriddb_api_key": "stored"})
    page = typed(app, "two words")
    press(app, ACTION_BACK)
    assert app._settings_page is page and "not saved" in said(page) and "spaces" in said(page)
    assert saved("steamgriddb_api_key") == "stored" and page.entry_key.get() == "two words"
    app.geometry("1000x610")
    pump(app, lambda: page._built[0] == 1000)
    assert page.entry_key.get() == "two words" and "not saved" in said(page)
    app.steamgriddb_client.set_api_key.assert_not_called()
    press(app, ACTION_BACK)  # it was told, so now this leaves
    assert app._settings_page is None and saved("steamgriddb_api_key") == "stored"


def test_a_corrected_key_is_saved_on_the_way_out(app):
    page = typed(app, "two words")
    page.save_key()
    page.entry_key.delete(3, "end")
    page.go_back()
    assert app._settings_page is None and saved("steamgriddb_api_key") == "two"


def test_an_unchanged_key_saves_nothing(app):
    opened(app, "artwork", steamgriddb_api_key="abc")
    app.config_manager.update_and_save = MagicMock()
    press(app, ACTION_NEXT_TAB, ACTION_PREV_TAB, ACTION_BACK)
    app.config_manager.update_and_save.assert_not_called()
    app.refresh_data.assert_not_called()


@pytest.mark.parametrize("name, key", [("Adult pictures", "steamgriddb_nsfw"), ("Animated pictures", "steamgriddb_animated")])
def test_a_switch_is_saved_at_once(app, name, key):
    page = opened(app, "artwork")
    before = saved(key)
    assert names(page) == ["key", "Get a free key", "Adult pictures", "Animated pictures"]
    page._focus("items", names(page).index(name))
    press(app, ACTION_SELECT)
    assert saved(key) is not before
    setting(app, name).widget.switch.toggle()  # a click on the switch itself
    assert saved(key) is before


# ------------------------------------------------------------ typing


@pytest.fixture
def keyboard():
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show, \
            patch.object(SteamOSHelper, "hide_onscreen_keyboard") as hide:
        yield SimpleNamespace(show=show, hide=hide)


def test_only_a_press_or_a_tap_opens_the_keyboard(app, keyboard):
    page = opened(app, "artwork")
    press(app, ACTION_DOWN, ACTION_UP, ACTION_RIGHT, ACTION_LEFT)
    page.entry_key.focus_set()
    app.update()
    keyboard.show.assert_not_called()
    press(app, ACTION_SELECT)
    keyboard.show.assert_called_once_with()
    page._focus("items", 2)
    page.entry_key._entry.event_generate("<Button-1>")
    assert keyboard.show.call_count == 2 and page.focused().name == "key"


def test_back_and_the_arrows_end_typing_first(app, keyboard):
    page = opened(app, "artwork")
    app.focus_get = lambda: page.entry_key._entry
    press(app, ACTION_BACK)
    assert app._settings_page is page
    press(app, ACTION_DOWN)
    assert keyboard.hide.call_count == 2 and page.focused().name == "Adult pictures"
    app.focus_get = lambda: None
    press(app, ACTION_BACK)
    assert app._settings_page is None


def test_enter_in_the_field_presses_nothing(app, keyboard):
    page = opened(app, "artwork")
    page._focus("items", 1)
    app.focus_get = lambda: page.entry_key._entry
    with patch.object(page, "_get_key") as get_key:
        assert app._on_key_event(ACTION_SELECT, SimpleNamespace(keysym="Return", widget=page.entry_key)) == "break"
    get_key.assert_not_called()
    keyboard.hide.assert_called_once_with()


# ------------------------------------------------------------ LunaTranslator


def test_luna_can_be_installed_and_nothing_is_downloaded_before_that(app):
    with patch("furokuya.luna.requests.get") as download:
        page = opened(app, "luna")
        assert page.card.name == "Not installed" and names(page) == ["Install", "Official project"]
        download.assert_not_called()
    app.run_luna_install = MagicMock()
    press(app, ACTION_SELECT)
    app.run_luna_install.assert_called_once_with()


@pytest.mark.parametrize("found, told", [(None, "did not find protontricks-launch"), (("Flatpak", ["x"]), "(Flatpak)")])
def test_an_installed_luna_shows_its_version_and_what_starts_it(app, monkeypatch, found, told):
    monkeypatch.setattr(luna, "luna_is_installed", lambda *_a: True)
    monkeypatch.setattr(luna, "remember_protontricks_command", lambda *_a: found)
    page = opened(app, "luna", luna={"version": "10.4.2"})
    assert names(page) == ["Update", "Remove", "Official project"]
    assert "Version 10.4.2" in said(page) and told in said(page)


def test_links_open_through_the_helper(app):
    with patch("furokuya.gui.settings_page.open_link") as opener:
        opened(app, "artwork")
        setting(app, "Get a free key").press()
        opened(app, "luna")
        setting(app, "Official project").press()
    addresses = [call.args[1] for call in opener.call_args_list]
    assert addresses[0] == "https://www.steamgriddb.com/profile/preferences/api"
    assert addresses[1].startswith("https://github.com/")


# ------------------------------------------------------------ saving and leaving


def test_a_save_that_fails_is_told_and_the_next_one_clears_it(app):
    page = opened(app, "artwork")
    with patch.object(app.config_manager, "save_config", return_value=False):
        page.items[2].press()
    assert "could not be saved" in body(only_dialog(app)) and "could not be saved" in footer(app)
    only_dialog(app).press("OK")
    # A scan writes its own line, then says that it is done.
    app.lbl_status.configure(text="Showing 1 game.")
    app._rescan_finished(refreshed=False)
    assert "could not be saved" in footer(app)
    page.items[2].press()
    assert dialogs.open_dialogs(app) == [] and footer(app) == "Settings saved."


def test_back_leads_to_the_game_it_was_opened_from(app, tmp_path):
    page = app._open_game_page(APP_ID, make_game(tmp_path), make_game(tmp_path)["status_info"])
    opened(app)
    assert "Back to the game" in app.lbl_prompt_hints.cget("text")
    press(app, ACTION_BACK)
    assert app._focused_zone == "DETAIL" and app._game_page is page
    app._close_game_page()
    opened(app)
    assert "Back to the library" in app.lbl_prompt_hints.cget("text")


# ------------------------------------------------------------ moving, and the size of the window


def test_the_pad_reaches_every_part(app):
    page = opened(app, "artwork")
    assert page.zone == "items"
    press(app, ACTION_LEFT)
    assert page.zone == "column" and page.focused().name == "Artwork"
    press(app, *[ACTION_UP] * 4, ACTION_SELECT)
    assert page.section == "patches" and page.zone == "items"
    press(app, ACTION_UP)
    assert page.zone == "strip" and page.focused().name == "done"
    press(app, ACTION_DOWN)
    assert page.zone == "items"
    press(app, ACTION_UP, ACTION_SELECT)
    assert app._settings_page is None


def test_the_shoulder_buttons_go_round_the_sections(app):
    page = opened(app)
    seen = []
    for _ in range(9):
        press(app, ACTION_NEXT_TAB)
        seen.append(page.section)
    press(app, ACTION_PREV_TAB)
    assert seen == ["games", "library", "backups", "artwork", "steam", "luna", "updates", "advanced", "patches"] and page.section == "advanced"


@pytest.mark.parametrize("geometry", ["1280x800", "1000x610", "760x480"])
@pytest.mark.parametrize("section", ["patches", "games", "library", "backups", "artwork", "steam", "luna", "updates", "advanced"])
def test_everything_is_in_sight_when_it_has_the_focus(app, geometry, section):
    app.geometry(geometry)
    app.update()
    page = opened(app, section, mode="smb", **SHARE)
    pump(app, lambda: page._size() == page._built and page._size()[0] == int(geometry.split("x")[0]))
    if section == "patches":
        page.refresh("patches")
    for index in range(len(page.items)):
        page._focus("items", index)
        app.update()
        widget = page.items[index].widget
        left, top = widget.winfo_rootx(), widget.winfo_rooty()
        assert app.settings_host.winfo_rooty() <= top
        assert top + widget.winfo_height() <= app.hint_bar.winfo_rooty()
        assert left + widget.winfo_width() <= app.winfo_rootx() + app.winfo_width()


def test_the_triggers_reach_the_end_of_the_text(app):
    app.geometry("760x480")
    page = opened(app, "luna")
    pump(app, lambda: page._built[0] == 760)
    press(app, *[ACTION_SCROLL_DOWN] * 3)
    assert page.list._parent_canvas.yview()[1] == 1.0
