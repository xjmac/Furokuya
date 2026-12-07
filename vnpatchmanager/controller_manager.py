import glob
import logging
import os
import select
import struct
import threading
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# Virtual Action Constants
ACTION_UP = "UP"
ACTION_DOWN = "DOWN"
ACTION_LEFT = "LEFT"
ACTION_RIGHT = "RIGHT"
ACTION_SELECT = "SELECT"          # A / South button
ACTION_BACK = "BACK"              # B / East button
ACTION_QUICK_ACTION = "QUICK_ACTION"  # X / West button
ACTION_SEARCH = "SEARCH"          # Y / North button
ACTION_PREV_TAB = "PREV_TAB"      # L1 bumper
ACTION_NEXT_TAB = "NEXT_TAB"      # R1 bumper
ACTION_SCROLL_UP = "SCROLL_UP"    # L2 / Right Stick Up
ACTION_SCROLL_DOWN = "SCROLL_DOWN"# R2 / Right Stick Down
ACTION_SCAN = "SCAN"              # Start / menu button (joystick button 7)

# Linux JS Event Spec: 32-bit time, 16-bit value, 8-bit type, 8-bit number
JS_EVENT_FORMAT = "IhBB"
JS_EVENT_SIZE = struct.calcsize(JS_EVENT_FORMAT)
JS_EVENT_BUTTON = 0x01
JS_EVENT_AXIS = 0x02
JS_EVENT_INIT = 0x80

AXIS_DEADZONE = 16000
REPEAT_DELAY = 0.25
REPEAT_INTERVAL = 0.07
SCROLL_REPEAT_INTERVAL = 0.12
# How often the listener looks for newly plugged pads. Between scans it sleeps
# in select() until a pad sends input, a held direction is due to repeat, or
# set_active()/stop() wakes it.
HOTPLUG_INTERVAL = 2.0


class GamepadControllerManager:
    """
    Background gamepad listener utilizing native Linux joystick devices (/dev/input/js*).
    Provides zero-dependency, non-blocking controller integration for Steam Deck Game Mode.
    Monitors all accessible joystick devices concurrently (handling virtual devices like js1
    and hotplugged controllers).
    """

    # Device pattern; tests point it at a temp dir so a real pad never reaches them.
    JOYSTICK_GLOB = "/dev/input/js*"

    def __init__(self, action_callback: Optional[Callable[[str], None]] = None):
        self.action_callback = action_callback
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._device_lock = threading.Lock()

        # Multi-device file descriptor mappings: dev_path -> fd, fd -> dev_path
        self._open_devices: dict[str, int] = {}
        self._fd_to_path: dict[int, str] = {}

        # State tracking for axis D-pad / sticks: (dev_path, axis_num) -> val
        self._axis_values: dict[tuple[str, int], int] = {}
        self._held_direction: Optional[str] = None
        self._held_since: float = 0.0
        self._last_repeat: float = 0.0

        # Debounce tracking across multiple devices
        self._last_emitted_action: Optional[str] = None
        self._last_emitted_dev: Optional[str] = None
        self._last_emitted_time: float = 0.0
        # Right stick / trigger scroll, repeated while held.
        self._held_scroll: Optional[str] = None
        self._scroll_since: float = 0.0
        self._scroll_last: float = 0.0

        # Inactive = the window lost focus: no pad is held open and nothing is emitted.
        self._active = True
        self._rescan_now = False
        # Self-pipe that wakes the listener out of select() (set_active, stop).
        self._wake_r: Optional[int] = None
        self._wake_w: Optional[int] = None

    @property
    def _fd(self) -> Optional[int]:
        """Backwards compatibility accessor for primary file descriptor."""
        with self._device_lock:
            return next(iter(self._open_devices.values()), None)

    @property
    def _device_path(self) -> Optional[str]:
        """Backwards compatibility accessor for primary device path."""
        with self._device_lock:
            return next(iter(self._open_devices.keys()), None)

    def start(self):
        """Starts background gamepad polling thread."""
        if self._running:
            return
        if self._wake_r is None:
            try:
                self._wake_r, self._wake_w = os.pipe()
                os.set_blocking(self._wake_r, False)
                os.set_blocking(self._wake_w, False)
            except OSError as e:
                logger.debug(f"Could not create gamepad wake pipe: {e}")
                self._wake_r = self._wake_w = None
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="GamepadListener")
        self._thread.start()

    def has_device(self) -> bool:
        """True when at least one joystick is open."""
        return bool(self._open_devices)

    @property
    def active(self) -> bool:
        return self._active

    def set_active(self, active: bool):
        """Opens the pads (True) or closes every pad and drops held input (False).

        The window calls this when it gains or loses focus, so a pad used in
        another window (or a game started from VNPM) never reaches VNPM.
        """
        active = bool(active)
        with self._device_lock:
            if self._active == active:
                return
            self._active = active
            if active:
                self._rescan_now = True
            else:
                for dev_path in list(self._open_devices.keys()):
                    self._close_device_locked(dev_path)
            # Start clean either way: nothing held from before the switch.
            self._reset_input_state_locked()
        logger.info("Gamepad input %s", "resumed" if active else "paused (window not focused)")
        self._wake()

    def _wake(self):
        """Interrupts the listener's select() so it sees a state change at once."""
        if self._wake_w is None:
            return
        try:
            os.write(self._wake_w, b"\0")
        except OSError:
            pass

    def _drain_wake(self):
        if self._wake_r is None:
            return
        try:
            while os.read(self._wake_r, 64):
                pass
        except OSError:
            pass

    def _reset_input_state_locked(self):
        self._axis_values.clear()
        self._held_direction = None
        self._held_scroll = None

    def stop(self):
        """Stops background thread and releases all device descriptors."""
        self._running = False
        with self._device_lock:
            for dev_path, fd in list(self._open_devices.items()):
                try:
                    os.close(fd)
                except Exception:
                    pass
            self._open_devices.clear()
            self._fd_to_path.clear()
            self._reset_input_state_locked()
        self._wake()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        if self._thread is None or not self._thread.is_alive():
            for fd in (self._wake_r, self._wake_w):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            self._wake_r = self._wake_w = None

    def _find_joystick_device(self) -> Optional[str]:
        """Finds the first accessible joystick device file in /dev/input."""
        devs = self._find_all_joystick_devices()
        return devs[0] if devs else None

    def _find_all_joystick_devices(self) -> list[str]:
        """Finds all accessible joystick device files in /dev/input."""
        js_devs = sorted(glob.glob(self.JOYSTICK_GLOB))
        accessible = []
        for dev in js_devs:
            try:
                if os.access(dev, os.R_OK):
                    accessible.append(dev)
            except Exception:
                pass
        return accessible

    def _get_device_name(self, fd: int) -> str:
        """Queries the joystick device name using Linux ioctl JSIOCGNAME if available."""
        try:
            import fcntl
            buf = bytearray(128)
            # JSIOCGNAME(128) = 0x80806a13
            fcntl.ioctl(fd, 0x80806a13, buf)
            return buf.split(b"\x00")[0].decode("utf-8", errors="replace").strip()
        except Exception:
            return "Generic Gamepad"

    def _refresh_devices(self):
        """Opens newly connected joystick devices and purges stale ones."""
        accessible_list = self._find_all_joystick_devices()
        accessible_set = set(accessible_list)

        with self._device_lock:
            if not self._active:
                # The window lost focus while we were looking; keep every pad closed.
                return
            # Close and remove devices no longer accessible
            for dev_path in list(self._open_devices.keys()):
                if dev_path not in accessible_set:
                    self._close_device_locked(dev_path)

            # Open any new accessible devices in deterministic order
            for dev_path in accessible_list:
                if dev_path not in self._open_devices:
                    try:
                        fd = os.open(dev_path, os.O_RDONLY | os.O_NONBLOCK)
                        dev_name = self._get_device_name(fd)
                        self._open_devices[dev_path] = fd
                        self._fd_to_path[fd] = dev_path
                        logger.info(f"Connected to gamepad device: {dev_path} ({dev_name})")
                    except Exception as e:
                        logger.debug(f"Could not open {dev_path}: {e}")

    def _close_device(self, dev_path: str):
        """Safely closes an open joystick device."""
        with self._device_lock:
            self._close_device_locked(dev_path)

    def _close_device_locked(self, dev_path: str):
        fd = self._open_devices.pop(dev_path, None)
        # A direction held on a pad that drops (Bluetooth, suspend) must not
        # keep repeating with nothing left to release it.
        for key in [k for k in self._axis_values if k[0] == dev_path]:
            del self._axis_values[key]
        self._held_direction = None
        self._held_scroll = None
        if fd is not None:
            self._fd_to_path.pop(fd, None)
            try:
                os.close(fd)
            except Exception:
                pass
            logger.info(f"Disconnected gamepad device: {dev_path}")

    def _emit(self, action: str, dev_path: Optional[str] = None):
        """Dispatches an action to the registered callback with cross-device debouncing."""
        if not self.action_callback or not action:
            return
        if not self._active:
            # Input read just before the window lost focus is dropped too.
            return

        now = time.time()
        # Debounce the same press mirrored by a second device within 40ms. Two
        # quick presses on one pad are both real and are kept.
        if (
            dev_path is not None
            and self._last_emitted_dev is not None
            and dev_path != self._last_emitted_dev
            and action == self._last_emitted_action
            and (now - self._last_emitted_time) < 0.04
        ):
            return

        self._last_emitted_action = action
        self._last_emitted_dev = dev_path
        self._last_emitted_time = now

        try:
            self.action_callback(action)
        except Exception as e:
            logger.error(f"Error in gamepad action callback: {e}")

    def _wait_timeout(self, now: float, last_scan: float) -> Optional[float]:
        """How long select() may sleep: until the next repeat or hot-plug scan.

        None means "until woken" (inactive: nothing to scan or repeat).
        """
        if not self._active:
            return None
        deadline = last_scan + HOTPLUG_INTERVAL
        if self._held_direction:
            repeat_at = max(self._held_since + REPEAT_DELAY, self._last_repeat + REPEAT_INTERVAL)
            deadline = min(deadline, repeat_at)
        if self._held_scroll:
            repeat_at = max(self._scroll_since + REPEAT_DELAY, self._scroll_last + SCROLL_REPEAT_INTERVAL)
            deadline = min(deadline, repeat_at)
        return max(0.0, deadline - now)

    def _read_device_events(self, fd: int, dev_path: str) -> list[tuple[int, int, int]]:
        """Reads pending events from one pad; closes it on EOF or a read error.

        Runs under the device lock and re-checks the fd still belongs to the
        pad, so a descriptor closed by set_active() (and maybe reused by
        another open file) is never read.
        """
        events: list[tuple[int, int, int]] = []
        with self._device_lock:
            if self._fd_to_path.get(fd) != dev_path:
                return events
            try:
                raw_data = os.read(fd, JS_EVENT_SIZE * 16)
            except BlockingIOError:
                return events
            except OSError as e:
                logger.debug(f"Device read error on {dev_path}: {e}")
                self._close_device_locked(dev_path)
                return events
            if not raw_data:
                self._close_device_locked(dev_path)
                return events
        for i in range(0, len(raw_data), JS_EVENT_SIZE):
            chunk = raw_data[i:i + JS_EVENT_SIZE]
            if len(chunk) < JS_EVENT_SIZE:
                break
            _, val, event_type, number = struct.unpack(JS_EVENT_FORMAT, chunk)
            events.append((val, event_type, number))
        return events

    def _run_loop(self):
        """Event loop for every open pad.

        Sleeps in select() until a pad sends input, a held direction is due to
        repeat, the next hot-plug scan is due, or set_active()/stop() writes to
        the wake pipe. While inactive no pad is open and nothing is scanned.
        """
        last_scan: Optional[float] = None

        while self._running:
            now = time.time()
            if self._active and (
                self._rescan_now or last_scan is None or now - last_scan >= HOTPLUG_INTERVAL
            ):
                self._rescan_now = False
                last_scan = now
                self._refresh_devices()

            self._process_repeat()

            with self._device_lock:
                fd_to_path_snapshot = dict(self._fd_to_path)
            if not self._running:
                break

            wait_fds = list(fd_to_path_snapshot.keys())
            wake_r = self._wake_r
            if wake_r is not None:
                wait_fds.append(wake_r)
            timeout = self._wait_timeout(time.time(), last_scan if last_scan is not None else now)

            if not wait_fds:
                # No wake pipe and no pad: fall back to a plain sleep.
                time.sleep(HOTPLUG_INTERVAL if timeout is None else min(timeout, HOTPLUG_INTERVAL))
                continue

            try:
                readable, _, _ = select.select(wait_fds, [], [], timeout)
            except (OSError, ValueError) as e:
                # A pad closed by set_active() while select() waited on it.
                logger.debug(f"Gamepad select error: {e}")
                time.sleep(0.05)
                continue

            for fd in readable:
                if fd == wake_r:
                    self._drain_wake()
                    continue
                dev_path = fd_to_path_snapshot.get(fd)
                if not dev_path or not self._running:
                    continue
                for val, event_type, number in self._read_device_events(fd, dev_path):
                    self._handle_raw_event(val, event_type, number, dev_path=dev_path)

    def _scroll_direction(self) -> Optional[str]:
        """Scroll action implied by the right stick and triggers of any open pad."""
        up = down = False
        for (_dev, axis), val in self._axis_values.items():
            if axis == 2 and val > AXIS_DEADZONE:
                up = True
            elif axis == 5 and val > AXIS_DEADZONE:
                down = True
            elif axis == 4:
                if val < -AXIS_DEADZONE:
                    up = True
                elif val > AXIS_DEADZONE:
                    down = True
        if up and not down:
            return ACTION_SCROLL_UP
        if down and not up:
            return ACTION_SCROLL_DOWN
        return None

    def _set_held_scroll(self, direction: Optional[str]):
        if self._held_scroll != direction:
            self._held_scroll = direction
            if direction:
                self._scroll_since = time.time()
                self._scroll_last = self._scroll_since
                self._emit(direction)

    def _process_repeat(self):
        """Emits repeated directional actions when D-pad or stick is held."""
        now = time.time()
        if self._held_direction:
            if now - self._held_since >= REPEAT_DELAY:
                if now - self._last_repeat >= REPEAT_INTERVAL:
                    self._last_repeat = now
                    self._emit(self._held_direction)
        if self._held_scroll:
            if now - self._scroll_since >= REPEAT_DELAY:
                if now - self._scroll_last >= SCROLL_REPEAT_INTERVAL:
                    self._scroll_last = now
                    self._emit(self._held_scroll)

    def _set_held_direction(self, direction: Optional[str]):
        if self._held_direction != direction:
            self._held_direction = direction
            if direction:
                self._held_since = time.time()
                self._last_repeat = self._held_since
                self._emit(direction)

    def _handle_raw_event(self, val: int, event_type: int, number: int, dev_path: str = "default"):
        """Parses raw Linux joystick events into high-level gamepad actions."""
        if not self._active:
            # Read just before the window lost focus; must not leave a held direction.
            return
        # Ignore initial configuration snapshot events
        if event_type & JS_EVENT_INIT:
            if event_type & ~JS_EVENT_INIT == JS_EVENT_AXIS:
                self._axis_values[(dev_path, number)] = val
            return

        if event_type == JS_EVENT_BUTTON:
            # Button press (val == 1)
            if val == 1:
                button_action = {
                    0: ACTION_SELECT,        # A (South)
                    1: ACTION_BACK,          # B (East)
                    2: ACTION_QUICK_ACTION,  # X (West)
                    3: ACTION_SEARCH,        # Y (North)
                    4: ACTION_PREV_TAB,      # L1
                    5: ACTION_NEXT_TAB,      # R1
                    7: ACTION_SCAN,          # Start / menu
                }.get(number)
                if button_action:
                    self._emit(button_action, dev_path)
                # Support digital D-pad buttons (common on some pads/drivers)
                elif number in (11, 13):  # D-Pad Up
                    self._set_held_direction(ACTION_UP)
                elif number in (12, 14):  # D-Pad Down
                    self._set_held_direction(ACTION_DOWN)
                elif number in (15,):      # D-Pad Left
                    self._set_held_direction(ACTION_LEFT)
                elif number in (16,):      # D-Pad Right
                    self._set_held_direction(ACTION_RIGHT)
            elif val == 0:
                # Button release for D-pad buttons
                if number in (11, 12, 13, 14, 15, 16):
                    self._set_held_direction(None)

        elif event_type == JS_EVENT_AXIS:
            self._axis_values[(dev_path, number)] = val

            # Left Stick X (Axis 0) or D-Pad X (Axis 6)
            if number in (0, 6):
                if val < -AXIS_DEADZONE:
                    self._set_held_direction(ACTION_LEFT)
                elif val > AXIS_DEADZONE:
                    self._set_held_direction(ACTION_RIGHT)
                else:
                    # Check if vertical axis is still pressed before clearing
                    vert_val = self._axis_values.get((dev_path, 1 if number == 0 else 7), 0)
                    if vert_val < -AXIS_DEADZONE:
                        self._set_held_direction(ACTION_UP)
                    elif vert_val > AXIS_DEADZONE:
                        self._set_held_direction(ACTION_DOWN)
                    else:
                        self._set_held_direction(None)

            # Left Stick Y (Axis 1) or D-Pad Y (Axis 7)
            elif number in (1, 7):
                if val < -AXIS_DEADZONE:
                    self._set_held_direction(ACTION_UP)
                elif val > AXIS_DEADZONE:
                    self._set_held_direction(ACTION_DOWN)
                else:
                    horiz_val = self._axis_values.get((dev_path, 0 if number == 1 else 6), 0)
                    if horiz_val < -AXIS_DEADZONE:
                        self._set_held_direction(ACTION_LEFT)
                    elif horiz_val > AXIS_DEADZONE:
                        self._set_held_direction(ACTION_RIGHT)
                    else:
                        self._set_held_direction(None)

            # Right Stick Y (Axis 4) / Triggers (Axis 2 = L2, 5 = R2): page scroll,
            # repeated while held.
            elif number in (2, 4, 5):
                self._set_held_scroll(self._scroll_direction())
