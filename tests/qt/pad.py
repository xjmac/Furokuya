"""A controller that presses its buttons as the real one does, and never goes on without a focus."""

import threading
import time
from collections import deque

from PySide6.QtCore import QPointF

from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT, ACTION_SELECT, ACTION_UP
from furokuya.qt.dialogs import open_overlays
from tests.qt.helpers import wait_until

MOVES = (ACTION_DOWN, ACTION_RIGHT, ACTION_UP, ACTION_LEFT)


class Pad:
    """Only what a person with a controller has: its buttons, and what the window shows."""

    def __init__(self, window):
        self.window, self.host = window, window.host
        self.host._input.app_focused = True
        self.way = []

    # -- what is there

    def top(self):
        """The page or dialog that gets the presses, or nothing when it is the library, a game or Settings itself."""
        overlays = open_overlays(self.host)
        return overlays[-1] if overlays else self.host._settings_page

    def words(self):
        """What A does here, as the bar at the bottom says."""
        top = self.top()
        if hasattr(top, "options"):
            return top.options[top.focus_index][0]
        pairs = top._hints() if top is not None else self.host.shell._hint_rows
        return next((words for button, words in pairs if button == "A"), "")

    def at(self):
        """The name of what has the focus."""
        top = self.top()
        if top is None:
            return self.host.input.focusItem
        if hasattr(top, "options"):
            return f"dialogButton{top.focus_index}" if top.options else ""
        item = top.focused()
        return item.key if item is not None else ""

    def sees(self):
        """The name, the text and what A does for what has the focus, once it is there and in sight."""
        try:
            wait_until(self._in_sight, 10)
        except AssertionError:
            raise AssertionError(f"{self.at()!r} has the focus and is not in sight after {self.way}") from None
        top = self.top()
        item = top.focused() if top is not None and not hasattr(top, "options") else None
        return self.at(), item.name if item is not None else "", self.words()

    def _in_sight(self):
        name = self.at()
        item = self._item(name, self.window.window.contentItem()) if name else None
        if item is None:
            return False
        place, room = item.mapToScene(QPointF(0, 0)), self.window.window
        beside = place.x() < -1 or place.x() + item.width() > room.width() + 1
        return not beside and place.y() + item.height() > 0 and place.y() < room.height()

    def _item(self, name, within):
        if within.objectName() in (name, name + "Input", name.removeprefix("game ")):
            return within
        for child in within.childItems():
            found = self._item(name, child) if child.isVisible() else None
            if found is not None:
                return found
        return None

    # -- what a person does

    def press(self, *actions):
        for action in actions:
            self.way.append(action)
            self._waits()
            heard = threading.Event()

            def listener(action=action, heard=heard):
                self.host.controller_manager.action_callback(action)
                self.host.run_on_main_thread(heard.set)

            thread = threading.Thread(target=listener)
            thread.start()
            thread.join()
            wait_until(heard.is_set)
        return self

    def _waits(self):
        """A button or a question that has just come takes no press for a moment."""
        page = self.host._game_page and self.host.game_page
        if not page or self.top() is not None:
            return
        until = max([getattr(page._question, "_waits_until", 0), *page._ready_at.values()])
        wait_until(lambda: time.monotonic() >= until)

    def go(self, wanted, most=60):
        """Find a control with the cross alone: by its name, its text, or what A does there."""
        known, pressed = {}, 0
        here = self.sees()
        while not self._is(here, wanted):
            route = self._next(known, here)
            assert route and pressed < most, f"{wanted!r} was not found. Seen: {sorted(known)}"
            for action in route:
                before = here
                self.press(action)
                here = self.sees()
                known.setdefault(before, {})[action] = here
                pressed += 1
                if self._is(here, wanted):
                    break
        return self

    def choose(self, wanted):
        return self.go(wanted).press(ACTION_SELECT)

    def reads(self, title):
        """Wait for a page or a dialog with this title. It can take a while, for example while a folder is looked at."""
        try:
            wait_until(lambda: getattr(self.top(), "title", "") == title, 10)
        except AssertionError:
            raise AssertionError(f"{getattr(self.top(), 'title', '')!r} came, not {title!r}, after {self.way}") from None
        self.sees()
        return self

    def back_to_the_library(self, most=6):
        """Back always leads out."""
        for _press in range(most):
            if self.in_the_library():
                break
            self.press(ACTION_BACK)
        wait_until(self.in_the_library)
        self.sees()
        return self

    def in_the_library(self):
        return self.top() is None and self.host._game_page is None

    @staticmethod
    def _is(here, wanted):
        return wanted in here

    @staticmethod
    def _next(known, here):
        """The shortest way from here to a press that was not tried yet."""
        ways, seen = deque([(here, ())]), {here}
        while ways:
            place, way = ways.popleft()
            for action in MOVES:
                leads = known.get(place, {}).get(action)
                if leads is None:
                    return (*way, action)
                if leads not in seen:
                    seen.add(leads)
                    ways.append((leads, (*way, action)))
        return None
