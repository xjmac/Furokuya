"""Turns a setting on or off that Furokuya's starter gives to a game, such as the Japanese language."""

import functools
import logging
from typing import Any, Callable

from .. import game_starter, steam_guard
from ..exceptions import SteamLiveError
from ..game_starter import GRAPHICS, LANGUAGE, SETS
from ..steam_compat import Place
from . import closing, dialogs, jobs
from .action_state import game_action_blocked
from .steam_gate import CANCELLED, FAILED, QUEUED, WRITTEN_NOW, finish_steam_change, gate_steam_write, write_in_order
from .theme import COLOR_ERROR, COLOR_SUCCESS

logger = logging.getLogger(__name__)

NAMES = {LANGUAGE: "Japanese language and time", GRAPHICS: "Older graphics mode"}
SYMBOLS = {LANGUAGE: "letters", GRAPHICS: "picture"}


class Change:
    """Turns one of ``SETS`` on or off for one game, then calls ``after`` with how that went, as ``steam_gate`` says it.

    Furokuya's own file is changed at once. Steam is needed only the first time, for the starter in the launch options,
    and to take that out again. Nobody has to close Steam for the last: without its file the starter does nothing.
    """

    def __init__(self, app: Any, place: Place, name: str, non_steam: bool, what: str, on: bool, after: Callable[[str], None]):
        self.app, self.place, self.name, self.non_steam = app, place, name, non_steam
        self.what, self.on, self.after = what, on, after
        self.update = {
            "kind": steam_guard.KIND_STARTER, "app_id": place.app_id, "enabled": on, "is_non_steam": non_steam,
            "wrapper_path": str(game_starter.path()), "app_name": name,
        }

    def begin(self) -> None:
        self._run(self._own_file_first)

    # -- what it is about

    def _put(self, on: bool) -> None:
        """Into Furokuya's own file, or out of it. Raises OSError."""
        values = SETS[self.what]
        game_starter.change(self.place.app_id, values if on else dict.fromkeys(values))

    def _success(self, waits: bool) -> str:
        starts, what = "starts" if self.on else "no longer starts", NAMES[self.what]
        return f"{self.name} {starts} with the {what if self.what == LANGUAGE else what.lower()}{' once Steam was closed' if waits else ''}."

    def _failure(self) -> str:
        return f"Could not change the {'language' if self.what == LANGUAGE else 'graphics mode'}"

    # -- how it is done

    def _take_back(self) -> None:
        """Without asking Steam: a starter that is left in the launch options does nothing."""
        try:
            self._put(False)
        except OSError as exc:
            logger.error("Could not take back the settings of %s: %s", self.place.app_id, exc)

    def _run(self, work: Callable[[], bool]) -> None:
        """``work`` returns False when Steam has to be closed for it."""
        if game_action_blocked(self.app):
            self.after(CANCELLED)
            return
        jobs.announce(self.app, "Changing the launch options…")

        def task() -> None:
            done, gate = jobs.on_main_thread(self.app, self._done), jobs.on_main_thread(self.app, self._gate)
            try:
                if work():
                    done("")
                else:
                    gate()
            except Exception as exc:
                logger.error("Could not change %s of %s: %s", self.what, self.place.app_id, exc, exc_info=True)
                done(str(exc) or type(exc).__name__)

        self.app._start_mutation(task)

    def _own_file_first(self) -> bool:
        place = self.place
        if self.on:
            game_starter.ensure()
        self._put(self.on)
        left = game_starter.needed(place.app_id)
        now = game_starter.state(place.steam_root, place.app_id, self.non_steam)
        if now.named == self.on or left and not self.on:
            if now.named or not left:  # else the starter still waits for Steam, for what is left
                steam_guard.drop_pending_starter(place.app_id)
            return True
        if not steam_guard.is_steam_running(steam_root=place.steam_root):
            return self._write()
        try:
            game_starter.tell_steam(place.app_id, self.on, self.non_steam)
        except SteamLiveError as exc:
            logger.info("The running Steam did not change the launch options of %s: %s", place.app_id, exc)
            return False
        return True

    def _write(self) -> bool:
        problem = ""

        def write() -> bool:
            nonlocal problem
            ok, message = steam_guard.default_handlers(self.place.steam_root)[steam_guard.KIND_STARTER](self.update)
            problem = "" if ok else message
            return ok

        write_in_order(self.app, self.update, write)
        if problem:
            raise RuntimeError(problem)
        return True

    def _gate(self) -> None:
        self.app._stop_progress()
        jobs.over(self.app)
        if self.on:
            gate_steam_write(
                self.app, self.update, functools.partial(self._run, self._write), action="Turning this on",
                on_queued=lambda _entry: self._done(""), on_cancel=self._given_up,
            )
            return
        try:
            steam_guard.queue_change(self.update, steam_root=self.place.steam_root)
        except (OSError, ValueError) as exc:
            logger.warning("Furokuya's starter stays in the launch options of %s: %s", self.place.app_id, exc)
        self._done("")

    def _given_up(self) -> None:
        self._take_back()
        self.after(CANCELLED)

    def _done(self, problem: str) -> None:
        app = self.app
        app._stop_progress()
        if problem:
            if self.on:
                self._take_back()
            closing.keep_open(app)
            self.after(FAILED)  # first, so that the message is above what that shows
            app.lbl_status.configure(text="❌ The launch options were not changed.", text_color=COLOR_ERROR)
            dialogs.notify(app, self._failure(), problem, level="error")
        else:
            waits = self.on and bool(steam_guard.pending_starter(self.place.app_id))
            app.lbl_status.configure(text=f"✅ {self._success(waits)}", text_color=COLOR_SUCCESS)
            self.after(QUEUED if waits else WRITTEN_NOW)
        finish_steam_change(app)


class Recording(Change):
    """Has Proton write a log the next time the game starts. The starter turns that off again by itself."""

    def __init__(self, app: Any, place: Place, name: str, non_steam: bool, on: bool, after: Callable[[str], None]):
        super().__init__(app, place, name, non_steam, "log", on, after)

    def _put(self, on: bool) -> None:
        game_starter.record(self.place.app_id, on)

    def _success(self, waits: bool) -> str:
        if not self.on:
            return "The next start is not recorded."
        return "Close Steam once. After that, the next start is recorded." if waits else "The next start is recorded."

    def _failure(self) -> str:
        return "Could not turn on the log" if self.on else "Could not turn off the log"
