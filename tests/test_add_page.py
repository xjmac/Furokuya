"""The page that adds a game: what it shows about the choice, and what it says before anything is asked or queued."""

import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from tests._window import add_page, open_window, only_dialog, pump, texts
from furokuya.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_RIGHT,
    ACTION_SELECT,
    ACTION_UP,
)
from furokuya.gui import add_page as module
from furokuya.gui import dialogs, jobs
from furokuya.gui.add_page import AddPage, found_text
from furokuya.gui.column_page import ITEMS, STRIP
from furokuya.gui.file_picker import PathPicker
from furokuya.steamos_helper import SteamOSHelper

NOVEL = {"title": "Sample VN", "vndb_id": "v900001", "rating": 8.42, "matched_app_id": None}


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        window.non_steam_manager.find_same_name_shortcuts = lambda *_a: []
        window.cover_manager.preview_cover = lambda *_a: None
        yield window


@pytest.fixture
def asked(monkeypatch):
    """The Steam changes that were asked for."""
    changes = []
    monkeypatch.setattr(module, "gate_steam_write", lambda _app, change, *_args, **_kw: changes.append(change))
    return changes


def folder_with(tmp_path, *files, name="Sample VN"):
    folder = tmp_path / name
    for file in files:
        (folder / file).parent.mkdir(parents=True, exist_ok=True)
        (folder / file).write_bytes(b"MZ")
    folder.mkdir(exist_ok=True)
    return folder


def press(app, *actions):
    for action in actions:
        app._handle_controller_action(action)


def knows(app, *titles):
    """VNDB has these titles."""
    app.non_steam_manager.match_vn_metadata = lambda title, _file="": (
        {**NOVEL, "title": title} if title in titles else {"title": title, "vndb_id": None, "rating": None}
    )


# ------------------------------------------------------------ the way there


def test_the_picker_comes_first(app, tmp_path):
    folder = folder_with(tmp_path, "game.exe")
    app.open_add_game()
    picker = only_dialog(app)
    assert isinstance(picker, PathPicker) and dialogs.open_pages(app) == []
    picker.finish(folder)
    page, = dialogs.open_pages(app)
    assert page.game_path == folder and page.title_now() == "Sample VN"


def test_leaving_the_picker_adds_nothing(app):
    app.open_add_game()
    only_dialog(app).cancel()
    assert dialogs.open_overlays(app) == [] and app._modal_controller_stack == []


# ------------------------------------------------------------ the file that starts the game


@pytest.mark.parametrize("files, refused", [
    ([], True), (["readme.txt"], True), (["setup.exe"], True), (["game.exe"], False), (["bin/game.exe"], False),
])
def test_refuses_a_folder_without_a_game_before_the_steam_question(app, tmp_path, asked, files, refused):
    page = add_page(app, folder_with(tmp_path, *files))
    assert ("found nothing that starts a game in “Sample VN”" in page.problem) is refused
    # Such a choice leads to another one, and any other to the button that adds the game.
    assert page.focused().name == ("Another game" if refused else "add")
    page.add()
    assert (asked == []) is refused and bool(page.problem) is refused
    assert "Another game" in texts(page.scrim) and ("No file found" in texts(page.scrim)) is refused


@pytest.mark.parametrize("name, refused", [("notes.txt", True), ("game.sh", False)])
def test_refuses_a_file_that_is_no_program(app, tmp_path, asked, name, refused):
    (tmp_path / name).write_bytes(b"x")
    add_page(app, tmp_path / name).add()
    assert (asked == []) is refused


def test_a_folder_that_cannot_be_read_says_so(app, tmp_path):
    def refuse(_path):
        raise PermissionError(13, "Permission denied")

    app.non_steam_manager.find_game_executable = refuse
    page = add_page(app, tmp_path)
    page.add()
    assert "cannot read" in page.problem and any("cannot read" in text for text in texts(page.strip))


def test_a_game_that_went_away_is_not_added(app, tmp_path, asked):
    folder = folder_with(tmp_path, "game.exe")
    page = add_page(app, folder)
    (folder / "game.exe").unlink()
    folder.rmdir()
    page.add()
    assert "not there any more" in page.problem and asked == []


def test_another_file(app, tmp_path, asked):
    folder = folder_with(tmp_path, "Sample VN.exe", "other.exe")
    page = add_page(app, folder)
    assert "Sample VN.exe" in texts(page.list)
    press(app, *[ACTION_DOWN] * 4, ACTION_SELECT)
    picker = only_dialog(app)
    next(item for item in picker.items if item.name == "other.exe").press()
    assert "other.exe" in texts(page.list) and "Sample VN.exe" not in texts(page.list)
    assert page.focused().name == "add"
    press(app, ACTION_SELECT)
    assert [change["game_path"] for change in asked] == [str(folder / "other.exe")]


def test_another_game(app, tmp_path):
    page = add_page(app, folder_with(tmp_path, name="Not a game"), title="My own title")
    assert page.problem
    page.choose_game()
    only_dialog(app).finish(folder_with(tmp_path, "game.exe"))
    assert not page.problem and page.title_now() == "Sample VN" and page.focused().name == "add"
    page.choose_game()
    only_dialog(app).cancel()
    assert page.title_now() == "Sample VN"


# ------------------------------------------------------------ the title, and what VNDB knows


def test_what_is_said_about_the_novel():
    details = {"developer": "Sample Studio", "released": "2019-04-01", "length_str": "About 40 hours"}
    assert found_text(NOVEL, details, "sample vn!") == "Found on VNDB: Sample Studio, 2019. About 40 hours, rated 8.4."
    assert found_text(NOVEL, {}, "Sample") == "Found on VNDB as “Sample VN”: Rated 8.4."
    assert found_text({**NOVEL, "rating": None}, {}, "Sample VN") == "Found on VNDB."


def test_the_page_shows_what_vndb_knows(app, tmp_path):
    knows(app, "Sample VN")
    picture = tmp_path / "cover.png"
    Image.new("RGB", (60, 90), (200, 10, 10)).save(picture)
    app.cover_manager.preview_cover = lambda *ids: picture.read_bytes() if ids == ("v900001", None) else None
    app.vndb_scanner.load_details = lambda _id: {"developer": "Sample Studio"}
    page = AddPage(app, folder_with(tmp_path, "game.exe"))
    pump(app, lambda: page._covers and "Sample Studio" in page.lbl_match.cget("text"))
    shown = page.cover.cget("image").cget("light_image")
    assert shown.getpixel((shown.width // 2, shown.height // 2)) == (200, 10, 10)


def test_another_title_is_looked_up_again(app, tmp_path):
    knows(app, "Sample VN", "Sample VN 2")
    started, go_on = threading.Event(), threading.Event()
    asked = []

    def slow(novel):
        asked.append(novel)
        started.set()
        assert go_on.wait(10)
        return {"developer": "Too late"}

    app.vndb_scanner.load_details = slow
    page = AddPage(app, folder_with(tmp_path, "game.exe"))
    pump(app, started.is_set)
    page.entry_title.insert("end", " unknown")
    page._typed()
    assert "does not know this title" in page.lbl_match.cget("text")
    go_on.set()
    pump(app, lambda: page._covers)  # the answer about the first title is here
    assert "does not know this title" in page.lbl_match.cget("text") and asked == ["v900001"]
    page.entry_title.delete(0, "end")
    page._typed()
    assert "needs a title" in page.lbl_match.cget("text")


def test_vndb_that_cannot_be_reached_changes_nothing(app, tmp_path, asked):
    knows(app, "Sample VN")

    def refuse(*_a):
        raise OSError("no network")

    app.cover_manager.preview_cover = app.vndb_scanner.load_details = refuse
    page = AddPage(app, folder_with(tmp_path, "game.exe"))
    pump(app, lambda: page._covers)
    page.add()
    assert "Found on VNDB" in page.lbl_match.cget("text") and len(asked) == 1


def test_a_game_needs_a_title(app, tmp_path, asked):
    page = add_page(app, folder_with(tmp_path, "game.exe"), title="  ")
    page.add()
    assert "needs a title" in page.problem and asked == []
    assert page.focused().name == "title"


def test_the_title_is_kept_in_another_size(app, tmp_path):
    page = add_page(app, folder_with(tmp_path, "game.exe"), title="My own title")
    app.geometry("1000x610")
    pump(app, lambda: page.layout.compact)
    assert page.entry_title.get() == "My own title" and page.focused().name == "add"


# ------------------------------------------------------------ the pad


@pytest.fixture
def page(app, tmp_path):
    return add_page(app, folder_with(tmp_path, "game.exe"))


def test_the_pad_reaches_everything(app, page):
    assert (page.zone, page.focused().name) == (STRIP, "add")
    press(app, ACTION_LEFT)
    assert page.focused().name == "cancel"
    seen = []
    for _ in range(4):
        press(app, ACTION_DOWN)
        seen.append(page.focused().name)
    assert seen == ["title", "Search VNDB", "Another game", "Another file"]
    press(app, ACTION_LEFT)  # the cover is nothing to press
    assert page.zone == ITEMS
    press(app, ACTION_UP, ACTION_UP, ACTION_UP, ACTION_UP)
    assert page.focused().name == "add"
    press(app, ACTION_RIGHT)
    assert page.focused().name == "add"


def test_only_a_press_on_the_title_opens_the_keyboard(app, page):
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show:
        press(app, ACTION_DOWN, ACTION_DOWN, ACTION_UP)
        show.assert_not_called()
        press(app, ACTION_SELECT)
    show.assert_called_once_with()


def test_back_leaves(app, page):
    press(app, ACTION_BACK)
    assert not page.alive() and app._modal_controller_stack == []


def test_the_page_names_a_shortcut_and_its_button_when_it_works(app, page):
    """The strip says what happens, and only leaving is left to press."""
    app._start_mutation = lambda _work: None
    app.steam_scanner = SimpleNamespace(get_steam_root=lambda: None)
    with patch.object(module, "gate_steam_write", side_effect=lambda _app, _change, start, **_kw: start()):
        page.add()
    assert [button.cget("text") for button in page.strip.buttons] == ["Close"]
    page.choose_game()
    page.choose_file()
    assert dialogs.open_dialogs(app) == []


def test_added(app, page):
    app.refresh_data = MagicMock()
    with patch.object(app.non_steam_manager, "register_non_steam_game", return_value=(True, "Added", 5)) as register:
        page.add()
        pump(app, lambda: not jobs.busy(app))
    register.assert_called_once_with(
        game_path=page.game_path, app_name="Sample VN", replace_same_name=False, replace_target=None, novel=None,
        no_patch=False, hide=False,
    )
    app.refresh_data.assert_called_once_with()
    assert not page.alive()


def test_a_version_that_needs_no_patch(app, tmp_path, asked):
    folder = folder_with(tmp_path, "game.exe")
    page = add_page(app, folder)
    press(app, *[ACTION_DOWN] * 6, ACTION_SELECT)
    assert page.focused().name == module.NO_PATCH and page.no_patch
    page.choose_file()  # the rows are drawn again
    only_dialog(app).finish(folder / "game.exe")
    page.add()
    assert [change["no_patch"] for change in asked] == [True] and page.answer()["no_patch"]
    app.config_manager.note_game_answer(folder, page.answer())
    page.close()
    again = AddPage(app, folder)
    assert again.no_patch
    again.tick_no_patch()
    again.add()
    assert asked[-1]["no_patch"] is False and "no_patch" not in (again.answer() or {})


def test_a_game_to_hide_in_steam(app, tmp_path, asked):
    folder = folder_with(tmp_path, "game.exe")
    page = add_page(app, folder)
    press(app, *[ACTION_DOWN] * 7, ACTION_SELECT)
    assert page.focused().name == "Hide in Steam" and page.hide
    page.add()
    assert asked[-1]["hide"] is True and page.answer()["hide"]


def test_a_game_steam_hides_already_is_ticked(app, tmp_path):
    folder = folder_with(tmp_path, "bin/game.exe")
    app._all_supported_games = {"5": {"exe_path": str(folder / "bin/game.exe"), "is_non_steam": True, "shortcut_app_id": "5"}}
    assert not AddPage(app, folder).hide
    app.config_manager.note_steam_hiding(5, "hidden")
    assert AddPage(app, folder).hide


def test_a_game_that_is_marked_already_is_ticked(app, tmp_path):
    folder = folder_with(tmp_path, "bin/game.exe")
    app._all_supported_games = {"5": {"exe_path": str(folder / "bin/game.exe"), "no_patch_needed": True}}
    assert AddPage(app, folder).no_patch


def test_the_launch_option_code_is_loaded_with_the_window():
    """Its first import on a worker thread could free Tk fonts there, which blocks the worker."""
    code = "import sys, furokuya.gui.steam_gate; print('furokuya.steam_launch_options' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "True", done.stderr
