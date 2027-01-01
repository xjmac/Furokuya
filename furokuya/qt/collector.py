"""Python's garbage collector, kept on the thread of the window.

Python looks for unused objects in whatever thread happens to be making new ones. When it finds something that
belongs to Qt there, Qt takes a lock and then waits for Python, while the window may hold Python and wait for
that lock: Furokuya would stand still for good. So Python's own collector is off, and the window runs it.

While nothing happens it looks less and less often, so that a handheld can sleep between two presses of a button.
"""

from __future__ import annotations

import gc
import time
from typing import Any

from PySide6.QtCore import QObject, QTimer, Slot

_EVERY_MS = 100  # so that little comes together: a look through 50,000 new objects takes a few milliseconds
_IDLE_MS = 6400  # when nothing was made for a while
_FULL_S = 60.0  # between two looks at everything


class Collector(QObject):
    """Does at each turn of its timer what Python would have done by itself."""

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._full_at = time.monotonic() + _FULL_S
        self._timer = QTimer(self)
        self._timer.setInterval(_EVERY_MS)
        self._timer.timeout.connect(self._turn)

    def start(self) -> None:
        gc.disable()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        gc.enable()

    @Slot()
    def wake(self) -> None:
        """The window draws, so something happens."""
        if self._timer.interval() != _EVERY_MS:
            self._timer.setInterval(_EVERY_MS)

    @Slot()
    def _turn(self) -> None:
        if self.look():
            self.wake()
        elif self._timer.interval() < _IDLE_MS:
            self._timer.setInterval(self._timer.interval() * 2)

    def look(self) -> bool:
        """Collect the youngest objects, and the older ones when enough of them came together. False: there were few."""
        (new, young, old), limits = gc.get_count(), gc.get_threshold()
        if new <= limits[0]:
            return False
        oldest = 0
        if young > limits[1]:
            oldest = 1
            if old > limits[2] and time.monotonic() >= self._full_at:
                oldest = 2
                self._full_at = time.monotonic() + _FULL_S
        gc.collect(oldest)
        return True
