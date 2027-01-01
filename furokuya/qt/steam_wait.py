"""Steam changes that waited until Steam was closed.

The window applies them once Steam is closed. ``steam_gate`` is what puts a change there, or asks to exit Steam.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import steam_guard
from . import closing, jobs
from .dialogs import notify
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_TEXT_MUTED

logger = logging.getLogger(__name__)


def steam_root(app: Any) -> Optional[Path]:
    scanner = getattr(app, "steam_scanner", None)
    getter = getattr(scanner, "get_steam_root", None)
    if getter is None:
        return None
    try:
        root = getter()
    except Exception:
        return None
    return Path(root) if isinstance(root, (str, Path)) and str(root) else None


def _status(app: Any, text: str, color: str) -> None:
    label = getattr(app, "lbl_status", None)
    if label is not None:
        label.configure(text=text, text_color=color)


def pending_handlers(app: Any, root: Optional[Path]) -> Dict[str, steam_guard.Handler]:
    """Writers for the queue that use the window's own shortcut manager."""
    manager = getattr(app, "non_steam_manager", None)
    writers = steam_guard.default_handlers(root, (lambda: manager) if manager is not None else None)

    def _noting(write: steam_guard.Handler) -> steam_guard.Handler:
        def _write(change: steam_guard.Change) -> Tuple[bool, str]:
            ok, message = write(change)
            if ok:
                app._waiting_change_applied = True
            return ok, message

        return _write

    return {kind: _noting(write) for kind, write in writers.items()}


def show_steam_failures(app: Any) -> bool:
    """Show the waiting Steam changes that failed, here or in the background. True when there were any.

    Each one is shown once: the notice is forgotten when the dialog is up.
    """
    try:
        failures = steam_guard.load_failures()
    except OSError as exc:
        _status(app, str(exc), COLOR_ERROR)
        notify(app, "Pending Steam changes", str(exc), level="error")
        return True
    if not failures:
        return False
    text = f"{len(failures)} pending Steam change(s) failed."
    _status(app, text, COLOR_ERROR)
    lines = [f"{item['change']}: {item['error']}" for item in failures]
    notify(app, "Pending Steam changes", text + "\n\n" + "\n".join(lines), level="error")
    try:
        steam_guard.dismiss_failures([item["id"] for item in failures])
    except OSError as exc:
        logger.error("Could not forget the shown Steam failures: %s", exc)
    return True


def rescan_if_applied(app: Any) -> None:
    """Read the library again when waiting changes were applied."""
    if not getattr(app, "_waiting_change_applied", False):
        return
    app._waiting_change_applied = False
    if getattr(app, "_rescan_pending", False) or not hasattr(app, "refresh_data"):
        return
    jobs.expect_rescan(app, (app.lbl_status.cget("text"), app.lbl_status.cget("text_color")))
    app.refresh_data()


def apply_pending(app: Any) -> None:
    """Apply Steam changes queued while Steam was open, once Steam is closed.

    Also shows what failed since the window was last open, for example in the background.
    """
    try:
        pending = steam_guard.load_pending()
    except OSError as exc:
        logger.error("Could not read pending Steam changes: %s", exc)
        show_steam_failures(app)
        return
    if not pending:
        show_steam_failures(app)
        return
    root = app.steam_scanner.get_steam_root() if hasattr(app, "steam_scanner") else None
    if steam_guard.is_steam_running(steam_root=root):
        app.lbl_status.configure(
            text=f"{len(pending)} Steam change(s) {steam_guard.PENDING_LABEL}.",
            text_color=COLOR_TEXT_MUTED,
        )
        show_steam_failures(app)
        return
    handlers = pending_handlers(app, steam_root(app) if root is None else Path(root) if root else None)

    def _task() -> None:
        error = ""
        applied: List[Dict[str, Any]] = []
        waiting: List[Dict[str, Any]] = []
        try:
            summary = steam_guard.apply_pending_changes(steam_root=root, handlers=handlers)
            applied, waiting = summary["applied"], summary["waiting"]
        except Exception as exc:
            logger.error("Applying pending Steam changes failed: %s", exc, exc_info=True)
            error = f"The pending Steam changes could not be applied: {exc}"

        def _done() -> None:
            lines = [f"Applied {len(applied)} pending Steam change(s)."] if applied else []
            if waiting:
                lines.append(f"{len(waiting)} Steam change(s) still wait. {waiting[0]['reason']}")
            if lines:
                app.lbl_status.configure(
                    text=" ".join(lines), text_color=COLOR_SUCCESS if applied else COLOR_TEXT_MUTED
                )
            if error:
                closing.keep_open(app)
            if not show_steam_failures(app) and error:
                app.lbl_status.configure(text=error, text_color=COLOR_ERROR)
                notify(app, "Pending Steam changes", error, level="error")
            if applied and hasattr(app, "_remount_game_page"):
                app._remount_game_page()
            rescan_if_applied(app)

        app.run_on_main_thread(_done)

    app._job_text = "Applying the Steam changes that waited…"  # nobody asked for it, so the footer keeps its line
    app._start_mutation(_task)
