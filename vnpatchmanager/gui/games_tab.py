"""
Library toolbar, filtering, sorting, and poster/list rendering.
"""

import logging
from functools import partial
from typing import Dict, List, Optional

import customtkinter as ctk

from ..controller_manager import ACTION_DOWN, ACTION_UP
from ..types import LibraryGame, LibraryStatusInfo
from .constants import (
    FILTER_LABELS,
    FILTER_ORDER,
    SORT_ORDER,
)
from . import jobs, patch_question
from .action_state import game_action_blocked
from .focus import Control, Section, in_rows
from .links import open_link
from .mixin_host import MixinHost
from .status import show_backup_mark, status_word
from .theme import (
    COLOR_BORDER_2,
    COLOR_CANVAS,
    COLOR_ELEVATION_2,
    COLOR_ELEVATION_3,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_WARNING,
    MIN_TOUCH_TARGET,
    PLAIN_BUTTON,
    POSTER_CARD_SIZE,
    POSTER_COLUMNS_MIN,
    POSTER_COL_WIDTH,
    PRIMARY_BUTTON,
    SELECTED_BUTTON,
)
from .views import create_poster_card

logger = logging.getLogger(__name__)

_LEGACY_FILTERS = {
    "All": "all",
    "Patch Available": "ready",
    "Patched": "patched",
    "Missing 18+ (VNDB)": "missing",
    "Backed Up": "backup",
}
_LEGACY_SORTS = {
    "Title (A-Z)": "A-Z",
    "Title (Z-A)": "Z-A",
    "VNDB Rating": "Rating",
}


class GamesTabMixin(MixinHost):
    """Library chips, search filtering, and poster or list rendering."""

    def _canonical_filter(self) -> str:
        raw = self.filter_var.get()
        mapped = _LEGACY_FILTERS.get(raw, raw)
        return mapped if mapped in FILTER_ORDER else "all"

    def _canonical_sort(self) -> str:
        raw = self.sort_var.get()
        mapped = _LEGACY_SORTS.get(raw, raw)
        return mapped if mapped in SORT_ORDER else "A-Z"

    def _setup_games_tab(self):
        """Builds the filter chips and the scrollable library."""
        self.chip_bar.grid_columnconfigure(1, weight=1)

        chip_row = ctk.CTkFrame(self.chip_bar, fg_color="transparent")
        chip_row.grid(row=0, column=0, sticky="w")
        self._chip_buttons = []
        for fid in FILTER_ORDER:
            button = ctk.CTkButton(
                chip_row,
                text=FILTER_LABELS[fid],
                height=MIN_TOUCH_TARGET,
                width=88,
                corner_radius=8,
                border_width=1,
                border_color=COLOR_BORDER_2,
                fg_color=COLOR_ELEVATION_2,
                hover_color=COLOR_ELEVATION_3,
                text_color=COLOR_TEXT_PRIMARY,
                font=ctk.CTkFont(size=15),
                command=lambda value=fid: self._select_filter(value),
            )
            button.pack(side="left", padx=(0, 8))
            self._chip_buttons.append(button)
        self._filter_frame = chip_row

        self.lbl_stats = ctk.CTkLabel(
            self.chip_bar,
            text="",
            font=ctk.CTkFont(size=12),
            text_color=COLOR_TEXT_MUTED,
            anchor="w",
        )
        self.lbl_stats.grid(row=0, column=1, sticky="w", padx=8)

        self._sort_frame = ctk.CTkFrame(self.chip_bar, fg_color="transparent")
        self._sort_frame.grid(row=0, column=2, padx=(0, 8))
        self.opt_sort = ctk.CTkOptionMenu(
            self._sort_frame,
            values=SORT_ORDER,
            variable=self.sort_var,
            command=lambda _value: self._apply_filters_and_render(),
            width=100,
            height=MIN_TOUCH_TARGET,
            fg_color=COLOR_ELEVATION_2,
            button_color=COLOR_ELEVATION_3,
            button_hover_color=COLOR_BORDER_2,
            text_color=COLOR_TEXT_PRIMARY,
        )
        self.opt_sort.pack()

        self._view_frame = ctk.CTkFrame(
            self.chip_bar,
            fg_color=COLOR_ELEVATION_2,
            border_width=1,
            border_color=COLOR_BORDER_2,
            corner_radius=8,
        )
        self._view_frame.grid(row=0, column=3)
        self._btn_view_posters = ctk.CTkButton(
            self._view_frame,
            text="Posters",
            width=80,
            height=MIN_TOUCH_TARGET,
            **PRIMARY_BUTTON,
            command=lambda: self._select_view("Posters"),
        )
        self._btn_view_posters.pack(side="left", padx=2, pady=2)
        self._btn_view_list = ctk.CTkButton(
            self._view_frame,
            text="List",
            width=64,
            height=MIN_TOUCH_TARGET,
            fg_color="transparent",
            hover_color=COLOR_ELEVATION_3,
            text_color=COLOR_TEXT_PRIMARY,
            command=lambda: self._select_view("List"),
        )
        self._btn_view_list.pack(side="left", padx=2, pady=2)

        self.library_host.grid_rowconfigure(0, weight=1)
        self.library_host.grid_columnconfigure(0, weight=1)
        self.scrollable_games = ctk.CTkScrollableFrame(
            self.library_host,
            fg_color=COLOR_CANVAS,
            corner_radius=0,
        )
        self.scrollable_games.grid(row=0, column=0, sticky="nsew")
        self.scrollable_games.grid_columnconfigure(0, weight=1)

        self._empty_frame = ctk.CTkFrame(self.library_host, fg_color=COLOR_CANVAS)
        self._empty_frame.grid(row=0, column=0, sticky="nsew")
        self._empty_frame.grid_remove()
        ctk.CTkLabel(
            self._empty_frame,
            text="The patch folder has not been chosen.",
            font=ctk.CTkFont(size=15),
            text_color=COLOR_TEXT_MUTED,
        ).pack(pady=(80, 12))
        self.btn_choose_folder = ctk.CTkButton(
            self._empty_frame,
            text="Choose folder",
            height=48,
            font=ctk.CTkFont(size=15, weight="bold"),
            **PRIMARY_BUTTON,
            command=self._choose_patch_folder,
        )
        self.btn_choose_folder.pack()

        canvas = getattr(self.scrollable_games, "_parent_canvas", None)
        if canvas:
            canvas.bind("<Configure>", self._on_games_area_resized, add="+")
        else:
            self.scrollable_games.bind("<Configure>", self._on_games_area_resized, add="+")
        self._bind_mouse_wheel_scrolling()
        self._paint_filter_chips()
        self._paint_view_toggle()

    def _select_filter(self, value: str):
        self.filter_var.set(value)
        self._paint_filter_chips()
        self._paint_section_focus()  # its colour depends on the chip's
        self._apply_filters_and_render()

    def _select_view(self, value: str):
        self.view_var.set("List" if value == "List" else "Posters")
        self._paint_view_toggle()
        self._apply_filters_and_render()

    def _paint_filter_chips(self):
        current = self._canonical_filter()
        for fid, button in zip(FILTER_ORDER, self._chip_buttons):
            button.configure(**(SELECTED_BUTTON if fid == current else PLAIN_BUTTON))

    def _library_sections(self, games: bool = True) -> List[Section]:
        """What the pad can reach in the library view, from top to bottom. ``games=False`` leaves the games out."""
        filters = [
            Control(f"filter {fid}", button, partial(self._select_filter, fid))
            for fid, button in zip(FILTER_ORDER, self._chip_buttons)
        ]
        sections = [
            Section(
                "HEADER",
                [[
                    Control("search", self._search_frame, self._focus_search),
                    Control("scan", self.btn_refresh, self.manual_scan),
                    Control("add", self.btn_add_non_steam, self.open_add_non_steam_modal),
                    Control("settings", self.btn_settings, self._open_settings),
                ]],
                remembers="_focused_header_idx",
                lands_on={ACTION_UP: 1},
                beside=self._enter_notice,
            ),
            Section(
                "CHIPS",
                [[
                    *filters,
                    Control("sort", self._sort_frame, self._cycle_sort),
                    Control("view", self._view_frame, self._switch_view),
                ]],
                remembers="_focused_chip_idx",
                shown=not self._empty_folder,
            ),
            # The first-run page has one button instead of the games.
            Section(
                "LIBRARY",
                [[Control("choose folder", self.btn_choose_folder, self._choose_patch_folder, ring=(3, 0))]],
                beside=self._enter_game_page,
                shown=self._empty_folder,
            ),
        ]
        if games:
            cards = [Control(str(e["app_id"]), e["card"], e["open_detail"]) for e in self._card_entries]
            sections.append(
                Section(
                    "LIBRARY",
                    in_rows(cards, self._library_columns()),
                    remembers="_focused_card_idx",
                    lands_on={ACTION_DOWN: 0},
                    beside=self._enter_game_page,
                    shown=not self._empty_folder,
                )
            )
        dismiss = Control("dismiss", self.btn_dismiss_config_warning, self._dismiss_config_warning, ring=(3, 0))
        sections.append(Section("NOTICE", [[dismiss]], shown=self._notice_shown()))
        return sections

    def _paint_view_toggle(self):
        posters = "List" not in self.view_var.get()
        self._btn_view_posters.configure(**(SELECTED_BUTTON if posters else PLAIN_BUTTON))
        self._btn_view_list.configure(**(PLAIN_BUTTON if posters else SELECTED_BUTTON))

    def _show_empty_folder(self):
        self._empty_folder = True
        if self._focused_zone == "CHIPS":  # they are hidden now
            self._focused_zone = "LIBRARY"
        self.scrollable_games.grid_remove()
        self._empty_frame.grid()
        if hasattr(self, "chip_bar"):
            self.chip_bar.grid_remove()
        jobs.library_status(self, "The patch folder has not been chosen.", COLOR_TEXT_MUTED)
        self.lbl_stats.configure(text="")
        self._apply_focus_visuals()

    def _hide_empty_folder(self):
        self._empty_folder = False
        self._empty_frame.grid_remove()
        self.scrollable_games.grid()
        if hasattr(self, "chip_bar") and not (getattr(self, "_game_page", None) and self._use_full_page()):
            self.chip_bar.grid()

    def _update_scroll_region(self):
        """Explicitly recalculates and updates the canvas scrollregion."""
        canvas = getattr(self.scrollable_games, "_parent_canvas", None)
        if canvas and canvas.winfo_exists():
            canvas.update_idletasks()
            bbox = canvas.bbox("all")
            if bbox:
                canvas.configure(scrollregion=bbox)

    def _bind_mouse_wheel_scrolling(self):
        """Binds mouse wheel handlers across Linux and Windows."""
        canvas = getattr(self.scrollable_games, "_parent_canvas", None)
        if not canvas:
            return

        def _on_mouse_wheel(event):
            bbox = canvas.bbox("all")
            if not bbox:
                return
            canvas_h = canvas.winfo_height()
            if (bbox[3] - bbox[1]) <= canvas_h:
                return
            if getattr(event, "num", None) == 4:
                canvas.yview_scroll(-3, "units")
                return "break"
            if getattr(event, "num", None) == 5:
                canvas.yview_scroll(3, "units")
                return "break"
            delta = getattr(event, "delta", 0)
            if delta != 0:
                step = -1 if delta > 0 else 1
                canvas.yview_scroll(step * 3, "units")
                return "break"

        for widget in (canvas, self.scrollable_games):
            widget.bind("<Button-4>", _on_mouse_wheel, add="+")
            widget.bind("<Button-5>", _on_mouse_wheel, add="+")
            widget.bind("<MouseWheel>", _on_mouse_wheel, add="+")

    def _attach_mouse_wheel(self, widget):
        """Recursively binds mouse wheel events so cards scroll the library."""
        canvas = getattr(self.scrollable_games, "_parent_canvas", None)
        if not canvas:
            return

        def _on_mouse_wheel(event):
            bbox = canvas.bbox("all")
            if not bbox:
                return
            canvas_h = canvas.winfo_height()
            if (bbox[3] - bbox[1]) <= canvas_h:
                return
            if getattr(event, "num", None) == 4:
                canvas.yview_scroll(-3, "units")
                return "break"
            if getattr(event, "num", None) == 5:
                canvas.yview_scroll(3, "units")
                return "break"
            delta = getattr(event, "delta", 0)
            if delta != 0:
                step = -1 if delta > 0 else 1
                canvas.yview_scroll(step * 3, "units")
                return "break"

        for w in (widget, getattr(widget, "_canvas", None), getattr(widget, "_label", None)):
            if w and hasattr(w, "bind"):
                try:
                    w.bind("<Button-4>", _on_mouse_wheel, add="+")
                    w.bind("<Button-5>", _on_mouse_wheel, add="+")
                    w.bind("<MouseWheel>", _on_mouse_wheel, add="+")
                except Exception:
                    pass
        for child in widget.winfo_children():
            self._attach_mouse_wheel(child)

    def _on_games_area_resized(self, event):
        """Recomputes poster columns when the library width changes."""
        self._update_scroll_region()
        if "List" in self.view_var.get():
            return
        new_w = event.width
        last_w = getattr(self, "_last_rendered_width", 0)
        if abs(new_w - last_w) > 60:
            if getattr(self, "_resize_job", None):
                try:
                    self.after_cancel(self._resize_job)
                except Exception:
                    pass
            self._resize_job = self.after(150, self._render_after_resize)

    def _render_after_resize(self):
        """The same games in other columns: that is no news for the footer."""
        text, color = self.lbl_status.cget("text"), self.lbl_status.cget("text_color")
        self._apply_filters_and_render()
        self.lbl_status.configure(text=text, text_color=color)

    def open_game_detail(self, app_id: str, game_data: LibraryGame):
        """Opens the in-window game page for a library card."""
        status_info = self._get_game_status_info(app_id, game_data)
        return self._open_game_page(app_id, game_data, status_info)

    def press_card(self, app_id: str, game_data: LibraryGame) -> None:
        """A tap on a library card, or a press on the focused one."""
        page = self.open_game_detail(app_id, game_data)
        if page is not None:
            page.opened_by_press()

    def _show_search_hint(self):
        """The hint is in the empty search box, right of the cursor."""
        if self.search_var.get():
            self._search_hint.place_forget()
        else:
            self._search_hint.place(in_=self.entry_search, x=10, rely=0.5, anchor="w")

    def _on_search_changed(self, *args):
        """Debounces search input."""
        self._show_search_hint()
        if self._search_debounce_job:
            try:
                self.after_cancel(self._search_debounce_job)
            except Exception:
                pass
        self._search_debounce_job = self.after(60, self._apply_filters_and_render)

    def _populate_game_list(
        self, supported_games: Dict[str, LibraryGame], final: bool = True, generation: Optional[int] = None
    ):
        """Stores a scan result and renders it.

        ``final=False`` is the saved library shown before the network checks
        finish: the scan is not over, so game actions stay as they are.
        """
        self._all_supported_games = supported_games
        self._hide_empty_folder()
        self._apply_filters_and_render()
        if not final:
            return
        finished = getattr(self, "_rescan_finished", None)
        if finished is not None:
            # Rebuilds an open game page from the new state and unblocks game actions.
            finished(refreshed=True, generation=generation)

    def _filter_matches(self, status_info: LibraryStatusInfo, active: str) -> bool:
        if active in ("all", "All", ""):
            return True
        if active == "Patch Available":
            return bool(status_info.get("has_local_patch"))
        if active == "Patched":
            return bool(status_info.get("is_patched"))
        if active == "Missing 18+ (VNDB)":
            return bool(status_info.get("has_vndb_18_patch")) and not status_info.get("has_local_patch")
        if active in ("Backed Up", "backup"):
            return bool(status_info.get("has_clean_backup") or status_info.get("has_backup"))
        word = status_info.get("status_word") or status_word(status_info)
        return word.lower() == active.lower()

    def _apply_filters_and_render(self):
        """Filters, sorts, and batch-renders the library."""
        if getattr(self, "_empty_folder", False):
            return
        if self._active_render_job:
            try:
                self.after_cancel(self._active_render_job)
            except Exception:
                pass
            self._active_render_job = None

        anchor = self._focused_card_app_id()
        previous_order = list(getattr(self, "_card_order", []) or [])
        # Cards that are still wanted (same game, same look, same view) are kept
        # and only re-gridded; everything else is destroyed (see _sync_card_pool).
        self._pending_card_view = "list" if "List" in self.view_var.get() else "poster"
        self._sync_card_pool(None)
        self._card_entries.clear()
        self._prev_focused_card_idx = None
        self._paint_filter_chips()
        self._paint_view_toggle()

        if not self._all_supported_games:
            ctk.CTkLabel(
                self.scrollable_games,
                text="No patchable visual novels found.",
                font=ctk.CTkFont(size=15),
                text_color=COLOR_TEXT_MUTED,
            ).pack(pady=40)
            jobs.library_status(self, "Scan complete. No patchable visual novels found.", COLOR_TEXT_MUTED)
            self.lbl_stats.configure(text="0 Patchable VNs Found")
            self._card_order = []
            self._sync_card_pool({})
            return

        search_query = self.search_var.get().strip().lower()
        active_filter = self.filter_var.get()
        view_mode = self.view_var.get()
        matched_games = {}
        total_patched = 0
        total_local_available = 0
        total_missing_18 = 0

        for app_id, game_data in self._all_supported_games.items():
            status_info = game_data.get("status_info") or self._compute_status_info(app_id, game_data)
            game_data["status_info"] = status_info
            if status_info.get("is_patched"):
                total_patched += 1
            if status_info.get("has_local_patch"):
                total_local_available += 1
            elif status_info.get("has_vndb_18_patch"):
                total_missing_18 += 1
            if not self._filter_matches(status_info, active_filter):
                continue
            if search_query and search_query not in status_info.get("search_haystack", ""):
                name = game_data.get("name", "").lower()
                vn_title = (status_info.get("vn_info") or {}).get("vn_title", "").lower()
                if search_query not in name and search_query not in vn_title and search_query not in str(app_id):
                    continue
            matched_games[app_id] = game_data

        total_vns = len(self._all_supported_games)
        self.lbl_stats.configure(
            text=f"{total_vns} Patchable VNs · {total_local_available} ready · {total_missing_18} missing · {total_patched} patched"
        )
        if not matched_games:
            ctk.CTkLabel(
                self.scrollable_games,
                text="Nothing matches this filter.",
                font=ctk.CTkFont(size=15),
                text_color=COLOR_TEXT_MUTED,
            ).pack(pady=40)
            jobs.library_status(self, "Filter active: 0 matches.", COLOR_TEXT_MUTED)
            self._card_order = []
            self._sync_card_pool({})
            return

        sort_mode = self._canonical_sort()
        if sort_mode == "Z-A":
            sorted_games = dict(sorted(matched_games.items(), key=lambda item: item[1]["name"].lower(), reverse=True))
        elif sort_mode == "Rating":
            sorted_games = dict(
                sorted(
                    matched_games.items(),
                    key=lambda item: (
                        (item[1].get("status_info") or {}).get("rating") is not None,
                        (item[1].get("status_info") or {}).get("rating") or 0.0,
                        item[1]["name"].lower(),
                    ),
                    reverse=True,
                )
            )
        elif self.sort_var.get() == "Status Priority":
            sorted_games = dict(
                sorted(
                    matched_games.items(),
                    key=lambda item: (
                        (item[1].get("status_info") or {}).get("status_priority", 3),
                        item[1]["name"].lower(),
                    ),
                )
            )
        elif self.sort_var.get() == "Installed First":
            sorted_games = dict(
                sorted(
                    matched_games.items(),
                    key=lambda item: (not item[1].get("is_installed", False), item[1]["name"].lower()),
                )
            )
        else:
            sorted_games = dict(sorted(matched_games.items(), key=lambda item: item[1]["name"].lower()))

        order = [str(app_id) for app_id in sorted_games]
        moved_from = self._restore_card_focus(anchor, previous_order, order)

        self._sync_card_pool(sorted_games)
        if "List" in view_mode:
            self._render_list_view(sorted_games)
        else:
            self._render_poster_view(sorted_games)
        status = f"Showing {len(matched_games)} of {total_vns} Visual Novel(s)."
        note = patch_question.scan_note(self.repo, self._all_supported_games)
        if moved_from is not None:
            gone = (self._all_supported_games.get(moved_from) or {}).get("name") or moved_from
            status += f" {gone} is no longer in this view; focus moved to the next game."
        elif note:  # stays while the user looks around; the count is above the list as well
            jobs.library_status(self, note, COLOR_WARNING)
            return
        jobs.library_status(self, status, COLOR_TEXT_MUTED)

    def _card_signature(self, view: str, game_data: LibraryGame, status_info: LibraryStatusInfo) -> tuple:
        """Everything a card draws; a card is reused only while this stays equal."""
        return (
            view,
            id(game_data),
            game_data.get("name", ""),
            status_info.get("status_word") or status_word(status_info),
            bool(status_info.get("show_backup_mark") or show_backup_mark(status_info)),
            status_info.get("rating"),
            bool(status_info.get("is_installed", True)),
        )

    def _sync_card_pool(self, wanted: Optional[Dict[str, LibraryGame]]) -> None:
        """Keeps the cards a rebuild still needs and destroys the rest.

        ``wanted=None`` is the start of a rebuild: pooled cards are taken off
        the grid (they are placed again as the batches run) and every other
        child (empty-state labels) is destroyed. With a dict, pooled cards for
        games that are gone or whose look changed are destroyed.
        """
        pool = self.__dict__.setdefault("_card_pool", {})
        if wanted is None:
            pooled = {id(item[1]["card"]) for item in pool.values()}
            for widget in self.scrollable_games.winfo_children():
                if id(widget) not in pooled:
                    widget.destroy()
                else:
                    widget.grid_remove()
            return
        view = self._pending_card_view
        for app_id in list(pool):
            signature, entry = pool[app_id]
            game_data = wanted.get(app_id)
            keep = False
            if game_data is not None:
                info = game_data.get("status_info") or self._compute_status_info(app_id, game_data)
                keep = signature == self._card_signature(view, game_data, info)
            if not keep:
                del pool[app_id]
                try:
                    entry["card"].destroy()
                except Exception:
                    logger.debug("Could not destroy a library card", exc_info=True)
        self._banner_widgets.clear()
        for app_id, (_sig, entry) in pool.items():
            name = (entry.get("game_data") or {}).get("name", "")
            size = POSTER_CARD_SIZE if view == "poster" else (48, 72)
            self._banner_widgets.setdefault(app_id, []).append((entry["banner_label"], name, size))

    def _pooled_card(self, app_id: str, game_data: LibraryGame, create) -> tuple:
        """Returns (entry, reused). New cards come from ``create`` and join the pool."""
        pool = self.__dict__.setdefault("_card_pool", {})
        key = str(app_id)
        found = pool.get(key)
        if found is not None:
            return found[1], True
        info = self._get_game_status_info(app_id, game_data)
        entry = create()
        pool[key] = (self._card_signature(self._pending_card_view, game_data, info), entry)
        return entry, False

    def _poster_geometry(self, width: int) -> Dict[str, int]:
        """Column layout for a library width, worked out once per layout step.

        A step is one poster column of width; widths inside the same step share
        the cached result, so a resize only touches the grid when a column is
        gained or lost.
        """
        cache = self.__dict__.setdefault("_geometry_cache", {})
        step = int(width) // POSTER_COL_WIDTH
        geometry = cache.get(step)
        if geometry is None:
            geometry = {"step": step, "col_count": max(POSTER_COLUMNS_MIN, step)}
            cache[step] = geometry
        return geometry

    def _focused_card_app_id(self) -> Optional[str]:
        """App id of the focused card (the shown one, else the one remembered while cards load)."""
        entries = self._card_entries
        index = getattr(self, "_focused_card_idx", 0)
        if 0 <= index < len(entries):
            return str(entries[index].get("app_id"))
        remembered = getattr(self, "_focused_app_id", None)
        return str(remembered) if remembered is not None else None

    def _restore_card_focus(self, anchor: Optional[str], previous_order: List[str], order: List[str]) -> Optional[str]:
        """Points the card focus at the same game after a rebuild (filter, sort, search, rescan).

        If that game left the list, focus goes to the game that followed it
        (else the one before it). Returns the app id that left, or None.
        """
        self._card_order = order
        if not order:
            return None
        if anchor is not None and anchor in order:
            index = order.index(anchor)
            moved_from = None
        else:
            index = min(max(getattr(self, "_focused_card_idx", 0), 0), len(order) - 1)
            moved_from = None
            if anchor is not None and anchor in previous_order:
                pos = previous_order.index(anchor)
                neighbours = previous_order[pos + 1:] + previous_order[:pos][::-1]
                for candidate in neighbours:
                    if candidate in order:
                        index = order.index(candidate)
                        break
                moved_from = anchor
        self._focused_card_idx = index
        self._focused_app_id = order[index]
        return moved_from

    def _configure_columns(self, count: int) -> None:
        """Share the width between ``count`` columns. Set once per layout step, not on every pass."""
        previous = self.__dict__.get("_configured_columns") or 0
        if previous == count:
            return
        for column in range(count):
            self.scrollable_games.grid_columnconfigure(column, weight=1)
        for column in range(count, previous):
            self.scrollable_games.grid_columnconfigure(column, weight=0)
        self._configured_columns = count

    def _render_poster_view(self, games_dict: Dict[str, LibraryGame]):
        """Batch-renders a responsive poster grid."""
        try:
            curr_w = self.scrollable_games.winfo_width()
            if curr_w <= 100:
                curr_w = self.winfo_width()
        except Exception:
            curr_w = 1060
        self._last_rendered_width = curr_w
        geometry = self._poster_geometry(curr_w)
        col_count = geometry["col_count"]
        self._poster_col_count = col_count
        self._configure_columns(col_count)

        items = list(games_dict.items())

        def render_batch(start_idx, batch_size=12):
            if start_idx >= len(items):
                self._apply_focus_visuals()
                return
            end_idx = min(start_idx + batch_size, len(items))
            for idx in range(start_idx, end_idx):
                app_id, game_data = items[idx]
                status_info = self._get_game_status_info(app_id, game_data)
                entry, reused = self._pooled_card(
                    app_id,
                    game_data,
                    lambda: create_poster_card(
                        self.scrollable_games,
                        app_id,
                        game_data,
                        status_info,
                        self.cover_manager,
                        on_select=self.press_card,
                        row_idx=idx // col_count,
                        col_idx=idx % col_count,
                    ),
                )
                if reused:
                    entry["card"].grid(
                        row=idx // col_count, column=idx % col_count, padx=8, pady=8, sticky="nsew"
                    )
                self._card_entries.append(entry)
                if not reused:
                    self._attach_mouse_wheel(entry["card"])
                    if entry.get("banner_label"):
                        self._banner_widgets.setdefault(str(app_id), []).append(
                            (entry["banner_label"], game_data.get("name", ""), POSTER_CARD_SIZE)
                        )
            if end_idx < len(items):
                self._active_render_job = self.after(16, lambda: render_batch(end_idx, batch_size))
            else:
                self._active_render_job = None
                self._update_scroll_region()
                self._apply_focus_visuals()

        render_batch(0)

    def _render_list_view(self, games_dict: Dict[str, LibraryGame]):
        """Batch-renders a single-column list."""
        self._configure_columns(1)
        self._poster_col_count = 1
        items = list(games_dict.items())

        def render_batch(start_idx, batch_size=15):
            if start_idx >= len(items):
                self._update_scroll_region()
                self._apply_focus_visuals()
                return
            end_idx = min(start_idx + batch_size, len(items))
            for row_idx in range(start_idx, end_idx):
                app_id, game_data = items[row_idx]
                entry, reused = self._pooled_card(
                    app_id,
                    game_data,
                    lambda: self._create_list_row(self.scrollable_games, app_id, game_data, row_idx),
                )
                if reused:
                    entry["card"].grid(row=row_idx, column=0, padx=8, pady=4, sticky="ew")
                self._card_entries.append(entry)
                if not reused:
                    self._attach_mouse_wheel(entry["card"])
            if end_idx < len(items):
                self._active_render_job = self.after(16, lambda: render_batch(end_idx, batch_size))
            else:
                self._active_render_job = None
                self._update_scroll_region()
                self._apply_focus_visuals()

        render_batch(0)

    def _run_card_primary(self, app_id: str, game_data: LibraryGame):
        """X on a card: apply, re-apply, or open VNDB. Clean cards do nothing noisy.

        Apply and re-apply never run straight from the card: the game page opens
        with a confirm, on desktop (x key) and on a controller alike.
        """
        status_info = self._get_game_status_info(app_id, game_data)
        word = status_info.get("status_word") or status_word(status_info)
        if word in ("Ready", "Patched"):
            if game_action_blocked(self):
                return
            page = self._open_game_page(app_id, game_data, status_info)
            if page is not None:
                page.confirm_primary()
        elif word == "Missing":
            vn_info = status_info.get("vn_info") or {}
            url = vn_info.get("vndb_url") or (f"https://vndb.org/{vn_info['vn_id']}" if vn_info.get("vn_id") else None)
            if url:
                open_link(self, url)
