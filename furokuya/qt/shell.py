"""The header, the search row and the hint bar: what they show, and how a narrow window changes them."""

from __future__ import annotations

import logging
import math
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import Property, QAbstractListModel, QModelIndex, QObject, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication

from ..controller_manager import XBOX
from ..steamos_helper import SteamOSHelper
from .button_names import KEYS, SIGNS, button_name
from .constants import COMPACT_BELOW, COUNTS_FROM, FILTER_LABELS, FILTER_ORDER, SORT_ORDER
from .errors import report
from .look import Font, text_width
from .rows import AnyIndex
from .theme import MIN_TOUCH_TARGET

logger = logging.getLogger(__name__)

Hint = Tuple[str, str]
_SEARCH_OSK_DEBOUNCE_S = 0.5


class _Table(QAbstractListModel):
    """Rows of plain values. A change replaces one row, or inserts and removes."""

    def __init__(self, names: Sequence[str], parent: QObject) -> None:
        super().__init__(parent)
        self._rows: List[Dict[str, Any]] = []
        self._roles = {Qt.ItemDataRole.UserRole + 1 + index: name.encode() for index, name in enumerate(names)}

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

    def set_rows(self, rows: List[Dict[str, Any]]) -> None:
        shared = min(len(self._rows), len(rows))
        for index in range(shared):
            if self._rows[index] != rows[index]:
                self._rows[index] = rows[index]
                model_index = self.index(index, 0)
                self.dataChanged.emit(model_index, model_index)
        if len(rows) > len(self._rows):
            self.beginInsertRows(QModelIndex(), len(self._rows), len(rows) - 1)
            self._rows.extend(rows[len(self._rows):])
            self.endInsertRows()
        elif len(rows) < len(self._rows):
            self.beginRemoveRows(QModelIndex(), len(rows), len(self._rows) - 1)
            del self._rows[len(rows):]
            self.endRemoveRows()


class Shell(QObject):
    """The bars of the library. The page underneath them does not bring the header back."""

    changed = Signal()
    searchFocus = Signal()
    searchEnded = Signal()
    pixelRatioChanged = Signal()

    def __init__(self, host: Any) -> None:
        super().__init__(host)
        self._host = host
        self._filters = _Table(("fid", "label", "chipWidth", "selected", "shown"), self)
        self._hints = _Table(("button", "action", "sign"), self)
        self._sorts = _Table(("label", "chosen"), self)
        self._fitted = (0, 0)
        screen = QGuiApplication.primaryScreen() if QGuiApplication.instance() is not None else None
        self._pixel_ratio = float(screen.devicePixelRatio()) if screen is not None else 1.0  # until there is a window
        self.width = 0
        self.height = 0
        self._compact = False
        self._counts_fit = True
        self._margin = 32
        self._pad_top, self._pad_bottom = 14, 11
        self._label_size = 16
        self._action_gap = 8
        self._chip_gap = 4
        self._words = True
        self._sort_width = 128
        self._search_width = MIN_TOUCH_TARGET
        self._scan_width = MIN_TOUCH_TARGET
        self._add_width = MIN_TOUCH_TARGET
        self._filter = "all"
        self._hidden = False
        self._counts: Dict[str, Optional[int]] = {fid: None for fid in FILTER_ORDER}
        saved = host.config_manager.config.get("library_sort") if host.config_manager is not None else None
        self._sort = saved if saved in SORT_ORDER else SORT_ORDER[0]
        self._sort_open = False
        self._sort_index = SORT_ORDER.index(self._sort)
        self._view = "Posters"
        self._search = ""
        self._search_focused = False
        self._window_left_in_search = False
        self._search_osk_at: Optional[float] = None
        self._zone = "LIBRARY"
        self._tabs_shown = False
        self._hint_rows: List[Hint] = []
        self._label_filters()
        self._fill_sorts()
        self._rows = (False, False)
        self.changed.connect(self._rows_above)

    # -- size

    @Property(float, notify=pixelRatioChanged)
    def pixelRatio(self) -> float:
        """How many dots of the screen one pixel of QML is. 1.25 on a desktop scaled to 125%.

        QML's own ``Screen.devicePixelRatio`` is a whole number on Wayland, also when the window has another."""
        return self._pixel_ratio

    def dots(self, *sizes: float) -> Tuple[int, ...]:
        """These sizes of QML in dots of the screen. A picture with fewer is stretched, and looks soft."""
        return tuple(math.ceil(size * self._pixel_ratio - 0.001) for size in sizes)  # no bare line at the edge

    def note_pixel_ratio(self, ratio: float) -> None:
        """The window tells it, once it is there and when it comes to another screen. Every picture is made again."""
        if ratio <= 0 or ratio == self._pixel_ratio:
            return
        self._pixel_ratio = float(ratio)
        self.pixelRatioChanged.emit()
        if self._fitted != (0, 0):
            self._fitted = (0, 0)
            self.noteSize(self.width, self.height)

    @Slot()
    def _rows_above(self) -> None:
        """The search box and the libraries have a row each. The covers stay where they are when one comes or goes."""
        rows = (self._search_shown(), self._tabs_shown)
        if rows == self._rows:
            return
        self._rows = rows
        stage = getattr(self._host, "stage", None)
        if stage is not None:
            stage.rows_changed()

    @Slot(float, float)
    def noteSize(self, width: float, height: float) -> None:
        try:
            if width < 1 or height < 1:
                return
            size = (int(width), int(height))
            if size == self._fitted:
                return  # the window tells its width and its height one after the other, and both are new already
            self._fitted = size
            self.width, self.height = size
            self._fit(self.width)
            opening = getattr(self._host, "opening", None)
            if opening is not None:
                opening.note_size(self.width, self.height)
            self._host.dialogs.fit_all()
            library = getattr(self._host, "_library", None)
            if library is not None:
                library.refit()
        except Exception as exc:
            logger.error("Could not fit the window", exc_info=True)
            report(exc)

    def _fit(self, width: int) -> None:
        compact = width < COMPACT_BELOW
        counts = width >= COUNTS_FROM[1 if self._hidden else 0] and self._numbers_have_room(width, compact)
        self._compact = compact
        self._counts_fit = counts
        self._margin = 24 if compact else 32
        self._pad_top, self._pad_bottom = (8, 8) if compact else (14, 11)
        self._label_size = 15 if compact else 16
        self._action_gap = (6 if counts else 4) if compact else 8
        self._chip_gap = 2 if compact else 4
        self._words = not compact
        self._sort_width = 128 if counts else 112
        font = Font(self._label_size, bold=True)
        if self._words:
            self._search_width = text_width(font, "Search") + 56
            self._scan_width = text_width(font, "Scan") + 56
            self._add_width = text_width(font, "Add") + 56
        else:
            self._search_width = self._scan_width = self._add_width = MIN_TOUCH_TARGET
        self._label_filters()
        self.changed.emit()

    def _numbers_have_room(self, width: int, compact: bool) -> bool:
        """A library of thousands of games has wide numbers. They go before they push the filters under the buttons."""
        if not compact:
            return True
        font = Font(15, bold=True)
        shown = [fid for fid in FILTER_ORDER if fid != "hidden" or self._hidden]
        filters = sum(
            max(MIN_TOUCH_TARGET, text_width(font, f"{FILTER_LABELS[fid]} {self._counts.get(fid) or 0}") + 28)
            for fid in shown
        )
        buttons = 5 * MIN_TOUCH_TARGET + 128 + 5 * 6
        return filters + 2 * (len(shown) - 1) + buttons <= width - 2 * 24

    def _label_filters(self) -> None:
        font = Font(self._label_size, bold=True)
        sides = 14 if self._counts_fit else 5 if self._hidden else 10
        rows = []
        for fid in FILTER_ORDER:
            count = self._counts.get(fid)
            text = FILTER_LABELS[fid]
            if count is not None and self._counts_fit:
                text = f"{text} {count}"
            rows.append({
                "fid": fid,
                "label": text,
                "chipWidth": max(MIN_TOUCH_TARGET, text_width(font, text) + 2 * sides),
                "selected": fid == self._filter,
                "shown": fid != "hidden" or self._hidden,
            })
        self._filters.set_rows(rows)

    def _fill_sorts(self) -> None:
        self._sorts.set_rows([{"label": label, "chosen": label == self._sort} for label in SORT_ORDER])

    # -- filters, sort, view, search

    @Slot(str)
    def selectFilter(self, fid: str) -> None:
        if fid not in FILTER_ORDER or fid == self._filter:
            return
        if fid == "hidden" and not self._hidden:
            return
        self._filter = fid
        self._label_filters()
        self.changed.emit()
        self._library_apply()

    def cycle_filter(self, step: int) -> None:
        shown = [fid for fid in FILTER_ORDER if fid != "hidden" or self._hidden]
        if self._filter not in shown:
            self.selectFilter(shown[0])
            return
        nxt = shown[(shown.index(self._filter) + step) % len(shown)]
        self.selectFilter(nxt)

    @Slot()
    def toggleSort(self) -> None:
        self._sort_open = not self._sort_open
        self._sort_index = SORT_ORDER.index(self._sort)
        self.changed.emit()

    @Slot()
    def closeSort(self) -> None:
        if not self._sort_open:
            return
        self._sort_open = False
        self._sort_index = SORT_ORDER.index(self._sort)
        self._fill_sorts()
        self.changed.emit()

    @Slot(str)
    def selectSort(self, order: str) -> None:
        if order not in SORT_ORDER:
            return
        self._sort = order
        self._sort_index = SORT_ORDER.index(order)
        self._sort_open = False
        self._fill_sorts()
        self.changed.emit()
        # Not worth a message when it fails; the log has the reason.
        try:
            self._host.config_manager.update_and_save({"library_sort": order})
        except Exception as exc:
            logger.error("Could not save the sort", exc_info=True)
            report(exc)
        self._library_apply()

    @Slot(int)
    def moveSort(self, step: int) -> None:
        if not self._sort_open:
            return
        self._sort_index = max(0, min(len(SORT_ORDER) - 1, self._sort_index + step))
        # The highlight follows the key. The saved order changes when the choice is accepted.
        rows = [{"label": label, "chosen": index == self._sort_index} for index, label in enumerate(SORT_ORDER)]
        self._sorts.set_rows(rows)
        self.changed.emit()

    @Slot()
    def acceptSort(self) -> None:
        if self._sort_open:
            self.selectSort(SORT_ORDER[self._sort_index])

    def cycleSort(self) -> None:
        """A on the sort control. The mouse opens the list; the pad steps through the orders."""
        order = SORT_ORDER[(SORT_ORDER.index(self._sort) + 1) % len(SORT_ORDER)]
        self.selectSort(order)

    @Slot()
    def switchView(self) -> None:
        """Posters or List. The old window does not save this."""
        self._view = "List" if self._view != "List" else "Posters"
        library = getattr(self._host, "_library", None)
        if library is not None:
            library.refit()  # first, because a list that gets its rows in the old size puts its start somewhere else
        self.changed.emit()
        self._library_apply()

    def hide_keyboard(self) -> None:
        """Hide the keyboard. The text stays; closing the search is ``endSearch``."""
        self._search_osk_at = None
        try:
            SteamOSHelper.hide_onscreen_keyboard()
        except Exception:
            logger.debug("Could not hide the keyboard", exc_info=True)

    def show_keyboard(self) -> None:
        """Ask for the on-screen keyboard. The focus that follows the same press does not ask again."""
        now = time.monotonic()
        last = self._search_osk_at
        if last is not None and now - last < _SEARCH_OSK_DEBOUNCE_S:
            return
        self._search_osk_at = now
        try:
            SteamOSHelper.show_onscreen_keyboard()
        except Exception:
            logger.debug("Could not show the keyboard", exc_info=True)

    @Slot()
    def focusSearch(self) -> None:
        """Y, or Ctrl+F. The same as a tap in the field."""
        self.pressSearch()

    @Slot()
    def pressSearch(self) -> None:
        """A press or a tap in the field, including when the cursor is already there."""
        if not self.libraryBar:
            return
        self._window_left_in_search = False
        # The row is drawn only while this is set, and the field cannot take focus until it is drawn.
        self._search_focused = True
        self.changed.emit()
        self.searchFocus.emit()
        self.show_keyboard()
        self._place_on_search()

    def _place_on_search(self) -> None:
        walker = getattr(self._host, "_input", None)
        if walker is None or not self.libraryBar:
            return
        walker._load()
        if walker.screen.focus_on("search"):
            walker.publish(scroll=False, mark=True)

    @Slot(str)
    def setSearchText(self, text: str) -> None:
        if text == self._search:
            return
        self._search = text
        self.changed.emit()
        self._library_search()

    @Slot(bool)
    def setSearchFocused(self, focused: bool) -> None:
        self._search_focused = focused
        if focused:
            # The whole window got the focus back; nobody chose the search box.
            returned = self._window_left_in_search
            self._window_left_in_search = False
            if not returned:
                self.show_keyboard()
                self._place_on_search()
        else:
            self._window_left_in_search = not self._host.window_active()
        self.changed.emit()

    @Slot()
    def submitSearch(self) -> None:
        self._search_osk_at = None
        try:
            SteamOSHelper.hide_onscreen_keyboard()
        except Exception:
            logger.debug("Could not hide the keyboard", exc_info=True)
        self._search_focused = False
        self.changed.emit()
        self.searchEnded.emit()

    @Slot()
    def endSearch(self) -> None:
        self._search = ""
        self._search_focused = False
        self._window_left_in_search = False
        self._search_osk_at = None
        try:
            SteamOSHelper.hide_onscreen_keyboard()
        except Exception:
            logger.debug("Could not hide the keyboard", exc_info=True)
        self.changed.emit()
        self.searchEnded.emit()
        self._library_search()

    def _library_apply(self) -> None:
        library = getattr(self._host, "_library", None)
        if library is not None:
            library.apply()

    def _library_search(self) -> None:
        library = getattr(self._host, "_library", None)
        if library is not None:
            library.note_search()

    def set_tabs_shown(self, shown: bool) -> None:
        shown = bool(shown)
        if shown == self._tabs_shown:
            return
        self._tabs_shown = shown
        self.changed.emit()

    def set_hidden(self, shown: bool) -> None:
        if shown == self._hidden:
            return
        self._hidden = shown
        self._keep_place_on_bar(shown)
        if not shown and self._filter == "hidden":
            self._filter = "all"
        if self.width > 1:
            self._fit(self.width)
        else:
            self._label_filters()
            self.changed.emit()

    def _keep_place_on_bar(self, shown: bool) -> None:
        """The controls behind this filter move one place. The bar goes on remembering the same one."""
        walker = getattr(self._host, "_input", None)
        if walker is None:
            return
        memory, place = walker.screen.memory, FILTER_ORDER.index("hidden")
        at = int(memory.get("_focused_header_idx", 0) or 0)
        if shown and at >= place:
            memory["_focused_header_idx"] = at + 1
        elif not shown and at >= place:
            memory["_focused_header_idx"] = at - 1 if at > place else 0

    def set_count(self, fid: str, count: Optional[int]) -> None:
        if fid not in FILTER_ORDER:
            return
        self._counts[fid] = count
        compact = self.width < COMPACT_BELOW
        if self.width > 1 and compact and self._counts_fit != (
            self.width >= COUNTS_FROM[1 if self._hidden else 0] and self._numbers_have_room(self.width, compact)
        ):
            self._fit(self.width)
            return
        self._label_filters()

    # -- hints

    def set_zone(self, zone: str) -> None:
        self._zone = zone
        self.sync_hints()
        self.changed.emit()

    def sync_hints(self) -> None:
        self._hint_rows = list(self._rows_for_zone())
        self._publish_hints()
        dialogs = getattr(self._host, "dialogs", None)
        for overlay in list(getattr(self._host, "_open_overlays", []) or []):
            overlay.sync_hints()
            if dialogs is None:
                continue
            model = dialogs.pages if overlay.fills else dialogs.bands
            model.refresh(overlay)

    def _rows_for_zone(self) -> List[Hint]:
        host = self._host
        if host._settings_page is not None:
            return host._settings_page.hints()
        if self._zone in ("DETAIL", "CONFIRM") and host._game_page is not None:
            return host._game_page.hints()
        if self._zone in ("LIBRARIES", "HEADER"):
            name = ""
            walker = getattr(host, "_input", None)
            if walker is not None:
                name = walker.focusName
            press = "Settings" if name == "settings" else "Select"
            return [("A", press), ("B", "Back"), ("Y", "Search"), ("L1 R1", "Filter")]
        if self._zone == "NOTICE":
            label = "Select"
            walker = getattr(host, "_input", None)
            if walker is not None:
                focused = walker.screen.focused()
                if focused is not None and focused.label:
                    label = focused.label
            return [("A", label), ("B", "Back")]
        if host._empty_folder:
            name = ""
            first = getattr(host, "firstRun", None)
            walker = getattr(host, "_input", None)
            if first is not None and first.shown and self._zone == "LIBRARY" and walker is not None:
                name = walker.focusName
            press = {"choose folder": "Choose folder", "settings": "Settings"}.get(name, "Select")
            return [("A", press)]
        page = getattr(host, "emptyPage", None)
        if page is not None and page.shown and self._zone == "LIBRARY":
            name = ""
            walker = getattr(host, "_input", None)
            if walker is not None:
                name = walker.focusName
            return [*([("A", name)] if name else []), ("Y", "Search"), ("L1 R1", "Filter"), ("Menu", "Scan")]
        step = None
        library = getattr(host, "_library", None)
        if library is not None and self._zone == "LIBRARY":
            step = library.hinted_step()
        quick = [("X", step)] if step else []
        return [("A", "Open"), *quick, ("Y", "Search"), ("L1 R1", "Filter"), ("Menu", "Scan")]

    def _publish_hints(self) -> None:
        held = self._host.held()
        rows = []
        for button, action in self._hint_rows:
            name = button_name(button, held)
            rows.append({"button": name, "action": action, "sign": SIGNS.get(name, "")})
        self._hints.set_rows(rows)

    # -- what QML reads

    def _search_shown(self) -> bool:
        if not self.libraryBar:
            return False
        return bool(self._search) or self._search_focused or self._window_left_in_search

    @Property(bool, notify=changed)
    def libraryBar(self) -> bool:
        return self._host.pages.library_bar

    @Property(bool, notify=changed)
    def compact(self) -> bool:
        return self._compact

    @Property(bool, notify=changed)
    def countsFit(self) -> bool:
        return self._counts_fit

    @Property(int, notify=changed)
    def margin(self) -> int:
        return self._margin

    @Property(int, notify=changed)
    def padTop(self) -> int:
        return self._pad_top

    @Property(int, notify=changed)
    def padBottom(self) -> int:
        return self._pad_bottom

    @Property(int, notify=changed)
    def labelSize(self) -> int:
        return self._label_size

    @Property(int, notify=changed)
    def actionGap(self) -> int:
        return self._action_gap

    @Property(int, notify=changed)
    def chipGap(self) -> int:
        return self._chip_gap

    @Property(bool, notify=changed)
    def words(self) -> bool:
        return self._words

    @Property(int, notify=changed)
    def sortWidth(self) -> int:
        return self._sort_width

    @Property(int, notify=changed)
    def searchWidth(self) -> int:
        return self._search_width

    @Property(int, notify=changed)
    def scanWidth(self) -> int:
        return self._scan_width

    @Property(int, notify=changed)
    def addWidth(self) -> int:
        return self._add_width

    @Property(str, notify=changed)
    def sortValue(self) -> str:
        return self._sort

    @Property(bool, notify=changed)
    def sortOpen(self) -> bool:
        return self._sort_open

    @Property(int, notify=changed)
    def sortIndex(self) -> int:
        return self._sort_index

    @Property(str, notify=changed)
    def viewName(self) -> str:
        return self._view

    @Property(str, notify=changed)
    def viewIcon(self) -> str:
        """The button shows the view it leads to."""
        return "grid" if self._view == "List" else "list"

    @Property(str, notify=changed)
    def filter(self) -> str:
        return self._filter

    @Property(bool, notify=changed)
    def hiddenShown(self) -> bool:
        return self._hidden

    @Property(str, notify=changed)
    def searchText(self) -> str:
        return self._search

    @Property(bool, notify=changed)
    def searchShown(self) -> bool:
        return self._search_shown()

    @Property(str, notify=changed)
    def zone(self) -> str:
        return self._zone

    @Property(QObject, constant=True)
    def filters(self) -> QObject:
        return self._filters

    @Property(QObject, constant=True)
    def hints(self) -> QObject:
        return self._hints

    @Property(QObject, constant=True)
    def sorts(self) -> QObject:
        return self._sorts

    @Property(bool, notify=changed)
    def tabsShown(self) -> bool:
        """Separate libraries, and only while there is something to split."""
        return self._tabs_shown


def held_kind(host: Any) -> str:
    """What the user holds: KEYS for a keyboard or a mouse, or the kind of the pad."""
    if getattr(host, "_pad_in_hand", False) or SteamOSHelper.is_game_mode():
        manager = getattr(host, "controller_manager", None)
        return getattr(manager, "pad_brand", XBOX)
    return KEYS
