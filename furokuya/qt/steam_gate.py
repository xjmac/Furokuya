"""Decide how a Steam config change goes ahead from the GUI.

- Steam closed: the change is written now, after the ones that still wait in
  the queue (``write_in_order``).
- Desktop Mode, Steam running: nothing is written. An in-window dialog (pad,
  keyboard or mouse) offers "Exit Steam and apply". That runs
  ``steam -shutdown``, shows "Waiting for Steam to exit" with a Stop waiting
  button, and writes once Steam has exited.
- Game Mode (Steam always runs): the change is queued. The Decky plugin applies
  it through SteamClient when it is connected and can; otherwise it stays
  pending until Steam is closed. The daemon and an open window then apply it within seconds.

While the dialog asks or waits, every other Steam change and game action is
refused with a footer note (one Steam shutdown at a time).
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from .. import steam_guard
from . import dialogs
from .action_state import WAITING_FOR_STEAM_MESSAGE
from .closing import steam_wait_active
from .steam_wait import _status, pending_handlers, rescan_if_applied, show_steam_failures
from .steam_wait import steam_root as _steam_root
from .theme import COLOR_ERROR, COLOR_SUCCESS, COLOR_TEXT_MUTED

logger = logging.getLogger(__name__)

WRITTEN_NOW = "now"
ASKING = "asking"
QUEUED = "queued"
CANCELLED = "cancelled"
BUSY = "busy"
FAILED = "failed"

EXIT_STEAM_BUTTON = "Exit Steam and apply"
STOP_WAITING_BUTTON = "Stop waiting"


def steam_can_change(steam_root: Optional[Path], change: Mapping[str, Any]) -> bool:
    """Whether to try the Steam that runs first. Not while an older change for this shortcut waits."""
    try:
        if not steam_guard.is_steam_running(steam_root=steam_root):
            return False
        if steam_guard.shortcut_waits(change):
            logger.info("The running Steam is not asked: an older change for %s waits", change.get("app_name"))
            return False
        return True
    except (OSError, ValueError) as exc:
        logger.warning("Could not tell whether the running Steam can change a game: %s", exc)
        return False


def ask_exit_steam(
    app: Any, action: str, on_answer: Callable[[bool], None], *, why: str = ""
) -> Any:
    """In-window dialog with an "Exit Steam and apply" button. ``why`` is what kept the running Steam from doing it.

    ``on_answer(True)`` when the user picks it; Cancel or B answers False.
    """
    body = (f"{why}\n\n" if why else "") + (
        f"{action} changes Steam's config files. Steam rewrites those files when it exits, "
        "so Furokuya does not change them while Steam is running.\n\n"
        f"{EXIT_STEAM_BUTTON}: Furokuya asks Steam to exit, waits for it to close, then applies the change.\n"
        "Cancel: nothing is changed."
    )
    return dialogs.confirm(
        app, "Steam is running", body, on_answer, yes_text=EXIT_STEAM_BUTTON, no_text="Cancel"
    )


def show_waiting(app: Any, on_stop: Callable[[], None]) -> Any:
    """In-window "Waiting for Steam to exit" note with a Stop waiting button."""
    return dialogs.choose(
        app,
        "Waiting for Steam to exit",
        "Furokuya asked Steam to exit and applies the change once Steam has closed.\n"
        f"{STOP_WAITING_BUTTON}: nothing is changed, but Steam may still close.",
        [(STOP_WAITING_BUTTON, "stop")],
        lambda _value: on_stop(),
        cancel_value="stop",
    )


def queued_message(change: Mapping[str, Any]) -> str:
    what = steam_guard.describe_change(change)
    if steam_guard.plugin_can_apply(str(change.get("kind"))):
        return f"{what}: sent to Steam through the Decky plugin (until it confirms, it is {steam_guard.PENDING_LABEL})."
    return f"{what}: {steam_guard.PENDING_LABEL}."


def write_in_order(app: Any, change: Mapping[str, Any], write: Callable[[], bool]) -> None:
    """On a worker thread: apply what waits in the queue, then run ``write`` for the newer ``change``.

    ``write`` says whether it worked. Raises when the older changes cannot be
    applied now; ``write`` has not run then. Either way
    ``finish_steam_change`` belongs after it, on the main thread.
    """
    steam_root = _steam_root(app)
    steam_guard.write_in_order(change, write, steam_root=steam_root, handlers=pending_handlers(app, steam_root))


def finish_steam_change(app: Any) -> None:
    """On the main thread, after ``write_in_order``: what the older waiting changes leave to do."""
    show_steam_failures(app)
    rescan_if_applied(app)


def gate_steam_write(
    app: Any,
    change: Mapping[str, Any],
    apply: Callable[[], None],
    *,
    action: str,
    on_queued: Optional[Callable[[Mapping[str, Any]], None]] = None,
    on_cancel: Optional[Callable[[], None]] = None,
    more: Sequence[Mapping[str, Any]] = (),
    why: str = "",
) -> str:
    """Run ``apply`` on the main thread only while Steam is closed.

    ``more`` are changes that go the same way as ``change``, with one answer.
    ``why`` says what kept the running Steam from making the change, for the question and the log.

    Returns WRITTEN_NOW, ASKING (the Exit Steam dialog is open; ``apply`` runs
    once Steam has exited, ``on_cancel`` if the user declines or stops
    waiting), QUEUED, CANCELLED, or BUSY (another change is already waiting
    for Steam; nothing is done).
    """

    def _cancelled() -> None:
        if on_cancel is not None:
            on_cancel()

    if steam_wait_active(app):
        _status(app, WAITING_FOR_STEAM_MESSAGE, COLOR_ERROR)
        _cancelled()
        return BUSY

    steam_root = _steam_root(app)
    if not steam_guard.is_steam_running(steam_root=steam_root):
        apply()
        return WRITTEN_NOW

    logger.info("%s needs Steam to be closed. %s", action, why or "The running Steam cannot make this change.")
    if steam_guard.is_game_mode():
        try:
            entry = [steam_guard.queue_change(each, steam_root=steam_root) for each in (change, *more)][0]
        except (OSError, ValueError) as exc:
            logger.error("Could not queue the Steam change: %s", exc, exc_info=True)
            _status(app, f"Steam is running and the change could not be queued: {exc}", COLOR_ERROR)
            _cancelled()
            return CANCELLED
        app._seen_waiting = None  # see outside.forget_waiting
        if on_queued is not None:
            on_queued(entry)
        else:
            _status(app, queued_message(entry), COLOR_SUCCESS)
        return QUEUED

    def _release() -> None:
        app._steam_gate_busy = False

    def _give_up_with(dialog: Any, give_up: Callable[[], None]) -> None:
        """Closing the window gives the change up like the dialog's own button, but asks first (``closing``)."""

        def _cancel() -> None:
            if dialog is not None:
                dialog.close()
            give_up()

        app._steam_gate_cancel = _cancel

    def _wait_for_steam() -> None:
        stop = threading.Event()
        _status(app, "Waiting for Steam to exit…", COLOR_TEXT_MUTED)

        def _stop() -> None:
            stop.set()
            _release()
            _status(app, steam_guard.STOPPED_WAITING_MESSAGE, COLOR_ERROR)
            _cancelled()

        waiting = show_waiting(app, _stop)
        _give_up_with(waiting, _stop)

        def _wait() -> None:
            try:
                stopped, message = steam_guard.shutdown_steam(steam_root=steam_root, stop=stop)
            except Exception as exc:
                logger.error("Stopping Steam failed: %s", exc, exc_info=True)
                stopped, message = False, str(exc)

            def _after() -> None:
                if stop.is_set():
                    logger.info("Steam shutdown ended after the user stopped waiting; the change was not applied")
                    return
                _release()
                if waiting is not None:
                    waiting.close()
                if stopped:
                    apply()
                    return
                _status(app, message, COLOR_ERROR)
                dialogs.notify(app, "Steam is still running", message, level="error")
                _cancelled()

            app.run_on_main_thread(_after)

        threading.Thread(target=_wait, name="FurokuyaSteamShutdown", daemon=True).start()

    def _answered(exit_steam: bool) -> None:
        if not exit_steam:
            _release()
            _status(app, "Steam is running, so nothing was changed.", COLOR_ERROR)
            _cancelled()
            return
        _wait_for_steam()

    # Held from the question until the change is written or given up.
    app._steam_gate_busy = True
    app._steam_gate_action = action
    try:
        _give_up_with(ask_exit_steam(app, action, _answered, why=why), lambda: _answered(False))
    except Exception:
        _release()
        raise
    return ASKING
