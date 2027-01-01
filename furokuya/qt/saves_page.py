"""The saves of one game: its backups, going back to one, and the folder they are in."""

from __future__ import annotations

import functools
import logging
import time
from pathlib import Path
from typing import Any, Callable, List, NamedTuple, Optional, Sequence, Tuple

from ..disk_space import format_bytes
from ..save_places import Candidate, Place, place_at, refusal, shown
from ..saves import BEFORE, BY_USER, Backup, SavesError, present
from ..types import LibraryGame
from . import dialogs, save_jobs
from .action_state import game_action_blocked
from .column_page import DARK, ITEMS, OUTLINE, STRIP, ColumnPage, Hint, Item, StripButton, Work
from .file_picker import Ask, pick_path
from .page_look import CARD, PLAIN, RING_SPACE, row, toggle
from .save_jobs import Found, SavedGame
from .theme import COLOR_ELEVATION_1, COLOR_TEXT_SECONDARY, STRIP_NOTICE, STRIP_PATCHED

logger = logging.getLogger(__name__)

TITLE = "Saves"
NOW, RESTORE, USE = "Back up now", "Restore", "Use this one"
AUTO, AUTO_TELLS = "Back up after playing", "Each time you close the game, if a save has changed. The newest 10 are kept"
NONE_YET = "No backups yet."
NONE_AUTO, NONE_BY_HAND = "Furokuya makes one when you close the game, or when you press “Back up now”.", "“Back up now” makes one."
ALL, ALL_TELLS = "All of these", "The safest choice when you aren't sure"
_PAUSE_S = 0.6  # so long a button that came up under a finger takes no press
_HALF_A_YEAR = 183 * 86_400  # before that a day without its year could be meant for the next one
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")

WHERE = Ask(
    "Where are the saves?", "Choose the folder with only the saves of this game.", folder=True, whole_place=False,
    beside="A restore takes out what is newer, so nothing else may be in it")


# ---------------------------------------------------------------- words


def _day(when: float, now: Optional[float] = None, short: bool = False) -> str:
    now = time.time() if now is None else now
    then, today = time.localtime(when), time.localtime(now)
    if then[:3] == today[:3]:
        return "today"
    month = _MONTHS[then.tm_mon - 1]
    return f"{then.tm_mday} {month[:3] if short else month}" + (f" {then.tm_year}" if now - when > _HALF_A_YEAR else "")


def _clock(when: float) -> str:
    return time.strftime("%H:%M", time.localtime(when))


def when_text(when: float, now: Optional[float] = None) -> str:
    """Such as "today at 14:05"."""
    return f"{_day(when, now)} at {_clock(when)}"


def button_note(last: float, now: Optional[float] = None) -> str:
    """On the button that opens the page. "" without a backup."""
    day = _day(last, now, short=True) if last else ""
    return f"Backed up {_clock(last) if day == 'today' else day}" if last else ""


def _count(number: int, one: str = "save file") -> str:
    return f"{number:,} {one}{'' if number == 1 else 's'}"


def _played(seconds: Optional[int]) -> str:
    minutes = (seconds or 0) // 60
    if not minutes:
        return "After playing"
    hours, rest = divmod(minutes, 60)
    return f"After {' '.join(([f'{hours} h'] if hours else []) + ([f'{rest} min'] if rest else []))} of play"


def backup_line(backup: Backup) -> str:
    why = {BY_USER: f"Made by you with “{NOW}”", BEFORE: "Made before a restore"}.get(backup.why) or _played(backup.seconds)
    return f"{why}. {_count(len(backup.files))}, {format_bytes(backup.size)}"


def places_text(places: Sequence[Place]) -> str:
    if len(places) == 1:
        return ", ".join(filter(None, shown(places[0])))
    names = [shown(place)[0] for place in places]
    return f"{names[0]} and {names[1]}" if len(names) == 2 else f"{names[0]} and {len(names) - 1} more folders"


# ---------------------------------------------------------------- the pages


def show(app: Any, app_id: str, game: LibraryGame) -> None:
    SavesPage(app, SavedGame(app, app_id, game))


class _SavesPage(ColumnPage):
    """What the three of them share."""

    is_page = True
    head = 0

    def __init__(self, app: Any, game: SavedGame, title: str) -> None:
        super().__init__(app, title)
        self.game = game

    def _lay_out(self, column: Tuple[int, int] = (0, 0)) -> None:
        super()._lay_out(column)

    def _row(
        self, symbol: str, name: str, below: str, does: str = "", press: Optional[Callable[[], None]] = None, key: str = "", note: str = "",
    ) -> None:
        sized = self.layout.sized
        put = self._put("row", sized(76, 66) + 2 * RING_SPACE, functools.partial(
            row, symbol, name, width=self.width, size=sized(19, 17), look=PLAIN if press is not None else CARD, below=below, does=does, note=note,
        ), key=f"row {key or name}")
        if press is not None:
            self.items.append(Item(put, name, press, does))

    def _tell(self, text: str, above: int = 6) -> None:
        self._put_text(text, size=self.layout.sized(16, 15), color=COLOR_TEXT_SECONDARY, above=above, width=self.width - 20)

    def _head(self, text: str, above: int) -> None:
        self._put_text(text, size=self.layout.sized(18, 16), bold=True, above=above, below=6)

    def go_back(self) -> None:
        self.close()


class SavesPage(_SavesPage):
    def __init__(self, app: Any, game: SavedGame) -> None:
        super().__init__(app, game, TITLE)
        self.found: Optional[Found] = None
        self.note = ""
        self.backing_up = False
        self.open()
        self._focus(STRIP)
        self.look()

    def look(self) -> None:
        game = self.game

        def work(mine: Work) -> None:
            try:
                mine.results.put(game.read())
            except Exception as exc:
                logger.warning("Could not read the saves of %s", game.name, exc_info=True)
                mine.results.put(exc)

        self._start(work, self._take)

    def _take(self, found: Any) -> bool:
        if isinstance(found, Exception):
            self._begin()
            self._tell(f"The saves could not be read: {found}")
            self._end()
            return False
        if not found.places and not found.backups:
            self.close()
            FolderPage(self.app, self.game, found)
            return False
        first, before = self.found is None, self.focused()
        zone = self.zone
        self.found = found
        if found.finished:
            self.note = "A restore that was cut off is finished now."
        self._build()
        self._draw()
        here = self.buttons if zone == STRIP else self.items
        at = next((index for index, item in enumerate(here) if before is not None and item.key == before.key), 0)
        if first:  # a second press on "Saves" must not turn something off
            self._focus(STRIP, 0)
        else:
            self._focus(zone, at)
        return False

    def _build(self) -> None:
        found = self.found
        line = "Looking for the saves…"
        buttons = [StripButton("done", "Done", self.go_back, OUTLINE)]
        if self.backing_up:
            line = "Backing up…"
        elif found is not None:
            line = f"Last backup: {when_text(found.backups[0].made)}" if found.backups else "Not backed up yet"
        if found is not None and found.places:
            buttons.insert(0, StripButton("now", NOW, self.back_up, DARK))
        self._show_strip(STRIP_PATCHED, TITLE, (self.game.name, line), *buttons)

    def _draw(self) -> None:
        self._begin()
        found, sized = self.found, self.layout.sized
        if found is None:
            self._tell("Looking for the saves…")
        else:
            key = self._put("toggle", sized(76, 66) + 2 * RING_SPACE, functools.partial(
                toggle, AUTO, found.auto, width=self.width, size=sized(19, 17), below=AUTO_TELLS, symbol="clock"), key="row auto")
            self.items.append(Item(key, AUTO, self._switch, "Turn off" if found.auto else "Turn on"))
            below = places_text(found.places) if found.places else "Not known"
            if found.places and not found.clear:
                below += ". There are saves in another folder now too"
            self._row("folder", "Save folder" if len(found.places) < 2 else "Save folders", below, "Change", self._other_folder)
            if found.backups:
                self._head(_count(len(found.backups), "backup"), sized(20, 14))
            else:
                self._tell(f"{NONE_YET} {NONE_AUTO if found.auto else NONE_BY_HAND}", sized(20, 14))
            for backup in found.backups:
                name = when_text(backup.made).replace(" at ", ", ")
                self._row("archive", name[:1].upper() + name[1:], backup_line(backup), RESTORE, functools.partial(self._restore, backup), backup.name)
        self._end()
        self.say(self.note)

    # -- what the rows and buttons do

    def back_up(self) -> None:
        if self.closed or self.backing_up:
            return
        self.backing_up = True
        self._keep_focus(self._build)
        save_jobs.back_up_now(self.app, self.game, self._backed_up)

    def _keep_focus(self, change: Callable[[], None]) -> None:
        zone, index = self.zone, self.focus_index
        change()
        self._focus(zone, index, show=False)

    def _backed_up(self, said: str, good: bool) -> None:
        if self.app._game_page is not None:
            self.app._game_page.note_saves(self.game.app_id)
        if self.closed:
            return
        self.backing_up, self.note = False, said if good else ""
        self._keep_focus(self._build)
        self.say(self.note)
        if not good:
            dialogs.notify(self.app, "The saves were not backed up", said, level="error")
        self.look()

    def _switch(self) -> None:
        found = self.found
        if found is None:
            return
        on, game = not found.auto, self.game
        self.found = found._replace(auto=on)
        self._redraw()

        def work(mine: Work) -> None:
            try:
                game.store().note(auto=on)
                mine.results.put("")
            except OSError as exc:
                mine.results.put(exc.strerror or str(exc))

        def noted(problem: str) -> bool:
            if problem and self.found is not None:
                self.found = self.found._replace(auto=not on)
                self._redraw()
                self.say(f"This could not be saved: {problem}")
            return False

        self._start(work, noted, "switch")

    def _other_folder(self) -> None:
        if self.found is not None and not self.closed:
            self.close()
            FolderPage(self.app, self.game, self.found, asked=True)

    def _restore(self, backup: Backup) -> None:
        if self.found is not None:
            RestorePage(self, backup)

    def go_back(self) -> None:
        self.close()

    def _hints(self) -> List[Hint]:
        return self._common_hints("Back to the game")


class _Now(NamedTuple):
    files: int
    newest: float
    newer: int  # files that are not in the backup
    problem: str = ""


class RestorePage(_SavesPage):
    """Says what changes, before it does. It is on top of the page with the backups."""

    def __init__(self, over: SavesPage, backup: Backup) -> None:
        super().__init__(over.app, over.game, "Go back to these saves?")
        self.over, self.backup = over, backup
        self.now: Optional[_Now] = None
        self._ready_at = 0.0
        self.open()
        self._focus(STRIP)
        game, places = self.game, over.found.places if over.found is not None else ()

        def work(mine: Work) -> None:
            try:
                roots = game.roots()
                every = (*backup.places, *(place for place in places if place not in backup.places))
                files = present(roots, every)
                gone = [key for key in files if key[0] < len(backup.places) and key not in backup.files]
                mine.results.put(_Now(len(files), max((file.mtime for file in files.values()), default=0) / 1e9, len(gone)))
            except (OSError, SavesError) as exc:
                mine.results.put(_Now(0, 0, 0, f"The saves of now can't be read: {exc}"))

        self._start(work, self._take)

    def _take(self, now: _Now) -> bool:
        self.now = now
        self._build()
        self._draw()
        self._ready_at = time.monotonic() + _PAUSE_S
        self._focus(STRIP, 0)
        return False

    def _runs(self) -> bool:
        return self.game.steam_id in self.app.playing.games

    def _build(self) -> None:
        buttons = [StripButton("no", "Cancel", self.go_back, OUTLINE)]
        if self.now is not None and not self.now.problem and not self._runs():
            buttons.insert(0, StripButton("yes", RESTORE, self.restore, DARK))
        line = "Close the game first." if self._runs() else "Your saves of now are backed up first."
        self._show_strip(STRIP_NOTICE, self.title, (f"From {when_text(self.backup.made)}.", line), *buttons)

    def _draw(self) -> None:
        self._begin()
        now, backup, sized = self.now, self.backup, self.layout.sized
        if now is None or now.problem:
            self._tell(now.problem if now is not None else "Looking at the saves…")
            self._end()
            return
        here = [_count(now.files)] + ([f"The newest is from {when_text(now.newest)}"] if now.files else [])
        then = [_count(len(backup.files)), f"The newest is from {when_text(backup.newest)}"]
        if now.newer:
            one = now.newer == 1
            then.append(
                f"{_count(now.newer)} of now {'is' if one else 'are'} not in this backup. {'It leaves' if one else 'They leave'} the game, "
                f"but {'stays' if one else 'stay'} in the backup made now.")
        gap, size, inside = sized(24, 16), sized(17, 16), sized(26, 18)
        half, top = (self.width - gap) // 2, RING_SPACE + sized(22, 16)
        boxes, lowest = [], 0
        begin = len(self._parts)
        for at, (title, lines) in enumerate((("Now", here), ("Afterwards", then))):
            x = RING_SPACE + at * (half + gap)
            self._next = top
            self._put_text(title, size=sized(22, 19), bold=True, x=x + inside, width=half - 2 * inside, key=f"title {at}")
            for number, line in enumerate(lines):
                self._put_text(line, size=size, above=sized(10, 8), x=x + inside, width=half - 2 * inside, key=f"line {at} {number}")
            boxes.append(x)
            lowest = max(lowest, self._next)
        high = lowest - RING_SPACE + sized(22, 16)
        words = self._parts[begin:]
        del self._parts[begin:]
        for at, x in enumerate(boxes):  # below the words
            self._put("box", high, lambda: {"radius": 6, "color": COLOR_ELEVATION_1}, x=x, y=RING_SPACE, width=half, key=f"box {at}")
        self._parts += words
        self._next = RING_SPACE + high
        self._put_text(
            "The patch and the game itself stay as they are. To come back to the saves of now, restore the newest backup in the list afterwards.",
            size=size, above=sized(24, 16))
        self._end()

    def restore(self) -> None:
        if self.closed or time.monotonic() < self._ready_at or game_action_blocked(self.app):
            return
        over = self.over
        self.close()

        def after() -> None:
            if self.app._game_page is not None:
                self.app._game_page.note_saves(self.game.app_id)
            if not over.closed:
                over.note = self.app.lbl_status.cget("text")
                over.say(over.note)
                over.look()

        over.say(f"Restoring the saves from {when_text(self.backup.made)}…")
        save_jobs.restore(self.app, self.game, self.backup, when_text(self.backup.made), after)

    def _hints(self) -> List[Hint]:
        return self._common_hints("Cancel")


class FolderPage(_SavesPage):
    """Asks for the folder when it is not clear, or when the user wants another one."""

    def __init__(self, app: Any, game: SavedGame, found: Found, asked: bool = False) -> None:
        super().__init__(app, game, WHERE.question)
        self.found, self.asked = found, asked
        self.candidates: Tuple[Candidate, ...] = found.candidates
        self._ready_at = time.monotonic() + _PAUSE_S  # it can come up by itself under a second press on "Saves"
        self.looking = asked and not self.candidates  # the folder was chosen, so nobody looked for others
        self.open()
        self._focus(ITEMS)
        if self.looking:
            def work(mine: Work) -> None:
                mine.results.put(game.look(game.roots()).candidates)

            self._start(work, self._looked)

    def _looked(self, candidates: Tuple[Candidate, ...]) -> bool:
        self.candidates, self.looking = candidates, False
        self._build()
        self._draw()
        self._focus(ITEMS)
        return False

    def _build(self) -> None:
        none = not self.candidates and not self.asked
        lines = ("Save once in the game, close it, then come back.",) if none else (
            (f"Furokuya uses {places_text(self.found.places)}.", "The backups you have stay, whatever you choose.") if self.found.places else
            ("Furokuya isn't sure which folder this game uses.", "Pick it once, and backups start from there.")
        )
        self._show_strip(
            STRIP_PATCHED if none else STRIP_NOTICE, "No saves found yet" if none else WHERE.question, lines,
            StripButton("other", "Choose the folder" if none else "Another folder", self._pick, DARK),
            StripButton("no", "Not now", self.go_back, OUTLINE))

    def _draw(self) -> None:
        self._begin()
        if not self.candidates:
            self._tell(
                "Looking for folders with saves…" if self.looking else
                "Furokuya looked in the game's own folder, in its Proton folder and in Steam Cloud's folder. "
                "If the game has saves somewhere else, choose their folder.")
        else:
            self._head("Likely folders", 2)
            for number, each in enumerate(self.candidates):
                name = shown(each.places[0])[0] if len(each.places) == 1 else places_text(each.places)
                where = shown(each.places[0])[1] if len(each.places) == 1 else "the game writes each save into both"
                below = ". ".join(filter(None, (
                    where[:1].upper() + where[1:], f"{_count(each.files, 'file')}, the newest from {when_text(each.newest)}")))
                self._row("folder", name, below, USE, functools.partial(self._use, each.places), f"place {number}")
            if len(self.candidates) > 1:
                every = tuple(place for each in self.candidates for place in each.places)
                self._row("archive", ALL, ALL_TELLS, "Use them", functools.partial(self._use, every))
        self._end()

    def _use(self, places: Tuple[Place, ...]) -> None:
        if time.monotonic() < self._ready_at:
            return
        game = self.game

        def work(mine: Work) -> None:
            try:
                game.store().note(name=game.name, path=game.path, chosen=places)
                mine.results.put("")
            except OSError as exc:
                mine.results.put(exc.strerror or str(exc))

        def noted(problem: str) -> bool:
            if problem:
                dialogs.notify(self.app, "The folder was not noted", f"{problem}.", level="error")
            else:
                self.close()
                SavesPage(self.app, game)
            return False

        self._start(work, noted)

    def _pick(self) -> None:
        path = Path(self.game.path)

        def picked(folder: Any) -> None:
            if folder and not self.closed:
                self._check(Path(folder))

        pick_path(self.app, WHERE, picked, over=self, initial=path if path.is_dir() else None)

    def _check(self, folder: Path) -> None:
        game = self.game

        def work(mine: Work) -> None:
            roots = game.roots()
            mine.results.put((refusal(folder, roots), place_at(folder, roots)))

        def checked(result: Tuple[str, Place]) -> bool:
            if result[0]:
                dialogs.notify(self.app, "This folder can't be used", result[0], level="warning")
            else:
                self._use((result[1],))
            return False

        self._start(work, checked)

    def go_back(self) -> None:
        self.close()
        if self.asked:
            SavesPage(self.app, self.game)

    def _hints(self) -> List[Hint]:
        return self._common_hints("Back" if self.asked else "Back to the game")
