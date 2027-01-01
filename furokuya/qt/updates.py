"""Updating Furokuya from Settings: what is known about a newer release, and the way to it."""

from __future__ import annotations

import functools
import logging
import threading
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

from .. import updater
from . import closing, dialogs, jobs, opening
from .action_state import game_action_blocked
from .theme import COLOR_SUCCESS

logger = logging.getLogger(__name__)

SECTION = "updates"  # of the page with the settings
_FIRST_LOOK_MS = 3000  # after the start, when the library is on its way
_DIALOG_POLL_MS = 200


def _paint(size: Tuple[int, int], version: str, file: Path) -> Tuple[int, int, int]:
    """The window during the update has neither Pillow nor Furokuya's fonts, so it gets its picture from here."""
    picture, bar = opening.closed_picture(size, version)
    picture.save(file, compress_level=1)
    return bar


def _place_of(app: Any) -> Tuple[Tuple[int, int], str]:
    """The size of the window, and that with its place as Tk writes it. Both count the dots of the screen."""
    window = app._window
    scale = window.devicePixelRatio()
    width, height, x, y = (round(part * scale) for part in (window.width(), window.height(), window.x(), window.y()))
    return (width, height), f"{width}x{height}+{x}+{y}"


class Updates:
    """Belongs to the main window. Everything here runs on the main thread, except what a worker is given."""

    def __init__(self, app: Any):
        self.app = app
        self.possible = updater.can_update()
        self.release: Optional[updater.Release] = None
        self.note = ""  # what the last look for an update found, when there is none
        self.problem = ""
        self.step = ""
        self._looking = False
        self._installation: Optional[updater.Installation] = None

    @property
    def installing(self) -> bool:
        return self._installation is not None

    def _changed(self) -> None:
        self.app.refresh_settings(SECTION)

    # -- at the start

    def start(self) -> None:
        if not self.possible:
            return
        self.app.after(300, self._tell_result)
        if self.app.config_manager.config.get("check_for_updates", True):
            self.app.after(_FIRST_LOOK_MS, functools.partial(self.look, asked=False))

    def _tell_result(self) -> None:
        """The first window after an update says how it went."""
        result = updater.take_result()
        if result is None:
            return
        log = updater.install_dir() / updater.LOG_NAME
        if not result.worked:
            dialogs.notify(
                self.app, "The update did not work",
                f"Furokuya {result.version} was not installed. {result.problems}\n\nYou can try again in Settings, under "
                f"Updates. The details are in {log}", level="error",
            )
        elif result.problems:
            dialogs.notify(
                self.app, f"Furokuya {result.version} is installed",
                f"Not everything worked:\n{result.problems}\n\nThe details are in {log}", level="warning",
            )
        else:
            said = (f"Furokuya {result.version} is installed.", COLOR_SUCCESS)
            jobs.library_status(self.app, *said)
            self.app._pending_success_message = said  # the first scan says it again at its end

    # -- looking for one

    def look(self, asked: bool = True) -> None:
        """Ask GitHub. Without ``asked`` a failure is only in the log: nobody waits for the answer."""
        if self._looking or self.installing:
            return
        self._looking = True
        self.note, self.problem = "Looking…", ""
        self._changed()

        def _found(release: Optional[updater.Release], problem: str) -> None:
            self._looking = False
            self.release = release
            self.note = "" if release or problem else "Up to date"
            self.problem = problem if asked else ""
            self._changed()
            self._show_notice()

        tell = jobs.on_main_thread(self.app, _found)

        def _ask() -> None:
            release, problem = None, ""
            try:
                release = updater.newer_release()
            except updater.UpdateError as exc:
                problem = str(exc)
            except Exception:
                logger.error("Looking for an update failed", exc_info=True)
                problem = "Looking for an update failed. See ~/.local/share/furokuya/furokuya.log"
            tell(release, problem)

        threading.Thread(target=_ask, name="FurokuyaUpdateCheck", daemon=True).start()

    def _show_notice(self) -> None:
        """The strip above the bottom bar, until the page about this version was opened once."""
        app, release = self.app, self.release
        page = app._settings_page
        if page is not None and page.section == SECTION:
            self.seen()
            return
        if release is None or app.config_manager.config.get("update_seen") == release.version:
            app.update_banner.hide()
        else:
            app.update_banner.say(
                f"Furokuya {release.version} is here. You can update without leaving the app.",
                ("Show update", functools.partial(app._open_settings, SECTION)),
            )

    def seen(self) -> None:
        """The page about updates is open."""
        if self.release is not None and self.app.config_manager.config.get("update_seen") != self.release.version:
            self.app.config_manager.update_and_save({"update_seen": self.release.version})
        self.app.update_banner.hide()

    # -- doing it

    def install(self) -> None:
        app, release = self.app, self.release
        if release is None or self.installing or game_action_blocked(app):
            return
        installation = self._installation = updater.Installation(release)
        self.problem, self.step = "", f"Downloading Furokuya {release.version}"
        jobs.announce(app, f"Updating to Furokuya {release.version}")
        self._changed()
        over = threading.Event()

        def _step(text: str) -> None:
            app.run_on_main_thread(self._moved_on, text)

        def _task() -> None:
            try:
                installation.prepare(_step)
            except updater.UpdateCancelled:
                app.run_on_main_thread(self._stopped, "")
            except Exception as exc:
                logger.error("The update failed: %s", exc, exc_info=not isinstance(exc, updater.UpdateError))
                app.run_on_main_thread(self._stopped, f"The update did not work, and nothing was changed. {exc}")
            else:
                app.run_on_main_thread(self._leave, installation, over.set)
                over.wait()  # the job goes on until the window closes, so nothing else can start

        app._start_mutation(_task)

    def _moved_on(self, text: str) -> None:
        if self.installing:
            self.step = text
            self._changed()

    def cancel(self) -> None:
        if self._installation is not None:
            self.step = "Cancelling…"
            self._installation.cancel()
            self._changed()

    def _stopped(self, problem: str) -> None:
        """Nothing was changed. ``problem`` is empty when the user stopped it."""
        app = self.app
        self._installation = None
        self.problem = problem
        closing.keep_open(app)
        app._stop_progress()
        app.lbl_status.configure(text="" if problem else "The update was cancelled.")
        self._changed()
        page = app._settings_page
        if problem and (page is None or page.section != SECTION):
            dialogs.notify(app, "The update did not work", problem, level="error")

    def _leave(self, installation: updater.Installation, over: Callable[[], None]) -> None:
        """The new version is complete: close this window for it. An open dialog is answered first."""
        app = self.app
        if installation.cancelled:
            installation.stop()
            self._stopped("")
            over()
            return
        if dialogs.open_dialogs(app) or jobs.side_jobs(app):
            app.after(_DIALOG_POLL_MS, functools.partial(self._leave, installation, over))
            return
        page = app._settings_page
        if page is not None:
            page.save_key()
        try:
            # A window the user has asked to close does not come back.
            size, geometry = _place_of(app)
            app.after_closing = installation.hand_over(
                geometry, start_again=not jobs.closing(app), paint=functools.partial(_paint, size, installation.release.version)
            )
        except (updater.UpdateError, OSError) as exc:
            installation.stop()
            self._stopped(f"The update did not work, and nothing was changed. {exc}")
            over()
            return
        app.destroy()
        over()
