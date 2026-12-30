"""Keeps every font of the window loaded.

Tk drops a font with the last text that uses it. For the next text it searches all installed fonts again, which
takes some 50 ms on a desktop that has thousands. A page that is filled again needs about a dozen fonts, and
each ``CTkFont`` that only measures a text counts as another one. So one text of each stays in a canvas nobody
sees, and texts are measured with the fonts kept here.
"""

import contextlib
import functools
import tkinter
from tkinter import font as tkfont
from typing import Any, Dict, Set, Tuple

import customtkinter as ctk

_ATTRIBUTE = "_furokuya_kept_fonts"


class _KeptFonts:
    """The ones of one window. They go with it."""

    def __init__(self, window: Any):
        self._window = window
        self._canvas = tkinter.Canvas(window)  # never on the screen, and below what is
        tkinter.Misc.lower(self._canvas)  # type: ignore[arg-type]
        self._held: Set[Any] = set()
        self._measuring: Dict[Any, tkfont.Font] = {}
        self._heights: Dict[Any, int] = {}

    def hold(self, font: Any) -> None:
        if font not in self._held:
            with contextlib.suppress(tkinter.TclError):  # the window is closing
                self._canvas.create_text(0, 0, text="", font=font)
                self._held.add(font)

    def measuring(self, font: Any) -> Tuple[Any, tkfont.Font]:
        key = font._family, font._size, font._tuple_style_string
        if key not in self._measuring:
            look = {name: font.cget(name) for name in ("family", "weight", "slant", "underline", "overstrike")}
            self._measuring[key] = tkfont.Font(self._window, size=-abs(font._size), **look)
            self.hold(self._measuring[key].name)
        return key, self._measuring[key]

    def line_height(self, font: Any) -> int:
        key, kept = self.measuring(font)
        if key not in self._heights:
            self._heights[key] = kept.metrics("linespace")
        return self._heights[key]


def _of_window() -> Any:
    """Those of the window that ``CTkFont`` belongs to as well: there is only one."""
    window: Any = getattr(tkinter, "_default_root", None)
    if window is None:
        return None
    kept = window.__dict__.get(_ATTRIBUTE)
    if kept is None:
        kept = window.__dict__[_ATTRIBUTE] = _KeptFonts(window)
    return kept


def _kept_for(font: Any) -> Any:
    return _of_window() if isinstance(font, ctk.CTkFont) else None


def text_width(font: Any, text: str) -> int:
    kept = _kept_for(font)
    return font.measure(text) if kept is None else kept.measuring(font)[1].measure(text)


def line_height(font: Any) -> int:
    kept = _kept_for(font)
    return font.metrics("linespace") if kept is None else kept.line_height(font)


def keep_all() -> None:
    """From now on, hold the font of every text that customtkinter draws. It asks here for the size of each."""
    owner = next(cls for cls in ctk.CTkBaseClass.__mro__ if "_apply_font_scaling" in cls.__dict__)
    original = owner.__dict__["_apply_font_scaling"]
    if hasattr(original, "__wrapped__"):
        return

    @functools.wraps(original)
    def scaled(widget: Any, font: Any) -> Any:
        found = original(widget, font)
        kept = _of_window()
        if kept is not None:
            kept.hold(found)
        return found

    setattr(owner, "_apply_font_scaling", scaled)
