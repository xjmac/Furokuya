"""The library as it was drawn: the bar, the order, the covers, and the lines at the bottom."""

import itertools
import time

import customtkinter as ctk
import pytest

from tests._window import make_game, only_dialog, open_window, pump, show_library
from furokuya import places
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_SEARCH, ACTION_SELECT
from furokuya.gui import parts, theme
from furokuya.gui.look import text_width
from furokuya.gui.views.poster_card import in_two_lines
from furokuya.scan_status import FAILED, ScanStatus
from furokuya.steamos_helper import SteamOSHelper


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    monkeypatch.setattr(SteamOSHelper, "show_onscreen_keyboard", lambda *a: None)
    monkeypatch.setattr(SteamOSHelper, "hide_onscreen_keyboard", lambda *a: None)
    with open_window() as window:
        yield window


@pytest.fixture
def games(tmp_path):
    words = ["Missing", "Patched", "Ready", "Clean", "Ready"]
    return {
        str(900001 + n): make_game(tmp_path, str(900001 + n), f"Sample VN {n}", word) for n, word in enumerate(words)
    }


def settle(app):
    for _ in range(8):
        app.update()


def right_edge(widget):
    return widget.winfo_rootx() + widget.winfo_width()


# ------------------------------------------------------------ the bar


def test_the_library_starts_from_a_to_z(app, games):
    show_library(app, games)
    assert app.sort_var.get() == "A-Z"
    assert [entry["app_id"] for entry in app._card_entries] == sorted(games)


def test_the_order_used_last_is_there_at_the_next_start(temp_config_dir):
    with open_window() as app:
        app.opt_sort._dropdown_callback("Rating")  # picked in the menu
    with open_window() as again:
        assert again.sort_var.get() == "Rating"
        again._cycle_sort()  # with the pad
        chosen = again.sort_var.get()
    assert chosen != "Rating"
    with open_window() as again:
        assert again.sort_var.get() == chosen


def test_an_order_furokuya_does_not_know_means_a_to_z(temp_config_dir):
    ConfigManager().update_and_save({"library_sort": ["Newest"]})
    with open_window() as app:
        assert app.sort_var.get() == "A-Z"


def test_games_that_can_be_patched_now_come_first(app, games):
    games["900003"]["status_info"]["is_installed"] = False
    app.sort_var.set("Ready first")
    show_library(app, games)
    assert [entry["app_id"] for entry in app._card_entries] == ["900005", "900003", "900002", "900001", "900004"]


@pytest.mark.parametrize("size", ["760x480", "1000x610", "1149x700", "1280x800", "1900x1000"])
def test_the_bar_fits_every_window(app, tmp_path, size):
    show_library(app, {str(900001 + n): make_game(tmp_path, str(900001 + n), word="Missing") for n in range(120)})
    app.geometry(size)
    settle(app)
    filters = [button for button in app._chip_buttons if button.winfo_ismapped()]
    assert right_edge(filters[-1]) < app.btn_search.winfo_rootx()
    assert right_edge(app.btn_settings) <= right_edge(app)
    for button in (*filters, app.btn_search, app.btn_view, app.btn_refresh, app.btn_add_non_steam):
        assert min(button.winfo_width(), button.winfo_height()) >= theme.MIN_TOUCH_TARGET
        assert button._text_label is None or button._text_label.winfo_reqwidth() <= button.winfo_width()


def test_the_search_box_is_there_while_it_is_used(app, games):
    show_library(app, games)
    app.focus_force()
    assert not app.search_row.winfo_ismapped()
    app._handle_controller_action(ACTION_SEARCH)
    app.update()
    assert app.search_row.winfo_ismapped()
    app.search_var.set("Sample VN 1")
    app._handle_controller_action(ACTION_DOWN)
    settle(app)
    assert app._focused_zone == "LIBRARY" and app.search_row.winfo_ismapped()  # it says why games are missing
    pump(app, lambda: len(app._card_entries) == 1)
    app.btn_close_search.invoke()
    app.update()
    assert app.search_var.get() == "" and not app.search_row.winfo_ismapped()

    app._handle_controller_action(ACTION_SEARCH)
    app._handle_controller_action(ACTION_BACK)
    app.update()
    assert not app.search_row.winfo_ismapped()


# ------------------------------------------------------------ titles


@pytest.mark.parametrize(
    "title, shown",
    [
        ("Short", "Short"),
        ("A title of two lines", "A title of\ntwo lines"),
        ("A title that is much too long", "A title\nthat is m…"),
        ("Onewordthatdoesnotfit", "Onewordtha\ntdoesnotf…"),
    ],
)
def test_a_title_has_two_lines_and_says_when_it_goes_on(title, shown):
    assert in_two_lines(title, len, 10) == shown


# ------------------------------------------------------------ the lines at the bottom


def test_the_line_above_the_bottom_bar_shows_only_while_furokuya_works(app):
    def drawn():
        app.update()
        bar = app.progress_bar
        return bar._canvas.bbox("progress_parts") if bar.get() or bar.cget("mode") == "indeterminate" else None

    assert drawn() is None
    app._scan_running = True
    app.progress_bar.configure(mode="indeterminate")
    app.progress_bar.start()
    assert drawn()
    app._scan_running = False
    app._stop_progress(scan=True)
    assert drawn() is None


def test_an_error_is_in_a_yellow_strip_until_it_is_dismissed(app, games):
    show_library(app, games)
    settle(app)
    assert not app.notices.winfo_ismapped()
    app.lbl_status.configure(text="The patch failed. Nothing was changed.", text_color=theme.COLOR_ERROR)
    settle(app)
    strip = app.status_strip
    assert strip.winfo_ismapped() and strip.cget("fg_color") == theme.STRIP_NOTICE[0]
    assert (strip.lead.cget("text"), strip.label.cget("text")) == ("The patch failed.", "Nothing was changed.")
    assert app.lbl_status.cget("text") == "The patch failed. Nothing was changed."

    app._focused_card_idx = len(games) - 1
    app._handle_controller_action(ACTION_DOWN)
    assert app._focused_name() == "problem" and app.lbl_prompt_hints.cget("text").startswith("Enter  Dismiss")
    app._handle_controller_action(ACTION_SELECT)
    settle(app)
    assert not app.notices.winfo_ismapped() and app._focused_zone == "LIBRARY"
    # The same words again are a new problem once something else was said.
    app.lbl_status.configure(text="", text_color=theme.COLOR_TEXT_MUTED)
    app.lbl_status.configure(text="The patch failed. Nothing was changed.", text_color=theme.COLOR_ERROR)
    settle(app)
    assert strip.winfo_ismapped()


def test_a_folder_that_was_not_found_leads_to_the_settings(app, games):
    message = "The patch folder /home/deck/Games/Patches was not found."
    app.repo.scan_status = ScanStatus(FAILED, reason="folder_missing", message=message)
    show_library(app, games)
    app.lbl_status.configure(text=message, text_color=theme.COLOR_WARNING)
    settle(app)
    assert app.status_strip.action_text == "Open Settings"
    app.status_strip.button.invoke()
    assert app._settings_page is not None


@pytest.mark.parametrize("busy", [False, True])
def test_a_quiet_line_without_room_is_never_cut_off_silently(app, busy):
    app.geometry("760x480")
    app._scan_running = busy
    settle(app)
    text = "Reading a very long line about what is going on. " * 4
    app.lbl_status.configure(text=text, text_color=theme.COLOR_TEXT_MUTED)
    settle(app)
    shown = app.lbl_status._label.cget("text")
    assert right_edge(app.lbl_status) <= right_edge(app)
    if busy:
        assert shown.endswith("…") and not app.status_strip.winfo_ismapped()
    else:
        assert shown == "" and app.status_strip.label.cget("text") == text
        assert app.status_strip.cget("fg_color") != theme.STRIP_NOTICE[0]


def test_a_line_stays_where_it_is_while_the_hints_change(app, games):
    """They do with every game under the mouse, and with them the room beside them."""
    show_library(app, games)
    settle(app)
    line, room = app.lbl_status, [1000.0]
    line._room = lambda: room[0]
    line.configure(text="The kept folder is deleted.", text_color=theme.COLOR_SUCCESS)
    places = []
    for room[0] in (1000.0, 20.0, 1000.0, 20.0, 1000.0):
        app.update_controller_prompts()
        settle(app)
        places.append(bool(app.status_strip.winfo_ismapped()))
    assert places == [False, True, True, True, True]
    line.configure(text="Another one.")
    settle(app)
    assert not app.status_strip.winfo_ismapped() and line._label.cget("text") == "Another one."


def test_what_is_done_goes_away_and_a_problem_stays(app, monkeypatch):
    monkeypatch.setattr(parts, "STATUS_MS", 50)
    line = app.lbl_status

    def after_a_while(text, color):
        line.configure(text="", text_color=color)
        line.configure(text=text, text_color=color)
        pump(app, lambda: line._timer is None or app._scan_running)
        for _ in range(20):
            app.update()
            time.sleep(0.01)
        return line.cget("text")

    assert after_a_while("It is deleted.", theme.COLOR_SUCCESS) == ""
    assert after_a_while("The patch failed.", theme.COLOR_ERROR) == "The patch failed."
    app._scan_running = True
    assert after_a_while("Reading.", theme.COLOR_TEXT_MUTED) == "Reading."
    app._scan_running = False
    pump(app, lambda: line.cget("text") == "")


# ------------------------------------------------------------ the first-run page


@pytest.mark.parametrize("size", ["760x480", "1000x610", "1280x800", "1000x1000"])
def test_the_first_page_fits_and_offers_the_share(app, size):
    app.geometry(size)
    app._folder_missing = lambda: True
    app.refresh_data()
    settle(app)
    page = app.first_run
    pump(app, lambda: page._backdrop._photo is not None and page._draw_job is None)
    settle(app)
    buttons = [control.widget for row in page.rows for control in row]
    # The texts are part of the picture. Neither the buttons nor she stand on them.
    taken = [(text.y, text.y + len(text.lines) * text.step) for text in page._texts]
    taken += [(button.winfo_y(), button.winfo_y() + button.winfo_height()) for button in (page.btn_choose, page.btn_add)]
    assert all(above[1] <= below[0] for above, below in itertools.pairwise(sorted(taken)))
    ends = [text.x + max(text_width(ctk.CTkFont(size=text.size), line) for line in text.lines) for text in page._texts]
    assert max(ends) <= page._her[0]
    for row in page.rows:
        for left, right in itertools.pairwise(row):
            assert right_edge(left.widget) < right.widget.winfo_rootx()
    for button in buttons:
        behind = button.face.coords(button.face.behind)
        assert behind == [-button.winfo_x(), -button.winfo_y()]  # the picture goes on in the button
    for control in (control for row in page.rows for control in row):
        assert control.widget.winfo_ismapped()
        assert control.widget.winfo_rooty() + control.widget.winfo_height() <= app.hint_bar.winfo_rooty()
        assert right_edge(control.widget) <= right_edge(app)
    page.btn_share.invoke()
    picker = only_dialog(app)
    assert picker.place.kind == places.SHARE and picker._form is not None
