"""The names of the buttons on the bar at the bottom and in dialogs: each does what it says, and follows what the user holds."""

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QKeyEvent, QKeySequence

from furokuya import controller_manager as cm
from furokuya.qt import dialogs
from furokuya.qt.button_names import KEYS, button_name
from furokuya.qt.input import _KEY_ACTIONS
from tests.qt.helpers import click, find, keep_pad, wait_until
from tests.qt.test_library_use import filled, focused, games, hints, press

MEANT = {"A": cm.ACTION_SELECT, "B": cm.ACTION_BACK, "X": cm.ACTION_QUICK_ACTION, "Y": cm.ACTION_SEARCH, "Menu": cm.ACTION_SCAN}


def action_of(name: str) -> str:
    key = QKeySequence.fromString({"Enter": "Return", "PgDn": "PgDown"}.get(name, name))[0].key()
    return _KEY_ACTIONS[int(key)]


def test_every_key_in_the_hints_does_what_it_says():
    assert {button: action_of(button_name(button, KEYS)) for button in MEANT} == MEANT
    assert [action_of(name) for name in button_name("L1 R1", KEYS).split()] == [cm.ACTION_PREV_TAB, cm.ACTION_NEXT_TAB]
    for button in ("L2 R2", "R-stick"):
        assert [action_of(name) for name in button_name(button, KEYS).split()] == [cm.ACTION_SCROLL_UP, cm.ACTION_SCROLL_DOWN]


def test_a_dialog_uses_the_same_names(empty):
    keep_pad(empty)
    dialogs.notify(empty.host, "Title", "Text")
    dialog = empty.host.dialogs.top()
    assert dialog._hint_values()[0]["button"] == "Enter"
    empty.host._handle_pad_action("SCROLL_UP")
    assert dialog._hint_values()[0]["button"] == "A"


def test_a_click_brings_the_keys_back(empty, monkeypatch):
    monkeypatch.setattr("furokuya.qt.input.PAD_ECHO_S", 0)
    keep_pad(empty)
    empty.host._handle_pad_action(cm.ACTION_DOWN)
    assert empty.host.held() != KEYS
    click(find(empty, "statusText"))
    wait_until(lambda: empty.host.held() == KEYS)


def test_what_is_held_down_repeats_only_for_moves(empty, monkeypatch, tmp_path):
    """Holding Enter on a cover does not press the first button of the page that opens."""
    window = filled(empty, monkeypatch, tmp_path, games(tmp_path))
    scans = []
    monkeypatch.setattr(window.host, "manual_scan", lambda: scans.append(1))
    for repeated in (False, True, True):
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F5, Qt.KeyboardModifier.NoModifier, "", repeated)
        QCoreApplication.sendEvent(window.window, event)
    assert scans == [1]


def test_the_first_page_names_what_its_buttons_do(empty):
    keep_pad(empty)
    host = empty.host
    host.refresh_data()  # no folder is set
    wait_until(lambda: host.firstRun.shown)
    said, reached = {}, []
    press(empty, cm.ACTION_DOWN, cm.ACTION_UP)
    for action in (cm.ACTION_RIGHT, cm.ACTION_RIGHT, cm.ACTION_DOWN, cm.ACTION_DOWN, cm.ACTION_LEFT, cm.ACTION_UP, cm.ACTION_UP):
        reached.append(focused(empty))
        said[focused(empty)] = hints(empty)["A"]
        press(empty, action)
    assert {"choose folder", "settings"} <= set(said)
    assert said["choose folder"] == "Choose folder" and said["settings"] == "Settings"
    assert all(name != "search" and not name.startswith("filter") for name in reached)  # the bar is not shown


@pytest.mark.parametrize("zone, named", [
    ("LIBRARY", {"A": "Open", "Y": "Search", "L1 R1": "Filter", "Menu": "Scan"}),
    ("HEADER", {"A": "Select", "B": "Back", "Y": "Search", "L1 R1": "Filter"}),
])
def test_the_hints_name_what_the_buttons_do(empty, monkeypatch, tmp_path, zone, named):
    window = filled(empty, monkeypatch, tmp_path, games(tmp_path))
    if zone == "HEADER":
        press(window, cm.ACTION_DOWN, cm.ACTION_UP)
    window.host.shell.set_zone(zone)
    assert {button: hints(window)[button] for button in named} == named


def test_an_empty_library_names_its_button(empty, monkeypatch, tmp_path):
    window = filled(empty, monkeypatch, tmp_path, games(tmp_path))
    window.host.shell.setSearchText("nothing has this name")
    wait_until(lambda: window.host.emptyPage.shown)
    window.host.shell.submitSearch()
    press(window, cm.ACTION_DOWN, cm.ACTION_DOWN)
    assert window.host.input.zone == "LIBRARY" and hints(window)["A"] == focused(window)
