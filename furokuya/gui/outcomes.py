"""Dialogs for game actions that were refused, or that kept some of the user's files.

The helpers take the app as an argument, like the ones in ``action_state``. They
use the in-window dialogs, so a controller and touch can answer them.
"""

import logging
from typing import Any, Callable, Dict, List, Optional

from .. import install_folder
from ..ipc_service import (
    BACKUP_CHOICE_ERROR_CODE,
    FOLDER_REFUSED_ERROR_CODE,
    FOLDER_UNCONFIRMED_ERROR_CODE,
    GAME_RUNNING_ERROR_CODE,
    NOT_A_STEAM_GAME_ERROR_CODE,
    NOT_ENOUGH_SPACE_ERROR_CODE,
    STEAM_UPDATE_UNFINISHED_ERROR_CODE,
    STEAM_UPDATING_ERROR_CODE,
)
from . import backup_question, closing, dialogs, jobs
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_WARNING

logger = logging.getLogger(__name__)

_TITLES = {
    GAME_RUNNING_ERROR_CODE: "Close the game first",
    FOLDER_REFUSED_ERROR_CODE: "This folder is shared",
    NOT_A_STEAM_GAME_ERROR_CODE: "Not a Steam game",
    NOT_ENOUGH_SPACE_ERROR_CODE: "Not enough free space",
    STEAM_UPDATING_ERROR_CODE: "Steam is busy with this game",
    STEAM_UPDATE_UNFINISHED_ERROR_CODE: "Steam has not finished this game",
}


def handle_refusal(app: Any, result: Dict[str, Any], name: str, retry: Callable[..., None]) -> bool:
    """Worker thread: show a refusal the user can do something about.

    Returns False when ``result`` is not one. Nothing was changed and the job is
    over, so ``retry`` may start it again after the user confirmed the folder or
    said whether to save a backup, or
    with the parameters of ``actions`` after they chose to try anyway.
    """
    code = result.get("error_code")
    if code not in (FOLDER_UNCONFIRMED_ERROR_CODE, BACKUP_CHOICE_ERROR_CODE) and code not in _TITLES:
        return False
    jobs.release(app)
    app.run_on_main_thread(lambda: _show_refusal(app, result, name, retry))
    return True


def _show_refusal(app: Any, result: Dict[str, Any], name: str, retry: Callable[..., None]) -> None:
    jobs.over(app)  # the answer may start it again
    closing.keep_open(app)
    app._stop_progress()
    code = result.get("error_code")
    if code == FOLDER_UNCONFIRMED_ERROR_CODE:
        _ask_folder(app, str(result.get("folder") or ""), name, retry)
        return
    if code == BACKUP_CHOICE_ERROR_CODE:
        backup_question.ask(app, result, name, retry)
        return
    app.lbl_status.configure(text=f"{name}: nothing was changed.", text_color=COLOR_WARNING)
    title = _TITLES[str(code)]
    error = "\n\n".join([str(result.get("error") or ""), *_notes(result)])
    actions = result.get("actions")
    if not actions:
        dialogs.notify(app, title, error, level="warning")
        return
    confirmed = {name: value for name, value in actions[0]["params"].items() if name != "app_id"}
    dialogs.confirm(
        app,
        title,
        f"{error}\n\n{actions[0]['confirm']}",
        lambda yes: retry(**confirmed) if yes else None,
        yes_text=actions[0]["label"],
    )


def _ask_folder(app: Any, folder: str, name: str, retry: Callable[[], None]) -> None:
    app.lbl_status.configure(text=f"Is this the folder of {name}?", text_color=COLOR_WARNING)

    def _answer(confirmed: bool) -> None:
        if not confirmed:
            app.lbl_status.configure(
                text=f"{name}: folder not confirmed, nothing was changed.", text_color=COLOR_WARNING
            )
            return
        if not install_folder.remember_confirmed(app.config_manager, folder):
            logger.warning("The confirmed game folder could not be saved; Furokuya will ask again after a restart")
        retry()

    dialogs.confirm(
        app,
        "Is this the game's folder?",
        f"{folder}\n\n"
        f"A backup copies this whole folder, and a patch or restore can change everything in it. "
        f"Continue only if it holds nothing but '{name}'. Furokuya asks this once for each folder.",
        _answer,
        yes_text="Only this game",
    )


def _notes(result: Dict[str, Any]) -> List[str]:
    return [str(note) for note in result.get("notes") or []]


def show_notes(app: Any, result: Dict[str, Any]) -> None:
    """Worker thread: tell the user what else happened, such as which of their files were moved, and where to."""
    text = "\n\n".join(_notes(result))
    if text:
        app.run_on_main_thread(lambda: dialogs.notify(app, "Please note", text))


def tell(app: Any, show: Optional[Callable[[], None]], title: str, text: str, *, worked: bool) -> None:
    """Main thread: the result of something started on a page the user may have closed since.

    ``show`` shows it there, and is None when the page is gone. The status line of the main window always says it too.
    Without the page a failure also gets a dialog, called ``title``.
    """
    color = COLOR_SUCCESS if worked else COLOR_ERROR
    app.lbl_status.configure(text=f"{'✅' if worked else '❌'} {text}", text_color=color)
    if show is not None:
        show()
    elif not worked:
        dialogs.notify(app, title, text, level="error")
