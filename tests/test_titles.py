"""Which title a game gets: the names VNDB has, the setting, the page that asks, and the change on the page of a game."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from furokuya import novel_search, steam_guard, titles
from furokuya.controller_manager import ACTION_DOWN, ACTION_SELECT
from furokuya.exceptions import SteamLiveError
from furokuya.gui import add_page, dialogs, jobs, title_choice
from furokuya.gui.found_games import FoundGamesPage
from furokuya.gui.novel_page import NovelPage
from furokuya.gui.title_page import TitlePage
from tests._window import APP_ID, make_game, only_dialog, open_window, pump, setting, show_library

ROW = {
    "id": "v900001", "title": "Kyonyuu Sample", "alttitle": "見本", "olang": "ja", "aliases": ["Honeydew Sample"],
    "titles": [
        {"lang": "de", "title": "Kyonyuu Sample", "official": False}, {"lang": "en", "title": "Fan Sample", "official": False},
        {"lang": "en", "title": "Funbag Sample", "official": True}, {"lang": "ja", "title": "見本", "latin": "Kyonyuu Sample"},
        {"lang": "xx", "title": "Other"}, 7, {"lang": "fr", "title": None},
    ],
}
NOVEL, = novel_search.read_novels({"results": [ROW]})


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        window.non_steam_manager.find_same_name_shortcuts = lambda *_a: []
        window.cover_manager.preview_cover = window.cover_manager.small_vndb_cover = lambda *_a: None
        window.vndb_scanner.search_novels = lambda _text: [NOVEL]
        window.vndb_scanner.novels_with = lambda ids: [NOVEL] if ids == ["v900001"] else []
        window.refresh_data = MagicMock()
        yield window


def folder(tmp_path, name="kf"):
    (tmp_path / name).mkdir(parents=True)
    (tmp_path / name / "game.exe").write_bytes(b"MZ")
    return tmp_path / name


def top(app, kind):
    return next(page for page in dialogs.open_overlays(app) if isinstance(page, kind))


# ------------------------------------------------------------ the names


def test_the_names_and_what_they_are():
    assert [tuple(name) for name in NOVEL.names] == [
        ("Funbag Sample", "English"), ("Fan Sample", "English"), ("Kyonyuu Sample", "Japanese, in Latin letters"),
        ("見本", "Japanese"), ("Honeydew Sample", "Alias"), ("Other", "xx"),
    ]


@pytest.mark.parametrize("choice, asked, title", [
    (titles.ENGLISH, "", "Funbag Sample"), (titles.ROMANIZED, "", "Kyonyuu Sample"), (titles.ORIGINAL, "", "見本"),
    (titles.ENGLISH, "honeydew", "Honeydew Sample"), (titles.ORIGINAL, "kyonyuu sample", "Kyonyuu Sample"),
    (titles.ROMANIZED, "v900001", "Kyonyuu Sample"),
])
def test_what_was_searched_for_goes_before_the_setting(choice, asked, title):
    assert NOVEL._replace(asked=asked).title(choice) == title


def test_without_such_a_title_the_main_one_counts():
    bare, = novel_search.read_novels({"results": [{"id": "v1", "title": "Bare", "olang": "en"}]})
    assert [bare.title(choice) for choice in titles.CHOICES] == ["Bare"] * 3
    assert titles.chosen({"titles": "nonsense"}) == titles.ENGLISH


def test_the_setting(app):
    app._open_settings("library")
    setting(app, "Titles: Japanese").press()
    assert titles.chosen(app.config_manager.config) == titles.ORIGINAL


# ------------------------------------------------------------ adding a game


def test_the_title_is_picked_after_the_novel(app, tmp_path):
    page = add_page.AddPage(app, folder(tmp_path))
    page.choose_novel()
    search = top(app, NovelPage)
    search.entry.insert("end", " honeydew")
    search._read_name()
    search.entry.delete(0, "end")
    search.entry.insert(0, "Honeydew")
    search.choose(NOVEL)
    names = top(app, TitlePage)
    assert names.focused().name == page.title_now() == "Honeydew Sample"  # what was searched for
    for action in (ACTION_DOWN, ACTION_SELECT):
        app._handle_controller_action(action)
    assert not names.alive() and page.title_now() == "Other" and page.focused().name == "add"
    page.choose_title()
    again = top(app, TitlePage)
    again.entry.delete(0, "end")
    again.use_typed()
    assert again.alive()  # an empty title is none
    again.entry.insert(0, " My own ")
    again.use_typed()
    assert page.title_now() == "My own"


def test_the_setting_names_a_game_that_fits_a_novel(app, tmp_path):
    app.non_steam_manager.match_vn_metadata = lambda *_a: {
        "title": "Kyonyuu Sample", "vndb_id": "v900001", "rating": None, "matched_app_id": None,
    }
    page = add_page.AddPage(app, folder(tmp_path, "one"))
    pump(app, lambda: page._work is None)
    assert page.title_now() == "Funbag Sample" and page.novel is None and page.answer() is None
    page.close()
    app.config_manager.update_and_save({"game_folders": [str(tmp_path)]})
    app.open_add_game()
    found = top(app, FoundGamesPage)
    pump(app, lambda: found._work is None)
    assert [each.title for each in found.found] == ["Funbag Sample"]


# ------------------------------------------------------------ the page of a game


@pytest.fixture
def game(app, tmp_path):
    made = {
        **make_game(tmp_path, name="Kyonyuu Sample"), "is_non_steam": True, "shortcut_app_id": "2988863485",
        "exe_path": str(folder(tmp_path, "g") / "game.exe"), "vndb": {"vn_id": "v900001", "vn_title": "Kyonyuu Sample"},
    }
    show_library(app, {APP_ID: made})
    app._open_game_page(APP_ID, made, made["status_info"])
    return made


def pick(app, title):
    app._game_page._btn_title._press()
    page = only_dialog(app)
    pump(app, lambda: page._work is None)
    next(item for item in page.items if item.name == title).press()
    pump(app, lambda: not jobs.busy(app))


def test_the_running_steam_gets_the_title_at_once(app, game, monkeypatch):
    monkeypatch.setattr(title_choice, "steam_can_change", lambda *_a: True)
    app.non_steam_manager.rename_in_running_steam = MagicMock()
    pick(app, "Funbag Sample")
    app.non_steam_manager.rename_in_running_steam.assert_called_once_with(2988863485, "Funbag Sample")
    # The library would not find the novel by every title.
    assert app.config_manager.chosen_novels()["2988863485"]["vn_id"] == "v900001"
    app.refresh_data.assert_called_once_with()


def test_else_the_title_waits_or_is_written(app, game, monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(title_choice, "steam_can_change", lambda *_a: True)
    monkeypatch.setattr(title_choice, "gate_steam_write", lambda _app, change, *_a, **_kw: asked.append(change))
    app.non_steam_manager.rename_in_running_steam = MagicMock(side_effect=SteamLiveError("off"))
    pick(app, "見本")
    assert [(change["app_name"], change["game_path"], change["novel"]["vn_id"]) for change in asked] == [
        ("見本", game["exe_path"], "v900001")
    ]
    assert steam_guard.validate_change(asked[0])["kind"] == "add_shortcut" and not app.refresh_data.called


def test_with_steam_closed_the_title_is_written(app, game, monkeypatch):
    monkeypatch.setattr(title_choice, "steam_can_change", lambda *_a: False)
    monkeypatch.setattr(title_choice, "gate_steam_write", lambda _app, _change, start, **_kw: start())
    monkeypatch.setattr(title_choice, "write_in_order", lambda _app, _change, write: write())
    app.non_steam_manager.register_non_steam_game = MagicMock(return_value=(True, "", 1))
    pick(app, "Honeydew Sample")
    call, = app.non_steam_manager.register_non_steam_game.call_args_list
    assert call.kwargs["app_name"] == "Honeydew Sample" and call.kwargs["game_path"] == Path(game["exe_path"])
    app.refresh_data.assert_called_once_with()
