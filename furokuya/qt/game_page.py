"""The page of a game: what it shows, and what a press on it does.

There is one of these for as long as the window is open. A game that is opened, a scan that ends
and an answer from a worker change what is shown in place. QML draws it (``qml/pages/game``).
"""

from __future__ import annotations

import logging
import threading
import time
import warnings
from functools import lru_cache, partial
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from PySide6.QtCore import Property, QObject, Qt, Signal, Slot
from PySide6.QtQml import QQmlPropertyMap

from ..disk_space import format_bytes
from ..left_copies import LeftCopies, find_left_copies, in_one_line
from ..novel_parts import Novel, includes
from ..steam_play import steam_game_id
from ..steamos_helper import SteamOSHelper
from ..types import LibraryGame, LibraryStatusInfo, PatchQuestion
from ..vndb_scanner import VNDBScanner
from . import dialogs, furoko, hidden, how_it_runs, luna_state, patch_question, playing, save_jobs, saves_page, vndb_details
from .banner import Banner
from .button_names import KEYS
from .constants import APPLY, GET_PATCH, HIDE, MARK, MARK_NOT_PATCHED, MARK_PATCHED, PLAY, SHOW_AGAIN, STOP
from .covers import cover_url
from .fix_panel import FixPanel, Panel
from .fix_words import question as ask_about
from .focus import MOVES, Control, in_rows, step
from .game_status import facts, proton_text, status_lines, status_word, strip_colors, strip_text, vndb_url
from .game_status import how_it_runs as says_how_it_runs
from .how_it_runs import Running
from .links import open_link
from .look import BADGES, Font, first_lines, line_height, text_width, wrapped
from .luna_state import LunaState
from .page_layout import PageLayout, page_layout
from .page_question import BARE, DANGER, DARK, LIGHT, OUTLINE, Button, Hint, PageQuestion
from .patch_run import Counted, PatchRun
from .rows import Rows
from .theme import (
    COLOR_ON_SELECTED,
    MIN_TOUCH_TARGET,
    STRIP_FAILED,
    STRIP_NOTICE,
    STRIP_READY,
    ink_of,
)

logger = logging.getLogger(__name__)

BACK = "Back to library"
CHANGE_NOVEL, FIND_NOVEL, CHANGE_TITLE = "Change novel", "Find on VNDB", "Change title"
FIX = "Doesn't run right?"
STOP_NOW = "stop now"  # the answer, and not the button that asks
STEAM_HIDING = "steam hiding"  # the button for both
HIDE_IN_STEAM, SHOW_IN_STEAM = "Hide in Steam", "Show in Steam"
LUNA_SWITCH = "luna option"
SAVES = saves_page.TITLE
AT_ONCE = (APPLY, PLAY, HIDE, SHOW_AGAIN, MARK, STEAM_HIDING)  # these do something without a question
# So long they take no press where they came up under a finger, or right after the press that opened the page.
PAUSE_S = 0.6
MORE, LESS = "Read the full synopsis", "Show less"
STORY, COPIES, DETAILS = "story", "copies", "details"  # what stands on the left
PATCHING_NOTE = (
    "Your game stays as it was until the last step. Don't start it before Furokuya is done. "
    "You can look around the library in the meantime."
)
STEAM_RESTORE_MEASURING = "Measuring the install to show the free space it needs…"
BACKUP_UNREADABLE_NOTE = (
    "Furokuya cannot read the backup of this game right now. Check that its drive works, then scan again. "
    "Until then Furokuya does not patch or restore it."
)
STEAM_CLOSED_NOTE = (
    "Steam must be closed for this: if it is running, Furokuya asks to exit it first "
    "(in Game Mode the change waits until Steam is closed)."
)
_PART_WIDTH, _PART_GAP = 170, 8  # the least width of a button for a part of the novel
_BESIDE_BACK = 24 + 100 + 12  # where the room beside the way back begins
_TWO_ROWS = 14 + MIN_TOUCH_TARGET + 8 + MIN_TOUCH_TARGET + 14  # the least height of a picture with two rows of buttons
_STORY_END = 12  # the least room below the story
_INSET = 6  # the ring around a button in the story sticks out of it that much to the left


def steam_restore_intro(name: str) -> str:
    return (
        f"This removes the patch files from {name}, then starts a Steam file check "
        "that downloads the original files again. The patch will be gone."
    )


def steam_restore_space_text(install_path: Any) -> str:
    """The free-space part of the question. "" when it is not known. It walks the whole install, so only on a worker."""
    if not install_path:
        return ""
    from ..patch_execution import PatchExecutionEngine

    try:
        needed, free = PatchExecutionEngine.steam_restore_space(install_path)
    except OSError:
        logger.warning("Could not measure the install for the Steam restore confirm", exc_info=True)
        return ""
    space = f"Furokuya first stages a copy of the install. This can need up to {format_bytes(needed)} free on the game's drive"
    if free is None:
        return space + "."
    space += f" ({format_bytes(free)} free now)."
    if free < needed:
        space += " That may not be enough if the drive cannot hardlink files (exFAT, FAT)."
    return space


def main_look(word: str) -> str:
    """The button that stands out, on the strip of this status."""
    return DARK if word in ("Ready", "Patched") else LIGHT


def primary_text(word: str, status: LibraryStatusInfo) -> str:
    """The step a patch needs next. "" when there is none."""
    if word == "Ready":
        return APPLY
    if status.get("no_patch_needed"):
        return ""
    if word == "Patched":
        return "Re-apply"
    return GET_PATCH if word == "Missing" and vndb_url(status) else ""


def result_shown(result: Any, app_id: str, status: LibraryStatusInfo) -> bool:
    """Whether the page says how this patch went. The look at the game afterwards has the last word."""
    return isinstance(result, PatchRun) and result.app_id == app_id and (
        result.worked is False or status_word(status) == "Patched")


def copies_text(shown: str, copies: Sequence[LeftCopies]) -> str:
    if shown == COPIES:
        return "Hide"
    return "What are they?" if sum(kind.number for kind in copies) > 1 else "What is it?"


def parts_with_room(ids: Sequence[str], chosen: str, layout: PageLayout) -> List[str]:
    """The part that is open and those around it."""
    fitting = max((layout.width - 2 * layout.margin + _PART_GAP) // (_PART_WIDTH + _PART_GAP), 1)
    at = ids.index(chosen) if chosen in ids else 0
    first = max(min(at - fitting // 2, len(ids) - fitting), 0)
    return list(ids[first:first + fitting])


def next_focus(before: Tuple[List[str], int], now: Sequence[str], running: bool) -> int:
    """Where the focus goes when the buttons are other ones.

    It stays on the button with the same name. When that is gone, its nearest neighbour gets it, but never one
    of ``AT_ONCE``: the press that was meant for the old button would start it. With nothing else left, no
    button has the focus until the user moves it. While a patch is applied there is nothing to press at once.
    """
    names, index = before
    if not now:
        return -1
    had = 0 <= index < len(names)
    if had and names[index] in now:
        return list(now).index(names[index])
    if running:
        return -1
    near = names[index + 1:] + names[:index][::-1] + list(now) if had else list(now)
    wanted = next((name for name in near if name in now and name not in AT_ONCE), None)
    return -1 if wanted is None else list(now).index(wanted)


class GamePage(QObject):
    """What the page of the open game shows. ``view`` holds the single values for QML, the models hold the rows."""

    holdPlaces = Signal()  # QML answers at once with ``notePlaces``
    scrollBy = Signal(float)
    scrollTo = Signal(float)
    keepInSight = Signal(str)  # only when it was, before ``holdPlaces``
    _found = Signal(int, str, int, object, object)

    def __init__(self, host: Any) -> None:
        super().__init__(host)
        self.host = host
        with warnings.catch_warnings():  # PySide6 6.12 calls every way to make one deprecated
            warnings.simplefilter("ignore", DeprecationWarning)
            self.view = QQmlPropertyMap()
        self.view.setParent(self)
        self._shown: Dict[str, Any] = {}  # what ``view`` holds, so that only news goes to QML
        self._models = {name: Rows(self) for name in ("picture", "parts", "strip", "lines", "steps", "actions", "covers", "panel")}
        self.banner = Banner(host)
        self.banner.changed.connect(self._show_banner)
        host.shell.pixelRatioChanged.connect(self._other_ratio)
        self._found.connect(self._worker_done, Qt.ConnectionType.QueuedConnection)
        self.layout = page_layout(1280, 756)
        self.is_open = False
        self._visit = 0
        self._asked: Dict[str, int] = {}
        self._reset("", {}, {})
        self._put_empty()

    # ------------------------------------------------------------ which game

    def _reset(self, app_id: str, game: LibraryGame, status: LibraryStatusInfo) -> None:
        self._visit += 1
        self.app_id, self.game_data, self.status_info = app_id, game, status
        self.title = str(game.get("name") or "Visual novel")
        self.run: Optional[PatchRun] = None
        self.result: Optional[PatchRun] = None  # how the patch went that this page followed
        self.confirming = False
        # Set by the window when it has news for this page that waits for the answer.
        self.refresh_due = self.game_gone = False
        self._question: Optional[PageQuestion] = None
        self._dialog: Any = None
        self._after_answer: List[Callable[[], None]] = []
        self._running = Running()
        self._luna = LunaState()
        self._left_copies: List[LeftCopies] = []
        self._saves_backed_up = 0.0  # when the last backup of them was made
        self._left = STORY
        self._synopsis_open = False
        self._buttons: Dict[str, Button] = {}
        self._focus_rows: List[List[str]] = []
        self._ready_at: Dict[str, float] = {}  # the buttons in AT_ONCE that take no press yet
        self._places: Dict[str, Tuple[float, float]] = {}  # where the buttons were before the page changed
        self._no_clicks_until = 0.0
        self._vn_id = str((status.get("vn_info") or {}).get("vn_id") or "")
        self._vn_details: Mapping[str, Any] = {}

    def open(self, app_id: str, game: LibraryGame, status: LibraryStatusInfo) -> None:
        """Show this game. A press opened it: the second one of a double press must not start the patch or the game."""
        self._drop_question()
        self._reset(str(app_id), game, status)
        self.is_open = True
        scanner = self.host.vndb_scanner
        if self._vn_id and isinstance(scanner, VNDBScanner):
            self._vn_details = vndb_details.stored(self.host, self._vn_id)
        self._follow_patch()
        self._render()
        first = "problem" if self.result is not None and not self.result.worked else ""
        self.focus_index = self._names().index(first) if first in self._names() else self._first_in_strip()
        self._ready_at = {name: time.monotonic() + PAUSE_S for name in self._names() if name in AT_ONCE}
        self.scrollTo.emit(0.0)
        self._look_around()

    def leave(self) -> None:
        self._drop_question()
        self.is_open = False
        self._reset("", {}, {})
        self.banner.leave()

    def refresh(self, game: LibraryGame, status: LibraryStatusInfo) -> None:
        """A scan or a job may have changed the game. What the user looks at stays where it is."""
        if self.confirming:
            self.refresh_due = True
            return
        had = set(self._names())
        self.game_data, self.status_info = game, status
        self.title = str(game.get("name") or "Visual novel")
        self._follow_patch()
        if self.run is not None:
            self._left = STORY
        elif not game.get("path"):
            self._left_copies, self._running = [], Running()
            self._left = STORY if self._left == COPIES else self._left
        self._changed(new_buttons=had)
        self._look_around()

    def _follow_patch(self) -> None:
        run, result = self.host._patch_run, self.host._patch_result
        self.run = run if isinstance(run, PatchRun) and run.app_id == self.app_id else None
        self.result = result if self.run is None and result_shown(result, self.app_id, self.status_info) else None

    @property
    def visit(self) -> int:
        """Another number each time a page is opened or left, also for the same game."""
        return self._visit

    @property
    def fixes_on(self) -> int:
        """How many changes of Furokuya are on for this game."""
        return self._running.fixes

    def patch_moved_on(self) -> None:
        """The window heard from the patch that is being applied."""
        if self.run is not None:
            self._put(**self._run_values(self.run))
            self._models["steps"].sync(self._steps(self.run))

    # ------------------------------------------------------------ workers

    def ask_worker(self, name: str, work: Callable[[], Any], done: Callable[[Any], None]) -> None:
        """For what the page asks right now, so the answer does not wait for the end of the question."""
        self._off_window(name, work, done, at_once=True)

    def _off_window(self, name: str, work: Callable[[], Any], done: Callable[[Any], None], at_once: bool = False) -> None:
        """Run ``work`` on a worker, then ``done`` with its result here.

        Steam's files, Proton prefixes and big installs can be on slow or hung drives. An answer for a page that
        was left, or one that was asked for again meanwhile, is not used.
        """
        visit = self._visit
        self._asked[name] = number = self._asked.get(name, 0) + 1
        show = done if at_once else lambda value: self._when_answered(lambda: done(value))

        def run() -> None:
            try:
                value = work()
            except Exception:
                logger.warning("Game page background check %s failed", name, exc_info=True)
                return
            if not self.host.to_window.send(self._found, visit, name, number, show, value):
                logger.debug("Nobody waits for %s any more", name)

        threading.Thread(target=run, name=f"FurokuyaGamePage-{name}", daemon=True).start()

    @Slot(int, str, int, object, object)
    def _worker_done(self, visit: int, name: str, number: int, done: Callable[[Any], None], value: Any) -> None:
        if self.host.closed or visit != self._visit or not self.is_open or self._asked.get(name) != number:
            return
        try:
            done(value)
        except Exception as exc:
            logger.error("Game page update after %s failed", name, exc_info=True)
            from .errors import report

            report(exc)

    def _when_answered(self, call: Callable[[], None]) -> None:
        """What comes while the page asks something is shown after the answer."""
        if self.confirming:
            self._after_answer.append(call)
        else:
            call()

    def _look_around(self) -> None:
        """Everything the page shows that has to be read from a drive or the network."""
        app_id, game, host = self.app_id, self.game_data, self.host
        if not app_id:
            return
        self._look_for_picture()
        scanner, vn_id = host.vndb_scanner, self._vn_id
        if vn_id and isinstance(scanner, VNDBScanner) and scanner.details_outdated(vn_id):
            self._off_window("details", lambda: scanner.load_details(vn_id), self._show_vn_details)
        if self.status_info.get("is_installed", True):
            known = bool(self._steam_engine())
            self._off_window("engine and Proton", lambda: how_it_runs.read(host, app_id, game, known), self._show_running)
        if self.run is not None:
            return
        path = game.get("path")
        if path:
            self._off_window("left copies", lambda: _copies_in(path), self._show_left_copies)
        self._off_window("luna", lambda: luna_state.read(host, app_id, game), self._show_luna)
        self.note_saves(app_id)
        ask = getattr(host.non_steam_manager, "is_hidden_in_steam", None)
        if ask is not None:
            steam_id = _steam_id(app_id, game)
            self._off_window("hidden in Steam", lambda: ask(steam_id), lambda _hidden: self._changed(hold=False))

    def _look_for_picture(self) -> None:
        """Search the pictures Steam has. The answer is kept, so this is done once for a game."""
        manager, app_id = self.host.cover_manager, self.app_id
        if manager.hero_needs_steam_lookup(app_id) is not True:
            return
        from ..cover_art_manager import CoverArtManager

        hero, scanner = manager.get_cached_hero_path(app_id), self.host.steam_scanner

        def find() -> bool:
            root = scanner.get_steam_root()
            return CoverArtManager.find_steam_library_hero(app_id, Path(root) if root else None, hero) is True

        def show(found: bool) -> None:
            manager.note_steam_hero_search(app_id, found)
            if found:
                self.banner.again()

        self._off_window("hero", find, show)

    def note_art(self, app_id: str) -> None:
        if self.is_open and app_id == self.app_id:
            self.banner.again()

    def _show_vn_details(self, details: Optional[Dict[str, Any]]) -> None:
        if details and details != self._vn_details:
            self._vn_details = details
            vndb_details.note(self.host, self._vn_id, details)
            self._changed()

    def _show_running(self, found: Running) -> None:
        if found != self._running:
            self._running = found
            self._changed()

    def _show_left_copies(self, copies: List[LeftCopies]) -> None:
        if copies == self._left_copies:
            return
        self._left_copies = copies
        if self._left == COPIES and not copies:
            self._left = STORY
        self._changed()

    def _show_luna(self, state: LunaState) -> None:
        if state != self._luna:
            self._luna = state
            self._changed(hold=False)

    def note_saves(self, app_id: str) -> None:
        """The saves of a game may have a new backup."""
        if self.is_open and app_id == self.app_id and save_jobs.possible(app_id, self.game_data):
            saved = save_jobs.SavedGame(self.host, app_id, self.game_data)
            self._off_window("saves", lambda: saved.store().last(), self._show_saves)

    def _show_saves(self, last: float) -> None:
        if last != self._saves_backed_up:
            self._saves_backed_up = last
            self._changed(hold=False)

    def show_steam_hiding(self, _hidden: bool) -> None:
        """Another press, or Steam itself, changed whether the game is hidden there."""
        self._changed(hold=False)

    # ------------------------------------------------------------ what QML reads

    @Property(QObject, constant=True)
    def values(self) -> QObject:
        return self.view

    def _model(self, name: str) -> QObject:
        return self._models[name]

    pictureModel = Property(QObject, lambda self: self._model("picture"), constant=True)
    partsModel = Property(QObject, lambda self: self._model("parts"), constant=True)
    stripModel = Property(QObject, lambda self: self._model("strip"), constant=True)
    linesModel = Property(QObject, lambda self: self._model("lines"), constant=True)
    stepsModel = Property(QObject, lambda self: self._model("steps"), constant=True)
    actionsModel = Property(QObject, lambda self: self._model("actions"), constant=True)
    coversModel = Property(QObject, lambda self: self._model("covers"), constant=True)
    panelModel = Property(QObject, lambda self: self._model("panel"), constant=True)

    def _put(self, **values: Any) -> None:
        for name, value in values.items():
            if name not in self._shown or self._shown[name] != value:
                self._shown[name] = value
                self.view.insert(name, value)

    def _put_empty(self) -> None:
        """QML reads every value from the start, so there is one for each."""
        self._put(
            running=False, step="", now="", count="", percent="", share=0.0, choosing=False, faded=False, advising=False, panelHeight=0,
            word="", line1="", line2="", ground=STRIP_READY[0], ink=ink_of(STRIP_READY), left=STORY, title="", titleSize=40,
            facts="", runs="", synopsis="", synopsisLines=0, synopsisButton="", copies=[], details=[], note=PATCHING_NOTE,
            partsLeft=0, partsTop=0, viewHeight=0.0, contentHeight=0.0, storyRoom=0, **self.banner.shown,
            **self._layout_values(0, 100),
        )

    @Slot(float, float)
    def noteSize(self, width: float, height: float) -> None:
        """The page has another size. Before the window is on the screen it has none."""
        if width < 300 or height < 200:
            return
        layout = page_layout(width, height)
        if layout != self.layout:
            self.layout = layout
            if self.is_open:
                self._render()
                self._tell_focus()

    @Slot()
    def _other_ratio(self) -> None:
        if self.is_open:
            self._render()

    @Slot(float, float)
    def noteScroll(self, view: float, content: float) -> None:
        """What fits and how much there is. The hints name the stick when there is more to see."""
        scrolled = self.scrolls
        self._put(viewHeight=float(view), contentHeight=float(content))
        if self.is_open and scrolled != self.scrolls:
            self.host.shell.sync_hints()

    @property
    def scrolls(self) -> bool:
        return self._shown["contentHeight"] > self._shown["viewHeight"] + 1

    @Slot("QVariantMap")
    def notePlaces(self, places: Dict[str, Any]) -> None:
        self._places = {name: (float(place["x"]), float(place["y"])) for name, place in places.items()}

    # ------------------------------------------------------------ showing

    def _changed(self, hold: bool = True, new_buttons: Optional[Set[str]] = None) -> None:
        """Show what is different now. ``hold``: a finger may be on its way to a button that goes somewhere else."""
        if not self.is_open:
            return
        if hold:
            self._places = {}
            self.holdPlaces.emit()
            self._no_clicks_until = time.monotonic() + PAUSE_S
        before = self.focus_place()
        self._render()
        now = time.monotonic()
        if new_buttons is not None:
            waits = any(ready > now for ready in self._ready_at.values())
            for name in self._names():
                if name in AT_ONCE and (waits or name not in new_buttons):
                    self._ready_at[name] = now + PAUSE_S
        self.focus_index = next_focus(before, self._names(), self.run is not None)
        self._tell_focus()
        if hold and self.host.held() != KEYS and self.focused_name():
            self.keepInSight.emit(self.focused_name())  # with a pad the next press goes there, so it has to be seen

    def _render(self) -> None:
        """Work out the whole page. Only what is different reaches QML."""
        self._buttons = {}
        layout, question = self.layout, self._question
        panel = question if isinstance(question, FixPanel) else None
        picture = self._picture_buttons() if panel is None else []
        strip = self._strip()
        lines = self._line_rows()
        actions = self._action_rows() if self.run is None else []
        choosing = question is not None and bool(question.covers)
        below = 0 if choosing or panel is not None else sum(row["height"] for row in lines) + max(len(lines) - 1, 0)
        rows = -(-len(actions) // layout.columns) if layout.columns > 1 else 4
        banner = layout.banner(below, choosing, rows)
        if picture and not choosing and self._part_ids():
            banner = max(banner, _TWO_ROWS)  # the parts would cover the buttons in the row above
        gap = layout.gap - (4 if below else 0)
        parts = self._part_rows(banner)
        more = self._show_left_side(layout.height - banner - layout.strip - below - gap)
        self._put(
            **self._layout_values(banner, gap), choosing=choosing, faded=question is not None and question.fades and not choosing,
            running=self._run_shown() is not None, advising=panel is not None,
        )
        models = self._models
        models["picture"].sync(picture)
        models["parts"].sync(parts)
        models["strip"].sync(strip)
        models["lines"].sync(lines)
        models["actions"].sync(actions)
        models["steps"].sync(self._steps(self.run) if self.run is not None else [])
        models["covers"].sync(self._cover_rows(question) if question is not None else [])
        self._draw_panel()
        if question is not None:
            self._focus_rows = question.rows(layout, self.cover_columns)
        else:
            self._focus_rows = [
                [row["key"] for row in picture], [row["key"] for row in parts], [row["key"] for row in strip],
                *([row["key"]] for row in lines if row["button"]), [more] if more else [],
                *([row["key"] for row in some] for some in in_rows(actions, layout.columns)),
            ]
            self._focus_rows = [row for row in self._focus_rows if row]
        self._ask_for_picture(banner)

    def _draw_panel(self) -> None:
        """What stands below the strip in place of the lines, the story and the actions."""
        panel = self._question
        rows: List[Dict[str, Any]] = []
        if isinstance(panel, FixPanel):
            rows, height = panel.draw(self.layout)
            self._buttons.update({button.name: button for button in panel.below})
            self._put(panelHeight=height)
        self._models["panel"].sync(rows)

    def _run_shown(self) -> Optional[Counted]:
        """What the strip says the progress of."""
        return self._question.run if isinstance(self._question, FixPanel) else self.run

    def _layout_values(self, banner: int, gap: int) -> Dict[str, Any]:
        layout = self.layout
        big = layout.sized
        return {
            "compact": layout.compact, "margin": layout.margin, "banner": banner, "stripHeight": layout.strip,
            "gap": gap, "story": layout.story, "actionsAt": layout.actions_at, "actions": layout.actions,
            "columns": layout.columns, "coverWidth": layout.cover[0], "coverHeight": layout.cover[1],
            "moreWidth": text_width(Font(16, bold=True), MORE) + 2 * _INSET, "coverGap": big(28, 24), "coverColumns": self.cover_columns, "wordSize": big(28, 24), "textSize": big(16, 15),
            "storySize": big(17, 16), "meter": big(500, 380),
        }

    @property
    def cover_columns(self) -> int:
        layout, gap = self.layout, self.layout.sized(28, 24)
        return max(1, (layout.width - 2 * layout.margin + gap) // (layout.cover[0] + gap))

    def _ask_for_picture(self, banner: int) -> None:
        window = self.host._window
        behind = (window.width(), window.height()) if window is not None else (0, 0)
        self.banner.ask(self.app_id, (self.layout.width, banner), self.pose(), behind, self.host.shell.pixelRatio)

    @Slot()
    def _show_banner(self) -> None:
        self._put(**self.banner.shown)
        self.host.dialogs.repaint()

    def pose(self) -> str:
        """How Furoko stands in the picture. She is there while something happens, and not on a page at rest."""
        if self._question is not None and not self._question.covers:
            return self._question.pose
        if self.run is not None:
            return furoko.PATCHING
        if self.result is not None:
            return furoko.DONE if self.result.worked else furoko.WORRIED
        return furoko.QUESTION if self.open_question() is not None else ""

    def _row(self, button: Button, font: Font, padding: int, **more: Any) -> Dict[str, Any]:
        """A button for QML. It is also noted for its press."""
        self._buttons[button.name] = button
        return {
            "key": button.name, "text": button.text, "look": button.look, "enabled": button.enabled,
            "size": font.size, "width": text_width(font, button.text) + padding, "icon": "", "iconInk": "", "note": "",
            **more,
        }

    # ------------------------------------------------------------ on the picture

    def _picture_buttons(self) -> List[Dict[str, Any]]:
        """Across from the way back, from left to right. Up from the strip leads there."""
        if self.run is not None or self.result is not None:
            return []
        host, app_id, game = self.host, self.app_id, self.game_data
        is_hidden = hidden.is_hidden(host, app_id)
        change = hidden.show_again if is_hidden else hidden.hide
        buttons = [Button(SHOW_AGAIN if is_hidden else HIDE, SHOW_AGAIN if is_hidden else HIDE,
                          lambda: change(host, app_id, game), BARE)]
        in_steam = SHOW_IN_STEAM if host.config_manager.hidden_in_steam(_steam_id(app_id, game)) else HIDE_IN_STEAM
        buttons.insert(0, Button(STEAM_HIDING, in_steam, lambda: host.change_steam_hiding(app_id, game), BARE))
        if game.get("is_non_steam"):  # Steam's own id says which novel the others are
            novel = CHANGE_NOVEL if self.novel().get("vn_id") else FIND_NOVEL
            buttons.insert(0, Button(novel, novel, lambda: host.change_novel(app_id, game), BARE))
            buttons.insert(0, Button(CHANGE_TITLE, CHANGE_TITLE, lambda: host.change_title(app_id, game), BARE))
            marked = bool(self.status_info.get("no_patch_needed"))
            if marked or status_word(self.status_info) != "Patched":
                buttons.insert(0, Button(MARK, MARK_NOT_PATCHED if marked else MARK_PATCHED,
                                         lambda: host.mark_patched(app_id, game, not marked), BARE))
        # Up to five have to fit beside the way back. In a narrow window they get closer to their texts, then smaller.
        room = self.layout.width - _BESIDE_BACK - 24
        for size, padding in ((self.layout.sized(17, 15), 32), (15, 20), (14, 12)):
            rows = [self._row(button, Font(size, bold=True), padding) for button in buttons]
            if sum(row["width"] + _PART_GAP for row in rows) - _PART_GAP <= room:
                break
        return rows

    def _part_ids(self) -> List[str]:
        novel = self.host.library.novel_of(self.app_id)
        games = self.host._all_supported_games
        return [part for part, _name in novel.parts if part in games] if isinstance(novel, Novel) else []

    def _part_rows(self, banner: int) -> List[Dict[str, Any]]:
        """A button for each part of the novel there is room for. Each says what can be done with its part, as the covers do."""
        ids = self._part_ids()
        if not ids:
            return []
        layout, library, games = self.layout, self.host.library, self.host._all_supported_games
        novel, shown = library.novel_of(self.app_id), parts_with_room(ids, self.app_id, layout)
        left, top = layout.margin, banner - MIN_TOUCH_TARGET - 14
        if top < 14 + MIN_TOUCH_TARGET + 8:  # a low picture: beside the way back
            left, top = _BESIDE_BACK, 14
        self._put(partsLeft=left, partsTop=top)
        width = min((layout.width - layout.margin - left + _PART_GAP) // len(shown) - _PART_GAP, 300)
        font = Font(layout.sized(16, 15), bold=True)
        rows = []
        for part in shown:
            chosen = part == self.app_id
            sign = BADGES.get(status_word(library.status_of(part, games[part])))
            text = first_lines(font, novel.name_of(part), max(width - (54 if sign else 24), 20), 1)
            button = Button(f"part {part}", text, partial(self.show_part, part, True), LIGHT if chosen else BARE)
            ink = COLOR_ON_SELECTED if chosen else sign[1] if sign else ""
            rows.append({**self._row(button, font, 0, icon=sign[0] if sign else "", iconInk=ink), "width": width})
        return rows

    def show_part(self, app_id: str, keep_focus: bool = False) -> None:
        """Open the page of another part of this novel."""
        if app_id == self.app_id or app_id not in self.host._all_supported_games:
            return
        self.host.library.press_card(app_id)
        name = f"part {app_id}"
        if keep_focus and name in self._names():
            self.focus_index = self._names().index(name)
            self._tell_focus()

    def next_part(self, step_by: int) -> None:
        """L1 and R1 go through the parts of the novel. Not while the page asks something."""
        ids = self._part_ids()
        if not self.confirming and len(ids) > 1 and self.app_id in ids:
            self.show_part(ids[(ids.index(self.app_id) + step_by) % len(ids)])

    # ------------------------------------------------------------ the strip

    def _strip(self) -> List[Dict[str, Any]]:
        """What the strip says, and the buttons on it."""
        colors, word, lines, buttons = self.strip_says()
        first, second = [*lines, "", ""][:2]
        self._put(ground=colors[0], ink=colors[1], word=word, line1=first, line2=second)
        run = self._run_shown()
        if run is not None:
            self._put(**self._run_values(run))
        font = Font(self.layout.sized(19, 17), bold=True)
        return [self._row(button, font, 2 * self.layout.sized(30, 22)) for button in buttons]

    def strip_says(self) -> Tuple[Tuple[str, str], str, Sequence[str], List[Button]]:
        """The colours, the word, the lines and the buttons."""
        asked = self._question
        if asked is not None:
            return asked.colors, asked.word if asked.run is None else asked.run.word, asked.lines, list(asked.buttons)
        if self.run is not None:
            return STRIP_READY, self.run.word, (), []
        if playing.runs(self.host, self.app_id, self.game_data):
            word, lines = playing.says(self.host, self.app_id, self.game_data)
            stops = playing.stops(self.host, self.app_id, self.game_data)
            return playing.COLORS, word, lines, [Button(STOP, STOP, self.ask_to_stop, DARK, enabled=not stops)]
        if self.result is not None:
            return self._says_result(self.result)
        question = self.open_question()
        if question is not None:
            choose = Button(f"question {question['patch']}", "Choose the game", partial(self._ask_patch, question), DARK)
            return STRIP_NOTICE, "Is this your patch?", patch_question.ask_lines(question), [choose, *self._play_button(OUTLINE)]
        word = status_word(self.status_info)
        return strip_colors(word), strip_text(word), status_lines(self.status_info), self._next_steps(word)

    def _says_result(self, run: PatchRun) -> Tuple[Tuple[str, str], str, Sequence[str], List[Button]]:
        lines = run.result_lines(bool(self.status_info.get("has_clean_backup")))
        if run.worked:
            return STRIP_READY, "All patched!", lines, [Button("back", BACK, self.to_library, DARK), *self._play_button(OUTLINE)]
        again = [Button(APPLY, "Try again", self._apply, OUTLINE)] if status_word(self.status_info) == "Ready" else []
        text = f"{run.problem}\n\n{run.more}".strip()
        details = Button("problem", "Show details", lambda: dialogs.notify(self.host, "Patch failed", text, level="error"), DARK)
        return STRIP_FAILED, "Patch failed", lines, [*again, details]

    def _next_steps(self, word: str) -> List[Button]:
        """The first one stands out and has the focus: the patch, until it is in place."""
        main, text = main_look(word), primary_text(word, self.status_info)
        if not text:
            return self._play_button(main)
        press = {APPLY: self._apply, GET_PATCH: self._open_vndb}.get(text, self._reapply)
        if word == "Patched":
            return [*self._play_button(main), Button(text, text, press, OUTLINE)]
        return [Button(text, text, press, main), *self._play_button(OUTLINE)]

    def _play_button(self, look: str) -> List[Button]:
        """Empty for a game that is not installed."""
        can_play = self.status_info.get("is_installed", True) and steam_game_id(self.app_id, self.game_data)
        return [Button(PLAY, PLAY, lambda: self.host.run_play(self.app_id, self.game_data), look)] if can_play else []

    @staticmethod
    def _run_values(run: Counted) -> Dict[str, Any]:
        return {"step": run.step_text, "now": run.now, "count": run.count, "percent": run.percent, "share": float(run.share)}

    @staticmethod
    def _steps(run: PatchRun) -> List[Dict[str, Any]]:
        """The steps of the patch: done, now, and next."""
        now = run.steps[-1][0] + 1 if run.ended else run.step
        return [
            {"key": f"step {number}", "number": str(shown), "text": text, "done": number < now, "now": number == now}
            for shown, (number, text) in enumerate(run.steps, 1)
        ]

    # ------------------------------------------------------------ patches that may be for this game

    def questions(self) -> List[PatchQuestion]:
        found = list(self.host.repo.questions_for(self.app_id))
        if self.status_info.get("no_patch_needed"):  # an answer can still be changed
            return [question for question in found if question["answer"] is not None]
        return found

    def open_question(self) -> Optional[PatchQuestion]:
        """The one the strip asks: only when there is nothing better to say."""
        if status_word(self.status_info) in ("Ready", "Patched"):
            return None
        return next((question for question in self.questions() if question["answer"] is None), None)

    def _ask_patch(self, question: PatchQuestion) -> None:
        patch_question.ask(self.host, question)

    def choose_by_cover(
        self, word: str, lines: Sequence[str], options: Sequence[Tuple[str, str]], focused: str,
        on_choice: Callable[[Optional[str]], None],
    ) -> None:
        """Ask which game is meant. The covers take the place of the story and the actions."""
        notes = {self.app_id: "The page you came from", "": "Furokuya stops asking"}
        covers = [(name, value, notes.get(value, "In your library")) for name, value in options]
        values = [value for _name, value in options]
        cancel = Button("cancel", "Cancel", lambda: self.answer(None), OUTLINE)
        first = f"cover {focused}" if focused in values else f"cover {values[0]}" if values else "cancel"
        self._ask_on_page(PageQuestion(word, lines, [cancel], first, on_choice, covers))

    def _cover_rows(self, question: PageQuestion) -> List[Dict[str, Any]]:
        font, width = Font(self.layout.sized(17, 16), bold=True), self.layout.cover[0]
        rows = []
        for name, value, note in question.covers:
            key = f"cover {value}"
            self._buttons[key] = Button(key, name, partial(self.answer, value))
            url = cover_url(self.host, value) if value else ""
            rows.append({"key": key, "name": first_lines(font, name, width, 3), "note": note, "url": url})
        return rows

    # ------------------------------------------------------------ the lines below the strip

    def _line_rows(self) -> List[Dict[str, Any]]:
        if self.run is not None:
            return []
        lines: List[Tuple[str, str, Optional[Button]]] = []
        in_strip = self.open_question()
        for question in self.questions():
            if question["answer"] is None and question is not in_strip:
                name = f"question {question['patch']}"
                button = Button(name, "Choose the game", partial(self._ask_patch, question))
                lines.append((name, patch_question.ask_lines(question)[0], button))
        if self._running.trial is not None:
            lines.append(("fix", ask_about(self._running.trial), Button("fix", "Answer", self._find_fix)))
        note = "" if self.status_info.get("no_patch_needed") else self.host.repo.unused_note(self.app_id)
        unreadable = BACKUP_UNREADABLE_NOTE if self.status_info.get("backup_unreadable") else ""
        lines += [(key, text, None) for key, text in (("note", note), ("backup", unreadable)) if text]
        if self._left_copies:
            what = Button("copies", copies_text(self._left, self._left_copies), partial(self._switch_left, COPIES))
            lines.append(("copies", in_one_line(self._left_copies), what))
        return [self._line_row(*line) for line in lines]

    def _line_row(self, key: str, text: str, button: Optional[Button]) -> Dict[str, Any]:
        layout, font = self.layout, Font(self.layout.sized(16, 15))
        room = layout.width - 2 * layout.margin
        made = self._row(button, Font(15, bold=True), 36) if button is not None else {}
        if made:
            room -= 24 + made["width"]
        room = max(int(room), 180)
        height = max(layout.line, 22 * _line_count(font, text, room - 4) + 12)
        return {"key": key, "line": text, "room": room, "height": height, "button": made}

    # ------------------------------------------------------------ the left side

    def novel(self) -> Mapping[str, Any]:
        """Developer, release, length and synopsis: the latest Furokuya has."""
        return self._vn_details or self.status_info.get("vn_info") or {}

    def _steam_engine(self) -> str:
        """The engine VNDB names for the Steam release, when this is that release."""
        if self.game_data.get("is_non_steam"):
            return ""
        return (self.status_info.get("vn_info") or {}).get("engine") or ""

    def engine(self) -> str:
        """The files are those of this copy. What VNDB says about other releases comes after them."""
        return self._steam_engine() or self._running.engine or self.novel().get("usual_engine") or ""

    def _show_left_side(self, room: int) -> str:
        """The story, or what stands in its place. Returns the name of the button in it, or ""."""
        layout, width = self.layout, self.layout.story
        size = layout.sized(40, 30)
        if _line_count(Font(size, bold=True), self.title, width) > 2:
            size = layout.sized(28, 22)
        more = ""
        values: Dict[str, Any] = {"left": self._left, "title": self.title, "titleSize": size}
        if self._left == COPIES:
            values["copies"] = [
                {"title": kind.title, "size": format_bytes(kind.size), "text": kind.text, "where": kind.where}
                for kind in self._left_copies
            ]
        elif self._left == DETAILS:
            values["details"] = [{"label": label, "value": str(value)} for label, value in self._details() if value]
        else:
            story, more = self._story(room - _height(Font(size, bold=True), self.title, width))
            values.update(story)
        self._put(**values)
        return more

    def _story(self, room: int) -> Tuple[Dict[str, Any], str]:
        """``room`` is what is left for it below the title. The synopsis is cut where the page would have to scroll."""
        layout, width = self.layout, self.layout.story
        gap, small = layout.sized(10, 6), Font(layout.sized(16, 15))
        made = " ".join(filter(None, (
            facts(self.novel(), self.status_info, on_vndb=not layout.compact), includes(self.game_data.get("addons")),
        )))
        runs = says_how_it_runs(self.engine(), self._running.proton, self._running.waiting, self._running.ours)
        if made:
            room -= _height(small, made, width) + gap
        if runs:
            room -= _height(small, runs, width) + (4 if made else gap)
        text = (self.novel().get("description") or "").strip()
        font = Font(layout.sized(17, 16))
        lines = max(2, (room - 2 * gap - MIN_TOUCH_TARGET - _STORY_END - 4) // line_height(font))
        # With a button less there is room for two lines more.
        cut = _line_count(font, text, width) > lines + 1
        values = {
            "facts": made, "runs": runs, "synopsis": text, "synopsisLines": lines if cut and not self._synopsis_open else 0,
            "synopsisButton": (LESS if self._synopsis_open else MORE) if cut else "",
        }
        if cut:
            self._buttons["synopsis"] = Button("synopsis", str(values["synopsisButton"]), self._toggle_synopsis)
        return values, "synopsis" if cut else ""

    def _details(self) -> List[Tuple[str, Any]]:
        novel, running = self.novel(), self._running
        return [
            ("Developer", novel.get("developer")),
            ("Release", novel.get("released")),
            ("Length", novel.get("length_str")),
            ("Engine", self.engine()),
            ("Proton", proton_text(running.proton, running.ours) if running.proton else ""),
            ("App ID", "Non-Steam" if self.game_data.get("is_non_steam") else self.app_id),
            ("Install path", self.game_data.get("path") or "Not installed"),
        ]

    def _switch_left(self, shown: str) -> None:
        """The older copies or the details stand where the story was, until the same button is pressed again."""
        self._left = STORY if self._left == shown else shown
        self._changed(hold=False)
        self.scrollTo.emit(0.0)

    def _toggle_synopsis(self) -> None:
        self._synopsis_open = not self._synopsis_open
        self._changed(hold=False)
        if not self._synopsis_open:
            self.scrollTo.emit(0.0)

    # ------------------------------------------------------------ the actions

    def actions(self) -> List[Button]:
        """All that can be done with the game besides the next step, in order."""
        host, app_id, game, status = self.host, self.app_id, self.game_data, self.status_info
        installed, non_steam = status.get("is_installed", True), bool(game.get("is_non_steam"))
        found = [
            Button("Launch with LunaTranslator", "Launch with LunaTranslator", lambda: host.run_luna_launch(app_id, game),
                   enabled=self._luna.can_launch),
            Button(LUNA_SWITCH, "LunaTranslator in Steam", self._switch_luna, enabled=self._luna.can_switch),
        ]
        if status.get("has_clean_backup"):
            found.append(Button("Restore backup", "Restore backup", self._ask_restore))
        if installed and not non_steam:
            found.append(Button("Restore via Steam", "Restore via Steam", self._steam_restore))
        if installed:
            found.append(Button(FIX, FIX, self._find_fix))
        found.append(Button("Artwork", "Artwork", lambda: host.run_custom_artwork(app_id, game)))
        if vndb_url(status):
            found.append(Button("Open on VNDB", "Open on VNDB", self._open_vndb))
        for question in self.questions():
            if question["answer"] is not None:
                found.append(Button(f"question {question['patch']}", "Change patch's game", partial(self._ask_patch, question)))
        if non_steam:
            found.append(Button("Remove from Steam", "Remove from Steam", self._ask_remove))
        if installed and save_jobs.possible(app_id, game):
            found.append(Button(SAVES, SAVES, lambda: saves_page.show(host, app_id, game)))
        found.append(Button(DETAILS, "Hide details" if self._left == DETAILS else "Details", partial(self._switch_left, DETAILS)))
        return found

    def _action_rows(self) -> List[Dict[str, Any]]:
        fixes = self._running.fixes
        notes = {FIX: f"{fixes} {'fix' if fixes == 1 else 'fixes'} on" if fixes else "", LUNA_SWITCH: self._luna.says, SAVES: saves_page.button_note(self._saves_backed_up)}
        return [
            {**self._row(button, Font(15, bold=True), 0, note=notes.get(button.name, "")),
             "switch": button.name == LUNA_SWITCH, "on": button.name == LUNA_SWITCH and self._luna.option_on}
            for button in self.actions()
        ]

    def _name(self) -> str:
        return str(self.game_data.get("name") or "this game")

    def _apply(self) -> None:
        self.host.run_patch(self.game_data, self.host.repo.available_patches.get(self.app_id))

    def confirm_primary(self) -> None:
        """Ask before "Apply patch" in the library applies a patch. The button on the page stays one press."""
        if status_word(self.status_info) == "Ready":
            self._confirm("Apply patch", f"This applies the patch to {self._name()} and changes its game files.", self._apply)

    def _reapply(self) -> None:
        self._confirm(
            "Re-apply patch", f"This applies the patch to {self._name()} again over the files that are already patched.", self._apply)

    def _find_fix(self) -> None:
        self.host.find_fix()

    def _open_vndb(self) -> None:
        url = vndb_url(self.status_info)
        if url:
            open_link(self.host, url)

    def ask_to_stop(self) -> None:
        """In the strip. The game ends at once, as when its window is closed the hard way."""
        if not playing.runs(self.host, self.app_id, self.game_data) or playing.stops(self.host, self.app_id, self.game_data):
            return
        host, app_id, game = self.host, self.app_id, self.game_data
        self._ask_on_page(PageQuestion(
            "Stop the game?", ("What you have not saved in the game is lost.",),
            [Button("no", "Keep playing", lambda: self.answer(None), OUTLINE), Button(STOP_NOW, STOP, lambda: self.answer(True), DANGER)],
            "no", lambda yes: playing.stop(host, app_id, game) if yes else None,
        ))
        self._ready_at[STOP_NOW] = time.monotonic() + PAUSE_S  # it comes up where "Stop" was

    def note_playing(self) -> None:
        """A game started or ended. "Play" and "Stop" stand in the same place, so the focus goes from one to the other."""
        if not self.is_open:
            return
        was, had = self.focused_name(), set(self._names())
        if STOP_NOW in self._buttons and not playing.runs(self.host, self.app_id, self.game_data):
            was = STOP
            self.answer(None)  # it has ended by itself
        if self.confirming:
            self._after_answer.append(self.note_playing)
            return
        self._changed(new_buttons=had)
        now = {PLAY: STOP, STOP: PLAY}.get(was)
        if now in self._names() and was not in self._names():
            self.focus_index = self._names().index(now)
            self._tell_focus()

    def _ask_restore(self) -> None:
        self._confirm(
            "Restore backup", f"This puts the clean backup back in place of the patched files for {self._name()}.",
            lambda: self.host.run_rollback(self.game_data))

    def _steam_restore(self) -> None:
        path = self.game_data.get("path")
        dialog = self._confirm(
            "Restore via Steam", steam_restore_intro(self._name()),
            lambda: self.host.run_steam_restore(
                self.game_data, patch_data=self.host.repo.available_patches.get(self.app_id), app_id=self.app_id),
            extra=STEAM_RESTORE_MEASURING if path else "",
        )
        if not path:
            return
        visit = self._visit

        def show(text: str) -> None:
            if visit == self._visit and self._dialog is dialog and dialog.alive():
                dialog.set_extra(text)

        def measure() -> None:
            text = steam_restore_space_text(path)
            self.host.run_on_main_thread(show, text)

        threading.Thread(target=measure, name="FurokuyaGamePage-restore-size", daemon=True).start()

    def _switch_luna(self) -> None:
        """The switch itself moves only when Steam has the option."""
        enable = not self._luna.option_on
        if enable:
            title, body = "Write launch option", (
                "This writes a Steam launch option so Steam starts LunaTranslator with this game. "
                "Furokuya will copy the Steam config to a timestamped backup first. It will not add a game to the library. ")
        else:
            title, body = "Remove launch option", (
                "This removes only the Furokuya LunaTranslator wrapper from this game's Steam launch options. "
                "Other launch-option text stays. ")
        self._confirm(
            title, body + STEAM_CLOSED_NOTE, lambda: self.host.run_luna_steam_option(self.app_id, self.game_data, enable))

    def _ask_remove(self) -> None:
        """In the strip. Everything else on the page steps back until it is answered."""
        later = SteamOSHelper.is_game_mode()

        def answered(yes: Any) -> None:
            if yes:
                self._act(lambda: self.host.run_remove_non_steam(self.app_id, self.game_data))

        self._ask_on_page(PageQuestion(
            "Remove from Steam?",
            (
                "Its shortcut and artwork go. The game's files stay on your drive.",
                "If the running Steam cannot do it, it waits until Steam is closed." if later
                else "If the running Steam cannot do it, Furokuya asks to exit it.",
            ),
            [Button("no", "Keep it", lambda: self.answer(None), OUTLINE),
             Button("yes", "Remove", lambda: self.answer(True), DANGER)],
            "no", answered,
        ))

    # ------------------------------------------------------------ questions

    def show_panel(self, panel: Panel, on_result: Callable[[Optional[str]], None], on_leave: Callable[[], None]) -> None:
        """A step on the way to a fix. It takes the place of the story and the actions, or of the step before."""
        if not isinstance(self._question, FixPanel):
            self._drop_question()
            self._place_before = self.focus_place()
        self._question, self.confirming = FixPanel(self.host, panel, on_result, on_leave), True
        self._render()
        names = self._names()
        self.focus_index = names.index(self._question.focused) if self._question.focused in names else -1
        self.scrollTo.emit(0.0)
        self._tell_focus()

    def panel_moved_on(self, run: Counted) -> None:
        """What runs while the panel is shown got further."""
        if self._question is not None and self._question.run is run:
            self._put(**self._run_values(run))
            self._draw_panel()

    def end_panel(self) -> None:
        if isinstance(self._question, FixPanel):
            self.answer(None)

    def _ask_on_page(self, question: PageQuestion) -> None:
        self._drop_question()
        self._place_before = self.focus_place()
        self._question, self.confirming = question, True
        self._render()
        self.focus_index = self._names().index(question.focused)
        self._tell_focus()

    def answer(self, value: Any) -> None:
        """The question on the page is over, and the page shows what it did before, with the focus where it was."""
        question = self._question
        if question is None:
            return
        self._question = None
        self._render()
        self.focus_index = next_focus(self._place_before, self._names(), self.run is not None)
        self._tell_focus()
        self.confirming = False
        question.answer(value)
        self._answered(None)

    def _confirm(self, title: str, body: str, on_yes: Callable[[], None], extra: str = "") -> Any:
        """Ask in a dialog over the whole window. ``extra`` is a second line that a worker can replace later."""
        self._drop_question()
        self.confirming = True

        def answered(yes: bool) -> None:
            self._dialog = None
            self._answered(on_yes if yes else None)

        self._dialog = dialog = dialogs.confirm(self.host, title, body, answered, yes_text=title.split()[0], danger=True)
        if extra:
            dialog.set_extra(extra)
        return dialog

    def _act(self, action: Callable[[], None]) -> None:
        if self.game_gone:
            text = f"{self.game_data.get('name', 'This game')} is no longer in the library."
            dialogs.notify(self.host, "Nothing was changed", text, level="warning")
            return
        if self.refresh_due and self.host._selected_game is not None:
            self.game_data, self.status_info = self.host._selected_game, self.host._selected_status
        action()

    def _answered(self, action: Optional[Callable[[], None]]) -> None:
        """Now everything that waited for the answer."""
        self.confirming = False
        waiting, self._after_answer = self._after_answer, []
        for late in waiting:
            late()
        if action is not None:
            self._act(action)
        if self.refresh_due and self.is_open:
            self.refresh_due = False
            if self.game_gone:
                self.host.pages.closeGame()
            else:
                self.host.library.refresh_open_game_page()

    def _drop_question(self) -> None:
        """Answer an open question with Cancel."""
        if self._question is not None:
            self.answer(None)
        elif self._dialog is not None:
            self._dialog.choose(self._dialog.cancel_value)

    # ------------------------------------------------------------ the focus and presses

    def _get_focus_index(self) -> int:
        return int(self.host._input.screen.memory.get("_focused_game_idx", -1))

    def _set_focus_index(self, index: int) -> None:
        self.host._input.screen.memory["_focused_game_idx"] = index

    focus_index = property(_get_focus_index, _set_focus_index)

    def _names(self) -> List[str]:
        return [name for row in self._focus_rows for name in row]

    def _first_in_strip(self) -> int:
        """Or the first button after it. While a patch is applied there is nothing to press at once."""
        above = len(self._models["picture"].rows) + len(self._models["parts"].rows)
        return above if self.run is None and above < len(self._names()) else -1

    def focus_place(self) -> Tuple[List[str], int]:
        """The buttons of this page in order, and which one has the focus."""
        return self._names(), self.focus_index

    def focused_name(self) -> str:
        names, index = self.focus_place()
        return names[index] if 0 <= index < len(names) else ""

    def controls(self) -> List[List[Control]]:
        """The rows the pad moves through, as they stand on the page."""
        return [
            [Control(name, f"game {name}", partial(self._press, name), (3, 0), label=self._buttons[name].text) for name in row]
            for row in self._focus_rows
        ]

    def _tell_focus(self) -> None:
        """The ring and the hints follow. Not while something else is in front of the page."""
        walker = self.host._input
        if self.is_open and self.host._settings_page is None and self.host._game_page is self:
            walker._load()
            walker.publish(scroll=False, mark=False)

    def on_action(self, action: str) -> bool:
        """A press of the pad or a key. False when the page has nothing for it."""
        if action in MOVES:
            target = step(self._focus_rows, self.focus_index, action)
            if target is not None:
                self.focus_index = target
            return True
        return False

    def press_focused(self) -> None:
        self._no_clicks_until = 0.0  # the pad goes to what has the focus, wherever that is
        self._press(self.focused_name())

    def _press(self, name: str) -> None:
        button = self._buttons.get(name)
        if button is None or not button.enabled or time.monotonic() < self._ready_at.get(name, 0.0):
            return
        button.press()

    @Slot(str, float, float)
    def clicked(self, name: str, x: float, y: float) -> None:
        """A finger or the mouse. Not for a button that came under it just now, or while the page asks something."""
        try:
            if self._question is None and (self.confirming or self._just_moved(name, x, y)):
                return
            asked = self._question
            if asked is None or name in self._names():
                self._press(name)
        except Exception as exc:
            logger.error("Error executing GUI action on main thread: %s", exc, exc_info=True)
            from .errors import report

            report(exc)

    def _just_moved(self, name: str, x: float, y: float) -> bool:
        if time.monotonic() >= self._no_clicks_until:
            return False
        before = self._places.get(name)
        return before is None or abs(before[0] - x) > 1 or abs(before[1] - y) > 1

    @Slot()
    def back(self) -> None:
        """B, or Escape: out of the question first, then out of the page."""
        if isinstance(self._question, FixPanel):
            self._question.choose(None)
        elif self._question is not None:
            self.answer(None)
        else:
            self.to_library()

    @Slot()
    def to_library(self) -> None:
        """The way back works for as long as it is on the page. A question counts as cancelled, and a running job goes on."""
        self._drop_question()
        if self.is_open:
            self.host.pages.closeGame()

    def hints(self) -> List[Hint]:
        """What the pad does here."""
        name = self.focused_name()
        text = self._buttons[name].text if name in self._buttons else ""
        asked = self._question
        if asked is not None:
            return asked.hints(name, text)
        found: List[Hint] = [("A", "Switch" if name == LUNA_SWITCH else text)] if text else []
        if ("A", BACK) not in found:
            found.append(("B", BACK))
        if len(self._part_ids()) > 1:
            found.append(("L1 R1", "Other games"))
        if self.scrolls:
            found.append(("R-stick", "Scroll"))
        return found


@lru_cache(maxsize=64)
def _line_count(font: Font, text: str, width: int) -> int:
    """Kept, because a page that changes asks for the same long synopsis again."""
    return len(wrapped(font, text, width))


def _height(font: Font, text: str, width: int) -> int:
    return _line_count(font, text, width) * line_height(font)


def _steam_id(app_id: str, game: LibraryGame) -> int:
    """The id Steam knows the game by: that of its shortcut, when it is not from Steam."""
    return int(game.get("shortcut_app_id") or app_id)


def _copies_in(path: Any) -> List[LeftCopies]:
    try:
        return find_left_copies(path)
    except OSError as exc:  # no line then, also not the one that was there before
        logger.warning("The copies Furokuya left of this game could not be measured: %s", exc)
        return []
