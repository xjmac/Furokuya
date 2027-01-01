"""Has a game that is not from Steam start with another file, when the one it was added with was the wrong one."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from .. import steam_guard
from ..exceptions import SteamLiveError
from ..types import LibraryGame
from . import closing, connection_question, dialogs, jobs
from .action_state import game_action_blocked
from .add_page import EXECUTABLE_PATTERNS
from .column_page import ColumnPage
from .file_picker import Ask, pick_path
from .steam_gate import finish_steam_change, gate_steam_write, steam_can_change, write_in_order
from .theme import COLOR_ERROR, COLOR_SUCCESS

logger = logging.getLogger(__name__)

QUESTION = Ask("Which file starts the game?", "Its artwork, Proton version and saves stay.", files=EXECUTABLE_PATTERNS)


def change(page: ColumnPage, app_id: str, game_data: LibraryGame) -> None:
    """Ask on top of ``page``, which closes once there is something to change."""
    def picked(chosen: Any) -> None:
        if chosen and not page.closed:
            _chosen(page, app_id, game_data, Path(chosen))

    now = str(game_data.get("exe_path") or "")
    pick_path(page.app, QUESTION, picked, initial=Path(now).parent if now else None, over=page)


def _chosen(page: ColumnPage, app_id: str, game_data: LibraryGame, exe: Path) -> None:
    app, name = page.app, str(game_data.get("name") or app_id)
    shortcut_id, before = int(game_data.get("shortcut_app_id") or app_id), str(game_data.get("exe_path") or "")
    if game_action_blocked(app):
        return
    if str(exe) == before:
        page.close()
        try:
            steam_guard.drop_pending_exe(shortcut_id)
        except OSError as exc:
            app.lbl_status.configure(text=str(exc), text_color=COLOR_ERROR)
        else:
            app.lbl_status.configure(text=f"{name} starts with {exe.name}, as before.", text_color=COLOR_SUCCESS)
        return

    def begin(agreed: bool = True) -> None:
        if agreed and not page.closed:
            page.close()
            _begin(app, name, shortcut_id, before, exe)

    if _leaves_patched_folder(game_data, before, exe):
        dialogs.confirm(
            app, "This file is in another folder",
            f"Furokuya looks for a game's patch and its backup in the folder of the file that starts it. This game was patched in "
            f"{Path(before).parent.name}, and {exe.name} is in {exe.parent.name}. After the change, Furokuya no longer sees that "
            "patch and cannot restore the backup.\n\nYou can change back later.",
            begin, yes_text="Change anyway",
        )
    else:
        begin()


def _leaves_patched_folder(game_data: LibraryGame, before: str, exe: Path) -> bool:
    status: Any = game_data.get("status_info") or {}
    patched = status.get("has_clean_backup") or (status.get("is_patched") and not status.get("no_patch_needed"))
    return bool(patched) and os.path.realpath(Path(before).parent) != os.path.realpath(exe.parent)


def _begin(app: Any, name: str, shortcut_id: int, before: str, exe: Path) -> None:
    manager, action = app.non_steam_manager, "Changing the file that starts the game"
    update = {
        "kind": steam_guard.KIND_EXE, "appid_32": shortcut_id, "app_name": name, "exe_path": before, "new_exe": str(exe),
    }

    def live() -> None:
        """Steam runs: it changes its shortcut itself, and nothing has to be closed."""
        done, not_live = jobs.on_main_thread(app, changed), jobs.on_main_thread(app, gate)
        try:
            manager.change_exe_in_running_steam(shortcut_id, exe, before)
            steam_guard.drop_replaced(update)
        except SteamLiveError as exc:
            logger.info("The running Steam did not change the program of %s: %s", shortcut_id, exc)
            not_live(str(exc))
        except Exception as exc:
            logger.error("Could not change the program of %s: %s", shortcut_id, exc, exc_info=True)
            done(str(exc))
        else:
            done("")

    def closed() -> None:
        done, problem = jobs.on_main_thread(app, changed), ""

        def write() -> bool:
            nonlocal problem
            success, message = manager.change_exe(shortcut_id, exe, before)
            problem = "" if success else message
            return bool(success)

        try:
            write_in_order(app, update, write)
        except Exception as exc:
            logger.error("Could not change the program of %s: %s", shortcut_id, exc, exc_info=True)
            problem = str(exc)
        done(problem)

    def start(work: Any = closed) -> None:
        if not game_action_blocked(app):
            jobs.announce(app, f"Changing the file that starts '{name}'…")
            app._start_mutation(work)

    def gate(why: str) -> None:
        app._stop_progress()
        jobs.over(app)
        gate_steam_write(app, update, start, action=action, why=why)

    def changed(problem: str) -> None:
        app._stop_progress()
        if problem:
            closing.keep_open(app)
            app.lbl_status.configure(text=f"❌ The file was not changed: {problem}", text_color=COLOR_ERROR)
            dialogs.notify(app, "Could not change the file", problem, level="error")
        else:
            message = f"✅ {name} starts with {exe.name} from now on."
            app.lbl_status.configure(text=message, text_color=COLOR_SUCCESS)
            jobs.expect_rescan(app, (message, COLOR_SUCCESS))
            app.refresh_data()
        finish_steam_change(app)

    def go() -> None:
        if steam_can_change(manager.steam_root, update):
            start(live)
        else:
            gate_steam_write(app, update, start, action=action)

    connection_question.before_change(app, go)
