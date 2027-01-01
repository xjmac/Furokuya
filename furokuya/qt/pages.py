"""The library, the game on top of it, and Settings over both.

The library stays alive underneath. A result for a page that has already closed
is not applied there.
"""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from .settings_page import PATCHES, SettingsPage

logger = logging.getLogger(__name__)


class Pages(QObject):
    """Which page is in front, and the library's place in its list."""

    changed = Signal()
    restoreScroll = Signal(float)
    focusWhere = Signal(str)

    def __init__(self, host: Any) -> None:
        super().__init__(host)
        self._host = host
        self._game: Any = None  # the page of a game, while one is open
        self._library_y = 0.0
        self._saved_scroll = 0.0
        self._content_height = 0.0
        self._view_height = 0.0
        self._zone = "LIBRARY"
        self._settings_height = 0

    def _emit(self) -> None:
        self.changed.emit()
        self._host.shell.set_zone(self._zone)
        self.focusWhere.emit(self._zone)

    @property
    def library_bar(self) -> bool:
        """The header is there only for the library, not over a game, Settings or the first run."""
        return self._game is None and self._host._settings_page is None and not self._host._empty_folder

    @Slot(float)
    def noteLibraryScroll(self, y: float) -> None:
        self._library_y = float(y)

    @Slot(float)
    def noteLibraryView(self, height: float) -> None:
        """The visible height of the library list. One scroll unit is a tenth of this."""
        self._view_height = max(0.0, float(height))

    @property
    def library_view_height(self) -> float:
        return self._view_height

    @Slot(str, str)
    def openGame(self, app_id: str, title: str) -> None:
        """Show the page of this game, over the library or in place of another game."""
        host = self._host
        if host._settings_page is not None:
            self.close_settings()
        if self._game is None:
            self._saved_scroll = self._library_y
        game = host._all_supported_games.get(str(app_id)) or {"name": title}
        status = host.library.status_of(str(app_id), game)
        if host._selected_app_id != str(app_id):
            host._patch_result = None
        host._selected_app_id, host._selected_game, host._selected_status = str(app_id), game, status
        self._game = host._game_page = host.game_page
        if host._settings_page is None:
            self._zone = host._input.screen.zone = "DETAIL"
        host.game_page.open(str(app_id), game, status)
        self._emit()
        host.game_page._tell_focus()

    @Slot()
    def closeGame(self) -> None:
        if self._game is None and self._host._game_page is None:
            return
        page, self._game = self._game, None
        self._host._game_page = None
        shown, self._host._selected_app_id = self._host._selected_app_id, None
        self._host._patch_result = None
        if page is not None:
            page.leave()
        if self._host._settings_page is None:
            self._zone = "LIBRARY"
        self._emit()
        self.restoreScroll.emit(self._saved_scroll)
        library = getattr(self._host, "library", None)
        if library is not None:
            library.show_part_of(shown)
            library.return_focus()

    @Slot()
    def openSettings(self) -> None:
        self.open_settings()

    def open_settings(self, section: str = PATCHES) -> None:
        """Show this section, over whatever is open."""
        host = self._host
        if host._settings_page is None:
            host._art_settings_changed = False
            host._settings_page = SettingsPage(host, section, self._settings_height)
            host._settings_page.open()
        else:
            host._settings_page.open_section(section)
        self._zone = "SETTINGS"
        self._emit()
        host.lbl_status.show()  # a problem has another button while Settings is open

    def close_settings(self) -> None:
        """Take the page away. What was changed about the pictures counts for the library now."""
        host = self._host
        page, host._settings_page = host._settings_page, None
        self._zone = "DETAIL" if self._game is not None else "LIBRARY"
        self._emit()
        if page is None:
            return
        page.close()
        if self._game is None and not host._input.focusName:
            host.library.return_focus()  # the page of a game closed behind Settings
        host.lbl_status.show()
        if host._art_settings_changed:
            host._art_settings_changed = False
            host.refresh_data()

    @Slot(float)
    def noteSettings(self, height: float) -> None:
        """The room between the top of the window and the lines at the bottom."""
        if height < 1:
            return
        self._settings_height = int(height)
        page = self._host._settings_page
        if page is not None:
            page.note_room(self._settings_height)

    @Slot(bool)
    def setEmptyFolder(self, empty: bool) -> None:
        self._host._empty_folder = bool(empty)
        if empty and self._zone in ("LIBRARIES", "HEADER"):
            self._zone = "LIBRARY"
        self._emit()

    @Property(bool, notify=changed)
    def libraryBar(self) -> bool:
        return self.library_bar

    @Property(bool, notify=changed)
    def gameOpen(self) -> bool:
        return self._game is not None

    @Property(str, notify=changed)
    def gameTitle(self) -> str:
        return self._host.game_page.title if self._game is not None else ""

    @Property(str, notify=changed)
    def gameAppId(self) -> str:
        return self._host.game_page.app_id if self._game is not None else ""

    @Property(bool, notify=changed)
    def settingsOpen(self) -> bool:
        return self._host._settings_page is not None

    @Property(str, notify=changed)
    def zone(self) -> str:
        return self._zone

    def _library_content_height(self) -> float:
        return self._content_height

    def _set_library_content_height(self, value: float) -> None:
        self._content_height = float(value)
        self.changed.emit()

    libraryContentHeight = Property(float, _library_content_height, _set_library_content_height, notify=changed)

    @Property(QObject, notify=changed)
    def settingsView(self) -> Any:
        page = self._host._settings_page
        return page.view if page is not None else None
