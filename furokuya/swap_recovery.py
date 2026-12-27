"""Put a game back whose folder is missing because a patch or restore was cut off between its two renames."""

import logging
import os
from pathlib import Path
from typing import Union

from .backup_manager import BackupManager
from .exceptions import BackupError
from .install_lock import InstallLockTimeout, install_lock

logger = logging.getLogger(__name__)


def game_folder_exists(folder: Union[str, Path]) -> bool:
    """True when the game is there, also while its only copy waits under Furokuya's own name to be put back.

    False for a folder on a network drive that does not answer.
    """
    folder = Path(folder)
    # Looked at twice: another Furokuya may finish its swap between the first two checks.
    return os.path.isdir(folder) or _waits_to_be_put_back(folder) or os.path.isdir(folder)


def _waits_to_be_put_back(folder: Path) -> bool:
    try:
        return BackupManager.has_interrupted_swap(BackupManager.real_install_dir(folder))
    except (OSError, RuntimeError):  # a link that leads to itself
        return False


def _is_gone_or_empty(install_dir: Path) -> bool:
    if not os.path.lexists(install_dir):
        return True
    return install_dir.is_dir() and not BackupManager._tree_has_files(install_dir)


def put_back_missing_game(folder: Union[str, Path]) -> None:
    """Undo a swap that left the game without its folder, or with an empty one.

    Library scans call this, so it never waits: a game that another action holds
    is left to that action. Everything slower or less clear (deleting a finished
    swap's old copy, two different copies) is left to the next patch or restore.
    """
    folder = Path(folder)
    if not _waits_to_be_put_back(folder):
        return
    try:
        install_dir = BackupManager.real_install_dir(folder)
        if not _is_gone_or_empty(install_dir):
            return
        with install_lock(install_dir, timeout=0):
            if _is_gone_or_empty(install_dir):
                BackupManager.recover_interrupted_swap(install_dir)
    except InstallLockTimeout:
        logger.info("%s is being changed right now, so it is left alone", folder.name)
    except (OSError, BackupError) as exc:
        logger.warning("Could not put %s back after an interrupted change: %s", folder.name, exc)
