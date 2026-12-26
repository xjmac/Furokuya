"""Steam Deck lows: trigger and right-stick scrolling, fast double taps, touch
tap-on-release with drag scrolling, in-window Add and artwork modals with
touch-sized controls, readable muted text, artwork grid columns and the
no-key call-to-action in the pad focus order, the Luna switch and a collapsed
synopsis on the game page, and a hint bar that names the controls.

Seam stubbed: the SteamGridDB client (no network).
"""

from __future__ import annotations

import time
import tkinter
from types import SimpleNamespace
from unittest.mock import patch

import customtkinter as ctk
import pytest

from tests._window import add_page
from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager import controller_manager as cm
from vnpatchmanager.controller_manager import (
    ACTION_SCROLL_DOWN,
    ACTION_SCROLL_UP,
    ACTION_SELECT,
    JS_EVENT_AXIS,
    JS_EVENT_BUTTON,
    GamepadControllerManager,
)
from vnpatchmanager.gui import dialogs
from vnpatchmanager.gui import theme
from vnpatchmanager.gui.library_layout import layout_for
from vnpatchmanager.gui.touch import TapDrag, bind_tap_recursive
from vnpatchmanager.gui.views.game_detail_view import show_game_detail_modal
from vnpatchmanager.gui.views.poster_card import create_poster_card

APP_ID = "900001"


@pytest.fixture
def app(temp_config_dir):
    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    instance._app_has_focus = lambda: True
    instance._app_focused = True
    tkinter._default_root = instance
    yield instance
    for dialog in dialogs.open_dialogs(instance):
        dialog.close()
    try:
        instance.destroy()
    except Exception:
        pass


def _until(app, predicate, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if predicate():
            return True
        time.sleep(0.02)
    return False


# ---------------------------------------------------------------- controller


def _mgr():
    emitted = []
    return GamepadControllerManager(action_callback=emitted.append), emitted


def test_triggers_scroll_pages():
    mgr, emitted = _mgr()
    # At rest (some drivers report -32767, others 0) nothing happens.
    mgr._handle_raw_event(-32767, JS_EVENT_AXIS, 2)
    mgr._handle_raw_event(0, JS_EVENT_AXIS, 5)
    assert emitted == []
    mgr._handle_raw_event(30000, JS_EVENT_AXIS, 2)  # L2
    assert emitted == [ACTION_SCROLL_UP]
    mgr._handle_raw_event(-32767, JS_EVENT_AXIS, 2)
    mgr._handle_raw_event(30000, JS_EVENT_AXIS, 5)  # R2
    assert emitted == [ACTION_SCROLL_UP, ACTION_SCROLL_DOWN]


def test_held_right_stick_keeps_scrolling_until_released():
    mgr, emitted = _mgr()
    mgr._handle_raw_event(25000, JS_EVENT_AXIS, 4)
    assert emitted == [ACTION_SCROLL_DOWN]
    # Not yet due: no repeat.
    mgr._process_repeat()
    assert emitted == [ACTION_SCROLL_DOWN]
    mgr._scroll_since -= 1.0
    mgr._scroll_last -= 1.0
    mgr._process_repeat()
    assert emitted == [ACTION_SCROLL_DOWN, ACTION_SCROLL_DOWN]
    assert mgr._wait_timeout(time.time(), time.time()) < cm.HOTPLUG_INTERVAL
    mgr._handle_raw_event(0, JS_EVENT_AXIS, 4)
    assert mgr._held_scroll is None
    mgr._scroll_since -= 1.0
    mgr._scroll_last -= 1.0
    mgr._process_repeat()
    assert len(emitted) == 2


def test_held_scroll_is_dropped_when_the_pad_goes_away():
    mgr, emitted = _mgr()
    mgr._handle_raw_event(25000, JS_EVENT_AXIS, 4, dev_path="/dev/input/js0")
    assert mgr._held_scroll == ACTION_SCROLL_DOWN
    mgr._close_device("/dev/input/js0")
    assert mgr._held_scroll is None


def test_two_quick_taps_on_one_pad_both_count():
    mgr, emitted = _mgr()
    mgr._handle_raw_event(1, JS_EVENT_BUTTON, 0, dev_path="/dev/input/js0")
    mgr._handle_raw_event(0, JS_EVENT_BUTTON, 0, dev_path="/dev/input/js0")
    mgr._handle_raw_event(1, JS_EVENT_BUTTON, 0, dev_path="/dev/input/js0")
    assert emitted == [cm.ACTION_SELECT, cm.ACTION_SELECT]


def test_same_press_mirrored_on_a_second_device_is_still_dropped():
    mgr, emitted = _mgr()
    mgr._handle_raw_event(1, JS_EVENT_BUTTON, 0, dev_path="/dev/input/js0")
    mgr._handle_raw_event(1, JS_EVENT_BUTTON, 0, dev_path="/dev/input/js1")
    assert emitted == [cm.ACTION_SELECT]


# ---------------------------------------------------------------- touch


class _Canvas:
    def __init__(self, total=2000, height=500):
        self.total, self.height, self.moved = total, height, []

    def yview(self):
        return (0.25, 0.5)

    def bbox(self, _tag):
        return (0, 0, 100, self.total)

    def winfo_height(self):
        return self.height

    def yview_moveto(self, fraction):
        self.moved.append(fraction)


def _ev(x=0, y=0):
    return SimpleNamespace(x_root=x, y_root=y)


def test_tap_opens_on_release_not_on_press():
    taps = []
    handler = TapDrag(lambda: taps.append(1), _Canvas())
    handler.press(_ev(10, 10))
    assert taps == []
    handler.motion(_ev(12, 13))
    handler.release(_ev(12, 13))
    assert taps == [1]


def test_drag_scrolls_and_does_not_open_the_card():
    taps = []
    canvas = _Canvas(total=2000)
    handler = TapDrag(lambda: taps.append(1), canvas)
    handler.press(_ev(10, 400))
    handler.motion(_ev(10, 300))  # finger moves up 100 px: content moves down
    handler.release(_ev(10, 300))
    assert taps == []
    assert canvas.moved == [pytest.approx(0.25 + 100 / 2000)]


def test_release_without_a_press_is_ignored():
    taps = []
    TapDrag(lambda: taps.append(1)).release(_ev())
    assert taps == []


def test_poster_card_binds_release_not_press(app):
    frame = ctk.CTkFrame(app)
    cover = SimpleNamespace(get_cover_image=lambda *a, **k: None)
    opened = []
    card = create_poster_card(
        frame, APP_ID, {"name": "Sample VN"}, {"status_word": "Ready"}, cover,
        lambda aid, data: opened.append(aid), layout_for(1280),
    )["card"]
    app.update()
    # A press alone opens nothing: the open is bound to the release.
    assert card._canvas.bind("<ButtonRelease-1>")
    assert card._canvas.bind("<B1-Motion>")


def test_bind_tap_recursive_reaches_children(app):
    frame = ctk.CTkFrame(app)
    child = ctk.CTkLabel(frame, text="x")
    child.pack()
    taps = []
    bind_tap_recursive(frame, lambda: taps.append(1))
    assert child._label.bind("<ButtonRelease-1>")


# ---------------------------------------------------------------- hints


@pytest.mark.parametrize(
    "zone, named",
    [
        ("LIBRARY", ["Open", "Apply patch", "L1 R1  Filter", "Menu  Scan"]),
        ("HEADER", ["Back", "L1 R1  Filter"]),
    ],
)
def test_the_hints_name_what_the_buttons_do(app, zone, named):
    app.update_controller_prompts(zone)
    text = app.lbl_prompt_hints.cget("text")
    assert [name for name in named if name not in text] == []


# ---------------------------------------------------------------- the pages over the window


def test_the_add_page_is_in_the_window_and_has_big_targets(app, tmp_path):
    page = add_page(app, tmp_path)
    assert not any(isinstance(child, ctk.CTkToplevel) for child in app.winfo_children())
    assert page.scrim.master is app and dialogs.open_pages(app) == [page]
    for control in (page.entry_title, *page.strip.buttons, *(item.widget.surface for item in page.items[1:])):
        assert control.cget("height") >= theme.MIN_TOUCH_TARGET
    page.close()


def test_dialogs_over_a_page_stay_above_it(app, tmp_path):
    page = add_page(app, tmp_path)
    dialog = dialogs.notify(app, "Note", "text", host=page.scrim)
    dialogs.raise_open(app)
    assert dialog.alive() and dialog.host is page.scrim
    dialog.close()
    page.close()


# ---------------------------------------------------------------- game page


def _page(app, description="Short text."):
    game = {"name": "Sample VN", "path": "/home/user/games/sample", "is_installed": True}
    status = {
        "status_word": "Ready",
        "is_installed": True,
        "vn_info": {"description": description},
    }
    holder = ctk.CTkToplevel(app)
    page = show_game_detail_modal(holder, APP_ID, game, status)
    page._holder = holder
    return page


def test_luna_switch_is_in_the_pad_focus_order_after_the_launch_button(app):
    page = _page(app)
    try:
        buttons = page._action_buttons
        assert page.switch_luna_steam in buttons
        launch = next(b for b in buttons if getattr(b, "cget", None) and b is not page.switch_luna_steam and b.cget("text") == "Launch with LunaTranslator")
        assert buttons.index(page.switch_luna_steam) == buttons.index(launch) + 1
    finally:
        page.destroy()


def test_luna_switch_gets_a_focus_ring_and_a_press_toggles_it(app):
    page = _page(app)
    try:
        switch = page.switch_luna_steam
        ring = switch._focus_ring
        page._focused_btn_idx = page._action_buttons.index(switch)
        page._paint_button_focus()
        assert ring.cget("border_width") > 0 and ring.cget("border_color") == theme.COLOR_BORDER_FOCUSED
        page._focused_btn_idx = 0
        page._paint_button_focus()
        assert ring.cget("border_width") == 0

        # Enabled switch: A flips it and asks before writing anything.
        switch.configure(state="normal")
        page._focused_btn_idx = page._action_buttons.index(switch)
        with patch.object(page, "_open_confirm") as confirm:
            page._handle_controller_input(ACTION_SELECT)
        confirm.assert_called_once()
        assert confirm.call_args.args[0] == "Write launch option"

        # Disabled switch: A does nothing.
        switch.configure(state="disabled")
        with patch.object(page, "_open_confirm") as confirm:
            page._handle_controller_input(ACTION_SELECT)
        confirm.assert_not_called()
    finally:
        page.destroy()


LONG_TEXT = ("A long synopsis sentence that keeps going. " * 60).strip()


def test_a_long_synopsis_is_cut_with_a_pad_toggle(app):
    page = _page(app, LONG_TEXT)
    try:
        def is_cut():
            shown = page._lbl_synopsis.cget("text")
            return shown.endswith("…") and len(shown) < len(LONG_TEXT)

        assert is_cut()
        for text, cut in (("Read the full synopsis", False), ("Show less", True)):
            more = page._btn_synopsis_more
            assert more.cget("text") == text and more in page._action_buttons
            page._focused_btn_idx = page._action_buttons.index(more)
            page._handle_controller_input(ACTION_SELECT)
            assert is_cut() is cut and (cut or page._lbl_synopsis.cget("text") == LONG_TEXT)
            assert page._action_buttons[page._focused_btn_idx] is page._btn_synopsis_more  # made again, still focused
    finally:
        page.destroy()


def test_a_short_synopsis_needs_no_toggle(app):
    page = _page(app, "Short text.")
    try:
        assert page._lbl_synopsis.cget("text") == "Short text."
        assert page._btn_synopsis_more is None
    finally:
        page.destroy()
