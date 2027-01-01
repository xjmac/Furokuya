"""Follows which games run, so that "Play" says "Stop" for as long as one does, and ends a game.

It does not matter who started the game: Steam tells each one its number (``started_games``).
"""

from __future__ import annotations

import logging
import threading
from typing import Any, FrozenSet, List, NamedTuple, Tuple

from .. import started_games
from ..steam_play import steam_game_id
from ..types import LibraryGame
from . import dialogs, jobs, save_jobs
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_TEXT_MUTED, STRIP_READY

logger = logging.getLogger(__name__)

LOOK_MS = 2_000
AWAY_MS = 5_000  # while the user is in another window, most likely the game

# How a running game looks, in the library and on its page
COLORS = STRIP_READY
RUNNING, STOPPING = "Running", "Stopping"
LINES = ("The game is open.", "Save in the game before you stop it.")
STOPPING_LINES = ("Furokuya ends the game.", "This can take a few seconds.")


class Playing(NamedTuple):
    """The games that run and those Furokuya is ending, by the number Steam has for them."""

    games: FrozenSet[str] = frozenset()
    stopping: FrozenSet[str] = frozenset()


def runs(app: Any, app_id: str, game_data: LibraryGame) -> bool:
    return steam_game_id(app_id, game_data) in app.playing.games


def stops(app: Any, app_id: str, game_data: LibraryGame) -> bool:
    """Whether Furokuya is ending it right now."""
    return steam_game_id(app_id, game_data) in app.playing.stopping


def says(app: Any, app_id: str, game_data: LibraryGame) -> Tuple[str, Tuple[str, str]]:
    """The word and the lines for a game that runs."""
    return (STOPPING, STOPPING_LINES) if stops(app, app_id, game_data) else (RUNNING, LINES)


def start(app: Any) -> None:
    """Look again and again. Only the real start calls this. A window opened for a test does not."""

    app._follows_games = True

    def _tick() -> None:
        look(app)
        app.after(LOOK_MS if app._input.app_focused else AWAY_MS, _tick)

    _tick()


def look_now(app: Any) -> None:
    """Don't wait for the next look."""
    if app._follows_games:
        look(app)


def look(app: Any) -> None:
    """Main thread: see on a worker which games run."""
    if app._looking_for_games or jobs.closing(app):
        return
    app._looking_for_games = True

    def _look() -> None:
        found = app.playing.games
        try:
            found = started_games.running()
        except Exception:
            logger.warning("Could not see which games run", exc_info=True)
        app.run_on_main_thread(_looked, found)

    def _looked(found: FrozenSet[str]) -> None:
        app._looking_for_games = False
        _now(app, app.playing._replace(games=found))
        app._games_looked_at = True

    threading.Thread(target=_look, name="FurokuyaPlaying", daemon=True).start()


def _now(app: Any, playing: Playing) -> None:
    if playing == app.playing:
        return
    before, app.playing = app.playing.games, playing
    save_jobs.note_playing(app, before, playing.games)
    app.library.note_playing()
    if app._game_page is not None:
        app._game_page.note_playing()


def stop(app: Any, app_id: str, game_data: LibraryGame) -> None:
    """End the game. The user said yes: what is not saved in it is lost."""
    game_id, name = steam_game_id(app_id, game_data), game_data.get("name", "the game")
    if game_id in app.playing.stopping:
        return
    app.lbl_status.configure(text=f"Stopping {name}…", text_color=COLOR_TEXT_MUTED)
    _now(app, app.playing._replace(stopping=app.playing.stopping | {game_id}))

    def _stop() -> None:
        problem = ""
        left: List[str] = []
        try:
            left = started_games.stop(game_id)
        except Exception as exc:
            logger.error("The game could not be stopped: %s", exc, exc_info=True)
            problem = str(exc) or "Something went wrong."
        if left:
            problem = f"These programs of the game are still open: {', '.join(left)}. Try again, or restart the device."
        app.run_on_main_thread(_stopped, problem)

    def _stopped(problem: str) -> None:
        games, stopping = app.playing
        _now(app, Playing(games if problem else games - {game_id}, stopping - {game_id}))
        if problem:
            app.lbl_status.configure(text=problem, text_color=COLOR_ERROR)
            dialogs.notify(app, f"{name} was not stopped", problem, level="error")
        elif not jobs.busy(app):  # the footer is about something else by now
            app.lbl_status.configure(text=f"{name} was stopped.", text_color=COLOR_SUCCESS)

    threading.Thread(target=_stop, name="FurokuyaStop", daemon=True).start()
