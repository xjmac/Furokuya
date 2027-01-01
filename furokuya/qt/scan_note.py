"""The one line under the library after a scan of the patch folder."""

from __future__ import annotations

from typing import Any, Container, Optional

from ..scan_status import ScanStatus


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
