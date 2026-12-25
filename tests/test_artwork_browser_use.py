"""Using the artwork browser with the pad, the mouse and touch: open, look around, pick, close."""

import io
import threading
import time
import tkinter

import pytest
from PIL import Image

from tests._window import APP_ID, open_window, pump
from vnpatchmanager import steam_guard
from vnpatchmanager.controller_manager import (
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_NEXT_TAB,
    ACTION_QUICK_ACTION,
    ACTION_RIGHT,
    ACTION_SELECT,
    ACTION_UP,
)
from vnpatchmanager.gui import dialogs
from vnpatchmanager.gui.modals import artwork_browser
from vnpatchmanager.gui.modals.artwork_browser import show_artwork_browser_modal
from vnpatchmanager.gui.theme import MIN_TOUCH_TARGET


def png() -> bytes:
    data = io.BytesIO()
    Image.new("RGB", (10, 10), color="blue").save(data, format="PNG")
    return data.getvalue()


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    with open_window() as window:
        tkinter._default_root = window  # previews are made on worker threads
        client = window.steamgriddb_client
        window.fetched, window.downloads = [], []
        client.has_api_key = lambda: True
        client.get_game_by_steam_appid = lambda _app_id: 100

        def get_assets(_game, kind, **options):
            window.fetched.append((kind, options["nsfw"], options["animated"]))
            return [asset(f"{kind}{number}") for number in range(window.cards)]

        def download(url, timeout=12):
            window.downloads.append(url)
            return png()

        window.cards = 4
        client.get_assets, client.download_image_bytes = get_assets, download
        client.get_fallback_assets = lambda **_kw: []
        yield window


def asset(name):
    return {"id": name, "url": f"https://art.example/{name}.png", "thumb": f"https://art.example/{name}.png"}


def open_browser(app):
    return show_artwork_browser_modal(app, APP_ID, {"name": "Sample VN"})


def settle(app, seconds=0.4):
    end = time.monotonic() + seconds
    pump(app, lambda: time.monotonic() > end)


# ------------------------------------------------------------ Close


def test_close_button(app):
    browser = open_browser(app)
    button = browser._btn_close
    assert button.cget("text") == "Close" and button.cget("height") >= MIN_TOUCH_TARGET
    button.invoke()
    assert dialogs.open_panels(app) == [] and app._modal_controller_stack == []


def test_the_pad_reaches_the_close_button(app):
    browser = open_browser(app)
    press = app._handle_controller_action
    press(ACTION_UP)  # the tabs
    press(ACTION_UP)
    assert browser._btn_close.cget("border_width") > 0
    press(ACTION_DOWN)
    assert browser._btn_close.cget("border_width") == 0 and browser._focus_state["zone"] == "TABS"
    press(ACTION_UP)
    press(ACTION_SELECT)
    assert not browser.winfo_exists()


# ------------------------------------------------------------ fetching


def test_opening_fetches_the_first_tab_once(app):
    browser = open_browser(app)
    pump(app, lambda: len(browser._card_widgets) == 4)
    settle(app)
    assert app.fetched == [("capsule", True, True)] and len(app.downloads) == 4


def test_a_quick_tab_change_replaces_the_first_fetch(app):
    browser = open_browser(app)
    app._handle_controller_action(ACTION_NEXT_TAB)
    pump(app, lambda: browser._card_widgets)
    settle(app)
    assert app.fetched == [("wide", True, True)]


def test_a_browser_that_is_closed_at_once_fetches_nothing(app):
    open_browser(app)._close_modal()
    settle(app)
    assert app.fetched == []


@pytest.mark.parametrize("presses, options", [
    ([ACTION_QUICK_ACTION], (True, False)),
    ([ACTION_UP, *[ACTION_RIGHT] * 5, ACTION_SELECT], (False, True)),
    ([ACTION_UP, *[ACTION_RIGHT] * 6, ACTION_SELECT], (True, False)),
], ids=["X", "18+", "animated"])
def test_a_switch_fetches_once(app, presses, options):
    browser = open_browser(app)
    pump(app, lambda: browser._card_widgets)
    for press in presses[:-1]:
        app._handle_controller_action(press)
    settle(app)
    app.fetched.clear()
    app._handle_controller_action(presses[-1])
    settle(app)
    assert [fetch[1:] for fetch in app.fetched] == [options]


def test_closing_stops_the_downloads(app):
    app.cards = 30
    client, go_on = app.steamgriddb_client, threading.Event()

    def slow(url, timeout=12):
        app.downloads.append(url)
        assert go_on.wait(10)
        return png()

    client.download_image_bytes = slow
    browser = open_browser(app)
    pump(app, lambda: len(app.downloads) == artwork_browser.DOWNLOAD_POOL_SIZE)
    browser._close_modal()
    errors = []
    app.report_callback_exception = lambda *error: errors.append(error)
    go_on.set()
    settle(app)
    assert len(app.downloads) == artwork_browser.DOWNLOAD_POOL_SIZE and errors == []
    assert browser._card_widgets == []


def test_closing_during_the_search_asks_for_nothing_more(app):
    client, asked, go_on = app.steamgriddb_client, threading.Event(), threading.Event()

    def slow_search(_app_id):
        asked.set()
        assert go_on.wait(10)
        return 100

    client.get_game_by_steam_appid = slow_search
    client.get_fallback_assets = lambda **_kw: app.fetched.append("fallback") or []
    browser = open_browser(app)
    pump(app, asked.is_set)
    browser._close_modal()
    go_on.set()
    settle(app)
    assert app.fetched == []


# ------------------------------------------------------------ an empty grid


@pytest.mark.parametrize("press", [ACTION_DOWN, ACTION_RIGHT, ACTION_LEFT, ACTION_SELECT])
def test_moves_while_the_pictures_load_change_nothing(app, press):
    browser = open_browser(app)
    app._handle_controller_action(press)
    assert browser._focus_state["zone"] == "GRID" and browser._focus_state["card_idx"] == 0
    pump(app, lambda: browser._card_widgets)
    assert browser._card_widgets[0]["card"].cget("border_width") == 2  # the first one has the focus
    app._handle_controller_action(ACTION_RIGHT)
    assert browser._focus_state["card_idx"] == 1


def test_the_focus_is_on_a_card_when_fewer_arrive(app):
    browser = open_browser(app)
    browser._focus_state["card_idx"] = 9
    app.cards = 2
    browser._fetch_and_render_assets()
    browser._focus_state["card_idx"] = 9
    pump(app, lambda: browser._card_widgets)
    assert browser._focus_state["card_idx"] == 1


def test_up_leaves_an_empty_grid_and_down_reaches_its_button(app):
    app.cards = 0
    app.steamgriddb_client.has_api_key = lambda: False
    browser = open_browser(app)
    pump(app, lambda: browser._empty_state["btn"] is not None)
    app._handle_controller_action(ACTION_DOWN)
    assert browser._focus_state["zone"] == "EMPTY"
    browser._focus_state["zone"] = "GRID"
    app._handle_controller_action(ACTION_UP)
    assert browser._focus_state["zone"] == "TABS"
