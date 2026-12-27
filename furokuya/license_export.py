"""Turn a Steam console licence dump into a file of game names, from the local Steam cache.

Used by ``furokuya --export-licenses`` and ``scripts/convert_offline.py``. The dump and
the result are personal library data: only the owner may read the result, and no
name is printed.
"""

import re
import sys
from pathlib import Path

from .safe_write import atomic_write_text
from .steam_scanner import SteamScanner

# What the scanner calls a game it knows only by its id.
_PLACEHOLDER = re.compile(r"Steam App #\d+")


def _fail(message: str) -> int:
    print(f"Error: {message}", file=sys.stderr)
    return 1


def export_license_names(input_path: Path, output_path: Path) -> int:
    """Write the sorted names of the AppIDs in ``input_path``. Returns the exit code."""
    try:
        text = input_path.read_text(encoding="utf-8", errors="ignore")
    except FileNotFoundError:
        return _fail(f"'{input_path}' not found!")
    except IsADirectoryError:
        return _fail(f"'{input_path}' is a folder, not a file.")
    except OSError as exc:
        return _fail(f"'{input_path}' could not be read: {exc.strerror or exc}")
    # Any number with 3 to 7 digits may be an AppID.
    found_ids = set(re.findall(r"\b\d{3,7}\b", text))
    if not found_ids:
        return _fail(f"Could not extract any AppIDs from '{input_path}'.")
    print(f"Extracted {len(found_ids)} AppIDs from '{input_path}'. Looking them up in the local Steam cache...")

    owned = SteamScanner.get_owned_games()
    known = [str(owned[app_id].get("name") or "") for app_id in found_ids if app_id in owned]
    names = sorted({name for name in known if name and not _PLACEHOLDER.fullmatch(name)})
    nameless = sum(1 for name in known if not name or _PLACEHOLDER.fullmatch(name))
    if not names:
        return _fail(
            "Steam's local cache has no name for any of these games, so nothing was written. "
            "Start Steam once so it fills the cache."
        )
    try:
        atomic_write_text(output_path, "".join(f"{name}\n" for name in names), mode=0o600)
    except OSError as exc:
        return _fail(f"'{output_path}' could not be written: {exc.strerror or exc}")
    print(f"Success! Exported {len(names)} games to '{output_path}'.")
    if nameless:
        print(f"Left out {nameless} AppIDs that Steam's local cache has no name for.")
    return 0
