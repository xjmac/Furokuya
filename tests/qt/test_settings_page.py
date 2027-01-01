"""The settings page: every change is saved at once, and what is wrong is said where it can be put right."""

import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent

from furokuya import backup_choice, luna, origin, places, steam_connection, steam_guard, titles
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_NEXT_TAB,
    ACTION_PREV_TAB,
    ACTION_RIGHT,
    ACTION_SCAN,
    ACTION_SCROLL_DOWN,
    ACTION_SELECT,
    ACTION_UP,
)
from furokuya.qt import dialogs, links, settings_page
from furokuya.qt.file_picker import PathPicker, ShareFolder
from furokuya.qt.theme import COLOR_ERROR
from furokuya.scan_status import COMPLETE, FAILED, ScanStatus
from furokuya.steamos_helper import SteamOSHelper
from furokuya.updater import Release
from tests.qt.helpers import click, find, press_key, resize, seek, type_text, wait_until

SHARE = {"smb_server": "nas.example", "smb_share": "VNShare", "smb_path": "Patches/EN", "smb_username": "vnuser"}
SECTIONS = ["patches", "games", "library", "backups", "artwork", "steam", "luna", "updates", "advanced"]


@pytest.fixture
def app(empty, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    host = empty.host
    monkeypatch.setattr(host, "refresh_data", MagicMock())
    host._input.app_focused = True
    host._pad_in_hand = True
    host.shown = empty
    return host


@pytest.fixture
def keyboard():
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show, \
            patch.object(SteamOSHelper, "hide_onscreen_keyboard") as hide:
        yield SimpleNamespace(show=show, hide=hide)


def press(app, *actions):
    for action in actions:
        app._handle_pad_action(action)


def opened(app, section="patches", **config):
    app.config_manager.config.update(config)
    app._open_settings(section)
    wait_until(lambda: not app._settings_page.working() and seek(app.shown, "pageList") is not None)
    return app._settings_page


def saved(key):
    return ConfigManager().config[key]


def names(page):
    return [item.name for item in page.items]


def rows(page):
    return [part.row() for part in page.view.parts]


def said(page):
    """What stands on the right side, also out of sight."""
    return " ".join(str(row.get(name) or "") for row in rows(page) for name in ("text", "name", "below", "end")).replace("\n", " ")


def card(page):
    return next(row for row in rows(page) if row["key"] == "card")


def setting(page, name):
    return next(item for item in page.items if item.name == name)


def picker(app):
    (page,) = dialogs.open_overlays(app)
    assert isinstance(page, PathPicker)
    wait_until(lambda: not page.working() and page._waiting is None)
    return page


def hints(app):
    return app.shell._hint_rows


# ------------------------------------------------------------ the patches


def test_without_a_folder_it_asks_for_one(app):
    page = opened(app)
    assert "Where are your patches?" in said(page) and names(page) == ["Choose a folder", "Use a network share"]
    press(app, ACTION_SELECT)
    assert picker(app).title == "Where are your patches?"
    picker(app).cancel()
    press(app, ACTION_RIGHT, ACTION_SELECT)
    assert picker(app).place.name == "Network share"


def test_a_folder_that_is_chosen_is_saved_and_scanned(app, tmp_path):
    page = opened(app)
    press(app, ACTION_SELECT)
    picker(app).finish(tmp_path)
    assert saved("local_path") == str(tmp_path) and saved("mode") == "local"
    app.refresh_data.assert_called_once()
    assert card(page)["name"] == tmp_path.name and names(page) == ["Choose another folder", "Scan again"]
    press(app, ACTION_SELECT)  # it starts in the folder Furokuya uses now
    assert picker(app).folder == tmp_path
    picker(app).cancel()
    app.refresh_data.assert_called_once()


def test_a_share_that_is_chosen_is_saved_with_its_login(app):
    page = opened(app, local_path="/home/deck/patches")
    page.items[0].press()
    answer = {**SHARE, "smb_guest": False, "smb_password": " two words "}
    picker(app).finish(ShareFolder(answer))
    assert saved("mode") == "smb" and {key: saved(key) for key in answer} == answer
    assert saved("local_path") == "/home/deck/patches"  # for the way back
    assert card(page)["name"] == "EN" and card(page)["below"] == "nas.example / VNShare / Patches"
    assert "Signed in as vnuser." in said(page) and "two words" not in said(page)
    assert names(page) == ["Choose another folder", "Change login", "Scan again"]


def test_changing_the_login_starts_with_the_questions_for_it(app):
    page = opened(app, mode="smb", **SHARE)
    with patch("furokuya.qt.file_picker.list_share_folder", return_value=([], [])):
        setting(page, "Change login").press()
        shown = picker(app)
        assert shown._form is not None and shown.field_text("smb_username") == "vnuser"
        shown.cancel()
        page.items[0].press()
        assert picker(app)._form is None and picker(app).folder.as_posix() == "/Patches/EN"


@pytest.mark.parametrize("missing, told", [
    ({"smb_server": "", "smb_share": "", "smb_username": ""},
     "Fill in Server and Share. Fill in Username, or turn on Guest login."),
    ({"smb_share": ""}, "Fill in Share."),
    ({"smb_username": "", "smb_guest": True}, ""),
])
def test_what_the_share_still_needs_is_named(app, missing, told):
    page = opened(app, mode="smb", **{**SHARE, **missing})
    assert ("The network share is not complete." in said(page)) is bool(told) and told in said(page)
    assert ("Signed in as a guest." in said(page)) is bool(missing.get("smb_guest"))


@pytest.mark.parametrize("found, note", [(0, "No patches found"), (1, "1 patch found"), (9, "9 patches found")])
def test_the_number_of_patches_follows_the_scan(app, found, note):
    app.repo.scan_status = ScanStatus()
    page = opened(app, local_path="/home/deck/patches")
    assert card(page)["end"] == ""
    app._scan_running = True
    app.refresh_settings("patches")
    assert card(page)["end"] == "Looking for patches…"
    app.repo.available_patches = {str(number): {} for number in range(found)}
    app.repo.scan_status, app._scan_running = ScanStatus(COMPLETE), False
    press(app, ACTION_RIGHT)
    app.refresh_settings("patches")
    assert card(page)["end"] == note and page.focused().name == "Scan again"  # the focus stays


def test_a_folder_the_scan_could_not_read_is_named(app, monkeypatch):
    message = "The patch folder /home/deck/patches was not found."
    app.repo.scan_status = ScanStatus(FAILED, "folder_missing", message)
    monkeypatch.setattr(app, "manual_scan", MagicMock())
    app.lbl_status.configure(text=message, text_color=COLOR_ERROR)
    assert app.status.stripAction == "Open Settings"
    page = opened(app, local_path="/home/deck/patches")
    assert message in said(page) and card(page)["end"] == ""
    assert app.status.stripAction == "Dismiss"  # Settings is open already
    setting(page, "Scan again").press()
    app.manual_scan.assert_called_once_with()
    page.go_back()
    assert app.status.stripAction == "Open Settings"


@pytest.mark.parametrize("folder", ["~nosuchuser", "~nosuchuser/patches", "relative"])
def test_a_folder_that_cannot_be_opened_can_be_changed(app, folder):
    page = opened(app, local_path=folder)
    assert card(page)["name"] == Path(folder).name
    page.items[0].press()
    picker(app).cancel()


def test_the_way_to_a_folder_begins_with_its_drive_and_never_waits_for_one(app, monkeypatch):
    answers = threading.Event()

    def slow(*_args, **_kw):
        assert answers.wait(30)
        return [places.Place(places.FOLDER, "card", "SD card", Path("/run/media/deck/x"))]

    monkeypatch.setattr(places, "device_places", slow)
    app.config_manager.config["local_path"] = "/run/media/deck/x/VN/patches"
    app._open_settings()
    page = app._settings_page
    assert card(page)["name"] == "patches"  # at once
    press(app, ACTION_RIGHT)
    answers.set()
    wait_until(lambda: not page.working())
    assert card(page)["below"] == "SD card / VN" and page.focused().name == "Scan again"


# ------------------------------------------------------------ the folders with games


def test_folders_with_games_are_added_and_removed(app, tmp_path, monkeypatch):
    page = opened(app, "games")
    assert "Where are your games?" in said(page) and names(page) == ["Add a folder"]
    for name in ("Harbor", "Lantern", "Harbor"):  # the same one twice
        (tmp_path / name).mkdir(exist_ok=True)
        setting(page, "Add a folder").press()
        picker(app).finish(tmp_path / name)
    folders = [str(tmp_path / "Harbor"), str(tmp_path / "Lantern")]
    assert saved("game_folders") == folders and names(page) == ["Look for games", "Add a folder", *folders]
    app.refresh_data.assert_not_called()
    page._focus("items", 2)
    assert hints(app)[0] == ("A", "Remove from the list")
    press(app, ACTION_SELECT)
    assert saved("game_folders") == folders[1:] and (tmp_path / "Harbor").is_dir()
    monkeypatch.setattr(app, "open_add_game", MagicMock())
    page = opened(app, "games")
    press(app, ACTION_SELECT)
    app.open_add_game.assert_called_once_with()


def test_folders_marked_as_no_game_can_come_back(app):
    answers = {"/home/deck/a": {"no_game": True}, "/home/deck/b": {"exe": "x.exe"}, "/home/deck/c": {"no_game": True}}
    page = opened(app, "games", game_answers=answers)
    assert "2 folders are marked" in said(page)
    setting(page, "Show them again").press()
    assert saved("game_answers") == {"/home/deck/b": {"exe": "x.exe"}} and "marked" not in said(page)


# ------------------------------------------------------------ the library and the backups


def test_the_choice_of_libraries_counts_at_once(app, monkeypatch):
    begun = MagicMock()
    monkeypatch.setattr(app.library, "start_anew", begun)
    page = opened(app, "library")
    looks = lambda: {row["text"]: row["look"] for row in rows(page) if row["kind"] == "button"}  # noqa: E731
    assert looks()["All together"] == "primary" and looks()["English"] == "primary"
    press(app, ACTION_RIGHT, ACTION_RIGHT, ACTION_SELECT)
    assert saved(origin.LIBRARIES_KEY) == origin.ONLY_WESTERN and page.focused().name == "Only Western"
    assert looks()["Only Western"] == "primary" and looks()["All together"] == "plain"
    assert "Western means English" in said(page) and "Nothing changes in Steam" in said(page)
    begun.assert_called_once_with()
    monkeypatch.setattr(app.library.tab_logic, "left_out", lambda _games: "Only Western visual novels are shown.")
    page.refresh("library")
    assert "Only Western visual novels are shown." in said(page)
    press(app, ACTION_DOWN, ACTION_SELECT)
    assert saved(titles.TITLES_KEY) in titles.CHOICES and saved(titles.TITLES_KEY) != titles.ENGLISH
    begun.assert_called_once_with()


def test_each_kind_of_game_has_its_own_backup(app):
    page = opened(app, "backups")
    setting(page, "Games from Steam: No backup").press()
    setting(page, "Other games: Full backup").press()
    config = ConfigManager().config
    assert backup_choice.chosen(config, False) == "none" and backup_choice.chosen(config, True) == "full"
    chosen = [row["key"] for row in rows(page) if row.get("look") == "primary"]
    assert chosen == ["button Games from Steam: No backup", "button Other games: Full backup"]


# ------------------------------------------------------------ the pictures


def typed(app, key):
    """The user types this into the field, which has the cursor then."""
    page = opened(app, "artwork")
    page._focus("items", 0)
    press(app, ACTION_SELECT)
    field = find(app.shown, "keyInput")
    wait_until(lambda: app.shown.window.activeFocusItem() is field)
    field.setProperty("text", "")
    type_text(app.shown, key)
    assert page.field_text("key") == key
    return page


def test_the_key_is_saved_when_its_field_is_left(app, monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(app.services.steamgriddb_client, "set_api_key", client)
    typed(app, " abc ")
    press(app, ACTION_DOWN)
    assert saved("steamgriddb_api_key") == "abc"
    client.assert_called_once_with("abc")
    app.refresh_data.assert_not_called()  # the library follows when the page closes
    press(app, ACTION_BACK)
    assert app._settings_page is None
    app.refresh_data.assert_called_once_with()


@pytest.mark.parametrize("leave", [
    lambda app: press(app, ACTION_BACK, ACTION_BACK), lambda app: click(find(app.shown, "strip done")),
    lambda app: press(app, ACTION_NEXT_TAB), lambda app: click(find(app.shown, "column 1")), lambda app: app.requestClose(),
    lambda app: app._open_settings("updates"),
], ids=["back", "done", "another section", "a tap on one", "closing Furokuya", "a notice"])
def test_no_way_out_loses_a_typed_key(app, leave):
    typed(app, "abc")
    leave(app)
    assert saved("steamgriddb_api_key") == "abc"


def test_a_key_that_cannot_be_one_is_refused_and_the_stored_one_stays(app, monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(app.services.steamgriddb_client, "set_api_key", client)
    app.config_manager.update_and_save({"steamgriddb_api_key": "stored"})
    page = typed(app, "two words")
    press(app, ACTION_BACK, ACTION_DOWN)
    assert app._settings_page is page and "not saved" in said(page) and "spaces" in said(page)
    assert saved("steamgriddb_api_key") == "stored" and find(app.shown, "keyInput").property("text") == "two words"
    resize(app.shown, 1100, 700)
    opened(app, "steam")
    opened(app, "artwork")
    assert find(app.shown, "keyInput").property("text") == "two words" and "not saved" in said(page)
    client.assert_not_called()
    press(app, ACTION_BACK)  # it was told, so now this leaves
    assert app._settings_page is None and saved("steamgriddb_api_key") == "stored"


def test_a_refused_key_is_told_before_the_first_way_out(app):
    page = typed(app, "two words")
    page.go_back()
    assert app._settings_page is page and "not saved" in said(page)
    page.go_back()
    assert app._settings_page is None


def test_a_corrected_key_is_saved_on_the_way_out(app):
    page = typed(app, "two words")
    page.save_key()
    page.typed("key", "two")
    page.go_back()
    assert app._settings_page is None and saved("steamgriddb_api_key") == "two"


def test_an_unchanged_key_saves_nothing(app, monkeypatch):
    opened(app, "artwork", steamgriddb_api_key="abc")
    assert find(app.shown, "keyInput").property("text") == "abc"
    monkeypatch.setattr(app.config_manager, "update_and_save", MagicMock())
    press(app, ACTION_NEXT_TAB, ACTION_PREV_TAB, ACTION_BACK)
    app.config_manager.update_and_save.assert_not_called()
    app.refresh_data.assert_not_called()


def test_the_key_is_not_in_the_log(app, caplog):
    caplog.set_level("DEBUG")
    typed(app, "sample0key")
    press(app, ACTION_BACK, ACTION_BACK)
    assert saved("steamgriddb_api_key") == "sample0key" and "sample0key" not in caplog.text


@pytest.mark.parametrize("name, key", [("Adult pictures", "steamgriddb_nsfw"), ("Animated pictures", "steamgriddb_animated")])
def test_a_switch_is_saved_at_once(app, name, key):
    page = opened(app, "artwork")
    before = saved(key)
    assert names(page) == ["key", "Get a free key", "Adult pictures", "Animated pictures"]
    page._focus("items", names(page).index(name))
    press(app, ACTION_SELECT)
    assert saved(key) is not before and app.cover_manager.art_settings()[key] is not before
    click(find(app.shown, f"toggle {name}"))
    assert saved(key) is before
    press(app, ACTION_BACK)
    app.refresh_data.assert_called_once_with()


# ------------------------------------------------------------ typing


def test_only_a_press_or_a_tap_opens_the_keyboard(app, keyboard):
    page = opened(app, "artwork")
    press(app, ACTION_DOWN, ACTION_UP, ACTION_RIGHT, ACTION_LEFT)
    keyboard.show.assert_not_called()
    press(app, ACTION_SELECT)
    keyboard.show.assert_called_once_with()
    press(app, ACTION_DOWN)
    click(find(app.shown, "keyInput"))
    wait_until(lambda: keyboard.show.call_count == 2)
    assert page.focused().name == "key"


def test_back_and_the_arrows_end_typing_first(app, keyboard):
    page = typed(app, "abc")
    press(app, ACTION_BACK)
    assert app._settings_page is page and page.typing == ""
    press(app, ACTION_SELECT, ACTION_DOWN)
    assert page.typing == "" and page.focused().name == "Adult pictures"
    press(app, ACTION_BACK)
    assert app._settings_page is None


def test_enter_in_the_field_presses_nothing(app, keyboard):
    page = typed(app, "abc")
    with patch.object(settings_page, "open_link") as opener:
        press_key(app.shown, Qt.Key.Key_Return)
    opener.assert_not_called()
    assert page.typing == "" and page.focused().name == "key" and saved("steamgriddb_api_key") == "abc"
    wait_until(lambda: app.shown.window.activeFocusItem() is not find(app.shown, "keyInput"))


# ------------------------------------------------------------ Steam


def test_without_steam_it_says_so(app, monkeypatch):
    monkeypatch.setattr(app.non_steam_manager, "steam_root", None)
    page = opened(app, "steam")
    assert "couldn't find Steam" in said(page) and names(page) == []
    assert page.zone == "column"
    press(app, ACTION_RIGHT, ACTION_DOWN)
    assert page.zone == "column"


def test_the_switch_for_steam_follows_what_steam_says(app, tmp_path, monkeypatch):
    root = tmp_path / "Steam"
    root.mkdir()
    monkeypatch.setattr(app.non_steam_manager, "steam_root", root)
    page = opened(app, "steam")
    toggle = lambda: next(row for row in rows(page) if row["kind"] == "toggle")  # noqa: E731
    wait_until(lambda: app.steam_connection.state == steam_connection.OFF)
    assert not toggle()["on"] and toggle()["below"] == "Off"
    press(app, ACTION_SELECT)
    assert toggle()["on"] and steam_connection.is_on(root) and saved("steam_connection_asked") is True
    wait_until(lambda: toggle()["below"] == "On. Works the next time you open Steam")
    monkeypatch.setattr(steam_connection, "turn_off", MagicMock(side_effect=OSError("read-only")))
    press(app, ACTION_SELECT)
    assert "Steam's folder could not be changed: read-only" in said(page) and not dialogs.open_dialogs(app)
    monkeypatch.setattr(steam_connection, "is_ours", lambda _root: False)
    page.refresh("steam")
    assert names(page) == ["Open the guide"] and "you can't turn it off here" in said(page)
    app.steam_connection.state = steam_connection.TAKEN
    page.refresh("steam")
    assert "port 8080" in said(page) and "Decky or another program" in said(page)


# ------------------------------------------------------------ LunaTranslator


def test_luna_can_be_installed_and_nothing_is_downloaded_before_that(app, monkeypatch):
    with patch("furokuya.luna.requests.get") as download:
        page = opened(app, "luna")
        assert card(page)["name"] == "Not installed" and names(page) == ["Install", "Official project"]
        download.assert_not_called()
    monkeypatch.setattr(app, "run_luna_install", MagicMock())
    press(app, ACTION_SELECT)
    app.run_luna_install.assert_called_once_with()


@pytest.mark.parametrize("found, told", [(None, "did not find protontricks-launch"), (("Flatpak", ["x"]), "(Flatpak)")])
def test_an_installed_luna_shows_its_version_and_what_starts_it(app, monkeypatch, found, told):
    monkeypatch.setattr(luna, "luna_is_installed", lambda *_a: True)
    monkeypatch.setattr(luna, "remember_protontricks_command", lambda *_a: found)
    page = opened(app, "luna", luna={"version": "10.4.2"})
    assert names(page) == ["Update", "Remove", "Official project"]
    assert card(page)["end"] == "Version 10.4.2" and told in said(page)


def test_links_open_through_the_helper(app):
    with patch.object(settings_page, "open_link") as opener:
        setting(opened(app, "artwork"), "Get a free key").press()
        setting(opened(app, "luna"), "Official project").press()
    assert [call.args[1] for call in opener.call_args_list] == [settings_page.SGDB_KEY_URL, settings_page.LUNA_PROJECT_URL]


# ------------------------------------------------------------ saving and leaving


def test_a_save_that_fails_is_told_and_the_next_one_clears_it(app):
    page = opened(app, "artwork")
    with patch.object(app.config_manager, "save_config", return_value=False):
        setting(page, "Adult pictures").press()
    assert "could not be saved" in app.dialogs.top().body and "could not be saved" in app.notice
    assert app.config_manager.config["steamgriddb_nsfw"] is False  # it counts until Furokuya closes
    app.dialogs.top().press("OK")
    setting(page, "Adult pictures").press()
    assert dialogs.open_dialogs(app) == [] and app.notice == "Settings saved."
    setting(page, "Adult pictures").press()
    app.lbl_status.configure(text="")
    setting(page, "Adult pictures").press()
    assert app.notice == ""


def test_back_leads_to_the_game_it_was_opened_from(app):
    app.pages.openGame("900001", "Sample VN")
    opened(app)
    assert hints(app)[-1] == ("B", "Back to the game")
    press(app, ACTION_BACK)
    assert app.pages.zone == "DETAIL" and app.pages.gameOpen
    app.pages.closeGame()
    opened(app)
    assert hints(app)[-1] == ("B", "Back to the library")
    app.pages.openGame("900001", "Sample VN")
    assert app._settings_page is None and app.pages.gameOpen


def test_the_page_opens_again_after_it_was_closed(app):
    for _ in range(3):
        page = opened(app)
        view = page.view
        wait_until(lambda: seek(app.shown, "strip done") is not None)
        page.go_back()
        app._open_settings("backups")
        wait_until(lambda: seek(app.shown, "button Other games: No backup") is not None)
        assert app.pages.settingsView is app._settings_page.view is not view
        app._settings_page.go_back()
        wait_until(lambda: seek(app.shown, "strip done") is None)


def test_a_dialog_over_the_page_gives_the_keys_back(app):
    opened(app)
    dialogs.notify(app, "Read this", "Sample")
    press(app, ACTION_SELECT)
    assert dialogs.open_dialogs(app) == []
    wait_until(lambda: app.shown.window.activeFocusItem() is not None)
    app._pad_in_hand = False
    press_key(app.shown, Qt.Key.Key_F2)
    assert app._settings_page.section == "games"


def test_menu_scans_on_this_page_too(app, monkeypatch):
    opened(app)
    monkeypatch.setattr(app, "manual_scan", MagicMock())
    press(app, ACTION_SCAN)
    app.manual_scan.assert_called_once_with()


# ------------------------------------------------------------ moving, and the size of the window


def test_the_pad_reaches_every_part(app):
    page = opened(app, "artwork")
    assert page.zone == "items"
    press(app, ACTION_LEFT)
    assert page.zone == "column" and page.focused().name == "Artwork"
    press(app, *[ACTION_UP] * 4, ACTION_SELECT)
    assert page.section == "patches" and page.zone == "items"
    press(app, ACTION_UP)
    assert page.zone == "strip" and page.focused().name == "Done"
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
    assert seen == [*SECTIONS[1:], "patches"] and page.section == "advanced"


def in_sight(app, key):
    item, view = seek(app.shown, key) or seek(app.shown, f"{key}Input"), find(app.shown, "pageList")
    if item is None:
        return False
    corner = item.mapToItem(view, 0, 0)
    return corner.y() >= 0 and corner.y() + item.height() <= view.height() and corner.x() + item.width() <= view.width()


@pytest.mark.parametrize("size", [(1280, 800), (1000, 610), (760, 480)])
def test_everything_is_in_sight_when_it_has_the_focus(app, size):
    resize(app.shown, *size)
    bar = find(app.shown, "hintBar")
    for section in SECTIONS:
        page = opened(app, section, mode="smb", **SHARE)
        view = find(app.shown, "pageList")
        assert view.mapToScene(QPointF(0, view.height())).y() <= bar.mapToScene(QPointF(0, 0)).y()
        for index in range(len(page.items)):
            page._focus("items", index)
            wait_until(lambda key=page.focused().key: in_sight(app, key))


def test_the_triggers_reach_the_end_of_the_text(app):
    resize(app.shown, 760, 480)
    opened(app, "luna")
    press(app, *[ACTION_SCROLL_DOWN] * 3)
    view = find(app.shown, "pageList")
    wait_until(lambda: view.property("contentY") + view.height() >= view.property("contentHeight") - 1 > view.height())


def test_the_wheel_moves_this_page_and_not_the_library(app):
    resize(app.shown, 760, 480)
    opened(app, "backups")
    view = find(app.shown, "pageList")
    spot = view.mapToScene(QPointF(60, 60))
    QCoreApplication.sendEvent(app.shown.window, QWheelEvent(
        spot, spot, QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False,
    ))
    wait_until(lambda: view.property("contentY") > 20)
    assert find(app.shown, "libraryContent").property("contentY") == 0


def test_a_notice_makes_the_page_lower_and_leaves_the_focus_in_sight(app):
    resize(app.shown, 1000, 610)
    page = opened(app, "backups")
    page._focus("items", len(page.items) - 1)
    view, before = find(app.shown, "pageList"), find(app.shown, "pageList").height()
    app.update_banner.say("Furokuya 0.9.0 is here. You can update.", ("Show update", lambda: None))
    wait_until(lambda: view.height() < before)
    bar = find(app.shown, "noticeUpdate")
    wait_until(lambda: view.mapToScene(QPointF(0, view.height())).y() <= bar.mapToScene(QPointF(0, 0)).y())
    wait_until(lambda: in_sight(app, page.focused().key))
    app.update_banner.hide()
    wait_until(lambda: view.height() == before)


def test_an_update_of_the_list_that_failed_is_said(app):
    page = opened(app, "advanced")
    assert "could not be updated" not in said(page)
    app.vndb_list._updated(False)
    page.refresh("advanced")
    assert "The list could not be updated, so the one from before stays in use." in said(page)


def test_something_new_in_a_section_does_not_move_the_list(app):
    resize(app.shown, 760, 480)
    page = opened(app, "backups")
    view = find(app.shown, "pageList")
    press(app, ACTION_SCROLL_DOWN)
    page.refresh("backups")  # while the list still glides
    page.refresh("patches")  # is not shown
    wait_until(lambda: view.property("contentY") + view.height() >= view.property("contentHeight") - 1)
    stands = view.property("contentY")
    page.refresh("backups")
    QCoreApplication.sendPostedEvents(None, QEvent.Type.MetaCall)
    assert view.property("contentY") == stands > 0


def test_the_page_does_not_answer_after_it_closed(app):
    page = opened(app)
    page.go_back()
    page.refresh("patches")
    app.refresh_settings("patches")
    assert app._settings_page is None and page.closed


def test_another_section_takes_a_typed_key_along(app):
    """Also one whose field no longer has the cursor."""
    opened(app, "artwork").typed("key", "abc")
    app._open_settings("steam")
    assert saved("steamgriddb_api_key") == "abc"


def test_the_focus_stays_on_its_button_when_others_come_before_it(app, monkeypatch):
    monkeypatch.setattr(app.updates, "possible", True)
    page = opened(app, "updates")
    press(app, ACTION_DOWN)
    assert page.focused().name == "Look for updates at the start" and page.focus_index == 1
    app.updates.release = Release("v0.9.0", "a" * 40, "New.", "https://example.org/release")
    page.refresh("updates")
    assert page.focused().name == "Look for updates at the start" and page.focus_index == 2


def test_a_line_at_the_bottom_does_not_cover_what_has_the_focus(app):
    resize(app.shown, 760, 480)
    page = opened(app, "backups")
    last = len(page.items) - 1
    page._focus("items", last)
    wait_until(lambda: in_sight(app, page.focused().key))
    for strip in (app.update_banner, app.vndb_banner):
        before = page._room
        strip.say("Something is new. More about it.", ("Show", strip.hide))
        wait_until(lambda: page._room < before)
        wait_until(lambda: in_sight(app, page.focused().key))


def test_a_tap_on_a_field_of_a_desktop_opens_no_keyboard(app, monkeypatch):
    monkeypatch.setattr(SteamOSHelper, "is_steam_deck", staticmethod(lambda: False))
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", staticmethod(lambda: False))
    opened(app, "artwork")
    with patch("subprocess.Popen") as popen:
        click(find(app.shown, "keyInput"))
        wait_until(lambda: app._settings_page.typing)
    popen.assert_not_called()


def test_the_code_of_a_link_can_be_read_by_a_phone():
    image = links.qr_image("https://vndb.org/v900001")
    assert image.getpixel((0, 0)) == 255 and {value for _count, value in image.getcolors()} == {0, 255}
    assert links.qr_image("x" * 400) is None
