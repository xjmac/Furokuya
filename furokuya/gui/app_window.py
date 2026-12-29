"""
Main application window shell and service lifecycle coordinator for Furokuya.
"""

import copy
import logging
import queue
import sys
import threading
from functools import partial
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, TYPE_CHECKING, Tuple, cast
from PIL import Image, ImageTk

from ..types import BACKUP_FULL, BACKUP_LIGHT, GameData, LibraryGame, LibraryStatusInfo, PatchData, Progress, VNInfo

if TYPE_CHECKING:
    import customtkinter as ctk
else:
    try:
        import customtkinter as ctk
    except ImportError:
        class _FallbackCTk:
            def __init__(self, *args, **kwargs):
                raise RuntimeError("customtkinter is required to instantiate FurokuyaApp GUI")
        ctk = type("ctk", (), {"CTk": _FallbackCTk})

from .. import backup_choice, steam_guard
from ..config_manager import ConfigManager
from ..controller_manager import (
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_RIGHT,
    ACTION_SCROLL_DOWN,
    ACTION_SCROLL_UP,
    ACTION_UP,
    GamepadControllerManager,
)
from ..cover_art_manager import DOWNLOAD_POOL_SIZE, CoverArtManager
from ..ipc_service import BUILD_MISMATCH_ERROR_CODE, FurokuyaService
from ..non_steam_manager import NonSteamManager
from ..novel_parts import Novel, fold_addons
from ..scan_status import ScanStatus
from ..steam_scanner import SteamScanner
from ..steamgriddb_client import SteamGridDBClient
from ..steamos_helper import SteamOSHelper
from ..swap_recovery import game_folder_exists
from ..version import APP_NAME

from .constants import (
    COLOR_BG_BLACK,
    COLOR_TEXT_WHITE,
    MIN_WIDTH_DEFAULT,
    MIN_HEIGHT_DEFAULT,
    MIN_WIDTH_COMPACT,
    MIN_HEIGHT_COMPACT,
    STEAM_DECK_GEOMETRY,
    COMPACT_GEOMETRY,
    DEFAULT_GEOMETRY,
    FILTER_ORDER,
    SORT_ORDER,
)
from . import closing, connection_question, dialogs, jobs, look, opening, outside_changes, patch_question, updates, vndb_list
from .action_state import (
    BUSY_MESSAGE,
    LAUNCHING_MESSAGE,
    RESCAN_BUSY_MESSAGE,
    SCAN_QUEUED_MESSAGE,
    game_action_blocked,
    show_busy,
    steam_validate_started,
)
from .dialogs import open_overlays
from .icons import icon
from .outcomes import handle_refusal, show_notes
from .library_layout import LibraryLayout, is_compact
from .library_tabs import LibraryTabs
from .clear_button import ClearButton, ClearMenu
from .parts import ButtonHints, NoticeStrip, StatusLine
from .theme import (
    COLOR_ELEVATION_2,
    COLOR_ERROR,
    COLOR_HINT_BAR,
    COLOR_PRIMARY,
    COLOR_SUCCESS,
    COLOR_TEXT_MUTED,
    COLOR_WARNING,
    MIN_TOUCH_TARGET,
)
from .patch_run import PatchRun
from .views.game_detail_view import GamePage
from .views.poster_card import cover_marks
from .game_card import GameCardMixin
from .games_tab import GamesTabMixin
from ..exceptions import SteamLiveError
from .add_page import add_game
from .found_games import FoundGamesPage
from .artwork_page import ArtworkPage
from .navigation import NavigationMixin
from .settings_page import SettingsPage
from .settings_tab import SettingsTabMixin
from .status import status_word
from .steam_gate import (
    finish_steam_change,
    gate_steam_write,
    pending_handlers,
    queued_message,
    rescan_if_applied,
    show_steam_failures,
    steam_can_change,
    write_in_order,
)

logger = logging.getLogger(__name__)

# From this window width on, Settings sits beside what it was opened from.
_COUNTS_FROM = (880, 1000)  # in a narrower window the filters go without their numbers. The second: with "Hidden"

CONFIG_NOT_SAVED_NOTE = " Furokuya's settings could not be saved; see ~/.local/share/furokuya/furokuya.log."


def _show_luna_notes(app: Any, notes: Any) -> None:
    """Where LunaTranslator settings are that an interrupted update or removal left."""
    if notes:
        closing.keep_open(app)
        dialogs.notify(app, "LunaTranslator", "\n\n".join(str(note) for note in notes))


def _luna_scratch(config: Dict[str, Any]) -> Dict[str, Any]:
    """Copy of the ``luna`` record a worker thread may change instead of the live config."""
    return {"luna": copy.deepcopy(config["luna"])} if "luna" in config else {}


def _commit_luna_record(config_manager: Any, scratch: Dict[str, Any]) -> bool:
    """Main thread: copy a worker's ``luna`` record into the live config and save it."""
    if "luna" in scratch:
        return bool(config_manager.update_and_save({"luna": scratch["luna"]}))
    return bool(config_manager.update_and_save({}, remove=("luna",)))


class FurokuyaApp(
    ctk.CTk,
    NavigationMixin,
    GamesTabMixin,
    SettingsTabMixin,
    GameCardMixin,
):
    """
    Primary desktop & Steam Deck GUI window for Furokuya.
    Orchestrates scan workers, controller navigation, tab views, and modal dialogs.
    """

    def __init__(self):
        look.set_defaults()
        super().__init__(className="Furokuya")
        look.use_font(self)

        self.title(f"{APP_NAME} - Steam Deck & Linux Native")
        self.protocol("WM_DELETE_WINDOW", lambda: None)  # what closing needs is not there yet
        self._setup_window_icon()

        # Screen-aware responsive geometry (optimized for Steam Deck 1280x800 and handhelds)
        try:
            screen_w = self.winfo_screenwidth()
            screen_h = self.winfo_screenheight()
        except Exception:
            screen_w, screen_h = 1280, 800

        if SteamOSHelper.is_game_mode():
            self.geometry(STEAM_DECK_GEOMETRY)
            self.minsize(MIN_WIDTH_DEFAULT, MIN_HEIGHT_DEFAULT)
            self._min_width = MIN_WIDTH_DEFAULT
            self._min_height = MIN_HEIGHT_DEFAULT
        elif screen_h <= 800 or screen_w <= 1280:
            self.geometry(COMPACT_GEOMETRY)
            self.minsize(MIN_WIDTH_COMPACT, MIN_HEIGHT_COMPACT)
            self._min_width = MIN_WIDTH_COMPACT
            self._min_height = MIN_HEIGHT_COMPACT
        else:
            self.geometry(DEFAULT_GEOMETRY)
            self.minsize(MIN_WIDTH_DEFAULT, MIN_HEIGHT_DEFAULT)
            self._min_width = MIN_WIDTH_DEFAULT
            self._min_height = MIN_HEIGHT_DEFAULT

        # OLED Pitch Black Window Background
        self.configure(fg_color=COLOR_BG_BLACK)
        self.opening = opening.OpeningScreen(self)
        self.opening.paint_now()

        # Initialize Core Systems
        self.config_manager = ConfigManager()
        self.service = FurokuyaService(config_manager=self.config_manager)
        self._mutation_in_flight = False
        self._job: Optional[jobs.Job] = None
        self._job_text = ""
        self._game_starting = False
        self._close_requested = False
        self._destroyed = False
        # Set after a game action succeeds until the rescan that follows it lands,
        # so the old page cannot start a second action on stale state.
        self._rescan_pending = False
        self._scan_running = False
        # Every scan or status refresh gets a number. One that began before the
        # last change (below the floor) neither unblocks actions nor ends its message.
        self._scan_generation = 0
        self._rescan_floor = 0
        self._cover_cancel: Optional[threading.Event] = None
        self._action_app_id: Optional[str] = None
        self._scan_requested = False
        self._scan_requested_manual = False
        self._settings_save_error: Optional[str] = None
        self.updates = updates.Updates(self)
        self.steam_connection = connection_question.SteamConnection(self)
        self.vndb_list = vndb_list.VndbList(self)
        self.after_closing: Optional[Callable[[], None]] = None  # what the program does when the window is gone
        self._settings_page: Optional[SettingsPage] = None
        self._art_settings_changed = False
        self._pending_success_message: Optional[Tuple[str, str]] = None
        self.steam_scanner = self.service.steam_scanner
        self.repo = self.service.repo
        self.cover_manager = CoverArtManager(art_settings=lambda: self.config_manager.config)
        self.vndb_scanner = self.service.vndb_scanner
        self.steamgriddb_client = SteamGridDBClient(
            api_key=self.config_manager.config.get("steamgriddb_api_key", "")
        )
        self.cover_manager.steamgriddb_client = self.steamgriddb_client
        self.non_steam_manager = NonSteamManager(
            steam_root=self.steam_scanner.get_steam_root(),
            vndb_scanner=self.vndb_scanner,
            cover_manager=self.cover_manager,
            config_manager=self.config_manager,
        )

        # UI State Variables
        self._status_stamps: Dict[str, outside_changes.Stamp] = {}
        self._all_supported_games: Dict[str, LibraryGame] = {}
        self._banner_widgets: Dict[str, list] = {}
        self.search_var = ctk.StringVar(value="")
        self.filter_var = ctk.StringVar(value="all")
        self.sort_var = ctk.StringVar(value=self._saved_sort())
        self.view_var = ctk.StringVar(value="Posters")
        self._search_debounce_job: Optional[str] = None
        self._active_render_job: Optional[str] = None

        # Controller & Spatial Focus State
        self._card_entries: list = []
        self._modal_controller_stack: list = []
        self._focused_zone = "LIBRARY"
        self._focused_card_idx = 0
        # Card focus follows the game, not the slot, across list rebuilds.
        self._focused_app_id: Optional[str] = None
        self._card_order: list = []
        self._novels: Dict[str, Novel] = {}  # those that are several games, by the app id of each
        self._cover_of: Dict[str, str] = {}  # part of a novel -> the part its cover opens
        self._chosen_parts: Dict[str, str] = {}  # the same, for the part opened last
        self._focused_header_idx = 0
        self._focused_tab_idx = 0
        self._focused_notice_idx = 0
        self._focused_first_run_idx = 1  # "Choose folder"
        self._focused_empty_idx = 0  # of the buttons where there are no games
        self._filter_counts: Dict[str, int] = {}
        self._hidden_filter_shown = False
        self._counts_fit = True
        self._library_bar_shown = True
        self._window_left_in_search = False
        self._game_page: Optional[GamePage] = None
        self._patch_run: Optional[PatchRun] = None
        self._patch_result: Optional[PatchRun] = None  # the last one, while the page it was followed on is open
        self._selected_app_id: Optional[str] = None
        self._selected_game: Optional[LibraryGame] = None
        self._selected_status: Optional[LibraryStatusInfo] = None
        self._library_scroll: Optional[Tuple[float, float]] = None
        self._scroll_to_focus = False
        self._empty_folder = False

        # Trace search input with debounce
        self._search_trace = self.search_var.trace_add("write", self._on_search_changed)

        # Thread-safe GUI Queue
        self._gui_queue = queue.Queue()
        self.after(50, self._process_gui_queue)

        self.grid_rowconfigure(2, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self._build_shell()
        self._remember_protontricks()
        self._setup_games_tab()
        self.opening.stay_on_top()
        self._sync_layout()
        self.opening.step(opening.WINDOW_BUILT)
        self.protocol("WM_DELETE_WINDOW", lambda: closing.request_close(self))
        self.bind("<Configure>", self._on_root_configure, add="+")

        # Bind controller navigation & keyboard shortcuts
        self._bind_controller_and_keyboard_events()
        self._bind_window_focus_tracking()

        # Start Background Gamepad Controller Listener. Pad actions only act
        # while a Furokuya window has focus (_handle_pad_action).
        try:
            self.controller_manager = GamepadControllerManager(
                action_callback=lambda act: self.run_on_main_thread(self._handle_pad_action, act),
                connection_callback=lambda connected: self.run_on_main_thread(self._pad_came_or_went, connected),
            )
            self.controller_manager.start()
        except Exception as e:
            logger.warning(f"Could not initialize GamepadControllerManager: {e}")
            self.controller_manager = None

        # Initial Scan & SteamOS Game Mode Window Focus
        self.after(200, self.refresh_data)
        self.after(500, self._ensure_game_mode_focus)
        # Match the pads to the real focus once the window has had its chance to get it.
        self.after(900, self._schedule_pad_focus_sync)
        self.after(800, self._apply_pending_steam_changes)
        outside_changes.start(self)
        self.updates.start()
        if getattr(self.config_manager, "load_warning", None):
            self.after(300, self._show_config_load_warning)

    def _show_config_load_warning(self):
        """Tell the user their settings file was damaged and what was loaded instead."""
        warning = getattr(self.config_manager, "load_warning", None)
        if not warning:
            return
        self.config_banner.say("Settings file was damaged. " + warning, ("Dismiss", self._dismiss_config_warning))
        self.config_banner.grid(row=1, column=0, sticky="ew")
        self._notices_changed()

    def _dismiss_config_warning(self):
        """Hide the banner and forget the warning (it returns only after a new quarantine)."""
        dismiss = getattr(self.config_manager, "dismiss_load_warning", None)
        if callable(dismiss):
            dismiss()
        else:
            self.config_manager.load_warning = None
        self.config_banner.grid_remove()
        self._notices_changed()

    def _setup_window_icon(self):
        """Sets high-resolution window titlebar and taskbar icon for Linux/Steam Deck."""
        try:
            candidates = [
                Path(__file__).parent.parent / "assets" / "app_icon.png",
                Path(__file__).parent / "assets" / "app_icon.png",
                Path.home() / ".local/share/furokuya/assets/app_icon.png",
                Path(__file__).parent.parent / "assets" / "steam_icon.jpg",
            ]
            for icon_path in candidates:
                if icon_path.exists():
                    pil_img = Image.open(icon_path).resize((64, 64), Image.Resampling.LANCZOS)
                    self._window_icon = ImageTk.PhotoImage(pil_img)
                    self.iconphoto(True, self._window_icon)
                    break
        except Exception as e:
            logger.debug(f"Failed to set window icon: {e}")

    def _build_shell(self):
        """The bar at the top, the library, the game page, Settings, and the lines at the bottom."""
        self._build_header()
        self._build_search_row()

        self.body = ctk.CTkFrame(self, fg_color=COLOR_BG_BLACK, corner_radius=0)
        self.body.grid(row=2, column=0, sticky="nsew")
        self.body.grid_rowconfigure(0, weight=1)
        self.body.grid_columnconfigure(0, weight=1)

        self.library_host = ctk.CTkFrame(self.body, fg_color=COLOR_BG_BLACK, corner_radius=0)
        self.library_host.grid(row=0, column=0, sticky="nsew")
        self.detail_host = ctk.CTkFrame(self.body, fg_color=COLOR_BG_BLACK, corner_radius=0)
        self.settings_host = ctk.CTkFrame(self, fg_color=COLOR_BG_BLACK, corner_radius=0)
        for host in (self.detail_host, self.settings_host):
            host.pack_propagate(False)  # the page gets the size of the window, not the other way round

        self._build_footer()
        self.opening.stay_on_top()
        self._fit_header()

    def _build_header(self):
        """The filters on the left, everything else that acts on the whole library on the right."""
        self.header = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)
        self.header.grid(row=0, column=0, sticky="ew")
        self.opening.stay_on_top()  # some widgets have what is waiting drawn at once while they are made
        self.header.grid_columnconfigure(1, weight=1)
        self._filter_frame = ctk.CTkFrame(self.header, fg_color="transparent")
        self._filter_frame.grid(row=1, column=0, sticky="w")
        self.library_tabs = LibraryTabs(self, self.header)  # row 0, for separate libraries
        self._chip_buttons = [
            ClearButton(self._filter_frame, height=MIN_TOUCH_TARGET, command=partial(self._select_filter, fid))
            for fid in FILTER_ORDER
        ]

        actions = self._header_actions = ctk.CTkFrame(self.header, fg_color="transparent")
        actions.grid(row=1, column=2, sticky="e")

        def _button(name: str, command: Callable[[], Any]) -> ClearButton:
            return ClearButton(
                actions, text="", image=icon(name), height=MIN_TOUCH_TARGET, width=MIN_TOUCH_TARGET, command=command
            )

        self.btn_search = _button("search", self._focus_search)
        self._sort_frame = ClearMenu(actions, fg_color=COLOR_ELEVATION_2, corner_radius=4)
        self.opt_sort = ctk.CTkOptionMenu(
            self._sort_frame,
            values=SORT_ORDER,
            variable=self.sort_var,
            command=self._select_sort,
            width=128,
            height=MIN_TOUCH_TARGET - 6,
            corner_radius=4,
        )
        self.opt_sort.pack(padx=3, pady=3)  # the focus ring is on the frame
        self._sort_frame.follow(self.opt_sort, self.sort_var)
        self.btn_view = _button("list", self._switch_view)
        self.btn_refresh = _button("scan", self.manual_scan)
        self.btn_add_non_steam = _button("plus", self.open_add_game)
        self.btn_settings = _button("sliders", self._open_settings)

    def _build_search_row(self):
        """The search box has a row of its own below the bar, while it is used."""
        self.search_row = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)
        self.search_row.grid_columnconfigure(0, weight=1)
        self._search_frame = ctk.CTkFrame(
            self.search_row, fg_color=COLOR_ELEVATION_2, border_width=0, corner_radius=4, height=MIN_TOUCH_TARGET
        )
        self._search_frame.grid(row=0, column=0, sticky="ew")
        self._search_frame.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(self._search_frame, text="", image=icon("search")).grid(row=0, column=0, padx=(12, 4), pady=6)
        self.entry_search = ctk.CTkEntry(
            self._search_frame,
            textvariable=self.search_var,
            fg_color="transparent",
            border_width=0,
            text_color=COLOR_TEXT_WHITE,
            font=ctk.CTkFont(size=16),
            height=36,
        )
        self.entry_search.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=4)
        # CTkEntry shows no placeholder_text while it has a textvariable.
        self._search_hint = ctk.CTkLabel(
            self._search_frame, text="Search titles", text_color=COLOR_TEXT_MUTED, font=ctk.CTkFont(size=16), height=28
        )
        self._search_hint.bind("<Button-1>", self._on_search_hint_clicked)
        self._show_search_hint()
        self.entry_search.bind("<FocusIn>", self._on_search_focused)
        self.entry_search.bind("<FocusOut>", self._on_search_unfocused)
        # A tap opens the keyboard also when the box has the focus already.
        self.entry_search.bind("<Button-1>", self._on_search_focused)
        self.btn_close_search = ClearButton(
            self.search_row,
            text="",
            image=icon("close"),
            width=MIN_TOUCH_TARGET,
            height=MIN_TOUCH_TARGET,
            command=self._end_search,
        )
        self.btn_close_search.grid(row=0, column=1, padx=(8, 0))

    def _build_footer(self):
        """Notices, the line that moves while Furokuya works, and the bar with the button hints and the status."""
        self.notices = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0, height=0)
        self.notices.grid_columnconfigure(0, weight=1)
        self.status_strip = NoticeStrip(self.notices)
        # For a damaged settings file. Hidden until needed.
        self.config_banner = NoticeStrip(self.notices)
        self.lbl_config_warning = self.config_banner.label
        self.btn_dismiss_config_warning = self.config_banner.button
        self.update_banner = NoticeStrip(self.notices)
        self.vndb_banner = NoticeStrip(self.notices)

        self.progress_bar = ctk.CTkProgressBar(
            self,
            height=4,
            corner_radius=0,
            border_width=0,
            fg_color=COLOR_HINT_BAR,
            progress_color=COLOR_PRIMARY,
        )
        self.progress_bar.grid(row=4, column=0, sticky="ew")
        self._stop_progress(scan=True)

        self.hint_bar = ctk.CTkFrame(self, fg_color=COLOR_HINT_BAR, height=40, corner_radius=0)
        self.hint_bar.grid(row=5, column=0, sticky="ew")
        self.hint_bar.grid_propagate(False)
        self.hint_bar.grid_columnconfigure(1, weight=1)
        self.hint_bar.grid_rowconfigure(0, weight=1)
        self.lbl_prompt_hints = ButtonHints(self.hint_bar, self.held)
        self.lbl_prompt_hints.grid(row=0, column=0, padx=(24, 0))
        self.lbl_status = StatusLine(
            self.hint_bar,
            self.status_strip,
            room=self._status_room,
            busy=lambda: jobs.busy(self) or bool(getattr(self, "_scan_running", False)),
            action=self._problem_action,
            on_strip=self._show_status_strip,
        )
        self.lbl_status.grid(row=0, column=1, sticky="e", padx=24)
        self.hint_bar.bind("<Configure>", lambda _event: self.lbl_status.show(), add="+")

    def _status_room(self) -> float:
        """The width left for the status beside the hints."""
        bar = self.hint_bar
        hints = self.lbl_prompt_hints.winfo_reqwidth() + 32 if self.lbl_prompt_hints.grid_info() else 0
        width = bar.winfo_width() if bar.winfo_width() > 1 else self.winfo_width()
        return (width - hints) / bar._get_widget_scaling() - 56

    def _problem_action(self, text: str) -> Optional[Tuple[str, Callable[[], Any]]]:
        """The button beside a problem: Settings for one that is put right there."""
        status = getattr(self.repo, "scan_status", None)
        if self._settings_page is not None:
            return None
        unreadable = isinstance(status, ScanStatus) and status.failed and text.startswith(status.message)
        if unreadable or text == self._settings_save_error:
            return "Open Settings", self._open_settings
        return None

    def _show_status_strip(self, shown: bool) -> None:
        if shown == bool(self.status_strip.grid_info()):
            return
        if shown:
            self.status_strip.grid(row=0, column=0, sticky="ew")
        else:
            self.status_strip.grid_remove()
        self._notices_changed()

    def _notices_changed(self) -> None:
        """A notice came or went. The focus does not stay on one that is gone."""
        if any(strip.grid_info() for strip in (self.status_strip, self.config_banner, self.update_banner, self.vndb_banner)):
            self.notices.grid(row=3, column=0, sticky="ew")
        else:
            self.notices.grid_remove()
        controls = self._notice_controls()
        self._focused_notice_idx = max(0, min(self._focused_notice_idx, len(controls) - 1))
        if self._focused_zone == "NOTICE":
            if not controls:
                self._focused_zone = "LIBRARY"
            self._apply_focus_visuals()

    def _fit_header(self):
        """Words beside the icons where the bar has room for them, and no numbers in a very narrow one."""
        width = self.winfo_width() / self.header._get_widget_scaling()
        compact = is_compact(width)
        shape = (compact, width >= _COUNTS_FROM[self._hidden_filter_shown])
        if shape == getattr(self, "_header_shape", None):
            return
        self._header_shape = shape
        self._counts_fit = shape[1]
        margin, size, gap = (24, 15, 6 if self._counts_fit else 4) if compact else (32, 16, 8)
        self.header.grid(pady=(8, 8) if compact else (14, 11))
        self.header.grid_configure(padx=margin)
        for button in self._chip_buttons:
            button.configure(font=ctk.CTkFont(size=size, weight="bold"))
        self._place_filters()
        for widget in (
            self.btn_search, self._sort_frame, self.btn_view, self.btn_refresh, self.btn_add_non_steam, self.btn_settings,
        ):
            widget.pack(side="left", padx=(gap, 0))
        self.opt_sort.configure(font=ctk.CTkFont(size=size, weight="bold"), width=128 if self._counts_fit else 112)
        for button, text in ((self.btn_search, "Search"), (self.btn_refresh, "Scan"), (self.btn_add_non_steam, "Add")):
            font = ctk.CTkFont(size=size, weight="bold")
            wide = MIN_TOUCH_TARGET if compact else look.text_width(font, text) + 56
            button.configure(text="" if compact else text, font=font, width=wide)
        for button in self._chip_buttons:
            button.configure(text="")  # another font: its width is measured again
        self._label_filters()
        self.library_tabs.fit(compact)
        self.library_tabs.refresh(self._without_hidden, self._all_supported_games)
        self.lbl_status.grid(padx=margin)
        for strip in (self.status_strip, self.config_banner, self.update_banner, self.vndb_banner):
            strip.set_margin(margin)
        self._sync_hint_bar()

    def _sync_hint_bar(self):
        """The button hints, with the names on what the user holds now."""
        self.lbl_prompt_hints.grid(padx=(24 if self._header_shape[0] else 32, 0))
        self.lbl_prompt_hints.rename()
        self.lbl_status.show()
        for overlay in open_overlays(self):
            overlay.sync_hints()

    def _on_root_configure(self, event):
        if event.widget is not self:
            return
        self._fit_header()

    def _sync_layout(self):
        """Shows the library, the page of a game, or Settings over either of them."""
        show_detail, show_settings = self._game_page is not None, self._settings_page is not None
        self._library_bar_shown = not (show_detail or show_settings or self._empty_folder)
        if self._library_bar_shown:
            self.header.grid()
        else:
            self.header.grid_remove()
        self._show_search_row()
        if show_detail:
            self.library_host.grid_remove()
            self.detail_host.grid(row=0, column=0, sticky="nsew")
        else:
            self.detail_host.grid_remove()
            self.library_host.grid(row=0, column=0, sticky="nsew")
        if show_settings:
            # Everything but the notices, the status line and the hints.
            self.settings_host.grid(row=0, column=0, rowspan=3, sticky="nsew")
            self.settings_host.lift()
        else:
            self.settings_host.grid_forget()
        # An open dialog stays above the Settings page lifted just now.
        dialogs.raise_open(self)
        self._sync_hint_bar()

    def _folder_missing(self) -> bool:
        config = self.config_manager.config
        if config.get("mode", "local") == "smb":
            return False
        return not str(config.get("local_path", "")).strip()

    def _open_game_page(self, app_id: str, game_data: LibraryGame, status_info: LibraryStatusInfo):
        """Show the page of a game."""
        canvas = getattr(self.scrollable_games, "_parent_canvas", None)
        if canvas and self._game_page is None:
            self._library_scroll = canvas.yview()
        # Back leads to this card, also when it was opened with the mouse.
        self._focus_card_of(str(app_id))
        if self._selected_app_id != str(app_id):
            self._patch_result = None
        self._selected_app_id = str(app_id)
        self._selected_game = game_data
        self._selected_status = status_info
        self._mount_game_page()
        self._focused_zone = "DETAIL"
        self._leave_settings_page()
        self._sync_layout()
        self._apply_focus_visuals()
        return self._game_page

    def _mount_game_page(self):
        app_id = self._selected_app_id
        game_data = self._selected_game
        status_info = self._selected_status
        if app_id is None or game_data is None or status_info is None:
            return
        if self._game_page is not None:
            self._game_page.destroy()
            self._game_page = None
        page = GamePage(
            self.detail_host,
            app_id,
            game_data,
            status_info,
            on_back=self._close_game_page,
            host=self,
        )
        page.pack(fill="both", expand=True)
        self._game_page = page

    def _remount_game_page(self):
        """Build the open page again. While it asks something, that waits for the answer."""
        page = self._game_page
        if page is not None and page.confirming:
            page.refresh_due = True
        elif self._selected_app_id and self._selected_game is not None:
            view = page.view() if page is not None else None
            self._mount_game_page()
            if self._game_page is not None and view is not None:
                self._game_page.take_over(view)

    def _game_page_answered(self, page: GamePage) -> None:
        """The question of ``page`` was answered: now do what had to wait for it."""
        if self._game_page is not page:
            return
        if page.game_gone:
            self._close_game_page()
        else:
            self._remount_game_page()

    def _close_game_page(self):
        if self._game_page is not None:
            page = self._game_page
            self._game_page = None
            page.destroy()
        shown, self._selected_app_id = self._selected_app_id, None
        self._patch_result = None
        if self._settings_page is None:
            self._focused_zone = "LIBRARY"
        self._sync_layout()
        canvas = getattr(self.scrollable_games, "_parent_canvas", None)
        if canvas and self._library_scroll:
            try:
                canvas.yview_moveto(self._library_scroll[0])
            except Exception:
                pass
        if shown is not None and self._cover_of.get(shown, shown) != shown:
            # Another part of the novel was opened than its cover stands for. Now it is that one's.
            self._apply_filters_and_render(place=canvas.yview()[0] if canvas else None)
        self._apply_focus_visuals()

    def update_controller_prompts(self, active_zone: str = "LIBRARY"):
        """Updates the hint row for the focused zone."""
        if not hasattr(self, "lbl_prompt_hints") or not self.lbl_prompt_hints.winfo_exists():
            return
        page = self._game_page
        if self._settings_page is not None:
            hints = self._settings_page.hints()
        elif active_zone in ("DETAIL", "CONFIRM") and page is not None:
            hints = page.hints()
        elif active_zone in ("LIBRARIES", "HEADER"):
            press = "Settings" if self._focused_name(active_zone) == "settings" else "Select"
            hints = [("A", press), ("B", "Back"), ("Y", "Search"), ("L1 R1", "Filter")]
        elif active_zone == "NOTICE":
            controls = self._notice_controls()
            index = min(self._focused_notice_idx, len(controls) - 1)
            hints = [("A", controls[index].widget.cget("text") if controls else "Select"), ("B", "Back")]
        elif self._empty_folder:
            name = self._focused_name(active_zone)
            hints = [("A", {"choose folder": "Choose folder", "settings": "Settings"}.get(name, "Select"))]
        elif self.empty_page.shown:
            name = self._focused_name(active_zone)
            hints = [*([("A", name)] if name else []), ("Y", "Search"), ("L1 R1", "Filter"), ("Menu", "Scan")]
        else:
            step = self._hinted_step()
            quick = [("X", step)] if step is not None else []
            hints = [("A", "Open"), *quick, ("Y", "Search"), ("L1 R1", "Filter"), ("Menu", "Scan")]
        self.lbl_prompt_hints.show(hints)
        self.lbl_status.show()  # there may be more or less room beside them

    def destroy(self):
        """Tear the window down at once. The user's ways to close it go through ``closing.request_close``."""
        self._destroyed = True
        self._stop_cover_prefetch()
        try:
            if hasattr(self, "controller_manager") and self.controller_manager:
                self.controller_manager.stop()
        except Exception:
            pass
        self._cancel_scheduled_jobs()
        try:
            # This one would keep the whole window in memory: the box, its command and the window hold each other.
            self.search_var.trace_remove("write", self._search_trace)
        except Exception:
            logger.debug("Could not take back the search command", exc_info=True)
        super().destroy()
        try:
            import tkinter as tk
            if getattr(tk, "_default_root", None) is self:
                setattr(tk, "_default_root", None)
        except Exception:
            pass

    def _cancel_scheduled_jobs(self) -> None:
        """Take back everything that waits in ``after``. Tk would still try it without the window and print an error.

        Not with ``after_cancel``: that also deletes the command, and the widget that made it wants to do so itself.
        """
        try:
            for job in self.tk.splitlist(self.tk.call("after", "info")):
                self.tk.call("after", "cancel", job)
        except Exception:
            logger.debug("Could not cancel the scheduled jobs of the window", exc_info=True)

    def run_on_main_thread(self, func: Callable[..., Any], *args: Any, **kwargs: Any):
        """Thread-safe dispatch to execute a function on the main Tkinter thread."""
        if threading.current_thread() is threading.main_thread():
            try:
                func(*args, **kwargs)
            except Exception as e:
                logger.error(f"Error executing GUI action on main thread: {e}", exc_info=True)
        else:
            self._gui_queue.put((func, args, kwargs))

    _COALESCED_PAD_ACTIONS = frozenset((ACTION_UP, ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT, ACTION_SCROLL_UP, ACTION_SCROLL_DOWN))

    def _coalesce_pad_moves(self, pending: list) -> list:
        """Drops back-to-back repeats of the same pad move that piled up while Tk was busy.

        A held direction repeats about 14 times a second; when each step is slow
        (big library, slow CPU) the backlog would keep moving focus after release.
        """
        kept: list = []
        previous_move = None
        for item in pending:
            func, args, _kwargs = item
            move = None
            if func == self._handle_pad_action and args and args[0] in self._COALESCED_PAD_ACTIONS:
                move = args[0]
            if move is not None and move == previous_move:
                continue
            previous_move = move
            kept.append(item)
        return kept

    def _process_gui_queue(self):
        """Processes pending GUI actions dispatched from background worker threads."""
        try:
            pending = []
            while not self._gui_queue.empty():
                pending.append(self._gui_queue.get_nowait())
            for func, args, kwargs in self._coalesce_pad_moves(pending):
                if self._destroyed:
                    return  # a planned close was carried out
                try:
                    func(*args, **kwargs)
                except Exception as e:
                    logger.error(f"Error executing GUI action on main thread: {e}", exc_info=True)
        finally:
            if not self._destroyed:
                self.after(50, self._process_gui_queue)

    def manual_scan(self):
        """Scan started by the owner (Scan button or pad): retry an offline share or VNDB at once."""
        if jobs.closing(self):
            show_busy(self, jobs.CLOSING_MESSAGE)
            return
        self.refresh_data(manual=True)

    def refresh_data(self, manual: bool = False):
        """Scans Steam installations, updates patches from local/SMB, and populates the library.

        Automatic and background scans keep the offline window (a share or VNDB
        that failed a moment ago is skipped). ``manual`` ignores it.
        """
        if self._scan_running:
            # Single flight: remember that one more scan is wanted once this ends.
            self._scan_requested = True
            if manual:
                self._scan_requested_manual = True
                show_busy(self, SCAN_QUEUED_MESSAGE)
            return
        self._stop_cover_prefetch()
        if self._folder_missing():
            self._show_empty_folder()
            self._stop_progress(scan=True)
            self._sync_layout()
            self._rescan_finished(refreshed=False)
            return
        self._hide_empty_folder()
        self._sync_layout()
        jobs.library_status(self, "Reading the Steam library and the patches", COLOR_TEXT_MUTED)
        generation = self._begin_scan()
        if not self._all_supported_games or self.empty_page.shown:
            self._say_empty()
        self._refresh_settings("patches")
        self.progress_bar.configure(mode="indeterminate")
        self.progress_bar.start()

        layout = self._fitting_layout()

        def _worker():
            try:
                outside_changes.note_waiting(self)
                # 1. Scan Installed & Owned Steam Games
                installed_games = self.steam_scanner.get_installed_games()
                owned_games = self.steam_scanner.get_owned_games()
                all_games = {**owned_games, **installed_games}
                self.run_on_main_thread(self.opening.step, opening.GAMES_FOUND)
                for app_id, game in installed_games.items():
                    if game.get("old_app_id"):
                        self.cover_manager.adopt_art(app_id, game["old_app_id"])

                # 1b. First scan of this session: show the saved library (cached
                # VNDB data and whatever patch map exists) before any network wait.
                if not self._all_supported_games:
                    try:
                        saved = self._build_supported_games({k: dict(v) for k, v in all_games.items()})
                    except Exception as exc:
                        logger.warning("Could not build the saved library view: %s", exc, exc_info=True)
                        saved = {}
                    if saved:
                        self.run_on_main_thread(self.opening.step, opening.LIBRARY_READ)
                        if self.config_manager.config.get("mode", "local") == "smb":
                            # No patch map on disk: say "checking" instead of "no patch".
                            self._mark_checking(saved)
                        # The first rows are read before anything is shown, and the others while those are drawn.
                        by_name = sorted(saved, key=lambda app_id: saved[app_id].get("name", "").lower())
                        first = {app_id: saved[app_id] for app_id in by_name[:max(2 * layout.columns, 12)]}
                        self._prepare_covers(first, layout)
                        self.run_on_main_thread(lambda s=saved: self._show_saved_library(s))
                        self._prepare_covers(saved, layout)

                # 2. Refresh Patch Definitions from Local or SMB
                if manual:
                    self.vndb_scanner.clear_offline()
                    self.repo.refresh_patches(manual=True)
                else:
                    self.repo.refresh_patches()

                # 3. The games to show. What VNDB says now may take seconds, and mostly changes nothing.
                supported = self._build_supported_games({k: dict(v) for k, v in all_games.items()})
                self._prepare_covers(supported, layout)
                self.run_on_main_thread(self._show_scan_result, supported, generation)
                # Missing art fills in card by card.
                self.run_on_main_thread(self._start_cover_prefetch, supported)

                # 4. Synchronize / Pre-cache VNDB Catalog Data
                if self._ask_vndb(all_games):
                    news = self._build_supported_games(all_games)
                    self.run_on_main_thread(self._show_vndb_news, news, generation)
                    self.run_on_main_thread(self._start_cover_prefetch, news)
                self.run_on_main_thread(self._show_offline_note)
                self.run_on_main_thread(self.vndb_list.scanned)

            except Exception as e:
                err_msg = str(e)
                logger.error(f"Error during refresh: {err_msg}", exc_info=True)
                self.run_on_main_thread(self._clear_checking)
                self.run_on_main_thread(lambda: self._rescan_finished(False, show_message=False, generation=generation))
                self.run_on_main_thread(lambda: jobs.library_status(self, f"Error: {err_msg}", COLOR_ERROR))
            finally:
                self.run_on_main_thread(lambda: self._scan_worker_done(generation))

        threading.Thread(target=_worker, daemon=True).start()

    def _prepare_covers(self, games: Dict[str, LibraryGame], layout: LibraryLayout) -> None:
        """Worker thread: read the covers the library shows next."""
        marks = {
            app_id: cover_marks(layout, self._get_game_status_info(app_id, game)).get("badge", "") for app_id, game in games.items()
        }
        self.cover_manager.prepare_covers(marks.items(), layout.cover)

    def _ask_vndb(self, all_games: Dict[str, Any]) -> bool:
        """Worker thread: update what is known about these games. True when something about them is different then."""

        def _known() -> Dict[str, Any]:
            records: Dict[str, Mapping[str, Any]] = {app_id: self.service._vn_info_for(str(app_id)) for app_id in all_games}
            for app_id, game in all_games.items():
                if game.get("is_non_steam") and not records[app_id]:
                    records[app_id] = self.vndb_scanner.novel_named(self.service.shortcut_title(game)) or {}
            return {app_id: {**record, "cached_at": None} for app_id, record in records.items() if record}

        before = _known()
        synced = self.vndb_scanner.sync_vndb_snapshot(timeout_sec=8, force=False)
        outdated = self.vndb_scanner.outdated_ids([aid for aid, game in all_games.items() if not game.get("is_non_steam")])
        if outdated:
            self.vndb_scanner.check_app_ids(outdated)
        self.vndb_scanner.ask_for_names(self._names_to_ask(all_games))
        return bool(synced) or _known() != before

    def _begin_scan(self) -> int:
        """Main thread: a scan or status refresh starts now. Returns its number."""
        self._scan_running = True
        self._scan_generation += 1
        return self._scan_generation

    def _start_cover_prefetch(self, supported: Dict[str, LibraryGame]) -> None:
        """Main thread: fetch missing art in the background, without holding up scans or game actions."""
        self._stop_cover_prefetch()
        cancel = self._cover_cancel = threading.Event()
        self.cover_manager.begin_scan()
        threading.Thread(target=lambda: self._prefetch_covers(supported, cancel), daemon=True).start()

    def _stop_cover_prefetch(self) -> None:
        """Start no further download; one that is under way ends by itself."""
        if self._cover_cancel is not None:
            self._cover_cancel.set()

    def _prefetch_covers(self, supported: Dict[str, LibraryGame], cancel: Optional[threading.Event] = None) -> None:
        """Download missing covers and heroes on a small pool (not one game at a time)."""

        def _cancelled() -> bool:
            return cancel is not None and cancel.is_set()

        def _fetch(item: Tuple[str, Any]) -> None:
            app_id, gdata = item
            if self.vndb_scanner.is_offline() is True:
                return
            try:
                is_new = self.cover_manager.download_cover(app_id, game_data=cast(dict, gdata))
                if is_new:
                    self.run_on_main_thread(lambda aid=app_id: self._refresh_banner(aid))
                if hasattr(self.cover_manager, "download_hero") and not _cancelled():
                    if self.cover_manager.download_hero(app_id, game_data=cast(dict, gdata)):
                        self.run_on_main_thread(self._follow_on_stage)
            except Exception as exc:
                logger.warning("Cover prefetch failed for app %s: %s", app_id, exc, exc_info=True)

        if not supported:
            return
        pending: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        for item in supported.items():
            pending.put(item)

        def _drain() -> None:
            while not _cancelled():
                try:
                    item = pending.get_nowait()
                except queue.Empty:
                    return
                _fetch(item)

        workers = [
            threading.Thread(target=_drain, daemon=True)
            for _ in range(min(DOWNLOAD_POOL_SIZE, len(supported)))
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

    def _names_to_ask(self, all_games: Dict[str, Any]) -> List[str]:
        """The titles of the non-Steam games in the library that the downloaded list does not have.

        Other programs in Steam are none of VNDB's business, and a very short title can be that of any game.
        """
        chosen = self.config_manager.chosen_novels()
        names = []
        for app_id, game in all_games.items():
            if not game.get("is_non_steam") or str(game.get("shortcut_app_id") or app_id) in chosen:
                continue
            name = self.service.shortcut_title(game)
            if (
                self.service._include_in_library({**game, "name": name}, {}, None)
                and self.non_steam_manager.says_enough(name)
                and not self.non_steam_manager.match_vn_metadata(name).get("vndb_id")
            ):
                names.append(name)
        return names

    def _build_supported_games(self, all_games: Dict[str, Any]) -> Dict[str, LibraryGame]:
        """The list of FurokuyaService.scan_games and every other game Furokuya changed, with status info computed."""
        supported: Dict[str, LibraryGame] = {}
        chosen_novels = self.config_manager.chosen_novels()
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
                game_data["name"] = self.service.shortcut_title(cast(Dict[str, Any], game_data))

            vn_info = self.service._vn_info_for(app_key)
            patch_info = self.repo.available_patches.get(app_key)
            if not self.service._include_in_library(game_data, vn_info, patch_info):
                # VNDB may remove a game. One that Furokuya changed must still be here to be restored.
                if not self.service.changed_by_furokuya(game_path):
                    continue

            display_vn = cast(VNInfo, vn_info)
            shortcut_id = str(game_data.get("shortcut_app_id") or app_key)
            chosen_vn = self.vndb_scanner.record_of(chosen_novels.get(shortcut_id)) if is_non_steam else None
            if chosen_vn is not None:
                display_vn = chosen_vn
            elif is_non_steam and game_data.get("name"):
                matched_meta = self.non_steam_manager.match_vn_metadata(game_data["name"])
                if matched_meta.get("vndb_id"):
                    matched_aid = str(matched_meta.get("matched_app_id") or "")
                    matched_info = self.service._vn_info_for(matched_aid) if matched_aid else {}
                    if matched_info:
                        display_vn = cast(VNInfo, dict(matched_info))
                else:
                    display_vn = self.vndb_scanner.novel_named(game_data["name"]) or display_vn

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

            supported[app_id] = cast(LibraryGame, game_data)
        fold_addons(supported, SteamScanner.get_addons(all_games))

        # Pre-compute status & search index for each supported game in background
        for aid, gdata in list(supported.items()):
            try:
                gdata["status_info"] = self._compute_status_info(aid, gdata)
            except Exception as exc:  # one game must not hide the others
                logger.error("Left out %s: %s", gdata.get("name", aid), exc, exc_info=True)
                del supported[aid]
        return supported

    @staticmethod
    def _mark_checking(games: Dict[str, LibraryGame]) -> None:
        """Gives each saved-view card the neutral "Checking" badge (patch share not answered yet)."""
        for game_data in games.values():
            info = game_data.get("status_info")
            if info is None:
                continue
            info["checking"] = True
            info["status_word"] = info["status_text"] = status_word(info)
            info["show_backup_mark"] = False

    def _clear_checking(self) -> None:
        """Main thread: replaces any left-over "Checking" badge with the real status.

        Used when the scan ended without drawing a final library (an error), so
        the cards fall back to the normal status from the patch map we have.
        """
        changed = False
        for app_id, game_data in self._all_supported_games.items():
            info = game_data.get("status_info")
            if info and info.get("checking"):
                game_data["status_info"] = self._compute_status_info(str(app_id), game_data)
                changed = True
        if changed:
            self._apply_filters_and_render()

    def _show_saved_library(self, saved: Dict[str, LibraryGame]) -> None:
        """Main thread: draw the saved library while the network scan is still running."""
        if self._all_supported_games:
            return
        self._populate_game_list(saved, final=False)
        patches = "share" if self.config_manager.config.get("mode", "local") == "smb" else "folder"
        jobs.library_status(self, f"Checking the patch {patches} and VNDB", COLOR_TEXT_MUTED)

    def _is_offline(self) -> bool:
        return getattr(self.repo, "smb_offline", False) is True or self.vndb_scanner.is_offline() is True

    def _show_scan_result(self, supported: Dict[str, LibraryGame], generation: Optional[int] = None) -> None:
        """Main thread: show a finished scan. The result of an action matters more than the offline note."""
        has_message = self._pending_success_message is not None
        self._populate_game_list(supported, generation=generation)
        if not has_message:
            self._show_scan_note()

    def _show_vndb_news(self, supported: Dict[str, LibraryGame], generation: Optional[int] = None) -> None:
        """Main thread: VNDB had news after the scan was shown. What the footer says since then stays."""
        text, color = self.lbl_status.cget("text"), self.lbl_status.cget("text_color")
        self._show_scan_result(supported, generation)
        if text:
            jobs.library_status(self, text, color)

    def _show_offline_note(self) -> None:
        """Main thread: VNDB was asked after the scan was shown."""
        if not self.lbl_status.cget("text"):
            self._show_scan_note()

    def _show_scan_note(self) -> None:
        """Main thread: say what the scan could not read, and what the user can do about it."""
        text = patch_question.scan_note(self.repo, self._listed_games())
        if not text and self._is_offline():
            text = "Offline: showing saved data (patch share or VNDB not reachable)."
        if text:
            jobs.library_status(self, text, COLOR_WARNING)

    def _scan_worker_done(self, generation: Optional[int] = None) -> None:
        """Main thread: the scan worker ended. Run one queued rescan, or unblock actions."""
        self._scan_running = False
        self.opening.close_when_drawn(self._library_is_drawn)  # also when the scan failed
        self._stop_progress(scan=True)
        if self.empty_page.shown and not self._scan_requested:
            self._say_empty()  # now it is certain
        if self._scan_requested:
            self._scan_requested = False
            manual = self._scan_requested_manual
            self._scan_requested_manual = False
            self.refresh_data(manual=manual)
            return
        self._refresh_settings("patches")
        # Never leave game actions blocked if the scan result could not be shown.
        if not self._began_before_change(generation):
            self._rescan_pending = False

    def _began_before_change(self, generation: Optional[int]) -> bool:
        """True for a scan that may have read the disk before the last change. The next one is on its way."""
        return generation is not None and generation < self._rescan_floor

    def _stop_progress(self, scan: bool = False):
        """Stop the bar that jobs and scans share, unless the other one is still running."""
        if jobs.busy(self) if scan else self._scan_running:
            return
        self.progress_bar.stop()
        self.progress_bar.configure(mode="determinate")
        self.progress_bar.set(0)

    def _status_log(self, message: str) -> None:
        """Mirror an engine log line onto the footer from a worker thread."""

        def _show() -> None:
            self.lbl_status.configure(text=f"{jobs.CLOSING_MESSAGE} {message}" if jobs.closing(self) else message)

        self.run_on_main_thread(_show)

    # ------------------------------------------------------------ how far the running patch is

    def _patch_log(self, message: str) -> None:
        """Worker thread: a log line of the patch. Those with numbers go to the page of the game."""
        if isinstance(message, Progress):
            self.run_on_main_thread(lambda: self._patch_moved_on(message))
        else:
            self._status_log(message)

    def _patch_moved_on(self, line: Progress) -> None:
        run = self._patch_run
        if run is None:
            return
        run.hear(line)
        page = self._game_page
        if page is not None:
            page.patch_moved_on()
        self._tell_run()

    def _tell_run(self) -> None:
        """The line at the bottom of the window follows the patch, and the footer names it while its page is closed."""
        run = self._patch_run
        if run is None or run.ended:
            return
        text = "" if self._game_page is not None and self._game_page.run is run else run.in_one_line()
        if jobs.closing(self):
            text = f"{jobs.CLOSING_MESSAGE} {text}".rstrip()
        self.lbl_status.configure(text=text, text_color=COLOR_TEXT_MUTED)
        known = run.share >= 0
        if known != (self.progress_bar.cget("mode") == "determinate"):
            self.progress_bar.stop()
            self.progress_bar.configure(mode="determinate" if known else "indeterminate")
            if not known:
                self.progress_bar.start()
        if known:
            self.progress_bar.set(run.share)

    def _show_run(self, run: Optional[PatchRun]) -> None:
        """Main thread: a patch starts, or there is none any more. The page of its game follows."""
        before, self._patch_run = self._patch_run, run
        page = self._game_page
        if page is not None and (page.run is not None or (run is not None and run.app_id == page.app_id)) and before is not run:
            self._remount_game_page()
        if before is not run:
            self._follow_on_stage()

    def _run_over(self, run: PatchRun) -> None:
        """Main thread, after the result was shown. With a refresh on its way the page waits for that."""
        if self._patch_run is not run:
            return
        if not self._rescan_pending:
            self._show_run(None)
            return
        run.ended = True
        if self._game_page is not None:
            self._game_page.patch_moved_on()

    def _stdout_is_tty(self) -> bool:
        stdout = sys.stdout
        isatty = getattr(stdout, "isatty", None)
        if not callable(isatty):
            return False
        try:
            return bool(isatty())
        except Exception:
            return False

    def _mutation_detail(self, result: Dict[str, Any], fallback: str) -> str:
        error = result.get("error")
        if error:
            return str(error)
        notes = result.get("notes") or []  # shown on their own
        logs = [line for line in result.get("logs") or [] if line not in notes]
        if logs and str(logs[-1]).strip():
            return str(logs[-1]).strip()
        return fallback

    def _mutation_failure_text(self, title: str, detail: str) -> str:
        """Footer line for a failed apply, rollback, or Steam restore."""
        cleaned = " ".join((detail or "").split())
        if cleaned and cleaned.casefold() != title.casefold():
            body = f"{title}: {cleaned}"
        else:
            body = title
        return f"{body}. {self._where_to_look()}"

    def _where_to_look(self) -> str:
        return "Check the terminal." if self._stdout_is_tty() else "See ~/.local/share/furokuya/furokuya.log."

    def _is_followed(self, run: PatchRun) -> bool:
        """The user has the page of this patch in front of them, so it can say how it went."""
        return self._game_page is not None and self._game_page.run is run and self._settings_page is None

    def _patch_failed(self, run: PatchRun, detail: str) -> None:
        """Main thread. The page says so when it is open. Otherwise a dialog does."""
        title = "Patch Failed"
        run.worked, run.problem, run.more = False, detail.strip() or title, self._where_to_look()
        followed = self._is_followed(run)
        self._patch_result = run if followed else None
        self._show_mutation_failure(title, detail, on_page=followed)

    def _patch_worked(self, run: PatchRun) -> None:
        """Main thread. The page says so after the look at the game that follows."""
        run.worked = True
        self._patch_result = run if self._is_followed(run) else None
        self._mutation_succeeded(f"Patched {run.name}.", app_id=run.app_id)

    def _show_mutation_failure(self, title: str, detail: str, on_page: bool = False) -> None:
        """A failed patch or restore: a dialog, the footer, and the game's status as it is now.

        It may have changed files before it failed, or been rolled back. ``on_page``: the page of the game
        tells the user, and neither the dialog nor the footer has to.
        """
        closing.keep_open(self)
        self._stop_progress()
        self._show_run(None)
        text = "" if on_page else self._mutation_failure_text(title, detail)
        self.lbl_status.configure(text=text, text_color=COLOR_ERROR)
        if not on_page:
            dialogs.notify(self, title, detail.strip() or text, level="error")
        if self._all_supported_games:
            jobs.expect_rescan(self, (text, COLOR_ERROR))
            self._refresh_after_action()

    def _mutation_succeeded(self, message: str, warning: bool = False, app_id: Optional[str] = None) -> None:
        """Show the result of a game action, then re-read its status and rebuild the open page.

        Game actions stay blocked until that refresh lands, so a second press
        cannot act on the old state. The message is shown again afterwards
        because the refresh writes its own footer line. The refresh is narrow
        (see ``_refresh_after_action``), not a library scan.
        """
        self._stop_progress()
        if warning:
            closing.keep_open(self)
        color = COLOR_WARNING if warning else COLOR_SUCCESS
        self.lbl_status.configure(text=message, text_color=color)
        jobs.expect_rescan(self, (message, color))
        self._action_app_id = str(app_id or getattr(self, "_selected_app_id", None) or "") or None
        self.after(2000, self._refresh_after_action)

    def _refresh_after_action(self) -> None:
        """Re-read the status of the game that was just changed.

        A patch, restore or Steam restore changes only files in that game's
        folder and its backup. The patch folder, the Steam library and VNDB are
        unchanged, so none of them is walked again. The status is recomputed on
        a worker thread, then the list and the open page are redrawn. With no
        library on screen yet, or while a scan runs, the normal scan is used.
        """
        games = self._all_supported_games
        if self._scan_running or not games:
            self.refresh_data()
            return
        wanted = getattr(self, "_action_app_id", None)
        self._action_app_id = None
        targets = {str(key): key for key in games}
        self._refresh_status([targets[wanted]] if wanted in targets else list(games))

    def _refresh_status(self, keys: List[str]) -> None:
        """Main thread, with no scan running: read the status of these games again, and redraw."""
        games = self._all_supported_games

        def _worker() -> None:
            try:
                updated = {key: self._compute_status_info(str(key), games[key]) for key in keys}
                self.run_on_main_thread(lambda: self._apply_status_refresh(games, updated, generation))
            except Exception:
                logger.warning("Could not refresh the game status after an action", exc_info=True)
                self.run_on_main_thread(lambda: self._rescan_finished(refreshed=False, generation=generation))
            finally:
                self.run_on_main_thread(lambda: self._scan_worker_done(generation))

        generation = self._begin_scan()
        threading.Thread(target=_worker, daemon=True).start()

    def _apply_status_refresh(
        self, games: Dict[str, LibraryGame], updated: Dict[Any, Any], generation: Optional[int] = None
    ) -> None:
        """Main thread: store the recomputed statuses and redraw."""
        if games is not self._all_supported_games:
            # A scan replaced the library meanwhile; it already has fresh status.
            self._rescan_finished(refreshed=False, generation=generation)
            return
        for key, info in updated.items():
            games[key]["status_info"] = info
        self._populate_game_list(games, generation=generation)

    def _rescan_finished(
        self, refreshed: bool = True, show_message: bool = True, generation: Optional[int] = None
    ) -> None:
        """A library scan ended: unblock game actions and refresh the open page.

        With another scan already asked for, that one unblocks them and shows
        the message: this one may have read the library before the change. The
        same goes for a scan that began before the change (its ``generation``).
        """
        if self._scan_requested:
            if refreshed:
                self._refresh_open_game_page()
            return
        pending = self._pending_success_message
        if not self._began_before_change(generation):
            self._rescan_pending = False
            self._pending_success_message = None
            if self._patch_run is not None and self._patch_run.ended:
                if refreshed and self._game_page is not None:
                    self._patch_run = None  # the page is built again just below, with the new status
                    self._follow_on_stage()
                else:
                    self._show_run(None)
        if refreshed:
            self._refresh_open_game_page()
        if pending and show_message:
            jobs.library_status(self, *pending)
        # A failed Settings save stays visible until a save works.
        if self._settings_save_error and show_message:
            jobs.library_status(self, self._settings_save_error, COLOR_ERROR)

    def _refresh_open_game_page(self) -> None:
        """Rebuild the open game page from the latest scan so it shows the new state."""
        page = getattr(self, "_game_page", None)
        app_id = getattr(self, "_selected_app_id", None)
        if page is None or not app_id:
            return
        games = getattr(self, "_all_supported_games", None) or {}
        game = games.get(app_id)
        if game is None:
            game = next((g for key, g in games.items() if str(key) == str(app_id)), None)
        if game is None:
            self._selected_game_is_gone(page)
            return
        page.game_gone = False
        self._selected_game = game
        self._selected_status = self._get_game_status_info(app_id, game)
        self._remount_game_page()

    def _selected_game_is_gone(self, page: GamePage) -> None:
        """The scan no longer lists the game of the open page, so its buttons would act on nothing.

        A scan that could not read the patch folder or VNDB does not count: the
        game may be missing only because of that.
        """
        status = getattr(self.repo, "scan_status", None)
        if self._is_offline() or (isinstance(status, ScanStatus) and status.failed):
            return
        if page.confirming:
            page.refresh_due = page.game_gone = True
            return
        name = page.game_data.get("name", "The game")
        self._close_game_page()
        jobs.library_status(self, f"{name} is no longer in the library.", COLOR_WARNING)

    def _start_mutation(self, task: Callable[[], None]) -> None:
        """Run one install mutation. A second click while it runs is refused with a note.

        The job lasts until the main thread has handled everything the task
        handed to it (see ``jobs``).
        """
        if jobs.busy(self) or jobs.closing(self):
            show_busy(self, BUSY_MESSAGE if jobs.busy(self) else jobs.CLOSING_MESSAGE)
            return
        self._patch_result = None  # the game is about to change again
        job = jobs.begin(self)

        def _finished() -> None:
            jobs.finished(self, job)
            outside_changes.forget_waiting(self)
            closing.close_if_done(self)

        def _run() -> None:
            try:
                task()
            finally:
                # Queued behind the results of the task, and before the flag drops.
                self.run_on_main_thread(_finished)
                job.release(self)

        try:
            threading.Thread(target=_run, daemon=True).start()
        except Exception:
            jobs.finished(self, job)
            raise

    def run_patch(self, game_data: LibraryGame, patch_data: Optional[PatchData], **confirmed: Any):
        """Executes patch installation on a background worker thread.

        ``confirmed`` are parameters of ``FurokuyaService.apply_patch`` the user said yes to.
        """
        if game_action_blocked(self):
            return
        name = game_data.get("name", "")
        install_path = game_data.get("path")
        if not game_data.get("is_installed", True) or not install_path or not game_folder_exists(install_path):
            dialogs.notify(
                self,
                "Game not installed",
                f"'{name}' is not currently installed on this device.\n\nInstall the game in Steam before applying the patch.",
                level="warning",
            )
            self.lbl_status.configure(text=f"Cannot patch '{name}': Game not installed.", text_color=COLOR_ERROR)
            return

        jobs.announce(self, f"Patching {name}...")

        app_id = str((patch_data or {}).get("steam_app_id") or game_data.get("steam_app_id") or "")
        self._action_app_id = app_id or None
        actions = (patch_data or {}).get("actions") or []
        run = PatchRun(
            app_id, name, self._will_have_backup(game_data, confirmed.get("backup")),
            any(action.get("type") == "run_proton_executable" for action in actions),
        )

        def _patch_task():
            try:
                result = self.service.apply_patch(
                    app_id,
                    game_data=cast(GameData, game_data),
                    patch_data=patch_data,
                    log_callback=self._patch_log,
                    **confirmed,
                )
                if handle_refusal(
                    self,
                    result,
                    name,
                    lambda **more: self.run_patch(game_data, patch_data, **{**confirmed, **more}),
                ):
                    return
                if not result.get("success"):
                    show_notes(self, result)
                    raise RuntimeError(self._mutation_detail(result, "Patch failed"))
                self.run_on_main_thread(lambda: self._patch_worked(run))
                show_notes(self, result)
            except Exception as exc:
                logger.error("Patch task failed", exc_info=True)
                detail = str(exc)
                self.run_on_main_thread(lambda: self._patch_failed(run, detail))
            finally:
                self.run_on_main_thread(lambda: self._run_over(run))

        self._show_run(run)
        self._start_mutation(_patch_task)

    def _will_have_backup(self, game_data: LibraryGame, answer: Optional[str]) -> bool:
        """Whether the page lists the backup as a step of this patch."""
        status = game_data.get("status_info") or {}
        if status.get("has_clean_backup"):
            return True
        choice = answer or backup_choice.chosen(self.config_manager.config, bool(game_data.get("is_non_steam")))
        if choice in (backup_choice.ASK, BACKUP_LIGHT):  # not of a game that is patched already
            return not status.get("is_patched")
        return choice == BACKUP_FULL

    def run_rollback(self, game_data: LibraryGame, allow_build_mismatch: bool = False, **confirmed: bool):
        """Restores a game from local backup on a background worker thread.

        If Steam updated the game after the backup was taken, the service
        refuses and ``_offer_build_mismatch_choice`` asks what to do. ``confirmed``
        are further parameters of ``FurokuyaService.restore_backup`` the user said yes to.
        """
        if game_action_blocked(self):
            return
        name = game_data.get("name", "")
        install_path = game_data.get("path")
        if not game_data.get("is_installed", True) or not install_path or not game_folder_exists(install_path):
            dialogs.notify(self, "Game not installed", f"'{name}' is not installed.", level="warning")
            return

        jobs.announce(self, f"Restoring original {name} from backup...")

        app_id = str(game_data.get("steam_app_id") or "")
        self._action_app_id = app_id or None

        def _rollback_task():
            try:
                result = self.service.restore_backup(
                    app_id,
                    game_data=cast(GameData, game_data),
                    log_callback=self._status_log,
                    allow_build_mismatch=allow_build_mismatch,
                    **confirmed,
                )
                if result.get("error_code") == BUILD_MISMATCH_ERROR_CODE and not allow_build_mismatch:
                    # Nothing changed and this task is done.
                    jobs.release(self)
                    self.run_on_main_thread(
                        lambda: self._offer_build_mismatch_choice(game_data, result)
                    )
                    return
                if handle_refusal(
                    self,
                    result,
                    name,
                    lambda **more: self.run_rollback(
                        game_data, **{"allow_build_mismatch": allow_build_mismatch, **confirmed, **more}
                    ),
                ):
                    return
                if not result.get("success"):
                    show_notes(self, result)
                    raise RuntimeError(self._mutation_detail(result, "Rollback failed"))
                warning = bool(result.get("warning"))
                text = (
                    f"Restored the backup of {name}, which already held patched files."
                    if warning else f"Restored the original files of {name} from the backup."
                )
                self.run_on_main_thread(
                    lambda: self._mutation_succeeded(text, warning=warning, app_id=app_id)
                )
                show_notes(self, result)
            except Exception as exc:
                logger.error(f"ROLLBACK ERROR: {exc}", exc_info=True)
                detail = str(exc)
                self.run_on_main_thread(
                    lambda message=detail: self._show_mutation_failure("Rollback Failed", message)
                )

        self._start_mutation(_rollback_task)

    def _offer_build_mismatch_choice(self, game_data: LibraryGame, result: Dict[str, Any]) -> None:
        """Steam updated the game after the backup: offer Restore via Steam, or
        restore the older backup only after a second, explicit confirm."""
        jobs.over(self)  # the choice may start the next one
        closing.keep_open(self)
        self._stop_progress()
        name = game_data.get("name", "")
        backup_build = result.get("backup_build") or "?"
        installed_build = result.get("installed_build") or "?"
        self.lbl_status.configure(
            text=f"Restore of {name} stopped: the backup is from an older Steam build.",
            text_color=COLOR_ERROR,
        )
        def _restore_anyway(confirmed: bool) -> None:
            if confirmed:
                self.run_rollback(game_data, allow_build_mismatch=True)

        def _chosen(choice: Any) -> None:
            if choice == "steam":
                self.run_steam_restore(game_data)
            elif choice == "backup":
                dialogs.confirm(
                    self,
                    "Restore older backup anyway?",
                    f"Restore the backup of '{name}' from build {backup_build} over build "
                    f"{installed_build}?\n\nOnly do this if you know the older files work.",
                    _restore_anyway,
                    yes_text="Restore anyway",
                    danger=True,
                )

        dialogs.choose(
            self,
            "Backup is from an older version",
            f"Steam updated '{name}' after this backup was taken "
            f"(backup build {backup_build}, installed build {installed_build}).\n\n"
            "Restoring the backup would put old files over the new version, and the "
            "game may not start.\n\n"
            "Restore via Steam re-downloads the original files of the current version.",
            [
                ("Restore via Steam", "steam"),
                *([("Restore older backup…", "backup")] if len(result.get("actions") or [1, 2]) > 1 else []),
                ("Cancel", None),
            ],
            _chosen,
            level="warning",
        )

    def run_steam_restore(
        self,
        game_data: LibraryGame,
        patch_data: Optional[PatchData] = None,
        app_id: Optional[str] = None,
        **confirmed: bool,
    ):
        """Restores original vanilla game files via Steam depot redownload.

        The game page asks for confirmation before it calls this. ``game_data``
        is not changed: the resolved app id goes into a copy. ``confirmed`` are
        parameters of ``FurokuyaService.restore_via_steam`` the user said yes to.
        """
        if game_action_blocked(self):
            return
        install_path = game_data.get("path")
        if not game_data.get("is_installed", True) or not install_path or not game_folder_exists(install_path):
            dialogs.notify(
                self, "Game not installed", f"'{game_data.get('name', 'Game')}' is not installed.", level="warning"
            )
            return

        resolved_app_id = app_id or game_data.get("steam_app_id")
        if not resolved_app_id and hasattr(self, "_all_supported_games"):
            for aid, gd in self._all_supported_games.items():
                if gd is game_data or (gd.get("path") and gd.get("path") == game_data.get("path")):
                    resolved_app_id = aid
                    break

        restore_data = cast(GameData, dict(game_data))
        if resolved_app_id:
            restore_data["steam_app_id"] = str(resolved_app_id)
            if patch_data is None and hasattr(self, "repo") and self.repo.available_patches:
                patch_data = self.repo.available_patches.get(str(resolved_app_id))

        jobs.announce(self, f"Restoring original {game_data.get('name', 'Game')} via Steam...")

        name = game_data.get("name", "Game")
        self._action_app_id = str(resolved_app_id or "") or None

        def _steam_task():
            try:
                result = self.service.restore_via_steam(
                    str(resolved_app_id or ""),
                    game_data=restore_data,
                    patch_data=patch_data,
                    log_callback=self._status_log,
                    **confirmed,
                )
                if handle_refusal(
                    self,
                    result,
                    name,
                    lambda **more: self.run_steam_restore(game_data, patch_data, app_id, **{**confirmed, **more}),
                ):
                    return
                if not result.get("success"):
                    if steam_validate_started(result):
                        # Steam is repairing the game; only some patch files
                        # could not be removed. That is a warning, not a failure.
                        detail = self._mutation_detail(result, "some patch files may be left in the game folder")
                        self.run_on_main_thread(
                            lambda d=detail: self._mutation_succeeded(
                                f"Steam is restoring {name}, with a warning: {d}",
                                warning=True,
                                app_id=str(resolved_app_id or "") or None,
                            )
                        )
                        show_notes(self, result)
                        return
                    show_notes(self, result)
                    raise RuntimeError(self._mutation_detail(result, "Steam restore failed"))
                self.run_on_main_thread(
                    lambda: self._mutation_succeeded(
                        f"Steam is restoring the original files of {name}.",
                        app_id=str(resolved_app_id or "") or None,
                    )
                )
                show_notes(self, result)
            except Exception as exc:
                logger.error(f"STEAM RESTORE ERROR: {exc}", exc_info=True)
                detail = str(exc)
                self.run_on_main_thread(
                    lambda message=detail: self._show_mutation_failure("Steam Restore Failed", message)
                )

        self._start_mutation(_steam_task)

    def run_codec_fix(self, game_data: LibraryGame, app_id: Optional[str] = None):
        """Convenience alias for run_fix_video."""
        resolved_app_id = app_id or game_data.get("steam_app_id") or ""
        self.run_fix_video(str(resolved_app_id), game_data)

    def run_fix_video(self, app_id: str, game_data: LibraryGame):
        """Applies video codec / Media Foundation / Quartz fixes to the game's Proton prefix."""
        if game_action_blocked(self):
            return
        jobs.announce(self, f"Applying video fixes for {game_data.get('name', '')} (App #{app_id})...")

        def _fix_task():
            try:
                result = self.service.fix_codecs(str(app_id))
                if not result.get("success"):
                    raise RuntimeError(result.get("error") or result.get("message") or "Video fix failed")
                msg = result.get("message") or ""
                self.run_on_main_thread(self._stop_progress)
                self.run_on_main_thread(
                    lambda m=msg: self.lbl_status.configure(text=f"✅ {m}", text_color=COLOR_SUCCESS)
                )
            except Exception as e:
                err_msg = str(e)
                logger.error(f"Error applying video fixes: {err_msg}", exc_info=True)

                def _fail() -> None:
                    closing.keep_open(self)
                    self._stop_progress()
                    self.lbl_status.configure(
                        text=f"Failed to apply video fixes: {err_msg}", text_color=COLOR_ERROR
                    )
                    dialogs.notify(self, "Video fix failed", err_msg, level="error")

                self.run_on_main_thread(_fail)

        self._start_mutation(_fix_task)

    def run_play(self, app_id: str, game_data: LibraryGame) -> None:
        """Start the game through Steam, as Steam's own Play button does."""
        from ..steam_play import play

        # As in run_luna_launch: no job or wait for Steam may meet a game that starts.
        if game_action_blocked(self):
            return
        if self._game_starting:
            show_busy(self, LAUNCHING_MESSAGE)
            return
        name, data = game_data.get("name", "the game"), dict(game_data)
        self._game_starting = True
        self.lbl_status.configure(text=f"Starting {name}…", text_color=COLOR_TEXT_MUTED)

        def _show(problem: str) -> None:
            self._game_starting = False
            if problem:
                self.lbl_status.configure(text=problem, text_color=COLOR_ERROR)
                dialogs.notify(self, f"{name} was not started", problem, level="error")
            elif not jobs.busy(self):  # the footer is about something else by now
                self.lbl_status.configure(text=f"Steam is starting {name}.", text_color=COLOR_SUCCESS)

        def _start() -> None:
            problem = ""
            try:
                play(app_id, data)
            except Exception as exc:
                logger.error("The game could not be started: %s", exc, exc_info=True)
                problem = str(exc) or "Steam could not be asked to start the game."
            finally:
                self.run_on_main_thread(lambda: _show(problem))

        threading.Thread(target=_start, name="FurokuyaPlay", daemon=True).start()

    def run_luna_launch(self, app_id: str, game_data: LibraryGame):
        """Start the game and schedule LunaTranslator through the Furokuya wrapper."""
        from ..luna import launch_disabled_reason, launch_game_with_luna, wait_for_skip_reason

        # A patch or restore must not meet a running game, and while Furokuya waits
        # for Steam to exit, starting the game through Steam would race that.
        if game_action_blocked(self):
            return
        name = game_data.get("name", "game")
        if getattr(self, "_game_starting", False):
            show_busy(self, LAUNCHING_MESSAGE)
            return
        data = dict(game_data)
        self._game_starting = True
        self.lbl_status.configure(text=f"Starting {name} with LunaTranslator…", text_color=COLOR_TEXT_MUTED)

        def _show(problem: str) -> None:
            self._game_starting = False
            if problem:
                self.lbl_status.configure(text=problem, text_color=COLOR_ERROR)
                dialogs.notify(self, "LunaTranslator", problem, level="error")
            else:
                self.lbl_status.configure(
                    text=f"Launching {name} with LunaTranslator…", text_color=COLOR_SUCCESS
                )

        def _launch() -> None:
            # The checks look up the Proton prefix (libraryfolders.vdf) and
            # protontricks, so they run here rather than on the Tk thread.
            problem = ""
            launched = None
            try:
                problem = launch_disabled_reason(app_id, data) or ""
                if not problem:
                    launched = launch_game_with_luna(app_id, data)
            except Exception as exc:
                logger.error("LunaTranslator launch failed: %s", exc, exc_info=True)
                problem = str(exc) or "LunaTranslator could not be started."
            finally:
                self.run_on_main_thread(lambda: _show(problem))
            skipped = wait_for_skip_reason(launched)
            if skipped:
                self.run_on_main_thread(lambda: _show_skipped(f"LunaTranslator was not started for {name}: {skipped}"))

        def _show_skipped(text: str) -> None:
            if jobs.busy(self) or self._game_starting:  # the footer is about something else by now
                logger.warning("%s", text)
            else:
                self.lbl_status.configure(text=text, text_color=COLOR_ERROR)
            dialogs.notify(self, "LunaTranslator", text, level="error")

        threading.Thread(target=_launch, name="FurokuyaLunaLaunch", daemon=True).start()

    def run_luna_steam_option(self, app_id: str, game_data: LibraryGame, enabled: bool):
        """Write or strip the Furokuya Luna wrapper on an existing Steam launch option.

        Stripping works without LunaTranslator installed, so an option left
        behind by an earlier removal can still be cleared here.
        """
        from ..exceptions import LunaError
        from ..luna import ensure_wrapper_for_option, luna_is_installed, luna_wrapper_path
        from ..steam_launch_options import apply_luna_launch_option, luna_unsupported_reason

        if jobs.busy(self):
            self.lbl_status.configure(
                text="Another task is running. Try the launch option again when it finishes.",
                text_color=COLOR_ERROR,
            )
            return
        if jobs.closing(self) or getattr(self, "_rescan_pending", False):
            show_busy(self, jobs.CLOSING_MESSAGE if jobs.closing(self) else RESCAN_BUSY_MESSAGE)
            return
        if enabled:
            if not luna_is_installed():
                dialogs.notify(
                    self,
                    "LunaTranslator",
                    "Install LunaTranslator in Settings before writing a Steam launch option.",
                )
                return
        steam_root = self.steam_scanner.get_steam_root() if hasattr(self, "steam_scanner") else None
        if enabled:
            reason = luna_unsupported_reason(steam_root)
            if reason:
                dialogs.notify(self, "LunaTranslator", reason, level="error")
                self.lbl_status.configure(
                    text="LunaTranslator launch options do not work with Flatpak Steam. Nothing was changed.",
                    text_color=COLOR_ERROR,
                )
                return
        wrapper = luna_wrapper_path()
        if enabled:
            # Before anything is written or queued: a queued change can be
            # applied by the Decky plugin without this window.
            try:
                ensure_wrapper_for_option(wrapper)
            except LunaError as exc:
                dialogs.notify(self, "LunaTranslator", str(exc), level="error")
                self.lbl_status.configure(text=str(exc), text_color=COLOR_ERROR)
                return
        is_non_steam = bool(game_data.get("is_non_steam"))
        change = {
            "kind": "luna_option",
            "app_id": str(app_id),
            "enabled": enabled,
            "is_non_steam": is_non_steam,
            "wrapper_path": str(wrapper),
        }

        def _report(result: Dict[str, Any]) -> None:
            if result.get("success"):
                self.lbl_status.configure(text=str(result.get("message") or "Launch option updated."), text_color=COLOR_SUCCESS)
                if hasattr(self, "_remount_game_page"):
                    self._remount_game_page()
                return
            closing.keep_open(self)
            dialogs.notify(
                self,
                "Steam launch option",
                str(result.get("message") or "Launch option was not changed."),
                level="error",
            )
            self.lbl_status.configure(text=str(result.get("message") or "Launch option was not changed."), text_color=COLOR_ERROR)

        def _write() -> None:
            # localconfig.vdf is re-read, parsed and written in full: a worker
            # does it so the window stays responsive (and a hung mount cannot
            # freeze it). The result is shown on the Tk thread.
            result: Dict[str, Any] = {}

            def _change_option() -> bool:
                result.update(apply_luna_launch_option(
                    str(app_id),
                    enabled,
                    wrapper_path=wrapper,
                    is_non_steam=is_non_steam,
                    steam_root=steam_root,
                    prepare=lambda: ensure_wrapper_for_option(wrapper),
                ))
                return bool(result.get("success"))

            try:
                write_in_order(self, change, _change_option)
            except Exception as exc:
                logger.error("Changing the Steam launch option failed: %s", exc, exc_info=True)
                result = {"success": False, "message": f"Launch option was not changed: {exc}"}

            def _show() -> None:
                _report(result)
                finish_steam_change(self)

            self.run_on_main_thread(_show)

        def _apply() -> None:
            self._job_text = "Changing the launch option…"
            self._start_mutation(_write)

        def _queued(entry) -> None:
            self.lbl_status.configure(text=queued_message(entry), text_color=COLOR_SUCCESS)
            if hasattr(self, "_remount_game_page"):
                self._remount_game_page()

        gate_steam_write(
            self,
            change,
            _apply,
            action="Changing this game's launch option",
            on_queued=_queued,
        )

    def run_luna_install(self):
        """Download the official LunaTranslator x64 zip after the user asks in Settings."""
        self._run_luna_managed_install(update=False)

    def run_luna_update(self):
        """Re-download LunaTranslator and keep its settings and history."""
        self._run_luna_managed_install(update=True)

    def _run_luna_managed_install(self, *, update: bool):
        from ..luna import install_luna, update_luna

        if game_action_blocked(self):
            return
        jobs.announce(self, "Updating LunaTranslator…" if update else "Installing LunaTranslator…")
        # The worker writes its record into a scratch dict; the main thread
        # copies it into the live config and saves (no off-thread mutation).
        scratch = _luna_scratch(self.config_manager.config)

        def _task():
            try:
                worker = update_luna if update else install_luna
                info = worker(config=scratch, log_callback=self._status_log)
                version = info.get("version") or info.get("tag") or ""

                def _done():
                    saved = _commit_luna_record(self.config_manager, scratch)
                    self._stop_progress()
                    self._refresh_luna_settings()
                    label = f"LunaTranslator {version} installed." if version else "LunaTranslator installed."
                    if not saved:
                        closing.keep_open(self)
                        label += CONFIG_NOT_SAVED_NOTE
                    self.lbl_status.configure(
                        text=label, text_color=COLOR_SUCCESS if saved else COLOR_ERROR
                    )
                    _show_luna_notes(self, info.get("notes"))

                self.run_on_main_thread(_done)
            except Exception as exc:
                logger.error("LunaTranslator install failed: %s", exc, exc_info=True)
                detail = str(exc)

                def _fail(message=detail):
                    closing.keep_open(self)
                    self._stop_progress()
                    self._refresh_luna_settings()
                    self.lbl_status.configure(text=message, text_color=COLOR_ERROR)
                    dialogs.notify(self, "LunaTranslator", message, level="error")

                self.run_on_main_thread(_fail)

        self._start_mutation(_task)

    def run_luna_remove(self, *, wipe_userconfig: bool):
        """Remove the managed LunaTranslator install after Settings confirms.

        The wrapper is always stripped from Steam launch options first, and a
        passthrough stub replaces it so any option Steam keeps still launches.
        """
        from ..exceptions import LunaError
        from ..luna import luna_is_running, luna_wrapper_path, remove_luna
        from ..steam_launch_options import clear_luna_launch_options

        if game_action_blocked(self):
            return
        if luna_is_running():
            # Checked before the Steam step: a refused removal must not leave
            # a queued "clear every game" behind, or ask Steam to exit.
            message = "LunaTranslator is running. Close it before removing it."
            self.lbl_status.configure(text=message, text_color=COLOR_ERROR)
            dialogs.notify(self, "LunaTranslator", message, level="error")
            return
        steam_root = self.steam_scanner.get_steam_root() if hasattr(self, "steam_scanner") else None
        wrapper = luna_wrapper_path()
        queued: Dict[str, Any] = {}
        change = {"kind": "clear_luna", "wrapper_path": str(wrapper)}
        scratch = _luna_scratch(self.config_manager.config)

        def _task(clear_now: bool):
            try:
                if luna_is_running():
                    raise LunaError("LunaTranslator is running. Close it before removing it.")
                if not clear_now:
                    # Game Mode with Steam running: the clear is queued and the
                    # passthrough stub keeps every game launching meanwhile.
                    cleared: Dict[str, Any] = {"success": True, "changed": 0, "errors": [], "queued": True}
                else:
                    cleared = {}

                    def _clear() -> bool:
                        cleared.update(clear_luna_launch_options(wrapper_path=wrapper, steam_root=steam_root))
                        return bool(cleared.get("success"))

                    try:
                        write_in_order(self, change, _clear)
                    except Exception as exc:
                        logger.error("Clearing LunaTranslator launch options failed: %s", exc, exc_info=True)
                        cleared = {"success": False, "changed": 0, "errors": [str(exc)]}
                removed = remove_luna(
                    config=scratch,
                    wipe_userconfig=wipe_userconfig,
                )
                changed = int(cleared.get("changed") or 0)
                errors = [str(item) for item in cleared.get("errors") or []]

                def _done():
                    saved = _commit_luna_record(self.config_manager, scratch)
                    self._stop_progress()
                    self._refresh_luna_settings()
                    if errors or not saved:
                        closing.keep_open(self)
                    if errors:
                        summary = (
                            f"LunaTranslator removed, but {len(errors)} Steam file(s) could not be cleared. "
                            "A passthrough stub keeps those games launching."
                        )
                        self.lbl_status.configure(text=summary, text_color=COLOR_ERROR)
                        dialogs.notify(
                            self,
                            "Steam launch options",
                            summary + "\n\n" + "\n".join(errors),
                            level="error",
                        )
                    elif "entry" in queued:
                        self.lbl_status.configure(
                            text="LunaTranslator removed. " + queued_message(queued["entry"]),
                            text_color=COLOR_SUCCESS,
                        )
                    else:
                        files = f"{changed} Steam file(s)" if changed else "no Steam files"
                        self.lbl_status.configure(
                            text=f"LunaTranslator removed. Cleared its launch option from {files}.",
                            text_color=COLOR_SUCCESS,
                        )
                    if not saved:
                        self.lbl_status.configure(
                            text="LunaTranslator removed." + CONFIG_NOT_SAVED_NOTE,
                            text_color=COLOR_ERROR,
                        )
                    _show_luna_notes(self, removed.get("notes"))
                    if hasattr(self, "_remount_game_page"):
                        self._remount_game_page()
                    finish_steam_change(self)

                self.run_on_main_thread(_done)
            except Exception as exc:
                logger.error("LunaTranslator remove failed: %s", exc, exc_info=True)
                detail = str(exc)
                if "entry" in queued:
                    try:
                        steam_guard.withdraw_change(str(queued["entry"].get("id")))
                    except OSError as error:
                        logger.error("Could not take back the queued clear: %s", error)

                def _fail(message=detail):
                    closing.keep_open(self)
                    self._stop_progress()
                    self._refresh_luna_settings()
                    self.lbl_status.configure(text=message, text_color=COLOR_ERROR)
                    dialogs.notify(self, "LunaTranslator", message, level="error")

                self.run_on_main_thread(_fail)

        def _start(clear_now: bool) -> None:
            jobs.announce(self, "Removing LunaTranslator…")
            self._start_mutation(lambda: _task(clear_now))

        def _queue(entry) -> None:
            queued["entry"] = entry
            _start(False)

        gate_steam_write(
            self,
            change,
            lambda: _start(True),
            action="Removing LunaTranslator",
            on_queued=_queue,
        )

    def run_luna_delete_settings(self) -> None:
        """Delete what an earlier removal kept. Steam's files have nothing to do with it any more."""
        from ..exceptions import LunaError
        from ..luna import luna_is_installed, remove_luna

        if game_action_blocked(self):
            return
        scratch = _luna_scratch(self.config_manager.config)

        def _task() -> None:
            problem = ""
            try:
                if luna_is_installed():
                    raise LunaError("LunaTranslator is installed again, so its settings were not deleted.")
                remove_luna(config=scratch, wipe_userconfig=True)
            except Exception as exc:
                logger.error("Deleting the LunaTranslator settings failed: %s", exc, exc_info=True)
                problem = str(exc)

            def _done() -> None:
                saved = bool(problem) or _commit_luna_record(self.config_manager, scratch)
                self._stop_progress()
                self._refresh_luna_settings()
                if problem or not saved:
                    closing.keep_open(self)
                text = problem or "LunaTranslator settings deleted." + ("" if saved else CONFIG_NOT_SAVED_NOTE)
                self.lbl_status.configure(
                    text=text, text_color=COLOR_SUCCESS if saved and not problem else COLOR_ERROR
                )
                if problem:
                    dialogs.notify(self, "LunaTranslator", problem, level="error")

            self.run_on_main_thread(_done)

        jobs.announce(self, "Deleting LunaTranslator settings…")
        self._start_mutation(_task)

    def _apply_pending_steam_changes(self) -> None:
        """Apply Steam changes queued in Game Mode, once Furokuya runs with Steam closed.

        Also shows what failed since the window was last open, for example in the daemon.
        """

        try:
            pending = steam_guard.load_pending()
        except OSError as exc:
            logger.error("Could not read pending Steam changes: %s", exc)
            show_steam_failures(self)
            return
        if not pending:
            show_steam_failures(self)
            return
        steam_root = self.steam_scanner.get_steam_root() if hasattr(self, "steam_scanner") else None
        if steam_guard.is_steam_running(steam_root=steam_root):
            self.lbl_status.configure(
                text=f"{len(pending)} Steam change(s) {steam_guard.PENDING_LABEL}.",
                text_color=COLOR_TEXT_MUTED,
            )
            show_steam_failures(self)
            return
        handlers = pending_handlers(self, steam_root)

        def _task() -> None:
            error = ""
            applied: List[Dict[str, Any]] = []
            waiting: List[Dict[str, Any]] = []
            try:
                summary = steam_guard.apply_pending_changes(steam_root=steam_root, handlers=handlers)
                applied, waiting = summary["applied"], summary["waiting"]
            except Exception as exc:
                logger.error("Applying pending Steam changes failed: %s", exc, exc_info=True)
                error = f"The pending Steam changes could not be applied: {exc}"

            def _done() -> None:
                lines = [f"Applied {len(applied)} pending Steam change(s)."] if applied else []
                if waiting:
                    lines.append(f"{len(waiting)} Steam change(s) still wait. {waiting[0]['reason']}")
                if lines:
                    self.lbl_status.configure(
                        text=" ".join(lines), text_color=COLOR_SUCCESS if applied else COLOR_TEXT_MUTED
                    )
                if error:
                    closing.keep_open(self)
                if not show_steam_failures(self) and error:
                    self.lbl_status.configure(text=error, text_color=COLOR_ERROR)
                    dialogs.notify(self, "Pending Steam changes", error, level="error")
                if applied and hasattr(self, "_remount_game_page"):
                    self._remount_game_page()
                rescan_if_applied(self)

            self.run_on_main_thread(_done)

        self._job_text = "Applying the Steam changes that waited…"
        self._start_mutation(_task)

    def run_remove_non_steam(self, app_id: str, game_data: LibraryGame):
        """Removes a non-Steam visual novel shortcut from Steam and Furokuya on a background thread.

        The game page asks first (one confirm); this runner opens no dialog of
        its own. The shortcut is found by its app id and its executable, never
        by name, so another shortcut with the same title stays.
        """
        if game_action_blocked(self):
            return
        name = game_data.get("name", "")
        shortcut_id = str(game_data.get("shortcut_app_id") or app_id)
        aid_32 = int(shortcut_id) if shortcut_id.isdigit() else None
        key: Dict[str, Any] = {"appid_32": aid_32}
        exe_path = game_data.get("exe_path")
        if exe_path:
            key["exe_path"] = str(exe_path)
        change = {"kind": "remove_shortcut", "app_name": str(name), **key}

        def _worker():
            success, msg = False, ""

            def _remove() -> bool:
                nonlocal success, msg
                success, msg = self.non_steam_manager.remove_non_steam_game(app_name=name, **key)
                return success

            try:
                write_in_order(self, change, _remove)

                def _done():
                    self._stop_progress()
                    if success:
                        self.lbl_status.configure(text=f"✅ {msg}", text_color=COLOR_SUCCESS)
                        # Game actions wait for the rescan that shows the new library.
                        jobs.expect_rescan(self, (f"✅ {msg}", COLOR_SUCCESS))
                        self.refresh_data()
                    else:
                        closing.keep_open(self)
                        self.lbl_status.configure(text=f"❌ {msg}", text_color=COLOR_ERROR)
                        dialogs.notify(self, "Could not remove the shortcut", msg, level="error")
                    finish_steam_change(self)
                self.run_on_main_thread(_done)
            except Exception as e:
                logger.error(f"Error removing non-steam game: {e}", exc_info=True)
                def _fail(err=e):
                    closing.keep_open(self)
                    self._stop_progress()
                    self.lbl_status.configure(text=f"❌ Failed to remove game: {err}", text_color=COLOR_ERROR)
                    dialogs.notify(self, "Could not remove the shortcut", str(err), level="error")
                    finish_steam_change(self)
                self.run_on_main_thread(_fail)

        def _start() -> None:
            if game_action_blocked(self):
                return
            jobs.announce(self, f"Removing non-Steam game '{name}'...")
            self._start_mutation(_worker)

        def _gate() -> None:
            gate_steam_write(
                self,
                change,
                _start,
                action="Removing this shortcut",
            )

        def _live_worker() -> None:
            """Steam runs: it removes the game itself, and nothing has to be closed."""
            removed, not_live = jobs.on_main_thread(self, _removed_live), jobs.on_main_thread(self, _not_live)
            try:
                message = self.non_steam_manager.remove_from_running_steam(app_name=name, **key)
                steam_guard.drop_same_removals(change)
            except Exception as exc:
                if not isinstance(exc, SteamLiveError):
                    logger.error("Could not have Steam remove the game: %s", exc, exc_info=True)
                logger.info("The running Steam did not remove %s: %s", name, exc)
                not_live()
                return
            removed(message)

        def _removed_live(message: str) -> None:
            self._stop_progress()
            self._seen_waiting = None  # see outside_changes.forget_waiting
            jobs.expect_rescan(self, (f"✅ {message}", COLOR_SUCCESS))
            self.lbl_status.configure(text=f"✅ {message}", text_color=COLOR_SUCCESS)
            self.refresh_data()

        def _not_live() -> None:
            self._stop_progress()
            jobs.over(self)
            _gate()

        def _go() -> None:
            if game_action_blocked(self):
                return
            if steam_can_change(self.non_steam_manager.steam_root, change):
                jobs.announce(self, f"Removing non-Steam game '{name}'...")
                self._start_mutation(_live_worker)
            else:
                _gate()

        connection_question.before_change(self, _go)

    def run_custom_artwork(self, app_id: str, game_data: LibraryGame):
        """Opens the artwork browser for this game."""
        ArtworkPage(self, app_id, game_data)

    def open_add_game(self):
        """Adds games that are not from Steam there: the ones in the user's folders, or else one the user picks."""
        if self.config_manager.game_folders():
            FoundGamesPage(self)
        else:
            add_game(self)
