import contextlib
import re
import logging
from pathlib import Path
from typing import Any, Iterable, NamedTuple, Optional

try:
    import vdf
except ImportError:
    vdf = None

from . import game_files, novel_search, steam_guard, steam_live, steam_paths
from .exceptions import SteamFileError, SteamLiveError, SteamRunningError
from .config_manager import ConfigManager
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
    quote_path,
    renumber_shortcuts,
    same_exe,
    shortcut_ref,
    shortcuts_key,
    signed_appid,
    stored_appid,
)
from .grid_art import remove_art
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
            "icon": str(grid_dir / f"{new_appid}_icon.jpg"),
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
            if existing is not None and not same_exe(field(existing, "Exe"), str(exe_file)):
                # A replaced entry shows the icon Furokuya puts in its own art slot.
                changed["icon"] = str(grid_dir / f"{appid_32}_icon.jpg")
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
        grid_dir.mkdir(parents=True, exist_ok=True)

        # Deploy the art given only after the shortcut file is in place.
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

    def add_to_running_steam(
        self, game_path: Path, app_name: str, novel: Optional[dict[str, Any]] = None
    ) -> tuple[int, bool]:
        """Have the Steam that runs add a game that it does not have yet.

        Returns the id of the shortcut, and whether it has its title: Steam's
        own link cannot give it one, only its debugging connection can. Raises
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
        if find_entry_by_exe(data[shortcuts_key(data)], str(exe_file)) is not None:
            raise SteamLiveError("Steam has a shortcut for this game, and it has to be changed.")

        appid_32 = steam_live.add(exe_file, shortcuts_file, self.steam_root)
        self._note_added(appid_32, app_name)
        novel = self._note_novel(appid_32, novel)
        connection = steam_live.connect()
        try:
            titled = connection is not None and steam_live.rename(
                connection, appid_32, app_name, exe_file, shortcuts_file
            )
            grid_dir = config_dir / "grid"
            with contextlib.suppress(OSError):  # the game is in Steam already, with or without pictures
                grid_dir.mkdir(parents=True, exist_ok=True)
            self._fetch_art(appid_32, app_name, novel)
            if connection is not None:
                steam_live.show_pictures(connection, appid_32, grid_dir)
        finally:
            if connection is not None:
                connection.close()
        return appid_32, titled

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
        dropped = shortcuts[found[0]] if len(found) == 1 else {}
        stored = stored_appid(dropped)
        ids_left = appids_in_use(renumber_shortcuts(shortcuts, found))
        if stored is None or stored in ids_left:  # Steam is told only the id
            raise SteamLiveError("The id does not say which shortcut is meant.")
        connection = steam_live.connect()
        if connection is None:
            raise SteamLiveError("Steam's debugging connection is off.")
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
        connection = steam_live.connect()
        if connection is None:
            raise SteamLiveError("Steam's debugging connection is off.")
        try:
            if not steam_live.rename(connection, appid_32, title, Path(normalize_exe(field(found[0], "Exe"))), shortcuts_file):
                raise SteamLiveError("Steam did not rename the game.")
        finally:
            connection.close()
        self._note_added(appid_32, title)

    def _forget_removed(self, dropped: dict[str, Any], ids_left: set[int], grid_dir: Path) -> None:
        """What Furokuya kept about a shortcut that is gone, and its art."""
        stored = stored_appid(dropped)
        if stored is not None and stored not in ids_left:
            self._note_added(stored, None)
            if self.config_manager is not None:
                self.config_manager.note_chosen_novel(stored, None)

        # Older versions put the art under the computed id. Another shortcut with the same id keeps its art.
        for art_id in {stored_appid(dropped), computed_appid(dropped)} - ids_left:
            if art_id is not None:
                remove_art(grid_dir, art_id)
