"""Whether a patch first saves a full backup of the game: what the user chose, and what to ask.

A full backup takes as much space as the game. A Steam game can get its original files
from Steam again, so the two kinds of games have a choice, and a default, of their own.
"""

import logging
import shutil
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Union

from .backup_manager import BackupManager
from .disk_space import format_bytes, tree_size
from .exceptions import BackupError
from .swap_recovery import put_back_missing_game

logger = logging.getLogger(__name__)

ASK, ALWAYS, NEVER = "ask", "always", "never"
STEAM_KEY, NON_STEAM_KEY = "full_backup_steam", "full_backup_non_steam"


def setting_key(non_steam: bool) -> str:
    return NON_STEAM_KEY if non_steam else STEAM_KEY


def chosen(config: Mapping[str, Any], non_steam: bool) -> str:
    """The setting for this kind of game. Anything unknown in the file means that Furokuya asks."""
    value = config.get(setting_key(non_steam))
    return value if value in (ALWAYS, NEVER) else ASK


def decided(config: Mapping[str, Any], non_steam: bool, install_path: Union[str, Path]) -> Optional[bool]:
    """Whether a patch saves a new full backup, or None when the user has to be asked.

    There is nothing to ask when the game has a backup that is used again, or
    when a patch is in it already: a copy would not be the original game.
    """
    choice = chosen(config, non_steam)
    if choice != ASK:
        return choice == ALWAYS
    put_back_missing_game(install_path)  # after a crash its only copy may wait beside its place
    if not Path(install_path).is_dir():
        return False
    try:
        if BackupManager.has_patch_record(install_path) or BackupManager.backup_to_reuse(install_path) is not None:
            return False
    except BackupError:
        return False  # the patch stops at the same problem, and says what it is
    return None


def question(non_steam: bool, install_path: Union[str, Path]) -> Dict[str, Any]:
    """What to ask: the text, and the numbers in it (without ``free`` when the drive does not tell)."""
    install_dir = BackupManager.real_install_dir(install_path)
    own = (BackupManager.BACKUP_DIR_NAME, BackupManager.MOVED_ASIDE_DIR_NAME)
    size = max(0, tree_size(install_dir) - sum(tree_size(install_dir / name) for name in own))
    asked: Dict[str, Any] = {"backup_size": size}
    space = f"It needs about {format_bytes(size)}"
    try:
        asked["free"] = shutil.disk_usage(install_dir).free
        space += f", and {format_bytes(asked['free'])} are free"
    except OSError as exc:
        logger.warning("Cannot tell how much is free for a backup of %s: %s", install_dir.name, exc)
    without = (
        "Without one, this patch cannot be undone: to get the original game back, you would have to install it again."
        if non_steam else
        "Without one, you can still undo the patch with Restore via Steam, which downloads the original files again."
    )
    asked["text"] = (
        f"A full backup is a copy of the whole game. {space}.\n\n{without}\n\n"
        "If the patch fails, your game stays as it is, with or without a backup."
    )
    return asked
