#!/usr/bin/env python3
"""Fetch the newest list of visual novels on Steam, for the copy that comes with Furokuya.

Usage: refresh_vndb_list.py [--file FILE]

Part of every release (docs/DEVELOPMENT.md). It gets the list in the same way as the app, and
writes nothing when the answer is damaged or far shorter than the list there is.
"""

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, List, Optional

ROOT = Path(__file__).resolve().parent.parent
# Ensure parent directory is in path to import furokuya
sys.path.append(str(ROOT))

# VNDB removes an entry now and then. A list that lost more than this is a damaged answer.
SMALLEST_PART = 0.95
# What the app learns when a page is opened. A list for everybody does not have it for a few games only.
_ONLY_FROM_PAGES = ("usual_engine",)


def fresh_list(file: Path) -> dict[str, Any]:
    """The new list, in the order of the app ids so that git shows what changed. Raises ValueError when there is no good one."""
    from furokuya.vndb_scanner import VNDBScanner

    with tempfile.TemporaryDirectory() as folder:
        scanner = VNDBScanner(cache_file=Path(folder) / "cache.json", bundled_db_path=file)
        if not scanner.sync_vndb_snapshot(timeout_sec=60, force=True):
            raise ValueError("there is no usable list on GitHub")
        found = {app_id: entry for app_id, entry in scanner.cache.items() if app_id.isdecimal()}
    before = len(scanner.bundled_db)
    if len(found) < before * SMALLEST_PART:
        raise ValueError(f"the new list has {len(found)} games, far fewer than the {before} in the list")
    return {
        app_id: {key: value for key, value in found[app_id].items() if key not in _ONLY_FROM_PAGES}
        for app_id in sorted(found, key=int)
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--file", type=Path, default=ROOT / "vndb_steam_database.json", help="the list to replace")
    file = parser.parse_args(argv).file
    from furokuya.safe_write import atomic_write_text

    if not file.is_file():
        print(f"Error: there is no list at {file}", file=sys.stderr)
        return 1
    before = set(json.loads(file.read_text(encoding="utf-8")))
    try:
        found = fresh_list(file)
    except ValueError as exc:
        print(f"Error: {exc}. Nothing was changed.", file=sys.stderr)
        return 1
    # A line for each game: small, and easy to compare in git.
    lines = ",\n".join(f"{json.dumps(app_id)}: {json.dumps(entry, ensure_ascii=False)}" for app_id, entry in found.items())
    atomic_write_text(file, f"{{\n{lines}\n}}\n", mode=0o644)
    print(f"{len(found)} games, {len(found.keys() - before)} new, {len(before - found.keys())} gone")
    return 0


if __name__ == "__main__":
    sys.exit(main())
