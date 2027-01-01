"""Load and atomically replace Steam's binary shortcuts.vdf.

Also holds the rules Furokuya follows when it edits a shortcut (shared by the
window, Furokuya in the background and ``scripts/add_to_steam.py``):

- a shortcut is Furokuya's only when its ``Exe`` is the executable Furokuya registers.
  One that only has the same name, or the same app id, is someone else's;
- an update changes only the fields Furokuya owns (``OWNED_FIELDS``) and keeps the
  user's launch options, play time, tags and other settings;
- the stored ``appid`` names the shortcut's Proton prefix, art and per-game
  settings, and Steam picks a random one for shortcuts added in its own
  window. The stored one always counts; one is computed from ``Exe`` and name
  only for an entry without it (``shortcut_appid``);
- a new entry gets index ``max + 1`` so gaps in the numbering never overwrite
  another entry;
- entries that are not dictionaries are kept as they are and never matched;
- Steam ignores the case of key names, and files with ``appname`` or ``exe``
  exist. The file's own spelling is read and kept (``own_key``, ``field``),
  never joined by a second spelling;
- ``edit_shortcuts`` makes every change: one at a time, with a backup, and
  never while Steam runs (``steam_files.edit_steam_file``).
"""

import os
import struct
import zlib
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Set, Tuple

try:
    import vdf
except ImportError:
    vdf = None

from .exceptions import ShortcutsVdfError
from .safe_write import atomic_write_bytes
from .steam_files import SteamEdit, edit_steam_file, lossy_file_error, steam_write_lock

__all__ = [
    "OWNED_FIELDS",
    "ShortcutRef",
    "FUROKUYA_TAG",
    "ShortcutsVdfError",
    "appids_in_use",
    "calculate_shortcut_appid",
    "computed_appid",
    "edit_shortcuts",
    "entry_appid32",
    "field",
    "has_furokuya_tag",
    "find_conflicting_entries",
    "find_entries_by_appid",
    "find_entry_by_exe",
    "find_same_name_entries",
    "load_shortcuts_vdf",
    "merge_furokuya_entry",
    "next_shortcut_index",
    "normalize_exe",
    "own_key",
    "quote_path",
    "renumber_shortcuts",
    "shortcut_appid",
    "shortcut_ref",
    "shortcuts_key",
    "shortcuts_write_lock",
    "signed_appid",
    "stored_appid",
    "write_shortcuts_vdf",
]

# Fields Furokuya sets on a shortcut it updates. Everything else (LaunchOptions,
# LastPlayTime, tags, IsHidden, overlay settings, ...) belongs to the user.
OWNED_FIELDS = ("appid", "AppName", "Exe", "StartDir")

# One of the tags of every shortcut Furokuya makes, so the library finds the games it added.
FUROKUYA_TAG = "Furokuya"

# The lock covers localconfig.vdf too; this name is what the shortcut writers use.
shortcuts_write_lock = steam_write_lock


def own_key(mapping: Mapping[str, Any], name: str) -> Optional[str]:
    """How ``mapping`` itself spells the key ``name``, or None when it does not have it.

    With two spellings (older versions could add one) it is the first, as in Steam.
    """
    return next((key for key in mapping if str(key).lower() == name.lower()), None)


def field(entry: Mapping[str, Any], name: str, default: Any = None) -> Any:
    """The value of a shortcut's field, whatever the case of its name."""
    key = own_key(entry, name)
    return default if key is None else entry[key]


def has_furokuya_tag(entry: Mapping[str, Any]) -> bool:
    """True for a shortcut Furokuya made, as long as its tags are still there."""
    tags = field(entry, "tags")
    return isinstance(tags, dict) and FUROKUYA_TAG in tags.values()


def shortcuts_key(data: Mapping[str, Any]) -> str:
    """The name of the section with the shortcuts in a parsed file."""
    return own_key(data, "shortcuts") or "shortcuts"


def quote_path(value: str) -> str:
    text = str(value)
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        return text
    return f'"{text}"'


def normalize_exe(value: Any) -> str:
    """The executable path of a shortcut ``Exe`` value, without quotes."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
    return text


def same_exe(a: Any, b: Any) -> bool:
    """True when two ``Exe`` values name the same file, following symlinks."""
    left, right = normalize_exe(a), normalize_exe(b)
    if not left or not right:
        return False
    if left == right:
        return True
    try:
        return os.path.realpath(left) == os.path.realpath(right)
    except (OSError, ValueError):
        return False


def entry_appid32(entry: Mapping[str, Any]) -> Optional[int]:
    """The stored ``appid`` as an unsigned 32-bit number, or None."""
    raw = field(entry, "appid")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw & 0xFFFFFFFF
    if isinstance(raw, str) and raw.lstrip("-").isdigit():
        return int(raw) & 0xFFFFFFFF
    return None


def calculate_shortcut_appid(exe_path: str, app_name: str) -> Tuple[int, int]:
    """
    Calculates Steam's 64-bit and 32-bit AppID hashes for non-Steam shortcuts.
    Algorithm: CRC32(quoted_exe + app_name) with high bit set.
    """
    formatted_exe = f'"{exe_path}"' if not (str(exe_path).startswith('"') and str(exe_path).endswith('"')) else str(exe_path)
    combined = f"{formatted_exe}{app_name}".encode("utf-8")
    crc = zlib.crc32(combined) | 0x80000000
    appid_32 = crc & 0xFFFFFFFF
    return signed_appid(appid_32), appid_32


def signed_appid(appid_32: int) -> int:
    """``appid_32`` as the signed number shortcuts.vdf stores."""
    return struct.unpack("i", struct.pack("I", appid_32 & 0xFFFFFFFF))[0]


def stored_appid(entry: Mapping[str, Any]) -> Optional[int]:
    """The id Steam uses for this shortcut, or None when none is stored (missing or 0)."""
    return entry_appid32(entry) or None


def computed_appid(entry: Mapping[str, Any]) -> Optional[int]:
    """The id made from the entry's ``Exe`` and name, or None when one of them is missing."""
    exe, name = normalize_exe(field(entry, "Exe")), field(entry, "AppName")
    if not exe or not isinstance(name, str):
        return None
    return calculate_shortcut_appid(exe, name)[1]


def shortcut_appid(entry: Mapping[str, Any]) -> Optional[int]:
    """The app id of a shortcut: the stored one, else the computed one."""
    return stored_appid(entry) or computed_appid(entry)


class ShortcutRef(NamedTuple):
    """Which shortcut the user was shown: its executable and its stored id."""

    exe: str
    appid_32: Optional[int]


def shortcut_ref(entry: Mapping[str, Any]) -> ShortcutRef:
    return ShortcutRef(normalize_exe(field(entry, "Exe")), stored_appid(entry))


def _index_sort_key(key: Any) -> Tuple[int, int, str]:
    text = str(key)
    return (0, int(text), "") if text.isdigit() else (1, 0, text)


def _entries(shortcuts: Mapping[str, Any]) -> List[Tuple[str, Mapping[str, Any]]]:
    """``(index, entry)`` of every readable entry, in the order Steam numbers them."""
    ordered = ((str(idx), shortcuts[idx]) for idx in sorted(shortcuts, key=_index_sort_key))
    return [(idx, entry) for idx, entry in ordered if isinstance(entry, dict)]


def appids_in_use(shortcuts: Mapping[str, Any]) -> Set[int]:
    """The app id of every shortcut."""
    return {appid for _idx, entry in _entries(shortcuts) if (appid := shortcut_appid(entry)) is not None}


def find_entries_by_appid(shortcuts: Mapping[str, Any], appid_32: int, *, old_ids: bool = True) -> List[str]:
    """Indexes of the entries with this app id; more than one only when they share it.

    A stored id wins over a computed one, which counts for entries without a
    stored id. ``old_ids`` adds a last try: older Furokuya versions listed every
    shortcut under its computed id, and changes they queued still name that.
    """
    entries = _entries(shortcuts)
    found = [idx for idx, entry in entries if stored_appid(entry) == appid_32]
    if not found:
        found = [idx for idx, entry in entries if shortcut_appid(entry) == appid_32]
    if not found and old_ids:
        found = [idx for idx, entry in entries if computed_appid(entry) == appid_32]
    return found


def find_entry_by_exe(shortcuts: Mapping[str, Any], exe_path: str, app_name: str = "") -> Optional[str]:
    """Index of the entry that starts ``exe_path``.

    The same path comes before one that only leads to the same file through a
    symlink. Among equals, the one named ``app_name`` wins, then the first.
    """
    wanted = normalize_exe(exe_path)
    starting = [(idx, entry) for idx, entry in _entries(shortcuts) if same_exe(field(entry, "Exe"), wanted)]
    exact = [(idx, entry) for idx, entry in starting if normalize_exe(field(entry, "Exe")) == wanted]
    found = exact or starting
    named = [idx for idx, entry in found if field(entry, "AppName") == app_name]
    return named[0] if named else found[0][0] if found else None


def find_same_name_entries(
    shortcuts: Mapping[str, Any],
    app_name: str,
    exe_path: str,
) -> List[str]:
    """Indexes of entries named ``app_name`` that point at a different executable."""
    wanted = normalize_exe(exe_path)
    found = []
    for idx in sorted(shortcuts, key=_index_sort_key):
        entry = shortcuts[idx]
        if not isinstance(entry, dict):
            continue
        if field(entry, "AppName") == app_name and not same_exe(field(entry, "Exe"), wanted):
            found.append(str(idx))
    return found


def find_conflicting_entries(shortcuts: Mapping[str, Any], app_name: str, exe_path: str, appid_32: int) -> List[str]:
    """Indexes of other shortcuts a new one for ``exe_path`` would clash with, the first one first.

    First the one that has the new shortcut's id already (its executable was
    changed in Steam), then the ones with its name. All of them start
    something else, so the user has to agree before one is replaced.
    """
    same_id = [
        idx for idx, entry in _entries(shortcuts)
        if stored_appid(entry) == appid_32 and not same_exe(field(entry, "Exe"), exe_path)
    ]
    same_name = find_same_name_entries(shortcuts, app_name, exe_path)
    return same_id + [idx for idx in same_name if idx not in same_id]


def next_shortcut_index(shortcuts: Mapping[str, Any]) -> str:
    numeric = [int(key) for key in shortcuts if str(key).isdigit()]
    return str(max(numeric) + 1 if numeric else 0)


def merge_furokuya_entry(
    existing: Optional[Mapping[str, Any]],
    owned: Mapping[str, Any],
    defaults: Mapping[str, Any],
) -> Dict[str, Any]:
    """A shortcut entry with Furokuya's fields set.

    ``existing`` keeps every field Furokuya does not own. A new entry starts from
    ``defaults``. Keys in ``owned`` are always written, under the name the
    entry already uses for them.
    """
    if existing is None:
        merged: Dict[str, Any] = dict(defaults)
    else:
        merged = dict(existing)
    for name, value in owned.items():
        merged[own_key(merged, name) or name] = value
    return merged


def renumber_shortcuts(shortcuts: Mapping[str, Any], drop: List[str]) -> Dict[str, Any]:
    """The remaining entries in their old order, numbered from 0. Bad entries are kept."""
    dropped = {str(key) for key in drop}
    result: Dict[str, Any] = {}
    for idx in sorted(shortcuts, key=_index_sort_key):
        if str(idx) in dropped:
            continue
        result[str(len(result))] = shortcuts[idx]
    return result


def _parse_binary(payload: bytes) -> Any:
    if vdf is None:
        raise ShortcutsVdfError("vdf module not available")
    return vdf.binary_loads(payload)


def parse_shortcuts(payload: Optional[bytes], path: Path) -> Dict[str, Any]:
    """The content of a binary shortcuts file. ``path`` is only named in errors.

    No file and an empty file give ``{"shortcuts": {}}``.
    Non-empty bytes that cannot be parsed raise ``ShortcutsVdfError``.
    A parsed value that is not a dict, or whose ``shortcuts`` value is not a dict,
    raises ``ShortcutsVdfError``. Other top-level keys are preserved. A dict with
    no ``shortcuts`` key in any spelling is returned with that key set to ``{}``.
    """
    if not payload:
        return {"shortcuts": {}}

    try:
        parsed = _parse_binary(payload)
    except Exception as exc:
        raise ShortcutsVdfError(f"Failed to parse {path}: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ShortcutsVdfError(f"shortcuts.vdf at {path} is not a dictionary")

    key = shortcuts_key(parsed)
    if key not in parsed:
        return {**parsed, key: {}}
    if not isinstance(parsed[key], dict):
        raise ShortcutsVdfError(f"shortcuts.vdf at {path} has a non-dict 'shortcuts' value")
    return parsed


def load_shortcuts_vdf(path: Path) -> Dict[str, Any]:
    """Read a binary shortcuts file (see ``parse_shortcuts``). A missing file counts as empty."""
    path = Path(path)
    return parse_shortcuts(path.read_bytes() if path.exists() else None, path)


def _dump_shortcuts(data: Mapping[str, Any]) -> bytes:
    if vdf is None:
        raise ShortcutsVdfError("vdf module not available")
    return vdf.binary_dumps(data)


def edit_shortcuts(
    path: Path,
    change: Callable[[Dict[str, Any]], bool],
    *,
    steam_root: Optional[Path] = None,
) -> SteamEdit:
    """Change ``shortcuts.vdf`` through ``steam_files.edit_steam_file``.

    ``change`` edits the parsed file in place and returns False to write
    nothing. It can run more than once, each time on a fresh copy. Raises
    ShortcutsVdfError for a file that cannot be parsed, and SteamFileError for
    one that would lose something else when it is written back.
    """
    path = Path(path)

    def _change(payload: Optional[bytes]) -> Optional[bytes]:
        data = parse_shortcuts(payload, path)
        if not change(data):
            return None
        if payload and _dump_shortcuts(_parse_binary(payload)) != payload:
            raise lossy_file_error(path)
        return _dump_shortcuts(data)

    return edit_steam_file(path, _change, steam_root=steam_root)


def write_shortcuts_vdf(path: Path, data: dict) -> None:
    """Replace ``path`` with a binary dump of ``data``, with no check or backup. Use ``edit_shortcuts`` for Steam's file."""
    atomic_write_bytes(Path(path), _dump_shortcuts(data))
