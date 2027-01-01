"""Confirm, a message and several buttons, with the pad, including a long text."""

from PySide6.QtCore import Qt

from furokuya.controller_manager import ACTION_NEXT_TAB, ACTION_SCAN, ACTION_SELECT
from furokuya.qt import dialogs
from furokuya.qt.add_page import AddPage
from furokuya.qt.file_picker import PathPicker
from furokuya.qt.theme import STRIP_NOTICE, STRIP_PATCHED, STRIP_PROBLEM

from tests.qt.helpers import find, press_key, seek, wait_until


def _top(window):
    wait_until(lambda: window.host.dialogs.top() is not None)
    return window.host.dialogs.top()


def test_confirm_starts_on_cancel_and_a_dangerous_yes_stays_there(empty):
    answers = []
    dialogs.confirm(
        empty.host, "Remove Sample VN?", "This cannot be undone.", answers.append, danger=True, yes_text="Remove",
    )
    dialog = _top(empty)
    assert dialog.focus_index == 0
    assert dialog.options[1][2] == "danger"
    assert dialog.strip_color == STRIP_NOTICE[0]
    wait_until(lambda: seek(empty, "dialog") is not None and empty.window.activeFocusItem() is seek(empty, "dialog"))
    empty.host.handleAction("SELECT")
    assert answers == [False]
    assert empty.host.dialogs.top() is None

    dialogs.confirm(empty.host, "Remove Sample VN?", "Again.", answers.append, danger=True, default_yes=True)
    dialog = _top(empty)
    assert dialog.focus_index == 1
    empty.host.handleAction("LEFT")
    assert dialog.focus_index == 0
    empty.host.handleAction("BACK")
    assert answers == [False, False]


def test_b_and_escape_answer_no_when_the_danger_button_is_focused(empty):
    """B and Esc answer the cancel button, even when the red one has the focus."""
    answers = []
    dialogs.confirm(
        empty.host, "Remove Sample VN?", "This cannot be undone.", answers.append, danger=True, yes_text="Remove",
    )
    dialog = _top(empty)
    empty.host.handleAction("RIGHT")
    assert dialog.focus_index == 1
    assert dialog.options[1][2] == "danger"
    empty.host.handleAction("BACK")
    assert answers == [False]

    dialogs.confirm(
        empty.host, "Remove Sample VN?", "This cannot be undone.", answers.append, danger=True, yes_text="Remove",
    )
    dialog = _top(empty)
    empty.host.handleAction("RIGHT")
    assert dialog.focus_index == 1
    wait_until(lambda: empty.window.activeFocusItem() is seek(empty, "dialog"))
    press_key(empty, Qt.Key.Key_Escape)
    wait_until(lambda: answers == [False, False])
    assert empty.host.dialogs.top() is None


def test_space_does_not_choose_the_danger_button(empty):
    answers = []
    dialogs.confirm(
        empty.host, "Remove Sample VN?", "This cannot be undone.", answers.append, danger=True, yes_text="Remove",
    )
    dialog = _top(empty)
    empty.host.handleAction("RIGHT")
    assert dialog.focus_index == 1
    wait_until(lambda: empty.window.activeFocusItem() is seek(empty, "dialog"))
    press_key(empty, Qt.Key.Key_Space)
    assert answers == []
    assert empty.host.dialogs.top() is dialog
    empty.host.handleAction("BACK")
    assert answers == [False]


def test_escape_and_the_keyboard_answer_the_dialog(empty):
    answers = []
    dialogs.notify(empty.host, "Saved", "Sample VN is ready.", level="info")
    dialog = _top(empty)
    assert dialog.strip_color == STRIP_PATCHED[0]
    wait_until(lambda: empty.window.activeFocusItem() is seek(empty, "dialog"))
    press_key(empty, Qt.Key.Key_Escape)
    wait_until(lambda: empty.host.dialogs.top() is None)
    assert answers == []

    closed = []
    dialogs.notify(empty.host, "Saved", "Sample VN is ready.", on_close=lambda: closed.append(1))
    _top(empty)
    press_key(empty, Qt.Key.Key_Return)
    wait_until(lambda: closed == [1])


def test_choose_keeps_a_danger_that_the_caller_focused(empty):
    chosen = []
    dialogs.choose(
        empty.host,
        "What should happen to Sample VN?",
        "Pick one.",
        [("Keep it", "keep"), ("Delete it", "delete"), ("Cancel", None)],
        chosen.append,
        cancel_value=None,
        focus_index=1,
        danger_values=("delete",),
        level="warning",
    )
    dialog = _top(empty)
    assert dialog.focus_index == 1
    assert dialog.options[1][2] == "danger"
    assert dialog.strip_color == STRIP_NOTICE[0]
    empty.host.handleAction("RIGHT")
    assert dialog.focus_index == 2
    empty.host.handleAction("SELECT")
    assert chosen == [None]


def test_only_the_top_dialog_hears_the_pad(empty):
    first = []
    second = []
    dialogs.notify(empty.host, "First", "The one underneath.", on_close=lambda: first.append(1), level="error")
    dialogs.confirm(empty.host, "Second", "The one on top.", second.append)
    assert _top(empty).title == "Second"
    assert empty.host.dialogs.top().strip_color == STRIP_NOTICE[0]
    empty.host.handleAction("SELECT")
    assert second == [False]
    assert first == []
    assert empty.host.dialogs.top().title == "First"
    assert empty.host.dialogs.top().strip_color == STRIP_PROBLEM[0]
    empty.host.handleAction("SELECT")
    assert first == [1]
    assert empty.host.dialogs.top() is None


def test_up_and_down_read_a_long_text_before_they_move(empty):
    body = "\n".join(f"Line {number} of the notes for Sample VN." for number in range(80))
    dialogs.notify(empty.host, "Please note", body)
    dialog = _top(empty)
    text = find(empty, "dialogBody")
    wait_until(lambda: dialog.scrolls_now and text.implicitHeight() > 1)
    wait_until(lambda: abs(dialog.content_height - text.implicitHeight()) < 1)
    assert dialog.scroll_y == 0
    empty.host.handleAction("DOWN")
    assert dialog.scroll_y == dialog.view_height / 5
    empty.host.handleAction("SCROLL_DOWN")
    assert dialog.scroll_y > dialog.view_height / 5
    before = dialog.focus_index
    place = dialog.scroll_y
    empty.host.handleAction("UP")
    assert dialog.focus_index == before
    assert dialog.scroll_y < place
    most = dialog.content_height - dialog.view_height
    dialog.scroll_y = most
    empty.host.handleAction("DOWN")
    assert dialog.focus_index == before
    # At the end a Down is for the buttons. This message has one, so it stays there.
    assert dialog.alive()
    find(empty, "dialogButton0")
    assert find(empty, "dialogScroll").height() >= 80


def test_a_press_that_fails_in_a_dialog_goes_no_further(empty, monkeypatch, qt_faults):
    """The presses that work everywhere belong to the dialog too."""
    received, passed = [], []

    def broken(action):
        received.append(action)
        raise RuntimeError("boom")

    monkeypatch.setattr(empty.host._input, "dispatch", passed.append)
    empty.host._modal_controller_stack.append(broken)
    for action in (ACTION_SELECT, ACTION_SCAN, ACTION_NEXT_TAB):
        empty.host.handleAction(action)
    assert received == [ACTION_SELECT, ACTION_SCAN, ACTION_NEXT_TAB] and passed == []
    assert [str(fault) for fault in qt_faults] == ["boom"] * 3
    qt_faults.clear()


def test_the_picker_opens_once_and_the_keys_are_for_it(empty, tmp_path):
    host = empty.host
    page = AddPage(host, tmp_path)
    page.choose_game()
    page.choose_game()
    picker = host._open_overlays[-1]
    assert [isinstance(one, PathPicker) for one in host._open_overlays] == [False, True]
    press_key(empty, Qt.Key.Key_Escape)
    wait_until(lambda: not picker.alive())
    assert page.alive() and host._open_overlays == [page]
