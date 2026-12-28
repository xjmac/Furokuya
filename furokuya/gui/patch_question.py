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
from . import closing
from .action_state import SCAN_BUSY_MESSAGE, game_action_blocked, show_busy
from .theme import COLOR_SUCCESS, COLOR_WARNING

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


def ask_lines(question: PatchQuestion) -> Tuple[str, str]:
    """What the page says about an open question: which patch, and why Furokuya does not know."""
    name, others = question["name"], len(question["candidates"]) - 1
    if later_volume(name)[1]:
        return (
            f"{name} may be for this game.",
            "It may also be a piece of a split archive whose first piece is missing.",
        )
    if question.get("one_of"):
        return (
            f"{name} is one of {question['one_of']} patches for this game and its add-ons.",
            "Furokuya uses one of them. Choose which.",
        )
    if not others:
        return f"{name} may be for this game.", "The part number in its name is not in the title of the game."
    more = "one more" if others == 1 else f"{others} more"
    return f"{name} fits this game and {more}.", "Choose once, and Furokuya remembers it."


def _so_far(question: PatchQuestion) -> str:
    """What the user chose before."""
    if question["answer"] is None:
        return "You can change this later on the game's page."
    chosen = next((name for name, app_id in _game_names(question) if app_id == question["answer"]), "")
    return f"Now it is for {chosen}." if chosen else "Now Furokuya does not use it for this game."


def options(question: PatchQuestion) -> List[Tuple[str, str]]:
    """The games and what stands for none of them, each with its answer."""
    games = _game_names(question)
    return games + [(NONE_OF_THESE if len(games) > 1 else NOT_THIS_GAME, "")]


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
    """Show the question on the open game page. The answer is stored and used at once."""
    page = app._game_page
    if page is None or game_action_blocked(app):
        return
    if app._scan_running:
        show_busy(app, SCAN_BUSY_MESSAGE)
        return
    page.choose_by_cover(
        "Which game is this patch for?",
        (question["name"], _so_far(question)),
        options(question),
        page.app_id if question["answer"] is None else question["answer"],
        lambda choice: _store(app, question, choice),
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
                "Your choice counts until Furokuya closes, but it could not be saved. "
                "See ~/.local/share/furokuya/furokuya.log for the reason."
            )

            def _show() -> None:
                app._pending_success_message = (message, COLOR_SUCCESS if saved else COLOR_WARNING)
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
    threading.Thread(target=_worker, name="FurokuyaPatchChoice", daemon=True).start()
