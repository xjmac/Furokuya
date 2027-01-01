"""Text measurement and the pictures the library builds from a cover.

The old window also pushed these colours into customtkinter. Qt reads the
``Theme`` object instead, so that part is not here.
"""

import functools
import operator
from bisect import bisect_right
from dataclasses import dataclass
from itertools import accumulate
from typing import Dict, List, Tuple

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from .files import package_file
from .theme import (
    COLOR_CANVAS,
    COLOR_ELEVATION_2,
    COLOR_HINT_BAR,
    COLOR_PRIMARY,
    COLOR_TRACK,
    STRIP_PATCHED,
)

FONT_FAMILY = "Zen Kaku Gothic New"


@dataclass(frozen=True)
class Font:
    """A size in pixels. Medium is the normal weight; bold is the other file."""

    size: int
    bold: bool = False


_faces: Dict[Tuple[int, bool], ImageFont.FreeTypeFont] = {}


def _face(font: Font) -> ImageFont.FreeTypeFont:
    key = (font.size, font.bold)
    face = _faces.get(key)
    if face is None:
        name = "ZenKakuGothicNew-Bold.ttf" if font.bold else "ZenKakuGothicNew-Medium.ttf"
        face = ImageFont.truetype(str(package_file("fonts", name)), font.size)
        _faces[key] = face
    return face


@functools.lru_cache(maxsize=8192)
def text_width(font: Font, text: str) -> int:
    """How wide this text is in the package font, in pixels."""
    return round(_face(font).getlength(text))


def line_height(font: Font) -> int:
    """The height of one line, from the top of the letters to the bottom."""
    ascent, descent = _face(font).getmetrics()
    return max(1, round(ascent + descent))


def block_height(font: Font, text: str, width: int) -> int:
    """How tall this text is when wrapped to this width."""
    lines = wrapped(font, text, max(1, width))
    return max(line_height(font), len(lines) * line_height(font))


def wrapped(font: Font, text: str, width: int) -> List[str]:
    """The lines this text takes at this width."""
    lines: List[str] = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split():
            longer = f"{line} {word}" if line else word
            if text_width(font, longer) <= width:
                line = longer
                continue
            if line:
                lines.append(line)
            # Japanese has no spaces, so a word can be longer than the line.
            while text_width(font, word) > width and len(word) > 1:
                fits = max(1, next(n for n in range(1, len(word) + 1) if text_width(font, word[:n]) > width) - 1)
                lines.append(word[:fits])
                word = word[fits:]
            line = word
        lines.append(line)
    return lines


class _Letters(Dict[str, float]):
    """How wide each letter is on its own."""

    def __init__(self, font: Font) -> None:
        super().__init__()
        self._measure = _face(font).getlength

    def __missing__(self, letter: str) -> float:
        wide = self[letter] = self._measure(letter)
        return wide


@functools.lru_cache(maxsize=None)
def _letters(font: Font) -> _Letters:
    return _Letters(font)


def broken(font: Font, text: str, width: int) -> List[Tuple[int, int]]:
    """Where each line of this paragraph begins and ends. Nothing is left out, unlike in ``wrapped``, so spaces stay."""
    measure, letters, lines, start = _face(font).getlength, _letters(font), [], 0
    while True:
        rest = text[start:start + width * 3 // font.size + 1]  # more than fits, unless all of it is very thin
        ends = list(accumulate(map(letters.__getitem__, rest)))
        if start + len(rest) < len(text) and ends[-1] <= width:
            rest = text[start:start + max(width, 1)]  # no letter is less than a pixel wide
            ends = list(accumulate(map(letters.__getitem__, rest)))
        whole = start + len(rest) >= len(text)
        if whole and (not ends or ends[-1] <= width):
            lines.append((start, len(text)))
            return lines
        fits = max(bisect_right(ends, width), 1)
        # Some letters stand closer together than they would alone, and never further apart
        while fits < len(rest) and measure(rest[:fits + 1]) <= width:
            fits += 1
        end = start + fits
        if end < len(text) and not text[end].isspace():
            end = next((at for at in range(end, start, -1) if text[at - 1].isspace()), end)  # else a word longer than the line
        while end < len(text) and text[end].isspace():
            end += 1  # these may reach over the edge
        lines.append((start, end))
        if end >= len(text):
            return lines
        start = end


def first_lines(font: Font, text: str, width: int, count: int) -> str:
    """As much of the text as fits into this many lines, with an ellipsis when there is more."""
    lines = wrapped(font, text, width)
    if len(lines) <= count:
        return text
    # Whole words, and without the punctuation in front of the ellipsis.
    shown = " ".join(line for line in lines[:count] if line)
    while text_width(font, wrapped(font, shown, width)[-1] + "…") > width or len(wrapped(font, shown, width)) > count:
        shown = shown.rsplit(" ", 1)[0] if " " in shown else shown[:-1]
    return shown.rstrip(" ,.;:") + "…"


def shortened(font: Font, text: str, width: float) -> str:
    """The text, or its two ends when it is wider. The end of a file name says what kind of file it is."""
    if text_width(font, text) <= width:
        return text
    end = text[-min(10, len(text) // 3):]
    fits, least = len(text), 1
    while least < fits:
        middle = (least + fits + 1) // 2
        if text_width(font, f"{text[:middle]}…{end}") <= width:
            least = middle
        else:
            fits = middle - 1
    return f"{text[:least].rstrip()}…{end}"


def letter_cover(title: str, size: Tuple[int, int]) -> Image.Image:
    """Stands in for a picture that is not loaded yet: the first letter of the title, large on plum."""
    width, height = (max(side, 10) for side in size)
    picture = Image.new("RGB", (width, height), COLOR_ELEVATION_2)
    words = title[4:] if title.lower().startswith("the ") else title
    letter = next((char for char in words if char.isalnum()), "").upper()[:1]
    upright = height > width
    font = ImageFont.truetype(str(package_file("fonts", "ZenKakuGothicNew-Bold.ttf")), round(width * 0.8 if upright else height * 0.55))
    # The status strip covers the lower end of an upright cover.
    middle = (width / 2, (height - 42 if upright else height) / 2)
    ImageDraw.Draw(picture).text(middle, letter, fill=COLOR_TRACK, font=font, anchor="mm")
    return picture


BADGES = {"Ready": ("download", COLOR_PRIMARY), "Patched": ("check", STRIP_PATCHED[0])}


def in_front_of_itself(picture: Image.Image, size: Tuple[int, int]) -> Image.Image:
    """An upright or small picture for a wide place: whole at the right end, and blurred behind it."""
    width, height = size
    small = (max(width // 16, 1), max(height // 16, 1))
    ground = ImageOps.fit(picture, small, centering=(0.5, 0.35)).filter(ImageFilter.GaussianBlur(3))
    ground = Image.blend(ground.resize(size, Image.Resampling.BICUBIC), Image.new("RGB", size, COLOR_CANVAS), 0.45)
    whole = ImageOps.contain(picture, (width // 2, height), Image.Resampling.BICUBIC)
    ground.paste(whole, (width - whole.width - width // 27, (height - whole.height) // 2))
    return ground


def dimmed(picture: Image.Image, share: float = 0.62) -> Image.Image:
    """The picture while something in front of it asks a question."""
    return Image.blend(picture, Image.new("RGB", picture.size, COLOR_CANVAS), share)


def stage_ground(picture: Image.Image) -> str:
    """The colour a picture has most of, so dark that light text shows on it."""
    small = ImageEnhance.Color(picture.convert("RGB").resize((24, 24), Image.Resampling.BOX)).enhance(1.6)
    raw = small.tobytes()
    sums = [0.0, 0.0, 0.0]
    for at in range(0, len(raw), 3):
        pixel = raw[at:at + 3]
        weight = max(pixel) - min(pixel) + 1  # a grey one says little about the colour
        for channel in range(3):
            sums[channel] += pixel[channel] * weight
    least, spread = min(sums), max(sums) - min(sums) or 1
    return "#" + "".join(f"{round(24 + 38 * (part - least) / spread):02X}" for part in sums)


def _ramp(start: float, end: float, least: float = 0, bend: float = 1.3) -> List[int]:
    shares = (min(max((step / 255 - start) / (end - start), 0), 1) for step in range(256))
    return [round(255 * (least + (1 - least) * share**bend)) for share in shares]


@functools.lru_cache(maxsize=2)
def _stage_mask(size: Tuple[int, int]) -> Image.Image:
    """Where the picture of the stage shows: less at the left, behind the title, and not at the lower end."""
    from_top = Image.linear_gradient("L")
    left = from_top.rotate(90).point(_ramp(0.12, 0.6, 0.25))
    lower = ImageChops.invert(from_top.point(_ramp(0.55, 1)))
    return ImageChops.multiply(left, lower).resize(size, Image.Resampling.BILINEAR)


@functools.lru_cache(maxsize=2)
def _beside_mask(size: Tuple[int, int]) -> Image.Image:
    """The same beside the list: nothing at the left, where the list begins, and little behind the title at the lower end."""
    from_top = Image.linear_gradient("L")
    left = from_top.rotate(90).point(_ramp(0, 0.4))
    lower = ImageChops.invert(from_top.point(_ramp(0.42, 1, bend=0.8)))
    return ImageChops.multiply(left, lower).resize(size, Image.Resampling.BILINEAR)


@functools.lru_cache(maxsize=2)
def _bar_mask(size: Tuple[int, int]) -> Image.Image:
    """How dark the upper end is, where the buttons of the library have nothing else behind them."""
    shares = (min(max(1 - step / 255 / 0.36, 0), 1) for step in range(256))
    return Image.linear_gradient("L").point([round(255 * 0.8 * share) for share in shares]).resize(size)


def bar_shade(picture: Image.Image) -> Image.Image:
    """The picture with its upper end darker, for the buttons of the library."""
    shaded = picture.copy()
    shaded.paste(COLOR_HINT_BAR, (0, 0), _bar_mask(picture.size))
    return shaded


def stage_picture(picture: Image.Image, ground: str) -> Image.Image:
    """The picture behind the title of the selected game. It ends in the colour around the covers."""
    shown = Image.composite(picture, Image.new("RGB", picture.size, ground), _stage_mask(picture.size))
    return bar_shade(shown)


def beside_picture(picture: Image.Image, ground: str) -> Image.Image:
    """The picture of the selected game beside the list. Where the list is, it ends in the colour around the rows."""
    return Image.composite(bar_shade(picture), Image.new("RGB", picture.size, ground), _beside_mask(picture.size))


def fullest_part(picture: Image.Image, size: Tuple[int, int]) -> float:
    """Where to cut a wide picture for a narrow place, from 0 for its left end to 1: where it shows the most."""
    columns = 96
    wanted = round(columns * size[0] / size[1] * picture.height / picture.width)
    if wanted >= columns:
        return 0.5
    # Faces are in the upper part, and the background is less sharp than what stands in front of it.
    small = picture.resize((480, max(round(480 * picture.height / picture.width), 10)), Image.Resampling.BOX)
    lines = small.crop((0, 0, 480, round(small.height * 0.6))).convert("L").filter(ImageFilter.FIND_EDGES)
    # The filter leaves the outermost pixels as they are.
    detail = lines.crop((2, 2, 478, lines.height - 2)).resize((columns, 1), Image.Resampling.BOX).tobytes()
    last = columns - wanted
    # What is in the middle of the place counts most, and of two equal parts the one nearer to the middle of the picture.
    weights = [1 - abs((at + 0.5) / wanted - 0.5) for at in range(wanted)]

    def _shown(start: int) -> float:
        from_middle = abs(start / last - 0.5) * 2
        return sum(map(operator.mul, detail[start:start + wanted], weights)) * (1 - 0.2 * from_middle)

    return max(range(last + 1), key=_shown) / last


def soft_below(picture: Image.Image) -> Image.Image:
    """The picture with its lower part blurred. The title on a cover would show through the one written over it."""
    small = picture.resize((max(picture.width // 24, 1), max(picture.height // 24, 1)), Image.Resampling.BOX)
    blurred = small.filter(ImageFilter.GaussianBlur(3)).resize(picture.size, Image.Resampling.BICUBIC)
    mask = Image.linear_gradient("L").point(_ramp(0.42, 0.58, bend=1)).resize(picture.size)
    return Image.composite(blurred, picture, mask)
