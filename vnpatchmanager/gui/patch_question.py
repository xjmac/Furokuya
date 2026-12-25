"""Asks which game a patch is for, when its name fits several.

The helpers take the app as an argument, like the ones in ``outcomes``.
"""

import logging
import threading
from collections import Counter
from typing import Any, Container, List, Optional, Tuple

from ..archive_types import later_volume
from ..scan_status import ScanStatus
from ..types import PatchQuestion
from . import closing, dialogs
from .action_state import SCAN_BUSY_MESSAGE, game_action_blocked, show_busy
from .theme import COLOR_STATUS_PATCHED, COLOR_STATUS_READY

logger = logging.getLogger(__name__)

NONE_OF_THESE = "None of these games"
NOT_THIS_GAME = "Not for this game"


def _game_names(question: PatchQuestion) -> List[Tuple[str, str]]:
    """``(name, app id)`` of the games, with the id in the name where two have the same."""
    count = Counter(candidate["name"] for candidate in question["candidates"])
    return [
        (c["name"] if count[c["name"]] == 1 else f"{c['name']} (App {c['app_id']})", c["app_id"])
        for c in question["candidates"]
    ]


def describe(question: PatchQuestion) -> str:
    """The line on the game page."""
    names = _game_names(question)
    if question["answer"]:
        chosen = next(name for name, app_id in names if app_id == question["answer"])
        return f"You chose {chosen} for the patch {question['name']}."
    if question["answer"] == "":
        return f"You said that the patch {question['name']} is not for this game."
    if later_volume(question["name"])[1]:
        return (
            f"The patch {question['name']} may be for {' or '.join(name for name, _id in names)}. "
            "It may also be a piece of a split archive whose first piece is missing."
        )
    if len(names) == 1:
        return f"The patch {question['name']} may be for this game, but the part number in its name is not in the title."
    return f"The patch {question['name']} may be for this game. It fits " + " and ".join(name for name, _id in names) + "."


def scan_note(repo: Any, games: Optional[Container[str]] = None) -> str:
    """What the user should know about the last scan of the patch folder, in one line, or "".

    ``games`` are the app ids in the library list: only those have a page to answer a question on.
    """
    status = getattr(repo, "scan_status", None)
    if not isinstance(status, ScanStatus):
        return ""
    if status.failed:
        kept = " The patches found before are still shown." if repo.available_patches else ""
        return status.message + kept
    if status.warnings:
        more = len(status.warnings) - 1
        return status.warnings[0] + (f" ({more} more in the log.)" if more else "")
    if status.message:
        return status.message
    open_questions = [
        question
        for question in repo.questions
        if question["answer"] is None
        and (games is None or any(candidate["app_id"] in games for candidate in question["candidates"]))
    ]
    if open_questions:
        count = len(open_questions)
        which = "1 patch" if count == 1 else f"{count} patches"
        if any(len(question["candidates"]) == 1 for question in open_questions):
            # A piece of a split archive, or a part number that the title does not have.
            return f"{which} may be for a game in your list. Open the game to answer."
        return f"{which} {'fits' if count == 1 else 'fit'} more than one game. Open the game to choose."
    return ""


def ask(app: Any, question: PatchQuestion) -> None:
    """Show the question. The answer is stored and used at once."""
    if game_action_blocked(app):
        return
    if app._scan_running:
        show_busy(app, SCAN_BUSY_MESSAGE)
        return
    options: List[Tuple[str, Optional[str]]] = list(_game_names(question))
    none = NONE_OF_THESE if len(options) > 1 else NOT_THIS_GAME
    options += [(none, ""), ("Cancel", None)]
    current = next((i for i, (_name, value) in enumerate(options) if value == question["answer"]), 0)
    dialogs.choose(
        app,
        "Which game is this patch for?",
        f"{question['name']}\n\nVNPM remembers your answer. You can change it on the game's page.",
        options,
        lambda choice: _store(app, question, choice),
        focus_index=current if question["answer"] is not None else 0,
        stacked=True,
    )


def _store(app: Any, question: PatchQuestion, choice: Optional[str]) -> None:
    if choice is None or game_action_blocked(app):
        return
    if app._scan_running:
        show_busy(app, SCAN_BUSY_MESSAGE)
        return
    games = app._all_supported_games
    done = closing.start_side_job(app, f"Saving your choice for {question['name']}…")
    asked = {candidate["app_id"] for candidate in question["candidates"]}

    def _worker() -> None:
        try:
            saved = app.repo.choose_patch_game(question["patch"], choice)
            updated = {key: app._compute_status_info(str(key), games[key]) for key in games if str(key) in asked}
            message = "Your choice is saved." if saved else (
                "Your choice counts until VNPM closes, but it could not be saved. "
                "See ~/.local/share/vnpm/vnpm.log for the reason."
            )

            def _show() -> None:
                app._pending_success_message = (message, COLOR_STATUS_PATCHED if saved else COLOR_STATUS_READY)
                app._apply_status_refresh(games, updated, generation)

            app.run_on_main_thread(_show)
        except Exception as exc:
            logger.warning("The answer for the patch %s was not used: %s", question["name"], exc)
            text = str(exc)
            app.run_on_main_thread(lambda: closing.keep_open(app))
            app.run_on_main_thread(lambda: show_busy(app, text))
        finally:
            app.run_on_main_thread(lambda: app._scan_worker_done(generation))
            done()

    generation = app._begin_scan()
    threading.Thread(target=_worker, name="VNPMPatchChoice", daemon=True).start()
