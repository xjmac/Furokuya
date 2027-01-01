"""Furokuya without a window: applies the Steam changes that wait, as soon as Steam is closed.

``furokuya --daemon`` runs this. ``install.sh`` has systemd start it with the session, so that closing Steam and
starting it again is enough for a change, also while no window is open. An open window looks for itself (``qt/outside.py``).
Nothing talks to it: what waits is in the file of ``steam_guard``.
"""

from __future__ import annotations

import logging
import os
import select
import signal
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional

from . import steam_guard
from .file_lock import file_lock
from .utils import ensure_private_cache_dir

logger = logging.getLogger(__name__)

LOCK_FILE = Path.home() / ".cache" / "furokuya" / "background.lock"

# Exit codes. Python itself ends with 1 after a crash and with 2 after a mistyped
# option, and systemd has names of its own for 3 to 7.
EXIT_ALREADY_RUNNING = 10
EXIT_REFUSED_ROOT = 11
EXIT_NO_USER_FOLDER = 12

# How often it looks. Often, so that closing Steam and starting it again is enough.
# While nothing waits, it only reads one small file.
CHECK_SECONDS = 2.0
# It starts with the session, just like Steam: the first look comes when a Steam
# that starts at login is up and can be seen.
FIRST_CHECK_SECONDS = 60.0
# ``is_running`` holds the lock for a moment, which must not keep a new one from starting.
_LOCK_WAIT_SECONDS = 1.0

ROOT_REFUSAL_MESSAGE = (
    "Furokuya does not run in the background as root: it would look for root's Steam and leave files behind that "
    "the user cannot change. Start it as the desktop user instead (systemctl --user start furokuya.service)."
)


def is_running() -> bool:
    """Whether what waits is applied without a window, too."""
    if not LOCK_FILE.exists():
        return False
    with file_lock(LOCK_FILE, 0) as free:
        return not free


def _steam_root() -> Optional[Path]:
    from .steam_scanner import SteamScanner

    return SteamScanner.get_steam_root()


def apply_waiting_changes(steam_root: Optional[Path]) -> Dict[str, Any]:
    """Apply what waits. Does nothing while Steam runs."""

    def _manager() -> Any:
        from .config_manager import ConfigManager
        from .cover_art_manager import CoverArtManager
        from .non_steam_manager import NonSteamManager
        from .vndb_scanner import VNDBScanner

        # Made for each time: a window may have changed the settings or learned from VNDB since.
        config = ConfigManager()
        return NonSteamManager(
            steam_root=steam_root,
            vndb_scanner=VNDBScanner(),
            cover_manager=CoverArtManager(art_settings=lambda: config.config),
            config_manager=config,
        )

    summary = steam_guard.apply_pending_changes(
        steam_root=steam_root, handlers=steam_guard.default_handlers(steam_root, _manager)
    )
    for item in summary["applied"]:
        logger.info("Applied: %s", item["change"])
    for item in summary["failed"]:
        logger.error("Failed: %s: %s", item["change"], item["error"])
    return summary


def watch(wait: Callable[[float], bool]) -> None:
    """Look again and again. ``wait`` sleeps so many seconds, and is true as soon as this has to end."""
    delay, told = FIRST_CHECK_SECONDS, ""
    while not wait(delay):
        delay = CHECK_SECONDS
        try:
            if steam_guard.load_pending():  # most of the time there is nothing, and no need to look for Steam
                steam_root = _steam_root()
                if steam_guard.changes_ready(steam_root):
                    apply_waiting_changes(steam_root)
            told = ""
        except Exception as exc:
            if str(exc) != told:  # not the same line every time
                logger.error("Could not apply the waiting Steam changes: %s", exc)
            told = str(exc)


@contextmanager
def _until_a_signal() -> Iterator[Callable[[float], bool]]:
    """What ``watch`` waits with. SIGTERM, SIGINT and SIGHUP end the waiting, and never a change that is being made."""
    asked, ask = os.pipe()
    os.set_blocking(ask, False)

    def _on_signal(_signum: int, _frame: Any) -> None:
        try:
            os.write(ask, b".")
        except BlockingIOError:
            pass  # asked often enough

    previous: Dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            if signum == signal.SIGHUP and signal.getsignal(signum) == signal.SIG_IGN:
                continue  # started with nohup: it is meant to outlive the terminal
            previous[signum] = signal.signal(signum, _on_signal)
    try:
        yield lambda seconds: bool(select.select([asked], [], [], seconds)[0])
    finally:
        for restored, handler in previous.items():
            signal.signal(restored, handler)
        os.close(asked)
        os.close(ask)


def run(euid: Optional[int] = None) -> int:
    """Stay until a signal comes. Returns the exit code."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    if (os.geteuid() if euid is None else euid) == 0:
        logger.error("%s", ROOT_REFUSAL_MESSAGE)
        return EXIT_REFUSED_ROOT
    try:
        ensure_private_cache_dir(LOCK_FILE.parent)
    except OSError as exc:
        logger.error("Furokuya cannot use the folders of this user (HOME is %s): %s", os.environ.get("HOME", "not set"), exc)
        return EXIT_NO_USER_FOLDER
    with _until_a_signal() as wait, file_lock(LOCK_FILE, _LOCK_WAIT_SECONDS) as mine:
        if not mine:
            logger.error("Furokuya already runs in the background")
            return EXIT_ALREADY_RUNNING
        logger.info("Furokuya runs in the background and applies Steam changes that wait")
        watch(wait)
        logger.info("Furokuya no longer runs in the background")
    return 0
