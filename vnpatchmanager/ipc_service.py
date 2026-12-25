"""
Local IPC / JSON-RPC Service for VN Patch Manager.
Provides headless daemon operations for SteamOS Game Mode, Decky Loader plugins,
and local automation without requiring a GUI.
"""

import os
import json
import queue
import signal
import socket
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, cast

from .version import APP_NAME, APP_VERSION
from .config_manager import ConfigManager
from .steam_scanner import SteamScanner
from .patch_repository import PatchRepository
from .backup_manager import BackupManager, BackupStatus
from .patch_execution import STEAM_VALIDATE_STARTED_MESSAGE, PatchExecutionEngine
from .codec_fixer import CodecFixer
from .install_lock import InstallLockCancelled, InstallLockTimeout, install_lock
from .exceptions import (
    BackupBuildMismatchError, BackupDamagedError, BackupUnreadableError, GameRunningError, NotASteamGameError,
    NotEnoughSpaceError, PatchSourceError, SteamBusyError, SteamUpdateUnfinishedError,
)
from . import install_folder, steam_guard
from .vndb_scanner import VNDBScanner
from .types import GameData, PatchData, ScanGameSummary, UserNote
from .utils import ensure_private_cache_dir

logger = logging.getLogger(__name__)

# ``error_code`` of a restore refused because Steam updated the game after the backup.
BUILD_MISMATCH_ERROR_CODE = "backup_build_mismatch"
# ``error_code`` of a patch or restore refused because the game is running.
GAME_RUNNING_ERROR_CODE = "game_running"
# ``error_code`` values for the folder of a non-Steam game: shared with other
# things (never used), or not confirmed by the user in the window yet.
FOLDER_REFUSED_ERROR_CODE = "game_folder_refused"
FOLDER_UNCONFIRMED_ERROR_CODE = "game_folder_unconfirmed"
# ``error_code`` of an apply when the only patch may be for another game too.
PATCH_AMBIGUOUS_ERROR_CODE = "patch_ambiguous"
# ``error_code`` of an apply when the patch folder or share cannot be read now.
PATCH_SOURCE_ERROR_CODE = "patch_source_unavailable"
# ``error_code`` of an apply or restore refused because the backup is damaged, or
# because its folder cannot be read.
BACKUP_DAMAGED_ERROR_CODE = "backup_damaged"
BACKUP_UNREADABLE_ERROR_CODE = "backup_unreadable"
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
        "VNPM can only estimate this. If the drive does fill up, the change is undone and the game stays as it "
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

SOCKET_DIR_NAME = "vnpatchmanager"
SOCKET_FILE_NAME = "vnpm.sock"
RUN_USER_ROOT = Path("/run/user")

# Exit codes of ``vnpm --daemon``.
EXIT_ALREADY_RUNNING = 1
EXIT_REFUSED_ROOT = 2


def _private_runtime_dir(candidate: Optional[str], uid: int) -> Optional[Path]:
    """``candidate`` when it is an absolute directory owned by ``uid``."""
    if not candidate or not os.path.isabs(candidate):
        return None
    try:
        info = os.stat(candidate)
    except OSError:
        return None
    if not os.path.isdir(candidate) or info.st_uid != uid:
        return None
    return Path(candidate)


def default_socket_path(
    environ: Optional[Dict[str, str]] = None,
    euid: Optional[int] = None,
    home: Optional[Path] = None,
    run_user_root: Optional[Path] = None,
) -> Path:
    """Socket path of the daemon. The daemon and its clients use the same rule.

    1. When ``DECKY_USER_HOME`` names a home owned by another user (a Decky
       plugin backend running as root), that user's runtime directory
       ``/run/user/<uid>`` is used if it exists, else
       ``$DECKY_USER_HOME/.cache/vnpatchmanager/vnpm.sock``.
    2. Otherwise ``$XDG_RUNTIME_DIR/vnpatchmanager/vnpm.sock`` when that is a
       directory owned by the current user, then ``/run/user/<uid>`` the same
       way (a daemon started from a shell without ``XDG_RUNTIME_DIR``).
    3. Otherwise ``~/.cache/vnpatchmanager/vnpm.sock``.
    """
    env = os.environ if environ is None else environ
    uid = os.geteuid() if euid is None else euid
    run_root = RUN_USER_ROOT if run_user_root is None else run_user_root

    def _in(base: Path) -> Path:
        return base / SOCKET_DIR_NAME / SOCKET_FILE_NAME

    decky_home = env.get("DECKY_USER_HOME") or ""
    if decky_home and os.path.isabs(decky_home):
        try:
            owner = os.stat(decky_home).st_uid
        except OSError:
            owner = None
        if owner is not None and owner != uid:
            runtime = _private_runtime_dir(str(run_root / str(owner)), owner)
            if runtime is not None:
                return _in(runtime)
            return _in(Path(decky_home) / ".cache")

    for candidate in (env.get("XDG_RUNTIME_DIR"), str(run_root / str(uid))):
        runtime = _private_runtime_dir(candidate, uid)
        if runtime is not None:
            return _in(runtime)
    base_home = home if home is not None else Path.home()
    return _in(base_home / ".cache")


DEFAULT_SOCKET_PATH = default_socket_path()

_JOB_METHODS = frozenset({
    "scan_games",
    "apply_patch",
    "restore_backup",
    "restore_via_steam",
    "fix_codecs",
    "steam_changes_apply",
})
# Decky plugin side of the Steam change queue (docs/IPC.md, "Steam changes").
_STEAM_CLIENT_METHODS = frozenset({
    "steam_client_hello",
    "steam_changes_list",
    "steam_launch_options_compute",
    "steam_change_done",
    "steam_changes_status",
    "steam_failures_dismiss",
})
_FINISHED_JOB_CAP = 64
_INCOMING_JOB_CAP = 64
_TERMINAL_JOB_STATUSES = ("succeeded", "failed", "cancelled")

# Parameters of a job that say what the user confirmed.
_CONFIRM_PARAMS = {
    "apply_patch": ("ignore_space", "ignore_update"),
    "restore_backup": ("allow_build_mismatch", "ignore_space", "ignore_update"),
    "restore_via_steam": ("ignore_space",),
}

# ``error_code`` values of a mutation that never reached the engine.
CANCELLED_ERROR_CODE = "cancelled"
INSTALL_BUSY_ERROR_CODE = "install_busy"
# How long a mutation waits for another action on the same game.
_LOCK_WAIT_SECONDS = 900.0
_LOCK_WAIT_MESSAGE = "Waiting for another VNPM action on this game to finish..."

# Per-method time limit of one job, in seconds. A job past its limit is marked
# failed; its thread cannot be killed and finishes on its own. Until it has,
# every job that would start ends as install_busy.
DEFAULT_JOB_TIMEOUTS: Dict[str, Optional[float]] = {
    "scan_games": 900.0,
    "apply_patch": 4 * 3600.0,
    "restore_backup": 4 * 3600.0,
    "restore_via_steam": 4 * 3600.0,
    "fix_codecs": 300.0,
    "steam_changes_apply": 600.0,
}
# How long stop() waits for jobs that ran past their time limit.
DEFAULT_STOP_GRACE_SECONDS = 30.0
# How often the daemon looks whether waiting Steam changes can be applied now.
STEAM_CHECK_SECONDS = 30.0
# The daemon starts with the session, just like Steam: its first look comes
# when a Steam that starts at login is up and can be seen.
FIRST_STEAM_CHECK_SECONDS = 60.0
DEFAULT_MAX_REQUEST_BYTES = 1024 * 1024
DEFAULT_CLIENT_IDLE_TIMEOUT = 60.0
DEFAULT_MAX_CLIENTS = 16

# The job thread's cancel flag, read by VNPMService._run_mutation.
_JOB_CONTEXT = threading.local()


def _job_cancel_requested() -> bool:
    event = getattr(_JOB_CONTEXT, "cancel_event", None)
    return bool(event is not None and event.is_set())


class DaemonAlreadyRunningError(RuntimeError):
    """Another live daemon answers on the socket path."""


class VNPMService:
    """Core service providing headless game scanning, patching, and status methods."""

    def __init__(self, config_manager: Optional[ConfigManager] = None):
        self.config_manager = config_manager or ConfigManager()
        self.steam_scanner = SteamScanner()
        self.repo = PatchRepository(self.config_manager)
        self.vndb_scanner = VNDBScanner()

    def _reload_config(self) -> None:
        """Read config.json again. The daemon keeps one ConfigManager for its lifetime.

        A damaged file is moved aside by the ConfigManager; its message stays in
        ``load_warning`` and is reported by ``get_status`` until dismissed.
        """
        self.config_manager.load_config()

    def config_warning(self) -> Optional[str]:
        """Message about a damaged or unreadable settings file, if any."""
        warning = getattr(self.config_manager, "load_warning", None)
        return warning if isinstance(warning, str) and warning else None

    def dismiss_config_warning(self) -> Dict[str, Any]:
        """Forget the settings-file warning once a client has shown it."""
        had = self.config_warning() is not None
        self.config_manager.load_warning = None
        return {"dismissed": had}

    def get_status(self) -> Dict[str, Any]:
        """Returns daemon status and system environment info."""
        self._reload_config()
        return {
            "status": "running",
            "app_name": APP_NAME,
            "version": APP_VERSION,
            "mode": self.config_manager.config.get("mode", "local"),
            "local_path": str(self.config_manager.config.get("local_path") or ""),
            "steam_root": str(self.steam_scanner.get_steam_root() or ""),
            "config_warning": self.config_warning(),
            "patch_source": self.patch_source(),
        }

    def patch_source(self) -> Dict[str, Any]:
        """How the last look into the patch folder ended: ``state``, ``reason``, ``message``, ``folder``, ``warnings``."""
        return self.repo.scan_status.as_dict()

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
    def _library_name(gdata: Dict[str, Any], vn_info: Dict[str, Any], patch_data: Optional[PatchData]) -> str:
        """Prefer a real title over the ``Steam App #`` placeholder."""
        name = str(gdata.get("name") or "")
        if name and not name.startswith("Steam App #"):
            return name
        for candidate in (
            vn_info.get("steam_title"),
            vn_info.get("vn_title"),
            (patch_data or {}).get("game_name"),
        ):
            if candidate:
                return str(candidate)
        return name or "Unknown"

    @staticmethod
    def _normalize_library_title(value: object) -> str:
        return "".join(ch for ch in str(value or "").casefold() if ch.isalnum())

    def _catalog_title_keys(self) -> set[str]:
        """Normalized titles of visual novels that have an English 18+ patch."""
        keys: set[str] = set()
        for source in (self.vndb_scanner.bundled_db, self.vndb_scanner.cache):
            if not isinstance(source, dict):
                continue
            for entry in source.values():
                if not isinstance(entry, dict):
                    continue
                if not (entry.get("is_vn") and entry.get("has_18plus_en_patch")):
                    continue
                for field in ("vn_title", "steam_title"):
                    normalized = self._normalize_library_title(entry.get(field))
                    if len(normalized) >= 4:
                        keys.add(normalized)
        return keys

    def _include_in_library(
        self,
        gdata: Dict[str, Any],
        vn_info: Dict[str, Any],
        patch_data: Optional[PatchData],
    ) -> bool:
        """List a visual novel with an English 18+ patch.

        A file in the patch folder does not make a regular Steam game a visual
        novel. A non-Steam shortcut is listed when its name is a catalog title.
        """
        if gdata.get("is_non_steam"):
            gname = str(gdata.get("name") or "").strip()
            lowered = gname.casefold()
            if not lowered:
                return False
            if lowered == APP_NAME.casefold() or "vn patch manager" in lowered or "visual novel patch manager" in lowered:
                return False
            return self._normalize_library_title(gname) in self._catalog_title_keys()
        if patch_data is not None and not (vn_info.get("is_vn") and vn_info.get("has_18plus_en_patch")):
            return False
        return bool(vn_info.get("is_vn") and vn_info.get("has_18plus_en_patch"))

    def scan_games(self) -> Dict[str, ScanGameSummary]:
        """Return visual novels that have an English 18+ patch.

        Steam's artwork cache lists every app the client has seen, often as
        ``Steam App #``. Those records are not the library.
        """
        self._reload_config()
        # Joins a patch scan another caller already has running instead of
        # walking the patch folder a second time.
        self.repo.refresh_patches(join_running=True)
        installed_steam = self.steam_scanner.get_installed_games()
        owned_steam = self.steam_scanner.get_owned_games()

        all_games = {}
        all_games.update(owned_steam)
        all_games.update(installed_steam)

        summary: Dict[str, ScanGameSummary] = {}
        for raw_id, gdata in all_games.items():
            try:
                entry = self._game_summary(str(raw_id), gdata)
            except Exception as exc:  # one game must not hide the others
                logger.error("Left out app %s: %s", raw_id, exc, exc_info=True)
                continue
            if entry is not None:
                summary[entry["app_id"]] = entry
        return summary

    def _game_summary(self, app_id: str, gdata: Dict[str, Any]) -> Optional[ScanGameSummary]:
        """The library entry of one game, or None when it is not listed."""
        if not app_id or app_id == "0":
            return None
        install_path = gdata.get("path")
        patch_data = self.repo.available_patches.get(app_id)
        vn_info = self._vn_info_for(app_id)
        if not self._include_in_library(gdata, vn_info, patch_data):
            return None
        is_patched = bool(install_path and PatchExecutionEngine.get_patch_status(install_path, patch_data, vn_info))
        backup = BackupManager.backup_status(install_path) if install_path else BackupStatus(False, False, False)

        entry: ScanGameSummary = {
            "app_id": app_id,
            "name": self._library_name(gdata, vn_info, patch_data),
            "is_non_steam": gdata.get("is_non_steam", False),
            "is_installed": gdata.get("is_installed", True),
            "path": str(install_path or ""),
            "library_path": self._library_path_value(gdata),
            "has_local_patch": patch_data is not None,
            "has_vndb_18_patch": bool(vn_info.get("has_18plus_en_patch")),
            "is_patched": is_patched,
            "has_backup": backup.exists,
            "has_clean_backup": backup.clean,
            "vndb_rating": vn_info.get("rating"),
            "developer": vn_info.get("developer"),
            "released": vn_info.get("released"),
        }
        if backup.unreadable:
            entry["backup_unreadable"] = True
        questions = self.repo.questions_for(app_id)
        if questions:
            entry["patch_questions"] = questions
        return entry

    @staticmethod
    def _library_path_value(gdata: Dict[str, Any]) -> str:
        """Scanner library root, or an empty string when the record has none.

        Steam records store the library root (the directory that contains
        ``steamapps``). Non-Steam records store the executable parent.
        Callers must not rebuild this as ``Path(install).parent.parent``.
        """
        if "library_path" not in gdata:
            return ""
        raw = gdata.get("library_path")
        if raw is None or raw == "":
            return ""
        return str(raw)

    def _engine_game(self, gdata: ScanGameSummary, app_id: str) -> GameData:
        """Game dict the engines accept, using the scanned library root."""
        game: GameData = {
            "name": gdata.get("name", "Unknown"),
            "path": str(gdata.get("path") or ""),
            "library_path": self._library_path_value(cast(Dict[str, Any], gdata)),
            "is_non_steam": gdata.get("is_non_steam", False),
            "steam_app_id": str(gdata.get("steam_app_id") or app_id or ""),
            "is_installed": gdata.get("is_installed", True),
        }
        return game

    def _use_provided_game(self, game_data: GameData) -> GameData:
        """Copy a caller-supplied game record and fill a missing library root."""
        resolved = dict(game_data)
        if resolved.get("library_path") in (None, ""):
            resolved["library_path"] = ""
        return cast(GameData, resolved)

    def _scanned_game(self, app_id: str, refresh_patches: bool = True) -> Optional[GameData]:
        """The installed library game ``app_id`` as the engines take it.

        Looks at the installed games only and builds the entry of this one
        game, not the status of every game in the library. ``refresh_patches``
        False reuses the patch map the caller has just refreshed.
        """
        if refresh_patches:
            self._reload_config()
            self.repo.refresh_patches(join_running=True)
        key = str(app_id)
        installed = {str(k): v for k, v in self.steam_scanner.get_installed_games().items()}
        gdata = installed.get(key)
        if gdata is None:
            return None
        entry = self._game_summary(key, gdata)
        if not entry or not entry.get("path"):
            return None
        game = self._engine_game(entry, key)
        if gdata.get("exe_path"):
            game["exe_path"] = str(gdata["exe_path"])
        if gdata.get("shortcut_app_id"):
            game["shortcut_app_id"] = str(gdata["shortcut_app_id"])
        return game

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
                f"VNPM does not patch or restore {name} in {folder}, because {reason}. A patch or "
                "restore changes the whole folder. Move the game into a folder of its own and "
                "update its shortcut in Steam."
            )
            code = FOLDER_REFUSED_ERROR_CODE
        elif not install_folder.is_confirmed(self.config_manager.config, path):
            error = (
                f"It is not confirmed yet that {folder} holds only {name}. Open the game in the "
                "VNPM window and apply or restore it there once to confirm the folder."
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

        A busy lock is polled: the wait is logged, ends with ``error_code``
        ``install_busy`` after ``_LOCK_WAIT_SECONDS``, and a daemon job whose
        cancel was requested gives up with ``error_code`` ``cancelled``. The
        engine is not called in either case. Log lines the user has to see
        (``UserNote``) are also returned in ``notes``, when there are any, also
        with a refusal or a failure.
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
                should_cancel=_job_cancel_requested,
            ):
                success = operation(_log)
        except InstallLockCancelled:
            _log("Cancelled before the action started.")
            return _refused("Cancelled while waiting for another action on this game", CANCELLED_ERROR_CODE)
        except InstallLockTimeout:
            _log("Gave up: another action on this game is still running.")
            return _refused(
                "Another VNPM action on this game is still running; try again later", INSTALL_BUSY_ERROR_CODE
            )
        except BackupBuildMismatchError as exc:
            # Not a crash: the caller offers Restore via Steam or a confirmed retry.
            logger.warning("Restore refused: %s", exc)
            return _refused(
                exc, BUILD_MISMATCH_ERROR_CODE, backup_build=exc.backup_build, installed_build=exc.installed_build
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
            logger.error("VNPMService mutation failed: %s", exc, exc_info=True)
            return _refused(exc)
        return _with_logs({"success": bool(success)})

    @staticmethod
    def _given(**confirmed: bool) -> Dict[str, Any]:
        """Only those confirmations that were given."""
        return {name: True for name, given in confirmed.items() if given}

    @staticmethod
    def _offer_anyway(result: Dict[str, Any], method: str, app_id: str, confirmed: Dict[str, bool]) -> Dict[str, Any]:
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
        game_data: Optional[GameData] = None,
        patch_data: Optional[PatchData] = None,
        log_callback: Optional[Callable[[str], None]] = None,
        ignore_space: bool = False,
        ignore_update: bool = False,
    ) -> Dict[str, Any]:
        """Applies available patch for the specified app_id.

        IPC callers pass only ``app_id``. The desktop window passes the game
        record and patch manifest it has already resolved.
        ``ignore_space`` True is for a user who wants to try although a drive
        seems too full (``error_code`` ``not_enough_space``), ``ignore_update``
        for one who does not want to wait for Steam to finish the game
        (``steam_update_unfinished``).
        """
        confirmed = self._given(ignore_space=ignore_space, ignore_update=ignore_update)
        note = ""
        if game_data is None:
            self._reload_config()
            self.repo.refresh_patches(join_running=True)
            if patch_data is None:
                patch_data = self.repo.available_patches.get(str(app_id))
                note = self.repo.unused_note(str(app_id))  # the window shows it before
            source = self.repo.scan_status
            # A share may be back since then, so a patch on one is tried.
            if source.failed and not (patch_data and self.repo.smb_offline):
                return {
                    "success": False,
                    "error": source.message,
                    "error_code": PATCH_SOURCE_ERROR_CODE,
                    "logs": [],
                }
            if not patch_data:
                return self._no_patch(str(app_id))
            # The patch map was just refreshed: one patch-folder walk per job.
            game_data = self._scanned_game(app_id, refresh_patches=False)
            if game_data is None:
                return {"success": False, "error": f"Game {app_id} is not installed"}
        else:
            if not patch_data:
                return {"success": False, "error": f"No patch available for app {app_id}"}
            game_data = self._use_provided_game(game_data)

        refusal = self._folder_refusal(game_data)
        if refusal is not None:
            return refusal
        install_path = str(game_data.get("path") or "")

        def _apply(_log: Callable[[str], None]) -> bool:
            done = PatchExecutionEngine.apply_patch(
                game_data, patch_data, self.config_manager, log_callback=_log, **confirmed
            )
            if done and note:
                _log(UserNote(note))
            return done

        result = self._run_mutation(install_path, log_callback, _apply)
        return self._offer_anyway(result, "apply_patch", str(app_id), confirmed)

    def _no_patch(self, app_id: str) -> Dict[str, Any]:
        """Why ``apply_patch`` has nothing to apply."""
        questions = [q for q in self.repo.questions_for(app_id) if q["answer"] is None]
        if questions:
            return {
                "success": False,
                "error": (
                    f"The patch {questions[0]['name']} may be for this game, but VNPM cannot tell. "
                    "Choose which game it is for first."
                ),
                "error_code": PATCH_AMBIGUOUS_ERROR_CODE,
                "patch_questions": questions,
                "logs": [],
            }
        return {"success": False, "error": f"No patch available for app {app_id}"}

    def choose_patch_game(self, patch: str, app_id: str) -> Dict[str, Any]:
        """Store which game a patch is for ("" for none of the candidates)."""
        saved = self.repo.choose_patch_game(patch, app_id)
        return {"patch": patch, "app_id": app_id, "saved": saved}

    def restore_backup(
        self,
        app_id: str,
        game_data: Optional[GameData] = None,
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
        if game_data is None:
            game_data = self._scanned_game(app_id)
            if game_data is None:
                return {"success": False, "error": f"Game {app_id} not found"}
        else:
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
            result["actions"] = self._build_mismatch_actions(str(app_id))
        elif result.get("success"):
            backup = BackupManager.backup_status(install_path)
            if backup.exists and not backup.clean:
                result["warning"] = True
                result["warning_code"] = BACKUP_NOT_ORIGINAL_WARNING
                result["warning_message"] = (
                    "The backup is back, but the game already held patched files when it was made. "
                    "Use Restore via Steam to get the original files."
                )
        if allow_build_mismatch:
            confirmed["allow_build_mismatch"] = True
        return self._offer_anyway(result, "restore_backup", str(app_id), confirmed)

    @staticmethod
    def _build_mismatch_actions(app_id: str) -> List[Dict[str, Any]]:
        """What a client offers after ``backup_build_mismatch``; both need a confirm."""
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
        game_data: Optional[GameData] = None,
        patch_data: Optional[PatchData] = None,
        log_callback: Optional[Callable[[str], None]] = None,
        ignore_space: bool = False,
    ) -> Dict[str, Any]:
        """Purges patch artifacts and initiates Steam validation for a game.

        ``ignore_space`` is as for ``apply_patch``.
        """
        confirmed = self._given(ignore_space=ignore_space)
        if game_data is None:
            game_data = self._scanned_game(app_id)
            if game_data is None:
                return {"success": False, "error": f"Game {app_id} not found"}
            if patch_data is None:
                patch_data = self.repo.available_patches.get(str(app_id))
        else:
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

    def fix_codecs(
        self,
        app_id: str,
        log_callback: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """Applies Proton video codec fixes for a game prefix."""
        game_data = self._scanned_game(app_id)
        if game_data is None:
            return {"success": False, "error": f"Game {app_id} not found"}

        steam_root = self.steam_scanner.get_steam_root()
        if not steam_root:
            return {"success": False, "error": "Steam root directory not found"}

        outcome: Dict[str, Any] = {}

        def _apply(_log: Callable[[str], None]) -> bool:
            # A shortcut that shares its id is listed under another one, but Steam names its prefix after its own.
            success, message = CodecFixer.apply_video_fixes(str(game_data.get("shortcut_app_id") or app_id))
            outcome["success"] = success
            outcome["message"] = message
            return success

        result = self._run_mutation(str(game_data.get("path") or ""), log_callback, _apply)
        if "message" not in outcome:
            return result
        success = bool(outcome["success"])
        message = outcome["message"]
        return {"success": success, "message": message, "error": None if success else message, "logs": result.get("logs", [])}

    def _steam_root_path(self) -> Optional[Path]:
        root = self.steam_scanner.get_steam_root()
        return Path(root) if isinstance(root, (str, Path)) and str(root) else None

    def apply_pending_steam_changes(
        self,
        log_callback: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """Apply queued Steam changes. Does nothing while Steam runs."""
        steam_root = self._steam_root_path()

        def _manager() -> Any:
            from .non_steam_manager import NonSteamManager

            return NonSteamManager(steam_root=steam_root, vndb_scanner=self.vndb_scanner)

        summary = steam_guard.apply_pending_changes(
            steam_root=steam_root,
            handlers=steam_guard.default_handlers(steam_root, _manager),
        )
        if log_callback is not None:
            for item in summary.get("applied") or []:
                log_callback(f"Applied: {item.get('change')}")
            for item in summary.get("failed") or []:
                log_callback(f"Failed: {item.get('change')}: {item.get('error')}")
            for item in summary.get("waiting") or []:
                log_callback(f"Still waiting: {item.get('change')}: {item.get('reason')}")
        return summary


class IPCServer:
    """UNIX Domain Socket JSON-RPC 2.0 Server for VNPM."""

    def __init__(self, service: Optional[VNPMService] = None, socket_path: Optional[Path] = None):
        self.service = service or VNPMService()
        self.socket_path = socket_path or DEFAULT_SOCKET_PATH
        self.running = False
        self._accepting = False
        self._server_sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._job_order: list[str] = []
        self._jobs_lock = threading.Lock()
        self._work: queue.Queue = queue.Queue()
        self._worker: Optional[threading.Thread] = None
        self._cancel_events: Dict[str, threading.Event] = {}
        self._abandoned: List[threading.Thread] = []
        self._owns_socket = False
        self._stop_lock = threading.Lock()
        self._stop_started = False
        self._stopped = threading.Event()
        self._clients_lock = threading.Lock()
        self._client_count = 0
        self.job_timeouts: Dict[str, Optional[float]] = dict(DEFAULT_JOB_TIMEOUTS)
        self.stop_grace = DEFAULT_STOP_GRACE_SECONDS
        self.first_steam_check_delay = 0.0
        self.steam_check_interval = STEAM_CHECK_SECONDS
        self._stopping = threading.Event()
        self._steam_checker: Optional[threading.Thread] = None
        self._steam_check_job: Optional[str] = None
        self._steam_check_error = ""
        self.max_request_bytes = DEFAULT_MAX_REQUEST_BYTES
        self.client_idle_timeout = DEFAULT_CLIENT_IDLE_TIMEOUT
        self.max_clients = DEFAULT_MAX_CLIENTS

    def _socket_is_live(self) -> bool:
        """True when something accepts connections on ``socket_path``."""
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(1.0)
        try:
            probe.connect(str(self.socket_path))
        except socket.timeout:
            # Connected end is alive but its backlog is full.
            return True
        except OSError:
            return False
        finally:
            probe.close()
        return True

    def start(self, background: bool = False):
        """Starts the socket server listening for connections.

        Raises ``DaemonAlreadyRunningError`` when another daemon answers on
        the socket; a stale socket file is replaced.
        """
        ensure_private_cache_dir(self.socket_path.parent)
        if self.socket_path.exists() or self.socket_path.is_socket():
            if self._socket_is_live():
                raise DaemonAlreadyRunningError(
                    f"Another VNPM daemon is already listening on {self.socket_path}"
                )
            try:
                self.socket_path.unlink()
            except OSError:
                pass

        server_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server_sock.bind(str(self.socket_path))
        self._owns_socket = True
        server_sock.listen(16)
        # Short accept timeout so the loop notices stop() without a wake-up call.
        server_sock.settimeout(0.2)
        self._server_sock = server_sock
        # 0o600 permissions so only the local user can invoke.
        try:
            os.chmod(self.socket_path, 0o600)
        except OSError as exc:
            logger.warning("Could not set %s to mode 0600: %s", self.socket_path, exc)

        self._accepting = True
        self._worker = threading.Thread(target=self._worker_loop, name="VNPMJobQueue", daemon=True)
        self._worker.start()
        self.running = True
        logger.info(f"VNPM IPC server listening on {self.socket_path}")
        delay = self.first_steam_check_delay
        if delay <= 0:
            self._queue_pending_steam_changes()
            delay = self.steam_check_interval
        self._steam_checker = threading.Thread(
            target=self._steam_check_loop, args=(delay,), name="VNPMSteamCheck", daemon=True
        )
        self._steam_checker.start()

        if background:
            thread = threading.Thread(target=self._accept_loop, daemon=True)
            thread.start()
            self._thread = thread
        else:
            self._accept_loop()

    def stop(self):
        """Stop the server after the running job is done.

        New work is refused at once and queued jobs are cancelled. The socket
        stays up (so clients can read job results) until the running job
        returns or reaches its time limit; jobs already past their limit get
        ``stop_grace`` more seconds. Then the socket is closed and removed.
        A second call waits for the first to finish.
        """
        with self._stop_lock:
            first = not self._stop_started
            self._stop_started = True
        if not first:
            self._stopped.wait()
            return
        try:
            self._stopping.set()
            self._accepting = False
            if self._steam_checker is not None:
                self._steam_checker.join()
            self._cancel_queued_jobs("Cancelled: the daemon is stopping")
            worker = self._worker
            if worker is not None:
                self._work.put(None)
                if worker is not threading.current_thread():
                    worker.join()
                self._worker = None
            self._wait_for_abandoned_jobs()
        finally:
            self.running = False
            self._close_socket()
            self._stopped.set()

    def _close_socket(self) -> None:
        if self._owns_socket:
            try:
                self.socket_path.unlink()
            except OSError:
                pass
            self._owns_socket = False
        if self._server_sock:
            try:
                self._server_sock.close()
            except Exception:
                pass

    def _cancel_queued_jobs(self, reason: str) -> None:
        with self._jobs_lock:
            for record in self._jobs.values():
                if record["status"] == "queued":
                    record["status"] = "cancelled"
                    record["error"] = reason
            self._trim_finished_locked()

    def _wait_for_abandoned_jobs(self) -> None:
        deadline = time.monotonic() + max(0.0, float(self.stop_grace))
        for thread in list(self._abandoned):
            thread.join(max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                logger.warning("Stopping with %s still running past its time limit", thread.name)

    def _steam_check_loop(self, delay: float) -> None:
        while not self._stopping.wait(delay):
            self._queue_pending_steam_changes()
            delay = self.steam_check_interval

    def _queue_pending_steam_changes(self) -> None:
        """Queue a job for the waiting Steam changes when they can be applied now, one at a time."""
        try:
            if steam_guard.changes_ready(self._steam_root()) and self._forget_steam_check_job():
                self._steam_check_job = self._enqueue("steam_changes_apply", {})["job_id"]
            self._steam_check_error = ""
        except Exception as exc:
            if self._stopping.is_set():
                return
            if str(exc) != self._steam_check_error:  # not the same line every time
                logger.error("Could not apply the waiting Steam changes: %s", exc)
            self._steam_check_error = str(exc)

    def _forget_steam_check_job(self) -> bool:
        """False while the last automatic job is not done. One that changed nothing leaves the job list."""
        with self._jobs_lock:
            record = self._jobs.get(self._steam_check_job or "")
            if record is None:
                return True
            if record["status"] not in _TERMINAL_JOB_STATUSES:
                return False
            result = record["result"]
            if not (isinstance(result, dict) and (result.get("applied") or result.get("failed"))):
                self._job_order.remove(record["job_id"])
                del self._jobs[record["job_id"]]
            return True

    def _accept_loop(self):
        server_sock = self._server_sock
        while self.running and server_sock is not None:
            try:
                conn, _ = server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._clients_lock:
                full = self._client_count >= self.max_clients
                if not full:
                    self._client_count += 1
            target = self._reject_client if full else self._handle_client
            threading.Thread(target=target, args=(conn,), daemon=True).start()

    @staticmethod
    def _error_line(code: int, message: str) -> bytes:
        response = {"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": message}}
        return (json.dumps(response) + "\n").encode("utf-8")

    def _close_after_reply(self, conn: socket.socket) -> None:
        """Read what the client already sent, so closing does not reset its read."""
        conn.settimeout(0.1)
        drained = 0
        try:
            while drained < 4 * self.max_request_bytes:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                drained += len(chunk)
        except OSError:
            pass

    def _reject_client(self, conn: socket.socket) -> None:
        """Answer one request with "too many clients" and hang up."""
        with conn:
            try:
                conn.settimeout(1.0)
                try:
                    conn.recv(4096)
                except OSError:
                    pass
                conn.sendall(self._error_line(-32000, "too many clients connected; try again later"))
                self._close_after_reply(conn)
            except OSError:
                pass

    def _handle_client(self, conn: socket.socket):
        try:
            with conn:
                self._serve_client(conn)
        except OSError:
            pass
        finally:
            with self._clients_lock:
                self._client_count -= 1

    def _serve_client(self, conn: socket.socket) -> None:
        """One request per line; idle, oversized or unparsable clients are dropped."""
        conn.settimeout(self.client_idle_timeout)
        buffer = b""
        while self.running:
            try:
                data = conn.recv(4096)
            except socket.timeout:
                return
            if not data:
                return
            buffer += data
            while b"\n" in buffer:
                raw, buffer = buffer.split(b"\n", 1)
                if len(raw) > self.max_request_bytes:
                    conn.sendall(self._error_line(-32600, "Invalid Request: request too large"))
                    self._close_after_reply(conn)
                    return
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                response = self._dispatch_rpc(line)
                conn.sendall((json.dumps(response) + "\n").encode("utf-8"))
                if response.get("error", {}).get("code") == -32700:
                    # The line framing can no longer be trusted.
                    self._close_after_reply(conn)
                    return
            if len(buffer) > self.max_request_bytes:
                conn.sendall(self._error_line(-32600, "Invalid Request: request too large"))
                self._close_after_reply(conn)
                return

    def _dispatch_rpc(self, raw_line: str) -> Dict[str, Any]:
        try:
            req = json.loads(raw_line)
        except Exception as e:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {e}"}}
        if not isinstance(req, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: expected a JSON object"}}

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params", {})

        try:
            if not isinstance(params, dict):
                params = {}
            res: Any
            if method == "get_status":
                res = self.service.get_status()
                # Busy while a timed-out job still works: new jobs end as install_busy.
                if self._stuck_job_threads():
                    res["busy"] = True
            elif method == "dismiss_config_warning":
                res = self.service.dismiss_config_warning()
            elif method in _JOB_METHODS:
                res = self._enqueue(method, params)
            elif method == "get_job":
                res = self._get_job(params.get("job_id"))
            elif method == "list_jobs":
                res = self._list_jobs()
            elif method == "cancel_job":
                res = self._cancel_job(params.get("job_id"))
            elif method == "choose_patch_game":
                location, chosen = params.get("patch"), params.get("app_id")
                if not isinstance(location, str) or not location:
                    raise ValueError("patch is required")
                if chosen is not None and not isinstance(chosen, (str, int)):
                    raise ValueError("app_id must be an app id, or null for none of the games")
                res = self.service.choose_patch_game(location, "" if chosen is None else str(chosen))
            elif method == "stop":
                threading.Thread(target=self.stop, daemon=True).start()
                res = {"status": "stopping"}
            elif method in _STEAM_CLIENT_METHODS:
                res = self._steam_client_rpc(method, params)
            else:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method '{method}' not found"}}

            return {"jsonrpc": "2.0", "id": req_id, "result": res}
        except Exception as e:
            logger.error(f"Error handling RPC method {method}: {e}")
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(e)}}

    def _steam_client_rpc(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if method == "steam_client_hello":
            capabilities = params.get("capabilities")
            if not isinstance(capabilities, list):
                raise ValueError("capabilities must be a list of change kinds")
            version = params.get("plugin_version")
            return steam_guard.record_plugin_hello(
                capabilities,
                plugin_version=str(version) if version is not None else None,
            )
        if method == "steam_changes_list":
            return {
                "changes": steam_guard.changes_for_plugin(steam_root=self._steam_root()),
                "label": steam_guard.PENDING_LABEL,
            }
        if method == "steam_launch_options_compute":
            wrapper = params.get("wrapper_path")
            if not isinstance(wrapper, str) or not wrapper:
                raise ValueError("wrapper_path is required")
            current = params.get("current")
            enabled = bool(params.get("enabled"))
            if enabled:
                steam_guard.check_luna_enable(wrapper, self._steam_root())
            return {
                "launch_options": steam_guard.compute_launch_options(
                    current if isinstance(current, str) else "",
                    wrapper,
                    enabled,
                )
            }
        if method == "steam_change_done":
            error = params.get("error")
            change_id = params.get("change_id")
            return steam_guard.finish_plugin_change(
                change_id if isinstance(change_id, str) else "",
                params.get("ok") is True,
                error=str(error) if error is not None else None,
            )
        if method == "steam_failures_dismiss":
            ids = params.get("ids")
            if not isinstance(ids, list):
                raise ValueError("ids must be a list of failure ids")
            return {"dismissed": steam_guard.dismiss_failures([str(item) for item in ids])}
        return steam_guard.pending_status(steam_root=self._steam_root())

    def _steam_root(self) -> Optional[Path]:
        scanner = getattr(self.service, "steam_scanner", None)
        root = scanner.get_steam_root() if scanner is not None else None
        return Path(root) if isinstance(root, (str, Path)) and str(root) else None

    def _enqueue(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Record a job and hand it to the single worker. The caller returns now."""
        if not self._accepting:
            raise RuntimeError("server is stopping")
        job_id = uuid.uuid4().hex
        record: Dict[str, Any] = {
            "job_id": job_id,
            "method": method,
            "status": "queued",
            "result": None,
            "error": None,
            "logs": [],
            "params": dict(params),
        }
        with self._jobs_lock:
            queued = sum(1 for item in self._jobs.values() if item["status"] == "queued")
            if queued >= _INCOMING_JOB_CAP:
                raise RuntimeError("job queue is full")
            self._jobs[job_id] = record
            self._job_order.append(job_id)
        self._work.put(job_id)
        return {"job_id": job_id, "method": method, "status": "queued"}

    def _worker_loop(self) -> None:
        while True:
            job_id = self._work.get()
            if job_id is None:
                return
            try:
                self._execute_job(job_id)
            except Exception as exc:
                logger.error("Job %s crashed outside the service call: %s", job_id, exc, exc_info=True)

    def _execute_job(self, job_id: str) -> None:
        """Run one job in its own thread and wait for it up to its time limit."""
        with self._jobs_lock:
            record = self._jobs.get(job_id)
            if record is None or record["status"] != "queued":
                return
            stuck = self._stuck_job_threads()
            if stuck:
                # A job that timed out cannot be killed. Nothing else may start,
                # for any game, until its thread has really finished.
                record["status"] = "succeeded"
                record["result"] = {
                    "success": False,
                    "error": (
                        "Another VNPM job ran past its time limit and is still working; "
                        "try again when it has finished"
                    ),
                    "error_code": INSTALL_BUSY_ERROR_CODE,
                    "logs": [],
                }
                record["logs"].append(
                    f"Not started: {stuck[0].name} is still running past its time limit"
                )
                self._trim_finished_locked()
                return
            record["status"] = "running"
            method = record["method"]
            params = dict(record["params"])
            cancel_event = threading.Event()
            self._cancel_events[job_id] = cancel_event

        def _log(message: str) -> None:
            with self._jobs_lock:
                current = self._jobs.get(job_id)
                if current is not None:
                    current["logs"].append(str(message))

        def _run() -> None:
            _JOB_CONTEXT.cancel_event = cancel_event
            try:
                result = self._call_service(method, params, _log)
            except Exception as exc:
                logger.error("Job %s (%s) failed: %s", job_id, method, exc)
                self._finish_job(job_id, "failed", error=str(exc))
                return
            cancelled = isinstance(result, dict) and result.get("error_code") == CANCELLED_ERROR_CODE
            # The result of a scan is a map of games, so this stands beside it.
            source = self.service.patch_source() if method == "scan_games" else None
            self._finish_job(job_id, "cancelled" if cancelled else "succeeded", result=result, patch_source=source)

        thread = threading.Thread(target=_run, name=f"VNPMJob-{method}-{job_id[:8]}", daemon=True)
        thread.start()
        limit = self.job_timeouts.get(method)
        thread.join(limit)
        if not thread.is_alive() or limit is None:
            return

        message = f"Job ran past its time limit of {limit:g} seconds and timed out"
        with self._jobs_lock:
            current = self._jobs.get(job_id)
            if current is not None and current["status"] == "running":
                current["status"] = "failed"
                current["error"] = f"timed out after {limit:g} seconds"
                current["logs"].append(message)
                self._cancel_events.pop(job_id, None)
                self._trim_finished_locked()
        cancel_event.set()
        logger.error("Job %s (%s): %s", job_id, method, message)
        self._abandoned = [t for t in self._abandoned if t.is_alive()]
        self._abandoned.append(thread)

    def _stuck_job_threads(self) -> List[threading.Thread]:
        """Threads of jobs that timed out and are still running."""
        self._abandoned = [t for t in self._abandoned if t.is_alive()]
        return list(self._abandoned)

    def _finish_job(
        self,
        job_id: str,
        status: str,
        result: Any = None,
        error: Optional[str] = None,
        patch_source: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._jobs_lock:
            self._cancel_events.pop(job_id, None)
            current = self._jobs.get(job_id)
            if current is None:
                return
            if current["status"] != "running":
                # Timed out earlier: keep the failure, note the late finish.
                current["logs"].append(f"Finished after its time limit ({status}); the result was dropped")
                return
            current["status"] = status
            current["result"] = result
            if error is not None:
                current["error"] = error
            if isinstance(patch_source, dict):
                current["patch_source"] = patch_source
            self._trim_finished_locked()

    def _cancel_job(self, job_id: Any) -> Dict[str, Any]:
        """Cancel a queued job, or ask a running one to give up while it waits for its game."""
        if not isinstance(job_id, str) or not job_id:
            return {"job_id": job_id if isinstance(job_id, str) else None, "status": "missing"}
        with self._jobs_lock:
            record = self._jobs.get(job_id)
            if record is None:
                return {"job_id": job_id, "status": "missing"}
            if record["status"] == "queued":
                record["status"] = "cancelled"
                record["error"] = "Cancelled before it started"
                self._trim_finished_locked()
                return {"job_id": job_id, "status": "cancelled"}
            if record["status"] == "running":
                event = self._cancel_events.get(job_id)
                if event is not None:
                    event.set()
                record["logs"].append("Cancel requested")
                return {"job_id": job_id, "status": "running", "cancel_requested": True}
            return {"job_id": job_id, "status": record["status"]}

    def _call_service(self, method: str, params: Dict[str, Any], log: Callable[[str], None]) -> Any:
        raw_app_id = params.get("app_id")
        if isinstance(raw_app_id, str):
            app_id = raw_app_id
        elif raw_app_id is None:
            app_id = ""
        else:
            app_id = str(raw_app_id)
        if method == "scan_games":
            return self.service.scan_games()
        # What the user confirmed. Anything but a real ``true`` counts as no.
        confirmed: Dict[str, Any] = {name: True for name in _CONFIRM_PARAMS.get(method, ()) if params.get(name) is True}
        if method == "apply_patch":
            return self.service.apply_patch(app_id, log_callback=log, **confirmed)
        if method == "restore_backup":
            return self.service.restore_backup(app_id, log_callback=log, **confirmed)
        if method == "restore_via_steam":
            return self.service.restore_via_steam(app_id, log_callback=log, **confirmed)
        if method == "fix_codecs":
            return self.service.fix_codecs(app_id, log_callback=log)
        if method == "steam_changes_apply":
            return self.service.apply_pending_steam_changes(log_callback=log)
        raise RuntimeError(f"Method '{method}' is not a job")

    def _public_locked(self, record: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "job_id": record["job_id"],
            "method": record["method"],
            "status": record["status"],
            "result": record["result"],
            "error": record["error"],
            "logs": list(record["logs"]),
            **({"patch_source": record["patch_source"]} if "patch_source" in record else {}),
        }

    def _get_job(self, job_id: Any) -> Dict[str, Any]:
        if not isinstance(job_id, str) or not job_id:
            shown = job_id if isinstance(job_id, str) else None
            return {"job_id": shown, "status": "missing"}
        with self._jobs_lock:
            record = self._jobs.get(job_id)
            if record is None:
                return {"job_id": job_id, "status": "missing"}
            return self._public_locked(record)

    def _list_jobs(self) -> list:
        with self._jobs_lock:
            return [self._public_locked(self._jobs[job_id]) for job_id in reversed(self._job_order)]

    def _trim_finished_locked(self) -> None:
        finished = [
            job_id for job_id in self._job_order
            if self._jobs[job_id]["status"] in _TERMINAL_JOB_STATUSES
        ]
        extra = len(finished) - _FINISHED_JOB_CAP
        if extra <= 0:
            return
        for job_id in finished[:extra]:
            self._job_order.remove(job_id)
            del self._jobs[job_id]


class VNPMClient:
    """Python client for Decky plugins and external processes to communicate with VNPM."""

    def __init__(self, socket_path: Optional[Path] = None):
        self.socket_path = socket_path or DEFAULT_SOCKET_PATH
        self._msg_id = 0

    def call(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 30.0) -> Any:
        """Sends a JSON-RPC 2.0 request over the UNIX socket and returns the result."""
        if not self.socket_path.exists():
            raise ConnectionError(
                f"VNPM IPC socket not found at {self.socket_path}. Is the daemon running "
                "('systemctl --user start vnpm.service' or 'vnpm --daemon')?"
            )

        self._msg_id += 1
        payload = {
            "jsonrpc": "2.0",
            "id": self._msg_id,
            "method": method,
            "params": params or {},
        }

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(self.socket_path))
            sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))

            buffer = ""
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buffer += chunk.decode("utf-8", errors="replace")
                if "\n" in buffer:
                    line = buffer.split("\n", 1)[0]
                    resp = json.loads(line)
                    if "error" in resp:
                        raise RuntimeError(resp["error"].get("message", "Unknown RPC error"))
                    return resp.get("result")

        raise RuntimeError("Connection closed without response")

    def submit(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 30.0) -> Dict[str, Any]:
        """Enqueue long work. Returns the job ticket without waiting for it."""
        return self.call(method, params, timeout=timeout)

    def get_job(self, job_id: str, timeout: float = 30.0) -> Dict[str, Any]:
        return self.call("get_job", {"job_id": job_id}, timeout=timeout)

    def list_jobs(self, timeout: float = 30.0) -> list:
        return self.call("list_jobs", timeout=timeout)

    def cancel_job(self, job_id: str, timeout: float = 30.0) -> Dict[str, Any]:
        return self.call("cancel_job", {"job_id": job_id}, timeout=timeout)

    def wait_job(self, job_id: str, timeout: float, poll_interval: float = 0.25) -> Dict[str, Any]:
        """Poll until the job is terminal. The Decky plugin does not call this."""
        deadline = time.monotonic() + timeout
        while True:
            record = self.get_job(job_id)
            status = record.get("status") if isinstance(record, dict) else None
            if status in _TERMINAL_JOB_STATUSES or status == "missing":
                return record
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Job {job_id} still {status} after {timeout} seconds")
            time.sleep(min(poll_interval, remaining))

    def get_status(self) -> Dict[str, Any]:
        return self.call("get_status")

    def dismiss_config_warning(self) -> Dict[str, Any]:
        return self.call("dismiss_config_warning")

    def scan_games(self) -> Dict[str, Any]:
        return self.submit("scan_games")

    # Each keyword of the three methods below is something the user confirmed.

    def apply_patch(self, app_id: str, ignore_space: bool = False, ignore_update: bool = False) -> Dict[str, Any]:
        given = VNPMService._given(ignore_space=ignore_space, ignore_update=ignore_update)
        return self.submit("apply_patch", {"app_id": str(app_id), **given})

    def choose_patch_game(self, patch: str, app_id: Optional[str]) -> Dict[str, Any]:
        """Say which game a patch is for. ``app_id`` None means none of the candidates."""
        return self.call("choose_patch_game", {"patch": patch, "app_id": app_id})

    def restore_backup(
        self, app_id: str, allow_build_mismatch: bool = False, ignore_space: bool = False, ignore_update: bool = False
    ) -> Dict[str, Any]:
        given = VNPMService._given(
            allow_build_mismatch=allow_build_mismatch, ignore_space=ignore_space, ignore_update=ignore_update
        )
        return self.submit("restore_backup", {"app_id": str(app_id), **given})

    def restore_via_steam(self, app_id: str, ignore_space: bool = False) -> Dict[str, Any]:
        given = VNPMService._given(ignore_space=ignore_space)
        return self.submit("restore_via_steam", {"app_id": str(app_id), **given})

    def fix_codecs(self, app_id: str) -> Dict[str, Any]:
        return self.submit("fix_codecs", {"app_id": str(app_id)})

    # Steam change queue (the Decky plugin speaks these over the socket).

    def steam_client_hello(self, capabilities: list, plugin_version: Optional[str] = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {"capabilities": list(capabilities)}
        if plugin_version is not None:
            params["plugin_version"] = plugin_version
        return self.call("steam_client_hello", params)

    def steam_changes_list(self) -> Dict[str, Any]:
        return self.call("steam_changes_list")

    def steam_launch_options_compute(self, current: str, wrapper_path: str, enabled: bool) -> Dict[str, Any]:
        return self.call(
            "steam_launch_options_compute",
            {"current": current, "wrapper_path": wrapper_path, "enabled": bool(enabled)},
        )

    def steam_change_done(self, change_id: str, ok: bool, error: Optional[str] = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {"change_id": change_id, "ok": bool(ok)}
        if error is not None:
            params["error"] = error
        return self.call("steam_change_done", params)

    def steam_changes_status(self) -> Dict[str, Any]:
        return self.call("steam_changes_status")

    def steam_failures_dismiss(self, ids: list) -> Dict[str, Any]:
        """Forget failed Steam changes the user has seen."""
        return self.call("steam_failures_dismiss", {"ids": ids})

    def steam_changes_apply(self) -> Dict[str, Any]:
        return self.submit("steam_changes_apply")


ROOT_REFUSAL_MESSAGE = (
    "Refusing to run the VNPM daemon as root: it would read root's settings, put its "
    "socket where the plugin does not look, and leave root-owned files in game folders "
    "that Steam cannot update. Start it as the desktop user instead "
    "(systemctl --user start vnpm.service)."
)


def run_ipc_server(server: Optional[IPCServer] = None, euid: Optional[int] = None) -> int:
    """Run the IPC server in the foreground until ``stop``, SIGTERM, SIGINT or SIGHUP.

    A signal starts the same drain as the ``stop`` method: queued jobs are
    cancelled and the running job is allowed to finish before the socket goes
    away. Returns the process exit code: ``EXIT_ALREADY_RUNNING`` when another
    daemon already runs, ``EXIT_REFUSED_ROOT`` when started as root (nothing
    is read or created then).
    """
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    if (os.geteuid() if euid is None else euid) == 0:
        logger.error("%s", ROOT_REFUSAL_MESSAGE)
        return EXIT_REFUSED_ROOT
    server = server if server is not None else IPCServer()
    server.first_steam_check_delay = FIRST_STEAM_CHECK_SECONDS
    stopper: List[threading.Thread] = []

    def _on_signal(signum: int, _frame: Any) -> None:
        if stopper:
            return
        logger.info("Signal %s: finishing the running job, then shutting down", signum)
        thread = threading.Thread(target=server.stop, name="VNPMStop", daemon=True)
        stopper.append(thread)
        thread.start()

    previous: Dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            if signum == signal.SIGHUP and signal.getsignal(signum) == signal.SIG_IGN:
                continue  # started with nohup: it is meant to outlive the terminal
            previous[signum] = signal.signal(signum, _on_signal)
    code = 0
    try:
        server.start(background=False)
    except DaemonAlreadyRunningError as exc:
        logger.error("%s", exc)
        code = EXIT_ALREADY_RUNNING
    finally:
        for restored, handler in previous.items():
            signal.signal(restored, handler)
        server.stop()
    return code
