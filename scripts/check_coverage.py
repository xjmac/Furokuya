#!/usr/bin/env python3
"""Fail when a gated module is under its line-coverage floor.

The package floor stays 80%. The patch engine modules need 90%. The modules that
write Steam files, the config and the Luna wrapper are gated too, at the level they
reach today (a ratchet: raise the number when coverage improves, never lower it).
"""
import json
import sys
from pathlib import Path

FLOOR = 90.0

FLOORS = {
    "vnpatchmanager/patch_execution.py": FLOOR,
    "vnpatchmanager/backup_manager.py": FLOOR,
    "vnpatchmanager/patch_repository.py": FLOOR,
    "vnpatchmanager/ipc_service.py": FLOOR,
    "vnpatchmanager/codec_fixer.py": FLOOR,
    "vnpatchmanager/steam_paths.py": FLOOR,
    "vnpatchmanager/steam_files.py": FLOOR,
    # Measured with pytest-cov in the local sandbox (config 85.8, safe_write 85.7,
    # steam_guard 87.8, shortcuts_vdf 84.1, non_steam 88.9, cover_art 85.8,
    # steam_launch_options 81.4, luna 79.6). Floors sit about 1.5 points below so
    # CI's xvfb run can differ slightly.
    "vnpatchmanager/config_manager.py": 84.0,
    "vnpatchmanager/safe_write.py": 84.0,
    "vnpatchmanager/steam_guard.py": 86.0,
    "vnpatchmanager/shortcuts_vdf.py": 82.0,
    "vnpatchmanager/non_steam_manager.py": 87.0,
    "vnpatchmanager/cover_art_manager.py": 84.0,
    "vnpatchmanager/steam_launch_options.py": 80.0,
    "vnpatchmanager/luna.py": 78.0,
}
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
