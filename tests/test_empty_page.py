"""What the library shows when a list has no games: Furoko, a reason and what to do next."""

from unittest.mock import patch

import pytest

from tests._window import make_game, open_window, pump, show_library
from furokuya.controller_manager import ACTION_DOWN, ACTION_LEFT, ACTION_QUICK_ACTION, ACTION_RIGHT, ACTION_SELECT, ACTION_UP
from furokuya.gui import empty_page
from furokuya.gui.empty_page import (
    ADD, ALL_THERE, CLEAR_SEARCH, HIDING, INVITING, LOOKING, PATCHING, SCAN, SCAN_AGAIN, SEARCH_ALL, SEARCHED,
    SHOW_ALL, SHOW_HIDDEN, SHOW_READY, SHRUG, picture, what_to_say,
)

SIZES = ["1920x1080", "1280x800", "1000x610", "800x520"]


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        yield window


@pytest.fixture
def games(app, tmp_path):
    """Two games that need no patch, so every other filter is empty."""
    found = {app_id: make_game(tmp_path, app_id, name, "Clean") for app_id, name in (("900001", "First VN"), ("900002", "Second VN"))}
    show_library(app, found)
    return found


def says(app):
    return app.empty_page.says


def press(app, *actions):
    for action in actions:
        app._handle_controller_action(action)
        app.update()


def behind(app):
    """The picture that every part of the window shows a piece of."""
    return {canvas.itemcget(item, "image") for _frame, canvas, item in app.stage.backdrop._parts}


# ------------------------------------------------------------ what she says


@pytest.mark.parametrize(
    "shown, counts, more, pose, buttons",
    [
        ("ready", {"all": 2}, {}, SHRUG, (SHOW_ALL, SCAN_AGAIN)),
        ("patched", {"all": 2}, {}, PATCHING, (SHOW_ALL,)),
        ("patched", {"all": 2, "ready": 1}, {}, PATCHING, (SHOW_READY, SHOW_ALL)),
        ("missing", {"all": 2}, {}, ALL_THERE, (SHOW_ALL,)),
        ("backup", {"all": 2}, {}, HIDING, (SHOW_ALL,)),
        ("hidden", {"all": 2}, {}, SHRUG, (SHOW_ALL,)),
        ("all", {}, {}, INVITING, (SCAN, ADD)),
        ("ready", {}, {}, INVITING, (SCAN, ADD)),
        ("all", {"hidden": 3}, {}, HIDING, (SHOW_HIDDEN, ADD)),
        ("all", {}, {"scanning": True}, LOOKING, ()),
        ("ready", {"all": 2}, {"scanning": True}, LOOKING, (SHOW_ALL,)),
        ("all", {"all": 2}, {"query": "diner"}, SEARCHED, (CLEAR_SEARCH,)),
        ("ready", {"all": 2}, {"query": "diner"}, SEARCHED, (CLEAR_SEARCH, SEARCH_ALL)),
        ("all", {"all": 2}, {"query": "diner", "scanning": True}, SEARCHED, (CLEAR_SEARCH,)),
    ],
)
def test_every_empty_list_has_its_own_pose_and_buttons(shown, counts, more, pose, buttons):
    said = what_to_say(shown, counts, **more)
    assert (said.pose, said.buttons) == (pose, buttons)
    assert said.title and said.line


def test_the_line_names_what_was_searched_and_where():
    assert what_to_say("ready", {"all": 1}, query="diner").line == "No visual novel in “Ready” matches “diner”."
    found = what_to_say("all", {"all": 1}, query="diner", elsewhere="The search finds 1 in Western.").line
    assert found == "No visual novel here matches “diner”. The search finds 1 in Western."
    assert len(what_to_say("all", {"all": 1}, query="x" * 500).line) < 100


def test_an_empty_library_says_which_games_a_setting_leaves_out():
    assert what_to_say("all", {}, left_out="2 others are left out").line == "2 others are left out"


@pytest.mark.parametrize("pose", [SHRUG, SEARCHED, ALL_THERE, HIDING, INVITING, LOOKING, PATCHING])
def test_there_is_a_picture_of_every_pose(pose):
    assert picture(pose, (500, 300), 40).size == (500, 300)


# ------------------------------------------------------------ in the window


@pytest.mark.parametrize("view", ["Posters", "List"])
def test_it_takes_the_place_of_the_games_and_gives_it_back(app, games, view):
    app._select_view(view)
    pump(app, lambda: app._active_render_job is None and app.stage._painted is not None)
    app._select_filter("backup")
    app.update()
    assert app.empty_page.is_drawn() and app.empty_page.winfo_ismapped()
    assert not app.stage.winfo_ismapped() and not app.scrollable_games._parent_frame.winfo_ismapped()
    hers = behind(app)
    assert len(hers) == 1 and hers != {""}
    app._select_filter("all")
    pump(app, lambda: app._active_render_job is None and app.stage._painted is not None)
    app.update()
    assert not app.empty_page.shown and not app.empty_page.winfo_ismapped()
    assert app.stage.winfo_ismapped() and app.scrollable_games._parent_frame.winfo_ismapped()
    assert len(behind(app)) == 1 and behind(app) != hers, "the picture of the game is back"


@pytest.mark.parametrize("size", SIZES)
def test_the_words_and_buttons_fit_beside_her(temp_config_dir, tmp_path, size):
    with open_window(size) as app:
        app.search_var.set("a rather long name of a visual novel that nobody has")
        show_library(app, {"900001": make_game(tmp_path, word="Clean")})
        for shown in ("all", "ready", "patched", "missing", "backup"):
            app._select_filter(shown)
            app.update()
            page = app.empty_page
            above = page._size[2]
            her_left = empty_page._her_place(page._size[:2], above)[0]
            boxes = [page._area.bbox(item) for item in (page._title, page._line)]
            assert boxes[0][1] >= 0 and boxes[0][3] <= boxes[1][1] + 4, "the title is whole and above the line"
            assert max(box[2] for box in boxes) <= her_left + 8
            for button in page._buttons[: len(says(app).buttons)]:
                assert button.winfo_y() >= boxes[1][3] - 4
                assert button.winfo_y() + button.winfo_height() <= page.winfo_height()
                assert button.winfo_x() + button.winfo_width() <= her_left


def test_it_is_drawn_again_when_the_window_has_another_size(app, games):
    app._select_filter("backup")
    app.update()
    before = app.empty_page._size
    app.geometry("1000x610")
    pump(app, lambda: app.empty_page._size != before and app.empty_page.is_drawn())
    assert app.empty_page._size[0] == app.winfo_width()


# ------------------------------------------------------------ its buttons


def test_the_buttons_lead_out_of_the_empty_list(app, games):
    app._select_filter("ready")
    app.empty_page._buttons[0].invoke()
    pump(app, lambda: len(app._card_entries) == 2)
    assert app._canonical_filter() == "all"

    app._select_filter("ready")
    app.search_var.set("second")
    pump(app, lambda: says(app) is not None and says(app).pose == SEARCHED)
    app.empty_page._buttons[1].invoke()  # search all games
    pump(app, lambda: [one["app_id"] for one in app._card_entries] == ["900002"])

    app.search_var.set("nothing like this")
    pump(app, lambda: says(app) is not None)
    app.empty_page._buttons[0].invoke()  # clear search
    pump(app, lambda: len(app._card_entries) == 2)
    assert app.search_var.get() == ""


def test_an_empty_library_offers_a_scan_and_adding_a_game(app):
    with patch.object(app, "manual_scan") as scan, patch.object(app, "open_add_game") as add:
        app._populate_game_list({})
        assert says(app).buttons == (SCAN, ADD)
        app.empty_page._buttons[0].invoke()
        app.empty_page._buttons[1].invoke()
    scan.assert_called_once_with()
    add.assert_called_once_with()


def test_hidden_games_can_be_shown(app, games):
    for app_id, game in games.items():
        app.config_manager.note_hidden_game(app_id, game["name"])
    app._apply_filters_and_render()
    assert says(app).buttons == (SHOW_HIDDEN, ADD)
    app.empty_page._buttons[0].invoke()
    pump(app, lambda: len(app._card_entries) == 2)


def test_a_controller_reaches_the_buttons(app, games):
    app._select_filter("ready")
    app._focused_zone = "HEADER"
    app._apply_focus_visuals()
    press(app, ACTION_DOWN)
    assert app._focused_zone == "LIBRARY" and app._focused_name() == SHOW_ALL
    press(app, ACTION_RIGHT)
    assert app._focused_name() == SCAN_AGAIN
    press(app, ACTION_QUICK_ACTION)  # there is no game to patch
    assert app.empty_page.shown
    press(app, ACTION_LEFT, ACTION_UP)
    assert app._focused_zone != "LIBRARY"
    press(app, ACTION_DOWN, ACTION_SELECT)
    pump(app, lambda: len(app._card_entries) == 2)


# ------------------------------------------------------------ while a scan runs


def test_during_a_scan_it_does_not_say_that_there_is_nothing(app):
    app._scan_running = True
    app._populate_game_list({}, final=False)
    assert says(app).pose == LOOKING and says(app).buttons == ()
    app._scan_worker_done()
    assert says(app).pose == INVITING


def test_a_filter_is_certain_only_when_the_patches_are_known(app, tmp_path):
    game = make_game(tmp_path, word="Clean", checking=True)
    show_library(app, {"900001": game})
    app._select_filter("ready")
    assert says(app).pose == LOOKING
    game["status_info"]["checking"] = False
    app._apply_filters_and_render()
    assert says(app).pose == SHRUG


def test_a_scan_that_finds_a_game_takes_it_away(app, tmp_path):
    app._populate_game_list({})
    assert app.empty_page.shown
    show_library(app, {"900001": make_game(tmp_path, word="Clean")})
    assert not app.empty_page.shown and len(app._card_entries) == 1


def test_the_loading_picture_waits_for_it(temp_config_dir):
    with open_window(opening=True) as app:
        seen, close = [], app.opening.close
        app.opening.close = lambda: (seen.append(app.empty_page.is_drawn()), close())
        app._populate_game_list({})
        pump(app, lambda: not app.opening.shown)
        assert seen == [True]
