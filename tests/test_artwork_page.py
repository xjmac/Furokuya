"""The artwork browser with the pad, the mouse and touch: open, look around, choose, close. And its use of the network."""

import io
import threading
import time

import pytest
from PIL import Image

from tests._window import APP_ID, artwork_page, footer, open_window, only_dialog, pump, searched, texts
from furokuya import steam_guard
from furokuya.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_NEXT_TAB,
    ACTION_PREV_TAB,
    ACTION_RIGHT,
    ACTION_SELECT,
    ACTION_UP,
)
from furokuya.gui import artwork_page as module
from furokuya.gui import dialogs, jobs
from furokuya.gui.artwork_page import KINDS
from furokuya.gui.column_page import COLUMN, ITEMS, STRIP

CAPSULE, WIDE, HERO, LOGO, ICON = KINDS


def png(size=(10, 10)) -> bytes:
    data = io.BytesIO()
    Image.new("RGB", size, color="blue").save(data, format="PNG")
    return data.getvalue()


def moving(frames=2) -> bytes:
    data = io.BytesIO()
    pictures = [Image.new("RGB", (10, 10), color=(number, 255 - number, 0)) for number in range(frames)]
    pictures[0].save(data, format="GIF", save_all=True, append_images=pictures[1:], duration=30, loop=0)
    return data.getvalue()


def asset(name, **more):
    return {"url": f"https://art.example/{name}.png", "thumb": f"https://art.example/{name}.png", "author": "mika", **more}


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    with open_window() as window:
        client = window.steamgriddb_client
        window.fetched, window.downloads, window.cards = [], [], 4
        window.answer = lambda _url: png()
        client.has_api_key = lambda: True
        client.get_game_by_steam_appid = lambda _app_id: 100

        def get_assets(_game, kind, **options):
            window.fetched.append((kind, options["nsfw"], options["animated"]))
            return [asset(f"{kind}{number}") for number in range(window.cards)]

        def download(url, timeout=12):
            window.downloads.append(url)
            return window.answer(url)

        client.get_assets, client.download_image_bytes = get_assets, download
        client.get_fallback_assets = lambda **_kw: []
        yield window


def press(app, *actions):
    for action in actions:
        app._handle_controller_action(action)


def settle(app, seconds=0.3):
    """Long enough for something to happen that must not happen."""
    end = time.monotonic() + seconds
    pump(app, lambda: time.monotonic() > end)


def spot(page):
    return page.zone, page.focus_index


# ------------------------------------------------------------ opening and leaving


def test_the_pad_reaches_everything(app):
    page = artwork_page(app)
    searched(app, page)
    assert spot(page) == (ITEMS, 0)
    press(app, ACTION_LEFT)
    assert page.focused().name == "Cover"
    seen = []
    for _ in range(7):
        press(app, ACTION_DOWN)
        seen.append(page.focused().name)
    assert seen == ["Wide cover", "Banner", "Logo", "Icon", "From a file", "Adult", "Animated"]
    press(app, ACTION_RIGHT)
    assert spot(page) == (ITEMS, 0)
    press(app, ACTION_UP)
    assert page.zone == STRIP and page.focused().name == "done"
    press(app, ACTION_SELECT)
    assert not page.alive()
    assert dialogs.open_overlays(app) == [] and app._modal_controller_stack == []


def test_back_leaves(app):
    page = artwork_page(app)
    press(app, ACTION_BACK)
    assert not page.alive()


def test_the_strip_says_what_there_is(app):
    app.steamgriddb_client.get_fallback_assets = lambda **_kw: [
        asset("s", source="Steam CDN"), asset("v", source="VNDB")
    ]
    page = artwork_page(app)
    assert "Looking for covers…" in texts(page.strip)
    searched(app, page)
    assert {"Choose a cover", "Sample VN", "6 covers from Steam, VNDB and SteamGridDB"} <= set(texts(page.strip))
    assert [item.widget.name for item in page.items] == ["Steam", "VNDB", *["by mika"] * 4]
    app.cards, app.steamgriddb_client.get_fallback_assets = 1, lambda **_kw: []
    page.open_kind(ICON)
    searched(app, page)
    assert {"Choose an icon", "1 icon from SteamGridDB"} <= set(texts(page.strip))


# ------------------------------------------------------------ the search


def test_opening_looks_for_covers_once(app):
    page = artwork_page(app)
    assert len(searched(app, page)) == 4
    settle(app)
    assert app.fetched == [("capsule", True, True)] and len(app.downloads) == 4


def test_a_quick_change_replaces_the_first_search(app):
    page = artwork_page(app)
    press(app, ACTION_NEXT_TAB)
    searched(app, page)
    settle(app)
    assert app.fetched == [("wide", True, True)]


def test_a_browser_that_is_closed_at_once_looks_for_nothing(app):
    artwork_page(app).close()
    settle(app)
    assert app.fetched == []


def test_going_back_to_a_kind_costs_no_network(app):
    page = artwork_page(app)
    first = searched(app, page)
    press(app, ACTION_NEXT_TAB)
    assert searched(app, page) != first
    press(app, ACTION_PREV_TAB)
    assert page.found.whole and searched(app, page) == first and len(page.items) == 4
    settle(app)
    assert [fetch[0] for fetch in app.fetched] == ["capsule", "wide"]


@pytest.mark.parametrize("name, options", [("Adult", (False, True)), ("Animated", (True, False))])
def test_a_switch_looks_once_and_keeps_the_focus(app, name, options):
    page = artwork_page(app)
    searched(app, page)
    app.fetched.clear()
    page._focus(COLUMN, [item.name for item in page.column].index(name))
    press(app, ACTION_SELECT)
    searched(app, page)
    settle(app)
    assert [fetch[1:] for fetch in app.fetched] == [options]
    assert page.focused().name == name
    assert app.config_manager.config.get("steamgriddb_nsfw", True) is True  # the settings stay


def test_a_slow_answer_for_an_old_kind_is_dropped(app):
    go_on, asked = threading.Event(), threading.Event()

    def get_assets(_game, kind, **_options):
        if kind == "hero":
            asked.set()
            assert go_on.wait(10)
        return [asset(kind)]

    app.steamgriddb_client.get_assets = get_assets
    page = artwork_page(app, "hero")
    pump(app, asked.is_set)
    page.open_kind(WIDE)
    assert searched(app, page) == ["https://art.example/wide.png"]
    go_on.set()
    settle(app)
    assert searched(app, page) == ["https://art.example/wide.png"] and len(page.items) == 1


def test_closing_stops_the_downloads(app):
    app.cards, go_on = 30, threading.Event()

    def slow(_url):
        assert go_on.wait(10)
        return png()

    app.answer = slow
    page = artwork_page(app)
    pump(app, lambda: len(app.downloads) == module.DOWNLOAD_POOL_SIZE)
    errors = []
    app.report_callback_exception = lambda *error: errors.append(error)
    page.close()
    go_on.set()
    settle(app)
    assert len(app.downloads) == module.DOWNLOAD_POOL_SIZE and errors == []


def test_closing_during_the_search_asks_for_nothing_more(app):
    client, asked, go_on = app.steamgriddb_client, threading.Event(), threading.Event()

    def slow_search(_app_id):
        asked.set()
        assert go_on.wait(10)
        return 100

    client.get_game_by_steam_appid = slow_search
    client.get_fallback_assets = lambda **_kw: app.fetched.append("fallback") or []
    page = artwork_page(app)
    pump(app, asked.is_set)
    page.close()
    go_on.set()
    settle(app)
    assert app.fetched == []


def test_a_picture_that_cannot_be_loaded_gets_no_card(app):
    app.answer = lambda url: None if "capsule1" in url else b"broken" if "capsule2" in url else png()
    page = artwork_page(app)
    assert searched(app, page) == ["https://art.example/capsule0.png", "https://art.example/capsule3.png"]
    assert len(page.items) == 2


# ------------------------------------------------------------ the focus


def test_the_focus_goes_to_the_first_picture_when_it_comes(app):
    go_on = threading.Event()
    app.answer = lambda _url: png() if go_on.wait(10) else None
    page = artwork_page(app)
    pump(app, lambda: app.downloads)
    assert page.zone == COLUMN and page.items == []
    go_on.set()
    searched(app, page)
    assert spot(page) == (ITEMS, 0)


def test_the_focus_stays_where_the_user_went_meanwhile(app):
    go_on = threading.Event()
    app.answer = lambda _url: png() if go_on.wait(10) else None
    page = artwork_page(app)
    pump(app, lambda: app.downloads)
    press(app, ACTION_DOWN)
    go_on.set()
    searched(app, page)
    assert page.focused().name == "Wide cover"


def test_moves_go_by_the_columns_on_the_page(app):
    app.cards = 20
    page = artwork_page(app)
    for kind, columns in ((CAPSULE, 5), (ICON, 7), (HERO, 2)):
        page.open_kind(kind)
        searched(app, page)
        press(app, ACTION_RIGHT)
        first = page.items[1].widget
        press(app, ACTION_DOWN)
        assert spot(page) == (ITEMS, 1 + columns)
        assert page.focused().widget.winfo_rootx() == first.winfo_rootx()
        press(app, ACTION_UP)
        assert spot(page) == (ITEMS, 1)


def test_another_size_of_the_window_keeps_pictures_and_focus(app):
    page = artwork_page(app)
    searched(app, page)
    press(app, ACTION_RIGHT)
    app.geometry("1000x610")
    pump(app, lambda: page.layout.compact)
    assert len(page.items) == 4 and spot(page) == (ITEMS, 1) and len(app.fetched) == 1


@pytest.mark.parametrize("has_key", [True, False])
def test_nothing_found_leads_on(app, has_key):
    app.cards = 0
    app.steamgriddb_client.has_api_key = lambda: has_key
    opened = []
    app._open_settings = opened.append
    page = artwork_page(app)
    searched(app, page)
    assert "No covers found" in texts(page.list)
    assert page.zone == ITEMS and page.focused().name == ("From a file" if has_key else "Open Settings")
    press(app, ACTION_SELECT)
    if has_key:
        assert "new cover" in only_dialog(app).title
    else:
        assert opened == ["artwork"] and not page.alive()


# ------------------------------------------------------------ moving pictures


def test_only_the_picture_with_the_focus_moves(app):
    names = [f"m{number}" for number in range(3)]
    app.steamgriddb_client.get_assets = lambda *_a, **_kw: [
        asset(name, url=f"https://art.example/{name}.gif", is_animated=True) for name in names
    ]
    app.answer = lambda url: moving() if url.endswith(".gif") else png()

    def loaded():
        return [url.rsplit("/", 1)[1] for url in app.downloads if url.endswith(".gif")]

    page = artwork_page(app)
    searched(app, page)
    pump(app, lambda: page._moving and page._moving.frames)
    settle(app)
    assert loaded() == ["m0.gif"]
    press(app, ACTION_RIGHT)
    pump(app, lambda: page._moving and page._moving.url.endswith("m1.gif") and page._moving.frames)
    assert loaded() == ["m0.gif", "m1.gif"]
    press(app, ACTION_LEFT, ACTION_LEFT)
    assert page.zone == COLUMN and page._moving is None
    page.close()
    settle(app, 0.1)


def test_a_long_moving_picture_is_cut(app):
    app.steamgriddb_client.get_assets = lambda *_a, **_kw: [asset("m", url="https://art.example/m.gif", is_animated=True)]
    long = moving(module.MAX_ANIMATION_FRAMES + 30)
    app.answer = lambda url: long if url.endswith(".gif") else png()
    page = artwork_page(app)
    pump(app, lambda: page._moving and page._moving.frames)
    assert len(page._moving.frames) == module.MAX_ANIMATION_FRAMES


def test_nothing_moves_when_the_user_does_not_want_it(app):
    app.steamgriddb_client.get_assets = lambda *_a, **_kw: [asset("m", url="https://art.example/m.gif", is_animated=True)]
    app.config_manager.config["steamgriddb_animated"] = False
    page = artwork_page(app)
    searched(app, page)
    settle(app)
    assert app.downloads == ["https://art.example/m.png"] and page._moving is None


def test_downloads_use_a_small_pool(app):
    lock, now, most = threading.Lock(), [], []

    def slow(url):
        with lock:
            now.append(url)
            most.append(len(now))
        time.sleep(0.05)
        with lock:
            now.remove(url)
        return png()

    app.cards, app.answer = 9, slow
    searched(app, artwork_page(app))
    assert 1 < max(most) <= module.DOWNLOAD_POOL_SIZE


# ------------------------------------------------------------ choosing one


def test_the_chosen_picture_is_marked(app):
    chosen = []
    app.cover_manager.download_and_set_specific_asset = lambda **choice: chosen.append(choice) or True
    page = artwork_page(app)
    searched(app, page)
    press(app, ACTION_RIGHT, ACTION_SELECT)
    pump(app, lambda: not jobs.running(app))
    assert (chosen[0]["app_id"], chosen[0]["asset_type"], chosen[0]["url"]) == (APP_ID, "capsule", page.items[1].name)
    assert {"Cover changed", "The new cover is in place.", "Sample VN"} <= set(texts(page.strip))
    assert ["In use" in " ".join(texts(item.widget)) for item in page.items] == [False, True, False, False]
    press(app, ACTION_NEXT_TAB, ACTION_PREV_TAB)
    assert "Choose a cover" in texts(page.strip)
    assert ["In use" in " ".join(texts(item.widget)) for item in page.items] == [False, True, False, False]
    press(app, ACTION_SELECT)
    pump(app, lambda: not jobs.running(app))
    assert ["In use" in " ".join(texts(item.widget)) for item in page.items] == [True, False, False, False]


def test_a_search_that_ends_later_leaves_what_is_said_about_the_picture(app, tmp_path):
    go_on = threading.Event()
    app.answer = lambda _url: png() if go_on.wait(10) else None
    app.cover_manager.set_specific_grid_asset = lambda *_a: True
    picture = tmp_path / "own.png"
    picture.write_bytes(png())
    page = artwork_page(app)
    pump(app, lambda: app.downloads)
    page.use_file(picture)
    pump(app, lambda: not jobs.running(app))
    assert "Cover changed" in texts(page.strip)
    go_on.set()
    searched(app, page)
    assert "Cover changed" in texts(page.strip)


def test_a_file_that_is_no_picture(app, tmp_path):
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not a picture")
    page = artwork_page(app)
    page.use_file(broken)
    pump(app, lambda: not jobs.running(app))
    assert "That did not work" in texts(page.strip)
    assert "broken.png could not be used as the cover" in " ".join(texts(page.strip)) and "broken.png" in footer(app)


@pytest.mark.parametrize("source", ["local file", "download"])
@pytest.mark.parametrize("kind, start", [(WIDE, "Saved only in Furokuya"), (LOGO, "Not applied")], ids=["wide", "logo"])
def test_an_unknown_steam_account_is_not_shown_as_applied(app, tmp_path, monkeypatch, source, kind, start):
    root = tmp_path / "Steam"  # two profiles and no recorded login
    for account in ("10001", "10002"):
        (root / "userdata" / account / "config").mkdir(parents=True)
    monkeypatch.setattr(app.cover_manager, "_resolve_steam_root", lambda _root: root)
    picked = tmp_path / "picture.png"
    picked.write_bytes(png())
    page = artwork_page(app, kind.key)
    if source == "download":
        page.use("https://art.example/picture.png")
    else:
        page.use_file(picked)
    pump(app, lambda: not jobs.running(app))
    said = " ".join(texts(page.strip))
    assert "That did not work" in said and start in said and "which account is in use" in said
    assert not list(root.rglob("grid"))
    # Once Steam says who is logged in, the same choice works and the note is gone.
    monkeypatch.setattr(app.cover_manager, "active_grid_dir", lambda _root=None: tmp_path / "grid")
    page.use_file(picked)
    pump(app, lambda: not jobs.running(app))
    assert f"{kind.name} changed" in texts(page.strip)
    assert app.cover_manager.asset_problem(APP_ID, kind.key) == ""
