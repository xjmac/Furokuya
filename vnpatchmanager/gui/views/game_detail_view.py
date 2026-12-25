"""
In-window game page. Wide windows keep the library beside it.
Game Mode and narrow windows replace the library and pin the primary action.
"""

import logging
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Tuple
import customtkinter as ctk

from ...disk_space import format_bytes
from ...left_copies import describe_left_copies
from ...types import LibraryGame, LibraryStatusInfo, PatchData, VNInfo
from ...vndb_scanner import VNDBScanner

from ...controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_RIGHT,
    ACTION_SELECT,
    ACTION_UP,
)
from ..dialogs import wrap_to_parent
from .. import dialogs, patch_question
from ..links import open_link
from ..scroll_focus import held_in_place, is_in_view, place_at, place_in_view, scroll_into_view
from ..status import show_backup_mark, status_color, status_word
from ..theme import (
    COLOR_BORDER_2,
    COLOR_BORDER_FOCUSED,
    COLOR_ELEVATION_1,
    COLOR_ELEVATION_2,
    COLOR_ELEVATION_3,
    COLOR_PRIMARY_BLUE,
    COLOR_PRIMARY_HOVER,
    COLOR_STATUS_BACKUP,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    HERO_BANNER_SIZE,
    MIN_TOUCH_TARGET,
)

logger = logging.getLogger(__name__)

_STEAM_CLOSED_NOTE = (
    "Steam must be closed for this: if it is running, VNPM asks to exit it first "
    "(in Game Mode the change waits until Steam is closed)."
)


# Screens at most this tall (the Deck is 800) get a collapsed synopsis.
SHORT_SCREEN_HEIGHT = 850
SYNOPSIS_COLLAPSED_CHARS = 170


def screen_is_short(widget: Any) -> bool:
    try:
        return int(widget.winfo_screenheight()) <= SHORT_SCREEN_HEIGHT
    except Exception:
        return False


APPLY = "Apply patch"
# So long "Apply patch" takes no press where it came up under a finger, or right after the press that opened the page.
NEW_APPLY_PAUSE_MS = 600
STORAGE_ROW = 3
SYNOPSIS_ROW = 4
PANEL_HERO_WIDTH = 400
STEAM_RESTORE_MEASURING = "\n\nMeasuring the install to show the free space it needs…"
BACKUP_UNREADABLE_NOTE = (
    "VNPM cannot read the backup of this game right now. Check that its drive works, then scan again. "
    "Until then VNPM does not patch or restore it."
)
EXTRA_LINES = 4  # the free space the restore needs, on a drive where it may not be enough
LUNA_SWITCH_CHECKING = "Use LunaTranslator in Steam (checking…)"
# How often the page looks for a finished background check (Tk thread).
_WORKER_POLL_MS = 30


def _steam_restore_intro(name: str) -> str:
    return (
        f"This removes the patch files from {name}, then starts a Steam file check "
        "that downloads the original files again. The patch will be gone."
    )


def _steam_restore_space_text(install_path: Any) -> str:
    """The free-space part of the Restore via Steam confirm ("" when unknown).

    Walks the whole install, so the game page runs it on a worker thread.
    """
    if not install_path:
        return ""
    from ...patch_execution import PatchExecutionEngine

    try:
        needed, free = PatchExecutionEngine.steam_restore_space(install_path)
    except OSError:
        logger.warning("Could not measure the install for the Steam restore confirm", exc_info=True)
        return ""
    space = (
        f"\n\nVNPM first stages a copy of the install. This can need up to "
        f"{format_bytes(needed)} free on the game's drive"
    )
    if free is None:
        return space + "."
    space += f" ({format_bytes(free)} free now)."
    if free < needed:
        space += " That may not be enough if the drive cannot hardlink files (exFAT, FAT)."
    return space


def _steam_restore_body(name: str, install_path: Any) -> str:
    """Confirm text for Restore via Steam, with the free space the stage can need."""
    return _steam_restore_intro(name) + _steam_restore_space_text(install_path)


def _vndb_url(status_info: LibraryStatusInfo) -> Optional[str]:
    vn_info: VNInfo = status_info.get("vn_info") or {}
    url = vn_info.get("vndb_url")
    if url:
        return url
    vn_id = vn_info.get("vn_id")
    if vn_id:
        return f"https://vndb.org/{vn_id}"
    return None


class PageView(NamedTuple):
    """What the user sees of a page, for the one that takes its place (``GamePage.take_over``)."""

    focus: Tuple[List[str], int]
    focus_in_sight: bool
    pinned: bool
    scrolled: float
    places: Dict[str, int]  # of the buttons in sight, from top to bottom
    left_copies: List[str]
    synopsis_open: bool
    details_open: bool
    apply_waits: bool


class GamePage(ctk.CTkFrame):
    """Game page embedded in the library window."""

    def __init__(
        self,
        parent: Any,
        app_id: str,
        game_data: LibraryGame,
        status_info: LibraryStatusInfo,
        on_back: Optional[Callable[[], None]] = None,
        pinned: bool = False,
        host: Optional[Any] = None,
    ):
        super().__init__(parent, fg_color=COLOR_ELEVATION_1, corner_radius=0)
        self.parent = host if host is not None else parent
        self.app_id = str(app_id)
        self.game_data = game_data
        self.status_info = status_info
        self.on_back = on_back
        self.pinned = pinned
        # The panel beside the library is narrower than the banner.
        width, height = HERO_BANNER_SIZE
        self._hero_size = (width, height) if pinned else (PANEL_HERO_WIDTH, height * PANEL_HERO_WIDTH // width)
        self._action_buttons: List[Any] = []
        self._focused_btn_idx = 0
        self.confirming = False
        self._confirm: Optional[dialogs.ButtonDialog] = None
        # Set by the window when it has news for this page that waits for the answer.
        self.refresh_due = False
        self.game_gone = False
        self._details_open = False
        self._details_body = None
        self._destroyed = False
        self._apply_waits = False
        # Luna state read off the Tk thread; None until the check has finished.
        self._luna_state: Optional[Dict[str, Any]] = None
        self._confirm_body_label: Any = None
        self._confirm_token = 0
        # What VNDB says about this novel. The page never waits for it.
        self._vndb = getattr(self.parent, "vndb_scanner", None)
        self._vn_id = str((status_info.get("vn_info") or {}).get("vn_id") or "")
        self._vn_details: Dict[str, Any] = {}
        if self._vn_id and isinstance(self._vndb, VNDBScanner):
            self._vn_details = self._vndb.stored_details(self._vn_id)
        self._synopsis_box: Any = None
        self._btn_synopsis_more: Any = None
        self._build()
        self._ask_vndb()

    def destroy(self):
        self._destroyed = True
        if self._confirm is not None:
            # The question belongs to this page; nobody is left to answer it to.
            self._confirm.close()
            self._confirm_closed()
        super().destroy()

    def _run_off_tk(self, work: Callable[[], Any], on_done: Callable[[Any], None], name: str) -> threading.Event:
        """Run ``work`` on a worker thread, then ``on_done(result)`` on the Tk thread.

        Steam files, Proton prefixes and big installs can sit on slow or hung
        mounts, so the page never reads them on the Tk thread. ``on_done`` is
        skipped when the page was closed meanwhile or ``work`` failed.
        Returns an event that is set once ``on_done`` ran or was skipped.
        """
        box: Dict[str, Any] = {}
        finished = threading.Event()
        handled = threading.Event()
        # The worker reaches ``work`` (and through it the page, with its Tk
        # fonts and images) only through this list, and lets go before it
        # signals. The Tk thread clears the list, so the last reference is
        # always dropped there: a Tk object freed on the worker would call
        # into Tcl from the wrong thread.
        holder: List[Callable[[], Any]] = [work]
        del work

        def _work() -> None:
            fn: Optional[Callable[[], Any]] = holder[0]
            try:
                box["value"] = fn()  # type: ignore[misc]
            except Exception:
                logger.warning("Game page background check %s failed", name, exc_info=True)
            finally:
                fn = None
                finished.set()

        try:
            root = self.winfo_toplevel()
        except Exception:
            handled.set()
            return handled

        def _poll() -> None:
            if not finished.is_set():
                try:
                    root.after(_WORKER_POLL_MS, _poll)
                except Exception:
                    handled.set()
                return
            holder.clear()
            try:
                if not self._destroyed and "value" in box:
                    on_done(box["value"])
            except Exception:
                logger.error("Game page update after %s failed", name, exc_info=True)
            finally:
                handled.set()

        threading.Thread(target=_work, name=f"VNPMGamePage-{name}", daemon=True).start()
        root.after(_WORKER_POLL_MS, _poll)
        return handled

    def _build(self):
        for child in self.winfo_children():
            child.destroy()
        self._action_buttons = []
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        bar = ctk.CTkFrame(self, fg_color=COLOR_ELEVATION_1, height=56, corner_radius=0)
        bar.grid(row=0, column=0, sticky="ew")
        bar.grid_columnconfigure(1, weight=1)
        ctk.CTkButton(
            bar,
            text="Back",
            width=72,
            height=MIN_TOUCH_TARGET,
            fg_color="transparent",
            hover_color=COLOR_ELEVATION_2,
            text_color=COLOR_TEXT_PRIMARY,
            command=self._go_back,
        ).grid(row=0, column=0, padx=8, pady=6)
        self.lbl_title = ctk.CTkLabel(
            bar,
            text=self.game_data.get("name", "Visual novel"),
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
            justify="left",
            wraplength=300,
        )
        self.lbl_title.grid(row=0, column=1, sticky="ew", padx=4, pady=4)
        wrap_to_parent(self.lbl_title, padding=104)  # the Back button and the gaps

        scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        scroll.grid(row=1, column=0, sticky="nsew")
        scroll.grid_columnconfigure(0, weight=1)
        self._scroll = scroll

        self._build_hero(scroll)
        self._build_status(scroll)
        self._build_patch_notes(scroll)
        self._build_storage_notes(scroll)
        self._build_synopsis(scroll)
        self._build_actions(scroll)

        word = status_word(self.status_info)
        primary = self._primary_spec(word)
        if self.pinned and primary:
            foot = ctk.CTkFrame(self, fg_color=COLOR_ELEVATION_1, corner_radius=0)
            foot.grid(row=2, column=0, sticky="ew")
            button = self._make_primary(foot, primary)
            button.pack(fill="x", padx=16, pady=12)
            self._action_buttons.insert(0, self._action_buttons.pop())
        self._paint_button_focus()

    def _build_hero(self, parent):
        cover_mgr = getattr(self.parent, "cover_manager", None)
        image = None
        title = self.game_data.get("name", "")
        # The Steam library cache is searched on a worker (below), never here.
        searchable = cover_mgr is not None and getattr(cover_mgr, "hero_needs_steam_lookup", None) is not None
        if cover_mgr is not None and hasattr(cover_mgr, "get_hero_image"):
            kwargs: Dict[str, Any] = {"title": title, "size": self._hero_size, "game_data": self.game_data}
            if searchable:
                kwargs["search_steam"] = False
            candidate = cover_mgr.get_hero_image(self.app_id, **kwargs)
            if isinstance(candidate, ctk.CTkImage):
                image = candidate
        if image is None and cover_mgr is not None and hasattr(cover_mgr, "get_cover_image"):
            candidate = cover_mgr.get_cover_image(self.app_id, title=title, size=self._hero_size)
            if isinstance(candidate, ctk.CTkImage):
                image = candidate
        self._hero_label = None
        if image is not None:
            label = ctk.CTkLabel(parent, text="", image=image)
            label._keep_image = image
            label.grid(row=0, column=0, sticky="ew", pady=(0, 8))
            self._hero_label = label
        if searchable and cover_mgr is not None and cover_mgr.hero_needs_steam_lookup(self.app_id) is True:
            from ...cover_art_manager import CoverArtManager

            # Plain values only: the worker must hold no Tk object.
            app_id = self.app_id
            hero_path = cover_mgr.get_cached_hero_path(app_id)
            scanner = getattr(self.parent, "steam_scanner", None)

            def _find_hero() -> bool:
                getter = getattr(scanner, "get_steam_root", None)
                root = getter() if getter is not None else None
                root_path = Path(root) if isinstance(root, (str, Path)) and str(root) else None
                return CoverArtManager.find_steam_library_hero(app_id, root_path, hero_path) is True

            self._run_off_tk(
                _find_hero,
                lambda found: self._show_found_hero(parent, cover_mgr, title, found),
                "hero",
            )

    def _show_found_hero(self, parent, cover_mgr, title: str, found: bool) -> None:
        """Swap in the hero the worker copied from Steam's library cache."""
        cover_mgr.note_steam_hero_search(self.app_id, found)
        if not found:
            return
        image = cover_mgr.get_hero_image(
            self.app_id, title=title, size=self._hero_size, game_data=self.game_data, search_steam=False
        )
        if not isinstance(image, ctk.CTkImage):
            return
        label = getattr(self, "_hero_label", None)
        if label is None or not label.winfo_exists():
            label = ctk.CTkLabel(parent, text="")
            label.grid(row=0, column=0, sticky="ew", pady=(0, 8))
            self._hero_label = label
        label.configure(image=image)
        label._keep_image = image

    def _build_status(self, parent):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.grid(row=1, column=0, sticky="ew", padx=16, pady=(8, 0))
        word = status_word(self.status_info)
        ctk.CTkLabel(
            row,
            text=word,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=status_color(self.status_info),
        ).pack(side="left")
        if show_backup_mark(self.status_info):
            ctk.CTkLabel(
                row,
                text="Backup",
                font=ctk.CTkFont(size=12),
                text_color=COLOR_STATUS_BACKUP,
            ).pack(side="left", padx=(8, 0))
        rating = (self.status_info.get("vn_info") or {}).get("rating") or self.status_info.get("rating")
        if rating:
            ctk.CTkLabel(
                row,
                text=f"{float(rating):.1f}",
                font=ctk.CTkFont(size=13),
                text_color=COLOR_TEXT_MUTED,
            ).pack(side="right")

    def _patch_note(self) -> str:
        """What the user should know about the patch before applying it."""
        note = getattr(getattr(self.parent, "repo", None), "unused_note", None)
        text = note(self.app_id) if note is not None else ""
        return text if isinstance(text, str) else ""

    def _build_patch_notes(self, parent):
        self.lbl_patch_note = None
        text = self._patch_note()
        if text:
            self.lbl_patch_note = ctk.CTkLabel(
                parent, text=text, font=ctk.CTkFont(size=13), text_color=COLOR_TEXT_SECONDARY,
                wraplength=380, justify="left", anchor="w",
            )
            self.lbl_patch_note.grid(row=2, column=0, sticky="ew", padx=16, pady=(8, 0))
            wrap_to_parent(self.lbl_patch_note, padding=32)

    def _build_storage_notes(self, parent):
        """What the user should know about the backup and the copies VNPM left on the drive."""
        self._storage_notes = ctk.CTkFrame(parent, fg_color="transparent", height=0)
        self._left_copies: List[str] = []
        self._left_copy_labels: List[Any] = []
        if self.status_info.get("backup_unreadable"):
            self._add_storage_note(BACKUP_UNREADABLE_NOTE)
        path = self.game_data.get("path")
        if path:

            def look() -> List[str]:
                try:
                    return describe_left_copies(path)
                except OSError as exc:  # no note then, also not the one of the page before
                    logger.warning("The copies VNPM left of this game could not be measured: %s", exc)
                    return []

            self.storage_looked_up = self._run_off_tk(look, self._show_left_copies, "left copies")

    def _show_left_copies(self, texts: List[str]) -> None:
        """Measuring them can take long, so a finger may be on its way to a button by now."""
        if texts != self._left_copies:
            with held_in_place(self._scroll, STORAGE_ROW, self._action_buttons):
                self._fill_left_copies(texts)

    def _fill_left_copies(self, texts: List[str]) -> None:
        for label in self._left_copy_labels:
            label.destroy()
        self._left_copies = texts
        self._left_copy_labels = [self._add_storage_note(text) for text in texts]
        if not self._storage_notes.winfo_children():
            self._storage_notes.grid_remove()

    def _add_storage_note(self, text: str) -> Any:
        label = ctk.CTkLabel(
            self._storage_notes, text=text, font=ctk.CTkFont(size=13), text_color=COLOR_TEXT_SECONDARY,
            wraplength=380, justify="left", anchor="w",
        )
        label.pack(fill="x", pady=(8, 0))
        wrap_to_parent(label)
        self._storage_notes.grid(row=STORAGE_ROW, column=0, sticky="new", padx=16)
        return label

    def _build_patch_questions(self, parent):
        """A line and a button for each patch that may be for this game."""
        finder = getattr(getattr(self.parent, "repo", None), "questions_for", None)
        questions = finder(self.app_id) if finder is not None else []
        for question in questions if isinstance(questions, list) else []:
            label = ctk.CTkLabel(
                parent, text=patch_question.describe(question), font=ctk.CTkFont(size=13),
                text_color=COLOR_TEXT_SECONDARY, wraplength=380, justify="left", anchor="w",
            )
            label.pack(fill="x", pady=(8, 0))
            wrap_to_parent(label)
            text = "Choose its game" if question["answer"] is None else "Change that"
            self._row_button(
                parent, text, lambda q=question: patch_question.ask(self.parent, q), name=f"question {question['patch']}"
            )

    def _novel(self) -> Mapping[str, Any]:
        """Developer, release, length and synopsis: the latest VNPM has."""
        return self._vn_details or self.status_info.get("vn_info") or {}

    def _ask_vndb(self) -> None:
        """Get the details of this novel when they are missing or old, on a worker."""
        scanner, vn_id = self._vndb, self._vn_id
        if vn_id and isinstance(scanner, VNDBScanner) and scanner.details_outdated(vn_id):
            self.details_asked = self._run_off_tk(lambda: scanner.load_details(vn_id), self._show_vn_details, "details")

    def _show_vn_details(self, details: Optional[Dict[str, Any]]) -> None:
        """The answer of VNDB, for the page that asked. Neither the focus nor an open question changes."""
        if not details:
            return
        before = self._novel().get("description")
        self._vn_details = details
        if self._details_open:
            self._fill_details()
        if details.get("description") == before:
            return
        buttons, index = self._action_buttons, self._focused_btn_idx
        focused = buttons[index] if 0 <= index < len(buttons) else None
        in_sight = focused is not None and is_in_view(self._scroll, focused)
        old_more = self._btn_synopsis_more
        with held_in_place(self._scroll, SYNOPSIS_ROW, [button for button in buttons if button is not old_more]):
            if self._synopsis_box is not None:
                if old_more in buttons:
                    buttons.remove(old_more)
                self._synopsis_box.destroy()
                self._synopsis_box = self._btn_synopsis_more = None
            self._build_synopsis(self._scroll)
        more = self._btn_synopsis_more
        if more is not None:
            # Where a page that had the text from the start has it.
            after_primary = self.pinned and self._primary_spec(status_word(self.status_info)) is not None
            buttons.insert(1 if after_primary else 0, buttons.pop())
        if focused in buttons:
            self._focused_btn_idx = buttons.index(focused)
        elif focused is not None:
            self._focused_btn_idx = buttons.index(more) if more is not None else 0
            self._paint_button_focus()
        if in_sight:
            scroll_into_view(self._scroll, buttons[self._focused_btn_idx])

    def _build_synopsis(self, parent):
        text = (self._novel().get("description") or "").strip()
        if not text:
            return
        self._synopsis_full = text
        # A long synopsis pushes every action below the fold on a short
        # screen: show a few lines with a pad-reachable More toggle.
        self._synopsis_collapsible = screen_is_short(self) and len(text) > SYNOPSIS_COLLAPSED_CHARS
        self._synopsis_expanded = not self._synopsis_collapsible
        box = self._synopsis_box = ctk.CTkFrame(parent, fg_color="transparent")
        box.grid(row=SYNOPSIS_ROW, column=0, sticky="new", padx=16, pady=(8, 8))
        self._lbl_synopsis = ctk.CTkLabel(
            box,
            text=self._synopsis_text(),
            font=ctk.CTkFont(size=13),
            text_color=COLOR_TEXT_SECONDARY,
            wraplength=380,
            justify="left",
            anchor="w",
        )
        self._lbl_synopsis.pack(fill="x")
        wrap_to_parent(self._lbl_synopsis)
        self._btn_synopsis_more = None
        if self._synopsis_collapsible:
            self._btn_synopsis_more = self._row_button(box, "More", self._toggle_synopsis, name="synopsis")

    def _synopsis_text(self) -> str:
        text = getattr(self, "_synopsis_full", "")
        if getattr(self, "_synopsis_expanded", True) or len(text) <= SYNOPSIS_COLLAPSED_CHARS:
            return text
        cut = text[:SYNOPSIS_COLLAPSED_CHARS].rsplit(" ", 1)[0].rstrip(" ,.;:")
        return cut + "…"

    def _toggle_synopsis(self):
        self._synopsis_expanded = not self._synopsis_expanded
        self._lbl_synopsis.configure(text=self._synopsis_text())
        if self._btn_synopsis_more is not None:
            self._btn_synopsis_more.configure(text="Less" if self._synopsis_expanded else "More")

    def _primary_spec(self, word: str) -> Optional[Tuple[str, Callable[[], None]]]:
        if word == "Ready":
            return (APPLY, self._apply)
        if word == "Patched":
            return ("Re-apply", self._reapply)
        if word == "Missing" and _vndb_url(self.status_info):
            return ("Get the patch", self._open_vndb)
        return None

    def _make_primary(self, parent, spec):
        text, command = spec
        button = ctk.CTkButton(
            parent,
            text=text,
            height=48,
            font=ctk.CTkFont(size=15, weight="bold"),
            fg_color=COLOR_PRIMARY_BLUE,
            hover_color=COLOR_PRIMARY_HOVER,
            command=command,
        )
        button._action_name = text
        self._action_buttons.append(button)
        return button

    def _row_button(self, parent, text, command, enabled: bool = True, name: str = ""):
        """``name`` tells the button apart on the next page when its text does not (``restore_focus``)."""
        button = ctk.CTkButton(
            parent,
            text=text,
            height=MIN_TOUCH_TARGET,
            anchor="w",
            font=ctk.CTkFont(size=15),
            fg_color=COLOR_ELEVATION_2,
            hover_color=COLOR_ELEVATION_3,
            border_width=1,
            border_color=COLOR_BORDER_2,
            text_color=COLOR_TEXT_PRIMARY,
            command=command,
            state="normal" if enabled else "disabled",
        )
        button.pack(fill="x", pady=4)
        button._action_name = name or text
        self._action_buttons.append(button)
        return button

    def _build_actions(self, parent):
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.grid(row=5, column=0, sticky="ew", padx=16, pady=(4, 12))
        word = status_word(self.status_info)
        primary = self._primary_spec(word)
        if primary and not self.pinned:
            self._make_primary(box, primary).pack(fill="x", pady=(0, 8))
        self._build_patch_questions(box)
        if self.status_info.get("has_clean_backup"):
            self._row_button(box, "Restore backup", self._ask_restore)
        self._build_luna_actions(box)
        self._row_button(box, "Fix video", self._fix_video)
        self._row_button(box, "Artwork", self._artwork)
        if _vndb_url(self.status_info):
            self._row_button(box, "Open on VNDB", self._open_vndb)
        installed = self.status_info.get("is_installed", True)
        if installed and not self.game_data.get("is_non_steam"):
            self._row_button(box, "Restore via Steam", self._steam_restore)
        if self.game_data.get("is_non_steam"):
            self._row_button(box, "Remove from Steam", self._ask_remove)
        self._row_button(box, "Details", self._toggle_details)
        self._details_body = ctk.CTkFrame(box, fg_color="transparent")

    def _luna_can_launch(self) -> bool:
        try:
            from ...luna import can_launch_with_luna

            return can_launch_with_luna(self.app_id, self.game_data)
        except Exception:
            return False

    def _luna_is_installed(self) -> bool:
        try:
            from ...luna import luna_is_installed

            return luna_is_installed()
        except Exception:
            return False

    def _read_luna_state(self) -> Dict[str, Any]:
        """Everything the Luna row shows. Reads Steam files: runs on a worker, never on the Tk thread."""
        try:
            from ...luna import remember_protontricks_command

            # Stored for the luna-launch wrapper Steam starts with its own PATH.
            remember_protontricks_command()
        except Exception:
            logger.debug("Could not store the protontricks-launch command", exc_info=True)
        can_launch = self._luna_can_launch()
        option_on, unreadable = self._luna_option_state()
        installed = self._luna_is_installed()
        return {
            "can_launch": can_launch,
            "option_on": option_on,
            "unreadable": unreadable,
            "installed": installed,
            "switch_text": self._luna_switch_text(unreadable=unreadable),
        }

    def _luna_option_enabled(self) -> bool:
        # Called through the class so test stand-ins without the method work.
        enabled, unreadable = GamePage._luna_option_state(self)
        if unreadable:
            self._luna_option_unreadable = True
        return enabled

    def _luna_option_state(self) -> Tuple[bool, bool]:
        """(wrapper is in the launch option, the launch options could not be read)."""
        try:
            from ...luna import luna_wrapper_path
            from ...steam_launch_options import read_luna_launch_option
            from ...steam_scanner import SteamScanner

            # Read the real option even without Luna installed, so a leftover
            # wrapper shows as On and can be switched off.
            if not str(self.app_id).isdigit():
                return False, False
            steam_root = None
            getter = getattr(self.parent, "steam_scanner", None)
            if getter is not None and hasattr(getter, "get_steam_root"):
                steam_root = getter.get_steam_root()
            if steam_root is None:
                steam_root = SteamScanner.get_steam_root()
            enabled = read_luna_launch_option(
                self.app_id,
                wrapper_path=luna_wrapper_path(),
                is_non_steam=bool(self.game_data.get("is_non_steam")),
                steam_root=steam_root,
            )
            return bool(enabled), False
        except Exception as exc:
            logger.warning("Could not read the Steam launch options for %s: %s", self.app_id, exc, exc_info=True)
            return False, True

    def _luna_switch_text(self, unreadable: Optional[bool] = None) -> str:
        """Switch label, with the pending state when a Game Mode change waits for Steam to close."""
        base = "Use LunaTranslator in Steam"
        if unreadable is None:
            unreadable = bool(getattr(self, "_luna_option_unreadable", False))
        if unreadable:
            base += " (could not read Steam launch options)"
        try:
            from ... import steam_guard

            old_app_id = str((getattr(self, "game_data", None) or {}).get("old_app_id") or "")
            pending = steam_guard.pending_for_app(str(self.app_id), old_app_id=old_app_id)
        except Exception:
            return base
        if not pending:
            return base
        wanted = "on" if pending[-1].get("enabled") else "off"
        return f"{base} ({wanted}: {steam_guard.PENDING_LABEL})"

    def _build_luna_actions(self, parent):
        # Both controls start disabled; a worker reads the Proton prefix and
        # the Steam launch options (localconfig.vdf can be several MB), then
        # _show_luna_state fills them in on the Tk thread.
        self._btn_luna_launch = self._row_button(
            parent,
            "Launch with LunaTranslator",
            self._launch_luna,
            enabled=False,
        )
        self._luna_toggle_guard = True
        self._luna_option_unreadable = False
        # The ring frame shows the pad focus; the switch is in the focus order
        # right after the Luna launch button.
        switch_ring = ctk.CTkFrame(
            parent, fg_color="transparent", border_width=1, border_color=COLOR_BORDER_2, corner_radius=8
        )
        switch_ring.pack(fill="x", pady=4)
        self.switch_luna_steam = ctk.CTkSwitch(
            switch_ring,
            text=LUNA_SWITCH_CHECKING,
            font=ctk.CTkFont(size=15),
            text_color=COLOR_TEXT_PRIMARY,
            progress_color=COLOR_PRIMARY_BLUE,
            command=self._on_luna_option_toggle,
        )
        self.switch_luna_steam.deselect()
        self.switch_luna_steam.configure(state="disabled")
        self.switch_luna_steam.pack(fill="x", padx=10, pady=8)
        self.switch_luna_steam._focus_ring = switch_ring
        self.switch_luna_steam._action_name = "luna option"
        self._action_buttons.append(self.switch_luna_steam)
        self._luna_toggle_guard = False
        self.luna_state_ready = self._run_off_tk(self._read_luna_state, self._show_luna_state, "luna")

    def _show_luna_state(self, state: Dict[str, Any]) -> None:
        """Fill in the Luna row from the worker's reading (Tk thread)."""
        self._luna_state = state
        self._luna_option_unreadable = bool(state.get("unreadable"))
        self._btn_luna_launch.configure(state="normal" if state.get("can_launch") else "disabled")
        option_on = bool(state.get("option_on"))
        self.switch_luna_steam.configure(state="normal")  # customtkinter 5 does not change a disabled switch
        self._luna_toggle_guard = True
        try:
            if option_on:
                self.switch_luna_steam.select()
            else:
                self.switch_luna_steam.deselect()
        finally:
            self._luna_toggle_guard = False
        # Without Luna the switch can only turn a leftover option off.
        can_toggle = str(self.app_id).isdigit() and (option_on or bool(state.get("installed")))
        self.switch_luna_steam.configure(
            text=str(state.get("switch_text") or ""),
            state="normal" if can_toggle else "disabled",
        )

    def _launch_luna(self):
        # The press uses the state the worker read; run_luna_launch checks
        # again off the Tk thread before it starts anything.
        state = self._luna_state
        if not state or not state.get("can_launch"):
            return
        runner = getattr(self.parent, "run_luna_launch", None)
        if runner:
            runner(self.app_id, self.game_data)

    def _on_luna_option_toggle(self):
        if getattr(self, "_luna_toggle_guard", False):
            return
        if self.switch_luna_steam.cget("state") == "disabled":
            return
        wanted = bool(self.switch_luna_steam.get())
        self._luna_toggle_guard = True
        try:
            if wanted:
                self.switch_luna_steam.deselect()
            else:
                self.switch_luna_steam.select()
        finally:
            self._luna_toggle_guard = False
        if wanted:
            self._open_confirm(
                "Write launch option",
                "This writes a Steam launch option so Steam starts LunaTranslator with this game. "
                "VNPM will copy the Steam config to a timestamped backup first. It will not add a game to the library. "
                + _STEAM_CLOSED_NOTE,
                lambda: self._apply_luna_option(True),
            )
            return
        self._open_confirm(
            "Remove launch option",
            "This removes only the VNPM LunaTranslator wrapper from this game's Steam launch options. "
            "Other launch-option text stays. " + _STEAM_CLOSED_NOTE,
            lambda: self._apply_luna_option(False),
        )

    def _apply_luna_option(self, enabled: bool):
        runner = getattr(self.parent, "run_luna_steam_option", None)
        if runner:
            runner(self.app_id, self.game_data, enabled)

    def _toggle_details(self):
        self._details_open = not self._details_open
        if not self._details_body:
            return
        if self._details_open:
            self._fill_details()
            return
        self._details_body.pack_forget()
        for child in self._details_body.winfo_children():
            child.destroy()

    def _fill_details(self) -> None:
        body = self._details_body
        if body is None:
            return
        for child in body.winfo_children():
            child.destroy()
        novel = self._novel()
        app_line = "Non-Steam" if self.game_data.get("is_non_steam") else self.app_id
        path = self.game_data.get("path") or "Not installed"
        rows = [
            ("Developer", novel.get("developer")),
            ("Release", novel.get("released")),
            ("Length", novel.get("length_str")),
            ("App ID", app_line),
            ("Install path", str(path)),
        ]
        for label, value in rows:
            if not value:  # VNDB does not know it, or was not asked yet
                continue
            line = ctk.CTkFrame(body, fg_color="transparent")
            line.pack(fill="x", pady=2)
            ctk.CTkLabel(line, text=label, width=110, anchor="w", text_color=COLOR_TEXT_MUTED, font=ctk.CTkFont(size=12)).pack(side="left")
            ctk.CTkLabel(line, text=value, anchor="w", text_color=COLOR_TEXT_PRIMARY, font=ctk.CTkFont(size=13), wraplength=260, justify="left").pack(side="left", fill="x", expand=True)
        body.pack(fill="x", pady=(4, 0))

    def _patch_data(self) -> Optional[PatchData]:
        repo = getattr(self.parent, "repo", None)
        if repo is None:
            return None
        return repo.available_patches.get(self.app_id)

    def _apply(self):
        runner = getattr(self.parent, "run_patch", None)
        if runner:
            runner(self.game_data, self._patch_data())

    def confirm_primary(self):
        """Ask before the card quick action (x key or controller X) applies a patch.

        The game page's own Apply button stays one press; Re-apply always asks.
        """
        word = status_word(self.status_info)
        if word == "Patched":
            self._reapply()
            return
        if word != "Ready":
            return
        name = self.game_data.get("name", "this game")
        self._open_confirm(
            "Apply patch",
            f"This applies the patch to {name} and changes its game files.",
            self._apply,
        )

    def _reapply(self):
        name = self.game_data.get("name", "this game")
        self._open_confirm(
            "Re-apply patch",
            f"This applies the patch to {name} again over the files that are already patched.",
            self._apply,
        )

    def _fix_video(self):
        name = self.game_data.get("name", "this game")
        self._open_confirm(
            "Fix video",
            f"This edits the Wine registry in the Proton prefix for {name} to set video codec overrides. "
            "VNPM keeps a one-time backup of user.reg first. Close the game before you continue.",
            self._do_fix_video,
        )

    def _do_fix_video(self):
        runner = getattr(self.parent, "run_fix_video", None)
        if runner:
            runner(self.app_id, self.game_data)

    def _artwork(self):
        runner = getattr(self.parent, "run_custom_artwork", None)
        if runner:
            runner(self.app_id, self.game_data)

    def _steam_restore(self):
        name = self.game_data.get("name", "this game")
        install_path = self.game_data.get("path")
        if not install_path:
            self._open_confirm("Restore via Steam", _steam_restore_intro(name), self._do_steam_restore)
            return
        # The confirm opens at once; the install is measured on a worker and
        # the free-space line replaces the "Measuring" note when it is known.
        self._open_confirm(
            "Restore via Steam",
            _steam_restore_intro(name),
            self._do_steam_restore,
            extra=STEAM_RESTORE_MEASURING.strip(),
        )
        token = self._confirm_token
        self.steam_restore_measured = self._run_off_tk(
            lambda: _steam_restore_space_text(install_path),
            lambda text: self._show_confirm_extra(token, text.strip()),
            "restore-size",
        )

    def _show_confirm_extra(self, token: int, text: str) -> None:
        """Replace the confirm's extra line, if that confirm is still the one open."""
        if not self.confirming or token != self._confirm_token:
            return
        label = self._confirm_body_label
        if label is None:
            return
        try:
            label.configure(text=text)
            if not text:
                self._confirm_body_label = None  # it stays as an empty part: the buttons are below it
        except Exception:
            logger.debug("Confirm line could not be updated", exc_info=True)

    def _do_steam_restore(self):
        runner = getattr(self.parent, "run_steam_restore", None)
        if runner:
            runner(self.game_data, patch_data=self._patch_data(), app_id=self.app_id)

    def _open_vndb(self):
        url = _vndb_url(self.status_info)
        if url:
            open_link(self.parent, url)

    def _ask_restore(self):
        name = self.game_data.get("name", "this game")
        self._open_confirm(
            "Restore backup",
            f"This puts the clean backup back in place of the patched files for {name}.",
            self._do_restore,
        )

    def _do_restore(self):
        runner = getattr(self.parent, "run_rollback", None)
        if runner:
            runner(self.game_data)

    def _ask_remove(self):
        name = self.game_data.get("name", "this game")
        self._open_confirm(
            "Remove from library",
            f"This removes the non-Steam shortcut and its artwork for {name} from Steam and VNPM. "
            "The installed files stay on disk. " + _STEAM_CLOSED_NOTE,
            self._do_remove,
        )

    def _do_remove(self):
        runner = getattr(self.parent, "run_remove_non_steam", None)
        if runner:
            runner(self.app_id, self.game_data)

    def _open_confirm(self, title: str, body: str, on_yes, extra: Optional[str] = None):
        """Ask in a dialog over the whole window, so nothing behind it can be used meanwhile.

        ``extra`` is a second line a background check can replace later.
        """
        self._close_confirm()
        self.confirming = True
        self._confirm_token += 1
        dialog = dialogs.confirm(
            self.parent,
            title,
            body,
            lambda yes: self._confirm_answered(on_yes if yes else None),
            yes_text=title.split()[0],
            danger=True,
        )
        self._confirm = dialog
        if extra:
            font: Any = ctk.CTkFont(size=14)  # a tkinter font with metrics(), which its type does not say
            self._confirm_body_label = ctk.CTkLabel(
                dialog.content,
                text=extra,
                # Room for the longest text from the start, so the buttons do not move when it comes.
                width=440,
                height=EXTRA_LINES * font.metrics("linespace"),
                wraplength=440,
                justify="left",
                anchor="nw",
                text_color=COLOR_TEXT_MUTED,
                font=font,
            )
            self._confirm_body_label.pack(padx=4, pady=(0, 8), anchor="w")
        host = self.parent
        if hasattr(host, "_focused_zone"):
            host._focused_zone = "CONFIRM"

    def _confirm_closed(self) -> None:
        self.confirming = False
        self._confirm = None
        self._confirm_body_label = None
        host = self.parent
        if getattr(host, "_focused_zone", "") == "CONFIRM":
            host._focused_zone = "DETAIL"

    def _confirm_answered(self, action: Optional[Callable[[], None]]) -> None:
        self._confirm_closed()
        if action is not None and self.game_gone:
            name = self.game_data.get("name", "This game")
            dialogs.notify(self.parent, "Nothing was changed", f"{name} is no longer in the library.", level="warning")
        elif action is not None:
            if self.refresh_due:
                self.game_data, self.status_info = self.parent._selected_game, self.parent._selected_status
            action()
        if self.refresh_due:
            self.parent._game_page_answered(self)

    def _close_confirm(self):
        """Answer an open confirm with Cancel."""
        if self._confirm is not None:
            self._confirm.choose(False)

    def _accept_confirm(self):
        if self._confirm is not None:
            self._confirm.choose(True)

    def focus_place(self) -> Tuple[List[str], int]:
        """The actions of this page in order, and which one has the focus."""
        return [button._action_name for button in self._action_buttons], self._focused_btn_idx

    def restore_focus(self, place: Tuple[List[str], int]) -> None:
        """Focus the action that had it on the page this one replaces.

        When that one is gone, its nearest neighbour gets the focus, but never
        "Apply patch": the press that was meant for the old button would start it.
        With nothing else left, no action has the focus until the user moves it.
        """
        names, index = place
        now = [button._action_name for button in self._action_buttons]
        if not names or not now:
            return
        had_focus = 0 <= index < len(names)
        near = names[index + 1:] + names[:index][::-1] + now if had_focus else now
        if had_focus and names[index] in now:
            wanted = names[index]
        else:
            wanted = next((name for name in near if name in now and name != APPLY), None)
        self._focused_btn_idx = -1 if wanted is None else now.index(wanted)
        self._paint_button_focus()

    def view(self) -> PageView:
        places = {button._action_name: place_in_view(self._scroll, button) for button in self._action_buttons}
        focused = 0 <= self._focused_btn_idx < len(self._action_buttons)
        return PageView(
            focus=self.focus_place(),
            focus_in_sight=focused and is_in_view(self._scroll, self._action_buttons[self._focused_btn_idx]),
            pinned=self.pinned,
            scrolled=self._scroll._parent_canvas.canvasy(0),
            places={name: place for name, place in places.items() if place is not None},
            left_copies=self._left_copies,
            synopsis_open=self._btn_synopsis_more is not None and self._synopsis_expanded,
            details_open=self._details_open,
            apply_waits=self._apply_waits,
        )

    def take_over(self, old: PageView) -> None:
        """Show what the page this one replaces showed, with the buttons where they were.

        A scan that ends can bring another status, a note or a question about a patch, and a finger
        may be on its way to a button then. What is new goes above the buttons that stay.
        """
        if self.game_data.get("path"):
            self._fill_left_copies(old.left_copies)  # until they are measured again
        if old.synopsis_open and self._btn_synopsis_more is not None:
            self._toggle_synopsis()
        if old.details_open:
            self._toggle_details()
        self.restore_focus(old.focus)
        now = {button._action_name: button for button in self._action_buttons}
        resized = old.pinned != self.pinned  # the window has another size, and the page another layout
        if APPLY in now and (old.apply_waits or APPLY not in (old.focus[0] if self.pinned or resized else old.places)):
            self._let_apply_wait(now[APPLY])
        if resized:
            return
        stay = [name for name in old.places if name in now and name != "synopsis"]
        if "synopsis" in old.places and "synopsis" in now:
            place_at(self._scroll, STORAGE_ROW, now["synopsis"], old.places["synopsis"])
        if stay:
            # Nothing may come to where "Apply patch" was, or it to where something else was.
            name = APPLY if APPLY in stay else stay[-1]
            place_at(self._scroll, SYNOPSIS_ROW, now[name], old.places[name])
        elif not old.places:
            canvas = self._scroll._parent_canvas
            canvas.update_idletasks()
            canvas.yview_moveto(old.scrolled / max(self._scroll.winfo_reqheight(), 1))
        if old.focus_in_sight and self.parent._should_show_hints() and self._focused_btn_idx >= 0:
            # With a pad the next press goes to this button, so it has to be seen.
            focused = self._action_buttons[self._focused_btn_idx]
            if not is_in_view(self._scroll, focused):
                scroll_into_view(self._scroll, focused)

    def opened_by_press(self) -> None:
        """A press on a card opened this page. The second one of a double press must not start the patch."""
        for button in self._action_buttons:
            if button._action_name == APPLY:
                self._let_apply_wait(button)

    def _let_apply_wait(self, button: Any) -> None:
        """The other actions ask first or change no game file, but this one starts at once.

        It came up where something else was, so a press right now was meant for that.
        """
        self._apply_waits = True
        button.configure(state="disabled")

        def ready() -> None:
            self._apply_waits = False
            if not self._destroyed:
                button.configure(state="normal")

        self.winfo_toplevel().after(NEW_APPLY_PAUSE_MS, ready)

    def _go_back(self):
        callback = self.on_back
        if callback:
            callback()
        else:
            self.destroy()

    def _invoke(self, index: int):
        if not (0 <= index < len(self._action_buttons)):
            return
        button = self._action_buttons[index]
        if button.cget("state") == "disabled":
            return
        if button is getattr(self, "switch_luna_steam", None):
            # A press flips the switch and runs its command (which asks first).
            button.toggle()
            return
        command = getattr(button, "_command", None)
        if command:
            command()

    def _handle_controller_input(self, action: str):
        if self._confirm is not None:
            self._confirm.handle_action(action)
            return
        count = len(self._action_buttons)
        if count == 0:
            if action == ACTION_BACK:
                self._go_back()
            return
        if action in (ACTION_RIGHT, ACTION_DOWN):
            self._focused_btn_idx = min(count - 1, self._focused_btn_idx + 1)
        elif action in (ACTION_LEFT, ACTION_UP):
            self._focused_btn_idx = max(0, self._focused_btn_idx - 1)
        elif action == ACTION_SELECT:
            self._invoke(self._focused_btn_idx)
        elif action == ACTION_BACK:
            self._go_back()
        self._paint_button_focus()

    def _paint_button_focus(self):
        focused = None
        for idx, button in enumerate(self._action_buttons):
            try:
                if not button.winfo_exists():
                    continue
                button = getattr(button, "_focus_ring", button)
                if idx == self._focused_btn_idx:
                    focused = button
                button.configure(
                    border_width=2 if idx == self._focused_btn_idx else 1,
                    border_color=COLOR_BORDER_FOCUSED if idx == self._focused_btn_idx else COLOR_BORDER_2,
                )
            except Exception:
                pass
        if focused is not None:
            # The hero and a long synopsis push the buttons below the fold on a
            # 1280x800 screen: never leave the pad focus on a hidden button.
            scroll_into_view(getattr(self, "_scroll", None), focused)


def show_game_detail_modal(
    parent: Any,
    app_id: str,
    game_data: LibraryGame,
    status_info: LibraryStatusInfo,
    on_close: Optional[Callable[[], None]] = None,
) -> GamePage:
    """Mount the game page inside parent. Used by the window and by GUI tests."""
    page = GamePage(parent, app_id, game_data, status_info, on_back=on_close, pinned=True, host=parent)
    page.pack(fill="both", expand=True)
    return page


GameDetailModal = GamePage
