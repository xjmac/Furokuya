"""Going through the library with the pad and the mouse: the next step of each game, where the focus is, and what is hidden."""

import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QGuiApplication

from furokuya import origin
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import (
    ACTION_BACK,
    ACTION_DOWN,
    ACTION_LEFT,
    ACTION_NEXT_TAB,
    ACTION_PREV_TAB,
    ACTION_QUICK_ACTION,
    ACTION_RIGHT,
    ACTION_SCAN,
    ACTION_SCROLL_DOWN,
    ACTION_SEARCH,
    ACTION_SELECT,
    ACTION_UP,
)
from furokuya.qt.constants import APPLY, GET_PATCH, PLAY, SHOW_AGAIN
from furokuya.qt.library_layout import stage_height
from furokuya.qt.theme import COLOR_ERROR, STRIP_NOTICE, STRIP_READY, ink_of
from tests.qt.helpers import click, find, keep_pad, move_to, opened, press_key, resize, type_text, wait_until
from tests.qt.helpers import close as close_window
from tests.qt.test_library import arm

READY, PATCHED, MISSING, CLEAN = (str(900001 + number) for number in range(4))


@pytest.fixture
def shelf(empty, monkeypatch, tmp_path):
    """A window as large as a Deck's with a game of each kind."""
    return filled(empty, monkeypatch, tmp_path, games(tmp_path))


def games(tmp_path) -> list:
    specs = [
        {"id": READY, "title": "Sample A ready", "patch": True},
        {"id": PATCHED, "title": "Sample B patched", "patch": True},
        {"id": MISSING, "title": "Sample C missing", "plus": True},
        {"id": CLEAN, "title": "Sample D clean"},
    ]
    for spec in specs:
        folder = tmp_path / spec["id"]
        folder.mkdir()
        spec["path"] = str(folder)
    (tmp_path / PATCHED / ".patch_applied.json").write_text("{}")
    return specs


def filled(window, monkeypatch, tmp_path, specs):
    owned, scan = arm(window, monkeypatch, tmp_path, specs)
    host = window.host
    resize(window, 1280, 800)
    scan()
    window.owned, window.scan = owned, scan
    window.played, window.opened_links = [], []
    monkeypatch.setattr(host, "run_play", lambda app_id, _game: window.played.append(app_id))
    monkeypatch.setattr("furokuya.qt.links.webbrowser.open", lambda url: window.opened_links.append(url) or True)
    keep_pad(window)
    return window


def press(window, *actions) -> None:
    for action in actions:
        window.host.handleAction(action)
        QGuiApplication.processEvents()


def select(window, app_id: str):
    """The stage shows this game."""
    window.host._input._load()
    assert window.host._input.screen.focus_on(app_id)
    window.host._input.publish(scroll=False, mark=True)
    stage = window.host.stage
    wait_until(lambda: stage._scene is not None and stage._scene.app_id == app_id)
    return stage._scene


def drawn(window) -> list:
    wait_until(lambda: not window.host.library._search_timer.isActive())
    return window.host.library.shown.ids()


def chips(window) -> list:
    return [row["label"] for row in window.host.shell._filters._rows if row["shown"]]


def tabs(window) -> list:
    shell, library = window.host.shell, window.host.library
    return [row["label"] for row in library.tabs._rows] if shell.tabsShown else []


def focused(window) -> str:
    return window.host.input.focusName


def hints(window) -> dict:
    return dict(window.host.shell._hint_rows)


def footer(window) -> str:
    return window.host.status.message


# -- the selected game and its next step


def test_every_status_has_its_words_and_its_button(shelf):
    said = {app_id: select(shelf, app_id)[4:7:2] for app_id in (READY, PATCHED, MISSING, CLEAN)}
    assert said == {
        READY: ("Ready to patch", APPLY),
        PATCHED: ("Patched", PLAY),
        MISSING: ("Patch missing", GET_PATCH),
        CLEAN: ("No patch known", PLAY),
    }


def test_a_game_that_is_not_installed_cannot_be_patched_from_here(empty, monkeypatch, tmp_path):
    specs = [{"id": READY, "title": "Sample A", "patch": True}, {"id": CLEAN, "title": "Sample D"}]
    window = filled(empty, monkeypatch, tmp_path, specs)
    scene = select(window, READY)
    assert (scene.button, scene.line) == ("Open", "Install the game in Steam first.")
    assert "Not installed." in scene.facts
    assert select(window, CLEAN).button == "Open"  # and it cannot be played
    assert "X" not in hints(window)
    press(window, ACTION_QUICK_ACTION)  # without a step of its own it opens the page
    assert window.host.pages.gameOpen and not window.played


def test_x_and_the_button_do_what_the_button_says(shelf):
    for app_id, step in {READY: APPLY, PATCHED: PLAY, MISSING: GET_PATCH, CLEAN: PLAY}.items():
        select(shelf, app_id)
        assert hints(shelf)["X"] == step and shelf.host.stage.button == step
    for app_id in (PATCHED, CLEAN):
        select(shelf, app_id)
        press(shelf, ACTION_QUICK_ACTION)
        click(find(shelf, "stageButton"))
    assert shelf.played == [PATCHED, PATCHED, CLEAN, CLEAN] and not shelf.host.pages.gameOpen
    select(shelf, MISSING)
    press(shelf, ACTION_QUICK_ACTION)
    assert shelf.opened_links == [f"https://vndb.org/v{MISSING}"]


def test_a_cover_opens_the_page_of_a_game_that_can_be_played(shelf):
    select(shelf, CLEAN)
    press(shelf, ACTION_SELECT)
    assert shelf.host.pages.gameAppId == CLEAN and not shelf.played


def test_the_button_is_for_the_game_on_the_stage(shelf):
    select(shelf, PATCHED)
    shelf.host.stage._settle.start(60_000)  # the stage follows a moment later
    shelf.host._input.screen.focus_on(CLEAN)
    shelf.host.library.note_focus()
    shelf.host.stage.press()
    assert shelf.played == [PATCHED]


def test_an_open_question_has_its_own_colour(shelf):
    shelf.host.repo.questions.append({"answer": None, "candidates": [{"app_id": MISSING}]})
    scene = select(shelf, MISSING)
    assert (scene.word, scene.button, scene.ink) == ("Is this your patch?", "Open", ink_of(STRIP_NOTICE))
    assert select(shelf, READY).ink == ink_of(STRIP_READY)


def test_no_match_has_no_stage(shelf):
    stage = shelf.host.stage
    wait_until(lambda: stage.shown)
    shelf.host.shell.setSearchText("nothing like this")
    wait_until(lambda: not stage.shown and not stage._fading)
    wait_until(lambda: shelf.host.emptyPage.shown)
    shelf.host.shell.setSearchText("")
    wait_until(lambda: stage.shown and stage.title == "Sample A ready")
    assert find(shelf, "stageTitle").isVisible()


def test_the_covers_begin_below_the_stage_and_the_search_box_does_not_move_them(shelf):
    grid = find(shelf, "libraryContent")
    place = grid.mapToScene(QPointF(0, 0)).y()
    assert place >= stage_height(1280, 800)
    press(shelf, ACTION_SEARCH)
    wait_until(lambda: find(shelf, "searchField").isVisible() and find(shelf, "searchField").height() > 20)
    wait_until(lambda: grid.mapToScene(QPointF(0, 0)).y() == place)
    press(shelf, ACTION_BACK)
    wait_until(lambda: not shelf.host.shell.searchShown)
    wait_until(lambda: grid.mapToScene(QPointF(0, 0)).y() == place)


def test_the_pointer_leaves_the_search_box_alone(shelf):
    select(shelf, READY)
    press(shelf, ACTION_SEARCH)
    wait_until(lambda: shelf.host._input._in_entry())
    move_to(find(shelf, "card" + MISSING))
    shelf.host._input._select_pointed()
    assert focused(shelf) == "search" and shelf.host.library._focused_app_id == READY


def test_the_empty_search_box_has_a_hint(shelf):
    press(shelf, ACTION_SEARCH)
    hint, field = find(shelf, "searchHint"), find(shelf, "searchField")
    wait_until(lambda: hint.isVisible() and shelf.host._input._in_entry())
    assert hint.property("text") == "Search titles"
    type_text(shelf, "Sample")
    wait_until(lambda: field.property("text") == "Sample" and not hint.isVisible())
    field.setProperty("text", "")
    wait_until(hint.isVisible)
    click(hint)
    type_text(shelf, "Tale")
    wait_until(lambda: field.property("text") == "Tale")


# -- where the focus is


def test_the_focus_follows_the_game_into_another_order(shelf):
    press(shelf, ACTION_DOWN)
    select(shelf, MISSING)
    shelf.host.shell.selectSort("Z-A")
    wait_until(lambda: drawn(shelf)[0] == CLEAN)
    assert shelf.host.library._focused_app_id == MISSING
    press(shelf, ACTION_RIGHT)
    assert focused(shelf) == PATCHED


def test_the_next_game_gets_the_focus_when_the_focused_one_leaves(shelf, tmp_path):
    shelf.host.shell.selectFilter("ready")
    extra = {"id": "900005", "title": "Sample E ready", "patch": True, "path": str(tmp_path / READY)}
    shelf.owned["900005"] = {"name": extra["title"], "is_installed": True, "path": extra["path"]}
    shelf.host.vndb_scanner.cache["900005"] = dict(shelf.host.vndb_scanner.cache[READY], vn_id="v900005", vn_title=extra["title"])
    shelf.host.repo.available_patches["900005"] = {"game_name": extra["title"]}
    shelf.owned["900005"]["path"] = str(tmp_path)
    shelf.scan()
    assert drawn(shelf) == [READY, "900005"]
    select(shelf, READY)
    (tmp_path / READY / ".patch_applied.json").write_text("{}")
    shelf.scan()
    wait_until(lambda: drawn(shelf) == ["900005"])
    assert shelf.host.library._focused_app_id == "900005"
    assert footer(shelf).endswith("Sample A ready is no longer in this view.")


def test_a_game_that_comes_before_it_leaves_the_focus_where_it_is(shelf):
    select(shelf, CLEAN)
    shelf.owned["900000"] = {"name": "Sample", "is_installed": False}
    shelf.host.vndb_scanner.cache["900000"] = dict(shelf.host.vndb_scanner.cache[CLEAN], vn_id="v900000", vn_title="Sample")
    shelf.scan()
    assert drawn(shelf)[0] == "900000" and shelf.host.library._focused_app_id == CLEAN
    press(shelf, ACTION_LEFT)
    assert focused(shelf) == MISSING


def test_a_scan_does_not_scroll_and_the_next_press_shows_the_focus_again(empty, monkeypatch, tmp_path):
    specs = [{"id": str(907000 + number), "title": f"Sample {number:02d}"} for number in range(60)]
    window = filled(empty, monkeypatch, tmp_path, specs)
    select(window, "907001")
    flick = find(window, "libraryContent")
    wait_until(lambda: flick.property("contentHeight") > 2 * flick.height())
    middle = flick.property("originY") + flick.property("contentHeight") / 2
    flick.setProperty("contentY", middle)
    window.scan()
    assert abs(flick.property("contentY") - middle) < 1
    press(window, ACTION_RIGHT)
    assert focused(window) == "907002"
    wait_until(lambda: flick.property("contentY") - flick.property("originY") < 60)


def test_right_and_back_stay_in_the_library_without_a_page(shelf):
    select(shelf, READY)
    press(shelf, ACTION_RIGHT, ACTION_BACK)
    assert focused(shelf) == PATCHED and shelf.host.input.zone == "LIBRARY"


def show_notice(window) -> None:
    window.host.config_manager.load_warning = "A backup was loaded."
    window.host._show_config_load_warning()
    wait_until(lambda: find(window, "noticeConfig").isVisible())


def test_a_notice_is_reached_and_dismissed_with_the_pad(shelf):
    show_notice(shelf)
    select(shelf, READY)
    press(shelf, ACTION_DOWN)
    assert shelf.host.input.zone == "NOTICE" and hints(shelf)["A"] == "Dismiss"
    press(shelf, ACTION_BACK)
    assert shelf.host.input.zone == "LIBRARY" and find(shelf, "noticeConfig").isVisible()
    press(shelf, ACTION_DOWN, ACTION_SELECT)
    assert shelf.host.input.zone == "LIBRARY"
    wait_until(lambda: not find(shelf, "noticeConfig").isVisible())
    press(shelf, ACTION_DOWN)
    assert shelf.host.input.zone == "LIBRARY"


def test_right_of_settings_is_the_notice(shelf):
    shelf.host._input._load()
    shelf.host._input.screen.focus_on("settings")
    press(shelf, ACTION_RIGHT)
    assert shelf.host.input.zone == "HEADER"
    show_notice(shelf)
    press(shelf, ACTION_RIGHT)
    assert shelf.host.input.zone == "NOTICE"


def test_every_control_of_the_bar_is_reached_and_pressed(shelf, monkeypatch):
    host, pressed = shelf.host, []
    for name in ("cycleSort", "switchView"):
        monkeypatch.setattr(host.shell, name, lambda name=name: pressed.append(name))
    for name in ("manual_scan", "open_add_game", "openSettings"):
        monkeypatch.setattr(host, name, lambda name=name: pressed.append(name))
    host._input._load()
    host._input.screen.focus_on("filter all")
    host._input.publish(scroll=False, mark=True)
    seen = []
    for _ in range(12):
        seen.append(host._input.screen.focused().name)
        press(shelf, ACTION_RIGHT)
    bar = ["filter all", "filter ready", "filter patched", "filter missing", "filter backup"]
    bar += ["search", "sort", "view", "scan", "add", "settings"]
    assert seen == [*bar, "settings"]
    for name in ("sort", "view", "scan", "add", "settings"):
        host._input.screen.focus_on(name)
        press(shelf, ACTION_SELECT)
    assert pressed == ["cycleSort", "switchView", "manual_scan", "open_add_game", "openSettings"]
    press(shelf, ACTION_NEXT_TAB)
    assert focused(shelf) == "filter ready" and host.shell.filter == "ready"


def test_a_filter_without_games_keeps_the_focus_on_the_bar(shelf):
    shelf.host.shell.selectFilter("patched")
    for name in ("missing", "backup", "all"):
        press(shelf, ACTION_NEXT_TAB)
        assert focused(shelf) == f"filter {name}" and shelf.host.input.showsRing


def test_a_page_keeps_the_pad_away_from_the_library(shelf):
    """Search and the filters are under the page, and a focus that was left there comes back to the page."""
    host = shelf.host
    select(shelf, MISSING)
    press(shelf, ACTION_SELECT)
    for action in (ACTION_SEARCH, ACTION_PREV_TAB, ACTION_NEXT_TAB):
        press(shelf, action)
        assert host.input.zone == "DETAIL" and host.shell.filter == "all" and not host.shell.searchShown
    host._input.screen.zone = "LIBRARY"
    press(shelf, ACTION_QUICK_ACTION)
    assert host.input.zone == "DETAIL" and not shelf.opened_links
    press(shelf, ACTION_BACK)
    assert not host.pages.gameOpen and focused(shelf) == MISSING
    host.openSettings()
    for action in (ACTION_SEARCH, ACTION_PREV_TAB, ACTION_NEXT_TAB):
        press(shelf, action)
        assert host.pages.settingsOpen and host.shell.filter == "all" and not host.shell.searchShown
    press(shelf, ACTION_BACK)
    assert not host.pages.settingsOpen


@pytest.fixture
def keyboard(monkeypatch):
    asked = []
    monkeypatch.setattr("furokuya.qt.shell.SteamOSHelper.show_onscreen_keyboard", lambda *_a, **_kw: asked.append("show"), raising=False)
    monkeypatch.setattr("furokuya.qt.shell.SteamOSHelper.hide_onscreen_keyboard", lambda *_a, **_kw: asked.append("hide"), raising=False)
    return asked


@pytest.mark.parametrize("action", [ACTION_DOWN, ACTION_NEXT_TAB])
def test_moving_away_from_the_search_ends_typing(shelf, keyboard, action):
    press(shelf, ACTION_SEARCH)
    wait_until(lambda: shelf.host._input._in_entry())
    press(shelf, ACTION_SCROLL_DOWN)
    assert shelf.host._input._in_entry()  # scrolling is not leaving
    keyboard.clear()
    press(shelf, action)
    wait_until(lambda: not shelf.host._input._in_entry())
    assert "hide" in keyboard and "show" not in keyboard


def test_a_search_opened_right_after_the_start_keeps_the_focus(shelf):
    press(shelf, ACTION_SEARCH)
    wait_until(lambda: shelf.host._input._in_entry())
    shelf.host._ensure_game_mode_focus()  # half a second after the start
    QGuiApplication.processEvents()
    assert shelf.host._input._in_entry()


def test_the_open_sort_list_takes_keys_and_keeps_the_pad_out(shelf, monkeypatch):
    host, scans = shelf.host, []
    monkeypatch.setattr(host, "manual_scan", lambda: scans.append(1))
    select(shelf, READY)
    host.shell.toggleSort()
    wait_until(lambda: find(shelf, "sortMenu").isVisible())
    for key in (Qt.Key.Key_Down, Qt.Key.Key_F3, Qt.Key.Key_F5):
        press_key(shelf, key)
    for action in (ACTION_DOWN, ACTION_QUICK_ACTION, ACTION_SELECT, ACTION_SCAN):
        host._handle_pad_action(action)
    assert host.shell.sortOpen and not scans and not host.pages.gameOpen
    assert host.library._focused_app_id == READY and host.shell.sortIndex == 1
    press_key(shelf, Qt.Key.Key_Escape)
    wait_until(lambda: not host.shell.sortOpen)
    host._handle_pad_action(ACTION_RIGHT)
    assert focused(shelf) == PATCHED


# -- hidden games


def hide(window, app_id: str) -> None:
    window.host.library.hide_game(app_id)


def test_a_hidden_game_leaves_the_library_and_its_counts(shelf):
    assert chips(shelf) == ["All 4", "Ready 1", "Patched 1", "Missing 1", "Backup 0"]
    select(shelf, READY)
    press(shelf, ACTION_SELECT, ACTION_UP, ACTION_RIGHT)  # from the first button of the page up to the ones on the picture
    page = shelf.host._game_page
    assert page.focused_name() == "Hide from library"
    press(shelf, ACTION_SELECT)
    assert shelf.host.pages.gameOpen  # a press that was meant for the library does not hide it
    wait_until(lambda: time.monotonic() >= page._ready_at["Hide from library"])
    press(shelf, ACTION_SELECT)
    assert not shelf.host.pages.gameOpen and drawn(shelf) == [PATCHED, MISSING, CLEAN]
    assert chips(shelf) == ["All 3", "Ready 0", "Patched 1", "Missing 1", "Backup 0", "Hidden 1"]
    assert footer(shelf) == "Sample A ready is hidden. You find it under Hidden."
    assert shelf.host.library._focused_app_id == PATCHED
    shelf.host.shell.setSearchText("Sample A")
    wait_until(lambda: drawn(shelf) == [])
    shelf.host.shell.setSearchText("")
    shelf.scan()
    assert drawn(shelf) == [PATCHED, MISSING, CLEAN]


def test_the_pad_finds_the_hidden_games_and_shows_them_again(shelf):
    hide(shelf, READY)
    hide(shelf, PATCHED)
    press(shelf, ACTION_PREV_TAB)  # from All to the last one
    assert shelf.host.shell.filter == "hidden" and drawn(shelf) == [READY, PATCHED]
    press(shelf, ACTION_DOWN)
    wait_until(lambda: shelf.host.stage._scene.app_id == READY and shelf.host.stage.button == SHOW_AGAIN)
    press(shelf, ACTION_QUICK_ACTION)
    assert not shelf.host.pages.gameOpen and drawn(shelf) == [PATCHED] and shelf.host.shell.filter == "hidden"
    assert footer(shelf) == "Sample A ready is back in the library."
    wait_until(lambda: shelf.host.stage._scene.app_id == PATCHED)
    click(find(shelf, "stageButton"))
    # Nothing is hidden any more, so its filter goes and the whole library is there.
    assert shelf.host.shell.filter == "all" and drawn(shelf) == [READY, PATCHED, MISSING, CLEAN]
    assert chips(shelf)[-1] == "Backup 0" and shelf.host.library._focused_app_id == PATCHED


def test_without_hidden_games_the_pad_skips_their_filter(shelf):
    press(shelf, ACTION_PREV_TAB)
    assert shelf.host.shell.filter == "backup"
    press(shelf, ACTION_NEXT_TAB, *[ACTION_RIGHT] * 5)
    assert shelf.host.shell.filter == "all" and focused(shelf) == "search"


def test_the_bar_remembers_its_control_when_the_filter_comes(shelf):
    shelf.host._input._load()
    shelf.host._input.screen.focus_on("scan")
    press(shelf, ACTION_BACK)
    hide(shelf, READY)
    press(shelf, ACTION_UP)
    assert focused(shelf) == "scan"


@pytest.mark.parametrize("size", [(1280, 800), (1060, 680), (1000, 610), (800, 520), (760, 480)])
@pytest.mark.parametrize("hidden", [False, True])
@pytest.mark.parametrize("games_each", [110, 2240])
def test_the_bar_has_room_for_everything(empty, size, hidden, games_each):
    shell = empty.host.shell
    shell.set_hidden(hidden)
    resize(empty, *size)
    for fid in ("all", "ready", "patched", "missing", "backup", "hidden"):
        shell.set_count(fid, games_each)
    for _pass in range(3):  # the row puts them in their places after they have their sizes
        QGuiApplication.processEvents()
        empty.window.contentItem().ensurePolished()
        wait_until(lambda: find(empty, "chipHidden").isVisible() is hidden and empty.window.grabWindow().width() > 0)
    names = [f"chip{one}" for one in ("All", "Ready", "Patched", "Missing", "Backup", *(["Hidden"] if hidden else []))]
    names += ["btnSearch", "btnSort", "btnView", "btnScan", "btnAdd", "btnSettings"]
    right = 0.0
    for name in names:
        item = find(empty, name)
        left = item.mapToScene(QPointF(0, 0)).x()
        assert left >= right - 0.5, name
        assert min(item.width(), item.height()) >= 44, name
        right = left + item.width()
    assert right <= size[0]


def test_hidden_games_stay_hidden_after_a_restart(monkeypatch, tmp_path):
    window = opened()
    try:
        saved = window.host.config_manager.update_and_save
        filled(window, monkeypatch, tmp_path, games(tmp_path))
        monkeypatch.setattr(window.host.config_manager, "update_and_save", saved)
        hide(window, READY)
        assert ConfigManager().hidden_games() == {READY: "Sample A ready"}
    finally:
        close_window(window)


def test_a_patch_for_a_hidden_game_asks_nothing_in_the_library(shelf, monkeypatch):
    asked = []
    monkeypatch.setattr("furokuya.qt.library.scan_note", lambda _repo, listed: asked.append(set(listed)) or "")
    hide(shelf, READY)
    assert asked[-1] == {PATCHED, MISSING, CLEAN}


# -- Japanese and Western visual novels


JA, EN, ZH, UNKNOWN = "900021", "900022", "900023", "900024"


@pytest.fixture
def origins(empty, monkeypatch, tmp_path):
    specs = [
        {"id": JA, "title": "Sample Cherry", "lang": "ja"},
        {"id": EN, "title": "Sample Diner", "lang": "en"},
        {"id": ZH, "title": "Sample Lotus", "lang": "zh"},
        {"id": UNKNOWN, "title": "Sample Mystery", "lang": None},
    ]
    return filled(empty, monkeypatch, tmp_path, specs)


def choose(window, which) -> list:
    window.host.config_manager.config["libraries"] = which
    window.host.library.apply()
    return drawn(window)


def test_all_are_together_until_something_else_is_chosen(origins):
    assert drawn(origins) == [JA, EN, ZH, UNKNOWN] and tabs(origins) == []
    assert choose(origins, ["?"]) == [JA, EN, ZH, UNKNOWN]


@pytest.mark.parametrize("which, kept", [(origin.ONLY_JAPANESE, JA), (origin.ONLY_WESTERN, EN)])
def test_only_one_kind_keeps_the_unknown_ones_and_says_what_is_left_out(origins, which, kept):
    assert choose(origins, which) == [kept, UNKNOWN]
    assert "2 others are left out" in footer(origins) and origins.host.shell._counts["all"] == 2
    assert choose(origins, origin.TOGETHER) == [JA, EN, ZH, UNKNOWN]


def test_separate_libraries_hold_every_game_once(origins):
    assert choose(origins, origin.SEPARATE) == [JA]
    assert tabs(origins) == ["Japanese 1", "Western 1", "Other 2"]
    origins.host.library.open_library("western")
    assert drawn(origins) == [EN]
    origins.host.library.open_library("other")
    assert drawn(origins) == [ZH, UNKNOWN]
    for app_id in (ZH, UNKNOWN):  # without a game in it, this one goes
        del origins.owned[app_id]
    origins.scan()
    wait_until(lambda: tabs(origins) == ["Japanese 1", "Western 1"])
    assert drawn(origins) == [JA]


def test_the_pad_switches_libraries(origins):
    choose(origins, origin.SEPARATE)
    press(origins, ACTION_UP, ACTION_UP, ACTION_RIGHT)
    assert focused(origins) == "library western" and drawn(origins) == [JA]
    press(origins, ACTION_SELECT)
    assert drawn(origins) == [EN] and focused(origins) == "library western"
    assert origins.host.config_manager.config["open_library"] == "western"
    press(origins, ACTION_LEFT, ACTION_SELECT, ACTION_DOWN, ACTION_DOWN)
    assert drawn(origins) == [JA] and focused(origins) == JA


def test_a_search_says_when_another_library_has_it(origins):
    choose(origins, origin.SEPARATE)
    origins.host.shell.setSearchText("diner")
    wait_until(lambda: origins.host.emptyPage.shown)
    assert origins.host.emptyPage.line.replace("\n", " ") == "No visual novel here matches “diner”. The search finds 1 in Western."


def test_a_hidden_game_is_under_hidden_in_its_own_library(origins):
    origins.host.config_manager.config["hidden_games"] = {EN: "Sample Diner"}
    choose(origins, origin.SEPARATE)
    assert tabs(origins) == ["Japanese 1", "Western 0", "Other 2"] and "Hidden" not in " ".join(chips(origins))
    origins.host.library.open_library("western")
    assert drawn(origins) == [] and origins.host.emptyPage.title == "Every game here is hidden"
    origins.host.shell.selectFilter("hidden")
    assert drawn(origins) == [EN]


@pytest.mark.parametrize("size", [(1280, 800), (1000, 610)])
def test_the_title_stays_below_the_rows_above_it(origins, size):
    origins.host.vndb_scanner.cache[JA]["vn_title"] = "Sample"
    origins.owned[JA]["name"] = "Sample Cherry and the very long tale of the seven lanterns by the river"
    resize(origins, *size)
    origins.scan()
    choose(origins, origin.SEPARATE)
    select(origins, JA)
    for action, above in ((None, "tabJapanese"), (ACTION_SEARCH, "searchField")):
        if action:
            press(origins, action)
        wait_until(lambda above=above: find(origins, above).isVisible())
        item, title = find(origins, above), find(origins, "stageTitle")
        wait_until(lambda: title.mapToScene(QPointF(0, 0)).y() >= item.mapToScene(QPointF(0, item.height())).y() - 1)  # noqa: B023


def test_a_problem_is_said_again_when_something_else_was_said_meanwhile(shelf):
    host = shelf.host
    host.set_notice("The patch failed. Nothing was changed.", COLOR_ERROR)
    wait_until(lambda: host.status.stripVisible)
    host.status.dismiss()
    assert not host.status.stripVisible
    host.set_notice("")
    host.set_notice("The patch failed. Nothing was changed.", COLOR_ERROR)
    wait_until(lambda: host.status.stripVisible)
    assert (host.status.stripLead, host.status.stripRest) == ("The patch failed.", "Nothing was changed.")


def test_the_window_asks_for_the_focus_after_the_start(empty, monkeypatch):
    """Game Mode gives the pad to the window that asked last."""
    asked = []
    with monkeypatch.context() as patched:
        patched.setattr(empty.host, "_window", SimpleNamespace(requestActivate=lambda: asked.append(1)))
        empty.host._ensure_game_mode_focus()
    assert asked == [1]
    wait_until(lambda: empty.host.focus_asked.called)
