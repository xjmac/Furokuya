"""What the library shows when a list has no games: Furoko, a reason and what to do next."""

import threading

import pytest
from PIL import Image
from PySide6.QtCore import QPointF

from furokuya.qt import empty_page
from furokuya.qt.empty_page import (
    ADD,
    ALL_THERE,
    CLEAR_SEARCH,
    HIDING,
    INVITING,
    LOOKING,
    PATCHING,
    PICTURES,
    SCAN,
    SCAN_AGAIN,
    SEARCH_ALL,
    SEARCHED,
    SHOW_ALL,
    SHOW_HIDDEN,
    SHOW_READY,
    SHRUG,
    _her_place,
    picture,
    sprite,
    what_to_say,
)

from tests.qt.helpers import click, find, resize, wait_until
from tests.qt.test_library import arm

SIZES = [(1920, 1080), (1280, 800), (1000, 610), (800, 520)]


@pytest.mark.parametrize(
    "shown, counts, more, pose, buttons",
    [
        ("ready", {"all": 2}, {}, SHRUG, (SHOW_ALL, SCAN_AGAIN)),
        ("patched", {"all": 2}, {}, PATCHING, (SHOW_ALL,)),
        ("patched", {"all": 2, "ready": 1}, {}, PATCHING, (SHOW_READY, SHOW_ALL)),
        ("missing", {"all": 2}, {}, ALL_THERE, (SHOW_ALL,)),
        ("backup", {"all": 2}, {}, HIDING, (SHOW_ALL,)),
        ("hidden", {"all": 2}, {}, SHRUG, (SHOW_ALL,)),
        ("all", {}, {}, INVITING, (SCAN, ADD)),
        ("ready", {}, {}, INVITING, (SCAN, ADD)),
        ("all", {"hidden": 3}, {}, HIDING, (SHOW_HIDDEN, ADD)),
        ("all", {}, {"scanning": True}, LOOKING, ()),
        ("ready", {"all": 2}, {"scanning": True}, LOOKING, (SHOW_ALL,)),
        ("all", {"all": 2}, {"query": "diner"}, SEARCHED, (CLEAR_SEARCH,)),
        ("ready", {"all": 2}, {"query": "diner"}, SEARCHED, (CLEAR_SEARCH, SEARCH_ALL)),
        ("all", {"all": 2}, {"query": "diner", "scanning": True}, SEARCHED, (CLEAR_SEARCH,)),
    ],
)
def test_every_empty_list_has_its_own_pose_and_buttons(shown, counts, more, pose, buttons):
    said = what_to_say(shown, counts, **more)
    assert (said.pose, said.buttons) == (pose, buttons)
    assert said.title and said.line


def test_the_line_names_what_was_searched_and_where():
    assert what_to_say("ready", {"all": 1}, query="diner").line == "No visual novel in “Ready” matches “diner”."
    found = what_to_say("all", {"all": 1}, query="diner", elsewhere="The search finds 1 in Western.").line
    assert found == "No visual novel here matches “diner”. The search finds 1 in Western."
    assert len(what_to_say("all", {"all": 1}, query="x" * 500).line) < 100


def test_an_empty_library_says_which_games_a_setting_leaves_out():
    assert what_to_say("all", {}, left_out="2 others are left out").line == "2 others are left out"


@pytest.mark.parametrize("pose", [SHRUG, SEARCHED, ALL_THERE, HIDING, INVITING, LOOKING, PATCHING])
def test_there_is_a_picture_of_every_pose(pose):
    assert picture(pose, (500, 300), 40).size == (500, 300)


@pytest.mark.parametrize("pose", [SHRUG, SEARCHED, ALL_THERE, HIDING, INVITING, LOOKING, PATCHING])
def test_her_sprite_keeps_its_shape(pose):
    with Image.open(PICTURES / f"{pose}.webp") as src:
        wide = 200
        drawn = sprite(pose, wide)
        assert drawn.mode == "RGBa"
        assert drawn.size == (wide, max(1, round(wide * src.height / src.width)))


def _games(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    return [
        {"id": "900001", "title": "First VN", "path": str(first)},
        {"id": "900002", "title": "Second VN", "path": str(second)},
    ]


def _fits(window):
    host = window.host
    page = host.emptyPage
    assert page.is_drawn() and page.says is not None
    width, height, above = page._size
    her_left, her_top, wide = _her_place((width, height), above)
    assert her_top >= 0
    with Image.open(PICTURES / f"{page.says.pose}.webp") as src:
        sprite_h = round(wide * src.height / src.width)
    assert her_top + sprite_h * 0.45 <= height
    assert page.titleY >= 0
    assert page.titleY < page.lineY
    assert find(window, "emptyTitle").property("text") == page.title
    assert find(window, "emptyLine").property("text") == page.line
    for button in page._words.buttons:
        assert button["placeX"] + button["wide"] <= her_left
        assert button["placeY"] >= page.lineY - 4
        assert button["placeY"] + button["high"] <= height - above
    primary = find(window, "emptyPrimary")
    assert primary.isVisible()
    assert primary.height() >= 44
    assert primary.property("text") == page.says.buttons[0]


def test_it_takes_the_place_of_the_games_and_gives_it_back(empty, monkeypatch, tmp_path):
    _owned, scan = arm(empty, monkeypatch, tmp_path, _games(tmp_path))
    scan()
    for view in ("Posters", "List"):
        if empty.host.shell.viewName != view:
            empty.host.shell.switchView()
        empty.host.shell.selectFilter("backup")
        wait_until(lambda: empty.host.emptyPage.is_drawn())
        assert find(empty, "libraryContent").isVisible() is False
        assert find(empty, "emptyPicture").isVisible()
        empty.host.shell.selectFilter("all")
        wait_until(lambda: not empty.host.emptyPage.shown and empty.host.library.shown.rowCount() == 2)
        assert find(empty, "libraryContent").isVisible()


def test_the_words_and_buttons_fit_beside_her(empty, monkeypatch, tmp_path):
    _owned, scan = arm(empty, monkeypatch, tmp_path, _games(tmp_path)[:1])
    scan()
    for width, height in SIZES:
        resize(empty, width, height)
        empty.host.shell.setSearchText("a rather long name of a visual novel that nobody has")
        wait_until(lambda: empty.host.emptyPage.says is not None and empty.host.emptyPage.says.pose == SEARCHED)
        for fid in ("all", "ready", "patched", "missing", "backup"):
            empty.host.shell.selectFilter(fid)
            wait_until(lambda: empty.host.emptyPage.is_drawn() and empty.host.emptyPage._size[0] == width)
            _fits(empty)
        empty.host.shell.selectFilter("all")
        empty.host.shell.setSearchText("")
        wait_until(lambda: empty.host.library.shown.rowCount() == 1 and empty.host.shell.searchText == "")


def test_it_is_drawn_again_when_the_window_has_another_size(empty, monkeypatch, tmp_path):
    _owned, scan = arm(empty, monkeypatch, tmp_path, _games(tmp_path)[:1])
    scan()
    empty.host.shell.selectFilter("backup")
    wait_until(lambda: empty.host.emptyPage.is_drawn())
    before = empty.host.emptyPage._size
    width, height = (1280, 800) if empty.window.width() == 1000 else (1000, 610)
    resize(empty, width, height)
    wait_until(lambda: empty.host.emptyPage._size != before and empty.host.emptyPage.is_drawn())
    assert empty.host.emptyPage._size[0] == width


def test_the_buttons_lead_out_of_the_empty_list(empty, monkeypatch, tmp_path):
    _owned, scan = arm(empty, monkeypatch, tmp_path, _games(tmp_path))
    scan()
    empty.host.shell.selectFilter("ready")
    wait_until(lambda: empty.host.emptyPage.says is not None and empty.host.emptyPage.says.buttons[0] == SHOW_ALL)
    click(find(empty, "emptyPrimary"))
    wait_until(lambda: empty.host.library.shown.ids() == ["900001", "900002"])
    assert empty.host.shell.filter == "all"

    empty.host.shell.selectFilter("ready")
    empty.host.shell.setSearchText("second")
    wait_until(lambda: empty.host.emptyPage.says is not None and empty.host.emptyPage.says.pose == SEARCHED)
    assert empty.host.emptyPage.says.line == "No visual novel in “Ready” matches “second”."
    click(find(empty, "emptySecondary"))
    wait_until(lambda: empty.host.library.shown.ids() == ["900002"])

    empty.host.shell.setSearchText("nothing like this")
    wait_until(lambda: empty.host.emptyPage.says is not None and empty.host.emptyPage.says.buttons[0] == CLEAR_SEARCH)
    click(find(empty, "emptyPrimary"))
    wait_until(lambda: empty.host.library.shown.rowCount() == 2 and empty.host.shell.searchText == "")


def test_an_empty_library_offers_a_scan_and_adding_a_game(empty, tmp_path):
    host = empty.host
    host.config_manager.config["mode"] = "local"
    host.config_manager.config["local_path"] = str(tmp_path)
    scanned = []
    host.manual_scan = lambda: scanned.append("scan")
    host.library.populate({})
    wait_until(lambda: host.emptyPage.is_drawn())
    says = host.emptyPage.says
    assert says.pose == INVITING and says.buttons == (SCAN, ADD)
    assert says.title == "No visual novels here yet"
    click(find(empty, "emptyPrimary"))
    click(find(empty, "emptySecondary"))
    assert scanned == ["scan"]
    from tests.qt.test_window_layout import seek_title

    assert seek_title(empty) == "Which game do you want to add?"


def test_hidden_games_can_be_shown(empty, monkeypatch, tmp_path):
    games = _games(tmp_path)
    _owned, scan = arm(empty, monkeypatch, tmp_path, games)
    scan()
    for spec in games:
        empty.host.config_manager.note_hidden_game(spec["id"], spec["title"])
    empty.host.library.apply()
    wait_until(lambda: empty.host.emptyPage.says is not None)
    assert empty.host.emptyPage.says.buttons == (SHOW_HIDDEN, ADD)
    assert empty.host.emptyPage.says.pose == HIDING
    assert empty.host.emptyPage.says.title == "Every game here is hidden"
    click(find(empty, "emptyPrimary"))
    wait_until(lambda: empty.host.library.shown.rowCount() == 2)


def test_a_controller_reaches_the_buttons(empty, monkeypatch, tmp_path):
    _owned, scan = arm(empty, monkeypatch, tmp_path, _games(tmp_path)[:1])
    scan()
    empty.host.shell.selectFilter("ready")
    wait_until(lambda: empty.host.emptyPage.shown)
    walker = empty.host.input
    walker.screen.zone = "HEADER"
    walker._load()
    walker.publish(scroll=False, mark=True)
    empty.host.handleAction("DOWN")
    assert walker.zone == "LIBRARY"
    assert walker.focusName == SHOW_ALL
    empty.host.handleAction("RIGHT")
    assert walker.focusName == SCAN_AGAIN
    empty.host.handleAction("QUICK_ACTION")
    assert empty.host.emptyPage.shown
    empty.host.handleAction("LEFT")
    empty.host.handleAction("UP")
    assert walker.zone != "LIBRARY"
    empty.host.handleAction("DOWN")
    empty.host.handleAction("SELECT")
    wait_until(lambda: empty.host.library.shown.rowCount() == 1)


def test_during_a_scan_it_does_not_say_that_there_is_nothing(empty, tmp_path):
    host = empty.host
    host.config_manager.config["mode"] = "local"
    host.config_manager.config["local_path"] = str(tmp_path)
    host._scan_running = True
    host.library.populate({}, final=False)
    assert host.emptyPage.says.pose == LOOKING
    assert host.emptyPage.says.buttons == ()
    assert host.emptyPage.says.title == "Looking for your visual novels"
    host.library.scan_worker_done()
    assert host.emptyPage.says.pose == INVITING
    assert host.emptyPage.says.buttons == (SCAN, ADD)


def test_a_filter_is_certain_only_when_the_patches_are_known(empty, tmp_path):
    host = empty.host
    host.config_manager.config["local_path"] = str(tmp_path)
    game = {
        "name": "Sample VN",
        "path": str(tmp_path),
        "is_installed": True,
        "status_info": {
            "status_word": "Clean",
            "is_installed": True,
            "checking": True,
            "has_local_patch": False,
            "is_patched": False,
            "has_vndb_18_patch": False,
            "has_clean_backup": False,
            "has_backup": False,
        },
    }
    host.library.populate({"900001": game})
    host.shell.selectFilter("ready")
    assert host.emptyPage.says.pose == LOOKING
    assert host.emptyPage.says.title == "Looking through your library"
    game["status_info"]["checking"] = False
    host.library.apply()
    assert host.emptyPage.says.pose == SHRUG
    assert host.emptyPage.says.title == "Nothing to patch right now"


def test_a_scan_that_finds_a_game_takes_the_page_away(empty, tmp_path):
    host = empty.host
    host.config_manager.config["local_path"] = str(tmp_path)
    host.library.populate({})
    assert host.emptyPage.shown
    host.library.populate({
        "900001": {"name": "Sample VN", "status_info": {"status_word": "Clean", "is_installed": True}},
    })
    assert not host.emptyPage.shown
    assert host.library.shown.rowCount() == 1


def test_each_filter_has_its_picture(empty, monkeypatch, tmp_path):
    ready = tmp_path / "ready"
    ready.mkdir()
    specs = [
        {"id": "900001", "title": "Sample Alpha", "path": str(ready), "patch": True},
        {"id": "900002", "title": "Sample Beta", "path": str(tmp_path / "beta")},
    ]
    (tmp_path / "beta").mkdir()
    _owned, scan = arm(empty, monkeypatch, tmp_path, specs)
    scan()
    expected = {
        "patched": (PATCHING, "Nothing patched yet", (SHOW_READY, SHOW_ALL)),
        "missing": (ALL_THERE, "No patches missing", (SHOW_ALL,)),
        "backup": (HIDING, "No backups yet", (SHOW_ALL,)),
    }
    for fid, (pose, title, buttons) in expected.items():
        empty.host.shell.selectFilter(fid)
        wait_until(lambda: empty.host.emptyPage.says is not None and empty.host.emptyPage.says.title == title)
        said = empty.host.emptyPage.says
        assert (said.pose, said.title, said.buttons) == (pose, title, buttons)
        wait_until(lambda: empty.host.emptyPage.is_drawn())
        assert find(empty, "emptyPicture").isVisible()


def test_the_picture_reaches_the_footer_when_the_search_opens(empty, monkeypatch, tmp_path):
    _owned, scan = arm(empty, monkeypatch, tmp_path, [{"id": "903001", "title": "Sample VN"}])
    scan()
    empty.host.shell.focusSearch()
    empty.host.shell.setSearchText("nothing like this")
    page, picture = empty.host.emptyPage, find(empty, "emptyPicture")
    wait_until(lambda: page.is_drawn() and picture.isVisible())
    stack = find(empty, "emptyWords").parentItem()
    wait_until(lambda: picture.height() == stack.mapToScene(QPointF(0, stack.height())).y())


def test_the_window_does_not_wait_for_the_picture(empty, monkeypatch, tmp_path):
    threads = []
    draw = empty_page.picture
    monkeypatch.setattr(empty_page, "picture", lambda *args: (threads.append(threading.current_thread()), draw(*args))[1])
    empty.host.config_manager.config["local_path"] = str(tmp_path)
    empty.host.library.populate({})
    wait_until(lambda: empty.host.emptyPage.is_drawn())
    assert threads and threading.main_thread() not in threads
