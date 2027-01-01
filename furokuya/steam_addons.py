"""Which Steam apps are add-ons (DLC), and of which game.

Steam lists an add-on among the user's apps, but it has no folder: its files are in
the folder of its game. Two places say so, and both are read without the network:

- Steam's app database in ``appcache``. It is one file, ``appinfo.vdf``, and since the
  format of November 2026 a folder of 256 files. Its layout is described in
  https://github.com/ValveResourceFormat/SteamAppInfo.
- The manifest of an installed game, for the add-ons that are installed with it.

The database also says which file Steam starts a game with (``starting_programs``).
"""

import logging
import mmap
import re
import struct
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, NamedTuple, Optional, Set, Tuple, TypeVar

logger = logging.getLogger(__name__)

_WITHOUT_BINARY_HASH = 0x07564427
_WITH_BINARY_HASH = 0x07564428
_WITH_STRING_TABLE = 0x07564429
_SHARDED = 0x0756442A
_TYPE_DLC = 32  # the flag in the index of a shard

# The types of the ways to start an app that are the game itself: "", "none", "default", "option1"
_USUAL = re.compile(r"(?:none|default|option\d+)?")

T = TypeVar("T")


class Addon(NamedTuple):
    """An add-on: the app id of its game, and its own name, or "" when that is not known."""

    game: str
    name: str


# What was read from each file, with the state the file had then. None for an app that is no add-on.
_known: Dict[str, Tuple[Tuple[int, int], Dict[int, Optional[Addon]]]] = {}
_known_lock = threading.Lock()


def _c_string(data: Any, at: int) -> Tuple[str, int]:
    end = data.find(b"\0", at)
    if end < 0:
        raise ValueError("a text without an end")
    return bytes(data[at:end]).decode("utf-8", "replace"), end + 1


def _fields(data: bytes, names: Optional[List[str]]) -> Dict[str, Any]:
    """A binary VDF as nested dicts with lower-case keys. ``names`` is the string table, when the keys are in one."""
    root: Dict[str, Any] = {}
    open_maps = [root]
    at = 0
    while at < len(data):
        kind = data[at]
        at += 1
        if kind == 0x08:
            open_maps.pop()
            if not open_maps:
                break
            continue
        if names is None:
            key, at = _c_string(data, at)
        else:
            key = names[struct.unpack_from("<I", data, at)[0]]
            at += 4
        value: Any
        if kind == 0x00:
            value = {}
            open_maps.append(value)
            open_maps[-2][key.lower()] = value
            continue
        if kind == 0x01:
            value, at = _c_string(data, at)
        elif kind == 0x02:
            value = struct.unpack_from("<i", data, at)[0]
            at += 4
        elif kind in (0x03, 0x04, 0x06):  # a float, a pointer, a colour
            value, at = None, at + 4
        elif kind in (0x07, 0x0A):
            value, at = None, at + 8
        else:
            raise ValueError(f"an unknown kind of value: {kind}")
        open_maps[-1][key.lower()] = value
    return root


def _addon_in(data: bytes, names: Optional[List[str]]) -> Optional[Addon]:
    """The add-on this record describes, or None when it is something else."""
    info = _fields(data, names)
    common = info.get("appinfo", info).get("common")
    if not isinstance(common, dict) or str(common.get("type") or "").lower() != "dlc":
        return None
    game = str(common.get("parent") or "")
    return Addon(game, str(common.get("name") or "")) if game.isdecimal() and game != "0" else None


def _table(data: Any, at: int, count: int) -> List[str]:
    names = []
    for _ in range(count):
        name, at = _c_string(data, at)
        names.append(name)
    return names


def _read_whole(
    data: Any, magic: int, wanted: Set[int], read: Callable[[bytes, Optional[List[str]]], Optional[T]]
) -> Dict[int, Optional[T]]:
    """What ``read`` makes of the wanted apps in ``appinfo.vdf``."""
    found: Dict[int, Optional[T]] = {}
    names: Optional[List[str]] = None
    at = 8
    if magic == _WITH_STRING_TABLE:
        table = struct.unpack_from("<q", data, at)[0]
        names = _table(data, table + 4, struct.unpack_from("<I", data, table)[0])
        at += 8
    # State, time, token, hash of the text and change number; then the hash of the data.
    skipped = 40 + (0 if magic == _WITHOUT_BINARY_HASH else 20)
    while len(found) < len(wanted):
        app_id = struct.unpack_from("<I", data, at)[0]
        if app_id == 0:
            break
        size = struct.unpack_from("<I", data, at + 4)[0]
        start = at + 8
        at = start + size
        if app_id in wanted:
            found[app_id] = read(bytes(data[start + skipped:at]), names)
    return found


def _read_shard(
    data: Any, wanted: Set[int], read: Callable[[bytes, Optional[List[str]]], Optional[T]], only: Optional[int] = None
) -> Dict[int, Optional[T]]:
    """The same for one file of the folder. Its index says what kind each app is, so that others than ``only`` are not read."""
    found: Dict[int, Optional[T]] = {}
    _magic, _universe, _shard, _shards, apps, index_size, strings, table_size = struct.unpack_from("<8I", data, 0)
    at = 44
    table = at + index_size
    names: Optional[List[str]] = None
    for _ in range(apps):
        app_id, offset, size, rest = struct.unpack_from("<4I", data, at)
        # After change number, time, token, state and hash come the type and the game.
        kind, _game = struct.unpack_from("<2I", data, at + 16 + 37)
        at += 16 + rest
        if app_id not in wanted:
            continue
        found[app_id] = None
        if only is None or kind == only:
            if names is None:
                names = _table(data, table, strings)
            start = table + table_size + offset
            found[app_id] = read(bytes(data[start + 20:start + size]), names)
    return found


def _shard_of(app_id: int) -> int:
    value = app_id
    value ^= value >> 16
    value = value * 0x85EBCA6B & 0xFFFFFFFF
    value ^= value >> 13
    value = value * 0xC2B2AE35 & 0xFFFFFFFF
    return (value ^ value >> 16) & 0xFF


def _read(
    path: Path, wanted: Set[int], read: Callable[[bytes, Optional[List[str]]], Optional[T]], only: Optional[int] = None
) -> Dict[int, Optional[T]]:
    with open(path, "rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        magic = struct.unpack_from("<I", data, 0)[0]
        if magic == _SHARDED:
            return _read_shard(data, wanted, read, only)
        if magic in (_WITHOUT_BINARY_HASH, _WITH_BINARY_HASH, _WITH_STRING_TABLE):
            return _read_whole(data, magic, wanted, read)
        logger.warning("%s has a format Furokuya does not know: %#x", path, magic)
        return {}


def _look_up(path: Path, wanted: Set[int]) -> Dict[int, Optional[Addon]]:
    """What the file says about the wanted apps. Empty when it is missing or cannot be read."""
    try:
        info = path.stat()
    except OSError:
        return {}
    state = (info.st_mtime_ns, info.st_size)
    with _known_lock:
        stored = _known.get(str(path))
        known = dict(stored[1]) if stored is not None and stored[0] == state else {}
    missing = wanted - known.keys()
    if missing:
        found: Dict[int, Optional[Addon]] = {}
        try:
            found = _read(path, missing, _addon_in, _TYPE_DLC)
        except (OSError, ValueError, IndexError, struct.error) as exc:
            # Steam may be writing it. The add-ons are games of their own in the list then, as they were before.
            logger.warning("Could not read which apps are add-ons from %s: %s", path, exc)
            return known
        known.update(dict.fromkeys(missing))
        known.update(found)
        with _known_lock:
            _known[str(path)] = (state, known)
    return known


def _file_of(steam_root: Path, app_id: int) -> Path:
    cache = steam_root / "appcache"
    whole = cache / "appinfo.vdf"
    if whole.exists():  # Steam deletes it when it has written the folder
        return whole
    return cache / "appinfo" / f"appinfo_{_shard_of(app_id):02x}.vdf"


def starting_programs(steam_root: Path, app_id: str, windows: bool) -> List[str]:
    """The names of the files Steam can start this game of its own with, the usual one first. Empty when that is not known.

    ``windows`` is for a game that runs with Proton. Without it the files for Linux count, if there are any.
    """
    def entries(data: bytes, names: Optional[List[str]]) -> List[Dict[str, Any]]:
        info = _fields(data, names)
        config = info.get("appinfo", info).get("config")
        launch = config.get("launch") if isinstance(config, dict) else None
        return [entry for entry in launch.values() if isinstance(entry, dict)] if isinstance(launch, dict) else []

    def files(system: str) -> List[str]:
        found = []
        for entry in known:
            more = entry.get("config")
            more = more if isinstance(more, dict) else {}
            systems = str(more.get("oslist") or "windows").lower()
            # A beta has files of its own, and the other types are tools such as an editor or the settings.
            if system in systems and not more.get("betakey") and _USUAL.fullmatch(str(entry.get("type") or "").lower()):
                found.append((entry.get("type") != "default", str(entry.get("executable") or "").replace("\\", "/").rsplit("/", 1)[-1]))
        return list(dict.fromkeys(name for _later, name in sorted(found, key=lambda each: each[0]) if name))

    ids = _steam_ids([app_id])
    if not ids:
        return []
    try:
        known = _read(_file_of(steam_root, int(app_id)), ids, entries).get(int(app_id)) or []
    except (OSError, ValueError, IndexError, struct.error) as exc:
        logger.warning("Could not read how Steam starts %s: %s", app_id, exc)
        return []
    return ([] if windows else files("linux")) or files("windows")


def find_addons(steam_root: Any, games: Mapping[str, Mapping[str, Any]]) -> Dict[str, Addon]:
    """The add-ons among ``games``, the records of ``SteamScanner``, by their app id."""
    installed_with = {
        str(addon): str(app_id) for app_id, game in games.items() for addon in game.get("installed_addons") or ()
    }
    addons = {addon: Addon(game, "") for addon, game in installed_with.items()}
    ids = _steam_ids([*games, *addons])
    if not isinstance(steam_root, (str, Path)) or not ids:
        return addons
    by_file: Dict[Path, Set[int]] = {}
    for app_id in ids:
        by_file.setdefault(_file_of(Path(steam_root), app_id), set()).add(app_id)
    for path, wanted in by_file.items():
        known = _look_up(path, wanted)
        for app_id in wanted:
            if (addon := known.get(app_id)) is not None:
                addons[str(app_id)] = addon
    return addons


def _steam_ids(app_ids: Iterable[Any]) -> Set[int]:
    """Steam's own ids. Non-Steam shortcuts have larger ones."""
    texts = map(str, app_ids)
    return {int(text) for text in texts if text.isascii() and text.isdecimal() and 0 < int(text) < 2 ** 31}
