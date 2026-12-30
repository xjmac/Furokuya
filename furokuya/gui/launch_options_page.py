"""The launch options of a game, exactly as Steam has them, with what each part does."""

import tkinter
from typing import Any, List, Optional, Sequence, Tuple

import customtkinter as ctk

from .. import launch_parts
from ..launch_parts import Part
from ..types import LibraryGame
from .column_page import STRIP, OverlayPage
from .page_parts import OUTLINE, StripButton
from .parts import Hint
from .picker_parts import RING_SPACE
from .scroll_focus import FittedScrollFrame
from .theme import (
    COLOR_BORDER_2, COLOR_ELEVATION_1, COLOR_HINT_BAR, COLOR_ON_PRIMARY, COLOR_PRIMARY, COLOR_TEXT_PRIMARY, COLOR_TEXT_SECONDARY, STRIP_PATCHED,
)

TITLE = "Launch options"
HOW_TO_CHANGE = "To change your own part, open the game in Steam and choose Properties."


class LaunchOptionsPage(OverlayPage):
    is_page = True

    def __init__(self, app: Any, game_data: LibraryGame, options: str, parts: List[Part]):
        super().__init__(app, None, TITLE)
        self.name, self.options, self.parts = str(game_data.get("name") or ""), options, parts
        self._build()
        self._draw()
        self._take_input()
        self._focus(STRIP, 1)

    def _build(self) -> None:
        self._lay_out_wide()
        self._add_bar()
        self._show_strip(STRIP_PATCHED, TITLE, (self.name, "Exactly as Steam has them"), StripButton("copy", "Copy", self.copy, OUTLINE),
                         StripButton("done", "Done", self.go_back, OUTLINE))

    def _draw(self) -> None:
        for child in self._side.winfo_children():
            child.destroy()
        sized = self.layout.sized
        self.items = []
        self.list = FittedScrollFrame(self._side)
        self.list.grid(row=1, column=0, sticky="nsew")
        edge = sized(28, 18)
        panel = ctk.CTkFrame(self.list, fg_color=COLOR_ELEVATION_1, corner_radius=6)
        panel.pack(anchor="w", padx=RING_SPACE, pady=(RING_SPACE, 0))
        self.line = marked_line(panel, launch_parts.marked(self.options), self.width - 2 * edge, sized(18, 16))
        self.line.pack(padx=edge, pady=(sized(24, 14), sized(8, 4)))
        for index, part in enumerate(self.parts):
            if index:
                ctk.CTkFrame(panel, fg_color=COLOR_BORDER_2, corner_radius=0, height=2, width=self.width - 2 * edge).pack(padx=edge)
            self._part(panel, part, self.width - 2 * edge).pack(padx=edge, anchor="w")
        ctk.CTkLabel(
            self.list, text=HOW_TO_CHANGE, font=ctk.CTkFont(size=sized(16, 15)), text_color=COLOR_TEXT_PRIMARY, justify="left", anchor="w",
            wraplength=self.width - 20,
        ).pack(anchor="w", padx=RING_SPACE + edge, pady=(sized(20, 12), 0))
        self._stretch()

    def _part(self, parent: Any, part: Part, width: int) -> Any:
        sized, scale = self.layout.sized, self._frame._get_widget_scaling()
        whose = {True: "Added by Furokuya", False: "Set by you", None: ""}[part.ours]
        first, last = round(width * 0.32), sized(180, 160)
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.grid_rowconfigure(0, minsize=round(sized(72, 52) * scale))
        for column, wide in enumerate((first, width - first - last, last)):
            row.grid_columnconfigure(column, minsize=round(wide * scale))
        small = ctk.CTkFont(size=sized(15, 14))
        ctk.CTkLabel(
            row, text=part.text, font=ctk.CTkFont(size=sized(17, 15), weight="bold"), text_color=COLOR_TEXT_PRIMARY, justify="left", anchor="w",
            wraplength=first - 24,
        ).grid(row=0, column=0, sticky="w", pady=6)
        words = ctk.CTkFrame(row, fg_color="transparent")
        words.grid(row=0, column=1, sticky="w", pady=6)
        for text, font, color in ((part.means, ctk.CTkFont(size=sized(16, 15)), COLOR_TEXT_PRIMARY), (part.below, small, COLOR_TEXT_SECONDARY)):
            if text:
                ctk.CTkLabel(words, text=text, font=font, text_color=color, justify="left", anchor="w", wraplength=width - first - last - 24).pack(anchor="w")
        end = ctk.CTkFrame(row, fg_color="transparent")
        end.grid(row=0, column=2, sticky="e")
        if part.ours:
            ctk.CTkFrame(end, fg_color=COLOR_PRIMARY, corner_radius=3, width=16, height=16).pack(side="left", padx=(0, 8))
        ctk.CTkLabel(end, text=whose, font=small, text_color=COLOR_TEXT_SECONDARY).pack(side="left")
        return row

    def copy(self) -> None:
        self.app.clipboard_clear()
        self.app.clipboard_append(self.options)
        self.note.configure(text="Copied")

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Back")


def marked_line(parent: Any, pieces: Sequence[Tuple[str, bool]], width: int, size: int) -> Any:
    """A text that wraps, on a dark ground. The pieces with True are pink."""
    box = ctk.CTkFrame(parent, fg_color=COLOR_HINT_BAR, corner_radius=4)
    scale, font = box._get_widget_scaling(), ctk.CTkFont(size=size)
    text = tkinter.Text(
        box, background=COLOR_HINT_BAR, foreground=COLOR_TEXT_PRIMARY, borderwidth=0, highlightthickness=0, wrap="word", cursor="",
        font=box._apply_font_scaling(font), spacing1=round(4 * scale), spacing2=round(6 * scale), spacing3=round(4 * scale), height=1, width=1, takefocus=0,
    )
    text.tag_configure("pink", background=COLOR_PRIMARY, foreground=COLOR_ON_PRIMARY)
    for piece, pink in pieces:
        text.insert("end", piece, "pink" if pink else "")
    text.configure(state="disabled")
    room = width - 28
    text.place(x=round(14 * scale), y=round(6 * scale), width=round(room * scale))
    text.update_idletasks()
    high = _height(text)
    text.place_configure(height=high)
    box.configure(width=width, height=round(high / scale) + 12)
    return box


def _height(text: Any) -> int:
    """Of all its lines, in pixels of the screen."""
    counted: Optional[Any] = text.count("1.0", "end", "update", "ypixels")
    return int(counted[-1] if isinstance(counted, tuple) else counted or 0)
