"""Adding a game to the Steam that runs, for one game and for many."""

import logging
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from .. import steam_guard, steam_live
from ..shortcuts_vdf import ShortcutRef
from .steam_gate import steam_wait_active

logger = logging.getLogger(__name__)


def new_shortcut(
    game_path: Path, title: str, novel: Optional[Mapping[str, Any]], replaces: Optional[ShortcutRef] = None
) -> Dict[str, Any]:
    """The change for the queue. ``replaces`` is the shortcut the user agreed to replace."""
    return {
        "kind": steam_guard.KIND_ADD_SHORTCUT,
        "game_path": str(game_path),
        "app_name": title,
        "replace_same_name": replaces is not None,
        "replace_exe": replaces.exe if replaces is not None else None,
        "replace_appid_32": replaces.appid_32 if replaces is not None else None,
        "novel": novel,
    }


def steam_can_add(app: Any, change: Mapping[str, Any]) -> bool:
    """Whether the Steam that runs can be asked. Not while an older change for this shortcut waits."""
    if steam_wait_active(app):
        return False
    try:
        return steam_live.available(app.non_steam_manager.steam_root) and not steam_guard.shortcut_waits(change)
    except (OSError, ValueError) as exc:
        logger.warning("Could not tell whether the running Steam can add a game: %s", exc)
        return False


def add_while_it_runs(manager: Any, change: Mapping[str, Any]) -> Tuple[bool, bool]:
    """On a worker thread. Whether the game has its title in Steam, and else whether that waits for Steam to be closed.

    Raises SteamLiveError when Steam did not take the game.
    """
    app_id, titled = manager.add_to_running_steam(Path(change["game_path"]), change["app_name"], change["novel"])
    if titled:
        return True, False
    try:
        steam_guard.queue_change(change, steam_root=manager.steam_root)
        return False, True
    except (OSError, ValueError) as exc:
        logger.warning("The title of the shortcut %s does not wait in the queue: %s", app_id, exc)
        return False, False
