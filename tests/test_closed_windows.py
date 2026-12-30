"""The Add window and the artwork browser can be closed while their job still runs."""

import threading
from unittest.mock import MagicMock, patch

import pytest

from tests._window import (
    APP_ID,
    add_page,
    artwork_page,
    body,
    footer,
    is_open,
    make_game,
    only_dialog,
    open_window,
    pump,
    texts,
)
from furokuya import steam_guard
from furokuya.controller_manager import ACTION_BACK, ACTION_NEXT_TAB
from furokuya.gui import add_page as add_module
from furokuya.gui import closing, dialogs, jobs
from furokuya.gui.artwork_page import KINDS


CAPSULE, WIDE, HERO, LOGO, _ICON = KINDS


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
    modal = add_page(app, game["path"])
    modal.add()
    pump(app, held.started.is_set)
    return modal, held


def finish(app, held):
    held.release.set()
    pump(app, lambda: not jobs.running(app) and app._gui_queue.empty())


# ------------------------------------------------------------ the pad


def test_a_finished_add_does_not_take_the_pad_from_the_next_window(app, tmp_path):
    _modal, held = start_adding(app, tmp_path, (True, "Added", 1))
    app._handle_controller_action(ACTION_BACK)
    browser = artwork_page(app)
    finish(app, held)

    app._handle_controller_action(ACTION_NEXT_TAB)
    assert browser.kind.key == "wide"
    app._handle_controller_action(ACTION_BACK)
    assert not browser.alive() and app._modal_controller_stack == []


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


@pytest.mark.parametrize("show", [lambda app: add_page(app, "/games/sample"), artwork_page], ids=["add", "artwork"])
def test_closing_a_window_twice_is_harmless(app, show):
    received = []
    app.push_modal_controller_handler(received.append)
    modal = show(app)
    modal.close()
    modal.close()
    assert dialogs.open_overlays(app) == []
    app._handle_controller_action(ACTION_BACK)
    assert received == [ACTION_BACK]


# ------------------------------------------------------------ results


@pytest.mark.parametrize("closed", [True, False])
def test_an_add_that_worked_says_so(app, tmp_path, closed):
    modal, held = start_adding(app, tmp_path, (True, "Added Sample VN", 1))
    if closed:
        modal.close()
    scans = app.refresh_data = MagicMock()
    with patch.object(add_module, "finish_steam_change") as after:
        finish(app, held)
    assert footer(app) == "✅ Added Sample VN" and not modal.alive()
    assert dialogs.open_dialogs(app) == []
    scans.assert_called_once_with()
    after.assert_called_once_with(app)


@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("result", [(False, "Disk full", None), RuntimeError("Disk full")], ids=["refused", "error"])
def test_an_add_that_failed_says_so(app, tmp_path, closed, result):
    modal, held = start_adding(app, tmp_path, result)
    if closed:
        modal.close()
    closing.plan_close(app)
    with patch.object(add_module, "finish_steam_change") as after:
        finish(app, held)
    assert "Disk full" in footer(app) and not jobs.closing(app)
    after.assert_called_once_with(app)
    if closed:
        assert "Disk full" in body(only_dialog(app))
    else:
        assert "Disk full" in modal.problem and dialogs.open_dialogs(app) == []


@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("result, said", [(True, "in place"), (False, "could not load or save"), (RuntimeError("Disk full"), "Disk full")],
                         ids=["worked", "refused", "error"])
def test_a_picture_that_was_downloaded_reports(app, closed, result, said):
    held = app.cover_manager.download_and_set_specific_asset = Held(result)
    browser = artwork_page(app)
    browser.use("https://art.example/a.png", HERO)
    pump(app, held.started.is_set)
    if closed:
        browser.close()
    if result is not True:
        closing.plan_close(app)
    finish(app, held)
    assert said in footer(app) and not jobs.closing(app)
    if closed and result is not True:
        assert said in body(only_dialog(app))
    else:
        assert dialogs.open_dialogs(app) == []
        assert closed or said in " ".join(texts(browser.strip))


def test_an_older_problem_does_not_hide_the_reason_of_this_one(app, tmp_path):
    app.cover_manager.asset_problem = lambda *_a: "Not applied: unknown account"
    browser = artwork_page(app)
    browser.use_file(tmp_path / "gone.png")
    pump(app, lambda: not jobs.running(app))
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
    browser = artwork_page(app)
    for url in ("first", "second", "third"):
        browser.use(url, HERO)
    browser.use("other", LOGO)
    assert "next" in " ".join(texts(browser.strip))
    slots.let("other", "third", "second", "first")
    pump(app, lambda: not jobs.running(app))
    # The one that waited and was replaced is not applied. Another slot is not touched by that.
    assert slots.log == [("hero", "first"), ("hero", "third"), ("logo", "other")] and slots.overlaps == 1


def test_a_local_file_waits_for_the_download(app, slots):
    browser = artwork_page(app)
    browser.use("first", CAPSULE)
    browser.use_file(slots.file("own.png"))
    assert slots.log == []
    browser.close()  # it was chosen, so it still counts
    slots.let("first")
    pump(app, lambda: not jobs.running(app))
    assert slots.log == [("capsule", "first"), ("capsule", "own.png")] and slots.overlaps == 1
    assert "in place" in footer(app)


def test_a_local_file_that_fails_after_closing_says_so(app, slots, tmp_path):
    browser = artwork_page(app)
    browser.use("first", CAPSULE)
    browser.use_file(tmp_path / "gone.png")
    browser.close()
    slots.let("first")
    pump(app, lambda: not jobs.running(app))
    assert "gone.png" in body(only_dialog(app)) and "gone.png" in footer(app)


def test_a_failure_does_not_stop_the_next_one_and_a_new_browser_waits_too(app, slots):
    artwork_page(app).use("broken", HERO)
    dialogs.open_pages(app)[-1].close()
    artwork_page(app).use("second", HERO)
    slots.let("broken", "second")
    pump(app, lambda: not jobs.running(app))
    assert slots.log == [("hero", "broken"), ("hero", "second")] and slots.overlaps == 1


def test_closing_furokuya_waits_for_every_picture(app, slots):
    browser = artwork_page(app)
    browser.use("first", HERO)
    browser.use("second", LOGO)
    closing.plan_close(app)
    browser.use("too late", WIDE)
    slots.let("first", "second")
    pump(app, lambda: not is_open(app))
    assert slots.log == [("hero", "first"), ("logo", "second")]
