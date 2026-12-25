"""A held direction ends when it is let go, not when another stick, button or pad stirs."""

import time
from unittest.mock import patch

import pytest

from vnpatchmanager.controller_manager import (
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_RIGHT,
    ACTION_SCROLL_DOWN,
    ACTION_SELECT,
    AXIS_DEADZONE,
    AXIS_RELEASE,
    JS_EVENT_AXIS,
    JS_EVENT_BUTTON,
    REPEAT_DELAY,
    GamepadControllerManager,
)

PAD, OTHER = "js0", "js1"
STICK_X, STICK_Y, RIGHT_STICK_Y, HAT_X, HAT_Y = 0, 1, 4, 6, 7
DPAD_UP, DPAD_DOWN, DPAD_LEFT, DPAD_RIGHT = 11, 12, 15, 16


@pytest.fixture
def pad():
    manager = GamepadControllerManager()
    manager.emitted = []
    manager.action_callback = manager.emitted.append
    manager.axis = lambda number, value, dev=PAD: manager._handle_raw_event(value, JS_EVENT_AXIS, number, dev)
    manager.button = lambda number, value, dev=PAD: manager._handle_raw_event(value, JS_EVENT_BUTTON, number, dev)
    return manager


@pytest.mark.parametrize("dev", [PAD, OTHER])
@pytest.mark.parametrize("axis", [STICK_X, STICK_Y])
def test_stick_noise_does_not_end_a_held_dpad(pad, dev, axis):
    pad.axis(HAT_Y, 32767)
    for value in (900, -1200, 0):
        pad.axis(axis, value, dev)
    assert pad._held_direction == ACTION_DOWN
    pad.axis(HAT_Y, 0)
    assert pad._held_direction is None
    assert pad.emitted == [ACTION_DOWN]


@pytest.mark.parametrize("dev", [PAD, OTHER])
def test_stick_noise_does_not_end_a_held_dpad_button(pad, dev):
    pad.button(DPAD_LEFT, 1)
    pad.axis(STICK_X, 500, dev)
    assert pad._held_direction == ACTION_LEFT


def test_a_stick_near_the_limit_does_not_flicker(pad):
    for value in (AXIS_DEADZONE + 200, AXIS_DEADZONE - 200, AXIS_DEADZONE + 200, AXIS_RELEASE + 1):
        pad.axis(STICK_Y, value)
    assert pad.emitted == [ACTION_DOWN] and pad._held_direction == ACTION_DOWN
    pad.axis(STICK_Y, AXIS_RELEASE)
    assert pad._held_direction is None
    pad.axis(STICK_Y, AXIS_DEADZONE - 200)  # coming back needs the full push
    assert pad._held_direction is None
    pad.axis(STICK_Y, 30000)
    pad.axis(STICK_Y, -(AXIS_RELEASE + 1))  # past the middle: let go, and not pushed yet
    assert pad._held_direction is None


def test_the_scroll_stick_does_not_flicker(pad):
    for value in (AXIS_DEADZONE + 200, AXIS_DEADZONE - 200, AXIS_DEADZONE + 200):
        pad.axis(RIGHT_STICK_Y, value)
    pad.axis(RIGHT_STICK_Y, 0, OTHER)
    assert pad.emitted == [ACTION_SCROLL_DOWN] and pad._held_scroll == ACTION_SCROLL_DOWN


def test_letting_go_of_one_dpad_button_keeps_the_other(pad):
    pad.button(DPAD_DOWN, 1)
    pad.button(DPAD_RIGHT, 1)
    assert pad._held_direction == ACTION_RIGHT
    pad.button(DPAD_RIGHT, 0)
    assert pad._held_direction == ACTION_DOWN
    # It goes on as a held direction, not as a new press.
    assert pad.emitted == [ACTION_DOWN, ACTION_RIGHT]
    pad._process_repeat()
    assert len(pad.emitted) == 2
    pad._held_since -= REPEAT_DELAY + 1
    pad._last_repeat -= REPEAT_DELAY + 1
    pad._process_repeat()
    assert pad.emitted[2:] == [ACTION_DOWN]
    pad.button(DPAD_DOWN, 0)
    assert pad._held_direction is None


def test_a_missed_release_does_not_stick(pad):
    pad.button(DPAD_UP, 1)
    pad.button(DPAD_DOWN, 1)
    pad.button(DPAD_DOWN, 0)
    assert pad._held_direction is None


def test_a_pad_that_goes_away_leaves_the_other_one_held(pad):
    pad.axis(HAT_X, 32767)
    pad.axis(RIGHT_STICK_Y, 32767)
    pad.axis(STICK_Y, 32767, OTHER)
    pad._close_device(OTHER)
    assert pad._held_direction == ACTION_RIGHT and pad._held_scroll == ACTION_SCROLL_DOWN
    pad._close_device(PAD)
    assert pad._held_direction is None and pad._held_scroll is None


@pytest.mark.parametrize("jump", [-3600, 3600])
def test_a_change_of_the_system_clock_does_not_disturb_the_pad(pad, jump):
    pad.axis(HAT_Y, 32767)
    pad.axis(RIGHT_STICK_Y, 32767)
    with patch("time.time", return_value=time.time() + jump):
        pad._process_repeat()
        assert pad.emitted == [ACTION_DOWN, ACTION_SCROLL_DOWN]  # not due yet
        assert 0 < pad._wait_timeout(time.monotonic(), time.monotonic()) <= REPEAT_DELAY
        # The same press from a second device right after it is still one press.
        pad._emit(ACTION_SELECT, PAD)
        pad._emit(ACTION_SELECT, OTHER)
        assert pad.emitted[2:] == [ACTION_SELECT]
    pad.emitted.clear()
    with patch("time.monotonic", return_value=time.monotonic() + REPEAT_DELAY + 0.1):
        pad._process_repeat()
    assert pad.emitted == [ACTION_DOWN, ACTION_SCROLL_DOWN]
