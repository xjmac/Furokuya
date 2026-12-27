import glob
import logging
import os
import select
import struct
import threading
import time
from dataclasses import dataclass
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
ACTION_SCAN = "SCAN"              # Start / menu button

# Linux JS Event Spec: 32-bit time, 16-bit value, 8-bit type, 8-bit number
JS_EVENT_FORMAT = "IhBB"
JS_EVENT_SIZE = struct.calcsize(JS_EVENT_FORMAT)
JS_EVENT_BUTTON = 0x01
JS_EVENT_AXIS = 0x02
JS_EVENT_INIT = 0x80

# A stick counts as pushed from the first value and as let go below the second,
# so one held near the limit does not flicker.
AXIS_DEADZONE = 16000
AXIS_RELEASE = 10000
OPPOSITE = {ACTION_UP: ACTION_DOWN, ACTION_DOWN: ACTION_UP, ACTION_LEFT: ACTION_RIGHT, ACTION_RIGHT: ACTION_LEFT}

_X_AXIS = (ACTION_LEFT, ACTION_RIGHT)
_Y_AXIS = (ACTION_UP, ACTION_DOWN)
_SCROLL_AXIS = (ACTION_SCROLL_UP, ACTION_SCROLL_DOWN)
_LEFT_TRIGGER = (None, ACTION_SCROLL_UP)
_RIGHT_TRIGGER = (None, ACTION_SCROLL_DOWN)


@dataclass(frozen=True)
class PadLayout:
    """What the joystick numbers of one pad mean."""

    buttons: dict[int, str]
    # Axis number -> the actions of its negative and its positive side.
    axes: dict[int, tuple[Optional[str], str]]


# The numbers of an Xbox pad with the kernel's own driver, for a pad that cannot be asked.
GUESSED_LAYOUT = PadLayout(
    buttons={
        0: ACTION_SELECT, 1: ACTION_BACK, 2: ACTION_QUICK_ACTION, 3: ACTION_SEARCH,
        4: ACTION_PREV_TAB, 5: ACTION_NEXT_TAB, 7: ACTION_SCAN,
        11: ACTION_UP, 13: ACTION_UP, 12: ACTION_DOWN, 14: ACTION_DOWN, 15: ACTION_LEFT, 16: ACTION_RIGHT,
    },
    axes={
        0: _X_AXIS, 1: _Y_AXIS, 6: _X_AXIS, 7: _Y_AXIS,
        4: _SCROLL_AXIS, 2: _LEFT_TRIGGER, 5: _RIGHT_TRIGGER,
    },
)

# From linux/joystick.h: the kernel's code for each button and axis number.
JSIOCGAXES = 0x80016A11
JSIOCGBUTTONS = 0x80016A12
JSIOCGAXMAP = 0x80406A32  # 64 x __u8
JSIOCGBTNMAP = 0x84006A34  # 512 x __u16

# From linux/input-event-codes.h.
BTN_SOUTH, BTN_EAST, BTN_NORTH, BTN_WEST = 0x130, 0x131, 0x133, 0x134
BTN_TL, BTN_TR, BTN_TL2, BTN_TR2, BTN_START = 0x136, 0x137, 0x138, 0x139, 0x13B
BTN_DPAD_UP, BTN_DPAD_DOWN, BTN_DPAD_LEFT, BTN_DPAD_RIGHT = 0x220, 0x221, 0x222, 0x223
ABS_X, ABS_Y, ABS_Z, ABS_RX, ABS_RY, ABS_RZ, ABS_GAS, ABS_BRAKE = 0, 1, 2, 3, 4, 5, 9, 10
ABS_HAT0X, ABS_HAT0Y, ABS_HAT2X, ABS_HAT2Y = 0x10, 0x11, 0x14, 0x15

# Sony and Nintendo drivers use BTN_NORTH and BTN_WEST for the place of the button.
# The others use them for the letters X and Y of an Xbox pad, whose X is on the left.
_VENDORS_BY_PLACE = ("054c", "057e")


# What the buttons of a pad look like.
XBOX, PLAYSTATION = "xbox", "playstation"
_SONY = "054c"
# The pad that Steam makes up for a real one. It looks like an Xbox pad whatever the real one is.
_STEAM_VIRTUAL = ("28de", "11ff")
# Within this time, the same press on the pad and on Steam's copy of it is one press.
_MIRROR_TIME = 0.1


def layout_from_codes(button_codes: list[int], axis_codes: list[int], vendor: str = "") -> PadLayout:
    """The layout of a pad from the kernel codes of its buttons and axes, in joystick order."""
    if BTN_SOUTH not in button_codes:
        return GUESSED_LAYOUT  # not described as a gamepad
    by_place = vendor in _VENDORS_BY_PLACE
    actions = {
        BTN_SOUTH: ACTION_SELECT,
        BTN_EAST: ACTION_BACK,
        BTN_NORTH: ACTION_SEARCH if by_place else ACTION_QUICK_ACTION,
        BTN_WEST: ACTION_QUICK_ACTION if by_place else ACTION_SEARCH,
        BTN_TL: ACTION_PREV_TAB,
        BTN_TR: ACTION_NEXT_TAB,
        BTN_START: ACTION_SCAN,
        BTN_DPAD_UP: ACTION_UP,
        BTN_DPAD_DOWN: ACTION_DOWN,
        BTN_DPAD_LEFT: ACTION_LEFT,
        BTN_DPAD_RIGHT: ACTION_RIGHT,
    }
    sides: dict[int, tuple[Optional[str], str]] = {ABS_X: _X_AXIS, ABS_Y: _Y_AXIS}
    if BTN_DPAD_UP not in button_codes:
        # With D-pad buttons this is something else, such as the Steam Deck's left trackpad.
        sides.update({ABS_HAT0X: _X_AXIS, ABS_HAT0Y: _Y_AXIS})
    triggers = {ABS_BRAKE: _LEFT_TRIGGER, ABS_GAS: _RIGHT_TRIGGER, ABS_HAT2Y: _LEFT_TRIGGER, ABS_HAT2X: _RIGHT_TRIGGER}
    if ABS_RY in axis_codes:
        sides[ABS_RY] = _SCROLL_AXIS
        triggers.update({ABS_Z: _LEFT_TRIGGER, ABS_RZ: _RIGHT_TRIGGER})
    else:
        sides[ABS_RZ] = _SCROLL_AXIS  # the right stick is on Z and RZ
    sides.update(triggers)
    if not any(code in triggers for code in axis_codes):
        actions.update({BTN_TL2: ACTION_SCROLL_UP, BTN_TR2: ACTION_SCROLL_DOWN})
    return PadLayout(
        buttons={number: actions[code] for number, code in enumerate(button_codes) if code in actions},
        axes={number: sides[code] for number, code in enumerate(axis_codes) if code in sides},
    )


def read_layout(fd: int, dev_path: str) -> PadLayout:
    """Ask the kernel what the buttons and axes of an open pad are. ``GUESSED_LAYOUT`` when it does not say."""
    try:
        import fcntl

        count = bytearray(1)
        fcntl.ioctl(fd, JSIOCGBUTTONS, count)
        buttons = bytearray(1024)
        fcntl.ioctl(fd, JSIOCGBTNMAP, buttons)
        button_codes = list(struct.unpack("512H", buttons)[:count[0]])
        fcntl.ioctl(fd, JSIOCGAXES, count)
        axes = bytearray(64)
        fcntl.ioctl(fd, JSIOCGAXMAP, axes)
        return layout_from_codes(button_codes, list(axes[:count[0]]), _vendor(dev_path))
    except Exception as e:
        logger.debug(f"Could not read the button layout of {dev_path}: {e}")
        return GUESSED_LAYOUT


def _vendor(dev_path: str, part: str = "vendor") -> str:
    """The USB or Bluetooth vendor id of a pad, or ""."""
    try:
        with open(f"/sys/class/input/{os.path.basename(dev_path)}/device/id/{part}", encoding="ascii") as f:
            return f.read().strip().lower()
    except (OSError, ValueError):
        return ""


def read_brand(dev_path: str) -> str:
    """XBOX or PLAYSTATION, or "" for Steam's copy of a pad, which does not say."""
    vendor = _vendor(dev_path)
    if (vendor, _vendor(dev_path, "product")) == _STEAM_VIRTUAL:
        return ""
    return PLAYSTATION if vendor == _SONY else XBOX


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

    def __init__(
        self,
        action_callback: Optional[Callable[[str], None]] = None,
        connection_callback: Optional[Callable[[bool], None]] = None,
    ):
        self.action_callback = action_callback
        # Called from the listener thread when the first pad is plugged in or the last one is gone.
        self.connection_callback = connection_callback
        # Whether the last scan found a pad. Unlike ``has_device``, this stays while
        # the pads are closed because the window lost focus.
        self.pad_connected = False
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._device_lock = threading.Lock()

        # Multi-device file descriptor mappings: dev_path -> fd, fd -> dev_path
        self._open_devices: dict[str, int] = {}
        self._fd_to_path: dict[int, str] = {}

        # What the buttons and axes of each open pad are.
        self._layouts: dict[str, PadLayout] = {}

        # The pad that was used last, XBOX or PLAYSTATION. Before the first press, the one that is there.
        self.pad_brand = XBOX
        self._pad_used = False
        self._brands: dict[str, str] = {}
        # Steam's copies of pads, by what the real pad turned out to be.
        self._mirrors: dict[str, str] = {}
        self._last_press: tuple[str, str, float] = ("", "", 0.0)

        # State tracking for axis D-pad / sticks: (dev_path, axis_num) -> val
        self._axis_values: dict[tuple[str, int], int] = {}
        # What holds a direction now, oldest first: (dev_path, JS_EVENT_BUTTON or _AXIS, number)
        # -> direction. The newest one counts; the others wait until it is let go.
        self._direction_sources: dict[tuple[str, int, int], str] = {}
        self._held_direction: Optional[str] = None
        self._held_since: float = 0.0
        self._last_repeat: float = 0.0

        # Debounce tracking across multiple devices
        self._last_emitted_action: Optional[str] = None
        self._last_emitted_dev: Optional[str] = None
        self._last_emitted_time: float = 0.0
        # Right stick / trigger scroll, repeated while held.
        self._scroll_sources: dict[tuple[str, int, int], str] = {}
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
        another window (or a game started from Furokuya) never reaches Furokuya.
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
        self._direction_sources.clear()
        self._scroll_sources.clear()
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
            for wake_fd in (self._wake_r, self._wake_w):
                if wake_fd is not None:
                    try:
                        os.close(wake_fd)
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
                        layout = self._layouts[dev_path] = read_layout(fd, dev_path)
                        self._brands[dev_path] = read_brand(dev_path)
                        logger.info(
                            "Connected to gamepad device: %s (%s)%s",
                            dev_path, dev_name, ", button layout unknown" if layout is GUESSED_LAYOUT else "",
                        )
                    except Exception as e:
                        logger.debug(f"Could not open {dev_path}: {e}")
            connected = bool(self._open_devices)
            brand = self.pad_brand
            if not self._pad_used:
                brand = PLAYSTATION if PLAYSTATION in self._brands.values() else XBOX
            changed = connected != self.pad_connected or brand != self.pad_brand
            self.pad_connected, self.pad_brand = connected, brand
        if changed and self.connection_callback:
            try:
                self.connection_callback(connected)
            except Exception as e:
                logger.error(f"Error in gamepad connection callback: {e}")

    def _close_device(self, dev_path: str):
        """Safely closes an open joystick device."""
        with self._device_lock:
            self._close_device_locked(dev_path)

    def _close_device_locked(self, dev_path: str):
        fd = self._open_devices.pop(dev_path, None)
        self._layouts.pop(dev_path, None)
        self._mirrors.pop(dev_path, None)
        if self._brands.pop(dev_path, "") == PLAYSTATION and PLAYSTATION not in self._brands.values():
            self._mirrors = {path: brand for path, brand in self._mirrors.items() if brand != PLAYSTATION}
        # A direction held on a pad that drops (Bluetooth, suspend) must not
        # keep repeating with nothing left to release it.
        for key in [k for k in self._axis_values if k[0] == dev_path]:
            del self._axis_values[key]
        for sources in (self._direction_sources, self._scroll_sources):
            for source in [s for s in sources if s[0] == dev_path]:
                del sources[source]
        self._follow_sources()
        if fd is not None:
            self._fd_to_path.pop(fd, None)
            try:
                os.close(fd)
            except Exception:
                pass
            logger.info(f"Disconnected gamepad device: {dev_path}")

    def _note_press(self, dev_path: str, action: str):
        """Remember which kind of pad is in use.

        Steam hands every press on as one of its own Xbox pad. The real pad sends it too, so
        the two that press the same at the same time belong together.
        """
        now, brand = time.monotonic(), self._brands.get(dev_path, XBOX)
        other, same, then = self._last_press
        other_brand = self._brands.get(other, XBOX)
        if other != dev_path and same == action and now - then < _MIRROR_TIME and bool(brand) != bool(other_brand):
            self._mirrors[other if brand else dev_path] = brand or other_brand
        if not brand:
            waiting = PLAYSTATION in self._brands.values() and PLAYSTATION not in self._mirrors.values()
            brand = self._mirrors.get(dev_path) or (PLAYSTATION if waiting else XBOX)
        self._last_press = (dev_path, action, now)
        self._pad_used, self.pad_brand = True, brand

    def _emit(self, action: str, dev_path: Optional[str] = None):
        """Dispatches an action to the registered callback with cross-device debouncing."""
        if not self.action_callback or not action:
            return
        if not self._active:
            # Input read just before the window lost focus is dropped too.
            return

        now = time.monotonic()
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
            now = time.monotonic()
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
            timeout = self._wait_timeout(time.monotonic(), last_scan if last_scan is not None else now)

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

    @staticmethod
    def _axis_direction(sources: dict, dev_path: str, number: int, val: int, pair: tuple) -> Optional[str]:
        """The direction this axis holds at ``val``; ``pair`` names its negative and positive side."""
        direction = pair[0] if val < 0 else pair[1]
        held = sources.get((dev_path, JS_EVENT_AXIS, number))
        limit = AXIS_RELEASE if held is not None and held == direction else AXIS_DEADZONE
        return direction if abs(val) > limit else None

    def _hold(self, sources: dict, source: tuple, direction: Optional[str]):
        """Note that ``source`` holds ``direction`` now, or nothing. A new press is acted on at once."""
        if sources.get(source) == direction:
            return
        sources.pop(source, None)
        if direction is None:
            self._follow_sources()
            return
        sources[source] = direction
        if sources is self._scroll_sources:
            self._set_held_scroll(direction)
        else:
            self._set_held_direction(direction)

    def _press_dpad(self, dev_path: str, number: int, direction: str):
        buttons = {s: d for s, d in self._direction_sources.items() if s[:2] == (dev_path, JS_EVENT_BUTTON)}
        if OPPOSITE[direction] in buttons.values():
            # A D-pad cannot hold both sides: the release of the others was missed.
            for source in buttons:
                self._direction_sources.pop(source, None)
        self._hold(self._direction_sources, (dev_path, JS_EVENT_BUTTON, number), direction)

    def _follow_sources(self):
        """After a release: go on with the newest direction still held, once its repeat is due."""
        now = time.monotonic()
        direction = next(reversed(self._direction_sources.values()), None)
        if direction != self._held_direction:
            self._held_direction = direction
            self._held_since = self._last_repeat = now
        scroll = next(reversed(self._scroll_sources.values()), None)
        if scroll != self._held_scroll:
            self._held_scroll = scroll
            self._scroll_since = self._scroll_last = now

    def _set_held_scroll(self, direction: str):
        if self._held_scroll != direction:
            self._held_scroll = direction
            self._scroll_since = self._scroll_last = time.monotonic()
            self._emit(direction)

    def _process_repeat(self):
        """Emits repeated directional actions when D-pad or stick is held."""
        now = time.monotonic()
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

    def _set_held_direction(self, direction: str):
        if self._held_direction != direction:
            self._held_direction = direction
            self._held_since = self._last_repeat = time.monotonic()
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

        layout = self._layouts.get(dev_path, GUESSED_LAYOUT)
        if event_type == JS_EVENT_BUTTON:
            action = layout.buttons.get(number)
            if action and val:
                self._note_press(dev_path, action)
            if action in OPPOSITE:
                if val:
                    self._press_dpad(dev_path, number, action)
                else:
                    self._hold(self._direction_sources, (dev_path, JS_EVENT_BUTTON, number), None)
            elif action in (ACTION_SCROLL_UP, ACTION_SCROLL_DOWN):
                self._hold(self._scroll_sources, (dev_path, JS_EVENT_BUTTON, number), action if val else None)
            elif action and val == 1:
                self._emit(action, dev_path)

        elif event_type == JS_EVENT_AXIS:
            self._axis_values[(dev_path, number)] = val
            pair = layout.axes.get(number)
            if pair:
                sources = self._direction_sources if pair[1] in OPPOSITE else self._scroll_sources
                direction = self._axis_direction(sources, dev_path, number, val, pair)
                if direction and sources.get((dev_path, JS_EVENT_AXIS, number)) != direction:
                    self._note_press(dev_path, direction)
                self._hold(sources, (dev_path, JS_EVENT_AXIS, number), direction)
