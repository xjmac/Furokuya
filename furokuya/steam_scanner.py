import os
import sys
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
import vdf

from .shortcuts_vdf import computed_appid, field, has_furokuya_tag, shortcut_appid
from .steam_addons import Addon, find_addons
from .steam_paths import active_account_id, library_folders, profile_dirs
from .swap_recovery import game_folder_exists, put_back_missing_game

logger = logging.getLogger(__name__)

class SteamScanner:
    """Parses Steam's VDF files to locate library folders and installed games."""

    @staticmethod
    def get_steam_root() -> Optional[Path]:
        """The Steam root Furokuya uses. On Linux this is ``steam_paths.resolve_steam_root``,
        the same resolver the launch-option and grid-art writers use."""
        paths: List[Path] = []
        if sys.platform == "win32":
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                    steam_path = winreg.QueryValueEx(key, "SteamPath")[0]
                    paths.append(Path(steam_path))
            except (OSError, PermissionError):
                pass
        elif sys.platform == "darwin":
            paths.append(Path.home() / "Library/Application Support/Steam")
        else:
            from .steam_paths import resolve_steam_root

            return resolve_steam_root()

        for p in paths:
            if p.exists() and (p / "steamapps").exists():
                return p
        return None

    @staticmethod
    def _is_dlc_or_addon(name: str) -> bool:
        """Identifies whether an item is a DLC, Soundtrack, Artbook, Demo, or Tool rather than a base game."""
        if not name:
            return False
        name_l = name.lower().strip()
        dlc_keywords = [
            " - dlc",
            " - soundtrack",
            " soundtrack",
            " - artbook",
            " artbook",
            " - wallpapers",
            " season pass",
            " (demo)",
            " - demo",
            " - extra fluffy edition",
            " dedicated server",
            " steam linux runtime",
            "proton ",
            "steamworks common redistributables"
        ]
        return any(kw in name_l for kw in dlc_keywords)

    @staticmethod
    def get_installed_games() -> Dict[str, Dict[str, Any]]:
        """Returns a dict mapping Steam AppID to game metadata (name, install path) for installed games."""
        steam_root = SteamScanner.get_steam_root()
        if not steam_root:
            logger.warning("Steam installation not found.")
            return {}

        installed_games: Dict[str, Dict[str, Any]] = {}
        for library in library_folders(steam_root):
            try:
                installed_games.update(SteamScanner._library_games(library))
            except OSError as e:
                logger.warning(f"Could not read the Steam library {library}: {e}")

        shortcuts_found: Dict[str, Dict[str, Any]] = {}
        for shortcuts_file in SteamScanner._shortcut_files(steam_root):
            try:
                shortcuts = field(vdf.binary_loads(shortcuts_file.read_bytes()), "shortcuts", {})
                entries = [entry for entry in shortcuts.values() if isinstance(entry, dict)]
            except Exception as e:  # vdf raises several types on bad input
                logger.warning(f"Could not read the non-Steam games in {shortcuts_file}: {e}")
                continue
            # Another account's shortcut for the same game is the same game.
            known = {(game["name"], game["exe_path"]) for game in shortcuts_found.values()}
            for entry in entries:
                try:
                    game = SteamScanner._shortcut_game(entry)
                except Exception as e:
                    logger.warning(f"Skipped a non-Steam game in {shortcuts_file}: {e}")
                    continue
                if game is None or (game["name"], game["exe_path"]) in known:
                    continue
                key = SteamScanner._shortcut_key(game, {**installed_games, **shortcuts_found})
                shortcuts_found[key] = game

        installed_games.update(shortcuts_found)
        in_use = {*installed_games, *(game["shortcut_app_id"] for game in shortcuts_found.values())}
        for game in shortcuts_found.values():
            if game["old_app_id"] in in_use:
                game["old_app_id"] = ""  # what is stored under it is, or may be, another game's
        return installed_games

    @staticmethod
    def _library_games(library: Path) -> Dict[str, Dict[str, Any]]:
        """The Steam games of one library, from its appmanifest files.

        Steam keeps the manifest of a game whose folder was deleted by hand:
        such a game is listed as not installed. ``state_flags`` is Steam's
        ``StateFlags`` (4: ready to play, other bits: an update or repair is
        due or running), or None when the manifest has none.
        """
        games: Dict[str, Dict[str, Any]] = {}
        steamapps_path = library / "steamapps"
        for acf_file in steamapps_path.glob("appmanifest_*.acf"):
            try:
                with open(acf_file, 'r', encoding='utf-8', errors='replace') as acf_f:
                    app_state = vdf.load(acf_f).get("AppState", {})
                app_id = app_state.get("appid")
                name = app_state.get("name")
                install_dir = app_state.get("installdir")
                flags = str(app_state.get("StateFlags") or "")
                if app_id and name and install_dir and not SteamScanner._is_dlc_or_addon(name):
                    folder = steamapps_path / "common" / install_dir
                    games[str(app_id)] = {
                        "name": name,
                        "path": folder,
                        "library_path": library,
                        "is_installed": SteamScanner._has_game_folder(folder),
                        "steam_app_id": str(app_id),
                        "state_flags": int(flags) if flags.isascii() and flags.isdigit() else None,
                        "installed_addons": sorted({
                            str(field(depot, "dlcappid", "")) for depot in field(app_state, "InstalledDepots", {}).values()
                            if isinstance(depot, dict)
                        } - {"", "0", str(app_id)}),
                    }
            except Exception as e:
                logger.warning(f"Failed to parse {acf_file}: {e}")
        return games

    @staticmethod
    def _has_game_folder(folder: Path) -> bool:
        """True when the game is there. One that a crash left without its folder is put back first."""
        put_back_missing_game(folder)
        return game_folder_exists(folder)

    @staticmethod
    def _shortcut_files(steam_root: Path) -> List[Path]:
        """``shortcuts.vdf`` of the account in use, the only one Furokuya changes shortcuts of.

        When it is not known which account that is, every account's, so the
        games in them can still be patched.
        """
        account = active_account_id(steam_root)
        profiles = [d for d in profile_dirs(steam_root) if account is None or d.name == account]
        return [path for d in profiles if (path := d / "config" / "shortcuts.vdf").is_file()]

    @staticmethod
    def _shortcut_game(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The game record of one non-Steam shortcut, or None when it has no name or executable.

        ``shortcut_app_id`` is the id Steam uses for it. ``old_app_id`` is the
        computed one that Furokuya listed it under before: cached covers and patch
        files may still have it. It is empty when there is no such difference.
        """
        name, exe = field(entry, "AppName"), field(entry, "Exe")
        exe = exe.strip('"') if isinstance(exe, str) else ""
        if not isinstance(name, str) or not name or not exe:
            return None
        app_id, computed = str(shortcut_appid(entry)), str(computed_appid(entry))
        exe_path = Path(exe)
        put_back_missing_game(exe_path.parent)
        # Not put back means that another Furokuya is busy with it, or that it failed. The game is there all the same.
        # Unlike Path, os.path raises nothing for a network drive that does not answer: that game is listed as not installed.
        waits = not os.path.exists(exe_path.parent) and game_folder_exists(exe_path.parent)
        return {
            "name": name,
            "path": exe_path.parent if os.path.isfile(exe_path) or waits else exe_path,
            "library_path": exe_path.parent,
            "exe_path": exe,
            "is_installed": waits or os.path.exists(exe_path),
            "is_non_steam": True,
            "made_by_furokuya": has_furokuya_tag(entry),
            "shortcut_app_id": app_id,
            "old_app_id": computed if computed != app_id else "",
        }

    @staticmethod
    def _shortcut_key(game: Dict[str, Any], taken: Dict[str, Any]) -> str:
        """The id to list a shortcut under: Steam's own, or a free one when another game has that already."""
        app_id = str(game["shortcut_app_id"])
        if app_id not in taken:
            return app_id
        key = int(game["old_app_id"] or app_id)
        while str(key) in taken:
            key += 1
        logger.warning("The shortcut '%s' shares its app id %s with another game; listed as %s", game["name"], app_id, key)
        return str(key)

    @staticmethod
    def get_addons(games: Dict[str, Dict[str, Any]]) -> Dict[str, Addon]:
        """The add-ons among these games of the two methods above and below, by their app id."""
        return find_addons(SteamScanner.get_steam_root(), games)

    @staticmethod
    def get_owned_games() -> Dict[str, Dict[str, Any]]:
        """Returns a dict of all owned games (installed and uninstalled) from the Steam library and cache."""
        owned_games = SteamScanner.get_installed_games()
        steam_root = SteamScanner.get_steam_root()
        if not steam_root:
            return owned_games

        userdata_dir = steam_root / "userdata"
        if userdata_dir.exists():
            for user_folder in userdata_dir.iterdir():
                if not user_folder.is_dir():
                    continue
                localconfig_path = user_folder / "config" / "localconfig.vdf"
                if localconfig_path.exists():
                    try:
                        with open(localconfig_path, 'r', encoding='utf-8', errors='ignore') as f:
                            data = vdf.parse(f)
                            store = data.get("UserLocalConfigStore", {})
                            steam_sec = store.get("Software", {})
                            if isinstance(steam_sec, dict):
                                steam_sec = steam_sec.get("Valve", {})
                            if isinstance(steam_sec, dict):
                                steam_sec = steam_sec.get("Steam", {})
                            if not isinstance(steam_sec, dict):
                                steam_sec = {}

                            # Check apps sections
                            for k in ["apps", "Apps"]:
                                for aid, app_info in steam_sec.get(k, {}).items():
                                    aid_str = str(aid)
                                    if aid_str.isdigit() and aid_str != "0" and aid_str not in owned_games:
                                        app_name = app_info.get("name") if isinstance(app_info, dict) else None
                                        if app_name and SteamScanner._is_dlc_or_addon(app_name):
                                            continue
                                        owned_games[aid_str] = {
                                            "name": app_name or f"Steam App #{aid_str}",
                                            "path": "",
                                            "library_path": "",
                                            "is_installed": False
                                        }

                            # Also check store level app sections
                            for k in ["apps", "UserAppConfig", "apptickets"]:
                                for aid in store.get(k, {}).keys():
                                    aid_str = str(aid)
                                    if aid_str.isdigit() and aid_str != "0" and aid_str not in owned_games:
                                        owned_games[aid_str] = {
                                            "name": f"Steam App #{aid_str}",
                                            "path": "",
                                            "library_path": "",
                                            "is_installed": False
                                        }
                    except Exception as e:
                        logger.warning(f"Error reading {localconfig_path}: {e}")

        # Also inspect librarycache directory artwork
        cache_dirs = [steam_root / "appcache" / "librarycache"]
        if userdata_dir.exists():
            for user_folder in userdata_dir.iterdir():
                if user_folder.is_dir():
                    cache_dirs.append(user_folder / "config" / "librarycache")

        for c_dir in cache_dirs:
            if c_dir.exists():
                for item in c_dir.glob("*"):
                    parts = item.name.split("_")
                    if parts and parts[0].isdigit():
                        aid_str = parts[0]
                        if aid_str != "0" and aid_str not in owned_games:
                            owned_games[aid_str] = {
                                "name": f"Steam App #{aid_str}",
                                "path": "",
                                "library_path": "",
                                "is_installed": False
                            }

        return owned_games
