"""Keeps the pad-focused widget inside the visible part of a CTkScrollableFrame."""

import logging
import math
from contextlib import contextmanager
from typing import Any, Iterable, Iterator, Optional

import customtkinter as ctk

logger = logging.getLogger(__name__)

_PADDING = 20
_BAR_DELAY_MS = 20
_ROOM_ROW = 99  # below everything in a frame of ``held_in_place``


def _offset_in(frame: Any, widget: Any) -> Optional[int]:
    """Y position of widget inside frame's scrolled content, or None if it is not inside."""
    y = 0
    current = widget
    while current is not None and current is not frame:
        y += int(current.winfo_y())
        current = getattr(current, "master", None)
    if current is None:
        return None
    return y


def place_in_view(frame: Any, widget: Any) -> Optional[int]:
    """Y position of widget below the top of the visible part of frame. None when nothing of it is in sight."""
    canvas = frame._parent_canvas
    y = _offset_in(frame, widget)
    if y is None or not widget.winfo_ismapped():
        return None
    place = y - int(canvas.canvasy(0))
    return place if -widget.winfo_height() < place < canvas.winfo_height() else None


def is_in_view(frame: Any, widget: Any) -> bool:
    """True when all of widget is in the visible part of frame. False for one that is not in frame."""
    canvas = getattr(frame, "_parent_canvas", None)
    y = _offset_in(frame, widget)
    if canvas is None or y is None:
        return False
    top = canvas.canvasy(0)
    return top <= y and y + widget.winfo_height() <= top + canvas.winfo_height()


def scroll_into_view(frame: Any, widget: Any, padding: int = _PADDING) -> bool:
    """Scrolls frame (a CTkScrollableFrame) just enough to show widget.

    Returns True when the view moved. A widget outside frame, an unscrollable
    frame or content that already fits leave the view alone.
    """
    canvas = getattr(frame, "_parent_canvas", None)
    if canvas is None or widget is None:
        return False
    try:
        if not canvas.winfo_exists() or not widget.winfo_exists():
            return False
        canvas.update_idletasks()
        y = _offset_in(frame, widget)
        if y is None:
            return False
        bbox = canvas.bbox("all")
        if not bbox:
            return False
        if not canvas.cget("scrollregion"):
            canvas.configure(scrollregion=bbox)
        canvas_h = canvas.winfo_height()
        total_h = max(bbox[3] - bbox[1], 1)
        if canvas_h <= 1 or total_h <= canvas_h:
            return False
        height = max(int(widget.winfo_height()), 1)
        top = canvas.canvasy(0)
        bottom = top + canvas_h
        if y < top + padding:
            target = max(0.0, y - padding)
        elif y + height > bottom - padding:
            target = min(float(total_h - canvas_h), float(y + height + padding - canvas_h))
        else:
            return False
        canvas.yview_moveto(target / total_h)
        return True
    except Exception as ex:
        logger.debug("Could not scroll the focused widget into view: %s", ex)
        return False


def place_at(frame: Any, row: int, widget: Any, place: int) -> None:
    """Scrolls frame until widget is where ``place_in_view`` gave ``place``.

    ``frame`` is a CTkScrollableFrame laid out with ``grid``, and widget is below that row. The row
    gets empty room where the content above widget is too low, and for the rest of a step: the view
    moves in steps.
    """
    canvas = frame._parent_canvas
    frame.grid_rowconfigure(row, minsize=0)
    canvas.update_idletasks()
    offset = _offset_in(frame, widget)
    if offset is None:
        return
    step = max(int(float(canvas.cget("yscrollincrement") or 1)), 1)
    top = max(0, math.ceil((offset - place) / step)) * step
    frame.grid_rowconfigure(row, minsize=frame.grid_bbox(0, row)[3] + top - (offset - place))
    canvas.update_idletasks()
    # A page that is too short for this needs an empty part below everything to be able to scroll.
    content = frame.winfo_reqheight() - int(frame.grid_rowconfigure(_ROOM_ROW)["minsize"])
    frame.grid_rowconfigure(_ROOM_ROW, minsize=max(0, top + canvas.winfo_height() - content))
    canvas.update_idletasks()
    left, first, right, last = canvas.bbox("all")
    canvas.configure(scrollregion=(left, first, right, last))
    canvas.yview_moveto(top / max(last - first, 1))
    canvas.update_idletasks()


@contextmanager
def held_in_place(frame: Any, row: int, widgets: Iterable[Any]) -> Iterator[None]:
    """New content in ``row`` moves none of ``widgets`` under a finger or pointer while one is in sight.

    ``frame`` is a CTkScrollableFrame laid out with ``grid``, and the widgets are below that row.
    What is above them goes up instead.
    """
    frame._parent_canvas.update_idletasks()
    places = [(widget, place_in_view(frame, widget)) for widget in widgets]
    yield
    for widget, place in places:
        if place is not None:
            place_at(frame, row, widget, place)
            return
    frame.grid_rowconfigure(row, minsize=0)


class FittedScrollFrame(ctk.CTkScrollableFrame):
    """A scrollable frame that may be low, and has a scroll bar only while something is out of sight.

    Lower content is stretched to the height of the view, so what is packed with
    ``expand`` still fills it.
    """

    def __init__(self, master: Any, **options: Any) -> None:
        super().__init__(master, fg_color="transparent", corner_radius=0, **options)
        self._bar_job: Any = None
        self._scrollbar.configure(height=0)  # it asks for 200 otherwise
        self._scrollbar.grid_remove()  # until something is out of sight
        # Without fixed steps it can stop anywhere, so also with the last line wholly in sight.
        # A step is then a tenth of the view.
        self._parent_canvas.configure(yscrollcommand=self._view_changed, yscrollincrement=0)
        self._parent_canvas.bind("<Configure>", self.stretch, add="+")

    def _view_changed(self, first: str, last: str) -> None:
        self._scrollbar.set(first, last)
        if self._bar_job is None:
            # Not at once: the sizes a new window goes through are not the final ones, and Tk
            # leaves a bar on the screen that is added and removed before it was drawn.
            self._bar_job = self.after(_BAR_DELAY_MS, self._show_or_hide_bar)

    def _show_or_hide_bar(self) -> None:
        self._bar_job = None
        needed = self._parent_canvas.yview() != (0.0, 1.0)
        if needed != bool(self._scrollbar.grid_info()):
            if needed:
                self._scrollbar.grid()
            else:
                self._scrollbar.grid_remove()

    def destroy(self) -> None:
        if self._bar_job is not None:
            self.after_cancel(self._bar_job)
            self._bar_job = None
        super().destroy()

    def stretch(self, _event: Any = None) -> None:
        """Also call this when the content asks for another height: the frame itself does not notice."""
        height = max(self._parent_canvas.winfo_height(), self.winfo_reqheight())
        self._parent_canvas.itemconfigure(self._create_window_id, height=height)

    def scroll(self, steps: int) -> bool:
        """Returns False when there is nothing more that way."""
        before = self._parent_canvas.yview()
        if before == (0.0, 1.0):
            return False
        self._parent_canvas.yview_scroll(steps, "units")
        return self._parent_canvas.yview() != before
