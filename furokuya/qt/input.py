"""Pad, keyboard and pointer for every page.

The page lists its rows. Presses come here, including the ones the pad listener
reports from its own thread. The focus ring is drawn only after a key, the pad,
or the pointer resting on a card.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from typing import Any, Deque, Optional, Tuple, cast

from PySide6.QtCore import Property, QEvent, QObject, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication, QKeyEvent, Qt, QWheelEvent

from ..controller_manager import (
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
    GamepadControllerManager,
)
from . import outside, playing
from .column_page import ColumnPage
from .dialogs import open_overlays
from .focus import MOVES
from .navigation import (
    PAD_ECHO_S,
    PAD_FOCUS_SETTLE_MS,
    POINT_MS,
    SCROLL_STEPS,
    WHEEL_FASTEST,
    WHEEL_ROW,
    WHEEL_STEPS,
    WHEEL_WINDOW_S,
    Screen,
)
from .scroll_focus import scroll_units
from .sections import game_sections, library_sections

logger = logging.getLogger(__name__)

# The same keys as the old window. Nothing an on-screen keyboard types: no letter, digit or space.
_KEY_ACTIONS = {
    int(Qt.Key.Key_Up): ACTION_UP,
    int(Qt.Key.Key_Down): ACTION_DOWN,
    int(Qt.Key.Key_Left): ACTION_LEFT,
    int(Qt.Key.Key_Right): ACTION_RIGHT,
    int(Qt.Key.Key_Return): ACTION_SELECT,
    int(Qt.Key.Key_Enter): ACTION_SELECT,
    int(Qt.Key.Key_Escape): ACTION_BACK,
    int(Qt.Key.Key_F1): ACTION_PREV_TAB,
    int(Qt.Key.Key_F2): ACTION_NEXT_TAB,
    int(Qt.Key.Key_F3): ACTION_QUICK_ACTION,
    int(Qt.Key.Key_F4): ACTION_SEARCH,
    int(Qt.Key.Key_PageUp): ACTION_SCROLL_UP,
    int(Qt.Key.Key_PageDown): ACTION_SCROLL_DOWN,
    int(Qt.Key.Key_F5): ACTION_SCAN,
}

# Holding one of these down goes on. Every other key acts once for each press.
_REPEATED = (ACTION_UP, ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT, ACTION_SCROLL_UP, ACTION_SCROLL_DOWN)

_MENU_KEYS = {
    int(Qt.Key.Key_Up),
    int(Qt.Key.Key_Down),
    int(Qt.Key.Key_Return),
    int(Qt.Key.Key_Enter),
    int(Qt.Key.Key_Escape),
}
# What fields and areas for text are made from.
_ENTRY_CLASSES = ("QQuickTextInput", "QQuickTextEdit")


def _entry(item: Any) -> bool:
    if item is None:
        return False
    # Not item.metaObject(): PySide keeps that object after the item is gone, and gives it out
    # again for whatever comes to lie at the same address.
    if any(item.inherits(name) for name in _ENTRY_CLASSES):
        return True
    object_name = item.objectName()
    return object_name == "searchField" or object_name.endswith("Input")


def wheel_motion(event: QWheelEvent) -> Optional[Tuple[str, float]]:
    """How far this wheel event moves a list. None when it does not scroll.

    A touchpad reports ``pixelDelta`` with a scroll phase, and that distance is used as
    it is. A mouse wheel has no phase. X11 gives it a ``pixelDelta`` too, which is only
    15 px a notch or so and says nothing about how far to go. A mouse notch is ``angleDelta().y() / 120``, so eight events of 15
    travel as far as one of 120. One notch is ``SCROLL_STEPS`` units. Positive
    moves down the list. The pair is ``("pixels", distance)`` or ``("steps", units)``.
    """
    if event.phase() != Qt.ScrollPhase.NoScrollPhase:
        point = event.pixelDelta()
        if point is not None and not point.isNull() and point.y():
            return ("pixels", -float(point.y()))
    angle = event.angleDelta().y() if hasattr(event, "angleDelta") else 0
    if not angle:
        return None
    return ("steps", -(float(angle) / 120.0) * SCROLL_STEPS)


class WheelSpeed:
    """A wheel that is turned fast goes further for each notch, so a long list has an end."""

    def __init__(self) -> None:
        self._turned: Deque[Tuple[float, float]] = deque()

    def __call__(self, amount: float, now: Optional[float] = None) -> float:
        """``amount`` in units, times one for a single notch and up to ``WHEEL_FASTEST``."""
        now = time.monotonic() if now is None else now
        while self._turned and (now - self._turned[0][0] > WHEEL_WINDOW_S or self._turned[0][1] * amount < 0):
            self._turned.popleft()
        self._turned.append((now, amount))
        notches = sum(abs(part) for _when, part in self._turned) / SCROLL_STEPS
        return amount * min(WHEEL_FASTEST, 1.0 + max(0.0, notches - 1.0) * 0.5)


class _Grab(QObject):
    """Sees keys and clicks before the item under them. One per window."""

    def __init__(self, owner: "Input") -> None:
        super().__init__(owner)
        self._owner = owner

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        try:
            return self._owner.filter(watched, event)
        except Exception as exc:
            logger.error("Error executing GUI action on main thread: %s", exc, exc_info=True)
            from .errors import report

            report(exc)
            return False


class Input(QObject):
    """Where the focus is, and what the last press was made with."""

    changed = Signal()
    reveal = Signal(str)
    releaseFocus = Signal()
    scrollBy = Signal(float)

    def __init__(self, host: Any) -> None:
        super().__init__(host)
        self._host = host
        self.screen = Screen()
        self._focus_name = ""
        self._focus_item = ""
        self._shows_ring = False
        self._pad_pressed_at = float("-inf")
        self._hinted_for = ""
        self._pointed = ""
        self._wheel_speed = WheelSpeed()
        self.app_focused = True
        self.grab = _Grab(self)
        self._point_timer = QTimer(self)
        self._point_timer.setSingleShot(True)
        self._point_timer.setInterval(POINT_MS)
        self._point_timer.timeout.connect(self._select_pointed)
        self._focus_timer = QTimer(self)
        self._focus_timer.setSingleShot(True)
        self._focus_timer.setInterval(PAD_FOCUS_SETTLE_MS)
        self._focus_timer.timeout.connect(self.sync_pad)

    # -- what QML reads

    @Property(str, notify=changed)
    def focusName(self) -> str:
        return self._focus_name

    @Property(str, notify=changed)
    def focusItem(self) -> str:
        return self._focus_item

    @Property(bool, notify=changed)
    def showsRing(self) -> bool:
        return self._shows_ring

    @Property(str, notify=changed)
    def zone(self) -> str:
        return self.screen.zone

    def publish(self, *, scroll: bool, mark: bool) -> None:
        """Tell the window which control has the focus. ``scroll`` only after a move."""
        control = self.screen.focused()
        self._focus_name = control.name if control is not None else ""
        self._focus_item = str(control.widget) if control is not None and control.widget else ""
        if mark and control is not None:
            self._shows_ring = True
        library = getattr(self._host, "_library", None)
        if library is not None:
            library.note_focus()
        self._host.shell.set_zone(self.screen.zone)
        self.changed.emit()
        if scroll and self._focus_item:
            self.reveal.emit(self._focus_item)
        self._leave_field_if_moved()

    # -- pad

    def start_pad(self) -> None:
        """Listen for pads. The callbacks arrive on the listener's thread."""
        host = self._host
        try:
            host.controller_manager = GamepadControllerManager(
                action_callback=lambda act: host.run_on_main_thread(host._handle_pad_action, act),
                connection_callback=lambda connected: host.run_on_main_thread(host._pad_came_or_went, connected),
            )
            host.controller_manager.start()
        except Exception as exc:
            logger.warning("Could not initialize GamepadControllerManager: %s", exc)
            host.controller_manager = None
        host.after(500, host._ensure_game_mode_focus)
        host.after(900, self.schedule_pad_sync)

    def came_or_went(self, connected: bool) -> None:
        if not connected:
            self._host._pad_in_hand = False
        self._refresh_device()

    def took(self, pad: bool) -> None:
        """A press on the pad, or on the keyboard or the mouse.

        A key or a click just after a pad press does not switch the hints: Steam Input
        sends that echo for the same press. The opening screen goes first, so a press
        never waits for the scan, and an echo still dismisses it.
        """
        opening = getattr(self._host, "opening", None)
        if opening is not None:
            opening.close()
        if pad:
            self._pad_pressed_at = time.monotonic()
        elif time.monotonic() - self._pad_pressed_at < PAD_ECHO_S:
            return
        self._host._pad_in_hand = pad
        self._refresh_device()

    def _refresh_device(self) -> None:
        held = self._host.held()
        if held == self._hinted_for:
            return
        self._hinted_for = held
        self._host.refresh_hints()

    def schedule_pad_sync(self) -> None:
        self._focus_timer.start()

    @Slot()
    def on_window_active(self) -> None:
        """FocusIn and FocusOut come as a pair when focus only moved inside the window."""
        self.schedule_pad_sync()

    @Slot()
    def sync_pad(self) -> None:
        """Open the pads when this window has the focus, and close them when it does not."""
        if self._host.closed:
            return
        window = self._host._window
        focused = bool(window is not None and window.isActive())
        self.app_focused = focused
        if focused:
            outside.check(self._host)
            playing.look_now(self._host)  # back from a game, most likely
        manager = getattr(self._host, "controller_manager", None)
        if manager is None:
            return
        try:
            manager.set_active(focused)
        except Exception as exc:
            logger.warning("Could not switch gamepad input: %s", exc)

    # -- keys and the pointer

    def filter(self, watched: QObject, event: QEvent) -> bool:
        if self._host.closed or not self._for_us(watched):
            return False
        kind = event.type()
        if kind == QEvent.Type.KeyPress:
            return self._key(event)
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.TouchBegin):
            self.took(False)
            return False
        if kind == QEvent.Type.Wheel:
            return self._wheel(cast(QWheelEvent, event))
        if kind == QEvent.Type.DevicePixelRatioChange:
            self._host.shell.note_pixel_ratio(self._host._window.devicePixelRatio())
        return False

    def _for_us(self, watched: QObject) -> bool:
        """The window hears everything first. What it then gives to an item comes by here again and is not looked at twice."""
        return self._host._window is not None and watched is self._host._window

    def _key(self, event: QEvent) -> bool:
        if not isinstance(event, QKeyEvent):
            return False
        opening = getattr(self._host, "opening", None)
        if opening is not None:
            opening.close()
        key = int(event.key())
        shell = self._host.shell
        if shell.sortOpen:
            self.took(False)
            # The list is a real menu for the keys. Everything else is swallowed, as a grabbed menu did.
            return key not in _MENU_KEYS
        if self._in_entry():
            return self._key_in_entry(event, key)
        action = self._action_for(event, key)
        self.took(False)
        if action is None:
            # The on-screen keyboard types into the window when no field has the cursor.
            # A letter, a digit, space or Backspace must not press whatever Qt has focused.
            return self._os_keyboard_key(event, key)
        if event.isAutoRepeat() and action not in _REPEATED:
            return True  # a key that is held down must not answer the question its own press opened
        self._host.handleAction(action)
        return True

    def _os_keyboard_key(self, event: QKeyEvent, key: int) -> bool:
        """True when the key is swallowed. A control that takes keyboard focus keeps it."""
        modifiers = event.modifiers()
        if modifiers & (
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier
        ):
            return False
        if key in (int(Qt.Key.Key_Tab), int(Qt.Key.Key_Backtab)):
            return False
        typed = key in (int(Qt.Key.Key_Space), int(Qt.Key.Key_Backspace))
        if int(Qt.Key.Key_A) <= key <= int(Qt.Key.Key_Z) or int(Qt.Key.Key_0) <= key <= int(Qt.Key.Key_9):
            typed = True
        text = event.text()
        if text and len(text) == 1 and text.isprintable():
            typed = True
        if not typed:
            return False
        window = self._host._window
        item = window.activeFocusItem() if window is not None else None
        policy = int(item.focusPolicy()) if item is not None and hasattr(item, "focusPolicy") else 0
        # The clear button of a field is one of these. Navigation buttons are not.
        if policy & int(Qt.FocusPolicy.TabFocus):
            return False
        return True

    def _in_entry(self) -> bool:
        window = self._host._window
        if window is None:
            return False
        return _entry(window.activeFocusItem())

    def _key_in_entry(self, event: QKeyEvent, key: int) -> bool:
        """An entry keeps typed characters. Escape, Enter and the vertical arrows leave it."""
        text = event.text()
        modifiers = event.modifiers()
        typing = (bool(text) and len(text) == 1) or key in (int(Qt.Key.Key_Space), int(Qt.Key.Key_Backspace))
        if modifiers & (
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier
        ):
            typing = False
        if typing or key in (int(Qt.Key.Key_Left), int(Qt.Key.Key_Right)):
            self.took(False)
            return False
        self.took(False)
        page = self._page_on_top()
        if page is not None:
            # The page knows which field comes next, so it decides what the key does and when the cursor goes.
            if key in _KEY_ACTIONS:
                self._host.handleAction(_KEY_ACTIONS[key])
                return True
            return False
        if key == int(Qt.Key.Key_Escape):
            # Leave the field, then Back. Back clears a search before it leaves the header.
            self._host.shell.hide_keyboard()
            self.releaseFocus.emit()
            self._host.handleAction(ACTION_BACK)
            return True
        if key in (int(Qt.Key.Key_Return), int(Qt.Key.Key_Enter)):
            self._host.shell.submitSearch()
            self.screen.zone = "LIBRARY"
            self.publish(scroll=False, mark=True)
            return True
        if key in (int(Qt.Key.Key_Up), int(Qt.Key.Key_Down)):
            self._host.shell.hide_keyboard()
            self.releaseFocus.emit()
            self._host.handleAction(_KEY_ACTIONS[key])
            return True
        return False

    def _action_for(self, event: QKeyEvent, key: int) -> Optional[str]:
        modifiers = event.modifiers()
        if key == int(Qt.Key.Key_F) and modifiers & Qt.KeyboardModifier.ControlModifier:
            if not modifiers & (Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier):
                return ACTION_SEARCH
        return _KEY_ACTIONS.get(key)

    def _wheel(self, event: QWheelEvent) -> bool:
        motion = wheel_motion(event)
        if motion is None:
            return False
        self.took(False)
        kind, amount = motion
        # What is in front scrolls, and never the library that is hidden under it.
        if self._modal() or self._host._settings_page is not None:
            self._apply_wheel(kind, amount)
            return True
        if self._host._game_page is not None:
            self._apply_wheel(kind, amount)
            return True
        if not self._over_library(event):
            return False
        self._apply_wheel(kind, amount)
        return True

    def _apply_wheel(self, kind: str, amount: float) -> None:
        if kind == "pixels":
            self.scroll_pixels(amount)
            return
        amount = self._wheel_speed(amount)
        host = self._host
        if self._modal() or host._settings_page is not None or host._game_page is not None:
            self.scroll_steps(amount)
            return
        # Under the large picture only a part of the window is left for the covers, so a tenth of it is little.
        notch = max(scroll_units(self._host.pages.library_view_height, WHEEL_STEPS), WHEEL_ROW * self._host.library.cellHeight)
        self.scrollBy.emit(notch * amount / SCROLL_STEPS)

    def _over_library(self, event: QWheelEvent) -> bool:
        """The wheel scrolls the library only while the pointer is over that list."""
        window = self._host._window
        if window is None:
            return False
        flick = window.findChild(QObject, "libraryContent")
        if flick is None or not getattr(flick, "isVisible", lambda: False)():
            return False
        local = flick.mapFromScene(event.position())
        return 0 <= local.x() < flick.width() and 0 <= local.y() < flick.height()

    @Slot(str)
    @Slot(str, bool)
    def pointAt(self, name: str, passing: bool = True) -> None:
        """The pointer moves over a card.

        ``passing``: it may be on the way to the button of the selected game, so the card is selected only when the
        pointer stays on it. Otherwise it is selected at once.
        """
        if not name:
            return
        if name != self._pointed:
            self._pointed = name
            self._point_timer.start()
        if not passing:
            self._point_timer.stop()
            self._select_pointed()

    @Slot()
    def _select_pointed(self) -> None:
        name = self._pointed
        self._pointed = ""
        if not name or self._modal() or self._in_entry():
            return
        focused = self.screen.focused()
        if focused is not None and focused.widget == name and self.screen.zone == "LIBRARY":
            return
        self._load()
        control = self.screen.control_named(name)
        if control is None or not control.point:
            return
        if not self.screen.focus_on(control.name):
            return
        self.publish(scroll=False, mark=True)

    # -- actions

    def dispatch(self, action: str) -> None:
        """One press, after a dialog and an open sort list have had their chance."""
        host = self._host
        self._follow_view()
        if action == ACTION_SCAN:
            host.manual_scan()
            return
        if host._settings_page is not None:
            host._settings_page.on_action(action)
            return
        if host._game_page is not None:
            self._on_game(action)
            return
        self._on_library(action)

    def _on_library(self, action: str) -> None:
        host = self._host
        shell = host.shell
        if action in (ACTION_PREV_TAB, ACTION_NEXT_TAB, ACTION_SEARCH):
            if not shell.libraryBar:
                logger.debug("Ignored %s: the library header is not shown", action)
                return
            if action == ACTION_SEARCH:
                shell.focusSearch()
            else:
                shell.cycle_filter(-1 if action == ACTION_PREV_TAB else 1)
                self._load()
                self.screen.focus_on(f"filter {shell.filter}")
                self.publish(scroll=False, mark=True)
            return
        if action in (ACTION_SCROLL_UP, ACTION_SCROLL_DOWN):
            self.scroll_steps(-SCROLL_STEPS if action == ACTION_SCROLL_UP else SCROLL_STEPS)
            return
        self._load()
        if action in MOVES:
            how = self.screen.move(action)
            self.publish(scroll=how == "moved", mark=True)
            return
        if action == ACTION_BACK:
            self._leave_library()
            return
        if action == ACTION_SELECT:
            self.screen.select()
            self._load()
            self.publish(scroll=False, mark=True)
            return
        if action == ACTION_QUICK_ACTION:
            # X on a card. The header and an empty library have nothing for it.
            if self.screen.zone == "LIBRARY" and not host._empty_folder and host._library.shown.rowCount():
                host._library.run_primary()
            return
        self.publish(scroll=False, mark=False)

    def notice_gone(self) -> None:
        """The focus was in the lines at the bottom, and one of them has changed."""
        self._load()
        if all(section.zone != "NOTICE" or not section.shown for section in self.screen.sections):
            self.screen.zone = "LIBRARY"
        self.publish(scroll=False, mark=False)

    def _leave_library(self) -> None:
        """B clears a search first. The next one returns to the games, and does not scroll."""
        host = self._host
        section = self.screen.section_for()
        zone = section.zone if section is not None else self.screen.zone
        first_run = zone == "LIBRARY" and host._empty_folder
        if host.shell.searchText and zone != "NOTICE" and not first_run:
            host.shell.setSearchText("")
            self._load()
            self.publish(scroll=False, mark=True)
            return
        self.screen.zone = "LIBRARY"
        self.publish(scroll=False, mark=True)

    def _on_game(self, action: str) -> None:
        host = self._host
        if action in (ACTION_PREV_TAB, ACTION_NEXT_TAB):
            host.show_game_part(-1 if action == ACTION_PREV_TAB else 1)
            return
        if action == ACTION_SEARCH:
            return
        if action in (ACTION_SCROLL_UP, ACTION_SCROLL_DOWN):
            self.scroll_steps(-SCROLL_STEPS if action == ACTION_SCROLL_UP else SCROLL_STEPS)
            return
        page = host._game_page
        if page.on_action(action):
            self._load()
            self.publish(scroll=True, mark=True)
        elif action == ACTION_SELECT:
            page.press_focused()
            self._follow_view()
            self._load()
            self.publish(scroll=False, mark=True)

    def _load(self) -> None:
        host = self._host
        if host._settings_page is not None:
            self.screen.sections = []
        elif host._game_page is not None:
            self.screen.sections = game_sections(host)
        else:
            self.screen.sections = library_sections(host)

    def _follow_view(self) -> None:
        """A page that closed must not keep the focus in a zone that is no longer there."""
        host = self._host
        if host._settings_page is not None:
            self.screen.zone = "SETTINGS"
            return
        if host._game_page is not None:
            if self.screen.zone not in ("DETAIL", "CONFIRM"):
                self.screen.zone = "DETAIL"
            return
        if self.screen.zone not in ("LIBRARY", "HEADER", "NOTICE", "LIBRARIES"):
            self.screen.zone = "LIBRARY"

    def _page_on_top(self) -> Any:
        """The page with a column that is in front of everything, or None."""
        overlays = open_overlays(self._host)
        if not overlays:
            return self._host._settings_page
        return overlays[-1] if isinstance(overlays[-1], ColumnPage) else None

    def _modal(self) -> bool:
        return bool(getattr(self._host, "_modal_controller_stack", None))

    def _leave_field_if_moved(self) -> None:
        control = self.screen.focused()
        widget = control.widget if control is not None else ""
        if widget == "searchField":
            return
        if not self._in_entry():
            return
        self._host.shell.hide_keyboard()
        self.releaseFocus.emit()

    def scroll_steps(self, steps: float) -> None:
        """Move the list that is on screen. One unit is a tenth of that list, not of the window."""
        self._scroll_by(steps, pixels=False)

    def scroll_pixels(self, pixels: float) -> None:
        """Move by a pixel distance from a high-resolution wheel."""
        self._scroll_by(pixels, pixels=True)

    def _scroll_by(self, amount: float, *, pixels: bool) -> None:
        host = self._host
        page = self._page_on_top()
        if page is not None:
            if pixels:
                page.scroll_pixels(amount)
            else:
                page.scroll_by(amount)
            return
        dialog = host.dialogs.top() if host.dialogs is not None else None
        if dialog is not None and hasattr(dialog, "scroll_by"):
            view = float(getattr(dialog, "view_height", 0) or 0)
            dialog.scroll_by(self._as_steps(amount, pixels, view))
            return
        if host._game_page is not None:
            page = host._game_page
            page.scrollBy.emit(amount if pixels else scroll_units(page.view.value("viewHeight"), amount))
            return
        if pixels:
            self.scrollBy.emit(amount)
            return
        self.scrollBy.emit(scroll_units(host.pages.library_view_height, amount))

    @staticmethod
    def _as_steps(amount: float, pixels: bool, view: float) -> float:
        """Turn a pixel distance into the units ``scroll_by`` already uses."""
        if not pixels:
            return amount
        if view <= 1:
            return 0.0
        return amount / (view / 10.0)

    def install(self, window: Any) -> None:
        application = QGuiApplication.instance()
        if application is not None:
            application.installEventFilter(self.grab)
        if hasattr(window, "activeChanged"):
            window.activeChanged.connect(self.on_window_active)

    def remove(self) -> None:
        application = QGuiApplication.instance()
        if application is not None:
            application.removeEventFilter(self.grab)
        self._point_timer.stop()
        self._focus_timer.stop()
