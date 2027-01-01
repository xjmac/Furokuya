import contextlib
import re
import logging
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, NamedTuple, Optional

from PIL import Image

try:
    import vdf
except ImportError:
    vdf = None

from . import game_files, novel_search, steam_connection, steam_guard, steam_live, steam_paths
from .exceptions import SteamFileError, SteamLiveError, SteamRunningError
from .config_manager import HIDDEN, HIDE, SHOW, ConfigManager
from .shortcuts_vdf import (
    FUROKUYA_TAG,
    ShortcutRef,
    ShortcutsVdfError,
    appids_in_use,
    calculate_shortcut_appid,
    computed_appid,
    edit_shortcuts,
    field,
    find_conflicting_entries,
    find_entries_by_appid,
    find_entry_by_exe,
    load_shortcuts_vdf,
    merge_furokuya_entry,
    next_shortcut_index,
    normalize_exe,
    own_key,
    quote_path,
    renumber_shortcuts,
    same_exe,
    shortcut_appid,
    shortcut_ref,
    shortcuts_key,
    signed_appid,
    stored_appid,
)
from .exe_icon import ICON_SIZE, icon_png, png_of_icon
from .grid_art import remove_art, slot_files
from .safe_write import atomic_write_bytes
from .steam_scanner import SteamScanner
from .types import VNInfo
from .vndb_scanner import VNDBScanner
from .cover_art_manager import CoverArtManager

__all__ = ["NonSteamManager", "calculate_shortcut_appid"]

logger = logging.getLogger(__name__)


class _Known(NamedTuple):
    """One title of a visual novel."""

    title: str
    words: str  # the title as " words with spaces "
    app_id: str
    entry: VNInfo

    def match(self) -> dict:
        return {
            "vndb_id": self.entry.get("vn_id"),
            "title": self.title,
            "rating": self.entry.get("rating"),
            "vndb_url": self.entry.get("vndb_url"),
            "matched_app_id": self.app_id,
        }


_HIDING_TRIES = 5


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
        config_manager: Optional[ConfigManager] = None,
    ):
        self.steam_root = steam_root or SteamScanner.get_steam_root()
        self.vndb_scanner = vndb_scanner or VNDBScanner()
        self.cover_manager = cover_manager or CoverArtManager()
        self.config_manager = config_manager  # remembers the added games, for the library
        self._title_index: dict[str, _Known] = {}
        self._without_and: dict[str, _Known] = {}
        self._title_list: list[_Known] = []
        self._indexed: Optional[tuple] = None  # the state of the list from VNDB these were made of
        self._icons_tried: set[int] = set()  # see give_missing_icons
        self._hiding_failed: dict[int, int] = {}  # how often, see settle_hiding

    def _ensure_title_index(self) -> None:
        """The titles of all known novels for a fast lookup, built again once the list from VNDB is another one.

        VNDB's main title is often the Japanese one in Latin letters. The title on Steam, the titles in other
        languages and the aliases come with the list Furokuya downloads. The last two count only as the whole name.
        All of them are also looked up without "and", for a name that has it where the title has "&".
        """
        state = self.vndb_scanner.catalog_state()
        if state == self._indexed:
            return
        # An add-on shares its novel with the game itself, which is the better match.
        records = sorted(self.vndb_scanner.get_cached_vns().items(), key=lambda item: bool(item[1].get("is_addon")))
        index: dict[str, _Known] = {}
        titles: list[_Known] = []
        for aid_str, entry in records:
            if title := entry.get("vn_title"):
                known = _Known(title, self._spaced_words(title), aid_str, entry)
                titles.append(known)
                index.setdefault(self._letters(title), known)
        on_steam = [
            _Known(title, self._spaced_words(title), aid_str, entry)
            for aid_str, entry in records
            if (title := entry.get("steam_title")) and title != entry.get("vn_title") and not entry.get("is_addon")
        ]
        titles.extend(on_steam)
        self._add_clear(index, ((self._letters(known.title), known) for known in on_steam))
        others = [
            (letters, _Known(title, "", aid_str, entry))
            for aid_str, entry in records for title in entry.get("other_titles") or ()
            if isinstance(title, str) and self._enough(title, letters := self._letters(title))
        ]
        self._add_clear(index, others)
        without_and: dict[str, _Known] = {}
        self._add_clear(without_and, (
            (letters, known) for known in (*titles, *(known for _, known in others))
            if self._enough(spelled := novel_search.without_and(known.title), letters := self._letters(spelled))
        ))
        index.pop("", None)
        self._title_index, self._without_and, self._title_list, self._indexed = index, without_and, titles, state

    def _add_clear(self, index: dict[str, _Known], titles: Iterable[tuple[str, _Known]]) -> None:
        """Add titles, each after its letters, that are not in the index yet. One that several novels share names none of them."""
        added: dict[str, _Known] = {}
        shared = set()
        for letters, known in titles:
            if added.setdefault(letters, known).entry.get("vn_id") != known.entry.get("vn_id"):
                shared.add(letters)
        for letters, known in added.items():
            if letters not in shared:
                index.setdefault(letters, known)

    def says_enough(self, alias: Any) -> bool:
        """An alias may be only the first letters of a title, such as "KF2", which can be the folder of any game."""
        return isinstance(alias, str) and self._enough(alias, self._letters(alias))

    def _enough(self, alias: str, letters: str) -> bool:
        return not alias.isascii() or len(letters) > self.MIN_PHRASE_LENGTH

    _NO_LETTERS = re.compile(r"\W+")

    @classmethod
    def _letters(cls, title: str) -> str:
        return cls._NO_LETTERS.sub("", title.lower())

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
        # Version numbers go while their dots are still there: the 2 of "v1.2" is not a sequel.
        cleaned = re.sub(r'(?<![^\W_])(?:v|ver|version)[\s._]*\d+(?:[._]\d+)*[a-z]?(?![^\W_])', ' ', cleaned, flags=re.IGNORECASE)

        # 2. Normalize separators to spaces for clean word boundary matching
        cleaned = re.sub(r'[\-_+.]+', ' ', cleaned)

        # 3. Remove common release tags and suffixes
        tags_to_strip = [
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
        """Finds the primary game executable in a directory: always the same one for the same files."""
        if not game_dir.is_dir():
            if game_dir.is_file() and any(game_dir.name.lower().endswith(ext) for ext in self.EXECUTABLE_EXTENSIONS):
                return game_dir
            return None
        ranked = self._ranked_executables(game_dir)
        return ranked[0][1] if ranked else None

    def equal_executables(self, game_dir: Path) -> list[Path]:
        """The executables that may each be the game, when more than one looks as good as the best. Else []."""
        ranked = self._ranked_executables(game_dir) if game_dir.is_dir() else []
        best = [path for rank, path in ranked if rank == ranked[0][0]]
        return best if len(best) > 1 else []

    def _ranked_executables(self, game_dir: Path) -> list[tuple[game_files.Rank, Path]]:
        """``(rank, executable)`` of a game folder, or of its game/bin/app folder. Best first, equals by name."""
        def _executables(folder: Path) -> list[Path]:
            return [
                item for item in folder.iterdir()
                if item.is_file()
                # Skip uninstaller/setup
                and not game_files.NOT_THE_GAME.search(item.name)
                and item.name.lower().endswith(self.EXECUTABLE_EXTENSIONS)
            ]

        candidates = _executables(game_dir) or [
            # Check 1 level deeper (e.g. game/ directory or bin/)
            item for sub in game_dir.iterdir() if sub.is_dir() and sub.name.lower() in ("game", "bin", "app")
            for item in _executables(sub)
        ]
        beside = {item.name.lower() for folder in {path.parent for path in candidates} for item in folder.iterdir()}
        ranked = [(game_files.rank(path.name, game_dir.name, beside), path) for path in candidates]
        return sorted(ranked, key=lambda item: (item[0], item[1].name.lower(), str(item[1])))

    # Shorter names are in too many others.
    MIN_PHRASE_LENGTH = 4
    # Executables that have the same name in many games.
    GENERIC_EXE_NAMES = frozenset({"game", "launch", "launcher", "main", "play", "player", "run", "start"})
    # A word that makes it another game of the same series: "Title 2" is not "Title".
    _SEQUEL_WORD = re.compile(r"\d+\w{0,2}|i{1,3}|iv|vi{0,3}|ix|x")

    @staticmethod
    def _spaced_words(text: str) -> str:
        """The words of ``text`` in lower case, with one space around each. "and" is left out, as "&" is."""
        words = re.findall(r"[^\W_]+", novel_search.without_and(text))
        return f" {' '.join(words)} "

    def _clear_phrase_match(self, name: str) -> Optional[_Known]:
        """The one catalogue entry whose title is in ``name``, or has ``name`` in it, as whole words.

        The shared phrase has to be at least two thirds of the longer one, and
        the words left over must not be a sequel number. None when two visual
        novels fit equally well: a wrong title brings the wrong art along.
        """
        words = self._spaced_words(name)
        size = len(words.replace(" ", ""))
        if size < self.MIN_PHRASE_LENGTH:
            return None
        found: dict[Any, tuple[int, _Known]] = {}
        for known in self._title_list:
            title = known.words
            if title not in words and words not in title:
                continue
            title_size = len(title.replace(" ", ""))
            shorter, longer = sorted((size, title_size))
            if shorter < self.MIN_PHRASE_LENGTH or shorter * 3 < longer * 2:
                continue
            rest = words.replace(title, " ", 1) if title in words else title.replace(words, " ", 1)
            if any(self._SEQUEL_WORD.fullmatch(word) for word in rest.split()):
                continue
            # Among titles that are in the name the longest says most. Of several longer ones, none does.
            weight = min(title_size, size + 1)
            novel = known.entry.get("vn_id") or title
            if novel not in found or weight > found[novel][0]:
                found[novel] = (weight, known)
        best = max((weight for weight, _known in found.values()), default=0)
        clear = [known for weight, known in found.values() if weight == best]
        return clear[0] if len(clear) == 1 else None

    def match_vn_metadata(self, folder_name: str, exe_name: str = "") -> dict:
        """Matches a folder or executable name against the VNDB database with multi-stage normalization."""
        cleaned_folder = self.clean_folder_name(folder_name)
        if exe_name.lower().endswith(self.EXECUTABLE_EXTENSIONS):
            exe_name = Path(exe_name).stem
        if exe_name.lower() in self.GENERIC_EXE_NAMES or len(exe_name) < self.MIN_PHRASE_LENGTH:
            exe_name = ""  # says nothing about the game

        queries_to_try = [
            cleaned_folder,
            folder_name,
            self.clean_folder_name(exe_name),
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
        for index, spelled in ((self._title_index, str), (self._without_and, novel_search.without_and)):
            for query in candidates:
                known = index.get(self._letters(spelled(query)))
                if known is not None:
                    return known.match()

        # Stage 2: one title and the name share a phrase that is most of both
        for query in candidates:
            match = self._clear_phrase_match(query)
            if match is not None:
                return match.match()

        fallback_title = (cleaned_folder or folder_name).replace("_", " ").replace("-", " ")
        if fallback_title.islower():  # else the capitals are meant, as in "VN"
            fallback_title = fallback_title.title()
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
        """Shortcuts named ``app_name``, or with the id it would get, that start a different executable.

        Read only (safe while Steam runs). Register refuses to touch these
        unless the caller asked the user and passes ``replace_same_name=True``.
        The first one is the one to ask about; its ``ref`` goes back to register.
        Each item has ``user``, ``index``, ``AppName``, ``Exe`` and ``ref``.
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
        # A shortcut for the same executable means register updates that entry instead.
        if find_entry_by_exe(shortcuts, str(exe_file)) is not None:
            return []
        _, appid_32 = calculate_shortcut_appid(str(exe_file), app_name)
        found: list[dict] = []
        for idx in find_conflicting_entries(shortcuts, app_name, str(exe_file), appid_32):
            entry = shortcuts[idx]
            found.append({
                "user": user_dir.name,
                "index": idx,
                "AppName": field(entry, "AppName", ""),
                "Exe": normalize_exe(field(entry, "Exe")),
                "ref": shortcut_ref(entry),
            })
        return found

    def register_non_steam_game(
        self,
        game_path: Path,
        app_name: str,
        custom_artwork: Optional[dict] = None,
        replace_same_name: bool = False,
        replace_target: Optional[ShortcutRef] = None,
        novel: Optional[dict[str, Any]] = None,
        no_patch: Optional[bool] = None,
        hide: Optional[bool] = None,
    ) -> tuple[bool, str, Optional[int]]:
        """
        Creates or updates the Steam shortcut for the game's executable and deploys grid artwork.

        Only the active Steam account's profile is written; with no active
        account (several profiles and no recorded login) nothing is written.
        The shortcut is found by its ``Exe``: the same path, else one that leads to
        the same file. Updating it changes only the fields Furokuya owns and keeps the
        user's launch options, play time and tags. A different shortcut with the
        same name, or with the id a new one would get, is left alone and the write
        is refused, unless ``replace_same_name`` is True (the user was asked
        first). Then ``replace_target``, the one the user was shown, is updated in
        place. The write is refused when it is not there any more, or when it is
        not given and there is more than one.
        A shortcut that already has an app id keeps it, also under a new title,
        because Steam names its Proton prefix, with the saves in it, and its art
        after it. So does a replaced one: it has the title the user gave this
        game, so it is most often the same game at an older path.
        shortcuts.vdf is backed up before each write; grid art is replaced in place.
        ``novel`` is the visual novel the user chose (``novel_search``). It is remembered. Without
        one, an earlier choice for the shortcut stays, and else the title decides.
        ``no_patch`` says whether the user marked the game as needing no patch. None leaves that as it is.
        ``hide`` says the same about hiding the game in Steam, which waits until Steam runs (``settle_hiding``).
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

        _, new_appid = calculate_shortcut_appid(str(exe_file), app_name)
        appid_32 = new_appid
        start_dir = str(exe_file.parent) + "/"

        config_dir = user_dir / "config"
        grid_dir = config_dir / "grid"
        shortcuts_file = config_dir / "shortcuts.vdf"

        owned = {
            "AppName": app_name,
            "Exe": quote_path(str(exe_file)),
            "StartDir": quote_path(start_dir),
        }
        defaults = {
            "icon": str(self._icon_file(grid_dir, new_appid)),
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
            "tags": {"0": "Visual Novel", "1": FUROKUYA_TAG},
        }
        refusal = ""

        def _change(data: dict[str, Any]) -> bool:
            nonlocal refusal, appid_32
            shortcuts = data[shortcuts_key(data)]
            target_idx = find_entry_by_exe(shortcuts, str(exe_file), app_name)
            others = [] if target_idx is not None else find_conflicting_entries(
                shortcuts, app_name, str(exe_file), new_appid
            )
            refusal = ""
            if others:
                target_idx = self._agreed_entry(shortcuts, others, replace_same_name, replace_target)
            if others and target_idx is None:
                other_name = field(shortcuts[others[0]], "AppName", "")
                logger.warning(
                    "Left shortcut '%s' in profile %s alone: it points at %s, not %s",
                    other_name, user_dir.name, normalize_exe(field(shortcuts[others[0]], "Exe")), exe_file,
                )
                refusal = self.REPLACE_CHANGED_MESSAGE if replace_same_name else (
                    f"A different Steam shortcut named '{other_name}' already exists. Furokuya left it alone; "
                    "choose another title or confirm replacing it."
                )
                return False
            existing = shortcuts.get(target_idx) if target_idx is not None else None
            if target_idx is None:
                target_idx = next_shortcut_index(shortcuts)
            appid_32 = (stored_appid(existing) if existing is not None else None) or new_appid
            changed: dict[str, Any] = {**owned, "appid": signed_appid(appid_32)}
            if existing is not None and (
                not same_exe(field(existing, "Exe"), str(exe_file)) or self._icon_is_ours(existing, grid_dir, appid_32)
            ):
                # The icon Furokuya puts in its own art slot. One the user chose elsewhere stays.
                changed["icon"] = str(self._icon_file(grid_dir, appid_32))
            shortcuts[target_idx] = merge_furokuya_entry(existing, changed, defaults)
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
        if refusal:
            return False, refusal, appid_32
        self._note_added(appid_32, app_name)
        novel = self._note_novel(appid_32, novel)
        self._note_no_patch(appid_32, no_patch)
        self._wish_hiding(appid_32, hide)
        grid_dir.mkdir(parents=True, exist_ok=True)

        # Deploy the art given only after the shortcut file is in place.
        # Existing files are replaced in place (atomically, no backup).
        if custom_artwork:
            for key, name in (
                ("portrait", f"{appid_32}p.jpg"),
                ("landscape", f"{appid_32}.jpg"),
                ("hero", f"{appid_32}_hero.jpg"),
                ("logo", f"{appid_32}_logo.png"),
                ("icon", f"{appid_32}_icon.png"),
            ):
                source = custom_artwork.get(key)
                if source and Path(source).is_file():
                    atomic_write_bytes(grid_dir / name, Path(source).read_bytes(), follow_symlinks=False)

        self._make_icon(grid_dir, appid_32, exe_file)
        # Auto-fetch VNDB/Steam cover artwork if no custom artwork provided
        if not custom_artwork and appid_32:
            self._fetch_art(appid_32, app_name, novel)

        return True, f"Successfully registered '{app_name}' in Steam profile {user_dir.name}.", appid_32

    def _fetch_art(self, appid_32: int, app_name: str, novel: Optional[dict[str, Any]]) -> None:
        """Find a cover and fill the empty slots of the shortcut with it. The game works without."""
        try:
            cam = self.cover_manager
            meta = self.match_of(novel) if novel else self.match_vn_metadata(app_name)
            mock_game_data = {
                "name": app_name,
                "is_non_steam": True,
                "vndb": {
                    "vn_id": meta.get("vndb_id"),
                    "matched_app_id": meta.get("matched_app_id")
                }
            }
            cam.download_cover(str(appid_32), game_data=mock_game_data)
            cam.fill_grid_from_cache(str(appid_32), steam_root=self.steam_root)
        except Exception as ex:
            logger.warning(f"Failed to auto-fetch cover art for non-Steam game '{app_name}': {ex}")

    @staticmethod
    def _icon_file(grid_dir: Path, appid_32: int) -> Path:
        """The picture a shortcut's icon field names: the one in its slot, else the one Furokuya would put there."""
        files = slot_files(grid_dir, str(appid_32), "icon")
        return files[0] if files else grid_dir / f"{appid_32}_icon.png"

    @staticmethod
    def _icon_is_ours(entry: Mapping[str, Any], grid_dir: Path, appid_32: int) -> bool:
        """Whether the shortcut has no icon, or the one from its art slot, perhaps in a format that is gone."""
        icon = field(entry, "icon") or ""
        return not icon or str(icon).startswith(str(grid_dir / f"{appid_32}_icon."))

    def _make_icon(self, grid_dir: Path, appid_32: int, exe_file: Path) -> bool:
        """Fill an empty icon slot with the icon of the game's own program. True when there is an icon now."""
        there = self._icon_file(grid_dir, appid_32).is_file()
        return there or self._save_icon(grid_dir, appid_32, exe_file, icon_png(exe_file))

    def _save_icon(self, grid_dir: Path, appid_32: int, exe_file: Path, data: Optional[bytes]) -> bool:
        """Put ``data``, the icon of the program, in an empty icon slot. True when there is an icon now."""
        icon = self._icon_file(grid_dir, appid_32)
        if icon.is_file():
            return True
        if data is None:
            return False
        try:
            atomic_write_bytes(icon, data, follow_symlinks=False)
        except OSError as exc:
            logger.warning("Could not save the icon of %s: %s", exe_file, exc)
            return False
        return True

    def add_to_running_steam(
        self, game_path: Path, app_name: str, novel: Optional[dict[str, Any]] = None, no_patch: Optional[bool] = None,
        hide: Optional[bool] = None,
    ) -> tuple[int, bool, bool]:
        """Have the Steam that runs add a game, or change the shortcut it has for it already.

        Returns the id of the shortcut, and whether it has its title and its icon: Steam's
        own link cannot give it these, only its debugging connection can. Raises
        SteamLiveError when the game has to be added with
        ``register_non_steam_game``. Not for the Tk thread.
        """
        exe_file = self.find_game_executable(game_path)
        user_dir, reason = self._active_user_dir()
        if exe_file is None or user_dir is None:
            raise SteamLiveError(reason or f"No executable found in {game_path}")
        config_dir = user_dir / "config"
        shortcuts_file = config_dir / "shortcuts.vdf"
        try:
            data = load_shortcuts_vdf(shortcuts_file)
        except (ShortcutsVdfError, OSError) as exc:
            raise SteamLiveError(f"Steam's list of games could not be read. {exc}") from exc
        shortcuts = data[shortcuts_key(data)]
        there = find_entry_by_exe(shortcuts, str(exe_file), app_name)
        if there is not None:
            return self._change_in_running_steam(shortcuts, there, exe_file, app_name, novel, no_patch, hide, config_dir)

        grid_dir = config_dir / "grid"
        with contextlib.suppress(OSError):  # the game can be in Steam without pictures
            grid_dir.mkdir(parents=True, exist_ok=True)
        # Only an icon that comes right after the game itself shows before Steam's next start. So all that takes
        # time is done before: the connection, and reading the program, which may be on a network share.
        own_icon = icon_png(exe_file)
        connection = self._connection()
        try:
            began = time.monotonic()
            appid_32 = steam_live.add(exe_file, shortcuts_file, self.steam_root)
            listed = time.monotonic()
            made = self._save_icon(grid_dir, appid_32, exe_file, own_icon)
            iconed = connection is not None and self._first_icon(connection, appid_32, grid_dir, shortcuts_file, made)
            logger.info(
                "Steam added the shortcut %s after %.2f s. Its icon %s %.2f s later",
                appid_32, listed - began, "was there" if iconed else "was still missing", time.monotonic() - listed,
            )
            self._note_added(appid_32, app_name)
            novel = self._note_novel(appid_32, novel)
            self._note_no_patch(appid_32, no_patch)
            self._wish_hiding(appid_32, hide)
            titled = connection is not None and steam_live.rename(
                connection, appid_32, app_name, exe_file, shortcuts_file
            )
            self._fetch_art(appid_32, app_name, novel)
            if connection is not None:
                steam_live.show_pictures(connection, appid_32, grid_dir)
                icon = self._icon_file(grid_dir, appid_32)
                if not made and icon.is_file():  # it came with the cover
                    iconed = steam_live.set_icon(connection, appid_32, icon, shortcuts_file)
                steam_live.log_icon(connection, appid_32)
                self._tell_hiding(connection, appid_32)
        finally:
            if connection is not None:
                connection.close()
        return appid_32, titled, iconed

    def _change_in_running_steam(
        self, shortcuts: dict, index: str, exe_file: Path, app_name: str, novel: Optional[dict[str, Any]],
        no_patch: Optional[bool], hide: Optional[bool], config_dir: Path,
    ) -> tuple[int, bool, bool]:
        """``add_to_running_steam`` for a game Steam has already. What needs no change is left alone.

        Only another title needs the debugging connection. An icon that Steam cannot be given now can wait.
        """
        entry, shortcuts_file, grid_dir = shortcuts[index], config_dir / "shortcuts.vdf", config_dir / "grid"
        appid_32, old_title = stored_appid(entry), str(field(entry, "AppName") or "")
        if appid_32 is None or len(find_entries_by_appid(shortcuts, appid_32)) != 1:  # Steam is told only the id
            raise SteamLiveError(f"Steam has this game already, as “{old_title}”, but without an id of its own.")
        connection = self._connection()
        try:
            if old_title != app_name and connection is None:
                raise SteamLiveError(
                    f"Steam has this game already, as “{old_title}”. "
                    "Its title cannot be changed while Steam runs, because the Steam debugger is off or does not answer."
                )
            if old_title != app_name and connection is not None:
                if not steam_live.rename(connection, appid_32, app_name, exe_file, shortcuts_file):
                    raise SteamLiveError(f"Steam has this game already, as “{old_title}”, and did not take the new title.")
            self._note_added(appid_32, app_name)
            novel = self._note_novel(appid_32, novel)
            self._note_no_patch(appid_32, no_patch)
            self._wish_hiding(appid_32, hide)
            with contextlib.suppress(OSError):
                grid_dir.mkdir(parents=True, exist_ok=True)
            self._make_icon(grid_dir, appid_32, exe_file)
            empty = [slot for slot in steam_live.ART_NUMBERS if not slot_files(grid_dir, str(appid_32), slot)]
            self._fetch_art(appid_32, app_name, novel)
            if connection is not None:
                steam_live.show_pictures(connection, appid_32, grid_dir, empty)
                self._tell_hiding(connection, appid_32)
            icon = self._icon_file(grid_dir, appid_32)
            iconed = (
                not icon.is_file() or field(entry, "icon") == str(icon) or not self._icon_is_ours(entry, grid_dir, appid_32)
                or (connection is not None and steam_live.set_icon(connection, appid_32, icon, shortcuts_file))
            )
        finally:
            if connection is not None:
                connection.close()
        return appid_32, True, iconed

    def _connection(self) -> Optional[steam_live.Connection]:
        """Steam's debugging connection. When it is on and does not answer, as while Steam starts, it is tried once more."""
        connection = steam_live.connect()
        if connection is None and steam_connection.is_on(self.steam_root):
            time.sleep(1.0)
            connection = steam_live.connect()
        return connection

    def _first_icon(
        self, connection: steam_live.Connection, appid_32: int, grid_dir: Path, shortcuts_file: Path, made: bool
    ) -> bool:
        """Give a new shortcut its icon, or else a clear picture for the moment.

        Steam shows an icon that replaces another one at once, but a first one that comes late only after its next start.
        """
        icon = self._icon_file(grid_dir, appid_32)
        try:
            if not made:
                atomic_write_bytes(icon, png_of_icon(Image.new("RGBA", (ICON_SIZE, ICON_SIZE))), follow_symlinks=False)
            return steam_live.set_icon(connection, appid_32, icon, shortcuts_file)
        except OSError as exc:
            logger.warning("Could not save an icon for %s: %s", appid_32, exc)
            return False
        finally:
            if not made:
                with contextlib.suppress(OSError):
                    icon.unlink(missing_ok=True)

    NO_CONNECTION = "The Steam debugger is off or does not answer."

    ICON_NOW = "now"
    ICON_AFTER_START = "after Steam's next start"
    ICON_WAITS = "waits until Steam is closed"

    def show_icon(self, appid_32: int, app_name: str) -> str:
        """Point a shortcut at the icon that was just put in its slot. Not for the Tk thread.

        Returns when Steam shows it: ICON_NOW, ICON_AFTER_START, or ICON_WAITS when Steam has to be closed first.
        """
        user_dir, reason = self._active_user_dir()
        if user_dir is None:
            raise SteamFileError(reason)
        change = {"kind": steam_guard.KIND_ICON, "appid_32": appid_32, "app_name": app_name}
        if not steam_guard.is_steam_running(steam_root=self.steam_root):
            worked, message = self.write_icon(appid_32)
            if not worked:
                raise SteamFileError(message)
            return self.ICON_AFTER_START
        shortcuts_file, icon = user_dir / "config" / "shortcuts.vdf", self._icon_file(user_dir / "config" / "grid", appid_32)
        shortcuts = load_shortcuts_vdf(shortcuts_file)
        had = {
            str(field(entry, "icon") or "") for entry in shortcuts[shortcuts_key(shortcuts)].values()
            if isinstance(entry, dict) and stored_appid(entry) == appid_32
        }
        connection = self._connection() if had else None
        if connection is not None:
            try:
                if steam_live.set_icon(connection, appid_32, icon, shortcuts_file):
                    return self.ICON_AFTER_START if had == {""} else self.ICON_NOW
            finally:
                connection.close()
        if had == {str(icon)}:
            return self.ICON_AFTER_START
        steam_guard.queue_change(change, steam_root=self.steam_root)
        return self.ICON_WAITS

    def write_icon(self, appid_32: int) -> tuple[bool, str]:
        """While Steam is closed: point the shortcut at the icon in its slot. One that is gone needs none."""
        user_dir, reason = self._active_user_dir()
        if user_dir is None:
            return False, reason
        icon = str(self._icon_file(user_dir / "config" / "grid", appid_32))

        def _change(data: dict[str, Any]) -> bool:
            shortcuts = data[shortcuts_key(data)]
            found = [shortcuts[index] for index in find_entries_by_appid(shortcuts, appid_32)]
            changed = [entry for entry in found if field(entry, "icon") != icon]
            for entry in changed:
                entry[own_key(entry, "icon") or "icon"] = icon
            return bool(changed)

        try:
            edit_shortcuts(user_dir / "config" / "shortcuts.vdf", _change, steam_root=self.steam_root)
        except (SteamRunningError, SteamFileError, OSError) as exc:
            return False, f"The icon could not be changed. {exc}"
        return True, "The icon was changed."

    def give_missing_icons(self) -> int:
        """Give the games Furokuya added to a running Steam the icon they did not get then. Not for the Tk thread.

        Earlier versions left it out. Steam shows it after its next start. Without the debugging
        connection nothing is done. Each game is tried once while Furokuya is open.
        """
        user_dir, _reason = self._active_user_dir()
        if user_dir is None or self.config_manager is None:
            return 0
        grid_dir, shortcuts_file = user_dir / "config" / "grid", user_dir / "config" / "shortcuts.vdf"
        added = self.config_manager.added_shortcuts()
        shortcuts = load_shortcuts_vdf(shortcuts_file)
        without = {
            app_id: Path(normalize_exe(field(entry, "Exe"))) for entry in shortcuts[shortcuts_key(shortcuts)].values()
            if isinstance(entry, dict) and (app_id := stored_appid(entry)) and str(app_id) in added and not field(entry, "icon")
        }
        without = {app_id: exe for app_id, exe in without.items() if app_id not in self._icons_tried}
        if not without or not steam_guard.is_steam_running(steam_root=self.steam_root):
            return 0
        connection = steam_live.connect()
        if connection is None:
            return 0
        given = 0
        try:
            for app_id, exe in without.items():
                self._icons_tried.add(app_id)
                if self._make_icon(grid_dir, app_id, exe):
                    given += steam_live.set_icon(connection, app_id, self._icon_file(grid_dir, app_id), shortcuts_file)
        finally:
            connection.close()
        return given

    def _wish_hiding(self, appid_32: int, hide: Optional[bool]) -> bool:
        """Note whether Steam should hide the game. Steam can be told only while it runs. False when that could not be saved."""
        if hide is None or self.config_manager is None or self.config_manager.hidden_in_steam(appid_32) == hide:
            return True
        saved = self.config_manager.note_steam_hiding(appid_32, HIDE if hide else SHOW)
        if not saved:
            logger.warning("Could not save whether Steam hides the game")
        return saved

    def _tell_hiding(self, connection: steam_live.Connection, appid_32: int) -> bool:
        """Have Steam hide or show the game when that waits. False when it still does."""
        wish = self.config_manager.steam_hiding().get(str(appid_32)) if self.config_manager is not None else None
        if self.config_manager is None or wish not in (HIDE, SHOW):
            return True
        if not steam_live.set_hidden(connection, appid_32, wish == HIDE):
            return False
        self.config_manager.note_steam_hiding(appid_32, HIDDEN if wish == HIDE else None)
        return True

    def hide_in_steam(self, appid_32: int, hide: bool) -> bool:
        """Hide the game in Steam's library, or show it there again. True when Steam did it, False when it waits for that.

        Raises SteamLiveError when Steam answers and does not do it, and OSError when the wish could not be saved.
        Nothing has changed then. Not for the Tk thread.
        """
        if self.config_manager is None:
            raise SteamLiveError("Furokuya's settings are not there.")
        before = self.config_manager.steam_hiding().get(str(appid_32))
        if not self._wish_hiding(appid_32, hide):
            raise OSError("Furokuya's settings could not be saved.")
        connection = self._connection() if steam_guard.is_steam_running(steam_root=self.steam_root) else None
        if connection is None:
            return False
        try:
            if self._tell_hiding(connection, appid_32):
                return True
        finally:
            connection.close()
        self.config_manager.note_steam_hiding(appid_32, before)
        raise SteamLiveError("Steam did not do it.")

    def is_hidden_in_steam(self, appid_32: int) -> bool:
        """Whether Steam hides the game, or will. The user can change it in Steam too, so a running one is asked."""
        if self.config_manager is None:
            return False
        if self.config_manager.steam_hiding().get(str(appid_32)) not in (HIDE, SHOW) and steam_connection.is_on(self.steam_root):
            connection = steam_live.connect()
            if connection is not None:
                try:
                    hidden = steam_live.is_hidden(connection, appid_32)
                finally:
                    connection.close()
                if hidden is not None:
                    self.config_manager.note_steam_hiding(appid_32, HIDDEN if hidden else None)
        return self.config_manager.hidden_in_steam(appid_32)

    def settle_hiding(self) -> int:
        """Tell the Steam that runs which games it should hide or show, as far as that waits. Not for the Tk thread.

        A game is tried a few times while Furokuya is open: a Steam that has just started may not know it yet.
        """
        waiting = [] if self.config_manager is None else [
            int(app_id) for app_id, state in self.config_manager.steam_hiding().items() if state in (HIDE, SHOW) and app_id.isdigit() and self._hiding_failed.get(int(app_id), 0) < _HIDING_TRIES
        ]
        if not waiting or not steam_connection.is_on(self.steam_root):
            return 0
        connection = steam_live.connect()
        if connection is None:
            return 0
        settled = 0
        try:
            for app_id in waiting:
                if self._tell_hiding(connection, app_id):
                    settled += 1
                    self._hiding_failed.pop(app_id, None)
                else:
                    self._hiding_failed[app_id] = self._hiding_failed.get(app_id, 0) + 1
            return settled
        finally:
            connection.close()

    def _note_added(self, appid_32: int, title: Optional[str]) -> None:
        """The library lists a game Furokuya added also when no catalogue knows its title. None forgets it."""
        if self.config_manager is not None and not self.config_manager.note_added_shortcut(appid_32, title):
            logger.warning("Could not save the list of games Furokuya added")

    def _note_novel(self, appid_32: int, novel: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
        """Remember the novel the user chose. Returns the one that counts now."""
        if self.config_manager is None:
            return novel
        if novel is None:
            return novel_search.usable(self.config_manager.chosen_novels().get(str(appid_32)))
        if not self.config_manager.note_chosen_novel(appid_32, novel):
            logger.warning("Could not save which visual novel the game is")
        return novel

    def _note_no_patch(self, appid_32: int, marked: Optional[bool]) -> None:
        if marked is None or self.config_manager is None:
            return
        if not self.config_manager.note_no_patch_needed(appid_32, marked):
            logger.warning("Could not save whether the game needs a patch")

    def match_of(self, novel: dict[str, Any]) -> dict:
        """A novel the user chose, in the form of ``match_vn_metadata``."""
        return {
            "vndb_id": novel["vn_id"],
            "title": novel["vn_title"],
            "rating": novel.get("rating"),
            "vndb_url": f"https://vndb.org/{novel['vn_id']}",
            "matched_app_id": self.vndb_scanner.steam_app_of(novel["vn_id"]) or None,
        }

    REPLACE_CHANGED_MESSAGE = (
        "The shortcut you agreed to replace is not the one that is in Steam now, so nothing was changed. "
        "Add the game again to see which one would be replaced."
    )

    @staticmethod
    def _agreed_entry(
        shortcuts: dict, others: list[str], agreed: bool, target: Optional[ShortcutRef]
    ) -> Optional[str]:
        """Index of the shortcut in ``others`` the user agreed to replace, or None."""
        if not agreed:
            return None
        if target is None:
            return others[0] if len(others) == 1 else None
        return next((idx for idx in others if shortcut_ref(shortcuts[idx]) == target), None)

    @staticmethod
    def _entries_to_remove(shortcuts: dict, appid_32: Optional[int], exe_path: Optional[str]) -> list[str]:
        """Indexes of the shortcut named by the stable key (never by name alone). More than one: cannot tell."""
        by_exe = [
            str(idx) for idx, entry in shortcuts.items()
            if exe_path and isinstance(entry, dict) and same_exe(field(entry, "Exe"), exe_path)
        ]
        if not appid_32:
            return by_exe
        # A caller that also knows the executable never means the id older versions computed.
        found = find_entries_by_appid(shortcuts, appid_32, old_ids=not exe_path)
        return [idx for idx in found if idx in by_exe] or found if len(found) > 1 else found

    def remove_non_steam_game(
        self,
        app_name: str,
        appid_32: Optional[int] = None,
        exe_path: Optional[str] = None,
        missing_ok: bool = False,
    ) -> tuple[bool, str]:
        """
        Removes the non-Steam shortcut with this appid (or exact Exe) from the active profile.

        With both, the executable decides between shortcuts that share the id.
        When more than one still matches, nothing is removed.
        Other Steam profiles are left alone; with no active account nothing is removed.

        ``app_name`` is only used in messages: another shortcut with the same
        name is never removed. shortcuts.vdf is backed up before each write.
        ``missing_ok`` counts a shortcut that is already gone as removed.
        """
        if vdf is None:
            return False, "vdf module not available"

        if not self.steam_root:
            return False, "Steam installation directory not found"

        if not appid_32 and not exe_path:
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

        matches = 0
        dropped: dict[str, Any] = {}
        ids_left: set[int] = set()

        def _change(data: dict[str, Any]) -> bool:
            nonlocal matches, dropped, ids_left
            shortcuts = data[shortcuts_key(data)]
            drop = self._entries_to_remove(shortcuts, appid_32, exe_path)
            matches = len(drop)
            if matches != 1:
                return False
            dropped = shortcuts[drop[0]]
            data[shortcuts_key(data)] = left = renumber_shortcuts(shortcuts, drop)
            ids_left = appids_in_use(left)
            return True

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
        if matches > 1:
            return False, (
                f"{matches} Steam shortcuts match '{app_name}' and Furokuya cannot tell which one is meant, "
                "so nothing was removed. Remove the right one in Steam."
            )
        if not matches:
            return not_found

        self._forget_removed(dropped, ids_left, grid_dir)
        return True, f"Successfully removed '{app_name}' from Steam profile {user_dir.name}."

    def remove_from_running_steam(
        self, app_name: str, appid_32: Optional[int] = None, exe_path: Optional[str] = None
    ) -> str:
        """Have the Steam that runs remove this shortcut, found as in ``remove_non_steam_game``. Returns what to say.

        Raises SteamLiveError when it has to be done with that instead. Not for the Tk thread.
        """
        user_dir, reason = self._active_user_dir()
        if user_dir is None:
            raise SteamLiveError(reason)
        config_dir = user_dir / "config"
        shortcuts_file = config_dir / "shortcuts.vdf"
        try:
            data = load_shortcuts_vdf(shortcuts_file)
        except (ShortcutsVdfError, OSError) as exc:
            raise SteamLiveError(f"Steam's list of games could not be read. {exc}") from exc
        shortcuts = data[shortcuts_key(data)]
        found = self._entries_to_remove(shortcuts, appid_32, exe_path)
        if not found:
            # Removed in Steam itself, or a moment ago: there is nothing to close Steam for.
            logger.info("Steam has no shortcut for %s any more", app_name)
            if appid_32:
                self._forget_removed({"appid": appid_32}, appids_in_use(shortcuts), config_dir / "grid")
            return f"Steam did not have '{app_name}' any more."
        dropped = shortcuts[found[0]] if len(found) == 1 else {}
        stored = stored_appid(dropped)
        ids_left = appids_in_use(renumber_shortcuts(shortcuts, found))
        if stored is None or stored in ids_left:  # Steam is told only the id
            raise SteamLiveError("Several shortcuts in Steam could be this game.")
        connection = self._connection()
        if connection is None:
            raise SteamLiveError(self.NO_CONNECTION)
        try:
            if not steam_live.remove(connection, stored, shortcuts_file):
                raise SteamLiveError("Steam did not remove the game.")
        finally:
            connection.close()
        self._forget_removed(dropped, ids_left, config_dir / "grid")
        return f"Removed '{app_name}' from Steam."

    def rename_in_running_steam(self, appid_32: int, title: str) -> None:
        """Have the Steam that runs give this shortcut another title. Raises SteamLiveError when it cannot."""
        user_dir, reason = self._active_user_dir()
        if user_dir is None:
            raise SteamLiveError(reason)
        shortcuts_file = user_dir / "config" / "shortcuts.vdf"
        try:
            data = load_shortcuts_vdf(shortcuts_file)
        except (ShortcutsVdfError, OSError) as exc:
            raise SteamLiveError(f"Steam's list of games could not be read. {exc}") from exc
        found = [entry for entry in data[shortcuts_key(data)].values() if stored_appid(entry) == appid_32]
        if len(found) != 1:  # Steam is told only the id
            raise SteamLiveError("The id does not say which shortcut is meant.")
        connection = self._connection()
        if connection is None:
            raise SteamLiveError(self.NO_CONNECTION)
        try:
            if not steam_live.rename(connection, appid_32, title, Path(normalize_exe(field(found[0], "Exe"))), shortcuts_file):
                raise SteamLiveError("Steam did not rename the game.")
        finally:
            connection.close()
        self._note_added(appid_32, title)

    def _shortcut_for_exe(self, shortcuts: dict, appid_32: int, exe: Path, before: str) -> Optional[dict[str, Any]]:
        """The shortcut that is to start ``exe`` instead of ``before``, or None when it is gone. SteamFileError says what is in the way."""
        found = self._entries_to_remove(shortcuts, appid_32, before)
        if len(found) > 1:
            raise SteamFileError("Several shortcuts in Steam could be this game, so nothing was changed.")
        other = find_entry_by_exe(shortcuts, str(exe))
        if other is not None and found and other != found[0]:
            raise SteamFileError(f"'{field(shortcuts[other], 'AppName')}' in Steam starts with {exe.name} already, so nothing was changed.")
        return shortcuts[found[0]] if found else None

    def change_exe(self, appid_32: int, exe: Path, before: str) -> tuple[bool, str]:
        """While Steam is closed: have a shortcut start another program, in the folder of that one.

        ``before`` is the program it starts now. The id stays, and with it the Proton prefix, the Proton version and the
        art, also where Steam had only the id that is made from the old program. One that is gone needs nothing.
        """
        user_dir, reason = self._active_user_dir()
        if user_dir is None:
            return False, reason
        entry: Optional[dict[str, Any]] = None

        def _change(data: dict[str, Any]) -> bool:
            nonlocal entry
            entry = self._shortcut_for_exe(data[shortcuts_key(data)], appid_32, exe, before)
            if entry is None:
                return False
            app_id = shortcut_appid(entry) or appid_32
            values = {"appid": signed_appid(app_id), "Exe": quote_path(str(exe)), "StartDir": quote_path(f"{exe.parent}/")}
            for name, value in values.items():
                entry[own_key(entry, name) or name] = value
            return True

        try:
            edit_shortcuts(user_dir / "config" / "shortcuts.vdf", _change, steam_root=self.steam_root)
        except (SteamRunningError, SteamFileError, OSError) as exc:
            return False, str(exc)
        if entry is not None and self._renew_icon(entry, user_dir / "config" / "grid", exe, before):
            self.write_icon(shortcut_appid(entry) or appid_32)
        return True, f"The game starts with {exe.name} now."

    def change_exe_in_running_steam(self, appid_32: int, exe: Path, before: str) -> None:
        """``change_exe`` for a Steam that runs. Raises SteamLiveError when it has to be closed for that. Not for the window's thread."""
        user_dir, reason = self._active_user_dir()
        if user_dir is None:
            raise SteamLiveError(reason)
        shortcuts_file = user_dir / "config" / "shortcuts.vdf"
        try:
            data = load_shortcuts_vdf(shortcuts_file)
        except (ShortcutsVdfError, OSError) as exc:
            raise SteamLiveError(f"Steam's list of games could not be read. {exc}") from exc
        shortcuts = data[shortcuts_key(data)]
        entry = self._shortcut_for_exe(shortcuts, appid_32, exe, before)
        if entry is None:
            raise SteamFileError("Steam does not have this game any more.")
        if stored_appid(entry) != appid_32 or len(find_entries_by_appid(shortcuts, appid_32)) != 1:  # Steam is told only the id
            raise SteamLiveError("The id does not say which shortcut is meant.")
        connection = self._connection()
        if connection is None:
            raise SteamLiveError(self.NO_CONNECTION)
        try:
            if not steam_live.set_exe(connection, appid_32, str(exe), f"{exe.parent}/", shortcuts_file):
                old, folder = normalize_exe(field(entry, "Exe")), normalize_exe(field(entry, "StartDir"))
                steam_live.set_exe(connection, appid_32, old, folder, shortcuts_file)
                raise SteamLiveError("Steam did not take the other file.")
            grid_dir = user_dir / "config" / "grid"
            if self._renew_icon(entry, grid_dir, exe, before):
                steam_live.set_icon(connection, appid_32, self._icon_file(grid_dir, appid_32), shortcuts_file)
        finally:
            connection.close()

    def _renew_icon(self, entry: Mapping[str, Any], grid_dir: Path, exe: Path, before: str) -> bool:
        """Put the icon of the new program in the slot when it is empty or has the one of the old program. True when it did."""
        appid_32 = shortcut_appid(entry)
        if appid_32 is None or not self._icon_is_ours(entry, grid_dir, appid_32):
            return False
        try:
            icon = self._icon_file(grid_dir, appid_32)
            if icon.is_file() and icon.read_bytes() != icon_png(Path(before)):
                return False  # the user's own
            data = icon_png(exe)
            if data is None:
                return False
            grid_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(icon, data, follow_symlinks=False)
        except OSError as exc:
            logger.warning("Could not save the icon of %s: %s", exe, exc)
            return False
        return True

    def _forget_removed(self, dropped: dict[str, Any], ids_left: set[int], grid_dir: Path) -> None:
        """What Furokuya kept about a shortcut that is gone, and its art."""
        stored = stored_appid(dropped)
        if stored is not None and stored not in ids_left:
            self._note_added(stored, None)
            if self.config_manager is not None:
                self.config_manager.note_chosen_novel(stored, None)
                self.config_manager.note_no_patch_needed(stored, False)
                self.config_manager.note_steam_hiding(stored, None)

        # Older versions put the art under the computed id. Another shortcut with the same id keeps its art.
        for art_id in {stored_appid(dropped), computed_appid(dropped)} - ids_left:
            if art_id is not None:
                remove_art(grid_dir, art_id)
