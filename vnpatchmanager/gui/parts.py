"""Pieces that several screens of the window share."""

from typing import Any, Sequence, Tuple

import customtkinter as ctk

from ..types import LibraryStatusInfo
from .status import show_backup_mark, status_word, strip_colors
from .theme import COLOR_ON_SELECTED, COLOR_SELECTED, COLOR_TEXT_SECONDARY

Hint = Tuple[str, str]


class StatusStrip(ctk.CTkFrame):
    """The coloured strip with a game's status, and at its right end the backup and the rating."""

    def __init__(self, parent: Any, status_info: LibraryStatusInfo, *, rating: Any = None, size: int = 13):
        word = status_info.get("status_word") or status_word(status_info)
        strip, ink = strip_colors(word)
        super().__init__(parent, fg_color=strip, corner_radius=0)
        ctk.CTkLabel(self, text=word, font=ctk.CTkFont(size=size, weight="bold"), text_color=ink).pack(
            side="left", padx=(10, 8), pady=2
        )
        # Packed from the right end: the rating comes last.
        details = [f"{float(rating):.1f}"] if rating else []
        if status_info.get("show_backup_mark") or show_backup_mark(status_info):
            details.append("Backup")
        for index, text in enumerate(details):
            ctk.CTkLabel(self, text=text, font=ctk.CTkFont(size=size - 1), text_color=ink).pack(
                side="right", padx=(0, 8 if index else 10), pady=2
            )


class ButtonHints(ctk.CTkFrame):
    """What the pad's buttons do now: each button in a pill, with its action beside it."""

    def __init__(self, parent: Any):
        super().__init__(parent, fg_color="transparent")
        self._hints: Tuple[Hint, ...] = ()

    def show(self, hints: Sequence[Hint]) -> None:
        if tuple(hints) == self._hints:
            return
        self._hints = tuple(hints)
        for child in self.winfo_children():
            child.destroy()
        for button, action in self._hints:
            ctk.CTkLabel(
                self,
                text=button,
                width=24,
                height=24,
                corner_radius=12,
                font=ctk.CTkFont(size=12, weight="bold"),
                fg_color=COLOR_SELECTED,
                text_color=COLOR_ON_SELECTED,
            ).pack(side="left", padx=(0, 6))
            ctk.CTkLabel(self, text=action, font=ctk.CTkFont(size=13), text_color=COLOR_TEXT_SECONDARY).pack(
                side="left", padx=(0, 18)
            )

    def cget(self, attribute_name: str) -> Any:
        if attribute_name == "text":
            return "     ".join(f"{button}  {action}" for button, action in self._hints)
        return super().cget(attribute_name)
