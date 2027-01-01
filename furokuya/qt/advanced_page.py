"""How one game is started: its file, its Proton version, the Japanese language, and the launch options Steam has for it."""

from __future__ import annotations

import functools
import logging
from pathlib import PurePath
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from .. import error_log, game_fixes, game_starter, launch_parts, steam_addons, steam_compat, steam_guard, video_files
from ..game_fixes import Now
from ..game_starter import GRAPHICS, LANGUAGE, State
from ..proton_builds import ProtonUse, shown_name, used_by
from ..steam_compat import Place
from ..steam_launch_options import unsupported_reason
from ..types import LibraryGame
from . import connection_question, error_log_page, exe_choice, proton_choice, undo_fixes
from .action_state import game_action_blocked
from .column_page import ITEMS, OUTLINE, ColumnPage, Hint, Item, StripButton, Work
from .fix_words import VIDEO_FILES
from .game_status import STEAMS_CHOICE, proton_text
from .how_it_runs import place_of
from .launch_options_page import LaunchOptionsPage
from .page_look import CARD, PLAIN, RING_SPACE, marked, row, toggle
from .start_settings import NAMES, SYMBOLS, Change
from .theme import COLOR_ERROR, COLOR_TEXT_SECONDARY, STRIP_PATCHED

logger = logging.getLogger(__name__)

TITLE = "Advanced settings"
EXE, OTHER_FILE = "The .exe it starts with", "The file it starts with"
PROTON = "Proton version"
WHAT_FOR = {
    LANGUAGE: "For garbled text, or a game that only runs on a Japanese computer",
    GRAPHICS: "For DirectX errors, flicker and crashes, and a few slow games. Can be slow itself",
}
BY_USER = "Set by you in the launch options"
ERROR_LOG = "Error log"
OPTIONS = "Launch options"
COUNTS = "Changes count from the next start of the game."
NOT_IN_FLATPAK = "Not possible with the Flatpak version of Steam"


class Found(NamedTuple):
    proton: Optional[ProtonUse]
    waiting_proton: Optional[str]
    state: Optional[State]  # None: the launch options could not be read
    possible: bool
    when: str  # a change counts
    fixes: int  # how many of Furokuya's changes there are
    files: video_files.Status
    no_files: str  # why Microsoft's video files are of no use for this game, else ""
    clash: bool = False  # they are not for the Proton version it runs with
    records: bool = False  # Proton writes a log the next time the game starts
    recorded: bool = False  # and has written one since Furokuya asked for it
    runs: bool = False  # and still writes it, because the game runs
    starts: Tuple[str, ...] = ()  # the names of the files Steam starts a game of its own with
    waiting_exe: Optional[str] = None  # the program another game starts with once Steam is closed


def show(app: Any, app_id: str, game_data: LibraryGame) -> None:
    place = place_of(app, app_id, game_data)
    if place is None:
        app.lbl_status.configure(text="Furokuya does not know where Steam keeps this game's settings.", text_color=COLOR_ERROR)
        return
    AdvancedPage(app, app_id, game_data, place)


class AdvancedPage(ColumnPage):
    is_page = True
    head = 0

    def __init__(self, app: Any, app_id: str, game_data: LibraryGame, place: Place) -> None:
        super().__init__(app, TITLE)
        self.app_id, self.game_data, self.place = app_id, game_data, place
        self.name = str(game_data.get("name") or app_id)
        self.non_steam = bool(game_data.get("is_non_steam"))
        self.found: Optional[Found] = None
        self.note = ""
        self._turned: Dict[str, bool] = {}  # switches that were pressed, until it is known how they are
        self.open()
        self._focus(ITEMS)
        self.look()

    def look(self) -> None:
        """Read again how everything is set."""
        place, non_steam, path = self.place, self.non_steam, self.game_data.get("path")

        def no_files() -> str:
            if not (place.compatdata / "pfx" / "user.reg").is_file():
                return "Start the game once first, so that it has a Proton folder"
            return "Only for 32-bit games, and this one is 64-bit" if video_files.is_64_bit(path) else ""

        def work(mine: Work) -> None:
            state: Optional[State] = None
            try:
                state = game_starter.state(place.steam_root, place.app_id, non_steam)
            except OSError as exc:
                logger.warning("%s", exc)
            setting = steam_compat.setting(place.steam_root, place.app_id)
            proton = used_by(setting.tool, place.compatdata)
            now = Now("", None, setting, proton, steam_compat.tools(place.steam_root, place.library), None, False)
            log = error_log.recorded(place.app_id, non_steam)
            mine.results.put(Found(
                proton, steam_guard.pending_proton(place.app_id), state,
                not unsupported_reason(place.steam_root), proton_choice.when_it_counts(place.steam_root),
                undo_fixes.how_many(place), video_files.status(place.compatdata), no_files(), game_fixes.files_clash(now),
                game_starter.recording(place.app_id), log is not None and log.ours,
                game_starter.being_recorded(place.app_id),
                () if non_steam else tuple(steam_addons.starting_programs(place.steam_root, place.app_id, proton is not None)),
                steam_guard.pending_exe(int(place.app_id)) if non_steam else None,
            ))

        self._start(work, self._take)

    def _take(self, found: Found) -> bool:
        before = self.focused()
        zone = self.zone if self.found is not None else ITEMS
        self.found, self._turned = found, {}
        self._build()
        self._draw()
        if zone == ITEMS:
            self._focus(ITEMS, next((at for at, item in enumerate(self.items) if before and item.name == before.name), 0))
        else:
            self._focus(zone, next((at for at, item in enumerate(self.buttons) if before and item.key == before.key), None))
        return False

    def _lay_out(self, column: Tuple[int, int] = (0, 0)) -> None:
        super()._lay_out(column)

    def _build(self) -> None:
        when = self.found.when if self.found is not None else ""
        lines = (self.name, COUNTS if when == proton_choice.AT_ONCE else when)
        done = StripButton("done", "Done", self.go_back, OUTLINE)
        undo = [StripButton("undo", undo_fixes.TITLE, self._undo_all, OUTLINE)] if self.found is not None and self.found.fixes else []
        self._show_strip(STRIP_PATCHED, TITLE, lines, *undo, done)

    def _draw(self) -> None:
        self._begin()
        found = self.found
        if found is None:
            self._put_text(
                "Looking at the settings…", size=self.layout.sized(16, 15), color=COLOR_TEXT_SECONDARY, above=6, width=self.width - 20)
        else:
            head = functools.partial(self._put_text, size=self.layout.sized(18, 16), bold=True, below=6)
            head("This game", above=2)
            self._program(found)
            head("If it doesn't run right", above=self.layout.sized(20, 14))
            runs = proton_text(found.proton) if found.proton else STEAMS_CHOICE
            if found.waiting_proton is not None:
                runs = f"{shown_name(found.waiting_proton) or STEAMS_CHOICE} once Steam is closed"
            self._row("play", PROTON, runs, "Change", self._proton)
            for what in NAMES:
                self._setting(what, found)
            self._files(found)
            self._log(found)
            self._options(found.state)
        self._end()
        self.say(self.note)

    def _row(self, symbol: str, name: str, below: str, does: str = "", press: Optional[Callable[[], None]] = None, note: str = "") -> None:
        sized = self.layout.sized
        key = self._put("row", sized(76, 66) + 2 * RING_SPACE, functools.partial(
            row, symbol, name, width=self.width, size=sized(19, 17), look=PLAIN if press is not None else CARD, below=below, does=does, note=note,
        ), key=f"row {name}")
        if press is not None:
            self.items.append(Item(key, name, press, does))

    def _program(self, found: Found) -> None:
        """The file that starts the game. Only Steam decides that for its own games."""
        if not self.non_steam:
            names = ", ".join(found.starts)
            self._row("play", EXE if not names or names.lower().endswith(".exe") else OTHER_FILE, (
                f"{names}. Steam chooses it" if len(found.starts) == 1 else f"Steam has several: {names}" if names else STEAMS_CHOICE))
            return
        now = PurePath(str(self.game_data.get("exe_path") or "")).name
        below = now if found.waiting_exe is None else f"{PurePath(found.waiting_exe).name} once Steam is closed"
        self._row("play", EXE if now.lower().endswith(".exe") else OTHER_FILE, below, "Change", self._change_file)

    def _setting(self, what: str, found: Found) -> None:
        """A switch for one of ``game_starter.SETS``."""
        state, sized, name, symbol = found.state, self.layout.sized, NAMES[what], SYMBOLS[what]
        if state is None:
            self._row(symbol, name, "Steam's launch options could not be read, so this cannot be changed now")
        elif what in state.own:
            self._row(symbol, name, BY_USER, note="On")
        elif not found.possible and what not in state.on:
            self._row(symbol, name, NOT_IN_FLATPAK, note="Off")
        else:
            on = what in state.on
            below = WHAT_FOR[what] if not on else "On once Steam is closed" if state.waiting else "Turned on by Furokuya"
            shown = self._turned.get(what, on)
            key = self._put("toggle", sized(76, 66) + 2 * RING_SPACE, functools.partial(
                toggle, name, shown, width=self.width, size=sized(19, 17), below=below, symbol=symbol,
            ), key=f"row {name}")
            self.items.append(Item(key, name, functools.partial(self._switched, what, not shown), "Turn off" if shown else "Turn on"))

    def _files(self, found: Found) -> None:
        files = found.files
        if files.ours:
            below = "Undo them, or choose another Proton version: not together with GE-Proton 11" if found.clash else "Installed by Furokuya"
            self._row("play", VIDEO_FILES, below, "Undo", self._video)
        elif files.there:
            self._row("play", VIDEO_FILES, "Not from Furokuya, so it leaves them alone", note="Installed")
        elif files.kept is not None:
            self._row("play", VIDEO_FILES, "Undone. The Proton folder with them is still kept", "Open", self._video)
        elif found.no_files:
            self._row("play", VIDEO_FILES, found.no_files)
        else:
            self._row("play", VIDEO_FILES, "The last resort for videos. Not together with GE-Proton 11", "Install", self._video)

    def _log(self, found: Found) -> None:
        below = "For someone who may know what is wrong. Nothing is sent"
        if found.records:
            below = "The next start of the game is recorded"
        elif found.runs:
            below = "The game is being recorded. Close it, then save the log"
        elif found.recorded:
            below = "Recorded, and ready to save"
        self._row("archive", ERROR_LOG, below, "Open" if found.records or found.runs else "Save", self._save_log)

    def _options(self, state: Optional[State]) -> None:
        if state is None or not state.options:
            self._row("list", OPTIONS, "None set for this game" if state is not None else "They could not be read")
            return
        pieces = launch_parts.marked(state.options)
        ours = any(ours for _text, ours in pieces)
        self._row("list", OPTIONS, f"As Steam has them{'. The pink part is from Furokuya' if ours else ''}", "Explain", self._explain)
        line = marked(pieces, self.width, self.layout.sized(16, 15))
        self._put("marked", line["height"], lambda: line, x=RING_SPACE, y=self._next + 2, width=self.width, key="options")

    # -- what the rows do

    def _again(self) -> None:
        show(self.app, self.app_id, self.game_data)

    def _change_file(self) -> None:
        exe_choice.change(self, self.app_id, self.game_data)

    def _proton(self) -> None:
        if not self.closed:
            self.close()
            proton_choice.change(self.app, self.app_id, self.game_data, self._again)

    def _undo_all(self) -> None:
        if not self.closed:
            self.close()
            undo_fixes.show(self.app, self.app_id, self.game_data)

    def _save_log(self) -> None:
        if not self.closed:
            self.close()
            error_log_page.show(self.app, self.app_id, self.game_data)

    def _explain(self) -> None:
        """On top of this page, which is still there afterwards."""
        state = self.found.state if self.found is not None else None
        if state is not None and not self.closed:
            values, records = game_starter.settings(self.place.app_id), game_starter.recording(self.place.app_id)
            LaunchOptionsPage(self.app, self.game_data, state.options, launch_parts.parts(state.options, values, records))

    def _video(self) -> None:
        if not self.closed:
            self.close()
            self.app.video_files()

    def _switched(self, what: str, on: bool) -> None:
        if game_action_blocked(self.app):
            self._changed()
            return
        self._turned[what] = on
        self._redraw()
        change = Change(self.app, self.place, self.name, self.non_steam, what, on, self._changed)
        if on and self.found is not None and self.found.state is not None and not self.found.state.named:
            connection_question.before_change(self.app, change.begin)
        else:  # Furokuya's own file is enough
            change.begin()

    def _changed(self, _how: str = "") -> None:
        """Show how it is now, and what the footer below this page says."""
        if not self.closed:
            self.note = self.app.lbl_status.cget("text")
            self.say(self.note)
            self.look()

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Back to the game")
