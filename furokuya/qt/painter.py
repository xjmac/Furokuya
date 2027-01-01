"""Draws one picture after another away from the window. Only the last one that was asked for is shown."""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional, Tuple

from PIL import Image
from PySide6.QtCore import QObject, Qt, Signal, Slot

from .provider import as_qimage
from .to_window import ToWindow

logger = logging.getLogger(__name__)


class Painter(QObject):
    """``on_done`` gets the key and Qt's picture, on the window's thread. A picture that cannot be drawn is None."""

    _done = Signal(object, object)

    def __init__(self, parent: QObject, to_window: ToWindow, on_done: Callable[[Any, Any], None]) -> None:
        super().__init__(parent)
        self._to_window = to_window
        self._on_done = on_done
        self._lock = threading.Lock()
        self._next: Optional[Tuple[Any, Callable[[], Image.Image]]] = None
        self._wanted: Any = None
        self._working = False
        self._done.connect(self._arrived, Qt.ConnectionType.QueuedConnection)

    def ask(self, key: Any, make: Callable[[], Image.Image]) -> None:
        self._wanted = key
        with self._lock:
            self._next = (key, make)
            if self._working:
                return
            self._working = True
        threading.Thread(target=self._work, name="FurokuyaPainter", daemon=True).start()

    def forget(self) -> None:
        """Nothing is wanted any more."""
        self._wanted = None
        with self._lock:
            self._next = None

    def _work(self) -> None:
        while True:
            with self._lock:
                if self._next is None:
                    self._working = False
                    return
                (key, make), self._next = self._next, None
            try:
                picture = as_qimage(make())
            except Exception:
                logger.warning("Could not draw a picture", exc_info=True)
                picture = None
            if not self._to_window.send(self._done, key, picture):
                return

    @Slot(object, object)
    def _arrived(self, key: Any, picture: Any) -> None:
        if key is not None and key == self._wanted:
            self._wanted = None
            self._on_done(key, picture)
