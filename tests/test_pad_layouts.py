"""The buttons and axes of a pad are read from the kernel, since their numbers differ between pads."""

import struct
from unittest.mock import patch

import pytest

from vnpatchmanager import controller_manager as cm
from vnpatchmanager.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_NEXT_TAB,
    ACTION_PREV_TAB,
    ACTION_QUICK_ACTION,
    ACTION_RIGHT,
    ACTION_SCAN,
    ACTION_SCROLL_DOWN,
    ACTION_SCROLL_UP,
    ACTION_SEARCH,
    ACTION_SELECT,
    ACTION_UP,
    JS_EVENT_AXIS,
    JS_EVENT_BUTTON,
    GamepadControllerManager,
)

JS = "/dev/input/js7"
# Kernel codes in joystick order.
XBOX_BUTTONS = [0x130, 0x131, 0x133, 0x134, 0x136, 0x137, 0x13A, 0x13B, 0x13C, 0x13D, 0x13E]
WITH_TRIGGER_BUTTONS = [0x130, 0x131, 0x133, 0x134, 0x136, 0x137, 0x138, 0x139, 0x13A, 0x13B, 0x13C, 0x13D, 0x13E]
WITH_GAPS = list(range(0x130, 0x13F))  # also C and Z, as many Bluetooth pads say
STICKS_HAT = [0, 1, 2, 3, 4, 5, 0x10, 0x11]


def fake_kernel(buttons, axes):
    def ioctl(_fd, request, buffer):
        answer = {
            cm.JSIOCGBUTTONS: bytes([len(buttons)]),
            cm.JSIOCGBTNMAP: struct.pack(f"{len(buttons)}H", *buttons),
            cm.JSIOCGAXES: bytes([len(axes)]),
            cm.JSIOCGAXMAP: bytes(axes),
        }.get(request)
        if answer is None:
            raise OSError(25, "Inappropriate ioctl for device")
        buffer[: len(answer)] = answer
        return 0

    return ioctl


def connect(buttons, axes, vendor):
    """A manager with one pad that describes itself like this. Returns it and what it emits."""
    emitted = []
    manager = GamepadControllerManager(action_callback=emitted.append)
    with patch.object(manager, "_find_all_joystick_devices", return_value=[JS]), patch(
        "os.open", return_value=-1
    ), patch("fcntl.ioctl", side_effect=fake_kernel(buttons, axes)), patch.object(cm, "_vendor", return_value=vendor):
        manager._refresh_devices()
    return manager, emitted


def press(pad, code, buttons):
    manager, emitted = pad
    emitted.clear()
    manager._handle_raw_event(1, JS_EVENT_BUTTON, buttons.index(code), JS)
    manager._handle_raw_event(0, JS_EVENT_BUTTON, buttons.index(code), JS)
    return list(emitted)


def push(pad, code, value, axes):
    manager, emitted = pad
    emitted.clear()
    manager._handle_raw_event(value, JS_EVENT_AXIS, axes.index(code), JS)
    manager._handle_raw_event(0, JS_EVENT_AXIS, axes.index(code), JS)
    return list(emitted)


@pytest.mark.parametrize("buttons", [XBOX_BUTTONS, WITH_TRIGGER_BUTTONS, WITH_GAPS])
def test_buttons_are_found_by_what_they_are(buttons):
    pad = connect(buttons, STICKS_HAT, "045e")
    expected = {
        0x130: ACTION_SELECT, 0x131: ACTION_BACK, 0x133: ACTION_QUICK_ACTION, 0x134: ACTION_SEARCH,
        0x136: ACTION_PREV_TAB, 0x137: ACTION_NEXT_TAB, 0x13B: ACTION_SCAN,
    }
    for code in buttons:
        assert press(pad, code, buttons) == ([expected[code]] if code in expected else []), hex(code)


@pytest.mark.parametrize("vendor", ["054c", "057e"])
def test_x_and_y_follow_the_place_of_the_button_on_sony_and_nintendo_pads(vendor):
    pad = connect(WITH_TRIGGER_BUTTONS, STICKS_HAT, vendor)
    assert press(pad, 0x133, WITH_TRIGGER_BUTTONS) == [ACTION_SEARCH]  # the upper button
    assert press(pad, 0x134, WITH_TRIGGER_BUTTONS) == [ACTION_QUICK_ACTION]  # the left one


def test_the_usual_numbers_mean_what_they_did():
    layout = cm.layout_from_codes(XBOX_BUTTONS, STICKS_HAT, "045e")
    assert layout.axes == cm.GUESSED_LAYOUT.axes
    assert layout.buttons == {n: a for n, a in cm.GUESSED_LAYOUT.buttons.items() if n < 8}


def test_a_right_stick_on_z_and_rz_with_pedals_as_triggers():
    axes = [0, 1, 2, 5, 9, 10, 0x10, 0x11]
    pad = connect(WITH_GAPS, axes, "045e")
    assert push(pad, 2, 32767, axes) == []  # the right stick to the side
    assert push(pad, 5, -32767, axes) == [ACTION_SCROLL_UP]
    assert push(pad, 5, 32767, axes) == [ACTION_SCROLL_DOWN]
    assert push(pad, 9, 32767, axes) == [ACTION_SCROLL_DOWN]
    assert push(pad, 10, 32767, axes) == [ACTION_SCROLL_UP]
    assert push(pad, 0x10, -32767, axes) == [ACTION_LEFT]
    assert push(pad, 0x11, 32767, axes) == [ACTION_DOWN]


def test_trigger_buttons_scroll_when_there_are_no_trigger_axes():
    axes = [0, 1, 3, 4, 0x10, 0x11]
    manager, emitted = pad = connect(WITH_TRIGGER_BUTTONS, axes, "057e")
    assert press(pad, 0x138, WITH_TRIGGER_BUTTONS) == [ACTION_SCROLL_UP]
    emitted.clear()
    manager._handle_raw_event(1, JS_EVENT_BUTTON, WITH_TRIGGER_BUTTONS.index(0x139), JS)
    assert emitted == [ACTION_SCROLL_DOWN] and manager._held_scroll == ACTION_SCROLL_DOWN
    manager._handle_raw_event(0, JS_EVENT_BUTTON, WITH_TRIGGER_BUTTONS.index(0x139), JS)
    assert manager._held_scroll is None


def test_dpad_buttons_and_a_trackpad_that_looks_like_a_dpad():
    buttons = WITH_TRIGGER_BUTTONS + [0x220, 0x221, 0x222, 0x223]
    axes = [0, 1, 3, 4, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15]
    pad = connect(buttons, axes, "28de")
    wanted = {0x220: ACTION_UP, 0x221: ACTION_DOWN, 0x222: ACTION_LEFT, 0x223: ACTION_RIGHT}
    for code, action in wanted.items():
        assert press(pad, code, buttons) == [action]
    assert push(pad, 0x10, 32767, axes) == []
    assert push(pad, 0x14, 32767, axes) == [ACTION_SCROLL_DOWN]
    assert push(pad, 0x15, 32767, axes) == [ACTION_SCROLL_UP]


def test_a_pad_the_kernel_does_not_describe_keeps_the_usual_numbers():
    manager, emitted = connect([0x120, 0x121, 0x122, 0x123], [0, 1], "")
    assert manager._layouts[JS] is cm.GUESSED_LAYOUT
    with patch("fcntl.ioctl", side_effect=OSError(25, "Inappropriate ioctl for device")):
        assert cm.read_layout(3, JS) is cm.GUESSED_LAYOUT
    manager._close_device(JS)
    assert manager._layouts == {}


def test_the_vendor_of_a_pad_that_is_not_there_is_unknown(tmp_path):
    assert cm._vendor(str(tmp_path / "js999")) == ""
