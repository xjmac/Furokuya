"""A press of the pad moves through the rows a screen lists, whatever their arrangement."""

import pytest

from tests._window import make_game, open_window, show_library
from vnpatchmanager.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_NEXT_TAB,
    ACTION_RIGHT,
    ACTION_SELECT,
    ACTION_UP,
)
from vnpatchmanager.gui.focus import Control, Section, ends_row, in_rows, step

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


def test_one_bar_with_every_control_works_like_two(app, tmp_path, monkeypatch):
    """The layout of the redesign: the filters and the buttons of the header in one row."""
    show_library(app, {"900001": make_game(tmp_path), "900002": make_game(tmp_path, "900002")})
    pressed = []
    today = app._library_sections

    def one_bar(games=True):
        header, chips, *others = today(games)
        controls = [
            Control(control.name, control.widget, lambda name=control.name: pressed.append(name), control.ring)
            for control in chips.controls + header.controls
        ]
        return [Section("HEADER", [controls], remembers="_focused_header_idx", beside=header.beside), *others]

    monkeypatch.setattr(app, "_library_sections", one_bar)
    app._focused_header_idx = 0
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
    assert seen == [*filters, "sort", "view", "search", "scan", "add", "settings", "settings"]
    assert pressed == seen
    assert app.lbl_prompt_hints.cget("text") == "A  Settings     B  Back"

    app._handle_controller_action(ACTION_NEXT_TAB)
    assert rings(app) == ["filter ready"]
    app._handle_controller_action(ACTION_DOWN)
    assert app._focused_zone == "LIBRARY" and rings(app) == []


def test_two_columns_of_actions_on_the_game_page(app, tmp_path, monkeypatch):
    game = make_game(tmp_path)
    show_library(app, {"900001": game})
    page = app.open_game_detail("900001", game)
    names = [button._action_name for button in page._action_buttons]
    assert len(names) >= 5
    monkeypatch.setattr(
        page, "_focus_rows", lambda: [page._action_buttons[:1], *in_rows(page._action_buttons[1:], 2)]
    )

    def after(action):
        app._handle_controller_action(action)
        (focused,) = [
            button for button in page._action_buttons if getattr(button, "_focus_ring", button).cget("border_width") == 3
        ]
        return names.index(focused._action_name)

    page._focused_btn_idx = 0
    assert [after(action) for action in (ACTION_DOWN, ACTION_DOWN, ACTION_RIGHT, ACTION_UP, ACTION_UP)] == [1, 3, 4, 2, 0]


def test_a_filter_without_games_leaves_one_control_marked(app, tmp_path):
    show_library(app, {"900001": make_game(tmp_path)})
    app._handle_controller_action(ACTION_UP)
    app._handle_controller_action(ACTION_UP)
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
