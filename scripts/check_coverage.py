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
    "vnpatchmanager/patch_execution.py": FLOOR,
    "vnpatchmanager/backup_manager.py": FLOOR,
    "vnpatchmanager/patch_repository.py": FLOOR,
    "vnpatchmanager/ipc_service.py": FLOOR,
    "vnpatchmanager/codec_fixer.py": FLOOR,
    "vnpatchmanager/steam_paths.py": FLOOR,
    "vnpatchmanager/steam_files.py": FLOOR,
    "vnpatchmanager/config_manager.py": FLOOR,
    "vnpatchmanager/steam_guard.py": FLOOR,
    "vnpatchmanager/non_steam_manager.py": FLOOR,
    "vnpatchmanager/cover_art_manager.py": FLOOR,
    "vnpatchmanager/steam_launch_options.py": FLOOR,
    "vnpatchmanager/steam_scanner.py": FLOOR,
    "vnpatchmanager/steamgriddb_client.py": FLOOR,
    "vnpatchmanager/vndb_scanner.py": FLOOR,
    "vnpatchmanager/vndb_details.py": FLOOR,
    "vnpatchmanager/pictures.py": FLOOR,
    "vnpatchmanager/places.py": FLOOR,
    "vnpatchmanager/file_lock.py": FLOOR,
    "vnpatchmanager/install_lock.py": FLOOR,
    "vnpatchmanager/launch_notice.py": FLOOR,
    "vnpatchmanager/left_copies.py": FLOOR,
    # These sit about 1.5 points below what the suite reached when they were set, because
    # another Python version can differ a little. With more than 91.5% the floor is FLOOR.
    "vnpatchmanager/safe_write.py": 89.0,
    "vnpatchmanager/shortcuts_vdf.py": 89.0,
    "vnpatchmanager/luna.py": 85.0,
    "vnpatchmanager/version.py": 72.0,
    "vnpatchmanager/gui/action_state.py": 89.0,
    "vnpatchmanager/gui/add_page.py": FLOOR,
    "vnpatchmanager/gui/app_window.py": FLOOR,
    "vnpatchmanager/gui/artwork_page.py": FLOOR,
    "vnpatchmanager/gui/closing.py": FLOOR,
    "vnpatchmanager/gui/column_page.py": FLOOR,
    "vnpatchmanager/gui/dialogs.py": 87.0,
    "vnpatchmanager/gui/file_picker.py": FLOOR,
    "vnpatchmanager/gui/game_card.py": FLOOR,
    "vnpatchmanager/gui/games_tab.py": 85.0,
    "vnpatchmanager/gui/icons.py": FLOOR,
    "vnpatchmanager/gui/jobs.py": FLOOR,
    "vnpatchmanager/gui/links.py": FLOOR,
    "vnpatchmanager/gui/navigation.py": 88.0,
    "vnpatchmanager/gui/outcomes.py": FLOOR,
    "vnpatchmanager/gui/outside_changes.py": 88.0,
    "vnpatchmanager/gui/page_layout.py": FLOOR,
    "vnpatchmanager/gui/page_parts.py": FLOOR,
    "vnpatchmanager/gui/page_questions.py": FLOOR,
    "vnpatchmanager/gui/patch_question.py": 84.0,
    "vnpatchmanager/gui/patch_run.py": FLOOR,
    "vnpatchmanager/gui/picker_parts.py": FLOOR,
    "vnpatchmanager/gui/scroll_focus.py": FLOOR,
    "vnpatchmanager/gui/settings_page.py": FLOOR,
    "vnpatchmanager/gui/settings_tab.py": FLOOR,
    "vnpatchmanager/gui/status.py": FLOOR,
    "vnpatchmanager/gui/steam_gate.py": FLOOR,
    "vnpatchmanager/gui/touch.py": 86.0,
    "vnpatchmanager/gui/views/game_detail_view.py": FLOOR,
    "vnpatchmanager/gui/views/poster_card.py": FLOOR,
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
