"""Dialogs, the Add window and the artwork browser fit the smallest windows VNPM allows."""

import customtkinter as ctk
import pytest

from tests._window import APP_ID, body, open_window, pump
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
from vnpatchmanager.gui.modals.artwork_browser import show_artwork_browser_modal
from vnpatchmanager.gui.modals.non_steam_modal import show_add_non_steam_modal
from vnpatchmanager.gui.scroll_focus import FittedScrollFrame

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
    "folder": lambda app: dialogs.pick_path(app, lambda _p: None, title="Choose the patch folder"),
    "folder or file": lambda app: dialogs.pick_path(
        app, lambda _p: None, title="Choose the game folder or its executable", mode=dialogs.PICK_FOLDER_OR_FILE,
        initial="/",
    ),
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
@pytest.mark.parametrize("count", [2, 7, 12])
def test_the_focused_button_of_a_list_is_in_sight(app, size, count):
    resize(app, size)
    options = [(f"Sample VN {number}", number) for number in range(count)]
    dialog = dialogs.choose(app, "Which game?", "Sample patch\n\nVNPM remembers it.", options, lambda _c: None, stacked=True)
    draw(app)
    for index in range(count):
        assert dialog.focus_index == index
        assert outside(app, [dialog.buttons[index]]) == []
        assert not cut_off(dialog.buttons[index], dialog.button_list._parent_canvas)
        app._handle_controller_action(ACTION_DOWN)
        draw(app)
    assert not cut_off(dialog.text, dialog.card)


@pytest.mark.parametrize("stacked", [False, True])
def test_a_dialog_has_no_empty_space(app, stacked):
    dialog = dialogs.choose(app, "Remove", "One line.", [("One", 1), ("Two", 2)], lambda _c: None, stacked=stacked)
    draw(app)
    gap = dialog.buttons[0].winfo_rooty() - (dialog.text.winfo_rooty() + dialog.text.winfo_height())
    assert 0 <= gap < 40
    end = dialog.card.winfo_rooty() + dialog.card.winfo_height()
    assert end - (dialog.buttons[-1].winfo_rooty() + dialog.buttons[-1].winfo_height()) < 40


def test_what_is_added_to_a_dialog_later_takes_its_space_from_the_text(app):
    resize(app, SMALL)
    dialog = OPENERS["long"](app)
    draw(app)
    ctk.CTkLabel(dialog.content, text="\n".join("Measured" for _ in range(8))).pack()
    draw(app)
    assert outside(app, dialog.buttons) == []


# ------------------------------------------------------------ the Add window


def add_window(app):
    modal = show_add_non_steam_modal(app)
    draw(app)
    return modal, next(widget for widget in tree(modal) if isinstance(widget, FittedScrollFrame))._parent_canvas


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("while_open", [False, True])
def test_the_add_window_fits(app, size, while_open):
    if not while_open:
        resize(app, size)
    modal, _view = add_window(app)
    resize(app, size)
    assert outside(app, [modal._btn_create, modal._btn_cancel, modal._btn_browse]) == []


def test_the_add_window_keeps_its_size_in_a_large_window(app):
    modal, _view = add_window(app)
    card = modal._btn_create.master.master
    assert (card.winfo_width(), card.winfo_height()) == (640, 600)
    resize(app, SMALL)
    resize(app, "1280x800")
    assert (card.winfo_width(), card.winfo_height()) == (640, 600)


def test_the_add_window_scrolls_to_the_focus_and_to_its_message(app):
    app.minsize(300, 300)
    resize(app, "760x380")
    modal, view = add_window(app)
    assert view.yview()[1] < 1
    app._handle_controller_action(ACTION_DOWN)  # the title
    draw(app)
    assert not cut_off(modal._entry_title, view)
    app._handle_controller_action(ACTION_UP)
    app._handle_controller_action(ACTION_UP)
    draw(app)
    assert not cut_off(modal._entry_path, view)
    app._handle_controller_action(ACTION_SCROLL_DOWN)
    assert view.yview()[0] > 0
    view.yview_moveto(0)
    modal._btn_create.invoke()  # a tap: the pad focus is still on the path
    draw(app)
    assert "provide both" in modal._lbl_matched_meta.cget("text") and not cut_off(modal._lbl_matched_meta, view)


# ------------------------------------------------------------ the artwork browser


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("while_open", [False, True])
def test_the_controls_of_the_artwork_browser_fit(app, size, while_open):
    if not while_open:
        resize(app, size)
    browser = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN: A Title That Is Much Too Long For One Line " * 3})
    resize(app, size)
    controls = [widget for widget in tree(browser) if isinstance(widget, (ctk.CTkButton, ctk.CTkSwitch)) and widget.cget("text")]
    assert {"Close", "📁 Local File...", "🔞 18+ Art", "✨ Animated", "Icon"} <= {widget.cget("text") for widget in controls}
    assert outside(app, controls) == []


def test_the_controls_of_the_artwork_browser_go_back_to_one_line(app):
    resize(app, SMALL)
    browser = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})
    draw(app)
    switches = [widget for widget in tree(browser) if isinstance(widget, ctk.CTkSwitch)]
    assert browser._btn_local_file.winfo_rooty() > switches[0].winfo_rooty() + 20
    resize(app, "1280x800")
    assert abs(browser._btn_local_file.winfo_rooty() - switches[0].winfo_rooty()) < 20
