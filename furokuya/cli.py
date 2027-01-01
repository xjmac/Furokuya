"""
Command-line interface (CLI) and execution router for Furokuya.
"""

import argparse
import gc
import logging
import os
import sys
from pathlib import Path
from typing import Optional, List

from .version import get_version


# Exit code of ``--list`` when the patch folder could not be read, at least not all of
# it. The list was printed, but patches can be missing in it. 1 is any other failure
# and 2 a mistyped command line; ``--daemon`` has codes of its own (``background``).
EXIT_PATCH_FOLDER_UNREADABLE = 3
# Furokuya's own folder in the home folder cannot be made or used. ``--daemon`` ends with
# the same number then (``background.EXIT_NO_USER_FOLDER``).
EXIT_NO_USER_FOLDER = 12


def _error(message: str) -> None:
    print(message, file=sys.stderr)


def __getattr__(name: str):
    # VERSION runs git, so it is looked up on first use, not on import.
    if name == "VERSION":
        value = get_version()
        globals()["VERSION"] = value
        return value
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


def _no_display(error: Exception) -> bool:
    """For the old window: true when Tk could not open the window at all, and not for a fault of the window itself."""
    import tkinter

    return isinstance(error, tkinter.TclError) and any(
        reason in str(error) for reason in ("no display name", "couldn't connect to display")
    )


def setup_logging(debug: bool = False):
    """Configures root logger with appropriate formatting and log level."""
    level = logging.DEBUG if debug else logging.INFO
    log_format = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    # furokuya.log spans many sessions, so the stamp carries the date too.
    logging.basicConfig(level=level, format=log_format, datefmt="%Y-%m-%d %H:%M:%S")


def _require_cache_folder(*, covers: bool = False) -> None:
    """End Furokuya with one sentence when its cache folder, and with ``covers`` that of the pictures, cannot be used."""
    from .utils import ensure_private_cache_dir
    from .vndb_scanner import VNDBScanner

    folder = VNDBScanner.CACHE_FILE.parent
    try:
        ensure_private_cache_dir(folder)
        if covers:
            from .cover_art_manager import CoverArtManager

            folder = CoverArtManager.CACHE_DIR
            folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _error(
            f"Error: Furokuya cannot use its folder {folder} ({exc.strerror or exc}). "
            f"Check that your home folder (HOME is {os.environ.get('HOME', 'not set')}) exists and that you can write to it."
        )
        sys.exit(EXIT_NO_USER_FOLDER)


def cmd_list_games(args) -> int:
    """Scans and prints detected visual novels in the terminal. Returns the exit code."""
    from .steam_scanner import SteamScanner
    from .vndb_scanner import VNDBScanner
    from .config_manager import ConfigManager
    from .patch_repository import PatchRepository
    from .patch_execution import PatchExecutionEngine
    from .scan_status import FAILED, PARTIAL

    _require_cache_folder()
    cm = ConfigManager()
    if cm.load_warning:
        _error(cm.load_warning)
    repo = PatchRepository(cm)
    try:
        repo.refresh_patches()
    except Exception as exc:  # the games are listed all the same, and ``scan_status`` says why
        logging.getLogger(__name__).error("The patch scan failed: %s", exc)

    scanner = SteamScanner()
    owned_games = scanner.get_owned_games()

    vndb = VNDBScanner()
    cached_vndb = vndb.get_cached_vns()

    print(f"\n--- Visual Novel Library Scan ({len(owned_games)} Steam games examined) ---")
    matched = 0
    for app_id, gdata in sorted(owned_games.items(), key=lambda x: x[1].get("name", "").lower()):
        vn_info = cached_vndb.get(app_id, {})
        has_repo_patch = app_id in repo.available_patches
        has_vndb_18 = vn_info.get("has_18plus_en_patch", False)

        if has_repo_patch or has_vndb_18 or vn_info.get("is_vn"):
            matched += 1
            is_installed = bool(gdata.get("is_installed", False)) and bool(gdata.get("path"))
            try:
                is_patched = is_installed and PatchExecutionEngine.get_patch_status(gdata["path"], repo.available_patches.get(app_id), vn_info)
            except Exception as exc:  # one game must not hide the others
                logging.getLogger(__name__).error("Could not read the state of app %s: %s", app_id, exc)
                is_patched = False

            status_tags = []
            if is_patched:
                status_tags.append("[Patched]")
            elif has_repo_patch:
                status_tags.append("[Patch Ready]")
            elif any(question["answer"] is None for question in repo.questions_for(app_id)):
                status_tags.append("[Patch?]")
            elif has_vndb_18:
                status_tags.append("[18+ on VNDB]")

            if not is_installed:
                status_tags.append("[Uninstalled]")

            rating = vn_info.get("rating")
            rating_str = f" ★{rating:.1f}" if rating else ""
            status_display = " ".join(status_tags) if status_tags else "[Vanilla]"
            name = (
                (gdata.get("name") if gdata.get("name") and not gdata.get("name", "").startswith("Steam App #") else None)
                or vn_info.get("steam_title")
                or vn_info.get("vn_title")
                or f"App #{app_id}"
            )
            print(f"  {app_id:>8} | {status_display:<24} | {name}{rating_str}")

    print(f"\nTotal visual novels found: {matched}")
    status = repo.scan_status
    for line in ([status.message] if status.message not in status.warnings else []) + list(status.warnings):
        if line:
            print(f"Patch folder: {line}")
    print()
    if not owned_games and scanner.get_steam_root() is None:
        _error("Error: Steam was not found, so there are no games to list.")
        return 1
    return EXIT_PATCH_FOLDER_UNREADABLE if status.state in (FAILED, PARTIAL) else 0


def cmd_export_licenses(args) -> int:
    """Extracts AppIDs from a console dump and exports translated game names."""
    from .license_export import export_license_names

    return export_license_names(Path(args.export_licenses), Path(args.output_file or "my_steam_games.txt"))


def cmd_sync_vndb(args) -> int:
    """Force-refreshes the local VNDB database snapshot from query.vndb.org. Returns the exit code."""
    from .vndb_scanner import VNDBScanner

    _require_cache_folder()
    print("Syncing latest VNDB visual novel index (this may take 2-4 seconds)...")
    vndb = VNDBScanner()
    success = vndb.sync_vndb_snapshot(force=True)
    if not success:
        _error("Error: VNDB sync failed or was unavailable. What Furokuya knew before stays in use.")
        return 1
    print("VNDB snapshot sync completed successfully!")
    return 0


def _favor_the_window() -> None:
    """Keep the window quick while a scan works in another thread.

    Python lets the other threads run whenever the window calls Qt, often for one screen, and it then waits this
    long until it goes on. The standard is 5 ms. The list of all visual novels, which stays in memory anyway, is
    kept from the garbage collector: a look through it stops everything for a tenth of a second on a Deck.
    """
    sys.setswitchinterval(0.0005)
    gc.freeze()


def _refresh_wrappers() -> None:
    """What Steam starts games through was written by the Furokuya that switched it on, perhaps an old one."""
    from . import game_starter, luna

    luna.refresh_wrapper()
    game_starter.refresh()


_NO_DISPLAY = (
    "Error: Furokuya cannot open its window because there is no display ({}). "
    "\"furokuya --list\" and \"furokuya --daemon\" work without one."
)


def _say_in_a_window(message: str) -> None:
    """Game Mode has no terminal. This small window needs nothing that is not in Python itself."""
    if not sys.stderr.isatty():
        from .launch_notice import build_text, show

        show(build_text(message))


def _open_window() -> int:
    """The window, until it is closed. Returns the exit code."""
    from .qt import display

    _require_cache_folder(covers=True)
    no_display = display.display_problem()
    problem = None if no_display else display.qt_problem()
    if problem:
        _error(f"Error: {problem}")
        _say_in_a_window(problem)
        return 1
    logging.getLogger(__name__).info("Furokuya %s starting the GUI", get_version())
    _refresh_wrappers()
    if no_display:
        _error(_NO_DISPLAY.format(no_display))
        return 1
    from .qt.app import run

    return run()


def _open_old_window() -> None:
    """The window made with Tk, as it was up to 0.5.0."""
    try:
        _require_cache_folder(covers=True)  # first: customtkinter has lines of its own about such a home folder
        import customtkinter as ctk
        ctk.set_appearance_mode("Dark")
        ctk.set_default_color_theme("blue")
    except ImportError as e:
        _error(f"Error: Could not launch GUI ({e}).")
        if "_tkinter" in str(e) or "tkinter" in str(e):
            _error("Notice: System Tkinter support is missing. Make sure python-tk / tk is installed.")
        else:
            _error("Make sure dependencies are installed: pip install -r requirements.txt")
        sys.exit(1)

    logging.getLogger(__name__).info("Furokuya %s starting the old GUI", get_version())
    from .gui import FurokuyaApp
    from .gui.closing import close_on_signals
    _refresh_wrappers()
    try:
        app = FurokuyaApp()
    except Exception as exc:
        if not _no_display(exc):
            raise
        _error(_NO_DISPLAY.format(exc))
        sys.exit(1)
    restore_signals = close_on_signals(app)
    _favor_the_window()
    try:
        app.mainloop()
    finally:
        restore_signals()
    if app.after_closing is not None:
        app.after_closing()  # an update goes on, and this program does not


def main(argv: Optional[List[str]] = None):
    VERSION = get_version()
    parser = argparse.ArgumentParser(
        prog="furokuya",
        description=f"Furokuya v{VERSION} - visual novel patch manager for Linux & Steam Deck"
    )
    parser.add_argument("--version", "-V", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("--debug", "-d", action="store_true", help="Enable verbose debug logging")
    parser.add_argument("--tk", action="store_true", help="Open the old window, as it was up to 0.5.0 (no longer supported)")
    modes = parser.add_argument_group("without a window (one at a time)").add_mutually_exclusive_group()
    modes.add_argument("--list", "-l", action="store_true", help="List detected visual novels and patch statuses; exit code 3 when the patch folder could not be read completely")
    modes.add_argument("--daemon", "--service", action="store_true", help="Run in the background and apply waiting changes as soon as Steam is closed (install.sh sets this up)")
    modes.add_argument("--sync-vndb", action="store_true", help="Force-sync the VNDB online database snapshot")
    modes.add_argument("--export-licenses", nargs="?", const="raw_licenses.txt", metavar="FILE", help="Extract AppIDs from raw_licenses.txt and export names")
    parser.add_argument("--output-file", "-o", metavar="FILE", help="Output file for --export-licenses (default: my_steam_games.txt)")

    args = parser.parse_args(argv)
    # A mistake must never end in a window that a script waits for.
    if args.export_licenses is not None and not args.export_licenses.strip():
        parser.error("--export-licenses: the file name is empty")
    if args.output_file is not None:
        if args.export_licenses is None:
            parser.error("--output-file only goes with --export-licenses")
        if not args.output_file.strip():
            parser.error("--output-file: the file name is empty")
    setup_logging(args.debug)

    code = 0
    if args.daemon:
        from .background import run
        _refresh_wrappers()
        code = run()
    elif args.list:
        code = cmd_list_games(args)
    elif args.sync_vndb:
        code = cmd_sync_vndb(args)
    elif args.export_licenses is not None:
        code = cmd_export_licenses(args)
    elif args.tk:
        _open_old_window()
    else:
        code = _open_window()
    if code:
        sys.exit(code)


if __name__ == "__main__":
    main()
