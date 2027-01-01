"""The pages that ask for the visual novel and for the title of a game, and what comes of it on the page of the game."""

import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PIL import Image
from PySide6.QtCore import Qt

from furokuya import novel_search, steam_guard
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_SELECT, ACTION_UP
from furokuya.cover_art_manager import CoverArtManager
from furokuya.exceptions import SteamLiveError
from furokuya.qt import how_it_runs, jobs, luna_state, novel_page, title_choice
from furokuya.qt.column_page import ITEMS, STRIP
from furokuya.qt.how_it_runs import Running
from furokuya.qt.luna_state import LunaState
from furokuya.qt.novel_page import NovelPage
from furokuya.qt.title_page import TitlePage
from furokuya.titles import Name
from tests.qt.helpers import click, find, near, page_rows, page_says, press_key, resize, seek, type_text, wait_until

ROW = {
    "id": "v900001", "title": "Sample no Uta", "alttitle": "見本の唄", "olang": "ja", "rating": 78.4, "votecount": 12,
    "released": "2003-12-26", "developers": [{"name": "Sample Studio"}],
    "image": {"url": "https://t.example/1.jpg", "thumbnail": "https://t.example/1.t.jpg", "sexual": 0.2},
}
CHOSEN = {"vn_id": "v900001", "vn_title": "Sample no Uta", "rating": 7.8, "votecount": 12, "original_language": "ja",
          "other_titles": ["見本の唄"]}
ONE, SHORTCUT = "900001", "2988863485"


def novels(*rows):
    return novel_search.read_novels({"results": list(rows)})


NAMES, = novels({
    "id": "v900001", "title": "Kyonyuu Sample", "alttitle": "見本", "olang": "ja", "aliases": ["Honeydew Sample"],
    "titles": [{"lang": "en", "title": "Funbag Sample", "official": True}, {"lang": "ja", "title": "見本", "latin": "Kyonyuu Sample"}],
})


@pytest.fixture
def app(empty, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(how_it_runs, "read", lambda *_args: Running())
    monkeypatch.setattr(luna_state, "read", lambda *_args: LunaState(False, False, True, ""))
    host = empty.host
    monkeypatch.setattr(host, "refresh_data", MagicMock())
    monkeypatch.setattr(host.non_steam_manager, "is_hidden_in_steam", lambda _game: None)
    monkeypatch.setattr(title_choice.connection_question, "before_change", lambda _app, go: go())
    host.cover_manager.preview_cover = host.cover_manager.small_vndb_cover = lambda *_a: None
    host._input.app_focused = True
    host._pad_in_hand = True
    host.shown = empty
    return host


def press(app, *actions):
    for action in actions:
        app._handle_pad_action(action)


def answers(app, *rows):
    """What VNDB answers from now on. Returns the names it was asked for."""
    asked = []

    def search(text):
        asked.append(text)
        return novels(*rows)

    app.vndb_scanner.search_novels = search
    return asked


def settle(page):
    wait_until(lambda: not page.working() and "typed" not in page._timers)


def names(page):
    return [item.name for item in page.items]


def searching(app, name="Sample", on_pick=lambda _novel: None):
    page = NovelPage(app, name, on_pick)
    settle(page)
    return page


# ------------------------------------------------------------ the search for the novel


def test_what_the_search_says(app):
    answers(app)
    page = searching(app)
    assert novel_page.NOTHING in page_says(page) and page.focused().name == "name"
    app.vndb_scanner.search_novels = lambda _text: None
    page.view.typed("name", "Sampl")
    settle(page)
    assert novel_page.NO_ANSWER in page_says(page)
    page.view.typed("name", " ")
    settle(page)
    assert novel_page.NO_NAME in page_says(page)


def test_it_searches_as_it_opens_and_shows_what_it_found(app):
    asked = answers(app, ROW, {**ROW, "id": "v900002", "title": "Sample no Uta 2", "rating": None})
    page = searching(app, " Sample ")
    assert asked == ["Sample"] and names(page) == ["name", "v900001", "v900002"]
    assert page.focused().name == "v900001"  # the best answer
    row = next(each for each in page_rows(page) if each["key"] == "novel 0")
    assert (row["name"], row["below"], row["end"]) == ("Sample no Uta", "見本の唄 · Sample Studio, 2003", "7.8")


def test_the_search_while_it_is_asked(app):
    go_on = threading.Event()
    app.vndb_scanner.search_novels = lambda _text: go_on.wait(20) and novels(ROW)
    page = NovelPage(app, "Sample", lambda _novel: None)
    assert novel_page.LOOKING in page_says(page) and names(page) == ["name"]
    press(app, ACTION_UP)
    go_on.set()
    settle(page)
    assert (page.zone, page.focused().name) == (STRIP, "Cancel") and len(page.items) == 2  # the focus stays there


def test_a_late_answer_to_an_older_name_is_not_shown(app):
    go_on = threading.Event()

    def search(text):
        if text == "old":
            assert go_on.wait(20)
            return novels(ROW)
        return novels({**ROW, "id": "v5", "title": "New"})

    app.vndb_scanner.search_novels = search
    page = NovelPage(app, "old", lambda _novel: None)
    worker = next(each for each in threading.enumerate() if each.name == "FurokuyaPage")
    page.view.typed("name", "new")
    settle(page)
    go_on.set()
    wait_until(lambda: not worker.is_alive())
    assert names(page) == ["name", "v5"]


def test_nothing_is_shown_once_the_name_is_gone(app):
    go_on, asked = threading.Event(), threading.Event()
    app.vndb_scanner.search_novels = lambda _name: (asked.set(), go_on.wait(20), novels(ROW))[2]
    page = NovelPage(app, "Sample", lambda _novel: None)
    wait_until(asked.is_set)
    page.view.typed("name", "")
    page.search()
    go_on.set()
    settle(page)
    assert page.found == [] and page.message == novel_page.NO_NAME


def test_typing_another_name(app):
    """Results that come while the user types do not take the cursor away."""
    asked = answers(app, ROW)
    page = searching(app)
    press(app, ACTION_UP, ACTION_SELECT)
    wait_until(lambda: page.typing == "name")
    type_text(app.shown, " two")
    settle(page)
    assert asked == ["Sample", "Sample two"] and page.typing == "name" and page.focused().name == "name"
    type_text(app.shown, "!")
    assert page.text == "Sample two!"
    press_key(app.shown, Qt.Key.Key_Return)
    assert page.typing == "" and page.alive()


def test_the_field_stays_above_the_list(app):
    resize(app.shown, 1280, 800)
    answers(app, *[{**ROW, "id": f"v{number}", "title": f"Sample {number}"} for number in range(1, 25)])
    page = searching(app)
    top = find(app.shown, "nameInput").mapToScene(find(app.shown, "nameInput").boundingRect().topLeft()).y()
    page._focus(ITEMS, 24)
    wait_until(lambda: page.view.scroll_y > 500 and page._in_view())
    assert find(app.shown, "nameInput").mapToScene(find(app.shown, "nameInput").boundingRect().topLeft()).y() == top
    listed = find(app.shown, "pageList")
    assert listed.mapToScene(listed.boundingRect().topLeft()).y() > top + 50
    page._focus(ITEMS, 0)
    assert page._in_view()


def test_the_results_stay_in_another_size(app):
    resize(app.shown, 1280, 800)
    asked = answers(app, ROW)
    page = searching(app)
    resize(app.shown, 1000, 610)
    wait_until(lambda: page.layout.compact)
    assert names(page) == ["name", "v900001"] and len(asked) == 1 and page.focused().name == "v900001"
    assert find(app.shown, "nameInput").property("text") == "Sample"


def test_covers_are_shown_and_adult_ones_follow_the_setting(app, tmp_path):
    resize(app.shown, 1280, 800)
    path = tmp_path / "small.png"
    Image.new("RGB", (60, 90), (200, 10, 10)).save(path)
    covers = app.cover_manager
    covers.download_image_bytes = lambda *_a, **_kw: path.read_bytes()
    small = CoverArtManager.small_vndb_cover
    covers._wanted = lambda _setting: False
    assert small(covers, {**ROW["image"], "sexual": 1.9}) is None and small(covers, {}) is None
    covers.small_vndb_cover = lambda image: small(covers, image)
    answers(app, ROW)
    searching(app)

    def color(name, x):
        item = find(app.shown, name)
        corner = item.mapToScene(item.boundingRect().topLeft())
        return app.shown.window.grabWindow().pixelColor(round(corner.x() + x), round(corner.y() + item.height() / 2)).getRgb()[:3]

    wait_until(lambda: near(color("pageCover", 150), (200, 10, 10)))
    wait_until(lambda: near(color("novel 0", 46), (200, 10, 10)))


def test_the_large_cover_is_the_one_of_the_novel_with_the_focus(app, tmp_path):
    answers(app, ROW, {**ROW, "id": "v900002", "title": "Another"})
    page = searching(app)
    page._covers = {0: Image.new("RGB", (30, 45), (10, 10, 200)), 1: Image.new("RGB", (30, 45), (10, 200, 10))}

    def color():
        return find(app.shown, "pageCover").grabToImage is not None and app.shown.window.grabWindow().pixelColor(
            round(page.view.value("columnX") + 60), round(page.view.value("stripHeight") + 150),
        ).getRgb()[:3]

    page.paint()
    wait_until(lambda: near(color(), (10, 10, 200)))
    press(app, ACTION_DOWN)
    wait_until(lambda: near(color(), (10, 200, 10)))


def test_a_press_answers_with_the_novel(app):
    picked = []
    answers(app, ROW)
    page = searching(app, on_pick=picked.append)
    wait_until(lambda: seek(app.shown, "novel 0") is not None)
    click(find(app.shown, "novel 0"))
    wait_until(lambda: picked)
    assert picked[0].record == CHOSEN and picked[0].asked == "" and not page.alive()
    again = searching(app, on_pick=picked.append)
    again.view.typed("name", "Uta")
    settle(again)
    press(app, ACTION_SELECT)
    assert picked[1].asked == "Uta"  # what the user searched for may be the title they want


def test_leaving_answers_nothing(app):
    answers(app, ROW)
    picked = []
    page = searching(app, on_pick=picked.append)
    press(app, ACTION_BACK)
    assert not page.alive() and picked == []


# ------------------------------------------------------------ the title


def test_the_focus_begins_on_the_title_it_has(app):
    picked = []
    page = TitlePage(app, "Funbag Sample", NAMES.names, picked.append)
    assert page.focused().name == "Funbag Sample"
    row = next(each for each in page_rows(page) if each["key"] == "name Funbag Sample")
    assert row["icon"] == "check" and row["end"]  # which kind of title it is
    press(app, ACTION_SELECT)
    assert picked == ["Funbag Sample"] and not page.alive()


def test_more_names_come_from_vndb(app):
    go_on = threading.Event()
    page = TitlePage(app, "Kyonyuu Sample", [Name("Kyonyuu Sample", "")], lambda _t: None, ask=lambda: go_on.wait(20) and NAMES)
    assert names(page) == ["title", "Kyonyuu Sample"]
    go_on.set()
    settle(page)
    assert {"Funbag Sample", "見本", "Honeydew Sample"} <= set(names(page)) and page.focused().name == "Kyonyuu Sample"


def test_names_that_come_while_the_user_types_are_left_out(app):
    go_on, picked = threading.Event(), []
    page = TitlePage(app, "", [], picked.append, ask=lambda: go_on.wait(20) and NAMES)
    press(app, ACTION_SELECT)
    wait_until(lambda: page.typing == "title")
    type_text(app.shown, "Mine")
    go_on.set()
    settle(page)
    assert page.typing == "title" and names(page) == ["title"]
    press(app, ACTION_BACK)
    assert page.alive() and page.typing == ""
    page.use_typed()
    assert picked == ["Mine"]


def test_an_empty_title_is_none(app):
    page = TitlePage(app, "  ", NAMES.names, lambda _t: None)
    press(app, ACTION_UP)
    assert page.focused().name == "Use what I typed"
    press(app, ACTION_SELECT)
    assert page.alive() and page.focused().name == "title"


# ------------------------------------------------------------ on the page of a game


def on_page(app, tmp_path, **more):
    folder = tmp_path / "g"
    folder.mkdir()
    (folder / "game.exe").write_bytes(b"MZ")
    game = {
        "steam_app_id": ONE, "name": "Kyonyuu Sample", "path": str(folder), "exe_path": str(folder / "game.exe"),
        "is_non_steam": True, "shortcut_app_id": SHORTCUT, **more,
    }
    game["status_info"] = app.library.compute_status(ONE, game)
    app.library.populate({ONE: game})
    app.library.press_card(ONE)
    page = app.game_page
    wait_until(lambda: page._luna.can_switch)
    page._ready_at.clear()
    page._no_clicks_until = 0.0
    return page


def test_the_novel_is_changed_on_the_page_of_the_game(app, tmp_path):
    page = on_page(app, tmp_path)
    answers(app, ROW)  # the page searches as soon as it opens
    wait_until(lambda: seek(app.shown, "game Find on VNDB") is not None)
    click(find(app.shown, "game Find on VNDB"))
    wait_until(lambda: app._open_overlays)
    search = app._open_overlays[-1]
    assert isinstance(search, NovelPage)
    search.choose(novels(ROW)[0])
    assert app.config_manager.chosen_novels() == {SHORTCUT: CHOSEN}
    assert app.game_page.novel()["vn_id"] == "v900001" and app._selected_game["vndb"]["vn_id"] == "v900001"
    wait_until(lambda: seek(app.shown, "game Change novel") is not None)
    app.refresh_data.assert_called_once_with()
    assert "is Sample no Uta now" in app.status.message and page is not None


def test_a_choice_that_cannot_be_saved_changes_nothing(app, tmp_path, monkeypatch):
    on_page(app, tmp_path)
    answers(app, ROW)
    monkeypatch.setattr(app.config_manager, "note_chosen_novel", lambda *_a: False)
    app.change_novel(ONE, app._all_supported_games[ONE])
    app._open_overlays[-1].choose(novels(ROW)[0])
    assert "could not be saved" in app.status.message and not app.refresh_data.called
    assert not app._all_supported_games[ONE].get("vndb")


def test_a_game_from_steam_has_no_such_buttons(app, tmp_path):
    page = on_page(app, tmp_path, is_non_steam=False)
    keys = [button["key"] for button in page._models["strip"].rows]
    assert not {"Find on VNDB", "Change novel", "Change title"} & set(keys)


def pick(app, tmp_path, title):
    """Choose this title on the page of the game. Returns the game."""
    app.vndb_scanner.novels_with = lambda ids: [NAMES] if ids == ["v900001"] else []
    on_page(app, tmp_path, vndb={"vn_id": "v900001", "vn_title": "Kyonyuu Sample"})
    wait_until(lambda: seek(app.shown, "game Change title") is not None)
    click(find(app.shown, "game Change title"))
    wait_until(lambda: app._open_overlays)
    page = app._open_overlays[-1]
    assert isinstance(page, TitlePage)
    settle(page)
    next(item for item in page.items if item.name == title).press()
    return app._all_supported_games[ONE]


def test_the_running_steam_gets_the_title_at_once(app, tmp_path, monkeypatch):
    monkeypatch.setattr(title_choice, "steam_can_change", lambda *_a: True)
    app.non_steam_manager.rename_in_running_steam = MagicMock()
    pick(app, tmp_path, "Funbag Sample")
    wait_until(lambda: app.refresh_data.called and not jobs.busy(app))
    app.non_steam_manager.rename_in_running_steam.assert_called_once_with(int(SHORTCUT), "Funbag Sample")
    # The library would not find the novel by every title.
    assert app.config_manager.chosen_novels()[SHORTCUT]["vn_id"] == "v900001"
    assert app.status.message == "✅ The title is “Funbag Sample” now." and app._rescan_pending


def test_else_the_title_waits_or_is_written(app, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(title_choice, "steam_can_change", lambda *_a: True)
    monkeypatch.setattr(title_choice, "gate_steam_write", lambda _app, change, *_a, **_kw: asked.append(change))
    app.non_steam_manager.rename_in_running_steam = MagicMock(side_effect=SteamLiveError("off"))
    game = pick(app, tmp_path, "見本")
    wait_until(lambda: asked)
    assert [(change["app_name"], change["game_path"], change["novel"]["vn_id"]) for change in asked] == [
        ("見本", game["exe_path"], "v900001")
    ]
    assert steam_guard.validate_change(asked[0])["kind"] == "add_shortcut" and not app.refresh_data.called
    assert not jobs.busy(app)


def test_the_title_is_written_when_steam_closed_meanwhile(app, tmp_path, monkeypatch):
    """The running Steam gave no answer because it was closing."""
    closed_steam(monkeypatch)
    monkeypatch.setattr(title_choice, "steam_can_change", lambda *_a: True)
    app.non_steam_manager.rename_in_running_steam = MagicMock(side_effect=SteamLiveError("gone"))
    app.non_steam_manager.register_non_steam_game = MagicMock(return_value=(True, "", 1))
    pick(app, tmp_path, "Funbag Sample")
    wait_until(lambda: app.refresh_data.called)
    app.non_steam_manager.register_non_steam_game.assert_called_once()


def closed_steam(monkeypatch):
    monkeypatch.setattr(title_choice, "steam_can_change", lambda *_a: False)
    monkeypatch.setattr(title_choice, "gate_steam_write", lambda _app, _change, start, **_kw: start())
    monkeypatch.setattr(title_choice, "write_in_order", lambda _app, _change, write: write())


@pytest.mark.parametrize("steam_runs", [True, False])
def test_an_unexpected_problem_with_the_title_is_told(app, tmp_path, monkeypatch, steam_runs):
    closed_steam(monkeypatch)
    monkeypatch.setattr(title_choice, "steam_can_change", lambda *_a: steam_runs)
    monkeypatch.setattr(steam_guard, "pending_exe", MagicMock(side_effect=OSError("unreadable")))  # the title does not need it
    way = "rename_in_running_steam" if steam_runs else "register_non_steam_game"
    monkeypatch.setattr(app.non_steam_manager, way, MagicMock(side_effect=RuntimeError("Something else went wrong.")))
    pick(app, tmp_path, "Honeydew Sample")
    wait_until(lambda: app.dialogs.top() is not None and not jobs.busy(app))
    assert "Something else went wrong." in app.dialogs.top().body and not app.refresh_data.called


def test_with_steam_closed_the_title_is_written(app, tmp_path, monkeypatch):
    closed_steam(monkeypatch)
    finished = []
    monkeypatch.setattr(title_choice, "finish_steam_change", finished.append)
    app.non_steam_manager.register_non_steam_game = MagicMock(return_value=(True, "", 1))
    game = pick(app, tmp_path, "Honeydew Sample")
    wait_until(lambda: app.refresh_data.called)
    call, = app.non_steam_manager.register_non_steam_game.call_args_list
    assert call.kwargs["app_name"] == "Honeydew Sample" and call.kwargs["game_path"] == Path(game["exe_path"])
    assert finished == [app]  # what older changes that waited for Steam leave to say


def test_a_title_that_could_not_be_changed(app, tmp_path, monkeypatch):
    closed_steam(monkeypatch)
    app.non_steam_manager.register_non_steam_game = MagicMock(return_value=(False, "The file is locked.", None))
    pick(app, tmp_path, "Honeydew Sample")
    wait_until(lambda: app._open_overlays)
    assert app._open_overlays[-1].title == "Could not change the title" and "The file is locked." in app.status.message
    wait_until(lambda: not jobs.busy(app))
    assert not app.refresh_data.called


def test_the_title_it_has_already_changes_nothing(app, tmp_path, monkeypatch):
    asked = MagicMock()
    monkeypatch.setattr(title_choice, "gate_steam_write", asked)
    pick(app, tmp_path, "Kyonyuu Sample")
    assert not asked.called and not jobs.busy(app) and app._open_overlays == []
