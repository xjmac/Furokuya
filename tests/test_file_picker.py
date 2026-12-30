"""The file picker, used the way a user does: with the pad, a finger, and a keyboard in the login of a share."""

import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from tests._window import make_game, only_dialog, open_window, pump, texts
from furokuya import places
from furokuya.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_NEXT_TAB,
    ACTION_PREV_TAB,
    ACTION_QUICK_ACTION,
    ACTION_RIGHT,
    ACTION_SCROLL_DOWN,
    ACTION_SCROLL_UP,
    ACTION_SEARCH,
    ACTION_SELECT,
    ACTION_UP,
)
from furokuya.exceptions import PatchSourceError
from furokuya.gui import column_page, dialogs, file_picker
from furokuya.gui.file_picker import PATCHES, ShareFolder, new_game, new_picture, pick_path, starting_file
from furokuya.gui.scroll_focus import is_in_view
from furokuya.steamos_helper import SteamOSHelper

PROGRAMS = ("*.exe", "*.sh")
PICTURES = ("*.png", "*.jpg")
COVER = new_picture("cover", (2, 3), PICTURES)


@pytest.fixture
def home(furokuya_isolation, tmp_path, monkeypatch):
    for name in ("_MEDIA", "_MOUNTS"):
        monkeypatch.setattr(places, name, tmp_path / "none")
    monkeypatch.setattr(places, "_OTHER_MOUNTS", ())
    for name in ("Documents", "Downloads", "Pictures"):
        (furokuya_isolation.home / name).mkdir(exist_ok=True)
    return furokuya_isolation.home


@pytest.fixture
def app(home, temp_config_dir):
    with open_window() as window:
        window._app_has_focus = lambda: True
        window.unbind_all("<FocusOut>")
        window._app_focused = True
        window._pad_in_hand = True
        yield window


@pytest.fixture
def keyboard():
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show, \
            patch.object(SteamOSHelper, "hide_onscreen_keyboard") as hide:
        yield SimpleNamespace(show=show, hide=hide)


def make(folder: Path, *names: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"")
    return folder


def press(app, *actions):
    for action in actions:
        app._handle_pad_action(action)


def names(picker):
    return [item.name for item in picker.items]


def focused(picker):
    if picker.zone == "column":
        return picker.column[picker.focus_index].name
    return "Cancel" if picker.zone == "strip" else picker.items[picker.focus_index].name


def hints(picker):
    return picker.hints.cget("text")


def opened(app, ask=PATCHES, answers=None, **start):
    """The picker, once it has shown what a thread looked for."""
    picker = pick_path(app, ask, (answers if answers is not None else []).append, **start)
    pump(app, lambda: picker._work is None and not picker._rest)
    return picker


# ------------------------------------------------------------ suggestions


def test_two_presses_choose_the_suggested_folder(app, home):
    patches = make(home / "Documents" / "VN patches", "one.zip", "two.7z")
    answers = []
    picker = opened(app, answers=answers)
    assert names(picker) == ["VN patches"] and hints(picker).startswith("A  Open")
    press(app, ACTION_SELECT)
    assert focused(picker) == "Use this folder" and hints(picker).startswith("A  Use this folder")
    press(app, ACTION_SELECT)
    assert answers == [patches] and dialogs.open_dialogs(app) == []


def test_back_from_a_suggestion_leads_to_the_suggestions(app, home):
    for name, count in (("First", 3), ("Second", 2)):
        make(home / name, *(f"{number}.zip" for number in range(count)))
    picker = opened(app)
    press(app, ACTION_DOWN, ACTION_SELECT, ACTION_BACK)
    assert names(picker) == ["First", "Second"] and focused(picker) == "Second"


def test_without_suggestions_the_focus_goes_to_the_places(app):
    answers = []
    picker = opened(app, answers=answers)
    assert picker.items == [] and focused(picker) == "Home"
    press(app, ACTION_BACK)
    assert answers == [None]


def test_a_search_that_fails_leaves_the_places(app):
    with patch.object(places, "walk_folders", side_effect=RuntimeError("no")):
        assert focused(opened(app)) == "Home"


def test_the_search_stops_when_the_picker_closes(app):
    begun, seen = threading.Event(), []

    def slow(_roots, stop):
        begun.set()
        seen.append(stop.wait(20))
        return []

    ask = file_picker.Ask("Where?", "", folder=True, suggest=slow, looking="Looking…")
    picker = pick_path(app, ask, lambda _answer: None)
    assert begun.wait(20)
    press(app, ACTION_BACK)
    pump(app, lambda: seen)
    assert seen == [True] and not picker.alive()


# ------------------------------------------------------------ saved folders


def saved(app):
    return app.config_manager.saved_folders()


def test_a_folder_is_saved_and_takes_the_place_of_the_suggestions(app, home):
    games = make(home / "Games")
    game = make(games / "Sample VN", "SampleVN.exe")
    answers = []
    picker = opened(app, new_game([], PROGRAMS), answers)
    assert names(picker) == ["Sample VN"] and "Y  " not in hints(picker)
    press(app, ACTION_NEXT_TAB)
    assert "Y  " not in hints(picker) and picker._saver is None  # Home is on the left already
    picker.open_folder(games)
    assert "Y  Save this folder" in hints(picker) and picker._saver.cget("text") == "Save this folder"
    press(app, ACTION_SEARCH)
    assert saved(app) == [str(games)]
    assert "Y  Remove from saved folders" in hints(picker) and picker._saver.cget("text") == "Remove from saved folders"
    press(app, ACTION_PREV_TAB, ACTION_PREV_TAB)
    picker.cancel()
    picker = opened(app, new_game([], PROGRAMS), answers)
    assert names(picker) == ["Games"] and picker._work is None
    press(app, ACTION_SELECT)
    assert focused(picker) == "Sample VN"
    press(app, ACTION_BACK)
    assert names(picker) == ["Games"] and focused(picker) == "Games"
    press(app, ACTION_SELECT, ACTION_SELECT, ACTION_QUICK_ACTION)
    assert answers[-1] == game


def test_saved_folders_are_removed_from_the_list_or_when_open(app, home):
    folders = [make(home / name) for name in ("One", "Two", "Three")]
    make(home / "Games" / "Sample VN", "SampleVN.exe")
    app.config_manager.update_and_save({"saved_folders": [str(folder) for folder in folders]})
    folders[1].rmdir()
    picker = opened(app, new_game([], PROGRAMS))
    assert names(picker) == ["One", "Two", "Three"] and "Not found" in texts(picker.list)
    press(app, ACTION_DOWN, ACTION_SEARCH)
    assert saved(app) == [str(folders[0]), str(folders[2])] and focused(picker) == "Three"
    press(app, ACTION_LEFT, ACTION_SEARCH)  # no folder has the focus
    assert len(saved(app)) == 2
    press(app, ACTION_RIGHT, ACTION_SEARCH, ACTION_SELECT)
    assert picker.folder == folders[2]
    picker._saver.invoke()
    assert saved(app) == []
    press(app, ACTION_BACK)
    pump(app, lambda: picker._work is None)
    assert names(picker) == ["Sample VN"]


def test_the_folder_with_patches_has_suggestions_and_nothing_to_save(app, home):
    app.config_manager.update_and_save({"saved_folders": [str(home / "Documents")]})
    picker = opened(app, initial=home / "Documents")
    assert picker.places[0].name == "Suggestions" and picker._saver is None and "Y  " not in hints(picker)


# ------------------------------------------------------------ folders


def test_the_pad_walks_down_and_back_to_where_it_came_from(app, home):
    make(home / "Alpha")
    inner = make(home / "Beta" / "Inner", "patch.zip", "notes.txt")
    answers = []
    picker = opened(app, answers=answers, initial=home)
    # Something in the home folder is more likely than the home folder itself.
    assert names(picker)[:3] == ["Use this folder", "Alpha", "Beta"] and focused(picker) == "Alpha"
    press(app, ACTION_DOWN, ACTION_SELECT, ACTION_DOWN, ACTION_SELECT)
    assert picker.folder == inner and names(picker) == ["Use this folder"]
    press(app, ACTION_BACK)
    assert focused(picker) == "Inner"
    press(app, ACTION_BACK)
    assert focused(picker) == "Beta" and "X  Use this folder" in hints(picker) and "B  Cancel" in hints(picker)
    press(app, ACTION_SELECT, ACTION_DOWN, ACTION_SELECT, ACTION_QUICK_ACTION)
    assert answers == [inner]


def test_shoulder_buttons_change_the_place(app, home):
    picker = opened(app)
    press(app, ACTION_NEXT_TAB)
    assert picker.folder == home
    press(app, ACTION_NEXT_TAB)
    assert picker.folder == home / "Downloads"
    press(app, ACTION_PREV_TAB, ACTION_PREV_TAB, ACTION_PREV_TAB)
    assert picker.place.name == "Network share"


def test_every_part_is_in_reach_of_the_pad(app, home):
    answers = []
    picker = opened(app, answers=answers, initial=home / "Documents")
    press(app, ACTION_RIGHT, ACTION_LEFT)
    assert focused(picker) == "Home"
    press(app, ACTION_DOWN)
    assert focused(picker) == "Downloads"
    press(app, ACTION_RIGHT)
    assert focused(picker) == "Use this folder"
    press(app, ACTION_UP)
    assert focused(picker) == "Cancel" and hints(picker).startswith("A  Cancel")
    press(app, ACTION_DOWN, ACTION_LEFT, ACTION_UP, ACTION_UP, ACTION_UP)
    assert focused(picker) == "Cancel"
    press(app, ACTION_SELECT)
    assert answers == [None]


def test_a_place_is_opened_with_a_too(app, home):
    picker = opened(app, initial=home / "Documents")
    press(app, ACTION_LEFT, ACTION_DOWN, ACTION_SELECT)
    assert picker.folder == home / "Downloads" and picker.zone == "items"


@pytest.mark.parametrize("size", ["1280x800", "1000x610"])
def test_a_long_folder_keeps_the_focus_in_sight(app, home, size):
    app.geometry(size)
    many = make(home / "Many")
    for number in range(70):
        make(many / f"Folder {number:02}")
    make(many, *(f"{number}.zip" for number in range(20)))
    picker = opened(app, initial=many)
    pump(app, lambda: picker._built == picker._size() and picker._built[0] == int(size.split("x")[0]))
    press(app, *[ACTION_SCROLL_DOWN] * 12)
    app.update()
    assert focused(picker) == "Folder 69" and is_in_view(picker.list, picker.items[-1].widget)
    press(app, *[ACTION_DOWN] * 12)  # the archives below the last folder can be read
    assert picker.list._parent_canvas.yview()[1] == 1.0
    press(app, *[ACTION_SCROLL_UP] * 20)
    app.update()
    assert focused(picker) == "Use this folder" and picker.zone == "items"


def test_the_way_back_finds_a_folder_far_down(app, home):
    many = make(home / "Many")
    for number in range(90):
        make(many / f"Folder {number:02}")
    picker = opened(app, initial=many / "Folder 66")
    press(app, ACTION_BACK)
    assert focused(picker) == "Folder 66" and picker._rest
    app.update()
    assert is_in_view(picker.list, picker.items[picker.focus_index].widget)
    app.geometry("1000x610")
    pump(app, lambda: picker._built[0] == 1000 and not picker._rest)
    app.update()
    assert focused(picker) == "Folder 66" and is_in_view(picker.list, picker.items[picker.focus_index].widget)


def test_it_says_when_not_everything_is_shown(app, home, monkeypatch):
    monkeypatch.setattr(places, "MAX_LISTED", 2)
    for name in ("a", "b", "c"):
        make(home / "Many" / name)
    assert opened(app, initial=home / "Many").note.cget("text") == "Only the first 2 are shown."


def test_a_folder_that_cannot_be_read_says_why(app, home):
    picker = opened(app, initial=home / "Documents")
    with patch.object(places, "list_folder", side_effect=PermissionError(13, "Permission denied")):
        picker.open_folder(home / "Locked")
    assert "Permission denied" in " ".join(texts(picker.list))
    press(app, ACTION_QUICK_ACTION)  # nothing to use
    assert picker.alive()
    press(app, ACTION_BACK)
    assert picker.folder == home


def test_a_folder_outside_all_places(app, home, tmp_path):
    outside = make(tmp_path / "outside")
    picker = opened(app, initial=outside)
    assert picker.place is None and picker.folder == outside
    press(app, ACTION_BACK)
    assert picker.folder == tmp_path and focused(picker) == "outside"
    press(app, ACTION_NEXT_TAB)
    assert picker.place.kind == places.SUGGESTIONS


def test_another_size_of_the_window_keeps_the_focus(app, home):
    for name in ("Alpha", "Beta"):
        make(home / name)
    picker = opened(app, initial=home)
    press(app, ACTION_DOWN)
    app.geometry("1000x610")
    pump(app, lambda: picker._built[0] == 1000)
    assert focused(picker) == "Beta"
    app.update()
    cancel = picker.strip.buttons[0]
    assert cancel.winfo_rootx() + cancel.winfo_width() <= app.winfo_rootx() + app.winfo_width()


def test_a_tap_opens_a_folder(app, home):
    make(home / "Alpha")
    picker = opened(app, initial=home)
    app.update()
    label = picker.items[1].widget.surface.winfo_children()[0]
    for kind in ("<ButtonPress-1>", "<ButtonRelease-1>"):
        label._label.event_generate(kind, x=3, y=3)
    pump(app, lambda: picker.folder == home / "Alpha")


def test_the_hints_name_the_keys_once_a_key_is_pressed(app, home):
    picker = opened(app, initial=home)
    app._took(pad=False)
    assert hints(picker).startswith("Enter")


# ------------------------------------------------------------ a game


def test_a_game_is_its_folder_or_the_file_that_starts_it(app, home):
    game = make(home / "Games" / "Sample VN", "SampleVN.exe", "readme.txt")
    make(game / "data")
    for presses, chosen in (((), game), ((ACTION_DOWN,), game / "SampleVN.exe")):
        app.open_add_game()
        picker = only_dialog(app)
        pump(app, lambda picker=picker: picker._work is None)
        assert names(picker) == ["Sample VN"]
        press(app, ACTION_SELECT)
        assert names(picker) == ["Use this folder", "SampleVN.exe", "data"]
        press(app, *presses, ACTION_SELECT)
        page, = dialogs.open_pages(app)
        assert page.game_path == chosen
        page.close()


def test_a_game_in_steam_is_not_suggested(app, home, tmp_path):
    make(home / "Games" / "Sample VN", "SampleVN.exe")
    app._all_supported_games = {"900001": {**make_game(tmp_path), "path": str(home / "Games" / "Sample VN")}}
    app.open_add_game()
    picker = only_dialog(app)
    pump(app, lambda: picker._work is None)
    assert picker.items == []
    picker.cancel()
    assert dialogs.open_overlays(app) == []


def test_a_folder_of_games_is_no_game(app, home):
    make(home / "Games" / "Sample VN", "SampleVN.exe")
    picker = opened(app, new_game([], PROGRAMS), initial=home)
    assert "Use this folder" not in names(picker)  # all of the home folder
    picker.open_folder(home / "Games")
    assert focused(picker) == "Sample VN"


def test_the_steam_games_are_a_place(app, home, tmp_path):
    common = make(tmp_path / "Steam" / "steamapps" / "common")
    app.steam_scanner.get_steam_root = lambda: tmp_path / "Steam"
    assert opened(app, new_game([], PROGRAMS)).places[-1].root == common
    dialogs.open_dialogs(app)[0].cancel()
    app.steam_scanner.get_steam_root = MagicMock(side_effect=OSError("no"))
    assert [place.name for place in opened(app, new_game([], PROGRAMS)).places] == ["Saved folders", "Home", "Downloads"]


def test_only_a_file_can_start_a_game(app, home):
    game = make(home / "Sample VN", "one.exe", "two.exe")
    answers = []
    picker = opened(app, starting_file(PROGRAMS), answers, initial=game)
    press(app, ACTION_QUICK_ACTION)
    assert names(picker) == ["one.exe", "two.exe"] and picker.alive()
    press(app, ACTION_DOWN, ACTION_SELECT)
    assert answers == [game / "two.exe"]


# ------------------------------------------------------------ a picture


def test_pictures_are_shown_as_pictures(app, home):
    folder = home / "Pictures"
    make(folder / "Covers")
    for number in range(30):
        Image.new("RGB", (40, 60), (number, 0, 0)).save(folder / f"{number:02}.png")
        os.utime(folder / f"{number:02}.png", (1000 + number, 1000 + number))
    (folder / "broken.jpg").write_bytes(b"nothing")
    os.utime(folder / "broken.jpg", (1, 1))
    answers = []
    picker = opened(app, COVER, answers)
    assert names(picker)[:3] == ["Covers", "29.png", "28.png"] and focused(picker) == "29.png"
    cards = [item.widget._picture for item in picker.items[1:]]
    assert all(card.cget("image") for card in cards[:-1]) and cards[-1].cget("text") == "No picture"
    press(app, ACTION_DOWN, ACTION_RIGHT)
    assert focused(picker) == "23.png"  # five in a row
    press(app, ACTION_UP, ACTION_UP)
    assert focused(picker) == "Covers"
    press(app, ACTION_DOWN, ACTION_SELECT)
    assert answers == [folder / "29.png"]


def test_a_huge_picture_is_not_loaded(app, home, monkeypatch):
    monkeypatch.setattr("furokuya.gui.picker_parts._MAX_PICTURE_BYTES", 10)
    Image.new("RGB", (40, 60)).save(home / "Pictures" / "big.png")
    assert opened(app, COVER).items[0].widget._picture.cget("text") == "No picture"


def test_a_folder_without_pictures(app):
    picker = opened(app, COVER)
    assert picker.items == [] and "nothing to choose" in " ".join(texts(picker.list))
    press(app, ACTION_DOWN)
    assert picker.zone == "column"


# ------------------------------------------------------------ the network share

SHARE = {
    "smb_server": "nas.example", "smb_share": "VNShare", "smb_path": "Patches/EN", "smb_username": "vnuser",
    "smb_password": "-".join(["sample", "credential"]), "smb_guest": False,
}
FOLDERS = {
    "": (["Patches"], []),
    "Patches": (["EN", "Other"], []),
    "Patches/EN": (["Extras"], [("one.zip", 5), ("notes.txt", 1)]),
}


@pytest.fixture
def share(monkeypatch):
    """Answers with FOLDERS, or with what ``fail`` is."""
    asked = SimpleNamespace(settings=[], fail=None)

    def answer(settings):
        asked.settings.append(settings)
        if asked.fail is not None:
            raise asked.fail
        if settings["smb_path"] not in FOLDERS:
            raise PatchSourceError("The patch folder was not found.", "folder_missing")
        return FOLDERS[settings["smb_path"]]

    monkeypatch.setattr(file_picker, "list_share_folder", answer)
    return asked


def type_in(picker, **fields):
    for key, text in fields.items():
        picker._form.entries[key].delete(0, "end")
        picker._form.entries[key].insert(0, text)


def test_a_share_is_entered_once_and_its_folder_is_picked(app, share, keyboard):
    answers = []
    picker = opened(app, answers=answers, at_share=True)
    assert focused(picker) == "smb_server" and hints(picker).startswith("A  Type")
    press(app, ACTION_SELECT)
    keyboard.show.assert_called_once()
    app.focus_get = lambda: picker._form.entries["smb_server"]._entry
    type_in(picker, smb_server="smb://nas.example/VNShare")
    press(app, ACTION_SELECT)  # Enter goes on to the next field
    assert focused(picker) == "smb_share" and keyboard.show.call_count == 2
    app.focus_get = lambda: picker._form.entries["smb_share"]._entry
    press(app, ACTION_BACK)  # ends typing, nothing more
    assert picker.alive() and picker._form is not None
    app.focus_get = lambda: None
    type_in(picker, **{key: SHARE[key] for key in ("smb_username", "smb_password")})
    press(app, ACTION_DOWN, ACTION_DOWN, ACTION_DOWN)
    assert focused(picker) == "connect"
    press(app, ACTION_SELECT)
    pump(app, lambda: picker._work is None)
    assert names(picker) == ["Use this folder", "Patches"] and focused(picker) == "Patches"
    press(app, ACTION_SELECT)
    pump(app, lambda: picker._work is None)
    press(app, ACTION_DOWN, ACTION_SELECT)
    pump(app, lambda: picker._work is None)
    assert picker.folder.as_posix() == "/Patches/EN" and focused(picker) == "Use this folder"
    press(app, ACTION_SELECT)
    assert answers == [ShareFolder(SHARE)]


def test_a_known_share_opens_at_its_folder_and_goes_up_to_the_login(app, share):
    picker = opened(app, at_share=True, share=SHARE)
    assert names(picker) == ["Use this folder", "Extras"]
    for folder in ("EN", "Patches"):
        press(app, ACTION_BACK)
        pump(app, lambda: picker._work is None)
        assert focused(picker) == folder
    press(app, ACTION_BACK)
    assert picker._form is not None and focused(picker) == "connect"
    assert len(share.settings) == 3


def test_the_folder_of_last_time_is_gone(app, share):
    picker = opened(app, at_share=True, share={**SHARE, "smb_path": "Gone"})
    assert picker.folder.as_posix() == "/" and "Patches" in names(picker)


def test_a_refused_login_is_said_above_the_button(app, share):
    share.fail = PatchSourceError("Check the username and password, or turn on Guest login in Settings.", "login_refused")
    picker = opened(app, at_share=True, share=SHARE)
    assert picker._form.error.cget("text") == "Check the username and password, or turn on Guest login."
    assert picker._form.entries["smb_username"].get() == "vnuser"
    share.fail = RuntimeError("no")
    press(app, ACTION_SELECT)
    pump(app, lambda: picker._work is None)
    assert "could not be used" in picker._form.error.cget("text")


def test_a_folder_that_fails_later_keeps_the_way_back(app, share):
    picker = opened(app, at_share=True, share=SHARE)
    share.fail = PatchSourceError("The connection was lost.", "connection_lost")
    press(app, ACTION_DOWN, ACTION_SELECT)
    pump(app, lambda: picker._work is None)
    assert picker.folder.name == "Extras" and picker.items == []
    share.fail = None
    press(app, ACTION_BACK)
    pump(app, lambda: picker._work is None)
    assert focused(picker) == "Extras"


def test_a_guest_needs_no_name(app, share, keyboard):
    picker = opened(app, at_share=True)
    type_in(picker, smb_server="nas.example", smb_share="VNShare")
    picker._connect()
    assert "Guest login" in picker._form.error.cget("text") and share.settings == []
    press(app, ACTION_DOWN, ACTION_SELECT)
    assert focused(picker) == "guest" and picker._form.warning.grid_info()
    press(app, ACTION_NEXT_TAB, ACTION_PREV_TAB)  # what was typed is still there
    pump(app, lambda: picker._work is None)
    assert share.settings[0]["smb_guest"] is True


def test_a_tap_on_a_field_moves_the_focus_there(app, share, keyboard):
    picker = opened(app, at_share=True)
    app.update()
    picker._form.entries["smb_password"]._entry.event_generate("<Button-1>", x=2, y=2)
    pump(app, lambda: focused(picker) == "smb_password")


def test_typing_is_not_disturbed_by_another_size(app, share, keyboard, monkeypatch):
    monkeypatch.setattr(column_page, "_TYPING_MS", 10)
    picker = opened(app, at_share=True)
    form = picker._form
    type_in(picker, smb_server="nas")
    app.focus_get = lambda: form.entries["smb_server"]._entry
    app.geometry("1000x610")
    pump(app, lambda: picker._size()[0] == 1000 and "size" in picker._jobs)
    assert picker._form is form
    app.focus_get = lambda: None
    pump(app, lambda: picker._built[0] == 1000)
    assert picker._form is not form and picker._form.entries["smb_server"].get() == "nas"
    assert picker._form.connect.winfo_rooty() + picker._form.connect.winfo_height() <= picker.bar.winfo_rooty()


# ------------------------------------------------------------ Settings and the first run


def test_the_first_run_page_saves_the_answer(app, home, share):
    app.refresh_data = MagicMock()
    app._choose_patch_folder()
    only_dialog(app).cancel()
    app.refresh_data.assert_not_called()
    app._choose_patch_folder()
    picker = only_dialog(app)
    picker.open_place(picker.places[2])
    press(app, ACTION_SELECT)
    assert app.config_manager.config["local_path"] == str(home / "Downloads")
    app._set_up_share()
    picker = only_dialog(app)
    assert focused(picker) == "smb_server"
    type_in(picker, smb_server="nas.example", smb_share="VNShare", smb_username="ignored")
    picker._form.guest.toggle()
    picker._connect()
    pump(app, lambda: picker._work is None)
    press(app, ACTION_QUICK_ACTION)
    config = app.config_manager.config
    assert (config["mode"], config["smb_share"], config["smb_guest"]) == ("smb", "VNShare", True)
    assert app.refresh_data.call_count == 2 and dialogs.open_dialogs(app) == []
