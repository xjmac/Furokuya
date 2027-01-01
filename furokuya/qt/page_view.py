"""What QML draws of a page with a column, and what it tells the page.

The page puts its parts on the right side one below the other. Their places are known before anything is drawn,
so only the parts in sight are made, and a long list never jumps.
"""

from __future__ import annotations

import functools
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List

from PySide6.QtCore import Property, QObject, Signal, Slot

from .errors import report
from .rows import Rows

logger = logging.getLogger(__name__)

_AHEAD = 0.75  # of the view, made above and below what is in sight
_STEP = 40  # the list moves this far before the parts in sight are looked for again


def _guarded(call: Callable[..., Any]) -> Callable[..., Any]:
    """Qt prints an exception in a slot and goes on. This one is logged, and the tests hear of it."""
    @functools.wraps(call)
    def run(*args: Any) -> Any:
        try:
            return call(*args)
        except Exception as exc:
            logger.error("Error on a page: %s", exc, exc_info=True)
            report(exc)
            return None

    return run


@dataclass(eq=False)
class Part:
    """Something on the right side. ``draws`` is asked for what is on it only when it comes into sight."""

    key: str
    kind: str
    x: int
    y: int
    width: int
    height: int
    draws: Callable[[], Dict[str, Any]] = field(default=dict)

    def row(self) -> Dict[str, Any]:
        return {
            "key": self.key, "kind": self.kind, "x": self.x, "y": self.y, "width": self.width, "height": self.height,
            **self.draws(),
        }


class PageView(QObject):
    """One page that is open. ``values`` are the sizes and the texts around the list."""

    changed = Signal()
    focusChanged = Signal()
    typingChanged = Signal()
    hintsChanged = Signal()
    movingChanged = Signal()
    reveal = Signal(float, float)  # glide to where this part is in sight
    jumpTo = Signal(float)
    scrollBy = Signal(float)
    columnTo = Signal(float)
    columnBy = Signal(float)
    fieldSet = Signal(str)  # the page put something else into this field

    def __init__(self, page: Any, parent: QObject) -> None:
        super().__init__(parent)
        self._page = page
        self._values: Dict[str, Any] = {"contentHeight": 0, "note": ""}
        self._hints: List[dict] = []
        self._focus = ""
        self._typing = ""
        self._moving = ("", "")
        self._items = Rows(self)
        self._column = Rows(self)
        self._above = Rows(self)
        self.parts: List[Part] = []
        self.scroll_y = 0.0
        self.over_column = False
        self._synced = float("nan")

    # -- for the page

    def tell(self, **values: Any) -> None:
        new = {**self._values, **values}
        if new != self._values:
            self._values = new
            self.changed.emit()

    def value(self, name: str) -> Any:
        return self._values.get(name)

    def set_focus(self, key: str) -> None:
        if key != self._focus:
            self._focus = key
            self.focusChanged.emit()

    def show_moving(self, key: str, url: str) -> None:
        """This picture stands over the one on the part called ``key``. It is another one many times a second."""
        if (key, url) != self._moving:
            self._moving = (key, url)
            self.movingChanged.emit()

    def set_typing(self, key: str) -> None:
        if key != self._typing:
            self._typing = key
            self.typingChanged.emit()

    def set_hints(self, hints: List[dict]) -> None:
        if hints != self._hints:
            self._hints = hints
            self.hintsChanged.emit()

    def set_column(self, rows: List[Dict[str, Any]]) -> None:
        self._column.sync(rows)

    def set_above(self, parts: List[Part]) -> None:
        """What stands still above the list."""
        self._above.sync([part.row() for part in parts])

    def show_parts(self, parts: List[Part], height: int, y: float, moving: bool = False) -> None:
        """Other parts, with the list standing at ``y``. ``moving``: it stands there already, or is gliding from there."""
        self.parts = parts
        view = float(self._values.get("viewHeight", 0))
        wanted, y = y, max(0.0, min(y, height - view))
        self.scroll_y = y
        self.tell(contentHeight=height)
        self.sync(force=True)
        if not moving or y != wanted:
            self.jumpTo.emit(y)

    def refresh(self) -> None:
        """The same parts look different."""
        self.sync(force=True)

    def sync(self, force: bool = False) -> None:
        """Make the parts in sight and near it, and drop the others."""
        if not force and abs(self.scroll_y - self._synced) < _STEP:
            return
        self._synced = self.scroll_y
        view = float(self._values.get("viewHeight", 0))
        top, low = self.scroll_y - view * _AHEAD, self.scroll_y + view * (1 + _AHEAD)
        self._items.sync([
            part.row() for part in self.parts
            if part.y < low and part.y + part.height > top or part.key == self._typing
        ])

    # -- what QML reads

    values = Property("QVariantMap", lambda self: self._values, notify=changed)  # type: ignore[arg-type]
    hints = Property("QVariantList", lambda self: self._hints, notify=hintsChanged)  # type: ignore[arg-type]
    focusKey = Property(str, lambda self: self._focus, notify=focusChanged)
    typingKey = Property(str, lambda self: self._typing, notify=typingChanged)
    movingKey = Property(str, lambda self: self._moving[0], notify=movingChanged)
    movingUrl = Property(str, lambda self: self._moving[1], notify=movingChanged)
    itemModel = Property(QObject, lambda self: self._items, constant=True)
    aboveModel = Property(QObject, lambda self: self._above, constant=True)
    columnModel = Property(QObject, lambda self: self._column, constant=True)

    # -- what QML tells

    @Slot(str)
    @_guarded
    def press(self, key: str) -> None:
        self._page.tapped(key)

    @Slot(str)
    @_guarded
    def pressHead(self, key: str) -> None:
        self._page.head_pressed(key)

    @Slot(float)
    @_guarded
    def noteScroll(self, y: float) -> None:
        self.scroll_y = float(y)
        self.sync()

    @Slot(bool)
    @_guarded
    def noteOverColumn(self, over: bool) -> None:
        self.over_column = over

    @Slot(str, result=str)
    @_guarded
    def fieldText(self, key: str) -> str:
        return self._page.field_text(key)

    @Slot(str, str)
    @_guarded
    def typed(self, key: str, text: str) -> None:
        self._page.typed(key, text)

    @Slot(str)
    @_guarded
    def typingBegan(self, key: str) -> None:
        self._page.typing_began(key)
