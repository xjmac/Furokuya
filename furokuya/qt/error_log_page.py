"""Saves an error log of one game: a file for someone who may know what is wrong with it. Nothing is sent."""

from __future__ import annotations

import functools
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, List, NamedTuple, Optional, Tuple

from .. import error_log, game_starter
from ..controller_manager import ACTION_DOWN, ACTION_SCROLL_DOWN, ACTION_SCROLL_UP, ACTION_UP
from ..error_log import Game, Recorded
from ..game_starter import State
from ..steam_compat import Place
from ..steam_launch_options import unsupported_reason
from ..types import LibraryGame
from . import closing, connection_question, dialogs, jobs
from .action_state import game_action_blocked
from .column_page import OUTLINE, STRIP, ColumnPage, Hint, StripButton, Work
from .game_status import status_word
from .how_it_runs import place_of
from .look import Font, broken, line_height
from .page_look import ONE_LINE, RING_SPACE, marked
from .start_settings import Recording
from .theme import (
    COLOR_ELEVATION_1,
    COLOR_ERROR,
    COLOR_PRIMARY,
    COLOR_SUCCESS,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    STRIP_PATCHED,
)

logger = logging.getLogger(__name__)

TITLE = "Save error log"
NOT_SENT = "Nothing is sent. You get a file to share yourself."
READ_IT = "A log can hold things nobody expects, so read the file before you share it."
ASK_FOR_ONE = (
    "Proton only writes a log when it is asked to. Furokuya can ask for it once: press \"Record a log\", play until it goes wrong, close the game "
    "and come back here. The game can be slower that time."
)
RECORDING = "Play until it goes wrong, close the game, then come back here. Furokuya only records this one start."
AFTER_STEAM = "Close Steam and open it again. Then play until it goes wrong, close the game and come back here. Furokuya only records that one start."
RUNNING = (
    "The game is running, and Proton writes the log until it ends. Play until it goes wrong, then close the game. If it can't be closed, save what there "
    "is so far."
)
NO_LOG = "The game has ended, and Proton wrote no log. Maybe this game does not use Proton."
_FLATPAK = "The Flatpak version of Steam can't start Furokuya's helper, so the file is saved without Proton's log."
_UNREAD = "Steam's launch options could not be read, so the file is saved without Proton's log."
_LOOK_MS = 1500
_TEXT_SIZE, _EDGE = 14, 5  # of the file while it is read
_BELOW = 12  # from it to the bar with the hints
_FIRST = 200  # so many lines are shown before the others are ready
_WORK_S, _REST_S = 0.008, 0.002
_TOGETHER = 20  # its lines that QML draws as one text
# What would begin a line of its own, or draw nothing
_ODD = {**dict.fromkeys(range(32), "\N{REPLACEMENT CHARACTER}"), 9: "\t", 10: "\n", 13: "", 0x85: " ", 0x2028: " ", 0x2029: " "}


class Found(NamedTuple):
    log: Optional[Recorded]
    recording: bool
    state: Optional[State]  # None: the launch options could not be read
    possible: bool
    running: bool = False  # the game is being recorded right now


def show(app: Any, app_id: str, game_data: LibraryGame) -> None:
    place = place_of(app, app_id, game_data)
    if place is None:
        app.lbl_status.configure(text="Furokuya does not know where Steam keeps this game's settings.", text_color=COLOR_ERROR)
        return
    ErrorLogPage(app, app_id, game_data, place)


def day(when: float) -> str:
    then = time.localtime(when)
    clock = time.strftime("%H:%M", then)
    return f"today at {clock}" if then[:3] == time.localtime()[:3] else f"{then.tm_mday} {time.strftime('%B', then)}, {clock}"


class ErrorLogPage(ColumnPage):
    is_page = True
    head = 0

    def __init__(self, app: Any, app_id: str, game_data: LibraryGame, place: Place) -> None:
        super().__init__(app, TITLE)
        self.app_id, self.game_data, self.place = app_id, game_data, place
        self.name = str(game_data.get("name") or app_id)
        self.non_steam = bool(game_data.get("is_non_steam"))
        self.found: Optional[Found] = None
        self.note = ""
        self.saving = False
        self._ended = 0  # how often in a row the recorded game was not there any more
        self._over = False  # it has just ended
        self.open()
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
                game_starter.being_recorded(place.app_id),
            ))

        self._start(work, self._take)

    def _take(self, found: Found) -> bool:
        self.found = found
        if self._over and found.log is None:
            self.note = NO_LOG
        self._over = False
        self._build()
        self._draw()
        self._focus(STRIP, 0)
        self._stop_work("log")
        self._forget("log")
        if found.recording or found.running:
            self._ended = 0
            self._look_later()
        return False

    def _look_later(self) -> None:
        self._later("log", _LOOK_MS, self._look_for_log)

    def _look_for_log(self) -> None:
        """The starter takes its file away when the game starts. From then on Proton writes, until the game has ended."""
        app_id, non_steam = self.place.app_id, self.non_steam

        def work(mine: Work) -> None:
            if game_starter.recording(app_id):
                mine.results.put((False, False))
            elif game_starter.being_recorded(app_id):
                mine.results.put((True, error_log.recorded(app_id, non_steam) is not None))
            else:
                mine.results.put(None)

        def take(now: Optional[Tuple[bool, bool]]) -> bool:
            # Between two programs of a start there can be a moment without any, so the end has to be seen twice.
            self._ended = self._ended + 1 if now is None else 0
            found = self.found
            new = self._ended > 1 if now is None else found is None or now != (found.running, found.running and found.log is not None)
            if new and "work" not in self._work:  # a file that is being made comes first
                self._over = now is None
                self._say("")
                self.look()
            else:
                self._look_later()
            return False

        self._start(work, take, "log")

    # -- what it shows

    def _lay_out(self, column: Tuple[int, int] = (0, 0)) -> None:
        super()._lay_out(column)

    def _say(self, note: str) -> None:
        self.note = note
        self.say(note)

    def _build(self) -> None:
        found = self.found
        cancel = StripButton("cancel", "Cancel", self.go_back, OUTLINE)
        buttons: Tuple[StripButton, ...] = (cancel,)
        if found is not None and found.recording:
            buttons = (StripButton("play", "Play", self._play), StripButton("stop", "Don't record", self._stop, OUTLINE),
                       StripButton("done", "Done", self.go_back, OUTLINE))
        elif found is not None and found.running:
            buttons = (StripButton("done", "Done", self.go_back),)
            if found.log is not None:
                buttons += (StripButton("save", "Save it so far", self.save, OUTLINE),)
        elif found is not None and (found.log is not None or not self._can_record()):
            buttons = (StripButton("save", "Save the file", self.save), StripButton("read", "Read it first", self.read, OUTLINE), cancel)
        elif found is not None:
            buttons = (StripButton("record", "Record a log", self.record), StripButton("save", "Save without it", self.save, OUTLINE), cancel)
        self._show_strip(STRIP_PATCHED, TITLE, (self.name, NOT_SENT), *buttons)

    def _can_record(self) -> bool:
        return self.found is not None and self.found.state is not None and self.found.possible

    def _draw(self) -> None:
        self._begin()
        found, sized = self.found, self.layout.sized
        if found is None:
            self._put_text("Looking for a log…", size=sized(16, 15), color=COLOR_TEXT_SECONDARY, above=6, width=min(self.width - 20, 900))
            self._end()
            self.say(self.note)
            return
        log = "Not recorded yet"
        if found.recording:
            log = "The next start of the game is recorded"
        elif found.running:
            log = "Being recorded until the game ends"
        elif found.log is not None:
            log = f"Recorded {day(found.log.when)}" if found.log.ours else f"From {day(found.log.when)}, turned on by you"
        gap = sized(16, 12)
        width = (self.width - gap) // 2
        ready = found.log is not None and not found.recording and not found.running
        example = marked(((error_log.REMOVED, True), ("/movie/op.wmv", False)), width - 2 * sized(28, 18), sized(15, 14))
        lines = (
            ("The game", "Title, engine and patch"),
            ("Fixes and launch options", "What is on, what helped and what did not"),
            ("Your computer", "System, graphics card and Proton version"),
            ("Proton's log", log),
        )
        taken = (
            ("Your user name", "Also where it is part of another word"),
            ("Your folders", "Only what is inside the game or Proton stays"),
            ("Your Steam account", "Names and numbers"),
        )
        row = self._line_height()
        head = sized(18, 10) + line_height(Font(sized(21, 18), True)) + sized(8, 2)
        high = head + max(len(lines) * row, len(taken) * row + example["height"] + sized(18, 10))
        self._panel(RING_SPACE, width, high, head, "In the file", "check", lines, without=-1 if ready else 3)
        second = RING_SPACE + width + gap
        self._panel(second, width, high, head, "Taken out", "close", taken)
        self._put("marked", example["height"], lambda: example, x=second + sized(28, 18), y=RING_SPACE + head + len(taken) * row,
                  width=width - 2 * sized(28, 18), key="example")
        self._next = RING_SPACE + high
        if found.recording:
            text = AFTER_STEAM if found.state is not None and found.state.waiting else RECORDING
        elif found.running:
            text = RUNNING
        elif found.log is not None:
            text = READ_IT
        else:
            text = ASK_FOR_ONE if self._can_record() else f"{_UNREAD if found.state is None else _FLATPAK} {READ_IT}"
        self._put_text(text, size=sized(16, 15), above=sized(20, 12), width=min(self.width - 20, 900), least=ONE_LINE)
        if ready and self._can_record():
            self._put_button("Record a new one", self.record, height=sized(48, 44), size=16, y=self._next + sized(12, 8))
        self._end()
        self.say(self.note)

    def _line_height(self) -> int:
        """Of a name in a panel, with the line below it."""
        return ONE_LINE + line_height(Font(self.layout.sized(15, 14))) + self.layout.sized(14, 6)

    def _panel(
        self, x: int, width: int, height: int, head: int, title: str, symbol: str, lines: Tuple[Tuple[str, str], ...], without: int = -1,
    ) -> None:
        sized = self.layout.sized
        edge, top = sized(28, 18), RING_SPACE

        self._put("box", height, lambda: {"color": COLOR_ELEVATION_1, "radius": 6}, x=x, y=top, width=width, key=f"panel {title}")
        self._put_text(title, size=sized(21, 18), bold=True, x=x + edge, y=top + sized(18, 10), width=width - 2 * edge)
        for number, (name, below) in enumerate(lines):
            there, y = number != without, top + head + number * self._line_height()
            self._put("icon", 18, functools.partial(
                dict, icon=symbol if there else "clock", size=18, ink=COLOR_PRIMARY if there else COLOR_TEXT_SECONDARY), x=x + edge, y=y + 5, width=18)
            left, room, size = x + edge + 25, width - 2 * edge - 25, sized(17, 16)
            self._put_text(name, size=size, bold=True, x=left, y=y, width=room, least=ONE_LINE)
            self._put_text(below, size=sized(15, 14), color=COLOR_TEXT_SECONDARY, x=left, y=y + ONE_LINE, width=room)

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
            self._say(self.app.lbl_status.cget("text"))
            self.look()

    def _play(self) -> None:
        self.app.run_play(self.app_id, self.game_data)

    def _write_then(self, then: Callable[[str], None]) -> None:
        """Make the text of the file in a thread."""
        self._say("Taking out names and folders…")
        app, page = self.app, self.app._game_page
        patch = self.game_data.get("patch_data") if page is None else app.repo.available_patches.get(self.app_id)
        status = page.status_info if page is not None else app.library.status_of(self.app_id, self.game_data)
        named = " ".join(str(part) for part in ((patch or {}).get("title") or (patch or {}).get("game_name"), (patch or {}).get("version")) if part)
        on = status_word(status) == "Patched"
        path, place = self.game_data.get("path"), self.place
        game = Game(self.name, page.engine() if page is not None else "", f"on{f': {named}' if named else ''}" if on else "none from Furokuya",
                    Path(path) if path else None, self.non_steam)

        def work(mine: Work) -> None:
            try:
                mine.results.put((error_log.write(game, place), ""))
            except Exception as exc:
                logger.error("Could not make the error log of %s: %s", place.app_id, exc, exc_info=True)
                mine.results.put(("", str(exc) or type(exc).__name__))

        def take(result: Tuple[str, str]) -> bool:
            text, problem = result
            self._say("")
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
        """Save it in a thread, and leave nothing behind that was only there to record it."""
        app, name, app_id = self.app, self.name, self.place.app_id
        if self.saving:
            return
        self.saving = True
        ended = closing.start_side_job(app, f"Saving the error log of {name}")

        def work() -> None:
            done = jobs.on_main_thread(app, self._saved)
            try:
                path = error_log.save(text, name)
                error_log.forget(app_id)
                done(path, "")
            except Exception as exc:
                logger.error("Could not save the error log: %s", exc)
                done(None, str(exc) or type(exc).__name__)
            finally:
                ended()

        threading.Thread(target=work, name="FurokuyaErrorLog", daemon=True).start()

    def _saved(self, path: Optional[Path], problem: str) -> None:
        app = self.app
        self.saving = False
        if path is None:
            dialogs.notify(app, "Could not save the file", problem, level="error")
            return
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


class ReadPage(ColumnPage):
    """The whole file, word for word as it is saved."""

    is_page = True
    head = 0

    def __init__(self, app: Any, name: str, text: str, save: Callable[[str], None]) -> None:
        super().__init__(app, TITLE)
        self.name, self.text, self._save_it = name, text, save
        self._lines: List[str] = []  # as they fit on the page
        self._complete = False  # a long file shows its start before the rest is ready
        self._broken_for = 0
        self.open()
        self._focus(STRIP, 0)

    def _lay_out(self, column: Tuple[int, int] = (0, 0)) -> None:
        super()._lay_out(column)

    def _build(self) -> None:
        self._show_strip(
            STRIP_PATCHED, "The file", (self.name, NOT_SENT), StripButton("save", "Save the file", self.save),
            StripButton("back", "Back", self.go_back, OUTLINE),
        )
        if self._broken_for != self.width:
            self._break_lines()

    def _fit_height(self) -> None:
        super()._fit_height()
        self.view.tell(viewHeight=max(self.view.value("viewHeight") - _BELOW, 1))

    def _break_lines(self) -> None:
        """A log can have tens of thousands of lines, so a thread finds out where they end."""
        self._broken_for = self.width
        font, text, room, early = Font(_TEXT_SIZE), self.text, self.width - 2 * _EDGE, not self._lines

        def work(mine: Work) -> None:
            lines: List[str] = []
            shown, rested = not early, time.monotonic()
            for paragraph in text.translate(_ODD).expandtabs(8).split("\n"):
                if mine.stop.is_set():
                    return
                lines += [paragraph[begin:end] for begin, end in broken(font, paragraph, room)]
                if not shown and len(lines) >= _FIRST:
                    mine.results.put((list(lines), False))
                    shown = True
                if time.monotonic() - rested > _WORK_S:
                    time.sleep(_REST_S)  # the window draws in the meantime
                    rested = time.monotonic()
            mine.results.put((lines, True))

        self._start(work, self._take)

    def _take(self, result: Tuple[List[str], bool]) -> bool:
        """After another width, the same part of the file stays in sight."""
        was, y, again = self.view.value("contentHeight"), self.view.scroll_y, self._complete
        self._lines, self._complete = result
        self._draw()
        if again:
            high = self.view.value("contentHeight")
            self.view.show_parts(self._parts, high, y / max(was, 1) * high)
        return not self._complete

    def _draw(self) -> None:
        line = line_height(Font(_TEXT_SIZE))
        self._begin()
        self.view.tell(listGround=True)
        for start in range(0, len(self._lines), _TOGETHER):
            some = self._lines[start:start + _TOGETHER]
            self._put("text", len(some) * line, functools.partial(
                dict, text="\n".join(some), size=_TEXT_SIZE, color=COLOR_TEXT_PRIMARY, bold=False, line=line,
            ), x=RING_SPACE + _EDGE, y=6 + start * line, width=self.width - 2 * _EDGE)
        self._end(self.view.scroll_y, moving=True)

    def on_action(self, action: str) -> None:
        rows = {ACTION_UP: -3, ACTION_DOWN: 3}.get(action)
        if rows is not None:
            self.scroll_pixels(rows * line_height(Font(_TEXT_SIZE)))
        elif action in (ACTION_SCROLL_UP, ACTION_SCROLL_DOWN):
            self.scroll_pixels((0.9 if action == ACTION_SCROLL_DOWN else -0.9) * self.view.value("viewHeight"))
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
