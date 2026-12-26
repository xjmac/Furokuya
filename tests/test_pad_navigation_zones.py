"""Pad navigation zones on a Deck-sized window: Y focuses the search box and
typed letters are never shortcuts; the game page and Settings keep the focused
item on screen and the scroll actions move what is visible; filter and search
presses never strand focus in a hidden zone; card focus follows the game across
rebuilds; queued repeat moves collapse instead of overshooting."""

import gc
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_NEXT_TAB,
    ACTION_PREV_TAB,
    ACTION_QUICK_ACTION,
    ACTION_RIGHT,
    ACTION_SCAN,
    ACTION_SCROLL_DOWN,
    ACTION_SEARCH,
    ACTION_SELECT,
    ACTION_UP,
)
from vnpatchmanager.gui.scroll_focus import _offset_in
from vnpatchmanager.steamos_helper import SteamOSHelper

LONG_SYNOPSIS = " ".join(["A long synopsis line about the sample story."] * 120)


@pytest.fixture
def osk():
    with patch.object(SteamOSHelper, "show_onscreen_keyboard") as show, \
         patch.object(SteamOSHelper, "hide_onscreen_keyboard") as hide:
        yield show, hide


@pytest.fixture
def app(temp_config_dir, osk):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.geometry("1280x800")
    instance.update()
    yield instance
    try:
        instance.destroy()
    except Exception:
        pass
    # Finalise this window's leftover Tk fonts and images here, on the main
    # thread; collected later inside a worker thread of another test, their
    # __del__ would block on Tk.
    gc.collect()


@pytest.fixture
def game_mode():
    with patch.object(SteamOSHelper, "is_game_mode", return_value=True):
        yield


def _game(tmp_path, app_id, name, word="Ready", synopsis=""):
    game_dir = tmp_path / f"game_{app_id}"
    game_dir.mkdir(exist_ok=True)
    status = {
        "status_word": word,
        "is_installed": True,
        "has_local_patch": word in ("Ready", "Patched"),
        "is_patched": word == "Patched",
        "has_clean_backup": True,
        "vn_info": {"description": synopsis} if synopsis else {},
    }
    return {
        "name": name,
        "path": str(game_dir),
        "is_installed": True,
        "steam_app_id": app_id,
        "status_info": status,
    }


def _settle(app, rounds=6):
    for _ in range(rounds):
        app.update()


def _show_library(app, games):
    app.repo.available_patches = {
        app_id: {"steam_app_id": app_id, "actions": []} for app_id in games
    }
    app.view_var.set("List")
    app._populate_game_list(games)
    _settle(app)
    app._focused_zone = "LIBRARY"
    app._focused_card_idx = 0
    app._apply_focus_visuals()


def _is_visible(frame, widget):
    """True when widget lies fully inside the visible part of the scrollable frame."""
    canvas = frame._parent_canvas
    canvas.update_idletasks()
    y = _offset_in(frame, widget)
    assert y is not None, "widget is not inside the scrollable frame"
    top = canvas.canvasy(0)
    bottom = top + canvas.winfo_height()
    return y >= top and y + widget.winfo_height() <= bottom


def _focused_card_app_id(app):
    return str(app._card_entries[app._focused_card_idx]["app_id"])


# Y and typed letters ----------------------------------------------------------


def test_y_puts_keyboard_focus_in_the_search_box(app, osk):
    show, _hide = osk
    app._handle_controller_action(ACTION_SEARCH)
    _settle(app)

    focus = str(app.tk.call("focus", "-lastfor", str(app)))
    assert focus == str(app.entry_search._entry)
    assert app._focused_name() == "search"
    # The FocusIn that follows Y must not open the keyboard a second time.
    assert show.call_count == 1


@pytest.mark.parametrize(
    "sequence",
    ["<w>", "<W>", "<a>", "<A>", "<s>", "<S>", "<d>", "<D>", "<x>", "<X>", "<y>", "<Y>", "<space>", "<BackSpace>"],
)
def test_keys_an_on_screen_keyboard_types_are_not_shortcuts(app, sequence):
    assert app.bind_all(sequence) == ""


@pytest.mark.parametrize("sequence", ["<F3>", "<F4>", "<Control-f>", "<Return>", "<Escape>", "<Up>"])
def test_keyboard_keeps_non_typing_shortcuts(app, sequence):
    assert app.bind_all(sequence) != ""


def test_typed_letters_on_the_library_never_open_or_apply(app, tmp_path):
    _show_library(app, {"900001": _game(tmp_path, "900001", "Sample VN")})
    app.focus_force()
    _settle(app)
    with patch.object(app, "run_patch") as run_patch, \
         patch.object(app, "_run_card_primary") as primary:
        for keysym in ("s", "i", "s", "t", "e", "r", "s", "space", "x", "y", "BackSpace"):
            app.event_generate("<KeyPress>", keysym=keysym, when="now")
        _settle(app)
        run_patch.assert_not_called()
        primary.assert_not_called()
    assert app._game_page is None
    assert app._focused_zone == "LIBRARY" and app._focused_card_idx == 0


# Zones while a page or Settings is shown --------------------------------------


def test_y_and_bumpers_do_nothing_on_a_full_window_game_page(app, tmp_path, game_mode):
    game = _game(tmp_path, "900001", "Sample VN")
    _show_library(app, {"900001": game})
    app.open_game_detail("900001", game)
    _settle(app)
    before_filter = app.filter_var.get()

    for action in (ACTION_SEARCH, ACTION_PREV_TAB, ACTION_NEXT_TAB):
        app._handle_controller_action(action)
        assert app._focused_zone == "DETAIL", action
    assert app.filter_var.get() == before_filter

    # B still closes the page (it used to land in the hidden header instead).
    app._handle_controller_action(ACTION_BACK)
    assert app._game_page is None
    assert app._focused_zone == "LIBRARY"


def test_zone_stranded_behind_a_full_window_page_returns_to_the_page(app, tmp_path, game_mode):
    game = _game(tmp_path, "900001", "Sample VN")
    _show_library(app, {"900001": game})
    app.open_game_detail("900001", game)
    _settle(app)
    app._focused_zone = "LIBRARY"  # e.g. a touch on a hidden widget left it there

    with patch.object(app, "_run_card_primary") as primary:
        app._handle_controller_action(ACTION_QUICK_ACTION)
        primary.assert_not_called()
    assert app._focused_zone == "DETAIL"
    app._handle_controller_action(ACTION_BACK)
    assert app._game_page is None


def test_settings_keeps_the_pad_in_settings(app):
    app._open_settings()
    _settle(app)
    before_filter = app.filter_var.get()

    for action in (ACTION_SEARCH, ACTION_PREV_TAB, ACTION_NEXT_TAB):
        app._handle_controller_action(action)
        assert app._focused_zone == "SETTINGS", action
    assert app.filter_var.get() == before_filter

    app._focused_zone = "HEADER"  # stranded: the focus ring would vanish
    app._handle_controller_action(ACTION_DOWN)
    assert app._focused_zone == "SETTINGS"
    assert app._settings_index == 1
    app._handle_controller_action(ACTION_BACK)
    assert app._settings_open is False


def test_y_and_bumpers_still_work_on_the_library(app, tmp_path):
    _show_library(app, {"900001": _game(tmp_path, "900001", "Sample VN")})
    app._handle_controller_action(ACTION_NEXT_TAB)
    assert app._focused_name() == "filter ready"
    app._handle_controller_action(ACTION_SEARCH)
    assert app._focused_name() == "search"


# Scrolling the visible area ---------------------------------------------------


def test_scroll_actions_move_the_game_page_not_the_hidden_library(app, tmp_path, game_mode):
    games = {str(900001 + i): _game(tmp_path, str(900001 + i), f"Sample VN {i}") for i in range(30)}
    games["900001"]["status_info"]["vn_info"] = {"description": LONG_SYNOPSIS}
    _show_library(app, games)
    library = app.scrollable_games._parent_canvas
    library.yview_moveto(0.0)
    app.open_game_detail("900001", games["900001"])
    _settle(app)
    app._game_page._toggle_synopsis()
    _settle(app)
    page_canvas = app._game_page._scroll._parent_canvas
    page_canvas.yview_moveto(0.0)
    _settle(app)

    app._handle_controller_action(ACTION_SCROLL_DOWN)
    _settle(app)
    assert page_canvas.yview()[0] > 0.0
    assert library.yview()[0] == 0.0


def test_scroll_actions_move_settings_while_it_is_open(app):
    app.var_mode.set("smb")
    app._toggle_settings_fields("smb")
    app._open_settings()
    _settle(app)
    body = app._settings_body._parent_canvas
    body.yview_moveto(0.0)
    library = app.scrollable_games._parent_canvas
    library_before = library.yview()

    app._handle_controller_action(ACTION_SCROLL_DOWN)
    _settle(app)
    assert body.yview()[0] > 0.0
    assert library.yview() == library_before


def test_every_game_page_button_is_on_screen_when_focused(app, tmp_path, game_mode):
    app.geometry("800x520")
    app.update()
    game = _game(tmp_path, "900001", "Sample VN", synopsis=LONG_SYNOPSIS)
    _show_library(app, {"900001": game})
    page = app.open_game_detail("900001", game)
    _settle(app)
    scroll = page._scroll
    in_scroll = [b for b in page._action_buttons if _offset_in(scroll, b) is not None]
    assert len(in_scroll) >= 6
    assert not _is_visible(scroll, in_scroll[-1]), "the test needs a button that is out of sight"

    seen = []
    for _ in range(len(page._action_buttons)):
        app._handle_controller_action(ACTION_DOWN)
        _settle(app, 2)
        button = page._action_buttons[page._focused_btn_idx]
        if button in in_scroll:
            assert _is_visible(scroll, button), button.cget("text")
            seen.append(button)
    assert in_scroll[-1] in seen

    for _ in range(len(page._action_buttons)):
        app._handle_controller_action(ACTION_UP)
        _settle(app, 2)
        button = page._action_buttons[page._focused_btn_idx]
        if button in in_scroll:
            assert _is_visible(scroll, button), button.cget("text")


@pytest.mark.parametrize("full_window", [False, True], ids=["side-panel", "game-mode"])
def test_every_settings_item_is_on_screen_when_focused(app, full_window):
    app.var_mode.set("smb")
    app._toggle_settings_fields("smb")
    with patch.object(SteamOSHelper, "is_game_mode", return_value=full_window):
        app._open_settings()
        _settle(app)
        _walk_settings(app)


def _walk_settings(app):
    body = app._settings_body
    targets = app._settings_targets()
    in_body = [w for w in targets if _offset_in(body, w) is not None]
    assert not _is_visible(body, in_body[-1]), "the SMB list should be taller than the window"

    for _ in range(len(targets)):
        app._handle_controller_action(ACTION_DOWN)
        _settle(app, 2)
        widget = targets[app._settings_index]
        if widget in in_body:
            assert _is_visible(body, widget), app._settings_index
    for _ in range(len(targets)):
        app._handle_controller_action(ACTION_UP)
        _settle(app, 2)
        widget = targets[app._settings_index]
        if widget in in_body:
            assert _is_visible(body, widget), app._settings_index


# Card focus by app id ---------------------------------------------------------


def _three_games(tmp_path):
    return {
        "900001": _game(tmp_path, "900001", "Sample VN A"),
        "900002": _game(tmp_path, "900002", "Sample VN B"),
        "900003": _game(tmp_path, "900003", "Sample VN C"),
    }


def test_card_focus_follows_the_game_across_a_sort_change(app, tmp_path):
    _show_library(app, _three_games(tmp_path))
    app._handle_controller_action(ACTION_DOWN)
    assert _focused_card_app_id(app) == "900002"
    app._handle_controller_action(ACTION_DOWN)
    assert _focused_card_app_id(app) == "900003"

    app.sort_var.set("Z-A")
    app._apply_filters_and_render()
    _settle(app)
    assert _focused_card_app_id(app) == "900003"
    assert app._focused_card_idx == 0


def test_card_focus_moves_to_the_next_game_when_the_focused_one_leaves(app, tmp_path):
    games = _three_games(tmp_path)
    _show_library(app, games)
    app._handle_controller_action(ACTION_DOWN)
    assert _focused_card_app_id(app) == "900002"

    # The focused game is patched and drops out of the Ready filter on the rescan.
    app.filter_var.set("ready")
    games["900002"]["status_info"].update(status_word="Patched", is_patched=True)
    app._populate_game_list(games)
    _settle(app)

    assert _focused_card_app_id(app) == "900003"
    assert "Sample VN B is no longer in this view" in app.lbl_status.cget("text")
    with patch.object(app, "_run_card_primary") as primary:
        app._handle_controller_action(ACTION_QUICK_ACTION)
    assert primary.call_args.args[0] == "900003"


def test_card_focus_survives_a_rescan_that_adds_games_before_it(app, tmp_path):
    games = {
        "900002": _game(tmp_path, "900002", "Sample VN B"),
        "900003": _game(tmp_path, "900003", "Sample VN C"),
    }
    _show_library(app, games)
    app._handle_controller_action(ACTION_DOWN)
    assert _focused_card_app_id(app) == "900003"

    games["900001"] = _game(tmp_path, "900001", "Sample VN A")
    app._populate_game_list(games)
    _settle(app)
    assert _focused_card_app_id(app) == "900003"
    assert app._focused_card_idx == 2


def test_press_is_ignored_while_the_focused_card_is_not_drawn_yet(app, tmp_path):
    _show_library(app, _three_games(tmp_path))
    app._focused_card_idx = 2
    app._card_entries[:] = app._card_entries[:1]  # rebuild still drawing batches
    app._active_render_job = "after#pending"
    try:
        with patch.object(app, "_run_card_primary") as primary, \
             patch.object(app, "_open_game_page") as opener:
            app._handle_controller_action(ACTION_QUICK_ACTION)
            app._handle_controller_action(ACTION_SELECT)
            primary.assert_not_called()
            opener.assert_not_called()
        assert app._focused_card_idx == 2
    finally:
        app._active_render_job = None


# Queued repeat moves ----------------------------------------------------------


def test_queued_repeat_moves_collapse(app):
    handled = []
    app._app_focused = True
    with patch.object(app, "_handle_controller_action", side_effect=handled.append):
        for action in (ACTION_DOWN, ACTION_DOWN, ACTION_DOWN, ACTION_RIGHT, ACTION_DOWN, ACTION_SCAN, ACTION_SCAN):
            app._gui_queue.put((app._handle_pad_action, (action,), {}))
        app._process_gui_queue()
    # Moves collapse; presses such as Start are never merged.
    assert handled == [ACTION_DOWN, ACTION_RIGHT, ACTION_DOWN, ACTION_SCAN, ACTION_SCAN]


def test_other_queued_work_is_kept_between_moves(app):
    handled = []
    other = MagicMock()
    app._app_focused = True
    with patch.object(app, "_handle_controller_action", side_effect=handled.append):
        app._gui_queue.put((app._handle_pad_action, (ACTION_DOWN,), {}))
        app._gui_queue.put((other, (), {}))
        app._gui_queue.put((app._handle_pad_action, (ACTION_DOWN,), {}))
        app._process_gui_queue()
    assert handled == [ACTION_DOWN, ACTION_DOWN]
    other.assert_called_once()
