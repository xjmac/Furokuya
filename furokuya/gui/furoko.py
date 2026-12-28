"""Furoko, who works at Furokuya: on the covers of games without art, and on the page of a game.

Her pictures are in ``pictures/furoko``. ``cover-*`` have no words, because she says the title.
``stage-*`` go across the window, and ``ground-*`` are the same without her. ``pose-*`` stand in
front of the picture of a game: they are as high as it is and know their place in it.
"""

import functools
import re
import zlib
from pathlib import Path
from typing import List, NamedTuple, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .look import FONT_FOLDER, fullest_part
from .theme import COLOR_CANVAS, COLOR_HINT_BAR, COLOR_ON_PRIMARY, COLOR_PRIMARY, COLOR_TEXT_PRIMARY

Size = Tuple[int, int]

PICTURES = Path(__file__).resolve().parent / "pictures" / "furoko"
PATCHING, DONE, QUESTION, WORRIED = "patching", "done", "question", "worried"

_TITLE_FONT = PICTURES / "MochiyPopOne-Kana.ttf"  # without kanji, which would make it 80 times as large
_SPEECH_FONT = PICTURES / "ZenMaruGothic-Latin.ttf"
_OTHER_FONT = FONT_FOLDER / "ZenKakuGothicNew-Bold.ttf"
_COVER: Size = (600, 900)
_LEAST_HEIGHT = 110  # in a flatter picture nothing of her could be made out


class _Look(NamedTuple):
    name: str
    short: str  # where the title stands beside or below the cover
    before_title: str


_LOOKS = (
    _Look("sign", "No artwork found!", "No artwork found for"),
    _Look("search", "I looked everywhere!", "I looked everywhere for"),
    _Look("painter", "Not painted yet!", "I haven't painted it yet:"),
    _Look("crayon", "I drew it myself!", "I drew this one myself!"),
    _Look("sleep", "Zzz... no artwork...", "Zzz... no cover yet for"),
    _Look("peek", "Nothing here yet!", "There's nothing on"),
)


def _look_of(app_id: str) -> _Look:
    """A game keeps its picture, also after a restart."""
    return _LOOKS[zlib.crc32(str(app_id).encode()) % len(_LOOKS)]


@functools.lru_cache(maxsize=8)
def _opened(name: str) -> Image.Image:
    with Image.open(PICTURES / name) as picture:
        return picture.convert("RGBA" if name.endswith(".webp") else "RGB")


def cover(app_id: str, size: Size) -> Image.Image:
    """Stands in for missing art. She says so, except on the flat slice in a row of the list."""
    look, flat = _look_of(app_id), size[0] > size[1]
    # In a flat slice her face has to be seen.
    return ImageOps.fit(
        _opened(f"cover-{look.name}.jpg") if flat else _saying_so(look), size, Image.Resampling.LANCZOS,
        centering=(0.5, 0.22 if flat else 0.5),
    )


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
    return ImageOps.fit(picture, size, Image.Resampling.BICUBIC, centering=(fullest_part(picture, size), 0.3))


@functools.lru_cache(maxsize=4)
def _in_front(pose: str, height: int) -> Tuple[Image.Image, int]:
    """Her with a soft shadow around her, in this height, and how wide the shadow is."""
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


def standing_in(picture: Image.Image, pose: str) -> Image.Image:
    """A copy of the picture of a game with her in front of it, near the right end."""
    width, height = picture.size
    if height < _LEAST_HEIGHT:
        return picture
    layer, edge = _in_front(pose, height)
    shown = picture.convert("RGB")
    shown.paste(layer, (width - layer.width + edge - round(height * 0.17), 0), layer)
    return shown


# ------------------------------------------------------------ what she says


def _title_font(title: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(_TITLE_FONT if _in_title_font(title) else _OTHER_FONT), size)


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
    for size in range(66, 29, -2):
        font = _title_font(title, size)
        lines = _lines(title, font, width)
        if len(lines) <= (2 if size >= 44 else 3):
            return font, lines
    last = lines[2]
    while font.getlength(last + "…") > width:
        last = last[:-1]
    return font, [*lines[:2], last.rstrip(" ,.:;-") + "…"]


def _speaking(picture: Image.Image, words: str, size: int, title: str, foot: int) -> Image.Image:
    """A text box as in a visual novel. It grows upwards from ``foot``. All sizes are those of ``_COVER``."""
    left, right, inside = 22, _COVER[0] - 22, 26
    room = right - left - 2 * inside
    speech = ImageFont.truetype(str(_SPEECH_FONT), size)
    rows = [(line, speech, COLOR_TEXT_PRIMARY, size * (1.3 if title else 1.2)) for line in _lines(words, speech, room)]
    if title:
        large, lines = _title_lines(title, room)
        rows += [(line, large, COLOR_PRIMARY, large.size * 1.18) for line in lines]
    top = int(foot - sum(row[3] for row in rows) - 2 * inside - 8)
    box = Image.new("RGBA", picture.size)
    draw = ImageDraw.Draw(box)
    draw.rounded_rectangle((left, top, right, foot), 22, COLOR_CANVAS + "EE", COLOR_PRIMARY, 4)
    name = ImageFont.truetype(str(_SPEECH_FONT), 38)
    wide = name.getlength("Furoko") + 40
    draw.rounded_rectangle((left + 22, top - 30, left + 22 + wide, top + 27), 14, COLOR_PRIMARY)
    draw.text((left + 22 + wide / 2, top - 2), "Furoko", COLOR_ON_PRIMARY, name, anchor="mm")
    y = top + inside + 14.0
    for line, font, color, step in rows:
        draw.text((left + inside, y + step / 2), line, color, font, anchor="lm")
        y += step
    return Image.alpha_composite(picture.convert("RGBA"), box).convert("RGB")
