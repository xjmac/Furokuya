"""
Library toolbar, filtering, sorting, and poster/list rendering.
"""

import logging
import time
from functools import partial
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import customtkinter as ctk

from ..controller_manager import ACTION_DOWN
from ..steam_play import steam_game_id
from ..novel_parts import Novel, find_novels, includes
from ..types import LibraryGame, LibraryStatusInfo
from .constants import (
    APPLY,
    FILTER_LABELS,
    FILTER_ORDER,
    GET_PATCH,
    OPEN,
    PLAY,
    SHOW_AGAIN,
    SORT_ORDER,
)
from . import hidden_games, jobs, patch_question
from .action_state import game_action_blocked
from .empty_page import ADD, CLEAR_SEARCH, SCAN, SCAN_AGAIN, SHOW_HIDDEN, SHOW_READY, EmptyPage, what_to_say
from .focus import Control, Section, in_rows
from .icons import icon
from .library_layout import RING_SPACE, LibraryLayout, is_compact, layout_for, list_layout_for
from .links import open_link
from .look import text_width
from .mixin_host import MixinHost
from .stage import Scene, Stage
from .status import facts, ready_first, show_backup_mark, status_lines, status_word, strip_colors, strip_text, vndb_url
from .theme import (
    COLOR_CANVAS,
    COLOR_ELEVATION_2,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_SECONDARY,
    COLOR_WARNING,
    MIN_TOUCH_TARGET,
    PLAIN_BUTTON,
    SELECTED_BUTTON,
    STRIP_NOTICE,
    STRIP_READY,
    ink_of,
)
from .views import FirstRunPage, create_poster_card
from .views.list_row import ROW_INSET, create_list_row, row_sign
from .views.poster_card import cover_marks

logger = logging.getLogger(__name__)

_BATCH_S = 0.03  # so long the window may stand still while cards are made
_BETWEEN_BATCHES_MS = 5
_FIRST_BATCH = 12  # about one screen, which appears at once even when that takes longer
_POINT_MS = 120  # so long the mouse rests on a card before the stage shows its game

# A filter that is not chosen: only its text shows.
FILTER_BUTTON = {**PLAIN_BUTTON, "fg_color": COLOR_CANVAS, "hover_color": COLOR_ELEVATION_2, "text_color": COLOR_TEXT_SECONDARY}


def fit_button(button: ctk.CTkButton, text: str, sides: int = 14) -> None:
    """Give a button without a picture this text, and a width that fits it."""
    button.configure(text=text, width=max(MIN_TOUCH_TARGET, text_width(button.cget("font"), text) + 2 * sides))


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
        return mapped if mapped in SORT_ORDER else SORT_ORDER[0]

    def _saved_sort(self) -> str:
        """The order used last."""
        saved = self.config_manager.config.get("library_sort")
        return saved if saved in SORT_ORDER else SORT_ORDER[0]

    def _select_sort(self, order: str) -> None:
        """Show the library in this order, now and at the next start."""
        self.sort_var.set(order)
        # Not worth a message when it fails; the log has the reason.
        self.config_manager.update_and_save({"library_sort": order})
        self._apply_filters_and_render()

    def _setup_games_tab(self):
        """Builds the scrollable library and the page shown until there is a patch folder."""
        self.library_host.grid_rowconfigure(1, weight=1)
        self.library_host.grid_columnconfigure(0, weight=1)
        self.scrollable_games = ctk.CTkScrollableFrame(
            self.library_host,
            fg_color=COLOR_CANVAS,
            corner_radius=0,
        )
        self.scrollable_games.grid(row=1, column=0, sticky="nsew")
        self.stage = Stage(
            self.library_host,
            self,
            [self.header, self.library_tabs.frame, self._filter_frame, self._header_actions, self.search_row],
            [
                *self.library_tabs.buttons, *self._chip_buttons, self.btn_search, self._sort_frame, self.btn_view, self.btn_refresh,
                self.btn_add_non_steam, self.btn_settings, self.btn_close_search,
            ],
            picture_of=self._stage_picture_of,
            on_ground=self._paint_ground,
            press=self._press_stage,
        )
        self.empty_page = EmptyPage(self.library_host, self, self.stage.backdrop, self._press_empty)
        self.library_host.bind("<Configure>", self._library_resized, add="+")
        self._point_job: Optional[str] = None
        self._pointed_at = ""
        self._library_layout = layout_for(0)
        self._place_after_render: Optional[float] = None
        self._card_pool: Dict[str, Tuple[tuple, Dict[str, Any]]] = {}

        self.first_run = FirstRunPage(
            self.library_host,
            choose=self._choose_patch_folder,
            use_share=self._set_up_share,
            add_game=self.open_add_game,
            open_settings=self._open_settings,
        )
        self.first_run.grid(row=0, column=0, rowspan=2, sticky="nsew")
        self.first_run.grid_remove()
        self.btn_choose_folder = self.first_run.btn_choose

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
            button.configure(**(SELECTED_BUTTON if fid == current else FILTER_BUTTON))

    def _label_filters(self) -> None:
        """Every filter says how many games it shows, once that is known."""
        sides = 14 if self._counts_fit else 5 if self._hidden_filter_shown else 10
        for fid, button in zip(FILTER_ORDER, self._chip_buttons):
            count = self._filter_counts.get(fid)
            text = FILTER_LABELS[fid]
            if count is not None and self._counts_fit:
                text += f" {count}"
            if text != button.cget("text"):
                fit_button(button, text, sides=sides)

    def _count_filters(self) -> None:
        listed = self._listed_games()
        infos = [(app_id, self._get_game_status_info(app_id, game)) for app_id, game in listed.items()]
        checking = any(info.get("checking") for _app_id, info in infos)  # then only their number is certain
        self._filter_counts = {
            fid: self._count_covers(app_id for app_id, info in infos if self._filter_matches(info, fid))
            for fid in FILTER_ORDER
            if fid == "all" or not checking
        }
        self._filter_counts["hidden"] = self._count_covers(self._library_games()) - self._count_covers(listed)
        self._show_hidden_filter(self._filter_counts["hidden"] > 0)
        self._label_filters()
        self.library_tabs.refresh(self._without_hidden, self._all_supported_games)

    def _library_games(self) -> Dict[str, LibraryGame]:
        """The games of the library that is open. The setting may leave out the Western or the Japanese ones."""
        return self.library_tabs.games(self._all_supported_games)

    def _without_hidden(self, games: Dict[str, LibraryGame]) -> Dict[str, LibraryGame]:
        hidden = self.config_manager.hidden_games()
        return {app_id: game for app_id, game in games.items() if str(app_id) not in hidden}

    def _listed_games(self) -> Dict[str, LibraryGame]:
        """The games of the library without the hidden ones."""
        return self._without_hidden(self._library_games())

    def _start_library_anew(self) -> None:
        """Other games are in the library now: begin at the first one."""
        self._card_entries.clear()
        self._card_order = []
        self._focused_app_id = None
        self._focused_card_idx = 0
        self._apply_filters_and_render(place=0.0)

    def _shown_filters(self) -> List[str]:
        return [fid for fid in FILTER_ORDER if fid != "hidden" or self._hidden_filter_shown]

    def _show_hidden_filter(self, shown: bool) -> None:
        """The filter for hidden games is there while there are any."""
        if shown == self._hidden_filter_shown:
            return
        focused = self._focused_name("HEADER")
        self._hidden_filter_shown = shown
        if not shown and self._canonical_filter() == "hidden":
            self.filter_var.set("all")
            self._paint_filter_chips()
        self._fit_header()  # it may have no room for the numbers any more, or room again
        self._place_filters()
        if not self._counts_fit:
            for button in self._chip_buttons:
                button.configure(text="")  # there is more or less room for each: its width is measured again
        # The controls behind it moved one place. The bar goes on remembering the same one.
        header = next(one for one in self._library_sections(games=False) if one.zone == "HEADER")
        names = [control.name for control in header.controls]
        self._focused_header_idx = names.index(focused) if focused in names else 0

    def _place_filters(self) -> None:
        """The filters from left to right, with less room between them in a small window."""
        gap = 2 if is_compact(self.winfo_width() / self.header._get_widget_scaling()) else 4
        shown = self._shown_filters()
        for fid, button in zip(FILTER_ORDER, self._chip_buttons):
            if fid in shown:
                button.pack(side="left", padx=(0, gap))
            else:
                button.pack_forget()

    def _count_covers(self, app_ids: Iterable[str]) -> int:
        """How many covers these games have. The parts of a novel share one."""
        return len({self._novels[app_id].parts if app_id in self._novels else app_id for app_id in app_ids})

    def _one_per_novel(self, games: Dict[str, LibraryGame]) -> Dict[str, Any]:
        """One game for each novel: the part opened last, or else the one with something to do."""
        self._cover_of = {}
        by_novel: Dict[Any, List[str]] = {}
        for app_id in games:
            if app_id in self._novels:
                by_novel.setdefault(self._novels[app_id].parts, []).append(app_id)
        for parts, matching in by_novel.items():
            app_ids = [app_id for app_id, _name in parts]

            def _first(app_id: str) -> Tuple[bool, bool, int, int]:
                info = self._get_game_status_info(app_id, games[app_id])
                chosen = self._chosen_parts.get(app_id) == app_id
                return not chosen, not info.get("is_installed", True), ready_first(info), app_ids.index(app_id)

            self._cover_of.update(dict.fromkeys(app_ids, min(matching, key=_first)))
        return {app_id: game for app_id, game in games.items() if self._cover_of.get(app_id, app_id) == app_id}

    def novel_of(self, app_id: str) -> Optional[Novel]:
        """The novel this game is a part of, when the library has other parts of it."""
        return self._novels.get(str(app_id))

    def _name_on_cover(self, app_id: str, game_data: LibraryGame) -> str:
        novel = self.novel_of(app_id)
        return novel.title if novel is not None else game_data.get("name", "")

    def _name_in_list(self, app_id: str, game_data: LibraryGame) -> str:
        novel = self.novel_of(app_id)
        return f"{novel.title} ({len(novel.parts)} games)" if novel is not None else game_data.get("name", "")

    def _library_sections(self, games: bool = True) -> List[Section]:
        """What the pad can reach in the library view, from top to bottom. ``games=False`` leaves the games out."""
        ring = (3, 0)
        filters = [
            Control(f"filter {fid}", button, partial(self._select_filter, fid), ring)
            for fid, button in zip(FILTER_ORDER, self._chip_buttons)
            if fid != "hidden" or self._hidden_filter_shown
        ]
        search = self._search_frame if self._search_open() else self.btn_search
        sections = [
            Section(
                "HEADER",
                [[
                    *filters,
                    Control("search", search, self._focus_search, ring),
                    Control("sort", self._sort_frame, self._cycle_sort, ring),
                    Control("view", self.btn_view, self._switch_view, ring),
                    Control("scan", self.btn_refresh, self.manual_scan, ring),
                    Control("add", self.btn_add_non_steam, self.open_add_game, ring),
                    Control("settings", self.btn_settings, self._open_settings, ring),
                ]],
                remembers="_focused_header_idx",
                beside=self._enter_notice,
                shown=not self._empty_folder,
            ),
            Section(
                "LIBRARY",
                self.first_run.rows,
                remembers="_focused_first_run_idx",
                shown=self._empty_folder,
            ),
            Section(
                "LIBRARY",
                [self.empty_page.controls()],
                remembers="_focused_empty_idx",
                lands_on={ACTION_DOWN: 0},
                shown=self.empty_page.shown,
            ),
        ]
        if self.library_tabs.separate:
            tabs = [self.library_tabs.controls()]
            sections.insert(0, Section("LIBRARIES", tabs, remembers="_focused_tab_idx", shown=not self._empty_folder))
        if games:
            cards = [Control(str(e["app_id"]), e["card"], e["open_detail"]) for e in self._card_entries]
            sections.append(
                Section(
                    "LIBRARY",
                    in_rows(cards, self._library_columns()),
                    remembers="_focused_card_idx",
                    lands_on={ACTION_DOWN: 0},
                    shown=self._shows_games(),
                )
            )
        sections.append(
            Section(
                "NOTICE",
                [[control] for control in self._notice_controls()],
                remembers="_focused_notice_idx",
                lands_on={ACTION_DOWN: 0},
                shown=self._notice_shown(),
            )
        )
        return sections

    def _paint_view_toggle(self):
        """The button shows the view it leads to."""
        self.btn_view.configure(image=icon("grid" if "List" in self.view_var.get() else "list"))

    def _show_empty_folder(self):
        self._empty_folder = True
        self.opening.close_when_drawn(self.first_run.is_drawn)
        if self._focused_zone in ("LIBRARIES", "HEADER"):  # they are hidden now
            self._focused_zone = "LIBRARY"
        self._show_stage(False)
        self.empty_page.hide()
        self.scrollable_games.grid_remove()
        self.first_run.grid()
        jobs.library_status(self, "", COLOR_TEXT_MUTED)
        self._apply_focus_visuals()

    def _hide_empty_folder(self):
        self._empty_folder = False
        self.first_run.grid_remove()
        if not self.empty_page.shown:
            self.scrollable_games.grid()

    def _shows_games(self) -> bool:
        """Whether the games are there, and not one of the pages that take their place."""
        return not self._empty_folder and not self.empty_page.shown

    def _say_empty(self) -> None:
        """Furoko says why there are no games to show."""
        shown = self._canonical_filter()
        listed = self._library_games() if shown == "hidden" else self._listed_games()
        # Until the patches are known, a filter may be empty only for now.
        checking = any((game.get("status_info") or {}).get("checking") for game in listed.values())
        query = self.search_var.get().strip()
        says = what_to_say(
            shown,
            self._filter_counts,
            query=query,
            elsewhere=self.library_tabs.elsewhere(
                self._without_hidden(self._all_supported_games), partial(self._search_finds, query.lower())
            ) if query else "",
            left_out=self.library_tabs.left_out(self._all_supported_games),
            scanning=self._scan_running or checking,
        )
        if says != self.empty_page.says:
            self._focused_empty_idx = 0
        self._show_stage(False)
        self.scrollable_games.grid_remove()
        self.empty_page.show(says)
        self._apply_focus_visuals()

    def _hide_empty_page(self) -> None:
        if self.empty_page.shown:
            self.empty_page.hide()
            self.scrollable_games.grid()

    def _press_empty(self, button: str) -> None:
        """A button beside Furoko."""
        if button in (SCAN, SCAN_AGAIN):
            self.manual_scan()
        elif button == ADD:
            self.open_add_game()
        elif button == CLEAR_SEARCH:
            self.search_var.set("")
        else:
            self._select_filter({SHOW_READY: "ready", SHOW_HIDDEN: "hidden"}.get(button, "all"))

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

    def _library_resized(self, _event: Any = None) -> None:
        """Under Settings nobody sees it. It gets its size when they close (``_sync_layout``)."""
        if self._settings_page is None:
            self.stage.follow_window()
            self.empty_page.fit()

    def _on_games_area_resized(self, event):
        """Fits the covers to the library when its width changes."""
        self._update_scroll_region()
        if not self._other_sizes_needed():
            return
        job = getattr(self, "_resize_job", None)
        if job:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        self._resize_job = self.after(150, self._render_after_resize)

    def _library_width(self) -> float:
        """The width the library has now, before scaling."""
        width = self.library_host.winfo_width()
        if width <= 100:  # not shown yet
            width = self.winfo_width()
        return width / self.library_host._get_widget_scaling()

    def _fitting_layout(self) -> LibraryLayout:
        """The sizes for the window as it is now."""
        if "List" in self.view_var.get():
            return list_layout_for(self._library_width())
        height = self.winfo_height() / self.library_host._get_widget_scaling()
        return layout_for(self._library_width(), height if height > 100 else 0)

    def _other_sizes_needed(self) -> bool:
        """Whether the covers or rows fit another width than the library has now."""
        return self._fitting_layout() != self._library_layout

    def _render_after_resize(self):
        """The same games in another size: that is no news for the footer, and the list stays at its place."""
        self._resize_job = None
        if not self._other_sizes_needed():
            return
        text, color = self.lbl_status.cget("text"), self.lbl_status.cget("text_color")
        self._apply_filters_and_render(place=self.scrollable_games._parent_canvas.yview()[0])
        self.lbl_status.configure(text=text, text_color=color)

    def open_game_detail(self, app_id: str, game_data: LibraryGame):
        """Opens the in-window game page for a library card."""
        status_info = self._get_game_status_info(app_id, game_data)
        novel = self.novel_of(app_id)
        if novel is not None:
            self._chosen_parts.update(dict.fromkeys((part for part, _name in novel.parts), str(app_id)))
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
        self._show_search_row()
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
        self._apply_filters_and_render()  # the first covers are there when this returns
        self.opening.close_when_drawn(self._library_is_drawn)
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

    @staticmethod
    def _search_finds(query: str, app_id: str, game_data: LibraryGame) -> bool:
        status_info = game_data.get("status_info") or {}
        if query in status_info.get("search_haystack", ""):
            return True
        vn_title = (status_info.get("vn_info") or {}).get("vn_title", "").lower()
        return query in game_data.get("name", "").lower() or query in vn_title or query in str(app_id)

    def _apply_filters_and_render(self, place: Optional[float] = None):
        """Filters, sorts, and batch-renders the library. Scrolls to ``place``, a part of its height, when it is given."""
        if getattr(self, "_empty_folder", False):
            return
        self._place_after_render = place
        self._library_layout = self._fitting_layout()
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

        # A novel of which one game is hidden and another is not has a cover in both places.
        listed = self._without_hidden(self._all_supported_games)
        hidden = {app_id: game for app_id, game in self._all_supported_games.items() if app_id not in listed}
        self._novels = {**find_novels(listed), **find_novels(hidden)}
        self._count_filters()
        if not self._all_supported_games:
            jobs.library_status(self, "Scan complete. No visual novels found.", COLOR_TEXT_MUTED)
            self._card_order = []
            self._sync_card_pool({})
            self._say_empty()
            return

        search_query = self.search_var.get().strip().lower()
        active_filter = self.filter_var.get()
        view_mode = self.view_var.get()
        listed = self._listed_games()
        if self._canonical_filter() == "hidden":
            games = {app_id: game for app_id, game in self._library_games().items() if app_id not in listed}
            active_filter = "all"
        else:
            games = listed
        matched_games = {}
        for app_id, game_data in games.items():
            status_info = game_data.get("status_info") or self._compute_status_info(app_id, game_data)
            game_data["status_info"] = status_info
            if not self._filter_matches(status_info, active_filter):
                continue
            if search_query and not self._search_finds(search_query, app_id, game_data):
                continue
            matched_games[app_id] = game_data

        matched_games = self._one_per_novel(matched_games)
        if anchor is not None:
            anchor = self._cover_of.get(anchor, anchor)

        total_vns = self._count_covers(games)
        if not matched_games:
            left_out = "" if search_query or games else self.library_tabs.left_out(self._all_supported_games)
            jobs.library_status(self, left_out or "Filter active: 0 matches.", COLOR_TEXT_MUTED)
            self._card_order = []
            self._sync_card_pool({})
            self._say_empty()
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
        elif sort_mode == "Ready first":
            sorted_games = dict(
                sorted(
                    matched_games.items(),
                    key=lambda item: (
                        ready_first(item[1].get("status_info") or {}),
                        item[1]["name"].lower(),
                    ),
                )
            )
        else:
            sorted_games = dict(sorted(matched_games.items(), key=lambda item: item[1]["name"].lower()))

        order = [str(app_id) for app_id in sorted_games]
        moved_from = self._restore_card_focus(anchor, previous_order, order)

        self._sync_card_pool(sorted_games)
        self._hide_empty_page()
        self._show_stage(self._library_layout.staged, self._library_layout.list_width)
        if "List" in view_mode:
            self._render_list_view(sorted_games)
        else:
            self._render_poster_view(sorted_games)
        if len(matched_games) == total_vns:
            status = self.library_tabs.left_out(self._all_supported_games)
        else:
            status = f"Showing {len(matched_games)} of {total_vns} games."
        note = patch_question.scan_note(self.repo, listed)
        if moved_from is not None and self._focused_zone == "LIBRARY":
            gone = (self._all_supported_games.get(moved_from) or {}).get("name") or moved_from
            status = f"{status} {gone} is no longer in this view.".lstrip()
        elif note:  # stays while the user looks around
            jobs.library_status(self, note, COLOR_WARNING)
            return
        jobs.library_status(self, status, COLOR_TEXT_MUTED)

    def _card_signature(self, view: str, app_id: str, game_data: LibraryGame, status_info: LibraryStatusInfo) -> tuple:
        """Everything a card draws but its cover; a card is reused only while this stays equal."""
        if view == "poster" and self._library_layout.staged:
            return view, self._library_layout  # the stage says the rest
        if view == "list":
            word = status_info.get("status_word") or status_word(status_info)
            installed = bool(status_info.get("is_installed", True))
            return view, self._library_layout, game_data.get("name", ""), self.novel_of(app_id), row_sign(word), installed
        return (
            view,
            self._library_layout,
            game_data.get("name", ""),
            self.novel_of(app_id),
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
            info = self._get_game_status_info(app_id, game_data) if game_data is not None else None
            if game_data is not None and info is not None and signature == self._card_signature(view, app_id, game_data, info):
                entry["game_data"] = game_data  # a scan makes new records
                marks = cover_marks(self._library_layout, info) if view == "poster" else {}
                cover = self.cover_manager.get_cover_image(
                    app_id, title=game_data.get("name", ""), size=entry["banner_size"], **marks
                )
                if entry["banner_label"].cget("image") is not cover:
                    entry["banner_label"].configure(image=cover)
            else:
                del pool[app_id]
                try:
                    entry["card"].destroy()
                except Exception:
                    logger.debug("Could not destroy a library card", exc_info=True)
        self._banner_widgets.clear()
        for app_id, (_sig, entry) in pool.items():
            name = (entry.get("game_data") or {}).get("name", "")
            self._banner_widgets.setdefault(app_id, []).append((entry["banner_label"], name, entry["banner_size"]))

    def _pooled_card(self, app_id: str, game_data: LibraryGame, create) -> tuple:
        """Returns (entry, reused). New cards come from ``create`` and join the pool."""
        pool = self.__dict__.setdefault("_card_pool", {})
        key = str(app_id)
        found = pool.get(key)
        if found is not None:
            return found[1], True
        info = self._get_game_status_info(app_id, game_data)
        entry = create()
        pool[key] = (self._card_signature(self._pending_card_view, key, game_data, info), entry)
        return entry, False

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

    def _show_first_scene(self) -> None:
        """At the start the stage does not wait for the last card: until it has a game it is empty."""
        if self.stage.shown and self.stage.scene is None:
            self._apply_focus_visuals()
            self._prev_focused_card_idx = None  # the cards still to come are painted at the end

    def _library_is_drawn(self) -> bool:
        """Whether everything in view is there: the stage with its game, and the cards down to the lower edge."""
        if self.empty_page.shown:
            return self.empty_page.is_drawn()
        if self._active_render_job is None:
            return True
        if self.stage.shown and self.stage.scene is None:
            return False
        height = self.scrollable_games._parent_canvas.winfo_height()
        return any(entry["card"].winfo_y() >= height for entry in self._card_entries)  # one made just now is at 0

    def _rendered(self) -> None:
        """The last card is there."""
        self._active_render_job = None
        self._update_scroll_region()
        place, self._place_after_render = self._place_after_render, None
        if place is not None:
            self.scrollable_games._parent_canvas.yview_moveto(place)
        self._apply_focus_visuals()

    def _render_poster_view(self, games_dict: Dict[str, LibraryGame]):
        """Batch-renders a responsive poster grid."""
        layout = self._library_layout
        col_count = self._poster_col_count = layout.columns
        self.scrollable_games.grid(padx=(layout.margin - RING_SPACE, 0), pady=(3, 0))
        self.scrollable_games.grid_columnconfigure(0, weight=0)

        items = list(games_dict.items())

        def render_batch(start_idx):
            pause_at = time.monotonic() + _BATCH_S
            for idx in range(start_idx, len(items)):
                app_id, game_data = items[idx]
                # Cards that are kept take almost no time, and without a pause the list stays at its place.
                is_new = str(app_id) not in self._card_pool
                if is_new and idx >= max(start_idx + 1, _FIRST_BATCH) and time.monotonic() > pause_at:
                    self._active_render_job = self.after(_BETWEEN_BATCHES_MS, lambda: render_batch(idx))
                    self._show_first_scene()
                    return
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
                        layout=layout,
                        name=self._name_on_cover(app_id, game_data),
                        row_idx=idx // col_count,
                        col_idx=idx % col_count,
                        ground=self.stage.ground if layout.staged else COLOR_CANVAS,
                        on_point=self._point_at if layout.staged else None,
                    ),
                )
                if reused:
                    entry["card"].grid(row=idx // col_count, column=idx % col_count)
                    if layout.staged:
                        self._paint_card_ground(entry, self.stage.ground)
                self._card_entries.append(entry)
                if not reused:
                    self._attach_mouse_wheel(entry["card"])
                    if entry.get("banner_label"):
                        self._banner_widgets.setdefault(str(app_id), []).append(
                            (entry["banner_label"], game_data.get("name", ""), entry["banner_size"])
                        )
            self._rendered()

        render_batch(0)

    def _render_list_view(self, games_dict: Dict[str, LibraryGame]):
        """Batch-renders the list, one row for each game."""
        layout = self._library_layout
        self._poster_col_count = 1
        self.scrollable_games.grid(padx=(layout.margin - ROW_INSET, 0), pady=(3, 0))
        self.scrollable_games.grid_columnconfigure(0, weight=1)
        items = list(games_dict.items())

        def render_batch(start_idx):
            pause_at = time.monotonic() + _BATCH_S
            for row_idx in range(start_idx, len(items)):
                app_id, game_data = items[row_idx]
                # Cards that are kept take almost no time, and without a pause the list stays at its place.
                is_new = str(app_id) not in self._card_pool
                if is_new and row_idx >= max(start_idx + 1, _FIRST_BATCH) and time.monotonic() > pause_at:
                    self._active_render_job = self.after(_BETWEEN_BATCHES_MS, lambda: render_batch(row_idx))
                    self._show_first_scene()
                    return
                entry, reused = self._pooled_card(
                    app_id,
                    game_data,
                    lambda: create_list_row(
                        self.scrollable_games,
                        app_id,
                        game_data,
                        self._get_game_status_info(app_id, game_data),
                        self.cover_manager,
                        on_select=self.press_card,
                        layout=layout,
                        name=self._name_in_list(app_id, game_data),
                        row_idx=row_idx,
                        ground=self.stage.ground,
                        on_point=self._point_at,
                    ),
                )
                if reused:
                    entry["card"].grid(row=row_idx, column=0)
                    self._paint_card_ground(entry, self.stage.ground)
                self._card_entries.append(entry)
                if not reused:
                    self._attach_mouse_wheel(entry["card"])
                    self._banner_widgets.setdefault(str(app_id), []).append(
                        (entry["banner_label"], game_data.get("name", ""), entry["banner_size"])
                    )
            self._rendered()

        render_batch(0)

    # ------------------------------------------------------------ the stage

    def _show_stage(self, above: bool, list_width: int = 0) -> None:
        """Above the covers, or beside a list of this width."""
        shown = above or list_width > 0
        if (shown, list_width) != (self.stage.shown, self.stage.beside):
            self.stage.set_shown(shown, list_width)
        self._paint_ground(self.stage.ground if shown else COLOR_CANVAS)

    def _paint_ground(self, color: str, settled: bool = True) -> None:
        """The colour around the covers comes from the picture on the stage.

        While it still changes (not ``settled``), only the cards in view follow: there can be hundreds.
        """
        if self.scrollable_games.cget("fg_color") != color:
            self.library_host.configure(fg_color=color)
            self.scrollable_games.configure(fg_color=color)
        for entry in self._card_entries if settled else self._entries_in_view():
            self._paint_card_ground(entry, color)

    def _entries_in_view(self) -> List[Dict[str, Any]]:
        canvas = self.scrollable_games._parent_canvas
        top = canvas.canvasy(0)
        lower_end = top + canvas.winfo_height()
        places = ((entry, entry["card"].winfo_y()) for entry in self._card_entries)
        return [entry for entry, y in places if y < lower_end and y + entry["card"].winfo_height() > top]

    @staticmethod
    def _paint_card_ground(entry: Dict[str, Any], color: str) -> None:
        if entry.get("ground", color) != color:
            entry["ground"] = color
            entry["card"].configure(fg_color=color)
            if entry["ring"] is not entry["card"]:
                entry["ring"].configure(fg_color=color)

    def _follow_on_stage(self) -> None:
        if self.stage.shown:
            self.stage.follow(self._scene)

    def _selected_entry(self) -> Optional[Dict[str, Any]]:
        index = self._focused_card_idx
        return self._card_entries[index] if 0 <= index < len(self._card_entries) else None

    def _scene(self) -> Optional[Scene]:
        """What the stage says about the selected game. None while its card is still to come."""
        entry = self._selected_entry()
        if entry is None:
            return None
        app_id, game_data = str(entry["app_id"]), entry["game_data"]
        info = self._get_game_status_info(app_id, game_data)
        word = info.get("status_word") or status_word(info)
        vn_info = info.get("vn_info") or {}
        novel = self.vndb_scanner.stored_details(str(vn_info["vn_id"])) if vn_info.get("vn_id") else {}
        ink, says, line = ink_of(strip_colors(word)), strip_text(word), status_lines(info)[0]
        if self._patch_run is not None and self._patch_run.app_id == app_id:
            ink, says, line = ink_of(STRIP_READY), "Patching", "The page of the game shows how far it is."
        elif word == "Ready":
            if not info.get("is_installed", True):
                line = status_lines(info)[1]
        elif self._asks_about_patch(app_id, word):
            ink, says, line = ink_of(STRIP_NOTICE), "Is this your patch?", "A patch may be for this game."
        made = includes(game_data.get("addons")) or facts(novel or vn_info, info, on_vndb=False)
        parts = self.novel_of(app_id)
        if parts is not None:
            made = f"{parts.name_of(app_id)}. One of {len(parts.parts)} games."
        return Scene(app_id, self._name_on_cover(app_id, game_data), made, ink, says, line, self._next_step(app_id, game_data))

    def _asks_about_patch(self, app_id: str, word: str) -> bool:
        return word not in ("Ready", "Patched") and any(asked["answer"] is None for asked in self.repo.questions_for(app_id))

    def _next_step(self, app_id: str, game_data: LibraryGame) -> str:
        """What the button on the stage does for this game, and X. ``OPEN`` when its page has to say more first."""
        if hidden_games.is_hidden(self, app_id):
            return SHOW_AGAIN
        info = self._get_game_status_info(app_id, game_data)
        word, installed = info.get("status_word") or status_word(info), info.get("is_installed", True)
        if self._patch_run is not None and self._patch_run.app_id == app_id:
            return OPEN
        if word == "Ready":
            return APPLY if installed else OPEN
        if self._asks_about_patch(app_id, word):
            return OPEN
        if word == "Missing" and vndb_url(info):
            return GET_PATCH
        return PLAY if installed and steam_game_id(app_id, game_data) else OPEN

    def _hinted_step(self) -> Optional[str]:
        """What X does for the selected game. None when it does the same as A, or no game is selected."""
        entry = self._selected_entry()
        step = self._next_step(str(entry["app_id"]), entry["game_data"]) if entry is not None else OPEN
        return step if step != OPEN else None

    def _stage_picture_of(self, app_id: str, title: str, size: Tuple[int, int]) -> Tuple[Any, Callable[[], Any]]:
        state = self.cover_manager.banner_state(app_id)
        return state, partial(self.cover_manager.banner_picture, app_id, title=title, size=size)

    def _press_stage(self, app_id: str) -> None:
        """The button on the stage. It is for the game the stage shows, also when the focus has just moved on."""
        scene = self.stage.scene
        game_data = self._all_supported_games.get(app_id)
        if scene is None or game_data is None:
            return
        self._run_card_primary(app_id, game_data, scene.button)

    def _point_at(self, app_id: str) -> None:
        """The mouse moves over a card. It is selected when the pointer stays: on the way to the button it is not."""
        if app_id == self._pointed_at:
            return
        self._pointed_at = app_id
        if self._point_job is not None:
            self.after_cancel(self._point_job)
        self._point_job = self.after(_POINT_MS, self._select_pointed)

    def _select_pointed(self) -> None:
        self._point_job, app_id, self._pointed_at = None, self._pointed_at, ""
        if self._visible_view() != "LIBRARY" or self._modal_controller_stack or self._search_has_keyboard():
            return
        entry = self._selected_entry()
        if self._focused_zone == "LIBRARY" and entry is not None and str(entry["app_id"]) == app_id:
            return
        self._focus_card_of(app_id)
        self._focused_zone = "LIBRARY"
        self._apply_focus_visuals()

    def _run_card_primary(self, app_id: str, game_data: LibraryGame, step: str = "") -> None:
        """X on a card, or the button on the stage, which says what it does (``step``).

        A patch never runs straight from the card: the game page opens with a confirm.
        """
        step = step or self._next_step(app_id, game_data)
        if step == APPLY:
            if game_action_blocked(self):
                return
            page = self.open_game_detail(app_id, game_data)
            if page is not None:
                page.confirm_primary()
        elif step == GET_PATCH:
            url = vndb_url(self._get_game_status_info(app_id, game_data))
            if url:
                open_link(self, url)
        elif step == SHOW_AGAIN:
            hidden_games.show_again(self, app_id, game_data)
        elif step == PLAY:
            self.run_play(app_id, game_data)
        else:
            self.press_card(app_id, game_data)
