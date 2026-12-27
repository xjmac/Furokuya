"""What Steam is doing with a game, from the app manifest it keeps for it.

``StateFlags`` in ``appmanifest_<id>.acf`` is a set of bits. ``require_ready``
decides from them whether Furokuya may change the game folder now:

- No manifest, or one that cannot be read: yes. Nothing is known then, and a
  damaged Steam library must not lock anyone out.
- Fully installed: yes, also when an update is due. A due update can wait for
  weeks, because Steam installs it when it wants to or when the user plays.
- An update, download or file check is running: no. Steam writes to the folder.
- The same bits while Steam is closed, a paused update, or a game that is not
  fully installed: only when the user says so. A backup made now may not be a
  complete game. A user who cannot or does not want to finish the update still
  gets on.

Restore via Steam is what repairs such a game, so only a running update stops it.
"""

import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional, Union

from . import install_lock, steam_guard, steam_paths
from .exceptions import SteamBusyError, SteamUpdateUnfinishedError

logger = logging.getLogger(__name__)

UPDATE_REQUIRED = 2
FULLY_INSTALLED = 4
_FILES_MISSING = 32
_FILES_CORRUPT = 128
_UPDATE_RUNNING = 256
_UPDATE_PAUSED = 512
_UPDATE_STARTED = 1024
# Uninstalling, backup running, reconfiguring, validating, adding files, preallocating,
# downloading, staging, committing, stopping an update.
_WRITING = 2048 | 4096 | 65536 | 131072 | 262144 | 524288 | 1048576 | 2097152 | 4194304 | 8388608
_BUSY = _UPDATE_RUNNING | _UPDATE_STARTED | _WRITING

# How long a file check that Furokuya asked for counts as running when the manifest does not show it.
CHECK_SECONDS = 120.0


def manifest_path(install_dir: Union[str, Path], app_id: object) -> Optional[Path]:
    """The app manifest of a game, or None when the folder is not one of a Steam library.

    ``install_dir`` is the path Steam uses: for a game behind a link, the link.
    """
    app = str(app_id or "").strip()
    folder = Path(install_dir)
    if not (app.isascii() and app.isdigit()) or folder.parent.name != "common":
        return None
    return folder.parent.parent / f"appmanifest_{app}.acf"


def read_app_state(install_dir: Union[str, Path], app_id: object) -> Optional[Dict[str, Any]]:
    """``AppState`` of the game's manifest, or None when it is missing or cannot be read."""
    path = manifest_path(install_dir, app_id)
    if path is None:
        return None
    try:
        import vdf

        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            data = vdf.load(handle)
    except Exception:  # vdf raises several types on bad input
        return None
    state = data.get("AppState") if isinstance(data, dict) else None
    return state if isinstance(state, dict) else None


def _flags(state: Optional[Dict[str, Any]]) -> Optional[int]:
    text = str((state or {}).get("StateFlags") or "").strip()
    return int(text) if text.isascii() and text.isdigit() else None


def _check_mark(app_id: object) -> Path:
    return install_lock.LOCK_DIR.parent / "steam-checks" / str(app_id)


def remember_check(app_id: object, started: float) -> None:
    """Note that Furokuya asked Steam to check the files of a game. ``started`` is a ``time.time()``."""
    mark = _check_mark(app_id)
    try:
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.touch()
        os.utime(mark, (started, started))
    except OSError as exc:
        logger.warning("Could not note the Steam file check of app %s: %s", app_id, exc)


def _check_is_running(manifest: Path, app_id: object, flags: Optional[int]) -> bool:
    """True shortly after Furokuya asked for a check, until Steam has written that the game is ready."""
    try:
        started = _check_mark(app_id).stat().st_mtime
    except OSError:
        return False
    if not 0 <= time.time() - started < CHECK_SECONDS:
        return False
    try:
        written = manifest.stat().st_mtime
    except OSError:
        return True
    ready = flags is not None and flags & FULLY_INSTALLED and not flags & _BUSY
    return not (ready and written > started)


def require_ready(
    install_dir: Union[str, Path],
    app_id: object,
    name: str,
    *,
    ignore_unfinished: bool = False,
    repairing: bool = False,
) -> bool:
    """Raise when Steam works on the game, or has not finished it. Reads the manifest anew each time.

    Returns True when an update is due that will replace files later.
    ``ignore_unfinished`` is the user's yes to an unfinished game; ``repairing``
    is for Restore via Steam.
    """
    manifest = manifest_path(install_dir, app_id)
    if manifest is None:
        return False
    flags = _flags(read_app_state(install_dir, app_id))
    if _check_is_running(manifest, app_id, flags):
        raise SteamBusyError(
            f"Furokuya asked Steam a moment ago to check the files of {name}. Nothing was changed. "
            "Wait until Steam is done, then try again."
        )
    if flags is None:
        return False
    paused = bool(flags & _UPDATE_PAUSED) and not flags & _WRITING
    if flags & _BUSY and not paused and steam_guard.is_steam_running(steam_root=steam_paths.resolve_steam_root()):
        raise SteamBusyError(
            f"Steam is updating or checking {name} right now. Nothing was changed. "
            "Wait until Steam is done, or pause it under Downloads in Steam, then try again."
        )
    if repairing:
        return False
    unfinished = flags & (_BUSY | _UPDATE_PAUSED | _FILES_MISSING | _FILES_CORRUPT) or not flags & FULLY_INSTALLED
    if unfinished:
        if not ignore_unfinished:
            raise SteamUpdateUnfinishedError(
                f"Steam has not finished installing or updating {name}, so its files may not be complete. "
                "Nothing was changed. Let Steam finish first, then try again."
            )
        logger.warning("Going on although Steam has not finished %s (StateFlags %s), as confirmed", name, flags)
    return bool(flags & UPDATE_REQUIRED)
