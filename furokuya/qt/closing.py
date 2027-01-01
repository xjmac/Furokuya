"""Closing the window when a signal arrives.

The first SIGTERM, SIGINT or SIGHUP plans a close and lets a running job finish.
A second SIGTERM or SIGINT, at least a second later, ends the process at once.
SIGHUP is never that second signal. The Qt loop is woken with a socket,
because Python runs a signal handler only when Python itself is running.
"""

from __future__ import annotations

import logging
import signal
import socket
import time
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QSocketNotifier, Slot

from . import jobs
from .errors import report
from .theme import COLOR_TEXT_MUTED, COLOR_WARNING

logger = logging.getLogger(__name__)

SECOND_SIGNAL_AFTER_S = 1.0
CLOSING_MESSAGE = jobs.CLOSING_MESSAGE
KEEP_OPEN = "Keep open"
CLOSE_WHEN_FINISHED = "Close when finished"
CLOSE_WITHOUT_IT = "Close without it"
# How often a planned close looks whether the last dialog was answered.
_DIALOG_POLL_MS = 200

PLAN = "plan"
KILL = "kill"
IGNORE = "ignore"


def decide(first_at: Optional[float], signum: int, now: float) -> tuple[Optional[float], str]:
    """What this signal means, given when the first one of this close arrived."""
    if first_at is None:
        return now, PLAN
    if signum != signal.SIGHUP and now - first_at >= SECOND_SIGNAL_AFTER_S:
        return first_at, KILL
    return first_at, IGNORE


def apply_signal(host: Any, signum: int, now: float) -> str:
    """Record the signal. A second one that counts restores the default and raises it again."""
    first, action = decide(getattr(host, "_close_signal_at", None), signum, now)
    host._close_signal_at = first
    if action == PLAN:
        host._signal_close_pending = True
    elif action == KILL:
        signal.signal(signum, signal.SIG_DFL)
        signal.raise_signal(signum)
    return action


class SignalWatch(QObject):
    """The handlers, and the socket that wakes the Qt loop."""

    def __init__(self, host: Any) -> None:
        super().__init__(host)
        self._host = host
        self._read, self._write = socket.socketpair()
        self._read.setblocking(False)
        self._write.setblocking(False)
        self._previous_wakeup = signal.set_wakeup_fd(self._write.fileno())
        self._notifier = QSocketNotifier(self._read.fileno(), QSocketNotifier.Type.Read, self)
        self._notifier.activated.connect(self._awake)
        self._previous: dict[int, Any] = {}

    def install(self) -> None:
        signums = [signal.SIGTERM, signal.SIGINT]
        if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:  # started with nohup
            signums.append(signal.SIGHUP)
        self._host._close_signal_at = None
        self._host._signal_close_pending = False
        for signum in signums:
            self._previous[signum] = signal.signal(signum, self._on_signal)

    def handles(self) -> tuple[int, ...]:
        return tuple(self._previous)

    def restore(self) -> None:
        for signum, handler in list(self._previous.items()):
            signal.signal(signum, handler)
        self._previous.clear()
        self._notifier.setEnabled(False)
        try:
            signal.set_wakeup_fd(self._previous_wakeup)
        except (OSError, ValueError):
            signal.set_wakeup_fd(-1)
        self._close_sockets()

    def _close_sockets(self) -> None:
        for end in (self._read, self._write):
            try:
                end.close()
            except OSError:
                pass

    def _on_signal(self, signum: int, _frame: Any) -> None:
        apply_signal(self._host, signum, time.monotonic())

    @Slot()
    def _awake(self) -> None:
        try:
            self._drain()
            self._run_pending()
        except Exception as exc:
            logger.error("Error executing GUI action on main thread: %s", exc, exc_info=True)
            report(exc)

    def _drain(self) -> None:
        try:
            while self._read.recv(4096):
                pass
        except (BlockingIOError, OSError):
            pass

    def _run_pending(self) -> None:
        if not getattr(self._host, "_signal_close_pending", False):
            return
        self._host._signal_close_pending = False
        self._host.close_from_signal()


def steam_wait_active(app: Any) -> bool:
    """True while a Steam change is waiting."""
    return bool(getattr(app, "_steam_gate_busy", False))


def request_close(app: Any) -> None:
    """The user wants to close the window. Asking again while it is planned shows the choice again."""
    dialog = getattr(app, "_close_dialog", None)
    if dialog is not None and dialog.alive():
        dialog.lift()
        return
    if not _typed_settings_saved(app):
        return
    if steam_wait_active(app):
        _ask_about_steam(app)
    elif jobs.running(app):
        _ask_about_job(app)
    else:
        app.destroy()


def _typed_settings_saved(app: Any) -> bool:
    """What stands in a field of the settings page is saved now. False when that failed: the user reads why first."""
    page = getattr(app, "_settings_page", None)
    return page is None or page.save_key() or bool(page.key_problem)


def _ask_about_job(app: Any) -> None:
    from . import dialogs

    planned = jobs.closing(app)
    app._close_dialog = dialogs.choose(
        app,
        "A job is still running",
        f"{jobs.describe(app)}\n\n"
        + (
            "Furokuya closes when this is done."
            if planned
            else "Closing Furokuya now would cut it off. Furokuya can close by itself when it is done. "
            "If something goes wrong or Furokuya has a question, it stays open."
        ),
        [(KEEP_OPEN, False), (CLOSE_WHEN_FINISHED, True)],
        lambda close: plan_close(app) if close else keep_open(app),
        cancel_value=planned,  # B changes nothing
        focus_index=1 if planned else 0,
    )


def _ask_about_steam(app: Any) -> None:
    from . import dialogs

    def _answer(close: Any) -> None:
        if not close:
            return
        if steam_wait_active(app):  # Steam may have exited while the question was open
            app._steam_gate_cancel()
        request_close(app)

    app._close_dialog = dialogs.choose(
        app,
        "A Steam change is not done yet",
        f"{getattr(app, '_steam_gate_action', 'A change')} waits until Steam has exited. "
        "If you close Furokuya now, that change is not made.",
        [(KEEP_OPEN, False), (CLOSE_WITHOUT_IT, True)],
        _answer,
        cancel_value=False,
        danger_values=(True,),
    )


def plan_close(app: Any) -> None:
    """Close as soon as nothing runs any more, and start nothing new until then."""
    app._close_requested = True
    if jobs.running(app):
        app.lbl_status.configure(text=jobs.CLOSING_MESSAGE, text_color=COLOR_WARNING)
    close_if_done(app)


def keep_open(app: Any) -> None:
    """Forget a planned close: the user changed their mind, or something needs them."""
    if jobs.closing(app):
        app._close_requested = False
        app._close_signal_at = None  # the next signal is a first one again
        app.lbl_status.configure(text="Furokuya stays open.", text_color=COLOR_TEXT_MUTED)


def close_if_done(app: Any) -> None:
    """Main thread, after a job: carry out a planned close. An open dialog is read first."""
    from . import dialogs

    if not jobs.closing(app) or jobs.running(app):
        return
    if dialogs.open_dialogs(app):
        app.after(_DIALOG_POLL_MS, lambda: close_if_done(app))
        return
    saved = _typed_settings_saved(app)
    if saved or getattr(app, "_close_signal_at", None) is not None:
        app.destroy()
    else:
        keep_open(app)


def start_side_job(app: Any, text: str) -> Callable[[], None]:
    """Main thread: something small starts that closing must wait for. Its worker calls the result when it ends."""
    entry = text
    jobs.side_jobs(app).append(entry)

    def _done() -> None:
        jobs.side_jobs(app).remove(entry)
        close_if_done(app)

    return lambda: app.run_on_main_thread(_done)


def close_on_signals(host: Any) -> Callable[[], None]:
    """Install the handlers. The returned function puts the previous ones back."""
    watch = SignalWatch(host)
    watch.install()
    host._signal_watch = watch
    return watch.restore
