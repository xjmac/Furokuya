import re
import logging
import shutil
import struct
import zlib
from pathlib import Path
from typing import Optional

try:
    import vdf
except ImportError:
    vdf = None

from . import steam_guard
from .shortcuts_vdf import (
    ShortcutsVdfError,
    backup_shortcuts_vdf,
    entry_appid32,
    find_entry_by_exe,
    find_same_name_entries,
    load_shortcuts_vdf,
    merge_vnpm_entry,
    next_shortcut_index,
    normalize_exe,
    quote_path,
    renumber_shortcuts,
    same_exe,
    shortcuts_write_lock,
    write_shortcuts_vdf,
)
from .steam_scanner import SteamScanner
from .vndb_scanner import VNDBScanner
from .cover_art_manager import CoverArtManager

logger = logging.getLogger(__name__)


def calculate_shortcut_appid(exe_path: str, app_name: str) -> tuple[int, int]:
    """
    Calculates Steam's 64-bit and 32-bit AppID hashes for non-Steam shortcuts.
    Algorithm: CRC32(quoted_exe + app_name) with high bit set.
    """
    formatted_exe = f'"{exe_path}"' if not (str(exe_path).startswith('"') and str(exe_path).endswith('"')) else str(exe_path)
    combined = f"{formatted_exe}{app_name}".encode("utf-8")
    crc = zlib.crc32(combined) | 0x80000000
    signed_crc = struct.unpack("i", struct.pack("I", crc))[0]
    appid_32 = crc & 0xFFFFFFFF
    return signed_crc, appid_32



class NonSteamManager:
    """
    Manages discovering standalone non-Steam visual novels, matching them with VNDB,
    and registering them into Steam's shortcuts.vdf with full 5-slot grid artwork.
    """

    EXECUTABLE_EXTENSIONS = (".exe", ".sh", ".x86_64", ".bin", ".py")

    def __init__(
        self,
        steam_root: Optional[Path] = None,
        vndb_scanner: Optional[VNDBScanner] = None,
        cover_manager: Optional[CoverArtManager] = None,
    ):
        self.steam_root = steam_root or SteamScanner.get_steam_root()
        self.vndb_scanner = vndb_scanner or VNDBScanner()
        self.cover_manager = cover_manager or CoverArtManager()
        self._title_index: dict[str, tuple[str, dict]] = {}
        self._title_list: list[tuple[str, str, dict]] = []
        self._index_built = False

    def _ensure_title_index(self):
        """Builds normalized search index once for fast O(1) lookup."""
        if self._index_built:
            return
        db = self.vndb_scanner.bundled_db or {}
        for aid_str, entry in db.items():
            if not isinstance(entry, dict):
                continue
            vn_title = entry.get("vn_title", "")
            if not vn_title:
                continue
            t_clean = vn_title.lower()
            t_alpha = re.sub(r'\W+', '', t_clean)
            if t_alpha:
                if t_alpha not in self._title_index:
                    self._title_index[t_alpha] = (aid_str, entry)
                self._title_list.append((t_alpha, aid_str, entry))
        self._index_built = True

    @staticmethod
    def clean_folder_name(name: str) -> str:
        """
        Strips release tags, bracketed metadata, version numbers, and edition tags.
        Example: 'PRIMAL HEARTS [JP-EN-CH]' -> 'PRIMAL HEARTS'
                 '[RJ123456] Fate Stay Night [English] [v1.0]' -> 'Fate Stay Night'
        """
        if not name:
            return ""
        # 1. Remove bracketed / parenthetical / curly tags: [...], (...), {...}
        cleaned = re.sub(r'\[.*?\]|\(.*?\)|{.*?}', ' ', name)

        # 2. Normalize separators to spaces for clean word boundary matching
        cleaned = re.sub(r'[\-_+.]+', ' ', cleaned)

        # 3. Remove common release tags and suffixes
        tags_to_strip = [
            r'\b(v|ver|version)\s*\d+(\.\d+)*\b',
            r'\b(uncensored|censored|repack|remastered|hd|edition|directors cut|complete edition)\b',
            r'\brj\d+\b',
            r'\bdlsite\b',
            r'\bjast\b',
            r'\bmangagamer\b',
            r'\bfanza\b',
            r'\bdmm\b',
            r'\bsteam\b',
            r'\bjp\b',
            r'\ben\b',
            r'\bch\b',
            r'\bchs\b',
            r'\bcht\b',
            r'\beng\b',
            r'\benglish\b',
            r'\bjapanese\b',
            r'\bchinese\b'
        ]
        for pattern in tags_to_strip:
            cleaned = re.sub(pattern, ' ', cleaned, flags=re.IGNORECASE)

        # 4. Clean up extra whitespace
        cleaned = re.sub(r'\s+', ' ', cleaned).strip()
        return cleaned or name

    def find_game_executable(self, game_dir: Path) -> Optional[Path]:
        """Finds the primary game executable in a directory."""
        if not game_dir.is_dir():
            if game_dir.is_file() and any(game_dir.name.lower().endswith(ext) for ext in self.EXECUTABLE_EXTENSIONS):
                return game_dir
            return None

        # 1. Look for obvious game executables
        candidates = []
        for item in game_dir.iterdir():
            if item.is_file():
                lname = item.name.lower()
                # Skip uninstaller/setup
                if any(x in lname for x in ("unins", "setup", "patch", "crash", "unitycrash", "config")):
                    continue
                if any(lname.endswith(ext) for ext in self.EXECUTABLE_EXTENSIONS):
                    candidates.append(item)

        if not candidates:
            # Check 1 level deeper (e.g. game/ directory or bin/)
            for sub in game_dir.iterdir():
                if sub.is_dir() and sub.name.lower() in ("game", "bin", "app"):
                    for item in sub.iterdir():
                        if item.is_file() and any(item.name.lower().endswith(ext) for ext in self.EXECUTABLE_EXTENSIONS):
                            candidates.append(item)

        if candidates:
            # Prefer .exe over .sh / scripts, prefer matching folder name
            candidates.sort(key=lambda p: (
                0 if p.suffix.lower() == ".exe" else 1,
                0 if p.stem.lower() in game_dir.name.lower() else 1
            ))
            return candidates[0]

        return None

    def match_vn_metadata(self, folder_name: str, exe_name: str = "") -> dict:
        """Matches a folder or executable name against the VNDB database with multi-stage normalization."""
        cleaned_folder = self.clean_folder_name(folder_name)
        cleaned_exe = self.clean_folder_name(exe_name) if exe_name else ""

        queries_to_try = [
            cleaned_folder,
            folder_name,
            cleaned_exe,
            exe_name
        ]
        # Deduplicate non-empty queries
        seen = set()
        candidates = []
        for q in queries_to_try:
            if q and q.strip() and q.lower() not in seen:
                seen.add(q.lower())
                candidates.append(q.strip())

        self._ensure_title_index()

        # Stage 1: Exact / Normalized Match (O(1) dictionary lookup)
        for query in candidates:
            q_clean = query.lower()
            q_alpha = re.sub(r'\W+', '', q_clean)
            if not q_alpha:
                continue

            if q_alpha in self._title_index:
                aid_str, entry = self._title_index[q_alpha]
                return {
                    "vndb_id": entry.get("vn_id"),
                    "title": entry.get("vn_title", ""),
                    "rating": entry.get("rating"),
                    "vndb_url": entry.get("vndb_url"),
                    "matched_app_id": aid_str
                }

        # Stage 2: Fast Substring / Sub-phrase Match (minimum 4 chars to prevent false positives)
        for query in candidates:
            q_clean = query.lower()
            q_alpha = re.sub(r'\W+', '', q_clean)
            if len(q_alpha) < 4:
                continue

            for t_alpha, aid_str, entry in self._title_list:
                if q_alpha in t_alpha or t_alpha in q_alpha:
                    return {
                        "vndb_id": entry.get("vn_id"),
                        "title": entry.get("vn_title", ""),
                        "rating": entry.get("rating"),
                        "vndb_url": entry.get("vndb_url"),
                        "matched_app_id": aid_str
                    }


        fallback_title = (cleaned_folder or folder_name).replace("_", " ").replace("-", " ").title()
        return {
            "vndb_id": None,
            "title": fallback_title,
            "rating": None,
            "vndb_url": None,
            "matched_app_id": None
        }

    def _user_dirs(self) -> list[Path]:
        if not self.steam_root:
            return []
        userdata_dir = Path(self.steam_root) / "userdata"
        if not userdata_dir.is_dir():
            return []
        return sorted(d for d in userdata_dir.iterdir() if d.is_dir() and d.name.isdigit())

    def find_same_name_shortcuts(self, game_path: Path, app_name: str) -> list[dict]:
        """Shortcuts named ``app_name`` that point at a different executable.

        Read only (safe while Steam runs). Register refuses to touch these
        unless the caller asked the user and passes ``replace_same_name=True``.
        Each item has ``user``, ``index``, ``AppName`` and ``Exe``.
        """
        exe_file = self.find_game_executable(Path(game_path))
        if not exe_file:
            return []
        # An exact Exe match in a profile means register updates that entry instead.
        found: list[dict] = []
        for user_dir in self._user_dirs():
            try:
                shortcuts = load_shortcuts_vdf(user_dir / "config" / "shortcuts.vdf").get("shortcuts", {})
            except ShortcutsVdfError:
                continue
            _, appid_32 = calculate_shortcut_appid(str(exe_file), app_name)
            if find_entry_by_exe(shortcuts, str(exe_file), appid_32) is not None:
                continue
            for idx in find_same_name_entries(shortcuts, app_name, str(exe_file)):
                entry = shortcuts[idx]
                found.append({
                    "user": user_dir.name,
                    "index": idx,
                    "AppName": entry.get("AppName", ""),
                    "Exe": normalize_exe(entry.get("Exe")),
                })
        return found

    def register_non_steam_game(
        self,
        game_path: Path,
        app_name: str,
        custom_artwork: Optional[dict] = None,
        replace_same_name: bool = False,
    ) -> tuple[bool, str, Optional[int]]:
        """
        Creates or updates the Steam shortcut for the game's executable and deploys grid artwork.

        The shortcut is found by its exact ``Exe`` (or the appid computed from it).
        Updating it changes only the fields VNPM owns and keeps the user's launch
        options, play time and tags. A different shortcut with the same name is
        left alone and the profile is refused, unless ``replace_same_name`` is True
        (the user was asked first); then the first such entry is updated in place.
        shortcuts.vdf is backed up before each write.
        Returns: (success: bool, message: str, appid_32: Optional[int])
        """
        if vdf is None:
            return False, "vdf module not available", None

        exe_file = self.find_game_executable(game_path)
        if not exe_file:
            return False, f"No executable found in {game_path}", None

        if not self.steam_root:
            return False, "Steam installation directory not found", None

        if steam_guard.is_steam_running(steam_root=self.steam_root):
            return False, steam_guard.STEAM_RUNNING_MESSAGE, None

        userdata_dir = self.steam_root / "userdata"
        if not userdata_dir.exists():
            return False, f"Steam userdata directory not found at {userdata_dir}", None

        signed_crc, appid_32 = calculate_shortcut_appid(str(exe_file), app_name)
        start_dir = str(exe_file.parent) + "/"

        user_dirs = self._user_dirs()
        if not user_dirs:
            return False, "No active Steam user profiles found in userdata/", None

        added_profiles = 0
        conflicts: list[str] = []
        for user_dir in user_dirs:
            config_dir = user_dir / "config"
            grid_dir = config_dir / "grid"
            shortcuts_file = config_dir / "shortcuts.vdf"

            with shortcuts_write_lock():
                try:
                    shortcuts_dict = load_shortcuts_vdf(shortcuts_file)
                except ShortcutsVdfError as e:
                    logger.warning(f"Failed to read existing shortcuts.vdf in {user_dir}: {e}")
                    continue

                shortcuts = shortcuts_dict.get("shortcuts", {})

                target_idx = find_entry_by_exe(shortcuts, str(exe_file), appid_32)
                if target_idx is None:
                    same_name = find_same_name_entries(shortcuts, app_name, str(exe_file))
                    if same_name and not replace_same_name:
                        conflicts.append(user_dir.name)
                        logger.warning(
                            "Left shortcut '%s' in profile %s alone: it points at %s, not %s",
                            app_name, user_dir.name, normalize_exe(shortcuts[same_name[0]].get("Exe")), exe_file,
                        )
                        continue
                    if same_name:
                        target_idx = same_name[0]

                existing = shortcuts.get(target_idx) if target_idx is not None else None
                if target_idx is None:
                    target_idx = next_shortcut_index(shortcuts)

                owned = {
                    "appid": signed_crc,
                    "AppName": app_name,
                    "Exe": quote_path(str(exe_file)),
                    "StartDir": quote_path(start_dir),
                }
                defaults = {
                    "icon": str(grid_dir / f"{appid_32}_icon.jpg"),
                    "ShortcutPath": "",
                    "LaunchOptions": "",
                    "IsHidden": 0,
                    "AllowDesktopConfig": 0,
                    "AllowOverlay": 1,
                    "OpenVR": 0,
                    "Devkit": 0,
                    "DevkitGameID": "",
                    "DevkitOverrideAppId": 0,
                    "LastPlayTime": 0,
                    "FlatpakAppID": "",
                    "tags": {"0": "Visual Novel", "1": "VNPM"},
                }
                if existing is not None and not same_exe(existing.get("Exe"), str(exe_file)):
                    # A replaced entry gets the icon slot of the new appid.
                    owned["icon"] = defaults["icon"]
                shortcuts[target_idx] = merge_vnpm_entry(existing, owned, defaults)
                shortcuts_dict["shortcuts"] = shortcuts

                try:
                    config_dir.mkdir(parents=True, exist_ok=True)
                    backup_shortcuts_vdf(shortcuts_file)
                    write_shortcuts_vdf(shortcuts_file, shortcuts_dict)
                except OSError as e:
                    logger.error(f"Error saving {shortcuts_file}: {e}")
                    continue
            added_profiles += 1
            grid_dir.mkdir(parents=True, exist_ok=True)

            # Deploy Artwork (Default or Custom) only after the shortcut file is in place.
            if custom_artwork:
                if custom_artwork.get("portrait") and Path(custom_artwork["portrait"]).exists():
                    shutil.copy2(custom_artwork["portrait"], grid_dir / f"{appid_32}p.jpg")
                if custom_artwork.get("landscape") and Path(custom_artwork["landscape"]).exists():
                    shutil.copy2(custom_artwork["landscape"], grid_dir / f"{appid_32}.jpg")
                if custom_artwork.get("hero") and Path(custom_artwork["hero"]).exists():
                    shutil.copy2(custom_artwork["hero"], grid_dir / f"{appid_32}_hero.jpg")
                if custom_artwork.get("logo") and Path(custom_artwork["logo"]).exists():
                    shutil.copy2(custom_artwork["logo"], grid_dir / f"{appid_32}_logo.png")
                if custom_artwork.get("icon") and Path(custom_artwork["icon"]).exists():
                    shutil.copy2(custom_artwork["icon"], grid_dir / f"{appid_32}_icon.jpg")

        if added_profiles == 0 and conflicts:
            return (
                False,
                f"A different Steam shortcut named '{app_name}' already exists. VNPM left it alone; "
                "choose another title or confirm replacing it.",
                appid_32,
            )
        if added_profiles == 0:
            return (
                False,
                f"Refused to update shortcuts.vdf for '{app_name}': existing file could not be updated safely.",
                appid_32,
            )

        # Auto-fetch VNDB/Steam cover artwork if no custom artwork provided
        if not custom_artwork and appid_32:
            try:
                cam = self.cover_manager
                meta = self.match_vn_metadata(app_name)
                mock_game_data = {
                    "name": app_name,
                    "is_non_steam": True,
                    "vndb": {
                        "vn_id": meta.get("vndb_id"),
                        "matched_app_id": meta.get("matched_app_id")
                    }
                }
                cam.download_cover(str(appid_32), game_data=mock_game_data)
            except Exception as ex:
                logger.warning(f"Failed to auto-fetch cover art for non-Steam game '{app_name}': {ex}")

        message = f"Successfully registered '{app_name}' into {added_profiles} Steam profile(s)."
        if conflicts:
            message += (
                f" Skipped {len(conflicts)} profile(s) that already have a different shortcut with this name."
            )
        return True, message, appid_32

    @staticmethod
    def _matches_key(entry: dict, appid_32: Optional[int], exe_path: Optional[str]) -> bool:
        """True when ``entry`` is the shortcut named by the stable key (never by name alone)."""
        entry_exe = normalize_exe(entry.get("Exe"))
        if exe_path and entry_exe and same_exe(entry_exe, exe_path):
            return True
        if appid_32 is None:
            return False
        if entry_appid32(entry) == appid_32:
            return True
        entry_name = entry.get("AppName")
        if entry_exe and isinstance(entry_name, str):
            _, calc_32 = calculate_shortcut_appid(entry_exe, entry_name)
            return calc_32 == appid_32
        return False

    def remove_non_steam_game(
        self,
        app_name: str,
        appid_32: Optional[int] = None,
        exe_path: Optional[str] = None,
    ) -> tuple[bool, str]:
        """
        Removes the non-Steam shortcut with this appid (or exact Exe) from every profile.

        ``app_name`` is only used in messages: another shortcut with the same
        name is never removed. shortcuts.vdf is backed up before each write.
        """
        if vdf is None:
            return False, "vdf module not available"

        if not self.steam_root:
            return False, "Steam installation directory not found"

        if appid_32 is None and not exe_path:
            return False, f"Cannot tell which shortcut is '{app_name}' (no app id or executable). Nothing was removed."

        if steam_guard.is_steam_running(steam_root=self.steam_root):
            return False, steam_guard.STEAM_RUNNING_MESSAGE

        userdata_dir = self.steam_root / "userdata"
        if not userdata_dir.exists():
            return False, f"Steam userdata directory not found at {userdata_dir}"

        user_dirs = self._user_dirs()
        if not user_dirs:
            return False, "No active Steam user profiles found in userdata/"

        removed_profiles = 0
        for user_dir in user_dirs:
            config_dir = user_dir / "config"
            shortcuts_file = config_dir / "shortcuts.vdf"
            grid_dir = config_dir / "grid"

            if not shortcuts_file.exists():
                continue

            with shortcuts_write_lock():
                try:
                    shortcuts_dict = load_shortcuts_vdf(shortcuts_file)
                except ShortcutsVdfError as e:
                    logger.warning(f"Failed to read {shortcuts_file}: {e}")
                    continue

                shortcuts = shortcuts_dict.get("shortcuts", {})
                drop = [
                    str(idx) for idx, entry in shortcuts.items()
                    if isinstance(entry, dict) and self._matches_key(entry, appid_32, exe_path)
                ]
                if not drop:
                    continue

                shortcuts_dict["shortcuts"] = renumber_shortcuts(shortcuts, drop)
                try:
                    backup_shortcuts_vdf(shortcuts_file)
                    write_shortcuts_vdf(shortcuts_file, shortcuts_dict)
                except OSError as e:
                    logger.error(f"Failed to write updated {shortcuts_file}: {e}")
                    continue
            removed_profiles += 1

            art_ids = {appid_32} if appid_32 is not None else set()
            for idx in drop:
                entry = shortcuts[idx]
                stored = entry_appid32(entry)
                if stored is not None:
                    art_ids.add(stored)
                entry_exe = normalize_exe(entry.get("Exe"))
                if entry_exe and isinstance(entry.get("AppName"), str):
                    art_ids.add(calculate_shortcut_appid(entry_exe, entry["AppName"])[1])
            if grid_dir.exists():
                for art_id in art_ids:
                    for art_pattern in (
                        f"{art_id}p.jpg",
                        f"{art_id}.jpg",
                        f"{art_id}_hero.jpg",
                        f"{art_id}_logo.png",
                        f"{art_id}_icon.jpg"
                    ):
                        art_f = grid_dir / art_pattern
                        if art_f.exists():
                            try:
                                art_f.unlink()
                            except OSError:
                                pass

        if removed_profiles > 0:
            return True, f"Successfully removed '{app_name}' from {removed_profiles} Steam profile(s)."
        return False, f"Shortcut for '{app_name}' not found in Steam profiles."
