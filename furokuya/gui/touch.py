"""Tap and drag handling for touch screens (gamescope turns touch into pointer events).

A card opens on release, and only when the pointer barely moved. A larger
movement scrolls the list by dragging instead of opening whatever card the
finger landed on.
"""

from typing import Any, Callable, Optional

from ..steamos_helper import SteamOSHelper

TAP_SLOP = 10  # pixels the pointer may move and still count as a tap


class TapDrag:
    """Press/motion/release state for one tappable card."""

    def __init__(self, on_tap: Callable[[], None], canvas: Any = None, slop: int = TAP_SLOP):
        self.on_tap = on_tap
        self.canvas = canvas
        self.slop = slop
        self._start: Optional[tuple[int, int]] = None
        self._top = 0.0
        self.dragging = False

    def press(self, event: Any = None):
        self._start = (int(getattr(event, "x_root", 0)), int(getattr(event, "y_root", 0)))
        self.dragging = False
        self._top = 0.0
        if self.canvas is not None:
            try:
                self._top = float(self.canvas.yview()[0])
            except Exception:
                self._top = 0.0

    def motion(self, event: Any = None):
        if self._start is None:
            return
        dx = int(getattr(event, "x_root", 0)) - self._start[0]
        dy = int(getattr(event, "y_root", 0)) - self._start[1]
        if not self.dragging:
            if abs(dx) <= self.slop and abs(dy) <= self.slop:
                return
            self.dragging = True
        canvas = self.canvas
        if canvas is None:
            return
        try:
            bbox = canvas.bbox("all")
            if not bbox:
                return
            total = bbox[3] - bbox[1]
            if total <= canvas.winfo_height() or total <= 0:
                return
            canvas.yview_moveto(max(0.0, min(1.0, self._top - dy / total)))
        except Exception:
            return

    def release(self, event: Any = None):
        start, self._start = self._start, None
        was_drag, self.dragging = self.dragging, False
        if start is None or was_drag:
            return
        self.on_tap()


def bind_tap_recursive(widget: Any, on_tap: Callable[[], None], canvas: Any = None) -> TapDrag:
    """Binds tap-on-release and drag-to-scroll on a widget and all its children."""
    handler = TapDrag(on_tap, canvas)

    def _bind(w: Any):
        w.bind("<ButtonPress-1>", handler.press, add="+")
        w.bind("<B1-Motion>", handler.motion, add="+")
        w.bind("<ButtonRelease-1>", handler.release, add="+")
        for child in w.winfo_children():
            _bind(child)

    _bind(widget)
    return handler


def open_keyboard_on_tap(entry: Any, on_tap: Optional[Callable[[], None]] = None) -> None:
    """A tap in a text field opens Steam's keyboard, also when the field has the focus already.

    Only a tap: the pad moves the focus through the fields without wanting to type in each.
    """

    def _tapped(_event: Any = None) -> None:
        if on_tap is not None:
            on_tap()
        SteamOSHelper.show_onscreen_keyboard()

    entry.bind("<Button-1>", _tapped, add="+")


def hear_the_mouse(widget: Any, moved: Callable[[Any], None]) -> None:
    """Tk tells only the widget right below the pointer."""
    widget.bind("<Motion>", moved, add="+")
    for child in widget.winfo_children():
        hear_the_mouse(child, moved)
