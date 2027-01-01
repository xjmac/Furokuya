"""The pad: triggers and the right stick scroll, and a fast double tap counts twice."""

from __future__ import annotations

import time

from furokuya import controller_manager as cm
from furokuya.controller_manager import (
    ACTION_SCROLL_DOWN,
    ACTION_SCROLL_UP,
    JS_EVENT_AXIS,
    JS_EVENT_BUTTON,
    GamepadControllerManager,
)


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
