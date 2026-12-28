"""Starts a game the way Steam's own Play button does, so that Proton, cloud saves and play time work as always."""

import logging
import shutil
import subprocess
from typing import Any, List, Mapping, Optional

from . import steam_guard, steam_paths
from .exceptions import SteamStartError

logger = logging.getLogger(__name__)

# So long the command has to say that it failed. One that starts Steam becomes Steam, and never ends by itself.
HAND_OVER_SECONDS = 5.0
_SHORTCUT_IDS = range(0x80000000, 0x100000000)  # the highest bit is set in the app id of every non-Steam shortcut

NO_STEAM = "Furokuya could not find Steam. Start the game yourself."
NOT_OPENED = "Steam did not take the request. Start Steam, then try again."


def steam_game_id(app_id: str, game_data: Optional[Mapping[str, Any]] = None) -> str:
    """The number Steam starts the game by, or "" when it has none.

    A non-Steam shortcut has a 64-bit one, made from its app id.
    """
    # A shortcut that shares its id with another game is listed under another one.
    text = str((game_data or {}).get("shortcut_app_id") or app_id)
    if not (text.isascii() and text.isdigit()):
        return ""
    number = int(text)
    return str(number << 32 | 0x02000000 if number in _SHORTCUT_IDS else number)


def _uses_flatpak() -> bool:
    """Whether the Steam that runs is the Flatpak, or the one used last when none runs."""
    clients = steam_guard.running_steam_clients()
    if clients:
        return all(client.flatpak for client in clients)
    return steam_paths.is_flatpak_root(steam_paths.resolve_steam_root())


def play_command(game_id: str) -> List[str]:
    """What asks Steam to start the game. It starts Steam first when that is closed."""
    address = f"steam://rungameid/{game_id}"
    flatpak = shutil.which("flatpak")
    if flatpak and _uses_flatpak():
        return [flatpak, "run", steam_paths.FLATPAK_APP.name, address]
    for name in ("steam", "xdg-open"):
        program = shutil.which(name)
        if program:
            return [program, address]
    raise SteamStartError(NO_STEAM)


def play(app_id: str, game_data: Optional[Mapping[str, Any]] = None) -> None:
    """Ask Steam to start the game. Raises ``SteamStartError`` when it could not be asked.

    Reads Steam's files and can wait for ``HAND_OVER_SECONDS``: not for the Tk thread.
    """
    game_id = steam_game_id(app_id, game_data)
    if not game_id:
        raise SteamStartError("Steam has no number for this game. Start it yourself.")
    command = play_command(game_id)
    try:
        # In a session of its own: Steam and the game outlive this window.
        process = subprocess.Popen(
            command, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
    except OSError as exc:
        raise SteamStartError(f"Steam could not be started ({exc}).") from exc
    try:
        code = process.wait(HAND_OVER_SECONDS)
    except subprocess.TimeoutExpired:
        return
    if code:
        logger.warning("%s ended with code %s", command, code)
        if command[0].endswith("xdg-open"):  # its codes are documented, and those of Steam are not
            raise SteamStartError(NOT_OPENED)
