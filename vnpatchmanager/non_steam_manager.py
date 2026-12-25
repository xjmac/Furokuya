import re
import logging
import struct
import zlib
from pathlib import Path
from typing import Any, Optional

try:
    import vdf
except ImportError:
    vdf = None

from . import steam_guard, steam_paths
from .exceptions import SteamFileError, SteamRunningError
from .shortcuts_vdf import (
    ShortcutsVdfError,
    edit_shortcuts,
    entry_appid32,
    field,
    find_entry_by_exe,
    find_same_name_entries,
    load_shortcuts_vdf,
    merge_vnpm_entry,
    next_shortcut_index,
    normalize_exe,
    quote_path,
    renumber_shortcuts,
    same_exe,
    shortcuts_key,
)
from .safe_write import atomic_write_bytes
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

    NO_ACTIVE_ACCOUNT_MESSAGE = (
        "Could not tell which Steam account is in use, so nothing was changed. "
        "Log in to Steam with the account you play on, exit Steam, then try again."
    )

    def _active_user_dir(self) -> tuple[Optional[Path], str]:
        """``userdata/<active account>`` of this Steam root, or None and the reason.

        Shortcuts and their art go to the active account only, the same one
        the cover art uses (``steam_paths.active_userdata_dir``). Other
        profiles on the machine are never touched.
        """
        if not self.steam_root:
            return None, "Steam installation directory not found"
        if not steam_paths.profile_dirs(Path(self.steam_root)):
            return None, f"No Steam user profiles found in {Path(self.steam_root) / 'userdata'}"
        user_dir = steam_paths.active_userdata_dir(Path(self.steam_root))
        if user_dir is None:
            return None, self.NO_ACTIVE_ACCOUNT_MESSAGE
        return user_dir, ""

    def find_same_name_shortcuts(self, game_path: Path, app_name: str) -> list[dict]:
        """Shortcuts named ``app_name`` that point at a different executable.

        Read only (safe while Steam runs). Register refuses to touch these
        unless the caller asked the user and passes ``replace_same_name=True``.
        Each item has ``user``, ``index``, ``AppName`` and ``Exe``.
        """
        exe_file = self.find_game_executable(Path(game_path))
        if not exe_file:
            return []
        user_dir, _reason = self._active_user_dir()
        if user_dir is None:
            return []
        try:
            data = load_shortcuts_vdf(user_dir / "config" / "shortcuts.vdf")
        except ShortcutsVdfError:
            return []
        shortcuts = data[shortcuts_key(data)]
        # An exact Exe match means register updates that entry instead.
        _, appid_32 = calculate_shortcut_appid(str(exe_file), app_name)
        if find_entry_by_exe(shortcuts, str(exe_file), appid_32) is not None:
            return []
        found: list[dict] = []
        for idx in find_same_name_entries(shortcuts, app_name, str(exe_file)):
            entry = shortcuts[idx]
            found.append({
                "user": user_dir.name,
                "index": idx,
                "AppName": field(entry, "AppName", ""),
                "Exe": normalize_exe(field(entry, "Exe")),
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

        Only the active Steam account's profile is written; with no active
        account (several profiles and no recorded login) nothing is written.
        The shortcut is found by its exact ``Exe`` (or the appid computed from it).
        Updating it changes only the fields VNPM owns and keeps the user's launch
        options, play time and tags. A different shortcut with the same name is
        left alone and the write is refused, unless ``replace_same_name`` is True
        (the user was asked first); then the first such entry is updated in place.
        shortcuts.vdf is backed up before each write; grid art is replaced in place.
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

        user_dir, reason = self._active_user_dir()
        if user_dir is None:
            return False, reason, None

        signed_crc, appid_32 = calculate_shortcut_appid(str(exe_file), app_name)
        start_dir = str(exe_file.parent) + "/"

        config_dir = user_dir / "config"
        grid_dir = config_dir / "grid"
        shortcuts_file = config_dir / "shortcuts.vdf"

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
        other_shortcut = False

        def _change(data: dict[str, Any]) -> bool:
            nonlocal other_shortcut
            shortcuts = data[shortcuts_key(data)]
            target_idx = find_entry_by_exe(shortcuts, str(exe_file), appid_32)
            same_name = [] if target_idx is not None else find_same_name_entries(shortcuts, app_name, str(exe_file))
            other_shortcut = bool(same_name) and not replace_same_name
            if other_shortcut:
                logger.warning(
                    "Left shortcut '%s' in profile %s alone: it points at %s, not %s",
                    app_name, user_dir.name, normalize_exe(field(shortcuts[same_name[0]], "Exe")), exe_file,
                )
                return False
            if same_name:
                target_idx = same_name[0]
            existing = shortcuts.get(target_idx) if target_idx is not None else None
            if target_idx is None:
                target_idx = next_shortcut_index(shortcuts)
            changed = dict(owned)
            if existing is not None and not same_exe(field(existing, "Exe"), str(exe_file)):
                # A replaced entry gets the icon slot of the new appid.
                changed["icon"] = defaults["icon"]
            shortcuts[target_idx] = merge_vnpm_entry(existing, changed, defaults)
            return True

        try:
            edit_shortcuts(shortcuts_file, _change, steam_root=self.steam_root)
        except SteamRunningError as e:
            return False, str(e), appid_32
        except (SteamFileError, OSError) as e:
            logger.error(f"Could not update {shortcuts_file}: {e}")
            return (
                False,
                f"Refused to update shortcuts.vdf for '{app_name}': existing file could not be updated safely. {e}",
                appid_32,
            )
        if other_shortcut:
            return (
                False,
                f"A different Steam shortcut named '{app_name}' already exists. VNPM left it alone; "
                "choose another title or confirm replacing it.",
                appid_32,
            )
        grid_dir.mkdir(parents=True, exist_ok=True)

        # Deploy the art picked in the Add modal only after the shortcut file is in place.
        # Existing files are replaced in place (atomically, no backup).
        if custom_artwork:
            for key, name in (
                ("portrait", f"{appid_32}p.jpg"),
                ("landscape", f"{appid_32}.jpg"),
                ("hero", f"{appid_32}_hero.jpg"),
                ("logo", f"{appid_32}_logo.png"),
                ("icon", f"{appid_32}_icon.jpg"),
            ):
                source = custom_artwork.get(key)
                if source and Path(source).is_file():
                    atomic_write_bytes(grid_dir / name, Path(source).read_bytes(), follow_symlinks=False)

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

        return True, f"Successfully registered '{app_name}' in Steam profile {user_dir.name}.", appid_32

    @staticmethod
    def _matches_key(entry: dict, appid_32: Optional[int], exe_path: Optional[str]) -> bool:
        """True when ``entry`` is the shortcut named by the stable key (never by name alone)."""
        entry_exe = normalize_exe(field(entry, "Exe"))
        if exe_path and entry_exe and same_exe(entry_exe, exe_path):
            return True
        if appid_32 is None:
            return False
        if entry_appid32(entry) == appid_32:
            return True
        entry_name = field(entry, "AppName")
        if entry_exe and isinstance(entry_name, str):
            _, calc_32 = calculate_shortcut_appid(entry_exe, entry_name)
            return calc_32 == appid_32
        return False

    def remove_non_steam_game(
        self,
        app_name: str,
        appid_32: Optional[int] = None,
        exe_path: Optional[str] = None,
        missing_ok: bool = False,
    ) -> tuple[bool, str]:
        """
        Removes the non-Steam shortcut with this appid (or exact Exe) from the active profile.

        Other Steam profiles are left alone; with no active account nothing is removed.

        ``app_name`` is only used in messages: another shortcut with the same
        name is never removed. shortcuts.vdf is backed up before each write.
        ``missing_ok`` counts a shortcut that is already gone as removed.
        """
        if vdf is None:
            return False, "vdf module not available"

        if not self.steam_root:
            return False, "Steam installation directory not found"

        if appid_32 is None and not exe_path:
            return False, f"Cannot tell which shortcut is '{app_name}' (no app id or executable). Nothing was removed."

        if steam_guard.is_steam_running(steam_root=self.steam_root):
            return False, steam_guard.STEAM_RUNNING_MESSAGE

        user_dir, reason = self._active_user_dir()
        if user_dir is None:
            return False, reason

        config_dir = user_dir / "config"
        shortcuts_file = config_dir / "shortcuts.vdf"
        grid_dir = config_dir / "grid"
        not_found = (missing_ok, f"Shortcut for '{app_name}' not found in Steam profile {user_dir.name}.")

        if not shortcuts_file.exists():
            return not_found

        dropped: list[dict[str, Any]] = []

        def _change(data: dict[str, Any]) -> bool:
            nonlocal dropped
            shortcuts = data[shortcuts_key(data)]
            drop = [
                str(idx) for idx, entry in shortcuts.items()
                if isinstance(entry, dict) and self._matches_key(entry, appid_32, exe_path)
            ]
            dropped = [shortcuts[idx] for idx in drop]
            data[shortcuts_key(data)] = renumber_shortcuts(shortcuts, drop)
            return bool(drop)

        try:
            edit_shortcuts(shortcuts_file, _change, steam_root=self.steam_root)
        except SteamRunningError as e:
            return False, str(e)
        except ShortcutsVdfError as e:
            logger.warning(f"Failed to read {shortcuts_file}: {e}")
            return False, f"Shortcut for '{app_name}' was not found, because shortcuts.vdf could not be read. {e}"
        except (SteamFileError, OSError) as e:
            logger.error(f"Failed to write updated {shortcuts_file}: {e}")
            return False, f"Could not remove '{app_name}' from Steam. {e}"
        if not dropped:
            return not_found

        art_ids = {appid_32} if appid_32 is not None else set()
        for entry in dropped:
            stored = entry_appid32(entry)
            if stored is not None:
                art_ids.add(stored)
            entry_exe = normalize_exe(field(entry, "Exe"))
            entry_name = field(entry, "AppName")
            if entry_exe and isinstance(entry_name, str):
                art_ids.add(calculate_shortcut_appid(entry_exe, entry_name)[1])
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

        return True, f"Successfully removed '{app_name}' from Steam profile {user_dir.name}."
