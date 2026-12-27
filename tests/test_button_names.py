"""The hints name the buttons of what the user holds."""

import struct

import pytest

from tests._window import open_window
from vnpatchmanager import controller_manager as cm
from vnpatchmanager.controller_manager import ACTION_DOWN, PLAYSTATION, XBOX, GamepadControllerManager
from vnpatchmanager.gui.button_names import KEYS, button_name
from vnpatchmanager.steamos_helper import SteamOSHelper


@pytest.fixture
def app(temp_config_dir, tmp_path, monkeypatch):
    monkeypatch.setattr(GamepadControllerManager, "JOYSTICK_GLOB", str(tmp_path / "js*"))
    with open_window() as window:
        window._app_has_focus = lambda: True
        window._app_focused = True
        window.update_controller_prompts()
        yield window


def said(app):
    return app.lbl_prompt_hints.cget("text").split("  ")[0]


# ------------------------------------------------------------ in the window


def test_the_hints_follow_what_is_pressed(app, monkeypatch):
    monkeypatch.setattr("vnpatchmanager.gui.navigation._PAD_ECHO_S", 0)
    assert app.held() == KEYS and said(app) == "Enter"
    app._handle_pad_action(ACTION_DOWN)
    assert app.held() == XBOX and said(app) == "A"
    app.controller_manager.pad_brand = PLAYSTATION
    app._handle_pad_action(ACTION_DOWN)
    assert said(app) == "Cross"
    app.event_generate("<Button-1>", x=1, y=1)
    assert said(app) == "Enter"
    app._handle_pad_action(ACTION_DOWN)
    app._on_key_event(ACTION_DOWN)
    assert said(app) == "Enter"


def test_a_key_that_steam_sends_for_a_pad_changes_nothing(app):
    app._handle_pad_action(ACTION_DOWN)
    app._on_key_event(ACTION_DOWN)
    assert said(app) == "A"


def test_game_mode_always_names_the_pad(app, monkeypatch):
    monkeypatch.setattr(SteamOSHelper, "is_game_mode", lambda *a: True)
    app._took(pad=False)
    assert said(app) == "A"


def test_the_keys_come_back_when_the_pad_is_gone(app):
    app._handle_pad_action(ACTION_DOWN)
    app._pad_came_or_went(False)
    assert said(app) == "Enter"


def test_every_key_in_the_hints_does_what_it_says(app):
    bound = {sequence.strip("<>"): action for sequence, action in app.KEY_BINDINGS}
    names = {"Enter": "Return", "Esc": "Escape"}
    meant = {"A": cm.ACTION_SELECT, "B": cm.ACTION_BACK, "X": cm.ACTION_QUICK_ACTION, "Y": cm.ACTION_SEARCH, "Menu": cm.ACTION_SCAN}
    for button, action in meant.items():
        key = button_name(button, KEYS)
        assert bound[names.get(key, key)] == action
    assert [bound[key] for key in button_name("L1 R1", KEYS).split()] == [cm.ACTION_PREV_TAB, cm.ACTION_NEXT_TAB]


def test_a_dialog_uses_the_same_names(app):
    from vnpatchmanager.gui import dialogs

    dialogs.notify(app, "Title", "Text")
    (dialog,) = dialogs.open_dialogs(app)
    assert dialog.hints.cget("text").startswith("Enter")
    app._handle_pad_action("SCROLL_UP")
    assert dialog.hints.cget("text").startswith("A ")


# ------------------------------------------------------------ which pad it is


@pytest.fixture
def pads():
    manager = GamepadControllerManager(action_callback=lambda _action: None)
    manager._brands = {"deck": "", "steam": "", "sony": PLAYSTATION, "xbox": XBOX}
    return manager


def press(manager, dev_path, button=0):
    manager._handle_raw_event(1, cm.JS_EVENT_BUTTON, button, dev_path=dev_path)
    manager._handle_raw_event(0, cm.JS_EVENT_BUTTON, button, dev_path=dev_path)
    return manager.pad_brand


def later(manager):
    dev_path, action, then = manager._last_press
    manager._last_press = (dev_path, action, then - 1)


@pytest.mark.parametrize("order", [("sony", "steam"), ("steam", "sony")])
def test_steams_copy_of_a_dualsense_is_one(pads, order):
    assert [press(pads, dev_path) for dev_path in order] == [PLAYSTATION, PLAYSTATION]
    later(pads)
    assert press(pads, "steam") == PLAYSTATION
    later(pads)
    assert press(pads, "deck") == XBOX  # the Deck's own buttons, with the DualSense still connected


def test_a_pad_that_says_what_it_is_is_believed(pads):
    assert press(pads, "xbox") == XBOX
    later(pads)
    assert press(pads, "sony") == PLAYSTATION


def test_a_stick_counts_as_a_press(pads):
    pads._handle_raw_event(32767, cm.JS_EVENT_AXIS, 1, dev_path="sony")
    assert pads.pad_brand == PLAYSTATION


def test_without_a_dualsense_steams_pad_is_an_xbox_pad(pads):
    press(pads, "sony")
    press(pads, "steam")
    pads._open_devices = {"sony": 99999}
    pads._close_device("sony")
    later(pads)
    assert press(pads, "steam") == XBOX


@pytest.mark.parametrize("vendor, product, brand", [
    ("054c", "0ce6", PLAYSTATION), ("045e", "028e", XBOX), ("28de", "11ff", ""), ("28de", "1205", XBOX), ("", "", XBOX),
])
def test_the_brand_comes_from_the_ids(monkeypatch, vendor, product, brand):
    monkeypatch.setattr(cm, "_vendor", lambda _path, part="vendor": vendor if part == "vendor" else product)
    assert cm.read_brand("/dev/input/js0") == brand


def test_a_dualsense_that_is_there_names_the_buttons_before_the_first_press(tmp_path, monkeypatch):
    (tmp_path / "js0").write_bytes(struct.pack(cm.JS_EVENT_FORMAT, 0, 0, 0x81, 0))
    monkeypatch.setattr(GamepadControllerManager, "JOYSTICK_GLOB", str(tmp_path / "js*"))
    monkeypatch.setattr(cm, "read_brand", lambda _path: PLAYSTATION)
    told = []
    manager = GamepadControllerManager(connection_callback=told.append)
    manager._refresh_devices()
    assert manager.pad_brand == PLAYSTATION and told == [True]
    manager.stop()
