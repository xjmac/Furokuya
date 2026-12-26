"""
Controller spatial navigation, keyboard binding, and focus management for VNPM.
"""

import logging
import time
import tkinter
from typing import List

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
from .focus import MOVES, Control, Section, ends_row, step
from .library_layout import RING_WIDTH, is_compact
from .mixin_host import MixinHost
from .scroll_focus import scroll_into_view
from .theme import (
    COLOR_BORDER_2,
    COLOR_BORDER_FOCUSED,
    focus_color,
)

logger = logging.getLogger(__name__)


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
        self._show_search_row()

    def _on_search_focused(self, event=None):
        """Search focus opens the on-screen keyboard."""
        returned = self._window_left_in_search
        self._window_left_in_search = False
        if returned and event is not None and event.type == tkinter.EventType.FocusIn:
            return  # The whole window got the focus back; nobody chose the search box.
        self._focus_on("search")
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
        self._show_search_row(wanted=True)
        try:
            entry.focus_set()
        except Exception as ex:
            logger.warning(f"Could not focus the search box: {ex}")
            return
        self._on_search_focused()

    def _search_open(self) -> bool:
        return bool(self.search_row.grid_info())

    def _show_search_row(self, wanted: bool = False) -> None:
        """The search box shows while someone types in it, and for as long as it holds a text."""
        in_use = wanted or bool(self.search_var.get()) or self._search_has_keyboard() or self._window_left_in_search
        shown = in_use and self._library_bar_shown
        if shown == self._search_open():
            return
        if shown:
            margin = 24 if is_compact(self.winfo_width() / self.search_row._get_widget_scaling()) else 32
            self.search_row.grid(row=1, column=0, sticky="ew", padx=margin, pady=(0, 8))
            self.update_idletasks()  # Tk gives the focus to no field that is not shown yet
            self.btn_search.configure(border_width=0)
        else:
            self.search_row.grid_remove()
        self._paint_section_focus()

    def _end_search(self) -> None:
        """The cross beside the search box."""
        self.search_var.set("")
        self._window_left_in_search = False
        SteamOSHelper.hide_onscreen_keyboard()
        self._search_osk_at = None
        self.focus_set()
        self._show_search_row()

    def _on_search_hint_clicked(self, event=None):
        self._focus_search()
        return "break"  # customtkinter would give the clicked label the focus

    def _on_search_submit(self):
        """Leaves search and returns to the posters."""
        SteamOSHelper.hide_onscreen_keyboard()
        self._search_osk_at = None
        self.focus_set()
        self._focused_zone = "LIBRARY"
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
        self._focus_on(f"filter {nxt}")
        self._select_filter(nxt)

    def _cycle_sort(self):
        current = self._canonical_sort()
        index = SORT_ORDER.index(current)
        self.sort_var.set(SORT_ORDER[(index + 1) % len(SORT_ORDER)])
        self._apply_filters_and_render()

    def _switch_view(self):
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
            self._focused_name() != "search"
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
            if view != "LIBRARY" or self._empty_folder:
                logger.debug("Ignored %s: the library header is not shown", action)
                return
            if action == ACTION_SEARCH:
                self._focus_search()
            else:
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

    def _shown_sections(self) -> List[Section]:
        return [section for section in self._library_sections() if section.shown]

    def _index_in(self, section: Section) -> int:
        return getattr(self, section.remembers) if section.remembers else 0

    def _focused_name(self, zone: str = "") -> str:
        """The control of the library view that has the focus, or would have it in ``zone``. Empty when none has it."""
        for section in self._shown_sections():
            index = self._index_in(section)
            if section.zone == (zone or self._focused_zone) and 0 <= index < len(section.controls):
                return section.controls[index].name
        return ""

    def _focus_on(self, name: str) -> None:
        """Give the focus to a control of the library view, wherever it stands."""
        for section in self._shown_sections():
            for index, control in enumerate(section.controls):
                if control.name == name:
                    self._focused_zone = section.zone
                    if section.remembers:
                        setattr(self, section.remembers, index)
                    return

    def _handle_library_action(self, action: str):
        """A press while the library is shown: on its bar, its games or the notices below them."""
        sections = self._shown_sections()
        section = next(
            (one for one in sections if one.zone == self._focused_zone),
            next(one for one in sections if one.zone == "LIBRARY"),
        )
        count = len(section.controls)
        if section.zone == "LIBRARY" and count and not self._empty_folder:
            if self._focused_card_idx >= count and getattr(self, "_active_render_job", None):
                # The focused game's card is not drawn yet (rebuild in progress):
                # never let a press land on whichever card is drawn last.
                if action == ACTION_BACK and self.search_var.get():
                    self.search_var.set("")
                return
            self._focused_card_idx = min(self._focused_card_idx, count - 1)
        if action in MOVES:
            self._move_focus(sections, section, action)
        elif action == ACTION_BACK:
            self._leave_section(section)
        elif count and action == ACTION_SELECT:
            section.controls[self._index_in(section)].press()
        elif count and action == ACTION_QUICK_ACTION and section.zone == "LIBRARY" and not self._empty_folder:
            entry = self._card_entries[self._focused_card_idx]
            self._run_card_primary(entry["app_id"], entry["game_data"])
        else:
            self._show_moved_focus()

    def _move_focus(self, sections: List[Section], section: Section, action: str) -> None:
        index = self._index_in(section)
        if action == ACTION_RIGHT and section.beside and ends_row(section.rows, index) and section.beside():
            return
        target = step(section.rows, index, action)
        if target is None and action in (ACTION_UP, ACTION_DOWN):
            next_to_it = sections.index(section) + (1 if action == ACTION_DOWN else -1)
            if 0 <= next_to_it < len(sections):
                section = sections[next_to_it]
                self._focused_zone = section.zone
                target = section.lands_on.get(action)
            elif action == ACTION_DOWN and section.controls:
                target = len(section.controls) - 1
        if target is not None and section.remembers:
            setattr(self, section.remembers, target)
        self._show_moved_focus()

    def _leave_section(self, section: Section) -> None:
        """B clears the search first. After that it leads back to the games, and from them to an open game page."""
        first_run = section.zone == "LIBRARY" and self._empty_folder
        searched = bool(self.search_var.get()) and section.zone != "NOTICE" and not first_run
        if searched:
            self.search_var.set("")
        elif section.zone == "LIBRARY" and self._enter_game_page():
            return
        if not searched:
            self._focused_zone = "LIBRARY"
        self._show_moved_focus()

    def _enter_notice(self) -> bool:
        """Give the pad to the button of the notice above the hints, when there is one."""
        if not self._notice_shown():
            return False
        self._focused_zone = "NOTICE"
        self._apply_focus_visuals()
        return True

    def _notice_controls(self) -> List[Control]:
        """The buttons of the notices that are shown, from top to bottom."""
        return [
            Control(name, strip.button, strip.button.invoke, (3, 0))
            for name, strip in (("problem", self.status_strip), ("settings file", self.config_banner))
            if strip.grid_info() and strip.action_text
        ]

    def _notice_shown(self) -> bool:
        return bool(self._notice_controls())

    def _enter_game_page(self) -> bool:
        """Give the pad to the game page that is open beside the library."""
        if self._game_page is None:
            return False
        self._focused_zone = "DETAIL"
        self._apply_focus_visuals()
        return True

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
        on_connection = targets[index] in (self._chip_local, self._chip_network)
        if action in (ACTION_UP, ACTION_DOWN):
            target = step(self._settings_rows(), index, action)
            self._settings_index = index if target is None else target
        elif action in (ACTION_LEFT, ACTION_RIGHT) and on_connection:
            self._set_connection("local" if action == ACTION_LEFT else "smb")
            chip = self._chip_local if action == ACTION_LEFT else self._chip_network
            self._settings_index = targets.index(chip)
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
        self._paint_filter_chips()
        self._paint_section_focus()
        self._paint_card_focus(force_all)
        self._paint_settings_focus()

    def _paint_section_focus(self):
        """The ring on the controls around the games. The games are painted on their own: there can be hundreds."""
        for section in self._library_sections(games=False):
            focused = self._index_in(section) if section.shown and section.zone == self._focused_zone else None
            for index, control in enumerate(section.controls):
                if control.widget is None or not control.widget.winfo_exists():
                    continue
                on = index == focused
                control.widget.configure(
                    border_width=control.ring[0] if on else control.ring[1],
                    border_color=focus_color(control.widget) if on else COLOR_BORDER_2,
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
        ring = self._card_entries[idx].get("ring") or card
        ring.configure(border_color=COLOR_BORDER_FOCUSED, border_width=RING_WIDTH if is_focused else 0)
        if is_focused and self._scroll_to_focus:
            self._scroll_card_into_view(card)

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
