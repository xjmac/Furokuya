"""The rows, buttons, switches, pictures and fields that the pages with a column are made of.

Each function says how high a part is or what QML draws of it. The colours are names of the ``Look`` it has.
"""

from __future__ import annotations

import logging
import queue
import threading
from pathlib import Path
from typing import Any, Dict, NamedTuple, Optional, Sequence, Tuple

from PIL import Image, ImageOps

from ..pictures import open_picture
from .look import Font, broken, line_height, shortened, text_width
from .theme import (
    COLOR_CANVAS,
    COLOR_ELEVATION_1,
    COLOR_ELEVATION_2,
    COLOR_ON_PRIMARY,
    COLOR_ON_SELECTED,
    COLOR_PRIMARY,
    COLOR_PRIMARY_HOVER,
    COLOR_SELECTED,
    COLOR_SELECTED_HOVER,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
)

logger = logging.getLogger(__name__)

RING_SPACE = 5  # from a row to the outer edge of the ring around it
ONE_LINE = 28  # the height of a text with one line
BOX = 30  # the box with the tick
MAX_PICTURE_BYTES = 40 * 1024 * 1024
_NAME_HEIGHT = 20  # of the file name below a picture


class Look(NamedTuple):
    ground: str
    hover: str
    ink: str
    soft: str  # the note and the line below


PLAIN = Look(COLOR_ELEVATION_1, COLOR_ELEVATION_2, COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY)
CARD = PLAIN._replace(hover=COLOR_ELEVATION_1)  # only says something
MAIN = Look(COLOR_PRIMARY, COLOR_PRIMARY_HOVER, COLOR_ON_PRIMARY, COLOR_ON_PRIMARY)
PLACE = Look(COLOR_CANVAS, COLOR_ELEVATION_2, COLOR_TEXT_SECONDARY, COLOR_TEXT_SECONDARY)
CHOSEN = Look(COLOR_SELECTED, COLOR_SELECTED_HOVER, COLOR_ON_SELECTED, COLOR_ON_SELECTED)
# A file that is only shown, so that the user knows the folder again
QUIET = Look(COLOR_CANVAS, COLOR_CANVAS, COLOR_TEXT_SECONDARY, COLOR_TEXT_SECONDARY)


def row(
    symbol: str,
    name: str,
    *,
    width: int,
    size: int,
    look: Look = PLAIN,
    note: str = "",
    below: str = "",
    above: str = "",
    does: str = "",
    sign: int = 0,
    ticked: Optional[bool] = None,
    picture: str = "",
    picture_size: Tuple[int, int] = (0, 0),
) -> Dict[str, Any]:
    """An icon and a name, at the right end a note or what a press does, and perhaps a line below or above the name.

    ``width`` is without the room for the ring. ``sign`` is the room for a picture in place of the icon,
    and ``picture`` the address of it. With ``ticked`` there is a box at the end.
    """
    big = size + 12 if below else 24
    small = max(size - 4, 14)
    end = Font(max(size - 2, 14), bold=True) if does else Font(small)
    place = max(big, sign)
    last = does or note
    room = width - 20 - place - 16 - 20 - (text_width(end, last) + 16 if last else 0) - (BOX + 20 if ticked is not None else 0)
    return {
        **_colors(look),
        "icon": symbol, "iconSize": big, "place": place,
        "name": shortened(Font(size, bold=look is not QUIET), name, room), "size": size, "bold": look is not QUIET,
        "below": shortened(Font(small), below, room) if below else "", "above": above, "small": small,
        "end": last, "endSize": end.size, "does": bool(does),
        "boxed": ticked is not None, "ticked": bool(ticked),
        "picture": picture, "pictureWidth": picture_size[0], "pictureHeight": picture_size[1],
    }


def toggle(
    name: str, on: bool, *, width: int, size: int, look: Look = PLAIN, below: str = "", symbol: str = ""
) -> Dict[str, Any]:
    """A switch at the end of its name. A press anywhere on it turns it on or off."""
    big = size + 12 if below else 24  # in line with a row beside it
    small = max(size - 4, 14)
    room = width - (big + 16 if symbol else 0) - 110
    return {
        **_colors(look),
        "icon": symbol, "iconSize": big, "name": name, "size": size, "on": on,
        "below": shortened(Font(small), below, room) if below else "", "small": small,
    }


def marked(pieces: Sequence[Tuple[str, bool]], width: int, size: int) -> Dict[str, Any]:
    """A text that is broken into lines, on a dark ground. The pieces with True are pink. ``height`` is that of all of it."""
    font, text = Font(size), "".join(piece for piece, _pink in pieces)
    line, found, top = line_height(font), [], 6
    lines = broken(font, text, width - 28)
    for number, (begin, end) in enumerate(lines):
        above = 3 if number else 4
        high = above + line + (3 if number < len(lines) - 1 else 4)
        at, left = 0, 14
        for piece, pink in pieces:
            shown = text[max(at, begin):min(at + len(piece), end)]
            at += len(piece)
            if shown:
                wide = text_width(font, shown)
                found.append({"text": shown, "pink": pink, "x": left, "y": top, "width": wide, "height": high, "above": above})
                left += wide
        top += high
    return {"pieces": found, "size": size, "height": top + 6}


def _colors(look: Look) -> Dict[str, str]:
    return {"ground": look.ground, "hover": look.hover, "ink": look.ink, "soft": look.soft}


def button_width(text: str, size: int) -> int:
    """With the room for the ring."""
    return text_width(Font(size, bold=True), text) + 56 + 2 * RING_SPACE


def picture_height(high: int) -> int:
    """Of a card with a picture this high, the ring around it and the file name below."""
    return high + 2 * RING_SPACE + _NAME_HEIGHT


def picture(name: str, size: Tuple[int, int], url: str = "", missing: bool = False, mark: str = "") -> Dict[str, Any]:
    """A picture with its file name. It is loaded later, and stands on a dark ground when it has another shape."""
    return {
        "name": shortened(Font(14), name, size[0]), "wide": size[0], "high": size[1],
        "url": url, "missing": missing, "mark": mark,
    }


def load_pictures(
    files: Sequence[Path], size: Tuple[int, int], stop: threading.Event, results: "queue.SimpleQueue[Any]"
) -> None:
    """For a thread of its own: puts ``(index, picture or None)`` into ``results`` for each file."""
    for index, path in enumerate(files):
        if stop.is_set():
            return
        results.put((index, small_picture(path, size)))


def small_picture(path: Path, size: Tuple[int, int]) -> Optional[Image.Image]:
    try:
        if path.stat().st_size > MAX_PICTURE_BYTES:
            return None
        with open_picture(path.read_bytes()) as opened:
            opened.draft("RGB", size)  # a JPEG is decoded much faster this way
            small = ImageOps.exif_transpose(opened)
            small.thumbnail(size, Image.Resampling.BICUBIC)
            return small.convert("RGBA")
    except (OSError, ValueError, SyntaxError, MemoryError) as exc:  # Pillow raises SyntaxError for a broken PNG
        logger.debug("No small picture of %s: %s", path, exc)
        return None
