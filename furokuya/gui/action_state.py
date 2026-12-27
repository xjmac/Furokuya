"""Busy feedback and result checks shared by the game actions.

The helpers take the app as an argument and read its flags with ``getattr`` so
they also work on the small stand-in objects the tests use.
"""

from typing import Any, Dict

from ..patch_execution import STEAM_VALIDATE_STARTED_MESSAGE
from . import jobs
from .theme import COLOR_WARNING

BUSY_MESSAGE = "Another job is still running. Try again when it finishes."
RESCAN_BUSY_MESSAGE = "Updating the library after the last change. Try again in a moment."
SCAN_BUSY_MESSAGE = "Furokuya is still scanning. Try again when that has finished."
LAUNCHING_MESSAGE = "The game is already being started."
SCAN_QUEUED_MESSAGE = "Scan queued. It starts when the running one has finished."
WAITING_FOR_STEAM_MESSAGE = "Furokuya is waiting for Steam to exit. Try again when that has finished."


def show_busy(app: Any, message: str) -> None:
    """Say in the footer why a press did nothing."""
    label = getattr(app, "lbl_status", None)
    if label is None:
        return
    try:
        label.configure(text=message, text_color=COLOR_WARNING)
    except Exception:
        pass


def game_action_blocked(app: Any) -> bool:
    """True while a job, the rescan after it, or a wait for Steam to exit is running, or Furokuya is about to close.

    The footer then says why the press was refused instead of ignoring it.
    """
    if jobs.closing(app):
        show_busy(app, jobs.CLOSING_MESSAGE)
        return True
    if jobs.busy(app):
        show_busy(app, BUSY_MESSAGE)
        return True
    if getattr(app, "_rescan_pending", False):
        show_busy(app, RESCAN_BUSY_MESSAGE)
        return True
    if getattr(app, "_steam_gate_busy", False):
        # "Exit Steam and apply" is asking or waiting for Steam to close.
        show_busy(app, WAITING_FOR_STEAM_MESSAGE)
        return True
    return False


def steam_validate_started(result: Dict[str, Any]) -> bool:
    """True when a Steam restore got as far as starting Steam validation."""
    logs = result.get("logs") or []
    return any(str(line).strip() == STEAM_VALIDATE_STARTED_MESSAGE for line in logs)
