"""The file picker, used the way a user does: with the pad, a finger, and a keyboard in the login of a share."""

import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from PySide6.QtCore import Qt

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
from furokuya.qt import dialogs, file_picker, page_look, page_view
from furokuya.qt.file_picker import PATCHES, ShareFolder, new_game, new_picture, pick_path, starting_file
from furokuya.steamos_helper import SteamOSHelper
from tests.qt.helpers import click, close, find, press_key, resize, seek, type_text, wait_until
from tests.qt.helpers import opened as window_opened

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
def app(home):
    window = window_opened()
    host = window.host
    host.shown = window
    host._input.app_focused = True
    host._pad_in_hand = True
    yield host
    close(window)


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
    return picker.focused().name


def hints(picker):
    return "  ".join(f"{hint['button']}  {hint['action']}" for hint in picker.view.hints)


def texts(picker):
    """What stands on the right side, also out of sight."""
    rows = [part.row() for part in picker.view.parts]
    return " ".join(str(row.get(name) or "") for row in rows for name in ("text", "name", "below", "end")).replace("\n", " ")


def settled(picker):
    """The picker, once it has shown what the threads looked for."""
    wait_until(lambda: not picker.working() and picker._waiting is None)
    return picker


def opened(app, ask=PATCHES, answers=None, **start):
    return settled(pick_path(app, ask, (answers if answers is not None else []).append, **start))


def step(picker, *actions):
    """Presses, each after the one before has been answered."""
    for action in actions:
        press(picker.app, action)
        settled(picker)


def in_view(picker):
    """The focused item is wholly on the screen, once the list stands still."""
    window, key = picker.app.shown, picker.view.focusKey

    def there():
        item, view = seek(window, key), find(window, "pageList")
        if item is None:
            return False
        top = item.mapToItem(view, 0, 0).y()
        return top >= 0 and top + item.height() <= view.height()

    wait_until(there)
    return True


# ------------------------------------------------------------ suggestions


def test_two_presses_choose_the_suggested_folder(app, home):
    patches = make(home / "Documents" / "VN patches", "one.zip", "two.7z")
    answers = []
    picker = opened(app, answers=answers)
    assert names(picker) == ["VN patches"] and hints(picker).startswith("A  Open")
    assert "2 archives" in texts(picker) and "Home / Documents" in texts(picker)
    step(picker, ACTION_SELECT)
    assert focused(picker) == "Use this folder" and hints(picker).startswith("A  Use this folder")
    press(app, ACTION_SELECT)
    assert answers == [patches] and dialogs.open_dialogs(app) == []


def test_back_from_a_suggestion_leads_to_the_suggestions(app, home):
    for name, count in (("First", 3), ("Second", 2)):
        make(home / name, *(f"{number}.zip" for number in range(count)))
    picker = opened(app)
    step(picker, ACTION_DOWN, ACTION_SELECT, ACTION_BACK)
    assert names(picker) == ["First", "Second"] and focused(picker) == "Second"


def test_without_suggestions_the_focus_goes_to_the_places(app):
    answers = []
    picker = opened(app, answers=answers)
    assert picker.items == [] and focused(picker) == "Home"
    assert "Furokuya found no folder with archives. Look in one of the places on the left." in texts(picker)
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
    wait_until(begun.is_set)
    assert "Looking…" in texts(picker)
    press(app, ACTION_BACK)
    wait_until(lambda: seen)
    assert seen == [True] and not picker.alive()


def test_moving_to_the_places_during_the_search_keeps_the_focus_there(app, home):
    make(home / "VN patches", "one.zip")
    begun, go_on = threading.Event(), threading.Event()

    def slow(roots, stop):
        begun.set()
        go_on.wait(20)
        return places.suggest_patch_folders(roots, stop)

    picker = pick_path(app, file_picker.Ask("Where?", "", folder=True, suggest=slow), lambda _answer: None)
    wait_until(begun.is_set)
    press(app, ACTION_DOWN, ACTION_DOWN, ACTION_DOWN)
    assert focused(picker) == "Downloads"
    go_on.set()
    settled(picker)
    assert names(picker) == ["VN patches"] and focused(picker) == "Downloads"


# ------------------------------------------------------------ saved folders


def saved(app):
    return app.config_manager.saved_folders()


def head(picker):
    return picker.view.value("headButton")


def test_a_folder_is_saved_and_takes_the_place_of_the_suggestions(app, home):
    games = make(home / "Games")
    game = make(games / "Sample VN", "SampleVN.exe")
    answers = []
    picker = opened(app, new_game([], PROGRAMS), answers)
    assert names(picker) == ["Sample VN"] and "Y  " not in hints(picker)
    step(picker, ACTION_NEXT_TAB)
    assert "Y  " not in hints(picker) and head(picker) == ""  # Home is on the left already
    picker.open_folder(games)
    settled(picker)
    assert "Y  Save this folder" in hints(picker) and head(picker) == "Save this folder"
    press(app, ACTION_SEARCH)
    assert saved(app) == [str(games)]
    assert "Y  Remove from saved folders" in hints(picker) and head(picker) == "Remove from saved folders"
    picker.cancel()
    picker = opened(app, new_game([], PROGRAMS), answers)
    assert names(picker) == ["Games"]
    step(picker, ACTION_SELECT)
    assert focused(picker) == "Sample VN"
    step(picker, ACTION_BACK)
    assert names(picker) == ["Games"] and focused(picker) == "Games"
    step(picker, ACTION_SELECT, ACTION_SELECT)
    press(app, ACTION_QUICK_ACTION)
    assert answers[-1] == game


def test_saved_folders_are_removed_from_the_list_or_when_open(app, home):
    folders = [make(home / name) for name in ("One", "Two", "Three")]
    make(home / "Games" / "Sample VN", "SampleVN.exe")
    app.config_manager.update_and_save({"saved_folders": [str(folder) for folder in folders]})
    folders[1].rmdir()
    picker = opened(app, new_game([], PROGRAMS))
    assert names(picker) == ["One", "Two", "Three"] and texts(picker).count("Not found") == 1
    press(app, ACTION_DOWN, ACTION_SEARCH)
    assert saved(app) == [str(folders[0]), str(folders[2])] and focused(picker) == "Three"
    press(app, ACTION_LEFT, ACTION_SEARCH)  # no folder has the focus
    assert len(saved(app)) == 2
    step(picker, ACTION_RIGHT, ACTION_SEARCH, ACTION_SELECT)
    assert picker.folder == folders[2]
    click(find(app.shown, "pageHeadButton"))
    wait_until(lambda: saved(app) == [])
    step(picker, ACTION_BACK)
    assert names(picker) == ["Sample VN"]


def test_the_folder_with_patches_has_suggestions_and_nothing_to_save(app, home):
    app.config_manager.update_and_save({"saved_folders": [str(home / "Documents")]})
    picker = opened(app, initial=home / "Documents")
    assert picker.places[0].name == "Suggestions" and head(picker) == "" and "Y  " not in hints(picker)


# ------------------------------------------------------------ folders


def test_the_pad_walks_down_and_back_to_where_it_came_from(app, home):
    make(home / "Alpha")
    inner = make(home / "Beta" / "Inner", "patch.zip", "notes.txt")
    answers = []
    picker = opened(app, answers=answers, initial=home)
    # Something in the home folder is more likely than the home folder itself.
    assert names(picker)[:3] == ["Use this folder", "Alpha", "Beta"] and focused(picker) == "Alpha"
    step(picker, ACTION_DOWN, ACTION_SELECT, ACTION_DOWN, ACTION_SELECT)
    assert picker.folder == inner and names(picker) == ["Use this folder"]
    assert "patch.zip" in texts(picker) and "notes.txt" not in texts(picker) and "1 archive inside" in texts(picker)
    assert picker.view.value("headLight") + picker.view.value("heading") == "Home / Beta / Inner"
    step(picker, ACTION_BACK)
    assert focused(picker) == "Inner"
    step(picker, ACTION_BACK)
    assert focused(picker) == "Beta" and "X  Use this folder" in hints(picker) and "B  Cancel" in hints(picker)
    step(picker, ACTION_SELECT, ACTION_DOWN, ACTION_SELECT)
    press(app, ACTION_QUICK_ACTION)
    assert answers == [inner]


def test_shoulder_buttons_change_the_place(app, home):
    picker = opened(app)
    step(picker, ACTION_NEXT_TAB)
    assert picker.folder == home
    step(picker, ACTION_NEXT_TAB)
    assert picker.folder == home / "Downloads"
    press(app, ACTION_PREV_TAB, ACTION_PREV_TAB, ACTION_PREV_TAB)  # faster than a folder is read
    settled(picker)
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
    step(picker, ACTION_LEFT, ACTION_DOWN, ACTION_SELECT)
    assert picker.folder == home / "Downloads" and picker.zone == "items"


@pytest.mark.parametrize("size", [(1280, 800), (1000, 610)])
def test_a_long_folder_keeps_the_focus_in_sight(app, home, size):
    resize(app.shown, *size)
    many = make(home / "Many")
    for number in range(70):
        make(many / f"Folder {number:02}")
    make(many, *(f"{number}.zip" for number in range(20)))
    picker = opened(app, initial=many)
    assert picker.view.itemModel.rowCount() < 45  # only what is in sight and near it
    for _ in range(12):
        press(app, ACTION_SCROLL_DOWN)
    assert focused(picker) == "Folder 69" and in_view(picker)
    items = find(app.shown, "pageList")
    for _ in range(12):  # the archives below the last folder can be read
        press(app, ACTION_DOWN)
    wait_until(lambda: items.property("contentY") == items.property("contentHeight") - items.height())
    for _ in range(20):
        press(app, ACTION_SCROLL_UP)
    assert focused(picker) == "Use this folder" and picker.zone == "items" and in_view(picker)


def test_the_way_back_finds_a_folder_far_down(app, home):
    resize(app.shown, 1280, 800)
    many = make(home / "Many")
    for number in range(90):
        make(many / f"Folder {number:02}")
    picker = opened(app, initial=many / "Folder 66")
    step(picker, ACTION_BACK)
    assert focused(picker) == "Folder 66" and in_view(picker)
    before = find(app.shown, "pageList").property("contentY")
    resize(app.shown, 1000, 610)
    assert focused(picker) == "Folder 66" and in_view(picker)
    assert find(app.shown, "pageList").property("contentY") < before  # the rows are lower there


def test_it_says_when_not_everything_is_shown(app, home, monkeypatch):
    monkeypatch.setattr(places, "MAX_LISTED", 2)
    for name in ("a", "b", "c"):
        make(home / "Many" / name)
    picker = opened(app, initial=home / "Many")
    assert picker.view.value("note") == "Only the first 2 are shown."
    step(picker, ACTION_DOWN, ACTION_SELECT)
    assert picker.view.value("note") == "" and "This folder is empty." in texts(picker)


def test_a_folder_that_cannot_be_read_says_why(app, home):
    picker = opened(app, initial=home / "Documents")
    with patch.object(places, "list_folder", side_effect=PermissionError(13, "Permission denied")):
        picker.open_folder(home / "Locked")
        settled(picker)
    assert "Furokuya cannot open this folder: Permission denied." in texts(picker)
    press(app, ACTION_QUICK_ACTION)  # nothing to use
    assert picker.alive()
    step(picker, ACTION_BACK)
    assert picker.folder == home


def test_a_folder_outside_all_places(app, home, tmp_path):
    outside = make(tmp_path / "outside")
    picker = opened(app, initial=outside)
    assert picker.place is None and picker.folder == outside
    step(picker, ACTION_BACK)
    assert picker.folder == tmp_path and focused(picker) == "outside"
    step(picker, ACTION_NEXT_TAB)
    assert picker.place.kind == places.SUGGESTIONS


def test_a_folder_of_last_time_that_is_gone_starts_at_the_first_place(app, home):
    make(home / "VN patches", "one.zip")
    picker = opened(app, initial=home / "Gone")
    assert picker.place.kind == places.SUGGESTIONS and names(picker) == ["VN patches"]


def test_another_size_of_the_window_keeps_the_focus(app, home):
    for name in ("Alpha", "Beta"):
        make(home / name)
    picker = opened(app, initial=home)
    press(app, ACTION_DOWN)
    resize(app.shown, 1000, 610)
    assert focused(picker) == "Beta"
    for name in ("strip cancel", picker.items[0].key):
        item = find(app.shown, name)
        assert item.mapToScene(item.boundingRect().bottomRight()).x() <= 1000


def test_a_click_opens_a_folder_and_its_way_leads_back(app, home):
    make(home / "Alpha")
    picker = opened(app, initial=home)
    click(find(app.shown, picker.items[1].key))
    wait_until(lambda: picker.folder == home / "Alpha")
    settled(picker)
    click(find(app.shown, "pageUp"))
    wait_until(lambda: picker.folder == home)
    settled(picker)
    click(find(app.shown, "column 2"))
    wait_until(lambda: picker.folder == home / "Downloads")
    click(find(app.shown, "strip cancel"))
    wait_until(lambda: not picker.alive())


def test_the_hints_name_the_keys_once_a_key_is_pressed(app, home):
    picker = opened(app, initial=home)
    press_key(app.shown, Qt.Key.Key_Down)
    app._input._pad_pressed_at = float("-inf")
    press_key(app.shown, Qt.Key.Key_Down)
    assert hints(picker).startswith("Enter")


def test_the_wheel_moves_the_list_and_not_the_library_below(app, home):
    for number in range(60):
        make(home / "Many" / f"Folder {number:02}")
    picker = opened(app, initial=home / "Many")
    app._input.scroll_steps(3)
    items = find(app.shown, "pageList")
    wait_until(lambda: items.property("contentY") > 100)
    assert focused(picker) == "Use this folder"
    app._input.scroll_pixels(-5000)
    wait_until(lambda: items.property("contentY") == 0)


def test_up_reads_back_to_the_first_row_before_it_leaves_the_list(app, home):
    for number in range(60):
        make(home / "Many" / f"Folder {number:02}")
    picker = opened(app, initial=home / "Many")
    items = find(app.shown, "pageList")
    app._input.scroll_pixels(60)
    wait_until(lambda: items.property("contentY") == 60)
    press(app, ACTION_UP)
    assert picker.zone == "items"
    wait_until(lambda: items.property("contentY") == 0)
    press(app, ACTION_UP)
    assert focused(picker) == "Cancel"


def test_a_field_that_is_typed_in_stays_when_it_is_scrolled_away(app):
    view = page_view.PageView(None, app)
    view.tell(viewHeight=100)
    view.set_typing("first")
    view.show_parts([page_view.Part(name, "text", 0, y, 10, 50) for name, y in (("first", 0), ("next", 60), ("last", 900))], 1000, 0)
    assert [row["key"] for row in view._items.rows] == ["first", "next"]
    view.noteScroll(850.0)
    assert [row["key"] for row in view._items.rows] == ["first", "last"]


# ------------------------------------------------------------ what takes long, or never answers


@pytest.fixture
def stuck(monkeypatch):
    """Folders named "Stuck" do not answer until ``go_on``."""
    go_on, real = threading.Event(), places.list_folder

    def list_folder(path, *args):
        if path.name == "Stuck":
            assert threading.current_thread() is not threading.main_thread()
            go_on.wait(25)
        return real(path, *args)

    monkeypatch.setattr(places, "list_folder", list_folder)
    yield go_on
    go_on.set()


def test_no_folder_is_read_on_the_thread_of_the_window(app, home, monkeypatch):
    make(home / "Alpha" / "Beta")
    app.config_manager.update_and_save({"saved_folders": [str(home / "Alpha")]})
    read, real, real_places = [], os.scandir, places.device_places
    monkeypatch.setattr(places.os, "scandir", lambda path: (read.append(threading.current_thread()), real(path))[1])
    monkeypatch.setattr(places, "device_places", lambda *a, **k: (read.append(threading.current_thread()), real_places(*a, **k))[1])
    picker = opened(app, new_game([], PROGRAMS))
    step(picker, ACTION_SELECT, ACTION_SELECT, ACTION_BACK, ACTION_BACK, ACTION_NEXT_TAB)
    assert len(read) >= 5 and threading.main_thread() not in read


def test_a_folder_that_does_not_answer_can_be_left(app, home, stuck):
    make(home / "Stuck" / "Inner")
    make(home / "Alpha")
    answers = []
    picker = opened(app, answers=answers, initial=home)
    press(app, *[ACTION_DOWN] * 4)
    assert focused(picker) == "Stuck"
    press(app, ACTION_SELECT)
    assert names(picker)[1:3] == ["Alpha", "Documents"]  # it may still be quick, so what is there stays
    wait_until(lambda: "Opening Stuck…" in texts(picker))
    assert picker.items == [] and "B  Back" in hints(picker)
    step(picker, ACTION_BACK)
    assert picker.folder == home and "Alpha" in names(picker)
    picker.open_folder(home / "Stuck")
    press(app, ACTION_NEXT_TAB)
    settled(picker)
    assert picker.folder == home / "Downloads"
    stuck.set()
    picker.open_folder(home / "Alpha")
    settled(picker)
    assert picker.folder == home / "Alpha"
    picker.open_folder(home / "Stuck")
    picker.cancel()
    assert answers == [None]


def test_a_late_folder_is_shown_when_it_comes(app, home, stuck):
    make(home / "Stuck" / "Inner")
    picker = pick_path(app, PATCHES, lambda _answer: None, initial=home / "Stuck")
    wait_until(lambda: "Opening Stuck…" in texts(picker))
    stuck.set()
    settled(picker)
    assert names(picker) == ["Use this folder", "Inner"]


def test_a_press_while_a_folder_is_read_does_not_act_on_the_folder_before(app, home, stuck):
    make(home / "Alpha")
    make(home / "Stuck")
    answers = []
    picker = opened(app, answers=answers, initial=home)
    picker.open_folder(home / "Stuck")
    press(app, ACTION_QUICK_ACTION, ACTION_SELECT)
    assert answers == [] and picker.folder == home / "Stuck"
    picker.tapped("part 0")
    assert answers == [] and picker.alive()


def test_a_tap_while_a_folder_is_read_does_not_open_what_was_there(app, home, stuck):
    make(home / "Alpha")
    make(home / "Stuck")
    answers = []
    picker = opened(app, answers=answers, initial=home)
    picker.open_folder(home / "Stuck")
    click(find(app.shown, picker.items[0].key))  # "Use this folder" of the home folder
    assert answers == [] and picker.alive() and picker.folder == home / "Stuck"


def test_drives_that_do_not_answer_leave_the_share_and_cancel(app, home, monkeypatch):
    go_on = threading.Event()
    monkeypatch.setattr(places, "device_places", lambda *_a, **_k: go_on.wait(25) and [])
    answers = []
    picker = pick_path(app, PATCHES, answers.append)
    wait_until(lambda: "Looking for the folders of this device…" in texts(picker))
    press(app, ACTION_DOWN)
    assert [item.name for item in picker.column] == ["Suggestions", "Network share"]
    picker.open_place(picker._kind(places.SHARE))
    assert picker._form is not None
    go_on.set()
    settled(picker)
    assert picker._form is not None  # it does not go away for the places that come now
    picker.cancel()
    assert answers == [None]


def test_the_window_can_close_while_the_picker_reads(home, stuck):
    make(home / "Stuck")
    window = window_opened()
    picker = pick_path(window.host, PATCHES, lambda _answer: None, initial=home / "Stuck")
    wait_until(lambda: "Opening Stuck…" in texts(picker))
    close(window)


# ------------------------------------------------------------ a game


def test_a_game_is_its_folder_or_the_file_that_starts_it(app, home):
    game = make(home / "Games" / "Sample VN", "SampleVN.exe", "readme.txt")
    make(game / "data")
    answers = []
    for presses, chosen in (((), game), ((ACTION_DOWN,), game / "SampleVN.exe")):
        picker = opened(app, new_game([], PROGRAMS), answers)
        assert names(picker) == ["Sample VN"]
        step(picker, ACTION_SELECT)
        assert names(picker) == ["Use this folder", "SampleVN.exe", "data"]
        assert "Furokuya looks for the file that starts the game" in texts(picker)
        press(app, *presses, ACTION_SELECT)
        assert answers[-1] == chosen


def test_a_game_in_steam_is_not_suggested(app, home):
    game = make(home / "Games" / "Sample VN", "SampleVN.exe")
    picker = opened(app, new_game([game], PROGRAMS))
    assert picker.items == []


def test_a_folder_of_games_is_no_game(app, home):
    make(home / "Games" / "Sample VN", "SampleVN.exe")
    picker = opened(app, new_game([], PROGRAMS), initial=home)
    assert "Use this folder" not in names(picker)  # all of the home folder
    picker.open_folder(home / "Games")
    settled(picker)
    assert focused(picker) == "Sample VN"


def test_the_steam_games_are_a_place(app, home, tmp_path):
    common = make(tmp_path / "Steam" / "steamapps" / "common")
    app.steam_scanner.get_steam_root = lambda: tmp_path / "Steam"
    picker = opened(app, new_game([], PROGRAMS))
    assert picker.places[-1].root == common
    picker.cancel()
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
    cards = [part.row() for part in picker.view.parts if part.kind == "picture"]
    assert all(card["url"] for card in cards[:-1]) and cards[-1]["missing"]
    first = find(app.shown, picker.items[1].key + "Picture")
    assert first.property("implicitWidth") == 40 and first.width() == 40
    press(app, ACTION_DOWN, ACTION_RIGHT)
    assert focused(picker) == "23.png"  # five in a row
    press(app, ACTION_UP, ACTION_UP)
    assert focused(picker) == "Covers"
    press(app, ACTION_DOWN, ACTION_SELECT)
    assert answers == [folder / "29.png"]
    assert not [key for key in app.pictures._images if key.startswith("picker")]


def test_a_huge_picture_is_not_loaded(app, home, monkeypatch):
    monkeypatch.setattr(page_look, "MAX_PICTURE_BYTES", 10)
    Image.new("RGB", (40, 60)).save(home / "Pictures" / "big.png")
    picker = opened(app, COVER)
    assert picker.view.parts[0].row()["missing"]


def test_a_folder_without_pictures(app):
    picker = opened(app, COVER)
    assert picker.items == [] and "There is nothing to choose here." in texts(picker)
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


def field(app, key):
    return find(app.shown, key + "Input")


def type_in(app, picker, **fields):
    """Click into each field and type, letter by letter."""
    for key, text in fields.items():
        entry = field(app, key)
        click(entry)
        wait_until(lambda key=key, entry=entry: picker.typing == key and entry.hasActiveFocus())
        entry.selectAll()
        type_text(app.shown, text)
    picker._stop_typing()


def test_a_share_is_entered_once_and_its_folder_is_picked(app, share, keyboard, caplog):
    caplog.set_level("DEBUG")
    answers = []
    picker = opened(app, answers=answers, at_share=True)
    assert focused(picker) == "smb_server" and hints(picker).startswith("A  Type")
    press(app, ACTION_SELECT)
    keyboard.show.assert_called_once()
    wait_until(lambda: field(app, "smb_server").hasActiveFocus())
    type_text(app.shown, "smb://nas.example/VNShare")
    press_key(app.shown, Qt.Key.Key_Return)  # Enter goes on to the next field
    assert focused(picker) == "smb_share" and keyboard.show.call_count == 2
    wait_until(lambda: field(app, "smb_share").hasActiveFocus())
    press_key(app.shown, Qt.Key.Key_Escape)  # ends typing, nothing more
    assert picker.alive() and picker._form is not None and picker.typing == ""
    assert not field(app, "smb_share").hasActiveFocus()
    type_in(app, picker, **{key: SHARE[key] for key in ("smb_username", "smb_password")})
    assert focused(picker) == "smb_password"
    press(app, ACTION_DOWN, ACTION_DOWN)
    assert focused(picker) == "connect"
    step(picker, ACTION_SELECT)
    assert names(picker) == ["Use this folder", "Patches"] and focused(picker) == "Patches"
    step(picker, ACTION_SELECT, ACTION_DOWN, ACTION_SELECT)
    assert picker.folder.as_posix() == "/Patches/EN" and focused(picker) == "Use this folder"
    press(app, ACTION_SELECT)
    assert answers == [ShareFolder(SHARE)]
    assert SHARE["smb_password"] not in caplog.text


def test_spaces_belong_to_a_password_only(app, share):
    picker = opened(app, login=True, share=SHARE)
    picker.typed("smb_server", " nas ")
    picker.typed("smb_password", " two words ")
    assert (picker._share["smb_server"], picker._share["smb_password"]) == ("nas", " two words ")


def test_the_password_is_not_shown(app, share):
    picker = opened(app, login=True, share=SHARE)
    entry = field(app, "smb_password")
    assert entry.property("text") == SHARE["smb_password"] and SHARE["smb_password"] not in entry.property("displayText")
    assert SHARE["smb_password"] not in str([part.row() for part in picker.view.parts]) + str(picker.view.values)
    assert SHARE["smb_password"] not in repr(picker)


def test_a_known_share_opens_at_its_folder_and_goes_up_to_the_login(app, share):
    picker = opened(app, at_share=True, share=SHARE)
    assert names(picker) == ["Use this folder", "Extras"]
    for folder in ("EN", "Patches"):
        step(picker, ACTION_BACK)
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
    assert "Check the username and password, or turn on Guest login." in texts(picker)
    assert field(app, "smb_username").property("text") == "vnuser"
    share.fail = RuntimeError("no")
    step(picker, ACTION_SELECT)
    assert "could not be used" in texts(picker)


def test_a_folder_that_fails_later_keeps_the_way_back(app, share):
    picker = opened(app, at_share=True, share=SHARE)
    share.fail = PatchSourceError("The connection was lost.", "connection_lost")
    step(picker, ACTION_DOWN, ACTION_SELECT)
    assert picker.folder.name == "Extras" and picker.items == [] and "The connection was lost." in texts(picker)
    share.fail = None
    step(picker, ACTION_BACK)
    assert focused(picker) == "Extras"


def test_a_guest_needs_no_name(app, share, keyboard):
    picker = opened(app, at_share=True)
    type_in(app, picker, smb_server="nas.example", smb_share="VNShare")
    picker._connect()
    assert "Guest login" in texts(picker) and share.settings == []
    press(app, ACTION_DOWN, ACTION_SELECT)
    assert focused(picker) == "guest" and "not protected" in texts(picker)
    assert not field(app, "smb_password").isEnabled()
    press(app, ACTION_UP)
    assert focused(picker) == "smb_server"
    step(picker, ACTION_NEXT_TAB, ACTION_PREV_TAB)  # what was typed is still there
    assert share.settings[0]["smb_guest"] is True


def test_the_switch_can_be_clicked(app, share, keyboard):
    picker = opened(app, at_share=True)
    for on in (True, False):
        click(find(app.shown, "guest"))
        wait_until(lambda on=on: bool(picker._share["smb_guest"]) is on)
        assert focused(picker) == "guest"


def test_the_arrows_leave_a_field(app, share, keyboard):
    picker = opened(app, at_share=True)
    press(app, ACTION_SELECT)
    wait_until(lambda: field(app, "smb_server").hasActiveFocus())
    press_key(app.shown, Qt.Key.Key_Down)
    assert focused(picker) == "smb_username" and picker.typing == ""
    assert not field(app, "smb_server").hasActiveFocus()


def test_typing_is_not_disturbed_by_another_size(app, share, keyboard):
    picker = opened(app, at_share=True)
    press(app, ACTION_SELECT)
    entry = field(app, "smb_server")
    wait_until(entry.hasActiveFocus)
    type_text(app.shown, "nas")
    hidden = keyboard.hide.call_count
    resize(app.shown, 1000, 610)  # the keyboard on the screen may be what took the room
    assert field(app, "smb_server") is entry and entry.hasActiveFocus() and picker.typing == "smb_server"
    assert keyboard.hide.call_count == hidden
    type_text(app.shown, "two")
    assert picker._share["smb_server"] == "nastwo" and entry.property("text") == "nastwo"
    button = picker._places["button connect"]
    assert button.y + button.height <= picker.view.value("viewHeight")


# ------------------------------------------------------------ Settings and the first run


def test_the_first_page_saves_the_answer(app, home, share, keyboard):
    app.refresh_data = MagicMock()
    app.choose_patch_folder()
    picker, = dialogs.open_dialogs(app)
    app.choose_patch_folder()
    assert dialogs.open_dialogs(app) == [picker]  # the one that is open
    picker.cancel()
    app.refresh_data.assert_not_called()
    app.choose_patch_folder()
    picker, = dialogs.open_dialogs(app)
    settled(picker)
    picker.open_place(picker.places[2])
    settled(picker)
    step(picker, ACTION_SELECT)
    assert app.config_manager.config["local_path"] == str(home / "Downloads")
    app.set_up_share()
    picker, = dialogs.open_dialogs(app)
    settled(picker)
    assert focused(picker) == "smb_server"
    type_in(app, picker, smb_server="nas.example", smb_share="VNShare", smb_username="ignored")
    picker._form._toggle_guest()
    picker._connect()
    settled(picker)
    press(app, ACTION_QUICK_ACTION)
    config = app.config_manager.config
    assert (config["mode"], config["smb_share"], config["smb_guest"]) == ("smb", "VNShare", True)
    assert app.refresh_data.call_count == 2 and dialogs.open_dialogs(app) == []


def test_a_click_on_a_field_goes_there(app, share, keyboard):
    picker = opened(app, at_share=True)
    assert focused(picker) != "smb_password"
    click(field(app, "smb_password"))
    wait_until(lambda: focused(picker) == "smb_password")
    keyboard.show.assert_called()


def test_the_last_saved_folder_makes_room_for_the_suggestions(app, home):
    folder = make(home / "Novels", "a.zip")
    app.config_manager.update_and_save({file_picker.SAVED_FOLDERS_KEY: [str(folder)]})
    picker = opened(app, new_game([], PROGRAMS))
    assert str(folder) in [str(item.path) for item in picker.items]
    press(app, ACTION_SEARCH)
    settled(picker)
    assert saved(app) == [] and str(folder) not in [str(item.path) for item in picker.items if item.path is not None]


def test_a_saved_folder_that_cannot_be_read_is_marked(app, home, monkeypatch):
    folder = make(home / "Novels")
    app.config_manager.update_and_save({file_picker.SAVED_FOLDERS_KEY: [str(folder)]})
    is_dir = Path.is_dir

    def refuse(path, **more):
        if path == folder:
            raise OSError("no answer")
        return is_dir(path, **more)

    monkeypatch.setattr(Path, "is_dir", refuse)
    picker = opened(app, new_game([], PROGRAMS))
    assert str(folder) in picker._gone
