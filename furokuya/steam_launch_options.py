"""Edit Steam LaunchOptions on games and shortcuts that already exist.

This module never registers a Steam game or creates a shortcut. Every change
goes through ``steam_files.edit_steam_file``: one at a time, never while Steam
runs, with a timestamped backup of which only the newest ``steam_files.BACKUP_KEEP`` stay.
A file that will not parse is left unchanged and gets no backup. Edits go to
the profiles of the one Steam root ``steam_paths`` resolves; clearing the
wrapper covers every Steam tree.
"""

from __future__ import annotations

import logging
import re
import threading
from io import StringIO
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

try:
    import vdf
except ImportError:
    vdf = None

from . import steam_guard, steam_paths
from .exceptions import LunaError, ShortcutsVdfError, SteamFileError, SteamRunningError
from .launch_option_words import COMMAND_TOKEN, names_wrapper, strip_wrapper
from .safe_write import atomic_write_text
from .shortcuts_vdf import edit_shortcuts, find_entries_by_appid, load_shortcuts_vdf
from .steam_files import SteamEdit, edit_steam_file, lossy_file_error

logger = logging.getLogger(__name__)

LUNA = "LunaTranslator"  # what the option is for, in messages
FLATPAK_MESSAGE = (
    "{what} launch options do not work with the Flatpak version of Steam. Flatpak keeps Steam away from "
    "the folder Furokuya's wrapper is in, so the game would not start. Nothing was changed. To use this option, "
    "install Steam as a normal package instead of the Flatpak."
)
NO_ACTIVE_ACCOUNT_MESSAGE = (
    "Could not tell which Steam account is in use, so nothing was changed. "
    "Log in to Steam with the account you play on, exit Steam, then try again."
)
KEPT_OPTION_MESSAGE = (
    "This launch option uses the {what} wrapper in a way Furokuya does not edit, so it was left as it is. "
    "The game still starts. To change it, open the game's Properties in Steam and edit Launch Options."
)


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
    """True when the options name exactly this wrapper (also as ``$HOME/...`` or ``~/...``)."""
    return names_wrapper(text, wrapper_path)


def insert_wrapper(text: str, wrapper_path: Path) -> str:
    """Put the Furokuya wrapper immediately before ``%command%``, keeping other tokens."""
    token = wrapper_token(wrapper_path)
    raw = (text or "").strip()
    if names_wrapper(raw, wrapper_path):
        return raw
    if COMMAND_TOKEN in raw:
        return raw.replace(COMMAND_TOKEN, f"{token} {COMMAND_TOKEN}", 1)
    if not raw:
        return f"{token} {COMMAND_TOKEN}"
    # Options without %command% are arguments for the game. Steam only runs the
    # wrapper when %command% is present, so keep the arguments after it.
    return f"{token} {COMMAND_TOKEN} {raw}"


def _atomic_write_text(path: Path, text: str, *, before_replace: Optional[Callable[[], None]] = None) -> None:
    """Replace ``path`` through a unique temp file, keeping the file's mode."""
    atomic_write_text(Path(path), text, before_replace=before_replace)


def unsupported_reason(steam_root: Optional[Path] = None, what: str = LUNA) -> str:
    """Why a wrapper must not be added for this Steam install (or the resolved one), or ""."""
    root = steam_root if steam_root is not None else steam_paths.resolve_steam_root()
    return FLATPAK_MESSAGE.format(what=what) if steam_paths.is_flatpak_root(root) else ""


def luna_unsupported_reason(steam_root: Optional[Path] = None) -> str:
    return unsupported_reason(steam_root)


def _values_ci(mapping: Any, name: str) -> List[Any]:
    """Every value stored under ``name`` in any upper/lower case. Steam ignores the case of key names."""
    if not isinstance(mapping, dict):
        return []
    return [value for key, value in mapping.items() if str(key).lower() == name.lower()]


def _parse_localconfig(raw: bytes) -> Dict[str, Any]:
    if vdf is None:
        raise LunaError("vdf module not available")
    try:
        parsed = vdf.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise LunaError(f"Failed to parse localconfig.vdf: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LunaError("localconfig.vdf is not a dictionary")
    if not any(isinstance(store, dict) for store in _values_ci(parsed, "UserLocalConfigStore")):
        raise LunaError("localconfig.vdf is missing UserLocalConfigStore")
    return parsed


def _dump_localconfig(data: Dict[str, Any]) -> str:
    if vdf is None:
        raise LunaError("vdf module not available")
    buffer = StringIO()
    vdf.dump(data, buffer, pretty=True)
    return buffer.getvalue()


# One piece of a text VDF file: quoted text, a brace, a comment, a condition such as [$WIN32], bare text, or space.
_VDF_PIECE = re.compile(
    r'"(?P<quoted>(?:\\.|[^\\"])*)"|(?P<brace>[{}])|//[^\n]*|(?P<condition>\[[^\]\n]*\])|(?P<bare>[^\s{}"\[\]]+)|\s+',
    re.DOTALL,
)
_VDF_ESCAPE = re.compile(r"""\\([ntvbrfa\\?"'])""")
_VDF_ESCAPES = {"n": "\n", "t": "\t", "v": "\v", "b": "\b", "r": "\r", "f": "\f", "a": "\a"}


def _vdf_meaning(text: str) -> Optional[List[Tuple[str, str]]]:
    """The names, values, braces and conditions of a text VDF file in order, without comments and spacing.

    None when some of the text is not VDF.
    """
    pieces: List[Tuple[str, str]] = []
    end = 0
    for match in _VDF_PIECE.finditer(text):
        if match.start() != end:
            return None
        end = match.end()
        kind = match.lastgroup
        if kind in ("quoted", "bare"):
            pieces.append(("text", _VDF_ESCAPE.sub(lambda m: _VDF_ESCAPES.get(m[1], m[1]), match[kind])))
        elif kind is not None:
            pieces.append((kind, match[kind]))
    return pieces if end == len(text) else None


def same_vdf(one: str, other: str) -> bool:
    """True when two text VDF files say the same, whatever their spacing and comments."""
    before = _vdf_meaning(one)
    return before is not None and before == _vdf_meaning(other)


def _localconfig_survives(raw: bytes) -> bool:
    """True when writing the unchanged file back keeps everything but its spacing and comments.

    The parser drops the second of two entries with one name, and conditions.
    """
    return same_vdf(raw.decode("utf-8-sig"), _dump_localconfig(_parse_localconfig(raw)))


def _steam_app_entries(data: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """``(app id, entry)`` for every app in localconfig.vdf, whatever the case of the section names."""
    level: List[Any] = [data]
    for name in ("UserLocalConfigStore", "Software", "Valve", "Steam", "apps"):
        level = [value for parent in level for value in _values_ci(parent, name)]
    return [
        (str(key), entry)
        for apps in level if isinstance(apps, dict)
        for key, entry in apps.items() if isinstance(entry, dict)
    ]


def _app_entries(data: Dict[str, Any], app_id: str) -> List[Dict[str, Any]]:
    return [entry for key, entry in _steam_app_entries(data) if key == str(app_id)]


def _option_keys(entry: Dict[str, Any]) -> List[str]:
    """The entry's own spelling(s) of ``LaunchOptions``."""
    return [key for key, value in entry.items() if str(key).lower() == "launchoptions" and not isinstance(value, dict)]


def _read_options(entry: Dict[str, Any]) -> str:
    texts = [str(entry[key] or "") for key in _option_keys(entry)]
    return next((text for text in texts if text), "")


def _entry_has_wrapper(entry: Dict[str, Any], wrapper_path: Path) -> bool:
    return any(names_wrapper(str(entry[key] or ""), wrapper_path) for key in _option_keys(entry))


def _rewrite_entry(entry: Dict[str, Any], enabled: bool, wrapper_path: Path) -> bool:
    """Add or strip the wrapper in one app or shortcut entry. True when its text changed."""
    keys = _option_keys(entry)
    if enabled:
        keys = keys[:1] or ["LaunchOptions"]
    changed = False
    for key in keys:
        current = str(entry.get(key) or "")
        updated = insert_wrapper(current, wrapper_path) if enabled else strip_wrapper(current, wrapper_path)
        if updated != current:
            entry[key] = updated
            changed = True
    return changed


def _shortcut_entries(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        entry
        for shortcuts in _values_ci(data, "shortcuts") if isinstance(shortcuts, dict)
        for entry in shortcuts.values() if isinstance(entry, dict)
    ]


def _find_shortcuts(data: Dict[str, Any], app_id: str) -> List[Dict[str, Any]]:
    entries = {str(index): entry for index, entry in enumerate(_shortcut_entries(data))}
    return [entries[index] for index in find_entries_by_appid(entries, int(app_id))]


def _edit_file(path: Path, change: Callable[[Dict[str, Any]], bool], steam_root: Optional[Path]) -> SteamEdit:
    """Parse one Steam file, let ``change`` edit it, and write it back when that returns True."""
    if path.name == "shortcuts.vdf":
        return edit_shortcuts(path, change, steam_root=steam_root)

    def _change(raw: Optional[bytes]) -> Optional[bytes]:
        data = _parse_localconfig(raw or b"")
        if not change(data):
            return None
        if raw and not _localconfig_survives(raw):
            raise lossy_file_error(path)
        return _dump_localconfig(data).encode("utf-8")

    def _write(target: Path, payload: bytes, *, before_replace: Callable[[], None]) -> None:
        _atomic_write_text(target, payload.decode("utf-8"), before_replace=before_replace)

    return edit_steam_file(path, _change, steam_root=steam_root, write=_write)


class _FileResult(NamedTuple):
    """What happened to one Steam file for one app."""

    found: bool = False
    changed: bool = False
    kept: bool = False  # still names the wrapper after a removal
    backup: Optional[Path] = None
    error: Optional[str] = None
    steam_running: bool = False


def _apply_file(
    path: Path,
    app_id: str,
    enabled: bool,
    wrapper_path: Path,
    is_non_steam: bool,
    prepare: Optional[Callable[[], None]],
    steam_root: Optional[Path],
) -> _FileResult:
    """Edit one app or shortcut in one Steam file. A file that will not parse is left alone (no backup either)."""
    found = kept = False

    def _change(data: Dict[str, Any]) -> bool:
        nonlocal found, kept
        entries = _find_shortcuts(data, app_id) if is_non_steam else _app_entries(data, app_id)
        found = bool(entries)
        if enabled and entries:
            entries = entries[:1]
            if prepare is not None:
                prepare()
        changes = [_rewrite_entry(entry, enabled, wrapper_path) for entry in entries]
        kept = not enabled and any(_entry_has_wrapper(entry, wrapper_path) for entry in entries)
        return any(changes)

    try:
        edit = _edit_file(path, _change, steam_root)
    except SteamRunningError as exc:
        return _FileResult(found=found, error=str(exc), steam_running=True)
    except (LunaError, SteamFileError) as exc:
        # On a removal an unreadable file matters only when it names the wrapper.
        return _FileResult(found, error=str(exc) if enabled or _file_names_wrapper(path, wrapper_path) else None)
    except Exception as exc:
        logger.error("Failed to write %s: %s", path, exc)
        return _FileResult(found=True, error=f"Failed to write {path.name}: {exc}")
    return _FileResult(found=found, changed=edit.written, kept=kept, backup=edit.backup)


def apply_luna_launch_option(app_id: str, enabled: bool, **options: Any) -> Dict[str, Any]:
    """``apply_launch_wrapper`` for the wrapper of LunaTranslator."""
    return apply_launch_wrapper(app_id, enabled, **options)


def apply_launch_wrapper(
    app_id: str,
    enabled: bool,
    *,
    wrapper_path: Path,
    is_non_steam: bool = False,
    steam_root: Optional[Path] = None,
    userdata_dirs: Optional[Sequence[Path]] = None,
    prepare: Optional[Callable[[], None]] = None,
    what: str = LUNA,
) -> Dict[str, Any]:
    """Write or strip one of Furokuya's wrappers on an existing Steam app or shortcut.

    Call this only after the user confirms. It never adds a library entry.
    The wrapper is added in the active account's profile only and stripped from
    every profile of the Steam root.
    ``prepare`` runs right before the wrapper is added to an entry and raises
    LunaError to stop it (``luna.ensure_wrapper_for_option``).
    Nothing is written while Steam runs (``steam_running`` is set instead).
    """
    if not str(app_id).isdigit():
        return {"success": False, "message": "App id is missing.", "backups": []}
    if enabled:
        roots = [steam_root] if userdata_dirs is None else [*([steam_root] if steam_root else []), *userdata_dirs]
        for root in roots:
            reason = unsupported_reason(root, what)
            if reason:
                return {"success": False, "message": reason, "backups": []}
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
    if enabled and userdata_dirs is None:
        # Adding goes to the account in use only; removing covers every profile.
        active = steam_paths.active_userdata_dir(steam_root or steam_paths.resolve_steam_root())
        if active is None:
            return {"success": False, "message": NO_ACTIVE_ACCOUNT_MESSAGE, "backups": []}
        profiles = [active]

    backups: List[str] = []
    changed = 0
    errors: List[str] = []
    found = False
    kept = False
    name = "shortcuts.vdf" if is_non_steam else "localconfig.vdf"
    for user_dir in profiles:
        path = Path(user_dir) / "config" / name
        if not path.is_file():
            continue
        outcome = _apply_file(path, str(app_id), enabled, wrapper_path, is_non_steam, prepare, steam_root)
        if outcome.steam_running:
            return {
                "success": False,
                "steam_running": True,
                "message": steam_guard.STEAM_RUNNING_MESSAGE,
                "backups": backups,
                "changed": changed,
            }
        if outcome.backup is not None:
            backups.append(str(outcome.backup))
        if outcome.error:
            errors.append(outcome.error)
        found = found or outcome.found
        kept = kept or outcome.kept
        changed += int(outcome.changed)

    if errors:
        return {"success": False, "message": "; ".join(errors), "backups": backups, "changed": changed}
    if not found:
        target = "shortcut" if is_non_steam else "Steam app"
        return {
            "success": False,
            "message": f"No existing {target} with this id was found. Furokuya did not add a library entry.",
            "backups": backups,
        }
    if kept:
        return {"success": False, "message": KEPT_OPTION_MESSAGE.format(what=what), "backups": backups, "changed": changed}
    action = "wrote" if enabled else "removed"
    return {
        "success": True,
        "message": f"{what} launch option {action}.",
        "backups": backups,
        "changed": changed,
    }


def read_launch_options(app_id: str, *, is_non_steam: bool = False, steam_root: Optional[Path] = None) -> str:
    """The launch options Steam has written down for this game, in the profile in use, or else in any.

    Raises LunaError, ShortcutsVdfError or OSError when a file cannot be read.
    """
    root = steam_root or steam_paths.resolve_steam_root()
    active = steam_paths.active_userdata_dir(root)
    found = ""
    for user_dir in [active] if active is not None else resolve_userdata_dirs(steam_root):
        path = Path(user_dir) / "config" / ("shortcuts.vdf" if is_non_steam else "localconfig.vdf")
        if not path.is_file():
            continue
        if is_non_steam:
            entries = _find_shortcuts(load_shortcuts_vdf(path), str(app_id))
            found = found or next((text for text in map(_read_options, entries) if text), "")
        else:
            found = found or _cached_launch_options(path).get(str(app_id), "")
    return found


def read_luna_launch_option(
    app_id: str,
    *,
    wrapper_path: Path,
    is_non_steam: bool = False,
    steam_root: Optional[Path] = None,
    userdata_dirs: Optional[Sequence[Path]] = None,
) -> bool:
    """True when an existing app or shortcut already has the Furokuya wrapper."""
    if not str(app_id).isdigit():
        return False
    for user_dir in resolve_userdata_dirs(steam_root, userdata_dirs):
        try:
            if is_non_steam:
                path = Path(user_dir) / "config" / "shortcuts.vdf"
                if not path.exists():
                    continue
                entries = _find_shortcuts(load_shortcuts_vdf(path), str(app_id))
                if any(_entry_has_wrapper(entry, wrapper_path) for entry in entries):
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
# Python, so a game page that opens again reads it only after Steam (or Furokuya)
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
    options: Dict[str, str] = {}
    for app_id, entry in _steam_app_entries(data):
        options[app_id] = options.get(app_id) or _read_options(entry)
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
    what: str = LUNA,
) -> Dict[str, Any]:
    """Strip the Furokuya wrapper from every existing app and shortcut that has it.

    Returns ``success`` False with one entry in ``errors`` per Steam file that
    could not be read, parsed, backed up or written, or that still names the
    wrapper afterwards (an option Furokuya does not edit). Nothing is written
    while Steam runs (``steam_running`` is set instead).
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
    steam_running = False
    paths = [Path(user_dir) / "config" / name for user_dir in profiles for name in ("localconfig.vdf", "shortcuts.vdf")]
    for path in paths:
        if not path.is_file():
            continue
        try:
            written, error = _clear_file(path, wrapper_path, backups, steam_root, what)
        except SteamRunningError as exc:
            errors.append(str(exc))
            steam_running = True
            break
        changed += int(written)
        if error:
            errors.append(error)
    result: Dict[str, Any] = {
        "success": not errors,
        "changed": changed,
        "backups": backups,
        "errors": errors,
    }
    if steam_running:
        result["steam_running"] = True
    return result


def _file_names_wrapper(path: Path, wrapper_path: Path) -> bool:
    """True when the raw file names the wrapper, or cannot be read at all."""
    try:
        return names_wrapper(path.read_bytes().decode("utf-8", errors="replace"), wrapper_path)
    except OSError:
        return True


def _wrapper_places(value: Any, wrapper_path: Path, trail: Tuple[str, ...] = ()) -> List[str]:
    """Where parsed Steam data still names the wrapper, as readable key paths."""
    if isinstance(value, dict):
        return [
            place
            for key, item in value.items()
            for place in _wrapper_places(item, wrapper_path, (*trail, str(key)))
        ]
    if isinstance(value, str) and names_wrapper(value, wrapper_path):
        return ["/".join(trail[-3:])]
    return []


def _clear_file(
    path: Path, wrapper_path: Path, backups: List[str], steam_root: Optional[Path], what: str = LUNA
) -> Tuple[bool, Optional[str]]:
    """Strip the wrapper from one Steam file. Returns (written, error text or None).

    Raises SteamRunningError when Steam was started meanwhile.
    """
    places: List[str] = []

    def _change(data: Dict[str, Any]) -> bool:
        nonlocal places
        if path.name == "shortcuts.vdf":
            entries = _shortcut_entries(data)
        else:
            entries = [entry for _app_id, entry in _steam_app_entries(data)]
        changes = [_rewrite_entry(entry, False, wrapper_path) for entry in entries]
        places = _wrapper_places(data, wrapper_path)
        return any(changes)

    try:
        edit = _edit_file(path, _change, steam_root)
    except SteamRunningError:
        raise
    except Exception as exc:
        logger.error("Could not change %s: %s", path, exc)
        if not _file_names_wrapper(path, wrapper_path):
            return False, None
        return False, f"{path}: could not change the file ({exc}). The {what} option was left in place."
    if edit.backup is not None:
        backups.append(str(edit.backup))
    if places:
        return edit.written, (
            f"{path}: still names the {what} wrapper in a way Furokuya does not edit ({', '.join(places)}). "
            "It was left as it is. To change it, edit the game's Launch Options in Steam."
        )
    if _file_names_wrapper(path, wrapper_path):
        # For example the first of two options with one name: only the last one is read.
        return edit.written, (
            f"{path}: still names the {what} wrapper in a place Furokuya cannot read. "
            "To change it, edit the games' Launch Options in Steam."
        )
    return edit.written, None
