"""Finds where a game keeps its saves.

There is no rule for it. Most engines write into the game's own folder, others into the Windows user's folders, which
are in the game's Proton folder, and Linux games into the home folder. What tells them apart:

- The names of folders and files (``save_paths``), and the folders of engines that always use the same one.
- Steam's list of the files it keeps in its cloud for the game.
- A Proton folder belongs to one game, so what a program put there is from that game.

One place that is sure is used without a question. With none or several the user is asked.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Dict, Iterator, List, NamedTuple, Optional, Tuple

import vdf

from .game_files import letters
from .install_folder import refusal_reason
from .save_paths import is_save_path
from .steam_paths import is_flatpak_root

logger = logging.getLogger(__name__)

# What the path of a place begins at. It is stored this way, so that a backup still fits after the game moved to
# another drive or was added to Steam again and has a new Proton folder.
GAME, PREFIX, HOME, STEAM, ANYWHERE = "game", "prefix", "home", "steam", "anywhere"
GONE = "gone"  # it was in a folder of the game that nobody can follow any more
OWN_FILES = ".furokuya-"  # what Furokuya puts there for a moment begins like this

_DEEP_IN_GAME, _DEEP_IN_PREFIX = 4, 4
_MOST_FOLDERS = 4_000  # of a game are looked at
MOST_FILES, MOST_BYTES = 20_000, 4 * 1024 ** 3  # more than that are no saves

# In the Windows user's folder. The last three are what old versions of Wine call them.
_USER_FOLDERS = (
    "Documents", "Saved Games", "AppData/Roaming", "AppData/Local", "AppData/LocalLow",
    "My Documents", "Application Data", "Local Settings/Application Data",
)
# What Windows, Wine, Steam and the programs of a browser inside a game put there
_NOT_FROM_THE_GAME = frozenset({
    "microsoft", "temp", "tmp", "cache", "crashdumps", "crashreportclient", "d3dscache", "nvidia", "nvidia corporation", "amd", "intel",
    "cef", "openvr", "steam", "programs", "packages", "package cache", "wine", "history", "virtualstore", "unrealengine",
    "temporary internet files", "fontconfig", "protonfixes", "lunatranslator", "my music", "my pictures", "my videos",
    "music", "pictures", "videos", "downloads", "start menu", "application data", "desktop",
})
# Inside the folder of a game: what the engine makes again by itself. It is neither saved nor touched.
_MADE_AGAIN_FOLDERS = frozenset({
    "code cache", "gpucache", "shadercache", "grshadercache", "graphitedawncache", "dawncache", "dawngraphitecache", "dawnwebgpucache",
    "crashpad", "crashes", "component_crx_cache",
})
# In a Proton folder only this game's things are, so there a name can say less.
_LIKE_A_SAVE = re.compile(r"(?:auto|quick|q|sys(?:tem)?|global)?[ _-]?save", re.IGNORECASE)
_MADE_AGAIN_FILES = ("player.log", "player-prev.log", "output_log.txt")

# Steam's numbers for where a file of its cloud is. They are not documented by Valve. Players compared them with their files:
# https://github.com/Fldicoahkiin/SteamCloudFileManager/blob/master/ROOT_PATH_MAPPING.md
_USER = "users/steamuser"
_CLOUD_ROOTS: Dict[str, Tuple[str, str]] = {
    "1": (GAME, ""), "2": (PREFIX, f"{_USER}/Documents"), "3": (PREFIX, f"{_USER}/AppData/Local"),
    "4": (PREFIX, f"{_USER}/AppData/Roaming"), "9": (PREFIX, f"{_USER}/Saved Games"), "10": (PREFIX, "ProgramData"),
    "12": (PREFIX, f"{_USER}/AppData/LocalLow"), "14": (HOME, ""), "15": (HOME, ".local/share"), "16": (HOME, ".config"),
    "18": (PREFIX, _USER),
}
# Folders with the files of several games or programs
_SHARED = frozenset({
    ".config", ".local", ".local/share", ".cache", ".renpy", ".config/unity3d", "documents", "programdata",
    *(f"{_USER}/{name}".lower() for name in (*_USER_FOLDERS, "AppData", "Documents/My Games")),
})


class Place(NamedTuple):
    """A folder with saves."""

    base: str
    path: str  # from there, or the whole path for ``ANYWHERE``
    named: bool = False  # other things are in it too: only files count that are directly in it and named like a save
    # For ``GAME``: the folder the path begins at when that is not the game's folder now. The folder of a game that is
    # not from Steam is the one of its .exe, so it changes when the user chooses another .exe.
    at: str = ""


class Roots(NamedTuple):
    """Where the paths of a game's places begin. None: there is no such folder."""

    game: Optional[Path]
    prefix: Optional[Path]  # drive C of its Proton folder
    steam: Optional[Path]  # Steam's folder with what belongs to each account
    home: Path


class File(NamedTuple):
    size: int
    mtime: int  # in nanoseconds


class Candidate(NamedTuple):
    """Where the saves may be. Ren'Py writes each save into two folders, so it can be more than one."""

    places: Tuple[Place, ...]
    files: int
    newest: float  # when the newest file was written, in seconds
    sure: bool  # something says that these are saves


class Looked(NamedTuple):
    candidates: Tuple[Candidate, ...] = ()

    @property
    def sure(self) -> Tuple[Place, ...]:
        """The one place that is clear, else nothing."""
        found = [candidate for candidate in self.candidates if candidate.sure]
        return found[0].places if len(found) == 1 else ()


def roots_of(game: Optional[str | Path], compatdata: Optional[Path], steam_root: Optional[Path]) -> Roots:
    drive = compatdata / "pfx" / "drive_c" if compatdata is not None else None
    return Roots(
        Path(game) if game and os.path.isdir(game) else None, drive if drive is not None and drive.is_dir() else None,
        Path(steam_root) / "userdata" if steam_root is not None else None,
        # The Flatpak gives its games a home folder of their own.
        Path.home() / ".var/app/com.valvesoftware.Steam" if steam_root is not None and is_flatpak_root(Path(steam_root)) else Path.home(),
    )


def folder_of(place: Place, roots: Roots) -> Optional[Path]:
    """The folder now, also when it is not there yet. None when its beginning is not known."""
    if place.base == ANYWHERE:
        return Path(place.path)
    if place.base == GAME and place.at:
        return Path(place.at) / place.path if roots.game is not None else None
    base = {GAME: roots.game, PREFIX: roots.prefix, STEAM: roots.steam, HOME: roots.home}.get(place.base)
    return base / place.path if base is not None else None


def place_at(folder: Path, roots: Roots) -> Place:
    """The place for a folder the user chose."""
    real = Path(os.path.realpath(folder))
    for base, root in ((GAME, roots.game), (PREFIX, roots.prefix), (STEAM, roots.steam), (HOME, roots.home)):
        if root is None:
            continue
        for path, begin in ((folder, root), (real, Path(os.path.realpath(root)))):
            if path == begin or begin in path.parents:
                below = path.relative_to(begin).as_posix()
                return Place(base, "" if below == "." else below, named=base == GAME and below == ".")
    return Place(ANYWHERE, str(folder))


def folder_since(place: str, old: str, new: str) -> str:
    """Where the folder ``place`` is now that the game's folder is ``new`` and no longer ``old``. "" when nobody knows.

    When one of the two is inside the other and both are there, the game starts with another .exe, and no file moved.
    Else the game was moved, and ``place`` went along with it.
    """
    was, now, folder = Path(old), Path(new), Path(place)
    if (was in now.parents or now in was.parents) and was.is_dir() or folder != was and folder in now.parents:
        return place
    shared = Path(os.path.commonpath([folder, was]))
    above = was.relative_to(shared).parts
    # Above the game's folder is something else when not all of the game was moved, so the names have to be the same.
    if above and now.parts[-len(above) - 1:] != (shared.name, *above):
        return ""
    return str(Path(*now.parts[:len(now.parts) - len(above)]) / folder.relative_to(shared))


def shown(place: Place) -> Tuple[str, str]:
    """How the folder is called for the user, and where it is."""
    path = place.path
    if place.base == PREFIX:
        parts = PurePosixPath(path).parts
        return "/".join(parts[2:] if parts[:1] == ("users",) and len(parts) > 2 else parts) or "Drive C", "in the game's Proton folder"
    if place.base == GAME:
        return (path, "in the game's own folder") if path else ("The game's own folder", "only files named like saves")
    if place.base == STEAM:
        return "Steam Cloud", "in Steam's folder"
    return (f"~/{path}" if place.base == HOME else path), ""


# ---------------------------------------------------------------- the files of a place


def _is_cache(folder: str) -> bool:
    """``Cache`` can be anything, but the one of a browser inside the game has these in it."""
    return any(os.path.exists(os.path.join(folder, name)) for name in ("Cache_Data", "data_0"))


def _made_again(name: str, folder: str) -> bool:
    low = name.lower()
    return low in _MADE_AGAIN_FOLDERS or name.startswith(OWN_FILES) or low == "cache" and _is_cache(os.path.join(folder, name))


def files_in(place: Place, folder: Path) -> Dict[str, File]:
    """All saves of a place by their path in it. Raises ``OSError`` when something cannot be read: a part is not all.

    A folder that is not there has none. Links to folders are not followed.
    """
    found: Dict[str, File] = {}

    def fail(exc: OSError) -> None:
        raise exc

    if not folder.is_dir():
        if os.path.lexists(folder):
            raise NotADirectoryError(20, "This is not a folder", str(folder))
        return found
    for root, dirs, files in os.walk(folder, onerror=fail):
        dirs[:] = [] if place.named else sorted(name for name in dirs if not _made_again(name, root))
        here = Path(root).relative_to(folder)
        for name in files:
            if name.startswith(OWN_FILES) or name.lower() in _MADE_AGAIN_FILES:
                continue
            relative = (here / name).as_posix()
            if place.named and not is_save_path(name if place.base == GAME and not place.path else f"{place.path}/{name}"):
                continue
            try:
                info = os.stat(os.path.join(root, name))
            except FileNotFoundError:
                if os.path.islink(os.path.join(root, name)):
                    continue  # leads nowhere
                raise
            if stat.S_ISREG(info.st_mode):
                found[relative] = File(info.st_size, info.st_mtime_ns)
    return found


# ---------------------------------------------------------------- the search


class _Search:
    def __init__(self, roots: Roots, title: str, steam_id: str) -> None:
        self.roots, self.title, self.steam_id = roots, letters(title), steam_id
        self.found: Dict[Place, bool] = {}  # and whether something says that saves are in it
        self.renpy: List[Place] = []  # the two folders of Ren'Py
        self.maker = self._maker()

    def add(self, place: Place, sure: bool) -> None:
        self.found[place] = self.found.get(place, False) or sure

    def all(self) -> Looked:
        for look in (self.in_game, self.in_prefix, self.in_home, self.in_cloud):
            try:
                look()
            except OSError as exc:  # the others may still find it
                logger.warning("Could not look for saves everywhere: %s", exc)
        groups: List[Tuple[Tuple[Place, ...], bool]] = []
        both = tuple(place for place in self.renpy if place in self.found)
        if both:
            groups.append((both, any(self.found[place] for place in both)))
        groups += [((place,), sure) for place, sure in self.found.items() if place not in both]
        candidates = [candidate for places, sure in groups if (candidate := self.candidate(places, sure)) is not None]
        return Looked(tuple(sorted(candidates, key=lambda each: (not each.sure, -each.newest))))

    def candidate(self, places: Tuple[Place, ...], sure: bool) -> Optional[Candidate]:
        """None for one without files, or with far too many of them."""
        files: List[File] = []
        used: List[Place] = []
        for place in places:
            folder = folder_of(place, self.roots)
            try:
                inside = list(files_in(place, folder).values()) if folder is not None else []
            except OSError as exc:
                logger.warning("Could not read a folder that may have saves: %s", exc)
                continue
            if inside:
                used.append(place)
                files += inside
        if not files or too_much(files):
            return None
        return Candidate(tuple(used), len(files), max(file.mtime for file in files) / 1e9, sure)

    # -- the game's own folder

    def in_game(self) -> None:
        game = self.roots.game
        if game is None:
            return
        looked = 0
        for root, dirs, files in os.walk(game):
            here = Path(root).relative_to(game)
            at = "" if here == Path(".") else here.as_posix()
            looked += 1
            if looked > _MOST_FOLDERS:
                return
            deeper = []
            for name in sorted(dirs):
                path = f"{at}/{name}" if at else name
                if name.startswith("."):
                    continue
                if is_save_path(path):
                    place = Place(GAME, path)
                    self.add(place, True)
                    if path.lower() == "game/saves":
                        self.renpy.append(place)
                elif len(Path(path).parts) < _DEEP_IN_GAME:
                    deeper.append(name)
            dirs[:] = deeper
            if any(is_save_path(f"{at}/{name}" if at else name) for name in files):
                self.add(Place(GAME, at, named=True), True)

    # -- the Windows user's folders

    def in_prefix(self) -> None:
        drive = self.roots.prefix
        if drive is None:
            return
        inside, seen = os.path.realpath(drive), set()
        bases = [f"users/{user.name}/{folder}" for user in _folders(drive / "users") for folder in _USER_FOLDERS] + ["ProgramData"]
        for base in bases:
            folder = drive / base
            real = os.path.realpath(folder)
            if real in seen or not real.startswith(inside + os.sep) or not folder.is_dir():
                continue  # another name for the same one, or the user's own documents
            seen.add(real)
            self._below(folder, base, 0)
            if any(is_save_path(entry.name) for entry in os.scandir(folder) if entry.is_file(follow_symlinks=False)):
                self.add(Place(PREFIX, base, named=True), True)

    def _below(self, folder: Path, path: str, deep: int) -> None:
        """Each folder here is the one of a game or a maker. Those of a maker have only folders in them."""
        for entry in _folders(folder):
            low, at = entry.name.lower(), f"{path}/{entry.name}"
            if not deep and low in _NOT_FROM_THE_GAME or entry.name.startswith("."):
                continue
            inside = list(os.scandir(entry.path))
            only_folders = bool(inside) and all(each.is_dir(follow_symlinks=False) for each in inside)
            if low == "renpy" and not deep:
                for each in _folders(Path(entry.path)):
                    place = Place(PREFIX, f"{at}/{each.name}")
                    self.add(place, True)
                    self.renpy.append(place)
            elif only_folders and deep < _DEEP_IN_PREFIX and not is_save_path(entry.name):
                self._below(Path(entry.path), at, deep + 1)
            else:
                self.add(Place(PREFIX, at), self._saves_in(Path(entry.path), entry.name) or self._unity(at))

    def _saves_in(self, folder: Path, name: str) -> bool:
        """Whether the names in it say that there are saves, or its own name is that of the game."""
        if is_save_path(name) or len(letters(name)) > 3 and letters(name) == self.title:
            return True
        for root, dirs, files in os.walk(folder):
            at = Path(root).relative_to(folder)
            if any(_LIKE_A_SAVE.match(each) or is_save_path((at / each).as_posix()) for each in (*dirs, *files)):
                return True
            if len(at.parts) >= 2:
                dirs[:] = []
        return False

    def _unity(self, path: str) -> bool:
        maker = self.maker
        return bool(maker) and path.lower().endswith(f"/appdata/locallow/{maker}".lower())

    def _maker(self) -> str:
        """Unity notes the names of the maker and the game, which are its folders."""
        for folder in _folders(self.roots.game) if self.roots.game is not None else ():
            if folder.name.endswith("_Data"):
                lines = _text(Path(folder.path) / "app.info").splitlines()
                if len(lines) >= 2 and all(line.strip() and ".." not in line for line in lines[:2]):
                    return "/".join(line.strip() for line in lines[:2])
        return ""

    # -- the home folder, for games that are made for Linux

    def in_home(self) -> None:
        """All games share it, so only a folder that is clearly the one of this game counts."""
        home = self.roots.home
        maker = self.maker
        if maker and (home / ".config/unity3d" / maker).is_dir():
            self.add(Place(HOME, f".config/unity3d/{maker}"), True)
        if self.roots.game is not None and (self.roots.game / "renpy").is_dir():
            told = re.search(r"""config\.save_directory\s*=\s*u?["']([^"'/\\]+)["']""", _text(self.roots.game / "game" / "options.rpy"))
            for entry in _folders(home / ".renpy"):
                if entry.name == told[1] if told else self._is_titled(re.sub(r"-\d+$", "", entry.name)):
                    place = Place(HOME, f".renpy/{entry.name}")
                    self.add(place, True)
                    self.renpy.append(place)
        for base in (".local/share/godot/app_userdata", ".local/share", ".config"):
            for entry in _folders(home / base):
                if self._is_titled(entry.name):
                    self.add(Place(HOME, f"{base}/{entry.name}"), True)

    def _is_titled(self, name: str) -> bool:
        return len(letters(name)) > 3 and letters(name) == self.title

    # -- Steam's list

    def in_cloud(self) -> None:
        """Steam notes each file it keeps in the cloud for a game. Those of the account that played last count."""
        steam = self.roots.steam
        if steam is None or not self.steam_id:
            return
        lists = [Path(account.path) / self.steam_id / "remotecache.vdf" for account in _folders(steam)]
        there = [path for path in lists if path.is_file()]
        if not there:
            return
        newest = max(there, key=lambda path: path.stat().st_mtime)
        remote = Place(STEAM, (newest.parent / "remote").relative_to(steam).as_posix())
        for path, begin in _cloud_files(newest):
            if begin == "0":
                self.add(remote, True)
                continue
            base, above = _CLOUD_ROOTS.get(begin, ("", ""))
            whole = f"{above}/{path}" if above else path
            root = folder_of(Place(base, ""), self.roots) if base else None
            if root is None or not (root / whole).is_file():
                continue
            known = [place for place in self.found if place.base == base and not place.named and whole.startswith(place.path + "/")]
            if known:
                self.add(max(known, key=lambda place: len(place.path)), True)
            elif "/" in path and whole.rsplit("/", 1)[0].lower() not in _SHARED:
                self.add(Place(base, whole.rsplit("/", 1)[0]), base != GAME)


def _cloud_files(path: Path) -> Iterator[Tuple[str, str]]:
    """The path of each file, and the number of where that begins."""
    try:
        stored = vdf.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:  # vdf raises several types on bad input
        logger.warning("Could not read Steam's list of the files in its cloud: %s", exc)
        return
    for app in stored.values():
        for name, about in app.items() if isinstance(app, dict) else ():
            clean = re.sub(r"^%\w+%/?", "", name.replace("\\", "/")).strip("/")
            if isinstance(about, dict) and clean and ".." not in PurePosixPath(clean).parts:
                yield clean, str(about.get("root", ""))


def _folders(folder: Optional[Path]) -> List["os.DirEntry[str]"]:
    """Without links, which lead out of a Proton folder or to one that has another name too."""
    try:
        with os.scandir(folder) as entries:
            return sorted((entry for entry in entries if entry.is_dir(follow_symlinks=False)), key=lambda entry: entry.name)
    except OSError:
        return []


def _text(path: Path) -> str:
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as handle:
            return handle.read(200_000)
    except OSError:
        return ""


def too_much(files: List[File]) -> bool:
    return len(files) > MOST_FILES or sum(file.size for file in files) > MOST_BYTES


def look(roots: Roots, title: str = "", steam_id: str = "") -> Looked:
    """``steam_id`` only for games from Steam. Reads many folders, so not for the thread of the window."""
    return _Search(roots, title, steam_id).all()


_PROGRAMS = ("*.exe", "*.dll", "*.x86_64", "*.so", "*.pck", "*.xp3", "*.rpa", "*.arc", "*.assets")


def refusal(folder: Path, roots: Roots) -> str:
    """Why the user can't choose this folder, or "". A restore takes files out of it, so nothing else may be in it."""
    real, place = Path(os.path.realpath(folder)), place_at(folder, roots)
    only = "Choose the one with only the saves of this game."
    if any(root is not None and real in Path(os.path.realpath(root)).parents for root in (roots.game, roots.prefix, roots.home, roots.steam)):
        return f"Much more than the saves is in this folder. {only}"
    if place.base == PREFIX:
        parts = place.path.lower().split("/")
        if parts[0] in ("", "windows", "program files", "program files (x86)") or parts[0] == "users" and len(parts) < 3:
            return f"Windows itself is in this folder. {only}"
    elif place.base == STEAM and len(PurePosixPath(place.path).parts) < 3:
        return f"Files of other games are in this folder. {only}"
    elif place.base in (HOME, ANYWHERE):
        reason = refusal_reason({"path": str(folder)}, {})
        if reason:
            return f"This folder can't be used: {reason}. {only}"
    try:
        files = files_in(place, folder)
    except OSError as exc:
        return f"This folder can't be read: {exc.strerror or exc}."
    if place.named:
        return "" if files else (
            "This is the folder of the whole game, and none of the files directly in it is named like a save. "
            "Choose the folder inside it that has the saves.")
    if too_much(list(files.values())):
        return f"There is far too much in this folder for saves. {only}"
    if any(fnmatch.fnmatch(name.lower(), pattern) for name in files for pattern in _PROGRAMS):
        return "Files of a game or a program are in this folder. Choose the one with only the saves."
    return ""
