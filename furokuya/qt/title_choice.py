"""Gives a game that is not from Steam another title, in Steam and so in the library, on the page of that game."""

import functools
import logging
from pathlib import Path
from typing import Any

from .. import steam_guard
from ..exceptions import SteamLiveError
from ..novel_search import usable
from ..titles import plain_names
from ..types import LibraryGame
from . import closing, connection_question, dialogs, jobs
from .action_state import game_action_blocked
from .steam_adding import new_shortcut
from .steam_gate import finish_steam_change, gate_steam_write, steam_can_change, write_in_order
from .theme import COLOR_ERROR, COLOR_SUCCESS
from .title_page import TitlePage, ask_vndb

logger = logging.getLogger(__name__)


def change(app: Any, app_id: str, game_data: LibraryGame) -> None:
    novel = usable(game_data.get("vndb"))
    TitlePage(
        app, str(game_data.get("name") or ""), plain_names(novel or {}), lambda title: _chosen(app, app_id, game_data, title),
        ask=functools.partial(ask_vndb, app.vndb_scanner, novel["vn_id"]) if novel else None,
    )


def _chosen(app: Any, app_id: str, game_data: LibraryGame, title: str) -> None:
    if title == game_data.get("name") or game_action_blocked(app):
        return
    shortcut_id, manager = int(game_data.get("shortcut_app_id") or app_id), app.non_steam_manager
    # The novel may have been found by the old title, so it is kept with the game now.
    novel = usable(app.config_manager.chosen_novels().get(str(shortcut_id))) or usable(game_data.get("vndb"))
    try:
        other = steam_guard.pending_exe(shortcut_id)  # by the time a title that waits too is set, this starts the game
    except OSError:
        other = None
    update = new_shortcut(Path(other or str(game_data.get("exe_path") or "")), title, novel)

    def live() -> None:
        """Steam runs: it changes the title itself, and nothing has to be closed."""
        done, not_live = jobs.on_main_thread(app, changed), jobs.on_main_thread(app, gate)
        try:
            manager.rename_in_running_steam(shortcut_id, title)
            steam_guard.drop_replaced(update)
            if novel is not None:
                app.config_manager.note_chosen_novel(shortcut_id, novel)
        except SteamLiveError as exc:
            logger.info("The running Steam did not rename %s: %s", shortcut_id, exc)
            not_live(str(exc))
        except Exception as exc:
            logger.error("Could not rename %s: %s", shortcut_id, exc, exc_info=True)
            done(str(exc))
        else:
            done("")

    def closed() -> None:
        done, problem = jobs.on_main_thread(app, changed), ""

        def write() -> bool:
            nonlocal problem
            success, message, _ = manager.register_non_steam_game(
                game_path=Path(update["game_path"]), app_name=title, novel=novel
            )
            problem = "" if success else message
            return success

        try:
            write_in_order(app, update, write)
        except Exception as exc:
            logger.error("Could not rename %s: %s", shortcut_id, exc, exc_info=True)
            problem = str(exc)
        done(problem)

    def start(work: Any = closed) -> None:
        if not game_action_blocked(app):
            jobs.announce(app, f"Changing the title to '{title}'…")
            app._start_mutation(work)

    def gate(why: str) -> None:
        app._stop_progress()
        jobs.over(app)
        gate_steam_write(app, update, start, action="Changing the title", why=why)

    def changed(problem: str) -> None:
        app._stop_progress()
        if problem:
            closing.keep_open(app)
            app.lbl_status.configure(text=f"❌ The title was not changed: {problem}", text_color=COLOR_ERROR)
            dialogs.notify(app, "Could not change the title", problem, level="error")
        else:
            message = f"✅ The title is “{title}” now."
            app.lbl_status.configure(text=message, text_color=COLOR_SUCCESS)
            jobs.expect_rescan(app, (message, COLOR_SUCCESS))
            app.refresh_data()
        finish_steam_change(app)

    def go() -> None:
        if steam_can_change(manager.steam_root, update):
            start(live)
        else:
            gate_steam_write(app, update, start, action="Changing the title")

    connection_question.before_change(app, go)
