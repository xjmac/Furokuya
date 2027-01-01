"""The hints name the buttons of what the user holds."""

import struct

import pytest

from furokuya import controller_manager as cm
from furokuya.controller_manager import PLAYSTATION, XBOX, GamepadControllerManager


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
