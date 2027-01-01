"""Clicks and keys stay on the dialog or page that is in front."""

from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest

from furokuya.qt import dialogs
from furokuya.qt.theme import COLOR_ELEVATION_1

from tests.qt.helpers import click, color_of, find, press_key, seek, wait_until


def test_a_click_does_not_reach_a_button_under_a_dialog(empty):
    dialogs.notify(empty.host, "Saved", "Sample VN is ready.")
    wait_until(lambda: seek(empty, "dialog") is not None)
    click(find(empty, "btnScan"))
    assert empty.host.notice == ""


def test_a_click_on_a_dialog_button_answers_it(empty):
    answers = []
    dialogs.confirm(empty.host, "Remove Sample VN?", "This cannot be undone.", answers.append)
    wait_until(lambda: seek(empty, "dialogButton0") is not None)
    click(find(empty, "dialogButton0"))
    wait_until(lambda: answers == [False])
    assert empty.host.dialogs.top() is None


def test_the_dialog_band_is_the_raised_card(empty):
    dialogs.notify(empty.host, "Saved", "Sample VN is ready.")
    wait_until(lambda: seek(empty, "dialogCard") is not None)
    assert color_of(find(empty, "dialogCard")) == COLOR_ELEVATION_1.lower()


def test_tab_stays_on_the_dialog(empty):
    dialogs.notify(empty.host, "Saved", "Sample VN is ready.")
    wait_until(lambda: empty.window.activeFocusItem() is seek(empty, "dialog"))
    empty.window.requestActivate()
    QTest.keyClick(empty.window, Qt.Key.Key_Tab)
    assert empty.window.activeFocusItem() is seek(empty, "dialog")
    QTest.keyClick(empty.window, Qt.Key.Key_Backtab)
    assert empty.window.activeFocusItem() is seek(empty, "dialog")


def test_escape_reaches_the_dialog_that_was_underneath(empty):
    first = []
    dialogs.notify(empty.host, "First", "The one underneath.", on_close=lambda: first.append(1), level="error")
    dialogs.confirm(empty.host, "Second", "The one on top.", lambda _value: None)
    wait_until(lambda: empty.host.dialogs.top() is not None and empty.host.dialogs.top().title == "Second")
    empty.host.handleAction("SELECT")
    wait_until(lambda: empty.host.dialogs.top() is not None and empty.host.dialogs.top().title == "First")
    wait_until(lambda: empty.window.activeFocusItem() is seek(empty, "dialog"))
    press_key(empty, Qt.Key.Key_Escape)
    wait_until(lambda: first == [1])
    wait_until(lambda: empty.window.activeFocusItem() is find(empty, "libraryFocus"))


def test_a_pad_press_reaches_a_dialog_that_opened_over_the_sort_list(empty):
    empty.host.shell.toggleSort()
    assert empty.host.shell.sortOpen is True
    dialogs.notify(empty.host, "Saved", "Sample VN is ready.")
    wait_until(lambda: empty.host.shell.sortOpen is False)
    wait_until(lambda: empty.host.dialogs.top() is not None)
    empty.host.handleAction("SELECT")
    wait_until(lambda: empty.host.dialogs.top() is None)


def test_scan_and_the_filter_do_not_run_while_a_dialog_is_open(empty):
    dialogs.notify(empty.host, "Saved", "Sample VN is ready.")
    wait_until(lambda: empty.host.dialogs.top() is not None)
    empty.host.handleAction("SCAN")
    empty.host.handleAction("NEXT_TAB")
    assert empty.host.notice == ""
    assert empty.host.shell.filter == "all"
    assert empty.host.dialogs.top() is not None


def test_down_at_the_end_of_a_long_text_moves_between_the_buttons(empty):
    body = "\n".join(f"Line {number} of the notes for Sample VN." for number in range(80))
    answers = []
    dialogs.confirm(empty.host, "Please note", body, answers.append, yes_text="Keep", no_text="Cancel")
    dialog = empty.host.dialogs.top()
    text = find(empty, "dialogBody")
    wait_until(lambda: dialog.scrolls_now and text.implicitHeight() > 1)
    wait_until(lambda: abs(dialog.content_height - text.implicitHeight()) < 1)
    most = dialog.content_height - dialog.view_height
    dialog.scroll_y = most
    empty.host.handleAction("DOWN")
    assert dialog.focus_index == 1
    assert dialog.alive()


def test_settings_keeps_a_click_meant_for_the_game_under_it(empty):
    empty.host.pages.openGame("900001", "Sample VN")
    empty.host.openSettings()
    wait_until(lambda: find(empty, "settingsPage").isVisible() and find(empty, "gameBack").isVisible())
    click(find(empty, "gameBack"))
    assert empty.host.pages.gameOpen is True
    assert empty.host.pages.settingsOpen is True


def test_escape_closes_the_page_that_is_open(empty):
    empty.host.steamgriddb_client.get_fallback_assets = lambda **_: []
    empty.host.run_custom_artwork("900001", {"name": "Sample VN"})
    wait_until(lambda: seek(empty, "pageOverlay") is not None)
    press_key(empty, Qt.Key.Key_Escape)
    wait_until(lambda: not empty.host._open_overlays)


def test_closing_stops_the_controller_and_the_cover_fetch(empty):
    stopped = []

    class Pad:
        def stop(self):
            stopped.append("stop")

    empty.host.controller_manager.stop()  # else its thread lives on and opens the pads of later tests
    empty.host.controller_manager = Pad()
    import threading
    cancel = threading.Event()
    empty.host._cover_cancel = cancel
    empty.host.destroy()
    assert stopped == ["stop"]
    assert cancel.is_set()
    empty.host.destroy()
    assert stopped == ["stop"]


def test_the_keyboard_is_asked_for_once_and_not_when_the_window_returns(empty, monkeypatch):
    shown = []
    monkeypatch.setattr("furokuya.qt.shell.SteamOSHelper.show_onscreen_keyboard", lambda: shown.append("show"))
    empty.host.shell.focusSearch()
    wait_until(lambda: empty.host.shell.searchShown)
    assert shown == ["show"]
    empty.host.shell.setSearchFocused(True)
    assert shown == ["show"]

    monkeypatch.setattr(empty.host, "window_active", lambda: False)
    empty.host.shell.setSearchFocused(False)
    assert empty.host.shell._window_left_in_search is True
    assert empty.host.shell.searchShown is True
    monkeypatch.setattr(empty.host, "window_active", lambda: True)
    empty.host.shell.setSearchFocused(True)
    assert shown == ["show"]

    empty.host.shell.endSearch()
    empty.host.shell.focusSearch()
    assert shown == ["show", "show"]


def test_a_second_tap_in_search_asks_for_the_keyboard_again(empty, monkeypatch):
    shown = []
    monkeypatch.setattr("furokuya.qt.shell.SteamOSHelper.show_onscreen_keyboard", lambda: shown.append("show"))
    click(find(empty, "btnSearch"))
    field = find(empty, "searchField")
    # The row moves down under the header on the next layout. A click before that lands on the header.
    wait_until(lambda: empty.host.shell.searchShown and field.hasActiveFocus() and field.mapToScene(QPointF(0, 0)).y() > 40)
    assert shown == ["show"]
    assert empty.host.input.focusName == "search"
    empty.host.shell._search_osk_at = None
    click(field)
    assert shown == ["show", "show"]
    assert empty.host.input.focusName == "search"
    assert find(empty, "searchField").hasActiveFocus()


def test_the_empty_search_closes_when_its_button_is_pressed(empty, monkeypatch):
    hidden = []
    monkeypatch.setattr("furokuya.qt.shell.SteamOSHelper.hide_onscreen_keyboard", lambda: hidden.append("hide"))
    click(find(empty, "btnSearch"))
    button = find(empty, "btnCloseSearch")
    wait_until(lambda: empty.host.shell.searchShown and button.mapToScene(QPointF(1, 1)).y() > 40)
    wait_until(lambda: find(empty, "searchField").hasActiveFocus())
    click(button)
    wait_until(lambda: empty.host.shell.searchShown is False)
    assert hidden == ["hide"]
