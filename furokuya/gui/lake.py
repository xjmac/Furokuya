"""The lake at night behind the pages that have no picture of their own: Settings, the picker, and adding a game.

A Tk widget cannot be see-through. So everything on such a page that has the colour of the page
shows its own part of one large picture instead, and texts are drawn onto theirs. The picture is
in memory once: each part only knows how far it has to be moved.
"""

import functools
import logging
import tkinter
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageOps, ImageTk

from .clear_button import ClearButton
from .furoko import PICTURES
from .scroll_focus import FittedScrollFrame
from .theme import COLOR_CANVAS, COLOR_ELEVATION_1

logger = logging.getLogger(__name__)

Size = Tuple[int, int]
PICTURE: Path = PICTURES / "page-lake.jpg"
_GLASS = 0.66  # how much of its colour a panel keeps
_SETTLE_MS = 20
_SMOOTH = 4  # drawn this much bigger, then shrunk
_BEHIND = "behind"
_UNDER = "lake"  # the canvas below what scrolls. It goes when a page takes everything out of its list


@functools.lru_cache(maxsize=1)
def pictures(size: Size) -> Dict[str, Image.Image]:
    """By the colour they stand for: the lake, and the lake behind a panel."""
    with Image.open(PICTURE) as opened:
        lake = ImageOps.fit(opened.convert("RGB"), size, Image.Resampling.BICUBIC)
    return {COLOR_CANVAS: lake, COLOR_ELEVATION_1: Image.blend(lake, Image.new("RGB", size, COLOR_ELEVATION_1), _GLASS)}


@functools.lru_cache(maxsize=8)
def _corners(radius: int, line: int, color: str) -> Tuple[Image.Image, ...]:
    """Of a ring: upper left, upper right, lower left, lower right."""
    big = Image.new("RGBA", (radius * _SMOOTH, radius * _SMOOTH), f"{color}00")
    whole = (0, 0, 2 * big.width - 1, 2 * big.height - 1)
    ImageDraw.Draw(big).ellipse(whole, outline=color, width=line * _SMOOTH)
    first = big.resize((radius, radius), Image.Resampling.LANCZOS)
    return first, ImageOps.mirror(first), ImageOps.flip(first), ImageOps.flip(ImageOps.mirror(first))


class _Part(NamedTuple):
    canvas: Any
    item: int  # the picture on it
    scrolls: Any  # the list it is in, or None


class _Place(NamedTuple):
    x: int
    y: int
    height: int


class _Words(tkinter.Canvas):
    """Lies over a label and shows the same without its ground. Taps go to the label's own bindings."""

    def __init__(self, label: Any, over: Any):
        """``label`` is the one of Tk, and ``over`` the widget to lie over: the label or all that is around it."""
        super().__init__(label.master, highlightthickness=0, borderwidth=0)
        self._label, self._around = label, over is not label
        self.bindtags((str(self), str(label), *self.bindtags()[2:]))
        label.bind("<Configure>", lambda _event: self.draw(), add="+")  # also when it is only moved
        self.place(in_=over, x=0, y=0, relwidth=1, relheight=1)

    def draw(self) -> None:
        label = self._label
        if label.winfo_width() <= 1:
            return  # it is drawn when it gets its size
        self.delete("drawn")
        left, top = (label.winfo_x(), label.winfo_y()) if self._around else (0, 0)
        text, image, anchor = str(label.cget("text")), str(label.cget("image")), str(label.cget("anchor"))
        middle = anchor == "center" or bool(image)
        at, height = left + (label.winfo_width() / 2 if middle else 0), top + label.winfo_height() / 2
        if image:
            self.create_image(at, height, image=image, tags="drawn")
        elif text:
            ink = "disabledforeground" if str(label.cget("state")) == "disabled" else "fg"
            self.create_text(
                at, height, text=text, anchor="center" if middle else "w", font=label.cget("font"), fill=label.cget(ink),
                width=label.cget("wraplength"), justify=label.cget("justify"), tags="drawn",
            )


class Lake:
    """Puts the picture behind a page. ``cover`` is for new widgets, ``settle`` for ones that have moved."""

    def __init__(self, window: Any, frame: Any):
        self._window, self._frame = window, frame
        self._parts: Dict[str, _Part] = {}  # by the name Tk has for the canvas
        self._colors: Dict[str, str] = {}  # what each of them stands for
        self._places: Dict[str, _Place] = {}  # in the list it scrolls with, or in the window
        self._shown: Dict[str, Size] = {}  # how far its picture is moved
        self._known: Dict[str, Any] = {}
        self._corners: Dict[Tuple[int, int, str], List[ImageTk.PhotoImage]] = {}
        self._photos: Dict[str, ImageTk.PhotoImage] = {}
        self._size: Size = (0, 0)
        self._new: List[str] = []  # not in ``_places`` yet
        self._job: Any = None
        tkinter.Misc.bind(frame, "<Destroy>", lambda event: self.close() if event.widget is frame else None, add="+")

    # -- the picture

    def _fit(self) -> bool:
        """The picture in the size of the window. False while there is none."""
        size = self._window.winfo_width(), self._window.winfo_height()
        if size == self._size:
            return bool(self._photos)
        if min(size) <= 1:
            return False
        self._size = size
        shared = getattr(self._window, "_lake", None)  # pages lie over each other, and all show the same
        if shared is None or shared[0] != size:
            try:
                photos = {color: ImageTk.PhotoImage(shown, master=self._window) for color, shown in pictures(size).items()}
            except (OSError, MemoryError) as exc:
                logger.warning("The pages stay without a picture: %s", exc)
                photos = {}
            shared = self._window._lake = (size, photos)
        self._photos = shared[1]
        for name in self._parts:
            self._paint(name, self._colors.get(name, ""))
        return bool(self._photos)

    # -- the widgets

    def cover(self, *without: Any) -> None:
        """Also what was added since the last time. ``without`` are parts of the page that keep their colour."""
        if not self._fit():
            return
        self._walk(self._frame, None, {str(widget) for widget in without})
        self.settle_soon()

    def _walk(self, widget: Any, scrolls: Any, without: Set[str]) -> None:
        name = str(widget)
        if name in without:
            return
        if self._known.get(name) is not widget:
            parts = len(self._parts)
            self._known[name] = widget
            self._take(widget, scrolls)
            if len(self._parts) == parts and not isinstance(widget, FittedScrollFrame):
                del self._known[name]  # it keeps its own ground
        elif getattr(widget, "whole", False):
            return  # a row has all its parts from the start
        if isinstance(widget, FittedScrollFrame):
            scrolls = widget
        if scrolls is widget and f"{name}.{_UNDER}" not in self._parts:
            under = tkinter.Canvas(widget, name=_UNDER, highlightthickness=0, borderwidth=0, background=COLOR_CANVAS)
            tkinter.Misc.lower(under)  # type: ignore[arg-type]
            self._add(under, widget, COLOR_CANVAS)
            self._lay_under(widget)
            widget.moved = functools.partial(self._scrolled, widget)
        # The plain canvas is the one that scrolls.
        if isinstance(widget, (ctk.CTkFrame, FittedScrollFrame)) or type(widget) is tkinter.Canvas:
            for child in list(widget.children.values()):
                self._walk(child, scrolls, without)

    def _take(self, widget: Any, scrolls: Any) -> None:
        if isinstance(widget, ClearButton):
            face = widget.make_face()
            widget.set_clear(True)
            self._add(face, scrolls, COLOR_CANVAS, face.behind)
        elif isinstance(widget, ctk.CTkLabel):
            if widget.cget("fg_color") == "transparent":
                self._follow(widget, functools.partial(self._show_label, widget, self._cover_label(widget._label, widget, scrolls)))
        elif isinstance(widget, ctk.CTkSwitch):
            self._add(widget._canvas, scrolls)
            self._add(widget._bg_canvas, scrolls)
            self._follow(widget, functools.partial(self._show_switch, widget, self._cover_label(widget._text_label, widget._text_label, scrolls)))
        elif isinstance(widget, ctk.CTkFrame):
            self._add(widget._canvas, scrolls)
            self._follow(widget, functools.partial(self._show_frame, widget))
            if widget.cget("border_width"):  # the ring needs the size, which the frame gets later
                widget._canvas.bind("<Configure>", lambda _event: self._show_frame(widget), add="+")
        elif isinstance(widget, (ctk.CTkButton, ctk.CTkEntry, ctk.CTkScrollbar)):
            self._add(widget._canvas, scrolls)
            self._follow(widget, functools.partial(self._show_other, widget))

    def _lay_under(self, scrolls: Any) -> None:
        """Keep the canvas below a list where the list is in sight.

        Tk paints a canvas by way of a pixmap as large as itself. One as high as a long list is more than
        the X server or the graphics driver can make, and the error for that ends the program.
        """
        name = f"{scrolls}.{_UNDER}"
        part = self._parts.get(name)
        if part is None:
            return
        view = scrolls._parent_canvas
        y, height = view.winfo_rooty() - scrolls.winfo_rooty(), view.winfo_height()
        part.canvas.place(x=0, y=y, relwidth=1, height=height)
        self._places[name] = _Place(scrolls.winfo_rootx() - self._window.winfo_rootx(), y, height)

    def _cover_label(self, label: Any, over: Any, scrolls: Any) -> _Words:
        words = _Words(label, over)
        self._add(words, scrolls)
        return words

    def _add(self, canvas: Any, scrolls: Any, color: str = "", item: Optional[int] = None) -> None:
        name = str(canvas)
        behind: int = canvas.create_image(0, 0, anchor="nw", tags=_BEHIND) if item is None else item
        self._parts[name] = _Part(canvas, behind, scrolls)
        canvas.bind("<Destroy>", lambda _event: self._drop(name), add="+")
        self._new.append(name)
        self._paint(name, color)

    def _drop(self, name: str) -> None:
        self._known.pop(name.rpartition(".")[0], None)
        for kept in (self._parts, self._colors, self._places, self._shown):
            kept.pop(name, None)  # type: ignore[attr-defined]

    def _follow(self, widget: Any, show: Callable[[], None]) -> None:
        """Show it again whenever customtkinter has drawn it, which also is how it takes another colour."""
        def after(call: Callable[..., Any]) -> Callable[..., Any]:
            @functools.wraps(call)
            def both(*args: Any, **kwargs: Any) -> Any:
                result = call(*args, **kwargs)
                if self._known.get(str(widget)) is widget:  # else it is being destroyed
                    show()
                return result

            return both

        if isinstance(widget, ctk.CTkLabel):
            widget.configure = after(widget.configure)  # another text is not drawn by ``_draw``
        else:
            widget._draw = after(widget._draw)
        tkinter.Misc.bind(widget, "<Configure>", lambda _event: self.settle_soon(), add="+")
        show()

    # -- what each kind of widget shows

    def _paint(self, name: str, color: str) -> None:
        """The lake, the lake behind a panel, or nothing where the ground has any other colour."""
        part = self._parts.get(name)
        if part is None:  # it is being destroyed
            return
        self._colors[name] = color
        photo = self._photos.get(color)
        if photo is not None:
            part.canvas.itemconfigure(part.item, image=photo, state="normal")
        else:
            part.canvas.itemconfigure(part.item, state="hidden")
            if color:
                part.canvas.configure(background=color)
        part.canvas.tag_lower(part.item)

    @staticmethod
    def _ground(widget: Any) -> str:
        return widget._apply_appearance_mode(widget._bg_color)

    def _show_label(self, label: Any, words: _Words) -> None:
        self._paint(str(words), self._ground(label))
        words.draw()

    def _show_switch(self, switch: Any, words: _Words) -> None:
        for canvas in (switch._canvas, switch._bg_canvas, words):
            self._paint(str(canvas), self._ground(switch))
        words.draw()

    def _show_other(self, widget: Any) -> None:
        self._paint(str(widget._canvas), self._ground(widget))
        if isinstance(widget, ctk.CTkScrollbar):
            widget._canvas.itemconfigure("border_parts", state="hidden")

    def _show_frame(self, frame: Any) -> None:
        canvas, own = frame._canvas, frame._apply_appearance_mode(frame.cget("fg_color"))
        name, color = str(canvas), self._ground(frame) if own == "transparent" else own
        clear = color in self._photos
        self._paint(name, color if clear else self._ground(frame))
        for shape in ("inner_parts", "border_parts"):
            canvas.itemconfigure(shape, state="hidden" if clear else "normal")
        canvas.delete("ring")
        if clear and frame.cget("border_width"):
            self._draw_ring(frame, canvas)

    def _draw_ring(self, frame: Any, canvas: Any) -> None:
        """The border of customtkinter is a whole rectangle with another one on it. Here the lake is inside."""
        right, low, scale = canvas.winfo_width(), canvas.winfo_height(), frame._get_widget_scaling()
        round_, line = round(frame.cget("corner_radius") * scale), max(round(frame.cget("border_width") * scale), 1)
        color = frame.cget("border_color")
        if min(right, low) <= 2 * round_:
            return
        look = (round_, line, color)
        if look not in self._corners:
            self._corners[look] = [ImageTk.PhotoImage(corner, master=self._window) for corner in _corners(*look)]
        for corner, (x, y) in zip(self._corners[look], ((0, 0), (right - round_, 0), (0, low - round_), (right - round_, low - round_))):
            canvas.create_image(x, y, anchor="nw", image=corner, tags="ring")
        for area in (
            (round_, 0, right - round_, line), (round_, low - line, right - round_, low),
            (0, round_, line, low - round_), (right - line, round_, right, low - round_),
        ):
            canvas.create_rectangle(*area, width=0, fill=color, tags="ring")

    # -- where they are

    def settle_soon(self) -> None:
        """Once Tk has laid out the page. A long list grows in steps, and all of it is not looked at after each."""
        if self._job is None:
            self._job = self._window.after(_SETTLE_MS, self._settle_now)

    def _settle_now(self) -> None:
        self._job = None
        if self._frame.winfo_exists():
            self.settle()

    def settle(self, only_new: bool = False) -> None:
        """Every part shows what is behind it. ``only_new`` are the ones since the last time."""
        left, top = self._window.winfo_rootx(), self._window.winfo_rooty()
        tops = {None: top}
        names, self._new = self._new if only_new else list(self._parts), []
        for name in names:
            if name not in self._parts:
                continue
            canvas, _item, scrolls = self._parts[name]
            if scrolls not in tops:
                tops[scrolls] = scrolls.winfo_rooty()
            if scrolls is not None and name == f"{scrolls}.{_UNDER}":
                self._lay_under(scrolls)  # Tk may not have moved it yet
                continue
            self._places[name] = _Place(canvas.winfo_rootx() - left, canvas.winfo_rooty() - tops[scrolls], canvas.winfo_height())
        for scrolls, at in tops.items():
            self._move(scrolls, at - top, names)

    def _scrolled(self, scrolls: Any) -> None:
        """Only the way to the top of the window is another, and this has to be fast."""
        self._lay_under(scrolls)
        self._move(scrolls, scrolls.winfo_rooty() - self._window.winfo_rooty(), self._places)

    def _move(self, scrolls: Any, down: int, names: Iterable[str]) -> None:
        for name in names:
            part, place = self._parts.get(name), self._places.get(name)
            if part is None or place is None:
                continue
            x, y, height = place
            if part.scrolls is not scrolls or y + down >= self._size[1] or y + down + height <= 0:
                continue  # or scrolled out of sight
            shown = (-x, -y - down)
            if self._shown.get(name) != shown:
                self._shown[name] = shown
                part.canvas.coords(part.item, *shown)

    def close(self) -> None:
        if self._job is not None:
            self._window.after_cancel(self._job)
            self._job = None

