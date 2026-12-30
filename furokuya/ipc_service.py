"""
Local IPC / JSON-RPC Service for Furokuya.
Provides headless daemon operations for SteamOS Game Mode, Decky Loader plugins,
and local automation without requiring a GUI.
"""

import contextlib
import errno
import fcntl
import os
import json
import queue
import signal
import socket
import logging
import threading
import time
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, cast

from .version import APP_NAME, get_version
from .config_manager import ConfigManager, SettingsSnapshot, config_snapshot
from .steam_scanner import SteamScanner
from .novel_parts import fold_addons
from .patch_repository import PatchRepository
from .backup_manager import BackupManager, BackupStatus
from .patch_execution import STEAM_VALIDATE_STARTED_MESSAGE, PatchExecutionEngine
from .codec_fixer import CodecFixer
from .install_lock import InstallLockCancelled, InstallLockTimeout, install_lock
from .exceptions import (
    BackupBuildMismatchError, BackupDamagedError, BackupUnreadableError, GameRunningError, NotASteamGameError,
    NotEnoughSpaceError, PatchSourceError, SteamBusyError, SteamUpdateUnfinishedError,
)
from . import backup_choice, install_folder, steam_guard
from .vndb_scanner import VNDBScanner
from .types import (
    BACKUP_FULL, BACKUP_KINDS, BACKUP_LIGHT, BACKUP_NONE, GameData, PatchData, ScanGameSummary, UserNote,
)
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
# ``error_code`` values when a job's game cannot be used: Steam does not have it
# installed, or the library list leaves it out.
GAME_NOT_INSTALLED_ERROR_CODE = "game_not_installed"
GAME_NOT_LISTED_ERROR_CODE = "game_not_listed"
# ``error_code`` of an apply when the only patch may be for another game too.
PATCH_AMBIGUOUS_ERROR_CODE = "patch_ambiguous"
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

SOCKET_DIR_NAME = "furokuya"
SOCKET_FILE_NAME = "furokuya.sock"
RUN_USER_ROOT = Path("/run/user")

# Exit codes of ``furokuya --daemon``. Python itself ends with 1 after a crash and with
# 2 after a mistyped option, and systemd has names of its own for 3 to 7.
EXIT_ALREADY_RUNNING = 10
EXIT_REFUSED_ROOT = 11
EXIT_NO_SOCKET = 12
EXIT_STOPPED_LISTENING = 13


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
       ``$DECKY_USER_HOME/.cache/furokuya/furokuya.sock``.
    2. Otherwise ``$XDG_RUNTIME_DIR/furokuya/furokuya.sock`` when that is a
       directory owned by the current user, then ``/run/user/<uid>`` the same
       way (a daemon started from a shell without ``XDG_RUNTIME_DIR``).
    3. Otherwise ``~/.cache/furokuya/furokuya.sock``.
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


_SOCKET_PATH_AT_IMPORT = default_socket_path()
# For scripts that read it. A path put here is used by every new server and client.
DEFAULT_SOCKET_PATH = _SOCKET_PATH_AT_IMPORT


def _current_socket_path() -> Path:
    """The path by the rule above as it is now, not as it was when this was imported."""
    if DEFAULT_SOCKET_PATH is not _SOCKET_PATH_AT_IMPORT:
        return DEFAULT_SOCKET_PATH
    return default_socket_path()


_JOB_METHODS = frozenset({
    "scan_games",
    "apply_patch",
    "restore_backup",
    "restore_via_steam",
    "fix_codecs",
    "steam_changes_apply",
})
_GAME_JOB_METHODS = _JOB_METHODS - {"scan_games", "steam_changes_apply"}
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
# The same for fix_codecs. It then waits for the Proton prefix as well, and both waits
# have to fit into its time limit below.
_CODEC_LOCK_WAIT_SECONDS = 180.0
_LOCK_WAIT_MESSAGE = "Waiting for another Furokuya action on this game to finish..."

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
# How long the socket stays after a job that stop() waited for, so a client that
# polls can read its result.
RESULT_LINGER_SECONDS = 3.0
# Signals closer together than this are one request to stop.
SECOND_SIGNAL_AFTER_S = 1.0
# How often the daemon looks whether waiting Steam changes can be applied now. Often,
# so that closing Steam and starting it again is enough. It reads one small file
# while nothing waits.
STEAM_CHECK_SECONDS = 2.0
# The daemon starts with the session, just like Steam: its first look comes
# when a Steam that starts at login is up and can be seen.
FIRST_STEAM_CHECK_SECONDS = 60.0
DEFAULT_MAX_REQUEST_BYTES = 1024 * 1024
DEFAULT_CLIENT_IDLE_TIMEOUT = 60.0
DEFAULT_MAX_CLIENTS = 16
# How long the daemon waits after it could not take a connection, for example
# because too many files are open.
ACCEPT_RETRY_SECONDS = 1.0
# The listening socket itself is unusable: another try cannot work.
_LISTENING_IS_OVER = frozenset({errno.EBADF, errno.EINVAL, errno.ENOTSOCK, errno.EOPNOTSUPP})

# The job thread's cancel flag, read by FurokuyaService._run_mutation.
_JOB_CONTEXT = threading.local()


def _job_cancel_requested() -> bool:
    event = getattr(_JOB_CONTEXT, "cancel_event", None)
    return bool(event is not None and event.is_set())


class DaemonAlreadyRunningError(RuntimeError):
    """Another live daemon answers on the socket path."""


class SocketUnavailableError(RuntimeError):
    """The socket cannot be made in its folder."""


class InvalidParamsError(ValueError):
    """A request has a parameter that is missing or of the wrong type."""


def _text_param(params: Dict[str, Any], name: str, *, empty: bool = False) -> str:
    """The string ``name``; ``empty`` says whether it may be ""."""
    value = params.get(name)
    if not isinstance(value, str) or not (empty or value.strip()):
        raise InvalidParamsError(f"{name} must be a string" + ("" if empty else " that is not empty"))
    return value


def _app_id_param(params: Dict[str, Any]) -> str:
    """``app_id`` as a string. A whole number is accepted too."""
    value = params.get("app_id")
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return _text_param(params, "app_id")


def _optional_text_param(params: Dict[str, Any], name: str) -> Optional[str]:
    return None if params.get(name) is None else _text_param(params, name, empty=True)


def _text_list_param(params: Dict[str, Any], name: str) -> List[str]:
    value = params.get(name)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise InvalidParamsError(f"{name} must be a list of strings")
    return value


def _job_id_param(params: Dict[str, Any]) -> Optional[str]:
    """None for a missing id, which is answered like an unknown one."""
    return _optional_text_param(params, "job_id")


class FurokuyaService:
    """Core service providing headless game scanning, patching, and status methods."""

    def __init__(self, config_manager: Optional[ConfigManager] = None):
        self.config_manager = config_manager or ConfigManager()
        self.steam_scanner = SteamScanner()
        self.repo = PatchRepository(self.config_manager)
        self.vndb_scanner = VNDBScanner()
        self._title_keys: Optional[Tuple[tuple, set[str]]] = None  # for the state of the list from VNDB

    def _reload_config(self) -> None:
        """Read config.json again. The daemon keeps one ConfigManager for its lifetime.

        A damaged file is moved aside by the ConfigManager; its message stays in
        ``load_warning`` and is reported by ``get_status`` until dismissed. A window
        that starts later finds a note and says it, too.
        """
        self.config_manager.load_config()

    def config_warning(self) -> Optional[str]:
        """Message about a damaged or unreadable settings file, if any."""
        warning = getattr(self.config_manager, "load_warning", None)
        return warning if isinstance(warning, str) and warning else None

    def dismiss_config_warning(self) -> Dict[str, Any]:
        """Forget the settings-file warning once a client has shown it."""
        had = self.config_warning() is not None
        dismiss = getattr(self.config_manager, "dismiss_load_warning", None)
        if callable(dismiss):
            dismiss()
        self.config_manager.load_warning = None
        return {"dismissed": had}

    def get_status(self) -> Dict[str, Any]:
        """Returns daemon status and system environment info."""
        self._reload_config()
        return {
            "status": "running",
            "app_name": APP_NAME,
            "version": get_version(),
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

    def scan_games(self) -> Dict[str, ScanGameSummary]:
        """Return the games VNDB knows as visual novels, and installed games Furokuya changed.

        Steam's artwork cache lists every app the client has seen, often as
        ``Steam App #``. Those records are not the library.
        """
        self._reload_config()
        self.vndb_scanner.reload_if_changed()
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
                summary[str(raw_id)] = entry
        fold_addons(summary, SteamScanner.get_addons(all_games))
        return summary

    def _game_summary(
        self, app_id: str, gdata: Dict[str, Any], listed_only: bool = True
    ) -> Optional[ScanGameSummary]:
        """The library entry of one game, or None when it is not listed."""
        if not app_id or app_id == "0":
            return None
        if gdata.get("is_non_steam"):
            gdata = {**gdata, "name": self.shortcut_title(gdata)}
        install_path = gdata.get("path")
        patch_data = self.repo.available_patches.get(app_id)
        vn_info = self._vn_info_for(app_id)
        if listed_only and not self._include_in_library(gdata, vn_info, patch_data):
            # VNDB may remove a game. One that Furokuya changed must still be here to be restored.
            if not self.changed_by_furokuya(install_path):
                return None
        no_patch = bool(gdata.get("is_non_steam")) and (
            str(gdata.get("shortcut_app_id") or app_id) in self.config_manager.no_patch_needed()
        )
        is_patched = no_patch or bool(
            install_path and PatchExecutionEngine.get_patch_status(install_path, patch_data, vn_info)
        )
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
        if no_patch:
            entry["no_patch_needed"] = True
        if gdata.get("installed_addons"):
            entry["installed_addons"] = list(gdata["installed_addons"])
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

    def _scanned_game(
        self, app_id: str, refresh_patches: bool = False, listed_only: bool = True
    ) -> Optional[GameData]:
        """The installed library game ``app_id`` as the engines take it, or None (``_no_game`` says why).

        Looks at the installed games only and builds the entry of this one
        game, not the status of every game in the library. ``refresh_patches``
        reads the patch folder first, for callers that need the patch.
        ``listed_only`` False also finds a game the library leaves out, for
        example one whose backup cannot be read right now.
        """
        if refresh_patches:
            self._reload_config()
            self.repo.refresh_patches(join_running=True)
        self.vndb_scanner.reload_if_changed()
        key = str(app_id)
        installed = {str(k): v for k, v in self.steam_scanner.get_installed_games().items()}
        gdata = installed.get(key)
        if gdata is None or not gdata.get("is_installed", True):
            return None
        entry = self._game_summary(key, gdata, listed_only)
        if not entry or not entry.get("path"):
            return None
        game = self._engine_game(entry, key)
        if gdata.get("exe_path"):
            game["exe_path"] = str(gdata["exe_path"])
        if gdata.get("shortcut_app_id"):
            game["shortcut_app_id"] = str(gdata["shortcut_app_id"])
        return game

    def _no_game(self, app_id: str) -> Dict[str, Any]:
        """Result for a game that ``_scanned_game`` did not find."""
        installed = {str(k): v for k, v in self.steam_scanner.get_installed_games().items()}
        gdata = installed.get(str(app_id))
        if gdata is None or not gdata.get("is_installed", True):
            error, code = f"Game {app_id} is not installed", GAME_NOT_INSTALLED_ERROR_CODE
        else:
            name = gdata.get("name") or f"Game {app_id}"
            error = (
                f"{name} is installed, but Furokuya does not list it: VNDB does not know it as a "
                "visual novel."
            )
            code = GAME_NOT_LISTED_ERROR_CODE
        return {"success": False, "error": error, "error_code": code, "logs": []}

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
        lock_wait: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Hold the per-install lock around one engine call and collect logs.

        A busy lock is polled: the wait is logged, ends with ``error_code``
        ``install_busy`` after ``lock_wait`` seconds (``_LOCK_WAIT_SECONDS``). A daemon job whose cancel
        was requested before the engine is called ends with ``error_code``
        ``cancelled``. The engine is not called in either case. Log lines the user has to see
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

        def _stop_if_cancelled() -> None:
            if _job_cancel_requested():
                raise InstallLockCancelled("cancelled before the action started")

        try:
            _stop_if_cancelled()  # a free lock is taken without a look at the flag
            with install_lock(
                Path(install_path),
                timeout=_LOCK_WAIT_SECONDS if lock_wait is None else lock_wait,
                on_wait=lambda: _log(_LOCK_WAIT_MESSAGE),
                should_cancel=_job_cancel_requested,
            ):
                _stop_if_cancelled()
                success = operation(_log)
        except InstallLockCancelled:
            _log("Cancelled before the action started.")
            return _refused("Cancelled before anything was changed", CANCELLED_ERROR_CODE)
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
        game_data: Optional[GameData] = None,
        patch_data: Optional[PatchData] = None,
        log_callback: Optional[Callable[[str], None]] = None,
        ignore_space: bool = False,
        ignore_update: bool = False,
        backup: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Applies available patch for the specified app_id.

        IPC callers pass only ``app_id``. The desktop window passes the game
        record and patch manifest it has already resolved.
        ``ignore_space`` True is for a user who wants to try although a drive
        seems too full (``error_code`` ``not_enough_space``), ``ignore_update``
        for one who does not want to wait for Steam to finish the game
        (``steam_update_unfinished``). ``backup`` is the user's answer to
        what is saved first (``BACKUP_KINDS``). Without one the setting counts,
        and when that says to ask, nothing is done (``backup_choice_needed``).
        """
        confirmed = self._given(ignore_space=ignore_space, ignore_update=ignore_update)
        note = ""
        # One set of settings for the whole job. The game can be busy for minutes, and
        # another folder or login by then does not fit the patch that was chosen.
        settings = config_snapshot(self.config_manager)
        if game_data is None:
            self._reload_config()
            self.repo.refresh_patches(join_running=True)
            settings = self.repo.last_scan_config or config_snapshot(self.config_manager)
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
            game_data = self._scanned_game(app_id)
            if game_data is None:
                return self._no_game(app_id)
        else:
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
            done = PatchExecutionEngine.apply_patch(
                game_data, patch_data, SettingsSnapshot(settings), log_callback=_log,
                backup=kind, **confirmed
            )
            if done and note:
                _log(UserNote(note))
            return done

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

    def _no_patch(self, app_id: str) -> Dict[str, Any]:
        """Why ``apply_patch`` has nothing to apply."""
        questions = [q for q in self.repo.questions_for(app_id) if q["answer"] is None]
        if questions:
            return {
                "success": False,
                "error": (
                    f"The patch {questions[0]['name']} may be for this game, but Furokuya cannot tell. "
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
            game_data = self._scanned_game(app_id, refresh_patches=True, listed_only=False)
            if game_data is None:
                return self._no_game(app_id)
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
        """What a client offers after ``backup_build_mismatch``; both need a confirm. A light backup has only the first."""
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
            game_data = self._scanned_game(app_id, refresh_patches=True, listed_only=False)
            if game_data is None:
                return {**self._no_game(app_id), "validate_started": False}
            if game_data.get("is_non_steam"):
                # Before the folder: confirming it, or moving the game, would not help.
                return {
                    "success": False,
                    "error": str(PatchExecutionEngine.not_a_steam_game(game_data)),
                    "error_code": NOT_A_STEAM_GAME_ERROR_CODE,
                    "validate_started": False,
                    "logs": [],
                }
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
            return self._no_game(app_id)

        steam_root = self.steam_scanner.get_steam_root()
        if not steam_root:
            return {"success": False, "error": "Steam root directory not found"}

        outcome: Dict[str, Any] = {}

        def _apply(_log: Callable[[str], None]) -> bool:
            # A shortcut that shares its id is listed under another one, but Steam names its prefix after its own.
            cancel = getattr(_JOB_CONTEXT, "cancel_event", None)
            in_a_job = {"should_cancel": cancel.is_set, "log_callback": _log} if cancel is not None else {}
            success, message = CodecFixer.apply_video_fixes(
                str(game_data.get("shortcut_app_id") or app_id), **in_a_job
            )
            outcome["success"] = success
            outcome["message"] = message
            return success

        result = self._run_mutation(
            str(game_data.get("path") or ""), log_callback, _apply, lock_wait=_CODEC_LOCK_WAIT_SECONDS
        )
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
        self.vndb_scanner.reload_if_changed()
        steam_root = self._steam_root_path()

        def _manager() -> Any:
            from .cover_art_manager import CoverArtManager
            from .non_steam_manager import NonSteamManager

            return NonSteamManager(
                steam_root=steam_root,
                vndb_scanner=self.vndb_scanner,
                cover_manager=CoverArtManager(art_settings=lambda: self.config_manager.config),
                config_manager=self.config_manager,
            )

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
    """UNIX Domain Socket JSON-RPC 2.0 Server for Furokuya."""

    def __init__(self, service: Optional[FurokuyaService] = None, socket_path: Optional[Path] = None):
        self.service = service or FurokuyaService()
        self.socket_path = socket_path or _current_socket_path()
        self.running = False
        self._accepting = False
        self._server_sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._job_order: list[str] = []
        self._finish_count = 0
        self._jobs_lock = threading.Lock()
        self._work: queue.Queue = queue.Queue()
        self._worker: Optional[threading.Thread] = None
        self._cancel_events: Dict[str, threading.Event] = {}
        self._abandoned: List[threading.Thread] = []
        self._abandoned_lock = threading.Lock()
        self._lock_fd: Optional[int] = None
        # Device and inode of the socket file this server made.
        self._socket_id: Optional[Tuple[int, int]] = None
        self._stop_lock = threading.Lock()
        self._stop_started = False
        self._stopped = threading.Event()
        self._clients_lock = threading.Lock()
        self._client_count = 0
        self.job_timeouts: Dict[str, Optional[float]] = dict(DEFAULT_JOB_TIMEOUTS)
        self.stop_grace = DEFAULT_STOP_GRACE_SECONDS
        self.result_linger = RESULT_LINGER_SECONDS
        self.first_steam_check_delay = 0.0
        self.steam_check_interval = STEAM_CHECK_SECONDS
        self._stopping = threading.Event()
        self._steam_checker: Optional[threading.Thread] = None
        self._steam_check_job: Optional[str] = None
        self._steam_check_error = ""
        self.max_request_bytes = DEFAULT_MAX_REQUEST_BYTES
        self.client_idle_timeout = DEFAULT_CLIENT_IDLE_TIMEOUT
        self.max_clients = DEFAULT_MAX_CLIENTS
        self.accept_retry_delay = ACCEPT_RETRY_SECONDS

    def _socket_is_live(self) -> bool:
        """True when something accepts connections on ``socket_path``."""
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(1.0)
        try:
            probe.connect(str(self.socket_path))
        except (socket.timeout, BlockingIOError):
            # Alive, but its backlog is full.
            return True
        except OSError:
            return False
        finally:
            probe.close()
        return True

    def _take_daemon_lock(self) -> None:
        """Hold ``<socket>.lock`` until the socket is gone, so two daemons never share a path.

        The socket alone cannot tell: it is missing while a daemon starts and
        ends. The file itself stays, because another daemon may be waiting for it.
        """
        path = self.socket_path.with_name(self.socket_path.name + ".lock")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise DaemonAlreadyRunningError(f"Another Furokuya daemon is already running for {self.socket_path}") from None
        except OSError as exc:
            # A drive without file locks: only the socket can tell then.
            logger.warning("Could not lock %s: %s", path, exc)
        self._lock_fd = fd

    def start(self, background: bool = False):
        """Starts the socket server listening for connections.

        Raises ``DaemonAlreadyRunningError`` when another daemon holds the lock
        or answers on the socket, and ``SocketUnavailableError`` when the socket
        cannot be made. A stale socket file is replaced. Does nothing when ``stop``
        was called before: a signal can come while the daemon still starts.
        """
        with self._stop_lock:  # stop() waits for this, and then finds what it has to end
            if self._stop_started:
                logger.info("Not started: asked to stop already")
                return
            try:
                self._listen()
            except OSError as exc:
                raise SocketUnavailableError(
                    f"Furokuya cannot use the folder {self.socket_path.parent} for its socket: {exc.strerror or exc}"
                ) from exc
        logger.info(f"Furokuya IPC server listening on {self.socket_path}")
        delay = self.first_steam_check_delay
        if delay <= 0:
            self._queue_pending_steam_changes()
            delay = self.steam_check_interval
        with self._stop_lock:
            if not self._stop_started:
                checker = threading.Thread(
                    target=self._steam_check_loop, args=(delay,), name="FurokuyaSteamCheck", daemon=True
                )
                checker.start()
                self._steam_checker = checker

        if background:
            thread = threading.Thread(target=self._accept_loop, daemon=True)
            thread.start()
            self._thread = thread
        else:
            self._accept_loop()

    def _listen(self) -> None:
        """Make the socket and the job queue."""
        ensure_private_cache_dir(self.socket_path.parent)
        self._take_daemon_lock()
        if self.socket_path.exists() or self.socket_path.is_socket():
            # A daemon of an older version holds no lock.
            if self._socket_is_live():
                raise DaemonAlreadyRunningError(
                    f"Another Furokuya daemon is already listening on {self.socket_path}"
                )
            try:
                self.socket_path.unlink()
            except OSError:
                pass

        server_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        # The file gets its name once it answers: a client that waits for it would be refused before.
        # The other name is as long, because the path of a socket may have only 107 characters.
        unfinished = self.socket_path.with_name(self.socket_path.name[:-1] + "~")
        unfinished.unlink(missing_ok=True)  # of a daemon that was killed here
        try:
            server_sock.bind(str(unfinished))
            # 0o600 permissions so only the local user can invoke.
            try:
                os.chmod(unfinished, 0o600)
            except OSError as exc:
                logger.warning("Could not set %s to mode 0600: %s", self.socket_path, exc)
            server_sock.listen(16)
            os.replace(unfinished, self.socket_path)
        except OSError:
            server_sock.close()
            with contextlib.suppress(OSError):
                unfinished.unlink(missing_ok=True)
            raise
        self._socket_id = self._socket_file_id()
        # Short accept timeout so the loop notices stop() without a wake-up call.
        server_sock.settimeout(0.2)
        self._server_sock = server_sock

        worker = threading.Thread(target=self._worker_loop, name="FurokuyaJobQueue", daemon=True)
        worker.start()
        self._worker = worker
        self._accepting = True
        self.running = True

    def stop(self):
        """Stop the server after the running job is done.

        New work is refused at once and queued jobs are cancelled, also a running
        one that has not begun to change its game. The socket
        stays up (so clients can read job results) until the running job
        returns or reaches its time limit; jobs already past their limit get
        ``stop_grace`` more seconds. After a job that finished meanwhile it stays
        ``result_linger`` more seconds. Then the socket is closed and removed.
        A second call waits for the first to finish.
        """
        with self._stop_lock:
            first = not self._stop_started
            self._stop_started = True
        if not first:
            self._stopped.wait()
            return
        try:
            running = self._close_the_queue("Cancelled: the daemon is stopping")
            if self._steam_checker is not None:
                self._steam_checker.join()
            worker = self._worker
            if worker is not None:
                self._work.put(None)
                if worker is not threading.current_thread():
                    worker.join()
                self._worker = None
            self._wait_for_abandoned_jobs()
            if any("timed_out" not in record for record in running):  # those have no result
                self._linger()
        finally:
            self.running = False
            self._close_socket()
            self._stopped.set()

    def wait_stopped(self) -> None:
        """Return when ``stop``, which another thread runs, is done. Signals are handled meanwhile."""
        self._stopped.wait()

    def _close_socket(self) -> None:
        if self._socket_id is not None and self._socket_id == self._socket_file_id():
            try:
                self.socket_path.unlink()
            except OSError as exc:
                logger.warning("Could not delete the socket %s: %s", self.socket_path, exc)
        self._socket_id = None
        if self._server_sock:
            try:
                self._server_sock.close()
            except Exception:
                pass
        if self._lock_fd is not None:
            os.close(self._lock_fd)  # and with it the lock
            self._lock_fd = None

    def _socket_file_id(self) -> Optional[Tuple[int, int]]:
        try:
            info = os.lstat(self.socket_path)
        except OSError:
            return None
        return info.st_dev, info.st_ino

    def _linger(self) -> None:
        """Let clients that poll read the result of the last job."""
        time.sleep(max(0.0, float(self.result_linger)))

    def _close_the_queue(self, reason: str) -> List[Dict[str, Any]]:
        """Take no more jobs and cancel what has not begun its work. Returns the jobs that run."""
        with self._jobs_lock:
            self._accepting = False
            running = [record for record in self._jobs.values() if record["status"] == "running"]
            for event in self._cancel_events.values():
                event.set()  # a job that has not reached the engine yet does not begin now
            for record in list(self._jobs.values()):
                if record["status"] == "queued":
                    self._end_locked(record, "cancelled", reason)
            self._stopping.set()
            return running

    def _wait_for_abandoned_jobs(self) -> None:
        deadline = time.monotonic() + max(0.0, float(self.stop_grace))
        for thread in self._stuck_job_threads():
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

    @property
    def stop_requested(self) -> bool:
        return self._stop_started

    def _accept_loop(self) -> None:
        """Take connections until the server has stopped, or until it cannot listen any more."""
        server_sock = self._server_sock
        in_trouble = False  # not the same line every second
        while self.running and server_sock is not None:
            try:
                conn, _ = server_sock.accept()
            except socket.timeout:
                in_trouble = False
                continue
            except OSError as exc:
                if not self.running:
                    return
                if exc.errno in _LISTENING_IS_OVER:
                    logger.error("The daemon cannot take connections any more: %s", exc)
                    return
                problem: Exception = exc
            else:
                try:
                    self._start_client(conn)
                    in_trouble = False
                    continue
                except RuntimeError as exc:  # no thread for it
                    conn.close()
                    problem = exc
            if not in_trouble:
                logger.error("Could not take a connection, trying again: %s", problem)
            in_trouble = True
            self._stopped.wait(self.accept_retry_delay)

    def _start_client(self, conn: socket.socket) -> None:
        with self._clients_lock:
            full = self._client_count >= self.max_clients
            if not full:
                self._client_count += 1
        try:
            threading.Thread(
                target=self._reject_client if full else self._handle_client, args=(conn,), daemon=True
            ).start()
        except RuntimeError:
            if not full:
                with self._clients_lock:
                    self._client_count -= 1
            raise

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
        params = req.get("params")
        if not isinstance(method, str):
            message = "Invalid Request: method must be a string"
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": message}}

        try:
            if params is None:
                params = {}
            elif not isinstance(params, dict):
                raise InvalidParamsError("params must be a JSON object")
            res: Any
            if method == "get_status":
                res = self.service.get_status()
                # Busy while a timed-out job still works: new jobs end as install_busy.
                if self._stuck_job_threads():
                    res["busy"] = True
            elif method == "dismiss_config_warning":
                res = self.service.dismiss_config_warning()
            elif method in _JOB_METHODS:
                if method in _GAME_JOB_METHODS:
                    params = {**params, "app_id": _app_id_param(params)}
                res = self._enqueue(method, params)
            elif method == "get_job":
                res = self._get_job(_job_id_param(params))
            elif method == "list_jobs":
                res = self._list_jobs()
            elif method == "cancel_job":
                res = self._cancel_job(_job_id_param(params))
            elif method == "choose_patch_game":
                location = _text_param(params, "patch")
                if "app_id" not in params:
                    raise InvalidParamsError("app_id must be an app id, or null for none of the games")
                chosen = "" if params["app_id"] in (None, "") else _app_id_param(params)
                res = self.service.choose_patch_game(location, chosen)
            elif method == "stop":
                threading.Thread(target=self.stop, daemon=True).start()
                res = {"status": "stopping"}
            elif method in _STEAM_CLIENT_METHODS:
                res = self._steam_client_rpc(method, params)
            else:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method '{method}' not found"}}

            return {"jsonrpc": "2.0", "id": req_id, "result": res}
        except InvalidParamsError as e:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Invalid params: {e}"}}
        except Exception as e:
            logger.error(f"Error handling RPC method {method}: {e}")
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(e)}}

    def _steam_client_rpc(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if method == "steam_client_hello":
            return steam_guard.record_plugin_hello(
                _text_list_param(params, "capabilities"),
                plugin_version=_optional_text_param(params, "plugin_version"),
            )
        if method == "steam_changes_list":
            return {
                "changes": steam_guard.changes_for_plugin(steam_root=self._steam_root()),
                "label": steam_guard.PENDING_LABEL,
            }
        if method == "steam_launch_options_compute":
            wrapper = _text_param(params, "wrapper_path")
            # The plugin writes the answer to Steam, so nothing is guessed here:
            # "" for a missing ``current`` would erase the user's options.
            current = _text_param(params, "current", empty=True)
            enabled = params.get("enabled")
            if not isinstance(enabled, bool):
                raise InvalidParamsError("enabled must be true or false")
            if enabled:
                steam_guard.check_luna_enable(wrapper, self._steam_root())
            return {"launch_options": steam_guard.compute_launch_options(current, wrapper, enabled)}
        if method == "steam_change_done":
            return steam_guard.finish_plugin_change(
                _text_param(params, "change_id", empty=True),
                params.get("ok") is True,
                error=_optional_text_param(params, "error"),
            )
        if method == "steam_failures_dismiss":
            return {"dismissed": steam_guard.dismiss_failures(_text_list_param(params, "ids"))}
        return steam_guard.pending_status(steam_root=self._steam_root())

    def _steam_root(self) -> Optional[Path]:
        scanner = getattr(self.service, "steam_scanner", None)
        root = scanner.get_steam_root() if scanner is not None else None
        return Path(root) if isinstance(root, (str, Path)) and str(root) else None

    def _enqueue(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Record a job and hand it to the single worker. The caller returns now."""
        job_id = uuid.uuid4().hex
        record: Dict[str, Any] = {
            "job_id": job_id,
            "method": method,
            "status": "queued",
            "result": None,
            "error": None,
            "logs": [],
            "params": dict(params),
            "queued_at": time.time(),
            "started_at": None,
            "finished_at": None,
        }
        with self._jobs_lock:
            # Under the lock: a job put behind the end of the queue would never end.
            if not self._accepting:
                raise RuntimeError("server is stopping")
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
            except Exception as exc:  # no thread for it, for example
                logger.error("Job %s could not run: %s", job_id, exc, exc_info=True)
                self._finish_job(job_id, "failed", error=str(exc))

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
                record["result"] = {
                    "success": False,
                    "error": (
                        "Another Furokuya job ran past its time limit and is still working; "
                        "try again when it has finished"
                    ),
                    "error_code": INSTALL_BUSY_ERROR_CODE,
                    "logs": [],
                }
                record["logs"].append(
                    f"Not started: {stuck[0].name} is still running past its time limit"
                )
                self._end_locked(record, "succeeded")
                return
            record["status"] = "running"
            record["started_at"] = time.time()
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
                # The result of a scan is a map of games, so this stands beside it.
                source = self.service.patch_source() if method == "scan_games" else None
            except BaseException as exc:  # also SystemExit: the job must not stay "running"
                logger.error("Job %s (%s) failed: %r", job_id, method, exc)
                known = isinstance(exc, Exception) and str(exc)
                self._finish_job(job_id, "failed", error=str(exc) if known else repr(exc))
                return
            cancelled = isinstance(result, dict) and result.get("error_code") == CANCELLED_ERROR_CODE
            self._finish_job(job_id, "cancelled" if cancelled else "succeeded", result=result, patch_source=source)

        thread = threading.Thread(target=_run, name=f"FurokuyaJob-{method}-{job_id[:8]}", daemon=True)
        thread.start()
        limit = self.job_timeouts.get(method)
        thread.join(limit)
        if not thread.is_alive() or limit is None:
            return

        message = f"Job ran past its time limit of {limit:g} seconds and timed out"
        self._abandon(thread)  # first, so nobody sees the timeout without ``busy``
        with self._jobs_lock:
            current = self._jobs.get(job_id)
            if current is not None and current["status"] == "running":
                current["timed_out"] = True
                current["logs"].append(message)
                self._cancel_events.pop(job_id, None)
                self._end_locked(current, "failed", f"timed out after {limit:g} seconds")
        cancel_event.set()
        logger.error("Job %s (%s): %s", job_id, method, message)

    def _abandon(self, thread: threading.Thread) -> None:
        with self._abandoned_lock:
            self._abandoned.append(thread)

    def _stuck_job_threads(self) -> List[threading.Thread]:
        """Threads of jobs that timed out and are still running."""
        with self._abandoned_lock:  # get_status asks this from another thread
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
            current["result"] = result
            if isinstance(patch_source, dict):
                current["patch_source"] = patch_source
            self._end_locked(current, status, error)

    def _end_locked(self, record: Dict[str, Any], status: str, error: Optional[str] = None) -> None:
        """Give a job its last status. The jobs that ended first leave the list first."""
        record["status"] = status
        record["finished_at"] = time.time()
        self._finish_count += 1  # the clock can be set back
        record["finish_order"] = self._finish_count
        if error is not None:
            record["error"] = error
        finished = [item for item in self._jobs.values() if item["status"] in _TERMINAL_JOB_STATUSES]
        finished.sort(key=lambda item: item["finish_order"])
        for item in finished[:-_FINISHED_JOB_CAP]:
            self._job_order.remove(item["job_id"])
            del self._jobs[item["job_id"]]

    def _cancel_job(self, job_id: Any) -> Dict[str, Any]:
        """Cancel a queued job, or ask a running one to give up before it changes its game."""
        if not isinstance(job_id, str) or not job_id:
            return {"job_id": job_id if isinstance(job_id, str) else None, "status": "missing"}
        with self._jobs_lock:
            record = self._jobs.get(job_id)
            if record is None:
                return {"job_id": job_id, "status": "missing"}
            if record["status"] == "queued":
                self._end_locked(record, "cancelled", "Cancelled before it started")
                return {"job_id": job_id, "status": "cancelled"}
            if record["status"] == "running":
                event = self._cancel_events.get(job_id)
                if event is not None:
                    event.set()
                record["logs"].append("Cancel requested")
                return {"job_id": job_id, "status": "running", "cancel_requested": True}
            return {"job_id": job_id, "status": record["status"]}

    def _call_service(self, method: str, params: Dict[str, Any], log: Callable[[str], None]) -> Any:
        app_id = str(params.get("app_id") or "")
        if method == "scan_games":
            return self.service.scan_games()
        # What the user confirmed. Anything but a real ``true`` counts as no.
        confirmed: Dict[str, Any] = {name: True for name in _CONFIRM_PARAMS.get(method, ()) if params.get(name) is True}
        if method == "apply_patch":
            if params.get("backup") in BACKUP_KINDS:
                confirmed["backup"] = params["backup"]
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
            "app_id": record["params"].get("app_id") if record["method"] in _GAME_JOB_METHODS else None,
            "status": record["status"],
            "result": record["result"],
            "error": record["error"],
            "logs": list(record["logs"]),
            "queued_at": record["queued_at"],
            "started_at": record["started_at"],
            "finished_at": record["finished_at"],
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


class FurokuyaClient:
    """Python client for Decky plugins and external processes to communicate with Furokuya."""

    def __init__(self, socket_path: Optional[Path] = None):
        self.socket_path = socket_path or _current_socket_path()
        self._msg_id = 0

    def call(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 30.0) -> Any:
        """Sends a JSON-RPC 2.0 request over the UNIX socket and returns the result."""
        if not self.socket_path.exists():
            raise ConnectionError(
                f"Furokuya IPC socket not found at {self.socket_path}. Is the daemon running "
                "('systemctl --user start furokuya.service' or 'furokuya --daemon')?"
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

    def apply_patch(
        self, app_id: str, ignore_space: bool = False, ignore_update: bool = False, backup: Optional[str] = None
    ) -> Dict[str, Any]:
        given = FurokuyaService._given(ignore_space=ignore_space, ignore_update=ignore_update)
        if backup is not None:
            given["backup"] = backup
        return self.submit("apply_patch", {"app_id": str(app_id), **given})

    def choose_patch_game(self, patch: str, app_id: Optional[str]) -> Dict[str, Any]:
        """Say which game a patch is for. ``app_id`` None means none of the candidates."""
        return self.call("choose_patch_game", {"patch": patch, "app_id": app_id})

    def restore_backup(
        self, app_id: str, allow_build_mismatch: bool = False, ignore_space: bool = False, ignore_update: bool = False
    ) -> Dict[str, Any]:
        given = FurokuyaService._given(
            allow_build_mismatch=allow_build_mismatch, ignore_space=ignore_space, ignore_update=ignore_update
        )
        return self.submit("restore_backup", {"app_id": str(app_id), **given})

    def restore_via_steam(self, app_id: str, ignore_space: bool = False) -> Dict[str, Any]:
        given = FurokuyaService._given(ignore_space=ignore_space)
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
    "Refusing to run the Furokuya daemon as root: it would read root's settings, put its "
    "socket where the plugin does not look, and leave root-owned files in game folders "
    "that Steam cannot update. Start it as the desktop user instead "
    "(systemctl --user start furokuya.service)."
)


def run_ipc_server(server: Optional[IPCServer] = None, euid: Optional[int] = None) -> int:
    """Run the IPC server in the foreground until ``stop``, SIGTERM, SIGINT or SIGHUP.

    A signal starts the same drain as the ``stop`` method: queued jobs are
    cancelled and the running job is allowed to finish before the socket goes
    away. A SIGINT at least ``SECOND_SIGNAL_AFTER_S`` after the first signal ends
    the process at once. Unlike in the window, a second SIGTERM does not: scripts
    send it (install.sh each time it runs), and none of them means to cut a patch off.
    Returns the process exit code: ``EXIT_ALREADY_RUNNING`` when another
    daemon already runs, ``EXIT_REFUSED_ROOT`` when started as root (nothing
    is read or created then), ``EXIT_NO_SOCKET`` when the socket
    or Furokuya's own folders cannot be made, ``EXIT_STOPPED_LISTENING`` when it stopped working.
    """
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    if (os.geteuid() if euid is None else euid) == 0:
        logger.error("%s", ROOT_REFUSAL_MESSAGE)
        return EXIT_REFUSED_ROOT
    if server is None:
        try:
            server = IPCServer()
        except OSError as exc:  # its settings, cache and socket all need a folder of the user
            logger.error("Furokuya cannot use the folders of this user (HOME is %s): %s", os.environ.get("HOME", "not set"), exc)
            return EXIT_NO_SOCKET
    server.first_steam_check_delay = FIRST_STEAM_CHECK_SECONDS
    stopper: List[threading.Thread] = []

    def _begin_stop() -> None:
        if not stopper:
            thread = threading.Thread(target=server.stop, name="FurokuyaStop", daemon=True)
            thread.start()
            stopper.append(thread)

    first_signal: List[float] = []

    def _on_signal(signum: int, _frame: Any) -> None:
        now = time.monotonic()
        if not first_signal:
            first_signal.append(now)
            logger.info(
                "Signal %s: finishing the running job, then shutting down. "
                "A later Ctrl-C (SIGINT) ends Furokuya at once and cuts the job off", signum
            )
            _begin_stop()
        elif signum == signal.SIGINT and now - first_signal[0] >= SECOND_SIGNAL_AFTER_S:
            signal.signal(signum, signal.SIG_DFL)
            signal.raise_signal(signum)

    previous: Dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            if signum == signal.SIGHUP and signal.getsignal(signum) == signal.SIG_IGN:
                continue  # started with nohup: it is meant to outlive the terminal
            previous[signum] = signal.signal(signum, _on_signal)
    code = 0
    try:
        server.start(background=False)
        if not server.stop_requested:
            code = EXIT_STOPPED_LISTENING
    except DaemonAlreadyRunningError as exc:
        logger.error("%s", exc)
        code = EXIT_ALREADY_RUNNING
    except SocketUnavailableError as exc:
        logger.error("%s", exc)
        code = EXIT_NO_SOCKET
    finally:
        # The handlers stay until the last job is done, or a signal would end it.
        try:
            _begin_stop()
        except RuntimeError:  # no thread for it
            server.stop()
        server.wait_stopped()
        for restored, handler in previous.items():
            signal.signal(restored, handler)
    return code
