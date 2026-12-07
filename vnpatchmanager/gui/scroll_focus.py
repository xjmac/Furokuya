"""Keeps the pad-focused widget inside the visible part of a CTkScrollableFrame."""

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

_PADDING = 20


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
