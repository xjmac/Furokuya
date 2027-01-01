"""The window's state, and the way back from a worker thread.

QML draws. This object holds the queue, the pages, the dialogs and the close.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any, Callable, Optional

from PySide6.QtCore import Property, QObject, Qt, QTimer, Signal, Slot

from ..controller_manager import ACTION_BACK
from ..scan_status import ScanStatus
from ..types import LibraryGame, Progress
from . import closing, jobs, novel_choice, playing, save_jobs, title_choice
from .action_state import game_action_blocked
from .add_page import add_game
from .artwork_page import ArtworkPage
from .closing import CLOSING_MESSAGE
from .connection_question import SteamConnection
from .dialogs import Dialogs
from .dispatch import coalesce_pad_moves
from .errors import call as run_call
from .errors import report
from .empty_page import EmptyPage
from .files import package_file
from .first_run import FirstRun
from .fix_flow import FixFlow
from .found_games import FoundGamesPage
from .game_jobs import GameJobs
from .game_page import GamePage
from .input import Input
from .library import Library
from .luna_jobs import LunaJobs
from .notice import Notice
from .opening import WINDOW_BUILT, Opening
from .pages import Pages
from .patch_run import PatchRun
from .progress import ProgressBar
from .services import Services
from .settings_jobs import SettingsJobs
from .shell import Shell, held_kind
from .stage import Stage
from .status import StatusLine, split
from .steam_changes import SteamChanges
from .theme import COLOR_TEXT_MUTED
from .to_window import ToWindow
from .updates import Updates

logger = logging.getLogger(__name__)

QUEUE_MS = 8  # between two looks at the queue, when a lot comes at once
_CONFIG_MS = 300


class Host(QObject, GameJobs, SteamChanges, SettingsJobs, LunaJobs):
    """One window. Pages ask it to run work on this thread and to close."""

    noticeChanged = Signal()
    closedChanged = Signal()
    configChanged = Signal()
    _queued = Signal()

    def __init__(self, services: Services, games: Optional[list] = None) -> None:
        super().__init__()
        self.services = services
        self.config_manager = services.config_manager
        self.service = services.service
        self.repo = services.service.repo
        self.cover_manager = services.cover_manager
        self.steamgriddb_client = services.steamgriddb_client
        self.games = list(games or [])
        self.after_closing: Optional[Callable[[], None]] = None
        self.pictures: Any = None
        self.controller_manager: Any = None
        self._destroyed = False
        self.to_window = ToWindow()
        self._close_requested = False
        self._close_signal_at: Optional[float] = None
        self._signal_close_pending = False
        self._quit_when_closed = False
        self._job: Optional[Any] = None
        self._job_text = ""
        self._game_starting = False
        self.playing = playing.Playing()
        self._follows_games = self._looking_for_games = self._games_looked_at = False
        self._played_since: dict = {}  # when each game that runs was started, for the backup of its saves
        self._mutation_in_flight = False
        self._side_jobs: list = []
        self._rescan_pending = False
        self._rescan_floor = 0
        self._scan_generation = 0
        self._pending_success_message = None
        self._scan_running = False
        self._scan_requested = False
        self._scan_requested_manual = False
        self._settings_save_error: Optional[str] = None
        self._steam_gate_busy = False
        self._steam_gate_action = "A change"
        self._game_page: Any = None
        self._hiding_in_steam = False
        self.steam_connection = SteamConnection(self)
        self._settings_page: Any = None
        self._art_settings_changed = False  # since Settings was opened
        self.updates = Updates(self)
        self.update_banner, self.vndb_banner = Notice(self), Notice(self)
        for banner in (self.update_banner, self.vndb_banner):
            banner.changed.connect(self._notices_changed)
        self.configChanged.connect(self._notices_changed)
        self.noticeChanged.connect(self._notices_changed)
        self._empty_folder = False
        self._pad_in_hand = False
        self._close_dialog: Any = None
        self._patch_run: Any = None
        self._patch_result: Any = None  # how the patch went that the open page followed
        self._selected_game: Any = None
        self._selected_status: Any = None
        self._window: Optional[Any] = None
        self._cover_cancel: Optional[Any] = None
        self._config_text = ""
        self._config_shown = False
        self._after_timers: list = []
        self._gui_queue: queue.Queue = queue.Queue()
        self._asked = False  # another thread has queued something, and this one knows
        self._looked_at = 0.0
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._process_gui_queue)
        self._queued.connect(self._look_at_queue, Qt.ConnectionType.QueuedConnection)
        self._progress = ProgressBar(self)
        self.progress_bar = self._progress
        self._status = StatusLine(
            self,
            busy=lambda: jobs.busy(self) or bool(self._scan_running),
            action=self._problem_action,
        )
        self.lbl_status = self._status
        self._status.changed.connect(self.noticeChanged.emit)
        self._pages = Pages(self)
        self._shell = Shell(self)
        self._dialogs = Dialogs(self)
        self._input = Input(self)
        self._library = Library(self)
        self._stage = Stage(self)
        self._page_of_game = GamePage(self)
        self._opening = Opening(self)
        self._first_run = FirstRun(self)
        self._empty_page = EmptyPage(self)
        self._input.screen.memory["_focused_first_run_idx"] = 1  # "Choose folder"
        self._input.screen.memory["_focused_empty_idx"] = 0
        self._shell.sync_hints()
        self._input.start_pad()
        self.after(_CONFIG_MS, self._show_config_load_warning)

    def attach(self, window: Any) -> None:
        self._window = window
        self._input.install(window)
        self._shell.note_pixel_ratio(window.devicePixelRatio())
        self._opening.step(WINDOW_BUILT)

    # -- what QML reads

    @Property(str, notify=noticeChanged)
    def notice(self) -> str:
        return str(self._status.message)

    @Property(bool, notify=closedChanged)
    def closed(self) -> bool:
        """True once the window has been torn down. Not named ``destroyed``: that is already QObject's signal."""
        return self._destroyed

    @Property(bool, notify=configChanged)
    def configShown(self) -> bool:
        return self._config_shown

    @Property(str, notify=configChanged)
    def configLead(self) -> str:
        return split(self._config_text)[0]

    @Property(str, notify=configChanged)
    def configRest(self) -> str:
        return split(self._config_text)[1]

    @Property(QObject, constant=True)
    def updateNotice(self) -> QObject:
        return self.update_banner

    @Property(QObject, constant=True)
    def vndbNotice(self) -> QObject:
        return self.vndb_banner

    @Property(str, constant=True)
    def lake(self) -> str:
        """The lake at night, behind the pages that have no picture of their own."""
        return package_file("pictures", "furoko", "page-lake.jpg").as_uri()

    @Property(QObject, constant=True)
    def progress(self) -> QObject:
        return self._progress

    @Property(QObject, constant=True)
    def status(self) -> QObject:
        return self._status

    @Property(QObject, constant=True)
    def pages(self) -> QObject:
        return self._pages

    @Property(QObject, constant=True)
    def shell(self) -> QObject:
        return self._shell

    @Property(QObject, constant=True)
    def dialogs(self) -> QObject:
        return self._dialogs

    @Property(QObject, constant=True)
    def input(self) -> QObject:
        return self._input

    @Property(QObject, constant=True)
    def library(self) -> QObject:
        return self._library

    @property
    def game_page(self) -> GamePage:
        return self._page_of_game

    @Property(QObject, constant=True)
    def game(self) -> QObject:
        """The page of a game. ``pages.gameOpen`` says whether it is shown."""
        return self._page_of_game

    @Property(QObject, constant=True)
    def stage(self) -> QObject:
        return self._stage

    @Property(QObject, constant=True)
    def opening(self) -> QObject:
        return self._opening

    @Property(QObject, constant=True)
    def firstRun(self) -> QObject:
        return self._first_run

    @Property(QObject, constant=True)
    def emptyPage(self) -> QObject:
        return self._empty_page

    def set_notice(self, text: str, color: str = COLOR_TEXT_MUTED) -> None:
        """The line at the bottom. Empty hides it. A warning moves up to the strip."""
        if text == self._status.message and color == self._status.messageColor:
            return
        if text:
            logger.info("%s", text)
        self._status.configure(text=text, text_color=color)

    def job_running(self) -> bool:
        """True while closing would cut something off."""
        return jobs.running(self)

    def held(self) -> str:
        return held_kind(self)

    def window_active(self) -> bool:
        window = self._window
        return bool(window is not None and window.isActive())

    def refresh_hints(self) -> None:
        self._shell.sync_hints()
        dialogs = getattr(self, "_dialogs", None)
        if dialogs is None:
            return
        for item in list(dialogs.bands._items) + list(dialogs.pages._items):
            item.sync_hints()
        dialogs.bands.refresh_all()
        dialogs.pages.refresh_all()

    @Slot()
    def refocus(self) -> None:
        self._pages.focusWhere.emit(self._pages.zone)

    def after(self, ms: int, fn: Callable[[], None]) -> None:
        """Run ``fn`` on this thread after ``ms``. A destroyed window does not run it."""
        timer = QTimer(self)
        timer.setSingleShot(True)
        self._after_timers.append(timer)

        def fire() -> None:
            if timer in self._after_timers:
                self._after_timers.remove(timer)
            timer.deleteLater()  # the window outlives thousands of them
            if self._destroyed:
                return
            run_call(fn)

        timer.timeout.connect(fire)
        timer.start(int(ms))

    def run_on_main_thread(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        """Run ``func`` here, now if this is the window thread, otherwise on the next pass of the queue."""
        if threading.current_thread() is threading.main_thread():
            run_call(func, args, kwargs)
            return
        self._gui_queue.put((func, args, kwargs))
        if not self._asked:
            self._asked = True
            if not self.to_window.send(self._queued):
                logger.debug("Too late for the window: %r", func)

    @Slot()
    def _look_at_queue(self) -> None:
        """At once, so that a press on the pad never waits. What comes right after it is run together."""
        since = (time.monotonic() - self._looked_at) * 1000
        if since >= QUEUE_MS:
            self._process_gui_queue()
        else:
            self._timer.start(int(QUEUE_MS - since) + 1)

    @Slot()
    def _process_gui_queue(self) -> None:
        """Run what other threads queued. One failure is logged and the rest still run."""
        self._asked = False  # before the look, so that nothing that comes now is forgotten
        try:
            pending = []
            while True:
                try:
                    pending.append(self._gui_queue.get_nowait())
                except queue.Empty:
                    break
            for func, args, kwargs in coalesce_pad_moves(self._handle_pad_action, pending):
                if self._destroyed:
                    return  # a planned close was carried out
                run_call(func, args, kwargs)
        except Exception as exc:
            logger.error("Error executing GUI action on main thread: %s", exc, exc_info=True)
            report(exc)
        finally:
            self._looked_at = time.monotonic()
            if self._destroyed:
                self._timer.stop()

    def _handle_pad_action(self, action: str) -> None:
        """A pad press. Dropped unless this window has the focus, then run on this thread."""
        if not self._input.app_focused:
            logger.debug("Dropped gamepad action %s: Furokuya window not focused", action)
            return
        self._input.took(True)
        if self._shell._sort_open:
            logger.debug("Dropped gamepad action %s: a menu is open", action)
            return
        self._handle_controller_action(action)

    def _pad_came_or_went(self, connected: bool) -> None:
        self._input.came_or_went(connected)

    def _ensure_game_mode_focus(self) -> None:
        """Ask for the focus, as the old window does, so Game Mode's compositor takes it.

        The search keeps the cursor when it already has it: this only activates the window.
        """
        window = self._window
        if window is not None:
            window.requestActivate()

    def show_first_run(self) -> None:
        """The page for a missing patch folder. The footer stays as the scan left it."""
        self._empty_page.hide()
        self._hide_stage()
        self._first_run.show()
        walker = self._input
        if walker.screen.zone in ("LIBRARIES", "HEADER"):
            walker.screen.zone = "LIBRARY"
        covered = self._game_page is not None or self._settings_page is not None
        if not covered:
            walker._load()
            walker.publish(scroll=False, mark=True)
        else:
            self._shell.sync_hints()
        self._opening.close_when_drawn(self._first_run.is_drawn)

    def show_empty_page(self) -> None:
        """The picture for an empty list. The footer stays as the scan left it."""
        says = self._library.describe_empty()
        if says != self._empty_page.says:
            self._input.screen.memory["_focused_empty_idx"] = 0
        self._hide_stage()
        self._empty_page.show(says)
        covered = self._game_page is not None or self._settings_page is not None
        if covered:
            return
        walker = self._input
        walker._load()
        # A card that just vanished must not keep its name on the A hint.
        if walker.screen.zone == "LIBRARY":
            walker.publish(scroll=False, mark=False)
        else:
            self._shell.sync_hints()

    def opening_step(self, step: float) -> None:
        """One mark on the opening screen. It does not replace the scan footer."""
        self._opening.step(step)

    def opening_close(self) -> None:
        """The opening screen goes once the library is on screen. It does not wait inside the scan."""
        self._opening.close_when_drawn(self._library_is_drawn)

    def _library_is_drawn(self) -> bool:
        """The page that should be behind the opening has its picture, or its rows are in place."""
        if self._empty_folder:
            return self._first_run.is_drawn()
        if self._empty_page.shown:
            return self._empty_page.is_drawn()
        return True

    def _hide_stage(self) -> None:
        stage = self._stage
        if stage.shown:
            stage.fit(stage._layout, 0, False)

    @Slot(float, float, float)
    def noteLibrary(self, width: float, height: float, above: float) -> None:
        """The page under the header, and how far that header reaches down."""
        try:
            self._first_run.note(int(width), int(height))
            self._empty_page.note(int(width), int(height), int(above))
        except Exception:
            logger.exception("Could not fit the page")

    def confirm_apply(self) -> None:
        """The page of the game asks before a patch that was started in the library."""
        if self._game_page is not None:
            self._game_page.confirm_primary()

    def confirm_stop(self) -> None:
        """The same before "Stop" in the library ends the game."""
        if self._game_page is not None:
            self._game_page.ask_to_stop()

    # -- what the page of a game starts

    def change_novel(self, app_id: str, game_data: LibraryGame) -> None:
        """Opens the search for the visual novel this game is."""
        novel_choice.change(self, app_id, game_data)

    def change_title(self, app_id: str, game_data: LibraryGame) -> None:
        """Opens the page with the titles this game could have in Steam."""
        title_choice.change(self, app_id, game_data)

    def find_fix(self) -> None:
        """Ask on the page of the open game what goes wrong, or whether the last fix helped."""
        if self._game_page is not None and not game_action_blocked(self):
            FixFlow.start(self._game_page)

    def video_files(self) -> None:
        """Microsoft's video files for the open game. The page says what can be done with them."""
        if self._game_page is not None and not game_action_blocked(self):
            FixFlow.video_files(self._game_page)

    def run_custom_artwork(self, app_id: str, game_data: Any) -> None:
        """The pictures Steam shows for this game."""
        ArtworkPage(self, app_id, game_data)

    def follow_stage(self, app_id: str = "") -> None:
        """A new picture for this game. The footer stays as it is."""
        if app_id:
            self._stage.note_art(str(app_id))
            self._page_of_game.note_art(str(app_id))
            return
        self._stage.follow()

    def show_game_part(self, step: int) -> None:
        """L1 and R1 while a game is open."""
        if self._game_page is not None:
            self._game_page.next_part(step)

    def _handle_controller_action(self, action: str) -> None:
        stack = getattr(self, "_modal_controller_stack", None) or []
        if stack:
            # The top dialog owns the press, even while the sort list is still open.
            stack[-1](action)
            return
        if self._shell._sort_open:
            return  # a menu is open: the pad does not drive it
        if action == ACTION_BACK:
            if self._settings_page is None and self._game_page is not None:
                self._game_page.back()
                return
        self._input.dispatch(action)

    @Slot(str)
    def handleAction(self, action: str) -> None:
        try:
            self._handle_controller_action(action)
        except Exception as exc:
            logger.error("Error executing GUI action on main thread: %s", exc, exc_info=True)
            report(exc)

    def schedule_first_scan(self) -> None:
        """The saved library, then the scan. A window opened for a test does not call this."""
        from . import outside

        self.after(20, self.refresh_data)  # the picture for the start is drawn first, in a thread of its own
        self.after(800, self._apply_pending_steam_changes)
        outside.start(self)
        playing.start(self)
        save_jobs.start(self)
        self.updates.start()
        self.remember_protontricks()

    def refresh_data(self, manual: bool = False) -> None:
        self._library.refresh_data(manual=manual)

    def manual_scan(self) -> None:
        """The Scan button, or Menu. A second press waits until the one that is running has finished."""
        self._library.manual_scan()

    def _refresh_after_action(self) -> None:
        self._library.refresh_after_action()

    def _refresh_status(self, keys: list) -> None:
        self._library.refresh_status(keys)

    def _apply_pending_steam_changes(self) -> None:
        from .steam_wait import apply_pending

        apply_pending(self)

    def _remount_game_page(self) -> None:
        """Show the selected game as it is now. While its page asks something, that waits for the answer."""
        if self._game_page is not None and self._selected_game is not None:
            self._game_page.refresh(self._selected_game, self._selected_status)

    @Slot()
    def manualScan(self) -> None:
        try:
            self.manual_scan()
        except Exception as exc:
            logger.error("Error executing GUI action on main thread: %s", exc, exc_info=True)
            report(exc)

    def open_add_game(self) -> None:
        """Adds games that are not from Steam there: the ones in the user's folders, or else one the user picks."""
        if self.config_manager.game_folders():
            FoundGamesPage(self)
        else:
            add_game(self)

    @Slot()
    def openAddGame(self) -> None:
        try:
            self.open_add_game()
        except Exception as exc:
            logger.error("Error executing GUI action on main thread: %s", exc, exc_info=True)
            report(exc)

    @Slot()
    def openSettings(self) -> None:
        run_call(self._open_settings)

    @Slot()
    def _notices_changed(self) -> None:
        """A notice came or went. The focus does not stay on one that is gone."""
        if self._input.screen.zone == "NOTICE":
            self._input.notice_gone()

    def _problem_action(self, text: str) -> Optional[tuple]:
        """The button beside a problem: Settings for one that is put right there."""
        status = getattr(self.repo, "scan_status", None)
        if self._settings_page is not None:
            return None
        failed = isinstance(status, ScanStatus) and bool(status.failed) and text.startswith(status.message)
        if failed or (self._settings_save_error and text == self._settings_save_error):
            return ("Open Settings", self._open_settings)
        return None

    def _show_config_load_warning(self) -> None:
        """Tell the user their settings file was damaged and what was loaded instead."""
        if self._destroyed:
            return
        warning = getattr(self.config_manager, "load_warning", None)
        if not warning:
            return
        self._config_text = "Settings file was damaged. " + str(warning)
        self._config_shown = True
        self.configChanged.emit()

    @Slot()
    def dismissConfig(self) -> None:
        """Hide the banner and forget the warning (it returns only after a new quarantine)."""
        try:
            dismiss = getattr(self.config_manager, "dismiss_load_warning", None)
            if callable(dismiss):
                dismiss()
            elif self.config_manager is not None:
                self.config_manager.load_warning = None
            self._config_shown = False
            self._config_text = ""
            self.configChanged.emit()
        except Exception as exc:
            logger.error("Error executing GUI action on main thread: %s", exc, exc_info=True)
            report(exc)

    def _stop_progress(self, scan: bool = False) -> None:
        """Stop the bar that jobs and scans share, unless the other one is still running."""
        if jobs.busy(self) if scan else self._scan_running:
            return
        self.progress_bar.stop()
        self.progress_bar.configure(mode="determinate")
        self.progress_bar.set(0)

    def _tell_run(self) -> None:
        """The line at the bottom follows the patch, and names it while its page is closed."""
        run = self._patch_run
        if run is None or getattr(run, "ended", True):
            return
        on_page = self._game_page is not None and getattr(self._game_page, "run", None) is run
        text = "" if on_page else run.in_one_line()
        if jobs.closing(self):
            text = f"{CLOSING_MESSAGE} {text}".rstrip()
        self.lbl_status.configure(text=text, text_color=COLOR_TEXT_MUTED)
        known = getattr(run, "share", -1) >= 0
        determinate = self.progress_bar.cget("mode") == "determinate"
        if known != determinate:
            self.progress_bar.stop()
            self.progress_bar.configure(mode="determinate" if known else "indeterminate")
            if not known:
                self.progress_bar.start()
        if known:
            self.progress_bar.set(run.share)

    def _patch_moved_on(self, line: Progress) -> None:
        """The patch says how far it is."""
        run = self._patch_run
        if run is None:
            return
        run.hear(line)
        if self._game_page is not None:
            self._game_page.patch_moved_on()
        self._tell_run()

    def _show_run(self, run: Optional[PatchRun]) -> None:
        """A patch starts, or there is none any more. The page of its game follows."""
        before, self._patch_run = self._patch_run, run
        page = self._game_page
        if before is run:
            return
        if page is not None and (page.run is not None or (run is not None and run.app_id == page.app_id)):
            self._remount_game_page()
        self.follow_stage()

    def _run_over(self, run: PatchRun) -> None:
        """After the result was shown. With a refresh on its way the page waits for that."""
        if self._patch_run is not run:
            return
        if not self._rescan_pending:
            self._show_run(None)
            return
        run.ended = True
        if self._game_page is not None:
            self._game_page.patch_moved_on()

    def plan_close(self) -> None:
        """Close as soon as nothing runs any more, and start nothing new until then."""
        closing.plan_close(self)

    def _steam_gate_cancel(self) -> None:
        """A signal, or "Close without it", drops the wait. The change is not made."""
        logger.info("The wait for Steam was cancelled")
        self._steam_gate_busy = False

    def close_from_signal(self) -> None:
        """The first signal. A job is allowed to finish; otherwise the window closes."""
        if self._destroyed:
            return
        if closing.steam_wait_active(self):
            self._steam_gate_cancel()
        if jobs.running(self):
            logger.info("Asked to end by a signal; Furokuya closes when the running job is done")
            closing.plan_close(self)
        else:
            self.destroy()

    @Slot()
    def requestClose(self) -> None:
        """The user asked to close. A job is asked about; it is never cut off."""
        try:
            if self._destroyed:
                return
            closing.request_close(self)
        except Exception as exc:
            logger.error("Error executing GUI action on main thread: %s", exc, exc_info=True)
            report(exc)

    def _stop_cover_prefetch(self) -> None:
        """Start no further download. One that is already going ends by itself."""
        cancel = getattr(self, "_cover_cancel", None)
        if cancel is not None:
            cancel.set()

    def destroy(self) -> None:
        """Tear the window down. Queued work does not run after this."""
        if self._destroyed:
            return
        self._destroyed = True
        self.to_window.close()
        self._input.remove()
        self._stop_cover_prefetch()
        for page in (getattr(self, "_opening", None), getattr(self, "_first_run", None), getattr(self, "_empty_page", None)):
            if page is not None:
                page.stop()
        for overlay in list(getattr(self, "_open_overlays", ())):
            overlay.stop()
        self._page_of_game.banner.stop()
        try:
            self._stage.stop()
        except Exception:
            logger.debug("Could not stop the stage", exc_info=True)
        try:
            manager = getattr(self, "controller_manager", None)
            if manager is not None:
                manager.stop()
        except Exception:
            logger.debug("Could not stop the controller", exc_info=True)
        self._timer.stop()
        self._status.stop()
        for timer in list(self._after_timers):
            timer.stop()
        self._after_timers.clear()
        self.closedChanged.emit()
        window = self._window
        if window is not None:
            window.close()
        if self._quit_when_closed:
            from PySide6.QtGui import QGuiApplication

            app = QGuiApplication.instance()
            if app is not None:
                app.quit()
