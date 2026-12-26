"""Dialogs, the page that adds a game and the artwork browser fit the smallest windows VNPM allows."""

import customtkinter as ctk
import pytest

from tests._window import add_page, artwork_page, body, open_window, pump
from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager.controller_manager import (
    ACTION_DOWN,
    ACTION_RIGHT,
    ACTION_SCROLL_DOWN,
    ACTION_SCROLL_UP,
    ACTION_SELECT,
    ACTION_UP,
)
from vnpatchmanager.gui import constants, dialogs, links
from vnpatchmanager.gui.column_page import COLUMN, ITEMS

SMALL = f"{constants.MIN_WIDTH_COMPACT}x{constants.MIN_HEIGHT_COMPACT}"
SIZES = [f"{constants.MIN_WIDTH_DEFAULT}x{constants.MIN_HEIGHT_DEFAULT}", SMALL, "1280x800"]
LONG = "\n".join(f"{number}. A line about one file that was kept aside for you." for number in range(60))


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    # Only a screen as small as the Deck's lets the window get this small. The tests may run on a larger one.
    monkeypatch.setattr(VNPatchManagerApp, "winfo_screenwidth", lambda _self: 1280)
    monkeypatch.setattr(VNPatchManagerApp, "winfo_screenheight", lambda _self: 800)
    with open_window() as window:
        yield window


def resize(app, size):
    width, height = map(int, size.split("x"))
    app.geometry(size)
    pump(app, lambda: (app.winfo_width(), app.winfo_height()) == (width, height))
    draw(app)


def draw(app):
    for _ in range(5):
        app.update()


def tree(widget):
    yield widget
    for child in widget.winfo_children():
        yield from tree(child)


def outside(app, widgets):
    """Those of ``widgets`` that are not wholly inside the window."""
    left, top = app.winfo_rootx(), app.winfo_rooty()
    right, bottom = left + app.winfo_width(), top + app.winfo_height()
    return [
        widget.cget("text")
        for widget in widgets
        if not (
            widget.winfo_ismapped()
            and left <= widget.winfo_rootx()
            and top <= widget.winfo_rooty()
            and widget.winfo_rootx() + widget.winfo_width() <= right
            and widget.winfo_rooty() + widget.winfo_height() <= bottom
        )
    ]


def cut_off(widget, frame):
    """True when a part of ``widget`` is outside ``frame``, which holds it."""
    top, bottom = frame.winfo_rooty(), frame.winfo_rooty() + frame.winfo_height()
    return widget.winfo_rooty() < top or widget.winfo_rooty() + widget.winfo_height() > bottom


def link(app):
    return links.show_link_dialog(app, "https://www.steamgriddb.com/profile/preferences/api")


OPENERS = {
    "short": lambda app: dialogs.confirm(app, "Remove", "One line.", lambda _a: None),
    "long": lambda app: dialogs.confirm(app, "Files kept", LONG, lambda _a: None),
    "link": link,
}


# ------------------------------------------------------------ dialogs


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("kind", OPENERS)
def test_the_buttons_of_a_dialog_are_inside_the_window(app, size, kind):
    resize(app, size)
    dialog = OPENERS[kind](app)
    draw(app)
    assert outside(app, dialog.buttons) == [] and dialog.card.winfo_height() <= app.winfo_height()
    if kind == "link":
        assert dialog.qr_label.winfo_ismapped() and not cut_off(dialog.qr_label, dialog.card)


@pytest.mark.parametrize("kind", OPENERS)
def test_a_dialog_follows_the_window(app, kind):
    dialog = OPENERS[kind](app)
    draw(app)
    before = dialog.card.winfo_height()
    resize(app, SMALL)
    assert outside(app, dialog.buttons) == [] and dialog.card.winfo_height() <= app.winfo_height()
    resize(app, "1280x800")
    assert dialog.card.winfo_height() == before


@pytest.mark.parametrize("press", [ACTION_DOWN, ACTION_SCROLL_DOWN])
def test_the_pad_reads_a_long_text_to_its_end(app, press):
    resize(app, SMALL)
    answers = []
    dialog = dialogs.confirm(app, "Files kept", LONG, answers.append)
    draw(app)
    canvas = dialog.text._view._parent_canvas
    assert body(dialog).endswith(LONG) and canvas.yview()[1] < 1
    for _ in range(200):
        if canvas.yview()[1] >= 1:
            break
        app._handle_controller_action(press)
    assert canvas.yview()[1] == 1 and dialog.focus_index == 0

    app._handle_controller_action(ACTION_DOWN)  # nothing more to read: on to the next button
    assert dialog.focus_index == 1
    app._handle_controller_action(ACTION_SCROLL_UP)
    app._handle_controller_action(ACTION_UP)
    assert canvas.yview()[1] < 1 and dialog.focus_index == 1
    app._handle_controller_action(ACTION_SELECT)
    assert answers == [True]


def test_left_and_right_move_between_the_buttons_of_a_long_dialog(app):
    resize(app, SMALL)
    dialog = OPENERS["long"](app)
    draw(app)
    app._handle_controller_action(ACTION_RIGHT)
    assert dialog.focus_index == 1 and dialog.text._view._parent_canvas.yview()[0] == 0


def test_a_text_that_fits_has_no_scroll_bar(app):
    short, long = OPENERS["short"](app), OPENERS["long"](app)
    pump(app, long.text._view._scrollbar.winfo_ismapped)
    draw(app)
    assert not short.text._view._scrollbar.winfo_ismapped()


@pytest.mark.parametrize("size", SIZES)
def test_three_buttons_leave_room_for_the_text(app, size):
    resize(app, size)
    options = [("Keep settings", 1), ("Delete settings", 2), ("Cancel", None)]
    dialog = dialogs.choose(app, "Delete the settings?", "A sentence of the usual length. " * 4, options, lambda _c: None)
    draw(app)
    assert outside(app, dialog.buttons) == [] and not dialog.text.scrolls()
    beside = dialog.buttons[0].winfo_rootx() > dialog.text.winfo_rootx() + dialog.text.winfo_width()
    assert beside is (size == "1280x800")  # else they stand below it


@pytest.mark.parametrize("buttons", [1, 3])
def test_a_dialog_has_no_empty_space(app, buttons):
    options = [(f"Button {number}", number) for number in range(buttons)]
    dialog = dialogs.choose(app, "Remove", "One line.", options, lambda _c: None)
    draw(app)
    end = dialog.card.winfo_rooty() + dialog.card.winfo_height()
    assert end - (dialog.buttons[-1].winfo_rooty() + dialog.buttons[-1].winfo_height()) < 40
    assert dialog.buttons[0].winfo_rooty() - (dialog.strip.winfo_rooty() + dialog.strip.winfo_height()) < 40


def test_what_is_added_to_a_dialog_later_takes_its_space_from_the_text(app):
    resize(app, SMALL)
    dialog = OPENERS["long"](app)
    draw(app)
    ctk.CTkLabel(dialog.content, text="\n".join("Measured" for _ in range(8))).pack()
    draw(app)
    assert outside(app, dialog.buttons) == []


# ------------------------------------------------------------ the pages


def shown(item, frame):
    return not cut_off(item.widget, frame._parent_canvas)


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("while_open", [False, True])
def test_the_add_page_fits(app, tmp_path, size, while_open):
    if not while_open:
        resize(app, size)
    page = add_page(app, tmp_path / "A folder with a name that is much too long for one line of the page" / "Sample VN")
    resize(app, size)
    pump(app, lambda: page._built == page._size())
    draw(app)
    assert page.problem and outside(app, page.strip.buttons) == []
    for item in page.items:  # each comes into sight with the focus
        page._focus(ITEMS, page.items.index(item))
        draw(app)
        assert shown(item, page.list), item.name
        right = item.widget.winfo_rootx() + item.widget.winfo_width()
        assert right <= app.winfo_rootx() + app.winfo_width()


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("while_open", [False, True])
def test_the_artwork_browser_fits(app, size, while_open):
    if not while_open:
        resize(app, size)
    page = artwork_page(app, game={"name": "Sample VN: A Title That Is Much Too Long For One Line " * 3})
    resize(app, size)
    pump(app, lambda: page._built == page._size() and page.found.whole)
    draw(app)
    assert outside(app, page.strip.buttons) == []
    assert [item.name for item in page.column] == [
        "Cover", "Wide cover", "Banner", "Logo", "Icon", "From a file", "Adult", "Animated"
    ]
    for index, item in enumerate(page.column):
        page._focus(COLUMN, index)
        draw(app)
        assert shown(item, page._left), item.name
