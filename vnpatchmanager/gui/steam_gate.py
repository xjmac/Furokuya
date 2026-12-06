"""Decide how a Steam config change goes ahead from the GUI.

- Steam closed: the change is written now.
- Desktop Mode, Steam running: nothing is written. The user gets a dialog with
  an "Exit Steam and apply" button. That runs ``steam -shutdown``, waits for
  Steam to exit, then writes.
- Game Mode (Steam always runs): the change is queued. The Decky plugin applies
  it through SteamClient when it is connected and can; otherwise it stays
  pending until Steam is closed and is applied the next time VNPM runs then.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from tkinter import messagebox
from typing import Any, Callable, Mapping, Optional

from .. import steam_guard
from .constants import COLOR_STATUS_RED
from .theme import COLOR_STATUS_PATCHED

logger = logging.getLogger(__name__)

WRITTEN_NOW = "now"
AFTER_SHUTDOWN = "shutdown"
QUEUED = "queued"
CANCELLED = "cancelled"

EXIT_STEAM_BUTTON = "Exit Steam and apply"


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


def ask_exit_steam(app: Any, action: str) -> bool:
    """Dialog with an "Exit Steam and apply" button. True when the user picks it."""
    import customtkinter as ctk

    answer = {"value": False}
    dialog = ctk.CTkToplevel(app)
    dialog.title("Steam is running")
    dialog.transient(app)
    body = (
        f"{action} changes Steam's config files. Steam rewrites those files when it exits, "
        "so VNPM does not change them while Steam is running.\n\n"
        f"{EXIT_STEAM_BUTTON}: VNPM asks Steam to exit, waits for it to close, then applies the change.\n"
        "Cancel: nothing is changed."
    )
    ctk.CTkLabel(dialog, text=body, wraplength=420, justify="left").pack(padx=20, pady=(18, 12))
    buttons = ctk.CTkFrame(dialog, fg_color="transparent")
    buttons.pack(padx=16, pady=(0, 16))

    def _choose(value: bool) -> None:
        answer["value"] = value
        dialog.destroy()

    cancel = ctk.CTkButton(buttons, text="Cancel", command=lambda: _choose(False))
    cancel.pack(side="left", padx=4)
    ctk.CTkButton(buttons, text=EXIT_STEAM_BUTTON, command=lambda: _choose(True)).pack(side="left", padx=4)
    dialog.protocol("WM_DELETE_WINDOW", lambda: _choose(False))
    dialog.bind("<Escape>", lambda _event: _choose(False))
    try:
        dialog.grab_set()
    except Exception:
        pass
    cancel.focus_set()
    app.wait_window(dialog)
    return bool(answer["value"])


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
) -> str:
    """Run ``apply`` on the main thread only while Steam is closed.

    Returns WRITTEN_NOW, AFTER_SHUTDOWN (apply runs once Steam has exited),
    QUEUED or CANCELLED.
    """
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
            if on_cancel is not None:
                on_cancel()
            return CANCELLED
        if on_queued is not None:
            on_queued(entry)
        else:
            _status(app, queued_message(entry), COLOR_STATUS_PATCHED)
        return QUEUED

    if not ask_exit_steam(app, action):
        _status(app, "Steam is running, so nothing was changed.", COLOR_STATUS_RED)
        if on_cancel is not None:
            on_cancel()
        return CANCELLED

    _status(app, "Waiting for Steam to exit…", "gray")

    def _wait() -> None:
        try:
            stopped, message = steam_guard.shutdown_steam(steam_root=steam_root)
        except Exception as exc:
            logger.error("Stopping Steam failed: %s", exc, exc_info=True)
            stopped, message = False, str(exc)

        def _after() -> None:
            if stopped:
                apply()
                return
            _status(app, message, COLOR_STATUS_RED)
            messagebox.showerror("Steam is still running", message, parent=app)
            if on_cancel is not None:
                on_cancel()

        app.run_on_main_thread(_after)

    threading.Thread(target=_wait, name="VNPMSteamShutdown", daemon=True).start()
    return AFTER_SHUTDOWN
