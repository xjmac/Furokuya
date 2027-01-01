"""Which games the open library shows, and the words under the list when some are left out.

The row of tabs is drawn by the shell. This only decides which libraries exist and which games they hold.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from .. import origin
from ..types import LibraryGame

Games = Dict[str, LibraryGame]


class LibraryTabs:
    """The Japanese, Western and other novels, when the user asked for separate libraries."""

    def __init__(self, library: Any) -> None:
        self.library = library
        self._others = False

    @property
    def separate(self) -> bool:
        return origin.chosen(self.library.host.config_manager.config) == origin.SEPARATE

    def origin_of(self, game: LibraryGame) -> Optional[str]:
        info = game.get("status_info") or {}
        novel = info.get("vn_info") or game.get("vndb") or {}
        return origin.origin_of(self.library.host.vndb_scanner.original_language(novel))

    def current(self) -> str:
        """The library that is open. "Other" is there only while a game belongs in it."""
        library = origin.open_library(self.library.host.config_manager.config)
        return origin.JAPANESE if library == origin.OTHER and not self._others else library

    def games(self, all_games: Games) -> Games:
        """The games the setting shows now, in the open library when they are separate."""
        choice = origin.chosen(self.library.host.config_manager.config)
        if choice == origin.TOGETHER:
            return dict(all_games)
        origins = {app_id: self.origin_of(game) for app_id, game in all_games.items()}
        self._others = any(one in (None, origin.OTHER) for one in origins.values())
        library = self.current()
        return {app_id: game for app_id, game in all_games.items() if origin.shown(choice, library, origins[app_id])}

    def shown_libraries(self) -> list:
        return [library for library in origin.LIBRARIES if library != origin.OTHER or self._others]

    def counts(self, listed: Callable[[Games], Games], all_games: Games) -> Dict[str, int]:
        """How many covers each library has, after the hidden games are left out."""
        if not self.separate:
            return {}
        origins = {app_id: self.origin_of(game) for app_id, game in listed(all_games).items()}
        return {
            library: self.library.count_covers(
                app_id for app_id, one in origins.items() if origin.shown(origin.SEPARATE, library, one)
            )
            for library in self.shown_libraries()
        }

    def left_out(self, all_games: Games) -> str:
        """What the setting keeps out of the library, or nothing when that is no game."""
        choice = origin.chosen(self.library.host.config_manager.config)
        count = self.library.count_covers(all_games) - self.library.count_covers(self.games(all_games))
        if choice not in (origin.ONLY_JAPANESE, origin.ONLY_WESTERN) or not count:
            return ""
        kind = "Japanese" if choice == origin.ONLY_JAPANESE else "Western"
        return f"Only {kind} visual novels are shown. {count} other{'s are' if count != 1 else ' is'} left out."

    def elsewhere(self, all_games: Games, matches: Callable[[str, LibraryGame], bool]) -> str:
        """Where else the search finds something, when this library has nothing for it."""
        if not self.separate:
            return ""
        current, found = self.current(), []
        for library in self.shown_libraries():
            games = [
                app_id for app_id, game in all_games.items()
                if library != current
                and origin.shown(origin.SEPARATE, library, self.origin_of(game))
                and matches(app_id, game)
            ]
            if games:
                found.append(f"{self.library.count_covers(games)} in {origin.LABELS[library]}")
        return f"The search finds {' and '.join(found)}." if found else ""
