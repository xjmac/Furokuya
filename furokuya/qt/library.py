"""The library: what a scan finds, and which of it is on screen.

QML draws the covers, or the list beside the selected game. A scan that
changes three games changes three rows. The list is never reset, so the
scroll and the selected game stay where they were.
"""

from __future__ import annotations

import logging
import threading
import time
from functools import partial
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, cast

from PySide6.QtCore import (
    Property,
    QAbstractListModel,
    QModelIndex,
    QObject,
    QTimer,
    Qt,
    Signal,
    Slot,
)

from .. import origin
from ..backup_manager import BackupManager
from ..novel_parts import find_novels, includes
from ..patch_execution import PatchExecutionEngine
from ..scan_status import ScanStatus
from ..steam_play import steam_game_id
from ..steam_scanner import SteamScanner
from ..swap_recovery import game_folder_exists
from ..types import LibraryGame, LibraryStatusInfo
from . import covers, hidden, jobs, playing, vndb_details
from . import outside
from .action_state import SCAN_QUEUED_MESSAGE, game_action_blocked, show_busy
from .closing import CLOSING_MESSAGE
from .constants import APPLY, FILTER_ORDER, GET_PATCH, OPEN, PLAY, SHOW_AGAIN, SORT_ORDER, STOP
from .errors import report
from .focus import Control, in_rows
from .game_status import facts, ready_first, show_backup_mark, status_lines, status_word, strip_colors, strip_text, vndb_url
from .library_layout import (
    RING_SPACE,
    RING_WIDTH,
    ROW_INSET,
    STRIP_HEIGHT,
    STRIP_OVERHANG,
    TITLE_HEIGHT,
    LibraryLayout,
    layout_for,
    list_layout_for,
)
from .library_tabs import LibraryTabs
from .links import open_link
from .rows import AnyIndex
from .scan_note import scan_note
from .stage import Scene
from .theme import COLOR_ERROR, COLOR_TEXT_MUTED, COLOR_WARNING, STRIP_NOTICE, STRIP_READY, ink_of
from .vndb_list import VndbList

logger = logging.getLogger(__name__)

# How far the opening screen is then.
GAMES_FOUND = 0.6
LIBRARY_READ = 0.8

SEARCH_MS = 60

_ROLES = ("appId", "title", "statusWord", "coverUrl", "selected", "installed", "step")

_LEGACY_SORTS = {
    "Title (A-Z)": "A-Z",
    "Title (Z-A)": "Z-A",
    "VNDB Rating": "Rating",
}

Slice = Tuple[str, float]
_SHOW_S = 2.0  # a scan waits this long at most for the window, which may be closing


class Shown(QAbstractListModel):
    """The games on screen."""

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._rows: List[Dict[str, Any]] = []
        self._roles = {Qt.ItemDataRole.UserRole + 1 + index: name.encode() for index, name in enumerate(_ROLES)}
        self.resets = 0

    def roleNames(self) -> dict:
        return self._roles

    def rowCount(self, parent: AnyIndex = QModelIndex()) -> int:  # noqa: B008
        if parent.isValid():
            return 0
        return len(self._rows)

    def data(self, index: AnyIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self._rows):
            return None
        name = self._roles.get(role)
        if name is None:
            return None
        return self._rows[index.row()].get(name.decode())

    def beginResetModel(self) -> None:
        self.resets += 1
        super().beginResetModel()

    def ids(self) -> List[str]:
        return [row["appId"] for row in self._rows]

    def sync(self, rows: Sequence[Dict[str, Any]]) -> None:
        """Make the list these rows.

        Each place gets its new game, and only the end of the list becomes longer or shorter. When games move, or come
        and go in the middle, the view keeps the card that it shows and moves the start of the list instead. After a
        sort its first rows could not be reached any more.
        """
        nowhere, now = QModelIndex(), self._rows
        if len(rows) < len(now):
            self.beginRemoveRows(nowhere, len(rows), len(now) - 1)
            del now[len(rows):]
            self.endRemoveRows()
        first = None
        for index, row in enumerate(rows[:len(now)]):
            if now[index] != row:
                now[index] = dict(row)
                first = index if first is None else first
            elif first is not None:
                self._tell(first, index - 1)
                first = None
        if first is not None:
            self._tell(first, len(now) - 1)
        if len(rows) > len(now):
            self.beginInsertRows(nowhere, len(now), len(rows) - 1)
            now.extend(dict(row) for row in rows[len(now):])
            self.endInsertRows()

    def _tell(self, first: int, last: int) -> None:
        self.dataChanged.emit(self.index(first, 0), self.index(last, 0), [])

    def _index_of(self, app_id: str) -> int:
        for index, row in enumerate(self._rows):
            if row["appId"] == app_id:
                return index
        return -1

    def set_cover(self, app_id: str, url: str) -> bool:
        """One row, when its cover file changed. False when the address is the same."""
        index = self._index_of(str(app_id))
        if index < 0 or self._rows[index].get("coverUrl") == url:
            return False
        self._rows[index] = {**self._rows[index], "coverUrl": url}
        self._tell(index, index)
        return True

    def set_steps(self, steps: Mapping[str, str]) -> None:
        """What X does for these games now."""
        for index, row in enumerate(self._rows):
            step = steps.get(row["appId"], row["step"])
            if step != row["step"]:
                self._rows[index] = {**row, "step": step}
                self._tell(index, index)

    def mark_selected(self, app_id: Optional[str]) -> None:
        """The ring follows the pad. This only keeps the row's selected flag with it."""
        for index, row in enumerate(self._rows):
            want = row["appId"] == app_id
            if bool(row.get("selected")) == want:
                continue
            self._rows[index] = {**row, "selected": want}
            self._tell(index, index)


class Library(QObject):
    """One controller for the list of games."""

    layoutChanged = Signal()

    def __init__(self, host: Any) -> None:
        super().__init__(host)
        self.host = host
        self.shown = Shown(self)
        self.tabs = _Tabs(self)
        self.tab_logic = LibraryTabs(self)
        self.covers = covers.CoverProvider()
        host.steam_scanner = host.service.steam_scanner
        host.vndb_scanner = host.service.vndb_scanner
        host.non_steam_manager = host.services.non_steam_manager
        host._all_supported_games = {}
        host._status_stamps = {}
        host._selected_app_id = None
        host._selected_game = None
        host._selected_status = None
        host._action_app_id = None
        host.vndb_list = VndbList(host)
        self._order: List[str] = []
        self._focused_app_id: Optional[str] = None
        self._novels: Dict[str, Any] = {}
        self._cover_of: Dict[str, str] = {}
        self._chosen_parts: Dict[str, str] = {}
        self._cover_urls: Dict[str, str] = {}
        self._cover_lock = threading.Lock()
        self._seen = False
        self._empty_page = False
        self._columns = 3
        self._layout = layout_for(0)
        self._cell_w = 0
        self._cell_h = 0
        self._card_key: Any = None
        self._card_rows: List[Sequence[Control]] = []
        self._tab_controls: List[Control] = []
        self.main_slices: List[Slice] = []
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_MS)
        self._search_timer.timeout.connect(self._search_ready)
        self._sync_cells()

    # -- what QML reads

    @Property(QObject, constant=True)
    def model(self) -> QObject:
        return self.shown

    @Property(QObject, constant=True)
    def libraries(self) -> QObject:
        return self.tabs

    @Property(int, notify=layoutChanged)
    def columns(self) -> int:
        return self._columns

    @Property(int, notify=layoutChanged)
    def gap(self) -> int:
        return self._layout.gap[0]

    @Property(int, notify=layoutChanged)
    def margin(self) -> int:
        return self._layout.margin

    @Property(bool, notify=layoutChanged)
    def staged(self) -> bool:
        """Covers are bare: the stage above them says the title and the status."""
        return self._layout.staged and self.host.shell.viewName != "List"

    @Property(int, notify=layoutChanged)
    def listWidth(self) -> int:
        return self._layout.list_width if self.host.shell.viewName == "List" else 0

    @Property(int, notify=layoutChanged)
    def coverWidth(self) -> int:
        return self._layout.cover[0]

    @Property(int, notify=layoutChanged)
    def coverHeight(self) -> int:
        return self._layout.cover[1]

    @Property(int, notify=layoutChanged)
    def cellWidth(self) -> int:
        return self._cell_w

    @Property(int, notify=layoutChanged)
    def cellHeight(self) -> int:
        return self._cell_h

    ringWidth = Property(int, lambda self: RING_WIDTH, constant=True)
    ringSpace = Property(int, lambda self: RING_SPACE, constant=True)
    rowInset = Property(int, lambda self: ROW_INSET, constant=True)
    stripHeight = Property(int, lambda self: STRIP_HEIGHT, constant=True)
    stripOverhang = Property(int, lambda self: STRIP_OVERHANG, constant=True)
    titleHeight = Property(int, lambda self: TITLE_HEIGHT, constant=True)

    # -- scan

    def manual_scan(self) -> None:
        """Scan started by the owner (Scan button or pad): retry an offline share or VNDB at once."""
        if jobs.closing(self.host):
            show_busy(self.host, CLOSING_MESSAGE)
            return
        self.refresh_data(manual=True)

    def refresh_data(self, manual: bool = False) -> None:
        """Scans Steam, then the patch folder, then what VNDB adds.

        Automatic scans keep the offline window. ``manual`` ignores it.
        """
        host = self.host
        if host._scan_running:
            host._scan_requested = True
            if manual:
                host._scan_requested_manual = True
                show_busy(host, SCAN_QUEUED_MESSAGE)
            return
        self.stop_prefetch()
        if self.folder_missing():
            self.show_empty_folder()
            self.stop_progress(scan=True)
            self.rescan_finished(refreshed=False)
            return
        self.hide_empty_folder()
        jobs.library_status(host, "Reading the Steam library and the patches", COLOR_TEXT_MUTED)
        generation = self.begin_scan()
        if not host._all_supported_games or self._empty_page:
            self.say_empty()
        host.refresh_settings("patches")
        host.progress_bar.configure(mode="indeterminate")
        host.progress_bar.start()

        def _worker() -> None:
            try:
                outside.note_waiting(host)
                installed = host.steam_scanner.get_installed_games()
                owned = host.steam_scanner.get_owned_games()
                all_games = {**owned, **installed}
                self._later(host.opening_step, GAMES_FOUND)
                for app_id, game in installed.items():
                    if game.get("old_app_id"):
                        host.cover_manager.adopt_art(app_id, game["old_app_id"])
                if not host._all_supported_games:
                    try:
                        saved = self.build_supported({key: dict(value) for key, value in all_games.items()})
                    except Exception as exc:
                        logger.warning("Could not build the saved library view: %s", exc, exc_info=True)
                        saved = {}
                    if saved:
                        self._later(host.opening_step, LIBRARY_READ)
                        if host.config_manager.config.get("mode", "local") == "smb":
                            self.mark_checking(saved)
                        covers.draw_ahead(host, saved)
                        self._now(self.show_saved_library, saved)
                if manual:
                    host.vndb_scanner.clear_offline()
                    host.repo.refresh_patches(manual=True)
                else:
                    host.repo.refresh_patches()
                supported = self.build_supported({key: dict(value) for key, value in all_games.items()})
                covers.draw_ahead(host, supported)
                self._now(self.show_scan_result, supported, generation)
                self._later(self.start_prefetch, supported)
                if self.ask_vndb(all_games):
                    news = self.build_supported(all_games)
                    self._now(self.show_vndb_news, news, generation)
                    self._later(self.start_prefetch, news)
                self._later(self.show_offline_note)
                self._later(host.vndb_list.scanned)
                self.finish_added_games()
            except Exception as exc:
                err_msg = str(exc)
                logger.error("Error during refresh: %s", err_msg, exc_info=True)
                self._later(self.clear_checking)
                self._later(self.rescan_finished, False, False, generation)
                self._later(jobs.library_status, host, f"Error: {err_msg}", COLOR_ERROR)
            finally:
                self._later(self.scan_worker_done, generation)

        threading.Thread(target=_worker, daemon=True).start()

    def _later(self, fn: Any, *args: Any) -> None:
        """Queue ``fn`` for the window thread and time that one piece of work."""
        name = getattr(fn, "__name__", "library")

        def run() -> None:
            started = time.perf_counter()
            try:
                fn(*args)
            finally:
                self.main_slices.append((name, (time.perf_counter() - started) * 1000.0))

        self.host.run_on_main_thread(run)

    def _now(self, fn: Any, *args: Any) -> None:
        """Worker thread. Like ``_later``, and wait until it is done.

        A new list is the longest piece of work the window has. A scan that went on meanwhile would take turns with
        it, and make it several times as long.
        """
        done = threading.Event()

        def shown() -> None:
            try:
                fn(*args)
            finally:
                done.set()

        shown.__name__ = getattr(fn, "__name__", "library")
        self._later(shown)
        done.wait(_SHOW_S)

    def folder_missing(self) -> bool:
        config = self.host.config_manager.config
        if config.get("mode", "local") == "smb":
            return False
        return not str(config.get("local_path", "")).strip()

    def show_empty_folder(self) -> None:
        self.host.pages.setEmptyFolder(True)
        jobs.library_status(self.host, "", COLOR_TEXT_MUTED)
        self.host.show_first_run()

    def hide_empty_folder(self) -> None:
        """A folder is set, or a scan has a library. The first page goes with the flag."""
        self.host.firstRun.hide()
        if self.host._empty_folder:
            self.host.pages.setEmptyFolder(False)

    def say_empty(self) -> None:
        """Furoko says why there is nothing to list. The footer already says it too."""
        self._empty_page = True
        self.host.show_empty_page()

    def describe_empty(self):
        """Her pose, the words and the buttons for the list that is on screen now."""
        from .empty_page import what_to_say

        host = self.host
        shown = self.canonical_filter()
        games = host._all_supported_games or {}
        listed = self.library_games() if shown == "hidden" else self.listed_games()
        checking = any((game.get("status_info") or {}).get("checking") for game in listed.values())
        query = host.shell.searchText.strip()
        elsewhere = ""
        if query:
            elsewhere = self.tab_logic.elsewhere(
                self.without_hidden(games), partial(self.search_finds, query.lower()),
            )
        counts = {fid: count for fid, count in host.shell._counts.items() if count is not None}
        return what_to_say(
            shown,
            counts,
            query=query,
            elsewhere=elsewhere,
            left_out=self.tab_logic.left_out(games),
            scanning=bool(host._scan_running or checking),
        )

    def begin_scan(self) -> int:
        self.host._scan_running = True
        self.host._scan_generation += 1
        return self.host._scan_generation

    def finish_added_games(self) -> None:
        """Worker thread. A game without an icon is no reason for a failed scan."""
        try:
            self.host.non_steam_manager.give_missing_icons()
        except Exception as exc:
            logger.warning("Could not give the added games their icons: %s", exc)
        try:
            self.host.non_steam_manager.settle_hiding()
        except Exception as exc:
            logger.warning("Could not tell Steam which games it should hide: %s", exc)

    def ask_vndb(self, all_games: Dict[str, Any]) -> bool:
        """Worker thread. True when something about these games is different afterwards."""

        def _known() -> Dict[str, Any]:
            records: Dict[str, Any] = {app_id: self.host.service._vn_info_for(str(app_id)) for app_id in all_games}
            for app_id, game in all_games.items():
                if game.get("is_non_steam") and not records[app_id]:
                    records[app_id] = self.host.vndb_scanner.novel_named(self.host.service.shortcut_title(game)) or {}
            return {app_id: {**record, "cached_at": None} for app_id, record in records.items() if record}

        before = _known()
        synced = self.host.vndb_scanner.sync_vndb_snapshot(timeout_sec=8, force=False)
        steam_ids = [app_id for app_id, game in all_games.items() if not game.get("is_non_steam")]
        outdated = self.host.vndb_scanner.outdated_ids(steam_ids)
        if outdated:
            self.host.vndb_scanner.check_app_ids(outdated)
        self.host.vndb_scanner.ask_for_names(self.names_to_ask(all_games))
        return bool(synced) or _known() != before

    def names_to_ask(self, all_games: Dict[str, Any]) -> List[str]:
        """Titles of non-Steam games the downloaded list does not have."""
        chosen = self.host.config_manager.chosen_novels()
        names = []
        for app_id, game in all_games.items():
            if not game.get("is_non_steam") or str(game.get("shortcut_app_id") or app_id) in chosen:
                continue
            name = self.host.service.shortcut_title(game)
            if (
                self.host.service._include_in_library({**game, "name": name}, {}, None)
                and self.host.non_steam_manager.says_enough(name)
                and not self.host.non_steam_manager.match_vn_metadata(name).get("vndb_id")
            ):
                names.append(name)
        return names

    def build_supported(self, all_games: Dict[str, Any]) -> Dict[str, LibraryGame]:
        """The visual novels, and every other game Furokuya changed, with a status for each."""
        supported: Dict[str, LibraryGame] = {}
        chosen_novels = self.host.config_manager.chosen_novels()
        no_patch_needed = self.host.config_manager.no_patch_needed()
        for app_id, game_data in all_games.items():
            app_key = str(app_id)
            if not app_key or app_key == "0":
                continue
            is_non_steam = game_data.get("is_non_steam", False)
            if not is_non_steam:
                game_data.setdefault("steam_app_id", app_key)
            game_path = Path(game_data["path"]) if game_data.get("path") else None
            if is_non_steam:
                game_data["is_installed"] = bool(game_path and game_folder_exists(game_path))
                game_data["name"] = self.host.service.shortcut_title(game_data)
            vn_info = self.host.service._vn_info_for(app_key)
            patch_info = self.host.repo.available_patches.get(app_key)
            if not self.host.service._include_in_library(game_data, vn_info, patch_info):
                if game_path is None or not self.host.service.changed_by_furokuya(game_path):
                    continue
            display_vn = dict(vn_info) if vn_info else {}
            shortcut_id = str(game_data.get("shortcut_app_id") or app_key)
            game_data["no_patch_needed"] = bool(is_non_steam) and shortcut_id in no_patch_needed
            chosen_vn = self.host.vndb_scanner.record_of(chosen_novels.get(shortcut_id)) if is_non_steam else None
            if chosen_vn is not None:
                display_vn = dict(chosen_vn)
            elif is_non_steam and game_data.get("name"):
                matched = self.host.non_steam_manager.match_vn_metadata(game_data["name"])
                if matched.get("vndb_id"):
                    matched_aid = str(matched.get("matched_app_id") or "")
                    matched_info = self.host.service._vn_info_for(matched_aid) if matched_aid else {}
                    if matched_info:
                        display_vn = dict(matched_info)
                else:
                    named = self.host.vndb_scanner.novel_named(game_data["name"])
                    if named:
                        display_vn = dict(named)
            game_data["vndb"] = display_vn
            cur_name = game_data.get("name", "")
            if not cur_name or str(cur_name).startswith("Steam App #"):
                steam_title = display_vn.get("steam_title")
                vn_title = display_vn.get("vn_title")
                patch_name = patch_info.get("game_name") if patch_info else None
                if steam_title:
                    game_data["name"] = steam_title
                elif vn_title:
                    game_data["name"] = vn_title
                elif patch_name:
                    game_data["name"] = patch_name
            supported[app_key] = game_data
        try:
            from ..novel_parts import fold_addons

            fold_addons(supported, SteamScanner.get_addons(all_games))
        except Exception:
            logger.warning("Could not fold add-ons into their games", exc_info=True)
        for app_id, game_data in list(supported.items()):
            try:
                game_data["status_info"] = self.compute_status(app_id, game_data)
            except Exception as exc:
                logger.error("Left out %s: %s", game_data.get("name", app_id), exc, exc_info=True)
                del supported[app_id]
        return supported

    def compute_status(self, app_id: str, game_data: LibraryGame) -> LibraryStatusInfo:
        """Installation, patch, backup and rating. One game's failure does not hide the others."""
        vn_info = game_data.get("vndb") or {}
        patch_info = self.host.repo.available_patches.get(str(app_id))
        install_path = game_data.get("path")
        self.read_cover(app_id)
        is_installed = bool(game_data.get("is_installed", True)) and bool(install_path)
        if is_installed and install_path:
            self.host._status_stamps[str(app_id)] = outside.game_stamp(install_path)
        no_patch = bool(game_data.get("no_patch_needed"))
        is_patched = no_patch or bool(
            is_installed and install_path and PatchExecutionEngine.get_patch_status(install_path, patch_info, dict(vn_info))
        )
        from ..backup_manager import BackupStatus

        backup = BackupStatus(False, False, False)
        if is_installed and install_path:
            backup = BackupManager.backup_status(install_path)
        has_local_patch = str(app_id) in self.host.repo.available_patches
        info: LibraryStatusInfo = {
            "is_installed": is_installed,
            "is_patched": is_patched,
            "no_patch_needed": no_patch,
            "has_backup": backup.exists,
            "has_clean_backup": backup.clean,
            "backup_unreadable": backup.unreadable,
            "has_local_patch": has_local_patch,
            "has_vndb_18_patch": bool(vn_info.get("has_18plus_en_patch", False)),
            "is_non_steam": bool(game_data.get("is_non_steam", False)),
            "rating": vn_info.get("rating"),
            "vn_info": vn_info,
            "patch_info": patch_info,
            "search_haystack": self.search_text(app_id, game_data),
        }
        word = status_word(info)
        info["status_word"] = word
        info["status_text"] = word
        info["show_backup_mark"] = show_backup_mark(info)
        return info

    @staticmethod
    def search_text(app_id: str, game_data: LibraryGame) -> str:
        """Everything the search finds a game by, also the other titles and the aliases."""
        novel = game_data.get("vndb") or {}
        others: Any = novel.get("other_titles") or ()
        if isinstance(others, str):
            others = [line for line in others.splitlines() if line]
        aliases: Any = novel.get("aliases") or ()
        if isinstance(aliases, str):
            aliases = [aliases] if aliases else ()
        parts = [
            game_data.get("name"),
            " ".join(game_data.get("addons") or ()),
            novel.get("vn_title"),
            str(app_id),
            novel.get("vn_id"),
            *others,
            *aliases,
        ]
        return "\n".join(str(part) for part in parts if part).lower()

    def status_of(self, app_id: str, game_data: LibraryGame) -> LibraryStatusInfo:
        return game_data.get("status_info") or self.compute_status(app_id, game_data)

    @staticmethod
    def mark_checking(games: Dict[str, LibraryGame]) -> None:
        """The saved view in SMB mode, before the share has answered."""
        for game_data in games.values():
            info = game_data.get("status_info")
            if info is None:
                continue
            info["checking"] = True
            info["status_word"] = info["status_text"] = status_word(info)
            info["show_backup_mark"] = False

    def clear_checking(self) -> None:
        """A scan that ended without a library falls back to the patch map we have."""
        changed = False
        for app_id, game_data in self.host._all_supported_games.items():
            info = game_data.get("status_info")
            if info and info.get("checking"):
                game_data["status_info"] = self.compute_status(str(app_id), game_data)
                changed = True
        if changed:
            self.apply()

    def show_saved_library(self, saved: Dict[str, LibraryGame]) -> None:
        """The saved library, while the network scan is still running."""
        if self.host._all_supported_games:
            return
        self.populate(saved, final=False)
        patches = "share" if self.host.config_manager.config.get("mode", "local") == "smb" else "folder"
        jobs.library_status(self.host, f"Checking the patch {patches} and VNDB", COLOR_TEXT_MUTED)

    def is_offline(self) -> bool:
        return getattr(self.host.repo, "smb_offline", False) is True or self.host.vndb_scanner.is_offline() is True

    def show_scan_result(self, supported: Dict[str, LibraryGame], generation: Optional[int] = None) -> None:
        """A finished scan. The result of an action matters more than the offline note."""
        has_message = self.host._pending_success_message is not None
        self.populate(supported, generation=generation)
        if not has_message:
            self.show_scan_note()

    def show_vndb_news(self, supported: Dict[str, LibraryGame], generation: Optional[int] = None) -> None:
        """VNDB had news after the scan was shown. What the footer says since then stays."""
        text, color = self.host.lbl_status.cget("text"), self.host.lbl_status.cget("text_color")
        self.show_scan_result(supported, generation)
        if text:
            jobs.library_status(self.host, text, color)

    def show_offline_note(self) -> None:
        if not self.host.lbl_status.cget("text"):
            self.show_scan_note()

    def show_scan_note(self) -> None:
        text = scan_note(self.host.repo, self.listed_games())
        if not text and self.is_offline():
            text = "Offline: showing saved data (patch share or VNDB not reachable)."
        if text:
            jobs.library_status(self.host, text, COLOR_WARNING)

    def scan_worker_done(self, generation: Optional[int] = None) -> None:
        """The scan worker ended. Run one queued rescan, or unblock actions."""
        host = self.host
        host._scan_running = False
        host.opening_close()
        self.stop_progress(scan=True)
        if self._empty_page and not host._scan_requested:
            self.say_empty()
        if host._scan_requested:
            host._scan_requested = False
            manual = host._scan_requested_manual
            host._scan_requested_manual = False
            self.refresh_data(manual=manual)
            return
        host.refresh_settings("patches")
        if not self.began_before_change(generation):
            host._rescan_pending = False

    def began_before_change(self, generation: Optional[int]) -> bool:
        """A scan that may have read the disk before the last change. Its list is still shown."""
        return generation is not None and generation < self.host._rescan_floor

    def stop_progress(self, scan: bool = False) -> None:
        if jobs.busy(self.host) if scan else self.host._scan_running:
            return
        bar = self.host.progress_bar
        bar.stop()
        bar.configure(mode="determinate")
        bar.set(0)

    def stop_prefetch(self) -> None:
        cancel = getattr(self.host, "_cover_cancel", None)
        if cancel is not None:
            cancel.set()

    def start_prefetch(self, supported: Dict[str, LibraryGame]) -> None:
        """Fetch missing art in the background. One that is already going ends by itself."""
        self.stop_prefetch()
        cancel = threading.Event()
        self.host._cover_cancel = cancel

        def _found(app_id: str) -> None:
            self._later(self.note_cover, app_id)

        threading.Thread(
            target=covers.prefetch,
            args=(self.host, supported, cancel, _found),
            daemon=True,
        ).start()

    def note_cover(self, app_id: str) -> None:
        """The file is there. Show it, unless this row already has this version."""
        if self.host._destroyed:
            return
        self.shown.set_cover(str(app_id), self.read_cover(app_id))

    def read_cover(self, app_id: str) -> str:
        """Look at the cover file again. A scan does it for every game, in its own thread.

        The window only takes what is known: each look at a file lets that thread run, and a thousand of them would
        hold the window up for half a second. The lock keeps an older answer from replacing a newer one.
        """
        with self._cover_lock:
            url = self._cover_urls[str(app_id)] = covers.cover_url(self.host, app_id)
        return url

    # -- after a change

    def refresh_after_action(self) -> None:
        """Re-read the game that just changed. A full scan is used when there is no library yet."""
        games = self.host._all_supported_games
        if self.host._scan_running or not games:
            self.refresh_data()
            return
        wanted = getattr(self.host, "_action_app_id", None)
        self.host._action_app_id = None
        targets = {str(key): key for key in games}
        self.refresh_status([targets[wanted]] if wanted in targets else list(games))

    def refresh_status(self, keys: List[str]) -> None:
        """Read the status of these games again, on a worker, and redraw."""
        games = self.host._all_supported_games

        def _worker() -> None:
            try:
                updated = {key: self.compute_status(str(key), games[key]) for key in keys}
                self._later(self.apply_status_refresh, games, updated, generation)
            except Exception:
                logger.warning("Could not refresh the game status after an action", exc_info=True)
                self._later(self.rescan_finished, False, True, generation)
            finally:
                self._later(self.scan_worker_done, generation)

        generation = self.begin_scan()
        threading.Thread(target=_worker, daemon=True).start()

    def apply_status_refresh(self, games: Dict[str, LibraryGame], updated: Dict[Any, Any], generation: Optional[int] = None) -> None:
        if games is not self.host._all_supported_games:
            self.rescan_finished(refreshed=False, generation=generation)
            return
        for key, info in updated.items():
            games[key]["status_info"] = info
        self.populate(games, generation=generation)

    def rescan_finished(self, refreshed: bool = True, show_message: bool = True, generation: Optional[int] = None) -> None:
        """Unblock game actions, unless another scan was already asked for or this one started too early."""
        host = self.host
        if host._scan_requested:
            if refreshed:
                self.refresh_open_game_page()
            return
        pending = host._pending_success_message
        if not self.began_before_change(generation):
            host._rescan_pending = False
            host._pending_success_message = None
            if host._patch_run is not None and getattr(host._patch_run, "ended", False):
                if refreshed and host._game_page is not None:
                    host._patch_run = None
                    host.follow_stage()
                else:
                    host._show_run(None)
        if refreshed:
            self.refresh_open_game_page()
        if pending and show_message:
            jobs.library_status(host, *pending)
        if host._settings_save_error and show_message:
            jobs.library_status(host, host._settings_save_error, COLOR_ERROR)

    def refresh_open_game_page(self) -> None:
        """The open page shows the new state. A game the scan lost closes, except while offline."""
        page = self.host._game_page
        app_id = getattr(self.host, "_selected_app_id", None)
        if page is None or not app_id:
            return
        games = self.host._all_supported_games or {}
        game = games.get(app_id) or games.get(str(app_id))
        if game is None:
            game = next((item for key, item in games.items() if str(key) == str(app_id)), None)
        if game is None:
            self.selected_game_is_gone(page)
            return
        page.game_gone = False
        self.host._selected_game = game
        self.host._selected_status = self.status_of(str(app_id), game)
        self.host._remount_game_page()

    def selected_game_is_gone(self, page: Any) -> None:
        """The scan no longer lists the open game. A failed or offline scan does not count."""
        status = getattr(self.host.repo, "scan_status", None)
        if self.is_offline() or (isinstance(status, ScanStatus) and status.failed):
            return
        if getattr(page, "confirming", False):
            page.refresh_due = page.game_gone = True
            return
        name = (getattr(page, "game_data", None) or {}).get("name", "The game")
        self.host.pages.closeGame()
        jobs.library_status(self.host, f"{name} is no longer in the library.", COLOR_WARNING)

    # -- what is shown

    def populate(self, supported: Dict[str, LibraryGame], final: bool = True, generation: Optional[int] = None) -> None:
        """Store a scan result and draw it. ``final=False`` is the saved view: actions stay as they are."""
        self.host._all_supported_games = supported
        vndb_details.forget(self.host)
        self.hide_empty_folder()
        self._seen = True
        self.apply()
        self.host.opening_close()
        if not final:
            return
        self.rescan_finished(refreshed=True, generation=generation)

    def note_search(self) -> None:
        """The field changed. The list follows a moment later, so typing does not rebuild on every letter."""
        self._search_timer.start(SEARCH_MS)

    @Slot()
    def _search_ready(self) -> None:
        if not self._seen or self.host._empty_folder:
            return
        self.apply()

    def refit(self) -> None:
        """The window changed size. The same rows stay; only the columns and the height move."""
        if not self._seen:
            self._layout = self._layout_now()
            self._columns = 1 if self.host.shell.viewName == "List" else self._layout.columns
            self._sync_cells()
            self.layoutChanged.emit()
            return
        self._place()
        self.host._input._load()

    def apply(self, place: Optional[float] = None) -> None:
        """Filter, sort and search. Until the first scan has drawn, nothing here moves the list."""
        if not self._seen or self.host._empty_folder:
            return
        host = self.host
        anchor = self._anchor()
        previous = list(self._order)
        listed_all = self.without_hidden(host._all_supported_games)
        hidden_games = {app_id: game for app_id, game in host._all_supported_games.items() if app_id not in listed_all}
        self._novels = {**find_novels(listed_all), **find_novels(hidden_games)}
        self.count_filters()
        if not host._all_supported_games:
            jobs.library_status(host, "Scan complete. No visual novels found.", COLOR_TEXT_MUTED)
            self._order = []
            self._focused_app_id = None
            self.shown.sync([])
            self._place()
            self.say_empty()
            self._after_apply(place)
            return
        query = host.shell.searchText.strip().lower()
        active = host.shell.filter
        listed = self.listed_games()
        if self.canonical_filter() == "hidden":
            library_games = self.library_games()
            games = {app_id: game for app_id, game in library_games.items() if app_id not in listed}
            active = "all"
        else:
            games = listed
        matched: Dict[str, LibraryGame] = {}
        for app_id, game_data in games.items():
            info = self.status_of(app_id, game_data)
            game_data["status_info"] = info
            if not self.filter_matches(info, active):
                continue
            if query and not self.search_finds(query, app_id, game_data):
                continue
            matched[app_id] = game_data
        matched = self.one_per_novel(matched)
        if anchor is not None:
            anchor = self._cover_of.get(anchor, anchor)
        total = self.count_covers(games)
        if not matched:
            left_out = "" if query or games else self.tab_logic.left_out(host._all_supported_games)
            jobs.library_status(host, left_out or "Filter active: 0 matches.", COLOR_TEXT_MUTED)
            self._order = []
            self.shown.sync([])
            self._place()
            self.say_empty()
            self._after_apply(place)
            return
        ordered = self._sorted(matched)
        order = [str(app_id) for app_id in ordered]
        moved_from = self.restore_focus(anchor, previous, order)
        self._empty_page = False
        self.host.emptyPage.hide()
        rows = [self._row(app_id, ordered[app_id]) for app_id in order]
        self.shown.sync(rows)
        self._place()
        if len(matched) == total:
            status = self.tab_logic.left_out(host._all_supported_games)
        else:
            status = f"Showing {len(matched)} of {total} games."
        note = scan_note(host.repo, listed)
        if moved_from is not None and host._input.screen.zone == "LIBRARY":
            gone = (host._all_supported_games.get(moved_from) or {}).get("name") or moved_from
            status = f"{status} {gone} is no longer in this view.".lstrip()
        elif note:
            jobs.library_status(host, note, COLOR_WARNING)
            self._after_apply(place)
            return
        jobs.library_status(host, status, COLOR_TEXT_MUTED)
        self._after_apply(place)

    def _after_apply(self, place: Optional[float]) -> None:
        self._card_key = None
        walker = self.host._input
        walker._load()
        if walker.screen.zone == "LIBRARY" and self._focused_app_id:
            if walker.screen.focus_on(self._focused_app_id):
                walker.publish(scroll=False, mark=False)
        self.host.shell.sync_hints()
        if place is not None:
            self.host.pages.restoreScroll.emit(float(place))

    def _layout_now(self) -> LibraryLayout:
        shell = self.host.shell
        if shell.viewName == "List":
            return list_layout_for(shell.width)
        return layout_for(shell.width, shell.height)

    def _sync_cells(self) -> None:
        """One cell is a cover plus its ring, and the gap before the next."""
        cover_w, cover_h = self._layout.cover
        if self.host.shell.viewName == "List":
            self._cell_w = max(self._layout.list_width, cover_w)
            self._cell_h = cover_h + 2 * ROW_INSET - 2
            return
        gap_x, gap_y = self._layout.gap
        self._cell_w = cover_w + 2 * RING_SPACE + gap_x
        extra = 0 if self._layout.staged else TITLE_HEIGHT
        self._cell_h = cover_h + 2 * RING_SPACE + gap_y + extra

    def _place(self) -> None:
        listing = self.host.shell.viewName == "List"
        self._layout = self._layout_now()
        self._columns = 1 if listing else self._layout.columns
        self._sync_cells()
        count = self.shown.rowCount()
        stage = getattr(self.host, "stage", None)
        if stage is not None:
            stage.fit(self._layout, count, listing)
        height = self._content_height(count)
        if self.host.pages.libraryContentHeight != height:
            self.host.pages.libraryContentHeight = height
        self.layoutChanged.emit()

    def _content_height(self, count: int) -> float:
        """The list's own height. A test may set a taller one; the view adds only the extra."""
        if count <= 0:
            return 0.0
        if self.host.shell.viewName == "List":
            return float(count * self._cell_h)
        columns = max(1, self._columns)
        rows = (count + columns - 1) // columns
        return float(rows * self._cell_h)

    def _row(self, app_id: str, game: LibraryGame) -> Dict[str, Any]:
        info = self.status_of(app_id, game)
        title = self.name_in_list(app_id, game) if self.host.shell.viewName == "List" else self.name_on_cover(app_id, game)
        return {
            "appId": str(app_id),
            "title": title or str(app_id),
            "statusWord": info.get("status_word") or status_word(info),
            "coverUrl": self._cover_urls.get(str(app_id)) or self.read_cover(app_id),
            "selected": str(app_id) == self._focused_app_id,
            "installed": bool(info.get("is_installed", True)),
            "step": self.next_step(app_id, game),
        }

    def _sorted(self, games: Dict[str, LibraryGame]) -> Dict[str, LibraryGame]:
        mode = self.canonical_sort()
        if mode == "Z-A":
            pairs = sorted(games.items(), key=lambda item: item[1].get("name", "").lower(), reverse=True)
        elif mode == "Rating":
            pairs = sorted(
                games.items(),
                key=lambda item: (
                    (item[1].get("status_info") or {}).get("rating") is not None,
                    (item[1].get("status_info") or {}).get("rating") or 0.0,
                    item[1].get("name", "").lower(),
                ),
                reverse=True,
            )
        elif mode == "Ready first":
            pairs = sorted(
                games.items(),
                key=lambda item: (ready_first(cast(LibraryStatusInfo, item[1].get("status_info") or {})), item[1].get("name", "").lower()),
            )
        else:
            pairs = sorted(games.items(), key=lambda item: item[1].get("name", "").lower())
        return dict(pairs)

    def canonical_filter(self) -> str:
        chosen = self.host.shell.filter
        return chosen if chosen in FILTER_ORDER else "all"

    def canonical_sort(self) -> str:
        raw = self.host.shell.sortValue
        mapped = _LEGACY_SORTS.get(raw, raw)
        return mapped if mapped in SORT_ORDER else SORT_ORDER[0]

    def filter_matches(self, info: LibraryStatusInfo, active: str) -> bool:
        if active == "all":
            return True
        if active == "backup":
            return bool(info.get("has_clean_backup") or info.get("has_backup"))
        word = info.get("status_word") or status_word(info)
        return word.lower() == active

    def search_finds(self, query: str, app_id: str, game_data: LibraryGame) -> bool:
        info = game_data.get("status_info") or {}
        if query in info.get("search_haystack", ""):
            return True
        vn_title = (info.get("vn_info") or {}).get("vn_title", "")
        return query in game_data.get("name", "").lower() or query in str(vn_title).lower() or query in str(app_id)

    def library_games(self) -> Dict[str, LibraryGame]:
        return self.tab_logic.games(self.host._all_supported_games)

    def without_hidden(self, games: Dict[str, LibraryGame]) -> Dict[str, LibraryGame]:
        hidden_ids = self.host.config_manager.hidden_games()
        return {app_id: game for app_id, game in games.items() if str(app_id) not in hidden_ids}

    def listed_games(self) -> Dict[str, LibraryGame]:
        return self.without_hidden(self.library_games())

    def count_filters(self) -> None:
        """Every chip says how many covers it shows. While a share is still answering, only All is certain."""
        listed = self.listed_games()
        infos = [(app_id, self.status_of(app_id, game)) for app_id, game in listed.items()]
        checking = any(info.get("checking") for _app_id, info in infos)
        shell = self.host.shell
        for fid in FILTER_ORDER:
            if fid == "hidden":
                continue
            if fid == "all" or not checking:
                count = self.count_covers(app_id for app_id, info in infos if self.filter_matches(info, fid))
                shell.set_count(fid, count)
            else:
                shell.set_count(fid, None)
        hidden_count = self.count_covers(self.library_games()) - self.count_covers(listed)
        shell.set_count("hidden", hidden_count)
        shell.set_hidden(hidden_count > 0)
        self._refresh_tabs()

    def count_covers(self, app_ids: Iterable[str]) -> int:
        """How many covers these games have. The parts of a novel share one."""
        return len({self._novels[app_id].parts if app_id in self._novels else app_id for app_id in app_ids})

    def one_per_novel(self, games: Dict[str, LibraryGame]) -> Dict[str, LibraryGame]:
        """One game for each novel: the part opened last, or else the one with something to do."""
        self._cover_of = {}
        by_novel: Dict[Any, List[str]] = {}
        for app_id in games:
            if app_id in self._novels:
                by_novel.setdefault(self._novels[app_id].parts, []).append(app_id)
        for parts, matching in by_novel.items():
            app_ids = [app_id for app_id, _name in parts]

            def _first(app_id: str, ids: List[str] = app_ids, pool: Dict[str, LibraryGame] = games) -> Tuple[bool, bool, int, int]:
                info = self.status_of(app_id, pool[app_id])
                chosen = self._chosen_parts.get(app_id) == app_id
                return not chosen, not info.get("is_installed", True), ready_first(info), ids.index(app_id)

            self._cover_of.update(dict.fromkeys(app_ids, min(matching, key=_first)))
        return {app_id: game for app_id, game in games.items() if self._cover_of.get(app_id, app_id) == app_id}

    def novel_of(self, app_id: str) -> Any:
        return self._novels.get(str(app_id))

    def name_on_cover(self, app_id: str, game_data: LibraryGame) -> str:
        novel = self.novel_of(app_id)
        return novel.title if novel is not None else game_data.get("name", "")

    def name_in_list(self, app_id: str, game_data: LibraryGame) -> str:
        novel = self.novel_of(app_id)
        return f"{novel.title} ({len(novel.parts)} games)" if novel is not None else game_data.get("name", "")

    def _refresh_tabs(self) -> None:
        if not self.tab_logic.separate:
            self.tabs.sync([])
            self.host.shell.set_tabs_shown(False)
            self._tab_controls = []
            return
        counts = self.tab_logic.counts(self.without_hidden, self.host._all_supported_games)
        current = self.tab_logic.current()
        rows = []
        controls = []
        for library in self.tab_logic.shown_libraries():
            label = origin.LABELS[library]
            rows.append({
                "which": library,
                "label": f"{label} {counts.get(library, 0)}",
                "chosen": library == current,
                "tabName": "tab" + label,
            })
            controls.append(Control(
                f"library {library}",
                "tab" + label,
                partial(self.open_library, library),
                (3, 0),
            ))
        self.tabs.sync(rows)
        self._tab_controls = controls
        self.host.shell.set_tabs_shown(True)

    def open_library(self, library: str) -> None:
        """Switch to this library, at its first game."""
        if library == self.tab_logic.current():
            return
        self.host.config_manager.update_and_save({origin.OPEN_LIBRARY_KEY: library})
        self.start_anew()

    def start_anew(self) -> None:
        """Other games are in the library now: begin at the first one."""
        self._order = []
        self._focused_app_id = None
        self.host._input.screen.memory["_focused_card_idx"] = 0
        self.apply(place=0)

    def _anchor(self) -> Optional[str]:
        order = self._order
        index = int(self.host._input.screen.memory.get("_focused_card_idx", 0) or 0)
        if order and 0 <= index < len(order):
            return order[index]
        return self._focused_app_id

    def restore_focus(self, anchor: Optional[str], previous: List[str], order: List[str]) -> Optional[str]:
        """Keep the same game selected. If it left, take the one that followed it."""
        self._order = order
        if not order:
            self._focused_app_id = None
            return None
        if anchor is not None and anchor in order:
            index = order.index(anchor)
            moved_from = None
        else:
            index = min(max(int(self.host._input.screen.memory.get("_focused_card_idx", 0) or 0), 0), len(order) - 1)
            moved_from = None
            if anchor is not None and anchor in previous:
                pos = previous.index(anchor)
                neighbours = previous[pos + 1:] + previous[:pos][::-1]
                for candidate in neighbours:
                    if candidate in order:
                        index = order.index(candidate)
                        break
                moved_from = anchor
        self.host._input.screen.memory["_focused_card_idx"] = index
        self._focused_app_id = order[index]
        return moved_from

    # -- a press

    def tab_controls(self) -> List[Control]:
        return list(self._tab_controls)

    def card_rows(self) -> List[Sequence[Control]]:
        ids = tuple(self.shown.ids())
        key = (ids, self._columns)
        if key == self._card_key:
            return self._card_rows
        controls = [
            Control(app_id, "card" + app_id, partial(self.press_card, app_id), (3, 0), point=True)
            for app_id in ids
        ]
        self._card_rows = in_rows(controls, max(1, self._columns)) if controls else []
        self._card_key = key
        return self._card_rows

    def next_step(self, app_id: str, game_data: LibraryGame) -> str:
        """What X does for this game. ``OPEN`` means the page has to say more first."""
        if hidden.is_hidden(self.host, app_id):
            return SHOW_AGAIN
        info = self.status_of(app_id, game_data)
        word = info.get("status_word") or status_word(info)
        installed = info.get("is_installed", True)
        run = self.host._patch_run
        if run is not None and getattr(run, "app_id", None) == app_id:
            return OPEN
        if playing.runs(self.host, app_id, game_data):
            return OPEN if playing.stops(self.host, app_id, game_data) else STOP
        if word == "Ready":
            return APPLY if installed else OPEN
        if word not in ("Ready", "Patched") and any(
            asked["answer"] is None for asked in self.host.repo.questions_for(str(app_id))
        ):
            return OPEN
        if word == "Missing" and vndb_url(info):
            return GET_PATCH
        return PLAY if installed and steam_game_id(app_id, game_data) else OPEN

    def note_playing(self) -> None:
        """A game started or ended. The covers stay where they are."""
        games = self.host._all_supported_games
        self.shown.set_steps({app_id: self.next_step(app_id, games[app_id]) for app_id in self.shown.ids() if app_id in games})
        self._follow_stage()
        self.host.shell.sync_hints()

    def note_focus(self) -> None:
        """The pad moved onto a card. The selected row follows, without scrolling."""
        screen = self.host._input.screen
        if screen.zone != "LIBRARY":
            return
        control = screen.focused()
        app_id = str(control.name) if control is not None and control.point else None
        if app_id == self._focused_app_id:
            return
        self._focused_app_id = app_id
        self.shown.mark_selected(app_id)
        if app_id is not None:
            self._follow_stage()

    def show_part_of(self, app_id: Optional[str]) -> None:
        """Another part of a novel was opened than its cover stands for. Now it is that one's."""
        if app_id is not None and self.novel_of(app_id) is not None and app_id not in self._order:
            self.apply(place=self.host.pages._saved_scroll)

    def return_focus(self) -> None:
        """Back from a game: the same card, without scrolling it into view again."""
        walker = self.host._input
        walker.screen.zone = "LIBRARY"
        walker._load()
        if self._focused_app_id:
            walker.screen.focus_on(self._focused_app_id)
        walker.publish(scroll=False, mark=False)

    def beside(self, app_id: str) -> List[str]:
        """The games around this one, nearest first: its row and the ones above and below it, or the lines near it."""
        order, columns = self._order, max(1, self._columns)
        at = self.indexOf(app_id)
        if at < 0:
            return []
        places = [at + step for step in range(-columns - 4, columns + 5) if step]
        row = at // columns

        def _far(place: int) -> int:
            return abs(place % columns - at % columns) + 3 * abs(place // columns - row)

        return [order[place] for place in sorted(places, key=_far) if 0 <= place < len(order)]

    def scene_of(self) -> Optional[Scene]:
        """What the stage says. The stored game, not the focus walker, which catches up afterwards."""
        app_id = self._focused_app_id
        if not app_id:
            return None
        game = self.host._all_supported_games.get(app_id)
        if game is None:
            return None
        info = self.status_of(app_id, game)
        word = info.get("status_word") or status_word(info)
        vn_info = info.get("vn_info") or {}
        novel: Dict[str, Any] = {}
        vn_id = vn_info.get("vn_id")
        scanner = getattr(self.host, "vndb_scanner", None)
        if vn_id and scanner is not None:
            novel = vndb_details.stored(self.host, str(vn_id))
        ink, says, line = ink_of(strip_colors(word)), strip_text(word), status_lines(info)[0]
        run = self.host._patch_run
        if run is not None and getattr(run, "app_id", None) == app_id:
            ink, says, line = ink_of(STRIP_READY), "Patching", "The page of the game shows how far it is."
        elif playing.runs(self.host, app_id, game):
            says, told = playing.says(self.host, app_id, game)
            ink, line = ink_of(playing.COLORS), told[0]
        elif word == "Ready" and not info.get("is_installed", True):
            lines = status_lines(info)
            if len(lines) > 1:
                line = lines[1]
        elif word not in ("Ready", "Patched") and any(
            asked["answer"] is None for asked in self.host.repo.questions_for(str(app_id))
        ):
            ink, says, line = ink_of(STRIP_NOTICE), "Is this your patch?", "A patch may be for this game."
        made = includes(game.get("addons")) or facts(novel or vn_info, info, on_vndb=False)
        parts = self.novel_of(app_id)
        if parts is not None:
            made = f"{parts.name_of(app_id)}. One of {len(parts.parts)} games."
        return Scene(str(app_id), self.name_on_cover(app_id, game), made, ink, says, line, self.next_step(app_id, game))

    def _follow_stage(self) -> None:
        stage = getattr(self.host, "stage", None)
        if stage is not None:
            stage.follow()

    def _selected(self) -> Optional[Tuple[str, LibraryGame]]:
        """The card X acts on: the one with the focus, or the one the last scan kept."""
        app_id = self._focused_app_id
        screen = self.host._input.screen
        if screen.zone == "LIBRARY":
            control = screen.focused()
            if control is not None and control.point:
                app_id = str(control.name)
        game = self.host._all_supported_games.get(app_id) if app_id else None
        if app_id is None or game is None:
            return None
        return str(app_id), game

    def hinted_step(self) -> Optional[str]:
        """What X does for the selected game. None when it does the same as A, or no game is selected."""
        selected = self._selected()
        if selected is None:
            return None
        app_id, game = selected
        step = self.next_step(app_id, game)
        return step if step != OPEN else None

    def run_primary(self) -> None:
        """X on the selected card."""
        selected = self._selected()
        if selected is None:
            return
        app_id, game = selected
        self.run_card(app_id, game, self.next_step(app_id, game))

    def run_card(self, app_id: str, game_data: LibraryGame, step: str) -> None:
        """X on a card. A patch never runs straight from the card: the page opens and asks."""
        if step == APPLY:
            if game_action_blocked(self.host):
                return
            self.press_card(app_id)
            self.host.confirm_apply()
        elif step == GET_PATCH:
            url = vndb_url(self.status_of(app_id, game_data))
            if url:
                open_link(self.host, url)
        elif step == SHOW_AGAIN:
            hidden.show_again(self.host, app_id, game_data)
        elif step == PLAY:
            self.host.run_play(app_id, game_data)
        elif step == STOP:
            self.press_card(app_id)
            self.host.confirm_stop()
        else:
            self.press_card(app_id)

    def press_card(self, app_id: str) -> None:
        """A tap, or A on the focused card."""
        game = self.host._all_supported_games.get(str(app_id))
        if game is None:
            return
        novel = self.novel_of(app_id)
        if novel is not None:
            self._chosen_parts.update(dict.fromkeys((part for part, _name in novel.parts), str(app_id)))
        if str(app_id) in self._order:
            self.host._input.screen.memory["_focused_card_idx"] = self._order.index(str(app_id))
            self._focused_app_id = str(app_id)
        self.host.pages.openGame(str(app_id), self.name_on_cover(app_id, game))

    def hide_game(self, app_id: str) -> None:
        game = self.host._all_supported_games.get(str(app_id))
        if game is not None:
            hidden.hide(self.host, str(app_id), game)

    def show_game(self, app_id: str) -> None:
        game = self.host._all_supported_games.get(str(app_id))
        if game is not None:
            hidden.show_again(self.host, str(app_id), game)

    @Slot(str, result=int)
    def indexOf(self, app_id: str) -> int:
        try:
            return self._order.index(str(app_id))
        except ValueError:
            return -1

    @Slot(str, result=str)
    def stripText(self, word: str) -> str:
        return strip_text(word)

    @Slot(str)
    def pressCard(self, app_id: str) -> None:
        try:
            self.press_card(app_id)
        except Exception as exc:
            logger.error("Could not open a game", exc_info=True)
            report(exc)

class _Tabs(QAbstractListModel):
    """Japanese, Western, Other. Empty unless the libraries are separate."""

    _FIELDS = ("which", "label", "chosen", "tabName")

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._rows: List[Dict[str, Any]] = []
        self._roles = {Qt.ItemDataRole.UserRole + 1 + index: name.encode() for index, name in enumerate(self._FIELDS)}

    def roleNames(self) -> dict:
        return self._roles

    def rowCount(self, parent: AnyIndex = QModelIndex()) -> int:  # noqa: B008
        if parent.isValid():
            return 0
        return len(self._rows)

    def data(self, index: AnyIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self._rows):
            return None
        name = self._roles.get(role)
        if name is None:
            return None
        return self._rows[index.row()].get(name.decode())

    def sync(self, rows: List[Dict[str, Any]]) -> None:
        shared = min(len(self._rows), len(rows))
        for index in range(shared):
            if self._rows[index] != rows[index]:
                self._rows[index] = rows[index]
                model_index = self.index(index, 0)
                self.dataChanged.emit(model_index, model_index, [])
        if len(rows) > len(self._rows):
            self.beginInsertRows(QModelIndex(), len(self._rows), len(rows) - 1)
            self._rows.extend(rows[len(self._rows):])
            self.endInsertRows()
        elif len(rows) < len(self._rows):
            self.beginRemoveRows(QModelIndex(), len(rows), len(self._rows) - 1)
            del self._rows[len(rows):]
            self.endRemoveRows()
