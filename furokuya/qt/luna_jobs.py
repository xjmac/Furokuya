"""Installing, updating and removing LunaTranslator, as Settings asks for it."""

from __future__ import annotations

import copy
import logging
from typing import Any, Dict

from .. import steam_guard
from . import closing, dialogs, jobs
from .action_state import game_action_blocked
from .mixin_host import MixinHost
from .settings_page import LUNA
from .steam_gate import finish_steam_change, gate_steam_write, queued_message, write_in_order
from .theme import COLOR_ERROR, COLOR_SUCCESS

logger = logging.getLogger(__name__)

CONFIG_NOT_SAVED_NOTE = " Furokuya's settings could not be saved; see ~/.local/share/furokuya/furokuya.log."


def _show_luna_notes(app: Any, notes: Any) -> None:
    """Where LunaTranslator settings are that an interrupted update or removal left."""
    if notes:
        closing.keep_open(app)
        dialogs.notify(app, "LunaTranslator", "\n\n".join(str(note) for note in notes))


def _luna_scratch(config: Dict[str, Any]) -> Dict[str, Any]:
    """Copy of the ``luna`` record a worker thread may change instead of the live config."""
    return {"luna": copy.deepcopy(config["luna"])} if "luna" in config else {}


def _commit_luna_record(config_manager: Any, scratch: Dict[str, Any]) -> bool:
    """Main thread: copy a worker's ``luna`` record into the live config and save it."""
    if "luna" in scratch:
        return bool(config_manager.update_and_save({"luna": scratch["luna"]}))
    return bool(config_manager.update_and_save({}, remove=("luna",)))


class LunaJobs(MixinHost):
    """The part of the window that starts them."""

    def remember_protontricks(self) -> None:
        """At the start: the luna-launch wrapper, which Steam starts with its own PATH, uses what is found now."""
        from ..luna import luna_is_installed, remember_protontricks_command

        if luna_is_installed():
            remember_protontricks_command()

    def luna_install_clicked(self):
        if game_action_blocked(self):
            return
        self.run_luna_install()

    def luna_update_clicked(self):
        if game_action_blocked(self):
            return
        self.run_luna_update()

    def luna_remove_clicked(self):
        """Ask (in-window, pad-driven) before removing LunaTranslator.

        Two questions: remove at all, then keep or delete its settings. B or
        Cancel on either one stops the removal. When only its settings are left,
        there is one question, about those.
        """
        from ..luna import has_kept_settings

        if game_action_blocked(self):
            return
        if has_kept_settings():
            dialogs.confirm(
                self,
                "Delete LunaTranslator settings?",
                "LunaTranslator was removed, but its settings were kept: its userconfig and cache folders, with "
                "the translation history, downloaded models and dictionaries, and logins.\n\n"
                "Delete all of that, the translation history too? This cannot be undone.",
                lambda confirmed: self.run_luna_delete_settings() if confirmed else None,
                yes_text="Delete settings",
                danger=True,
            )
            return

        def _settings_answer(choice: Any) -> None:
            if choice is None:
                return
            self.run_luna_remove(wipe_userconfig=choice == "delete")

        def _remove_answer(confirmed: bool) -> None:
            if not confirmed:
                return
            dialogs.choose(
                self,
                "Delete LunaTranslator settings?",
                "Keep LunaTranslator's settings and history for a later reinstall, or delete them too. "
                "They are its userconfig and cache folders: its settings, the translation history, downloaded "
                "models and dictionaries, and logins.\n\n"
                "\"Delete settings\" also deletes the translation history. Deleting cannot be undone.",
                [("Keep settings", "keep"), ("Delete settings", "delete"), ("Cancel", None)],
                _settings_answer,
                danger_values=("delete",),
            )

        dialogs.confirm(
            self,
            "Remove LunaTranslator?",
            "Delete the Furokuya-managed LunaTranslator install? This does not uninstall Furokuya.\n\n"
            "Furokuya also removes its LunaTranslator wrapper from your Steam launch options "
            "(other launch-option text stays, and each Steam file is copied first). "
            "A small stub stays behind so games keep launching even if Steam restores an old option.\n\n"
            "Steam must be closed to change launch options. If it is running, Furokuya asks to exit it "
            "first (in Game Mode the change waits until Steam is closed).",
            _remove_answer,
            yes_text="Remove",
            danger=True,
        )

    def run_luna_install(self):
        """Download the official LunaTranslator x64 zip after the user asks in Settings."""
        self._run_luna_managed_install(update=False)

    def run_luna_update(self):
        """Re-download LunaTranslator and keep its settings and history."""
        self._run_luna_managed_install(update=True)

    def _run_luna_managed_install(self, *, update: bool):
        from ..luna import install_luna, update_luna

        if game_action_blocked(self):
            return
        jobs.announce(self, "Updating LunaTranslator…" if update else "Installing LunaTranslator…")
        # The worker writes its record into a scratch dict; the main thread
        # copies it into the live config and saves (no off-thread mutation).
        scratch = _luna_scratch(self.config_manager.config)

        def _task():
            try:
                worker = update_luna if update else install_luna
                info = worker(config=scratch, log_callback=self._status_log)
                version = info.get("version") or info.get("tag") or ""

                def _done():
                    saved = _commit_luna_record(self.config_manager, scratch)
                    self._stop_progress()
                    self.refresh_settings(LUNA)
                    label = f"LunaTranslator {version} installed." if version else "LunaTranslator installed."
                    if not saved:
                        closing.keep_open(self)
                        label += CONFIG_NOT_SAVED_NOTE
                    self.lbl_status.configure(
                        text=label, text_color=COLOR_SUCCESS if saved else COLOR_ERROR
                    )
                    _show_luna_notes(self, info.get("notes"))

                self.run_on_main_thread(_done)
            except Exception as exc:
                logger.error("LunaTranslator install failed: %s", exc, exc_info=True)
                detail = str(exc)

                def _fail(message=detail):
                    closing.keep_open(self)
                    self._stop_progress()
                    self.refresh_settings(LUNA)
                    self.lbl_status.configure(text=message, text_color=COLOR_ERROR)
                    dialogs.notify(self, "LunaTranslator", message, level="error")

                self.run_on_main_thread(_fail)

        self._start_mutation(_task)

    def run_luna_remove(self, *, wipe_userconfig: bool):
        """Remove the managed LunaTranslator install after Settings confirms.

        The wrapper is always stripped from Steam launch options first, and a
        passthrough stub replaces it so any option Steam keeps still launches.
        """
        from ..exceptions import LunaError
        from ..luna import luna_is_running, luna_wrapper_path, remove_luna
        from ..steam_launch_options import clear_luna_launch_options

        if game_action_blocked(self):
            return
        if luna_is_running():
            # Checked before the Steam step: a refused removal must not leave
            # a queued "clear every game" behind, or ask Steam to exit.
            message = "LunaTranslator is running. Close it before removing it."
            self.lbl_status.configure(text=message, text_color=COLOR_ERROR)
            dialogs.notify(self, "LunaTranslator", message, level="error")
            return
        steam_root = self.steam_scanner.get_steam_root()
        wrapper = luna_wrapper_path()
        queued: Dict[str, Any] = {}
        change = {"kind": "clear_luna", "wrapper_path": str(wrapper)}
        scratch = _luna_scratch(self.config_manager.config)

        def _task(clear_now: bool):
            try:
                if luna_is_running():
                    raise LunaError("LunaTranslator is running. Close it before removing it.")
                if not clear_now:
                    # Game Mode with Steam running: the clear is queued and the
                    # passthrough stub keeps every game launching meanwhile.
                    cleared: Dict[str, Any] = {"success": True, "changed": 0, "errors": [], "queued": True}
                else:
                    cleared = {}

                    def _clear() -> bool:
                        cleared.update(clear_luna_launch_options(wrapper_path=wrapper, steam_root=steam_root))
                        return bool(cleared.get("success"))

                    try:
                        write_in_order(self, change, _clear)
                    except Exception as exc:
                        logger.error("Clearing LunaTranslator launch options failed: %s", exc, exc_info=True)
                        cleared = {"success": False, "changed": 0, "errors": [str(exc)]}
                removed = remove_luna(
                    config=scratch,
                    wipe_userconfig=wipe_userconfig,
                )
                changed = int(cleared.get("changed") or 0)
                errors = [str(item) for item in cleared.get("errors") or []]

                def _done():
                    saved = _commit_luna_record(self.config_manager, scratch)
                    self._stop_progress()
                    self.refresh_settings(LUNA)
                    if errors or not saved:
                        closing.keep_open(self)
                    if errors:
                        summary = (
                            f"LunaTranslator removed, but {len(errors)} Steam file(s) could not be cleared. "
                            "A passthrough stub keeps those games launching."
                        )
                        self.lbl_status.configure(text=summary, text_color=COLOR_ERROR)
                        dialogs.notify(
                            self,
                            "Steam launch options",
                            summary + "\n\n" + "\n".join(errors),
                            level="error",
                        )
                    elif "entry" in queued:
                        self.lbl_status.configure(
                            text="LunaTranslator removed. " + queued_message(queued["entry"]),
                            text_color=COLOR_SUCCESS,
                        )
                    else:
                        files = f"{changed} Steam file(s)" if changed else "no Steam files"
                        self.lbl_status.configure(
                            text=f"LunaTranslator removed. Cleared its launch option from {files}.",
                            text_color=COLOR_SUCCESS,
                        )
                    if not saved:
                        self.lbl_status.configure(
                            text="LunaTranslator removed." + CONFIG_NOT_SAVED_NOTE,
                            text_color=COLOR_ERROR,
                        )
                    _show_luna_notes(self, removed.get("notes"))
                    self._remount_game_page()
                    finish_steam_change(self)

                self.run_on_main_thread(_done)
            except Exception as exc:
                logger.error("LunaTranslator remove failed: %s", exc, exc_info=True)
                detail = str(exc)
                if "entry" in queued:
                    try:
                        steam_guard.withdraw_change(str(queued["entry"].get("id")))
                    except OSError as error:
                        logger.error("Could not take back the queued clear: %s", error)

                def _fail(message=detail):
                    closing.keep_open(self)
                    self._stop_progress()
                    self.refresh_settings(LUNA)
                    self.lbl_status.configure(text=message, text_color=COLOR_ERROR)
                    dialogs.notify(self, "LunaTranslator", message, level="error")

                self.run_on_main_thread(_fail)

        def _start(clear_now: bool) -> None:
            jobs.announce(self, "Removing LunaTranslator…")
            self._start_mutation(lambda: _task(clear_now))

        def _queue(entry) -> None:
            queued["entry"] = entry
            _start(False)

        gate_steam_write(
            self,
            change,
            lambda: _start(True),
            action="Removing LunaTranslator",
            on_queued=_queue,
        )

    def run_luna_delete_settings(self) -> None:
        """Delete what an earlier removal kept. Steam's files have nothing to do with it any more."""
        from ..exceptions import LunaError
        from ..luna import luna_is_installed, remove_luna

        if game_action_blocked(self):
            return
        scratch = _luna_scratch(self.config_manager.config)

        def _task() -> None:
            problem = ""
            try:
                if luna_is_installed():
                    raise LunaError("LunaTranslator is installed again, so its settings were not deleted.")
                remove_luna(config=scratch, wipe_userconfig=True)
            except Exception as exc:
                logger.error("Deleting the LunaTranslator settings failed: %s", exc, exc_info=True)
                problem = str(exc)

            def _done() -> None:
                saved = bool(problem) or _commit_luna_record(self.config_manager, scratch)
                self._stop_progress()
                self.refresh_settings(LUNA)
                if problem or not saved:
                    closing.keep_open(self)
                text = problem or "LunaTranslator settings deleted." + ("" if saved else CONFIG_NOT_SAVED_NOTE)
                self.lbl_status.configure(
                    text=text, text_color=COLOR_SUCCESS if saved and not problem else COLOR_ERROR
                )
                if problem:
                    dialogs.notify(self, "LunaTranslator", problem, level="error")

            self.run_on_main_thread(_done)

        jobs.announce(self, "Deleting LunaTranslator settings…")
        self._start_mutation(_task)
