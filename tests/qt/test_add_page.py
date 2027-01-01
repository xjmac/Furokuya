"""The page that adds a game: what it shows about the choice, and what it says before anything is asked or queued."""

import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import vdf
from PIL import Image
from PySide6.QtCore import Qt

from furokuya import novel_search, steam_guard, titles
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT, ACTION_SELECT, ACTION_UP
from furokuya.exceptions import SteamLiveError
from furokuya.non_steam_manager import NonSteamManager
from furokuya.qt import add_page as module
from furokuya.qt import errors, jobs, steam_gate
from furokuya.qt.add_page import AddPage, found_text
from furokuya.qt.column_page import ITEMS, STRIP
from furokuya.qt.constants import MIN_HEIGHT_COMPACT, MIN_WIDTH_COMPACT
from furokuya.qt.file_picker import PathPicker
from furokuya.qt.novel_page import NovelPage
from furokuya.qt.title_page import TitlePage
from furokuya.steam_scanner import SteamScanner
from furokuya.steamos_helper import SteamOSHelper
from tests.qt.helpers import click, find, near, page_says, press_key, resize, seek, type_text, wait_until

NOVEL = {"title": "Sample VN", "vndb_id": "v900001", "rating": 8.42, "matched_app_id": None}
ROW = {
    "id": "v900001", "title": "Sample no Uta", "alttitle": "見本の唄", "olang": "ja", "rating": 78.4, "votecount": 12,
    "released": "2003-12-26", "developers": [{"name": "Sample Studio"}],
    "image": {"url": "https://t.example/1.jpg", "thumbnail": "https://t.example/1.t.jpg", "sexual": 0.2},
}
SIMILAR = {**ROW, "id": "v900002", "title": "Sample no Uta 2", "alttitle": None}
CHOSEN = {"vn_id": "v900001", "vn_title": "Sample no Uta", "rating": 7.8, "votecount": 12, "original_language": "ja",
          "other_titles": ["見本の唄"]}
MANY_TITLES = {
    "id": "v900001", "title": "Kyonyuu Sample", "alttitle": "見本", "olang": "ja", "aliases": ["Honeydew Sample"],
    "titles": [
        {"lang": "de", "title": "Kyonyuu Sample", "official": False}, {"lang": "en", "title": "Fan Sample", "official": False},
        {"lang": "en", "title": "Funbag Sample", "official": True}, {"lang": "ja", "title": "見本", "latin": "Kyonyuu Sample"},
        {"lang": "xx", "title": "Other"},
    ],
}


@pytest.fixture
def app(empty, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    host = empty.host
    monkeypatch.setattr(host, "refresh_data", MagicMock())
    host.non_steam_manager.find_same_name_shortcuts = lambda *_a: []
    host.cover_manager.preview_cover = host.cover_manager.small_vndb_cover = lambda *_a: None
    host._input.app_focused = True
    host._pad_in_hand = True
    host.shown = empty
    return host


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
        app._handle_pad_action(action)


def novels(*rows):
    return novel_search.read_novels({"results": list(rows)})


def knows(app, *known):
    """The stored list has these titles."""
    app.non_steam_manager.match_vn_metadata = lambda title, _file="": (
        {**NOVEL, "title": title} if title in known else {"title": title, "vndb_id": None, "rating": None}
    )


def answers(app, *rows):
    """What VNDB answers from now on. Returns the names it was asked for."""
    asked = []

    def search(text):
        asked.append(text)
        return novels(*rows)

    app.vndb_scanner.search_novels = search
    return asked


def settle(page):
    """The threads of the page are done, and what comes after the typing too."""
    wait_until(lambda: not page.working() and not {"look", "typed"} & set(page._timers))


def opened(app, game, title=None):
    page = AddPage(app, Path(game))
    settle(page)
    if title is not None:
        write(page, title)
        settle(page)
    return page


def write(page, text, key="title"):
    """What the field tells the page."""
    page.view.typed(key, text)


def top(app, kind):
    page = app._open_overlays[-1]
    assert isinstance(page, kind), page
    return page


def picker(app):
    page = top(app, PathPicker)
    wait_until(lambda: not page.working() and page._waiting is None)
    return page


def names(page):
    return [item.name for item in page.items]


def said(page):
    """The line about the visual novel."""
    return page._match_text()


def strip(page):
    return f"{page.view.value('word')} {page.view.value('stripLines')}".replace("\n", " ")


# ------------------------------------------------------------ the way there


def test_the_picker_comes_first(app, tmp_path):
    folder = folder_with(tmp_path, "game.exe")
    app.open_add_game()
    picking = top(app, PathPicker)
    assert app._open_overlays == [picking]
    picking.finish(folder)
    page = top(app, AddPage)
    assert app._open_overlays == [page]
    assert page.game_path == folder and page.title_now() == "Sample VN"


def test_leaving_the_picker_adds_nothing(app):
    app.open_add_game()
    top(app, PathPicker).cancel()
    assert app._open_overlays == []


def test_a_folder_that_answers_late_does_not_stop_the_window(app, tmp_path, asked):
    """A drive that was asleep may take seconds. The page is open meanwhile, and a press on the button counts."""
    folder, go_on = folder_with(tmp_path, "game.exe"), threading.Event()
    look = app.non_steam_manager.find_game_executable

    def slow(path):
        assert go_on.wait(20)
        return look(path)

    app.non_steam_manager.find_game_executable = slow
    page = AddPage(app, folder)
    assert page.title_now() == "Sample VN" and page.focused().name == "Add to Steam"
    wait_until(lambda: page.view.value("note") == "Looking at the folder of the game…")
    assert "No file found" not in page_says(page) and "Several files" not in page_says(page)
    assert "does not know this title" not in page_says(page)
    page.tick_hide()
    assert page.view.value("note") == "Looking at the folder of the game…"  # also when something else changes
    press(app, ACTION_SELECT)
    press(app, ACTION_DOWN)
    write(page, "Mine")
    assert asked == []
    go_on.set()
    wait_until(lambda: asked)
    assert asked[0]["app_name"] == "Mine" and page.view.value("note") == ""
    assert page.focused().name == "title"  # where the user went meanwhile


def test_what_is_chosen_while_the_folder_is_read_counts(app, tmp_path, asked):
    knows(app, "Sample VN")
    folder, go_on = folder_with(tmp_path, "Sample VN.exe", "other.exe"), threading.Event()
    look = app.non_steam_manager.find_game_executable
    app.non_steam_manager.find_game_executable = lambda path: go_on.wait(20) and look(path)
    page = AddPage(app, folder)
    page.choose_file()
    picker(app).finish(folder / "other.exe")
    page.tick_no_patch()
    page.add()
    go_on.set()
    wait_until(lambda: asked)
    assert asked[0]["game_path"] == str(folder / "other.exe") and asked[0]["no_patch"]
    assert page.match["vndb_id"] == "v900001" and page.starts_with() == "other.exe"


def test_the_field_shows_the_title_that_was_found_in_the_folder(app, tmp_path):
    app.non_steam_manager.match_vn_metadata = lambda _title, _file="": {"title": "Another Sample", "vndb_id": None}
    opened(app, folder_with(tmp_path, "game.exe"))
    assert find(app.shown, "titleInput").property("text") == "Another Sample"


def test_a_page_that_was_left_while_the_folder_was_read(app, tmp_path):
    go_on = threading.Event()
    app.non_steam_manager.find_game_executable = lambda _path: go_on.wait(20) and None
    page = AddPage(app, folder_with(tmp_path, "game.exe"))
    press(app, ACTION_BACK)
    go_on.set()
    assert not page.alive() and app._open_overlays == [] and not page.working()


def test_an_error_while_the_folder_is_read_is_said(app, tmp_path):
    app.non_steam_manager.match_vn_metadata = MagicMock(side_effect=ValueError("broken list"))
    page = opened(app, folder_with(tmp_path, "game.exe"))
    assert "broken list" in strip(page) and not page._reading


# ------------------------------------------------------------ the file that starts the game


@pytest.mark.parametrize("files, refused", [
    ([], True), (["readme.txt"], True), (["setup.exe"], True), (["game.exe"], False), (["bin/game.exe"], False),
])
def test_refuses_a_folder_without_a_game_before_the_steam_question(app, tmp_path, asked, files, refused):
    page = opened(app, folder_with(tmp_path, *files))
    assert ("found nothing that starts a game in “Sample VN”" in page.problem) is refused
    # Such a choice leads to another one, and any other to the button that adds the game.
    assert page.focused().name == ("Another game" if refused else "Add to Steam")
    page.add()
    settle(page)
    assert (asked == []) is refused and bool(page.problem) is refused
    assert "Another game" in page_says(page) and ("No file found" in page_says(page)) is refused
    assert ("Not added yet" in strip(page)) is refused


@pytest.mark.parametrize("name, refused", [("notes.txt", True), ("game.sh", False)])
def test_refuses_a_file_that_is_no_program(app, tmp_path, asked, name, refused):
    (tmp_path / name).write_bytes(b"x")
    page = opened(app, tmp_path / name)
    page.add()
    settle(page)
    assert (asked == []) is refused


def test_a_folder_that_cannot_be_read_says_so(app, tmp_path):
    def refuse(_path):
        raise PermissionError(13, "Permission denied")

    app.non_steam_manager.find_game_executable = refuse
    page = opened(app, tmp_path)
    page.add()
    settle(page)
    assert "cannot read" in page.problem and "cannot read" in strip(page)


def test_a_game_that_went_away_is_not_added(app, tmp_path, asked):
    folder = folder_with(tmp_path, "game.exe")
    page = opened(app, folder)
    (folder / "game.exe").unlink()
    folder.rmdir()
    page.add()
    settle(page)
    assert "not there any more" in page.problem and asked == []


def test_another_file(app, tmp_path, asked):
    folder = folder_with(tmp_path, "Sample VN.exe", "other.exe")
    page = opened(app, folder)
    assert "Sample VN.exe" in page_says(page)
    press(app, *[ACTION_DOWN] * 4, ACTION_SELECT)
    picking = picker(app)
    next(item for item in picking.items if item.name == "other.exe").press()
    settle(page)
    assert "other.exe" in page_says(page) and "Sample VN.exe" not in page_says(page)
    assert page.focused().name == "Add to Steam"
    press(app, ACTION_SELECT)
    settle(page)
    assert [change["game_path"] for change in asked] == [str(folder / "other.exe")]


def test_which_of_several_files_is_asked_before_the_game_is_added(app, tmp_path, asked):
    folder = folder_with(tmp_path, "a.exe", "b.exe", name="Sample")
    page = opened(app, folder)
    assert "Several files could start it" in page_says(page) and "Choose a file" in names(page)
    page.add()
    settle(page)
    picker(app).cancel()
    assert asked == [] and "none was chosen" in page.problem
    page.add()
    settle(page)
    picker(app).finish(folder / "b.exe")
    wait_until(lambda: asked)
    assert asked[0]["game_path"] == str(folder / "b.exe") and not page.problem


def test_another_game(app, tmp_path):
    page = opened(app, folder_with(tmp_path, name="Not a game"), title="My own title")
    assert page.problem
    page.choose_game()
    picker(app).finish(folder_with(tmp_path, "game.exe"))
    settle(page)
    assert not page.problem and page.title_now() == "Sample VN" and page.focused().name == "Add to Steam"
    assert find(app.shown, "titleInput").property("text") == "Sample VN"  # the field shows it too
    page.choose_game()
    picker(app).cancel()
    assert page.title_now() == "Sample VN"


def test_the_folders_down_to_the_game(app, tmp_path):
    page = opened(app, folder_with(tmp_path, "game.exe"))
    assert page._path().endswith("/ Sample VN")
    page.folder = Path("/home/deck") / "/".join(f"A folder with a long name {number}" for number in range(9)) / "Sample VN"
    assert page._path().startswith("… / A folder") and page._path().endswith(" / Sample VN")


# ------------------------------------------------------------ the title, and what VNDB knows


def test_what_is_said_about_the_novel():
    details = {"developer": "Sample Studio", "released": "2019-04-01", "length_str": "About 40 hours"}
    assert found_text(NOVEL, details, "sample vn!") == "Found on VNDB: Sample Studio, 2019. About 40 hours, rated 8.4."
    assert found_text(NOVEL, {}, "Sample") == "Found on VNDB as “Sample VN”: Rated 8.4."
    assert found_text({**NOVEL, "rating": None}, {}, "Sample VN") == "Found on VNDB."


def cover_is_red(app):
    """The middle of the large cover, as the window shows it."""
    picture = find(app.shown, "pageCover")
    middle = picture.mapToScene(picture.boundingRect().center()).toPoint()
    return near(app.shown.window.grabWindow().pixelColor(middle).getRgb()[:3], (200, 10, 10))


def test_the_page_shows_what_vndb_knows(app, tmp_path):
    knows(app, "Sample VN")
    picture = tmp_path / "cover.png"
    Image.new("RGB", (60, 90), (200, 10, 10)).save(picture)
    app.cover_manager.preview_cover = lambda *ids: picture.read_bytes() if ids == ("v900001", None) else None
    app.vndb_scanner.load_details = lambda _id: {"developer": "Sample Studio"}
    page = opened(app, folder_with(tmp_path, "game.exe"))
    assert "Sample Studio" in page_says(page) and any(part.kind == "icon" for part in page.view.parts)
    wait_until(lambda: cover_is_red(app))
    write(page, "Another one")
    settle(page)
    wait_until(lambda: not cover_is_red(app))  # the cover says that there is none for it
    assert not any(part.kind == "icon" for part in page.view.parts)


def test_another_title_is_looked_up_again(app, tmp_path):
    knows(app, "Sample VN", "Sample VN 2")
    started, go_on, asked = threading.Event(), threading.Event(), []

    def slow(novel):
        asked.append(novel)
        started.set()
        assert go_on.wait(20)
        return {"developer": "Too late"}

    app.vndb_scanner.load_details = slow
    page = AddPage(app, folder_with(tmp_path, "game.exe"))
    wait_until(started.is_set)
    write(page, "Sample VN unknown")
    assert "does not know this title" in said(page)
    go_on.set()
    settle(page)
    assert "Too late" not in page_says(page) and asked == ["v900001"]
    write(page, "")
    assert "needs a title" in said(page)


def test_what_comes_late_is_not_shown_for_another_novel(app, tmp_path):
    numbers = {"Sample VN": "v900001", "Sample VN 2": "v900002"}
    app.non_steam_manager.match_vn_metadata = lambda title, _file="": {
        "title": title, "vndb_id": numbers.get(title), "rating": None,
    }
    started, go_on = threading.Event(), threading.Event()

    def slow(novel):
        if novel == "v900002":
            return {"developer": "Second Studio"}
        started.set()
        assert go_on.wait(20)
        return {"developer": "Too late"}

    app.vndb_scanner.load_details = slow
    page = AddPage(app, folder_with(tmp_path, "game.exe"))
    wait_until(started.is_set)
    write(page, "Sample VN 2")
    shown = []
    page._draw_again = lambda: (AddPage._draw_again(page), shown.append(page_says(page)))
    go_on.set()
    settle(page)
    assert "Second Studio" in page_says(page) and not any("Too late" in each for each in shown)


def test_vndb_that_cannot_be_reached_changes_nothing(app, tmp_path, asked):
    knows(app, "Sample VN")

    def refuse(*_a):
        raise OSError("no network")

    app.cover_manager.preview_cover = app.vndb_scanner.load_details = refuse
    page = opened(app, folder_with(tmp_path, "game.exe"))
    page.add()
    settle(page)
    assert "Found on VNDB" in page_says(page) and len(asked) == 1


def test_a_game_needs_a_title(app, tmp_path, asked):
    page = opened(app, folder_with(tmp_path, "game.exe"), title="  ")
    page.add()
    settle(page)
    assert "needs a title" in page.problem and asked == []
    assert page.focused().name == "title"


def test_the_title_is_kept_in_another_size(app, tmp_path):
    resize(app.shown, 1280, 800)
    page = opened(app, folder_with(tmp_path, "game.exe"))
    press(app, ACTION_DOWN, ACTION_SELECT)
    type_text(app.shown, " two")
    press(app, ACTION_BACK)
    settle(page)
    wide = find(app.shown, "pageCover").width()
    page._focus(STRIP)
    resize(app.shown, 1000, 610)
    wait_until(lambda: page.layout.compact)
    assert find(app.shown, "titleInput").property("text") == page.title_now() == "Sample VN two" and page.focused().name == "Add to Steam"
    wait_until(lambda: find(app.shown, "pageCover").width() < wide)


def test_typing_a_title_with_the_keyboard(app, tmp_path):
    """The name of the folder has to go first. Enter ends the typing, and the letters stay in the field meanwhile."""
    page = opened(app, folder_with(tmp_path, "game.exe"))
    press(app, ACTION_DOWN, ACTION_SELECT)
    wait_until(lambda: page.typing == "title")
    type_text(app.shown, " two")
    assert page.title_now() == "Sample VN two" and page._own_title
    settle(page)  # the page looked the title up, and drew its rows again
    assert page.typing == "title"
    type_text(app.shown, "!")
    assert page.title_now() == "Sample VN two!"
    press_key(app.shown, Qt.Key.Key_Return)
    assert page.typing == "" and page.alive() and page.focused().name == "title"


# ------------------------------------------------------------ the page asks VNDB by itself


def test_a_title_that_is_not_in_the_stored_list_is_found_by_itself(app, tmp_path, asked):
    row = {**ROW, "title": "Sample: My Song!"}
    questions = answers(app, SIMILAR, row)
    go_on, search = threading.Event(), app.vndb_scanner.search_novels
    app.vndb_scanner.search_novels = lambda text: go_on.wait(20) and search(text)
    page = AddPage(app, folder_with(tmp_path, "game.exe", name="sample my song"))
    wait_until(lambda: said(page) == module._ASKING)
    assert page.focused().name == "Add to Steam"  # nothing waits for the answer
    go_on.set()
    settle(page)
    assert questions == ["Sample My Song"] and "Found on VNDB" in page_says(page)
    assert page.title_now() == "Sample: My Song!" and module._CONFIRM not in names(page)
    assert find(app.shown, "titleInput").property("text") == "Sample: My Song!"
    assert page.answer() is None  # the user said nothing that has to be remembered
    page.add()
    settle(page)
    assert asked[0]["novel"]["vn_id"] == "v900001"


def test_a_similar_novel_is_only_suggested(app, tmp_path):
    answers(app, SIMILAR, ROW)
    go_on, search = threading.Event(), app.vndb_scanner.search_novels
    app.vndb_scanner.search_novels = lambda text: go_on.wait(20) and search(text)
    page = AddPage(app, folder_with(tmp_path, "game.exe", name="Sample Uta"))
    wait_until(lambda: said(page) == module._ASKING)
    press(app, ACTION_DOWN, ACTION_DOWN)
    assert page.focused().name == "Search VNDB"
    go_on.set()
    settle(page)
    assert page.focused().name == "Search VNDB"  # it moved down, and the focus with it
    assert names(page)[1] == module._CONFIRM and "not sure" in page_says(page)
    assert "Is it this one? Sample Studio, 2003 Sample no Uta 2" in page_says(page)
    assert not page.match["vndb_id"] and page.novel is None and page._found is None
    page.items[1].press()
    settle(page)
    assert page.novel["vn_id"] == "v900002" and "Found on VNDB" in page_says(page)
    assert page.title_now() == "Sample no Uta 2" and module._CONFIRM not in names(page)


def test_two_novels_with_the_name_are_not_told_apart(app, tmp_path):
    answers(app, ROW, {**ROW, "id": "v900003"})
    page = opened(app, folder_with(tmp_path, "game.exe", name="Sample no Uta"))
    assert not page.match["vndb_id"] and page._maybe.record["vn_id"] == "v900001"


def test_a_search_that_breaks_off_stops_nothing(app, tmp_path):
    def broken(_text):
        raise ValueError("no list")

    app.vndb_scanner.search_novels = broken
    page = opened(app, folder_with(tmp_path, "game.exe"))
    assert "does not know this title" in said(page) or "did not answer" in said(page)
    assert page.focused().name == "Add to Steam" and not page.problem


def test_the_title_without_a_novel_leads_to_the_search(app, tmp_path):
    answers(app)
    page = opened(app, folder_with(tmp_path, "game.exe"))
    page.choose_title()
    assert isinstance(top(app, NovelPage), NovelPage)


def test_nothing_found_and_no_answer(app, tmp_path):
    answers(app)
    folder = folder_with(tmp_path, "game.exe", name="Sample no Uta")
    page = opened(app, folder)
    assert said(page) == module._NOTHING
    page.close()
    app.vndb_scanner.search_novels = lambda _text: None
    assert "does not know this title" in said(opened(app, folder))


def test_a_typed_title_is_asked_for_and_stays(app, tmp_path):
    questions = answers(app, ROW)
    page = opened(app, folder_with(tmp_path, "game.exe", name="Sample Uta"))
    write(page, "sample no uta")
    assert page._maybe is None and module._CONFIRM not in names(page)
    settle(page)
    assert questions == ["Sample Uta", "sample no uta"]
    assert page.title_now() == "sample no uta" and page._found == CHOSEN
    write(page, "sample no uta 7")
    assert page._found is None and not page.match["vndb_id"]


def test_an_answer_for_an_older_title_is_dropped(app, tmp_path):
    go_on = threading.Event()
    app.vndb_scanner.search_novels = lambda text: go_on.wait(20) and novels(ROW) if text == "Sample no Uta" else []
    page = AddPage(app, folder_with(tmp_path, "game.exe", name="Sample no Uta"))
    wait_until(lambda: said(page) == module._ASKING)
    write(page, "Sample no Uta 7")
    go_on.set()
    settle(page)
    assert page._found is None and not page.match["vndb_id"]


# ------------------------------------------------------------ the novel and the title the user chooses


def test_choosing_a_novel_with_the_pad(app, tmp_path, asked):
    page = opened(app, folder_with(tmp_path, "game.exe", name="smp_en"))
    questions = answers(app, ROW, {**ROW, "id": "v900002", "title": "Sample no Uta 2"})
    press(app, ACTION_DOWN, ACTION_DOWN, ACTION_SELECT)
    search = top(app, NovelPage)
    settle(search)
    assert set(questions) == {page.title_now()}
    assert names(search) == ["name", "v900001", "v900002"]
    press(app, ACTION_DOWN, ACTION_UP, ACTION_SELECT)  # the focus begins at the best answer
    assert not search.alive()
    top(app, TitlePage)
    press(app, ACTION_SELECT)  # the title that is suggested
    settle(page)
    assert page.focused().name == "Add to Steam"
    assert page.title_now() == "Sample no Uta" and "Found on VNDB" in page_says(page)
    write(page, "Sample no Uta, English")
    assert "as “Sample no Uta”" in said(page)  # another title is no other novel
    settle(page)
    press(app, ACTION_SELECT)
    settle(page)
    assert [(change["app_name"], change["novel"]) for change in asked] == [("Sample no Uta, English", CHOSEN)]


def test_a_title_the_user_typed_stays(app, tmp_path):
    page = opened(app, folder_with(tmp_path, "game.exe"), title="My own title")
    answers(app, ROW)
    page.choose_novel()
    search = top(app, NovelPage)
    settle(search)
    search.items[1].press()
    settle(page)
    assert page.title_now() == "My own title" and page.novel == CHOSEN and top(app, AddPage) is page


def test_another_game_forgets_the_choice(app, tmp_path):
    folder = folder_with(tmp_path, "game.exe")
    page = opened(app, folder)
    page._use(novels(ROW)[0])
    top(app, TitlePage).close()
    page.tick_no_patch()
    page._take(folder)
    settle(page)
    assert page.novel is None and not page.no_patch and page.title_now() == "Sample VN"


def test_leaving_the_search_changes_nothing(app, tmp_path):
    page = opened(app, folder_with(tmp_path, "game.exe"), title="Sample VN")
    answers(app, ROW)
    page.choose_novel()
    press(app, ACTION_BACK)
    assert page.alive() and page.novel is None and page.title_now() == "Sample VN"


def test_the_title_is_picked_after_the_novel(app, tmp_path):
    novel, = novels(MANY_TITLES)
    app.vndb_scanner.search_novels = lambda _text: [novel]
    page = opened(app, folder_with(tmp_path, "game.exe", name="kf"))
    page.choose_novel()
    search = top(app, NovelPage)
    write(search, "Honeydew", "name")
    search.choose(novel)
    choice = top(app, TitlePage)
    assert choice.focused().name == page.title_now() == "Honeydew Sample"  # what was searched for
    press(app, ACTION_DOWN, ACTION_SELECT)
    settle(page)
    assert not choice.alive() and page.title_now() == "Other" and page.focused().name == "Add to Steam"
    assert find(app.shown, "titleInput").property("text") == "Other"
    page.choose_title()
    again = top(app, TitlePage)
    write(again, "")
    again.use_typed()
    assert again.alive()  # an empty title is none
    write(again, " My own ")
    again.use_typed()
    assert page.title_now() == "My own"


def test_the_setting_names_a_game_that_fits_a_novel(app, tmp_path):
    novel, = novels(MANY_TITLES)
    app.vndb_scanner.novels_with = lambda ids: [novel] if ids == ["v900001"] else []
    app.non_steam_manager.match_vn_metadata = lambda *_a: {
        "title": "Kyonyuu Sample", "vndb_id": "v900001", "rating": None, "matched_app_id": None,
    }
    folder = folder_with(tmp_path, "game.exe")
    page = opened(app, folder)
    assert page.title_now() == "Funbag Sample" and page.novel is None and page.answer() is None
    page.close()
    app.config_manager.config["titles"] = titles.ORIGINAL
    assert opened(app, folder).title_now() == "見本"


# ------------------------------------------------------------ the pad and the mouse


@pytest.fixture
def page(app, tmp_path):
    return opened(app, folder_with(tmp_path, "game.exe"), title="Sample VN")


def test_the_pad_reaches_everything(app, page):
    page._focus(STRIP)
    assert (page.zone, page.focused().name) == (STRIP, "Add to Steam")
    press(app, ACTION_LEFT)
    assert page.focused().name == "Cancel"
    seen = []
    for _ in range(7):
        press(app, ACTION_DOWN)
        seen.append(page.focused().name)
    assert seen == ["title", "Search VNDB", "Another game", "Another file", "Choose a title", module.NO_PATCH, "Hide in Steam"]
    press(app, ACTION_LEFT)  # the cover is nothing to press
    assert page.zone == ITEMS
    press(app, *[ACTION_UP] * 7)
    assert page.focused().name == "Add to Steam"
    press(app, ACTION_RIGHT)
    assert page.focused().name == "Add to Steam"


def test_only_a_press_on_the_title_opens_the_keyboard(app, page):
    page._focus(STRIP)
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show:
        press(app, ACTION_DOWN, ACTION_DOWN, ACTION_UP)
        show.assert_not_called()
        press(app, ACTION_SELECT)
    show.assert_called_once_with()


def test_back_leaves(app, page):
    press(app, ACTION_BACK)
    assert not page.alive() and app._open_overlays == []


def test_a_click_on_a_row_does_what_it_says(app, page):
    resize(app.shown, 1280, 800)
    wait_until(lambda: page.view.value("viewHeight") > 500 and seek(app.shown, f"tick {module.NO_PATCH}") is not None)
    click(find(app.shown, f"tick {module.NO_PATCH}"))
    wait_until(lambda: page.no_patch)
    click(find(app.shown, "row folder"))
    top(app, PathPicker)


# ------------------------------------------------------------ adding it


def test_the_page_says_when_it_works(app, page, monkeypatch):
    """The strip says what happens, and only leaving is left to press."""
    monkeypatch.setattr(app, "_start_mutation", lambda _work: None)
    with patch.object(module, "gate_steam_write", side_effect=lambda _app, _change, start, **_kw: start()):
        page.add()
        settle(page)
    assert [button.name for button in page.buttons] == ["Close"] and "Adding the game" in strip(page)
    page.choose_game()
    page.choose_file()
    page.choose_novel()
    page.choose_title()
    page.tick_no_patch()
    page.tick_hide()
    page.add()
    assert app._open_overlays == [page] and not page.no_patch and not page.hide


def test_added(app, page, monkeypatch):
    finished = []
    monkeypatch.setattr(module, "finish_steam_change", finished.append)
    write(page, "Mine")
    with patch.object(app.non_steam_manager, "register_non_steam_game", return_value=(True, "Added", 5)) as register:
        page.add()
        wait_until(lambda: app.refresh_data.called)
    register.assert_called_once_with(
        game_path=page.game_path, app_name="Mine", replace_same_name=False, replace_target=None, novel=None,
        no_patch=False, hide=False,
    )
    app.refresh_data.assert_called_once_with()
    assert not page.alive() and app._rescan_pending
    wait_until(lambda: not jobs.busy(app))
    assert app.config_manager.game_answers()[str(page.folder)] == {"title": "Mine"}
    assert finished == [app]  # what older changes that waited for Steam leave to say


def test_a_game_that_could_not_be_added(app, page):
    with patch.object(app.non_steam_manager, "register_non_steam_game", side_effect=OSError("disk full")):
        page.add()
        wait_until(lambda: bool(page.problem))
    assert "The game was not added: disk full" in page.problem and "Not added yet" in strip(page)
    assert [button.name for button in page.buttons] == ["Cancel", "Add to Steam"] and not app.refresh_data.called
    wait_until(lambda: not jobs.busy(app))


def test_the_running_steam_adds_it(app, page, monkeypatch):
    monkeypatch.setattr(module, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(module, "add_while_it_runs", lambda _m, change: (False, True))
    page.add()
    wait_until(lambda: app.refresh_data.called)
    assert not page.alive()
    assert "Steam calls it 'game.exe' until Steam has been closed once." in app.status.message


def test_the_icon_that_has_to_wait_is_said(app, page, monkeypatch):
    monkeypatch.setattr(module, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(module, "add_while_it_runs", lambda _m, change: (True, True))
    page.add()
    wait_until(lambda: app.refresh_data.called)
    assert "Added 'Sample VN' to Steam. Its icon is there once Steam has been closed." in app.status.message


def test_an_error_while_the_running_steam_adds_it_is_said(app, page, monkeypatch):
    monkeypatch.setattr(module, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(module, "add_while_it_runs", MagicMock(side_effect=OSError("disk full")))
    page.add()
    wait_until(lambda: bool(page.problem))
    assert "The game was not added: disk full" in page.problem and page.alive()
    wait_until(lambda: not jobs.busy(app))


def test_a_page_that_closed_before_steam_said_no_says_what_to_do(app, page, monkeypatch, asked):
    go_on = threading.Event()

    def refuse(_manager, _change):
        assert go_on.wait(20)
        raise SteamLiveError("Steam gave no answer.")

    monkeypatch.setattr(module, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(module, "add_while_it_runs", refuse)
    page.add()
    wait_until(lambda: page._adding)
    press(app, ACTION_BACK)
    go_on.set()
    wait_until(lambda: "Add it again." in app.status.message)
    assert "Steam gave no answer." in app.status.message and asked == []


def test_when_the_running_steam_does_not_take_it_the_question_comes(app, page, monkeypatch, asked):
    monkeypatch.setattr(module, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(module, "add_while_it_runs", MagicMock(side_effect=SteamLiveError("no answer")))
    page.add()
    wait_until(lambda: asked)
    assert page.alive() and "Add this game to Steam?" in strip(page) and not jobs.busy(app)


def test_when_steam_closed_meanwhile_it_is_added_all_the_same(app, page, monkeypatch):
    """The running Steam gave no answer because it was closing."""
    monkeypatch.setattr(module, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(module, "add_while_it_runs", MagicMock(side_effect=SteamLiveError("gone")))
    with patch.object(app.non_steam_manager, "register_non_steam_game", return_value=(True, "Added", 5)) as register:
        page.add()
        wait_until(lambda: app.refresh_data.called)
    register.assert_called_once()
    assert not page.alive()


def test_declining_the_question_about_steam(app, page, monkeypatch):
    monkeypatch.setattr(module, "steam_can_add", lambda *_a: False)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    monkeypatch.setattr(module.connection_question, "before_change", lambda _app, go: go())
    page.add()
    settle(page)
    app._open_overlays[-1].choose(False)
    assert page.problem == "Steam is running, so the game was not added." and page.focused().name == "Add to Steam"


@pytest.mark.parametrize("meanwhile", ["left", "busy"])
def test_nothing_is_added_when_it_no_longer_fits_once_steam_is_closed(app, page, monkeypatch, meanwhile):
    """Steam takes a while to close. The user can leave the page until then, or start something else."""
    starts = []
    monkeypatch.setattr(module, "gate_steam_write", lambda _app, _change, start, **_kw: starts.append(start))
    page.add()
    settle(page)
    if meanwhile == "left":
        page.close()
    else:
        jobs.announce(app, "Patching Sample VN")
        jobs.begin(app)
    with patch.object(app, "_start_mutation") as begun:
        starts[0]()
    assert not begun.called and not page._adding


def test_another_change_that_runs_is_said(app, page, asked):
    jobs.announce(app, "Patching Sample VN")
    jobs.begin(app)
    page.add()
    settle(page)
    assert page.problem == module.BUSY and asked == []


def test_the_page_can_be_closed_while_the_game_is_added(app, page):
    go_on = threading.Event()

    def register(**_kw):
        assert go_on.wait(20)
        return True, "Added", 5

    with patch.object(app.non_steam_manager, "register_non_steam_game", side_effect=register):
        page.add()
        wait_until(lambda: page._adding)
        press(app, ACTION_BACK)
        assert not page.alive() and jobs.busy(app)
        go_on.set()
        wait_until(lambda: app.refresh_data.called)
    assert app.status.message.startswith("✅") and app._open_overlays == []


# ------------------------------------------------------------ the ticks


def test_a_version_that_needs_no_patch(app, tmp_path, asked):
    folder = folder_with(tmp_path, "game.exe")
    page = opened(app, folder)
    page._focus(STRIP)
    press(app, *[ACTION_DOWN] * 6, ACTION_SELECT)
    assert page.focused().name == module.NO_PATCH and page.no_patch
    page.choose_file()  # the rows are drawn again
    picker(app).finish(folder / "game.exe")
    settle(page)
    page.add()
    settle(page)
    assert [change["no_patch"] for change in asked] == [True] and page.answer()["no_patch"]
    app.config_manager.note_game_answer(folder, page.answer())
    page.close()
    again = opened(app, folder)
    assert again.no_patch
    again.tick_no_patch()
    again.add()
    settle(again)
    assert asked[-1]["no_patch"] is False and "no_patch" not in (again.answer() or {})


def test_a_game_to_hide_in_steam(app, tmp_path, asked):
    page = opened(app, folder_with(tmp_path, "game.exe"))
    page._focus(STRIP)
    press(app, *[ACTION_DOWN] * 7, ACTION_SELECT)
    assert page.focused().name == "Hide in Steam" and page.hide
    page.add()
    settle(page)
    assert asked[-1]["hide"] is True and page.answer()["hide"]


def test_a_game_steam_hides_already_is_ticked(app, tmp_path):
    folder = folder_with(tmp_path, "bin/game.exe")
    app._all_supported_games = {"5": {"exe_path": str(folder / "bin/game.exe"), "is_non_steam": True, "shortcut_app_id": "5"}}
    assert not opened(app, folder).hide
    app.config_manager.note_steam_hiding(5, "hidden")
    assert opened(app, folder).hide


def test_a_game_that_is_marked_already_is_ticked(app, tmp_path):
    folder = folder_with(tmp_path, "bin/game.exe")
    app._all_supported_games = {"5": {"exe_path": str(folder / "bin/game.exe"), "no_patch_needed": True}}
    assert opened(app, folder).no_patch


# ------------------------------------------------------------ with the files of a Steam


@pytest.fixture
def steam(app, tmp_path, monkeypatch):
    root = tmp_path / "Steam"
    config = root / "userdata" / "10001" / "config"
    config.mkdir(parents=True)
    (root / "steamapps").mkdir()
    game = folder_with(tmp_path, "start.exe", name="Sample")
    cover = SimpleNamespace(download_cover=lambda *_a, **_k: None)
    app.non_steam_manager = NonSteamManager(
        root, SimpleNamespace(cache={}, catalog_state=lambda: (), get_cached_vns=dict), cover, app.config_manager,
    )
    monkeypatch.setattr(steam_gate, "_steam_root", lambda _app: root)
    return SimpleNamespace(root=root, file=config / "shortcuts.vdf", game=game, exe=str(game / "start.exe"))


SHOWN, OTHER = (5, "Sample VN", "/old/start.exe"), (6, "Sample VN", "/other/start.exe")


def has(steam, *entries):
    data = {str(i): {"appid": appid, "AppName": name, "Exe": f'"{exe}"'} for i, (appid, name, exe) in enumerate(entries)}
    steam.file.write_bytes(vdf.binary_dumps({"shortcuts": data}))


def entries(steam):
    found = vdf.binary_loads(steam.file.read_bytes())["shortcuts"]
    return [(entry["appid"], entry["AppName"], entry["Exe"].strip('"')) for entry in found.values()]


def question(app, steam):
    page = opened(app, steam.game, title="Sample VN")
    page.add()
    settle(page)
    return page, app._open_overlays[-1]


def test_the_question_shows_the_one_that_is_replaced(app, steam):
    has(steam, SHOWN, OTHER)
    _page, asked = question(app, steam)
    body = asked.value("body")
    assert SHOWN[2] in body and OTHER[2] not in body and "Other shortcuts with this name stay" in body
    asked.choose(True)
    wait_until(lambda: app.refresh_data.called)
    assert entries(steam) == [(5, "Sample VN", steam.exe), OTHER]


def test_keeping_the_one_that_is_there(app, steam):
    has(steam, SHOWN)
    page, asked = question(app, steam)
    asked.choose(False)
    assert "already named “Sample VN”" in page.problem and entries(steam) == [SHOWN]


def test_a_shortcut_that_appeared_after_the_question_is_not_replaced(app, steam):
    has(steam, SHOWN)
    page, asked = question(app, steam)
    has(steam, OTHER)
    asked.choose(True)
    wait_until(lambda: bool(page.problem))
    assert entries(steam) == [OTHER] and NonSteamManager.REPLACE_CHANGED_MESSAGE in page.problem


def test_game_mode_queues_the_one_that_was_shown(app, steam, monkeypatch):
    has(steam, SHOWN)
    page, asked = question(app, steam)
    monkeypatch.setattr(module.connection_question, "before_change", lambda _app, go: go())
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    asked.choose(True)
    waiting = steam_guard.load_pending()
    assert [(item["replace_exe"], item["replace_appid_32"]) for item in waiting] == [(SHOWN[2], 5)]
    assert not page.alive() and steam_guard.PENDING_LABEL in app.status.message


def test_the_window_shows_the_game_it_just_added(empty, tmp_path, monkeypatch):
    """With a real scan."""
    root, game = tmp_path / "Steam", folder_with(tmp_path, "start.exe", name="Sample")
    (root / "steamapps").mkdir(parents=True)
    (root / "userdata" / "10001" / "config").mkdir(parents=True)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: root))
    app = empty.host
    app.steam_scanner = app.service.steam_scanner = SteamScanner()
    app.non_steam_manager.steam_root = root
    app.vndb_scanner.search_novels = lambda _text: []
    app.vndb_scanner.sync_vndb_snapshot = app.cover_manager.download_cover = lambda *_a, **_kw: False
    app.cover_manager.download_hero = lambda *_a, **_kw: False
    app.repo.refresh_patches = lambda **_kw: None
    app.config_manager.config["local_path"] = str(tmp_path)
    opened(app, game, title="A Title Nobody Catalogued").add()
    wait_until(lambda: app._all_supported_games and not app._scan_running and not app._rescan_pending)
    assert [each["name"] for each in app._all_supported_games.values()] == ["A Title Nobody Catalogued"]
    assert ConfigManager().game_answers()[str(game)]["title"] == "A Title Nobody Catalogued"


@pytest.mark.parametrize("size", [(1280, 800), (1000, 610), (MIN_WIDTH_COMPACT, MIN_HEIGHT_COMPACT)])
@pytest.mark.parametrize("while_open", [False, True])
def test_everything_on_the_page_comes_into_sight(app, tmp_path, size, while_open):
    if not while_open:
        resize(app.shown, *size)
    page = opened(app, tmp_path / "A folder with a name that is much too long for one line of the page" / "Sample VN")
    resize(app.shown, *size)
    wait_until(lambda: page.layout.width == size[0] and app.shown.window.height() == size[1])
    assert page.problem
    done = find(app.shown, page.buttons[-1].key)
    wait_until(lambda: 0 < done.mapToScene(done.boundingRect().bottomRight()).x() <= size[0])
    area = find(app.shown, "pageList")
    for index, item in enumerate(page.items):
        page._focus(ITEMS, index)
        row = seek(app.shown, item.key) or find(app.shown, f"{item.key}Input")
        wait_until(lambda row=row: row.mapToItem(area, row.boundingRect().topLeft()).y() >= -1
                   and row.mapToItem(area, row.boundingRect().bottomRight()).y() <= area.height() + 1)
        assert row.mapToScene(row.boundingRect().bottomRight()).x() <= size[0], item.name


def test_the_lake_is_behind_the_page_and_a_missing_picture_stops_nothing(app, tmp_path, monkeypatch):
    opened(app, folder_with(tmp_path, "game.exe")).close()
    wait_until(lambda: seek(app.shown, "pageLake") is None or seek(app.shown, "pageLake").property("paintedWidth") > 0)
    page = opened(app, folder_with(tmp_path, "game.exe"))
    wait_until(lambda: find(app.shown, "pageLake").property("paintedWidth") > 0)
    find(app.shown, "pageLake").setProperty("source", (tmp_path / "none.jpg").as_uri())
    wait_until(lambda: any("none.jpg" in line for line in errors.qml_warnings()))
    press(app, ACTION_DOWN)
    assert page.zone == ITEMS and "Sample VN" in page_says(page)
    errors.clear_qml_warnings()


def test_the_library_shows_the_novel_that_was_chosen(app, tmp_path, steam, monkeypatch):
    added, message, _app_id = app.non_steam_manager.register_non_steam_game(steam.game, "My title", novel=CHOSEN)
    assert added, message
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda *_a: steam.root))
    ((app_id, entry),) = steam_entries(steam)
    found = {app_id: {"name": entry["AppName"], "path": str(steam.game), "is_non_steam": True, "shortcut_app_id": int(app_id)}}
    (shown,) = app.library.build_supported(found).values()
    assert shown["name"] == "My title"
    assert (shown["vndb"]["vn_id"], shown["status_info"]["vn_info"]["rating"]) == ("v900001", 7.8)


def steam_entries(steam):
    found = vdf.binary_loads(steam.file.read_bytes())["shortcuts"]
    return [(str(entry["appid"] % 2**32), entry) for entry in found.values()]
