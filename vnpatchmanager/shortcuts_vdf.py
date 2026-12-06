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
- the file is copied to a ``.bak`` before every write, and writes run one at a
  time (``shortcuts_write_lock``).
"""

import fcntl
import os
import shutil
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple

try:
    import vdf
except ImportError:
    vdf = None

from .exceptions import ShortcutsVdfError

__all__ = [
    "OWNED_FIELDS",
    "ShortcutsVdfError",
    "backup_shortcuts_vdf",
    "entry_appid32",
    "find_entry_by_exe",
    "find_same_name_entries",
    "load_shortcuts_vdf",
    "merge_vnpm_entry",
    "next_shortcut_index",
    "normalize_exe",
    "quote_path",
    "renumber_shortcuts",
    "shortcuts_write_lock",
    "write_shortcuts_vdf",
]

# Fields VNPM sets on a shortcut it updates. Everything else (LaunchOptions,
# LastPlayTime, tags, IsHidden, overlay settings, ...) belongs to the user.
OWNED_FIELDS = ("appid", "AppName", "Exe", "StartDir")

BACKUP_KEEP = 5
LOCK_FILE_NAME = "shortcuts-vdf.lock"

_thread_lock = threading.RLock()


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


def entry_appid32(entry: Mapping[str, Any]) -> Optional[int]:
    """The stored ``appid`` as an unsigned 32-bit number, or None."""
    raw = entry.get("appid")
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
        if wanted and normalize_exe(entry.get("Exe")) == wanted:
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
        if entry.get("AppName") == app_name and normalize_exe(entry.get("Exe")) != wanted:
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
    ``defaults``. Keys in ``owned`` are always written.
    """
    if existing is None:
        merged: Dict[str, Any] = dict(defaults)
    else:
        merged = dict(existing)
    merged.update(owned)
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


def backup_shortcuts_vdf(path: Path, *, keep: int = BACKUP_KEEP) -> Optional[Path]:
    """Copy ``path`` to ``<name>.vnpm-<stamp>.bak`` before a write. Keeps the newest ``keep``.

    Returns the backup path, or None when there is nothing to back up.
    Raises OSError when the copy fails, so the caller can skip the write.
    """
    path = Path(path)
    if not path.is_file():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = path.with_name(f"{path.name}.vnpm-{stamp}.bak")
    shutil.copy2(path, backup)
    olds = sorted(path.parent.glob(f"{path.name}.vnpm-*.bak"))
    for old in olds[:-keep] if keep > 0 else []:
        try:
            old.unlink()
        except OSError:
            pass
    return backup


def _lock_dir() -> Path:
    from .luna import vnpm_share_dir

    return vnpm_share_dir()


@contextmanager
def shortcuts_write_lock(lock_dir: Optional[Path] = None) -> Iterator[None]:
    """One shortcuts.vdf read-modify-write at a time, across threads and VNPM processes."""
    with _thread_lock:
        directory = Path(lock_dir) if lock_dir is not None else _lock_dir()
        try:
            directory.mkdir(parents=True, exist_ok=True)
            fd: Optional[int] = os.open(directory / LOCK_FILE_NAME, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError:
            fd = None  # no share dir: the thread lock still serialises this process
        try:
            if fd is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            if fd is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)


def load_shortcuts_vdf(path: Path) -> dict:
    """Load a binary shortcuts file.

    A missing path or an empty file returns ``{"shortcuts": {}}``.
    Non-empty bytes that cannot be parsed raise ``ShortcutsVdfError``.
    A parsed value that is not a dict, or whose ``shortcuts`` value is not a dict,
    raises ``ShortcutsVdfError``. Other top-level keys are preserved. A dict with
    no ``shortcuts`` key is returned with that key set to ``{}``.
    """
    path = Path(path)
    if vdf is None:
        raise ShortcutsVdfError("vdf module not available")
    if not path.exists():
        return {"shortcuts": {}}

    payload = path.read_bytes()
    if not payload:
        return {"shortcuts": {}}

    try:
        parsed = vdf.binary_loads(payload)
    except Exception as exc:
        raise ShortcutsVdfError(f"Failed to parse {path}: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ShortcutsVdfError(f"shortcuts.vdf at {path} is not a dictionary")

    shortcuts = parsed.get("shortcuts")
    if shortcuts is None and "shortcuts" not in parsed:
        parsed = dict(parsed)
        parsed["shortcuts"] = {}
        return parsed
    if not isinstance(shortcuts, dict):
        raise ShortcutsVdfError(f"shortcuts.vdf at {path} has a non-dict 'shortcuts' value")
    return parsed


def write_shortcuts_vdf(path: Path, data: dict) -> None:
    """Replace ``path`` with a binary dump of ``data`` via a same-directory temp file."""
    if vdf is None:
        raise ShortcutsVdfError("vdf module not available")

    path = Path(path)
    payload = vdf.binary_dumps(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".vnpm-partial")
    try:
        with open(partial, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(partial, path)
    finally:
        if partial.exists():
            try:
                partial.unlink()
            except OSError:
                pass
