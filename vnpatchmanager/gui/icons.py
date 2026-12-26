"""Small monochrome icons drawn with Pillow so the Deck and the desktop match."""

from typing import Dict, Tuple

from PIL import Image, ImageDraw
import customtkinter as ctk

_pil_cache: Dict[Tuple[str, int], Image.Image] = {}
_INK = (248, 250, 252, 255)
_SMOOTH = 4  # drawn this much bigger, then shrunk


def icon(name: str, size: int = 20) -> ctk.CTkImage:
    """Return a CTkImage for the current Tk interpreter. PIL bitmaps are cached."""
    key = (name, size)
    image = _pil_cache.get(key)
    if image is None:
        big = size * _SMOOTH
        image = Image.new("RGBA", (big, big), (*_INK[:3], 0))
        _draw(ImageDraw.Draw(image), name, big)
        image = image.resize((size, size), Image.Resampling.LANCZOS)
        _pil_cache[key] = image
    return ctk.CTkImage(light_image=image, dark_image=image, size=(size, size))


def _draw(draw: ImageDraw.ImageDraw, name: str, size: int) -> None:
    ink = _INK
    stroke = max(2 * _SMOOTH, size // 10)
    pad = size * 0.18
    if name == "search":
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
