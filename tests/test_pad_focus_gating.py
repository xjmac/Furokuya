"""Gamepad input follows window focus, the listener idles cheaply, and a pad that
drops while a direction is held does not keep repeating it.

The pad devices are FIFOs under tmp_path that speak the Linux joystick event
format, so the real listener thread opens, reads and closes them.
"""

import glob as glob_module
import os
import select as select_module
import struct
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from vnpatchmanager import controller_manager as cm
from vnpatchmanager.controller_manager import (
    ACTION_DOWN,
    ACTION_SCAN,
    ACTION_SELECT,
    ACTION_UP,
    HOTPLUG_INTERVAL,
    JS_EVENT_AXIS,
    JS_EVENT_BUTTON,
    JS_EVENT_FORMAT,
    REPEAT_DELAY,
    GamepadControllerManager,
)


def _wait_for(predicate, timeout=30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _button(number, value=1):
    return struct.pack(JS_EVENT_FORMAT, 0, value, JS_EVENT_BUTTON, number)


class _FakePad:
    """A FIFO named like /dev/input/js0.

    The test keeps one read-write end open (so the listener never sees EOF
    until the pad is unplugged) and finds the listener's own descriptor for it
    in /proc/self/fd.
    """

    def __init__(self, tmp_path):
        self.dir = tmp_path / "input"
        self.dir.mkdir()
        self.path = self.dir / "js0"
        os.mkfifo(self.path)
        self.glob = str(self.dir / "js*")
        self.keeper = os.open(self.path, os.O_RDWR | os.O_NONBLOCK)

    def _open_count(self):
        target = str(self.path)
        count = 0
        for name in os.listdir("/proc/self/fd"):
            try:
                if os.readlink(f"/proc/self/fd/{name}") == target:
                    count += 1
            except OSError:
                pass
        return count

    def is_open_by_listener(self):
        return self._open_count() > (1 if self.keeper is not None else 0)

    def send(self, data):
        os.write(self.keeper, data)

    def unplug(self):
        os.unlink(self.path)
        os.close(self.keeper)
        self.keeper = None

    def close(self):
        if self.keeper is not None:
            os.close(self.keeper)
            self.keeper = None


@pytest.fixture
def pad(tmp_path, monkeypatch):
    fake = _FakePad(tmp_path)
    monkeypatch.setattr(GamepadControllerManager, "JOYSTICK_GLOB", fake.glob)
    yield fake
    fake.close()


@pytest.fixture
def listener():
    managers = []

    def make(callback):
        mgr = GamepadControllerManager(action_callback=callback)
        managers.append(mgr)
        return mgr

    yield make
    for mgr in managers:
        mgr.stop()


# --- listener: focus switch -------------------------------------------------


def test_inactive_listener_closes_every_pad_and_reopens_on_focus(pad, listener):
    emitted = []
    mgr = listener(emitted.append)
    mgr.start()
    assert _wait_for(pad.is_open_by_listener)

    pad.send(_button(0))
    assert _wait_for(lambda: emitted == [ACTION_SELECT])

    mgr.set_active(False)
    assert mgr.active is False
    assert not mgr.has_device()
    # Nobody holds the device any more, so no input can be read at all.
    assert not pad.is_open_by_listener()
    time.sleep(0.2)
    assert not pad.is_open_by_listener()

    mgr.set_active(True)
    # Reopened at once, not after the next hot-plug scan.
    assert _wait_for(pad.is_open_by_listener, timeout=HOTPLUG_INTERVAL / 2)
    time.sleep(0.05)  # let any 40 ms same-action de-dupe window pass
    pad.send(_button(0))
    assert _wait_for(lambda: emitted == [ACTION_SELECT, ACTION_SELECT])


def test_inactive_listener_emits_nothing_and_holds_nothing():
    emitted = []
    mgr = GamepadControllerManager(action_callback=emitted.append)
    mgr._handle_raw_event(-32000, JS_EVENT_AXIS, 1, dev_path="js0")
    assert mgr._held_direction == ACTION_UP
    emitted.clear()

    mgr.set_active(False)
    assert mgr._held_direction is None

    # Events already read when focus went away must not act or arm a repeat.
    mgr._handle_raw_event(1, JS_EVENT_BUTTON, 0, dev_path="js0")
    mgr._handle_raw_event(32000, JS_EVENT_AXIS, 1, dev_path="js0")
    mgr._emit(ACTION_SCAN)
    assert emitted == []
    assert mgr._held_direction is None

    # Back in focus, nothing held from before is replayed.
    mgr.set_active(True)
    assert mgr._held_direction is None
    with patch("time.monotonic", return_value=time.monotonic() + 5):
        mgr._process_repeat()
    assert emitted == []


# --- listener: disconnect ---------------------------------------------------


def test_disconnect_clears_held_direction_and_axis_state():
    emitted = []
    mgr = GamepadControllerManager(action_callback=emitted.append)
    mgr._open_devices["js0"] = -1
    mgr._handle_raw_event(32000, JS_EVENT_AXIS, 1, dev_path="js0")
    mgr._axis_values[("js1", 0)] = 5
    assert mgr._held_direction == ACTION_DOWN

    mgr._close_device("js0")

    assert mgr._held_direction is None
    assert ("js0", 1) not in mgr._axis_values
    assert mgr._axis_values == {("js1", 0): 5}
    emitted.clear()
    with patch("time.monotonic", return_value=time.monotonic() + REPEAT_DELAY + 1):
        mgr._process_repeat()
    assert emitted == []


def test_pad_that_disappears_while_held_stops_repeating(pad, listener):
    emitted = []
    mgr = listener(emitted.append)
    mgr.start()
    assert _wait_for(pad.is_open_by_listener)

    # Hold the stick down, then the pad goes away for good (EOF on read).
    pad.send(struct.pack(JS_EVENT_FORMAT, 0, 32000, JS_EVENT_AXIS, 1))
    assert _wait_for(lambda: ACTION_DOWN in emitted)
    pad.unplug()

    assert _wait_for(lambda: not mgr.has_device())
    assert mgr._held_direction is None
    count = len(emitted)
    time.sleep(REPEAT_DELAY + 0.2)
    assert len(emitted) == count


# --- listener: idle cost ----------------------------------------------------


def test_wait_timeout_sleeps_until_the_next_deadline():
    mgr = GamepadControllerManager()
    now = 1000.0
    # Nothing held: sleep until the next hot-plug scan.
    assert mgr._wait_timeout(now, last_scan=now) == pytest.approx(HOTPLUG_INTERVAL)
    # Held: wake for the first repeat.
    mgr._held_direction = ACTION_UP
    mgr._held_since = now
    mgr._last_repeat = now
    assert mgr._wait_timeout(now, last_scan=now) == pytest.approx(REPEAT_DELAY)
    # Inactive: no timeout, only a wake-up from set_active/stop ends the wait.
    mgr.set_active(False)
    assert mgr._wait_timeout(now, last_scan=now) is None


def test_idle_listener_with_a_pad_does_not_poll(pad, listener, monkeypatch):
    calls = []
    real_select = select_module.select

    def counting_select(*args):
        calls.append(args[3] if len(args) > 3 else None)
        return real_select(*args)

    monkeypatch.setattr(cm.select, "select", counting_select)
    mgr = listener(lambda action: None)
    mgr.start()
    assert _wait_for(pad.is_open_by_listener)
    calls.clear()
    time.sleep(0.6)
    # The old loop woke every 10 ms (about 60 calls here).
    assert len(calls) <= 2


def test_listener_without_a_pad_does_not_rescan_constantly(tmp_path, listener, monkeypatch):
    (tmp_path / "input").mkdir()
    monkeypatch.setattr(GamepadControllerManager, "JOYSTICK_GLOB", str(tmp_path / "input" / "js*"))
    scans = []
    real_glob = glob_module.glob

    def counting_glob(pattern, *args, **kwargs):
        scans.append(pattern)
        return real_glob(pattern, *args, **kwargs)

    monkeypatch.setattr(cm.glob, "glob", counting_glob)
    mgr = listener(lambda action: None)
    mgr.start()
    time.sleep(0.6)
    # The old loop globbed every 50 ms with no pad (about 12 scans here).
    assert len(scans) <= 1


def test_inactive_listener_does_not_scan_for_pads(pad, listener, monkeypatch):
    mgr = listener(lambda action: None)
    mgr.start()
    assert _wait_for(pad.is_open_by_listener)
    mgr.set_active(False)
    scans = []
    real_glob = glob_module.glob
    monkeypatch.setattr(cm.glob, "glob", lambda p, *a, **k: scans.append(p) or real_glob(p, *a, **k))
    time.sleep(HOTPLUG_INTERVAL + 0.3)
    assert scans == []
    assert not pad.is_open_by_listener()


def test_stop_wakes_a_sleeping_listener_at_once(pad, listener):
    mgr = listener(lambda action: None)
    mgr.start()
    assert _wait_for(pad.is_open_by_listener)
    time.sleep(0.1)
    started = time.time()
    mgr.stop()
    assert time.time() - started < 0.5
    assert mgr._thread is not None and not mgr._thread.is_alive()
    assert mgr._wake_r is None and mgr._wake_w is None


# --- window: pad actions only while VNPM has focus ---------------------------


@pytest.fixture
def app(temp_config_dir):
    from vnpatchmanager import VNPatchManagerApp

    with patch.object(VNPatchManagerApp, "refresh_data"):
        instance = VNPatchManagerApp()
    instance.withdraw()
    yield instance
    try:
        instance.destroy()
    except Exception:
        pass


def _set_window_focus(app, monkeypatch, focused):
    """Stand-in for the window manager moving keyboard focus (Xvfb has none)."""
    monkeypatch.setattr(app, "_app_has_focus", lambda: focused)
    if focused:
        app._on_app_focus_in()
    else:
        app._on_app_focus_out()


def _settle(app):
    """Run Tk until the scheduled focus sync has fired (real Xvfb focus events
    may re-arm it; the stubbed focus query decides the outcome either way)."""
    deadline = time.time() + 3
    while time.time() < deadline:
        time.sleep(app._PAD_FOCUS_SETTLE_MS / 1000 + 0.02)
        app.update()
        if app._pad_focus_job is None:
            return
    raise AssertionError("focus sync never ran")


def test_pad_actions_dropped_and_pads_closed_while_window_unfocused(app, monkeypatch):
    app.refresh_data = MagicMock()
    pad_callback = app.controller_manager.action_callback

    _set_window_focus(app, monkeypatch, False)
    pad_callback(ACTION_SCAN)
    app.refresh_data.assert_not_called()
    _settle(app)
    assert app.controller_manager.active is False
    pad_callback(ACTION_SCAN)
    app.refresh_data.assert_not_called()

    _set_window_focus(app, monkeypatch, True)
    _settle(app)
    assert app.controller_manager.active is True
    pad_callback(ACTION_SCAN)
    app.refresh_data.assert_called_once()


def test_pad_action_queued_before_focus_loss_is_dropped(app, monkeypatch):
    app.refresh_data = MagicMock()
    pad_callback = app.controller_manager.action_callback

    worker = threading.Thread(target=pad_callback, args=(ACTION_SCAN,))
    worker.start()
    worker.join()
    _set_window_focus(app, monkeypatch, False)
    app._process_gui_queue()

    app.refresh_data.assert_not_called()


def test_focus_moving_between_vnpm_windows_keeps_pads_on(app, monkeypatch):
    app.refresh_data = MagicMock()
    monkeypatch.setattr(app, "_app_has_focus", lambda: True)
    # e.g. a modal opening: the main window loses focus, the modal gains it.
    app._on_app_focus_out()
    app._on_app_focus_in()
    _settle(app)

    assert app.controller_manager.active is True
    app.controller_manager.action_callback(ACTION_SCAN)
    app.refresh_data.assert_called_once()


def test_keyboard_actions_are_not_gated_by_pad_focus(app, monkeypatch):
    app.refresh_data = MagicMock()
    _set_window_focus(app, monkeypatch, False)
    # Keys only arrive when the window has focus; they use the direct path.
    app._handle_controller_action(ACTION_SCAN)
    app.refresh_data.assert_called_once()
