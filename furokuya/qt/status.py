"""The status line and the notice it moves to when it does not fit, or when it is a warning."""

from __future__ import annotations

import re
from typing import Any, Callable, Optional, Tuple

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from .look import Font, text_width
from .theme import (
    COLOR_ELEVATION_1,
    COLOR_ERROR,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_WARNING,
    STRIP_NOTICE,
)

STATUS_MS = 10_000
_LEAD = re.compile(r"(.{12,}?[^\W\d_]{3}\.) (?=[A-Z])")
Action = Tuple[str, Callable[[], Any]]


class StatusLine(QObject):
    """What Furokuya is doing or has done, at the right end of the bottom bar.

    A warning or an error moves to the strip above the bar, and so does a text that has no room
    here. To the rest of the window it is one label with a text and a text colour. What is done is shown
    for ``STATUS_MS``; a warning or an error stays until it is dismissed or something else is said.
    """

    changed = Signal()

    def __init__(
        self,
        parent: QObject,
        *,
        busy: Callable[[], bool],
        action: Callable[[str], Optional[Action]],
    ) -> None:
        super().__init__(parent)
        self._message, self._message_color = "", COLOR_TEXT_MUTED
        self._dismissed: Optional[str] = None
        self._moved = False
        self._measured = 10_000.0
        self._busy, self._action = busy, action
        self._bar_text = ""
        self._strip = False
        self._lead = ""
        self._rest = ""
        self._action_text = ""
        self._fill, self._ink = STRIP_NOTICE
        self._pending: Optional[Callable[[], Any]] = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._time_is_up)

    def configure(self, **kwargs: Any) -> None:
        said = "text" in kwargs or "text_color" in kwargs
        if "text" in kwargs:
            text = str(kwargs.pop("text"))
            if text != self._message:
                self._dismissed, self._moved = None, False
                self._stop_timer()
            self._message = text
        if "text_color" in kwargs:
            self._message_color = str(kwargs.pop("text_color"))
        if said:
            if self._message and not self._timer.isActive():
                self._timer.start(STATUS_MS)
            self.show()

    def cget(self, attribute_name: str) -> Any:
        if attribute_name == "text":
            return self._message
        if attribute_name == "text_color":
            return self._message_color
        raise KeyError(attribute_name)

    @Slot()
    def dismiss(self) -> None:
        """Hide the strip until there is something else to say."""
        self._dismissed = self._message
        self.show()

    def stop(self) -> None:
        self._stop_timer()

    def _stop_timer(self) -> None:
        self._timer.stop()

    @Slot()
    def _time_is_up(self) -> None:
        host = self.parent()
        if host is not None and getattr(host, "_destroyed", False):
            return
        if self._message and self._message_color not in (COLOR_ERROR, COLOR_WARNING):
            if self._busy():
                self._timer.start(STATUS_MS)
            else:
                self.configure(text="")

    def show(self) -> None:
        """Put the message where it belongs. Again when the room for it changes."""
        text, here, strip = self._message, "", False
        lead, rest, action_text = "", "", ""
        fill, ink = STRIP_NOTICE
        self._pending = None
        if self._message_color in (COLOR_ERROR, COLOR_WARNING):
            if text and text != self._dismissed:
                action = self._action(text) or ("Dismiss", self.dismiss)
                lead, rest = split(text)
                action_text = action[0]
                self._pending = action[1]
                strip = True
        elif self._fits(text) and (not self._moved or self._busy()):
            here = text
        elif self._busy():
            while text and not self._fits(text + "…"):
                text = text[:-1]
            here = text.rstrip() + "…"
        else:
            lead, rest = "", text
            fill, ink = COLOR_ELEVATION_1, COLOR_TEXT_PRIMARY
            self._pending = None
            strip = self._moved = True
        self._bar_text = here
        self._strip = strip
        self._lead = lead
        self._rest = rest
        self._action_text = action_text
        self._fill, self._ink = fill, ink
        self.changed.emit()

    def _fits(self, text: str) -> bool:
        if not text:
            return True
        return text_width(Font(14), text) <= self._measured

    @Slot(float)
    def noteRoom(self, room: float) -> None:
        """The width the status text can use. A line wider than this moves up to the strip."""
        if room <= 1:
            return
        if abs(float(room) - self._measured) < 1:
            return
        self._measured = float(room)
        self.show()

    @Slot()
    def press_action(self) -> None:
        call = getattr(self, "_pending", None)
        if call is not None:
            call()

    @Property(str, notify=changed)
    def message(self) -> str:
        return self._message

    @Property(str, notify=changed)
    def messageColor(self) -> str:
        return self._message_color

    @Property(str, notify=changed)
    def barText(self) -> str:
        return self._bar_text

    @Property(str, notify=changed)
    def barColor(self) -> str:
        return self._message_color

    @Property(bool, notify=changed)
    def stripVisible(self) -> bool:
        return self._strip

    @Property(str, notify=changed)
    def stripLead(self) -> str:
        return self._lead

    @Property(str, notify=changed)
    def stripRest(self) -> str:
        return self._rest

    @Property(str, notify=changed)
    def stripAction(self) -> str:
        return self._action_text

    @Property(str, notify=changed)
    def stripFill(self) -> str:
        return self._fill

    @Property(str, notify=changed)
    def stripInk(self) -> str:
        return self._ink


def split(text: str) -> Tuple[str, str]:
    """The first sentence says what happened. A name such as "Vol. 2" does not end one."""
    found = _LEAD.match(text)
    if found is None:
        return "", text
    return found.group(1), text[found.end():]
