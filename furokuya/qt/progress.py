"""The 4 px bar under the notices. Jobs and scans share it."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Property, QObject, Signal


class ProgressBar(QObject):
    """What ``jobs`` and the patch line call: ``configure``, ``start``, ``stop``, ``set`` and ``cget``."""

    changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._mode = "determinate"
        self._running = False
        self._value = 0.0

    def configure(self, **kwargs: Any) -> None:
        if "mode" in kwargs:
            self._mode = str(kwargs["mode"])
            self.changed.emit()

    def cget(self, attribute_name: str) -> Any:
        if attribute_name == "mode":
            return self._mode
        if attribute_name == "value":
            return self._value
        raise KeyError(attribute_name)

    def start(self) -> None:
        self._running = True
        self.changed.emit()

    def stop(self) -> None:
        self._running = False
        self.changed.emit()

    def set(self, value: float) -> None:
        self._value = float(value)
        self.changed.emit()

    @Property(bool, notify=changed)
    def busy(self) -> bool:
        """The pink piece slides while the amount is not known yet."""
        return self._running and self._mode != "determinate"

    @Property(float, notify=changed)
    def amount(self) -> float:
        return 0.0 if self._mode != "determinate" else self._value
