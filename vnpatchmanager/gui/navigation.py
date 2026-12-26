"""
Controller spatial navigation, keyboard binding, and focus management for VNPM.
"""

import logging
import time
import tkinter

import customtkinter as ctk

from ..controller_manager import (
    ACTION_UP,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_RIGHT,
    ACTION_SELECT,
    ACTION_BACK,
    ACTION_QUICK_ACTION,
    ACTION_SEARCH,
    ACTION_PREV_TAB,
    ACTION_NEXT_TAB,
    ACTION_SCROLL_UP,
    ACTION_SCROLL_DOWN,
    ACTION_SCAN,
)
from ..steamos_helper import SteamOSHelper
from . import outside_changes
from .constants import FILTER_ORDER, SORT_ORDER
from .dialogs import native_dialog_active
from .mixin_host import MixinHost
from .scroll_focus import scroll_into_view
from .theme import (
    COLOR_BORDER_2,
    COLOR_BORDER_FOCUSED,
    COLOR_ELEVATION_2,
    COLOR_ELEVATION_3,
    focus_color,
)

logger = logging.getLogger(__name__)

_HEADER_COUNT = 4
_CHIP_COUNT = 7


class NavigationMixin(MixinHost):
    """Provides gamepad and keyboard navigation, focus visuals, and modal stacks."""

    def push_modal_controller_handler(self, handler):
        """Pushes a modal controller callback onto the stack to intercept gamepad input."""
        self._modal_controller_stack.append(handler)

    def pop_modal_controller_handler(self, handler=None):
        """Takes ``handler`` off the stack, or the top one when none is named.

        One that is not there any more changes nothing: the window it belonged to
        was closed before, and the top one belongs to another window.
        """
        if handler is None:
            if self._modal_controller_stack:
                self._modal_controller_stack.pop()
        elif handler in self._modal_controller_stack:
            self._modal_controller_stack.remove(handler)

    def _ensure_game_mode_focus(self):
        """Forces window focus for the SteamOS Game Mode compositor."""
        try:
            self.lift()
            self.focus_force()
        except Exception:
            pass

    # Pad input follows window focus: when focus leaves every VNPM window (another
    # app, or a game started from VNPM, takes it) the pads are closed and pad
    # actions dropped; they are reopened when a VNPM window gets focus back.
    _PAD_FOCUS_SETTLE_MS = 100

    def _bind_window_focus_tracking(self):
        self._app_focused = True
        self._pad_focus_job = None
        self.bind_all("<FocusIn>", self._on_app_focus_in, add="+")
        self.bind_all("<FocusOut>", self._on_app_focus_out, add="+")

    def _on_app_focus_in(self, event=None):
        self._app_focused = True
        self._schedule_pad_focus_sync()

    def _on_app_focus_out(self, event=None):
        # Moving focus between VNPM's own widgets or windows sends FocusOut and
        # then FocusIn back to back; the settle check below sorts out which.
        self._app_focused = False
        self._schedule_pad_focus_sync()

    def _schedule_pad_focus_sync(self):
        job = getattr(self, "_pad_focus_job", None)
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        try:
            self._pad_focus_job = self.after(self._PAD_FOCUS_SETTLE_MS, self._sync_pad_focus)
        except Exception:
            self._pad_focus_job = None

    def _app_has_focus(self) -> bool:
        """True when a VNPM window (main window, modal or dialog) holds keyboard focus."""
        try:
            return bool(self.tk.call("focus"))
        except Exception:
            return False

    def _sync_pad_focus(self):
        """Opens or closes the pads to match whether VNPM has focus."""
        self._pad_focus_job = None
        focused = self._app_has_focus()
        self._app_focused = focused
        if focused:
            outside_changes.check(self)
        manager = getattr(self, "controller_manager", None)
        if manager is not None:
            try:
                manager.set_active(focused)
            except Exception as ex:
                logger.warning(f"Could not switch gamepad input: {ex}")

    def _handle_pad_action(self, action: str):
        """Entry point for gamepad actions: dropped unless VNPM has focus.

        Also dropped while a native Tk dialog (the optional system file picker)
        or the sort menu is open: the pad cannot drive them and must not act on
        the window behind.
        """
        if not getattr(self, "_app_focused", True):
            logger.debug("Dropped gamepad action %s: VNPM window not focused", action)
            return
        if native_dialog_active(self):
            logger.debug("Dropped gamepad action %s: a system dialog is open", action)
            return
        if isinstance(self.grab_current(), tkinter.Menu):
            logger.debug("Dropped gamepad action %s: a menu is open", action)
            return
        self._handle_controller_action(action)

    @staticmethod
    def _event_from_native_dialog(event) -> bool:
        """True for key events inside Tk's own dialog windows (.__tk_*)."""
        widget = getattr(event, "widget", None)
        return widget is not None and str(widget).startswith(".__tk")

    def _is_entry_widget(self, widget) -> bool:
        """Determines if a widget (or its master) is a text entry."""
        if widget is None:
            return False
        if isinstance(widget, (ctk.CTkEntry, ctk.CTkTextbox)):
            return True
        widget_class = widget.__class__.__name__
        if widget_class in ("Entry", "CTkEntry", "Text", "CTkTextbox"):
            return True
        parent = getattr(widget, "master", None)
        if parent is not None:
            if isinstance(parent, (ctk.CTkEntry, ctk.CTkTextbox)):
                return True
            if parent.__class__.__name__ in ("Entry", "CTkEntry", "Text", "CTkTextbox"):
                return True
        return False

    # Keyboard stand-ins for the gamepad. Only keys that an on-screen keyboard
    # never types: no letters, digits, punctuation, space or BackSpace. The
    # Steam OSK can type into the window when no entry has focus, and a typed
    # letter must never move focus, press a button or apply a patch.
    KEY_BINDINGS = (
        ("<Up>", ACTION_UP),
        ("<Down>", ACTION_DOWN),
        ("<Left>", ACTION_LEFT),
        ("<Right>", ACTION_RIGHT),
        ("<KP_Up>", ACTION_UP),
        ("<KP_Down>", ACTION_DOWN),
        ("<KP_Left>", ACTION_LEFT),
        ("<KP_Right>", ACTION_RIGHT),
        ("<Return>", ACTION_SELECT),
        ("<KP_Enter>", ACTION_SELECT),
        ("<Escape>", ACTION_BACK),
        ("<F1>", ACTION_PREV_TAB),
        ("<F2>", ACTION_NEXT_TAB),
        ("<F3>", ACTION_QUICK_ACTION),
        ("<F4>", ACTION_SEARCH),
        ("<Control-f>", ACTION_SEARCH),
        ("<Prior>", ACTION_SCROLL_UP),
        ("<Next>", ACTION_SCROLL_DOWN),
        ("<F5>", ACTION_SCAN),
    )

    def _bind_controller_and_keyboard_events(self):
        """Binds keyboard stand-ins for the gamepad."""
        for sequence, action in self.KEY_BINDINGS:
            self.bind_all(sequence, lambda e, a=action: self._on_key_event(a, e))

    def _on_key_event(self, action: str, event=None):
        """Lets an entry keep typed characters, and leaves it on Escape, Enter, or vertical arrows.

        Keys typed into a native Tk dialog or the sort menu belong to it only.
        """
        if native_dialog_active(self) or self._event_from_native_dialog(event):
            return None
        if isinstance(getattr(event, "widget", None), tkinter.Menu):
            return None
        focused_widget = self.focus_get()
        if self._is_entry_widget(focused_widget):
            keysym = getattr(event, "keysym", "")
            if len(keysym) == 1 or keysym in ("space", "BackSpace"):
                return None
            if keysym == "Escape":
                SteamOSHelper.hide_onscreen_keyboard()
                self.focus_set()
                self._handle_controller_action(ACTION_BACK)
                return "break"
            if keysym in ("Return", "KP_Enter"):
                if hasattr(self, "entry_search") and (
                    focused_widget == self.entry_search
                    or getattr(focused_widget, "master", None) == self.entry_search
                ):
                    self._on_search_submit()
                    return "break"
                if not getattr(self, "_modal_controller_stack", None) and (
                    self._focused_zone == "SETTINGS" or getattr(self, "_settings_open", False)
                ):
                    # Enter finishes typing in a Settings field; it never presses
                    # the item the controller focus is on (that may be Save).
                    SteamOSHelper.hide_onscreen_keyboard()
                    self.focus_set()
                    return "break"
                self._handle_controller_action(ACTION_SELECT)
                return "break"
            if action in (ACTION_UP, ACTION_DOWN):
                SteamOSHelper.hide_onscreen_keyboard()
                self.focus_set()
                self._handle_controller_action(action)
                return "break"
            return None
        self._handle_controller_action(action)
        return "break"

    _SEARCH_OSK_DEBOUNCE_S = 0.5

    def _on_search_unfocused(self, event=None):
        self._window_left_in_search = not self._app_has_focus()

    def _on_search_focused(self, event=None):
        """Search focus opens the on-screen keyboard."""
        returned = getattr(self, "_window_left_in_search", False)
        self._window_left_in_search = False
        if returned and event is not None and event.type == tkinter.EventType.FocusIn:
            return  # The whole window got the focus back; nobody chose the search box.
        self._focused_zone = "HEADER"
        self._focused_header_idx = 0
        # Y focuses the entry and opens the keyboard itself; the FocusIn that
        # follows must not open it a second time.
        now = time.monotonic()
        last = getattr(self, "_search_osk_at", None)
        if last is None or now - last >= self._SEARCH_OSK_DEBOUNCE_S:
            self._search_osk_at = now
            SteamOSHelper.show_onscreen_keyboard()
        self._apply_focus_visuals()

    def _focus_search(self):
        """Y: put keyboard focus in the search box so typed text lands there."""
        entry = getattr(self, "entry_search", None)
        if entry is None:
            return
        try:
            entry.focus_set()
        except Exception as ex:
            logger.warning(f"Could not focus the search box: {ex}")
            return
        self._on_search_focused()

    def _on_search_hint_clicked(self, event=None):
        self._focus_search()
        return "break"  # customtkinter would give the clicked label the focus

    def _on_search_submit(self):
        """Leaves search and returns to the posters."""
        SteamOSHelper.hide_onscreen_keyboard()
        self._search_osk_at = None
        self.focus_set()
        self._focused_zone = "LIBRARY"
        self._focus_band = "cards"
        self._focused_card_idx = 0
        self._show_moved_focus()

    def _library_columns(self) -> int:
        if "List" in self.view_var.get():
            return 1
        return max(1, getattr(self, "_poster_col_count", 1) or 1)

    def _cycle_filter(self, step: int):
        current = self._canonical_filter()
        index = FILTER_ORDER.index(current)
        nxt = FILTER_ORDER[(index + step) % len(FILTER_ORDER)]
        self._focused_zone = "CHIPS"
        self._focused_chip_idx = FILTER_ORDER.index(nxt)
        self._select_filter(nxt)

    def _cycle_sort(self):
        current = self._canonical_sort()
        index = SORT_ORDER.index(current)
        self.sort_var.set(SORT_ORDER[(index + 1) % len(SORT_ORDER)])
        self._apply_filters_and_render()

    def _activate_header(self):
        index = self._focused_header_idx
        if index <= 0:
            self._focus_search()
        elif index == 1:
            self.manual_scan()
        elif index == 2:
            self.open_add_non_steam_modal()
        else:
            self._open_settings()

    def _activate_chip(self):
        index = self._focused_chip_idx
        if index < len(FILTER_ORDER):
            self._select_filter(FILTER_ORDER[index])
        elif index == len(FILTER_ORDER):
            self._cycle_sort()
        else:
            self._select_view("List" if "List" not in self.view_var.get() else "Posters")

    def _activate_settings(self):
        targets = self._settings_targets()
        if not targets:
            return
        index = min(self._settings_index, len(targets) - 1)
        widget = targets[index]
        if widget is self._chip_local:
            self._set_connection("local")
        elif widget is self._chip_network:
            self._set_connection("smb")
        elif widget is self.btn_save:
            self.save_settings()
        elif widget is self._btn_browse:
            self._browse_local_path()
        elif widget is self._btn_get_key:
            command = getattr(widget, "_command", None)
            if command:
                command()
        elif widget in (self.switch_smb_guest, self.switch_sgdb_nsfw, self.switch_sgdb_animated):
            if widget.get():
                widget.deselect()
            else:
                widget.select()
        elif isinstance(widget, ctk.CTkButton):
            # Luna Install/Update/Remove and the project link: A presses an
            # enabled button (a disabled one does nothing).
            command = getattr(widget, "_command", None)
            if command and widget.cget("state") != "disabled":
                command()
        else:
            # A text field: type into it, with Steam's keyboard in Game Mode.
            widget.focus_set()
            if self._is_entry_widget(widget):
                SteamOSHelper.show_onscreen_keyboard()

    def _handle_controller_action(self, action: str):
        """Processes gamepad and keyboard navigation."""
        self._dispatch_action(action)
        # The search box was left, or something opened over it: typing no longer belongs there.
        if self._search_has_keyboard() and (
            self._focused_zone != "HEADER"
            or self._focused_header_idx != 0
            or self._visible_view() != "LIBRARY"
            or getattr(self, "_modal_controller_stack", None)
        ):
            SteamOSHelper.hide_onscreen_keyboard()
            self._search_osk_at = None
            self.focus_set()

    def _search_has_keyboard(self) -> bool:
        """True while typed keys go into the search box."""
        entry = getattr(self, "entry_search", None)
        if entry is None:
            return False
        focused = self.focus_get()
        return focused is not None and (focused is entry or getattr(focused, "master", None) is entry)

    def _dispatch_action(self, action: str):
        if getattr(self, "_modal_controller_stack", None):
            # The top dialog or modal owns the press, even when its handler
            # fails: it never falls through to the window behind.
            try:
                self._modal_controller_stack[-1](action)
            except Exception as ex:
                logger.warning(f"Error in modal controller handler: {ex}", exc_info=True)
            return

        page = getattr(self, "_game_page", None)
        view = self._visible_view()
        if action == ACTION_SCAN:
            self.manual_scan()
            return
        if action in (ACTION_PREV_TAB, ACTION_NEXT_TAB, ACTION_SEARCH):
            # The filter chips and the search box belong to the library view.
            # With Settings or a full-window game page open they are hidden
            # (or covered), so these presses do nothing there.
            if view != "LIBRARY":
                logger.debug("Ignored %s: the library header is not shown", action)
                return
            if action == ACTION_SEARCH:
                self._focus_search()
            elif not self._empty_folder:
                self._cycle_filter(-1 if action == ACTION_PREV_TAB else 1)
            return
        if action in (ACTION_SCROLL_UP, ACTION_SCROLL_DOWN):
            self._scroll_visible_area(-3 if action == ACTION_SCROLL_UP else 3)
            return

        zone = self._zone_for_view(view)
        if zone in ("DETAIL", "CONFIRM") and page is not None:
            page._handle_controller_input(action)
            return
        if zone == "SETTINGS":
            self._handle_settings_action(action)
            return
        if zone == "HEADER":
            self._handle_header_action(action)
            return
        if zone == "CHIPS":
            self._handle_chip_action(action)
            return
        if zone == "NOTICE":
            self._handle_notice_action(action)
            return
        self._handle_library_action(action)

    def _visible_view(self) -> str:
        """The view the pad drives: SETTINGS, a full-window game page (DETAIL), or LIBRARY.

        In the wide desktop layout the game page sits beside the library and the
        header stays visible, so that still counts as LIBRARY.
        """
        if getattr(self, "_settings_open", False):
            return "SETTINGS"
        if getattr(self, "_game_page", None) is not None and self._use_full_page():
            return "DETAIL"
        return "LIBRARY"

    def _zone_for_view(self, view: str) -> str:
        """Moves the focus zone back into the visible view if it was left in a hidden one."""
        zone = self._focused_zone
        if view == "SETTINGS" and zone != "SETTINGS":
            zone = "SETTINGS"
        elif view == "DETAIL" and zone not in ("DETAIL", "CONFIRM"):
            zone = "DETAIL"
        if zone != self._focused_zone:
            logger.debug("Focus zone %s was hidden; moved to %s", self._focused_zone, zone)
            self._focused_zone = zone
            self._apply_focus_visuals()
        return zone

    def _visible_scroll_frame(self):
        """The scrollable frame the user is looking at: Settings, the game page, or the library."""
        view = self._visible_view()
        if view == "SETTINGS":
            return getattr(self, "_settings_body", None)
        page = getattr(self, "_game_page", None)
        if page is not None and (view == "DETAIL" or self._focused_zone in ("DETAIL", "CONFIRM")):
            return getattr(page, "_scroll", None)
        return getattr(self, "scrollable_games", None)

    def _scroll_visible_area(self, steps: int):
        frame = self._visible_scroll_frame()
        canvas = getattr(frame, "_parent_canvas", None)
        if canvas:
            canvas.yview_scroll(steps, "units")

    def _scroll_library(self, steps: int):
        canvas = getattr(self.scrollable_games, "_parent_canvas", None)
        if canvas:
            canvas.yview_scroll(steps, "units")

    def _handle_header_action(self, action: str):
        if action == ACTION_LEFT:
            self._focused_header_idx = max(0, self._focused_header_idx - 1)
        elif action == ACTION_RIGHT:
            if self._focused_header_idx == _HEADER_COUNT - 1 and self._enter_notice():
                return
            self._focused_header_idx = min(_HEADER_COUNT - 1, self._focused_header_idx + 1)
        elif action == ACTION_DOWN:
            self._focused_zone = "LIBRARY" if self._empty_folder else "CHIPS"
        elif action == ACTION_UP:
            return
        elif action == ACTION_SELECT:
            self._activate_header()
            return
        elif action == ACTION_BACK:
            if self.search_var.get():
                self.search_var.set("")
            else:
                self._focused_zone = "LIBRARY"
        self._show_moved_focus()

    def _handle_chip_action(self, action: str):
        if action == ACTION_LEFT:
            self._focused_chip_idx = max(0, self._focused_chip_idx - 1)
        elif action == ACTION_RIGHT:
            self._focused_chip_idx = min(_CHIP_COUNT - 1, self._focused_chip_idx + 1)
        elif action == ACTION_UP:
            self._focused_zone = "HEADER"
            self._focused_header_idx = 1
        elif action == ACTION_DOWN:
            self._focused_zone = "LIBRARY"
            self._focused_card_idx = 0
        elif action == ACTION_SELECT:
            self._activate_chip()
            return
        elif action == ACTION_BACK:
            if self.search_var.get():
                self.search_var.set("")
            self._focused_zone = "LIBRARY"
        self._show_moved_focus()

    def _handle_empty_folder_action(self, action: str):
        """The first-run page has one button instead of the library."""
        if action == ACTION_SELECT:
            self._choose_patch_folder()
        elif action == ACTION_UP:
            self._focused_zone = "HEADER"
            self._focused_header_idx = 1
            self._apply_focus_visuals()
        elif action == ACTION_DOWN:
            self._enter_notice()
        elif action in (ACTION_RIGHT, ACTION_BACK):
            self._enter_game_page()

    def _enter_notice(self) -> bool:
        """Give the pad to "Dismiss" on the notice above the hints, when there is one."""
        banner = getattr(self, "config_banner", None)
        if banner is None or not banner.grid_info():
            return False
        self._focused_zone = "NOTICE"
        self._apply_focus_visuals()
        return True

    def _handle_notice_action(self, action: str):
        if action == ACTION_SELECT:
            self._dismiss_config_warning()
        elif action in (ACTION_UP, ACTION_BACK):
            self._focused_zone = "LIBRARY"
            self._apply_focus_visuals()

    def _enter_game_page(self) -> bool:
        """Give the pad to the game page that is open beside the library."""
        if self._game_page is None:
            return False
        self._focused_zone = "DETAIL"
        self._apply_focus_visuals()
        return True

    def _handle_library_action(self, action: str):
        if self._empty_folder:
            self._handle_empty_folder_action(action)
            return
        cards = self._card_entries
        count = len(cards)
        if count == 0:
            if action == ACTION_UP:
                self._focused_zone = "CHIPS"
                self._apply_focus_visuals()
            elif action == ACTION_BACK and self.search_var.get():
                self.search_var.set("")
            elif action == ACTION_DOWN:
                self._enter_notice()
            elif action in (ACTION_RIGHT, ACTION_BACK):
                self._enter_game_page()
            return
        if self._focused_card_idx >= count and getattr(self, "_active_render_job", None):
            # The focused game's card is not drawn yet (rebuild in progress):
            # never let a press land on whichever card is drawn last.
            if action == ACTION_BACK and self.search_var.get():
                self.search_var.set("")
            return
        cols = self._library_columns()
        index = min(self._focused_card_idx, count - 1)
        self._focused_card_idx = index
        row_end = index % cols == cols - 1 or index == count - 1
        if action == ACTION_RIGHT and row_end and self._enter_game_page():
            return
        if action == ACTION_BACK and not self.search_var.get() and self._enter_game_page():
            return
        if action == ACTION_DOWN and index // cols == (count - 1) // cols and self._enter_notice():
            return
        if action == ACTION_LEFT and index > 0:
            self._focused_card_idx = index - 1
        elif action == ACTION_RIGHT and index < count - 1:
            self._focused_card_idx = index + 1
        elif action == ACTION_DOWN:
            self._focused_card_idx = min(count - 1, index + cols)
        elif action == ACTION_UP:
            if index < cols:
                self._focused_zone = "CHIPS"
            else:
                self._focused_card_idx = index - cols
        elif action == ACTION_SELECT:
            opener = cards[self._focused_card_idx].get("open_detail")
            if opener:
                opener()
            return
        elif action == ACTION_QUICK_ACTION:
            entry = cards[self._focused_card_idx]
            self._run_card_primary(entry["app_id"], entry["game_data"])
            return
        elif action == ACTION_BACK and self.search_var.get():
            self.search_var.set("")
        self._show_moved_focus()

    def _handle_settings_action(self, action: str):
        targets = self._settings_targets()
        if not targets:
            if action == ACTION_BACK:
                self._request_close_settings()
            return
        index = min(self._settings_index, len(targets) - 1)
        self._settings_index = index
        if action in (ACTION_UP, ACTION_DOWN, ACTION_BACK):
            # Leaving a field closes the keyboard VNPM opened for it.
            SteamOSHelper.hide_onscreen_keyboard()
        if action == ACTION_UP:
            self._settings_index = max(0, index - 1)
        elif action == ACTION_DOWN:
            self._settings_index = min(len(targets) - 1, index + 1)
        elif action == ACTION_LEFT and index <= 1:
            self._set_connection("local")
            self._settings_index = 0
        elif action == ACTION_RIGHT and index <= 1:
            self._set_connection("smb")
            self._settings_index = 1
        elif action == ACTION_SELECT:
            self._activate_settings()
            return
        elif action == ACTION_BACK:
            self._request_close_settings()
            return
        self._apply_focus_visuals()

    def _show_moved_focus(self) -> None:
        """Paint the focus after a pad or key press moved it, and scroll the list to it.

        Nothing else scrolls the list: a rebuild or Back leaves it where the user put it.
        """
        self._scroll_to_focus = True
        try:
            self._apply_focus_visuals()
        finally:
            self._scroll_to_focus = False

    def _focus_card_of(self, app_id: str) -> None:
        for index, entry in enumerate(self._card_entries):
            if str(entry.get("app_id")) == app_id:
                self._focused_card_idx = index
                self._focused_app_id = app_id
                return

    def _apply_focus_visuals(self, force_all: bool = False):
        """Paints the focus ring for the active zone."""
        if hasattr(self, "update_controller_prompts"):
            self.update_controller_prompts(self._focused_zone)
        self._paint_header_focus()
        self._paint_chip_focus()
        self._paint_card_focus(force_all)
        self._paint_settings_focus()
        self._paint_empty_folder_focus()
        self._paint_notice_focus()

    def _paint_header_focus(self):
        focused = self._focused_zone == "HEADER"
        pairs = (
            (getattr(self, "_search_frame", None), 0),
            (getattr(self, "btn_refresh", None), 1),
            (getattr(self, "btn_add_non_steam", None), 2),
            (getattr(self, "btn_settings", None), 3),
        )
        for widget, index in pairs:
            if widget is None or not widget.winfo_exists():
                continue
            on = focused and self._focused_header_idx == index
            widget.configure(
                border_width=2 if on else 1,
                border_color=focus_color(widget) if on else COLOR_BORDER_2,
            )

    def _paint_empty_folder_focus(self):
        button = getattr(self, "btn_choose_folder", None)
        if button is not None:
            on = self._empty_folder and self._focused_zone == "LIBRARY"
            button.configure(border_width=3 if on else 0, border_color=focus_color(button))

    def _paint_notice_focus(self):
        button = getattr(self, "btn_dismiss_config_warning", None)
        if button is not None:
            on = self._focused_zone == "NOTICE"
            button.configure(border_width=3 if on else 0, border_color=focus_color(button))

    def _paint_chip_focus(self):
        if hasattr(self, "_paint_filter_chips"):
            self._paint_filter_chips()
        focused = self._focused_zone == "CHIPS"
        chip_idx = self._focused_chip_idx
        sort_on = focused and chip_idx == len(FILTER_ORDER)
        view_on = focused and chip_idx == len(FILTER_ORDER) + 1
        for widget, on in ((getattr(self, "_sort_frame", None), sort_on), (getattr(self, "_view_frame", None), view_on)):
            if widget is None or not widget.winfo_exists():
                continue
            widget.configure(
                border_width=2 if on else 1,
                border_color=focus_color(widget) if on else COLOR_BORDER_2,
            )

    def _paint_card_focus(self, force_all: bool):
        cards_live = self._focused_zone == "LIBRARY"
        current = self._focused_card_idx if cards_live else None
        if current is not None and 0 <= current < len(self._card_entries):
            self._focused_app_id = str(self._card_entries[current].get("app_id"))
        previous = getattr(self, "_prev_focused_card_idx", None)
        if force_all or previous is None or not cards_live:
            for idx in range(len(self._card_entries)):
                self._apply_card_visual(idx, is_focused=(idx == current))
        else:
            if previous != current and previous is not None:
                self._apply_card_visual(previous, is_focused=False)
            if current is not None:
                self._apply_card_visual(current, is_focused=True)
        self._prev_focused_card_idx = current

    def _apply_card_visual(self, idx: int, is_focused: bool):
        if not (0 <= idx < len(self._card_entries)):
            return
        card = self._card_entries[idx].get("card")
        if not card or not card.winfo_exists():
            return
        if is_focused:
            card.configure(border_color=COLOR_BORDER_FOCUSED, border_width=2, fg_color=COLOR_ELEVATION_3)
            if self._scroll_to_focus:
                self._scroll_card_into_view(card)
        else:
            card.configure(border_color=COLOR_BORDER_2, border_width=1, fg_color=COLOR_ELEVATION_2)

    def _paint_settings_focus(self):
        if not hasattr(self, "btn_save"):
            return
        targets = self._settings_targets() if self._settings_open else []
        index = self._settings_index
        focused_widget = None
        for pos, widget in enumerate(targets):
            if not widget.winfo_exists():
                continue
            on = self._focused_zone == "SETTINGS" and pos == index
            if on:
                focused_widget = widget
            try:
                widget.configure(
                    border_width=2 if on else 1,
                    border_color=focus_color(widget) if on else COLOR_BORDER_2,
                )
            except Exception:
                pass
        if focused_widget is not None:
            # The Settings list is taller than the window on a Deck: keep the
            # focused item on screen (Save sits in the footer and never scrolls).
            scroll_into_view(getattr(self, "_settings_body", None), focused_widget)

    def _scroll_card_into_view(self, card_widget):
        """Scrolls the library so the focused card stays visible."""
        try:
            canvas = getattr(self.scrollable_games, "_parent_canvas", None)
            if not canvas or not canvas.winfo_exists() or not card_widget.winfo_exists():
                return
            canvas.update_idletasks()
            bbox = canvas.bbox("all")
            if not bbox:
                return
            if not canvas.cget("scrollregion"):
                canvas.configure(scrollregion=bbox)
            canvas_h = canvas.winfo_height() or 500
            total_h = max(bbox[3] - bbox[1], canvas_h, 1)
            if total_h <= canvas_h:
                return
            card_y = card_widget.winfo_y()
            card_h = card_widget.winfo_height() or 270
            viewport_top = canvas.canvasy(0)
            viewport_bottom = canvas.canvasy(canvas_h)
            padding = 20
            if card_y < viewport_top + padding:
                canvas.yview_moveto(max(0.0, card_y - padding) / total_h)
            elif (card_y + card_h) > viewport_bottom - padding:
                target = min(total_h - canvas_h, (card_y + card_h + padding) - canvas_h)
                canvas.yview_moveto(target / total_h)
        except Exception:
            pass
