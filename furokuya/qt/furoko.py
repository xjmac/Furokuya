"""Which picture stands in for a game that has no cover.

A game keeps the same picture, also after a restart, and she says so on it.
"""

from __future__ import annotations

import functools
import re
import zlib
from typing import List, NamedTuple, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .files import package_file
from .look import fullest_part
from .theme import COLOR_CANVAS, COLOR_HINT_BAR, COLOR_ON_PRIMARY, COLOR_PRIMARY, COLOR_TEXT_PRIMARY

Size = Tuple[int, int]

PATCHING, DONE, QUESTION, WORRIED = "patching", "done", "question", "worried"
LEAST_HEIGHT = 110  # in a flatter picture nothing of her could be made out

LOOKS = ("sign", "search", "painter", "crayon", "sleep", "peek")
SPEECH = (
    "No artwork found!",
    "I looked everywhere!",
    "Not painted yet!",
    "I drew it myself!",
    "Zzz... no artwork...",
    "Nothing here yet!",
)

_COVER: Size = (600, 900)
_TITLE_FONT = "MochiyPopOne-Kana.ttf"
_SPEECH_FONT = "ZenMaruGothic-Latin.ttf"


class _Look(NamedTuple):
    name: str
    short: str
    before_title: str


_LOOKS = tuple(
    _Look(name, speech, before)
    for name, speech, before in zip(
        LOOKS,
        SPEECH,
        (
            "No artwork found for",
            "I looked everywhere for",
            "I haven't painted it yet:",
            "I drew this one myself!",
            "Zzz... no cover yet for",
            "There's nothing on",
        ),
    )
)


def look_name(app_id: str) -> str:
    """The pose this game always gets."""
    return LOOKS[zlib.crc32(str(app_id).encode()) % len(LOOKS)]


def _look_of(app_id: str) -> _Look:
    return _LOOKS[zlib.crc32(str(app_id).encode()) % len(_LOOKS)]


@functools.lru_cache(maxsize=16)
def _opened(name: str) -> Image.Image:
    with Image.open(package_file("pictures", "furoko", name)) as picture:
        return picture.convert("RGBA" if name.endswith(".webp") else "RGB")


def saying(name: str) -> Image.Image:
    """The poster of this pose, with what she says already drawn. One per pose."""
    look = next(one for one in _LOOKS if one.name == name)
    return _saying_so(look)


@functools.lru_cache(maxsize=len(_LOOKS))
def _saying_so(look: _Look) -> Image.Image:
    # The status of the game lies across the lower fifth of the cover.
    return _speaking(_opened(f"cover-{look.name}.jpg"), look.short, 50, "", foot=690)


def titled_cover(title: str, size: Size) -> Image.Image:
    """The cover of a game that is not in the library yet, with the title in what she says."""
    look = _LOOKS[0]
    picture = _speaking(_opened(f"cover-{look.name}.jpg"), look.before_title if title else look.short, 38, title, foot=870)
    return ImageOps.fit(picture, size, Image.Resampling.LANCZOS)


def backdrop(app_id: str, size: Size, with_her: bool = True) -> Image.Image:
    """The picture across the window for a game without art. She is at the right, and the left has room for a title."""
    name = f"{'stage' if with_her else 'ground'}-{_look_of(app_id).name}.jpg"
    picture = _opened(name)
    if size[0] < 1 or size[1] < 1:
        return picture
    return ImageOps.fit(picture, size, Image.Resampling.BICUBIC, centering=(fullest_part(picture, size), 0.3))


@functools.lru_cache(maxsize=4)
def in_front(pose: str, height: int) -> Tuple[Image.Image, int]:
    """Her with a soft shadow around her, in this height, and how wide the shadow is. She stands in a picture."""
    whole = _opened(f"pose-{pose}.webp")
    her = whole.convert("RGBa").resize((round(height * whole.width / whole.height), height), Image.Resampling.LANCZOS)
    edge = max(height // 9, 4)
    around = Image.new("L", (her.width + 2 * edge, height + 2 * edge))
    around.paste(her.getchannel("a"), (edge, edge))
    small = around.resize((max(around.width // 4, 1), max(around.height // 4, 1)), Image.Resampling.BOX)
    around = small.filter(ImageFilter.GaussianBlur(height / 100)).resize(around.size, Image.Resampling.BICUBIC)
    layer = Image.new("RGBA", around.size, COLOR_HINT_BAR)
    layer.putalpha(around.point([round(value * 0.75) for value in range(256)]))
    layer.alpha_composite(her.convert("RGBA"), (edge, edge))
    return layer.crop((0, edge, layer.width, edge + height)), edge


def _title_font(title: str, size: int) -> ImageFont.FreeTypeFont:
    face = _TITLE_FONT if _in_title_font(title) else "ZenKakuGothicNew-Bold.ttf"
    folder = "furoko" if face == _TITLE_FONT else ""
    path = package_file("pictures", "furoko", face) if folder else package_file("fonts", face)
    return ImageFont.truetype(str(path), size)


def _in_title_font(title: str) -> bool:
    """Latin and kana. The ranges are the ones the font was cut down to."""
    return all(
        "\x20" <= char <= "\x7e" or "\xa0" <= char <= "\u017f" or "\u2010" <= char <= "\u2026"
        or char in "\u2030\u2032\u2033\u20ac\u2122" or "\u3000" <= char <= "\u30ff" or "\uff01" <= char <= "\uff9d"
        for char in title
    )


def _lines(text: str, font: ImageFont.FreeTypeFont, width: float) -> List[str]:
    lines, line = [], ""
    for word in re.findall(r"\S+\s*", text):
        # Japanese has no spaces, so a word can be longer than the line.
        for piece in [word] if font.getlength(word.rstrip()) <= width else word:
            if line and font.getlength((line + piece).rstrip()) > width:
                lines.append(line.rstrip())
                line = ""
            line += piece
    return [*lines, line.rstrip()] if line.strip() else lines


def _title_lines(title: str, width: float) -> Tuple[ImageFont.FreeTypeFont, List[str]]:
    """As large as it can be on two lines, or on three small ones."""
    font = _title_font(title, 30)
    lines = [title]
    for size in range(66, 29, -2):
        font = _title_font(title, size)
        lines = _lines(title, font, width)
        if len(lines) <= (2 if size >= 44 else 3):
            return font, lines
    last = lines[2] if len(lines) > 2 else lines[-1]
    while font.getlength(last + "…") > width and last:
        last = last[:-1]
    return font, [*lines[:2], last.rstrip(" ,.:;-") + "…"]


def _speaking(picture: Image.Image, words: str, size: int, title: str, foot: int) -> Image.Image:
    """A text box as in a visual novel. It grows upwards from ``foot``. All sizes are those of the poster."""
    left, right, inside = 22, _COVER[0] - 22, 26
    room = right - left - 2 * inside
    speech = ImageFont.truetype(str(package_file("pictures", "furoko", _SPEECH_FONT)), size)
    rows = [(line, speech, COLOR_TEXT_PRIMARY, size * (1.3 if title else 1.2)) for line in _lines(words, speech, room)]
    if title:
        large, lines = _title_lines(title, room)
        rows += [(line, large, COLOR_PRIMARY, large.size * 1.18) for line in lines]
    top = int(foot - sum(row[3] for row in rows) - 2 * inside - 8)
    box = Image.new("RGBA", picture.size)
    draw = ImageDraw.Draw(box)
    draw.rounded_rectangle((left, top, right, foot), 22, COLOR_CANVAS + "EE", COLOR_PRIMARY, 4)
    name = ImageFont.truetype(str(package_file("pictures", "furoko", _SPEECH_FONT)), 38)
    wide = name.getlength("Furoko") + 40
    draw.rounded_rectangle((left + 22, top - 30, left + 22 + wide, top + 27), 14, COLOR_PRIMARY)
    draw.text((left + 22 + wide / 2, top - 2), "Furoko", COLOR_ON_PRIMARY, name, anchor="mm")
    y = top + inside + 14.0
    for line, font, color, step in rows:
        draw.text((left + inside, y + step / 2), line, color, font, anchor="lm")
        y += step
    return Image.alpha_composite(picture.convert("RGBA"), box).convert("RGB")
