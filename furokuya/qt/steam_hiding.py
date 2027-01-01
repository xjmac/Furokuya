"""Hides a game in Steam's own library, and shows it there again, from the page of that game.

Not to be confused with ``hidden_games``, which is about Furokuya's library. Steam can be told only over its debugging
connection, so that is offered first. Without a Steam that answers, the wish waits (``NonSteamManager.settle_hiding``).
"""

import logging
import threading
from typing import Any, Callable, Optional

from .. import steam_connection, steam_guard
from ..exceptions import SteamLiveError
from ..types import LibraryGame
from . import connection_question, dialogs, jobs, links
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_TEXT_MUTED

logger = logging.getLogger(__name__)

NAME = "steam hiding"  # of the button for both
HIDE, SHOW = "Hide in Steam", "Show in Steam"
TITLE = "Turn on the Steam debugger?"
_QUESTION = (
    "Furokuya can hide games in your Steam library only through the Steam debugger. "
    "It also gives other programs on this device access to the Steam debugger.\n\n"
    "Steam has to be restarted once to set it up. You can change this any time in Settings."
)


def steam_id(app_id: str, game_data: LibraryGame) -> int:
    """The id Steam knows the game by: that of its shortcut, when it is not from Steam."""
    return int(game_data.get("shortcut_app_id") or app_id)


def is_hidden(app: Any, app_id: str, game_data: LibraryGame) -> bool:
    """As far as Furokuya knows without asking Steam."""
    manager = getattr(app, "config_manager", None)
    return manager is not None and manager.hidden_in_steam(steam_id(app_id, game_data)) is True


def with_debugger(app: Any, go: Callable[[], None]) -> None:
    """Run ``go`` when the Steam debugger is on, or was turned on now. Else nothing happens."""
    root = app.non_steam_manager.steam_root
    if root is None or steam_connection.is_on(root):
        go()
        return

    def answered(yes: Optional[bool]) -> None:
        if yes is None:  # the question waits below the link
            ask()
            links.open_link(app, connection_question.GUIDE)
        elif yes:
            app._save_settings({connection_question.ASKED_KEY: True})
            problem = app.steam_connection.switch(True)
            if problem:
                dialogs.notify(app, "Could not turn it on", problem, level="error")
            else:
                go()

    def ask() -> None:
        dialogs.choose(
            app, TITLE, _QUESTION, [("Not now", False), ("Open the guide", None), ("Turn on", True)], answered,
            cancel_value=False,
        )

    ask()


def change(app: Any, app_id: str, game_data: LibraryGame) -> None:
    """The opposite of what is now."""
    hide = not is_hidden(app, app_id, game_data)
    if hide:
        with_debugger(app, lambda: _change(app, app_id, game_data, True))
    else:
        _change(app, app_id, game_data, False)


def _change(app: Any, app_id: str, game_data: LibraryGame, hide: bool) -> None:
    if getattr(app, "_hiding_in_steam", False):
        return
    app._hiding_in_steam = True
    name, manager = str(game_data.get("name") or app_id), app.non_steam_manager
    game = steam_id(app_id, game_data)
    app.lbl_status.configure(text=f"{'Hiding' if hide else 'Showing'} {name} in Steam…", text_color=COLOR_TEXT_MUTED)

    def done(text: str, color: str) -> None:
        app._hiding_in_steam = False
        page = app._game_page
        if page is not None and app._selected_app_id == app_id:
            page.show_steam_hiding(hide if color == COLOR_SUCCESS else not hide)
        app.lbl_status.configure(text=text, text_color=color)

    tell = jobs.on_main_thread(app, done)

    def work() -> None:
        try:
            if manager.hide_in_steam(game, hide):
                tell(f"{name} is {'hidden in Steam' if hide else 'back in your Steam library'}.", COLOR_SUCCESS)
                return
            runs = steam_guard.is_steam_running(steam_root=manager.steam_root)
            when = "after you restart Steam" if runs else "the next time Steam runs"
            what = "hidden in Steam" if hide else "back in your Steam library"
            tell(f"{name} will be {what} {when}, while Furokuya is open.", COLOR_SUCCESS)
        except SteamLiveError as exc:
            logger.warning("Steam did not %s %s: %s", "hide" if hide else "show", game, exc)
            tell(f"Steam did not {'hide' if hide else 'show'} {name}, so nothing was changed.", COLOR_ERROR)
        except Exception as exc:
            logger.error("Could not change whether Steam hides %s: %s", game, exc, exc_info=True)
            tell(f"Nothing was changed: {exc}", COLOR_ERROR)

    threading.Thread(target=work, name="FurokuyaSteamHiding", daemon=True).start()
