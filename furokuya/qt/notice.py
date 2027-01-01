"""A yellow line above the bar at the bottom, with a button for what to do about it."""

from __future__ import annotations

from typing import Any, Callable, Tuple

from PySide6.QtCore import Property, QObject, Signal, Slot

from .errors import call as run_call
from .status import split


class Notice(QObject):
    """One of the lines below the page. It stays until ``hide``."""

    changed = Signal()

    def __init__(self, parent: Any) -> None:
        super().__init__(parent)
        self._shown = False
        self._lead, self._rest, self._action = "", "", ""
        self._press: Callable[[], Any] = self.hide

    @property
    def is_shown(self) -> bool:
        return self._shown

    def say(self, text: str, action: Tuple[str, Callable[[], Any]]) -> None:
        self._lead, self._rest = split(text)
        self._action, self._press = action
        self._shown = True
        self.changed.emit()

    def hide(self) -> None:
        if self._shown:
            self._shown = False
            self._lead, self._rest, self._action = "", "", ""
            self.changed.emit()

    @Slot()
    def press(self) -> None:
        run_call(self._press)

    @Property(str, notify=changed)
    def lead(self) -> str:
        return self._lead

    @Property(str, notify=changed)
    def rest(self) -> str:
        return self._rest

    @Property(str, notify=changed)
    def action(self) -> str:
        return self._action
