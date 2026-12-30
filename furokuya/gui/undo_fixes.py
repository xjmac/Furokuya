"""Takes back everything Furokuya changed about how one game starts, after showing what that is."""

import functools
import logging
from typing import Any, Callable, List, NamedTuple, Optional

import customtkinter as ctk

from .. import game_fixes, game_starter, steam_compat, steam_guard, video_files
from ..proton_builds import shown_name
from ..types import LibraryGame
from . import jobs, proton_choice, video_job
from .action_state import game_action_blocked
from .column_page import STRIP, OverlayPage, Work
from .page_parts import OUTLINE, StripButton
from .parts import Hint
from .picker_parts import RING_SPACE, Row
from .proton_choice import Place
from .scroll_focus import FittedScrollFrame
from .start_settings import NAMES, SYMBOLS, Change
from .status import STEAMS_CHOICE
from .steam_gate import CANCELLED, FAILED
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_TEXT_SECONDARY, STRIP_PATCHED
from .video_job import VideoJob

logger = logging.getLogger(__name__)

_MOMENT_MS = 20
TITLE = "Undo all fixes"
STAYS = "Your saves, your own settings and your patch stay. To take out the patch too, use Restore backup on the game's page."
NOTHING = "Furokuya has changed nothing about how this game starts."


class Changes(NamedTuple):
    """What Furokuya changed, as far as it still is that way."""

    proton: str
    proton_before: Optional[str]  # None: nothing to undo
    waiting: Optional[str]  # a Proton version that is set once Steam is closed
    settings: List[str]  # of game_starter.SETS
    files: bool = False  # Microsoft's video files


def read(place: Place) -> Changes:
    """Not for the Tk thread."""
    setting = steam_compat.setting(place.steam_root, place.app_id)
    on = game_starter.turned_on(place.app_id)
    return Changes(setting.tool, setting.undo, steam_guard.pending_proton(place.app_id), [what for what in NAMES if what in on],
                   video_files.status(place.compatdata).ours)


def how_many(place: Place) -> int:
    """Not for the Tk thread."""
    found = read(place)
    return (found.proton_before is not None or found.waiting is not None) + len(found.settings) + found.files


def show(app: Any, app_id: str, game_data: LibraryGame) -> None:
    place = proton_choice.place_of(app, app_id, game_data)
    if place is None:
        app.lbl_status.configure(text="Furokuya does not know where Steam keeps this game's settings.", text_color=COLOR_ERROR)
        return
    UndoPage(app, game_data, place)


class UndoPage(OverlayPage):
    is_page = True

    def __init__(self, app: Any, game_data: LibraryGame, place: Place):
        super().__init__(app, None, TITLE)
        self.place, self.name = place, str(game_data.get("name") or place.app_id)
        self.non_steam = bool(game_data.get("is_non_steam"))
        self.found: Optional[Changes] = None
        self._build()
        self._draw()
        self._take_input()
        self._focus(STRIP, 0)

        def work(mine: Work) -> None:
            try:
                mine.results.put(read(place))
            except Exception as exc:
                logger.warning("Could not read what was changed: %s", exc, exc_info=True)
                mine.results.put(Changes("", None, None, []))

        self._start(work, self._take)

    def _take(self, found: Changes) -> bool:
        self.found = found
        self._show_question()
        self._draw()
        self._focus(STRIP, 0)  # nobody undoes everything with a press that was meant for the page before
        return False

    def _build(self) -> None:
        self._lay_out_wide()
        self._add_bar()
        self._show_question()

    def _anything(self) -> bool:
        found = self.found
        return found is not None and (found.proton_before is not None or found.waiting is not None or bool(found.settings) or found.files)

    def _words(self, text: str) -> None:
        ctk.CTkLabel(
            self.list, text=text, font=ctk.CTkFont(size=self.layout.sized(16, 15)), text_color=COLOR_TEXT_SECONDARY, justify="left",
            anchor="w", wraplength=self.width - 20,
        ).pack(anchor="w", padx=RING_SPACE, pady=(12, 0))

    def _show_question(self) -> None:
        buttons = [StripButton("cancel", "Cancel", self.go_back, OUTLINE)]
        if self._anything():
            buttons.append(StripButton("undo", TITLE, self.undo))
        self._show_strip(STRIP_PATCHED, f"{TITLE}?", (self.name, "It goes back to how it was before the first fix."), *buttons)

    def _draw(self) -> None:
        for child in self._side.winfo_children():
            child.destroy()
        self.items = []
        self.list = FittedScrollFrame(self._side)
        self.list.grid(row=1, column=0, sticky="nsew")
        found = self.found
        if found is not None:
            if found.proton_before is not None or found.waiting is not None:
                now = shown_name(found.proton) or STEAMS_CHOICE
                if found.waiting is not None:
                    now = f"{shown_name(found.waiting) or STEAMS_CHOICE} once Steam is closed"
                before = found.proton if found.proton_before is None else found.proton_before
                self._row("play", proton_choice.TITLE, now, shown_name(before) or STEAMS_CHOICE)
            for what in found.settings:
                self._row(SYMBOLS[what], NAMES[what], "On", "Off")
            if found.files:
                self._row("play", video_job.NAME, "Installed", "Gone, newer saves kept")
        self._words(STAYS if self._anything() else NOTHING if found is not None else "Looking at the settings…")
        self._stretch()

    def _row(self, symbol: str, name: str, now: str, then: str) -> None:
        sized = self.layout.sized
        Row(
            self.list, symbol, name, width=self.width, height=sized(76, 66), size=sized(19, 17), below=f"Now: {now}",
            note=f"Afterwards: {then}", canvas=self.list._parent_canvas,
        ).pack(anchor="w")

    def undo(self) -> None:
        found, app, place = self.found, self.app, self.place
        if self.closed or found is None or game_action_blocked(app):
            return
        self.close()
        ways: List[Callable[[Callable[[str], None]], None]] = []
        if found.waiting is not None:
            steam_guard.drop_pending_proton(place.app_id)
        if found.proton_before is not None:  # first, because it may need Steam to close, and that can be declined
            ways.append(functools.partial(proton_choice.set_tool, app, place, self.name, found.proton_before))
        for what in found.settings:
            ways.append(lambda after, what=what: Change(app, place, self.name, self.non_steam, what, False, after).begin())
        if found.files:
            ways.append(lambda after: VideoJob(app, place, self.name, after).undo())
        self._next(ways)

    def _next(self, ways: List[Callable[[Callable[[str], None]], None]]) -> None:
        app = self.app
        if not ways:
            try:
                game_fixes.forget(self.place.app_id)
            except OSError as exc:
                logger.warning("Could not forget the fixes of %s: %s", self.place.app_id, exc)
            app.lbl_status.configure(text=f"✅ {self.name} starts as it did before the first fix.", text_color=COLOR_SUCCESS)
            app._remount_game_page()
            return

        def after(how: str) -> None:
            if how in (CANCELLED, FAILED):
                app._remount_game_page()
            else:
                self._next(ways[1:])

        def begin() -> None:
            if jobs.busy(app):  # the one before has shown its result, and ends in a moment
                app.after(_MOMENT_MS, begin)
            else:
                ways[0](after)

        begin()

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Cancel")
