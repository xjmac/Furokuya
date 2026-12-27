"""One place that decides which Steam install and which Steam account Furokuya uses.

- ``resolve_steam_root``: of the Steam trees under the home folder (native and
  Flatpak), the one whose ``config/loginusers.vdf`` changed last, i.e. the
  install Steam last logged in with. A leftover tree no longer loses to, or
  wins over, the live one just because of search order. With no
  ``loginusers.vdf`` anywhere, the first tree in ``candidate_steam_roots``
  order wins (native before Flatpak).
- ``profile_dirs`` / ``userdata_dirs``: the numeric ``userdata/<id>`` folders
  of one root (or of every root, for clean-up work that must not miss a copy).
- ``active_account_id`` / ``active_userdata_dir``: the most recently logged-in
  account (``MostRecent`` in ``loginusers.vdf``, else the newest
  ``Timestamp``). Without ``loginusers.vdf`` the only profile is used; with
  several profiles and no way to tell, there is no active account and callers
  write nothing.
- ``library_folders`` / ``read_library_file``: the Steam libraries of one root,
  from ``steamapps/libraryfolders.vdf``. Every part of Furokuya that needs them
  uses these, so all of them see the same libraries.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import vdf
except ImportError:  # pragma: no cover - vdf is a hard dependency
    vdf = None

from .exceptions import SteamScanError

logger = logging.getLogger(__name__)

# SteamID64 of account id 0 (universe 1, individual account, desktop instance);
# userdata folders are named by the account id.
STEAM_ID64_BASE = (1 << 56) | (1 << 52) | (1 << 32)

FLATPAK_APP = Path(".var") / "app" / "com.valvesoftware.Steam"


def candidate_steam_roots(home: Optional[Path] = None) -> List[Path]:
    """Linux Steam roots in tie-break order: native first, Flatpak last."""
    base = Path(home) if home is not None else Path.home()
    return [
        base / ".local" / "share" / "Steam",
        base / ".steam" / "steam",
        base / ".steam" / "root",
        base / FLATPAK_APP / ".local" / "share" / "Steam",
        base / FLATPAK_APP / ".steam" / "steam",
    ]


def is_flatpak_root(root: Optional[Path]) -> bool:
    """True when ``root`` belongs to the Flatpak Steam, which cannot see Furokuya's own folder."""
    if root is None:
        return False
    marker = f"/{FLATPAK_APP.as_posix()}/"
    return any(marker in f"{path}/" for path in (Path(root).as_posix(), _same_dir_key(Path(root))))


def _looks_like_steam_root(path: Path) -> bool:
    return (path / "steamapps").is_dir() or (path / "userdata").is_dir()


def _same_dir_key(path: Path) -> str:
    try:
        return str(path.resolve())
    except (OSError, RuntimeError):  # RuntimeError: links that go in a circle
        return str(path)


def steam_roots(home: Optional[Path] = None) -> List[Path]:
    """Existing Steam roots, each real folder once (symlinks such as ~/.steam/steam collapse)."""
    return _once([root for root in candidate_steam_roots(home) if _looks_like_steam_root(root)])


def _loginusers_mtime(root: Path) -> Optional[float]:
    try:
        return (root / "config" / "loginusers.vdf").stat().st_mtime
    except OSError:
        return None


def resolve_steam_root(home: Optional[Path] = None) -> Optional[Path]:
    """The Steam root Furokuya reads and writes (see the module docstring)."""
    roots = steam_roots(home)
    if not roots:
        return None
    best: Optional[Path] = None
    best_mtime = -1.0
    for root in roots:
        mtime = _loginusers_mtime(root)
        if mtime is not None and mtime > best_mtime:
            best, best_mtime = root, mtime
    return best if best is not None else roots[0]


def profile_dirs(steam_root: Optional[Path]) -> List[Path]:
    """Numeric ``userdata/<id>`` folders of one root (account 0 is skipped)."""
    if steam_root is None:
        return []
    userdata = Path(steam_root) / "userdata"
    if not userdata.is_dir():
        return []
    return sorted(
        (d for d in userdata.iterdir() if d.is_dir() and d.name.isdigit() and d.name != "0"),
        key=lambda d: int(d.name),
    )


def userdata_dirs(
    steam_root: Optional[Path] = None,
    *,
    home: Optional[Path] = None,
    all_roots: bool = False,
) -> List[Path]:
    """Profile folders of ``steam_root`` (or the resolved root).

    ``all_roots`` adds the profiles of every other Steam tree under the home
    folder. Use it only for clean-up, where a missed copy is worse than an
    edit to a tree Steam no longer uses.
    """
    roots: List[Path] = []
    if steam_root is not None:
        roots.append(Path(steam_root))
    if all_roots:
        roots.extend(steam_roots(home))
    elif steam_root is None:
        resolved = resolve_steam_root(home)
        if resolved is not None:
            roots.append(resolved)
    found: List[Path] = []
    seen = set()
    for root in roots:
        for user_dir in profile_dirs(root):
            key = _same_dir_key(user_dir)
            if key in seen:
                continue
            seen.add(key)
            found.append(user_dir)
    return found


# Names of Steam's own folder below the home folder.
_OWN_FOLDER_NAMES = frozenset({
    Path(".local/share/Steam"), Path(".steam/steam"), Path(".steam/root"), Path(".steam/debian-installation"),
})


def _seen_from_outside(recorded: Path, steam_root: Path) -> Path:
    """Where a library folder that Steam wrote down really is.

    The Flatpak has a home folder of its own, ``~/.var/app/<app>``, which it
    sees as ``~``. A path below ``~`` in its files can mean a folder in there,
    or a real one the user gave it access to. Its own Steam folder is always
    the one in there, never a native Steam that is also installed.
    """
    marker = f"/{FLATPAK_APP.as_posix()}/"
    root = next((text for text in (steam_root.as_posix(), _same_dir_key(steam_root)) if marker in text), None)
    if root is None:
        return recorded
    home = Path(root.partition(marker)[0] or "/")
    inside = next((recorded.relative_to(base) for base in (home, Path.home()) if recorded.is_relative_to(base)), None)
    if inside is None or inside.is_relative_to(FLATPAK_APP):
        return recorded
    if inside in _OWN_FOLDER_NAMES:
        return steam_root
    mapped = home / FLATPAK_APP / inside
    return recorded if (recorded / "steamapps").is_dir() and not (mapped / "steamapps").is_dir() else mapped


def read_library_file(steam_root: Path) -> Optional[List[Path]]:
    """The library folders ``libraryfolders.vdf`` names, or None when there is no such file.

    Each numbered entry is a section with a ``path``. In files from older Steam
    versions it is the path itself, and the root is not named; it is added
    then. Entries that are neither are skipped. Raises SteamScanError for a
    file that cannot be read.
    """
    steam_root = Path(steam_root)
    path = steam_root / "steamapps" / "libraryfolders.vdf"
    if vdf is None or not path.is_file():
        return None
    try:
        parsed = vdf.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:  # vdf raises several types on bad input
        raise SteamScanError(f"{path} could not be read: {exc}") from exc
    entries = _lower_keys(parsed).get("libraryfolders")
    if not isinstance(entries, dict):
        raise SteamScanError(f"{path} does not list any library")
    folders: List[Path] = []
    for key, entry in entries.items():
        if not str(key).isdigit():
            continue
        if isinstance(entry, str) and steam_root not in folders:
            folders.insert(0, steam_root)
        recorded = entry if isinstance(entry, str) else _lower_keys(entry).get("path")
        if not isinstance(recorded, str) or not Path(recorded).is_absolute():
            continue
        try:
            folder = _seen_from_outside(Path(recorded), steam_root)
            (folder / "steamapps").stat()
        except FileNotFoundError:
            pass  # not mounted, or empty: nothing is found in it
        except OSError as exc:
            logger.warning("Skipped the Steam library %s: %s", recorded, exc)
            continue
        folders.append(folder)
    return _once(folders)


def _once(folders: List[Path]) -> List[Path]:
    """Each real folder once, under its first name."""
    first: Dict[str, Path] = {}
    for folder in folders:
        first.setdefault(_same_dir_key(folder), folder)
    return list(first.values())


def library_folders(steam_root: Optional[Path]) -> List[Path]:
    """Every Steam library of ``steam_root``: the root itself, then the ones it lists."""
    if steam_root is None:
        return []
    try:
        listed = read_library_file(Path(steam_root)) or []
    except SteamScanError as exc:
        logger.warning("Error reading libraryfolders.vdf, so only the main Steam library is used: %s", exc)
        listed = []
    return _once([Path(steam_root), *listed])


def _lower_keys(value: Any) -> Dict[str, Any]:
    return {str(k).lower(): v for k, v in value.items()} if isinstance(value, dict) else {}


def read_login_users(steam_root: Path) -> Dict[str, Dict[str, Any]]:
    """``{steamid64: fields with lower-case keys}`` from ``config/loginusers.vdf``; {} if unreadable."""
    path = Path(steam_root) / "config" / "loginusers.vdf"
    if vdf is None or not path.is_file():
        return {}
    try:
        parsed = vdf.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:  # vdf raises several types on bad input
        logger.warning("Could not read %s: %s", path, exc)
        return {}
    users = _lower_keys(parsed).get("users")
    result: Dict[str, Dict[str, Any]] = {}
    for steam_id, info in (users.items() if isinstance(users, dict) else []):
        if str(steam_id).isdigit() and isinstance(info, dict):
            result[str(steam_id)] = _lower_keys(info)
    return result


def account_id_from_steam_id(steam_id: str) -> Optional[str]:
    """The ``userdata`` folder name for a SteamID64 (or an account id given as is)."""
    if not str(steam_id).isdigit():
        return None
    number = int(steam_id)
    if number >= STEAM_ID64_BASE:
        number -= STEAM_ID64_BASE
    if number <= 0 or number > 0xFFFFFFFF:
        return None
    return str(number)


def _timestamp(info: Dict[str, Any]) -> int:
    raw = str(info.get("timestamp") or "")
    return int(raw) if raw.isdigit() else 0


def active_account_id(steam_root: Optional[Path]) -> Optional[str]:
    """The most recently logged-in account id of ``steam_root`` (see the module docstring)."""
    if steam_root is None:
        return None
    users = read_login_users(Path(steam_root))
    if users:
        recent = [sid for sid, info in users.items() if str(info.get("mostrecent") or "") == "1"]
        if len(recent) == 1:
            chosen: Optional[str] = recent[0]
        else:
            pool = recent or list(users)
            stamps = sorted(((_timestamp(users[sid]), sid) for sid in pool), reverse=True)
            if len(stamps) > 1 and stamps[0][0] == stamps[1][0]:
                chosen = None  # no way to tell which account is in use
            else:
                chosen = stamps[0][1] if stamps else None
        return account_id_from_steam_id(chosen) if chosen else None
    profiles = profile_dirs(steam_root)
    if len(profiles) == 1:
        return profiles[0].name
    return None


def active_userdata_dir(steam_root: Optional[Path]) -> Optional[Path]:
    """``userdata/<active account>`` when that folder exists, else None."""
    account = active_account_id(steam_root)
    if account is None or steam_root is None:
        return None
    user_dir = Path(steam_root) / "userdata" / account
    return user_dir if user_dir.is_dir() else None
