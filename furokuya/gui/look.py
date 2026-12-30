"""Gives customtkinter Furokuya's colours and font, for everything a widget does not say itself."""

import filecmp
import functools
import logging
import operator
import shutil
from pathlib import Path
from tkinter import font as tkfont
from typing import Any, Dict, List, Tuple

import customtkinter as ctk
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from . import kept_fonts
from .icons import disc
from .theme import (
    COLOR_HINT_BAR,
    COLOR_ON_PRIMARY,
    STRIP_PATCHED,
    COLOR_BORDER_2,
    COLOR_CANVAS,
    COLOR_ELEVATION_1,
    COLOR_ELEVATION_2,
    COLOR_ELEVATION_3,
    COLOR_PRIMARY,
    COLOR_SELECTED_HOVER,
    COLOR_TEXT_DISABLED,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_TRACK,
    PLAIN_BUTTON,
)

logger = logging.getLogger(__name__)

# Medium is the normal weight here: Regular is too thin to read on a small dark screen.
FONT_FAMILY = "Zen Kaku Gothic New"
FONT_FOLDER = Path(__file__).resolve().parent / "fonts"

_TEXT = {"text_color": COLOR_TEXT_PRIMARY, "text_color_disabled": COLOR_TEXT_DISABLED}
_SCROLL = {"button_color": COLOR_ELEVATION_3, "button_hover_color": COLOR_TEXT_DISABLED}

_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "CTk": {"fg_color": COLOR_CANVAS},
    "CTkToplevel": {"fg_color": COLOR_CANVAS},
    "CTkFrame": {"fg_color": COLOR_ELEVATION_1, "top_fg_color": COLOR_ELEVATION_1, "border_color": COLOR_BORDER_2},
    "CTkButton": {**PLAIN_BUTTON, "border_color": COLOR_BORDER_2, "corner_radius": 4},
    "CTkLabel": {"text_color": COLOR_TEXT_PRIMARY},
    "CTkEntry": {
        "fg_color": COLOR_ELEVATION_2,
        "border_color": COLOR_BORDER_2,
        "text_color": COLOR_TEXT_PRIMARY,
        "placeholder_text_color": COLOR_TEXT_MUTED,
        "corner_radius": 4,
    },
    "CTkSwitch": {
        "fg_color": COLOR_TRACK,
        "progress_color": COLOR_PRIMARY,
        "button_color": COLOR_TEXT_PRIMARY,
        "button_hover_color": COLOR_SELECTED_HOVER,
        **_TEXT,
    },
    "CTkProgressBar": {"fg_color": COLOR_ELEVATION_2, "progress_color": COLOR_PRIMARY, "border_color": COLOR_BORDER_2},
    "CTkOptionMenu": {
        "fg_color": COLOR_ELEVATION_2,
        "button_color": COLOR_ELEVATION_2,
        "button_hover_color": COLOR_ELEVATION_3,
        "corner_radius": 8,
        **_TEXT,
    },
    "CTkScrollbar": _SCROLL,
    "CTkSegmentedButton": {
        "fg_color": COLOR_ELEVATION_2,
        "selected_color": COLOR_TRACK,
        "selected_hover_color": COLOR_TRACK,
        "unselected_color": COLOR_ELEVATION_2,
        "unselected_hover_color": COLOR_ELEVATION_3,
        **_TEXT,
    },
    "CTkTextbox": {
        "fg_color": COLOR_ELEVATION_2,
        "border_color": COLOR_BORDER_2,
        "text_color": COLOR_TEXT_PRIMARY,
        "scrollbar_button_color": COLOR_ELEVATION_3,
        "scrollbar_button_hover_color": COLOR_TEXT_DISABLED,
    },
    "CTkScrollableFrame": {"label_fg_color": COLOR_ELEVATION_2},
    "DropdownMenu": {
        "fg_color": COLOR_ELEVATION_2,
        "hover_color": COLOR_ELEVATION_3,
        "text_color": COLOR_TEXT_PRIMARY,
    },
}


def set_defaults() -> None:
    """Before the window is made: the colours, and the font files where Tk finds them."""
    for widget, values in _DEFAULTS.items():
        ctk.ThemeManager.theme.setdefault(widget, {}).update(values)
    _install_font_files()


def use_font(window: Any) -> None:
    """Before the first text is drawn. Where Tk does not know the font, customtkinter's own stays."""
    if FONT_FAMILY in tkfont.families(window):
        ctk.ThemeManager.theme["CTkFont"]["family"] = FONT_FAMILY
        _draw_fonts_at_their_size(window)
    else:
        logger.warning("The font %s was not found; the window uses the standard one", FONT_FAMILY)
    kept_fonts.keep_all()


def _draw_fonts_at_their_size(window: Any) -> None:
    """Where the desktop makes text larger (Xft.dpi), Tk also does it to sizes given in pixels. The layout stays as it is,
    so text was cut off, and with it customtkinter's round corners, which are letters of a font. Tk turns the pixels into
    points on the way, so its own scale can make up for that.
    """
    size, text = 1000, "Furokuya"  # large, so that rounding does not count
    drawn = tkfont.Font(window, family=FONT_FAMILY, size=-size, weight="bold").measure(text)
    larger = drawn / ImageFont.truetype(str(FONT_FOLDER / "ZenKakuGothicNew-Bold.ttf"), size).getlength(text)
    if abs(larger - 1) > 0.02 and 0.25 < larger < 8:
        window.tk.call("tk", "scaling", float(window.tk.call("tk", "scaling")) * larger)


def _install_font_files() -> None:
    """Tk has no way to load a font from a file, so they go to the user's fonts, as customtkinter's do."""
    folder = Path(ctk.FontManager.linux_font_path).expanduser()
    for source in sorted(FONT_FOLDER.glob("*.ttf")):
        target = folder / f"furokuya-{source.name}"  # the name uninstall.sh deletes
        try:
            if not target.is_file() or not filecmp.cmp(source, target):
                folder.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
        except OSError as exc:
            logger.warning("Could not put the font %s into %s: %s", source.name, folder, exc)


def text_width(font: Any, text: str) -> int:
    """How wide this text is in a CTkFont, before scaling."""
    return kept_fonts.text_width(font, text)


def wrapped(font: Any, text: str, width: int) -> List[str]:
    """The lines this text takes in a CTkFont at this width, before scaling."""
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


def first_lines(font: Any, text: str, width: int, count: int) -> str:
    """As much of the text as fits into this many lines, with an ellipsis when there is more."""
    lines = wrapped(font, text, width)
    if len(lines) <= count:
        return text
    # Whole words, and without the punctuation in front of the ellipsis.
    shown = " ".join(line for line in lines[:count] if line)
    while text_width(font, wrapped(font, shown, width)[-1] + "…") > width or len(wrapped(font, shown, width)) > count:
        shown = shown.rsplit(" ", 1)[0] if " " in shown else shown[:-1]
    return shown.rstrip(" ,.;:") + "…"


def shortened(font: Any, text: str, width: float) -> str:
    """The text, or its two ends when it is wider. The end of a file name says what kind of file it is."""
    if text_width(font, text) <= width:
        return text
    end = text[-min(10, len(text) // 3) :]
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
    bold = str(FONT_FOLDER / "ZenKakuGothicNew-Bold.ttf")
    font = ImageFont.truetype(bold, round(width * 0.8 if upright else height * 0.55))
    # The status strip covers the lower end of an upright cover.
    middle = (width / 2, (height - 42 if upright else height) / 2)
    ImageDraw.Draw(picture).text(middle, letter, fill=COLOR_TRACK, font=font, anchor="mm")
    return picture


BADGES = {"Ready": ("download", COLOR_PRIMARY), "Patched": ("check", STRIP_PATCHED[0])}


def badged(picture: Image.Image, word: str) -> Image.Image:
    """The cover with a round sign in its lower corner, for a game with a patch."""
    if word not in BADGES:
        return picture
    name, color = BADGES[word]
    side = max(round(picture.width * 0.2), 24)
    sign = disc(name, side, color, COLOR_ON_PRIMARY)
    x, y = (picture.width - side - round(side * 0.27), picture.height - side - round(side * 0.27))
    marked = picture.convert("RGB")
    around = Image.new("L", marked.size, 0)
    around.paste(sign.getchannel("A"), (x, y + 1))
    marked.paste(COLOR_HINT_BAR, (0, 0), around.filter(ImageFilter.GaussianBlur(side / 7)))
    marked.paste(sign, (x, y), sign)
    return marked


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
        pixel = raw[at : at + 3]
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
        return sum(map(operator.mul, detail[start : start + wanted], weights)) * (1 - 0.2 * from_middle)

    return max(range(last + 1), key=_shown) / last


def soft_below(picture: Image.Image) -> Image.Image:
    """The picture with its lower part blurred. The title on a cover would show through the one written over it."""
    small = picture.resize((max(picture.width // 24, 1), max(picture.height // 24, 1)), Image.Resampling.BOX)
    blurred = small.filter(ImageFilter.GaussianBlur(3)).resize(picture.size, Image.Resampling.BICUBIC)
    mask = Image.linear_gradient("L").point(_ramp(0.42, 0.58, bend=1)).resize(picture.size)
    return Image.composite(blurred, picture, mask)
