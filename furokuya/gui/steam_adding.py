"""Adding a game to the Steam that runs, for one game and for many."""

import logging
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from .. import steam_guard, steam_live
from ..shortcuts_vdf import ShortcutRef
from .steam_gate import steam_wait_active

logger = logging.getLogger(__name__)


def new_shortcut(
    game_path: Path, title: str, novel: Optional[Mapping[str, Any]], replaces: Optional[ShortcutRef] = None,
    no_patch: Optional[bool] = None, hide: Optional[bool] = None,
) -> Dict[str, Any]:
    """The change for the queue. ``replaces`` is the shortcut the user agreed to replace.

    ``no_patch`` says whether this version of the game needs no patch. None leaves an earlier answer as it is.
    ``hide`` says the same about hiding it in Steam's library.
    """
    return {
        "kind": steam_guard.KIND_ADD_SHORTCUT,
        "game_path": str(game_path),
        "app_name": title,
        "replace_same_name": replaces is not None,
        "replace_exe": replaces.exe if replaces is not None else None,
        "replace_appid_32": replaces.appid_32 if replaces is not None else None,
        "novel": novel,
        "no_patch": no_patch,
        "hide": hide,
    }


def steam_can_add(app: Any, change: Mapping[str, Any]) -> bool:
    """Whether the Steam that runs can be asked. Not while an older change for this shortcut waits."""
    if steam_wait_active(app):
        return False
    try:
        if not steam_live.available(app.non_steam_manager.steam_root):
            logger.info("No running Steam can be asked to add %s", change["app_name"])
            return False
        if steam_guard.shortcut_waits(change):
            logger.info("The running Steam is not asked to add %s: an older change for it waits", change["app_name"])
            return False
        return True
    except (OSError, ValueError) as exc:
        logger.warning("Could not tell whether the running Steam can add a game: %s", exc)
        return False


def add_while_it_runs(manager: Any, change: Mapping[str, Any]) -> Tuple[bool, bool]:
    """On a worker thread. Whether the game has its title in Steam, and whether that or its icon waits for Steam to be closed.

    Raises SteamLiveError when Steam did not take the game.
    """
    app_id, titled, iconed = manager.add_to_running_steam(
        Path(change["game_path"]), change["app_name"], change["novel"], change["no_patch"], change["hide"]
    )
    if titled:
        try:
            steam_guard.drop_replaced(change)
        except (OSError, ValueError) as exc:
            logger.warning("An older change for the shortcut %s still waits: %s", app_id, exc)
        if iconed:
            return True, False
    change = {**change, "hide": None}  # Steam did that, or it is noted already
    icon = {"kind": steam_guard.KIND_ICON, "appid_32": app_id, "app_name": change["app_name"]}
    try:
        # Adding it again while Steam is closed brings the title and the icon.
        steam_guard.queue_change(icon if titled else change, steam_root=manager.steam_root)
        return titled, True
    except (OSError, ValueError) as exc:
        logger.warning("The title or icon of the shortcut %s does not wait in the queue: %s", app_id, exc)
        return titled, False
