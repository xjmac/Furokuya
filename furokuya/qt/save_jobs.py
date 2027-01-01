"""Backs up and restores the saves of a game for the window: after playing, and when the user wants it.

``playing`` tells which games run. When one has ended, its saves are backed up. What was played while Furokuya was
closed is seen at the next start: Wine writes its registry each time a game ends, and Steam notes when it started one.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Mapping, NamedTuple, Optional, Tuple

from .. import started_games, wine_processes
from ..file_lock import file_lock
from ..safe_write import atomic_write_text
from ..save_places import Candidate, Looked, Place, Roots, look, roots_of
from ..saves import BY_USER, PLAYED, Backup, NothingThere, SavesError, Store, adopt, places_now, saves_dir
from ..steam_play import steam_game_id
from ..types import LibraryGame
from . import closing, dialogs, jobs
from .action_state import game_action_blocked
from .how_it_runs import place_of
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_TEXT_MUTED, COLOR_WARNING

logger = logging.getLogger(__name__)

SETTLE_MS = 5_000  # a launcher can end a moment before the game it opens is there
AGAIN_MS = 15_000  # while something else changes a game
FIRST_LOOK_MS = 10_000
_WINE_ENDS_S = 10.0
_LOOKED_AT = "looked-at"  # the time of this file: what was played before it is backed up
RUNS = "The game is running. Close it, then try again."


class Unclear(SavesError):
    """Nobody knows yet which folder has the saves."""


class Found(NamedTuple):
    """All that the page for the saves shows."""

    backups: List[Backup]
    places: Tuple[Place, ...]
    clear: bool  # False: there are saves in other places too by now
    candidates: Tuple[Candidate, ...]
    auto: bool
    finished: bool = False  # a restore that was cut off is done now


class SavedGame:
    """One game and its saves. Made on the main thread. The methods read drives, so they are for workers."""

    def __init__(self, app: Any, app_id: str, game: LibraryGame) -> None:
        self._app, self.app_id, self._game = app, app_id, game
        self.number = _number(app_id, game)
        self.name = str(game.get("name") or "this game")
        self.path = str(game.get("path") or "")
        self.non_steam = bool(game.get("is_non_steam"))
        self.steam_id = steam_game_id(app_id, game)
        self._in_library = [_number(other, each) for other, each in app._all_supported_games.items()]

    def _compatdata(self) -> Tuple[Optional[Path], Optional[Path]]:
        place = place_of(self._app, self.app_id, self._game)
        return (place.compatdata, place.steam_root) if place is not None else (None, None)

    def roots(self) -> Roots:
        return roots_of(self.path, *self._compatdata())

    def store(self) -> Store:
        if self.non_steam:
            adopt(self.number, self.path, self._in_library)
        store = Store(self.number)
        store.is_in(self.path)
        return store

    def look(self, roots: Roots) -> Looked:
        return look(roots, self.name, "" if self.non_steam else self.number)

    def read(self) -> Found:
        store, roots = self.store(), self.roots()
        finished = False
        if store.was_cut_off():
            try:
                finished = store.finish(roots, self.require_closed)
            except (SavesError, OSError) as exc:
                logger.warning("The restore that was cut off could not be finished yet: %s", exc)
        about = store.about()
        looked = Looked() if about.chosen else self.look(roots)
        places, clear = places_now(store, lambda: looked)
        return Found(store.backups(), places, clear, looked.candidates, about.auto, finished)

    def back_up(self, why: str, seconds: Optional[int] = None) -> Optional[Backup]:
        """None when nothing has changed. Raises SavesError or OSError."""
        store, roots = self.store(), self.roots()
        places, _clear = places_now(store, lambda: self.look(roots))
        if not places:
            raise Unclear("Furokuya isn't sure where this game keeps its saves.")
        about = store.about()
        if (about.name, about.path) != (self.name, self.path):
            store.note(name=self.name, path=self.path)
        return store.back_up(roots, places, why, seconds)

    def restore(self, name: str) -> Optional[Backup]:
        store, roots = self.store(), self.roots()
        places, _clear = places_now(store, lambda: self.look(roots))
        return store.restore(roots, name, places, self.require_closed)

    def require_closed(self) -> None:
        """Wine itself stays for some seconds after its game."""
        if self.steam_id and self.steam_id in started_games.running():
            raise SavesError(RUNS)
        compatdata, _root = self._compatdata()
        end = time.monotonic() + _WINE_ENDS_S
        while compatdata is not None:
            others = wine_processes.others_in_prefix(compatdata)
            if not others:
                return
            if time.monotonic() >= end:
                raise SavesError(f"These programs of the game are still open: {', '.join(wine_processes.names(others))}. Close them, then try again.")
            time.sleep(0.2)


def _number(app_id: str, game: Mapping[str, Any]) -> str:
    return str(game.get("shortcut_app_id") or app_id)


def possible(app_id: str, game: LibraryGame) -> bool:
    return bool(game.get("path")) and bool(steam_game_id(app_id, game))


def _thread(call: Callable[[], None], name: str) -> None:
    threading.Thread(target=call, name=name, daemon=True).start()


# ---------------------------------------------------------------- what the user wants


def back_up_now(app: Any, game: SavedGame, after: Callable[[str, bool], None]) -> None:
    """``after`` gets on the main thread what to say, and whether it went well. Closing waits for it."""
    done = closing.start_side_job(app, f"Backing up the saves of {game.name}…")

    def work() -> None:
        try:
            backup = game.back_up(BY_USER)
            said, good = ("Your saves are backed up." if backup is not None else "Nothing has changed since the last backup."), True
        except (SavesError, OSError) as exc:
            logger.warning("The saves were not backed up: %s", exc)
            said, good = _problem(exc), False
        except Exception as exc:
            logger.error("The saves were not backed up", exc_info=True)
            said, good = str(exc) or type(exc).__name__, False
        app.run_on_main_thread(after, said, good)
        done()

    _thread(work, "FurokuyaBackUpSaves")


def restore(app: Any, game: SavedGame, backup: Backup, when: str, after: Callable[[], None]) -> None:
    """Main thread. ``after`` is called there, however it went."""
    if game_action_blocked(app):
        return
    jobs.announce(app, f"Restoring the saves of {game.name}…")

    def task() -> None:
        done = jobs.on_main_thread(app, show)
        try:
            game.restore(backup.name)
            done("")
        except (SavesError, OSError) as exc:
            logger.warning("The saves were not restored: %s", exc)
            done(_problem(exc))
        except Exception as exc:
            logger.error("The saves were not restored", exc_info=True)
            done(str(exc) or type(exc).__name__)

    def show(problem: str) -> None:
        app._stop_progress()
        if problem:
            closing.keep_open(app)
            app.lbl_status.configure(text="The saves were not restored.", text_color=COLOR_ERROR)
        else:
            app.lbl_status.configure(text=f"{game.name} has the saves from {when} again.", text_color=COLOR_SUCCESS)
        after()
        if problem:
            dialogs.notify(app, "The saves were not restored", problem, level="error")

    app._start_mutation(task)


def _problem(exc: Exception) -> str:
    return f"{exc.strerror or exc}." if isinstance(exc, OSError) else str(exc)


# ---------------------------------------------------------------- after playing


def note_playing(app: Any, before: FrozenSet[str], now: FrozenSet[str]) -> None:
    """Main thread: other games run than at the last look."""
    since: Dict[str, Optional[float]] = app._played_since
    for game_id in now - before:
        # What ran before the first look was started at a time nobody knows.
        since.setdefault(game_id, time.monotonic() if app._games_looked_at else None)
    for game_id in before - now:
        app.after(SETTLE_MS, lambda ended=game_id: _ended(app, ended, time.monotonic() - SETTLE_MS / 1000))


def _ended(app: Any, game_id: str, at: float) -> None:
    if game_id in app.playing.games or game_id not in app._played_since:
        return
    if jobs.busy(app):  # perhaps a patch for the same game
        app.after(AGAIN_MS, lambda: _ended(app, game_id, at))
        return
    since = app._played_since.pop(game_id)
    found = [(app_id, game) for app_id, game in app._all_supported_games.items() if steam_game_id(app_id, game) == game_id]
    if found and possible(*found[0]):
        _back_up_after_playing(app, [SavedGame(app, *found[0])], round(at - since) if since is not None else None)


def _back_up_after_playing(app: Any, games: List[SavedGame], seconds: Optional[int] = None, then: Callable[[], None] = lambda: None) -> None:
    """Main thread. ``then`` runs in the worker at the end, when nothing went wrong."""
    done = closing.start_side_job(app, f"Backing up the saves of {games[0].name}…" if len(games) == 1 else "Backing up saves…")

    def work() -> None:
        good = True
        for game in games:
            try:
                if not game.store().about().auto:
                    continue
                backup = game.back_up(PLAYED, seconds)
                if backup is not None:
                    app.run_on_main_thread(_say, app, game, f"The saves of {game.name} are backed up.", COLOR_SUCCESS)
            except NothingThere:
                logger.info("%s has no saves to back up", game.name)
            except Unclear:
                if game.look(game.roots()).candidates:
                    app.run_on_main_thread(
                        _say, app, game, f"Furokuya isn't sure where {game.name} keeps its saves. \"Saves\" on its page asks.", COLOR_TEXT_MUTED)
            except Exception as exc:
                good = False
                logger.warning("The saves of %s were not backed up", game.name, exc_info=True)
                text = f"The saves of {game.name} were not backed up: {_problem(exc)}"
                app.run_on_main_thread(_say, app, game, text, COLOR_WARNING)
        if good:
            then()
        done()

    _thread(work, "FurokuyaSavesAfterPlaying")


def _say(app: Any, game: SavedGame, text: str, color: str) -> None:
    jobs.library_status(app, text, color)
    if app._game_page is not None:
        app._game_page.note_saves(game.app_id)


# ---------------------------------------------------------------- what was played while Furokuya was closed


def start(app: Any) -> None:
    """Only the real start calls this. A window opened for a test does not."""

    def _once_there() -> None:
        if app._scan_running or not app._all_supported_games or jobs.busy(app):
            app.after(FIRST_LOOK_MS, _once_there)
        else:
            look_for_played(app)

    app.after(FIRST_LOOK_MS, _once_there)


def look_for_played(app: Any) -> None:
    """Main thread. Games that run now are backed up when they end."""
    games = [
        SavedGame(app, app_id, game) for app_id, game in app._all_supported_games.items()
        if possible(app_id, game) and game.get("is_installed", True) and steam_game_id(app_id, game) not in app.playing.games
    ]
    folder, begun = saves_dir(), time.time()

    def noted() -> None:
        """Until now everything is backed up."""
        try:
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            with file_lock(folder / ".lock", 1.0):
                atomic_write_text(folder / _LOOKED_AT, "What was played before this file was written is backed up.\n")
                os.utime(folder / _LOOKED_AT, (begun, begun))
        except OSError as exc:
            logger.warning("Could not note when the saves were looked at: %s", exc)

    def work() -> None:
        try:
            last = (folder / _LOOKED_AT).stat().st_mtime
        except OSError:
            noted()  # the first time: what was played before Furokuya could do this is left alone
            return
        played = []
        for game in games:
            try:
                if game.store().was_cut_off() or game_ended(game) > last:
                    played.append(game)
            except Exception as exc:
                logger.warning("Could not see when %s was played: %s", game.name, exc)
        if played:
            app.run_on_main_thread(_back_up_after_playing, app, played, None, noted)
        else:
            noted()

    _thread(work, "FurokuyaSavesLook")


def game_ended(game: SavedGame) -> float:
    """About when it was played last, 0 when nothing says it."""
    compatdata, _root = game._compatdata()
    found = [0.0]
    if compatdata is not None:
        found.append(_mtime(compatdata / "pfx" / "user.reg"))
        if not game.non_steam:
            try:
                manifest = (compatdata.parent.parent / f"appmanifest_{game.number}.acf").read_text(encoding="utf-8", errors="replace")
            except OSError:
                manifest = ""
            noted = re.search(r'"LastPlayed"\s+"(\d{1,12})"', manifest)
            found.append(float(noted[1]) if noted else 0.0)
    return max(found)


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0
