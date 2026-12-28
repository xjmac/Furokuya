"""Keeps the pad-focused widget inside the visible part of a CTkScrollableFrame."""

import logging
from typing import Any, Callable, Optional

import customtkinter as ctk

logger = logging.getLogger(__name__)

_PADDING = 20
_BAR_DELAY_MS = 20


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


class FittedScrollFrame(ctk.CTkScrollableFrame):
    """A scrollable frame that may be low, and has a scroll bar only while something is out of sight.

    Lower content is stretched to the height of the view, so what is packed with
    ``expand`` still fills it.
    """

    moved: Optional[Callable[[], None]] = None  # called when it has scrolled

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
        if self.moved is not None:
            self.moved()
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
        # Now, and not with the next event: something may be scrolled into view before that.
        self._parent_canvas.configure(scrollregion=self._parent_canvas.bbox("all"))

    def scroll(self, steps: int) -> bool:
        """Returns False when there is nothing more that way."""
        before = self._parent_canvas.yview()
        if before == (0.0, 1.0):
            return False
        self._parent_canvas.yview_scroll(steps, "units")
        return self._parent_canvas.yview() != before
