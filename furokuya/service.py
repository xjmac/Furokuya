"""What the window does to a game: patch it, restore it, and tell which games belong in the library."""

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, cast

from .version import APP_NAME
from .config_manager import ConfigManager, SettingsSnapshot, config_snapshot
from .steam_scanner import SteamScanner
from .patch_repository import PatchRepository
from .backup_manager import BackupManager
from .patch_execution import STEAM_VALIDATE_STARTED_MESSAGE, PatchExecutionEngine
from .install_lock import InstallLockTimeout, install_lock
from .exceptions import (
    BackupBuildMismatchError, BackupDamagedError, BackupUnreadableError, GameRunningError, NotASteamGameError,
    NotEnoughSpaceError, PatchSourceError, SteamBusyError, SteamUpdateUnfinishedError,
)
from . import backup_choice, install_folder
from .vndb_scanner import VNDBScanner
from .types import BACKUP_FULL, BACKUP_LIGHT, BACKUP_NONE, GameData, PatchData, UserNote

logger = logging.getLogger(__name__)

# ``error_code`` of a restore refused because Steam updated the game after the backup.
BUILD_MISMATCH_ERROR_CODE = "backup_build_mismatch"
# ``error_code`` of a patch or restore refused because the game is running.
GAME_RUNNING_ERROR_CODE = "game_running"
# ``error_code`` values for the folder of a non-Steam game: shared with other
# things (never used), or not confirmed by the user in the window yet.
FOLDER_REFUSED_ERROR_CODE = "game_folder_refused"
FOLDER_UNCONFIRMED_ERROR_CODE = "game_folder_unconfirmed"
# ``error_code`` of an apply when the patch folder or share cannot be read now.
PATCH_SOURCE_ERROR_CODE = "patch_source_unavailable"
# ``error_code`` of an apply or restore refused because the backup is damaged, or
# because its folder cannot be read.
BACKUP_DAMAGED_ERROR_CODE = "backup_damaged"
BACKUP_UNREADABLE_ERROR_CODE = "backup_unreadable"
# ``error_code`` of an apply that has to know first which backup to save.
BACKUP_CHOICE_ERROR_CODE = "backup_choice_needed"
# ``error_code`` of a Restore via Steam of a game that is not from Steam.
NOT_A_STEAM_GAME_ERROR_CODE = "not_a_steam_game"
# ``error_code`` of an apply or restore refused because a drive is too full. ``drives`` has the numbers.
NOT_ENOUGH_SPACE_ERROR_CODE = "not_enough_space"
# ``error_code`` values of an apply or restore refused because Steam is updating or
# checking the game right now, or has not finished it.
STEAM_UPDATING_ERROR_CODE = "steam_updating"
STEAM_UPDATE_UNFINISHED_ERROR_CODE = "steam_update_unfinished"
# Refusals that need nothing but their code.
_REFUSALS = {
    BackupDamagedError: BACKUP_DAMAGED_ERROR_CODE,
    BackupUnreadableError: BACKUP_UNREADABLE_ERROR_CODE,
    NotASteamGameError: NOT_A_STEAM_GAME_ERROR_CODE,
    SteamBusyError: STEAM_UPDATING_ERROR_CODE,
    SteamUpdateUnfinishedError: STEAM_UPDATE_UNFINISHED_ERROR_CODE,
}
# Refusals the user may overrule: the parameter that does it, and what they have to know before.
_CONFIRMABLE = {
    NOT_ENOUGH_SPACE_ERROR_CODE: (
        "ignore_space",
        "Furokuya can only estimate this. If the drive does fill up, the change is undone and the game stays as it "
        "is. Try anyway?",
    ),
    STEAM_UPDATE_UNFINISHED_ERROR_CODE: (
        "ignore_update",
        "The game may not work until Steam has finished, and a backup made now may miss files. Try anyway?",
    ),
}
# ``warning_code`` of a Steam restore that started validation but left files behind.
STEAM_RESTORE_LEFTOVERS_WARNING = "steam_restore_leftovers"
# ``warning_code`` of a restore from a backup that already held patched files.
BACKUP_NOT_ORIGINAL_WARNING = "backup_not_original"

# ``error_code`` of an action that never began, because another one on the same game did not end.
INSTALL_BUSY_ERROR_CODE = "install_busy"
# How long an action waits for another one on the same game.
_LOCK_WAIT_SECONDS = 900.0
_LOCK_WAIT_MESSAGE = "Waiting for another Furokuya action on this game to finish..."


class FurokuyaService:
    """Patches and restores games. Nothing here opens a dialog: a refusal is in the result, with an ``error_code``."""

    def __init__(self, config_manager: Optional[ConfigManager] = None):
        self.config_manager = config_manager or ConfigManager()
        self.steam_scanner = SteamScanner()
        self.repo = PatchRepository(self.config_manager)
        self.vndb_scanner = VNDBScanner()
        self._title_keys: Optional[Tuple[tuple, set[str]]] = None  # for the state of the list from VNDB

    def _vn_info_for(self, app_id: str) -> Dict[str, Any]:
        """Bundled or cached VNDB record for one app. Cache wins when it is a VN."""
        info: Dict[str, Any] = {}
        bundled = self.vndb_scanner.bundled_db.get(app_id)
        if isinstance(bundled, dict) and bundled.get("is_vn"):
            info = bundled
        cached = self.vndb_scanner.cache.get(app_id)
        if isinstance(cached, dict) and cached.get("is_vn"):
            info = cached
        return info

    @staticmethod
    @lru_cache(maxsize=65536)  # the catalog has over 10,000 games, and every shortcut is compared with all of them
    def _normalize_library_title(value: object) -> str:
        return "".join(ch for ch in str(value or "").casefold() if ch.isalnum())

    def _catalog_title_keys(self) -> set[str]:
        """Normalized titles of the visual novels VNDB knows on Steam."""
        state = self.vndb_scanner.catalog_state()
        if self._title_keys is not None and self._title_keys[0] == state:
            return self._title_keys[1]
        keys: set[str] = set()
        for source in (self.vndb_scanner.bundled_db, self.vndb_scanner.cache):
            if not isinstance(source, dict):
                continue
            for entry in list(source.values()):  # another thread may add one
                if not isinstance(entry, dict):
                    continue
                if not entry.get("is_vn"):
                    continue
                for field in ("vn_title", "steam_title"):
                    normalized = self._normalize_library_title(entry.get(field))
                    if len(normalized) >= 4:
                        keys.add(normalized)
        self._title_keys = (state, keys)
        return keys

    def shortcut_title(self, gdata: Dict[str, Any]) -> str:
        """The name of a non-Steam game. Steam names one after its file until it can get its title."""
        name = str(gdata.get("name") or "")
        if name and name == Path(str(gdata.get("exe_path") or "")).name:
            return str(self.config_manager.added_shortcuts().get(str(gdata.get("shortcut_app_id"))) or name)
        return name

    def _include_in_library(
        self,
        gdata: Dict[str, Any],
        vn_info: Dict[str, Any],
        patch_data: Optional[PatchData],
    ) -> bool:
        """List every game VNDB knows as a visual novel, with or without a known patch.

        A DLC that only patches a novel has its own Steam id, but is no game of its own.
        A file in the patch folder does not make a regular Steam game a visual
        novel. A non-Steam shortcut is listed when Furokuya added it, or when its name
        is a catalog title.
        """
        if gdata.get("is_non_steam"):
            gname = str(gdata.get("name") or "").strip()
            lowered = gname.casefold()
            if not lowered:
                return False
            if lowered == APP_NAME.casefold():
                return False
            return (
                bool(gdata.get("made_by_furokuya"))
                or str(gdata.get("shortcut_app_id") or "") in self.config_manager.added_shortcuts()
                or self._normalize_library_title(gname) in self._catalog_title_keys()
            )
        if not vn_info.get("is_vn"):
            return False
        # Steam installs a DLC into the folder of its game, so what is installed is a game.
        return bool(gdata.get("is_installed", True)) or not vn_info.get("is_addon")

    @staticmethod
    def changed_by_furokuya(install_path: Any) -> bool:
        """True when the game folder holds a patch Furokuya applied, or a backup of Furokuya."""
        if not install_path or not os.path.isdir(install_path):
            return False
        return os.path.exists(os.path.join(install_path, ".patch_applied.json")) or (
            BackupManager.backup_status(install_path).exists
        )

    def _use_provided_game(self, game_data: GameData) -> GameData:
        """Copy a caller-supplied game record and fill a missing library root."""
        resolved = dict(game_data)
        if resolved.get("library_path") in (None, ""):
            resolved["library_path"] = ""
        return cast(GameData, resolved)

    def _folder_refusal(self, game_data: GameData) -> Optional[Dict[str, Any]]:
        """Result that refuses a non-Steam game's folder, or None when it may be used.

        Steam tells only the executable of such a game. The folder around it is
        used when nothing else is known to live there and the user confirmed it.
        """
        path = game_data.get("path")
        if not game_data.get("is_non_steam") or not path:
            return None
        folder = str(path)
        name = game_data.get("name") or "this game"
        reason = install_folder.refusal_reason(game_data, self.steam_scanner.get_installed_games())
        if reason:
            error = (
                f"Furokuya does not patch or restore {name} in {folder}, because {reason}. A patch or "
                "restore changes the whole folder. Move the game into a folder of its own and "
                "update its shortcut in Steam."
            )
            code = FOLDER_REFUSED_ERROR_CODE
        elif not install_folder.is_confirmed(self.config_manager.config, path):
            error = (
                f"It is not confirmed yet that {folder} holds only {name}. Open the game in the "
                "Furokuya window and apply or restore it there once to confirm the folder."
            )
            code = FOLDER_UNCONFIRMED_ERROR_CODE
        else:
            return None
        logger.warning("Refused the folder of a non-Steam game: %s", code)
        return {"success": False, "error": error, "error_code": code, "folder": folder, "logs": []}

    def _run_mutation(
        self,
        install_path: str,
        log_callback: Optional[Callable[[str], None]],
        operation: Callable[[Callable[[str], None]], Any],
    ) -> Dict[str, Any]:
        """Hold the per-install lock around one engine call and collect logs.

        A busy lock is polled: the wait is logged, and ends with ``error_code``
        ``install_busy`` after ``_LOCK_WAIT_SECONDS``. The engine is not called then.
        Log lines the user has to see (``UserNote``) are also returned in ``notes``,
        when there are any, also with a refusal or a failure.
        """
        if not install_path:
            return {"success": False, "error": "Game install path is missing", "logs": []}

        logs: list[str] = []
        notes: list[str] = []

        def _log(message: str) -> None:
            logs.append(str(message))
            if isinstance(message, UserNote):
                notes.append(str(message))
            if log_callback is not None:
                log_callback(message)

        def _refused(error: object, code: str = "", **fields: Any) -> Dict[str, Any]:
            result = {"success": False, "error": str(error), **({"error_code": code} if code else {}), **fields}
            return _with_logs(result)

        def _with_logs(result: Dict[str, Any]) -> Dict[str, Any]:
            result["logs"] = logs
            if notes:
                result["notes"] = notes
            return result

        try:
            with install_lock(
                Path(install_path),
                timeout=_LOCK_WAIT_SECONDS,
                on_wait=lambda: _log(_LOCK_WAIT_MESSAGE),
            ):
                success = operation(_log)
        except InstallLockTimeout:
            _log("Gave up: another action on this game is still running.")
            return _refused(
                "Another Furokuya action on this game is still running; try again later", INSTALL_BUSY_ERROR_CODE
            )
        except BackupBuildMismatchError as exc:
            # Not a crash: the caller offers Restore via Steam or a confirmed retry.
            logger.warning("Restore refused: %s", exc)
            return _refused(
                exc, BUILD_MISMATCH_ERROR_CODE, backup_build=exc.backup_build, installed_build=exc.installed_build,
                can_overrule=exc.can_overrule,
            )
        except PatchSourceError as exc:
            logger.error("The patch could not be read: %s", exc)
            return _refused(exc, PATCH_SOURCE_ERROR_CODE)
        except GameRunningError as exc:
            logger.warning("Refused while the game is running: %s", exc)
            return _refused(exc, GAME_RUNNING_ERROR_CODE, programs=list(exc.programs))
        except NotEnoughSpaceError as exc:
            logger.warning("Refused: %s", exc)
            return _refused(exc, NOT_ENOUGH_SPACE_ERROR_CODE, drives=exc.drives)
        except tuple(_REFUSALS) as exc:
            logger.warning("Refused: %s", exc)
            return _refused(exc, _REFUSALS[type(exc)])
        except Exception as exc:
            logger.error("FurokuyaService mutation failed: %s", exc, exc_info=True)
            return _refused(exc)
        return _with_logs({"success": bool(success)})

    @staticmethod
    def _given(**confirmed: bool) -> Dict[str, Any]:
        """Only those confirmations that were given."""
        return {name: True for name, given in confirmed.items() if given}

    @staticmethod
    def _offer_anyway(result: Dict[str, Any], method: str, app_id: str, confirmed: Dict[str, Any]) -> Dict[str, Any]:
        """Add to a refusal that the user may overrule how to do that, in ``actions``."""
        overrule = _CONFIRMABLE.get(str(result.get("error_code")))
        if overrule is not None:
            param, question = overrule
            result["actions"] = [{
                "id": "try_anyway",
                "label": "Try anyway",
                "method": method,
                "params": {"app_id": app_id, **confirmed, param: True},
                "confirm": question,
                "recommended": False,
            }]
        return result

    def apply_patch(
        self,
        app_id: str,
        game_data: GameData,
        patch_data: Optional[PatchData],
        log_callback: Optional[Callable[[str], None]] = None,
        ignore_space: bool = False,
        ignore_update: bool = False,
        backup: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Apply ``patch_data`` to the game ``game_data``.

        ``ignore_space`` True is for a user who wants to try although a drive
        seems too full (``error_code`` ``not_enough_space``), ``ignore_update``
        for one who does not want to wait for Steam to finish the game
        (``steam_update_unfinished``). ``backup`` is the user's answer to
        what is saved first (``BACKUP_KINDS``). Without one the setting counts,
        and when that says to ask, nothing is done (``backup_choice_needed``).
        """
        confirmed = self._given(ignore_space=ignore_space, ignore_update=ignore_update)
        # One set of settings for the whole job. The game can be busy for minutes, and
        # another folder or login by then does not fit the patch that was chosen.
        settings = config_snapshot(self.config_manager)
        if not patch_data:
            return {"success": False, "error": f"No patch available for app {app_id}"}
        game_data = self._use_provided_game(game_data)

        refusal = self._folder_refusal(game_data)
        if refusal is not None:
            return refusal
        install_path = str(game_data.get("path") or "")

        non_steam = bool(game_data.get("is_non_steam"))
        answer = backup
        if answer is None and install_path:
            answer = backup_choice.decided(settings, non_steam, install_path)
            if answer is None:
                return self._ask_for_backup(str(app_id), non_steam, install_path, confirmed)
        kind = answer or BACKUP_NONE

        def _apply(_log: Callable[[str], None]) -> bool:
            return PatchExecutionEngine.apply_patch(
                game_data, patch_data, SettingsSnapshot(settings), log_callback=_log,
                backup=kind, **confirmed
            )

        result = self._run_mutation(install_path, log_callback, _apply)
        if backup is not None:
            confirmed["backup"] = backup
        return self._offer_anyway(result, "apply_patch", str(app_id), confirmed)

    @staticmethod
    def _ask_for_backup(
        app_id: str, non_steam: bool, install_path: str, confirmed: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Nothing was done: the user has to say first which backup to save."""
        asked = backup_choice.question(non_steam, install_path)
        text = asked.pop("text")

        def _action(label: str, saved: str) -> Dict[str, Any]:
            return {
                "id": f"backup_{saved}",
                "label": label,
                "method": "apply_patch",
                "params": {"app_id": app_id, **confirmed, "backup": saved},
                "confirm": text,
                "recommended": saved == backup_choice.suggested(non_steam),
            }

        return {
            "success": False,
            "error": text,
            "error_code": BACKUP_CHOICE_ERROR_CODE,
            "is_non_steam": non_steam,
            **asked,
            "actions": [
                _action("No backup", BACKUP_NONE),
                _action("Light backup", BACKUP_LIGHT),
                _action("Full backup", BACKUP_FULL),
            ],
            "logs": [],
        }

    def restore_backup(
        self,
        app_id: str,
        game_data: GameData,
        log_callback: Optional[Callable[[str], None]] = None,
        allow_build_mismatch: bool = False,
        ignore_space: bool = False,
        ignore_update: bool = False,
    ) -> Dict[str, Any]:
        """Rolls back a game to its clean pre-patch backup state.

        A backup from an older Steam build is refused with ``error_code``
        ``backup_build_mismatch`` unless ``allow_build_mismatch`` is True, which
        a caller passes only after the user confirmed. ``ignore_space`` and
        ``ignore_update`` are as for ``apply_patch``.
        """
        confirmed = self._given(ignore_space=ignore_space, ignore_update=ignore_update)
        game_data = self._use_provided_game(game_data)

        refusal = self._folder_refusal(game_data)
        if refusal is not None:
            return refusal
        install_path = str(game_data.get("path") or "")
        result = self._run_mutation(
            install_path,
            log_callback,
            lambda _log: PatchExecutionEngine.rollback_patch(
                game_data, log_callback=_log, allow_build_mismatch=allow_build_mismatch, **confirmed
            ),
        )
        if result.get("error_code") == BUILD_MISMATCH_ERROR_CODE:
            actions = self._build_mismatch_actions(str(app_id))
            result["actions"] = actions if result.pop("can_overrule") else actions[:1]
        elif result.get("success"):
            backup = BackupManager.backup_status(install_path)
            if backup.exists and not backup.clean:
                result["warning"] = True
                result["warning_code"] = BACKUP_NOT_ORIGINAL_WARNING
                result["warning_message"] = (
                    "The backup is back, but the game already held patched files when it was made. "
                    + ("Install the game again" if game_data.get("is_non_steam") else "Use Restore via Steam")
                    + " to get the original files."
                )
        if allow_build_mismatch:
            confirmed["allow_build_mismatch"] = True
        return self._offer_anyway(result, "restore_backup", str(app_id), confirmed)

    @staticmethod
    def _build_mismatch_actions(app_id: str) -> List[Dict[str, Any]]:
        """What is offered after ``backup_build_mismatch``; both need a confirm. A light backup has only the first."""
        return [
            {
                "id": "restore_via_steam",
                "label": "Restore via Steam",
                "method": "restore_via_steam",
                "params": {"app_id": app_id},
                "confirm": (
                    "Steam updated this game after the backup was made. Restore via Steam "
                    "removes the patch files and lets Steam download the original files of "
                    "the current version. Continue?"
                ),
                "recommended": True,
            },
            {
                "id": "restore_anyway",
                "label": "Restore the older backup anyway",
                "method": "restore_backup",
                "params": {"app_id": app_id, "allow_build_mismatch": True},
                "confirm": (
                    "The backup is from an older version of the game. Restoring it puts "
                    "older files back over the update, and the game may not start until "
                    "Steam verifies it. Restore the older files anyway?"
                ),
                "recommended": False,
            },
        ]

    def restore_via_steam(
        self,
        app_id: str,
        game_data: GameData,
        patch_data: Optional[PatchData] = None,
        log_callback: Optional[Callable[[str], None]] = None,
        ignore_space: bool = False,
    ) -> Dict[str, Any]:
        """Purges patch artifacts and initiates Steam validation for a game.

        ``ignore_space`` is as for ``apply_patch``.
        """
        confirmed = self._given(ignore_space=ignore_space)
        game_data = self._use_provided_game(game_data)

        refusal = self._folder_refusal(game_data)
        if refusal is not None:
            return {**refusal, "validate_started": False}
        install_path = str(game_data.get("path") or "")
        result = self._run_mutation(
            install_path,
            log_callback,
            lambda _log: PatchExecutionEngine.restore_via_steam(
                game_data,
                patch_data=patch_data,
                log_callback=_log,
                **confirmed,
            ),
        )
        started = any(
            str(line).strip() == STEAM_VALIDATE_STARTED_MESSAGE for line in result.get("logs") or []
        )
        result["validate_started"] = started
        if started and not result.get("success"):
            # Steam is repairing the game; only some patch files could not be
            # removed. The desktop window shows this as a warning, not a failure.
            result["warning"] = True
            result["warning_code"] = STEAM_RESTORE_LEFTOVERS_WARNING
            result["warning_message"] = (
                "Steam is restoring the original files, but some patch files could not be "
                "removed and may be left in the game folder. See the logs for the list."
            )
        return self._offer_anyway(result, "restore_via_steam", str(app_id), confirmed)
