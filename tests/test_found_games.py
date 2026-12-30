"""The page with the games in the user's folders that are not in Steam yet, and the setting for these folders."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image

from tests._window import footer, only_dialog, open_window, pump, setting, texts
from tests.test_game_search import make
from furokuya import novel_search, steam_guard
from furokuya.controller_manager import ACTION_DOWN, ACTION_RIGHT, ACTION_SELECT
from furokuya.exceptions import SteamLiveError
from furokuya.gui import dialogs, found_games, steam_gate
from furokuya.gui.add_page import AddPage
from furokuya.gui.column_page import ITEMS
from furokuya.gui.file_picker import PathPicker
from furokuya.gui.found_games import ChangePage, FoundGamesPage
from furokuya.gui.page_parts import PageStrip


@pytest.fixture
def app(temp_config_dir, tmp_path, monkeypatch):
    with open_window() as window:
        manager = window.non_steam_manager
        manager.find_same_name_shortcuts = lambda *_a: []
        manager.match_vn_metadata = lambda name, _file="": {
            "title": name, "vndb_id": f"v{len(name)}" if name.startswith("Known") else None, "rating": None, "matched_app_id": None,
        }
        manager.registered = []
        manager.register_non_steam_game = lambda **game: (manager.registered.append(game), (True, "ok", None))[1]
        window.vndb_scanner.novels_with = lambda _ids: []
        window.vndb_scanner.search_novels = lambda _name: []
        window.cover_manager.preview_cover = lambda *_a: None
        monkeypatch.setattr(steam_gate, "_steam_root", lambda _app: tmp_path / "steam")
        monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
        monkeypatch.setattr(steam_guard, "write_in_order", lambda _change, write, **_kw: write())
        yield window


def look(app, *folders):
    app.config_manager.update_and_save({"game_folders": [str(folder) for folder in folders]})
    app.open_add_game()
    page = next(each for each in dialogs.open_overlays(app) if isinstance(each, FoundGamesPage))
    pump(app, lambda: page._work is None)
    return page


def titles(page):
    return {each.title: each.ticked for each in page.found}


def strip(page):
    return " ".join(texts(page.strip))


def test_known_novels_are_ticked_and_others_are_not(app, tmp_path):
    make(tmp_path, "Known A/a.exe", "Known B/x.exe", "Known B/y.exe", "Mystery/m.exe")
    page = look(app, tmp_path)
    assert titles(page) == {"Known A": True, "Known B": False, "Mystery": False}
    assert "3 games are not in Steam yet" in strip(page) and "Add 1 game" in strip(page)
    assert "Several files could start it" in texts(page.scrim) and "Not known to VNDB · Starts with m.exe" in texts(page.scrim)


def test_the_picker_still_comes_without_folders(app):
    app.open_add_game()
    assert isinstance(only_dialog(app), PathPicker)


def test_nothing_found_and_a_folder_that_is_gone(app, tmp_path):
    page = look(app, tmp_path / "card")
    assert "Nothing new found" in strip(page) and "card. Is" in page._notice.cget("text") and page.focused().name == "other"
    page.other_game()
    assert isinstance(only_dialog(app), PathPicker)


def test_says_when_there_may_be_more(app, tmp_path, monkeypatch):
    monkeypatch.setattr(found_games, "MOST_SHOWN", 1)
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    assert len(page.found) == 1 and "These are the first 1 games" in page._notice.cget("text")


def test_ticks_with_the_controller(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Mystery/m.exe"))
    for action in (ACTION_DOWN, ACTION_DOWN, ACTION_SELECT):
        app._handle_controller_action(action)
    assert titles(page) == {"Known A": True, "Mystery": True} and "Add 2 games" in strip(page)
    assert page.zone == ITEMS and page.focus_index == 2
    for action in (ACTION_RIGHT, ACTION_SELECT):
        app._handle_controller_action(action)
    change, = [each for each in dialogs.open_overlays(app) if isinstance(each, ChangePage)]
    assert change.title_now() == "Mystery" and "Another game" not in texts(change.scrim)
    assert [item.name for item in change.buttons] == ["cancel", "no_game", "save"]


def test_adds_the_ticked_ones_when_steam_is_closed(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe", "Mystery/m.exe"))
    app.refresh_data = MagicMock()  # a real scan may be over before this test looks
    page.add()
    pump(app, lambda: not page.alive())
    assert [game["app_name"] for game in app.non_steam_manager.registered] == ["Known A", "Known BB"]
    assert "Added 2 games to Steam." in footer(app) and app._rescan_pending
    app.refresh_data.assert_called_once_with()


def test_one_that_fails_stays_on_the_page(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    app.non_steam_manager.find_same_name_shortcuts = lambda _path, title: [{}] if title == "Known A" else []
    page.add()
    pump(app, lambda: bool(page.problem))
    assert titles(page) == {"Known A": True} and "Added 1 game to Steam. “Known A” was not added" in page.problem
    assert any("another game with this title" in text for text in texts(page.list))


def test_the_running_steam_adds_them(app, tmp_path, monkeypatch):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    asked = []
    monkeypatch.setattr(found_games, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(found_games, "add_while_it_runs", lambda _m, change: (asked.append(change["app_name"]), (True, False))[1])
    page.add()
    pump(app, lambda: not page.alive())
    assert asked == ["Known A", "Known BB"] and app.non_steam_manager.registered == []


def test_what_steam_does_not_take_waits_in_game_mode(app, tmp_path, monkeypatch):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe", "Known CCC/c.exe"))
    queue = []

    def add(_manager, change):
        if change["app_name"] != "Known A":
            raise SteamLiveError("no")
        return True, False

    monkeypatch.setattr(found_games, "steam_can_add", lambda *_a: True)
    monkeypatch.setattr(found_games, "add_while_it_runs", add)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    monkeypatch.setattr(steam_guard, "queue_change", lambda change, **_kw: (queue.append(change["app_name"]), change)[1])
    page.add()
    pump(app, lambda: not page.alive())
    assert queue == ["Known BB", "Known CCC"]
    assert "Added 1 game to Steam. 2 games will be added when Steam is closed." in footer(app)


def test_nothing_is_added_when_steam_stays_open(app, tmp_path, monkeypatch):
    page = look(app, make(tmp_path, "Known A/a.exe"))
    monkeypatch.setattr(found_games, "steam_can_add", lambda *_a: False)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    page.add()
    question = dialogs.open_overlays(app)[-1]
    question.choose(False)
    assert page.problem == found_games.NOT_CLOSED and titles(page) == {"Known A": True}
    assert app.non_steam_manager.registered == [] and not getattr(app, "_rescan_pending", False)


def test_a_change_is_remembered(app, tmp_path):
    make(tmp_path, "Mystery/x.exe", "Mystery/y.exe")
    page = look(app, tmp_path)
    page.tick(page.found[0])  # several files could start it, so it asks
    change = dialogs.open_overlays(app)[-1]
    change.entry_title.delete(0, "end")
    change.entry_title.insert(0, "My title")
    change._typed()
    change.game_path, change._own_file = tmp_path / "Mystery/y.exe", True  # what the picker does
    change.add()
    assert titles(page) == {"My title": True} and page.found[0].file.name == "y.exe"
    page.close()
    again = look(app, tmp_path)
    assert again.found[0].file.name == "y.exe" and again.found[0].title == "My title"
    again.close()
    alone = AddPage(app, tmp_path / "Mystery")  # added by itself, it is known too
    assert alone.title_now() == "My title" and alone._starts_with == "y.exe"


def test_one_that_needs_no_patch(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    page.change(page.found[0])
    change = dialogs.open_overlays(app)[-1]
    change.tick_no_patch()
    change.add()
    assert "Starts with a.exe · Needs no patch" in texts(page.scrim)
    page.add()
    pump(app, lambda: not page.alive())
    assert [game["no_patch"] for game in app.non_steam_manager.registered] == [True, False]


def test_one_to_hide_in_steam(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    page.change(page.found[0])
    change = dialogs.open_overlays(app)[-1]
    change.tick_hide()
    change.add()
    assert "Starts with a.exe · Hidden in Steam" in texts(page.scrim)
    page.add()
    pump(app, lambda: not page.alive())
    assert [game["hide"] for game in app.non_steam_manager.registered] == [True, False]


def test_not_a_game_stays_away_until_it_is_shown_again(app, tmp_path):
    page = look(app, make(tmp_path, "Mystery/m.exe"))
    page.change(page.found[0])
    dialogs.open_overlays(app)[-1].no_game()
    assert page.found == [] and page.alive()
    page.close()
    page = look(app, tmp_path)
    assert page.found == []
    page.close()
    app._open_settings("games")
    assert any("1 folder is marked" in text for text in texts(app._settings_page.frame))
    setting(app, "Show them again").press()
    assert titles(look(app, tmp_path)) == {"Mystery": False}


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


def test_the_covers(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe"))
    page._take_result(("cover", ("v7", Image.new("RGB", (30, 40)))))
    assert page.found[0].row._sign.cget("image").cget("size") == found_games._THUMB


def test_the_ticks_stay_in_another_size(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Mystery/m.exe"))
    page.tick(page.found[1])
    app.geometry("1000x610")
    pump(app, lambda: page._built == (1000, 610))
    assert titles(page) == {"Known A": True, "Mystery": True} and len(page.items) == 4
    assert "Add 2 games" in strip(page)


def test_the_folders_in_the_settings(app, tmp_path):
    app._open_settings("games")
    setting(app, "Add a folder").press()
    only_dialog(app).finish(tmp_path)
    assert app.config_manager.game_folders() == [str(tmp_path)]
    setting(app, "Look for games").press()
    page, = dialogs.open_overlays(app)
    page.close()
    setting(app, str(tmp_path)).press()
    assert app.config_manager.game_folders() == []


def test_the_question_for_many_novels():
    query = novel_search.query_for_ids(["v1", "v2"])
    assert query["filters"] == ["or", ["id", "=", "v1"], ["id", "=", "v2"]]


@pytest.mark.parametrize("name, count, found", [("one", 1, True), ("one", 2, False), ("on", 1, False), ("", 1, False)])
def test_only_one_novel_with_this_very_name_counts(name, count, found):
    novels = [SimpleNamespace(record={"vn_title": "One", "other_titles": []}, original_title="") for _ in range(count)]
    assert (novel_search.named(novels, name) is not None) is found


def test_the_search_changes_the_strip_and_the_list_in_place(app, tmp_path, monkeypatch):
    """A strip made anew for each game flickers, and so does a list made anew for each novel."""
    novel = {"vn_id": "v7", "vn_title": "Mystery 1", "other_titles": []}
    app.vndb_scanner.search_novels = lambda name: [novel_search.Novel(novel, "", "", "", {})] if name == "Mystery 1" else []
    strips, lists = [], []
    show, draw = PageStrip.show, FoundGamesPage._draw
    monkeypatch.setattr(PageStrip, "show", lambda strip, *a: (strips.append(a[1]), show(strip, *a))[1])
    monkeypatch.setattr(FoundGamesPage, "_draw", lambda page: (lists.append(page), draw(page))[1])
    page = look(app, make(tmp_path, *[f"Mystery {number}/m.exe" for number in range(12)]))
    assert len(lists) == 1
    # The picker or the page itself, the first game with its line of help, and the button that adds.
    assert len([word for word in strips if "ames" in word]) <= 3
    assert "12 games are not in Steam yet" in strip(page) and "Add 1 game" in strip(page)
    found = next(each for each in page.found if each.title == "Mystery 1")
    assert found.ticked and "Starts with m.exe" in texts(found.row)


def test_a_button_on_the_strip_gets_its_new_words_and_work(app, tmp_path):
    page = look(app, make(tmp_path, "Known A/a.exe", "Known BB/b.exe"))
    button = page.strip.buttons[-1]
    page.tick(page.found[0])
    assert page.strip.buttons[-1] is button and button.cget("text") == "Add 1 game"
    page.tick(page.found[1])
    assert [one.cget("text") for one in page.strip.buttons] == ["Cancel", "Another game"]


def test_saving_or_leaving_out_one_game_keeps_the_rows_of_the_others(app, tmp_path):
    """Making all rows again leaves the window almost empty for seconds when there are many."""
    page = look(app, make(tmp_path, "Known A/a.exe", "Mystery/m.exe", "Other/o.exe"))
    first, mystery, other = page.found
    kept, rows = page.list, [each.row for each in page.found]
    page._covers["v7"] = Image.new("RGB", (52, 78))
    mystery.match = {"title": "Mystery", "vndb_id": "v7"}
    page._show_cover(mystery)
    assert mystery.row._sign.cget("image") is not mystery.row._icon
    page._focus(ITEMS, 2)
    page.change(mystery)
    change = next(each for each in dialogs.open_overlays(app) if isinstance(each, ChangePage))
    change.match = {"title": "Novel", "vndb_id": None}
    change.title_now = lambda: "Another title"
    change.add()
    assert page.list is kept and [each.row for each in page.found] == rows
    assert mystery.ticked and "Another title" in texts(mystery.row) and "Add 2 games" in strip(page)
    assert mystery.row._sign.cget("image") is mystery.row._icon  # the cover of the novel it had before is gone
    assert (page.zone, page.focus_index) == (ITEMS, 2)
    page.change(mystery)
    next(each for each in dialogs.open_overlays(app) if isinstance(each, ChangePage)).no_game()
    assert page.list is kept and page.found == [first, other] and [item.widget for item in page.items[::2]] == [rows[0], rows[2]]
    assert "2 games are not in Steam yet" in strip(page) and page.focused().widget is rows[2]
