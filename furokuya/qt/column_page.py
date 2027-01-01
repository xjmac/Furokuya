"""A page that fills the window: a strip at the top, a column on the left, and beside it what is chosen there.

The picker, Settings, the artwork browser and the page that adds a game are made this way, so the focus moves
the same on all of them: through ``items`` on the right, the ``column``, and the buttons of the ``strip``.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import PurePath
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from PySide6.QtCore import QTimer

from ..controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_NEXT_TAB,
    ACTION_PREV_TAB,
    ACTION_RIGHT,
    ACTION_SCROLL_DOWN,
    ACTION_SCROLL_UP,
    ACTION_SELECT,
    ACTION_UP,
)
from ..steamos_helper import SteamOSHelper
from .dialogs import Overlay, _named, _window_size
from .errors import call as run_call
from .focus import MOVES, ends_row, step
from .look import Font, line_height, shortened, text_width, wrapped
from .page_layout import PageLayout, page_layout
from .page_look import CHOSEN, PLACE, RING_SPACE, button_width
from .page_look import row as look_of_row
from .page_view import PageView, Part
from .scroll_focus import scroll_into_view, scroll_units
from .theme import COLOR_TEXT_PRIMARY, MIN_TOUCH_TARGET

logger = logging.getLogger(__name__)

ITEMS, COLUMN, STRIP = "items", "column", "strip"
DARK, LIGHT, OUTLINE, DANGER = "strip", "selected", "outline", "danger"

_BAR = 14  # the room for the scroll bar of the column
_HINT_BAR = 40
_HEAD = MIN_TOUCH_TARGET + RING_SPACE + 4  # the line above the list
_PAGE = 6  # rows that one press of L2 or R2 goes on
_STRIP_RING = 7  # between a button on the strip and the outer edge of the ring around it
_LINE = 22  # the height of a line on the strip
_SOON_MS, _LATE_MS = 4, 30  # how often a thread is asked for results: at first, and when it takes long
_SOON_S = 0.25
_TURN_S = 0.006  # how long results are taken before the window is drawn and hears the user again

Hint = Tuple[str, str]


class StripButton(NamedTuple):
    name: str  # tells it apart when the page is built again
    text: str
    press: Callable[[], Any]
    look: str = DARK


@dataclass(eq=False)
class Item:
    """Something the focus can be on."""

    key: str
    name: str
    press: Callable[[], Any]
    hint: str  # what A does
    path: Optional[PurePath] = None


@dataclass
class Work:
    """Something a thread does for a page. Threads get nothing that belongs to Qt."""

    results: "queue.SimpleQueue[Any]" = field(default_factory=queue.SimpleQueue)
    stop: threading.Event = field(default_factory=threading.Event)


class ColumnEntry(NamedTuple):
    """One more in the column, below the entries that change the right side."""

    item: Item
    kind: str
    height: int  # without the room for the ring
    above: int
    draws: Dict[str, Any]


class ColumnPage(Overlay):
    """What these pages share. The page itself says what it draws and where Back leads."""

    fills = True
    changes = ""  # what L1 and R1 do
    head = _HEAD  # above the list. 0 for a page whose headings scroll with the rest
    layout: PageLayout

    def __init__(self, app: Any, title: str) -> None:
        super().__init__(app, title)
        self.view = PageView(self, app.dialogs)
        self.items: List[Item] = []
        self.column: List[Item] = []
        self.buttons: List[Item] = []  # on the strip
        self.zone, self.focus_index = ITEMS, 0
        self.typing = ""  # the field that has the cursor
        self._work: Dict[str, Work] = {}
        self._timers: Dict[str, QTimer] = {}  # what comes later
        self._parts: List[Part] = []
        self._above: List[Part] = []  # stands still above the list
        self._places: Dict[str, Part] = {}
        self._next = 0  # where the next part goes
        self._column_height = 0
        self._column_at: List[int] = []  # where each entry of the column begins
        self._lay_out()

    # -- what the page itself says

    def go_back(self) -> None:
        raise NotImplementedError

    def _build(self) -> None:
        """The strip and the column, for the size the window has now."""
        raise NotImplementedError

    def _draw(self) -> None:
        """Put the parts on the right side, between ``_begin`` and ``_end``."""
        raise NotImplementedError

    def _hints(self) -> List[Hint]:
        """The buttons and what they do now."""
        raise NotImplementedError

    def head_pressed(self, key: str) -> None:
        """A button on the line above the list."""

    def field_text(self, _key: str) -> str:
        """What stands in this field."""
        return ""

    def typed(self, key: str, text: str) -> None:
        """What stands there now."""

    # -- opening

    def open(self) -> None:
        """Show it. The rest of the page may still be on its way."""
        self._build()
        self._draw()
        self.app.dialogs.show_page(self)
        self.paint()

    def value(self, name: str) -> Any:
        return {"isTop": self._top(), "stack": self._stack(), "view": self.view}.get(name)

    def stop(self) -> None:
        for name in list(self._work):
            self._stop_work(name)
        for name in list(self._timers):
            self._forget(name)

    def close(self) -> None:
        if self.closed:
            return
        self.stop()
        self._hide_keyboard()
        super().close()
        self.view.deleteLater()

    # -- the sizes

    def _lay_out(self, column: Tuple[int, int] = (272, 208)) -> None:
        """``column`` is the width of the left side, on a full screen and in a small window. (0, 0) for none."""
        width, height = _window_size(self.app)
        layout = self.layout = page_layout(width, height)
        margin, wide, between = layout.margin, layout.sized(*column), layout.sized(40, 24)
        side = margin + wide + between if wide else margin
        self.width = layout.width - margin - side
        self.view.tell(
            compact=layout.compact, margin=margin, top=layout.sized(28, 16) - RING_SPACE,
            columnX=margin - RING_SPACE, columnWidth=wide + 2 * RING_SPACE + _BAR if wide else 0,
            sideX=side - RING_SPACE, sideWidth=self.width + 4 * RING_SPACE, listWidth=self.width + 2 * RING_SPACE,
            headHeight=MIN_TOUCH_TARGET, listTop=self.head, columnContent=self._column_height, note=self.view.value("note") or "",
            hintBar=self.fills, wordSize=layout.sized(28, 24),
            lineSize=layout.sized(16, 15), headSize=layout.sized(18, 16),
        )
        self._fit_height()

    def _fit_height(self) -> None:
        """The strip may be higher than usual, and the rest of the page then lower."""
        layout, strip = self.layout, self.view.value("stripHeight") or self.layout.strip
        top = layout.sized(28, 16) - RING_SPACE
        room = self._height() - strip - top
        self.view.tell(viewHeight=max(room - self.head, 1), columnHeight=max(room - 8, 1))

    def _height(self) -> int:
        """From the top of the strip to the bar with the hints."""
        return self.layout.height - _HINT_BAR

    def fit(self) -> None:
        """Another size of the window. The parts stay and move."""
        seen = self._in_view()
        self._lay_out()
        self._build()
        self._redraw()
        if seen:
            self._show_focus(glide=False)

    def _redraw(self) -> None:
        """The same again, at the same place of the list and with the same focus."""
        zone, index = self.zone, self.focus_index
        self._draw()
        self._focus(zone, index, show=False)

    # -- the strip

    def _show_strip(self, colors: Tuple[str, str], word: str, lines: Sequence[str], *buttons: StripButton) -> None:
        layout = self.layout
        big = layout.sized
        font, gap = Font(big(19, 17), bold=True), big(32, 22)
        looks, right = [], 0
        for spec in buttons:
            width = text_width(font, spec.text) + 2 * big(30, 22)
            looks.append({"key": f"strip {spec.name}", "text": spec.text, "look": spec.look, "width": width})
            right += width + 2 * _STRIP_RING
        used = 2 * layout.margin + text_width(Font(big(28, 24), bold=True), word) + gap
        room = max(layout.width - used - right - 24, 180)
        texts = [text for line in lines if line for text in wrapped(Font(big(16, 15)), line, room)]
        self.buttons = [Item(f"strip {spec.name}", spec.text, spec.press, spec.text) for spec in buttons]
        self.view.tell(
            stripGround=colors[0], stripInk=colors[1], word=word, stripLines="\n".join(texts), wordGap=gap,
            stripHeight=max(layout.strip, len(texts) * _LINE + 12), stripButtons=looks, stripButtonHeight=big(56, 52),
            stripButtonSize=font.size,
        )
        self._fit_height()

    # -- the column

    def _fill_column(
        self, entries: Sequence[Tuple[str, str, Callable[[], Any]]], chosen: int, hint: str = "Open", more: Sequence[ColumnEntry] = (),
    ) -> None:
        """``entries`` are an icon, a name and what a press does."""
        sized = self.layout.sized
        width, height, size = sized(272, 208), sized(50, 46), sized(17, 16)
        self.column, rows = [], []
        for index, (symbol, name, press) in enumerate(entries):
            key = f"column {index}"
            look = look_of_row(symbol, name, width=width, size=size, look=CHOSEN if index == chosen else PLACE)
            rows.append({"key": key, "kind": "row", "x": 0, "y": index * (height + 2 * RING_SPACE), "width": width + 2 * RING_SPACE,
                         "height": height + 2 * RING_SPACE, **look})
            self.column.append(Item(key, name, press, hint))
        low = len(rows) * (height + 2 * RING_SPACE)
        for entry in more:
            low += entry.above
            rows.append({"key": f"column {entry.item.key}", "kind": entry.kind, "x": 0, "y": low, "width": width + 2 * RING_SPACE,
                         "height": entry.height + 2 * RING_SPACE, **entry.draws})
            self.column.append(replace(entry.item, key=f"column {entry.item.key}"))
            low += entry.height + 2 * RING_SPACE
        self._column_height, self._column_at = low, [each["y"] for each in rows]
        self.view.tell(columnContent=self._column_height)
        self.view.set_column(rows)

    # -- the right side

    def _begin(self, heading: str = "", light: str = "", *, back: bool = False, button: Tuple[str, str] = ("", "")) -> None:
        """An empty right side. ``heading`` stands above the list, after ``light``. ``button`` is an icon and a text."""
        size = self.layout.sized(16, 15)
        wide = text_width(Font(size, bold=True), button[1]) + 24 + 28 if button[1] else 0
        self.view.tell(
            heading=heading, headLight=light, headBack=back, headIcon=button[0], headButton=button[1], headButtonWidth=wide,
            headButtonSize=size, note="",
        )
        self.items, self._parts, self._above, self._places, self._next = [], [], [], {}, 0

    def _way(self, names: Sequence[str], button: str = "") -> Tuple[str, str]:
        """The names of the folders down to the open one, as they fit above the list: the last, and those before it."""
        size = self.layout.sized(18, 16)
        room = self.width - (MIN_TOUCH_TARGET + 6)
        if button:
            room -= text_width(Font(self.layout.sized(16, 15), bold=True), button) + 24 + 28 + 12
        *above, last = names
        last = shortened(Font(size, bold=True), last, room)
        room -= text_width(Font(size, bold=True), last)
        before = "".join(f"{part} / " for part in above)
        while above and text_width(Font(size), before) > room:
            above = above[1:]
            before = "… / " + "".join(f"{part} / " for part in above)
        return last, before

    def _put(
        self, kind: str, height: int, draws: Callable[[], Dict[str, Any]], *, key: str = "", x: int = 0, y: Optional[int] = None,
        width: Optional[int] = None,
    ) -> str:
        """One more part, below the last or at ``y``. Its height is with the room for the ring."""
        key = key or f"part {len(self._parts)}"
        top = self._next if y is None else y
        part = Part(key, kind, x, top, self.width + 2 * RING_SPACE if width is None else width, height, draws)
        self._parts.append(part)
        self._places[key] = part
        self._next = max(self._next, top + height)
        return key

    def _put_above(self, kind: str, height: int, draws: Callable[[], Dict[str, Any]], *, key: str, x: int = 0, y: int = 0) -> None:
        """A part that stays in sight, above the list. ``_end_above`` says how high all of them are."""
        self._above.append(Part(key, kind, x, y, self.width + 2 * RING_SPACE - 2 * x, height, draws))

    def _end_above(self, height: int) -> None:
        """The list begins this far down."""
        self.head = height
        self.view.tell(listTop=height)
        self._fit_height()

    def _put_text(
        self, text: str, *, size: int, color: str = COLOR_TEXT_PRIMARY, bold: bool = False, above: int = 0, below: int = 0,
        x: int = RING_SPACE, width: Optional[int] = None, y: Optional[int] = None, key: str = "", least: int = 0,
    ) -> None:
        """A paragraph. It is broken into lines here, so the height is known before it is drawn. A short one is in the middle of ``least``."""
        font = Font(size, bold=bold)
        room = self.width if width is None else width
        lines, high = wrapped(font, text, room), line_height(font)
        shown = "\n".join(lines)
        top = (self._next if y is None else y) + above
        inside = max(least - len(lines) * high, 0)
        self._put(
            "text", len(lines) * high, lambda: {"text": shown, "size": size, "color": color, "bold": bold, "line": high},
            x=x, y=top + inside // 2, width=room, key=key,
        )
        self._next += below + inside - inside // 2

    def _put_button(
        self, text: str, press: Callable[[], Any], *, height: int, size: int, main: bool = False, name: str = "", hint: str = "",
        look: str = "", x: int = 0, y: Optional[int] = None,
    ) -> Item:
        """A button of its own on a page."""
        key = self._put(
            "button", height + 2 * RING_SPACE, lambda: {"text": text, "size": size, "look": look or ("primary" if main else "plain")},
            x=x, y=y, width=button_width(text, size), key=f"button {name or text}",
        )
        item = Item(key, name or text, press, hint or text)
        self.items.append(item)
        return item

    def _end(self, y: Optional[float] = None, *, moving: bool = False) -> None:
        """Show what was put there, with the list where it stood or at ``y``. ``moving``: a list that glides goes on."""
        self.view.set_above(self._above)
        low = self._next + self.layout.sized(16, 10)
        self.view.show_parts(self._parts, low, self.view.scroll_y if y is None else y, moving)

    # -- later

    def _later(self, name: str, delay: int, call: Callable[[], None]) -> None:
        self._forget(name)
        timer = QTimer(self.view)
        timer.setSingleShot(True)

        def run() -> None:
            if self._timers.get(name) is timer:
                self._forget(name)
                if self.alive():
                    run_call(call)

        timer.timeout.connect(run)
        self._timers[name] = timer
        timer.start(delay)

    def _forget(self, name: str) -> None:
        timer = self._timers.pop(name, None)
        if timer is not None:
            timer.stop()
            timer.deleteLater()

    def _start(self, work: Callable[[Work], None], on_result: Callable[[Any], bool], name: str = "work") -> None:
        """Do this in a thread, instead of what one did under this name before.

        ``on_result`` gets each result on the main thread, and says whether more will come.
        """
        self._stop_work(name)
        mine = self._work[name] = Work()
        threading.Thread(target=work, args=(mine,), name="FurokuyaPage", daemon=True).start()
        begun = time.monotonic()

        def look() -> None:
            begin, more, any_yet = time.monotonic(), True, False
            while more and self._work.get(name) is mine and time.monotonic() - begin < _TURN_S:
                try:
                    more = on_result(mine.results.get_nowait())
                    any_yet = True
                except queue.Empty:
                    break
            if any_yet and self.alive():
                self._results_taken()
            if self._work.get(name) is not mine:
                return
            if more:
                soon = any_yet or time.monotonic() - begun < _SOON_S
                self._later(name, _SOON_MS if soon else _LATE_MS, look)
            else:
                del self._work[name]

        self._later(name, 1, look)

    def _results_taken(self) -> None:
        """After the results that came together, for what need not be done for each of them."""

    def _stop_work(self, name: str = "work") -> None:
        mine = self._work.pop(name, None)
        if mine is not None:
            mine.stop.set()
            self._forget(name)

    def working(self) -> bool:
        """A thread still does something for this page."""
        return bool(self._work)

    # -- typing

    def _type_into(self, key: str) -> None:
        self.typing = key
        self.view.set_typing(key)
        try:
            SteamOSHelper.show_onscreen_keyboard()
        except Exception:
            logger.debug("Could not show the keyboard", exc_info=True)

    def _type_or_stop(self, key: str) -> None:
        """A starts typing, and Enter in the field, which arrives here too, ends it."""
        if self.typing:
            self._stop_typing()
        else:
            self._type_into(key)

    def _stop_typing(self) -> None:
        if self.typing:
            self.typing = ""
            self.view.set_typing("")
        self._hide_keyboard()

    def typing_began(self, key: str) -> None:
        """A tap put the cursor into this field. The focus goes there too."""
        if self.typing == key:
            return
        index = next((index for index, item in enumerate(self.items) if item.key == key), None)
        if index is not None:
            self._focus(ITEMS, index)
            self._type_into(key)

    @staticmethod
    def _hide_keyboard() -> None:
        try:
            SteamOSHelper.hide_onscreen_keyboard()
        except Exception:
            logger.debug("Could not hide the keyboard", exc_info=True)

    # -- moving

    def _chosen(self) -> int:
        """Where the column stands: what the right side shows."""
        return 0

    def _tabs(self) -> int:
        """How many entries of the column L1 and R1 go through."""
        return len(self.column)

    def _change(self, move: int) -> None:
        if self._tabs() > 1:
            self.column[(self._chosen() + move) % self._tabs()].press()

    def _here(self, zone: str) -> List[Item]:
        return {ITEMS: self.items, COLUMN: self.column, STRIP: self.buttons}[zone]

    def _focus(self, zone: str, index: Optional[int] = None, *, show: bool = True, glide: bool = True) -> None:
        """Without an index: the first item, the chosen entry of the column, the main button."""
        if zone == ITEMS and not self.items:
            zone, index = COLUMN, None
        if zone == COLUMN and not self.column:
            zone, index = STRIP, None
        here = self._here(zone)
        if index is None:
            index = {ITEMS: 0, COLUMN: self._chosen(), STRIP: len(here) - 1}[zone]
        self.zone, self.focus_index = zone, max(0, min(index, len(here) - 1))
        self.paint()
        if show:
            self._show_focus(glide=glide)

    def focused(self) -> Optional[Item]:
        here = self._here(self.zone)
        return here[self.focus_index] if self.focus_index < len(here) else None

    def _rows(self) -> List[Sequence[Any]]:
        return [[item] for item in self.items]

    def tapped(self, key: str) -> None:
        """A press on a part, in the column or on the strip."""
        for item in (*self.items, *self.column, *self.buttons):
            if item.key == key:
                item.press()
                return

    def on_action(self, action: str) -> None:
        if action == ACTION_BACK:
            if self.typing:
                self._stop_typing()
            else:
                self.go_back()
        elif action == ACTION_SELECT:
            item = self.focused()
            if item is not None:
                item.press()
        elif action in (ACTION_PREV_TAB, ACTION_NEXT_TAB):
            self._change(1 if action == ACTION_NEXT_TAB else -1)
        elif action in (ACTION_SCROLL_UP, ACTION_SCROLL_DOWN):
            for _ in range(_PAGE):
                self._move(ACTION_UP if action == ACTION_SCROLL_UP else ACTION_DOWN, leave=False)
        elif action in MOVES:
            if self.typing:
                self._stop_typing()
            self._move(action)

    def _move(self, action: str, leave: bool = True) -> None:
        if self.zone == STRIP:
            target = self.focus_index + {ACTION_LEFT: -1, ACTION_RIGHT: 1}.get(action, 0)
            if action == ACTION_DOWN:
                if leave:
                    self._focus(ITEMS)
            elif 0 <= target < len(self.buttons):
                self._focus(STRIP, target)
        elif self.zone == COLUMN:
            if action == ACTION_RIGHT:
                self._focus(ITEMS if self.items else COLUMN, None if self.items else self.focus_index)
            elif action == ACTION_UP and self.focus_index == 0:
                self._focus(STRIP)
            elif action != ACTION_LEFT:
                self._focus(COLUMN, self.focus_index + (1 if action == ACTION_DOWN else -1))
        elif not self.items:
            self._focus(COLUMN)
        else:
            self._move_in_items(action, leave)

    def _move_in_items(self, action: str, leave: bool) -> None:
        rows, index = self._rows(), self.focus_index
        if action == ACTION_LEFT and (index == 0 or ends_row(rows, index - 1)):
            if self.column:
                self._focus(COLUMN)
            return
        if action == ACTION_RIGHT and ends_row(rows, index):
            return
        target = step(rows, index, action)
        if target is not None:
            self._focus(ITEMS, target)
        elif action == ACTION_DOWN:
            self.scroll_by(2)  # what stands below the last item
        elif action == ACTION_UP and not self._in_view():
            self.scroll_by(-2)
        elif leave:
            self._focus(STRIP)

    # -- the list

    def _in_view(self) -> bool:
        """All of the focused item is in sight."""
        item = self.focused()
        if item is not None and self.zone == ITEMS and self._stands(item):
            return True
        part = self._places.get(item.key) if item is not None and self.zone == ITEMS else None
        if part is None:
            return False
        top = self.view.scroll_y
        return top <= part.y + RING_SPACE and part.y + part.height - RING_SPACE <= top + self.view.value("viewHeight")

    def _stands(self, item: Item) -> bool:
        """It is above the list and does not move with it."""
        return any(part.key == item.key for part in self._above)

    def _show_focus(self, glide: bool = True) -> None:
        """Move the list just far enough to show the focused item."""
        item = self.focused()
        if item is None or self.zone == STRIP or self.zone == ITEMS and self._stands(item):
            return
        if self.zone == COLUMN:
            self.view.columnTo.emit(float(self._column_at[self.focus_index]))
            return
        part = self._places[item.key]
        if glide:
            self.view.reveal.emit(float(part.y), float(part.height))
            return
        goal = scroll_into_view(
            self.view.scroll_y, part.y, part.height, self.view.value("viewHeight"), self.view.value("contentHeight"),
        )
        if goal is not None:
            self.view.show_parts(self._parts, self.view.value("contentHeight"), goal)

    def scroll_by(self, steps: float) -> None:
        """One step is a tenth of the list that is showing."""
        self.scroll_pixels(scroll_units(self.view.value("viewHeight"), steps))

    def scroll_pixels(self, distance: float) -> None:
        (self.view.columnBy if self.view.over_column else self.view.scrollBy).emit(distance)

    # -- what shows it

    def paint(self) -> None:
        focused = self.focused()
        self.view.set_focus(focused.key if focused is not None else "")
        self.sync_hints()

    def say(self, note: str) -> None:
        """A line at the right end of the bar."""
        self.view.tell(note=note)

    def sync_hints(self) -> None:
        self.view.set_hints(_named(self.app, self._hints()))

    def _common_hints(self, back: str, *more: Hint) -> List[Hint]:
        focused = self.focused()
        hints = [("A", focused.hint)] if focused is not None and focused.hint else []
        hints.extend(hint for hint in more if hint not in hints and ("A", hint[1]) not in hints)
        if self._tabs() > 1:
            hints.append(("L1 R1", self.changes))
        return [*hints, ("B", back)]

