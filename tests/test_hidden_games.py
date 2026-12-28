"""Hiding games from the library, and showing them again."""

import json

import pytest

from tests._window import footer, make_game, open_window, pump, show_library
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_NEXT_TAB,
    ACTION_PREV_TAB,
    ACTION_QUICK_ACTION,
    ACTION_RIGHT,
    ACTION_SELECT,
    ACTION_UP,
)
from furokuya.gui import theme
from furokuya.gui.constants import HIDE, SHOW_AGAIN

A, B, C = "900001", "900002", "900003"


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        window.sort_var.set("A-Z")
        yield window


@pytest.fixture
def games(tmp_path):
    return {
        app_id: make_game(tmp_path, app_id, f"Sample VN {n}", word)
        for n, (app_id, word) in enumerate({A: "Ready", B: "Patched", C: "Missing"}.items())
    }


def drawn(app):
    pump(app, lambda: app._active_render_job is None)
    return [entry["app_id"] for entry in app._card_entries]


def selected(app):
    drawn(app)
    return app._selected_entry()["app_id"]


def filters(app):
    return [button.cget("text") for button in app._chip_buttons if button.winfo_manager()]


def press(app, *actions):
    for action in actions:
        app._handle_controller_action(action)
        app.update()


def open_page(app, app_id):
    page = app.open_game_detail(app_id, app._all_supported_games[app_id])
    app.update()
    return page


def button_on(page, text):
    return next(button for button in page._action_buttons if button.cget("text") == text)


def press_on_page(app, text):
    """Move the pad to a button on the open page, and press it."""
    page = app._game_page
    button = button_on(page, text)
    pump(app, lambda: button.cget("state") == "normal")  # right after the press that opened the page it waits
    page._focused_btn_idx = page._action_buttons.index(button)
    press(app, ACTION_SELECT)


def hide(app, app_id):
    open_page(app, app_id)
    press_on_page(app, HIDE)
    drawn(app)


def test_a_hidden_game_leaves_the_library_and_its_counts(app, games):
    show_library(app, games)
    assert filters(app) == ["All 3", "Ready 1", "Patched 1", "Missing 1", "Backup 0"]
    hide(app, A)
    assert app._game_page is None and drawn(app) == [B, C]
    assert filters(app) == ["All 2", "Ready 0", "Patched 1", "Missing 1", "Backup 0", "Hidden 1"]
    assert footer(app) == "Sample VN 0 is hidden. You find it under Hidden."
    app.search_var.set("Sample VN 0")
    pump(app, lambda: app._card_entries == [])


def test_the_mouse_hides_a_game_and_the_next_one_is_selected(app, games):
    show_library(app, games)
    page = open_page(app, B)
    page._no_clicks_until = 0.0
    button_on(page, HIDE).invoke()
    assert drawn(app) == [A, C] and selected(app) == C


def test_the_pad_finds_the_hidden_games_and_shows_one_again(app, games):
    show_library(app, games)
    hide(app, A)
    hide(app, B)
    press(app, ACTION_PREV_TAB)  # from All to the last one
    assert app._canonical_filter() == "hidden" and drawn(app) == [A, B]
    press(app, ACTION_DOWN)
    pump(app, lambda: app.stage.scene.app_id == A and app.stage.button.cget("text") == SHOW_AGAIN)
    press(app, ACTION_QUICK_ACTION)
    assert app._game_page is None and drawn(app) == [B] and app._canonical_filter() == "hidden"
    assert footer(app) == "Sample VN 0 is back in the library."
    press(app, ACTION_SELECT)
    assert app._game_page.app_id == B
    press_on_page(app, SHOW_AGAIN)
    # Nothing is hidden any more, so its filter goes and the whole library is there.
    assert app._canonical_filter() == "all" and drawn(app) == [A, B, C] and selected(app) == B
    assert filters(app)[-1] == "Backup 0"


def test_the_button_on_the_stage_shows_a_hidden_game_again(app, games):
    show_library(app, games)
    hide(app, A)
    app._select_filter("hidden")
    drawn(app)
    pump(app, lambda: app.stage.scene.app_id == A and app.stage.button.cget("text") == SHOW_AGAIN)
    app.stage.button.invoke()
    assert drawn(app) == [A, B, C]


def test_without_hidden_games_the_pad_skips_their_filter(app, games):
    show_library(app, games)
    press(app, ACTION_PREV_TAB)
    assert app._canonical_filter() == "backup"
    press(app, ACTION_NEXT_TAB)
    assert app._canonical_filter() == "all"
    press(app, *[ACTION_RIGHT] * 5)
    assert app._focused_name() == "search"


def test_the_bar_remembers_its_control_when_the_filter_comes(app, games):
    show_library(app, games)
    app._focus_on("scan")
    press(app, ACTION_BACK)
    hide(app, A)
    press(app, ACTION_UP)
    assert app._focused_name() == "scan"


@pytest.mark.parametrize("size", ["760x480", "879x600", "880x600", "999x600", "1000x610", "1149x700", "1280x800"])
def test_the_bar_has_room_for_the_filter(app, tmp_path, size):
    show_library(app, {str(900001 + n): make_game(tmp_path, str(900001 + n), word="Missing") for n in range(240)})
    app.config_manager.config["hidden_games"] = {str(900001 + n): "Sample VN" for n in range(110)}
    app.geometry(size)
    app._apply_filters_and_render()
    for _ in range(8):
        app.update()
    chip = app._chip_buttons[-1]
    assert chip.winfo_ismapped() and min(chip.winfo_width(), chip.winfo_height()) >= theme.MIN_TOUCH_TARGET
    assert chip.winfo_rootx() + chip.winfo_width() < app.btn_search.winfo_rootx()
    assert app.btn_settings.winfo_rootx() + app.btn_settings.winfo_width() <= app.winfo_rootx() + app.winfo_width()


def test_the_new_filter_shows_the_picture_behind_it(app, games):
    show_library(app, games)
    hide(app, A)
    app.update()
    chip = app._chip_buttons[-1]
    assert chip.face.winfo_ismapped()
    assert tuple(chip.face.coords(chip.face.behind)) == (
        app.winfo_rootx() - chip.winfo_rootx(), app.winfo_rooty() - chip.winfo_rooty()
    )


def test_hidden_games_are_still_hidden_after_a_restart_and_a_scan(app, games, temp_config_dir):
    show_library(app, games)
    hide(app, A)
    assert ConfigManager().hidden_games() == {A: "Sample VN 0"}
    show_library(app, dict(games))
    assert drawn(app) == [B, C]


def test_a_game_stays_hidden_until_closing_when_that_cannot_be_saved(app, games, monkeypatch):
    show_library(app, games)
    monkeypatch.setattr(app.config_manager, "save_config", lambda **_: False)
    hide(app, A)
    assert drawn(app) == [B, C]
    assert footer(app).endswith("That could not be saved and counts until Furokuya closes.")


def test_a_patch_for_a_hidden_game_asks_nothing_in_the_library(app, games, monkeypatch):
    asked = []
    monkeypatch.setattr("furokuya.gui.patch_question.scan_note", lambda _repo, listed: asked.append(set(listed)) or "")
    show_library(app, games)
    hide(app, A)
    assert asked[-1] == {B, C}


def test_adding_a_game_again_shows_it(temp_config_dir):
    config = ConfigManager()
    config.note_added_shortcut(7, "Sample VN")
    config.note_hidden_game("7", "Sample VN")
    config.note_added_shortcut(7, "Sample VN")
    assert ConfigManager().hidden_games() == {} and ConfigManager().added_shortcuts() == {"7": "Sample VN"}


def test_a_broken_record_hides_nothing(temp_config_dir):
    config = ConfigManager()
    config.update_and_save({"hidden_games": ["900001"]})
    assert config.hidden_games() == {}
    assert config.note_hidden_game(A, "Sample VN")
    saved = json.loads(temp_config_dir[1].read_text())
    assert saved["hidden_games"] == {A: "Sample VN"}


def test_up_from_the_first_button_leads_to_hiding(app, games):
    show_library(app, games)
    press(app, ACTION_SELECT)
    page = app._game_page
    assert page._action_buttons[page._focused_btn_idx].cget("text") == "Apply patch"
    press(app, ACTION_UP)
    button = page._action_buttons[page._focused_btn_idx]
    assert button.cget("text") == HIDE
    pump(app, lambda: button.cget("state") == "normal")
    press(app, ACTION_SELECT)
    assert app._game_page is None and drawn(app) == [B, C]


def test_the_page_waits_until_every_button_that_acts_at_once_is_ready(app, games):
    show_library(app, games)
    app.press_card(A, games[A])
    page = app._game_page
    waiting = [button for button in page._action_buttons if button.cget("state") == "disabled"]
    assert {HIDE, "Apply patch", "Play"} <= {button.cget("text") for button in waiting}
    ready = []
    real = app.after
    app.after = lambda ms, call=None, *args: ready.append(call) if ms == 600 else real(ms, call, *args)
    page._apply_waits = 0
    for name in (HIDE, "Play"):
        page._let_apply_wait(button_on(page, name))
    del app.after
    ready[0]()
    assert page._apply_waits
    ready[1]()
    assert not page._apply_waits
