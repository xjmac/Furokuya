"""Dialogs for game actions that were refused, or that kept some of the user's files.

The helpers take the app as an argument, like the ones in ``action_state``. They
use the in-window dialogs, so a controller and touch can answer them.
"""

import logging
from typing import Any, Callable, Dict

from .. import install_folder
from ..ipc_service import (
    FOLDER_REFUSED_ERROR_CODE,
    FOLDER_UNCONFIRMED_ERROR_CODE,
    GAME_RUNNING_ERROR_CODE,
)
from . import closing, dialogs, jobs
from .theme import COLOR_STATUS_READY

logger = logging.getLogger(__name__)

_TITLES = {
    GAME_RUNNING_ERROR_CODE: "Close the game first",
    FOLDER_REFUSED_ERROR_CODE: "This folder is shared",
}


def handle_refusal(app: Any, result: Dict[str, Any], name: str, retry: Callable[[], None]) -> bool:
    """Worker thread: show a refusal the user can do something about.

    Returns False when ``result`` is not one. Nothing was changed and the job is
    over, so ``retry`` may start it again after the user confirmed the folder.
    """
    code = result.get("error_code")
    if code != FOLDER_UNCONFIRMED_ERROR_CODE and code not in _TITLES:
        return False
    jobs.release(app)
    app.run_on_main_thread(lambda: _show_refusal(app, result, name, retry))
    return True


def _show_refusal(app: Any, result: Dict[str, Any], name: str, retry: Callable[[], None]) -> None:
    jobs.over(app)  # the answer may start it again
    closing.keep_open(app)
    app._stop_progress()
    code = result.get("error_code")
    if code == FOLDER_UNCONFIRMED_ERROR_CODE:
        _ask_folder(app, str(result.get("folder") or ""), name, retry)
        return
    app.lbl_status.configure(text=f"{name}: nothing was changed.", text_color=COLOR_STATUS_READY)
    dialogs.notify(app, _TITLES[str(code)], str(result.get("error") or ""), level="warning")


def _ask_folder(app: Any, folder: str, name: str, retry: Callable[[], None]) -> None:
    app.lbl_status.configure(text=f"Is this the folder of {name}?", text_color=COLOR_STATUS_READY)

    def _answer(confirmed: bool) -> None:
        if not confirmed:
            app.lbl_status.configure(
                text=f"{name}: folder not confirmed, nothing was changed.", text_color=COLOR_STATUS_READY
            )
            return
        if not install_folder.remember_confirmed(app.config_manager, folder):
            logger.warning("The confirmed game folder could not be saved; VNPM will ask again after a restart")
        retry()

    dialogs.confirm(
        app,
        "Is this the game's folder?",
        f"{folder}\n\n"
        f"VNPM backs up this whole folder, and a patch or restore changes everything in it. "
        f"Continue only if it holds nothing but '{name}'. VNPM asks this once for each folder.",
        _answer,
        yes_text="Only this game",
    )


def show_notes(app: Any, result: Dict[str, Any]) -> None:
    """Worker thread: tell the user which of their files were moved, and where to."""
    notes = result.get("notes")
    if notes:
        text = "\n\n".join(str(note) for note in notes)
        app.run_on_main_thread(lambda: dialogs.notify(app, "Some files were moved", text))
