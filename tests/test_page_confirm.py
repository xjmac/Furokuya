"""The question on the game page owns the window until it is answered, and acts on what is there then."""

from unittest.mock import MagicMock

import pytest

from tests._window import APP_ID, body, footer, make_game, only_dialog, open_window, pump, show_library
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_RIGHT, ACTION_SELECT
from furokuya.gui import dialogs


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        window.run_patch = MagicMock()
        window.run_rollback = MagicMock()
        yield window


def open_page(app, tmp_path, word="Patched", **status):
    game = make_game(tmp_path, word=word, **status)
    show_library(app, {APP_ID: game})
    page = app.open_game_detail(APP_ID, game)
    app.update()
    return page


def widget_at(app, widget):
    """What a mouse press in the middle of ``widget`` would hit in this window."""
    hit = None

    def _found():
        nonlocal hit
        app.lift()  # None means that a window of another program is in the way
        x, y = widget.winfo_rootx() + widget.winfo_width() // 2, widget.winfo_rooty() + widget.winfo_height() // 2
        hit = app.winfo_containing(x, y)
        return hit is not None

    pump(app, _found)
    return str(hit)


def test_nothing_behind_the_question_can_be_clicked(app, tmp_path):
    page = open_page(app, tmp_path)
    behind = [page._back, page._action_buttons[0], page._action_buttons[-1]]
    assert all(widget_at(app, widget).startswith(str(widget)) for widget in behind)
    page._reapply()
    app.update()
    scrim = str(only_dialog(app).scrim)
    assert all(widget_at(app, widget).startswith(scrim) for widget in behind)


def test_a_second_question_takes_the_place_of_the_first(app, tmp_path):
    page = open_page(app, tmp_path, has_clean_backup=True)
    page._reapply()
    page._ask_restore()
    assert only_dialog(app).title == "Restore backup"
    page._accept_confirm()
    app.run_rollback.assert_called_once()
    app.run_patch.assert_not_called()
    assert dialogs.open_dialogs(app) == [] and not page.confirming


def test_with_settings_open_the_question_is_the_one_you_see(app, tmp_path):
    page = open_page(app, tmp_path)
    page._reapply()
    app._open_settings()
    app.update()
    # It used to take the presses while Settings covered it.
    assert widget_at(app, app._settings_page.strip.buttons[0]).startswith(str(only_dialog(app).scrim))
    app._handle_controller_action(ACTION_BACK)
    assert not page.confirming
    app._handle_controller_action(ACTION_RIGHT)
    app._handle_controller_action(ACTION_SELECT)
    app.run_patch.assert_not_called()


def test_leaving_the_page_takes_the_question_away(app, tmp_path):
    page = open_page(app, tmp_path)
    page._reapply()
    app._close_game_page()
    assert dialogs.open_dialogs(app) == [] and app._modal_controller_stack == []
    assert app._focused_zone == "LIBRARY"
    app.run_patch.assert_not_called()


# ------------------------------------------------------------ news while the question is open


def _rescan(app, game):
    app._populate_game_list({APP_ID: game})
    app.update()


def test_a_resize_keeps_the_question_and_rebuilds_the_page_after_it(app, tmp_path):
    page = open_page(app, tmp_path)
    page._reapply()
    app._remount_game_page()  # what a resize or a LunaTranslator change does
    assert app._game_page is page and only_dialog(app).title == "Re-apply patch"
    app._handle_controller_action(ACTION_BACK)
    assert app._game_page is not page
    assert app._focused_zone == "DETAIL"


def test_a_refresh_that_had_to_wait_is_shown_after_the_answer(app, tmp_path):
    page = open_page(app, tmp_path, word="Ready")
    page.confirm_primary()
    _rescan(app, make_game(tmp_path, word="Patched"))
    assert app._game_page is page
    app._handle_controller_action(ACTION_BACK)
    assert app._game_page._action_buttons[2].cget("text") == "Re-apply"


def test_the_confirmed_action_uses_the_data_of_now(app, tmp_path):
    page = open_page(app, tmp_path)
    page._reapply()
    moved = {**make_game(tmp_path), "path": str(tmp_path / "elsewhere")}
    _rescan(app, moved)
    app._handle_controller_action(ACTION_RIGHT)
    app._handle_controller_action(ACTION_SELECT)
    assert app.run_patch.call_args.args[0] is moved


def test_without_news_the_page_stays_as_it_is(app, tmp_path):
    page = open_page(app, tmp_path)
    page._reapply()
    app._handle_controller_action(ACTION_BACK)
    assert app._game_page is page


# ------------------------------------------------------------ focus on the rebuilt page


def _focused(app):
    page = app._game_page
    return page._action_buttons[page._focused_btn_idx]._action_name


def _focus(app, name):
    page = app._game_page
    page._focused_btn_idx = page.focus_place()[0].index(name)


def test_focus_stays_on_the_same_action(app, tmp_path):
    open_page(app, tmp_path, word="Patched", has_clean_backup=True)
    _focus(app, "Artwork")
    _rescan(app, make_game(tmp_path, word="Ready"))  # one button less above it
    assert _focused(app) == "Artwork"
    app._remount_game_page()
    assert _focused(app) == "Artwork"


@pytest.mark.parametrize("was_on", ["Re-apply", "Restore backup"])
def test_focus_never_lands_on_apply_by_itself(app, tmp_path, was_on):
    open_page(app, tmp_path, word="Patched", has_clean_backup=True)
    _focus(app, was_on)
    _rescan(app, make_game(tmp_path, word="Ready"))
    assert app._game_page.focus_place()[0][1] == "Apply patch"
    assert _focused(app) != "Apply patch"
    app._handle_controller_action(ACTION_SELECT)
    app.run_patch.assert_not_called()


def test_focus_skips_apply_when_it_is_the_nearest_action_left(app, tmp_path):
    page = open_page(app, tmp_path, word="Ready")
    names = page.focus_place()[0]
    assert names[:3] == ["Hide from library", "Apply patch", "Play"] and len(names) > 3  # all three act at once
    page.restore_focus((["Apply patch", "An action that is gone"], 1))
    assert _focused(app) == names[3]
    app._handle_controller_action(ACTION_SELECT)
    app.run_patch.assert_not_called()


def test_nothing_has_the_focus_when_only_apply_is_left(app, tmp_path):
    page = open_page(app, tmp_path, word="Ready")
    page._action_buttons = [page._strip.buttons[0]]
    page.restore_focus((["An action that is gone"], 0))
    app._handle_controller_action(ACTION_SELECT)
    app.run_patch.assert_not_called()
    page.restore_focus(page.focus_place())  # the page is rebuilt once more
    app._handle_controller_action(ACTION_SELECT)
    app.run_patch.assert_not_called()
    app._handle_controller_action(ACTION_DOWN)  # the user goes there
    app._handle_controller_action(ACTION_SELECT)
    app.run_patch.assert_called_once()


def test_focus_that_was_on_apply_stays_there(app, tmp_path):
    open_page(app, tmp_path, word="Ready")
    app._remount_game_page()
    assert _focused(app) == "Apply patch"


# ------------------------------------------------------------ the game is gone


OTHER = "900002"


def _rescan_without_it(app, tmp_path):
    app._show_scan_result({OTHER: make_game(tmp_path, OTHER, "Other VN")})
    app.update()


def test_the_page_of_a_game_that_is_gone_closes(app, tmp_path):
    open_page(app, tmp_path)
    _rescan_without_it(app, tmp_path)
    assert app._game_page is None and app._focused_zone == "LIBRARY"
    assert footer(app) == "Sample VN is no longer in the library."


def test_a_confirmed_action_does_not_run_on_a_game_that_is_gone(app, tmp_path):
    page = open_page(app, tmp_path)
    page._reapply()
    _rescan_without_it(app, tmp_path)
    assert app._game_page is page
    only_dialog(app).press("Re-apply")
    app.run_patch.assert_not_called()
    assert app._game_page is None
    assert "no longer in the library" in body(only_dialog(app))


def test_settings_stay_in_front_when_the_page_behind_them_closes(app, tmp_path):
    open_page(app, tmp_path)
    app._open_settings()
    _rescan_without_it(app, tmp_path)
    assert app._game_page is None
    assert app._settings_page is not None and app._focused_zone == "SETTINGS"


def test_the_page_stays_when_the_game_is_only_not_shown(app, tmp_path):
    page = open_page(app, tmp_path)
    app._select_filter("missing")  # a filter
    app._rescan_finished(refreshed=False)  # a scan that failed
    app._all_supported_games = {}
    app._show_saved_library({OTHER: make_game(tmp_path, OTHER)})  # the saved view, before the scan is over
    assert app._game_page is page
    app.repo.smb_offline = True
    _rescan_without_it(app, tmp_path)
    assert app._game_page is page
