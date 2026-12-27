"""How big the covers and rows of the library are, for the width it has."""

from dataclasses import dataclass
from typing import Tuple

RING_WIDTH = 4  # the white line around the game with the focus
RING_SPACE = 9  # from a cover to the outer edge of that line
STRIP_HEIGHT = 28
STRIP_OVERHANG = 4  # how far the status strip sticks out of the cover on either side

COMPACT_BELOW = 1150  # the small desktop window; full screen on a Deck is 1280 wide
_COLUMNS_MIN = 3

STAGE_STATUS = (72, 64)  # its row with the button and the status, in a large and in a compact window
_STAGE_MIN = 225  # with less there is no room for a title above the strip
_BELOW_THE_LIBRARY = 44  # the row of button hints
_COVER_SHAPE = 1.345  # height by width


@dataclass(frozen=True)
class LibraryLayout:
    compact: bool
    margin: int  # from the side of the window to the covers
    columns: int
    cover: Tuple[int, int]
    gap: Tuple[int, int]  # between the rings of two neighbours
    thumb: Tuple[int, int]  # the slice of the cover in a row of the list
    strip_width: int  # in a row of the list
    staged: bool = False  # the selected game is shown large above the covers, which are bare then


def is_compact(width: float) -> bool:
    return width < COMPACT_BELOW


def stage_height(width: float, height: float) -> int:
    """From the top of a window of this size to the lower end of the stage. The bar of the library lies on it."""
    return round(height * 0.485) if is_compact(width) else round(min(height * 0.53, width * 0.36))


def layout_for(width: float, height: float = 0) -> LibraryLayout:
    """The layout for a library of this width, in the units of customtkinter (before scaling).

    With the ``height`` of the window there is a stage, if a whole row of covers has room below it.
    """
    if height:
        layout, stage = _layout(width, staged=True), stage_height(width, height)
        if stage >= _STAGE_MIN and height - stage - _BELOW_THE_LIBRARY >= layout.cover[1] + 2 * RING_SPACE:
            return layout
    return _layout(width, staged=False)


def _layout(width: float, staged: bool) -> LibraryLayout:
    compact = is_compact(width)
    if staged:
        margin, between, smallest = (24, 18, 136) if compact else (32, 22, 174)
    else:
        margin, between, smallest = (24, 18, 158) if compact else (32, 20, 200)
    room = int(width) - 2 * margin + between
    columns = max(_COLUMNS_MIN, room // smallest)
    cover = max(80, room // columns - between)
    return LibraryLayout(
        compact=compact,
        margin=margin,
        columns=columns,
        cover=(cover, round(cover * _COVER_SHAPE)),
        gap=(between - 2 * RING_SPACE, 0 if compact else 4),
        thumb=(108, 50) if compact else (132, 56),
        strip_width=176 if compact else 196,
        staged=staged,
    )
