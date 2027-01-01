"""Dialogs fit the smallest windows Furokuya allows, and the pad reads a long text to its end."""

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QGuiApplication

from furokuya.controller_manager import ACTION_DOWN, ACTION_RIGHT, ACTION_SCROLL_DOWN, ACTION_SCROLL_UP, ACTION_SELECT, ACTION_UP
from furokuya.qt import constants, dialogs, links
from furokuya.steamos_helper import SteamOSHelper
from tests.qt.helpers import find, resize, seek, wait_until

SMALL = (constants.MIN_WIDTH_COMPACT, constants.MIN_HEIGHT_COMPACT)
SIZES = [(constants.MIN_WIDTH_DEFAULT, constants.MIN_HEIGHT_DEFAULT), SMALL, (1280, 800)]
LONG = "\n".join(f"{number}. A line about one file that was kept aside for you." for number in range(60))
THREE = [("Keep settings", 1), ("Delete settings", 2), ("Cancel", None)]

OPENERS = {
    "short": lambda host: dialogs.notify(host, "Patch failed", "One line."),
    "long": lambda host: dialogs.confirm(host, "Files kept", LONG, lambda _yes: None),
    "three": lambda host: dialogs.choose(host, "Delete the settings?", LONG, THREE, lambda _choice: None),
    "link": lambda host: links.open_link(host, "https://vndb.org/v900001"),
}


@pytest.fixture(autouse=True)
def game_mode(monkeypatch):
    """There a link is shown with its code."""
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", lambda *_args: True)
    monkeypatch.setattr(SteamOSHelper, "open_url_in_steam", lambda *_args: True)


def still(window) -> None:
    """The card has its last size."""
    seen = []

    def same():
        item = seek(window, "dialogCard")
        seen.append(item and (item.y(), item.height(), item.width()))
        return len(seen) > 4 and seen[-1] and len(set(seen[-4:])) == 1

    wait_until(same)


def box(item):
    start = item.mapToScene(QPointF(0, 0))
    return start.x(), start.y(), start.x() + item.width(), start.y() + item.height()


def buttons(window) -> list:
    return [find(window, f"dialogButton{index}") for index in range(len(window.host.dialogs.top().button_texts()))]


def all_inside(window) -> bool:
    width, height = window.window.width(), window.window.height()
    shown = [box(item) for item in (find(window, "dialogCard"), *buttons(window))]
    return all(left >= 0 and top >= 0 and right <= width and bottom <= height for left, top, right, bottom in shown)


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("kind", list(OPENERS))
def test_the_buttons_of_a_dialog_are_inside_the_window(empty, size, kind):
    resize(empty, *size)
    OPENERS[kind](empty.host)
    still(empty)
    assert all_inside(empty)
    if kind == "link":
        code, card = box(find(empty, "qrCode")), box(find(empty, "dialogCard"))
        assert code[2] - code[0] == code[3] - code[1] > 100
        assert card[0] <= code[0] and card[1] <= code[1] and code[2] <= card[2] and code[3] <= card[3]


@pytest.mark.parametrize("kind", list(OPENERS))
def test_a_dialog_follows_the_window(empty, kind):
    resize(empty, 1280, 800)
    OPENERS[kind](empty.host)
    still(empty)
    before = find(empty, "dialogCard").height()
    resize(empty, *SMALL)
    still(empty)
    assert all_inside(empty)
    resize(empty, 1280, 800)
    still(empty)
    assert find(empty, "dialogCard").height() == before


@pytest.mark.parametrize("press", [ACTION_DOWN, ACTION_SCROLL_DOWN])
def test_the_pad_reads_a_long_text_to_its_end(empty, press):
    resize(empty, *SMALL)
    answers, host = [], empty.host
    dialog = dialogs.confirm(host, "Files kept", LONG, answers.append)
    still(empty)
    wait_until(lambda: dialog.scrolls_now)
    for _ in range(200):
        if dialog.scroll_y >= dialog.content_height - dialog.view_height - 1:
            break
        host.handleAction(press)
    else:
        raise AssertionError("the end was not reached")
    assert dialog.focus_index == 0
    host.handleAction(ACTION_DOWN)  # nothing more to read: on to the next button
    assert dialog.focus_index == 1
    place = dialog.scroll_y
    host.handleAction(ACTION_SCROLL_UP)
    host.handleAction(ACTION_UP)
    assert dialog.scroll_y < place and dialog.focus_index == 1
    host.handleAction(ACTION_SELECT)
    assert answers == [True]


def test_left_and_right_move_between_the_buttons_of_a_long_dialog(empty):
    resize(empty, *SMALL)
    dialog = OPENERS["long"](empty.host) or empty.host.dialogs.top()
    still(empty)
    empty.host.handleAction(ACTION_RIGHT)
    assert dialog.focus_index == 1 and dialog.scroll_y == 0


@pytest.mark.parametrize("size", SIZES)
def test_three_buttons_leave_room_for_the_text(empty, size):
    resize(empty, *size)
    dialogs.choose(empty.host, "Delete the settings?", "A sentence of the usual length. " * 4, THREE, lambda _choice: None)
    still(empty)
    assert all_inside(empty) and not empty.host.dialogs.top().scrolls_now
    text, first = box(find(empty, "dialogBody")), box(buttons(empty)[0])
    assert (first[0] > text[2]) is (size[0] == 1280) or first[1] >= text[3]


@pytest.mark.parametrize("count", [1, 2, 4])
def test_a_dialog_has_no_empty_space(empty, count):
    options = [(f"Button {number}", number) for number in range(count)]
    dialogs.choose(empty.host, "Remove", "One line.", options, lambda _choice: None)
    still(empty)
    card = box(find(empty, "dialogCard"))
    assert card[3] - max(box(item)[3] for item in buttons(empty)) < 60
    assert min(box(item)[1] for item in buttons(empty)) - box(find(empty, "dialogTitle"))[3] < 60


def test_what_is_added_to_a_dialog_later_takes_its_space_from_the_text(empty):
    resize(empty, *SMALL)
    dialog = OPENERS["long"](empty.host) or empty.host.dialogs.top()
    still(empty)
    dialog.set_extra("\n".join("Measured" for _ in range(4)))
    QGuiApplication.processEvents()
    still(empty)
    assert all_inside(empty) and find(empty, "dialogExtra").isVisible()
