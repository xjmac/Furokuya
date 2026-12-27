"""Closing the window without cutting off what it is doing.

Every way to close Furokuya ends here: the window's own close button, "Exit game" in
Steam, a signal. With nothing running the window closes at once. ``destroy()``
itself stays an immediate teardown.
"""

import logging
import signal
import time
from typing import Any, Callable

from . import dialogs, jobs
from .steam_gate import steam_wait_active
from .theme import COLOR_TEXT_MUTED, COLOR_WARNING

logger = logging.getLogger(__name__)

KEEP_OPEN = "Keep open"
CLOSE_WHEN_FINISHED = "Close when finished"
CLOSE_WITHOUT_IT = "Close without it"
# How often a planned close looks whether the last dialog was answered.
_DIALOG_POLL_MS = 200
# Signals closer together than this are one request to close.
SECOND_SIGNAL_AFTER_S = 1.0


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


def close_on_signals(app: Any) -> Callable[[], None]:
    """SIGTERM, SIGHUP and SIGINT let the running job finish, as in the daemon.

    A second SIGTERM or SIGINT ends Furokuya at once while a close is planned. It must come
    ``SECOND_SIGNAL_AFTER_S`` after the first: a logout sends several signals together.
    SIGHUP never counts as the second one.

    Returns a function that puts the previous handlers back.
    """
    signums = [signal.SIGTERM, signal.SIGINT]
    if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:  # started with nohup
        signums.append(signal.SIGHUP)
    previous = {}
    app._close_signal_at = None

    def _on_signal(signum: int, _frame: Any) -> None:
        now = time.monotonic()
        if app._close_signal_at is None:
            app._close_signal_at = now
            app.after(0, _close)
        elif signum != signal.SIGHUP and now - app._close_signal_at >= SECOND_SIGNAL_AFTER_S:
            # The default action, since tkinter would swallow the KeyboardInterrupt of Ctrl-C.
            signal.signal(signum, signal.SIG_DFL)
            signal.raise_signal(signum)

    def _close() -> None:
        if steam_wait_active(app):
            app._steam_gate_cancel()
        if jobs.running(app):
            logger.info("Asked to end by a signal; Furokuya closes when the running job is done")
            plan_close(app)
        else:
            app.destroy()

    def restore() -> None:
        for signum, handler in previous.items():
            signal.signal(signum, handler)

    for signum in signums:
        previous[signum] = signal.signal(signum, _on_signal)
    return restore
