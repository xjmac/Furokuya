"""What the library shows in place of games when there are none to show.

``what_to_say`` picks her pose, the words and the buttons. The picture goes on
behind the bar of the library. The words and the buttons stand in the page.
"""

from __future__ import annotations

import functools
import logging
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Tuple

from PIL import Image, ImageOps
from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from .constants import FILTER_LABELS
from .files import package_file
from .focus import Control
from .library_layout import is_compact
from .look import Font, bar_shade, line_height, text_width, wrapped
from .painter import Painter
from .shell import _Table
from .theme import COLOR_CANVAS, MIN_TOUCH_TARGET

logger = logging.getLogger(__name__)

Size = Tuple[int, int]
PICTURES = package_file("pictures", "furoko")

SHRUG, SEARCHED, ALL_THERE, HIDING, INVITING, LOOKING, PATCHING = (
    "empty-worried", "empty-search", "empty-done", "empty-peek", "empty-welcome", "empty-playing", "first-run-her",
)

SHOW_ALL, SHOW_READY, SHOW_HIDDEN, SEARCH_ALL, CLEAR_SEARCH, SCAN, SCAN_AGAIN, ADD = (
    "Show all games", "Show ready games", "Show hidden games", "Search all games",
    "Clear search", "Scan", "Scan again", "Add a game",
)

_DRAW_DELAY_MS = 30  # while the window is being resized
_LONGEST_QUERY = 40
_ROLES = ("itemName", "label", "face", "glyph", "placeX", "placeY", "wide", "high", "fontSize")

# The words a button shows are the name the pad uses. The filter it leads to is the other one.
_FILTER_OF = {SHOW_READY: "ready", SHOW_HIDDEN: "hidden"}


class Nothing(NamedTuple):
    """What she says about a list without games."""

    pose: str
    title: str
    line: str
    buttons: Tuple[str, ...]


def what_to_say(
    shown: str,
    counts: Mapping[str, int],
    *,
    query: str = "",
    elsewhere: str = "",
    left_out: str = "",
    scanning: bool = False,
) -> Nothing:
    """``shown`` is the filter, ``counts`` how many games each filter has.

    ``elsewhere`` says where else the search finds something, and ``left_out`` which games a setting keeps out.
    While a scan runs nobody knows yet that there is nothing, so only a search may say so.
    """
    show_all = (SHOW_ALL,) if counts.get("all") else ()
    if query:
        asked = query if len(query) <= _LONGEST_QUERY else f"{query[:_LONGEST_QUERY].rstrip()}…"
        within = f" in “{FILTER_LABELS[shown]}”" if shown != "all" else " here"
        line = f"No visual novel{within} matches “{asked}”. {elsewhere}".rstrip()
        extra = (SEARCH_ALL,) if shown != "all" and show_all else ()
        return Nothing(SEARCHED, "I looked everywhere!", line, (CLEAR_SEARCH, *extra))
    if scanning:
        if show_all:
            return Nothing(
                LOOKING, "Looking through your library",
                "What belongs here shows up as soon as it is found.", show_all,
            )
        return Nothing(LOOKING, "Looking for your visual novels", "They show up here as soon as they are found.", ())
    if not show_all:
        if counts.get("hidden"):
            return Nothing(
                HIDING, "Every game here is hidden", "You can show them in the library again.", (SHOW_HIDDEN, ADD),
            )
        line = left_out or "Scan looks through your Steam library. Games from elsewhere you can add yourself."
        return Nothing(INVITING, "No visual novels here yet", line, (SCAN, ADD))
    if shown == "ready":
        return Nothing(
            SHRUG, "Nothing to patch right now",
            "A game shows up here when one of your patches fits it.", (SHOW_ALL, SCAN_AGAIN),
        )
    if shown == "patched":
        ready = (SHOW_READY,) if counts.get("ready") else ()
        return Nothing(PATCHING, "Nothing patched yet", "The games you patch are listed here.", (*ready, SHOW_ALL))
    if shown == "missing":
        line = "When VNDB lists a patch that you don't have, its game shows up here."
        return Nothing(ALL_THERE, "No patches missing", line, show_all)
    if shown == "backup":
        return Nothing(HIDING, "No backups yet", "Furokuya can save a copy of a game before it patches it.", show_all)
    return Nothing(SHRUG, "Nothing here right now", "No game fits this filter.", show_all)


def _her_place(size: Size, above: int) -> Tuple[int, int, int]:
    """Her left edge, her top and her width in a picture of this size. ``above`` is the height of the bar of the library."""
    width, height = size
    wide = round(min(height * 0.714, width * 0.42))
    return width - wide - round(width * 0.04), max(above - round(height * 0.03), height - round(wide * 1.539)), wide


def sprite(pose: str, wide: int) -> Image.Image:
    """Her picture at this width, in RGBa. The height follows the drawing, so she is never stretched."""
    with Image.open(PICTURES / f"{pose}.webp") as opened:
        her = opened.convert("RGBa")
        high = max(1, round(wide * her.height / her.width))
        return her.resize((max(wide, 1), high), Image.Resampling.LANCZOS)


@functools.lru_cache(maxsize=4)
def _text_shade(size: Size) -> Image.Image:
    """How dark the picture is at the left, where the words stand."""
    shares = []
    for step in range(256):
        across = step / 255
        shares.append(0.86 - 0.24 * across / 0.38 if across < 0.38 else max(0.62 * (0.72 - across) / 0.34, 0))
    line = Image.new("L", (256, 1))
    line.putdata([round(255 * share) for share in shares])
    return line.resize(size, Image.Resampling.BILINEAR)


def picture(pose: str, size: Size, above: int) -> Image.Image:
    """The workshop with her in it, as large as the library with its bar. All sizes are in dots of the screen."""
    with Image.open(PICTURES / "empty-room.jpg") as opened:
        opened.draft("RGB", size)
        shown = ImageOps.fit(opened.convert("RGB"), size, Image.Resampling.BICUBIC, centering=(0.5, 0.4))
    shown.paste(COLOR_CANVAS, (0, 0), _text_shade(size))
    left, top, wide = _her_place(size, above)
    if wide > 0:
        her = sprite(pose, wide)
        shown.paste(her.convert("RGBA"), (left, top), her.getchannel("a"))
    return bar_shade(shown)


class _Words(NamedTuple):
    title: str
    title_x: int
    title_y: int
    title_w: int
    title_size: int
    title_step: float
    line: str
    line_x: int
    line_y: int
    line_w: int
    line_size: int
    line_step: float
    buttons: List[Dict[str, Any]]


def layout_words(says: Nothing, width: int, height: int, above: int) -> _Words:
    """The words and the buttons, from the lower end of the library up. ``height`` includes the bar."""
    compact = is_compact(width)
    margin, below, title_size, line_size, high = (24, 32, 32, 16, MIN_TOUCH_TARGET) if compact else (32, 48, 44, 18, 48)
    page_h = max(height - above, 1)
    room = max(_her_place((width, height), above)[0] - margin, 200)
    y = float(page_h - below)
    font = Font(16 if compact else 18, bold=True)
    # Each entry keeps the button's own number, so a wrapped row does not swap the pad's order.
    rows: List[List[Tuple[int, int, int]]] = []
    across = 0
    for number, label in enumerate(says.buttons):
        wide = text_width(font, label) + 52
        if not rows or across + wide > room:
            rows.append([])
            across = 0
        rows[-1].append((number, margin + across, wide))
        across += wide + 16
    placed: List[Optional[Tuple[int, int, int]]] = [None] * len(says.buttons)
    for row in reversed(rows):
        y -= high
        for number, x, wide in row:
            placed[number] = (x, round(y), wide)
        y -= 12
    if rows:
        y -= 14 if not compact else 6
    small = Font(line_size)
    line_lines = wrapped(small, says.line, min(room, 500))
    line_step = max(line_size * 1.45, line_height(small))
    line_top = y - len(line_lines) * line_step
    y = line_top - (6 if compact else 10)
    large = Font(title_size, bold=True)
    title_lines = wrapped(large, says.title, room)
    if len(title_lines) > 1:
        title_size = round(title_size * 0.8)
        large = Font(title_size, bold=True)
        title_lines = wrapped(large, says.title, room)
    title_step = max(title_size * 1.15, line_height(large))
    title_top = y - len(title_lines) * title_step
    names = ("emptyPrimary", "emptySecondary")
    buttons = []
    for number, label in enumerate(says.buttons):
        spot = placed[number]
        if spot is None:
            continue
        x, top, wide = spot
        buttons.append({
            "itemName": names[number] if number < len(names) else f"empty{number}",
            "label": label,
            "face": "primary" if number == 0 else "plain",
            "glyph": "",
            "placeX": int(x),
            "placeY": int(top),
            "wide": int(wide),
            "high": int(high),
            "fontSize": 16 if compact else 18,
        })
    return _Words(
        "\n".join(title_lines), margin, round(title_top), room, title_size, title_step,
        "\n".join(line_lines), margin, round(line_top), min(room, 500), line_size, line_step,
        buttons,
    )


class EmptyPage(QObject):
    """Stands where the stage and the covers would be."""

    changed = Signal()

    def __init__(self, host: Any) -> None:
        super().__init__(host)
        self._host: Any = host
        self.says: Optional[Nothing] = None
        self._url = ""
        self._page = (0, 0)
        self._above = 0
        self._size: Tuple[int, int, int] = (0, 0, 0)
        self._painted: Tuple[str, Tuple[int, int, int], float] = ("", (0, 0, 0), 0.0)
        self._ratio = 1.0
        self._words = _Words("", 0, 0, 0, 16, 16, "", 0, 0, 0, 16, 16, [])
        self._buttons = _Table(_ROLES, self)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(_DRAW_DELAY_MS)
        self._timer.timeout.connect(self._draw)
        self._painter = Painter(self, host.to_window, self._show_picture)
        host.shell.pixelRatioChanged.connect(self._other_ratio)

    @Property(bool, notify=changed)
    def shown(self) -> bool:
        return self.says is not None

    @Property(str, notify=changed)
    def url(self) -> str:
        return self._url

    @Property(float, notify=changed)
    def ratio(self) -> float:
        """How many dots of the picture one pixel of QML is."""
        return self._ratio

    @Property(int, notify=changed)
    def pictureHeight(self) -> int:
        return self._size[1]

    @Property(str, notify=changed)
    def title(self) -> str:
        return self._words.title

    @Property(int, notify=changed)
    def titleX(self) -> int:
        return self._words.title_x

    @Property(int, notify=changed)
    def titleY(self) -> int:
        return self._words.title_y

    @Property(int, notify=changed)
    def titleW(self) -> int:
        return self._words.title_w

    @Property(int, notify=changed)
    def titleSize(self) -> int:
        return self._words.title_size

    @Property(float, notify=changed)
    def titleStep(self) -> float:
        return self._words.title_step

    @Property(str, notify=changed)
    def line(self) -> str:
        return self._words.line

    @Property(int, notify=changed)
    def lineX(self) -> int:
        return self._words.line_x

    @Property(int, notify=changed)
    def lineY(self) -> int:
        return self._words.line_y

    @Property(int, notify=changed)
    def lineW(self) -> int:
        return self._words.line_w

    @Property(int, notify=changed)
    def lineSize(self) -> int:
        return self._words.line_size

    @Property(float, notify=changed)
    def lineStep(self) -> float:
        return self._words.line_step

    @Property(QObject, constant=True)
    def buttons(self) -> QObject:
        return self._buttons

    def is_drawn(self) -> bool:
        return bool(self.shown) and not self._timer.isActive() and self._painted == self._wanted() and self._size[0] > 1

    def _wanted(self) -> Tuple[str, Tuple[int, int, int], float]:
        pose = self.says.pose if self.says is not None else ""
        return pose, self._size, self._host.shell.pixelRatio

    def show(self, says: Nothing) -> None:
        """Say this. The words are there when this returns. The picture follows as soon as it is drawn."""
        if says == self.says:
            return
        if self._painted[0] != says.pose:
            self._url = ""
        self.says = says
        self._measure()
        self._place()
        self.changed.emit()
        self._draw()

    def hide(self) -> None:
        if self.says is None:
            return
        self.says = None
        self._url = ""
        self._painter.forget()
        self._painted = ("", (0, 0, 0), 0.0)
        self._timer.stop()
        self._buttons.set_rows([])
        self.changed.emit()

    def note(self, width: int, height: int, above: int) -> None:
        """The page, or the bar above it, has another size."""
        self._page = (max(int(width), 0), max(int(height), 0))
        self._above = max(int(above), 0)
        if self.says is None or not self._measure():
            return
        self._place()
        self._timer.start(_DRAW_DELAY_MS)

    @Slot()
    def _other_ratio(self) -> None:
        if self.says is not None and self._size[0] > 1:
            self._timer.start(_DRAW_DELAY_MS)

    def controls(self) -> List[Control]:
        names = self.says.buttons if self.says is not None else ()
        rows = self._words.buttons
        found = []
        for name, row in zip(names, rows):
            found.append(Control(name, row["itemName"], functools.partial(self._press, name), (4, 0)))
        return found

    @Slot(str)
    def press(self, label: str) -> None:
        try:
            self._press(label)
        except Exception:
            logger.exception("Could not press %s", label)

    def _press(self, label: str) -> None:
        host = self._host
        if label in (SCAN, SCAN_AGAIN):
            host.manual_scan()
        elif label == ADD:
            host.open_add_game()
        elif label == CLEAR_SEARCH:
            host.shell.setSearchText("")
        else:
            host.shell.selectFilter(_FILTER_OF.get(label, "all"))

    def _measure(self) -> bool:
        width, height = self._page
        if width < 2 or height < 2:
            return False
        size = (width, height + self._above, self._above)
        changed, self._size = size != self._size, size
        return changed

    def _place(self) -> None:
        says = self.says
        if says is None or self._size[0] < 2:
            return
        width, height, above = self._size
        self._words = layout_words(says, width, height, above)
        self._buttons.set_rows(self._words.buttons)
        self.changed.emit()

    @Slot()
    def _draw(self) -> None:
        self._timer.stop()
        says = self.says
        if says is None or self._size[0] < 2:
            return
        width, height, above = self._host.shell.dots(*self._size)
        self._painter.ask(self._wanted(), functools.partial(picture, says.pose, (width, height), above))

    def _show_picture(self, wanted: Tuple[str, Tuple[int, int, int], float], image: Any) -> None:
        pictures = getattr(self._host, "pictures", None)
        if self.says is None or pictures is None:
            return
        if image is not None:
            self._url = "image://picture/" + pictures.put("empty", image)
            self._ratio = wanted[2]
        self._painted = wanted
        self.changed.emit()

    def stop(self) -> None:
        self._timer.stop()
