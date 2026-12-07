"""Decide how a Steam config change goes ahead from the GUI.

- Steam closed: the change is written now.
- Desktop Mode, Steam running: nothing is written. An in-window dialog (pad,
  keyboard or mouse) offers "Exit Steam and apply". That runs
  ``steam -shutdown``, shows "Waiting for Steam to exit" with a Stop waiting
  button, and writes once Steam has exited.
- Game Mode (Steam always runs): the change is queued. The Decky plugin applies
  it through SteamClient when it is connected and can; otherwise it stays
  pending until Steam is closed and is applied the next time VNPM runs then.

While the dialog asks or waits, every other Steam change and game action is
refused with a footer note (one Steam shutdown at a time).
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .. import steam_guard
from . import dialogs
from .action_state import WAITING_FOR_STEAM_MESSAGE
from .constants import COLOR_STATUS_RED
from .theme import COLOR_STATUS_PATCHED

logger = logging.getLogger(__name__)

WRITTEN_NOW = "now"
ASKING = "asking"
QUEUED = "queued"
CANCELLED = "cancelled"
BUSY = "busy"
# Kept for callers that still compare with it: the change runs after Steam exits.
AFTER_SHUTDOWN = ASKING

EXIT_STEAM_BUTTON = "Exit Steam and apply"
STOP_WAITING_BUTTON = "Stop waiting"


def _steam_root(app: Any) -> Optional[Path]:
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


def steam_wait_active(app: Any) -> bool:
    """True while the Exit Steam dialog asks, or VNPM waits for Steam to exit."""
    return bool(getattr(app, "_steam_gate_busy", False))


def ask_exit_steam(app: Any, action: str, on_answer: Callable[[bool], None], *, host: Any = None) -> Any:
    """In-window dialog with an "Exit Steam and apply" button.

    ``on_answer(True)`` when the user picks it; Cancel or B answers False.
    """
    body = (
        f"{action} changes Steam's config files. Steam rewrites those files when it exits, "
        "so VNPM does not change them while Steam is running.\n\n"
        f"{EXIT_STEAM_BUTTON}: VNPM asks Steam to exit, waits for it to close, then applies the change.\n"
        "Cancel: nothing is changed."
    )
    return dialogs.confirm(
        app, "Steam is running", body, on_answer, yes_text=EXIT_STEAM_BUTTON, no_text="Cancel", host=host
    )


def show_waiting(app: Any, on_stop: Callable[[], None], *, host: Any = None) -> Any:
    """In-window "Waiting for Steam to exit" note with a Stop waiting button."""
    return dialogs.choose(
        app,
        "Waiting for Steam to exit",
        "VNPM asked Steam to exit and applies the change once Steam has closed.\n"
        f"{STOP_WAITING_BUTTON}: nothing is changed.",
        [(STOP_WAITING_BUTTON, "stop")],
        lambda _value: on_stop(),
        cancel_value="stop",
        host=host,
    )


def queued_message(change: Mapping[str, Any]) -> str:
    what = steam_guard.describe_change(change)
    if steam_guard.plugin_can_apply(str(change.get("kind"))):
        return f"{what}: sent to Steam through the Decky plugin (until it confirms, it is {steam_guard.PENDING_LABEL})."
    return f"{what}: {steam_guard.PENDING_LABEL}."


def gate_steam_write(
    app: Any,
    change: Mapping[str, Any],
    apply: Callable[[], None],
    *,
    action: str,
    on_queued: Optional[Callable[[Mapping[str, Any]], None]] = None,
    on_cancel: Optional[Callable[[], None]] = None,
    host: Any = None,
) -> str:
    """Run ``apply`` on the main thread only while Steam is closed.

    Returns WRITTEN_NOW, ASKING (the Exit Steam dialog is open; ``apply`` runs
    once Steam has exited, ``on_cancel`` if the user declines or stops
    waiting), QUEUED, CANCELLED, or BUSY (another change is already waiting
    for Steam; nothing is done).
    """

    def _cancelled() -> None:
        if on_cancel is not None:
            on_cancel()

    if steam_wait_active(app):
        _status(app, WAITING_FOR_STEAM_MESSAGE, COLOR_STATUS_RED)
        _cancelled()
        return BUSY

    steam_root = _steam_root(app)
    if not steam_guard.is_steam_running(steam_root=steam_root):
        apply()
        return WRITTEN_NOW

    if steam_guard.is_game_mode():
        try:
            entry = steam_guard.queue_change(change)
        except (OSError, ValueError) as exc:
            logger.error("Could not queue the Steam change: %s", exc, exc_info=True)
            _status(app, f"Steam is running and the change could not be queued: {exc}", COLOR_STATUS_RED)
            _cancelled()
            return CANCELLED
        if on_queued is not None:
            on_queued(entry)
        else:
            _status(app, queued_message(entry), COLOR_STATUS_PATCHED)
        return QUEUED

    def _release() -> None:
        app._steam_gate_busy = False

    def _wait_for_steam() -> None:
        state = {"stopped": False}
        _status(app, "Waiting for Steam to exit…", "gray")

        def _stop() -> None:
            state["stopped"] = True
            _release()
            _status(app, "Stopped waiting for Steam, so nothing was changed.", COLOR_STATUS_RED)
            _cancelled()

        waiting = show_waiting(app, _stop, host=host)

        def _wait() -> None:
            try:
                stopped, message = steam_guard.shutdown_steam(steam_root=steam_root)
            except Exception as exc:
                logger.error("Stopping Steam failed: %s", exc, exc_info=True)
                stopped, message = False, str(exc)

            def _after() -> None:
                if state["stopped"]:
                    logger.info("Steam shutdown ended after the user stopped waiting; the change was not applied")
                    return
                _release()
                if waiting is not None:
                    waiting.close()
                if stopped:
                    apply()
                    return
                _status(app, message, COLOR_STATUS_RED)
                dialogs.notify(app, "Steam is still running", message, level="error", host=host)
                _cancelled()

            app.run_on_main_thread(_after)

        threading.Thread(target=_wait, name="VNPMSteamShutdown", daemon=True).start()

    def _answered(exit_steam: bool) -> None:
        if not exit_steam:
            _release()
            _status(app, "Steam is running, so nothing was changed.", COLOR_STATUS_RED)
            _cancelled()
            return
        _wait_for_steam()

    # Held from the question until the change is written or given up.
    app._steam_gate_busy = True
    try:
        ask_exit_steam(app, action, _answered, host=host)
    except Exception:
        _release()
        raise
    return ASKING
