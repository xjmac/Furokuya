"""The page of a game. It fills the window: a picture, the status strip, the story, and the actions."""

import logging
import threading
import time
from functools import partial
from pathlib import Path
from typing import Any, Callable, Container, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple
import customtkinter as ctk
from PIL import Image

from ...disk_space import format_bytes
from ...game_engine import engine_in
from ...game_fixes import Try, on_trial, tries
from ...left_copies import LeftCopies, find_left_copies, in_one_line
from ... import steam_compat
from ...proton_builds import ProtonUse, shown_name, used_by
from ...steam_guard import pending_proton
from ...types import LibraryGame, LibraryStatusInfo, PatchData, PatchQuestion
from ...steam_play import steam_game_id
from ...vndb_scanner import VNDBScanner

from ...novel_parts import Novel, includes
from ...controller_manager import ACTION_BACK, ACTION_SELECT
from ...steamos_helper import SteamOSHelper
from .. import dialogs, fix_flow, furoko, hidden_games, novel_choice, patch_question, patched_mark, proton_choice, steam_hiding, title_choice, undo_fixes
from ..action_state import game_action_blocked
from ..button_names import KEYS
from ..constants import APPLY, GET_PATCH, HIDE, MARK, MARK_NOT_PATCHED, MARK_PATCHED, PLAY, SHOW_AGAIN
from ..fix_panel import FixPanel, Panel
from ..focus import MOVES, in_rows, step
from ..icons import icon
from ..kept_fonts import line_height
from ..links import open_link
from ..look import BADGES, dimmed, first_lines, text_width, wrapped
from ..page_layout import page_layout
from ..page_parts import DARK, LIGHT, OUTLINE, NoteLine, PageStrip, StepList, StripButton, SwitchRow, fade, paint_ring
from ..page_questions import CoverChoice, StripQuestion
from ..patch_run import PatchRun
from ..parts import Hint
from ..scroll_focus import FittedScrollFrame, is_in_view, scroll_into_view
from ..status import facts, how_it_runs, proton_text, status_lines, status_word, strip_colors, strip_text, vndb_url
from ..theme import (
    COLOR_CANVAS,
    COLOR_ELEVATION_2,
    COLOR_ON_SELECTED,
    COLOR_PRIMARY,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    MIN_TOUCH_TARGET,
    PLAIN_BUTTON,
    SELECTED_BUTTON,
    STRIP_FAILED,
    STRIP_NOTICE,
    STRIP_READY,
)

logger = logging.getLogger(__name__)

_STEAM_CLOSED_NOTE = (
    "Steam must be closed for this: if it is running, Furokuya asks to exit it first "
    "(in Game Mode the change waits until Steam is closed)."
)


BACK = "Back to library"
CHANGE_NOVEL, FIND_NOVEL, CHANGE_TITLE = "Change novel", "Find on VNDB", "Change title"
AT_ONCE = (APPLY, PLAY, HIDE, SHOW_AGAIN, MARK, steam_hiding.NAME)  # these do something without a question
# So long they take no press where they came up under a finger, or right after the press that opened the page.
NEW_APPLY_PAUSE_MS = 600
MORE, LESS = "Read the full synopsis", "Show less"
STORY, COPIES, DETAILS = "story", "copies", "details"  # what stands on the left
PATCHING_NOTE = (
    "Your game stays as it was until the last step. Don't start it before Furokuya is done. "
    "You can look around the library in the meantime."
)
STEAM_RESTORE_MEASURING = "\n\nMeasuring the install to show the free space it needs…"
BACKUP_UNREADABLE_NOTE = (
    "Furokuya cannot read the backup of this game right now. Check that its drive works, then scan again. "
    "Until then Furokuya does not patch or restore it."
)
EXTRA_LINES = 4  # the free space the restore needs, on a drive where it may not be enough
LUNA_SWITCH_CHECKING = "Checking…"
LUNA_UNREADABLE = "Steam's options can't be read"
# How often the page looks for a finished background check (Tk thread).
_WORKER_POLL_MS = 30
_PICTURE_DELAY_MS = 60  # the picture follows the window once its size stays
_OTHER_TEXTS_MS = 200  # and so long it has to stay before the page is built again with texts of another size
_HINT_BAR = 44  # below the page
_PART_WIDTH, _PART_GAP = 170, 8  # the least width of a button for a part of the novel
_STORY_END = 12  # the least room below the story
_INSET = 6  # the ring around a button in the story sticks out of it that much to the left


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
        f"\n\nFurokuya first stages a copy of the install. This can need up to "
        f"{format_bytes(needed)} free on the game's drive"
    )
    if free is None:
        return space + "."
    space += f" ({format_bytes(free)} free now)."
    if free < needed:
        space += " That may not be enough if the drive cannot hardlink files (exFAT, FAT)."
    return space


class Running(NamedTuple):
    """How the game runs, as far as that is known."""

    engine: str = ""  # the one its files show
    proton: Optional[ProtonUse] = None
    waiting: Optional[str] = None  # the Proton it gets once Steam is closed
    ours: bool = False  # Furokuya chose the Proton version
    fixes: int = 0  # how many changes of Furokuya are on
    trial: Optional[Try] = None  # a fix the user has not judged yet


class PageView(NamedTuple):
    """What the user sees of a page, for the one that takes its place (``GamePage.take_over``)."""

    focus: Tuple[List[str], int]
    focus_in_sight: bool
    scrolled: float
    places: Dict[str, Tuple[int, int]]  # of the buttons
    left_copies: List[LeftCopies]
    shown: str
    synopsis_open: bool
    apply_waits: bool
    running: Running


class GamePage(ctk.CTkFrame):
    """Game page embedded in the library window."""

    def __init__(
        self,
        parent: Any,
        app_id: str,
        game_data: LibraryGame,
        status_info: LibraryStatusInfo,
        on_back: Optional[Callable[[], None]] = None,
        host: Optional[Any] = None,
    ):
        super().__init__(parent, fg_color=COLOR_CANVAS, corner_radius=0)
        self.parent = host if host is not None else parent
        self.app_id = str(app_id)
        self.game_data = game_data
        self.status_info = status_info
        self.on_back = on_back
        # In reading order: the parts on the picture, the strip, the lines below it, the story, the actions.
        finder = getattr(self.parent, "novel_of", None)
        novel = finder(self.app_id) if finder is not None else None
        # The parts of the novel this game is one of, and a button for each. Only some have room.
        self._novel_parts: Optional[Novel] = novel if isinstance(novel, Novel) else None
        self._part_buttons: List[Any] = []
        self._parts_shown: List[Any] = []
        self._action_buttons: List[Any] = []
        self._focused_btn_idx = 0
        self.confirming = False
        self._confirm: Any = None  # a dialog or a question on the page
        # Set by the window when it has news for this page that waits for the answer.
        self.refresh_due = False
        self.game_gone = False
        self._after_answer: List[Callable[[], None]] = []
        self._undo_fade: Optional[Callable[[], None]] = None
        self._destroyed = False
        self._apply_waits = 0  # so many of the buttons in AT_ONCE take no press yet
        self._moved: Container[str] = ()  # buttons that take no click until then
        self._no_clicks_until = 0.0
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
        run = getattr(self.parent, "_patch_run", None)
        self.run: Optional[PatchRun] = run if isinstance(run, PatchRun) and run.app_id == self.app_id else None
        result = getattr(self.parent, "_patch_result", None)
        self.result: Optional[PatchRun] = None  # how the patch went that this page followed
        if self.run is None and isinstance(result, PatchRun) and result.app_id == self.app_id:
            # The look at the game afterwards has the last word on whether it is patched.
            if result.worked is False or status_word(status_info) == "Patched":
                self.result = result
        self._running = Running()  # read off the Tk thread
        self._left_copies: List[LeftCopies] = []
        self._shown = STORY
        self._synopsis_expanded = False
        self._lbl_synopsis: Any = None
        self._btn_synopsis_more: Any = None
        self._btn_copies: Any = None
        self._btn_details: Any = None
        self._story_labels: Dict[str, Any] = {}  # those of the story by what they say, to be filled again
        self._story_end: Any = None  # the last one of them so far
        self._picture_job: Any = None
        self._other_texts_job: Any = None
        self.layout = self._measure()
        self._build()
        self.bind("<Configure>", self._resized, add="+")
        self._ask_vndb()
        self._look_how_it_runs()

    def destroy(self):
        self._destroyed = True
        if self._confirm is not None:
            # The question belongs to this page; nobody is left to answer it to.
            self._confirm.close()
            self._confirm_closed()
        if self._picture_job is not None:
            self.after_cancel(self._picture_job)
        self._forget_other_texts()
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

        threading.Thread(target=_work, name=f"FurokuyaGamePage-{name}", daemon=True).start()
        root.after(_WORKER_POLL_MS, _poll)
        return handled

    # ------------------------------------------------------------ the parts and their places

    def _measure(self, compact: Optional[bool] = None) -> Any:
        """The sizes for the room there is. Before the page is on the screen that is the window without its last row."""
        scale = self._get_widget_scaling()
        width, height = self.winfo_width() / scale, self.winfo_height() / scale
        if width <= 1 or height <= 1:
            window = self.winfo_toplevel()
            width, height = window.winfo_width() / scale, window.winfo_height() / scale - _HINT_BAR
        if width < 300 or height < 200:  # the window is not on the screen either
            width, height = 1280, 756
        return page_layout(width, height, compact)

    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)
        big = self.layout.sized
        self._banner = ctk.CTkLabel(self, text="", fg_color=COLOR_ELEVATION_2, corner_radius=0)
        self._banner.grid(row=0, column=0, sticky="ew")
        self._back = ctk.CTkButton(
            self, text="Library", image=icon("back", 18), width=100, height=MIN_TOUCH_TARGET, corner_radius=0,
            fg_color=COLOR_CANVAS, hover_color=COLOR_ELEVATION_2, font=ctk.CTkFont(size=17, weight="bold"),
            command=self._to_library,
        )
        self._back.place(x=24, y=14)
        self._btn_hide: Any = None
        self._btn_novel: Any = None
        self._btn_title: Any = None
        self._btn_mark: Any = None
        if self.run is None and self.result is None:
            self._add_picture_buttons()
        if self._novel_parts is not None:
            self._add_part_buttons(self._novel_parts)
        self._strip = PageStrip(self, self.layout, self._new_button)
        self._strip.grid(row=1, column=0, sticky="ew")
        self._lines = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0, height=0)
        self._lines.grid(row=2, column=0, sticky="ew")

        self._scroll = FittedScrollFrame(self)
        self._scroll.grid(row=3, column=0, sticky="nsew")
        self._story = ctk.CTkFrame(self._scroll, fg_color="transparent")
        self._story.grid(row=0, column=1, sticky="nw")
        self._side = ctk.CTkFrame(self._scroll, fg_color="transparent")
        self._side.grid(row=0, column=3, sticky="nw", pady=(0, big(16, 10)))
        self._steps: Optional[StepList] = None
        self._side_buttons: List[Any] = []
        self._fixes_note: Any = None
        self._btn_steam_hiding: Any = None
        if self.run is not None:
            self._steps = StepList(self._side, self.layout, PATCHING_NOTE)
            self._steps.pack(anchor="w")
            self._focused_btn_idx = -1
        else:
            self._focused_btn_idx = len(self._on_picture()) + len(self._parts_shown)  # the first one on the strip
            self._build_actions(self._side)
            if self.result is not None and not self.result.worked:
                self._focused_btn_idx += 1  # the details, and not the next try
        self._show_status()
        self._build_lines()
        self._place_parts()
        self._show_story()
        self._look_for_copies()
        self._look_for_picture()
        self._look_in_steam()

    def _add_picture_buttons(self) -> None:
        """On the picture, across from the way back. Up from the strip leads there; the focus starts in the strip."""
        hidden = hidden_games.is_hidden(self.parent, self.app_id)
        change = hidden_games.show_again if hidden else hidden_games.hide
        text = SHOW_AGAIN if hidden else HIDE
        self._btn_hide = self._picture_button(text, lambda: change(self.parent, self.app_id, self.game_data), 24)
        if self.game_data.get("is_non_steam"):  # Steam's own id says which novel the others are
            right = 24 + self._btn_hide.cget("width") + 8
            self._btn_novel = self._picture_button(
                CHANGE_NOVEL if self._novel().get("vn_id") else FIND_NOVEL,
                lambda: novel_choice.change(self.parent, self.app_id, self.game_data), right,
            )
            self._btn_title = self._picture_button(
                CHANGE_TITLE, lambda: title_choice.change(self.parent, self.app_id, self.game_data),
                right + self._btn_novel.cget("width") + 8,
            )
            marked = bool(self.status_info.get("no_patch_needed"))
            if marked or status_word(self.status_info) != "Patched":
                self._btn_mark = self._picture_button(
                    MARK_NOT_PATCHED if marked else MARK_PATCHED,
                    lambda: patched_mark.change(self.parent, self.app_id, self.game_data, not marked),
                    right + self._btn_novel.cget("width") + self._btn_title.cget("width") + 16, MARK,
                )

    def _picture_button(self, text: str, press: Callable[[], Any], right: int, name: str = "") -> Any:
        font = ctk.CTkFont(size=self.layout.sized(17, 15), weight="bold")  # four have to fit beside the way back
        button = self._new_button(
            self, name or text, text, press, width=text_width(font, text) + 32, height=MIN_TOUCH_TARGET, corner_radius=0,
            fg_color=COLOR_CANVAS, hover_color=COLOR_ELEVATION_2, font=font,
        )
        button._place = {"relx": 1, "x": -right, "y": 14, "anchor": "ne"}
        button.place(**button._place)
        return button

    def _on_picture(self) -> List[Any]:
        """The buttons there, from left to right."""
        return [button for button in (self._btn_mark, self._btn_title, self._btn_novel, self._btn_hide) if button is not None]

    def _place_parts(self) -> None:
        """The sizes that follow from the width and height of the page."""
        layout, scale = self.layout, self._get_widget_scaling()
        self._strip.fit(layout)
        for line in self._lines.winfo_children():
            line.fit(layout)
        lefts = (layout.margin - _INSET, layout.story + _INSET, layout.actions_at - layout.margin - layout.story, layout.actions)
        for column, width in enumerate(lefts):
            self._scroll.grid_columnconfigure(column, minsize=round(width * scale))
        choosing = isinstance(self._confirm, CoverChoice)
        self._lines.update_idletasks()
        below = 0 if choosing or isinstance(self._confirm, FixPanel) or not self._lines.winfo_children() else round(self._lines.winfo_reqheight() / scale)
        gap = layout.gap - (4 if below else 0)
        self._story.grid(pady=(gap, _STORY_END))
        self._side.grid(pady=(gap + 6, layout.sized(16, 10)))
        self._banner_height = layout.banner(below, choosing, -(-len(self._side_buttons) // layout.columns) if layout.columns > 1 else 4)
        self._story_room = layout.height - self._banner_height - layout.strip - below - gap
        self._place_part_buttons()
        self._paint_picture()

    # ------------------------------------------------------------ the parts of the novel

    def _add_part_buttons(self, novel: Novel) -> None:
        """One for each part, on the picture. Each says what can be done with its part, as the covers do."""
        games = getattr(self.parent, "_all_supported_games", {})
        for app_id, _name in novel.parts:
            game = games.get(app_id)
            if game is None:
                continue
            chosen = app_id == self.app_id
            word = status_word(self.parent._get_game_status_info(app_id, game))
            sign = BADGES.get(word)
            button = self._new_button(
                self, f"part {app_id}", "", partial(self._show_part, app_id, True), height=MIN_TOUCH_TARGET,
                image=icon(sign[0], 18, COLOR_ON_SELECTED if chosen else sign[1]) if sign else None, compound="right",
                font=ctk.CTkFont(size=self.layout.sized(16, 15), weight="bold"),
                **(SELECTED_BUTTON if chosen else {"fg_color": COLOR_CANVAS, "hover_color": COLOR_ELEVATION_2}),
            )
            button._part = app_id
            self._part_buttons.append(button)
        self._parts_shown = self._parts_with_room()

    def _parts_with_room(self) -> List[Any]:
        """This part and those around it."""
        fitting = max((self.layout.width - 2 * self.layout.margin + _PART_GAP) // (_PART_WIDTH + _PART_GAP), 1)
        chosen = next((i for i, button in enumerate(self._part_buttons) if button._part == self.app_id), 0)
        first = max(min(chosen - fitting // 2, len(self._part_buttons) - fitting), 0)
        return self._part_buttons[first:first + fitting]

    def _place_part_buttons(self) -> None:
        if self._novel_parts is None or not self._part_buttons:
            return
        if isinstance(self._confirm, FixPanel):
            for button in self._part_buttons:
                button.place_forget()
            return
        shown, margin = self._parts_with_room(), self.layout.margin
        changed, self._parts_shown = shown != self._parts_shown, shown
        left, y = margin, self._banner_height - MIN_TOUCH_TARGET - 14
        if y < 14 + MIN_TOUCH_TARGET + 8:  # a low picture: beside the way back
            left, y = 24 + 100 + 12, 14
        room = self.layout.width - margin - left
        width = min((room + _PART_GAP) // len(shown) - _PART_GAP, 300)
        for button in self._part_buttons:
            if button not in shown:
                button.place_forget()
                continue
            name = self._novel_parts.name_of(button._part)
            text = first_lines(button.cget("font"), name, max(width - (54 if button.cget("image") else 24), 20), 1)
            button.configure(width=width, text=text)
            button.place(x=left + shown.index(button) * (width + _PART_GAP), y=y)
        if changed and self._action_buttons:
            self._collect_buttons()

    def _show_part(self, app_id: str, keep_focus: bool = False) -> None:
        """Open the page of another part of this novel."""
        game = self.parent._all_supported_games.get(app_id)
        if game is None or app_id == self.app_id:
            return
        page = self.parent.open_game_detail(app_id, game)
        if page is None:
            return
        page.opened_by_press()
        if keep_focus:
            page.focus_on(f"part {app_id}")

    def focus_on(self, name: str) -> None:
        names = [button._action_name for button in self._action_buttons]
        if name in names:
            self._focused_btn_idx = names.index(name)
            self._paint_button_focus()

    def next_part(self, step: int) -> None:
        """L1 and R1 go through the parts of the novel. Not while the page asks something."""
        ids = [button._part for button in self._part_buttons]
        if self._confirm is None and len(ids) > 1 and self.app_id in ids:
            self._show_part(ids[(ids.index(self.app_id) + step) % len(ids)])

    def _resized(self, event: Any) -> None:
        if event.width <= 1 or event.height <= 1:
            return
        layout = self._measure()
        if layout.compact == self.layout.compact:
            self._forget_other_texts()
        elif self._confirm is None and hasattr(self.parent, "_remount_game_page"):
            # Other text sizes everywhere, once the size stays. Until then the page follows with those it has.
            # Not with after_idle: customtkinter runs the idle calls while it draws, and Tk crashes when the
            # widget it is laying out is destroyed then. And not with this page's own after: when a call has
            # run, tkinter deletes its command by name, and the new page may have got that name once the old
            # one was gone.
            self._forget_other_texts()
            self._other_texts_job = self.parent.after(_OTHER_TEXTS_MS, self._build_again)
            layout = self._measure(self.layout.compact)
        if layout == self.layout:
            return
        self.layout = layout
        if self._picture_job is None:
            self._picture_job = self.after(_PICTURE_DELAY_MS, self._follow_window)

    def _build_again(self) -> None:
        self._other_texts_job = None
        if not self._destroyed:
            self.parent._remount_game_page()

    def _forget_other_texts(self) -> None:
        if self._other_texts_job is not None:
            self.parent.after_cancel(self._other_texts_job)
            self._other_texts_job = None

    def _follow_window(self) -> None:
        self._picture_job = None
        self._place_parts()
        if self._confirm is None:
            self._show_story()
        elif isinstance(self._confirm, FixPanel):
            self._confirm.show(self.layout)
            self._show_panel_frame(self._confirm)

    # ------------------------------------------------------------ the picture

    def _paint_picture(self) -> None:
        width, height = self.layout.width, self._banner_height
        manager = getattr(self.parent, "cover_manager", None)
        maker = getattr(manager, "banner_picture", None)
        scale = self._get_widget_scaling()
        size = (max(round(width * scale), 1), max(round(height * scale), 1))
        pose = self._pose()
        picture = maker(
            self.app_id, title=self.game_data.get("name", ""), size=size, with_furoko=pose is None
        ) if maker is not None else None
        if not isinstance(picture, Image.Image):
            self._banner.configure(height=height)
            return
        if isinstance(self._confirm, StripQuestion):
            picture = dimmed(picture)
        elif pose is not None:
            picture = furoko.standing_in(picture, pose)
        self._banner.configure(height=height, image=ctk.CTkImage(light_image=picture, dark_image=picture, size=(width, height)))

    def _pose(self) -> Optional[str]:
        """How Furoko stands in the picture. She is there while something happens, and not on a page at rest."""
        if isinstance(self._confirm, FixPanel):
            return self._confirm.panel.pose
        if self.run is not None:
            return furoko.PATCHING
        if self.result is not None:
            return furoko.DONE if self.result.worked else furoko.WORRIED
        return furoko.QUESTION if self._open_question() is not None else None

    def _look_for_picture(self) -> None:
        """Search the pictures Steam has, on a worker and never here."""
        manager = getattr(self.parent, "cover_manager", None)
        needed = getattr(manager, "hero_needs_steam_lookup", None)
        if manager is None or needed is None or needed(self.app_id) is not True:
            return
        from ...cover_art_manager import CoverArtManager

        # Plain values only: the worker must hold no Tk object.
        app_id = self.app_id
        hero_path = manager.get_cached_hero_path(app_id)
        scanner = getattr(self.parent, "steam_scanner", None)

        def _find_hero() -> bool:
            getter = getattr(scanner, "get_steam_root", None)
            root = getter() if getter is not None else None
            root_path = Path(root) if isinstance(root, (str, Path)) and str(root) else None
            return CoverArtManager.find_steam_library_hero(app_id, root_path, hero_path) is True

        def _show(found: bool) -> None:
            manager.note_steam_hero_search(app_id, found)
            if found:
                self._paint_picture()

        self._run_off_tk(_find_hero, _show, "hero")

    # ------------------------------------------------------------ the strip

    def _show_status(self) -> None:
        """What the strip says when nothing is asked."""
        if self.run is not None:
            self._strip.show_run(STRIP_READY, self.run)
            if self._steps is not None:
                self._steps.tell(self.run)
            return
        if self.result is not None:
            self._show_result(self.result)
            return
        word = status_word(self.status_info)
        question = self._open_question()
        if question is not None:
            choose = StripButton(
                f"question {question['patch']}", "Choose the game", lambda: patch_question.ask(self.parent, question)
            )
            self._strip.show(
                STRIP_NOTICE, "Is this your patch?", patch_question.ask_lines(question), (choose, *self._play_button(OUTLINE))
            )
            return
        self._strip.show(strip_colors(word), strip_text(word), status_lines(self.status_info), self._next_steps(word))

    def _next_steps(self, word: str) -> List[StripButton]:
        """The buttons of the strip. The first one stands out and has the focus: the patch, until it is in place."""
        main = DARK if word in ("Ready", "Patched") else LIGHT
        primary = self._primary_spec(word)
        if primary is None:
            return self._play_button(main)
        play = self._play_button(main if word == "Patched" else OUTLINE)
        if word == "Patched":
            return [*play, StripButton(primary[0], *primary, OUTLINE)]
        return [StripButton(primary[0], *primary, main), *play]

    def _play_button(self, look: str) -> List[StripButton]:
        """Empty for a game that is not installed."""
        can_play = self.status_info.get("is_installed", True) and steam_game_id(self.app_id, self.game_data)
        return [StripButton(PLAY, PLAY, self._play, look)] if can_play else []

    def _show_result(self, run: PatchRun) -> None:
        lines = run.result_lines(bool(self.status_info.get("has_clean_backup")))
        if run.worked:
            self._strip.show(STRIP_READY, "All patched!", lines, (StripButton("back", BACK, self._go_back), *self._play_button(OUTLINE)))
            return
        text = f"{run.problem}\n\n{run.more}".strip()
        details = StripButton(
            "problem", "Show details", lambda: dialogs.notify(self.parent, "Patch failed", text, level="error")
        )
        again = [StripButton(APPLY, "Try again", self._apply, OUTLINE)] if status_word(self.status_info) == "Ready" else []
        self._strip.show(STRIP_FAILED, "Patch failed", lines, (*again, details))

    def patch_moved_on(self) -> None:
        """The window heard from the patch that is being applied."""
        if self.run is not None and self._strip.bar is not None:
            self._strip.tell(self.run)
            if self._steps is not None:
                self._steps.tell(self.run)

    # ------------------------------------------------------------ patches that may be for this game

    def _questions(self) -> List[PatchQuestion]:
        finder = getattr(getattr(self.parent, "repo", None), "questions_for", None)
        questions = finder(self.app_id) if finder is not None else []
        questions = questions if isinstance(questions, list) else []
        if self.status_info.get("no_patch_needed"):  # an answer can still be changed
            return [question for question in questions if question["answer"] is not None]
        return questions

    def _open_question(self) -> Optional[PatchQuestion]:
        """The one the strip asks: only when there is nothing better to say."""
        if status_word(self.status_info) in ("Ready", "Patched"):
            return None
        return next((question for question in self._questions() if question["answer"] is None), None)

    def choose_by_cover(
        self,
        word: str,
        lines: Sequence[str],
        options: Sequence[Tuple[str, str]],
        focused: str,
        on_choice: Callable[[Optional[str]], None],
    ) -> None:
        """Ask which game is meant. The covers take the place of the story and the actions."""
        self._close_confirm()
        notes = {self.app_id: "The page you came from", "": "Furokuya stops asking"}
        place = self.focus_place()

        def _answered(choice: Optional[str]) -> None:
            self._question_over(place)
            on_choice(choice)
            self._confirm_answered(None)

        self._begin_question(on_page=True)
        self._lines.grid_remove()
        self._scroll.grid_remove()
        self._confirm = CoverChoice(
            self.parent, self, self._strip, self.layout, word, lines, options, focused,
            lambda value: notes.get(value, "In your library"), _answered,
        )
        self._confirm.frame.grid(row=3, column=0, sticky="nsew")
        self._place_parts()
        self._confirm.paint()
        self._tell_hints()

    def show_panel(self, panel: Panel, on_result: Callable[[Optional[str]], None], on_leave: Callable[[], None]) -> None:
        """A step on the way to a fix. It takes the place of the story and the actions, or of the step before."""
        if isinstance(self._confirm, FixPanel):
            self._confirm.close()
        else:
            self._close_confirm()
            self._place_before = self.focus_place()
            self._begin_question(on_page=True)
            self._lines.grid_remove()
            self._scroll.grid_remove()
            for button in self._on_picture():
                button.place_forget()
        self._confirm = FixPanel(self.parent, self, self._strip, self.layout, panel, on_result, on_leave)
        self._show_panel_frame(self._confirm)

    def panel_moved_on(self, run: Any) -> None:
        """What runs while the panel is shown got further."""
        if isinstance(self._confirm, FixPanel) and self._confirm.panel.run is run:
            self._confirm.moved_on()

    def _show_panel_frame(self, panel: FixPanel) -> None:
        panel.frame.grid(row=3, column=0, sticky="nsew")
        self._place_parts()
        panel.frame.update_idletasks()
        panel.frame.stretch()
        panel.paint()
        self._tell_hints()

    def end_panel(self) -> None:
        if isinstance(self._confirm, FixPanel):
            self._confirm.close()
            for button in self._on_picture():
                button.place(**button._place)
            self._question_over(self._place_before)
            self._confirm_answered(None)

    def _begin_question(self, on_page: bool = False) -> None:
        self.confirming = True
        if on_page:  # it has the focus now
            for button in self._action_buttons:
                paint_ring(button, False)
        if hasattr(self.parent, "_focused_zone"):
            self.parent._focused_zone = "CONFIRM"

    def _question_over(self, place: Tuple[List[str], int]) -> None:
        """Back to what the page showed before it asked, with the focus where it was."""
        self._confirm = None
        if self._undo_fade is not None:
            self._undo_fade()
            self._undo_fade = None
        self._lines.grid()
        self._scroll.grid()
        self._show_status()
        self._place_parts()
        self._collect_buttons()
        self.restore_focus(place)

    # ------------------------------------------------------------ the lines below the strip

    def _patch_note(self) -> str:
        """What the user should know about the patch before applying it."""
        if self.status_info.get("no_patch_needed"):
            return ""
        note = getattr(getattr(self.parent, "repo", None), "unused_note", None)
        text = note(self.app_id) if note is not None else ""
        return text if isinstance(text, str) else ""

    def _build_lines(self) -> None:
        for child in self._lines.winfo_children():
            child.destroy()
        self._line_buttons: List[Any] = []
        self._btn_copies = None
        if self.run is None:
            in_strip = self._open_question()
            for question in self._questions():
                if question["answer"] is None and question is not in_strip:
                    self._add_line(
                        patch_question.ask_lines(question)[0], f"question {question['patch']}", "Choose the game",
                        lambda q=question: patch_question.ask(self.parent, q),
                    )
            if self._running.trial is not None:
                self._add_line(fix_flow.question(self._running.trial), "fix", "Answer", self._find_fix)
            for text in (self._patch_note(), BACKUP_UNREADABLE_NOTE if self.status_info.get("backup_unreadable") else ""):
                if text:
                    self._add_line(text)
            if self._left_copies:
                self._btn_copies = self._add_line(
                    in_one_line(self._left_copies), "copies", self._copies_text(), lambda: self._switch_story(COPIES)
                )
        self._lines.configure(height=0)
        if not self._lines.winfo_children():
            self._lines.grid_remove()
        else:
            self._lines.grid()

    def _copies_text(self) -> str:
        if self._shown == COPIES:
            return "Hide"
        return "What are they?" if sum(kind.number for kind in self._left_copies) > 1 else "What is it?"

    def _add_line(self, text: str, name: str = "", button: str = "", press: Optional[Callable[[], Any]] = None) -> Any:
        def make(parent: Any) -> Any:
            font = ctk.CTkFont(size=15, weight="bold")
            width = text_width(font, button) + 36
            return self._new_button(parent, name, button, press, width=width, height=MIN_TOUCH_TARGET, font=font, **PLAIN_BUTTON)

        line = NoteLine(self._lines, self.layout, text, make if press is not None else None)
        line.pack(fill="x", pady=(1 if self._lines.winfo_children()[0] is not line else 0, 0))
        if line.button is not None:
            self._line_buttons.append(line.button)
        return line.button

    def _look_for_copies(self) -> None:
        path = self.game_data.get("path")
        if not path or self.run is not None:
            return

        def look() -> List[LeftCopies]:
            try:
                return find_left_copies(path)
            except OSError as exc:  # no line then, also not the one of the page before
                logger.warning("The copies Furokuya left of this game could not be measured: %s", exc)
                return []

        self.storage_looked_up = self._run_off_tk(look, self._show_left_copies, "left copies")

    def _show_left_copies(self, copies: List[LeftCopies]) -> None:
        """Measuring them can take long, so a finger may be on its way to a button by now."""
        if copies == self._left_copies:
            return
        if self._confirm is not None:
            self._after_answer.append(lambda: self._show_left_copies(copies))
            return
        before, in_sight = self._places(), self._focus_in_sight()
        self._left_copies = copies
        if self._shown == COPIES and not copies:
            self._shown = STORY
        self._build_lines()
        self._place_parts()
        self._show_story()
        self._hold_clicks_if_moved(before)
        self._keep_focus_in_sight(in_sight)

    def _novel(self) -> Mapping[str, Any]:
        """Developer, release, length and synopsis: the latest Furokuya has."""
        return self._vn_details or self.status_info.get("vn_info") or {}

    def _ask_vndb(self) -> None:
        """Get the details of this novel when they are missing or old, on a worker."""
        scanner, vn_id = self._vndb, self._vn_id
        if vn_id and isinstance(scanner, VNDBScanner) and scanner.details_outdated(vn_id):
            self.details_asked = self._run_off_tk(lambda: scanner.load_details(vn_id), self._show_vn_details, "details")

    def _look_how_it_runs(self) -> None:
        """Read the Proton version and the files of the game, on a worker. Nothing is changed."""
        if self.status_info.get("is_installed", True):
            self.running_looked_up = self._run_off_tk(self._read_how_it_runs, self._show_how_it_runs, "engine and Proton")

    def _read_how_it_runs(self) -> Running:
        engine = "" if self._steam_engine() else engine_in(self.game_data.get("path"))
        place = proton_choice.place_of(self.parent, self.app_id, self.game_data)
        if place is None:
            return Running(engine)
        try:
            waiting = pending_proton(place.app_id)
        except OSError:
            waiting = None
        setting = steam_compat.setting(place.steam_root, place.app_id)
        return Running(
            engine, used_by(setting.tool, place.compatdata), None if waiting is None else shown_name(waiting),
            setting.undo is not None, undo_fixes.how_many(place), on_trial(tries(place.app_id)),
        )

    def _show_how_it_runs(self, found: Running) -> None:
        if self._confirm is not None:
            self._after_answer.append(lambda: self._show_how_it_runs(found))
            return
        if found == self._running:
            return
        before, in_sight, trial = self._places(), self._focus_in_sight(), self._running.trial
        self._running = found
        self._show_fixes()
        if found.trial != trial:
            self._build_lines()
            self._place_parts()
        self._show_story()
        self._hold_clicks_if_moved(before)
        self._keep_focus_in_sight(in_sight)

    def _show_fixes(self) -> None:
        """How many are on, at the end of the button for them."""
        if self._fixes_note is not None:
            number = self._running.fixes
            self._fixes_note.configure(text=f"{number} {'fix' if number == 1 else 'fixes'} on")
            if number:
                self._fixes_note.place(relx=1, x=-14, rely=0.5, anchor="e")
            else:
                self._fixes_note.place_forget()

    def _steam_engine(self) -> str:
        """The engine VNDB names for the Steam release, when this is that release."""
        if self.game_data.get("is_non_steam"):
            return ""
        return (self.status_info.get("vn_info") or {}).get("engine") or ""

    def _engine(self) -> str:
        """The files are those of this copy. What VNDB says about other releases comes after them."""
        return self._steam_engine() or self._running.engine or self._novel().get("usual_engine") or ""

    def _show_vn_details(self, details: Optional[Dict[str, Any]]) -> None:
        """The answer of VNDB, for the page that asked. Neither the focus nor an open question changes."""
        if not details:
            return
        if self._confirm is not None:
            self._after_answer.append(lambda: self._show_vn_details(details))
            return
        before = self._places()
        self._vn_details = details
        self._show_story()
        self._hold_clicks_if_moved(before)

    # ------------------------------------------------------------ the story, and what can take its place

    def _switch_story(self, shown: str) -> None:
        """The older copies or the details stand where the story was, until the same button is pressed again."""
        self._shown = STORY if self._shown == shown else shown
        if self._btn_copies is not None:
            text = self._copies_text()
            self._btn_copies.configure(text=text, width=text_width(self._btn_copies.cget("font"), text) + 36)
        if self._btn_details is not None:
            self._btn_details.configure(text="Hide details" if self._shown == DETAILS else "Details")
        self._show_story()
        self._scroll._parent_canvas.yview_moveto(0)
        self._paint_button_focus()

    def _show_story(self) -> None:
        """Fill the left side. What is there already gets its new text and width in place, so nothing goes for a moment."""
        before, self._story_labels = self._story_labels, {}
        more, self._btn_synopsis_more = self._btn_synopsis_more, None
        kept = {*before.values(), more} if self._shown == STORY else set()
        for child in self._story.winfo_children():
            if child not in kept:
                child.destroy()
        self._lbl_synopsis = self._story_end = None
        if self._shown == COPIES:
            self._fill_copies()
        else:
            self._fill_story(before if kept else {}, more if kept else None)
        for child in kept - {*self._story_labels.values(), self._btn_synopsis_more, None}:
            child.destroy()
        self._collect_buttons()
        self.after(0, self._story_fits)

    def _story_fits(self) -> None:
        """Once Tk knows how high the story is. The hints name the stick when there is more to see."""
        if not self._destroyed:
            self._scroll.update_idletasks()
            self._scroll.stretch()
            self._scroll.update_idletasks()
            self._tell_hints()

    def _text(self, parent: Any, text: str, size: int, color: str = COLOR_TEXT_PRIMARY, **more: Any) -> Any:
        weight = "bold" if more.pop("bold", False) else "normal"
        return ctk.CTkLabel(
            parent, text=text, font=ctk.CTkFont(size=size, weight=weight), text_color=color, height=0,
            justify="left", anchor="w", **{"wraplength": self.layout.story, **more},
        )

    def _tell(self, text: str, size: int, color: str = COLOR_TEXT_PRIMARY, above: int = 0, bold: bool = False) -> Any:
        """The next paragraph of what stands on the left."""
        label = self._text(self._story, text, size, color, bold=bold)
        label.pack(anchor="w", padx=(_INSET, 0), pady=(above, 0))
        return label

    def _tell_story(self, before: Dict[str, Any], name: str, text: str, size: int, above: int = 0, **look: Any) -> Any:
        """The next paragraph of the story: the label of this name in ``before``, or a new one."""
        label = before.get(name)
        if label is None:
            label = self._tell(text, size, above=above, **look)
        else:
            if label.cget("font").cget("size") != size:
                label.configure(font=ctk.CTkFont(size=size, weight=label.cget("font").cget("weight")))
            new = {"text": text, "wraplength": self.layout.story}
            new = {key: value for key, value in new.items() if label.cget(key) != value}
            if new:
                label.configure(**new)
        self._story_labels[name] = label
        self._pack_next(label, padx=(_INSET, 0), pady=(above, 0))
        return label

    def _pack_next(self, widget: Any, **place: Any) -> None:
        if self._story_end is not None:
            place["after"] = self._story_end
        widget.pack(anchor="w", **place)
        self._story_end = widget

    def _fill_story(self, before: Dict[str, Any], more: Any) -> None:
        """``before`` and ``more`` are the labels and the button that are there already."""
        tell = partial(self._tell_story, before)
        big, width = self.layout.sized, self.layout.story
        title = self.game_data.get("name", "Visual novel")
        size = big(40, 30)
        if len(wrapped(ctk.CTkFont(size=size, weight="bold"), title, width)) > 2:
            size = big(28, 22)
        self.lbl_title = tell("title", title, size, bold=True)
        if self._shown == DETAILS:
            self._fill_details()
            return
        gap = big(10, 6)
        used = self._height_of(self.lbl_title)
        facts = " ".join(filter(None, (self._facts(), includes(self.game_data.get("addons")))))
        if facts:
            label = tell("facts", facts, big(16, 15), gap - 2, color=COLOR_TEXT_SECONDARY)
            used += self._height_of(label) + gap
        runs = how_it_runs(self._engine(), self._running.proton, self._running.waiting, self._running.ours)
        if runs:
            label = tell("runs", runs, big(16, 15), 2 if facts else gap - 2, color=COLOR_TEXT_SECONDARY)
            used += self._height_of(label) + (4 if facts else gap)
        text = (self._novel().get("description") or "").strip()
        if not text:
            return
        font: Any = ctk.CTkFont(size=big(17, 16))
        room = self._story_room - used - 2 * gap - MIN_TOUCH_TARGET - _STORY_END - 4
        lines = max(2, int(room // line_height(font)))
        all_lines = wrapped(font, text, width)
        # With a button less there is room for two lines more.
        short = text if len(all_lines) <= lines + 1 else first_lines(font, text, width, lines)
        self._lbl_synopsis = tell("synopsis", text if self._synopsis_expanded else short, big(17, 16), gap)
        if short != text:
            says = LESS if self._synopsis_expanded else MORE
            if more is None:
                look = ctk.CTkFont(size=16, weight="bold", underline=True)
                more = self._new_button(
                    self._story, "synopsis", says, self._toggle_synopsis, width=text_width(look, MORE) + 2 * _INSET,
                    height=MIN_TOUCH_TARGET, font=look, fg_color=COLOR_CANVAS, hover_color=COLOR_ELEVATION_2,
                    text_color=COLOR_TEXT_PRIMARY,
                )
            elif more.cget("text") != says:
                more.configure(text=says)
            self._btn_synopsis_more = more
            self._pack_next(more, pady=(gap, 0))

    @staticmethod
    def _height_of(label: Any) -> int:
        font = label.cget("font")
        return len(wrapped(font, label.cget("text"), label.cget("wraplength"))) * line_height(font)

    def _facts(self) -> str:
        """Who made it and when, how long it is, and what VNDB's readers think."""
        return facts(self._novel(), self.status_info, on_vndb=not self.layout.compact)

    def _toggle_synopsis(self) -> None:
        self._synopsis_expanded = not self._synopsis_expanded
        self._show_story()
        if not self._synopsis_expanded:
            self._scroll._parent_canvas.yview_moveto(0)
        self._paint_button_focus()

    def _fill_copies(self) -> None:
        big, width = self.layout.sized, self.layout.story
        for index, kind in enumerate(self._left_copies):
            head = ctk.CTkFrame(self._story, fg_color="transparent", width=width)
            head.pack(fill="x", padx=(_INSET, 0), pady=(big(20, 12) if index else 0, 0))
            head.grid_columnconfigure(0, weight=1)
            size = format_bytes(kind.size)
            self._text(head, kind.title, big(20, 17), bold=True, wraplength=width - 100).grid(row=0, column=0, sticky="w")
            self._text(head, size, big(20, 17), COLOR_TEXT_SECONDARY).grid(row=0, column=1, sticky="e")
            self._tell(kind.text, big(16, 15), above=4)
            self._tell(kind.where, 14, COLOR_TEXT_SECONDARY, 4)

    def _fill_details(self) -> None:
        novel, big = self._novel(), self.layout.sized
        rows = [
            ("Developer", novel.get("developer")),
            ("Release", novel.get("released")),
            ("Length", novel.get("length_str")),
            ("Engine", self._engine()),
            ("Proton", proton_text(self._running.proton, self._running.ours) if self._running.proton else ""),
            ("App ID", "Non-Steam" if self.game_data.get("is_non_steam") else self.app_id),
            ("Install path", str(self.game_data.get("path") or "Not installed")),
        ]
        table = ctk.CTkFrame(self._story, fg_color="transparent")
        table.pack(anchor="w", padx=(_INSET, 0), pady=(big(12, 8), 0))
        for row, (label, value) in enumerate((label, value) for label, value in rows if value):
            self._text(table, label, big(16, 15), COLOR_TEXT_MUTED, width=120).grid(row=row, column=0, sticky="nw", pady=3)
            self._text(table, value, big(16, 15), wraplength=self.layout.story - 120).grid(row=row, column=1, sticky="w", pady=3)

    # ------------------------------------------------------------ the actions

    def _primary_spec(self, word: str) -> Optional[Tuple[str, Callable[[], None]]]:
        if word == "Ready":
            return (APPLY, self._apply)
        if self.status_info.get("no_patch_needed"):
            return None
        if word == "Patched":
            return ("Re-apply", self._reapply)
        if word == "Missing" and vndb_url(self.status_info):
            return (GET_PATCH, self._open_vndb)
        return None

    def _new_button(self, parent: Any, name: str, text: str, press: Optional[Callable[[], Any]], **look: Any) -> Any:
        """``name`` tells the button apart on the next page, where its text may be another one (``restore_focus``)."""
        button = ctk.CTkButton(parent, text=text, **{"corner_radius": 4, "border_width": 0, **look})
        button.configure(command=lambda: self._clicked(button))
        button._action_name = name
        button._press = press
        return button

    def _clicked(self, button: Any) -> None:
        """A finger or the mouse. Not for a button that came under it just now, or while the page asks something."""
        if self._confirm is not None:
            if button not in self._strip.buttons:
                return
        elif self._just_moved(button):
            return
        button._press()

    def _side_button(self, name: str, press: Callable[[], Any], enabled: bool = True) -> Any:
        button = self._new_button(
            self._side_grid, name, name, press, width=10, height=48, anchor="w", border_spacing=13,
            font=ctk.CTkFont(size=15, weight="bold"), state="normal" if enabled else "disabled", **PLAIN_BUTTON,
        )
        self._place_action(button, button)
        return button

    def _place_action(self, widget: Any, button: Any) -> None:
        columns = self.layout.columns
        row, column = divmod(len(self._side_buttons), columns)
        widget.grid(row=row, column=column, sticky="nsew", padx=(8 if column else 0, 0), pady=(0, 8))
        self._side_buttons.append(button)

    def _build_actions(self, parent: Any) -> None:
        self._side_grid = ctk.CTkFrame(parent, fg_color="transparent")
        self._side_grid.pack(anchor="w")
        columns, scale = self.layout.columns, self._get_widget_scaling()
        for column in range(columns):
            width = (self.layout.actions + 8) / columns - (0 if column else 8)
            self._side_grid.grid_columnconfigure(column, minsize=round(width * scale))
        self._build_luna_actions()
        if self.status_info.get("has_clean_backup"):
            self._side_button("Restore backup", self._ask_restore)
        non_steam = bool(self.game_data.get("is_non_steam"))
        if self.status_info.get("is_installed", True) and not non_steam:
            self._side_button("Restore via Steam", self._steam_restore)
        if self.status_info.get("is_installed", True):
            fix = self._side_button(fix_flow.BUTTON, self._find_fix)  # "Advanced settings" is there
            self._fixes_note = ctk.CTkLabel(
                fix, text="", font=ctk.CTkFont(size=13), text_color=COLOR_PRIMARY, height=20, fg_color="transparent")
            self._fixes_note.bind("<Button-1>", lambda _event: self._clicked(fix), add="+")
        self._side_button("Artwork", self._artwork)
        if vndb_url(self.status_info):
            self._side_button("Open on VNDB", self._open_vndb)
        for question in self._questions():
            if question["answer"] is not None:
                button = self._side_button("Change patch's game", lambda q=question: patch_question.ask(self.parent, q))
                button._action_name = f"question {question['patch']}"
        if non_steam:
            hidden = steam_hiding.is_hidden(self.parent, self.app_id, self.game_data)
            self._btn_steam_hiding = self._side_button(
                steam_hiding.SHOW if hidden else steam_hiding.HIDE,
                lambda: steam_hiding.change(self.parent, self.app_id, self.game_data),
            )
            self._btn_steam_hiding._action_name = steam_hiding.NAME
            self._side_button("Remove from Steam", self._ask_remove)
        self._btn_details = self._side_button("Details", self._toggle_details)

    def _look_in_steam(self) -> None:
        """Ask the Steam that runs whether it hides the game, on a worker. The user can change that there too."""
        ask = getattr(getattr(self.parent, "non_steam_manager", None), "is_hidden_in_steam", None)
        if self._btn_steam_hiding is None or ask is None:
            return
        game = steam_hiding.shortcut_id(self.app_id, self.game_data)

        def show(_hidden: Any) -> None:  # another press may have changed it meanwhile
            self.show_steam_hiding(steam_hiding.is_hidden(self.parent, self.app_id, self.game_data))

        self.hiding_looked_up = self._run_off_tk(lambda: ask(game), show, "hidden in Steam")

    def show_steam_hiding(self, hidden: bool) -> None:
        """What the button does now."""
        if self._btn_steam_hiding is not None:
            self._btn_steam_hiding.configure(text=steam_hiding.SHOW if hidden else steam_hiding.HIDE)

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
        """The small line below the switch. Empty when it needs no word."""
        if unreadable is None:
            unreadable = bool(getattr(self, "_luna_option_unreadable", False))
        text = LUNA_UNREADABLE if unreadable else ""
        try:
            from ... import steam_guard

            old_app_id = str((getattr(self, "game_data", None) or {}).get("old_app_id") or "")
            pending = steam_guard.pending_for_app(str(self.app_id), old_app_id=old_app_id)
        except Exception:
            return text
        if not pending:
            return text
        return f"{'On' if pending[-1].get('enabled') else 'Off'} once Steam is closed"

    def _build_luna_actions(self) -> None:
        # Both controls start disabled; a worker reads the Proton prefix and
        # the Steam launch options (localconfig.vdf can be several MB), then
        # _show_luna_state fills them in on the Tk thread.
        self._btn_luna_launch = self._side_button("Launch with LunaTranslator", self._launch_luna, enabled=False)
        self._luna_toggle_guard = False
        self._luna_option_unreadable = False
        self._luna_row = SwitchRow(self._side_grid, "LunaTranslator in Steam", self._on_luna_option_toggle)
        self._luna_row.say(LUNA_SWITCH_CHECKING)
        self.switch_luna_steam = self._luna_row.switch
        self.switch_luna_steam.configure(state="disabled")
        self.switch_luna_steam._focus_ring = self._luna_row
        self.switch_luna_steam._action_name = "luna option"
        self._place_action(self._luna_row, self.switch_luna_steam)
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
        self.switch_luna_steam.configure(state="normal" if can_toggle else "disabled")
        self._luna_row.say(str(state.get("switch_text") or ""))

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
        if self._confirm is not None or self._just_moved(self.switch_luna_steam):
            return  # see _clicked
        if wanted:
            self._open_confirm(
                "Write launch option",
                "This writes a Steam launch option so Steam starts LunaTranslator with this game. "
                "Furokuya will copy the Steam config to a timestamped backup first. It will not add a game to the library. "
                + _STEAM_CLOSED_NOTE,
                lambda: self._apply_luna_option(True),
            )
            return
        self._open_confirm(
            "Remove launch option",
            "This removes only the Furokuya LunaTranslator wrapper from this game's Steam launch options. "
            "Other launch-option text stays. " + _STEAM_CLOSED_NOTE,
            lambda: self._apply_luna_option(False),
        )

    def _apply_luna_option(self, enabled: bool):
        runner = getattr(self.parent, "run_luna_steam_option", None)
        if runner:
            runner(self.app_id, self.game_data, enabled)

    def _toggle_details(self) -> None:
        self._switch_story(DETAILS)

    def _patch_data(self) -> Optional[PatchData]:
        repo = getattr(self.parent, "repo", None)
        if repo is None:
            return None
        return repo.available_patches.get(self.app_id)

    def _apply(self):
        runner = getattr(self.parent, "run_patch", None)
        if runner:
            runner(self.game_data, self._patch_data())

    def _play(self) -> None:
        runner = getattr(self.parent, "run_play", None)
        if runner:
            runner(self.app_id, self.game_data)

    def confirm_primary(self):
        """Ask before "Apply patch" in the library applies a patch.

        The game page's own Apply button stays one press; Re-apply always asks.
        """
        if status_word(self.status_info) != "Ready":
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

    def _find_fix(self) -> None:
        if not game_action_blocked(self.parent):
            fix_flow.FixFlow.start(self)

    def video_files(self) -> None:
        fix_flow.FixFlow.video_files(self)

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
        url = vndb_url(self.status_info)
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

    def _ask_remove(self) -> None:
        """In the strip. Everything else on the page steps back until it is answered."""
        self._close_confirm()
        place = self.focus_place()
        later = SteamOSHelper.is_game_mode()

        def _answered(yes: Any) -> None:
            self._question_over(place)
            self._confirm_answered(self._do_remove if yes else None)

        self._begin_question(on_page=True)
        self._confirm = StripQuestion(
            self.parent, self._strip, "Remove from Steam?",
            (
                "Its shortcut and artwork go. The game's files stay on your drive.",
                "If the running Steam cannot do it, it waits until Steam is closed." if later
                else "If the running Steam cannot do it, Furokuya asks to exit it.",
            ),
            "Keep it", "Remove", _answered,
        )
        self._undo_fade = fade(*self._far_parts())
        self._paint_picture()
        self._tell_hints()

    def _far_parts(self) -> List[Any]:
        """What steps back while the strip asks something. "Library" stays, because it still works."""
        return [*self._on_picture(), *self._part_buttons, self._lines, self._story, self._side]

    def _do_remove(self):
        runner = getattr(self.parent, "run_remove_non_steam", None)
        if runner:
            runner(self.app_id, self.game_data)

    def _open_confirm(self, title: str, body: str, on_yes, extra: Optional[str] = None):
        """Ask in a dialog over the whole window, so nothing behind it can be used meanwhile.

        ``extra`` is a second line a background check can replace later.
        """
        self._close_confirm()
        self._begin_question()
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
                height=EXTRA_LINES * line_height(font),
                wraplength=440,
                justify="left",
                anchor="nw",
                text_color=COLOR_TEXT_MUTED,
                font=font,
            )
            self._confirm_body_label.pack(padx=4, pady=(0, 8), anchor="w")
        self._tell_hints()

    def _confirm_closed(self) -> None:
        self.confirming = False
        self._confirm = None
        self._confirm_body_label = None
        host = self.parent
        if getattr(host, "_focused_zone", "") == "CONFIRM":
            host._focused_zone = "DETAIL"
        if not self._destroyed:
            waiting, self._after_answer = self._after_answer, []
            for late in waiting:
                late()
            self._tell_hints()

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
        if isinstance(self._confirm, FixPanel):
            self.end_panel()
        elif self._confirm is not None:
            self._confirm.choose(None)

    def _accept_confirm(self):
        if self._confirm is not None:
            self._confirm.choose(True)

    def focus_place(self) -> Tuple[List[str], int]:
        """The actions of this page in order, and which one has the focus."""
        return [button._action_name for button in self._action_buttons], self._focused_btn_idx

    def restore_focus(self, place: Tuple[List[str], int]) -> None:
        """Focus the action that had it on the page this one replaces.

        While a patch is applied there is nothing to press at once, so no button has the focus then.
        When that one is gone, its nearest neighbour gets the focus, but never
        one of ``AT_ONCE``, such as "Apply patch": the press that was meant for the old button would start it.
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
        elif self.run is not None:
            wanted = None
        else:
            wanted = next((name for name in near if name in now and name not in AT_ONCE), None)
        self._focused_btn_idx = -1 if wanted is None else now.index(wanted)
        self._paint_button_focus()

    def _places(self) -> Dict[str, Tuple[int, int]]:
        """Where the buttons are on the page."""
        self.update_idletasks()
        left, top = self.winfo_rootx(), self.winfo_rooty()
        return {
            button._action_name: (button.winfo_rootx() - left, button.winfo_rooty() - top)
            for button in self._action_buttons
            if button.winfo_exists()
        }

    def _hold_clicks_if_moved(self, before: Dict[str, Tuple[int, int]]) -> None:
        """A finger may be on its way to a button that is somewhere else now. What it meets instead waits."""
        if before:
            self._moved = {name for name, place in self._places().items() if before.get(name) != place}
            self._no_clicks_until = time.monotonic() + NEW_APPLY_PAUSE_MS / 1000

    def _just_moved(self, button: Any) -> bool:
        return button._action_name in self._moved and time.monotonic() < self._no_clicks_until

    def _focus_in_sight(self) -> bool:
        focused = 0 <= self._focused_btn_idx < len(self._action_buttons)
        return focused and is_in_view(self._scroll, self._action_buttons[self._focused_btn_idx])

    def _keep_focus_in_sight(self, was: bool) -> None:
        """With a pad the next press goes to the focused button, so it has to be seen."""
        held = getattr(self.parent, "held", None)
        if was and self._focused_btn_idx >= 0 and held is not None and held() != KEYS:
            self._scroll.update_idletasks()
            if not self._focus_in_sight():
                scroll_into_view(self._scroll, self._action_buttons[self._focused_btn_idx])

    def view(self) -> PageView:
        return PageView(
            focus=self.focus_place(),
            focus_in_sight=self._focus_in_sight(),
            scrolled=self._scroll._parent_canvas.canvasy(0),
            places=self._places(),
            left_copies=self._left_copies,
            shown=self._shown,
            synopsis_open=self._synopsis_expanded,
            apply_waits=self._apply_waits > 0,
            running=self._running,
        )

    def take_over(self, old: PageView) -> None:
        """Show what the page this one replaces showed.

        A scan that ends can bring another status, a line or a question about a patch, and a finger
        may be on its way to a button then.
        """
        if self.game_data.get("path") and self.run is None:
            self._left_copies = old.left_copies  # until they are measured again
            self._running = old.running
            self._show_fixes()
        self._synopsis_expanded = old.synopsis_open
        self._shown = STORY if old.shown == COPIES and not self._left_copies or self.run is not None else old.shown
        if self._btn_details is not None and self._shown == DETAILS:
            self._btn_details.configure(text="Hide details")
        self._build_lines()
        self._place_parts()
        self._show_story()
        self.restore_focus(old.focus)
        now = {button._action_name: button for button in self._action_buttons}
        for name in AT_ONCE:
            if name in now and (old.apply_waits or name not in old.focus[0]):
                self._let_apply_wait(now[name])
        self._hold_clicks_if_moved(old.places)
        canvas = self._scroll._parent_canvas
        self._scroll.stretch()
        canvas.update_idletasks()
        canvas.yview_moveto(old.scrolled / max(self._scroll.winfo_reqheight(), 1))
        self._keep_focus_in_sight(old.focus_in_sight)

    def opened_by_press(self) -> None:
        """A press on a card opened this page. The second one of a double press must not start the patch or the game."""
        for button in self._action_buttons:
            if button._action_name in AT_ONCE:
                self._let_apply_wait(button)

    def _let_apply_wait(self, button: Any) -> None:
        """The other actions ask first or change no game file, but those in ``AT_ONCE`` act at once.

        It came up where something else was, so a press right now was meant for that.
        """
        self._apply_waits += 1
        color = button.cget("text_color")
        button.configure(state="disabled", text_color_disabled=color)

        def ready() -> None:
            if button.winfo_exists():
                button.configure(state="normal")
            self._apply_waits -= 1  # last: whoever waits for it may press any of them then

        self.winfo_toplevel().after(NEW_APPLY_PAUSE_MS, ready)

    def _to_library(self) -> None:
        """The button works for as long as it is on the page. A question counts as cancelled, and a running job goes on."""
        if isinstance(self._confirm, FixPanel):
            self._confirm.on_leave()
        self._close_confirm()
        self._go_back()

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
        self._no_clicks_until = 0.0  # the pad goes to what has the focus, wherever that is
        if button is getattr(self, "switch_luna_steam", None):
            # A press flips the switch and runs its command (which asks first).
            button.toggle()
            return
        button._press()

    def _focus_rows(self) -> List[List[Any]]:
        """The rows the pad moves through, as they stand on the page."""
        more = [self._btn_synopsis_more] if self._btn_synopsis_more is not None else []
        lines = [[button] for button in self._line_buttons]
        side = [list(row) for row in in_rows(self._side_buttons, self.layout.columns)]
        rows = [self._on_picture(), self._parts_shown, self._strip.buttons, *lines, more, *side]
        return [row for row in rows if row]

    def _collect_buttons(self) -> None:
        """After a part of the page was made again. The focus stays on the button with the same name."""
        place = self.focus_place()
        self._action_buttons = [button for row in self._focus_rows() for button in row]
        names = [button._action_name for button in self._action_buttons]
        old, index = place
        if 0 <= index < len(old):
            if old[index] in names:
                self._focused_btn_idx = names.index(old[index])
            else:
                self.restore_focus(place)
        self._paint_button_focus(scroll=False)

    def hints(self) -> List[Hint]:
        """What the pad does here."""
        if isinstance(self._confirm, (StripQuestion, CoverChoice, FixPanel)):
            return self._confirm.hints()
        if self._confirm is not None:
            return [("A", "Select"), ("B", "Back")]
        found: List[Hint] = []
        if 0 <= self._focused_btn_idx < len(self._action_buttons):
            button = self._action_buttons[self._focused_btn_idx]
            is_switch = button is getattr(self, "switch_luna_steam", None)
            found.append(("A", "Switch" if is_switch else button.cget("text")))
        if ("A", BACK) not in found:
            found.append(("B", BACK))
        if len(self._part_buttons) > 1:
            found.append(("L1 R1", "Other games"))
        if self._scroll._parent_canvas.yview() != (0.0, 1.0):
            found.append(("R-stick", "Scroll"))
        return found

    def _tell_hints(self) -> None:
        tell = getattr(self.parent, "update_controller_prompts", None)
        if tell is not None and getattr(self.parent, "_game_page", None) is self:
            tell(self.parent._focused_zone)

    def _handle_controller_input(self, action: str):
        if self._confirm is not None:
            self._confirm.handle_action(action)
            return
        if not self._action_buttons:
            if action == ACTION_BACK:
                self._go_back()
            return
        if action in MOVES:
            target = step(self._focus_rows(), self._focused_btn_idx, action)
            if target is not None:
                self._focused_btn_idx = target
        elif action == ACTION_SELECT:
            self._invoke(self._focused_btn_idx)
        elif action == ACTION_BACK:
            self._go_back()
        self._paint_button_focus()

    def _paint_button_focus(self, scroll: bool = True) -> None:
        focused = None
        for index, button in enumerate(self._action_buttons):
            if button.winfo_exists():
                on = index == self._focused_btn_idx
                paint_ring(button, on)
                focused = getattr(button, "_focus_ring", button) if on else focused
        if focused is not None and scroll:
            scroll_into_view(self._scroll, focused)
        self._tell_hints()


def show_game_detail_modal(
    parent: Any,
    app_id: str,
    game_data: LibraryGame,
    status_info: LibraryStatusInfo,
    on_close: Optional[Callable[[], None]] = None,
) -> GamePage:
    """Mount the game page inside parent. Used by GUI tests."""
    page = GamePage(parent, app_id, game_data, status_info, on_back=on_close, host=parent)
    page.pack(fill="both", expand=True)
    return page


GameDetailModal = GamePage
