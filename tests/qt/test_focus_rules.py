"""Movement and scrolling, without a window."""

import pytest

from furokuya.controller_manager import ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT, ACTION_UP
from furokuya.qt.focus import Control, Section, ends_row, in_rows, step
from furokuya.qt.navigation import Screen
from furokuya.qt.scroll_focus import scroll_into_view, scroll_units

UNEVEN = [["a", "b", "c"], ["d"], ["e", "f"]]


def moved(rows, start, action):
    names = [name for row in rows for name in row]
    target = step(rows, names.index(start), action)
    return None if target is None else names[target]


@pytest.mark.parametrize(
    "start, action, end",
    [
        ("a", ACTION_RIGHT, "b"),
        ("c", ACTION_RIGHT, "d"),
        ("d", ACTION_LEFT, "c"),
        ("a", ACTION_LEFT, None),
        ("f", ACTION_RIGHT, None),
        ("a", ACTION_DOWN, "d"),
        ("c", ACTION_DOWN, "d"),
        ("d", ACTION_DOWN, "e"),
        ("f", ACTION_UP, "d"),
        ("d", ACTION_UP, "a"),
        ("b", ACTION_UP, None),
        ("e", ACTION_DOWN, None),
    ],
)
def test_a_press_leads_to_the_neighbour(start, action, end):
    assert moved(UNEVEN, start, action) == end


def test_up_and_down_keep_the_column_in_a_grid():
    rows = in_rows("abcdefgh", 3)
    assert [moved(rows, start, ACTION_DOWN) for start in "abcdef"] == ["d", "e", "f", "g", "h", "h"]
    assert [moved(rows, start, ACTION_UP) for start in "defgh"] == ["a", "b", "c", "d", "e"]


@pytest.mark.parametrize("action", [ACTION_UP, ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT])
def test_without_a_focus_the_first_control_gets_it(action):
    assert step(UNEVEN, -1, action) == 0
    assert step([], 0, action) is None and step([[]], 0, action) is None


def test_the_end_of_a_row():
    assert [ends_row(UNEVEN, index) for index in range(6)] == [False, False, True, True, False, True]
    assert ends_row([], 0) and ends_row([[]], 0)


def _control(name):
    return Control(name, name, lambda: None)


def test_a_screen_lands_on_the_first_control_and_then_the_section_below():
    header = Section("HEADER", [[_control("all"), _control("search")]], remembers="header")
    notice = Section(
        "NOTICE",
        [[_control("problem")], [_control("file")]],
        remembers="notice",
        lands_on={ACTION_DOWN: 0},
    )
    screen = Screen()
    screen.sections = [header, notice]
    screen.zone = "LIBRARY"
    assert screen.move(ACTION_DOWN) == "moved"
    assert screen.focused().name == "all"
    screen.memory["notice"] = 1
    assert screen.move(ACTION_DOWN) == "moved"
    assert screen.zone == "NOTICE"
    assert screen.focused().name == "problem"


def test_right_at_the_end_of_a_row_can_enter_the_section_beside_it():
    entered = []
    header = Section(
        "HEADER",
        [[_control("settings")]],
        remembers="header",
        beside=lambda: entered.append("notice") or True,
    )
    screen = Screen()
    screen.sections = [header]
    screen.zone = "HEADER"
    screen.memory["header"] = 0
    assert screen.move(ACTION_RIGHT) == "beside"
    assert entered == ["notice"]
    assert screen.memory["header"] == 0


def test_down_past_the_last_section_stays_on_its_last_control():
    tools = Section("TOOLS", [[_control("alpha"), _control("beta")], [_control("delta")]], remembers="tools")
    screen = Screen()
    screen.sections = [tools]
    screen.zone = "TOOLS"
    screen.memory["tools"] = 2
    assert screen.move(ACTION_DOWN) == "stay"
    assert screen.focused().name == "delta"


def test_an_item_already_in_sight_is_left_alone():
    assert scroll_into_view(0, 30, 40, 200, 800) is None
    assert scroll_into_view(0, 0, 40, 200, 180) is None
    assert scroll_units(200, 3) == 60


def test_the_view_moves_only_far_enough_to_show_the_item():
    assert scroll_into_view(80, 0, 40, 100, 500) == 0
    assert scroll_into_view(0, 400, 20, 100, 500) == 340
