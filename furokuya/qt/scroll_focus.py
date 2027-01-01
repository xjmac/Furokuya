"""Keep the focused item inside the visible part of a list.

The view moves only far enough to show the item, with a little room around it.
Content that already fits, or an item that is already inside, is left where it is.
"""

from typing import Optional

PADDING = 20


def scroll_into_view(
    offset: float,
    item_y: float,
    item_h: float,
    view_h: float,
    content_h: float,
    padding: float = PADDING,
) -> Optional[float]:
    """The new scroll offset, or None when the view should stay.

    ``offset`` is the top of the visible part, in the same coordinates as ``item_y``.
    """
    if view_h <= 1 or content_h <= view_h or item_h <= 0:
        return None
    top = offset
    bottom = offset + view_h
    if item_y < top + padding:
        target = max(0.0, item_y - padding)
    elif item_y + item_h > bottom - padding:
        target = min(content_h - view_h, item_y + item_h + padding - view_h)
    else:
        return None
    if abs(target - offset) < 0.5:
        return None
    return target


def scroll_units(view_h: float, steps: float) -> float:
    """How far ``steps`` units go. One unit is a tenth of the view, and the library moves three."""
    if view_h <= 1:
        return 0.0
    return steps * (view_h / 10.0)
