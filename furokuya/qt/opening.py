"""What the window shows while it starts: Furoko opens the workshop.

It is one picture over the whole window. It goes away as soon as the page behind
it is painted, and never makes anyone wait.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps
from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from ..version import APP_NAME
from .files import package_file
from .theme import COLOR_TEXT_PRIMARY

logger = logging.getLogger(__name__)

Size = Tuple[int, int]

LINE = "Opening the workshop..."
_DRAWN_FOR: Size = (1280, 800)  # the places of the words. On a Steam Deck the picture fits without scaling, too
_HER_PLACE = (0.6, 0.5)  # stays in view when the window has another shape than the picture
_ROLL_S = 0.26  # in which it goes away
_LONGEST_SHOWN_MS = 15000  # then the window behind it says more, for example that it waits for a share

# How far the start is. The bar moves when a step is done, not with the clock.
BEGUN, WINDOW_BUILT, GAMES_FOUND, LIBRARY_READ = 0.12, 0.4, 0.6, 0.8

PICTURES = package_file("pictures", "furoko")


def picture(size: Size) -> Image.Image:
    """The workshop with the words, for a window of this size in dots of the screen."""
    # The smallest that is not stretched, and the largest for a window beyond all of them.
    lines = next((lines for lines in (800, 1200) if size[0] <= lines * 1.6 and size[1] <= lines), 1600)
    return _with_words(
        f"opening-{lines}.jpg",
        size,
        ((APP_NAME, "Bold", 66, 44, 110), (LINE, "Medium", 24, 47, 54)),
    )


def closed_picture(size: Size, version: str) -> Tuple[Image.Image, Tuple[int, int, int]]:
    """The same workshop with its doors closed, for the time of an update, and the left, top and width of the bar on it."""
    words = (
        (f"Updating to {APP_NAME} {version}", "Bold", 36, 48, 126),
        ("This takes a moment. Furokuya opens again by itself.", "Medium", 19, 48, 82),
    )
    scale = min(size[0] / _DRAWN_FOR[0], size[1] / _DRAWN_FOR[1])
    bar = (round(48 * scale), round(size[1] - 42 * scale), round(420 * scale))
    return _with_words("closed.jpg", size, words), bar


def _with_words(name: str, size: Size, words: Sequence[Tuple[str, str, int, int, int]]) -> Image.Image:
    """``words`` are a text, its weight and size, and its place from the left and the lower end."""
    width, height = size
    with Image.open(PICTURES / name) as opened:
        shown = opened.convert("RGB")
    if shown.size != size:
        shown = ImageOps.fit(shown, size, Image.Resampling.BICUBIC, centering=_HER_PLACE)
    scale = min(width / _DRAWN_FOR[0], height / _DRAWN_FOR[1])
    draw = ImageDraw.Draw(shown)
    for text, weight, points, left, above in words:
        path = package_file("fonts", f"ZenKakuGothicNew-{weight}.ttf")
        font = ImageFont.truetype(str(path), max(round(points * scale), 8))
        draw.text((left * scale, height - above * scale), text, COLOR_TEXT_PRIMARY, font, anchor="lm")
    return shown


class Opening(QObject):
    """Covers the window from its first moment until ``close``."""

    changed = Signal()

    def __init__(self, host: QObject) -> None:
        super().__init__(host)
        self._host: Any = host
        self._shown = True
        self._done = BEGUN
        self._cover = 1.0
        self._url = ""
        self._size: Size = (0, 0)  # in dots of the screen
        self._ratio = 1.0
        self._closing = False
        self._drawn: Callable[[], bool] = lambda: True
        self._was = False
        self._phase = ""
        self._limit = QTimer(self)
        self._limit.setSingleShot(True)
        self._limit.setInterval(_LONGEST_SHOWN_MS)
        self._limit.timeout.connect(self.close)
        self._limit.start()
        self._wait = QTimer(self)
        self._wait.setSingleShot(True)
        self._wait.timeout.connect(self._look)
        self._rolls_since: Optional[float] = None

    @Property(bool, notify=changed)
    def shown(self) -> bool:
        return self._shown

    @Property(float, notify=changed)
    def done(self) -> float:
        return self._done

    @Property(float, notify=changed)
    def cover(self) -> float:
        """How much of the window it still covers, from the top. 1 until it rolls away."""
        return self._cover

    @Property(bool, notify=changed)
    def rolling(self) -> bool:
        return self._shown and self._rolls_since is not None

    @Property(str, notify=changed)
    def url(self) -> str:
        return self._url

    @Property(float, notify=changed)
    def ratio(self) -> float:
        """How many dots of the picture one pixel of QML is."""
        return self._ratio

    def step(self, done: float) -> None:
        """Move the bar to one of the steps above. It never moves back."""
        if not self._shown:
            return
        self._done = max(self._done, float(done))
        self.changed.emit()

    def note_size(self, width: float, height: float) -> None:
        """The window has a size. A picture that is already rolling away is left as it is."""
        if not self._shown or self._cover < 1 or width < 2 or height < 2:
            return
        shell = self._host.shell
        wide, high = shell.dots(int(width), int(height))
        size = (wide, high)
        if size == self._size and self._url:
            return
        self._size, self._ratio = size, shell.pixelRatio
        try:
            image = picture(size)
        except OSError as exc:
            logger.warning("Could not show the picture for the start: %s", exc)
            self.close()
            return
        self._set_picture(image)

    def close_when_drawn(self, is_drawn: Optional[Callable[[], bool]] = None) -> None:
        """Show what is behind it, once that is painted too and not only made.

        ``is_drawn`` is for a page that is not complete yet, or begins to draw its picture a little later.
        Looking again is on a timer, so this never holds up the library.
        """
        if not self._shown or self._closing:
            return
        self._closing = True
        self._drawn = is_drawn or (lambda: True)
        self._was = False
        self._phase = "idle"
        self._wait.start(0)

    @Slot()
    def _look(self) -> None:
        if not self._shown:
            return
        if self._phase == "idle":
            self._phase = "gap"
            self._wait.start(1)
            return
        if self._phase == "gap":
            self._phase = "see"
            self._wait.start(0)
            return
        try:
            drawn = bool(self._drawn())
        except Exception:
            logger.exception("Could not tell whether the page behind the opening is drawn")
            drawn = True
        if drawn and self._was:
            self._rolls_since = time.monotonic()
            self.changed.emit()
            return
        self._was = drawn
        self._phase = "idle"
        self._wait.start(1 if drawn else 10)

    @Slot()
    def tick(self) -> None:
        """Take the picture away from below. QML calls this once for each frame it draws."""
        if not self._shown or self._rolls_since is None:
            return
        left = 1 - (time.monotonic() - self._rolls_since) / _ROLL_S
        if left <= 0:
            self.close()
            return
        self._cover = left
        self.changed.emit()

    @Slot()
    def close(self) -> None:
        """Show what is behind it now. It does not come back."""
        try:
            if not self._shown:
                return
            self._shown = False
            self._closing = True
            self._cover = 0.0
            self._limit.stop()
            self._wait.stop()
            self.changed.emit()
        except Exception:
            logger.exception("Could not close the opening screen")

    def stop(self) -> None:
        """The window is going. Leave no timer running."""
        self._limit.stop()
        self._wait.stop()
        self._shown = False

    def _set_picture(self, image: Image.Image) -> None:
        pictures = getattr(self._host, "pictures", None)
        if pictures is None:
            return
        self._url = "image://picture/" + pictures.put("opening", image)
        self.changed.emit()
