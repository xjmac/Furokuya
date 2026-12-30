"""A press of the pad moves through the rows a screen lists, whatever their arrangement."""

import pytest

from tests._window import make_game, open_window, show_library
from furokuya.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_NEXT_TAB,
    ACTION_RIGHT,
    ACTION_SELECT,
    ACTION_UP,
)
from furokuya.gui.focus import Control, Section, ends_row, in_rows, step

UNEVEN = [["a", "b", "c"], ["d"], ["e", "f"]]


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        yield window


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
def test_without_a_focus_the_first_control_gets_it_and_without_controls_none(action):
    assert step(UNEVEN, -1, action) == 0
    assert step([], 0, action) is None and step([[]], 0, action) is None


def test_the_end_of_a_row():
    assert [ends_row(UNEVEN, index) for index in range(6)] == [False, False, True, True, False, True]
    assert ends_row([], 0) and ends_row([[]], 0)


def rings(app):
    return [
        control.name
        for section in app._library_sections(games=False)
        for control in section.controls
        if control.widget.cget("border_width") == control.ring[0]
    ]


def test_every_control_of_the_bar_can_be_reached_and_pressed(app, tmp_path, monkeypatch):
    show_library(app, {"900001": make_game(tmp_path), "900002": make_game(tmp_path, "900002")})
    pressed = []
    today = app._library_sections

    def noting(games=True):
        """The bar as it is, but a press is only written down."""
        header, *others = today(games)
        controls = [
            Control(control.name, control.widget, lambda name=control.name: pressed.append(name), control.ring)
            for control in header.controls
        ]
        return [Section("HEADER", [controls], remembers="_focused_header_idx", beside=header.beside), *others]

    monkeypatch.setattr(app, "_library_sections", noting)
    app._apply_focus_visuals()
    app._handle_controller_action(ACTION_UP)
    seen = []
    for _ in range(12):
        (name,) = rings(app)
        assert app._focused_name() == name
        app._handle_controller_action(ACTION_SELECT)
        seen.append(name)
        app._handle_controller_action(ACTION_RIGHT)
    filters = ["filter all", "filter ready", "filter patched", "filter missing", "filter backup"]
    assert seen == [*filters, "search", "sort", "view", "scan", "add", "settings", "settings"]
    assert pressed == seen
    assert app.lbl_prompt_hints.cget("text") == "Enter  Settings     Esc  Back     F4  Search     F1 F2  Filter"

    app._handle_controller_action(ACTION_NEXT_TAB)
    assert rings(app) == ["filter ready"]
    app._handle_controller_action(ACTION_DOWN)
    assert app._focused_zone == "LIBRARY" and rings(app) == []


def test_the_rows_of_the_game_page(app, tmp_path):
    game = make_game(tmp_path, vn_info={"description": "A long story. " * 200})
    show_library(app, {"900001": game})
    page = app.open_game_detail("900001", game)
    rows = [[button._action_name for button in row] for row in page._focus_rows()]
    assert rows == [
        ["Hide from library"], ["Apply patch", "Play"], ["synopsis"], ["Launch with LunaTranslator", "luna option"],
        ["Restore via Steam", "Doesn't run right?"], ["Artwork", "Details"],
    ]

    def after(action):
        app._handle_controller_action(action)
        (focused,) = [
            button for button in page._action_buttons if getattr(button, "_focus_ring", button).cget("border_width") > 0
        ]
        return focused._action_name

    way = [ACTION_RIGHT, ACTION_LEFT, ACTION_DOWN, ACTION_DOWN, ACTION_RIGHT, ACTION_DOWN, ACTION_DOWN, ACTION_LEFT, *[ACTION_UP] * 5]
    assert [after(action) for action in way] == [
        "Play", "Apply patch", "synopsis", "Launch with LunaTranslator", "luna option", "Doesn't run right?", "Details", "Artwork",
        "Restore via Steam", "Launch with LunaTranslator", "synopsis", "Apply patch",
        "Hide from library",
    ]


def test_a_filter_without_games_leaves_one_control_marked(app, tmp_path):
    show_library(app, {"900001": make_game(tmp_path)})
    app._focus_on("scan")
    app._apply_focus_visuals()
    assert rings(app) == ["scan"]
    for name in ("filter ready", "filter patched", "filter missing"):
        app._handle_controller_action(ACTION_NEXT_TAB)
        assert rings(app) == [name]


def test_back_from_settings_shows_the_open_game_page_again(app, tmp_path):
    game = make_game(tmp_path)
    show_library(app, {"900001": game})
    app.open_game_detail("900001", game)
    app._open_settings()
    app.update()
    assert app.settings_host.winfo_ismapped()
    app._handle_controller_action(ACTION_BACK)
    app.update()
    assert not app.settings_host.winfo_ismapped() and app.detail_host.winfo_ismapped()
    assert app._focused_zone == "DETAIL"
