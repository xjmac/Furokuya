"""A page that fills the window: a strip at the top, a column on the left, and beside it what is chosen there.

The picker, Settings, the artwork browser and the page that adds a game are made this way, so the focus moves
the same on all of them: through ``items`` on the right, the ``column``, and the buttons of the ``strip``.
"""

import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import customtkinter as ctk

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
from .dialogs import Overlay
from .focus import MOVES, ends_row, step
from .lake import Lake
from .page_layout import PageLayout, page_layout
from .page_parts import PageStrip, StripButton
from .parts import ButtonHints, Hint
from .picker_parts import CHOSEN, PLACE, RING_SPACE, Row
from .scroll_focus import FittedScrollFrame, is_in_view, scroll_into_view
from .theme import COLOR_CANVAS, COLOR_HINT_BAR, COLOR_TEXT_SECONDARY

ITEMS, COLUMN, STRIP = "items", "column", "strip"
_BAR = 14  # the room for the scroll bar of the column
_PAGE = 6  # rows that one press of L2 or R2 goes on
_RESIZED_MS = 80
_TYPING_MS = 500
_POLL_MS = 30
_TURN_S = 0.05  # how long results are taken before the window is drawn and hears the user again
_BETWEEN_MS = 5


@dataclass(eq=False)
class Item:
    """Something the focus can be on."""

    name: str
    press: Callable[[], Any]
    hint: str  # what A does
    path: Optional[PurePath] = None
    widget: Any = None

    def paint(self, focused: bool) -> None:
        self.widget.paint(focused)


@dataclass
class Work:
    """Something a thread does for a page. Threads get nothing that belongs to Tk."""

    results: "queue.SimpleQueue[Any]" = field(default_factory=queue.SimpleQueue)
    stop: threading.Event = field(default_factory=threading.Event)


class ColumnPage:
    """What these pages share. The page itself says what it draws and where Back leads."""

    app: Any
    alive: Callable[[], bool]
    layout: PageLayout
    strip: PageStrip
    list: Any  # the frame with the items, which scrolls
    changes = ""  # what L1 and R1 do

    def _start_page(self, app: Any, frame: Any) -> None:
        """Before the page is built, because the window may get its size meanwhile."""
        self.app, self._frame = app, frame
        self.lake = Lake(app, frame)
        self.items: List[Item] = []
        self.column: List[Item] = []
        self.buttons: List[Item] = []  # on the strip
        self.zone, self.focus_index = ITEMS, 0
        self._jobs: Dict[str, Any] = {}  # what Tk will call later
        self._shown_as_chosen = -1  # which row of the column
        self._built = (0, 0)
        frame.bind("<Configure>", lambda _event: self._later("size", _RESIZED_MS, self._fit), add="+")

    def go_back(self) -> None:
        raise NotImplementedError

    def _build(self) -> None:
        """Make the whole page for the size the window has now."""
        raise NotImplementedError

    def _draw(self) -> None:
        """Fill the right side again after ``_build``."""
        raise NotImplementedError

    # -- the parts of the page

    def _size(self) -> Tuple[int, int]:
        scale = self._frame._get_widget_scaling()
        width, height = self.app.winfo_width(), self.app.winfo_height()
        return (round(width / scale), round(height / scale)) if width > 1 else (1280, 800)

    def _lay_out(self, column: Tuple[int, int] = (272, 208)) -> None:
        """An empty page. ``column`` is the width of the left side, on a full screen and in a small window."""
        frame = self._frame
        for child in frame.winfo_children():
            child.destroy()
        self._built = self._size()
        layout = self.layout = page_layout(*self._built)
        frame.grid_columnconfigure(1, weight=1)
        frame.grid_rowconfigure(1, weight=1)
        self.strip = PageStrip(frame, layout, self._strip_button)
        self.strip.grid(row=0, column=0, columnspan=2, sticky="ew")
        top, wide, between = layout.sized(28, 16) - RING_SPACE, layout.sized(*column), layout.sized(40, 24)
        self._left = FittedScrollFrame(frame, width=wide + 2 * RING_SPACE)
        # The scroll bar has its place in the gap, so the right side stays where it is when there is one.
        self._left._scrollbar.configure(width=_BAR - 2)
        self._left._parent_frame.configure(width=wide + 2 * RING_SPACE + _BAR)
        self._left._parent_frame.grid_propagate(False)
        self._left.grid(row=1, column=0, sticky="nsw", padx=(layout.margin - RING_SPACE, 0), pady=(top, 8))
        self.width = layout.width - 2 * layout.margin - wide - between
        self._side = ctk.CTkFrame(frame, fg_color="transparent")
        self._side.grid(
            row=1, column=1, sticky="nsew", padx=(between - 2 * RING_SPACE - _BAR, layout.margin - 4 * RING_SPACE), pady=(top, 0)
        )
        self._side.grid_columnconfigure(0, weight=1)
        self._side.grid_rowconfigure(1, weight=1)

    def _lay_out_wide(self) -> None:
        """An empty page without a left side."""
        self._lay_out(column=(0, 0))
        margin = self.layout.margin
        self._left._parent_frame.grid_remove()
        self._side.grid_configure(column=0, columnspan=2, padx=(margin - RING_SPACE, margin - 4 * RING_SPACE))
        self.width = self.layout.width - 2 * margin

    def _strip_button(self, parent: Any, _name: str, text: str, press: Callable[[], Any], **style: Any) -> Any:
        return ctk.CTkButton(parent, text=text, command=press, **style)

    def _show_strip(self, colors: Tuple[str, str], word: str, lines: Sequence[str], *buttons: StripButton) -> None:
        shown = [line for line in lines if line]
        if not self.strip.change(colors, word, shown, buttons):
            self.strip.show(colors, word, shown, buttons)
        self.buttons = [
            Item(spec.name, spec.press, spec.text, widget=button) for spec, button in zip(buttons, self.strip.buttons)
        ]

    def _fill_column(self, entries: Sequence[Tuple[str, str, Callable[[], Any]]], chosen: int, hint: str = "Open") -> None:
        """``entries`` are an icon, a name and what a press does."""
        sized, before, was = self.layout.sized, self.column, self._shown_as_chosen
        # Another one of the same entries: only two rows look different, and making them all takes longer than the page.
        same = [item.name for item in before] == [name for _symbol, name, _press in entries] and all(
            item.widget.winfo_exists() and item.widget.master is self._left for item in before
        )
        if not same:
            for child in self._left.winfo_children():
                child.destroy()
        self.column, self._shown_as_chosen = [], chosen
        for index, (symbol, name, press) in enumerate(entries):
            if same and index not in (chosen, was):
                self.column.append(before[index])
                continue
            row = Row(
                self._left, symbol, name, width=sized(272, 208), height=sized(50, 46), size=sized(17, 16),
                look=CHOSEN if index == chosen else PLACE, press=press, canvas=self._left._parent_canvas,
            )
            if same:
                row.pack(anchor="w", before=before[index].widget)
                before[index].widget.destroy()
            else:
                row.pack(anchor="w")
            self.column.append(Item(name, press, hint, widget=row))
        self._show_lake()

    def _stretch(self) -> None:
        """The list has got longer."""
        self._show_lake()
        self.list.update_idletasks()
        self.list.stretch()
        self.lake.settle(only_new=True)

    def _show_lake(self) -> None:
        """Behind everything that is on the page now, except the strip and the bar, which have colours of their own."""
        self.lake.cover(self.strip, getattr(self, "bar", None))

    # -- another size of the window

    def _fit(self) -> None:
        """Not in an idle call: Tk 8.6 crashes when a page goes while it is laid out."""
        if self._size() == self._built:
            return
        if self._typing():
            self._later("size", _TYPING_MS, self._fit)  # the keyboard may be what took the room
            return
        zone, index = self.zone, self.focus_index
        self._build()
        self._draw()
        self._focus(zone, index)

    def _later(self, name: str, delay: int, call: Callable[[], None]) -> None:
        def run() -> None:
            self._jobs.pop(name, None)
            if self.alive():
                call()

        self._forget(name)
        self._jobs[name] = self.app.after(delay, run)

    def _forget(self, name: str) -> None:
        job = self._jobs.pop(name, None)
        if job is not None:
            self.app.after_cancel(job)

    def _forget_all(self) -> None:
        for name in list(self._jobs):
            self._forget(name)
        self.lake.close()

    # -- typing

    def _fields(self) -> Sequence[Any]:
        return ()

    def _typing(self) -> bool:
        focused = self.app.focus_get()
        return focused is not None and any(focused in (entry, entry._entry) for entry in self._fields())

    def _type_into(self, entry: Any) -> None:
        entry.focus_set()
        SteamOSHelper.show_onscreen_keyboard()

    def _stop_typing(self) -> None:
        SteamOSHelper.hide_onscreen_keyboard()
        getattr(self, "host", self.app).focus_set()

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

    def _focus(self, zone: str, index: Optional[int] = None) -> None:
        """Without an index: the first item, the chosen entry of the column, the main button."""
        if zone == ITEMS and not self.items:
            zone, index = COLUMN, None
        if zone == COLUMN and not self.column:
            zone, index = STRIP, None
        here = {ITEMS: self.items, COLUMN: self.column, STRIP: self.buttons}[zone]
        if index is None:
            index = {ITEMS: 0, COLUMN: self._chosen(), STRIP: len(here) - 1}[zone]
        self.zone, self.focus_index = zone, max(0, min(index, len(here) - 1))
        self.paint()

    def focused(self) -> Optional[Item]:
        here = {ITEMS: self.items, COLUMN: self.column, STRIP: self.buttons}[self.zone]
        return here[self.focus_index] if self.focus_index < len(here) else None

    def _rows(self) -> List[Sequence[Any]]:
        return [[item] for item in self.items]

    def on_action(self, action: str) -> None:
        if action == ACTION_BACK:
            if self._typing():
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
            if self._typing():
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
            self.list.scroll(2)  # what stands below the last item
        elif action == ACTION_UP and not is_in_view(self.list, self.items[index].widget):
            self.list.scroll(-2)
        elif leave:
            self._focus(STRIP)

    # -- what shows it

    def paint(self) -> None:
        focused = self.focused()
        self.strip.paint(focused.widget if focused is not None and self.zone == STRIP else None)
        for item in self.column:
            item.paint(item is focused)
        self._paint_items(focused.widget if focused is not None and self.zone == ITEMS else None)
        if focused is not None and self.zone != STRIP:
            scroll_into_view(self.list if self.zone == ITEMS else self._left, focused.widget)
        self.sync_hints()

    def _paint_items(self, focused: Any) -> None:
        for item in self.items:
            item.paint(item.widget is focused)

    def sync_hints(self) -> None:
        raise NotImplementedError

    def _common_hints(self, back: str, *more: Hint) -> List[Hint]:
        focused = self.focused()
        hints = [("A", focused.hint)] if focused is not None and focused.hint else []
        hints.extend(hint for hint in more if hint not in hints and ("A", hint[1]) not in hints)
        if self._tabs() > 1:
            hints.append(("L1 R1", self.changes))
        return [*hints, ("B", back)]


class OverlayPage(ColumnPage, Overlay):
    """Such a page over the window, with a bar of its own at the bottom."""

    def __init__(self, app: Any, host: Any, title: str):
        Overlay.__init__(self, app, host, title, COLOR_CANVAS)
        self._work: Optional[Work] = None
        self._start_page(app, self.scrim)

    def _add_bar(self) -> None:
        self.bar = ctk.CTkFrame(self.scrim, fg_color=COLOR_HINT_BAR, corner_radius=0, height=40)
        self.bar.grid(row=2, column=0, columnspan=2, sticky="ew")
        self.bar.grid_propagate(False)
        self.bar.grid_columnconfigure(1, weight=1)
        self.bar.grid_rowconfigure(0, weight=1)
        self.hints = ButtonHints(self.bar, self.app.held)
        self.hints.grid(row=0, column=0, padx=(self.layout.sized(32, 24), 0))
        self.note = ctk.CTkLabel(self.bar, text="", font=ctk.CTkFont(size=14), text_color=COLOR_TEXT_SECONDARY)
        self.note.grid(row=0, column=1, sticky="e", padx=self.layout.margin)

    def _hints(self) -> List[Hint]:
        """The buttons and what they do now."""
        raise NotImplementedError

    def sync_hints(self) -> None:
        self.hints.show(self._hints())

    def _start(self, work: Callable[[Work], None], on_result: Callable[[Any], bool]) -> None:
        """Do this in a thread, instead of what one did for the page before.

        ``on_result`` gets each result on the main thread, and says whether more will come.
        """
        self._stop_work()
        mine = self._work = Work()
        threading.Thread(target=work, args=(mine,), name="FurokuyaPage", daemon=True).start()

        def look() -> None:
            begin, wait, more = time.monotonic(), _BETWEEN_MS, True
            while more and self._work is mine and time.monotonic() - begin < _TURN_S:
                try:
                    more = on_result(mine.results.get_nowait())
                except queue.Empty:
                    wait = _POLL_MS
                    break
            if self._work is not mine:
                return
            self._results_taken()
            if more:
                self._later("work", wait, look)
            else:
                self._work = None

        self._later("work", _POLL_MS, look)

    def _results_taken(self) -> None:
        """After some results, for what need not be done for each of them."""

    def _stop_work(self) -> None:
        if self._work is not None:
            self._work.stop.set()
            self._work = None
        self._forget("work")

    def close(self) -> None:
        self._stop_work()
        self._forget_all()
        SteamOSHelper.hide_onscreen_keyboard()
        super().close()
