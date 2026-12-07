"""Steam Deck lows: trigger and right-stick scrolling, fast double taps, touch
tap-on-release with drag scrolling, in-window Add and artwork modals with
touch-sized controls, readable muted text, artwork grid columns and the
no-key call-to-action in the pad focus order, the Luna switch and a collapsed
synopsis on the game page, and a hint bar that names the controls.

Seams stubbed: the SteamGridDB client (no network) and the screen height.
"""

from __future__ import annotations

import io
import time
import tkinter
from types import SimpleNamespace
from unittest.mock import patch

import customtkinter as ctk
import pytest
from PIL import Image

from vnpatchmanager import VNPatchManagerApp
from vnpatchmanager import controller_manager as cm
from vnpatchmanager.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_SCROLL_DOWN,
    ACTION_SCROLL_UP,
    ACTION_SELECT,
    ACTION_UP,
    JS_EVENT_AXIS,
    JS_EVENT_BUTTON,
    GamepadControllerManager,
)
from vnpatchmanager.gui import dialogs
from vnpatchmanager.gui import theme
from vnpatchmanager.gui.modals.artwork_browser import show_artwork_browser_modal
from vnpatchmanager.gui.modals.non_steam_modal import show_add_non_steam_modal
from vnpatchmanager.gui.touch import TapDrag, bind_tap_recursive
from vnpatchmanager.gui.views import game_detail_view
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


def _until(app, predicate, timeout=5.0):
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
        lambda aid, data: opened.append(aid),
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


# ---------------------------------------------------------------- hints and contrast


def _luminance(hex_color):
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a, b):
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("surface", [theme.COLOR_ELEVATION_1, theme.COLOR_ELEVATION_2, theme.COLOR_CANVAS])
def test_muted_text_has_readable_contrast(surface):
    assert _contrast(theme.COLOR_TEXT_MUTED, surface) >= 4.5


def test_hint_bar_names_back_filter_and_scroll(app):
    for zone in ("LIBRARY", "CHIPS", "DETAIL", "SETTINGS"):
        app.update_controller_prompts(zone)
        text = app.lbl_prompt_hints.cget("text")
        assert "B" in text or zone == "LIBRARY"
        assert "Scroll" in text
    app.update_controller_prompts("LIBRARY")
    text = app.lbl_prompt_hints.cget("text")
    assert "L1/R1" in text and "Start" in text


# ---------------------------------------------------------------- Add modal


def test_add_modal_is_an_in_window_overlay_with_touch_sized_controls(app):
    toplevels_before = [w for w in app.winfo_children() if isinstance(w, ctk.CTkToplevel)]
    modal = show_add_non_steam_modal(app)
    try:
        assert not isinstance(modal, ctk.CTkToplevel)
        assert modal.master is app
        assert modal in dialogs.open_panels(app)
        assert [w for w in app.winfo_children() if isinstance(w, ctk.CTkToplevel)] == toplevels_before
        for button in (modal._btn_browse, modal._btn_create, modal._btn_cancel):
            assert button.cget("height") >= theme.MIN_TOUCH_TARGET
        assert modal._entry_path.cget("height") >= theme.MIN_TOUCH_TARGET
        assert modal._entry_title.cget("height") >= theme.MIN_TOUCH_TARGET
        # Pad actions go to the overlay and B closes it.
        app._handle_controller_action(ACTION_BACK)
        assert not modal.winfo_exists()
        assert dialogs.open_panels(app) == []
    finally:
        if modal.winfo_exists():
            modal._close_add_modal()


def test_dialogs_over_the_add_modal_stay_above_it(app):
    modal = show_add_non_steam_modal(app)
    try:
        dialog = dialogs.notify(app, "Note", "text", host=modal)
        dialogs.raise_open(app)
        assert dialog.alive()
        assert dialog.host is modal
        dialog.close()
    finally:
        modal._close_add_modal()


# ---------------------------------------------------------------- artwork browser


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), color="blue").save(buf, format="PNG")
    return buf.getvalue()


def _open_artwork(app, *, has_key, assets=()):
    client = app.steamgriddb_client
    patches = [
        patch.object(client, "has_api_key", return_value=has_key),
        patch.object(client, "get_game_by_steam_appid", return_value=100),
        patch.object(client, "get_assets", side_effect=lambda *a, **k: list(assets)),
        patch.object(client, "get_fallback_assets", return_value=[]),
        patch.object(client, "download_image_bytes", side_effect=lambda *a, **k: _png()),
    ]
    for p in patches:
        p.start()
    modal = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN", "is_non_steam": False})
    modal._fetch_and_render_assets()
    return modal, patches


def _close_artwork(modal, patches):
    for p in patches:
        p.stop()
    if modal.winfo_exists():
        modal._close_modal()


def test_artwork_browser_is_an_overlay_with_big_targets(app):
    modal, patches = _open_artwork(app, has_key=False)
    try:
        assert not isinstance(modal, ctk.CTkToplevel)
        assert modal in dialogs.open_panels(app)
        assert _until(app, lambda: modal._empty_state["btn"] is not None)
        assert modal._empty_state["btn"].cget("height") >= theme.MIN_TOUCH_TARGET
        assert modal._btn_local_file.cget("height") >= theme.MIN_TOUCH_TARGET
    finally:
        _close_artwork(modal, patches)
    assert dialogs.open_panels(app) == []


def test_no_key_button_is_reachable_by_pad_and_opens_settings(app):
    modal, patches = _open_artwork(app, has_key=False)
    try:
        modal._fetch_and_render_assets()
        assert _until(app, lambda: modal._empty_state["btn"] is not None)
        handler = modal._controller_handler
        modal._focus_state["zone"] = "TABS"
        handler(ACTION_DOWN)
        assert modal._focus_state["zone"] == "EMPTY"
        assert int(modal._empty_state["btn"].cget("border_width")) == 3
        with patch.object(app, "_open_settings") as open_settings:
            handler(ACTION_SELECT)
        open_settings.assert_called_once()
        assert not modal.winfo_exists()
    finally:
        _close_artwork(modal, patches)


def test_empty_zone_goes_back_up(app):
    modal, patches = _open_artwork(app, has_key=False)
    try:
        assert _until(app, lambda: modal._empty_state["btn"] is not None)
        modal._focus_state["zone"] = "EMPTY"
        modal._controller_handler(ACTION_UP)
        assert modal._focus_state["zone"] == "CONTROLS"
    finally:
        _close_artwork(modal, patches)


def test_icon_grid_moves_by_the_rendered_column_count(app):
    assets = [{"id": n, "url": f"https://example.com/i{n}.png", "thumb": f"https://example.com/t{n}.png"} for n in range(10)]
    modal, patches = _open_artwork(app, has_key=True, assets=assets)
    try:
        assert _until(app, lambda: len(modal._card_widgets) == 10)
        modal._set_tab("Icon")
        assert _until(app, lambda: modal._grid_state["cols"] == 4 and len(modal._card_widgets) == 10)
        modal._focus_state["zone"] = "GRID"
        modal._focus_state["card_idx"] = 1
        modal._controller_handler(ACTION_DOWN)
        assert modal._focus_state["card_idx"] == 5
        modal._controller_handler(ACTION_UP)
        assert modal._focus_state["card_idx"] == 1
        modal._set_tab("Capsule (600x900)")
        assert _until(app, lambda: modal._grid_state["cols"] == 3 and len(modal._card_widgets) == 10)
        modal._focus_state["card_idx"] = 1
        modal._controller_handler(ACTION_DOWN)
        assert modal._focus_state["card_idx"] == 4
        # Apply buttons are touch-sized.
        assert modal._card_widgets[0]["btn"].cget("height") >= theme.MIN_TOUCH_TARGET
    finally:
        _close_artwork(modal, patches)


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
        assert int(ring.cget("border_width")) == 2
        assert ring.cget("border_color") == theme.COLOR_BORDER_FOCUSED
        page._focused_btn_idx = 0
        page._paint_button_focus()
        assert ring.cget("border_color") == theme.COLOR_BORDER_2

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


LONG_TEXT = ("A long synopsis sentence that keeps going. " * 12).strip()


def test_synopsis_collapses_on_a_short_screen_with_a_pad_toggle(app):
    with patch.object(game_detail_view, "screen_is_short", return_value=True):
        page = _page(app, LONG_TEXT)
    try:
        label = page._lbl_synopsis
        collapsed = label.cget("text")
        assert len(collapsed) < len(LONG_TEXT)
        assert collapsed.endswith("…")
        more = page._btn_synopsis_more
        assert more is not None and more.cget("text") == "More"
        assert more in page._action_buttons
        page._focused_btn_idx = page._action_buttons.index(more)
        page._handle_controller_input(ACTION_SELECT)
        assert label.cget("text") == LONG_TEXT
        assert more.cget("text") == "Less"
        page._handle_controller_input(ACTION_SELECT)
        assert label.cget("text") == collapsed
    finally:
        page.destroy()


def test_synopsis_stays_expanded_on_a_tall_screen(app):
    with patch.object(game_detail_view, "screen_is_short", return_value=False):
        page = _page(app, LONG_TEXT)
    try:
        assert page._lbl_synopsis.cget("text") == LONG_TEXT
        assert page._btn_synopsis_more is None
    finally:
        page.destroy()


def test_short_synopsis_needs_no_toggle_even_on_a_short_screen(app):
    with patch.object(game_detail_view, "screen_is_short", return_value=True):
        page = _page(app, "Short text.")
    try:
        assert page._lbl_synopsis.cget("text") == "Short text."
        assert page._btn_synopsis_more is None
    finally:
        page.destroy()


def test_screen_is_short_uses_the_screen_height():
    assert game_detail_view.screen_is_short(SimpleNamespace(winfo_screenheight=lambda: 800))
    assert not game_detail_view.screen_is_short(SimpleNamespace(winfo_screenheight=lambda: 1080))
    assert not game_detail_view.screen_is_short(SimpleNamespace())
