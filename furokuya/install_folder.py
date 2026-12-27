"""Whether the folder of a non-Steam game belongs to that game alone.

Steam only stores the executable of a non-Steam game, so Furokuya takes the folder
around it for the game. A patch backs up and swaps that whole folder, and a
restore puts all of it back. For a game started from ``Downloads`` that would be
every download, so shared folders are refused, and any other folder is used only
after the user confirmed it once.
"""

import os
import re
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

CONFIG_KEY = "confirmed_game_folders"

_SYSTEM_DIRS = frozenset({
    "bin", "boot", "dev", "efi", "etc", "lib", "lib32", "lib64", "nix", "proc", "root", "sbin", "snap", "sys",
    "usr", "var",
})
# On image-based systems the home folder and drives are really below /var.
_VAR_USER_DIRS = frozenset({"home", "mnt", "media", "run"})
# Folders that hold many programs or files, wherever they are.
_SHARED_NAMES = frozenset({
    "applications", "common", "desktop", "documents", "downloads", "drive_c", "games", "program files",
    "program files (x86)", "roms", "steamapps",
})
# Directly in the home folder.
_SHARED_HOME_NAMES = frozenset({"bin", "music", "pictures", "public", "templates", "videos"})


def _user_dirs(home: Path) -> Dict[str, Path]:
    """The desktop's own folders by their names for programs (``DOWNLOAD``), also when they are translated."""
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
    try:
        text = config.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    found = re.findall(r'^\s*XDG_(\w+)_DIR\s*=\s*"([^"]+)"', text, flags=re.MULTILINE)
    return {name: Path(value.replace("$HOME", str(home))) for name, value in found}


def desktop_folder(name: str, home: Path, usual: str) -> Path:
    """Such as ``DOWNLOAD``. Without an entry of the desktop it is the folder ``usual`` in the home folder."""
    return _user_dirs(home).get(name, home / usual)


def _shared_reason(folder: Path, given: Path) -> Optional[str]:
    home = Path.home().resolve()
    if folder == home or folder in home.parents:
        return "it holds your home folder"
    parts = folder.parts
    in_home = home in folder.parents
    if len(parts) <= 2:
        return "it is a top-level system folder"
    if not in_home and parts[1] in _SYSTEM_DIRS and not (parts[1] == "var" and parts[2] in _VAR_USER_DIRS):
        return "it is a system folder"
    if os.path.ismount(folder):
        return "it is a whole drive"
    if folder.name.lower() in _SHARED_NAMES or given.name.lower() in _SHARED_NAMES:
        return f"'{given.name}' is a folder for many things, not for one game"
    if folder.parent == home and (folder.name.startswith(".") or folder.name.lower() in _SHARED_HOME_NAMES):
        return f"'{folder.name}' is a shared folder in your home folder"
    if any(folder == path.resolve() for path in _user_dirs(home).values()):
        return f"'{folder.name}' is a shared folder in your home folder"
    if (folder / "steamapps").is_dir():
        return "it is a Steam library"
    return None


def _same_game(game: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    if game is other:
        return True
    if game.get("exe_path") and other.get("exe_path"):
        return str(game["exe_path"]) == str(other["exe_path"])
    return game.get("name") == other.get("name") and str(game.get("path")) == str(other.get("path"))


def _other_game_in(folder: Path, game: Mapping[str, Any], games: Mapping[str, Mapping[str, Any]]) -> Optional[str]:
    """Name of another installed game that is in ``folder`` or below it."""
    for other in games.values():
        path = other.get("path")
        if not path or not other.get("is_installed", True) or _same_game(game, other):
            continue
        other_folder = Path(path).resolve()
        if other_folder == folder or folder in other_folder.parents:
            return str(other.get("name") or "another game")
    return None


def refusal_reason(game: Mapping[str, Any], games: Mapping[str, Mapping[str, Any]]) -> Optional[str]:
    """Why Furokuya must not treat this folder as one game, or None when it may ask.

    ``games`` are all installed games, Steam's and others.
    """
    given = Path(str(game.get("path") or ""))
    if not given.is_absolute():
        return "its full path is not known"
    folder = given.resolve()
    reason = _shared_reason(folder, given)
    if reason:
        return reason
    other = _other_game_in(folder, game, games)
    if other:
        return f"it also holds another game, '{other}'"
    return None


def is_confirmed(config: Mapping[str, Any], folder: Any) -> bool:
    """True when the user confirmed exactly this folder before."""
    confirmed = config.get(CONFIG_KEY)
    return isinstance(confirmed, list) and str(Path(folder).resolve()) in confirmed


def remember_confirmed(config_manager: Any, folder: Any) -> bool:
    """Store the user's yes for ``folder``. False when the settings could not be saved."""
    current = config_manager.config.get(CONFIG_KEY)
    confirmed = [str(item) for item in current] if isinstance(current, list) else []
    resolved = str(Path(folder).resolve())
    if resolved not in confirmed:
        confirmed.append(resolved)
    changes: Dict[str, Any] = {CONFIG_KEY: confirmed}
    return bool(config_manager.update_and_save(changes))
