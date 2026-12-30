"""Saves an error log of one game: a file for someone who may know what is wrong with it. Nothing is sent."""

import logging
import time
from pathlib import Path
from typing import Any, Callable, List, NamedTuple, Optional, Tuple

import customtkinter as ctk

from .. import error_log, game_starter
from ..controller_manager import ACTION_DOWN, ACTION_SCROLL_DOWN, ACTION_SCROLL_UP, ACTION_UP
from ..error_log import Game, Recorded
from ..game_starter import State
from ..steam_launch_options import unsupported_reason
from ..types import LibraryGame
from . import connection_question, dialogs, proton_choice
from .action_state import game_action_blocked
from .column_page import STRIP, Item, OverlayPage, Work
from .icons import icon
from .launch_options_page import marked_line
from .page_parts import OUTLINE, StripButton
from .parts import Hint
from .picker_parts import RING_SPACE, PageButton
from .proton_choice import Place
from .scroll_focus import FittedScrollFrame
from .start_settings import Recording
from .status import status_word
from .theme import (
    COLOR_CANVAS, COLOR_ELEVATION_1, COLOR_ERROR, COLOR_PRIMARY, COLOR_SUCCESS, COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY, STRIP_PATCHED,
)

logger = logging.getLogger(__name__)

TITLE = "Save error log"
NOT_SENT = "Nothing is sent. You get a file to share yourself."
READ_IT = "A log can hold things nobody expects, so read the file before you share it."
ASK_FOR_ONE = (
    "Proton only writes a log when it is asked to. Furokuya can ask for it once: press \"Record a log\", play until it goes wrong, and come back "
    "here. The game can be slower that time."
)
RECORDING = "Play until it goes wrong, then come back here. Furokuya only records this one start."
AFTER_STEAM = "Close Steam and open it again. Then play until it goes wrong, and come back here. Furokuya only records that one start."
_FLATPAK = "The Flatpak version of Steam can't start Furokuya's helper, so the file is saved without Proton's log."
_UNREAD = "Steam's launch options could not be read, so the file is saved without Proton's log."
_LOOK_MS = 1500


class Found(NamedTuple):
    log: Optional[Recorded]
    recording: bool
    state: Optional[State]  # None: the launch options could not be read
    possible: bool


def show(app: Any, app_id: str, game_data: LibraryGame) -> None:
    place = proton_choice.place_of(app, app_id, game_data)
    if place is None:
        app.lbl_status.configure(text="Furokuya does not know where Steam keeps this game's settings.", text_color=COLOR_ERROR)
        return
    ErrorLogPage(app, app_id, game_data, place)


def day(when: float) -> str:
    then = time.localtime(when)
    clock = time.strftime("%H:%M", then)
    return f"today at {clock}" if then[:3] == time.localtime()[:3] else f"{then.tm_mday} {time.strftime('%B', then)}, {clock}"


class ErrorLogPage(OverlayPage):
    is_page = True

    def __init__(self, app: Any, app_id: str, game_data: LibraryGame, place: Place):
        super().__init__(app, None, TITLE)
        self.app_id, self.game_data, self.place = app_id, game_data, place
        self.name = str(game_data.get("name") or app_id)
        self.non_steam = bool(game_data.get("is_non_steam"))
        self.found: Optional[Found] = None
        self._build()
        self._draw()
        self._take_input()
        self._focus(STRIP, 0)
        self.look()

    # -- what there is

    def look(self) -> None:
        place, non_steam = self.place, self.non_steam

        def work(mine: Work) -> None:
            state: Optional[State] = None
            try:
                state = game_starter.state(place.steam_root, place.app_id, non_steam)
            except OSError as exc:
                logger.warning("%s", exc)
            mine.results.put(Found(
                error_log.recorded(place.app_id, non_steam), game_starter.recording(place.app_id), state, not unsupported_reason(place.steam_root),
            ))

        self._start(work, self._take)

    def _take(self, found: Found) -> bool:
        self.found = found
        self._show_question()
        self._draw()
        self._focus(STRIP, 0)
        if found.recording:
            self._later("log", _LOOK_MS, self._look_for_log)
        return False

    def _look_for_log(self) -> None:
        """The starter takes its file away when the game starts, and Proton's log is there a moment later."""
        if game_starter.recording(self.place.app_id) or error_log.recorded(self.place.app_id, self.non_steam) is None:
            self._later("log", _LOOK_MS, self._look_for_log)
        else:
            self.note.configure(text="")
            self.look()

    # -- what it shows

    def _build(self) -> None:
        self._lay_out_wide()
        self._add_bar()
        self._show_question()

    def _show_question(self) -> None:
        found = self.found
        cancel = StripButton("cancel", "Cancel", self.go_back, OUTLINE)
        buttons: Tuple[StripButton, ...] = (cancel,)
        if found is not None and found.recording:
            buttons = (StripButton("play", "Play", self._play), StripButton("stop", "Don't record", self._stop, OUTLINE),
                       StripButton("done", "Done", self.go_back, OUTLINE))
        elif found is not None and (found.log is not None or not self._can_record()):
            buttons = (StripButton("save", "Save the file", self.save), StripButton("read", "Read it first", self.read, OUTLINE), cancel)
        elif found is not None:
            buttons = (StripButton("record", "Record a log", self.record), StripButton("save", "Save without it", self.save, OUTLINE), cancel)
        self._show_strip(STRIP_PATCHED, TITLE, (self.name, NOT_SENT), *buttons)

    def _can_record(self) -> bool:
        return self.found is not None and self.found.state is not None and self.found.possible

    def _draw(self) -> None:
        for child in self._side.winfo_children():
            child.destroy()
        self.items = []
        self.list = FittedScrollFrame(self._side)
        self.list.grid(row=1, column=0, sticky="nsew")
        found, sized = self.found, self.layout.sized
        if found is None:
            self._words("Looking for a log…")
            self._stretch()
            return
        log = "Not recorded yet"
        if found.recording:
            log = "The next start of the game is recorded"
        elif found.log is not None:
            log = f"Recorded {day(found.log.when)}" if found.log.ours else f"From {day(found.log.when)}, turned on by you"
        gap = sized(16, 12)
        width = (self.width - gap) // 2
        table = ctk.CTkFrame(self.list, fg_color="transparent")
        table.pack(anchor="w", padx=RING_SPACE, pady=(RING_SPACE, 0))
        first = self._panel(table, width, "In the file", "check", (
            ("The game", "Title, engine and patch"),
            ("Fixes and launch options", "What is on, what helped and what did not"),
            ("Your computer", "System, graphics card and Proton version"),
            ("Proton's log", log),
        ), without=3 if found.log is None or found.recording else -1)
        first.grid(row=0, column=0, sticky="nsew")
        second = self._panel(table, width, "Taken out", "close", (
            ("Your user name", "Also where it is part of another word"),
            ("Your folders", "Only what is inside the game or Proton stays"),
            ("Your Steam account", "Names and numbers"),
        ))
        second.grid(row=0, column=1, sticky="nsew", padx=(gap, 0))
        self._example(second, width)
        if found.recording:
            text = AFTER_STEAM if found.state is not None and found.state.waiting else RECORDING
        elif found.log is not None:
            text = READ_IT
        else:
            text = ASK_FOR_ONE if self._can_record() else f"{_UNREAD if found.state is None else _FLATPAK} {READ_IT}"
        self._words(text, COLOR_TEXT_PRIMARY, sized(20, 12))
        if found.log is not None and not found.recording and self._can_record():
            again = PageButton(self.list, "Record a new one", self.record, height=sized(48, 44), size=16)
            again.pack(anchor="w", pady=(sized(12, 8), 0))
            self.items.append(Item("again", self.record, "Record a new one", widget=again))
        self._stretch()

    def _panel(self, parent: Any, width: int, head: str, symbol: str, lines: Tuple[Tuple[str, str], ...], without: int = -1) -> Any:
        sized = self.layout.sized
        edge = sized(28, 18)
        panel = ctk.CTkFrame(parent, fg_color=COLOR_ELEVATION_1, corner_radius=6, width=width)
        panel.grid_columnconfigure(1, weight=1, minsize=round((width - edge - 25) * self._frame._get_widget_scaling()))
        ctk.CTkLabel(panel, text=head, font=ctk.CTkFont(size=sized(21, 18), weight="bold"), text_color=COLOR_TEXT_PRIMARY).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=edge, pady=(sized(18, 10), sized(8, 2)))
        for row, (name, below) in enumerate(lines):
            there = row != without
            ctk.CTkLabel(panel, text="", image=icon(symbol if there else "clock", 18, COLOR_PRIMARY if there else COLOR_TEXT_SECONDARY), width=32).grid(
                row=2 * row + 1, column=0, sticky="w", padx=(edge - 7, 0))
            ctk.CTkLabel(panel, text=name, font=ctk.CTkFont(size=sized(17, 16), weight="bold"), text_color=COLOR_TEXT_PRIMARY, height=24).grid(
                row=2 * row + 1, column=1, sticky="w", padx=(0, edge))
            ctk.CTkLabel(panel, text=below, font=ctk.CTkFont(size=sized(15, 14)), text_color=COLOR_TEXT_SECONDARY, height=22).grid(
                row=2 * row + 2, column=1, sticky="w", padx=(0, edge), pady=(0, sized(14, 6)))
        return panel

    def _example(self, panel: Any, width: int) -> None:
        sized = self.layout.sized
        edge = sized(28, 18)
        line = marked_line(panel, ((error_log.REMOVED, True), ("/movie/op.wmv", False)), width - 2 * edge, sized(15, 14))
        line.grid(row=9, column=0, columnspan=2, sticky="w", padx=edge, pady=(0, sized(18, 10)))

    def _words(self, text: str, color: str = COLOR_TEXT_SECONDARY, above: int = 6) -> None:
        ctk.CTkLabel(
            self.list, text=text, font=ctk.CTkFont(size=self.layout.sized(16, 15)), text_color=color, justify="left", anchor="w",
            wraplength=min(self.width - 20, 900),
        ).pack(anchor="w", padx=RING_SPACE, pady=(above, 0))

    # -- what the buttons do

    def record(self) -> None:
        if self.closed or game_action_blocked(self.app) or self.found is None:
            return
        change = Recording(self.app, self.place, self.name, self.non_steam, True, self._changed)
        if self.found.state is not None and not self.found.state.named:
            connection_question.before_change(self.app, change.begin)
        else:
            change.begin()

    def _stop(self) -> None:
        if not self.closed and not game_action_blocked(self.app):
            Recording(self.app, self.place, self.name, self.non_steam, False, self._changed).begin()

    def _changed(self, _how: str) -> None:
        if not self.closed:
            self.note.configure(text=self.app.lbl_status.cget("text"))
            self.look()

    def _play(self) -> None:
        self.app.run_play(self.app_id, self.game_data)

    def _write_then(self, then: Callable[[str], None]) -> None:
        """Make the text of the file in a thread."""
        self.note.configure(text="Taking out names and folders…")
        page = self.app._game_page
        patch = self.game_data.get("patch_data") if page is None else page._patch_data()
        status = page.status_info if page is not None else self.app._get_game_status_info(self.app_id, self.game_data)
        named = " ".join(str(part) for part in ((patch or {}).get("title") or (patch or {}).get("game_name"), (patch or {}).get("version")) if part)
        on = status_word(status) == "Patched"
        path, place = self.game_data.get("path"), self.place
        game = Game(self.name, page._engine() if page is not None else "", f"on{f': {named}' if named else ''}" if on else "none from Furokuya",
                    Path(path) if path else None, self.non_steam)

        def work(mine: Work) -> None:
            try:
                mine.results.put((error_log.write(game, place), ""))
            except Exception as exc:
                logger.error("Could not make the error log of %s: %s", place.app_id, exc, exc_info=True)
                mine.results.put(("", str(exc) or type(exc).__name__))

        def take(result: Tuple[str, str]) -> bool:
            text, problem = result
            self.note.configure(text="")
            if problem:
                dialogs.notify(self.app, "Could not make the file", problem, level="error")
            else:
                then(text)
            return False

        self._start(work, take)

    def read(self) -> None:
        if not self.closed and self.found is not None:
            self._write_then(self._show_text)

    def _show_text(self, text: str) -> None:
        ReadPage(self.app, self.name, text, self._put_down)

    def save(self) -> None:
        if not self.closed and self.found is not None:
            self._write_then(self._put_down)

    def _put_down(self, text: str) -> None:
        """Save it, and leave nothing behind that was only there to record it."""
        app = self.app
        try:
            path = error_log.save(text, self.name)
        except OSError as exc:
            logger.error("Could not save the error log: %s", exc)
            dialogs.notify(app, "Could not save the file", str(exc), level="error")
            return
        error_log.forget(self.place.app_id)
        starter_idle = self.found is not None and self.found.state is not None and self.found.state.named and not game_starter.needed(self.place.app_id)
        self.close()

        def say(_how: str = "") -> None:
            app.lbl_status.configure(text=f"✅ Saved in {path.parent.name}: {path.name}", text_color=COLOR_SUCCESS)

        if starter_idle and not game_action_blocked(app):
            Recording(app, self.place, self.name, self.non_steam, False, say).begin()
        else:
            say()

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Back")


class ReadPage(OverlayPage):
    """The whole file, word for word as it is saved."""

    is_page = True

    def __init__(self, app: Any, name: str, text: str, save: Callable[[str], None]):
        super().__init__(app, None, TITLE)
        self.name, self.text, self._save_it = name, text, save
        self._build()
        self._draw()
        self._take_input()
        self._focus(STRIP, 0)

    def _build(self) -> None:
        self._lay_out_wide()
        self._add_bar()
        self._show_strip(STRIP_PATCHED, "The file", (self.name, NOT_SENT), StripButton("save", "Save the file", self.save),
                         StripButton("back", "Back", self.go_back, OUTLINE))

    def _draw(self) -> None:
        self.box = ctk.CTkTextbox(self._side, font=ctk.CTkFont(size=14), wrap="word", fg_color=COLOR_CANVAS, corner_radius=0)
        self.box.grid(row=1, column=0, sticky="nsew", padx=(RING_SPACE, 0), pady=(0, 12))
        self.box.insert("1.0", self.text)
        self.box.configure(state="disabled")
        self._show_lake()

    def on_action(self, action: str) -> None:
        rows = {ACTION_UP: -3, ACTION_DOWN: 3}.get(action)
        if rows is not None:
            self.box.yview_scroll(rows, "units")
        elif action in (ACTION_SCROLL_UP, ACTION_SCROLL_DOWN):
            self.box.yview_scroll(1 if action == ACTION_SCROLL_DOWN else -1, "pages")
        else:
            super().on_action(action)

    def save(self) -> None:
        if not self.closed:
            self.close()
            self._save_it(self.text)

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Back", ("L2 R2", "Read on"))
