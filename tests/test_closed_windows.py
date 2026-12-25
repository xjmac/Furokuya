"""The Add window and the artwork browser can be closed while their job still runs."""

import threading
from unittest.mock import MagicMock, patch

import pytest

from tests._window import APP_ID, body, footer, is_open, make_game, only_dialog, open_window, pump
from vnpatchmanager import steam_guard
from vnpatchmanager.controller_manager import ACTION_BACK, ACTION_NEXT_TAB
from vnpatchmanager.gui import closing, dialogs, jobs
from vnpatchmanager.gui.modals import non_steam_modal
from vnpatchmanager.gui.modals.artwork_browser import show_artwork_browser_modal
from vnpatchmanager.gui.modals.non_steam_modal import show_add_non_steam_modal


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    with open_window() as window:
        yield window


class Held:
    """The real work, held up until the test lets it go."""

    def __init__(self, result):
        self.result, self.started, self.release = result, threading.Event(), threading.Event()

    def __call__(self, *_args, **_kwargs):
        self.started.set()
        assert self.release.wait(20)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def start_adding(app, tmp_path, result):
    """Press "Add to Steam". Returns the window and the work it waits for."""
    game = make_game(tmp_path)
    (tmp_path / f"game_{APP_ID}" / "game.exe").write_bytes(b"MZ")
    held = app.non_steam_manager.register_non_steam_game = Held(result)
    app.non_steam_manager.find_same_name_shortcuts = lambda *_a: []
    modal = show_add_non_steam_modal(app)
    modal._entry_path.insert(0, game["path"])
    modal._entry_title.insert(0, "Sample VN")
    modal._on_register()
    pump(app, held.started.is_set)
    return modal, held


def finish(app, held):
    held.release.set()
    pump(app, lambda: not jobs.running(app) and app._gui_queue.empty())


# ------------------------------------------------------------ the pad


def test_a_finished_add_does_not_take_the_pad_from_the_next_window(app, tmp_path):
    _modal, held = start_adding(app, tmp_path, (True, "Added", 1))
    app._handle_controller_action(ACTION_BACK)
    browser = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})
    finish(app, held)

    app._handle_controller_action(ACTION_NEXT_TAB)
    assert browser._focus_state["tab_idx"] == 1
    app._handle_controller_action(ACTION_BACK)
    assert not browser.winfo_exists() and app._modal_controller_stack == []


def test_a_handler_that_is_gone_takes_no_other_one_with_it(app):
    first, second = [], []
    app.push_modal_controller_handler(first.append)
    app.push_modal_controller_handler(second.append)
    app.pop_modal_controller_handler(first.append)
    app.pop_modal_controller_handler(first.append)
    app._handle_controller_action(ACTION_BACK)
    assert (first, second) == ([], [ACTION_BACK])
    app.pop_modal_controller_handler()  # without a name: the top one
    assert app._modal_controller_stack == []


@pytest.mark.parametrize("show, close", [
    (show_add_non_steam_modal, "_close_add_modal"),
    (lambda app: show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"}), "_close_modal"),
], ids=["add", "artwork"])
def test_closing_a_window_twice_is_harmless(app, show, close):
    received = []
    app.push_modal_controller_handler(received.append)
    modal = show(app)
    getattr(modal, close)()
    getattr(modal, close)()
    assert dialogs.open_panels(app) == []
    app._handle_controller_action(ACTION_BACK)
    assert received == [ACTION_BACK]


# ------------------------------------------------------------ results


@pytest.mark.parametrize("closed", [True, False])
def test_an_add_that_worked_says_so(app, tmp_path, closed):
    modal, held = start_adding(app, tmp_path, (True, "Added Sample VN", 1))
    if closed:
        modal._close_add_modal()
    scans = app.refresh_data = MagicMock()
    with patch.object(non_steam_modal, "finish_steam_change") as after:
        finish(app, held)
    assert footer(app) == "✅ Added Sample VN" and not modal.winfo_exists()
    assert dialogs.open_dialogs(app) == []
    scans.assert_called_once_with()
    after.assert_called_once_with(app)


@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("result", [(False, "Disk full", None), RuntimeError("Disk full")], ids=["refused", "error"])
def test_an_add_that_failed_says_so(app, tmp_path, closed, result):
    modal, held = start_adding(app, tmp_path, result)
    if closed:
        modal._close_add_modal()
    closing.plan_close(app)
    with patch.object(non_steam_modal, "finish_steam_change") as after:
        finish(app, held)
    assert "Disk full" in footer(app) and not jobs.closing(app)
    after.assert_called_once_with(app)
    if closed:
        assert "Disk full" in body(only_dialog(app))
    else:
        assert "Disk full" in modal._lbl_matched_meta.cget("text") and dialogs.open_dialogs(app) == []


@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("result, said", [(True, "Applied hero"), (False, "Failed"), (RuntimeError("Disk full"), "Disk full")],
                         ids=["worked", "refused", "error"])
def test_a_picture_that_was_downloaded_reports(app, closed, result, said):
    held = app.cover_manager.download_and_set_specific_asset = Held(result)
    browser = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})
    pump(app, lambda: "No items" in browser._lbl_status.cget("text"))
    browser._apply_selected_asset("https://art.example/a.png", "hero")
    pump(app, held.started.is_set)
    if closed:
        browser._close_modal()
    if result is not True:
        closing.plan_close(app)
    finish(app, held)
    assert said in footer(app) and not jobs.closing(app)
    if closed and result is not True:
        assert said in body(only_dialog(app))
    else:
        assert dialogs.open_dialogs(app) == []
        assert closed or said in browser._lbl_status.cget("text")


def test_an_older_problem_does_not_hide_the_reason_of_this_one(app, tmp_path):
    app.cover_manager.asset_problem = lambda *_a: "Not applied: unknown account"
    browser = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})
    browser._apply_local_file(tmp_path / "gone.png")
    assert "gone.png" in footer(app) and "unknown account" not in footer(app)


# ------------------------------------------------------------ one picture at a time


class Slots:
    """The picture in each slot. Downloads wait until the test lets each one go."""

    def __init__(self, app, tmp_path):
        self.log, self.go_on, self.busy, self.overlaps = [], {}, 0, 0
        self.folder, manager = tmp_path, app.cover_manager
        manager.download_and_set_specific_asset, manager.set_specific_grid_asset = self.download, self.local

    def download(self, *, app_id, asset_type, url, steamgriddb_client):
        self.busy += 1
        self.overlaps = max(self.overlaps, self.busy)
        assert self.go_on.setdefault(url, threading.Event()).wait(20)
        self.log.append((asset_type, url))
        self.busy -= 1
        if "broken" in url:
            raise RuntimeError("Disk full")
        return True

    def local(self, _app_id, asset_type, data):
        self.overlaps = max(self.overlaps, self.busy + 1)
        self.log.append((asset_type, data.decode()))
        return True

    def let(self, *urls):
        for url in urls:
            self.go_on.setdefault(url, threading.Event()).set()

    def file(self, name):
        (self.folder / name).write_bytes(name.encode())
        return self.folder / name


@pytest.fixture
def slots(app, tmp_path):
    return Slots(app, tmp_path)


def test_the_last_picture_wins(app, slots):
    browser = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})
    for url in ("first", "second", "third"):
        browser._apply_selected_asset(url, "hero")
    browser._apply_selected_asset("other", "logo")
    assert "next" in browser._lbl_status.cget("text")
    slots.let("other", "third", "second", "first")
    pump(app, lambda: not jobs.running(app))
    # The one that waited and was replaced is not applied. Another slot is not touched by that.
    assert slots.log == [("hero", "first"), ("hero", "third"), ("logo", "other")] and slots.overlaps == 1


def test_a_local_file_waits_for_the_download(app, slots):
    browser = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})
    browser._apply_selected_asset("first", "capsule")
    browser._apply_local_file(slots.file("own.png"))
    assert slots.log == []
    browser._close_modal()  # it was chosen, so it still counts
    slots.let("first")
    pump(app, lambda: not jobs.running(app))
    assert slots.log == [("capsule", "first"), ("capsule", "own.png")] and slots.overlaps == 1
    assert "Applied local image" in footer(app)


def test_a_local_file_that_fails_after_closing_says_so(app, slots, tmp_path):
    browser = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})
    browser._apply_selected_asset("first", "capsule")
    browser._apply_local_file(tmp_path / "gone.png")
    browser._close_modal()
    slots.let("first")
    pump(app, lambda: not jobs.running(app))
    assert "gone.png" in body(only_dialog(app)) and "gone.png" in footer(app)


def test_a_failure_does_not_stop_the_next_one_and_a_new_browser_waits_too(app, slots):
    show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})._apply_selected_asset("broken", "hero")
    dialogs.open_panels(app)[-1]._close_modal()
    show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})._apply_selected_asset("second", "hero")
    slots.let("broken", "second")
    pump(app, lambda: not jobs.running(app))
    assert slots.log == [("hero", "broken"), ("hero", "second")] and slots.overlaps == 1


def test_closing_vnpm_waits_for_every_picture(app, slots):
    browser = show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})
    browser._apply_selected_asset("first", "hero")
    browser._apply_selected_asset("second", "logo")
    closing.plan_close(app)
    browser._apply_selected_asset("too late", "wide")
    slots.let("first", "second")
    pump(app, lambda: not is_open(app))
    assert slots.log == [("hero", "first"), ("logo", "second")]
