"""The page shown until a patch folder is chosen."""

from __future__ import annotations

import functools
import logging
import math
from typing import Any, Callable, Dict, List, NamedTuple, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from .files import package_file
from .focus import Control
from .library_layout import is_compact
from .look import Font, text_width, wrapped
from .painter import Painter
from .shell import _Table
from .theme import COLOR_HINT_BAR, COLOR_TEXT_PRIMARY, MIN_TOUCH_TARGET

logger = logging.getLogger(__name__)

PICTURES = package_file("pictures")
LAKE = PICTURES / "furoko" / "first-run.jpg"
HER = PICTURES / "furoko" / "first-run-her.webp"
LOGO = PICTURES / "logo.png"

TAGLINE = "Your visual novels, patched and ready to play"
QUESTION = "Where do you keep your patches?"
HELP = "Pick the folder your downloaded patches are in. Choosing it changes nothing in your games."
LEGAL = (
    "Furokuya is free and open source. It doesn't sell, host or include any games or patches, "
    "and isn't affiliated with any game maker or with Steam."
)
_LEAST_TEXT = 420  # her place is further to the right when the texts need the room
_DRAW_DELAY_MS = 30

_ROLES = ("itemName", "label", "face", "glyph", "placeX", "placeY", "wide", "high", "fontSize")


class _Text(NamedTuple):
    lines: List[str]
    size: int
    bold: bool
    x: float
    y: float
    step: float


def _big(compact: bool, large: int, small: int) -> int:
    return small if compact else large


def _say(
    texts: List[_Text], text: str, size: int, bold: bool, x: float, y: float, room: int, step: float = 1.45
) -> float:
    """Put a paragraph there. Returns where the next one can start."""
    lines = wrapped(Font(size, bold=bold), text, max(room, 1))
    texts.append(_Text(lines, size, bold, x, y, size * step))
    return y + len(lines) * size * step


def arrange(
    width: int, height: int
) -> Tuple[Tuple[int, int, int], Tuple[int, int, int], List[_Text], List[Dict[str, Any]]]:
    """Her place, the logo, the paragraphs and the buttons, for a page of this size."""
    compact = is_compact(width)
    margin, below = _big(compact, 48, 32), _big(compact, 24, 14)
    her_w = round(min(height * 0.735, width * 0.46))
    left = max(width - her_w - _big(compact, 56, 37), margin + _LEAST_TEXT)
    # In a narrow window the settings are above her, not beside her.
    her_top = max(6 if width >= 900 else 14 + MIN_TOUCH_TARGET, height - round(her_w * 1.539))
    her = (left, her_top, her_w)
    room = min(left - margin - 8, _big(compact, 560, 480))

    texts: List[_Text] = []
    logo = (margin, _big(compact, 56, 28), _big(compact, 104, 76))
    y = float(logo[1] + logo[2] + _big(compact, 18, 10))
    y = _say(texts, TAGLINE, _big(compact, 20, 17), True, margin, y, room)

    question, words = _big(compact, 34, 27), _big(compact, 18, 16)
    y = max(round(height * _big(compact, 487, 417) / 1000), y + 12)
    y = _say(texts, QUESTION, question, True, margin, y, room, 1.2) + _big(compact, 12, 8)
    y = _say(texts, HELP, words, False, margin, y, room) + below

    choose_size, share_size, add_size = _big(compact, 19, 17), _big(compact, 18, 17), _big(compact, 18, 17)
    choose_h = _big(compact, 56, 48)
    pad = 2 * _big(compact, 36, 26)
    choose_w = text_width(Font(choose_size, bold=True), "Choose folder") + pad
    share_w = text_width(Font(share_size, bold=True), "Use a network share") + 16
    add_w = text_width(Font(add_size, bold=True), "Add a game that is not from Steam") + 16
    buttons = [
        _button("firstSettings", "Settings", "settings", "sliders", width - 24 - 124, 14, 124, MIN_TOUCH_TARGET, 16),
        _button("firstChoose", "Choose folder", "primary", "", margin, round(y), choose_w, choose_h, choose_size),
        _button(
            "firstShare", "Use a network share", "link", "",
            round(margin + choose_w + 20), round(y + (choose_h - MIN_TOUCH_TARGET) / 2),
            share_w, MIN_TOUCH_TARGET, share_size,
        ),
    ]
    y += choose_h + 8
    buttons.append(_button(
        "firstAdd", "Add a game that is not from Steam", "link", "",
        margin - 8, round(y), add_w, MIN_TOUCH_TARGET, add_size,
    ))
    y += MIN_TOUCH_TARGET
    lines = wrapped(Font(14), LEGAL, room)
    top = height - _big(compact, 20, 12) - len(lines) * 20
    if top >= y + 6:
        _say(texts, LEGAL, 14, False, margin, top, room, 20 / 14)
    return her, logo, texts, buttons


def _button(
    name: str, label: str, face: str, icon: str, left: float, top: float, wide: int, high: int, font_size: int
) -> Dict[str, Any]:
    return {
        "itemName": name,
        "label": label,
        "face": face,
        "glyph": icon,
        "placeX": int(left),
        "placeY": int(top),
        "wide": int(wide),
        "high": int(high),
        "fontSize": int(font_size),
    }


def compose(
    size: Tuple[int, int],
    her: Tuple[int, int, int],
    logo: Tuple[int, int, int],
    texts: Sequence[_Text],
    ratio: float = 1.0,
) -> Image.Image:
    """The lake, Furoko, the logo and the words. Her picture keeps its shape.

    Everything is given in pixels of QML. The picture has ``ratio`` times as many dots."""
    size = (math.ceil(size[0] * ratio - 0.001), math.ceil(size[1] * ratio - 0.001))
    with Image.open(LAKE) as lake:
        picture = ImageOps.fit(lake.convert("RGB"), size, Image.Resampling.BICUBIC, centering=(0.5, 1))
    left, top, wide = (round(part * ratio) for part in her)
    if wide > 0:
        with Image.open(HER) as opened:
            sprite = opened.convert("RGBa")
            high = max(1, round(wide * sprite.height / sprite.width))
            sprite = sprite.resize((wide, high), Image.Resampling.LANCZOS)
        picture.paste(sprite.convert("RGBA"), (left, top), sprite.getchannel("a"))

    written = Image.new("RGBA", size, COLOR_TEXT_PRIMARY + "00")
    mark_left, mark_top, mark_high = (round(part * ratio) for part in logo)
    with Image.open(LOGO) as opened:
        mark = opened.convert("RGBA")
        mark = mark.resize((max(1, round(mark.width * mark_high / mark.height)), mark_high), Image.Resampling.LANCZOS)
    written.paste(mark, (mark_left, mark_top))
    draw = ImageDraw.Draw(written)
    for text in texts:
        weight = "Bold" if text.bold else "Medium"
        font = ImageFont.truetype(str(package_file("fonts", f"ZenKakuGothicNew-{weight}.ttf")), round(max(text.size, 8) * ratio))
        for number, line in enumerate(text.lines):
            middle = text.y + (number + 0.5) * text.step
            draw.text((text.x * ratio, middle * ratio), line, COLOR_TEXT_PRIMARY, font, anchor="lm")
    # A dark edge around the letters: the picture is light in places.
    around = written.getchannel("A").filter(ImageFilter.GaussianBlur(5 * ratio))
    picture.paste(COLOR_HINT_BAR, (0, 0), around.point([min(230, round(value * 1.8)) for value in range(256)]))
    picture.paste(written, (0, 0), written)
    return picture


class FirstRun(QObject):
    """Asks for the patch folder, and offers the other ways to start. Everything lies on one picture."""

    changed = Signal()

    def __init__(self, host: Any) -> None:
        super().__init__(host)
        self._host: Any = host
        self._shown = False
        self._url = ""
        self._size = (0, 0)
        self._painted = (0, 0, 0.0)  # the size and the ratio
        self._ratio = 1.0
        self._her = (0, 0, 0)
        self._logo = (0, 0, 0)
        self._texts: List[_Text] = []
        self._buttons = _Table(_ROLES, self)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(_DRAW_DELAY_MS)
        self._timer.timeout.connect(self._draw)
        self._painter = Painter(self, host.to_window, self._show_picture)
        host.shell.pixelRatioChanged.connect(self._other_ratio)

    @Property(bool, notify=changed)
    def shown(self) -> bool:
        return self._shown

    @Property(str, notify=changed)
    def url(self) -> str:
        return self._url

    @Property(float, notify=changed)
    def ratio(self) -> float:
        """How many dots of the picture one pixel of QML is."""
        return self._ratio

    def _wanted(self) -> Tuple[int, int, float]:
        return self._size[0], self._size[1], float(self._host.shell.pixelRatio)

    @Property(QObject, constant=True)
    def buttons(self) -> QObject:
        return self._buttons

    def is_drawn(self) -> bool:
        return self._shown and self._painted == self._wanted() and self._size != (0, 0) and not self._timer.isActive()

    def show(self) -> None:
        if self._shown:
            return
        self._shown = True
        if min(self._size) > 1:
            self._lay_out()
            self._schedule()
        else:
            self.changed.emit()

    def hide(self) -> None:
        if not self._shown:
            return
        self._shown = False
        self._painter.forget()
        self._timer.stop()
        self.changed.emit()

    def note(self, width: int, height: int) -> None:
        """The page has a size. The buttons move at once. The picture follows a moment later."""
        if width < 2 or height < 2:
            return
        size = (int(width), int(height))
        if size == self._size and self._buttons.rowCount():
            return
        self._size = size
        if self._shown:
            self._lay_out()
            self._schedule()

    @Slot()
    def _other_ratio(self) -> None:
        if self._shown and min(self._size) > 1:
            self._schedule()

    def rows(self) -> List[List[Control]]:
        """Settings on its own, then Choose folder beside the share, then Add."""
        if not self._shown:
            return []
        return [
            [Control("settings", "firstSettings", self._settings, (4, 0))],
            [
                Control("choose folder", "firstChoose", self._choose, (4, 0)),
                Control("network share", "firstShare", self._share, (4, 0)),
            ],
            [Control("add", "firstAdd", self._add, (4, 0))],
        ]

    def blocks(self) -> List[Tuple[float, float, float, float]]:
        """Each paragraph as left, top, right and bottom, for a test that nothing covers the words."""
        edges = []
        for text in self._texts:
            wide = max((text_width(Font(text.size, bold=text.bold), line) for line in text.lines), default=0)
            edges.append((text.x, text.y, text.x + wide, text.y + len(text.lines) * text.step))
        return edges

    @property
    def her(self) -> Tuple[int, int, int]:
        return self._her

    @Slot(str)
    def press(self, name: str) -> None:
        try:
            action: Dict[str, Callable[[], None]] = {
                "firstSettings": self._settings,
                "firstChoose": self._choose,
                "firstShare": self._share,
                "firstAdd": self._add,
            }
            found = action.get(name)
            if found is not None:
                found()
        except Exception:
            logger.exception("Could not press %s", name)

    def _settings(self) -> None:
        self._host.openSettings()

    def _choose(self) -> None:
        self._host.choose_patch_folder()

    def _share(self) -> None:
        self._host.set_up_share()

    def _add(self) -> None:
        self._host.open_add_game()

    def _lay_out(self) -> None:
        width, height = self._size
        self._her, self._logo, self._texts, rows = arrange(width, height)
        self._buttons.set_rows(rows)
        self.changed.emit()

    def _schedule(self) -> None:
        self._painted = (0, 0, 0.0)
        self._timer.start(_DRAW_DELAY_MS)

    @Slot()
    def _draw(self) -> None:
        if self._shown and min(self._size) > 1:
            wanted = self._wanted()
            self._painter.ask(
                wanted, functools.partial(compose, self._size, self._her, self._logo, self._texts, wanted[2]),
            )

    def _show_picture(self, wanted: Tuple[int, int, float], image: Any) -> None:
        pictures = getattr(self._host, "pictures", None)
        if not self._shown or pictures is None:
            return
        if image is not None:
            self._url = "image://picture/" + pictures.put("first-run", image)
            self._ratio = wanted[2]
        self._painted = wanted
        self.changed.emit()

    def stop(self) -> None:
        self._timer.stop()
