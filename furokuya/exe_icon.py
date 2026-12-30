"""The icon inside a Windows program, as Windows shows it: the first group of icons, in its largest size.

Only the few kilobytes that lead there are read, so a program on a network share costs little.
Any other file, and any that is damaged, simply has none.
"""

from __future__ import annotations

import io
import logging
import struct
from pathlib import Path
from typing import BinaryIO, List, Optional, Tuple

from PIL import Image

from .pictures import open_picture

__all__ = ["ICON_SIZE", "icon_png", "png_of_icon"]

logger = logging.getLogger(__name__)

# Steam's list draws icons at 20 pixels, or at 40 on a sharp screen, and keeps each in memory.
ICON_SIZE = 64

_ICON, _GROUP = 3, 14  # kinds of resources
_MORE = 0x80000000  # an entry of the resource table that leads to another table
_MAX_ENTRIES = 4096
_MAX_ICON_BYTES = 4 * 1024 * 1024


class _Program:
    """The resources of a Windows program. Raises ValueError or struct.error for anything else."""

    def __init__(self, file: BinaryIO):
        self._file = file
        head = self._read(0, 64)
        if head[:2] != b"MZ":
            raise ValueError("not a Windows program")
        start = struct.unpack_from("<I", head, 60)[0]
        signature, sections, options = struct.unpack("<4s2xH12xH2x", self._read(start, 24))
        if signature != b"PE\0\0":
            raise ValueError("not a Windows program")
        table = self._read(start + 24 + options, 40 * min(sections, 96))
        # (address, size, place in the file) of each part of the program
        self._parts: List[Tuple[int, int, int]] = []
        self._resources: Optional[int] = None
        for at in range(0, len(table), 40):
            name, _size, address, stored, place = struct.unpack_from("<8sIIII", table, at)
            self._parts.append((address, stored, place))
            if name.rstrip(b"\0") == b".rsrc":
                self._resources = place

    def _read(self, place: int, size: int) -> bytes:
        self._file.seek(place)
        data = self._file.read(size)
        if len(data) != size:
            raise ValueError("the program ends too early")
        return data

    def _entries(self, table: int) -> List[Tuple[int, int]]:
        """``(name or number, where it leads)`` of a resource table. Named ones come first, as Windows sorts them."""
        assert self._resources is not None
        named, numbered = struct.unpack("<12xHH", self._read(self._resources + table, 16))
        count = min(named + numbered, _MAX_ENTRIES)
        data = self._read(self._resources + table + 16, 8 * count)
        return [struct.unpack_from("<II", data, 8 * at) for at in range(count)]

    def resource(self, kind: int, number: Optional[int] = None) -> bytes:
        """The resource with this number, or the first one of its kind."""
        if self._resources is None:
            raise ValueError("the program has no resources")
        kinds = dict(self._entries(0))
        found = self._entries(kinds[kind] & ~_MORE) if kind in kinds else []
        place = next((leads for name, leads in found if number in (None, name)), None)
        if place is None:
            raise ValueError("the program has no icon")
        if place & _MORE:  # one for each language
            place = self._entries(place & ~_MORE)[0][1]
        address, size = struct.unpack("<II", self._read(self._resources + place, 8))
        if size > _MAX_ICON_BYTES:
            raise ValueError("the icon is too large")
        for begins, stored, at in self._parts:
            if begins <= address < begins + stored:
                return self._read(at + address - begins, size)
        raise ValueError("the icon is outside the program")


def _icon_file(file: BinaryIO) -> bytes:
    """The largest icon of the first group, as an .ico file."""
    program = _Program(file)
    group = program.resource(_GROUP)
    count = struct.unpack_from("<H", group, 4)[0]
    # width, height, colours, 0, planes, bits, size, number. A width of 0 stands for 256.
    icons = [struct.unpack_from("<BBBBHHIH", group, 6 + 14 * at) for at in range(count)]
    if not icons:
        raise ValueError("the program has no icon")
    best = max(icons, key=lambda icon: (icon[0] or 256, icon[5]))
    data = program.resource(_ICON, best[7])
    return struct.pack("<HHHBBBBHHII", 0, 1, 1, *best[:6], len(data), 22) + data


def png_of_icon(picture: Image.Image) -> bytes:
    """A picture in the form Steam gets for an icon: a PNG, at most 64 pixels wide and high."""
    small = picture.convert("RGBA")
    small.thumbnail((ICON_SIZE, ICON_SIZE), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    small.save(buffer, format="PNG")
    return buffer.getvalue()


def icon_png(program: Path) -> Optional[bytes]:
    """The icon of a Windows program as a PNG, or None when it has none."""
    try:
        with open(program, "rb") as file:
            data = _icon_file(file)
        with open_picture(data) as picture:
            return png_of_icon(picture)
    except (OSError, ValueError, IndexError, struct.error) as exc:
        logger.info("No icon in %s: %s", program, exc)
    except Exception as exc:  # Pillow raises many kinds for damaged data
        logger.info("The icon in %s cannot be read: %s", program, exc)
    return None
