"""What Furokuya is working on right now.

A job is one change to a game, to Steam or to LunaTranslator; only one runs at a
time. It lasts until the main thread has shown its result, not only until its
worker thread ends, so that nothing else can start in between.

The helpers take the app as an argument and read its state with ``getattr``, so
they also work on the small stand-in objects the tests use.
"""

import threading
from typing import Any, Callable, List, Optional, Tuple
from .theme import COLOR_TEXT_MUTED

CLOSING_MESSAGE = "Furokuya closes when the running job is done."


class Job:
    """The running job. ``_mutation_in_flight`` on the app is true while its worker runs."""

    def __init__(self, text: str):
        self.text = text
        self._lock = threading.Lock()
        self._released = False

    def release(self, app: Any) -> None:
        """Any thread: the worker is done. Only the first call counts, so it never clears the flag of a later job."""
        with self._lock:
            if not self._released:
                self._released = True
                app._mutation_in_flight = False


def current(app: Any) -> Optional[Job]:
    return getattr(app, "_job", None)


def busy(app: Any) -> bool:
    """True from the start of a job until its result is shown."""
    return bool(getattr(app, "_mutation_in_flight", False)) or current(app) is not None


def side_jobs(app: Any) -> List[str]:
    """Small work beside the job that must not be cut off either, such as saving art. It blocks nothing."""
    found = getattr(app, "_side_jobs", None)
    if found is None:
        found = app._side_jobs = []
    return found


def running(app: Any) -> bool:
    """True while closing the window would cut something off."""
    return busy(app) or bool(side_jobs(app))


def describe(app: Any) -> str:
    """What runs, for the question before closing."""
    job = current(app)
    return "\n".join(([job.text] if job is not None else []) + side_jobs(app))


def closing(app: Any) -> bool:
    """True when the window is going to close once nothing runs any more."""
    return bool(getattr(app, "_close_requested", False))


def announce(app: Any, text: str) -> None:
    """Main thread: say in the footer what is about to run, and start the progress bar."""
    app._job_text = text
    app.lbl_status.configure(text=text, text_color=COLOR_TEXT_MUTED)
    bar = getattr(app, "progress_bar", None)
    if bar is not None:
        bar.configure(mode="indeterminate")
        bar.start()


def begin(app: Any) -> Job:
    """Main thread: note the job that starts now, with the announced text."""
    job = Job(getattr(app, "_job_text", "") or "Furokuya is changing something")
    app._job_text = ""
    app._job = job
    app._mutation_in_flight = True
    return job


def library_status(app: Any, text: str, color: str) -> None:
    """Main thread: a footer line about the library or a scan. What a job says there goes first."""
    if not busy(app) and not closing(app):
        app.lbl_status.configure(text=text, text_color=color)


def expect_rescan(app: Any, message: Optional[Tuple[str, str]] = None) -> None:
    """Main thread: something changed on disk, so game actions wait for a scan that begins after this.

    ``message`` is a ``(text, color)`` that scan shows again in the footer when it is done.
    """
    app._rescan_pending = True
    app._rescan_floor = getattr(app, "_scan_generation", 0) + 1
    if message is not None:
        app._pending_success_message = message


def release(app: Any) -> None:
    """Worker thread: the job changed nothing and only a question or message is left."""
    job = current(app)
    if job is not None:
        job.release(app)
    else:
        app._mutation_in_flight = False


def over(app: Any) -> None:
    """Main thread: the result is about to be shown, and answering it may start the next job."""
    release(app)
    app._job = None


def finished(app: Any, job: Job) -> None:
    """Main thread, after every result handler of ``job``."""
    job.release(app)
    if current(app) is job:
        app._job = None


def on_main_thread(app: Any, call: Callable[..., None]) -> Callable[..., None]:
    """For the end of a worker: it calls the result once, and ``call`` runs on the main thread.

    The worker itself does not keep ``call``. What that holds may belong to Tk, and freeing such a
    thing in another thread calls into Tcl from there.
    """
    holder = [call]
    del call

    def run(*results: Any) -> None:
        holder.pop()(*results)

    return lambda *results: app.run_on_main_thread(run, *results)
