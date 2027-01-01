"""Notices what another Furokuya (a second window, or the one in the background) changed while the window is open.

When the window gets the focus, and every half minute, a worker thread
looks at two small things: whether Steam changes that waited are gone from the
queue, and the change times of the files a patch or restore leaves in a game
folder. Only when one of them differs is the library, or the status of those
games, read again.

While Steam changes wait, a thread also looks every other second whether Steam
is closed, and the window then applies them itself.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, List, Optional, Tuple

from .. import steam_guard
from ..backup_manager import BackupManager
from . import jobs
from .closing import steam_wait_active
from .steam_wait import show_steam_failures
from .theme import COLOR_SUCCESS

logger = logging.getLogger(__name__)

INTERVAL_MS = 30_000
WAITING_MS = 2_000
_MIN_SECONDS_BETWEEN = 5.0

APPLIED_MESSAGE = "Steam changes that waited were applied in the background."

Stamp = Tuple[int, ...]


def _changed_at(path: Any) -> int:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def game_stamp(install_path: Any) -> Stamp:
    """Differs after a patch or restore of this game."""
    return tuple(
        _changed_at(os.path.join(install_path, name)) for name in (BackupManager.TRACKING_FILE_NAME, ".backup")
    )


def note_waiting(app: Any) -> None:
    """Worker thread: remember which Steam changes wait now."""
    app._waiting_file_stamp = _changed_at(steam_guard.pending_file())
    try:
        app._seen_waiting = frozenset(str(change["id"]) for change in steam_guard.load_pending())
    except OSError as exc:
        logger.warning("Could not read the waiting Steam changes: %s", exc)
        app._seen_waiting = None


def forget_waiting(app: Any) -> None:
    """The window itself changed the queue: the next look only notes what is there."""
    app._seen_waiting = None


def start(app: Any) -> None:
    """The half-minute look, and the look every other second while Steam changes wait.

    Only the real start calls this. A window opened for a test does not.
    """

    def _tick() -> None:
        check(app)
        app.after(INTERVAL_MS, _tick)

    app.after(INTERVAL_MS, _tick)

    def _look_at_steam() -> None:
        apply_when_closed(app)
        app.after(WAITING_MS, _look_at_steam)

    app.after(WAITING_MS, _look_at_steam)


def apply_when_closed(app: Any) -> None:
    """Main thread: apply the waiting Steam changes, once each time Steam is closed."""
    if _busy(app) or jobs.closing(app) or getattr(app, "_looking_at_steam", False) or not os.path.lexists(steam_guard.pending_file()):
        return
    app._looking_at_steam = True

    def _look() -> None:
        ready = False
        try:
            ready = bool(steam_guard.load_pending()) and steam_guard.changes_ready(steam_root_of(app))
        except OSError as exc:
            logger.debug("Could not read the waiting Steam changes: %s", exc)
        app.run_on_main_thread(_looked, ready)

    def _looked(ready: bool) -> None:
        app._looking_at_steam = False
        if not ready:
            app._tried_when_closed = False
        elif not getattr(app, "_tried_when_closed", False) and not _busy(app):
            app._tried_when_closed = True  # one that goes wrong is not tried, and told, every other second
            app._apply_pending_steam_changes()

    threading.Thread(target=_look, name="FurokuyaWaitingChanges", daemon=True).start()


def steam_root_of(app: Any) -> Any:
    from .steam_wait import steam_root

    return steam_root(app)


def _busy(app: Any) -> bool:
    """While the window works on something itself, its own rescan follows."""
    return bool(jobs.running(app) or app._scan_running or app._rescan_pending or steam_wait_active(app))


def check(app: Any) -> None:
    """Main thread: look in the background, unless the window is busy or has just looked."""
    now = time.monotonic()
    games = app._all_supported_games
    if _busy(app) or not games or now - getattr(app, "_outside_checked", -_MIN_SECONDS_BETWEEN) < _MIN_SECONDS_BETWEEN:
        return
    app._outside_checked = now
    seen, file_stamp = getattr(app, "_seen_waiting", None), getattr(app, "_waiting_file_stamp", None)
    stamps = [(key, games[key].get("path"), stamp) for key, stamp in list(app._status_stamps.items()) if key in games]

    def _look() -> None:
        try:
            app.non_steam_manager.settle_hiding()
        except Exception as exc:
            logger.warning("Could not tell Steam which games it should hide: %s", exc)
        applied = False
        if seen is None or _changed_at(steam_guard.pending_file()) != file_stamp:
            note_waiting(app)
            now_waiting = app._seen_waiting
            applied = seen is not None and now_waiting is not None and bool(seen - now_waiting)
        changed = [key for key, path, stamp in stamps if path and game_stamp(path) != stamp]
        if applied or changed:
            app.run_on_main_thread(lambda: _read_again(app, applied, changed))

    threading.Thread(target=_look, daemon=True).start()


def _read_again(app: Any, applied: bool, changed: List[str]) -> None:
    if _busy(app):
        return
    message: Optional[str] = None
    if applied:
        message = None if show_steam_failures(app) else APPLIED_MESSAGE
    elif len(changed) == 1:
        message = f"{app._all_supported_games[changed[0]].get('name', 'A game')} was changed in the background."
    else:
        message = f"{len(changed)} games were changed in the background."
    jobs.expect_rescan(app, (message, COLOR_SUCCESS) if message else None)
    if applied:
        app.refresh_data()
    else:
        app._refresh_status(changed)
