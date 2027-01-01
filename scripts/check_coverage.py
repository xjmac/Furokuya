#!/usr/bin/env python3
"""Fail when a gated module is under its line-coverage floor.

The package floor stays 80%. The modules that change games, Steam files or the config,
those that read what others send, and the window need 90%, or nearly what they reach
today (a ratchet: raise the number when coverage improves, never lower it).
"""
import json
import sys
from pathlib import Path

FLOOR = 90.0

FLOORS = {
    "furokuya/patch_execution.py": FLOOR,
    "furokuya/backup_manager.py": FLOOR,
    "furokuya/patch_repository.py": FLOOR,
    "furokuya/ipc_service.py": FLOOR,
    "furokuya/codec_fixer.py": FLOOR,
    "furokuya/steam_paths.py": FLOOR,
    "furokuya/steam_files.py": FLOOR,
    "furokuya/config_manager.py": FLOOR,
    "furokuya/steam_guard.py": FLOOR,
    "furokuya/non_steam_manager.py": FLOOR,
    "furokuya/cover_art_manager.py": FLOOR,
    "furokuya/steam_launch_options.py": FLOOR,
    "furokuya/steam_scanner.py": FLOOR,
    "furokuya/steamgriddb_client.py": FLOOR,
    "furokuya/vndb_scanner.py": FLOOR,
    "furokuya/vndb_details.py": FLOOR,
    "furokuya/pictures.py": FLOOR,
    "furokuya/places.py": FLOOR,
    "furokuya/file_lock.py": FLOOR,
    "furokuya/install_lock.py": FLOOR,
    "furokuya/launch_notice.py": FLOOR,
    "furokuya/left_copies.py": FLOOR,
    "furokuya/steam_connection.py": FLOOR,
    "furokuya/updater.py": FLOOR,
    # These sit about 1.5 points below what the suite reached when they were set, because
    # another Python version can differ a little. With more than 91.5% the floor is FLOOR.
    "furokuya/safe_write.py": 89.0,
    "furokuya/shortcuts_vdf.py": 89.0,
    "furokuya/luna.py": 85.0,
    "furokuya/version.py": 72.0,
    # Qt asks for these pictures in threads of its own, where nothing is counted.
    "furokuya/qt/covers.py": 86.0,
    "furokuya/qt/provider.py": 86.0,
    "furokuya/qt/action_state.py": 89.0,
    "furokuya/qt/dialogs.py": 89.0,
    "furokuya/qt/how_it_runs.py": 89.0,
    "furokuya/qt/icons.py": 89.0,
    "furokuya/qt/progress.py": 89.0,
    "furokuya/qt/rows.py": 88.0,
    "furokuya/qt/scan_note.py": 89.0,
}
# Every other module of the new window, also one that is added later.
_WINDOW = Path(__file__).resolve().parents[1] / "furokuya" / "qt"
FLOORS.update({name: FLOOR for name in sorted(f"furokuya/qt/{path.name}" for path in _WINDOW.glob("*.py")) if name not in FLOORS})
REQUIRED = tuple(FLOORS)


def coverage_percents(report: dict) -> dict:
    """Map each required file that appears in ``report`` to its line percent."""
    found = {}
    for key, payload in report.get("files", {}).items():
        normalized = str(key).replace("\\", "/")
        for name in REQUIRED:
            if normalized.endswith(name):
                summary = payload.get("summary", {})
                found[name] = float(summary.get("percent_covered", 0.0))
    return found


def main(argv: list) -> int:
    if len(argv) != 2:
        print("usage: check_coverage.py coverage.json", file=sys.stderr)
        return 2
    report = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    found = coverage_percents(report)
    failed = False
    for name in REQUIRED:
        if name not in found:
            print(f"{name}: missing from coverage report")
            failed = True
            continue
        percent = found[name]
        floor = FLOORS[name]
        print(f"{name}: {percent:.1f}% (floor {floor:.0f}%)")
        if percent < floor:
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
