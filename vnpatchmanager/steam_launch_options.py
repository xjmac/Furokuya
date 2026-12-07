"""Edit Steam LaunchOptions on games and shortcuts that already exist.

This module never registers a Steam game or creates a shortcut. Writes are
atomic (a unique temp file per writer). A timestamped backup is taken of any
file that is about to be replaced, and only the newest ``BACKUP_KEEP`` stay. A
file that will not parse is left unchanged and gets no backup. Edits go to the
profiles of the one Steam root ``steam_paths`` resolves; clearing the wrapper
covers every Steam tree.
"""

from __future__ import annotations

import logging
import re
import threading
from io import StringIO
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

try:
    import vdf
except ImportError:
    vdf = None

from . import steam_guard, steam_paths
from .exceptions import LunaError, ShortcutsVdfError
from .safe_write import atomic_write_text, bounded_backup
from .shortcuts_vdf import load_shortcuts_vdf, write_shortcuts_vdf

logger = logging.getLogger(__name__)

_WRAPPER_COMMAND = "%command%"

# localconfig.vdf can be several MB; keep only this many backups per file.
BACKUP_KEEP = 5


def find_steam_userdata_dirs(steam_root: Optional[Path] = None, *, all_roots: bool = False) -> List[Path]:
    """Steam profile folders of ``steam_root`` (or of the one resolved Steam root).

    ``all_roots`` also takes every other native or Flatpak tree; only the
    clear step uses it, so no copy of the wrapper is missed.
    """
    return steam_paths.userdata_dirs(steam_root, all_roots=all_roots)


def resolve_userdata_dirs(
    steam_root: Optional[Path] = None,
    userdata_dirs: Optional[Sequence[Path]] = None,
    *,
    all_roots: bool = False,
) -> List[Path]:
    if userdata_dirs is not None:
        return [Path(path) for path in userdata_dirs]
    return find_steam_userdata_dirs(steam_root, all_roots=all_roots)


def wrapper_token(wrapper_path: Path) -> str:
    return f'"{wrapper_path}"'


def launch_options_have_wrapper(text: str, wrapper_path: Path) -> bool:
    return str(wrapper_path) in (text or "")


def insert_wrapper(text: str, wrapper_path: Path) -> str:
    """Put the VNPM wrapper immediately before ``%command%``, keeping other tokens."""
    token = wrapper_token(wrapper_path)
    raw = (text or "").strip()
    if str(wrapper_path) in raw:
        return raw
    if _WRAPPER_COMMAND in raw:
        return raw.replace(_WRAPPER_COMMAND, f"{token} {_WRAPPER_COMMAND}", 1)
    if not raw:
        return f"{token} {_WRAPPER_COMMAND}"
    # Options without %command% are arguments for the game. Steam only runs the
    # wrapper when %command% is present, so keep the arguments after it.
    return f"{token} {_WRAPPER_COMMAND} {raw}"


def strip_wrapper(text: str, wrapper_path: Path) -> str:
    """Remove only the VNPM wrapper path. Other launch-option text stays."""
    raw = text or ""
    token = str(wrapper_path)
    patterns = [
        rf'"{re.escape(token)}"',
        rf"'{re.escape(token)}'",
        re.escape(token),
    ]
    result = raw
    for pattern in patterns:
        # Drop the token and the spaces after it. The user's own text keeps its spacing.
        result = re.sub(rf"{pattern}[ \t]*", "", result)
    result = result.strip()
    if result in ("", _WRAPPER_COMMAND):
        return ""
    return result


def backup_steam_file(path: Path, *, keep: int = BACKUP_KEEP) -> Path:
    """Copy ``path`` to a timestamped sibling ``*.vnpm-<stamp>.bak``; only the newest ``keep`` stay."""
    backup = bounded_backup(Path(path), keep=keep)
    if backup is None:
        raise FileNotFoundError(f"{path} is not a file")
    return backup


def _atomic_write_text(path: Path, text: str) -> None:
    """Replace ``path`` through a unique temp file, keeping the file's mode."""
    atomic_write_text(Path(path), text)


def _parse_localconfig(raw: bytes) -> Dict[str, Any]:
    if vdf is None:
        raise LunaError("vdf module not available")
    try:
        parsed = vdf.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise LunaError(f"Failed to parse localconfig.vdf: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LunaError("localconfig.vdf is not a dictionary")
    store = parsed.get("UserLocalConfigStore")
    if not isinstance(store, dict):
        raise LunaError("localconfig.vdf is missing UserLocalConfigStore")
    return parsed


def _dump_localconfig(data: Dict[str, Any]) -> str:
    if vdf is None:
        raise LunaError("vdf module not available")
    buffer = StringIO()
    vdf.dump(data, buffer, pretty=True)
    return buffer.getvalue()


def _steam_apps(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    store = data.get("UserLocalConfigStore")
    if not isinstance(store, dict):
        return None
    software = store.get("Software")
    if not isinstance(software, dict):
        return None
    valve = software.get("Valve")
    if not isinstance(valve, dict):
        return None
    steam = valve.get("Steam")
    if not isinstance(steam, dict):
        return None
    apps = steam.get("apps")
    if apps is None:
        apps = steam.get("Apps")
    if not isinstance(apps, dict):
        return None
    return apps


def _app_entry(apps: Dict[Any, Any], app_id: str) -> Optional[Dict[str, Any]]:
    if app_id in apps and isinstance(apps[app_id], dict):
        return apps[app_id]
    if app_id.isdigit():
        as_int = int(app_id)
        if as_int in apps and isinstance(apps[as_int], dict):
            return apps[as_int]
    return None


def _shortcut_id_strings(entry: Dict[str, Any]) -> List[str]:
    raw = entry.get("appid", entry.get("AppID"))
    ids: List[str] = []
    if raw is None:
        return ids
    ids.append(str(raw))
    try:
        number = int(raw)
    except (TypeError, ValueError):
        return ids
    ids.append(str(number))
    if number < 0:
        ids.append(str(number + 0x100000000))
    elif number > 0x7FFFFFFF:
        ids.append(str(number - 0x100000000))
    return ids


def _find_shortcut(shortcuts: Dict[str, Any], app_id: str) -> Optional[Dict[str, Any]]:
    wanted = {str(app_id)}
    if str(app_id).isdigit():
        number = int(app_id)
        wanted.add(str(number))
        if number > 0x7FFFFFFF:
            wanted.add(str(number - 0x100000000))
        if number < 0:
            wanted.add(str(number + 0x100000000))
    for entry in shortcuts.values():
        if not isinstance(entry, dict):
            continue
        if wanted.intersection(_shortcut_id_strings(entry)):
            return entry
    return None


def _rewrite_options(current: str, enabled: bool, wrapper_path: Path) -> str:
    if enabled:
        return insert_wrapper(current, wrapper_path)
    return strip_wrapper(current, wrapper_path)


def _apply_localconfig(
    path: Path,
    app_id: str,
    enabled: bool,
    wrapper_path: Path,
) -> Tuple[bool, Optional[Path], Optional[str]]:
    """Return (changed, backup_path, error). A parse error leaves the file alone (no backup either)."""
    original = path.read_bytes()
    try:
        data = _parse_localconfig(original)
    except LunaError as exc:
        return False, None, str(exc)
    apps = _steam_apps(data)
    entry = _app_entry(apps, app_id) if apps is not None else None
    if entry is None:
        return False, None, None
    current = str(entry.get("LaunchOptions") or "")
    updated = _rewrite_options(current, enabled, wrapper_path)
    if updated == current:
        return False, None, None
    backup = backup_steam_file(path)
    entry["LaunchOptions"] = updated
    try:
        _atomic_write_text(path, _dump_localconfig(data))
    except Exception as exc:
        logger.error("Failed to write %s: %s", path, exc)
        return False, backup, f"Failed to write localconfig.vdf: {exc}"
    return True, backup, None


def _apply_shortcuts(
    path: Path,
    app_id: str,
    enabled: bool,
    wrapper_path: Path,
) -> Tuple[bool, Optional[Path], Optional[str]]:
    try:
        data = load_shortcuts_vdf(path)
    except ShortcutsVdfError as exc:
        return False, None, str(exc)
    shortcuts = data.get("shortcuts")
    if not isinstance(shortcuts, dict):
        return False, None, None
    entry = _find_shortcut(shortcuts, app_id)
    if entry is None:
        return False, None, None
    current = str(entry.get("LaunchOptions") or "")
    updated = _rewrite_options(current, enabled, wrapper_path)
    if updated == current:
        return False, None, None
    backup = backup_steam_file(path) if path.exists() else None
    entry["LaunchOptions"] = updated
    try:
        write_shortcuts_vdf(path, data)
    except Exception as exc:
        logger.error("Failed to write %s: %s", path, exc)
        return False, backup, f"Failed to write shortcuts.vdf: {exc}"
    return True, backup, None


def apply_luna_launch_option(
    app_id: str,
    enabled: bool,
    *,
    wrapper_path: Path,
    is_non_steam: bool = False,
    steam_root: Optional[Path] = None,
    userdata_dirs: Optional[Sequence[Path]] = None,
) -> Dict[str, Any]:
    """Write or strip the VNPM Luna wrapper on an existing Steam app or shortcut.

    Call this only after the user confirms. It never adds a library entry.
    Nothing is written while Steam runs (``steam_running`` is set instead).
    """
    if not str(app_id).isdigit():
        return {"success": False, "message": "App id is missing.", "backups": []}
    if steam_guard.is_steam_running(steam_root=steam_root):
        return {
            "success": False,
            "steam_running": True,
            "message": steam_guard.STEAM_RUNNING_MESSAGE,
            "backups": [],
        }
    profiles = resolve_userdata_dirs(steam_root, userdata_dirs)
    if not profiles:
        return {"success": False, "message": "No Steam profile was found.", "backups": []}

    backups: List[str] = []
    changed = 0
    parse_errors: List[str] = []
    found = False

    for user_dir in profiles:
        if is_non_steam:
            path = Path(user_dir) / "config" / "shortcuts.vdf"
            if not path.exists():
                continue
            did_change, backup, error = _apply_shortcuts(path, str(app_id), enabled, wrapper_path)
        else:
            path = Path(user_dir) / "config" / "localconfig.vdf"
            if not path.is_file():
                continue
            did_change, backup, error = _apply_localconfig(path, str(app_id), enabled, wrapper_path)
        if backup is not None:
            backups.append(str(backup))
        if error:
            parse_errors.append(error)
            continue
        if did_change:
            found = True
            changed += 1
            continue
        if is_non_steam:
            try:
                data = load_shortcuts_vdf(path)
                if _find_shortcut(data.get("shortcuts") or {}, str(app_id)) is not None:
                    found = True
            except ShortcutsVdfError:
                pass
        else:
            try:
                data = _parse_localconfig(path.read_bytes())
                apps = _steam_apps(data)
                if apps is not None and _app_entry(apps, str(app_id)) is not None:
                    found = True
            except LunaError:
                pass

    if parse_errors and changed == 0 and not found:
        return {
            "success": False,
            "message": parse_errors[0],
            "backups": backups,
        }
    if not found:
        target = "shortcut" if is_non_steam else "Steam app"
        return {
            "success": False,
            "message": f"No existing {target} with this id was found. VNPM did not add a library entry.",
            "backups": backups,
        }
    action = "wrote" if enabled else "removed"
    return {
        "success": True,
        "message": f"LunaTranslator launch option {action}.",
        "backups": backups,
        "changed": changed,
    }


def read_luna_launch_option(
    app_id: str,
    *,
    wrapper_path: Path,
    is_non_steam: bool = False,
    steam_root: Optional[Path] = None,
    userdata_dirs: Optional[Sequence[Path]] = None,
) -> bool:
    """True when an existing app or shortcut already has the VNPM wrapper."""
    if not str(app_id).isdigit():
        return False
    for user_dir in resolve_userdata_dirs(steam_root, userdata_dirs):
        try:
            if is_non_steam:
                path = Path(user_dir) / "config" / "shortcuts.vdf"
                if not path.exists():
                    continue
                data = load_shortcuts_vdf(path)
                entry = _find_shortcut(data.get("shortcuts") or {}, str(app_id))
                if entry is None:
                    continue
                if launch_options_have_wrapper(str(entry.get("LaunchOptions") or ""), wrapper_path):
                    return True
            else:
                path = Path(user_dir) / "config" / "localconfig.vdf"
                if not path.is_file():
                    continue
                options = _cached_launch_options(path).get(str(app_id))
                if options is None:
                    continue
                if launch_options_have_wrapper(options, wrapper_path):
                    return True
        except (LunaError, ShortcutsVdfError, OSError):
            continue
    return False


# Launch options per app id of each localconfig.vdf read, keyed by the file's
# identity. localconfig.vdf is often several MB and the vdf parser is pure
# Python, so a game page that opens again reads it only after Steam (or VNPM)
# replaced the file.
_READ_CACHE: Dict[str, Tuple[Tuple[int, int, int, int], Dict[str, str]]] = {}
_READ_CACHE_LOCK = threading.Lock()


def _file_signature(path: Path) -> Tuple[int, int, int, int]:
    st = path.stat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _cached_launch_options(path: Path) -> Dict[str, str]:
    """LaunchOptions text by app id. Parsed again whenever the file changed."""
    key = str(path)
    signature = _file_signature(path)
    with _READ_CACHE_LOCK:
        cached = _READ_CACHE.get(key)
        if cached is not None and cached[0] == signature:
            return cached[1]
    raw = path.read_bytes()
    data = _parse_localconfig(raw)
    apps = _steam_apps(data) or {}
    options: Dict[str, str] = {}
    for app_key, entry in apps.items():
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("LaunchOptions") or "")
        # A string key wins over the same id stored as a number (_app_entry).
        if isinstance(app_key, str):
            options[app_key] = text
        else:
            options.setdefault(str(app_key), text)
    # Steam may have replaced the file while it was read: keep the result
    # only when the file is still the one that was measured.
    if _file_signature(path) == signature:
        with _READ_CACHE_LOCK:
            _READ_CACHE[key] = (signature, options)
    return options


def forget_read_cache() -> None:
    with _READ_CACHE_LOCK:
        _READ_CACHE.clear()


def clear_luna_launch_options(
    *,
    wrapper_path: Path,
    steam_root: Optional[Path] = None,
    userdata_dirs: Optional[Sequence[Path]] = None,
) -> Dict[str, Any]:
    """Strip the VNPM wrapper from every existing app and shortcut that has it.

    Returns ``success`` False with one entry in ``errors`` per Steam file that
    could not be read, parsed, backed up or written. A file that still names
    the wrapper is listed in ``errors`` and left unchanged. Nothing is
    written while Steam runs (``steam_running`` is set instead).
    """
    if steam_guard.is_steam_running(steam_root=steam_root):
        return {
            "success": False,
            "steam_running": True,
            "changed": 0,
            "backups": [],
            "errors": [steam_guard.STEAM_RUNNING_MESSAGE],
        }
    # Every Steam tree: a wrapper left in an unused tree breaks launches if Steam moves back to it.
    profiles = resolve_userdata_dirs(steam_root, userdata_dirs, all_roots=True)
    backups: List[str] = []
    errors: List[str] = []
    changed = 0
    for user_dir in profiles:
        config_dir = Path(user_dir) / "config"
        for path, loader, writer in (
            (config_dir / "localconfig.vdf", _load_localconfig_entries, _write_localconfig),
            (config_dir / "shortcuts.vdf", _load_shortcut_entries, write_shortcuts_vdf),
        ):
            if not path.is_file():
                continue
            outcome = _clear_file(path, wrapper_path, loader, writer, backups)
            if outcome is True:
                changed += 1
            elif isinstance(outcome, str):
                errors.append(outcome)
    result: Dict[str, Any] = {
        "success": not errors,
        "changed": changed,
        "backups": backups,
        "errors": errors,
    }
    return result


def _load_localconfig_entries(path: Path) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    data = _parse_localconfig(path.read_bytes())
    apps = _steam_apps(data)
    entries = [entry for entry in (apps or {}).values() if isinstance(entry, dict)]
    return data, entries


def _load_shortcut_entries(path: Path) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    data = load_shortcuts_vdf(path)
    shortcuts = data.get("shortcuts")
    entries = [entry for entry in (shortcuts or {}).values() if isinstance(entry, dict)] if isinstance(shortcuts, dict) else []
    return data, entries


def _write_localconfig(path: Path, data: Dict[str, Any]) -> None:
    _atomic_write_text(path, _dump_localconfig(data))


def _clear_file(
    path: Path,
    wrapper_path: Path,
    loader: Callable[[Path], Tuple[Dict[str, Any], List[Dict[str, Any]]]],
    writer: Callable[[Path, Dict[str, Any]], None],
    backups: List[str],
) -> Union[bool, str, None]:
    """Strip the wrapper from one Steam file. True if written, None if nothing to do, else an error string."""
    try:
        data, entries = loader(path)
    except (LunaError, ShortcutsVdfError, OSError) as exc:
        logger.error("Could not read %s: %s", path, exc)
        mentions = False
        try:
            mentions = str(wrapper_path).encode("utf-8") in path.read_bytes()
        except OSError:
            mentions = True
        if not mentions:
            return None
        return f"{path}: could not read the file ({exc}). The LunaTranslator option was left in place."
    file_changed = False
    for entry in entries:
        current = str(entry.get("LaunchOptions") or "")
        updated = strip_wrapper(current, wrapper_path)
        if updated != current:
            entry["LaunchOptions"] = updated
            file_changed = True
    if not file_changed:
        return None
    try:
        backups.append(str(backup_steam_file(path)))
        writer(path, data)
    except Exception as exc:
        logger.error("Failed to write %s: %s", path, exc)
        return f"{path}: could not write the file ({exc}). The LunaTranslator option was left in place."
    return True
