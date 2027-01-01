"""A novel that Steam sells in parts: one cover, one page that leads to every part, and one line in the list."""

import pytest

from furokuya.controller_manager import ACTION_BACK, ACTION_NEXT_TAB, ACTION_SELECT, ACTION_UP
from furokuya.qt.constants import APPLY, SHOW_AGAIN
from tests.qt.helpers import find, resize, wait_until
from tests.qt.test_library_use import chips, drawn, filled, focused, footer, press, select, tabs

ONE, TWO, THREE, ZEBRA = "900071", "900072", "900073", "900074"


def folders(tmp_path, specs) -> list:
    for spec in specs:
        folder = tmp_path / spec["id"]
        folder.mkdir()
        spec["path"] = str(folder)
    return specs


@pytest.fixture
def shelf(empty, monkeypatch, tmp_path):
    """Three chapters of one novel. The first one is patched, the second one can be, and the third one has no patch here."""
    window = filled(empty, monkeypatch, tmp_path, folders(tmp_path, [
        {"id": ONE, "title": "Sample VN Ch.1 Lake", "vn_id": "v9001", "lang": "ja"},
        {"id": TWO, "title": "Sample VN Ch.2 Hill", "vn_id": "v9001", "lang": "ja", "patch": True},
        {"id": THREE, "title": "Sample VN Ch.3 Town", "vn_id": "v9001", "lang": "ja", "plus": True},
        {"id": ZEBRA, "title": "Zebra VN", "lang": "en"},
    ]))
    (tmp_path / ONE / ".patch_applied.json").write_text("{}")
    window.scan()
    return window


def parts(window) -> list:
    return [row["text"] for row in window.host.game_page._models["parts"].rows]


def page_of(window, app_id):
    window.host.library.press_card(app_id)
    return window.host.game_page


def test_the_parts_share_a_cover_that_opens_the_one_with_something_to_do(shelf):
    assert drawn(shelf) == [TWO, ZEBRA]
    assert chips(shelf) == ["All 2", "Ready 1", "Patched 1", "Missing 1", "Backup 0"]
    scene = select(shelf, TWO)
    assert (scene.title, scene.facts) == ("Sample VN", "Ch.2 Hill. One of 3 games.")
    shelf.host.shell.selectFilter("patched")
    assert drawn(shelf) == [ONE]
    shelf.host.shell.selectFilter("all")
    shelf.host.shell.setSearchText("town")
    assert drawn(shelf) == [THREE]


def test_the_page_leads_to_every_part_and_the_cover_follows(shelf):
    page = page_of(shelf, TWO)
    assert parts(shelf) == ["Ch.1 Lake", "Ch.2 Hill", "Ch.3 Town"] and page.focused_name() == APPLY
    press(shelf, ACTION_NEXT_TAB)
    assert shelf.host.game_page.app_id == THREE
    press(shelf, ACTION_NEXT_TAB)
    assert shelf.host.game_page.app_id == ONE  # around the end
    press(shelf, ACTION_UP)
    page = shelf.host.game_page
    assert page.focused_name().startswith("part ")
    page.focus_index = page._names().index(f"part {THREE}")
    press(shelf, ACTION_SELECT)
    page = shelf.host.game_page
    assert page.app_id == THREE and page.focused_name() == f"part {THREE}"  # a second press starts nothing
    press(shelf, ACTION_BACK)
    wait_until(lambda: drawn(shelf) == [THREE, ZEBRA])
    assert shelf.host.library._focused_app_id == THREE


def test_another_part_is_not_opened_while_the_page_asks(shelf):
    page = page_of(shelf, TWO)
    page.confirm_primary()
    press(shelf, ACTION_NEXT_TAB)
    page.next_part(1)
    assert shelf.host.game_page is page and page.app_id == TWO and shelf.host.dialogs.top() is not None
    press(shelf, ACTION_BACK)


def test_of_many_parts_those_around_this_one_are_shown(empty, monkeypatch, tmp_path):
    window = filled(empty, monkeypatch, tmp_path, folders(tmp_path, [
        {"id": str(900070 + number), "title": f"Sample VN Ch.{number}", "vn_id": "v9001"} for number in range(1, 13)
    ]))
    for size in ((1280, 800), (1000, 610)):
        resize(window, *size)
        page = page_of(window, "900077")
        shown = parts(window)
        assert "Ch.7" in shown and 1 < len(shown) < 12
        name = "game " + page._models["parts"].rows[-1]["key"]
        wait_until(lambda: find(window, name).mapToScene(find(window, name).boundingRect().bottomRight()).x() <= size[0])
        page.back()


def test_the_parts_leave_the_buttons_above_them_free(shelf, monkeypatch):
    """Two lines below the strip leave little height for the picture."""
    resize(shelf, 1000, 610)
    page = page_of(shelf, TWO)
    monkeypatch.setattr(page, "_line_rows", lambda: [page._line_row(key, "A sample note.", None) for key in ("one", "two")])
    page._changed(hold=False)
    part, hide = (find(shelf, name) for name in (f"game part {THREE}", "game Hide from library"))
    wait_until(lambda: part.mapRectToScene(part.boundingRect()).top() >= hide.mapRectToScene(hide.boundingRect()).bottom())
    strip = find(shelf, "gameBanner")
    assert part.mapRectToScene(part.boundingRect()).bottom() <= strip.mapRectToScene(strip.boundingRect()).bottom()


def test_the_list_says_how_many_games_a_row_stands_for(shelf):
    shelf.host.shell.switchView()
    wait_until(lambda: [row["title"] for row in shelf.host.library.shown._rows] == ["Sample VN (3 games)", "Zebra VN"])


def test_a_cover_is_hidden_and_comes_back_with_all_its_games(shelf):
    host = shelf.host
    host.library.hide_game(TWO)
    assert drawn(shelf) == [ZEBRA] and "Sample VN is hidden." in footer(shelf)
    assert chips(shelf)[0] == "All 1" and chips(shelf)[-1] == "Hidden 1"
    host.shell.selectFilter("hidden")
    assert drawn(shelf) == [TWO]
    page = page_of(shelf, TWO)
    assert SHOW_AGAIN in page._names() and len(parts(shelf)) == 3 and page.focused_name() == APPLY
    page.back()
    host.library.show_game(TWO)
    assert host.config_manager.hidden_games() == {}
    host.shell.selectFilter("all")
    assert drawn(shelf) == [TWO, ZEBRA]


def test_a_game_bought_later_does_not_bring_the_hidden_ones_back(shelf):
    for app_id in (ONE, TWO):
        shelf.host.config_manager.note_hidden_game(app_id, "Sample VN")
    shelf.host.library.apply()
    assert drawn(shelf) == [THREE, ZEBRA] and shelf.host.library.novel_of(THREE) is None
    assert chips(shelf)[0] == "All 2" and chips(shelf)[-1] == "Hidden 1"


def test_separate_libraries_count_covers(shelf):
    host = shelf.host
    host.config_manager.config["libraries"] = "separate"
    host.library.apply()
    assert drawn(shelf) == [TWO] and tabs(shelf)[:2] == ["Japanese 1", "Western 1"]
    host.config_manager.config["libraries"] = "only_western"
    host.library.apply()
    assert drawn(shelf) == [ZEBRA] and "1 other is left out." in footer(shelf)
    assert focused(shelf) is not None
