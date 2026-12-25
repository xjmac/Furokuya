"""A closed window leaves nothing behind: no work that Tk still tries to do, and no memory."""

import gc
import time
import weakref

import pytest

from tests._window import APP_ID, forget_in_customtkinter, make_game, open_window, show_library


def _open_everything(app, tmp_path):
    games = {APP_ID: make_game(tmp_path)}
    show_library(app, games)
    app._open_game_page(APP_ID, games[APP_ID], games[APP_ID]["status_info"])
    app._open_settings()
    app.search_var.set("sample")
    app.open_add_non_steam_modal()
    app.open_artwork_browser_modal(APP_ID, games[APP_ID])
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
    assert window() is None, "something of VNPM still holds the window"


def test_no_worker_thread_cleans_up_tk_objects_while_a_test_has_a_window():
    """See ``collect_garbage_after_tk_destroy``: a worker would wait a second for each of them."""
    assert gc.isenabled()
    with open_window():
        assert not gc.isenabled()
