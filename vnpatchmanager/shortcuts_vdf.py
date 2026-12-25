"""Load and atomically replace Steam's binary shortcuts.vdf.

Also holds the rules VNPM follows when it edits a shortcut (shared by the
window, the daemon and ``scripts/add_to_steam.py``):

- a shortcut is VNPM's only when its ``Exe`` is exactly the executable VNPM
  registers (or its ``appid`` is the one computed from that ``Exe``); a
  shortcut that only has the same name is someone else's;
- an update changes only the fields VNPM owns (``OWNED_FIELDS``) and keeps the
  user's launch options, play time, tags and other settings;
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
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

try:
    import vdf
except ImportError:
    vdf = None

from .exceptions import ShortcutsVdfError
from .safe_write import atomic_write_bytes
from .steam_files import SteamEdit, edit_steam_file, lossy_file_error, steam_write_lock

__all__ = [
    "OWNED_FIELDS",
    "ShortcutsVdfError",
    "edit_shortcuts",
    "entry_appid32",
    "field",
    "find_entry_by_exe",
    "find_same_name_entries",
    "load_shortcuts_vdf",
    "merge_vnpm_entry",
    "next_shortcut_index",
    "normalize_exe",
    "own_key",
    "quote_path",
    "renumber_shortcuts",
    "shortcuts_key",
    "shortcuts_write_lock",
    "write_shortcuts_vdf",
]

# Fields VNPM sets on a shortcut it updates. Everything else (LaunchOptions,
# LastPlayTime, tags, IsHidden, overlay settings, ...) belongs to the user.
OWNED_FIELDS = ("appid", "AppName", "Exe", "StartDir")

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


def _index_sort_key(key: Any) -> Tuple[int, int, str]:
    text = str(key)
    return (0, int(text), "") if text.isdigit() else (1, 0, text)


def find_entry_by_exe(
    shortcuts: Mapping[str, Any],
    exe_path: str,
    appid_32: Optional[int] = None,
) -> Optional[str]:
    """Index of the entry whose ``Exe`` is exactly ``exe_path`` (or whose appid is ``appid_32``)."""
    wanted = normalize_exe(exe_path)
    for idx in sorted(shortcuts, key=_index_sort_key):
        entry = shortcuts[idx]
        if not isinstance(entry, dict):
            continue
        if wanted and same_exe(field(entry, "Exe"), wanted):
            return str(idx)
        if appid_32 is not None and entry_appid32(entry) == appid_32:
            return str(idx)
    return None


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


def next_shortcut_index(shortcuts: Mapping[str, Any]) -> str:
    numeric = [int(key) for key in shortcuts if str(key).isdigit()]
    return str(max(numeric) + 1 if numeric else 0)


def merge_vnpm_entry(
    existing: Optional[Mapping[str, Any]],
    owned: Mapping[str, Any],
    defaults: Mapping[str, Any],
) -> Dict[str, Any]:
    """A shortcut entry with VNPM's fields set.

    ``existing`` keeps every field VNPM does not own. A new entry starts from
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
