"""Puts Microsoft's video files into the Proton folder of a game or takes them out, as a job of the window."""

from __future__ import annotations

import functools
import logging
from dataclasses import dataclass
from typing import Any, Callable, Optional, Tuple

from .. import video_files
from ..exceptions import FurokuyaError
from ..steam_compat import Place
from . import closing, dialogs, jobs
from .action_state import game_action_blocked
from .fix_words import VIDEO_FILES
from .patch_run import Counted
from .steam_gate import CANCELLED, FAILED, WRITTEN_NOW
from .theme import COLOR_ERROR, COLOR_SUCCESS

logger = logging.getLogger(__name__)

_NOW = ("Copying the Proton folder", "Protontricks downloads and installs", "Looking for the files")


@dataclass
class VideoRun(Counted):
    """How far it is. ``step`` counts from 1, as in ``video_files.STEPS``."""

    name: str
    step: int = 1
    done: int = 0
    total: int = 0
    ended: bool = False

    word = "Installing"

    @property
    def steps(self) -> Tuple[Tuple[int, str], ...]:
        return tuple(enumerate(video_files.STEPS, 1))

    @property
    def step_text(self) -> str:
        return f"Step {self.step} of {len(self.steps)}"

    @property
    def now(self) -> str:
        return _NOW[self.step - 1]

    @property
    def count(self) -> str:
        return f"{self.done:,} of {self.total:,} files" if self.total else "This can take a few minutes"

    def in_one_line(self) -> str:
        return f"Installing {VIDEO_FILES} for {self.name}: step {self.step} of {len(self.steps)}."


class VideoJob:
    """One change for one game. ``after`` gets how it went, as ``steam_gate`` says it."""

    def __init__(self, app: Any, place: Place, name: str, after: Callable[[str], None]):
        self.app, self.place, self.name, self.after = app, place, name, after

    def install(self, on_step: Callable[[VideoRun], None]) -> Optional[VideoRun]:
        """``on_step`` is called on the main thread. None when something else runs."""
        run = VideoRun(self.name)
        place, shown = self.place, (0, "")

        def moved(step: int, done: int, total: int) -> None:
            run.step, run.done, run.total = step, done, total
            on_step(run)

        def tell(step: int, done: int, total: int) -> None:
            nonlocal shown
            now = step, f"{done * 100 // total}" if total else ""
            if now != shown:  # not for each of some thousand files
                shown = now
                self.app.run_on_main_thread(moved, step, done, total)

        def work() -> str:
            video_files.install(place.app_id, place.compatdata, place.library, tell)
            return f"{VIDEO_FILES} are installed for {self.name}."

        begun = self._run(f"Installing {VIDEO_FILES} for {self.name}…", work, "The video files were not installed")
        return run if begun else None

    def undo(self) -> None:
        def work() -> str:
            newer = video_files.undo(self.place.compatdata)
            came = f" {newer} newer {'file' if newer == 1 else 'files'} came along." if newer else ""
            return f"{VIDEO_FILES} are out of {self.name} again.{came}"

        self._run(f"Undoing {VIDEO_FILES} for {self.name}…", work, "The video files were not undone")

    def bring_back(self) -> None:
        def work() -> str:
            video_files.bring_back(self.place.compatdata)
            return f"{self.name} has {VIDEO_FILES} again."

        self._run(f"Bringing {VIDEO_FILES} back for {self.name}…", work, "The video files did not come back")

    def delete_kept(self) -> None:
        def work() -> str:
            video_files.delete_kept(self.place.compatdata)
            return f"The kept Proton folder of {self.name} is deleted."

        self._run("Deleting the kept Proton folder…", work, "The folder was not deleted")

    def _run(self, text: str, work: Callable[[], str], failed: str) -> bool:
        app = self.app
        if game_action_blocked(app):
            self.after(CANCELLED)
            return False
        jobs.announce(app, text)

        def task() -> None:
            done = jobs.on_main_thread(app, functools.partial(self._done, failed))
            try:
                done(work(), "")
            except FurokuyaError as exc:
                logger.warning("%s: %s", failed, exc)
                done("", str(exc))
            except Exception as exc:
                logger.error("%s: %s", failed, exc, exc_info=True)
                done("", str(exc) or type(exc).__name__)

        app._start_mutation(task)
        return True

    def _done(self, failed: str, text: str, problem: str) -> None:
        app = self.app
        app._stop_progress()
        if problem:
            closing.keep_open(app)
            self.after(FAILED)  # first, so that the message is above what that shows
            app.lbl_status.configure(text=f"❌ {failed}.", text_color=COLOR_ERROR)
            dialogs.notify(app, failed, problem, level="error")
        else:
            app.lbl_status.configure(text=f"✅ {text}", text_color=COLOR_SUCCESS)
            self.after(WRITTEN_NOW)
