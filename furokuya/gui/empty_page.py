"""What the library shows in place of games when there are none to show: Furoko in her workshop, and what to do next.

``what_to_say`` picks her pose, the words and the buttons. ``EmptyPage`` shows them over the whole
library, with the picture going on behind its bar as on the stage.
"""

import functools
from typing import Any, Callable, List, Mapping, NamedTuple, Optional, Tuple

import customtkinter as ctk
from PIL import Image, ImageOps, ImageTk

from .clear_button import ClearButton
from .constants import FILTER_LABELS
from .focus import Control
from .furoko import PICTURES
from .kept_fonts import line_height
from .library_layout import is_compact
from .look import bar_shade, text_width, wrapped
from .stage import Backdrop
from .theme import COLOR_CANVAS, COLOR_TEXT_PRIMARY, MIN_TOUCH_TARGET, PLAIN_BUTTON, PRIMARY_BUTTON

Size = Tuple[int, int]

SHRUG, SEARCHED, ALL_THERE, HIDING, INVITING, LOOKING, PATCHING = (
    "empty-worried", "empty-search", "empty-done", "empty-peek", "empty-welcome", "empty-playing", "first-run-her",
)

SHOW_ALL, SHOW_READY, SHOW_HIDDEN, SEARCH_ALL, CLEAR_SEARCH, SCAN, SCAN_AGAIN, ADD = (
    "Show all games", "Show ready games", "Show hidden games", "Search all games", "Clear search", "Scan", "Scan again", "Add a game",
)

_DRAW_DELAY_MS = 30  # while the window is being resized
_LONGEST_QUERY = 40


class Nothing(NamedTuple):
    """What she says about a list without games."""

    pose: str
    title: str
    line: str
    buttons: Tuple[str, ...]


def what_to_say(
    shown: str, counts: Mapping[str, int], *, query: str = "", elsewhere: str = "", left_out: str = "", scanning: bool = False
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
        return Nothing(SEARCHED, "I looked everywhere!", line, (CLEAR_SEARCH, *((SEARCH_ALL,) if shown != "all" and show_all else ())))
    if scanning:
        if show_all:
            return Nothing(LOOKING, "Looking through your library", "What belongs here shows up as soon as it is found.", show_all)
        return Nothing(LOOKING, "Looking for your visual novels", "They show up here as soon as they are found.", ())
    if not show_all:
        if counts.get("hidden"):
            return Nothing(HIDING, "Every game here is hidden", "You can show them in the library again.", (SHOW_HIDDEN, ADD))
        line = left_out or "Scan looks through your Steam library. Games from elsewhere you can add yourself."
        return Nothing(INVITING, "No visual novels here yet", line, (SCAN, ADD))
    if shown == "ready":
        return Nothing(SHRUG, "Nothing to patch right now", "A game shows up here when one of your patches fits it.", (SHOW_ALL, SCAN_AGAIN))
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


@functools.lru_cache(maxsize=2)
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
    """The workshop with her in it, as large as the library with its bar."""
    with Image.open(PICTURES / "empty-room.jpg") as opened:
        opened.draft("RGB", size)
        shown = ImageOps.fit(opened.convert("RGB"), size, Image.Resampling.BICUBIC, centering=(0.5, 0.4))
    shown.paste(COLOR_CANVAS, (0, 0), _text_shade(size))
    left, top, wide = _her_place(size, above)
    with Image.open(PICTURES / f"{pose}.webp") as opened:
        her = opened.convert("RGBa").resize((wide, round(wide * opened.height / opened.width)), Image.Resampling.LANCZOS)
    shown.paste(her.convert("RGBA"), (left, top), her.getchannel("a"))
    return bar_shade(shown)


class EmptyPage(ctk.CTkFrame):
    """Stands where the stage and the covers would be."""

    def __init__(self, parent: Any, window: Any, backdrop: Backdrop, press: Callable[[str], Any]):
        super().__init__(parent, fg_color=COLOR_CANVAS, corner_radius=0)
        self._parent, self._window, self._backdrop, self._press = parent, window, backdrop, press
        backdrop.add_frame(self)
        self._area = backdrop.canvas_of(self)
        self._title = self._area.create_text(0, 0, anchor="nw", justify="left", fill=COLOR_TEXT_PRIMARY)
        self._line = self._area.create_text(0, 0, anchor="nw", justify="left", fill=COLOR_TEXT_PRIMARY)
        self._buttons = []
        for style in (PRIMARY_BUTTON, PLAIN_BUTTON):
            button = ClearButton(self, solid=True, text="", **style)
            backdrop.add_button(button)
            self._buttons.append(button)
        self.says: Optional[Nothing] = None
        self._size: Tuple[int, int, int] = (0, 0, 0)  # of the picture in pixels, and the height of the bar on it
        self._painted: Any = None
        self._job: Any = None

    @property
    def shown(self) -> bool:
        return self.says is not None

    def is_drawn(self) -> bool:
        return self.shown and self._job is None and self._painted == self._wanted()

    def _wanted(self) -> Any:
        return self.says.pose if self.says is not None else "", self._size

    def show(self, says: Nothing) -> None:
        """Say this. The picture is there when this returns."""
        if says == self.says:
            return
        came = self.says is None
        self.says = says
        if came:
            self.grid(row=0, column=0, rowspan=2, sticky="nsew")
        for number, button in enumerate(self._buttons):
            if number < len(says.buttons):
                button.configure(text=says.buttons[number], command=functools.partial(self._press, says.buttons[number]))
        self._measure()
        self._place()
        self._paint()

    def hide(self) -> None:
        if self.says is None:
            return
        self.says = None
        self._painted = None
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        self.grid_remove()
        self._backdrop.hide()

    def controls(self) -> List[Control]:
        names = self.says.buttons if self.says is not None else ()
        return [Control(name, button, functools.partial(self._press, name), (4, 0)) for name, button in zip(names, self._buttons)]

    def fit(self) -> None:
        """The window has another size, or the bar of the library has another height."""
        if self.says is None or not self._measure():
            return
        self._place()
        self._backdrop.show(self._size[1])
        if self._job is not None:
            self.after_cancel(self._job)
        self._job = self.after(_DRAW_DELAY_MS, self._paint)

    def _measure(self) -> bool:
        """Take the size from the window. True when it is another one."""
        above = max(self._parent.winfo_rooty() - self._window.winfo_rooty(), 0)
        size = max(self._window.winfo_width(), 1), max(above + self._parent.winfo_height(), 1), above
        changed, self._size = size != self._size, size
        return changed

    def _place(self) -> None:
        """The words and the buttons, from the lower end up."""
        says = self.says
        if says is None:
            return
        scale = self._get_widget_scaling()
        width, height, above = self._size
        compact = is_compact(width / scale)
        margin, below, title_size, line_size, high = (24, 32, 32, 16, MIN_TOUCH_TARGET) if compact else (32, 48, 44, 18, 48)
        room = max(round(_her_place((width, height), above)[0] / scale) - margin, 200)
        y: float = (height - above) / scale - below
        rows: List[List[Any]] = []
        across = 0
        font = ctk.CTkFont(size=16 if compact else 18, weight="bold")
        for number, button in enumerate(self._buttons):
            if number >= len(says.buttons):
                button.place_forget()
                continue
            wide = text_width(font, says.buttons[number]) + 52
            button.configure(font=font, width=wide, height=high)
            if not rows or across + wide > room:
                rows.append([])
                across = 0
            rows[-1].append((button, margin + across))
            across += wide + 16
        for row in reversed(rows):
            y -= high
            for button, x in row:
                button.place(x=x, y=y)
            y -= 12
        if rows:
            y -= 14 if not compact else 6
        small = ctk.CTkFont(size=line_size)
        y = self._put(self._line, wrapped(small, says.line, min(room, 500)), small, 1.45, margin, y) - (6 if compact else 10)
        large = ctk.CTkFont(size=title_size, weight="bold")
        if len(wrapped(large, says.title, room)) > 1:
            large = ctk.CTkFont(size=round(title_size * 0.8), weight="bold")
        self._put(self._title, wrapped(large, says.title, room), large, 1.15, margin, y)

    def _put(self, item: int, lines: List[str], font: Any, step: float, x: float, y: float) -> float:
        """Write these lines so that they end at ``y``. Returns where they begin."""
        scale = self._get_widget_scaling()
        look = (font.cget("family"), -round(font.cget("size") * scale), font.cget("weight"))
        self._area.itemconfigure(item, text="\n".join(lines), font=look)
        top = y - len(lines) * max(font.cget("size") * step, line_height(font))
        self._area.coords(item, round(x * scale), round(top * scale))
        return top

    def _paint(self) -> None:
        self._job = None
        says = self.says
        if says is None:
            return
        width, height, above = self._size
        self._backdrop.show(height)
        if self._painted != self._wanted():
            shown = picture(says.pose, (width, height), above)
            self._backdrop.paint(ImageTk.PhotoImage(shown, master=self), COLOR_CANVAS)
            self._painted = self._wanted()
