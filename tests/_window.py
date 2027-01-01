"""A window for the tests that run its real worker threads, and helpers to wait for them."""

import contextlib
import gc
import time
import tkinter
from pathlib import Path
from unittest.mock import MagicMock, patch

from furokuya import FurokuyaApp
from furokuya.gui import dialogs

APP_ID = "900001"


@contextlib.contextmanager
def open_window(geometry="1280x800", opening=False):
    """The main window without its start scan. Steam, VNDB and the art sources answer with nothing.

    The picture for the start is gone, unless ``opening`` is set: only a scan takes it away.
    """
    with (
        patch.object(FurokuyaApp, "refresh_data"),
        # These two come half a second and more after the start, which on a busy computer is in the middle of a test.
        patch.object(FurokuyaApp, "_ensure_game_mode_focus"),
        patch.object(FurokuyaApp, "_apply_pending_steam_changes"),
    ):
        app = FurokuyaApp()
    if not opening:
        app.opening.close()
    app.geometry(geometry)
    app.steam_scanner.get_steam_root = lambda: None
    app.steam_scanner.get_installed_games = MagicMock(return_value={})
    app.steam_scanner.get_owned_games = MagicMock(return_value={})
    app.vndb_scanner.sync_vndb_snapshot = MagicMock(return_value=False)
    app.vndb_scanner.check_app_ids = MagicMock(return_value={})
    app.steamgriddb_client.get_fallback_assets = MagicMock(return_value=[])  # the artwork browser asks when it opens
    app.cover_manager.download_cover = MagicMock(return_value=False)
    app.cover_manager.download_hero = MagicMock(return_value=False)
    app.repo.refresh_patches = MagicMock()
    app._folder_missing = lambda: False
    app.update()
    try:
        yield app
    finally:
        if is_open(app):
            app.destroy()
        # Finalise leftover Tk fonts here, not in a worker thread of a later test.
        gc.collect()


def forget_in_customtkinter(window):
    """Drop the references to a destroyed window that customtkinter never drops itself.

    Two tables of the library keep every main window that was ever made, and in version 5 so does an
    entry with a variable. Furokuya makes one window per process, but the tests make hundreds, and each
    one makes every later clean-up slower.
    """
    from customtkinter.windows.widgets.appearance_mode.appearance_mode_tracker import AppearanceModeTracker
    from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker

    if window in AppearanceModeTracker.app_list:
        AppearanceModeTracker.app_list.remove(window)
    ScalingTracker.window_dpi_scaling_dict.pop(window, None)
    searched = getattr(window, "search_var", None)
    for modes, command in searched.trace_info() if searched else ():
        if command.endswith("_textvariable_callback"):  # the entry's own; Furokuya has to remove its own
            searched.trace_remove(modes, command)


def is_open(app):
    try:
        return bool(app.winfo_exists())
    except Exception:
        return False


def pump(app, done, seconds=30.0):
    """Run the window until ``done()``. Fails when that takes too long."""
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "timed out"
        if is_open(app):
            app.update()
        time.sleep(0.005)


def make_game(tmp_path, app_id=APP_ID, name="Sample VN", word="Ready", **status):
    """A library record with its status, and the folder it names."""
    folder = tmp_path / f"game_{app_id}"
    folder.mkdir(exist_ok=True)
    info = {
        "status_word": word,
        "is_installed": True,
        "has_local_patch": word in ("Ready", "Patched"),
        "is_patched": word == "Patched",
        "has_vndb_18_patch": word == "Missing",
        "vn_info": {},
        **status,
    }
    return {"name": name, "path": str(folder), "is_installed": True, "steam_app_id": app_id, "status_info": info}


def show_library(app, games):
    app.repo.available_patches = {key: {"steam_app_id": key, "actions": []} for key in games}
    app._populate_game_list(games)
    pump(app, lambda: app._active_render_job is None)


def footer(app):
    return app.lbl_status.cget("text")


def only_dialog(app):
    (dialog,) = dialogs.open_dialogs(app)
    return dialog


def body(dialog):
    """What a dialog says, with its title."""
    return f"{dialog.title} {dialog.text.cget('text') if dialog.text is not None else ''}"


def texts(widget):
    """Every text on this widget, from top to bottom."""
    found = []
    for child in widget.winfo_children():
        with contextlib.suppress(ValueError, tkinter.TclError):  # not every widget has a text
            found.append(child.get("1.0", "end-1c") if type(child) is tkinter.Text else str(child.cget("text")))
        found.extend(texts(child))
    return found


def setting(app, name):
    """The control with this name on the open settings page."""
    return next(item for item in app._settings_page.items if item.name == name)


def add_page(app, game, title="Sample VN"):
    """The page that adds this game, as it is after the picker and after the title was typed."""
    from furokuya.gui.add_page import AddPage

    page = AddPage(app, Path(game))
    page.entry_title.delete(0, "end")
    page.entry_title.insert(0, title)
    page._typed()  # what a key does; key events need the focus of a window manager
    return page


def artwork_page(app, kind=None, game=None):
    """The artwork browser, on one kind of picture when it is given."""
    from furokuya.gui.artwork_page import KINDS, ArtworkPage

    page = ArtworkPage(app, APP_ID, game or {"name": "Sample VN"})
    if kind is not None:
        page.open_kind(next(entry for entry in KINDS if entry.key == kind))
    return page


def searched(app, page):
    """Wait until all pictures there are are on the page."""
    pump(app, lambda: page.found.whole)
    return [picture["url"] for picture, _small in page.found.pictures]
