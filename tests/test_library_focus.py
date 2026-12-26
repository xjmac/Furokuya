"""Where the focus and the list are after opening, leaving, filtering and typing."""

import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

from tests._window import make_game, open_window, pump, show_library
from vnpatchmanager.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_NEXT_TAB,
    ACTION_PREV_TAB,
    ACTION_QUICK_ACTION,
    ACTION_RIGHT,
    ACTION_SCROLL_DOWN,
    ACTION_SEARCH,
    ACTION_SELECT,
    ACTION_UP,
)
from vnpatchmanager.gui.theme import MIN_TOUCH_TARGET
from vnpatchmanager.steamos_helper import SteamOSHelper


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        yield window


@pytest.fixture
def small(temp_config_dir):
    """A window with room for one view at a time."""
    with open_window("1000x700") as window:
        yield window


def settle(app):
    for _ in range(8):
        app.update()


def library(app, tmp_path, count=40, view="List"):
    games = {str(900001 + n): make_game(tmp_path, str(900001 + n), f"Sample VN {n:02}") for n in range(count)}
    app.view_var.set(view)
    show_library(app, games)
    settle(app)
    return games


def top(app):
    return app.scrollable_games._parent_canvas.yview()[0]


def scroll_to(app, fraction):
    app.scrollable_games._parent_canvas.yview_moveto(fraction)
    settle(app)
    return top(app)


def focused(app):
    return str(app._card_entries[app._focused_card_idx]["app_id"])


# ------------------------------------------------------------ the place in the list


def test_back_returns_to_the_card_that_was_opened_with_the_mouse(small, tmp_path):
    games = library(small, tmp_path)
    place = scroll_to(small, 0.5)
    small.open_game_detail("900023", games["900023"])
    settle(small)
    small._handle_controller_action(ACTION_BACK)
    settle(small)
    assert top(small) == pytest.approx(place, abs=0.01)
    assert focused(small) == "900023"


@pytest.mark.parametrize("view", ["List", "Posters"])
def test_closing_the_page_beside_the_library_leaves_the_list_alone(app, tmp_path, view):
    games = library(app, tmp_path, view=view)

    def redrawn(compact):
        """The library has another width beside the page, and is drawn again for it a moment later."""
        pump(app, lambda: app._library_layout.compact is compact and app._active_render_job is None)
        settle(app)

    app.open_game_detail("900023", games["900023"])
    redrawn(compact=True)
    place = scroll_to(app, 0.4)  # the list can be scrolled while the page is open
    app._close_game_page()
    redrawn(compact=False)
    assert top(app) == pytest.approx(place, abs=0.02)


def test_a_rebuild_does_not_jump_to_the_focused_card(app, tmp_path):
    games = library(app, tmp_path)
    place = scroll_to(app, 0.5)
    app._populate_game_list(games)
    pump(app, lambda: app._active_render_job is None)
    settle(app)
    assert top(app) == pytest.approx(place, abs=0.01)
    # The next press does bring the focused card into view.
    app._handle_controller_action(ACTION_DOWN)
    settle(app)
    assert top(app) < 0.1


# ------------------------------------------------------------ the first-run page


def test_the_pad_reaches_choose_folder_and_nothing_hidden(app, tmp_path):
    library(app, tmp_path, 3)
    app._focus_on("filter all")
    app._folder_missing = lambda: True
    app.refresh_data()
    settle(app)
    assert app.btn_choose_folder.winfo_ismapped()
    assert app.btn_choose_folder.cget("border_width") > 0
    choose = Mock()
    app.btn_choose_folder.configure(command=choose)
    with patch.object(app, "_run_card_primary") as primary:
        app._handle_controller_action(ACTION_QUICK_ACTION)
        app._handle_controller_action(ACTION_NEXT_TAB)
        primary.assert_not_called()
        choose.assert_not_called()
        assert app.filter_var.get() == "all" and app._focused_zone == "LIBRARY"
        seen = []
        for action in (ACTION_UP, ACTION_UP, ACTION_DOWN, ACTION_DOWN, ACTION_DOWN, ACTION_DOWN, ACTION_UP, ACTION_UP):
            app._handle_controller_action(action)
            seen.append(app._focused_name())
        there = ["settings", "settings", "choose folder", "network share", "add", "add"]
        assert seen == [*there, "network share", "choose folder"]  # never the hidden bar
        assert app.lbl_prompt_hints.cget("text") == "A  Choose folder"
        app._handle_controller_action(ACTION_SELECT)
        choose.assert_called_once()
    assert app._game_page is None


# ------------------------------------------------------------ the page beside the library


@pytest.mark.parametrize("view", ["List", "Posters"])
@pytest.mark.parametrize("way_back", [ACTION_RIGHT, ACTION_BACK])
def test_the_pad_returns_to_the_page_beside_the_library(app, tmp_path, view, way_back):
    games = library(app, tmp_path, 6, view)
    app.open_game_detail("900001", games["900001"])
    settle(app)
    page = app._game_page
    app._handle_controller_action(ACTION_NEXT_TAB)
    app._handle_controller_action(ACTION_PREV_TAB)
    pump(app, lambda: app._active_render_job is None and len(app._card_entries) == 6)
    app._handle_controller_action(ACTION_DOWN)
    assert app._focused_zone == "LIBRARY"
    assert "Game page" in app.lbl_prompt_hints.cget("text")
    for _ in range(app._library_columns()):
        assert app._focused_zone == "LIBRARY"
        app._handle_controller_action(way_back)
        if way_back == ACTION_BACK:
            break
    assert app._focused_zone == "DETAIL"
    assert app._game_page is page  # still open, and the pad drives it
    app._handle_controller_action(ACTION_BACK)
    assert app._game_page is None


def test_the_pad_returns_to_the_page_when_the_filter_shows_nothing(app, tmp_path):
    games = library(app, tmp_path, 3)
    app.open_game_detail("900001", games["900001"])
    app.search_var.set("no such title")
    pump(app, lambda: not app._card_entries)
    app._focused_zone = "LIBRARY"
    app._handle_controller_action(ACTION_BACK)  # clears the search first
    assert app.search_var.get() == "" and app._focused_zone == "LIBRARY"
    app.search_var.set("no such title")
    pump(app, lambda: not app._card_entries)
    app._handle_controller_action(ACTION_RIGHT)
    assert app._focused_zone == "DETAIL"


def test_right_and_back_stay_in_the_library_without_a_page(app, tmp_path):
    library(app, tmp_path, 3)
    app._handle_controller_action(ACTION_RIGHT)
    app._handle_controller_action(ACTION_BACK)
    assert app._focused_zone == "LIBRARY" and app._focused_card_idx == 1


# ------------------------------------------------------------ the notice about a damaged settings file


def show_notice(app):
    app.config_manager.load_warning = "The default settings are used until you save them again. " * 4
    app._show_config_load_warning()
    settle(app)


def test_the_pad_dismisses_the_settings_notice(app, tmp_path):
    library(app, tmp_path, 3)
    show_notice(app)
    for _ in range(3):
        assert app._focused_zone == "LIBRARY"
        app._handle_controller_action(ACTION_DOWN)
    assert app._focused_zone == "NOTICE" and app.config_banner.winfo_ismapped()
    assert app.btn_dismiss_config_warning.cget("border_width") > 0
    assert "Dismiss" in app.lbl_prompt_hints.cget("text")
    app._handle_controller_action(ACTION_BACK)
    assert app._focused_zone == "LIBRARY" and app.config_banner.grid_info()
    app._handle_controller_action(ACTION_DOWN)
    app._handle_controller_action(ACTION_SELECT)
    assert app._focused_zone == "LIBRARY" and not app.config_banner.grid_info()
    app._handle_controller_action(ACTION_DOWN)
    assert app._focused_zone == "LIBRARY"


def test_right_of_settings_is_the_settings_notice(app, tmp_path):
    library(app, tmp_path, 40)
    app._focus_on("settings")
    app._handle_controller_action(ACTION_RIGHT)
    assert app._focused_zone == "HEADER"
    show_notice(app)
    app._handle_controller_action(ACTION_RIGHT)
    assert app._focused_zone == "NOTICE"


def test_the_settings_notice_fits_a_small_window(small, tmp_path):
    library(small, tmp_path, 3)
    show_notice(small)
    button = small.btn_dismiss_config_warning
    assert button.winfo_height() >= MIN_TOUCH_TARGET
    assert button.winfo_rootx() + button.winfo_width() <= small.winfo_rootx() + small.winfo_width()
    label = small.lbl_config_warning
    assert label.winfo_reqwidth() <= label.winfo_width()


# ------------------------------------------------------------ the search box


@pytest.fixture
def keyboard():
    """Stands in for Steam's on-screen keyboard: its show and hide calls."""
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show, patch.object(
        SteamOSHelper, "hide_onscreen_keyboard"
    ) as hide:
        yield show, hide


def in_search(app):
    return app.focus_get() is app.entry_search._entry


@pytest.mark.parametrize("action", [ACTION_RIGHT, ACTION_DOWN, ACTION_BACK, ACTION_NEXT_TAB])
def test_moving_away_from_the_search_box_ends_typing(app, tmp_path, keyboard, action):
    library(app, tmp_path, 3)
    app.focus_force()
    app._handle_controller_action(ACTION_SEARCH)
    pump(app, lambda: in_search(app))
    app._handle_controller_action(ACTION_SCROLL_DOWN)
    assert in_search(app)  # scrolling is not leaving
    keyboard[1].reset_mock()
    app._handle_controller_action(action)
    assert not in_search(app)
    keyboard[1].assert_called()


def test_b_that_clears_the_search_stays_in_the_box(app, tmp_path, keyboard):
    library(app, tmp_path, 3)
    app.focus_force()
    app._handle_controller_action(ACTION_SEARCH)
    pump(app, lambda: in_search(app))
    app.search_var.set("Sample")
    app._handle_controller_action(ACTION_BACK)
    assert app.search_var.get() == "" and in_search(app)


def test_getting_the_window_back_does_not_reopen_the_keyboard(app, tmp_path, keyboard):
    library(app, tmp_path, 3)
    app.focus_force()
    app._handle_controller_action(ACTION_SEARCH)
    pump(app, lambda: in_search(app))
    settle(app)  # the FocusIn of the first time is handled
    app._focused_zone = "LIBRARY"
    app._search_osk_at = None
    keyboard[0].reset_mock()
    # Another program takes the focus. (A second Tk window in this process would not count as one.)
    other = subprocess.Popen(
        [sys.executable, "-c", "import tkinter as t; w = t.Tk(); w.update(); w.focus_force(); w.mainloop()"]
    )
    try:
        pump(app, lambda: not app._app_has_focus())
    finally:
        other.kill()
        other.wait()
    app.focus_lastfor().focus_force()
    pump(app, lambda: in_search(app))
    settle(app)
    keyboard[0].assert_not_called()
    assert app._focused_zone == "LIBRARY"
    # Choosing the box again does open it.
    app._handle_controller_action(ACTION_SEARCH)
    keyboard[0].assert_called_once()


# ------------------------------------------------------------ the sort menu


def test_keys_and_the_pad_leave_the_library_alone_while_the_sort_menu_is_open(app, tmp_path):
    library(app, tmp_path, 3)
    app.focus_force()
    menu = app.opt_sort._dropdown_menu
    app.opt_sort._open_dropdown_menu()
    pump(app, lambda: menu.winfo_ismapped() and app.focus_get() is menu)
    with patch.object(app, "_run_card_primary") as primary, patch.object(app, "manual_scan") as scan:
        for key in ("Down", "F3", "F5"):
            menu.event_generate(f"<{key}>")
        for action in (ACTION_DOWN, ACTION_QUICK_ACTION, ACTION_SELECT):
            app._handle_pad_action(action)
        settle(app)
        primary.assert_not_called()
        scan.assert_not_called()
    assert app._game_page is None and app._focused_card_idx == 0
    menu.event_generate("<Escape>")
    pump(app, lambda: not menu.winfo_ismapped())
    app._handle_pad_action(ACTION_DOWN)
    assert app._focused_card_idx == 1


def test_the_empty_search_box_has_a_hint(app, keyboard):
    app.focus_force()
    app._focus_search()
    app.update()
    assert app._search_hint.winfo_ismapped() and app._search_hint.cget("text") == "Search titles"
    app.search_var.set("Sample")
    app.update()
    assert not app._search_hint.winfo_ismapped()
    app.search_var.set("")
    app.update()
    assert app._search_hint.winfo_ismapped()
    app._search_hint._label.event_generate("<Button-1>")
    pump(app, lambda: in_search(app))
