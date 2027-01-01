"""Signals that other threads send to the window."""

from __future__ import annotations

import threading
from typing import Any


class ToWindow:
    """Open while the window is there.

    Qt crashes when it deletes an object while another thread is just sending its signal. So the window closes this
    first: that waits for a signal on its way, and nothing is sent after it.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open = True

    def send(self, signal: Any, *args: Any) -> bool:
        """False when nobody is there any more."""
        with self._lock:
            if self._open:
                signal.emit(*args)
            return self._open

    def close(self) -> None:
        with self._lock:
            self._open = False
