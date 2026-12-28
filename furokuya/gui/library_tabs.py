"""The Japanese, Western and other visual novels as libraries of their own: which games are shown, and the row to switch.

The setting for it is in ``origin``. Without separate libraries the row is not there.
"""

from functools import partial
from typing import Any, Callable, Dict, List, Optional

import customtkinter as ctk

from .. import origin
from ..types import LibraryGame
from .clear_button import ClearButton
from .focus import Control
from .look import text_width
from .theme import (
    COLOR_CANVAS,
    COLOR_ELEVATION_2,
    COLOR_TEXT_SECONDARY,
    MIN_TOUCH_TARGET,
    PLAIN_BUTTON,
    SELECTED_BUTTON,
)

Games = Dict[str, LibraryGame]
# One that is not open: only its text shows, like a filter that is not chosen.
TAB_BUTTON = {**PLAIN_BUTTON, "fg_color": COLOR_CANVAS, "hover_color": COLOR_ELEVATION_2, "text_color": COLOR_TEXT_SECONDARY}


class LibraryTabs:
    """The row above the filters."""

    def __init__(self, app: Any, parent: Any):
        self._app = app
        self.frame = ctk.CTkFrame(parent, fg_color="transparent")
        self.buttons = [
            ClearButton(self.frame, height=MIN_TOUCH_TARGET, command=partial(self.open, library)) for library in origin.LIBRARIES
        ]
        self._others = False  # whether there are games that are neither Japanese nor Western
        self._below = 8  # the room to the filters

    @property
    def separate(self) -> bool:
        return origin.chosen(self._app.config_manager.config) == origin.SEPARATE

    def origin_of(self, game: LibraryGame) -> Optional[str]:
        info = game.get("status_info") or {}
        novel = info.get("vn_info") or game.get("vndb") or {}
        return origin.origin_of(self._app.vndb_scanner.original_language(novel))

    def current(self) -> str:
        """The library that is open. "Other" is there only while a game belongs in it."""
        library = origin.open_library(self._app.config_manager.config)
        return origin.JAPANESE if library == origin.OTHER and not self._others else library

    def games(self, all_games: Games) -> Games:
        """The games the setting shows now, in the open library when they are separate."""
        choice = origin.chosen(self._app.config_manager.config)
        if choice == origin.TOGETHER:
            return dict(all_games)
        origins = {app_id: self.origin_of(game) for app_id, game in all_games.items()}
        self._others = any(one in (None, origin.OTHER) for one in origins.values())
        library = self.current()
        return {app_id: game for app_id, game in all_games.items() if origin.shown(choice, library, origins[app_id])}

    def open(self, library: str) -> None:
        """Switch to this library, at its first game."""
        if library != self.current():
            self._app.config_manager.update_and_save({origin.OPEN_LIBRARY_KEY: library})
            self._app._start_library_anew()

    def controls(self) -> List[Control]:
        shown = self._shown()
        return [
            Control(f"library {library}", button, partial(self.open, library), (3, 0))
            for library, button in zip(origin.LIBRARIES, self.buttons) if library in shown
        ]

    def _shown(self) -> List[str]:
        return [library for library in origin.LIBRARIES if library != origin.OTHER or self._others]

    def refresh(self, listed: Callable[[Games], Games], all_games: Games) -> None:
        """Show the row, or take it away, and say how many games each library has. ``listed`` leaves out the hidden ones."""
        if not self.separate:
            self.frame.grid_remove()
            return
        origins = {app_id: self.origin_of(game) for app_id, game in listed(all_games).items()}
        shown, current = self._shown(), self.current()
        for library, button in zip(origin.LIBRARIES, self.buttons):
            if library not in shown:
                button.pack_forget()
                continue
            count = self._app._count_covers(app_id for app_id, one in origins.items() if origin.shown(origin.SEPARATE, library, one))
            text = f"{origin.LABELS[library]} {count}"
            button.configure(**(SELECTED_BUTTON if library == current else TAB_BUTTON))
            if text != button.cget("text"):
                button.configure(text=text, width=text_width(button.cget("font"), text) + 28)
            button.pack(side="left", padx=(0, 4))
        self.frame.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, self._below))

    def fit(self, compact: bool) -> None:
        """The size of the words, for a small or a large window."""
        self._below = 4 if compact else 8
        for button in self.buttons:
            button.configure(font=ctk.CTkFont(size=18 if compact else 22, weight="bold"), text="")

    def left_out(self, all_games: Games) -> str:
        """What the setting keeps out of the library, or nothing when that is no game."""
        choice = origin.chosen(self._app.config_manager.config)
        count = self._app._count_covers(all_games) - self._app._count_covers(self.games(all_games))
        if choice not in (origin.ONLY_JAPANESE, origin.ONLY_WESTERN) or not count:
            return ""
        kind = "Japanese" if choice == origin.ONLY_JAPANESE else "Western"
        return f"Only {kind} visual novels are shown. {count} other{'s are' if count != 1 else ' is'} left out."

    def elsewhere(self, all_games: Games, matches: Callable[[str, LibraryGame], bool]) -> str:
        """Where else the search finds something, when this library has nothing for it."""
        if not self.separate:
            return ""
        current, found = self.current(), []
        for library in self._shown():
            games = [
                app_id for app_id, game in all_games.items()
                if library != current and origin.shown(origin.SEPARATE, library, self.origin_of(game)) and matches(app_id, game)
            ]
            if games:
                found.append(f"{self._app._count_covers(games)} in {origin.LABELS[library]}")
        return f"The search finds {' and '.join(found)}." if found else ""
