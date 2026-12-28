"""What a patch saves first, so that it can be undone: what the user chose, and what to ask.

A light backup holds the files the patch replaces, a full one takes as much space as the
game. A Steam game can get its original files from Steam again, so the two kinds of games
have a choice, and a default, of their own.
"""

import logging
import shutil
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Union

from .backup_manager import BackupManager
from .disk_space import format_bytes, tree_size
from .exceptions import BackupError
from .swap_recovery import put_back_missing_game
from .types import BACKUP_FULL, BACKUP_KINDS, BACKUP_LIGHT, BACKUP_NONE

logger = logging.getLogger(__name__)

ASK = "ask"
STEAM_KEY, NON_STEAM_KEY = "full_backup_steam", "full_backup_non_steam"
_OLD_NAMES = {"always": BACKUP_FULL, "never": BACKUP_NONE}  # from before there were light backups


def setting_key(non_steam: bool) -> str:
    return NON_STEAM_KEY if non_steam else STEAM_KEY


def chosen(config: Mapping[str, Any], non_steam: bool) -> str:
    """The setting for this kind of game. Anything unknown in the file means that Furokuya asks."""
    value = config.get(setting_key(non_steam))
    if not isinstance(value, str):
        return ASK
    value = _OLD_NAMES.get(value, value)
    return value if value in BACKUP_KINDS else ASK


def suggested(non_steam: bool) -> str:
    return BACKUP_LIGHT if non_steam else BACKUP_NONE


def decided(config: Mapping[str, Any], non_steam: bool, install_path: Union[str, Path]) -> Optional[str]:
    """What a patch saves first, or None when the user has to be asked.

    There is nothing to ask when the game has a backup that is used again, or
    when a patch is in it already: its original files are gone.
    """
    choice = chosen(config, non_steam)
    if choice != ASK:
        return choice
    put_back_missing_game(install_path)  # after a crash its only copy may wait beside its place
    if not Path(install_path).is_dir():
        return BACKUP_NONE
    try:
        if BackupManager.has_patch_record(install_path) or BackupManager.backup_to_reuse(install_path) is not None:
            return BACKUP_NONE
    except BackupError:
        return BACKUP_NONE  # the patch stops at the same problem, and says what it is
    return None


def question(non_steam: bool, install_path: Union[str, Path]) -> Dict[str, Any]:
    """What to ask: the text, and the numbers in it (without ``free`` when the drive does not tell)."""
    install_dir = BackupManager.real_install_dir(install_path)
    own = (BackupManager.BACKUP_DIR_NAME, BackupManager.MOVED_ASIDE_DIR_NAME)
    size = max(0, tree_size(install_dir) - sum(tree_size(install_dir / name) for name in own))
    asked: Dict[str, Any] = {"backup_size": size}
    space = f"about {format_bytes(size)}"
    try:
        asked["free"] = shutil.disk_usage(install_dir).free
        space += f", and {format_bytes(asked['free'])} are free"
    except OSError as exc:
        logger.warning("Cannot tell how much is free for a backup of %s: %s", install_dir.name, exc)
    without = (
        "this patch cannot be undone. You would have to install the game again."
        if non_steam else
        "you can still undo the patch with Restore via Steam, which downloads the original files again."
    )
    asked["text"] = (
        "Light backup: only the original files the patch replaces. Furokuya can undo the patch with it, and it is "
        "usually small.\n\n"
        f"Full backup: a copy of the whole game. It needs {space}.\n\n"
        f"No backup: {without}\n\n"
        "If the patch fails, your game stays as it is in any case."
    )
    return asked
