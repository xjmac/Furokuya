"""Where the file picker can look: the folders of this device, its drives and the network share."""

import fnmatch
import heapq
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePath, PurePosixPath
from typing import Callable, Dict, Iterator, List, NamedTuple, Optional, Sequence

from .archive_types import first_volumes
from .game_files import starting_files
from .install_folder import desktop_folder
from .steam_paths import library_folders

logger = logging.getLogger(__name__)

SUGGESTIONS, FOLDER, SHARE = "suggestions", "folder", "share"

MAX_LISTED = 400
_MOUNTS = Path("/proc/self/mounts")
_MEDIA = Path("/run/media")
_OTHER_MOUNTS = (Path("/media"), Path("/mnt"))
# The search for suggestions ends after this, whatever it has found.
_SEARCH_SECONDS = 6.0
_SEARCH_FOLDERS = 4_000
_SEARCH_DEPTH = 3
_MAX_SUGGESTED = 5
_NEVER_SEARCHED = frozenset({"steamapps", "steamlibrary", "lost+found", "node_modules"})


@dataclass(frozen=True)
class Place:
    """One of the starting points at the left side of the picker."""

    kind: str
    icon: str
    name: str
    root: PurePath = PurePosixPath("/")

    def holds(self, path: PurePath) -> bool:
        return self.kind != SUGGESTIONS and (path == self.root or self.root in path.parents)


class File(NamedTuple):
    path: PurePath
    size: int
    modified: float


@dataclass(frozen=True)
class Listing:
    """What the picker shows of a folder."""

    folders: Sequence[PurePath] = ()
    files: Sequence[File] = ()  # those that can be chosen, or that tell the user what the folder is
    left_out: bool = False  # there was more than the picker shows

    @property
    def archives(self) -> int:
        return len(first_volumes([file.path.name for file in self.files]))


class Suggestion(NamedTuple):
    folder: Path
    note: str


# ------------------------------------------------------------ the places


def _mounted() -> Dict[str, str]:
    """What is mounted, by where: the device or the share."""
    try:
        lines = _MOUNTS.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    fields = [line.split() for line in lines]
    return {
        re.sub(r"\\(\d{3})", lambda code: chr(int(code.group(1), 8)), parts[1]): parts[0]  # \040 is a space
        for parts in fields
        if len(parts) > 1
    }


def _cards() -> List[str]:
    """Where memory cards are mounted."""
    return [path for path, source in _mounted().items() if source.startswith("/dev/mmcblk")]


def _folders_in(path: Path) -> List[Path]:
    try:
        return sorted((child for child in path.iterdir() if child.is_dir()), key=lambda child: child.name.casefold())
    except OSError:
        return []


def drives(user: str = "") -> List[Path]:
    """The removable drives, and what else is mounted where drives usually are."""
    user = user or os.environ.get("USER") or Path.home().name
    found: List[Path] = []
    for child in _folders_in(_MEDIA):
        # /run/media/<label>, or /run/media/<user>/<label> on a desktop and newer versions of SteamOS
        found.extend(_folders_in(child) if child.name == user else [child])
    mounted = _mounted()

    def source(path: Path) -> str:
        # os.path.ismount takes every BTRFS subvolume for a drive, so it is only asked without the list.
        if mounted:
            return mounted.get(os.path.realpath(path), "")
        return str(path) if os.path.ismount(path) else ""

    for parent in _OTHER_MOUNTS:
        for child in _folders_in(parent):
            drive = source(child)
            if drive:
                found.append(child)
            # A part of the same drive, mounted inside it, is in reach through the drive.
            found.extend(inner for inner in _folders_in(child) if source(inner) not in ("", drive))
    return found


def steam_folders(steam_root: Optional[Path]) -> List[Path]:
    """The folder with the games of every Steam library."""
    result = []
    for library in library_folders(steam_root):
        common = library / "steamapps" / "common"
        try:
            result.append(common if common.is_dir() else library)
        except OSError:
            continue  # not readable: nothing to pick there
    return result


def _in_reach(folder: Path, roots: Sequence[Path]) -> bool:
    """Whether the picker shows every folder on the way there from one of these."""
    return any(
        root in folder.parents and not any(part.startswith(".") for part in folder.relative_to(root).parts)
        for root in roots
    )


def device_places(steam_root: Optional[Path] = None, *, pictures: bool = False) -> List[Place]:
    """Home, the downloads and the drives. The Steam games too, or first of all the pictures."""
    home = Path.home()
    wanted = [("home", "Home", home), ("download", "Downloads", desktop_folder("DOWNLOAD", home, "Downloads"))]
    if pictures:
        wanted.insert(0, ("picture", "Pictures", desktop_folder("PICTURES", home, "Pictures")))
    cards = _cards()
    wanted.extend(("card", "SD card" if str(drive) in cards else drive.name, drive) for drive in drives())
    if steam_root is not None and not pictures:
        # Only those the user cannot get to from the other places, because a hidden folder is on the way.
        above = [path for _symbol, _name, path in wanted]
        wanted.extend(
            ("play", "Steam games", folder) for folder in steam_folders(steam_root) if not _in_reach(folder, above)
        )
    result: List[Place] = []
    seen = set()
    for symbol, name, path in wanted:
        real = os.path.realpath(path)
        if real in seen or not os.path.isdir(real) or (real == os.path.realpath(home) and path != home):
            continue  # a desktop without a folder of its own for this names the home folder
        seen.add(real)
        if any(place.name == name for place in result):
            on = next((place.name for place in result if place.icon == "card" and place.holds(path)), "")
            name = f"{name}, {on or path.name}"
        result.append(Place(FOLDER, symbol, name, path))
    return result


def way_to(folder: PurePath, around: Sequence[Place], place: Optional[Place] = None) -> List[str]:
    """The names of the folders down to this one, as the user knows them. They begin with one of the places."""
    if place is None or not place.holds(folder):
        holding = [place for place in around if place.kind == FOLDER and place.holds(folder)]
        if not holding:
            return list(folder.parts)
        # The home folder rather than Downloads in it: the names then say the whole way.
        place = min(holding, key=lambda place: len(place.root.parts))
    return [place.name, *folder.relative_to(place.root).parts]


# ------------------------------------------------------------ listing


def matches(name: str, patterns: Sequence[str]) -> bool:
    lowered = name.casefold()
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in patterns)


def arrange(
    folders: Sequence[PurePath], files: Sequence[File], patterns: Sequence[str], newest: int = 0
) -> Listing:
    """What of this the picker shows: by name, or only as many of the ``newest`` files. ``patterns`` are in lower case."""
    seen = [folder for folder in folders if not folder.name.startswith(".")]
    wanted = [file for file in files if not file.path.name.startswith(".") and matches(file.path.name, patterns)]
    seen.sort(key=lambda folder: folder.name.casefold())
    wanted.sort(key=lambda file: (-file.modified if newest else 0, file.path.name.casefold()))
    most = newest or MAX_LISTED
    return Listing(seen[:MAX_LISTED], wanted[:most], len(seen) > MAX_LISTED or len(wanted) > most)


def list_folder(path: Path, patterns: Sequence[str] = (), newest: int = 0) -> Listing:
    """Raises OSError when the folder cannot be read."""
    folders: List[PurePath] = []
    files: List[File] = []
    with os.scandir(path) as entries:
        for entry in entries:
            try:
                if entry.is_dir():
                    folders.append(Path(entry.path))
                elif patterns and matches(entry.name, patterns) and entry.is_file():
                    info = entry.stat()
                    files.append(File(Path(entry.path), info.st_size, info.st_mtime))
            except OSError:
                continue
    return arrange(folders, files, patterns, newest)


# ------------------------------------------------------------ suggestions


@dataclass
class SeenFolder:
    """A folder of the search, with the names of what is in it."""

    path: Path
    depth: int
    root: Path  # where the search started
    files: List[str] = field(default_factory=list)
    folders: List[str] = field(default_factory=list)


def walk_folders(
    roots: Sequence[Path], stop: threading.Event, skip: Callable[[SeenFolder], bool], *,
    seconds: float = _SEARCH_SECONDS, most: int = _SEARCH_FOLDERS, depth: int = _SEARCH_DEPTH,
) -> Iterator[SeenFolder]:
    """The folders below the roots, the upper ones first. ``skip`` says where not to go deeper."""
    end, deepest = time.monotonic() + seconds, depth
    known = {os.path.realpath(root) for root in roots}
    queue = [(0, number, root, root) for number, root in enumerate(roots)]
    count = len(queue)
    while queue and count < most and time.monotonic() < end and not stop.is_set():
        level, _number, path, root = heapq.heappop(queue)
        seen = SeenFolder(path, level, root)
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    if entry.name.startswith("."):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        seen.folders.append(entry.name)
                    else:
                        seen.files.append(entry.name)
        except OSError:
            continue
        yield seen
        if level >= deepest or skip(seen):
            continue
        for name in sorted(seen.folders, key=str.casefold):
            child = path / name
            if name.lower() not in _NEVER_SEARCHED and os.path.realpath(child) not in known:
                count += 1
                heapq.heappush(queue, (level + 1, count, child, root))


def suggest_patch_folders(roots: Sequence[Path], stop: threading.Event) -> List[Suggestion]:
    """Folders with archives in them, those with the most first."""
    counts: Dict[Path, int] = {}
    for seen in walk_folders(roots, stop, lambda _seen: False):
        archives = len(first_volumes(seen.files))
        if archives:
            counts[seen.path] = archives
    # A folder of its own for each patch: then the one around them is meant. But not the home folder or a
    # drive, nor Documents or Downloads, where many other things are.
    usual = {"DOCUMENTS": "Documents", "DOWNLOAD": "Downloads", "DESKTOP": "Desktop"}
    shared = {*roots, *(desktop_folder(name, Path.home(), folder) for name, folder in usual.items())}
    for parent in sorted({path.parent for path in counts}, key=lambda path: len(path.parts), reverse=True):
        inside = [path for path in counts if path.parent == parent and path not in shared]
        if parent not in shared and len(inside) + (parent in counts) > 1:
            counts[parent] = counts.get(parent, 0) + sum(counts.pop(path) for path in inside)
    best = sorted(counts.items(), key=lambda item: (-item[1], len(item[0].parts), str(item[0])))
    return [Suggestion(path, count_text(count)) for path, count in best[:_MAX_SUGGESTED]]


def suggest_game_folders(roots: Sequence[Path], known: Sequence[Path], stop: threading.Event) -> List[Suggestion]:
    """Folders with a Windows program in them that are not in Steam yet."""
    in_steam = {os.path.realpath(path) for path in known}
    found: List[Suggestion] = []

    def programs(seen: SeenFolder) -> List[str]:
        return starting_files(seen.path.name, seen.files, seen.folders)

    for seen in walk_folders(roots, stop, lambda folder: folder.depth > 0 and bool(programs(folder))):
        names = programs(seen)
        # Something directly in the home folder, on a drive or in the downloads is no game in a folder of its own.
        if names and seen.depth and os.path.realpath(seen.path) not in in_steam:
            found.append(Suggestion(seen.path, names[0]))
            if len(found) == _MAX_SUGGESTED:
                break
    return found


def count_text(archives: int) -> str:
    return "1 archive" if archives == 1 else f"{archives} archives"


def size_text(size: int) -> str:
    value, unit = float(size), "bytes"
    for bigger in ("KB", "MB", "GB"):
        if value < 1000:
            break
        value, unit = value / 1024, bigger
    return f"{value:.1f} {unit}" if unit == "GB" else f"{value:.0f} {unit}"

