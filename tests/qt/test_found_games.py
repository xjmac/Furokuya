"""The page with the games in the user's folders that are not in Steam yet."""

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image

from furokuya import novel_search, steam_guard
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_RIGHT, ACTION_SELECT, ACTION_UP
from furokuya.exceptions import SteamLiveError
from furokuya.qt import add_page, found_games, jobs, steam_gate
from furokuya.qt.add_page import AddPage
from furokuya.qt.column_page import ITEMS, STRIP
from furokuya.qt.file_picker import PathPicker
from furokuya.qt.found_games import ChangePage, FoundGamesPage
from tests.qt.helpers import click, find, near, page_rows, page_says, resize, seek, wait_until


@pytest.fixture
def app(empty, tmp_path, monkeypatch):
    host = empty.host
    manager = host.non_steam_manager
    manager.find_same_name_shortcuts = lambda *_a: []
    manager.match_vn_metadata = lambda name, _file="": {
        "title": name, "vndb_id": f"v{len(name)}" if name.startswith("Known") else None, "rating": None, "matched_app_id": None,
    }
    manager.registered = []
    manager.register_non_steam_game = lambda **game: (manager.registered.append(game), (True, "ok", None))[1]
    host.vndb_scanner.novels_with = lambda _ids: []
    host.vndb_scanner.search_novels = lambda _name: []
    host.cover_manager.preview_cover = lambda *_a: None
    monkeypatch.setattr(host, "refresh_data", MagicMock())
    monkeypatch.setattr(steam_gate, "_steam_root", lambda _app: tmp_path / "steam")
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(steam_guard, "write_in_order", lambda _change, write, **_kw: write())
    for module in (add_page, found_games):
        monkeypatch.setattr(module.connection_question, "before_change", lambda _app, go: go())
    host._input.app_focused = True
    host._pad_in_hand = True
    host.shown = empty
    return host


def make(root, *files):
    for file in files:
        path = root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"MZ")
    return root


def settle(page):
    wait_until(lambda: not page.working() and not {"look", "typed"} & set(page._timers))


def look(app, *folders):
    app.config_manager.update_and_save({"game_folders": [str(folder) for folder in folders]})
    app.open_add_game()
    page = top(app, FoundGamesPage)
    settle(page)
    return page


def top(app, kind):
    page = app._open_overlays[-1]
    assert isinstance(page, kind), page
    return page


def press(app, *actions):
    for action in actions:
        app._handle_pad_action(action)


def titles(page):
    return {each.title: each.ticked for each in page.found}


def strip(page):
    return " ".join([page.view.value("word"), page.view.value("stripLines"), *(item.name for item in page.buttons)]).replace("\n", " ")


def row_of(page, each):
    return next(row for row in page_rows(page) if row["key"] == f"game {each.key}")


def change_of(app, page, number):
    page.change(page.found[number])
    change = top(app, ChangePage)
    settle(change)
    return change


# ------------------------------------------------------------ the search


def test_known_novels_are_ticked_and_others_are_not(app, tmp_path):
    make(tmp_path, "Known A/a.exe", "Known B/x.exe", "Known B/y.exe", "Mystery/m.exe")
    page = look(app, tmp_path)
    assert titles(page) == {"Known A": True, "Known B": False, "Mystery": False}
    assert "3 games are not in Steam yet" in strip(page) and "Add 1 game" in strip(page)
    assert "Several files could start it" in page_says(page) and "Not known to VNDB · Starts with m.exe" in page_says(page)
    assert (page.zone, page.focused().name) == (STRIP, "Add 1 game")


def test_the_picker_still_comes_without_folders(app):
    app.open_add_game()
    top(app, PathPicker)


def test_nothing_found_and_a_folder_that_is_gone(app, tmp_path):
    page = look(app, tmp_path / "card")
    assert "Nothing new found" in strip(page) and "card. Is" in page.notice() and page.focused().name == "Another game"
    assert "You can change the folders in the settings." in page_says(page)
    page.other_game()
    top(app, PathPicker)
    assert not page.alive()


def test_says_when_there_may_be_more(app, tmp_path, monkeypatch):
    monkeypatch.setattr(found_games, "MOST_SHOWN", 1)
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    assert len(page.found) == 1 and "These are the first 1 games" in page_says(page)


def test_a_search_that_fails_says_so(app, tmp_path):
    app.non_steam_manager.match_vn_metadata = MagicMock(side_effect=ValueError("broken list"))
    page = look(app, make(tmp_path, "Known A/a.exe"))
    assert "The search stopped early" in page_says(page) and not page._looking


def test_vndb_is_asked_for_the_names_furokuya_does_not_know(app, tmp_path):
    novel, = novel_search.read_novels({"results": [
        {"id": "v900001", "title": "Sample no Uta", "aliases": ["Mystery"], "image": {"thumbnail": "x"}}
    ]})
    app.vndb_scanner.search_novels = lambda name: [novel] if name in ("Mystery", "Mysteries") else []
    app.cover_manager.small_vndb_cover = lambda _image: None
    page = look(app, make(tmp_path, "Mystery/m.exe", "Mysteries/m.exe"))
    # Only the exact name counts.
    assert titles(page) == {"Mysteries": False, "Sample no Uta": True}
    assert next(each for each in page.found if each.ticked).novel == novel.record


def test_the_titles_follow_the_setting(app, tmp_path):
    novel, = novel_search.read_novels({"results": [{
        "id": "v7", "title": "Kyonyuu Sample", "olang": "ja", "titles": [{"lang": "en", "title": "Funbag Sample", "official": True}],
    }]})
    app.vndb_scanner.novels_with = lambda _ids: [novel]
    assert titles(look(app, make(tmp_path, "Known A/a.exe"))) == {"Funbag Sample": True}


def test_the_search_does_not_draw_the_list_for_each_result(app, tmp_path, monkeypatch):
    novel = {"vn_id": "v7", "vn_title": "Mystery 1", "other_titles": []}
    app.vndb_scanner.search_novels = lambda name: [novel_search.Novel(novel, "", "", "", {})] if name == "Mystery 1" else []
    drawn, draw, taken, take = [], FoundGamesPage._draw, [], FoundGamesPage._take_result
    monkeypatch.setattr(FoundGamesPage, "_draw", lambda page: (drawn.append(page), draw(page))[1])
    monkeypatch.setattr(FoundGamesPage, "_take_result", lambda page, result: (taken.append(result), take(page, result))[1])
    make(tmp_path, *[f"Mystery {number}/m.exe" for number in range(40)])
    page = look(app, tmp_path)
    assert len(taken) > 42 and len(drawn) < 20
    assert "40 games are not in Steam yet" in strip(page) and "Add 1 game" in strip(page)
    found = next(each for each in page.found if each.title == "Mystery 1")
    assert found.ticked and row_of(page, found)["below"] == "Starts with m.exe"


def test_the_list_stays_where_it_is_while_more_games_are_found(app, tmp_path):
    """The user may look through the list while the search goes on."""
    page = look(app, make(tmp_path, *[f"Mystery {number}/m.exe" for number in range(30)]))
    resize(app.shown, 1280, 800)
    page._focus(ITEMS, 30)
    wait_until(lambda: page.view.scroll_y > 300 and page._in_view())
    where, name = page.view.scroll_y, page.focused().key
    page._take_result(("walked", ([], "")))
    page._results_taken()
    assert page.view.scroll_y == pytest.approx(where, abs=2) and page.focused().key == name


def test_leaving_stops_the_search(app, tmp_path):
    go_on, asked = threading.Event(), []

    def match(name, _file=""):
        asked.append(name)
        assert go_on.wait(20)
        return {"title": name, "vndb_id": None, "rating": None, "matched_app_id": None}

    app.non_steam_manager.match_vn_metadata = match
    app.config_manager.update_and_save({"game_folders": [str(make(tmp_path, "A/a.exe", "B/b.exe", "C/c.exe"))]})
    app.open_add_game()
    page = top(app, FoundGamesPage)
    wait_until(lambda: asked)
    assert "Looking for games…" in strip(page)
    worker = next(each for each in threading.enumerate() if each.name == "FurokuyaPage")
    press(app, ACTION_BACK)
    go_on.set()
    wait_until(lambda: not worker.is_alive())
    assert not page.alive() and len(asked) == 1


def test_the_list_begins_below_what_is_said_above_it(app, tmp_path):
    page = look(app, make(tmp_path / "here", "Known A/a.exe"), tmp_path / "card")
    wait_until(lambda: seek(app.shown, "notice") is not None and seek(app.shown, f"game {page.found[0].key}") is not None)
    notice, first = find(app.shown, "notice"), find(app.shown, f"game {page.found[0].key}")
    below = notice.mapToScene(notice.boundingRect().bottomLeft()).y()
    assert notice.height() > 10 and below < first.mapToScene(first.boundingRect().topLeft()).y() < below + 40


# ------------------------------------------------------------ the covers and the sizes


def test_the_covers(app, tmp_path):
    resize(app.shown, 1280, 800)
    page = look(app, make(tmp_path, "Known A/a.exe"))
    page._take_result(("cover", ("v7", Image.new("RGB", (30, 40), (200, 10, 10)))))
    page._results_taken()
    row = row_of(page, page.found[0])
    assert (row["pictureWidth"], row["pictureHeight"]) == (52, 78) and row["picture"]

    def shown():
        item = find(app.shown, row["key"])
        return app.shown.window.grabWindow().pixelColor(
            round(item.mapToScene(item.boundingRect().topLeft()).x()) + 46, round(item.mapToScene(item.boundingRect().center()).y()),
        ).getRgb()[:3]

    wait_until(lambda: seek(app.shown, row["key"]) is not None and near(shown(), (200, 10, 10)))


def test_a_small_cover_is_only_made_again_when_it_has_to_be(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe"))
    first, second = Image.new("RGB", (30, 40)), Image.new("RGB", (30, 40), (200, 10, 10))
    one = page._small("v7", first)
    assert page._small("v7", first) == one != page._small("v7", second) and page._small("v7", None) == ""
    again = page._small("v7", second)
    page.layout = SimpleNamespace(compact=not page.layout.compact)
    assert page._small("v7", second) != again


def test_the_ticks_stay_in_another_size(app, tmp_path):
    resize(app.shown, 1280, 800)
    page = look(app, make(tmp_path, "Known A/a.exe", "Mystery/m.exe"))
    page._take_result(("cover", ("v7", Image.new("RGB", (30, 40)))))
    page.tick(page.found[1])
    resize(app.shown, 1000, 610)
    wait_until(lambda: page.layout.compact)
    assert titles(page) == {"Known A": True, "Mystery": True} and len(page.items) == 4
    assert "Add 2 games" in strip(page) and row_of(page, page.found[0])["pictureHeight"] == 66


# ------------------------------------------------------------ ticks and changes


def test_ticks_with_the_controller(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Mystery/m.exe"))
    press(app, ACTION_DOWN, ACTION_DOWN, ACTION_SELECT)
    assert titles(page) == {"Known A": True, "Mystery": True} and "Add 2 games" in strip(page)
    assert page.zone == ITEMS and page.focus_index == 2
    press(app, ACTION_RIGHT, ACTION_SELECT)
    change = top(app, ChangePage)
    settle(change)
    assert change.title_now() == "Mystery" and "Another game" not in page_says(change)
    assert [item.name for item in change.buttons] == ["Cancel", "Not a game", "Save"]
    assert "Is this right?" in strip(change)
    press(app, ACTION_BACK)
    assert top(app, FoundGamesPage) is page
    press(app, ACTION_UP)
    assert page.focus_index == 1  # the other "Change"


def test_ticks_with_the_mouse(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe"))
    each = page.found[0]
    wait_until(lambda: seek(app.shown, f"game {each.key}") is not None)
    click(find(app.shown, f"game {each.key}"))
    wait_until(lambda: not each.ticked)
    assert [button.name for button in page.buttons] == ["Cancel", "Another game"]
    click(find(app.shown, f"change {each.key}"))
    top(app, ChangePage)


def test_a_change_is_remembered(app, tmp_path):
    make(tmp_path, "Mystery/x.exe", "Mystery/y.exe")
    page = look(app, tmp_path)
    page.tick(page.found[0])  # several files could start it, so it asks
    change = top(app, ChangePage)
    settle(change)
    change.view.typed("title", "My title")
    change.add()
    settle(change)
    picking = top(app, PathPicker)  # it is not saved without the file
    picking.finish(tmp_path / "Mystery/y.exe")
    wait_until(lambda: not change.alive())
    assert titles(page) == {"My title": True} and page.found[0].file.name == "y.exe"
    page.close()
    again = look(app, tmp_path)
    assert again.found[0].file.name == "y.exe" and again.found[0].title == "My title"
    again.close()
    alone = AddPage(app, tmp_path / "Mystery")  # added by itself, it is known too
    settle(alone)
    assert alone.title_now() == "My title" and alone.starts_with() == "y.exe"


def test_what_was_chosen_before_is_there_when_it_is_changed_again(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/x.exe", "Known A/y.exe"))
    change = change_of(app, page, 0)
    change.view.typed("title", "Mine")
    change.tick_no_patch()
    change.game_path, change._own_file = tmp_path / "Known A/y.exe", True
    change.add()
    wait_until(lambda: not change.alive())
    again = change_of(app, page, 0)
    assert again.title_now() == "Mine" and again.no_patch and again.starts_with() == "y.exe" and not again.hide


def test_the_file_the_search_found_is_the_one_on_the_page(app, tmp_path):
    """The search knows more about a folder than its names say."""
    page = look(app, make(tmp_path, "Known A/Known A.exe", "Known A/bin/engine.exe"))
    page.found[0].file = tmp_path / "Known A/bin/engine.exe"
    change = change_of(app, page, 0)
    assert change.starts_with() == "bin/engine.exe"
    change.add()
    wait_until(lambda: not change.alive())
    assert page.found[0].file == tmp_path / "Known A/bin/engine.exe"
    assert app.config_manager.game_answers() == {}  # the user said nothing new


def test_leaving_the_change_keeps_everything(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe"))
    change = change_of(app, page, 0)
    change.view.typed("title", "Other")
    press(app, ACTION_BACK)
    assert titles(page) == {"Known A": True} and app.config_manager.game_answers() == {}


@pytest.mark.parametrize("tick, said, name", [
    ("tick_no_patch", "Starts with a.exe · Needs no patch", "no_patch"), ("tick_hide", "Starts with a.exe · Hidden in Steam", "hide"),
])
def test_one_with_a_tick(app, tmp_path, tick, said, name):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    change = change_of(app, page, 0)
    getattr(change, tick)()
    change.add()
    wait_until(lambda: not change.alive())
    assert said in page_says(page)
    page.add()
    wait_until(lambda: not page.alive())
    assert [game[name] for game in app.non_steam_manager.registered] == [True, False]


def test_not_a_game_stays_away_until_it_is_shown_again(app, tmp_path):
    page = look(app, make(tmp_path, "Mystery/m.exe"))
    change_of(app, page, 0).no_game()
    assert page.found == [] and page.alive()
    page.close()
    page = look(app, tmp_path)
    assert page.found == []
    page.close()
    app._open_settings("games")
    settings = app._settings_page
    wait_until(lambda: not settings.working())
    assert "1 folder is marked" in page_says(settings)
    next(item for item in settings.items if item.name == "Show them again").press()
    assert titles(look(app, tmp_path)) == {"Mystery": False}


def test_saving_or_leaving_out_one_game_keeps_the_focus_and_the_others(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Mystery/m.exe", "Other/o.exe"))
    first, mystery, other = page.found
    page._covers["v7"] = Image.new("RGB", (52, 78))
    mystery.match = {"title": "Mystery", "vndb_id": "v7"}
    assert row_of(page, mystery)["picture"]
    page._focus(ITEMS, 2)
    page.change(mystery)
    change = top(app, ChangePage)
    settle(change)
    change.view.typed("title", "Another title")
    change.add()
    wait_until(lambda: not change.alive())
    row = row_of(page, mystery)
    assert row["name"] == "Another title" and row["ticked"] and not row["picture"]  # the cover of the novel it had before is gone
    assert "Add 2 games" in strip(page) and (page.zone, page.focus_index) == (ITEMS, 2)
    change_of(app, page, 1).no_game()
    assert page.found == [first, other] and page.focused().key == f"game {other.key}"
    assert "2 games are not in Steam yet" in strip(page)


# ------------------------------------------------------------ adding them


def test_adds_the_ticked_ones_when_steam_is_closed(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe", "Mystery/m.exe"))
    page.add()
    assert "Adding 1 of 2" in strip(page) and [item.name for item in page.buttons] == ["Close"]
    wait_until(lambda: not page.alive())
    assert [game["app_name"] for game in app.non_steam_manager.registered] == ["Known A", "Known BB"]
    assert "Added 2 games to Steam." in app.status.message and app._rescan_pending
    wait_until(lambda: not jobs.busy(app))
    app.refresh_data.assert_called_once_with()


def test_one_that_fails_stays_on_the_page(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    app.non_steam_manager.find_same_name_shortcuts = lambda _path, title: [{}] if title == "Known A" else []
    page.add()
    wait_until(lambda: bool(page.problem))
    assert titles(page) == {"Known A": True} and "Added 1 game to Steam. “Known A” was not added" in page.problem
    assert "another game with this title" in page_says(page) and "Not all were added" in strip(page)
    wait_until(lambda: not jobs.busy(app))


def test_what_furokuya_could_not_write_is_said(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    app.non_steam_manager.register_non_steam_game = lambda **game: (game["app_name"] == "Known A", "The file is locked.", None)
    page.add()
    wait_until(lambda: bool(page.problem))
    assert page.problem == "Added 1 game to Steam. “Known BB” was not added: The file is locked." and titles(page) == {"Known BB": True}
    assert "The file is locked." in row_of(page, page.found[0])["below"]


def test_nothing_can_be_changed_while_games_are_added(app, tmp_path, monkeypatch):
    page = look(app, make(tmp_path, "Known A/a.exe", "Mystery/m.exe"))
    monkeypatch.setattr(app, "_start_mutation", lambda _work: None)
    page.add()
    page.tick(page.found[1])
    page.change(page.found[1])
    page.add()
    assert titles(page) == {"Known A": True, "Mystery": False} and app._open_overlays == [page]


def test_the_running_steam_adds_them(app, tmp_path, monkeypatch):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    asked = []
    monkeypatch.setattr(found_games, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(found_games, "add_while_it_runs", lambda _m, change: (asked.append(change["app_name"]), (True, False))[1])
    page.add()
    wait_until(lambda: not page.alive())
    assert asked == ["Known A", "Known BB"] and app.non_steam_manager.registered == []


def half(change):
    if change["app_name"] != "Known A":
        raise SteamLiveError("no")
    return True, False


def test_what_steam_does_not_take_waits_in_game_mode(app, tmp_path, monkeypatch):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe", "Known CCC/c.exe"))
    queue = []
    monkeypatch.setattr(found_games, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(found_games, "add_while_it_runs", lambda _manager, change: half(change))
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    monkeypatch.setattr(steam_guard, "queue_change", lambda change, **_kw: (queue.append(change["app_name"]), change)[1])
    page.add()
    wait_until(lambda: not page.alive())
    assert queue == ["Known BB", "Known CCC"]
    assert "Added 1 game to Steam. 2 games will be added when Steam is closed." in app.status.message


def test_a_game_that_waits_for_steam_leaves_the_list_and_one_that_failed_stays(app, tmp_path, monkeypatch):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    (tmp_path / "Known A/a.exe").unlink()
    monkeypatch.setattr(found_games, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(found_games, "add_while_it_runs", lambda _manager, change: half(change))
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    monkeypatch.setattr(steam_guard, "queue_change", lambda change, **_kw: change)
    page.add()
    wait_until(lambda: bool(page.problem))
    assert titles(page) == {"Known A": True}
    assert page.problem.startswith("1 game will be added when Steam is closed. “Known A” was not added: The file")


def test_the_rest_is_written_when_steam_closed_meanwhile(app, tmp_path, monkeypatch):
    """The running Steam took the first game and then went away."""
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe", "Known CCC/c.exe"))
    monkeypatch.setattr(found_games, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(found_games, "add_while_it_runs", lambda _manager, change: half(change))
    page.add()
    wait_until(lambda: not page.alive())
    assert [game["app_name"] for game in app.non_steam_manager.registered] == ["Known BB", "Known CCC"]
    assert "Added 3 games to Steam." in app.status.message


def test_nothing_is_added_when_steam_stays_open(app, tmp_path, monkeypatch):
    page = look(app, make(tmp_path, "Known A/a.exe"))
    monkeypatch.setattr(found_games, "steam_can_add", lambda *_a: False)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    page.add()
    app._open_overlays[-1].choose(False)
    assert page.problem == found_games.NOT_CLOSED and titles(page) == {"Known A": True}
    assert app.non_steam_manager.registered == [] and not getattr(app, "_rescan_pending", False)


def test_another_change_that_runs_is_said(app, tmp_path, monkeypatch):
    page = look(app, make(tmp_path, "Known A/a.exe"))
    jobs.announce(app, "Patching Sample VN")
    jobs.begin(app)
    monkeypatch.setattr(found_games.connection_question, "before_change", lambda *_a: pytest.fail("asked about Steam for nothing"))
    page.add()
    assert page.problem == add_page.BUSY and app.non_steam_manager.registered == []


def test_closing_the_page_while_games_are_added(app, tmp_path):
    """They are added all the same, and the footer says so."""
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    go_on, register = threading.Event(), app.non_steam_manager.register_non_steam_game
    app.non_steam_manager.register_non_steam_game = lambda **game: go_on.wait(20) and register(**game)
    page.add()
    press(app, ACTION_BACK)
    assert not page.alive() and jobs.busy(app)
    go_on.set()
    wait_until(lambda: not jobs.busy(app))
    assert len(app.non_steam_manager.registered) == 2 and "Added 2 games to Steam." in app.status.message


def test_the_button_says_how_many_are_added(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    assert [button.name for button in page.buttons] == ["Cancel", "Another game", "Add 2 games"]
    page.tick(page.found[0])
    assert page.buttons[-1].name == "Add 1 game"
    wait_until(lambda: page.view.value("stripButtons")[-1]["text"] == "Add 1 game")
    page.tick(page.found[1])
    assert [one.name for one in page.buttons] == ["Cancel", "Another game"]


def one_novel(app, answers):
    """VNDB answers each name with what ``answers`` says."""
    novel, = novel_search.read_novels({"results": [
        {"id": "v900001", "title": "Mystery", "aliases": ["Riddle"], "image": {"thumbnail": "x"}}
    ]})
    asked = []
    app.vndb_scanner.search_novels = lambda name: (asked.append(name), answers(novel, name))[1]
    return asked


def test_the_cover_of_a_novel_vndb_names_is_shown(app, tmp_path):
    Image.new("RGB", (40, 60), "red").save(tmp_path / "cover.png")
    one_novel(app, lambda novel, _name: [novel])
    app.cover_manager.small_vndb_cover = lambda _image: (tmp_path / "cover.png").read_bytes()
    page = look(app, make(tmp_path / "games", "Mystery/m.exe"))
    assert page._covers["v900001"].getpixel((5, 5)) == (255, 0, 0) and titles(page) == {"Mystery": True}


def test_a_cover_that_is_no_picture_stops_nothing(app, tmp_path):
    one_novel(app, lambda novel, _name: [novel])
    app.cover_manager.small_vndb_cover = lambda _image: b"no picture"
    page = look(app, make(tmp_path, "Mystery/m.exe"))
    assert titles(page) == {"Mystery": True} and not page._looking


def test_a_vndb_that_does_not_answer_is_not_asked_again(app, tmp_path):
    asked = one_novel(app, lambda _novel, _name: None)
    page = look(app, make(tmp_path, "Mystery/m.exe", "Riddle/r.exe"))
    assert len(asked) == 1 and titles(page) == {"Mystery": False, "Riddle": False}


def test_an_error_of_vndb_leaves_the_games(app, tmp_path):
    def broken(_novel, _name):
        raise ValueError("no list")

    one_novel(app, broken)
    page = look(app, make(tmp_path, "Mystery/m.exe"))
    assert titles(page) == {"Mystery": False} and "stopped early" not in page_says(page)


def test_a_search_that_takes_too_long_says_what_to_do(app, tmp_path, monkeypatch):
    monkeypatch.setattr(found_games.game_search, "SECONDS", 0)
    page = look(app, make(tmp_path, "Known A/a.exe"))
    assert "The search took too long and was stopped." in page_says(page)


def test_an_error_at_one_game_does_not_keep_the_others(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    register = app.non_steam_manager.register_non_steam_game

    def one_breaks(**game):
        if game["app_name"] == "Known A":
            raise OSError("disk full")
        return register(**game)

    app.non_steam_manager.register_non_steam_game = one_breaks
    page.add()
    wait_until(lambda: not page._adding and app.refresh_data.called)
    assert [game["app_name"] for game in app.non_steam_manager.registered] == ["Known BB"]
    assert titles(page) == {"Known A": True} and "“Known A” was not added: disk full" in page.problem


def test_a_title_that_has_to_wait_is_said(app, tmp_path, monkeypatch):
    monkeypatch.setattr(found_games, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(found_games, "add_while_it_runs", lambda _manager, _change: (False, True))
    look(app, make(tmp_path, "Known A/a.exe")).add()
    wait_until(lambda: app.refresh_data.called)
    assert "Steam shows the name of a file as the title until it has been closed once." in app._pending_success_message[0]
