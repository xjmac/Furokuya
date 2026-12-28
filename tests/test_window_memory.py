"""A closed window leaves nothing behind: no work that Tk still tries to do, and no memory."""

import gc
import threading
import time
import tkinter
import weakref
from tkinter import font

import pytest

from tests import conftest
from tests._window import APP_ID, add_page, forget_in_customtkinter, make_game, open_window, show_library


def _open_everything(app, tmp_path):
    games = {APP_ID: make_game(tmp_path)}
    show_library(app, games)
    app._open_game_page(APP_ID, games[APP_ID], games[APP_ID]["status_info"])
    app._open_settings()
    app.search_var.set("sample")
    app.open_add_game()  # the picker
    add_page(app, games[APP_ID]["path"])
    app.run_custom_artwork(APP_ID, games[APP_ID])
    app.update()


@pytest.mark.parametrize("used", [False, True])
def test_a_destroyed_window_has_no_scheduled_work(tmp_path, used):
    with open_window() as app:
        if used:
            _open_everything(app, tmp_path)
        jobs = app.tk.call("after", "info")
        assert jobs, "the window looks at its queue all the time, so something must wait here"
        app.destroy()
        # Tk runs what is left as soon as another window is open, and prints "invalid command name".
        assert not app.tk.call("after", "info")


@pytest.mark.parametrize("used", [False, True])
def test_a_destroyed_window_is_not_kept_in_memory(tmp_path, used):
    with open_window() as app:
        if used:
            _open_everything(app, tmp_path)
        app.destroy()
        forget_in_customtkinter(app)
        window = weakref.ref(app)
    del app
    end = time.monotonic() + 5  # its worker threads hold it until they are done
    while window() is not None and time.monotonic() < end:
        gc.collect()
        time.sleep(0.01)
    assert window() is None, "something of Furokuya still holds the window"


def test_no_worker_thread_cleans_up_tk_objects_while_a_test_has_a_window():
    """See ``collect_garbage_after_tk_destroy``: a worker would wait a second for each of them."""
    assert gc.isenabled()
    with open_window():
        assert not gc.isenabled()


def test_a_worker_thread_does_not_wait_for_the_leftovers_of_a_closed_window():
    """An exception that is a parameter of a test keeps its windows until a later test, which may have threads."""
    root = tkinter.Tk()
    leftovers = [tkinter.StringVar(root), font.Font(root, family="Roboto"), tkinter.PhotoImage(master=root)]
    root.destroy()
    worker = threading.Thread(target=leftovers.clear)
    start = time.monotonic()
    worker.start()
    worker.join(10)
    assert not leftovers
    assert time.monotonic() - start < 0.8, "Tk waits a second for a main loop"


def test_a_worker_thread_may_drop_the_last_reference_to_a_closed_window():
    """Tcl aborted the test process when a collection in a worker freed the interpreter of an earlier window."""
    windows = [tkinter.Tk()]
    windows[0].destroy()
    tkinter._default_root = None
    window = weakref.ref(windows[0])
    worker = threading.Thread(target=windows.clear)
    worker.start()
    worker.join(10)
    assert window() is None


def test_the_interpreter_of_a_closed_window_goes_once_nothing_uses_it():
    before = len(conftest._interpreters)
    root = tkinter.Tk()
    interpreter = root.tk
    root.destroy()
    del root
    conftest._let_go_of_unused_interpreters()
    assert any(kept is interpreter for kept in conftest._interpreters)
    del interpreter
    conftest._let_go_of_unused_interpreters()
    assert len(conftest._interpreters) <= before
