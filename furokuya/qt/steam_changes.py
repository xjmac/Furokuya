"""What the page of a game changes in Steam: the option for LunaTranslator, removing a shortcut, and hiding one.

Steam's files are never written while Steam runs. ``steam_gate`` decides whether a change is made now, waits, or is
asked about, and a Steam that runs is asked first where it can do the change itself.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from .. import steam_guard
from ..exceptions import SteamLiveError
from ..types import LibraryGame
from . import closing, connection_question, dialogs, jobs, patched_mark, steam_hiding
from .action_state import RESCAN_BUSY_MESSAGE, game_action_blocked, show_busy
from .mixin_host import MixinHost
from .steam_gate import finish_steam_change, gate_steam_write, queued_message, steam_can_change, write_in_order
from .theme import COLOR_ERROR, COLOR_SUCCESS

logger = logging.getLogger(__name__)


class SteamChanges(MixinHost):
    """The part of the window that starts them. The window has the status line, the page and the jobs."""

    def run_luna_steam_option(self, app_id: str, game_data: LibraryGame, enabled: bool):
        """Write or strip the Furokuya Luna wrapper on an existing Steam launch option.

        Stripping works without LunaTranslator installed, so an option left
        behind by an earlier removal can still be cleared here.
        """
        from ..exceptions import LunaError
        from ..luna import ensure_wrapper_for_option, luna_is_installed, luna_wrapper_path
        from ..steam_launch_options import apply_luna_launch_option, luna_unsupported_reason

        if jobs.busy(self):
            self.lbl_status.configure(
                text="Another task is running. Try the launch option again when it finishes.",
                text_color=COLOR_ERROR,
            )
            return
        if jobs.closing(self) or getattr(self, "_rescan_pending", False):
            show_busy(self, jobs.CLOSING_MESSAGE if jobs.closing(self) else RESCAN_BUSY_MESSAGE)
            return
        if enabled:
            if not luna_is_installed():
                dialogs.notify(
                    self,
                    "LunaTranslator",
                    "Install LunaTranslator in Settings before writing a Steam launch option.",
                )
                return
        steam_root = self.steam_scanner.get_steam_root() if hasattr(self, "steam_scanner") else None
        if enabled:
            reason = luna_unsupported_reason(steam_root)
            if reason:
                dialogs.notify(self, "LunaTranslator", reason, level="error")
                self.lbl_status.configure(
                    text="LunaTranslator launch options do not work with Flatpak Steam. Nothing was changed.",
                    text_color=COLOR_ERROR,
                )
                return
        wrapper = luna_wrapper_path()
        if enabled:
            # Before anything is written or queued: a queued change is
            # applied without this window when that is closed by then.
            try:
                ensure_wrapper_for_option(wrapper)
            except LunaError as exc:
                dialogs.notify(self, "LunaTranslator", str(exc), level="error")
                self.lbl_status.configure(text=str(exc), text_color=COLOR_ERROR)
                return
        is_non_steam = bool(game_data.get("is_non_steam"))
        change = {
            "kind": "luna_option",
            "app_id": str(app_id),
            "enabled": enabled,
            "is_non_steam": is_non_steam,
            "wrapper_path": str(wrapper),
        }

        def _report(result: Dict[str, Any]) -> None:
            if result.get("success"):
                self.lbl_status.configure(text=str(result.get("message") or "Launch option updated."), text_color=COLOR_SUCCESS)
                if hasattr(self, "_remount_game_page"):
                    self._remount_game_page()
                return
            closing.keep_open(self)
            dialogs.notify(
                self,
                "Steam launch option",
                str(result.get("message") or "Launch option was not changed."),
                level="error",
            )
            self.lbl_status.configure(text=str(result.get("message") or "Launch option was not changed."), text_color=COLOR_ERROR)

        def _write() -> None:
            # localconfig.vdf is re-read, parsed and written in full: a worker
            # does it so the window stays responsive (and a hung mount cannot
            # freeze it). The result is shown on the main thread.
            result: Dict[str, Any] = {}

            def _change_option() -> bool:
                result.update(apply_luna_launch_option(
                    str(app_id),
                    enabled,
                    wrapper_path=wrapper,
                    is_non_steam=is_non_steam,
                    steam_root=steam_root,
                    prepare=lambda: ensure_wrapper_for_option(wrapper),
                ))
                return bool(result.get("success"))

            try:
                write_in_order(self, change, _change_option)
            except Exception as exc:
                logger.error("Changing the Steam launch option failed: %s", exc, exc_info=True)
                result = {"success": False, "message": f"Launch option was not changed: {exc}"}

            def _show() -> None:
                _report(result)
                finish_steam_change(self)

            self.run_on_main_thread(_show)

        def _apply() -> None:
            self._job_text = "Changing the launch option…"
            self._start_mutation(_write)

        def _queued(entry) -> None:
            self.lbl_status.configure(text=queued_message(entry), text_color=COLOR_SUCCESS)
            if hasattr(self, "_remount_game_page"):
                self._remount_game_page()

        gate_steam_write(
            self,
            change,
            _apply,
            action="Changing this game's launch option",
            on_queued=_queued,
        )

    def run_remove_non_steam(self, app_id: str, game_data: LibraryGame):
        """Removes a non-Steam visual novel shortcut from Steam and Furokuya on a background thread.

        The game page asks first (one confirm); this runner opens no dialog of
        its own. The shortcut is found by its app id and its executable, never
        by name, so another shortcut with the same title stays.
        """
        if game_action_blocked(self):
            return
        name = game_data.get("name", "")
        shortcut_id = str(game_data.get("shortcut_app_id") or app_id)
        aid_32 = int(shortcut_id) if shortcut_id.isdigit() else None
        key: Dict[str, Any] = {"appid_32": aid_32}
        exe_path = game_data.get("exe_path")
        if exe_path:
            key["exe_path"] = str(exe_path)
        change = {"kind": "remove_shortcut", "app_name": str(name), **key}

        def _worker():
            success, msg = False, ""

            def _remove() -> bool:
                nonlocal success, msg
                success, msg = self.non_steam_manager.remove_non_steam_game(app_name=name, **key)
                return success

            try:
                write_in_order(self, change, _remove)

                def _done():
                    self._stop_progress()
                    if success:
                        self.lbl_status.configure(text=f"✅ {msg}", text_color=COLOR_SUCCESS)
                        # Game actions wait for the rescan that shows the new library.
                        jobs.expect_rescan(self, (f"✅ {msg}", COLOR_SUCCESS))
                        self.refresh_data()
                    else:
                        closing.keep_open(self)
                        self.lbl_status.configure(text=f"❌ {msg}", text_color=COLOR_ERROR)
                        dialogs.notify(self, "Could not remove the shortcut", msg, level="error")
                    finish_steam_change(self)
                self.run_on_main_thread(_done)
            except Exception as e:
                logger.error(f"Error removing non-steam game: {e}", exc_info=True)
                def _fail(err=e):
                    closing.keep_open(self)
                    self._stop_progress()
                    self.lbl_status.configure(text=f"❌ Failed to remove game: {err}", text_color=COLOR_ERROR)
                    dialogs.notify(self, "Could not remove the shortcut", str(err), level="error")
                    finish_steam_change(self)
                self.run_on_main_thread(_fail)

        def _start() -> None:
            if game_action_blocked(self):
                return
            jobs.announce(self, f"Removing non-Steam game '{name}'...")
            self._start_mutation(_worker)

        def _gate(why: str = "") -> None:
            gate_steam_write(
                self,
                change,
                _start,
                action="Removing this shortcut",
                why=why,
            )

        def _live_worker() -> None:
            """Steam runs: it removes the game itself, and nothing has to be closed."""
            removed, not_live = jobs.on_main_thread(self, _removed_live), jobs.on_main_thread(self, _not_live)
            try:
                message = self.non_steam_manager.remove_from_running_steam(app_name=name, **key)
                steam_guard.drop_replaced(change)
            except Exception as exc:
                if not isinstance(exc, SteamLiveError):
                    logger.error("Could not have Steam remove the game: %s", exc, exc_info=True)
                logger.info("The running Steam did not remove %s: %s", name, exc)
                not_live(str(exc))
                return
            removed(message)

        def _removed_live(message: str) -> None:
            self._stop_progress()
            self._seen_waiting = None  # see outside.forget_waiting
            jobs.expect_rescan(self, (f"✅ {message}", COLOR_SUCCESS))
            self.lbl_status.configure(text=f"✅ {message}", text_color=COLOR_SUCCESS)
            self.refresh_data()

        def _not_live(why: str) -> None:
            self._stop_progress()
            jobs.over(self)
            _gate(why)

        def _go() -> None:
            if game_action_blocked(self):
                return
            if steam_can_change(self.non_steam_manager.steam_root, change):
                jobs.announce(self, f"Removing non-Steam game '{name}'...")
                self._start_mutation(_live_worker)
            else:
                _gate()

        connection_question.before_change(self, _go)

    def change_steam_hiding(self, app_id: str, game_data: LibraryGame) -> None:
        steam_hiding.change(self, app_id, game_data)

    def mark_patched(self, app_id: str, game_data: LibraryGame, marked: bool) -> None:
        patched_mark.change(self, app_id, game_data, marked)
