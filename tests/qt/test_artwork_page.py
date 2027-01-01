"""The artwork browser with the pad, the mouse and touch: open, look around, choose, close. And its use of the network."""

import io
import threading
from unittest.mock import MagicMock

import pytest
from PIL import Image
from PySide6.QtCore import Qt

from furokuya import steam_guard, steam_live, steam_scanner
from furokuya.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_NEXT_TAB,
    ACTION_PREV_TAB,
    ACTION_RIGHT,
    ACTION_SEARCH,
    ACTION_SELECT,
    ACTION_UP,
)
from furokuya.qt import artwork_jobs as module
from furokuya.qt import closing, connection_question, jobs
from furokuya.qt.artwork_jobs import KINDS
from furokuya.qt.artwork_page import ArtworkPage
from furokuya.qt.column_page import COLUMN, ITEMS, STRIP
from furokuya.qt.constants import MIN_HEIGHT_COMPACT, MIN_WIDTH_COMPACT
from furokuya.qt.file_picker import PathPicker
from furokuya.qt.theme import STRIP_NOTICE
from furokuya.steamgriddb_client import Problem
from tests.qt.helpers import click, find, near, page_rows, page_says, press_key, resize, seek, wait_until

APP_ID = "900001"
CAPSULE, WIDE, HERO, LOGO, ICON = KINDS
SLOTS = {"capsule": "p.jpg", "wide": ".jpg", "hero": "_hero.jpg", "logo": "_logo.png", "icon": "_icon.png"}


def png(size=(10, 10), color="blue") -> bytes:
    data = io.BytesIO()
    Image.new("RGB", size, color=color).save(data, format="PNG")
    return data.getvalue()


def moving(frames=2, size=(10, 10), colors=None, form="GIF") -> bytes:
    data = io.BytesIO()
    colors = colors or [(number, 255 - number, 0) for number in range(frames)]
    pictures = [Image.new("RGB", size, color=color) for color in colors]
    pictures[0].save(data, format=form, save_all=True, append_images=pictures[1:], duration=30, loop=0)
    return data.getvalue()


def asset(name, **more):
    return {"url": f"https://art.example/{name}.png", "thumb": f"https://art.example/{name}.png", "author": "mika", **more}


@pytest.fixture
def app(empty, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    host = empty.host
    monkeypatch.setattr(host, "refresh_data", MagicMock())
    client = host.steamgriddb_client
    host.fetched, host.downloads, host.cards = [], [], 4
    host.answer = lambda _url: png()
    client.has_api_key = lambda: True
    client.get_game_by_steam_appid = lambda _app_id: 100

    def get_assets(_game, kind, **options):
        host.fetched.append((kind, options["nsfw"], options["animated"]))
        return [asset(f"{kind}{number}") for number in range(host.cards)]

    def download(url, timeout=12):
        host.downloads.append(url)
        return host.answer(url)

    client.get_assets, client.download_image_bytes = get_assets, download
    client.get_fallback_assets = lambda **_kw: []
    host._input.app_focused = True
    host._pad_in_hand = True
    host.shown = empty
    resize(empty, 1280, 800)
    return host


def artwork(app, kind=None, game=None):
    """The browser, on one kind of picture when it is given."""
    app.run_custom_artwork(APP_ID, game or {"name": "Sample VN"})
    page = app._open_overlays[-1]
    assert isinstance(page, ArtworkPage)
    if kind is not None:
        page.open_kind(kind)
    return page


def searched(page):
    """Wait until all the pictures are on the page."""
    wait_until(lambda: page.found.whole and "work" not in page._work and "search" not in page._timers)
    return [found["url"] for found, _small in page.found.pictures]


def press(app, *actions):
    for action in actions:
        app._handle_pad_action(action)


def spot(page):
    return page.zone, page.focus_index


def strip(page):
    return f"{page.view.value('word')} {page.view.value('stripLines')}".replace("\n", " ")


def names(page):
    return [row["name"] for row in page_rows(page) if row["kind"] == "picture"]


def marks(page):
    return [row["mark"] for row in page_rows(page) if row["kind"] == "picture"]


def threads():
    return [each for each in threading.enumerate() if each.name == "FurokuyaPage"]


def jobs_done(app):
    wait_until(lambda: not jobs.running(app))


def shown_color(app, key):
    """What is drawn in the middle of this card."""
    item = find(app.shown, key + "Picture").parentItem()
    middle = item.mapToScene(item.boundingRect().center())
    return app.shown.window.grabWindow().pixelColor(round(middle.x()), round(middle.y())).getRgb()[:3]


# ------------------------------------------------------------ opening and leaving


def test_the_pad_reaches_everything(app):
    page = artwork(app)
    searched(page)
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
    assert page.zone == STRIP and page.focused().name == "Done"
    press(app, ACTION_SELECT)
    assert not page.alive() and app._open_overlays == [] and app._modal_controller_stack == []


def test_back_leaves_and_its_pictures_go(app):
    page = artwork(app)
    searched(page)
    assert any(key.startswith(page._mark) for key in app.pictures._images)
    press(app, ACTION_BACK)
    assert not page.alive() and not any(key.startswith(page._mark) for key in app.pictures._images)
    page.close()  # a second time is harmless


def test_the_strip_says_what_there_is(app):
    app.steamgriddb_client.get_fallback_assets = lambda **_kw: [asset("s", source="Steam CDN"), asset("v", source="VNDB")]
    page = artwork(app)
    assert strip(page) == "Choose a cover Sample VN Looking for covers…"
    searched(page)
    assert strip(page) == "Choose a cover Sample VN 6 covers from Steam, VNDB and SteamGridDB"
    assert names(page) == ["Steam", "VNDB", *["by mika"] * 4]
    app.cards, app.steamgriddb_client.get_fallback_assets = 1, lambda **_kw: []
    page.open_kind(ICON)
    searched(page)
    assert strip(page) == "Choose an icon Sample VN 1 icon from SteamGridDB"


def test_the_hints(app):
    page = artwork(app)
    searched(page)
    assert page._hints() == [("A", "Use this one"), ("L1 R1", "Change type"), ("Y", "From a file"), ("B", "Done")]
    page._focus(COLUMN, 5)
    assert page._hints() == [("A", "From a file"), ("L1 R1", "Change type"), ("B", "Done")]


@pytest.mark.parametrize("non_steam", [False, True])
def test_a_game_from_steam_has_no_icon_to_choose(app, non_steam):
    page = artwork(app, game={"name": "Sample VN", "is_non_steam": non_steam})
    assert ("Icon" in [item.name for item in page.column]) is non_steam


def test_the_button_on_the_page_of_the_game_opens_it(app, tmp_path):
    game = {"steam_app_id": APP_ID, "name": "Sample VN", "path": str(tmp_path), "is_non_steam": False}
    game["status_info"] = app.library.compute_status(APP_ID, game)
    app.library.populate({APP_ID: game})
    app.library.press_card(APP_ID)
    wait_until(lambda: seek(app.shown, "game Artwork") is not None)
    click(find(app.shown, "game Artwork"))
    wait_until(lambda: app._open_overlays)
    assert isinstance(app._open_overlays[-1], ArtworkPage)


# ------------------------------------------------------------ the search


def test_opening_looks_for_covers_once(app):
    page = artwork(app)
    assert len(searched(page)) == 4
    assert app.fetched == [("capsule", True, True)] and len(app.downloads) == 4


def test_a_quick_change_replaces_the_first_search(app):
    page = artwork(app)
    press(app, ACTION_NEXT_TAB)
    searched(page)
    assert app.fetched == [("wide", True, True)]


def test_a_browser_that_is_closed_at_once_looks_for_nothing(app):
    page = artwork(app)
    page.close()
    assert page._timers == {} and not page.working() and app.fetched == []


def test_going_back_to_a_kind_costs_no_network(app):
    page = artwork(app)
    first = searched(page)
    press(app, ACTION_NEXT_TAB)
    assert searched(page) != first
    press(app, ACTION_PREV_TAB)
    assert page.found.whole and searched(page) == first and len(page.items) == 4 and not page.working()
    assert [fetch[0] for fetch in app.fetched] == ["capsule", "wide"]
    assert all(row["url"] for row in page_rows(page))


@pytest.mark.parametrize("name, options", [("Adult", (False, True)), ("Animated", (True, False))])
def test_a_switch_looks_once_and_keeps_the_focus(app, name, options):
    page = artwork(app)
    searched(page)
    app.fetched.clear()
    place = [item.name for item in page.column].index(name)
    page._focus(COLUMN, place)
    press(app, ACTION_SELECT)
    searched(page)
    assert [fetch[1:] for fetch in app.fetched] == [options]
    assert spot(page) == (COLUMN, place) and [row["on"] for row in page.view._column.rows[-2:]] == list(options)
    assert app.config_manager.config.get("steamgriddb_nsfw", True) is True  # the settings stay


def test_the_switches_begin_as_in_the_settings(app):
    app.config_manager.config.update(steamgriddb_nsfw=False, steamgriddb_animated=False)
    searched(artwork(app))
    assert app.fetched == [("capsule", False, False)]


def test_a_slow_answer_for_an_old_kind_is_dropped(app):
    go_on, asked = threading.Event(), threading.Event()

    def get_assets(_game, kind, **_options):
        if kind == "hero":
            asked.set()
            assert go_on.wait(20)
        return [asset(kind)]

    app.steamgriddb_client.get_assets = get_assets
    page = artwork(app, HERO)
    wait_until(asked.is_set)
    page.open_kind(WIDE)
    assert searched(page) == ["https://art.example/wide.png"]
    go_on.set()
    wait_until(lambda: not threads())
    assert searched(page) == ["https://art.example/wide.png"] and len(page.items) == 1


def test_a_kind_shown_before_stops_the_search_for_another(app):
    page = artwork(app)
    searched(page)
    go_on, answer = threading.Event(), app.steamgriddb_client.get_assets
    app.steamgriddb_client.get_assets = lambda *args, **more: go_on.wait(20) and answer(*args, **more)
    page.open_kind(WIDE)
    wait_until(page.working)
    page.open_kind(CAPSULE)
    assert not page.working()
    go_on.set()
    wait_until(lambda: not threads())
    assert all("capsule" in url for url in [*searched(page), *app.downloads])


def test_choosing_the_kind_that_is_shown_goes_to_its_pictures(app):
    page = artwork(app)
    searched(page)
    page.tell_state(STRIP_NOTICE, "One moment", "This cover is next.")
    page._focus(COLUMN, 0)
    press(app, ACTION_SELECT)
    assert page.zone == ITEMS and strip(page).startswith("One moment") and len(app.fetched) == 1


def test_closing_stops_the_downloads(app):
    app.cards, go_on = 30, threading.Event()

    def slow(_url):
        assert go_on.wait(20)
        return png()

    app.answer = slow
    page = artwork(app)
    wait_until(lambda: len(app.downloads) == module.DOWNLOAD_POOL_SIZE)
    page.close()
    go_on.set()
    wait_until(lambda: not threads())
    assert len(app.downloads) == module.DOWNLOAD_POOL_SIZE


def test_closing_during_the_search_asks_for_nothing_more(app):
    client, asked, go_on = app.steamgriddb_client, threading.Event(), threading.Event()

    def slow_search(_app_id):
        asked.set()
        assert go_on.wait(20)
        return 100

    client.get_game_by_steam_appid = slow_search
    client.get_fallback_assets = lambda **_kw: app.fetched.append("fallback") or []
    page = artwork(app)
    wait_until(asked.is_set)
    page.close()
    go_on.set()
    wait_until(lambda: not threads())
    assert app.fetched == []


def test_a_picture_that_cannot_be_loaded_gets_no_card(app):
    app.answer = lambda url: None if "capsule1" in url else b"broken" if "capsule2" in url else png()
    page = artwork(app)
    assert searched(page) == ["https://art.example/capsule0.png", "https://art.example/capsule3.png"]
    assert len(page.items) == 2


def test_downloads_use_a_small_pool(app):
    together, most, lock, go_on = [], [], threading.Lock(), threading.Event()

    def slow(url):
        with lock:
            together.append(url)
            most.append(len(together))
            if len(together) == module.DOWNLOAD_POOL_SIZE:
                go_on.set()
        assert go_on.wait(20)
        with lock:
            together.remove(url)
        return png()

    app.cards, app.answer = 9, slow
    searched(artwork(app))
    assert max(most) == module.DOWNLOAD_POOL_SIZE


def test_the_fallback_gets_the_cover_manager_of_the_window(app):
    seen = []
    app.steamgriddb_client.has_api_key = lambda: False
    app.steamgriddb_client.get_fallback_assets = lambda **asked: seen.append(asked) or []
    searched(artwork(app, game={"name": "Sample VN", "vndb": {"vn_id": "v1"}}))
    assert seen[0]["cover_manager"] is app.cover_manager and seen[0]["nsfw"] is True and seen[0]["vndb_meta"] == {"vn_id": "v1"}
    assert app.fetched == []  # SteamGridDB is not asked without a key


@pytest.mark.parametrize("fallbacks", [0, 1])
def test_a_problem_is_said_and_the_other_pictures_are_shown(app, fallbacks):
    client, asked = app.steamgriddb_client, []

    def refused(_game, _kind, **_options):
        asked.append(1)
        client._problems = None
        return []

    problem = Problem("key", "SteamGridDB refused the API key. Check it in Settings.")
    client.get_assets = refused
    client.get_fallback_assets = lambda **_kw: [asset("s", source="Steam CDN")] * fallbacks
    type(client).last_problem, kept = property(lambda _self: problem), type(client).__dict__["last_problem"]
    try:
        page = artwork(app)
        for count in (1, 2):  # an answer with a problem is not kept for the next look at the same kind
            searched(page)
            more = " These are from Steam and VNDB." if fallbacks else ""
            assert strip(page) == f"Choose a cover Sample VN {problem.text}{more}" and len(asked) == count
            assert page.view.value("stripGround") == STRIP_NOTICE[0]
            assert ("Open Settings" in [item.name for item in page.items]) is (fallbacks == 0)
            page.search()
    finally:
        type(client).last_problem = kept


# ------------------------------------------------------------ the focus and the sizes


def test_the_focus_goes_to_the_first_picture_when_it_comes(app):
    go_on = threading.Event()
    app.answer = lambda _url: png() if go_on.wait(20) else None
    page = artwork(app)
    wait_until(lambda: app.downloads)
    assert page.zone == COLUMN and page.items == []
    go_on.set()
    searched(page)
    assert spot(page) == (ITEMS, 0)


def test_the_focus_stays_where_the_user_went_meanwhile(app):
    go_on = threading.Event()
    app.answer = lambda _url: png() if go_on.wait(20) else None
    page = artwork(app)
    wait_until(lambda: app.downloads)
    press(app, ACTION_DOWN)
    go_on.set()
    searched(page)
    assert page.focused().name == "Wide cover"


def test_moves_go_by_the_columns_on_the_page(app):
    app.cards = 20
    page = artwork(app)
    for kind, columns in ((CAPSULE, 5), (ICON, 7), (HERO, 2)):
        page.open_kind(kind)
        searched(page)
        press(app, ACTION_RIGHT)
        first = page._places[page.focused().key]
        press(app, ACTION_DOWN)
        assert spot(page) == (ITEMS, 1 + columns)
        below = page._places[page.focused().key]
        assert below.x == first.x and below.y >= first.y + first.height
        press(app, ACTION_UP)
        assert spot(page) == (ITEMS, 1)


def test_another_size_of_the_window_keeps_pictures_and_focus(app):
    page = artwork(app)
    searched(page)
    press(app, ACTION_RIGHT)
    resize(app.shown, 1000, 610)
    wait_until(lambda: page.layout.compact)
    assert len(page.items) == 4 and spot(page) == (ITEMS, 1) and len(app.fetched) == 1


@pytest.mark.parametrize("size", [(1280, 800), (1000, 610), (MIN_WIDTH_COMPACT, MIN_HEIGHT_COMPACT)])
def test_everything_in_the_column_comes_into_sight(app, size):
    resize(app.shown, *size)
    page = artwork(app, game={"name": "Sample VN: A Title That Is Much Too Long For One Line " * 3})
    searched(page)
    column = find(app.shown, "pageColumn")
    for index, item in enumerate(page.column):
        page._focus(COLUMN, index)
        row = page.view._column.rows[index]
        wait_until(lambda row=row: column.property("contentY") <= row["y"] + 5
                   and row["y"] + row["height"] - 5 <= column.property("contentY") + column.height() + 0.5)
    assert (column.property("contentY") > 0) is (size[1] == MIN_HEIGHT_COMPACT)
    *_, kind, file, _adult, ends = page.view._column.rows
    assert file["y"] - kind["y"] - kind["height"] == page.layout.sized(12, 4)
    assert page.view.value("columnContent") == ends["y"] + ends["height"]
    done = find(app.shown, "strip done")
    assert done.mapToScene(done.boundingRect().bottomRight()).x() <= size[0]


def test_the_list_begins_anew_with_another_kind_and_stays_while_pictures_come(app):
    app.cards = 40
    page = artwork(app)
    searched(page)
    page._focus(ITEMS, 35)
    wait_until(lambda: page.view.scroll_y > 300 and page._in_view())
    where = page.view.scroll_y
    page.found.pictures.append(page.found.pictures[0])
    page._results_taken()
    assert page.view.scroll_y == pytest.approx(where, abs=2) and spot(page) == (ITEMS, 35)
    page.open_kind(WIDE)
    searched(page)
    assert page.view.scroll_y == 0 and spot(page) == (ITEMS, 0)


def test_the_list_begins_anew_when_a_switch_goes_back_to_what_was_shown(app):
    app.cards = 40
    page = artwork(app)
    searched(page)
    page._switch("nsfw")
    searched(page)
    page._focus(ITEMS, 35)
    wait_until(lambda: page.view.scroll_y > 300 and page._in_view())
    page._focus(COLUMN, 6)
    press(app, ACTION_SELECT)
    assert page.found.whole and page.view.scroll_y == 0 and len(app.fetched) == 2


def test_qt_gets_only_the_pictures_near_what_is_in_sight(app):
    app.cards = module.MAX_PICTURES + 5
    page = artwork(app, HERO)
    assert len(searched(page)) == module.MAX_PICTURES
    assert 4 <= len(page._addresses) < 20
    before = dict(page._addresses)
    page._redraw()
    assert page._addresses == before  # they are not made again
    page.open_kind(ICON)
    assert len([key for key in app.pictures._images if key.startswith(page._mark)]) == len(page._addresses)


@pytest.mark.parametrize("has_key", [True, False])
def test_nothing_found_leads_on(app, has_key):
    app.cards = 0
    app.steamgriddb_client.has_api_key = lambda: has_key
    opened = []
    app._open_settings = opened.append
    page = artwork(app)
    searched(page)
    assert "No covers found" in page_says(page) and strip(page).endswith("No covers found")
    assert ("With a free key from SteamGridDB" in page_says(page)) is not has_key
    assert page.zone == ITEMS and page.focused().name == ("From a file" if has_key else "Open Settings")
    press(app, ACTION_SELECT)
    if has_key:
        assert app._open_overlays[-1].title == "Which picture is the new cover?"
    else:
        assert opened == ["artwork"] and not page.alive()


def test_both_buttons_are_beside_each_other_where_one_picture_fills_the_line(app):
    app.cards = 0
    app.steamgriddb_client.has_api_key = lambda: False
    resize(app.shown, MIN_WIDTH_COMPACT, MIN_HEIGHT_COMPACT)
    page = artwork(app, HERO)
    searched(page)
    press(app, ACTION_RIGHT)
    assert page.focused().name == "From a file"


# ------------------------------------------------------------ what is drawn, and the mouse


def test_the_picture_is_drawn_and_a_click_chooses_it(app):
    app.answer = lambda _url: png((200, 300), (200, 30, 20))
    chosen = []
    app.cover_manager.download_and_set_specific_asset = lambda **choice: chosen.append(choice["url"]) or True
    page = artwork(app)
    searched(page)
    wait_until(lambda: seek(app.shown, "picture 2Picture") is not None and near(shown_color(app, "picture 2"), (200, 30, 20)))
    click(find(app.shown, "picture 2"))
    wait_until(lambda: chosen)
    jobs_done(app)
    assert chosen == ["https://art.example/capsule2.png"] and marks(page) == ["", "", "In use", ""]


def test_a_click_on_a_kind_and_on_a_switch(app):
    page = artwork(app)
    searched(page)
    click(find(app.shown, "column 1"))
    wait_until(lambda: page.kind is WIDE)
    searched(page)
    click(find(app.shown, "column animated"))
    wait_until(lambda: not page.animated)
    searched(page)
    assert app.fetched[-1] == ("wide", True, False)
    click(find(app.shown, "strip done"))
    wait_until(lambda: not page.alive())


# ------------------------------------------------------------ moving pictures


def test_only_the_picture_with_the_focus_moves(app):
    app.steamgriddb_client.get_assets = lambda *_a, **_kw: [
        asset(f"m{number}", url=f"https://art.example/m{number}.gif", is_animated=True) for number in range(3)
    ]
    app.answer = lambda url: moving() if url.endswith(".gif") else png()

    def loaded():
        return [url.rsplit("/", 1)[1] for url in app.downloads if url.endswith(".gif")]

    page = artwork(app)
    searched(page)
    wait_until(lambda: page._frames)
    assert loaded() == ["m0.gif"] and names(page) == ["by mika, moving"] * 3 and page.view.movingKey == "picture 0"
    press(app, ACTION_RIGHT)
    assert page._frames == [] and page.view.movingUrl == ""
    wait_until(lambda: page._frames)
    assert loaded() == ["m0.gif", "m1.gif"] and page.view.movingKey == "picture 1"
    press(app, ACTION_LEFT, ACTION_LEFT)
    assert page.zone == COLUMN and page._moving == "" and page._frames == [] and "moving" not in page._timers


def test_a_picture_with_one_frame_stays_as_it_is(app):
    app.steamgriddb_client.get_assets = lambda *_a, **_kw: [asset("m", url="https://art.example/m.gif", is_animated=True)]
    page = artwork(app)
    searched(page)
    wait_until(lambda: not page.working())
    assert len(app.downloads) == 2 and page._frames == [] and page.view.movingUrl == ""


def test_a_picture_that_was_left_while_it_was_loading_does_not_move(app):
    go_on = threading.Event()
    app.steamgriddb_client.get_assets = lambda *_a, **_kw: [asset("m", url="https://art.example/m.gif", is_animated=True)]
    app.answer = lambda url: moving() if url.endswith(".gif") and go_on.wait(20) else png()
    page = artwork(app)
    searched(page)
    page._focus(COLUMN, 0)
    assert not page.working()
    go_on.set()
    wait_until(lambda: not threads())
    assert page._frames == [] and page.view.movingUrl == ""


def test_the_moving_picture_is_drawn_over_the_still_one(app):
    red, green = (200, 30, 20), (20, 160, 40)
    app.steamgriddb_client.get_assets = lambda *_a, **_kw: [asset("m", url="https://art.example/m.gif", is_animated=True)]
    app.answer = lambda url: moving(size=(200, 300), colors=[red, green]) if url.endswith(".gif") else png((200, 300))
    page = artwork(app)
    searched(page)
    for color in (red, green, red):
        wait_until(lambda color=color: seek(app.shown, "picture 0Picture") is not None and near(shown_color(app, "picture 0"), color))
    assert not find(app.shown, "picture 0Picture").isVisible()
    assert len([key for key in app.pictures._images if "moving" in key]) <= 2  # the others are gone
    page._focus(STRIP)
    wait_until(lambda: near(shown_color(app, "picture 0"), (0, 0, 255)))


def test_a_long_moving_picture_is_cut(app):
    app.steamgriddb_client.get_assets = lambda *_a, **_kw: [asset("m", url="https://art.example/m.gif", is_animated=True)]
    long = moving(module.MAX_ANIMATION_FRAMES + 30)
    app.answer = lambda url: long if url.endswith(".gif") else png()
    page = artwork(app)
    wait_until(lambda: page._frames)
    assert len(page._frames) == module.MAX_ANIMATION_FRAMES


def test_nothing_moves_when_the_user_does_not_want_it(app):
    app.steamgriddb_client.get_assets = lambda *_a, **_kw: [asset("m", url="https://art.example/m.gif", is_animated=True)]
    app.config_manager.config["steamgriddb_animated"] = False
    page = artwork(app)
    searched(page)
    assert app.downloads == ["https://art.example/m.png"] and page._moving == "" and not page.working()


@pytest.mark.parametrize("more, thumb, animated, downloads", [
    ({"thumb": "https://art.invalid/1.png"}, png(), False, []),
    ({"thumb": "https://art.invalid/1.png"}, moving(colors=["red", "green", "blue"], form="WEBP"), True, ["full"]),
    # A video cannot be shown. The card is there all the same, and moves once it has the focus.
    ({"thumb": "https://art.invalid/1.webm", "is_animated": True}, b"video", True, ["full"]),
], ids=["still", "moving thumbnail", "video thumbnail"])
def test_the_browser_labels_what_moves(app, more, thumb, animated, downloads):
    app.steamgriddb_client.get_assets = lambda *_a, **_kw: [{"url": "https://art.invalid/full", "author": "mika", **more}]
    app.answer = lambda url: moving(colors=["red", "green", "blue"], form="WEBP") if url.endswith("full") else thumb
    page = artwork(app)
    searched(page)
    if animated:
        wait_until(lambda: page._frames)
    assert ["moving" in name for name in names(page)] == [animated] and bool(page._moving) is animated
    assert "https://art.invalid/1.webm" not in app.downloads
    assert [url.rsplit("/", 1)[1] for url in app.downloads if url.endswith("full")] == downloads


# ------------------------------------------------------------ choosing one


def test_the_chosen_picture_is_marked(app):
    chosen = []
    app.cover_manager.download_and_set_specific_asset = lambda **choice: chosen.append(choice) or True
    page = artwork(app)
    searched(page)
    press(app, ACTION_RIGHT, ACTION_SELECT)
    assert strip(page) == "One moment Furokuya puts the new cover in place. Sample VN"
    jobs_done(app)
    assert (chosen[0]["app_id"], chosen[0]["asset_type"], chosen[0]["url"]) == (APP_ID, "capsule", page.items[1].name)
    assert strip(page) == "Cover changed The new cover is in place. Sample VN" and marks(page) == ["", "In use", "", ""]
    assert app.status.message == "✅ The new cover of Sample VN is in place."
    press(app, ACTION_NEXT_TAB, ACTION_PREV_TAB)
    assert "Choose a cover" in strip(page) and marks(page) == ["", "In use", "", ""]
    press(app, ACTION_SELECT)
    jobs_done(app)
    assert marks(page) == ["In use", "", "", ""]


def test_a_search_that_ends_later_leaves_what_is_said_about_the_picture(app, tmp_path):
    go_on = threading.Event()
    app.answer = lambda _url: png() if go_on.wait(20) else None
    app.cover_manager.set_specific_grid_asset = lambda *_a: True
    picture = tmp_path / "own.png"
    picture.write_bytes(png())
    page = artwork(app)
    wait_until(lambda: app.downloads)
    page.use_file(picture)
    jobs_done(app)
    assert "Cover changed" in strip(page)
    go_on.set()
    searched(page)
    assert "Cover changed" in strip(page) and len(page.items) == 4


def test_a_file_that_is_no_picture(app, tmp_path):
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not a picture")
    page = artwork(app)
    page.use_file(broken)
    jobs_done(app)
    assert "That did not work broken.png could not be used as the cover. Choose a PNG, JPEG, WebP or BMP picture." in strip(page)
    assert "broken.png" in app.status.message and not any(marks(page))


@pytest.mark.parametrize("way", ["pad", "key"])
def test_y_opens_the_file_picker_and_back_stays_in_it(app, tmp_path, monkeypatch, way):
    image = tmp_path / "art" / "cover.png"
    image.parent.mkdir()
    image.write_bytes(png())
    applied = MagicMock(return_value=True)
    monkeypatch.setattr(app.cover_manager, "set_specific_grid_asset", applied)
    page = artwork(app)
    searched(page)
    if way == "pad":
        press(app, ACTION_SEARCH)
    else:
        press_key(app.shown, Qt.Key.Key_F4)
    picker = app._open_overlays[-1]
    assert isinstance(picker, PathPicker) and picker.over is page and picker.title == "Which picture is the new cover?"
    wait_until(lambda: not picker.working())
    picker.open_folder(image.parent)
    wait_until(lambda: not picker.working() and [item.name for item in picker.items] == ["cover.png"])
    press(app, ACTION_BACK)  # up a folder, not "close the browser"
    wait_until(lambda: not picker.working() and picker.folder == tmp_path)
    assert page.alive()
    press(app, ACTION_SELECT)
    wait_until(lambda: not picker.working() and [item.name for item in picker.items] == ["cover.png"])
    press(app, ACTION_SELECT)
    wait_until(lambda: applied.called)
    jobs_done(app)
    assert applied.call_args.args[:2] == (APP_ID, "capsule") and applied.call_args.args[2] == image.read_bytes()
    assert app._open_overlays == [page]


def test_the_library_and_the_page_of_the_game_show_the_new_picture(app, tmp_path, monkeypatch):
    covers, art = [], []
    monkeypatch.setattr(app.library, "note_cover", covers.append)
    monkeypatch.setattr(app, "follow_stage", lambda app_id="": art.append(app_id))
    app.cover_manager.set_specific_grid_asset = lambda *_a: True
    picture = tmp_path / "own.png"
    picture.write_bytes(png())
    artwork(app).use_file(picture)
    jobs_done(app)
    assert covers == [APP_ID] and art == [APP_ID]


# ------------------------------------------------------------ in Steam's folder


@pytest.fixture
def steam(tmp_path, monkeypatch):
    root = tmp_path / "Steam"
    grid = root / "userdata" / "10001" / "config" / "grid"
    grid.mkdir(parents=True)
    monkeypatch.setattr(steam_scanner.SteamScanner, "get_steam_root", staticmethod(lambda: root))
    return root, grid


@pytest.mark.parametrize("problem", [None, "account", "folder"])
@pytest.mark.parametrize("source", ["download", "local file"])
def test_the_browser_says_so_for_every_slot(app, tmp_path, steam, problem, source):
    root, grid = steam
    if problem == "account":
        (root / "userdata" / "10002").mkdir()  # nothing says which one is in use
    if problem == "folder":
        grid.rmdir()
        grid.write_text("not a folder")
    chosen = tmp_path / "chosen.png"
    chosen.write_bytes(png((600, 900)))
    app.cards, app.answer = 0, lambda _url: png((600, 900))
    page = artwork(app)
    for kind in KINDS:
        page.open_kind(kind)
        if source == "download":
            page.use("https://art.invalid/1.png")
        else:
            page.use_file(str(chosen))
        jobs_done(app)
        assert page.view.value("word") == (f"{kind.name} changed" if problem is None else "That did not work"), strip(page)
        assert (grid / (APP_ID + SLOTS[kind.key])).exists() is (problem is None)
    if problem == "account":
        assert "which account is in use" in strip(page)


def test_an_unknown_steam_account_keeps_the_cover_in_furokuya(app, tmp_path, steam, monkeypatch):
    (steam[0] / "userdata" / "10002").mkdir()
    picked, shown = tmp_path / "picture.png", []
    picked.write_bytes(png())
    monkeypatch.setattr(app.library, "note_cover", shown.append)
    page = artwork(app)
    page.use_file(picked, WIDE)
    jobs_done(app)
    assert strip(page).startswith("That did not work Saved only in Furokuya") and shown == [APP_ID]
    monkeypatch.setattr(app.cover_manager, "active_grid_dir", lambda _root=None: tmp_path / "grid")
    page.use_file(picked, WIDE)
    jobs_done(app)
    assert "Wide cover changed" in strip(page) and app.cover_manager.asset_problem(APP_ID, "wide") == ""


@pytest.mark.parametrize("runs, takes, said", [
    (True, True, "The new cover is in Steam now."),
    (True, False, "Steam shows it once it has been restarted."),
    (False, False, "The new cover is in place."),
])
def test_the_browser_says_when_steam_shows_it(app, tmp_path, steam, monkeypatch, runs, takes, said):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: runs)
    shown = MagicMock(return_value=takes)
    monkeypatch.setattr(steam_live, "show_new_picture", shown)
    app.config_manager.config[connection_question.ASKED_KEY] = True
    chosen = tmp_path / "chosen.png"
    chosen.write_bytes(png())
    page = artwork(app)
    page.use_file(str(chosen))
    jobs_done(app)
    assert said in strip(page)
    assert [call.args for call in shown.call_args_list] == ([(int(APP_ID), "capsule", steam[1])] if runs else [])


@pytest.mark.parametrize("when, said", [
    ("ICON_NOW", "in Steam now."), ("ICON_WAITS", "Close Steam once, and the icon is there"), ("", "the next time it starts."),
])
def test_an_icon_says_when_steam_shows_it(app, tmp_path, steam, monkeypatch, when, said):
    manager = app.non_steam_manager
    monkeypatch.setattr(manager, "show_icon", lambda _id, _name: getattr(manager, when) if when else "later")
    chosen = tmp_path / "chosen.png"
    chosen.write_bytes(png())
    page = artwork(app)
    page.use_file(chosen, ICON)
    jobs_done(app)
    assert strip(page).startswith("Icon changed") and said in strip(page)


def test_the_first_picture_asks_about_the_running_steam(app, tmp_path, steam, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_live, "show_new_picture", lambda *_a: False)
    app.non_steam_manager.steam_root = steam[0]
    chosen = tmp_path / "chosen.png"
    chosen.write_bytes(png())
    page = artwork(app)
    page.use_file(str(chosen))
    question = app._open_overlays[-1]
    assert question is not page and question.title == connection_question.TITLE and list(steam[1].iterdir()) == []
    question.choose(False)
    jobs_done(app)
    assert (steam[1] / f"{APP_ID}p.jpg").exists()


# ------------------------------------------------------------ results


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


@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("result, said", [
    (True, "in place"), (False, "could not load or save"), (RuntimeError("Disk full"), "Disk full"),
], ids=["worked", "refused", "error"])
def test_a_picture_that_was_downloaded_reports(app, closed, result, said):
    held = app.cover_manager.download_and_set_specific_asset = Held(result)
    page = artwork(app)
    page.use("https://art.example/a.png", HERO)
    wait_until(held.started.is_set)
    if closed:
        page.close()
    if result is not True:
        closing.plan_close(app)
    held.release.set()
    jobs_done(app)
    assert said in app.status.message and not jobs.closing(app)
    if closed and result is not True:
        dialog, = app._open_overlays
        assert dialog.title == "Artwork for Sample VN" and said in find(app.shown, "dialogBody").property("text")
    else:
        assert app._open_overlays == ([] if closed else [page])
        assert closed or said in strip(page)


def test_an_older_problem_does_not_hide_the_reason_of_this_one(app, tmp_path):
    app.cover_manager.asset_problem = lambda *_a: "Not applied: unknown account"
    page = artwork(app)
    page.use_file(tmp_path / "gone.png")
    jobs_done(app)
    assert "gone.png" in app.status.message and "unknown account" not in app.status.message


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
    page = artwork(app)
    for url in ("first", "second", "third"):
        page.use(url, HERO)
    page.use("other", LOGO)
    assert strip(page) == "One moment Another picture is still being put in place. This logo is next. Sample VN"
    slots.let("other", "third", "second", "first")
    jobs_done(app)
    # The one that waited and was replaced is not applied. Another slot is not touched by that.
    assert slots.log == [("hero", "first"), ("hero", "third"), ("logo", "other")] and slots.overlaps == 1


def test_a_local_file_waits_for_the_download(app, slots):
    page = artwork(app)
    page.use("first", CAPSULE)
    page.use_file(slots.file("own.png"))
    assert slots.log == []
    page.close()  # it was chosen, so it still counts
    slots.let("first")
    jobs_done(app)
    assert slots.log == [("capsule", "first"), ("capsule", "own.png")] and slots.overlaps == 1
    assert "in place" in app.status.message


def test_no_file_and_a_browser_that_is_gone_change_nothing(app, slots):
    page = artwork(app)
    page.use_file(None)
    page.close()
    page.use_file(slots.file("own.png"))
    assert slots.log == [] and not jobs.running(app)


def test_a_local_file_that_fails_after_closing_says_so(app, slots, tmp_path):
    page = artwork(app)
    page.use("first", CAPSULE)
    page.use_file(tmp_path / "gone.png")
    page.close()
    slots.let("first")
    jobs_done(app)
    assert "gone.png" in find(app.shown, "dialogBody").property("text") and "gone.png" in app.status.message


def test_a_failure_does_not_stop_the_next_one_and_a_new_browser_waits_too(app, slots):
    first = artwork(app)
    first.use("broken", HERO)
    first.close()
    artwork(app).use("second", HERO)
    slots.let("broken", "second")
    jobs_done(app)
    assert slots.log == [("hero", "broken"), ("hero", "second")] and slots.overlaps == 1


def test_closing_furokuya_waits_for_every_picture(app, slots):
    page = artwork(app)
    page.use("first", HERO)
    page.use("second", LOGO)
    closing.plan_close(app)
    page.use("too late", WIDE)
    assert strip(page) == f"Furokuya is closing {jobs.CLOSING_MESSAGE} Sample VN"
    slots.let("first", "second")
    wait_until(lambda: app._destroyed)
    assert slots.log == [("hero", "first"), ("logo", "second")]


def test_covers_from_vndb_follow_the_settings_for_the_window_and_for_new_games(app):
    assert app.non_steam_manager.cover_manager is app.cover_manager
    explicit = "https://t.vndb.org/cv/90/900001.jpg"
    answer = MagicMock(status_code=200)
    answer.json.return_value = {"results": [{"id": "v1", "image": {"url": explicit, "sexual": 2, "violence": 0}}]}
    app.cover_manager._session = MagicMock(post=lambda *_a, **_kw: answer)
    for wanted in (False, True):
        app.config_manager.update_and_save({"steamgriddb_nsfw": wanted})
        assert app.cover_manager.fetch_vndb_cover(vn_id="v1") == (explicit if wanted else None)


def test_the_switch_for_adult_pictures_counts_for_vndb_too(app):
    seen = []
    app.steamgriddb_client.has_api_key = lambda: False
    app.steamgriddb_client.get_fallback_assets = lambda **asked: seen.append(asked["nsfw"]) or []
    page = artwork(app)
    searched(page)
    page._focus(COLUMN, [item.name for item in page.column].index("Adult"))
    press(app, ACTION_SELECT)
    searched(page)
    press(app, ACTION_SELECT)
    searched(page)
    assert seen[:2] == [True, False] and app.config_manager.config.get("steamgriddb_nsfw", True) is True
