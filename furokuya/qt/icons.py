"""Small monochrome icons, drawn so the Deck and the desktop match.

``icon()`` in the old window returns a Tk image. This module keeps ``drawing``
and ``disc`` only.
"""

import math
import threading
from typing import Dict, List, Tuple

from PIL import Image, ImageDraw

from .theme import COLOR_TEXT_PRIMARY

NAMES = (
    "folder", "archive", "play", "home", "star", "download", "card", "share", "chat", "copy",
    "cover", "wide", "banner", "logo", "square", "triangle", "picture", "letters", "power",
    "warning", "clock", "eye", "half", "undo", "search", "scan", "plus", "close", "back",
    "check", "grid", "list", "sliders",
)

_pil_cache: Dict[Tuple[str, int, str], Image.Image] = {}
_cache_lock = threading.Lock()  # the image provider draws on a loader thread


def _round(x: float, y: float, radius: float, start: int = 0, end: int = 360) -> List[Tuple[float, float]]:
    """Points around a middle, from ``start`` to ``end`` degrees. 0 is at the right, and it goes on clockwise."""
    turns = [math.radians(angle) for angle in range(start, end + 1, 10)]
    return [(x + radius * math.cos(turn), y + radius * math.sin(turn)) for turn in turns]


# Lines through these points of a field of 24 by 24.
_LINES: Dict[str, List[List[Tuple[float, float]]]] = {
    "folder": [[(3, 19.5), (3, 6), (9.5, 6), (11.5, 8.5), (21, 8.5), (21, 19.5), (3, 19.5), (3, 18)]],
    "archive": [[(5, 21), (5, 3), (14, 3), (19, 8), (19, 21), (5, 21), (5, 20)], [(14, 3), (14, 8), (19, 8)], [(9.5, 11), (9.5, 17)]],
    "play": [[(3, 5), (21, 5), (21, 19), (3, 19), (3, 5), (4, 5)], [(10, 9), (15, 12), (10, 15), (10, 9), (11, 9.6)]],
    "home": [[(4, 11), (12, 4), (20, 11), (20, 20), (4, 20), (4, 11), (5, 10.1)]],
    "star": [[
        (12, 3.5), (14.5, 9), (20.5, 9.7), (16.1, 13.8), (17.3, 19.8), (12, 16.8), (6.7, 19.8), (7.9, 13.8),
        (3.5, 9.7), (9.5, 9), (12, 3.5), (12.5, 4.6),
    ]],
    "download": [[(12, 4), (12, 15.5)], [(7, 10.5), (12, 15.5), (17, 10.5)], [(5, 20), (19, 20)]],
    "card": [[(6, 21), (6, 7), (9, 3), (18, 3), (18, 21), (6, 21), (6, 20)], [(11, 3), (11, 7)], [(14.5, 3), (14.5, 7)]],
    "share": [
        [(9, 3), (15, 3), (15, 9), (9, 9), (9, 3), (10, 3)], [(3, 15), (9, 15), (9, 21), (3, 21), (3, 15), (4, 15)],
        [(15, 15), (21, 15), (21, 21), (15, 21), (15, 15), (16, 15)], [(12, 9), (12, 12)],
        [(6, 15), (6, 12), (18, 12), (18, 15)],
    ],
    "chat": [
        [(3, 4), (21, 4), (21, 17), (12, 17), (7.5, 21), (7.5, 17), (3, 17), (3, 4), (4, 4)],
        [(8, 8.5), (16, 8.5)], [(8, 12.5), (13, 12.5)],
    ],
    "copy": [[(8, 8), (20, 8), (20, 21), (8, 21), (8, 8), (9, 8)], [(4, 16), (4, 3), (16, 3)]],
    "cover": [[(6, 3), (18, 3), (18, 21), (6, 21), (6, 3), (7, 3)]],
    "wide": [[(2, 6.5), (22, 6.5), (22, 17.5), (2, 17.5), (2, 6.5), (3, 6.5)]],
    "banner": [[(2, 8.5), (22, 8.5), (22, 15.5), (2, 15.5), (2, 8.5), (3, 8.5)]],
    "logo": [[(4, 19), (4, 5), (12, 14), (20, 5), (20, 19)]],
    "square": [[(4.5, 4.5), (19.5, 4.5), (19.5, 19.5), (4.5, 19.5), (4.5, 4.5), (5.5, 4.5)]],
    "triangle": [[(12, 4), (21, 19.5), (3, 19.5), (12, 4), (12.6, 5)]],
    "picture": [[(3, 5), (21, 5), (21, 19), (3, 19), (3, 5), (4, 5)], [(4, 17), (9, 12), (13, 16), (16, 13), (20, 17)]],
    "letters": [[(5, 8.5), (5, 5), (19, 5), (19, 8.5)], [(12, 5), (12, 19)], [(9, 19), (15, 19)]],
    "power": [[(12, 3), (12, 11.5)], _round(12, 13, 7.5, -50, 230)],
    "warning": [[(12, 4), (21.5, 20), (2.5, 20), (12, 4), (12.6, 5)], [(12, 10), (12, 14.5)], [(12, 16.4), (12, 17.6)]],
    "clock": [_round(12, 12, 8.5, 0, 370), [(12, 7), (12, 12.5), (15.5, 14)]],
    "eye": [
        [(2.5, 12), (6.5, 7.8), (12, 6), (17.5, 7.8), (21.5, 12), (17.5, 16.2), (12, 18), (6.5, 16.2), (2.5, 12), (3.2, 11.2)],
        _round(12, 12, 2.8, 0, 370), [(5, 20), (19, 4)],
    ],
    "half": [_round(12, 12, 8, 0, 370), *([(x, 12 - deep), (x, 12 + deep)] for x, deep in ((5.6, 4), (7.4, 6), (9.2, 7), (11, 7.6)))],
    "undo": [[(8.5, 4.5), (4, 9), (8.5, 13.5)], [(4, 9), (14.5, 9), *_round(14.5, 14, 5, -90, 90), (9, 19)]],
}
_SMOOTH = 4  # drawn this much bigger, then shrunk


def drawing(name: str, size: int = 20, ink: str = COLOR_TEXT_PRIMARY) -> Image.Image:
    """The icon as a picture, clear around its lines."""
    key = (name, size, ink)
    with _cache_lock:
        image = _pil_cache.get(key)
        if image is None:
            big = size * _SMOOTH
            image = Image.new("RGBA", (big, big), f"{ink}00")
            _draw(ImageDraw.Draw(image), name, big, ink)
            image = image.resize((size, size), Image.Resampling.LANCZOS)
            _pil_cache[key] = image
        # A caller may convert the picture. The one in the cache stays as it is.
        return image.copy()


def disc(name: str, size: int, ground: str, ink: str) -> Image.Image:
    """The icon on a round ground of this size."""
    image = Image.new("RGBA", (size * _SMOOTH, size * _SMOOTH), f"{ground}00")
    ImageDraw.Draw(image).ellipse((0, 0, image.width - 1, image.height - 1), fill=ground)
    image = image.resize((size, size), Image.Resampling.LANCZOS)
    sign = drawing(name, round(size * 0.68), ink)
    at = (size - sign.width) // 2
    image.alpha_composite(sign, (at, at))
    return image


def _draw(draw: ImageDraw.ImageDraw, name: str, size: int, ink: str) -> None:
    stroke = max(2 * _SMOOTH, size // 10)
    pad = size * 0.18
    if name in _LINES:
        for points in _LINES[name]:
            draw.line([(x * size / 24, y * size / 24) for x, y in points], fill=ink, width=stroke, joint="curve")
    elif name == "search":
        radius = size * 0.28
        draw.ellipse((pad, pad, pad + radius * 2, pad + radius * 2), outline=ink, width=stroke)
        draw.line((pad + radius * 1.7, pad + radius * 1.7, size - pad, size - pad), fill=ink, width=stroke)
    elif name == "scan":
        unit = size / 24
        around = tuple(value * unit for value in (4, 4, 20, 20))
        draw.arc(around, start=218, end=353, fill=ink, width=stroke)
        draw.arc(around, start=38, end=173, fill=ink, width=stroke)
        for corner in (((3, 4), (3, 9.5), (8.5, 9.5)), ((21, 20), (21, 14.5), (15.5, 14.5))):
            draw.line([(x * unit, y * unit) for x, y in corner], fill=ink, width=stroke, joint="curve")
    elif name == "plus":
        mid = size / 2
        draw.line((pad, mid, size - pad, mid), fill=ink, width=stroke)
        draw.line((mid, pad, mid, size - pad), fill=ink, width=stroke)
    elif name == "close":
        draw.line((pad, pad, size - pad, size - pad), fill=ink, width=stroke)
        draw.line((size - pad, pad, pad, size - pad), fill=ink, width=stroke)
    elif name == "back":
        mid = size / 2
        draw.line(((size * 0.62, pad), (size * 0.34, mid), (size * 0.62, size - pad)), fill=ink, width=stroke, joint="curve")
    elif name == "check":
        points = [(x * size / 24, y * size / 24) for x, y in ((5, 12.5), (10, 17.5), (19.5, 7))]
        draw.line(points, fill=ink, width=stroke, joint="curve")
    elif name == "grid":
        gap = size * 0.14
        cell = (size - pad * 2 - gap) / 2
        for row in (0, 1):
            for col in (0, 1):
                x0 = pad + col * (cell + gap)
                y0 = pad + row * (cell + gap)
                draw.rectangle((x0, y0, x0 + cell, y0 + cell), outline=ink, width=stroke)
    elif name == "list":
        for step in (0.28, 0.5, 0.72):
            y = size * step
            draw.line((pad, y, size - pad, y), fill=ink, width=stroke)
    elif name == "sliders":
        knob = size * 0.11
        for y, x in ((size * 0.32, size * 0.66), (size * 0.68, size * 0.34)):
            draw.line((pad, y, x - knob, y), fill=ink, width=stroke)
            draw.line((x + knob, y, size - pad, y), fill=ink, width=stroke)
            draw.ellipse((x - knob, y - knob, x + knob, y + knob), outline=ink, width=stroke)
    else:
        draw.ellipse((pad, pad, size - pad, size - pad), outline=ink, width=stroke)
