"""Patching, restoring and playing: what the buttons of a game start.

Everything that touches a game's folder goes through ``FurokuyaService`` in a worker thread. Its result comes back
to the window's thread, which shows it and then reads the state of that game again.
"""

from __future__ import annotations

import logging
import sys
import threading
from typing import Any, Callable, Dict, Optional, cast

from .. import backup_choice
from ..ipc_service import BUILD_MISMATCH_ERROR_CODE
from ..swap_recovery import game_folder_exists
from ..types import BACKUP_FULL, BACKUP_LIGHT, GameData, LibraryGame, PatchData, Progress
from . import closing, dialogs, jobs, outside
from .action_state import BUSY_MESSAGE, LAUNCHING_MESSAGE, game_action_blocked, show_busy, steam_validate_started
from .mixin_host import MixinHost
from .outcomes import handle_refusal, show_notes
from .patch_run import PatchRun
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_TEXT_MUTED, COLOR_WARNING

logger = logging.getLogger(__name__)


class GameJobs(MixinHost):
    """The part of the window that starts them. The window has the status line, the page and the jobs."""

    _game_starting: bool

    def _status_log(self, message: str) -> None:
        """Mirror an engine log line onto the footer from a worker thread."""

        def _show() -> None:
            self.lbl_status.configure(text=f"{jobs.CLOSING_MESSAGE} {message}" if jobs.closing(self) else message)

        self.run_on_main_thread(_show)

    def _patch_log(self, message: str) -> None:
        """Worker thread: a log line of the patch. Those with numbers go to the page of the game."""
        if isinstance(message, Progress):
            self.run_on_main_thread(lambda: self._patch_moved_on(message))
        else:
            self._status_log(message)

    def _stdout_is_tty(self) -> bool:
        stdout = sys.stdout
        isatty = getattr(stdout, "isatty", None)
        if not callable(isatty):
            return False
        try:
            return bool(isatty())
        except Exception:
            return False

    def _mutation_detail(self, result: Dict[str, Any], fallback: str) -> str:
        error = result.get("error")
        if error:
            return str(error)
        notes = result.get("notes") or []  # shown on their own
        logs = [line for line in result.get("logs") or [] if line not in notes]
        if logs and str(logs[-1]).strip():
            return str(logs[-1]).strip()
        return fallback

    def _mutation_failure_text(self, title: str, detail: str) -> str:
        """Footer line for a failed apply, rollback, or Steam restore."""
        cleaned = " ".join((detail or "").split())
        if cleaned and cleaned.casefold() != title.casefold():
            body = f"{title}: {cleaned}"
        else:
            body = title
        return f"{body}. {self._where_to_look()}"

    def _where_to_look(self) -> str:
        return "Check the terminal." if self._stdout_is_tty() else "See ~/.local/share/furokuya/furokuya.log."

    def _is_followed(self, run: PatchRun) -> bool:
        """The user has the page of this patch in front of them, so it can say how it went."""
        return self._game_page is not None and self._game_page.run is run and self._settings_page is None

    def _patch_failed(self, run: PatchRun, detail: str) -> None:
        """Main thread. The page says so when it is open. Otherwise a dialog does."""
        title = "Patch Failed"
        run.worked, run.problem, run.more = False, detail.strip() or title, self._where_to_look()
        followed = self._is_followed(run)
        self._patch_result = run if followed else None
        self._show_mutation_failure(title, detail, on_page=followed)

    def _patch_worked(self, run: PatchRun) -> None:
        """Main thread. The page says so after the look at the game that follows."""
        run.worked = True
        self._patch_result = run if self._is_followed(run) else None
        self._mutation_succeeded(f"Patched {run.name}.", app_id=run.app_id)

    def _show_mutation_failure(self, title: str, detail: str, on_page: bool = False) -> None:
        """A failed patch or restore: a dialog, the footer, and the game's status as it is now.

        It may have changed files before it failed, or been rolled back. ``on_page``: the page of the game
        tells the user, and neither the dialog nor the footer has to.
        """
        closing.keep_open(self)
        self._stop_progress()
        self._show_run(None)
        text = "" if on_page else self._mutation_failure_text(title, detail)
        self.lbl_status.configure(text=text, text_color=COLOR_ERROR)
        if not on_page:
            dialogs.notify(self, title, detail.strip() or text, level="error")
        if self._all_supported_games:
            jobs.expect_rescan(self, (text, COLOR_ERROR))
            self._refresh_after_action()

    def _mutation_succeeded(self, message: str, warning: bool = False, app_id: Optional[str] = None) -> None:
        """Show the result of a game action, then re-read its status and rebuild the open page.

        Game actions stay blocked until that refresh lands, so a second press
        cannot act on the old state. The message is shown again afterwards
        because the refresh writes its own footer line. The refresh is narrow
        (see ``_refresh_after_action``), not a library scan.
        """
        self._stop_progress()
        if warning:
            closing.keep_open(self)
        color = COLOR_WARNING if warning else COLOR_SUCCESS
        self.lbl_status.configure(text=message, text_color=color)
        jobs.expect_rescan(self, (message, color))
        self._action_app_id = str(app_id or getattr(self, "_selected_app_id", None) or "") or None
        self.after(2000, self._refresh_after_action)

    def _start_mutation(self, task: Callable[[], None]) -> None:
        """Run one install mutation. A second click while it runs is refused with a note.

        The job lasts until the main thread has handled everything the task
        handed to it (see ``jobs``).
        """
        if jobs.busy(self) or jobs.closing(self):
            show_busy(self, BUSY_MESSAGE if jobs.busy(self) else jobs.CLOSING_MESSAGE)
            return
        self._patch_result = None  # the game is about to change again
        job = jobs.begin(self)

        def _finished() -> None:
            jobs.finished(self, job)
            outside.forget_waiting(self)
            closing.close_if_done(self)

        def _run() -> None:
            try:
                task()
            finally:
                # Queued behind the results of the task, and before the flag drops.
                self.run_on_main_thread(_finished)
                job.release(self)

        try:
            threading.Thread(target=_run, daemon=True).start()
        except Exception:
            jobs.finished(self, job)
            raise

    def run_patch(self, game_data: LibraryGame, patch_data: Optional[PatchData], **confirmed: Any):
        """Executes patch installation on a background worker thread.

        ``confirmed`` are parameters of ``FurokuyaService.apply_patch`` the user said yes to.
        """
        if game_action_blocked(self):
            return
        name = game_data.get("name", "")
        install_path = game_data.get("path")
        if not game_data.get("is_installed", True) or not install_path or not game_folder_exists(install_path):
            dialogs.notify(
                self,
                "Game not installed",
                f"'{name}' is not currently installed on this device.\n\nInstall the game in Steam before applying the patch.",
                level="warning",
            )
            self.lbl_status.configure(text=f"Cannot patch '{name}': Game not installed.", text_color=COLOR_ERROR)
            return

        jobs.announce(self, f"Patching {name}...")

        app_id = str((patch_data or {}).get("steam_app_id") or game_data.get("steam_app_id") or "")
        self._action_app_id = app_id or None
        actions = (patch_data or {}).get("actions") or []
        run = PatchRun(
            app_id, name, self._will_have_backup(game_data, confirmed.get("backup")),
            any(action.get("type") == "run_proton_executable" for action in actions),
        )

        def _patch_task():
            try:
                result = self.service.apply_patch(
                    app_id,
                    game_data=cast(GameData, game_data),
                    patch_data=patch_data,
                    log_callback=self._patch_log,
                    **confirmed,
                )
                if handle_refusal(
                    self,
                    result,
                    name,
                    lambda **more: self.run_patch(game_data, patch_data, **{**confirmed, **more}),
                ):
                    return
                if not result.get("success"):
                    show_notes(self, result)
                    raise RuntimeError(self._mutation_detail(result, "Patch failed"))
                self.run_on_main_thread(lambda: self._patch_worked(run))
                show_notes(self, result)
            except Exception as exc:
                logger.error("Patch task failed", exc_info=True)
                detail = str(exc)
                self.run_on_main_thread(lambda: self._patch_failed(run, detail))
            finally:
                self.run_on_main_thread(lambda: self._run_over(run))

        self._show_run(run)
        self._start_mutation(_patch_task)

    def _will_have_backup(self, game_data: LibraryGame, answer: Optional[str]) -> bool:
        """Whether the page lists the backup as a step of this patch."""
        status = game_data.get("status_info") or {}
        if status.get("has_clean_backup"):
            return True
        choice = answer or backup_choice.chosen(self.config_manager.config, bool(game_data.get("is_non_steam")))
        if choice in (backup_choice.ASK, BACKUP_LIGHT):  # not of a game that is patched already
            return not status.get("is_patched")
        return choice == BACKUP_FULL

    def run_rollback(self, game_data: LibraryGame, allow_build_mismatch: bool = False, **confirmed: bool):
        """Restores a game from local backup on a background worker thread.

        If Steam updated the game after the backup was taken, the service
        refuses and ``_offer_build_mismatch_choice`` asks what to do. ``confirmed``
        are further parameters of ``FurokuyaService.restore_backup`` the user said yes to.
        """
        if game_action_blocked(self):
            return
        name = game_data.get("name", "")
        install_path = game_data.get("path")
        if not game_data.get("is_installed", True) or not install_path or not game_folder_exists(install_path):
            dialogs.notify(self, "Game not installed", f"'{name}' is not installed.", level="warning")
            return

        jobs.announce(self, f"Restoring original {name} from backup...")

        app_id = str(game_data.get("steam_app_id") or "")
        self._action_app_id = app_id or None

        def _rollback_task():
            try:
                result = self.service.restore_backup(
                    app_id,
                    game_data=cast(GameData, game_data),
                    log_callback=self._status_log,
                    allow_build_mismatch=allow_build_mismatch,
                    **confirmed,
                )
                if result.get("error_code") == BUILD_MISMATCH_ERROR_CODE and not allow_build_mismatch:
                    # Nothing changed and this task is done.
                    jobs.release(self)
                    self.run_on_main_thread(
                        lambda: self._offer_build_mismatch_choice(game_data, result)
                    )
                    return
                if handle_refusal(
                    self,
                    result,
                    name,
                    lambda **more: self.run_rollback(
                        game_data, **{"allow_build_mismatch": allow_build_mismatch, **confirmed, **more}
                    ),
                ):
                    return
                if not result.get("success"):
                    show_notes(self, result)
                    raise RuntimeError(self._mutation_detail(result, "Rollback failed"))
                warning = bool(result.get("warning"))
                text = (
                    f"Restored the backup of {name}, which already held patched files."
                    if warning else f"Restored the original files of {name} from the backup."
                )
                self.run_on_main_thread(
                    lambda: self._mutation_succeeded(text, warning=warning, app_id=app_id)
                )
                show_notes(self, result)
            except Exception as exc:
                logger.error(f"ROLLBACK ERROR: {exc}", exc_info=True)
                detail = str(exc)
                self.run_on_main_thread(
                    lambda message=detail: self._show_mutation_failure("Rollback Failed", message)
                )

        self._start_mutation(_rollback_task)

    def _offer_build_mismatch_choice(self, game_data: LibraryGame, result: Dict[str, Any]) -> None:
        """Steam updated the game after the backup: offer Restore via Steam, or
        restore the older backup only after a second, explicit confirm."""
        jobs.over(self)  # the choice may start the next one
        closing.keep_open(self)
        self._stop_progress()
        name = game_data.get("name", "")
        backup_build = result.get("backup_build") or "?"
        installed_build = result.get("installed_build") or "?"
        self.lbl_status.configure(
            text=f"Restore of {name} stopped: the backup is from an older Steam build.",
            text_color=COLOR_ERROR,
        )
        def _restore_anyway(confirmed: bool) -> None:
            if confirmed:
                self.run_rollback(game_data, allow_build_mismatch=True)

        def _chosen(choice: Any) -> None:
            if choice == "steam":
                self.run_steam_restore(game_data)
            elif choice == "backup":
                dialogs.confirm(
                    self,
                    "Restore older backup anyway?",
                    f"Restore the backup of '{name}' from build {backup_build} over build "
                    f"{installed_build}?\n\nOnly do this if you know the older files work.",
                    _restore_anyway,
                    yes_text="Restore anyway",
                    danger=True,
                )

        dialogs.choose(
            self,
            "Backup is from an older version",
            f"Steam updated '{name}' after this backup was taken "
            f"(backup build {backup_build}, installed build {installed_build}).\n\n"
            "Restoring the backup would put old files over the new version, and the "
            "game may not start.\n\n"
            "Restore via Steam re-downloads the original files of the current version.",
            [
                ("Restore via Steam", "steam"),
                *([("Restore older backup…", "backup")] if len(result.get("actions") or [1, 2]) > 1 else []),
                ("Cancel", None),
            ],
            _chosen,
            level="warning",
        )

    def run_steam_restore(
        self,
        game_data: LibraryGame,
        patch_data: Optional[PatchData] = None,
        app_id: Optional[str] = None,
        **confirmed: bool,
    ):
        """Restores original vanilla game files via Steam depot redownload.

        The game page asks for confirmation before it calls this. ``game_data``
        is not changed: the resolved app id goes into a copy. ``confirmed`` are
        parameters of ``FurokuyaService.restore_via_steam`` the user said yes to.
        """
        if game_action_blocked(self):
            return
        install_path = game_data.get("path")
        if not game_data.get("is_installed", True) or not install_path or not game_folder_exists(install_path):
            dialogs.notify(
                self, "Game not installed", f"'{game_data.get('name', 'Game')}' is not installed.", level="warning"
            )
            return

        resolved_app_id = app_id or game_data.get("steam_app_id")
        if not resolved_app_id and hasattr(self, "_all_supported_games"):
            for aid, gd in self._all_supported_games.items():
                if gd is game_data or (gd.get("path") and gd.get("path") == game_data.get("path")):
                    resolved_app_id = aid
                    break

        restore_data = cast(GameData, dict(game_data))
        if resolved_app_id:
            restore_data["steam_app_id"] = str(resolved_app_id)
            if patch_data is None and hasattr(self, "repo") and self.repo.available_patches:
                patch_data = self.repo.available_patches.get(str(resolved_app_id))

        jobs.announce(self, f"Restoring original {game_data.get('name', 'Game')} via Steam...")

        name = game_data.get("name", "Game")
        self._action_app_id = str(resolved_app_id or "") or None

        def _steam_task():
            try:
                result = self.service.restore_via_steam(
                    str(resolved_app_id or ""),
                    game_data=restore_data,
                    patch_data=patch_data,
                    log_callback=self._status_log,
                    **confirmed,
                )
                if handle_refusal(
                    self,
                    result,
                    name,
                    lambda **more: self.run_steam_restore(game_data, patch_data, app_id, **{**confirmed, **more}),
                ):
                    return
                if not result.get("success"):
                    if steam_validate_started(result):
                        # Steam is repairing the game; only some patch files
                        # could not be removed. That is a warning, not a failure.
                        detail = self._mutation_detail(result, "some patch files may be left in the game folder")
                        self.run_on_main_thread(
                            lambda d=detail: self._mutation_succeeded(
                                f"Steam is restoring {name}, with a warning: {d}",
                                warning=True,
                                app_id=str(resolved_app_id or "") or None,
                            )
                        )
                        show_notes(self, result)
                        return
                    show_notes(self, result)
                    raise RuntimeError(self._mutation_detail(result, "Steam restore failed"))
                self.run_on_main_thread(
                    lambda: self._mutation_succeeded(
                        f"Steam is restoring the original files of {name}.",
                        app_id=str(resolved_app_id or "") or None,
                    )
                )
                show_notes(self, result)
            except Exception as exc:
                logger.error(f"STEAM RESTORE ERROR: {exc}", exc_info=True)
                detail = str(exc)
                self.run_on_main_thread(
                    lambda message=detail: self._show_mutation_failure("Steam Restore Failed", message)
                )

        self._start_mutation(_steam_task)

    def run_play(self, app_id: str, game_data: LibraryGame) -> None:
        """Start the game through Steam, as Steam's own Play button does."""
        from ..steam_play import play

        # As in run_luna_launch: no job or wait for Steam may meet a game that starts.
        if game_action_blocked(self):
            return
        if self._game_starting:
            show_busy(self, LAUNCHING_MESSAGE)
            return
        name, data = game_data.get("name", "the game"), dict(game_data)
        self._game_starting = True
        self.lbl_status.configure(text=f"Starting {name}…", text_color=COLOR_TEXT_MUTED)

        def _show(problem: str) -> None:
            self._game_starting = False
            if problem:
                self.lbl_status.configure(text=problem, text_color=COLOR_ERROR)
                dialogs.notify(self, f"{name} was not started", problem, level="error")
            elif not jobs.busy(self):  # the footer is about something else by now
                self.lbl_status.configure(text=f"Steam is starting {name}.", text_color=COLOR_SUCCESS)

        def _start() -> None:
            problem = ""
            try:
                play(app_id, data)
            except Exception as exc:
                logger.error("The game could not be started: %s", exc, exc_info=True)
                problem = str(exc) or "Steam could not be asked to start the game."
            finally:
                self.run_on_main_thread(lambda: _show(problem))

        threading.Thread(target=_start, name="FurokuyaPlay", daemon=True).start()

    def run_luna_launch(self, app_id: str, game_data: LibraryGame):
        """Start the game and schedule LunaTranslator through the Furokuya wrapper."""
        from ..luna import launch_disabled_reason, launch_game_with_luna, wait_for_skip_reason

        # A patch or restore must not meet a running game, and while Furokuya waits
        # for Steam to exit, starting the game through Steam would race that.
        if game_action_blocked(self):
            return
        name = game_data.get("name", "game")
        if getattr(self, "_game_starting", False):
            show_busy(self, LAUNCHING_MESSAGE)
            return
        data = dict(game_data)
        self._game_starting = True
        self.lbl_status.configure(text=f"Starting {name} with LunaTranslator…", text_color=COLOR_TEXT_MUTED)

        def _show(problem: str) -> None:
            self._game_starting = False
            if problem:
                self.lbl_status.configure(text=problem, text_color=COLOR_ERROR)
                dialogs.notify(self, "LunaTranslator", problem, level="error")
            else:
                self.lbl_status.configure(
                    text=f"Launching {name} with LunaTranslator…", text_color=COLOR_SUCCESS
                )

        def _launch() -> None:
            # The checks look up the Proton prefix (libraryfolders.vdf) and
            # protontricks, so they run here rather than on the main thread.
            problem = ""
            launched = None
            try:
                problem = launch_disabled_reason(app_id, data) or ""
                if not problem:
                    launched = launch_game_with_luna(app_id, data)
            except Exception as exc:
                logger.error("LunaTranslator launch failed: %s", exc, exc_info=True)
                problem = str(exc) or "LunaTranslator could not be started."
            finally:
                self.run_on_main_thread(lambda: _show(problem))
            skipped = wait_for_skip_reason(launched)
            if skipped:
                self.run_on_main_thread(lambda: _show_skipped(f"LunaTranslator was not started for {name}: {skipped}"))

        def _show_skipped(text: str) -> None:
            if jobs.busy(self) or self._game_starting:  # the footer is about something else by now
                logger.warning("%s", text)
            else:
                self.lbl_status.configure(text=text, text_color=COLOR_ERROR)
            dialogs.notify(self, "LunaTranslator", text, level="error")

        threading.Thread(target=_launch, name="FurokuyaLunaLaunch", daemon=True).start()
