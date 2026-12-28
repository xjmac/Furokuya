"""What the window shows while it starts: Furoko opens the workshop.

It is one picture over the whole window, painted before anything else is loaded. It
goes away as soon as the page behind it is painted, and never makes anyone wait.
"""

import logging
import time
import tkinter
from typing import Any, Callable, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk

from ..version import APP_NAME
from .furoko import PICTURES
from .look import FONT_FOLDER
from .theme import COLOR_CANVAS, COLOR_ELEVATION_3, COLOR_PRIMARY, COLOR_TEXT_PRIMARY

logger = logging.getLogger(__name__)

Size = Tuple[int, int]

LINE = "Opening the workshop..."
_DRAWN_FOR: Size = (1280, 800)  # the places of the words. On a Steam Deck the picture fits without scaling, too
_HER_PLACE = (0.6, 0.5)  # stays in view when the window has another shape than the picture
_LONGEST_WAIT_S = 0.5  # for a window manager that does not show the window
_STRIPS = 16  # in which it goes away
_LONGEST_SHOWN_MS = 15000  # then the window behind it says more, for example that it waits for a share

# How far the start is. The bar moves when a step is done, not with the clock.
BEGUN, WINDOW_BUILT, GAMES_FOUND, LIBRARY_READ = 0.12, 0.4, 0.6, 0.8


def picture(size: Size) -> Image.Image:
    """The workshop with the words, for a window of this size."""
    small = size[0] <= _DRAWN_FOR[0] and size[1] <= _DRAWN_FOR[1]
    return _with_words(f"opening-{800 if small else 1200}.jpg", size, ((APP_NAME, "Bold", 66, 44, 110), (LINE, "Medium", 24, 47, 54)))


def closed_picture(size: Size, version: str) -> Tuple[Image.Image, Tuple[int, int, int]]:
    """The same workshop with its doors closed, for the time of an update, and the left, top and width of the bar on it."""
    words = (
        (f"Updating to {APP_NAME} {version}", "Bold", 36, 48, 126),
        ("This takes a moment. Furokuya opens again by itself.", "Medium", 19, 48, 82),
    )
    scale = min(size[0] / _DRAWN_FOR[0], size[1] / _DRAWN_FOR[1])
    return _with_words("closed.jpg", size, words), (round(48 * scale), round(size[1] - 42 * scale), round(420 * scale))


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
        font = ImageFont.truetype(str(FONT_FOLDER / f"ZenKakuGothicNew-{weight}.ttf"), max(round(points * scale), 8))
        draw.text((left * scale, height - above * scale), text, COLOR_TEXT_PRIMARY, font, anchor="lm")
    return shown


class OpeningScreen:
    """Covers the window from its first moment until ``close``."""

    def __init__(self, window: Any):
        self._window = window
        self._done = BEGUN
        self._size: Size = (0, 0)
        self._closing = False
        self._photo: Optional[ImageTk.PhotoImage] = None
        self._canvas: Optional[tkinter.Canvas] = tkinter.Canvas(
            window, background=COLOR_CANVAS, highlightthickness=0, borderwidth=0
        )
        self._picture = self._canvas.create_image(0, 0, anchor="nw")
        self._track = self._canvas.create_rectangle(0, 0, 0, 0, fill=COLOR_ELEVATION_3, width=0)
        self._bar = self._canvas.create_rectangle(0, 0, 0, 0, fill=COLOR_PRIMARY, width=0)
        self._canvas.bind("<Configure>", self._resized)
        self._canvas.place(relx=0, rely=0, relwidth=1, relheight=1)
        window.after(_LONGEST_SHOWN_MS, self.close)

    @property
    def shown(self) -> bool:
        return self._canvas is not None

    def paint_now(self) -> None:
        """Get the picture onto the screen before the slow parts of the start, during which nothing is painted."""
        give_up = time.monotonic() + _LONGEST_WAIT_S
        self._window.update()
        while self._photo is None and time.monotonic() < give_up:
            time.sleep(0.005)
            self._window.update()

    def step(self, done: float) -> None:
        """Move the bar to one of the steps above."""
        self._done = max(self._done, done)
        self._draw_bar()

    def stay_on_top(self) -> None:
        """The parts of the window that were made since lie below it."""
        if self._canvas is not None:
            tkinter.Misc.lift(self._canvas)  # a canvas has a ``lift`` of its own, for what is drawn on it

    def close_when_drawn(self, is_drawn: Callable[[], bool] = lambda: True) -> None:
        """Show what is behind it, once that is painted too and not only made.

        ``is_drawn`` is for a page that is not complete yet, or begins to draw its picture a little later.
        """
        if self._canvas is None or self._closing:
            return
        self._closing = True
        # Tk is idle when it has painted everything it knows of, and doing so can ask for more.
        idle, after = self._window.after_idle, self._window.after

        def _look(was_drawn: bool) -> None:
            drawn = self._canvas is None or is_drawn()
            if drawn and was_drawn:
                self._roll_up(_STRIPS)
            else:  # what was made just now is painted before the next look
                after(1 if drawn else 10, lambda: _wait(drawn))

        def _wait(was_drawn: bool) -> None:
            idle(lambda: after(1, lambda: idle(lambda: _look(was_drawn))))

        _wait(False)

    def _roll_up(self, strips: int) -> None:
        """Take the picture away from below, strip by strip.

        Nothing is painted under it, so at once the whole window would be one plain colour for a moment.
        """
        if self._canvas is None:
            return
        if strips <= 1:
            self.close()
            return
        self._canvas.place(relheight=(strips - 1) / _STRIPS)
        # What came to light is painted before Tk is idle again.
        self._window.after(1, lambda: self._window.after_idle(self._roll_up, strips - 1))

    def close(self) -> None:
        """Show what is behind it now. It does not come back."""
        canvas, self._canvas, self._photo = self._canvas, None, None
        if canvas is not None:
            canvas.destroy()

    def _resized(self, event: Any) -> None:
        size = event.width, event.height
        if self._canvas is None or min(size) <= 1 or size == self._size or self._canvas.place_info()["relheight"] != "1":
            return
        self._size = size
        try:
            self._photo = ImageTk.PhotoImage(picture(size), master=self._canvas)
        except OSError as exc:  # the start goes on without it
            logger.warning("Could not show the picture for the start: %s", exc)
            self.close()
            return
        self._canvas.itemconfigure(self._picture, image=self._photo)
        self._draw_bar()

    def _draw_bar(self) -> None:
        if self._canvas is None:
            return
        width, height = self._size
        top = height - max(round(height / 160), 3)
        self._canvas.coords(self._track, 0, top, width, height)
        self._canvas.coords(self._bar, 0, top, round(width * self._done), height)
