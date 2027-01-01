"""A page with a large cover on the left, or with small covers in its rows."""

from __future__ import annotations

import itertools
from typing import Any, Dict, Optional, Tuple

from PIL import Image, ImageOps

from .column_page import ColumnPage, Work
from .furoko import titled_cover

COVER, SMALL_COVER = (300, 450), (232, 348)
THUMB, SMALL_THUMB = (52, 78), (44, 66)

Size = Tuple[int, int]

_numbers = itertools.count(1)


def fitted(picture: Image.Image, size: Size) -> Image.Image:
    return ImageOps.fit(picture, size, Image.Resampling.BICUBIC)


class CoverPage(ColumnPage):
    """Its pictures have names of their own, because such a page can be open above another one."""

    large = True  # there is a large cover in place of the column

    def __init__(self, app: Any, title: str) -> None:
        self._mark = f"cover{next(_numbers)}-"
        self._on_the_left: Any = None  # what the large cover shows
        self._small_ones: Dict[str, Tuple[Image.Image, Size, str]] = {}  # the small covers that were made, with their addresses
        super().__init__(app, title)

    def close(self) -> None:
        if not self.closed and self.app.pictures is not None:
            self.app.pictures.forget(self._mark)
        super().close()

    def _pixels(self, size: Size) -> Size:
        """As many as the screen has for this size."""
        window = self.app._window
        scale = float(window.devicePixelRatio()) if window is not None else 1.0
        return round(size[0] * scale), round(size[1] * scale)

    def address(self, name: str, picture: Image.Image) -> str:
        """Where QML finds this picture."""
        return f"image://picture/{self.app.pictures.put(self._mark + name, picture)}"

    # -- the large one

    def _lay_out(self, column: Tuple[int, int] = (0, 0)) -> None:
        super()._lay_out((COVER[0], SMALL_COVER[0]) if self.large else column)
        wide, high = self._cover_size() if self.large else (0, 0)
        self.view.tell(coverWidth=wide, coverHeight=high)

    def _cover_size(self) -> Size:
        return SMALL_COVER if self.layout.compact else COVER

    def _show_large(self, picture: Optional[Image.Image], title: str) -> None:
        """This picture, or else the one that says there is none for ``title``. A thread draws it."""
        size = self._pixels(self._cover_size())
        now = (title if picture is None else id(picture), size)
        if now == self._on_the_left:
            return
        self._on_the_left = now

        def work(mine: Work) -> None:
            mine.results.put(titled_cover(title, size) if picture is None else fitted(picture, size))

        def show(drawn: Image.Image) -> bool:
            self.view.tell(cover=self.address("large", drawn))
            return False

        self._start(work, show, "large")

    # -- the small ones

    def _thumb(self) -> Size:
        return SMALL_THUMB if self.layout.compact else THUMB

    def _small(self, name: str, picture: Optional[Image.Image]) -> str:
        """The address of this cover for a row, "" when there is none. It is made when a row with it comes into sight."""
        if picture is None:
            return ""
        size = self._pixels(self._thumb())
        made = self._small_ones.get(name)
        if made is None or made[0] is not picture or made[1] != size:
            made = self._small_ones[name] = picture, size, self.address(f"small{name}", fitted(picture, size))
        return made[2]

