"""Buttons without a block behind them, for the bar and the stage of the library and for the first page.

A Tk widget cannot be see-through. So each of these buttons can put a canvas over itself that
shows the part of the picture behind it, and draws its icon and its text there.
"""

import functools
import tkinter
from typing import Any, Optional

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageTk

from .theme import COLOR_BORDER_FOCUSED, COLOR_CANVAS, COLOR_PRIMARY, COLOR_SELECTED, COLOR_TEXT_DISABLED, COLOR_TEXT_PRIMARY

_SMOOTH = 4  # drawn this much bigger, then shrunk


@functools.lru_cache(maxsize=32)
def _rounded(width: int, height: int, radius: int, color: str) -> Image.Image:
    big = Image.new("RGBA", (width * _SMOOTH, height * _SMOOTH), f"{color}00")
    area = (0, 0, big.width - 1, big.height - 1)
    ImageDraw.Draw(big).rounded_rectangle(area, radius=radius * _SMOOTH, fill=color)
    return big.resize((width, height), Image.Resampling.LANCZOS)


class Face(tkinter.Canvas):
    """What is seen of a button while it is clear."""

    def __init__(self, host: Any):
        super().__init__(host, highlightthickness=0, borderwidth=0, background=COLOR_CANVAS)
        self._host, self._hover = host, False
        self.behind = self.create_image(0, 0, anchor="nw")
        self._images: list = []  # Tk forgets a picture nobody holds
        self.bind("<Configure>", lambda _event: self.draw())
        self.bind("<Enter>", lambda _event: self._point(True))
        self.bind("<Leave>", lambda _event: self._point(False))
        self.bind("<ButtonRelease-1>", self._released)

    def _point(self, hover: bool) -> None:
        self._hover = hover
        self.draw()

    def _released(self, event: Any) -> None:
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self._host.press_face()

    def draw(self) -> None:
        host, width, height = self._host, self.winfo_width(), self.winfo_height()
        tkinter.Misc.lift(self)  # type: ignore[arg-type]  # above a label that customtkinter made just now
        self.delete("drawn")
        self._images = []
        if width <= 1:
            return
        scale = host._get_widget_scaling()
        unit = max(round(scale), 1)
        chosen, enabled = host.cget("fg_color") == COLOR_SELECTED, host.face_enabled()
        ink = COLOR_TEXT_PRIMARY if enabled else COLOR_TEXT_DISABLED
        if host.solid:
            ink = host.cget("text_color")
            color = host.cget("hover_color" if self._hover else "fg_color")
            fill = ImageTk.PhotoImage(_rounded(width, height, round(6 * scale), color), master=self)
            self._images.append(fill)
            self.create_image(0, 0, anchor="nw", image=fill, tags="drawn")
        text, image, font = host.face_text(), host.face_image(), host.face_font()
        look = (font.cget("family"), -round(font.cget("size") * scale), font.cget("weight"))
        words = self.create_text(0, height / 2, anchor="w", text=text, font=look, fill=ink, tags="drawn")
        box = self.bbox(words) if text else None
        across = box[2] - box[0] if box else 0
        glyph = image.create_scaled_photo_image(scale, "dark") if image is not None else None
        gap = round(8 * scale) if glyph is not None and text else 0
        arrow = round(20 * scale) if host.opens_menu else 0
        at = (width - across - gap - arrow - (glyph.width() if glyph is not None else 0)) / 2
        if glyph is not None:
            self._images.append(glyph)
            self.create_image(round(at), height / 2, anchor="w", image=glyph, tags="drawn")
            at += glyph.width() + gap
        self.coords(words, round(at), height / 2)
        if host.underlined and box:
            low = box[3] + unit
            self.create_rectangle(at, low, at + across, low + 2 * unit, width=0, fill=COLOR_PRIMARY, tags="drawn")
        if host.opens_menu:
            left, middle, step = at + across + 8 * scale, height / 2, 5 * scale
            points = [(left, middle - step / 2), (left + step, middle + step / 2), (left + 2 * step, middle - step / 2)]
            self.create_line(points, fill=str(ink), width=2 * unit, tags="drawn")
        if not host.solid and not host.underlined and (chosen or (self._hover and enabled)):
            line = 3 * unit if chosen else unit
            self.create_rectangle(
                0, height - line, width, height, width=0, fill=COLOR_PRIMARY if chosen else COLOR_TEXT_PRIMARY, tags="drawn"
            )
        if host.cget("border_width"):
            ring = 3 * unit
            self.create_rectangle(
                ring / 2, ring / 2, width - ring / 2 - 0.5, height - ring / 2 - 0.5,
                outline=COLOR_BORDER_FOCUSED, width=ring, tags="drawn",
            )


class _Clear:
    """A widget of customtkinter that can be clear."""

    solid = False  # keeps its colour, and only its corners are clear
    underlined = False  # a link
    opens_menu = False
    face: Optional[Face] = None

    def make_face(self) -> Face:
        if self.face is None:
            self.face = Face(self)
        return self.face

    def set_clear(self, clear: bool) -> None:
        if self.face is None:
            return
        if clear:
            self.face.place(x=0, y=0, relwidth=1, relheight=1)
            self.face.draw()
        else:
            self.face.place_forget()

    def configure(self, *args: Any, **kwargs: Any) -> Any:
        result = super().configure(*args, **kwargs)  # type: ignore[misc]
        if self.face is not None and self.face.winfo_manager():
            self.face.draw()
        return result


class ClearButton(_Clear, ctk.CTkButton):
    def __init__(self, parent: Any, *, solid: bool = False, underlined: bool = False, **kwargs: Any):
        self.solid, self.underlined = solid, underlined
        super().__init__(parent, **kwargs)

    def face_enabled(self) -> bool:
        return self.cget("state") != "disabled"

    def face_text(self) -> str:
        return self.cget("text")

    def face_image(self) -> Any:
        return self.cget("image")

    def face_font(self) -> Any:
        return self.cget("font")

    def press_face(self) -> None:
        self.invoke()


class ClearMenu(_Clear, ctk.CTkFrame):
    """The frame around an option menu. ``follow`` tells it which."""

    opens_menu = True
    menu: Any = None
    variable: Any = None
    _trace = ""

    def follow(self, menu: Any, variable: Any) -> None:
        self.menu, self.variable = menu, variable
        self._trace = variable.trace_add("write", lambda *_args: self.configure())

    def destroy(self) -> None:
        if self.variable is not None:
            self.variable.trace_remove("write", self._trace)  # it would keep the window in memory
            self.variable = None
        super().destroy()

    def face_enabled(self) -> bool:
        return True

    def face_text(self) -> str:
        return self.variable.get()  # the menu hears of a change only after this

    def face_image(self) -> Any:
        return None

    def face_font(self) -> Any:
        return self.menu.cget("font")

    def press_face(self) -> None:
        self.menu._open_dropdown_menu()
