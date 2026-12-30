"""The rows, buttons, switches, pictures and fields that the pages with a column are made of."""

import logging
import queue
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import customtkinter as ctk
from PIL import Image, ImageOps

from ..patch_repository import share_settings
from ..pictures import open_picture
from .icons import icon
from .look import shortened, text_width
from .theme import (
    COLOR_BORDER_FOCUSED,
    COLOR_CANVAS,
    COLOR_ELEVATION_1,
    COLOR_ELEVATION_2,
    COLOR_ERROR,
    COLOR_ON_PRIMARY,
    COLOR_ON_SELECTED,
    COLOR_PRIMARY,
    COLOR_PRIMARY_HOVER,
    COLOR_SELECTED,
    COLOR_SELECTED_HOVER,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    PLAIN_BUTTON,
    PRIMARY_BUTTON,
)
from .touch import bind_tap_recursive, open_keyboard_on_tap

logger = logging.getLogger(__name__)

RING_WIDTH = 3
RING_SPACE = 5  # from a row to the outer edge of the ring around it
_BOX = 30  # the box with the tick
_MAX_PICTURE_BYTES = 40 * 1024 * 1024

# (surface, under the pointer, text, note)
Look = Tuple[str, str, str, str]
PLAIN: Look = (COLOR_ELEVATION_1, COLOR_ELEVATION_2, COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY)
MAIN: Look = (COLOR_PRIMARY, COLOR_PRIMARY_HOVER, COLOR_ON_PRIMARY, COLOR_ON_PRIMARY)
PLACE: Look = (COLOR_CANVAS, COLOR_ELEVATION_2, COLOR_TEXT_SECONDARY, COLOR_TEXT_SECONDARY)
CHOSEN: Look = (COLOR_SELECTED, COLOR_SELECTED_HOVER, COLOR_ON_SELECTED, COLOR_ON_SELECTED)
# A file that is only shown, so that the user knows the folder again
QUIET: Look = (COLOR_CANVAS, COLOR_CANVAS, COLOR_TEXT_SECONDARY, COLOR_TEXT_SECONDARY)


def fitted(picture: Image.Image, size: Tuple[int, int], widget: Any) -> Image.Image:
    """The picture cut to this size, with the pixels the screen has for it."""
    scale = widget._get_widget_scaling()
    return ImageOps.fit(picture, (round(size[0] * scale), round(size[1] * scale)), Image.Resampling.BICUBIC)


class Ringed(ctk.CTkFrame):
    """Has room for the ring of the focus around it."""

    whole = True  # nothing is added to it later that has no colour of its own

    def __init__(self, parent: Any, ground: str = COLOR_CANVAS):
        super().__init__(
            parent, fg_color=ground, corner_radius=8, border_color=COLOR_BORDER_FOCUSED, border_width=0
        )
        self._focused = False

    def paint(self, focused: bool) -> None:
        if focused != self._focused:  # there may be hundreds
            self._focused = focused
            self.configure(border_width=RING_WIDTH if focused else 0)


class Row(Ringed):
    """An icon and a name, at the right end a note or what a press does, and perhaps a line below or above the name."""

    def __init__(
        self,
        parent: Any,
        symbol: str,
        name: str,
        *,
        width: int,
        height: int,
        size: int,
        look: Look = PLAIN,
        note: str = "",
        below: str = "",
        above: str = "",
        does: str = "",
        press: Optional[Callable[[], Any]] = None,
        canvas: Any = None,
        sign: int = 0,
        ticked: Optional[bool] = None,
    ):
        """``sign`` is the room for a picture in place of the icon (``show``). With ``ticked`` there is a box at the end."""
        super().__init__(parent)
        self.name = name
        surface, hovered, ink, soft = look
        self.surface = ctk.CTkFrame(self, fg_color=surface, corner_radius=4, width=width, height=height)
        self.surface.pack(padx=RING_SPACE, pady=RING_SPACE)
        self.surface.grid_propagate(False)
        self.surface.grid_columnconfigure(1, weight=1)
        self.surface.grid_rowconfigure(0, weight=1)
        big = size + 12 if below else 24
        font = ctk.CTkFont(size=size, weight="normal" if look is QUIET else "bold")
        small = ctk.CTkFont(size=max(size - 4, 14))
        end = ctk.CTkFont(size=max(size - 2, 14), weight="bold", underline=True) if does else small
        place = max(big, sign)
        room = width - 20 - place - 16 - 20 - (text_width(end, does or note) + 16 if does or note else 0) - (_BOX + 20 if ticked is not None else 0)
        self._icon = icon(symbol, big, ink)
        self._sign = ctk.CTkLabel(self.surface, text="", image=self._icon, width=place)
        self._sign.grid(row=0, column=0, padx=(20, 16))
        words = ctk.CTkFrame(self.surface, fg_color="transparent")
        words.grid(row=0, column=1, sticky="w")
        if above:
            ctk.CTkLabel(words, text=above, font=small, text_color=soft, height=18).pack(anchor="w")
        self._room = room
        self._title = ctk.CTkLabel(words, text=shortened(font, name, room), font=font, text_color=ink, height=size + 8)
        self._title.pack(anchor="w")
        self._line: Any = None
        if below:
            self._line = ctk.CTkLabel(words, text=shortened(small, below, room), font=small, text_color=soft, height=20)
            self._line.pack(anchor="w")
        if does or note:
            ctk.CTkLabel(self.surface, text=does or note, font=end, text_color=ink if does else soft).grid(row=0, column=2, padx=(16, 20))
        if ticked is not None:
            self._box = ctk.CTkFrame(self.surface, width=_BOX, height=_BOX, corner_radius=4, border_width=2, border_color=soft)
            self._box.grid(row=0, column=3, padx=(0, 20))
            self._tick = ctk.CTkLabel(self._box, text="", image=icon("check", _BOX - 8, COLOR_ON_SELECTED), width=1, height=1)
            self.tick(ticked)
        if press is not None:
            bind_tap_recursive(self, press, canvas)
            self.surface.bind("<Enter>", lambda _event: self.surface.configure(fg_color=hovered), add="+")
            self.surface.bind("<Leave>", lambda _event: self.surface.configure(fg_color=surface), add="+")

    def say(self, name: str, below: str) -> None:
        """Other words, for a row that has a line below the name."""
        self.name = name
        for label, text in ((self._title, name), (self._line, below)):
            text = shortened(label.cget("font"), text, self._room)
            if label.cget("text") != text:
                label.configure(text=text)

    def tick(self, on: bool) -> None:
        self._box.configure(fg_color=COLOR_SELECTED if on else COLOR_CANVAS)
        if on:
            self._tick.place(relx=0.5, rely=0.5, anchor="center")
        else:
            self._tick.place_forget()

    def show(self, picture: Optional[Image.Image], size: Tuple[int, int]) -> None:
        """A picture in place of the icon, or the icon again. It is at most as wide as the room for it."""
        shown = self._icon if picture is None else ctk.CTkImage(light_image=picture, dark_image=picture, size=size)
        if self._sign.cget("image") is not shown:
            self._sign.configure(image=shown)


class PageButton(Ringed):
    """A button of its own on a page."""

    def __init__(
        self,
        parent: Any,
        text: str,
        press: Callable[[], Any],
        *,
        height: int,
        size: int,
        main: bool = False,
        style: Optional[Dict[str, Any]] = None,
        ground: str = COLOR_CANVAS,
    ):
        super().__init__(parent, ground)
        font = ctk.CTkFont(size=size, weight="bold")
        self.button = ctk.CTkButton(
            self, text=text, font=font, height=height, width=text_width(font, text) + 56, command=press,
            **(style or (PRIMARY_BUTTON if main else PLAIN_BUTTON)),
        )
        self.button.pack(padx=RING_SPACE, pady=RING_SPACE)


class Field(ctk.CTkEntry):
    """A line to type in."""

    def __init__(
        self, parent: Any, text: str, *, width: int, height: int, size: int, hint: str = "", **more: Any
    ):
        super().__init__(
            parent, width=width, height=height, font=ctk.CTkFont(size=size), placeholder_text=hint, border_width=0,
            border_color=COLOR_BORDER_FOCUSED, **more,
        )
        if text:  # inserting nothing would take the hint away
            self.insert(0, text)

    def paint(self, focused: bool) -> None:
        self.configure(border_width=RING_WIDTH if focused else 0)


class ToggleRow(Ringed):
    """A switch at the end of its name. A press anywhere on it turns it on or off."""

    def __init__(
        self,
        parent: Any,
        name: str,
        on: bool,
        changed: Callable[[bool], Any],
        *,
        width: int,
        height: int,
        size: int,
        look: Look = PLAIN,
        below: str = "",
        canvas: Any = None,
        symbol: str = "",
    ):
        super().__init__(parent)
        surface, _hovered, ink, soft = look
        self.surface = ctk.CTkFrame(self, fg_color=surface, corner_radius=4, width=width, height=height)
        self.surface.pack(padx=RING_SPACE, pady=RING_SPACE)
        self.surface.grid_propagate(False)
        self.surface.grid_columnconfigure(1, weight=1)
        self.surface.grid_rowconfigure(0, weight=1)
        if symbol:  # in line with a Row beside it
            big = size + 12 if below else 24
            ctk.CTkLabel(self.surface, text="", image=icon(symbol, big, ink), width=big).grid(row=0, column=0, padx=(20, 0))
            width -= big + 16
        words = ctk.CTkFrame(self.surface, fg_color="transparent")
        words.grid(row=0, column=1, sticky="w", padx=(16 if symbol else 20, 12))
        ctk.CTkLabel(
            words, text=name, font=ctk.CTkFont(size=size, weight="bold"), text_color=ink, height=size + 8
        ).pack(anchor="w")
        if below:
            font = ctk.CTkFont(size=max(size - 4, 14))
            ctk.CTkLabel(
                words, text=shortened(font, below, width - 110), font=font, text_color=soft, height=20
            ).pack(anchor="w")
        bind_tap_recursive(self, self.toggle, canvas)
        self.switch = ctk.CTkSwitch(
            self.surface, text="", width=44, switch_width=44, switch_height=24, border_width=0,
            command=lambda: changed(bool(self.switch.get())),
        )
        if on:
            self.switch.select()
        self.switch.grid(row=0, column=2, padx=(0, 12))

    def toggle(self) -> None:
        self.switch.toggle()


class PictureCard(ctk.CTkFrame):
    """A picture with its file name. It is loaded later, and stands on a dark ground when it has another shape."""

    def __init__(self, parent: Any, name: str, size: Tuple[int, int], press: Callable[[], Any], canvas: Any):
        super().__init__(parent, fg_color="transparent")
        self.name = name
        self._ring = Ringed(self)
        self._ring.pack()
        self._size = size
        self._tag: Any = None
        self._picture = ctk.CTkLabel(
            self._ring, text="", width=size[0], height=size[1], fg_color=COLOR_ELEVATION_1, corner_radius=0
        )
        self._picture.pack(padx=RING_SPACE, pady=RING_SPACE)
        font = ctk.CTkFont(size=14)
        ctk.CTkLabel(self, text=shortened(font, name, size[0]), font=font, height=20).pack(anchor="w", padx=RING_SPACE)
        bind_tap_recursive(self, press, canvas)

    def paint(self, focused: bool) -> None:
        self._ring.paint(focused)

    def show(self, picture: Optional[Image.Image]) -> None:
        if picture is None:
            self._picture.configure(text="No picture", text_color=COLOR_TEXT_SECONDARY)
            return
        self.show_image(self.image_of(picture))

    def image_of(self, picture: Image.Image) -> Any:
        """All of the picture, as large as the card allows."""
        share = min(1 / self._get_widget_scaling(), self._size[0] / picture.width, self._size[1] / picture.height)
        size = (max(1, round(picture.width * share)), max(1, round(picture.height * share)))
        return ctk.CTkImage(light_image=picture, dark_image=picture, size=size)

    def show_image(self, image: Any) -> None:
        self._picture.configure(image=image)

    def mark(self, text: str) -> None:
        """A line across the lower end of the picture. "" takes it away."""
        if self._tag is not None:
            self._tag.destroy()
            self._tag = None
        if text:
            self._tag = ctk.CTkLabel(
                self._ring, text=f" {text}", image=icon("check", 18, COLOR_ON_SELECTED), compound="left", width=self._size[0],
                height=28, fg_color=COLOR_SELECTED, text_color=COLOR_ON_SELECTED, corner_radius=0,
                font=ctk.CTkFont(size=14, weight="bold"),
            )
            self._tag.place(x=RING_SPACE, rely=1, y=-RING_SPACE, anchor="sw")


def load_pictures(
    files: Sequence[Path], size: Tuple[int, int], stop: threading.Event, results: "queue.SimpleQueue[Any]"
) -> None:
    """For a thread of its own: puts ``(index, picture or None)`` into ``results`` for each file."""
    for index, path in enumerate(files):
        if stop.is_set():
            return
        results.put((index, _small_picture(path, size)))


def _small_picture(path: Path, size: Tuple[int, int]) -> Optional[Image.Image]:
    try:
        if path.stat().st_size > _MAX_PICTURE_BYTES:
            return None
        with open_picture(path.read_bytes()) as picture:
            picture.draft("RGB", size)  # a JPEG is decoded much faster this way
            small = ImageOps.exif_transpose(picture)
            small.thumbnail(size, Image.Resampling.BICUBIC)
            return small.convert("RGBA")
    except (OSError, ValueError, SyntaxError, MemoryError) as exc:  # Pillow raises SyntaxError for a broken PNG
        logger.debug("No small picture of %s: %s", path, exc)
        return None


# ------------------------------------------------------------ the network share

SHARE_KEYS = ("smb_server", "smb_share", "smb_path", "smb_username", "smb_password", "smb_guest")


def share_error(config: Any) -> str:
    """The fields a network share still needs, read the way the scan reads them. "" when none is missing."""
    share = share_settings(config)
    missing = [name for key, name in (("smb_server", "Server"), ("smb_share", "Share")) if not share[key]]
    text = f"Fill in {' and '.join(missing)}. " if missing else ""
    if not share["smb_username"] and not share.get("smb_guest"):
        text += "Fill in Username, or turn on Guest login."
    return text.strip()


class ShareForm(ctk.CTkFrame):
    """Asks for the server, the share and the login."""

    _FIELDS = (
        ("Server", "smb_server", "192.168.1.20"),
        ("Share", "smb_share", "Patches"),
        ("Username", "smb_username", ""),
        ("Password", "smb_password", ""),
    )

    def __init__(
        self,
        parent: Any,
        settings: Dict[str, Any],
        *,
        width: int,
        compact: bool,
        error: str,
        connect: Callable[[], Any],
        tapped: Callable[[Any], Any],
        guest_changed: Callable[[], Any],
    ):
        super().__init__(parent, fg_color="transparent")
        self._settings = settings
        self._guest_changed = guest_changed
        self.entries: Dict[str, Any] = {}
        each = (width - 20) // 2
        height, size = (48, 17) if compact else (56, 18)
        gap = 8 if compact else 14
        for index, (label, key, hint) in enumerate(self._FIELDS):
            cell = ctk.CTkFrame(self, fg_color="transparent")
            cell.grid(row=index // 2, column=index % 2, sticky="w", padx=(0, 0) if index % 2 else (RING_SPACE, 20), pady=(0, gap))
            ctk.CTkLabel(cell, text=label, font=ctk.CTkFont(size=15), text_color=COLOR_TEXT_SECONDARY).pack(anchor="w")
            entry = Field(
                cell, str(settings.get(key) or ""), width=each, height=height, size=size, hint=hint,
                show="*" if key == "smb_password" else "",
            )
            open_keyboard_on_tap(entry, lambda widget=entry: tapped(widget))
            entry.pack(anchor="w")
            self.entries[key] = entry
        self.guest = ctk.CTkSwitch(
            self, text="Guest login, for a share without accounts", font=ctk.CTkFont(size=16, weight="bold"), height=48,
            switch_width=44, switch_height=24, command=self._guest_switched, border_color=COLOR_BORDER_FOCUSED,
        )
        self.guest.grid(row=2, column=0, columnspan=2, sticky="w", padx=RING_SPACE)
        self.warning = ctk.CTkLabel(
            self, text="A guest login is not protected: another device on the network could change the files on their way.",
            font=ctk.CTkFont(size=14), text_color=COLOR_TEXT_SECONDARY, wraplength=width, justify="left",
        )
        self.error = ctk.CTkLabel(
            self, text=error, font=ctk.CTkFont(size=15), text_color=COLOR_ERROR, wraplength=width, justify="left"
        )
        if error:
            self.error.grid(row=4, column=0, columnspan=2, sticky="w", padx=RING_SPACE, pady=(4, 0))
        self.connect = PageButton(self, "Connect", connect, height=height, size=size + 1, main=True)
        self.connect.grid(row=5, column=0, columnspan=2, sticky="w", pady=(gap, 0))
        if settings.get("smb_guest"):
            self.guest.select()
        self._show_guest()

    def controls(self) -> List[List[Any]]:
        """What the focus can be on, in rows."""
        login = [] if self.guest.get() else [[self.entries["smb_username"], self.entries["smb_password"]]]
        return [[self.entries["smb_server"], self.entries["smb_share"]], *login, [self.guest], [self.connect]]

    def first(self) -> Any:
        """The first empty field, or the button."""
        for control in (control for row in self.controls() for control in row):
            if control in self.entries.values() and not control.get().strip():
                return control
        return self.connect

    def paint(self, focused: Any) -> None:
        for entry in self.entries.values():
            entry.paint(entry is focused)
        self.guest.configure(border_width=2 if self.guest is focused else 0)
        self.connect.paint(self.connect is focused)

    def store(self) -> None:
        """Keep what was typed."""
        for key, entry in self.entries.items():
            self._settings[key] = entry.get() if key == "smb_password" else entry.get().strip()
        self._settings["smb_guest"] = bool(self.guest.get())

    def _guest_switched(self) -> None:
        self._show_guest()
        self._guest_changed()

    def _show_guest(self) -> None:
        guest = bool(self.guest.get())
        for key in ("smb_username", "smb_password"):
            self.entries[key].configure(
                state="disabled" if guest else "normal", fg_color=COLOR_ELEVATION_1 if guest else COLOR_ELEVATION_2
            )
        if guest:
            self.warning.grid(row=3, column=0, columnspan=2, sticky="w", padx=RING_SPACE)
        else:
            self.warning.grid_remove()
