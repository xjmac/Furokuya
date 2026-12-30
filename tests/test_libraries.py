"""Japanese and Western visual novels: together, only one kind, or each in a library of its own."""

import json
from unittest.mock import MagicMock

import pytest

from tests._window import footer, make_game, open_window, pump, setting, show_library, texts
from furokuya import origin
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT, ACTION_SELECT, ACTION_UP
from furokuya.vndb_scanner import VNDBScanner

SEARCH_NOVELS = VNDBScanner.search_novels  # conftest.py puts another in its place

JA, EN, ZH, UNKNOWN = "900001", "900002", "900003", "900004"


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        window.sort_var.set("A-Z")
        yield window


@pytest.fixture
def games(tmp_path):
    return {
        app_id: make_game(tmp_path, app_id, name, vn_info={"vn_id": f"v{app_id}", "original_language": language})
        for app_id, name, language in (
            (JA, "Sample Cherry", "ja"), (EN, "Sample Diner", "en"), (ZH, "Sample Lantern", "zh-Hans"), (UNKNOWN, "Sample Riddle", None),
        )
    }


def drawn(app):
    pump(app, lambda: app._active_render_job is None)
    return [entry["app_id"] for entry in app._card_entries]


def choose(app, name):
    app._open_settings("library")
    setting(app, name).press()
    app._close_settings()
    return drawn(app)


def tabs(app):
    app.update()
    return [button.cget("text") for button in app.library_tabs.buttons if button.winfo_ismapped()]


def press(app, *actions):
    for action in actions:
        app._handle_controller_action(action)
        app.update()


@pytest.mark.parametrize("language, library", [
    ("ja", "japanese"), ("en", "western"), ("ru", "western"), ("pt-br", "western"),
    ("zh-Hans", "other"), ("ko", "other"), (None, None), ("", None),
])
def test_the_language_tells_where_a_novel_belongs(language, library):
    assert origin.origin_of(language) == library


def test_all_are_together_until_something_else_is_chosen(app, games):
    show_library(app, games)
    assert drawn(app) == [JA, EN, ZH, UNKNOWN]
    assert tabs(app) == []


def test_an_unknown_setting_shows_everything(app, games):
    app.config_manager.config["libraries"] = ["?"]
    show_library(app, games)
    assert drawn(app) == [JA, EN, ZH, UNKNOWN]


@pytest.mark.parametrize("name, kept", [("Only Japanese", JA), ("Only Western", EN)])
def test_only_one_kind_keeps_the_unknown_ones_and_says_what_is_left_out(app, games, name, kept):
    show_library(app, games)
    assert choose(app, name) == [kept, UNKNOWN]
    assert "2 others are left out" in footer(app)
    assert app._filter_counts["all"] == 2
    app._open_settings("library")
    assert any("2 others are left out" in text for text in texts(app._settings_page.frame))
    setting(app, "All together").press()
    app._close_settings()
    assert drawn(app) == [JA, EN, ZH, UNKNOWN]


def test_separate_libraries_hold_every_game_once(app, games):
    show_library(app, games)
    assert choose(app, "Separate libraries") == [JA]
    assert tabs(app) == ["Japanese 1", "Western 1", "Other 2"]
    app.library_tabs.open("western")
    assert drawn(app) == [EN]
    app.library_tabs.open("other")
    assert drawn(app) == [ZH, UNKNOWN]


def test_other_is_there_only_when_a_game_belongs_in_it(app, games):
    show_library(app, games)
    choose(app, "Separate libraries")
    app.library_tabs.open("other")
    show_library(app, {JA: games[JA], EN: games[EN]})
    assert tabs(app) == ["Japanese 1", "Western 1"]
    assert drawn(app) == [JA]


def test_the_pad_switches_libraries(app, games):
    show_library(app, games)
    choose(app, "Separate libraries")
    press(app, ACTION_UP, ACTION_UP, ACTION_RIGHT)
    assert app._focused_name() == "library western" and drawn(app) == [JA]
    press(app, ACTION_SELECT)
    assert drawn(app) == [EN] and app._focused_name() == "library western"
    press(app, ACTION_LEFT, ACTION_SELECT, ACTION_DOWN, ACTION_DOWN)
    assert drawn(app) == [JA] and app._focused_name() == JA


def test_the_choice_and_the_open_library_are_remembered(app, games, temp_config_dir):
    show_library(app, games)
    choose(app, "Separate libraries")
    app.library_tabs.open("western")
    saved = ConfigManager().config
    assert origin.chosen(saved) == origin.SEPARATE and origin.open_library(saved) == "western"


def test_a_search_says_when_another_library_has_it(app, games):
    show_library(app, games)
    choose(app, "Separate libraries")
    app.search_var.set("diner")
    app._apply_filters_and_render()
    assert app.empty_page.says.line == "No visual novel here matches “diner”. The search finds 1 in Western."


def test_a_hidden_game_is_under_hidden_in_its_own_library(app, games):
    show_library(app, games)
    app.config_manager.note_hidden_game(EN, "Sample Diner")
    choose(app, "Separate libraries")
    assert tabs(app) == ["Japanese 1", "Western 0", "Other 2"]
    assert "hidden" not in app._shown_filters()
    app.library_tabs.open("western")
    assert drawn(app) == [] and app.empty_page.says.title == "Every game here is hidden"
    app._select_filter("hidden")
    assert drawn(app) == [EN]


@pytest.mark.parametrize("size", ["1280x800", "1000x610"])
def test_the_title_stays_below_the_rows_above_it(temp_config_dir, games, size):
    with open_window(size) as app:
        games[JA]["name"] = "Sample Cherry and the very long tale of the seven lanterns by the river"
        games[JA]["status_info"]["vn_info"]["developer"] = "Sample Maker"
        show_library(app, games)
        choose(app, "Separate libraries")
        app.stage._settle()
        for search in (False, True):
            app._show_search_row(wanted=search)
            app.update()
            app.stage.fit()
            assert app.stage._canvas_area.bbox(app.stage._title)[1] >= 0


# -- what VNDB says


def scanner_with(tmp_path, bundled, cached=None):
    (tmp_path / "bundled.json").write_text(json.dumps(bundled), encoding="utf-8")
    scanner = VNDBScanner(cache_file=tmp_path / "cache.json", bundled_db_path=tmp_path / "bundled.json")
    scanner.cache.update(cached or {})
    return scanner


def test_the_list_of_vndb_brings_the_language(tmp_path):
    scanner = scanner_with(tmp_path, {})
    row = {"steam_appid": JA, "vn_id": "v900001", "vn_title": "Sample VN", "olang": "ja"}
    assert scanner._record(JA, [row], 1.0)["original_language"] == "ja"


def test_an_older_record_takes_the_language_from_the_bundled_list(tmp_path):
    scanner = scanner_with(tmp_path, {JA: {"is_vn": True, "vn_id": "v900001", "original_language": "ja"}})
    assert scanner.original_language({"vn_id": "v900001"}) == "ja"
    assert scanner.original_language({"vn_id": "v900002"}) is None
    assert scanner.original_language({}) is None


@pytest.mark.parametrize("missing", ["original_language", "other_titles", "engine"])
def test_a_list_of_an_older_version_is_asked_for_again_at_once(tmp_path, missing):
    scanner = scanner_with(tmp_path, {})
    row = {"steam_appid": JA, "vn_id": "v900001", "vn_title": "Sample VN", "olang": "ja"}
    scanner._session = MagicMock(**{"get.return_value.json.return_value": {"rows": [row]}})
    assert scanner.sync_vndb_snapshot()
    assert not scanner.sync_vndb_snapshot()  # once a day is enough
    del scanner.cache[JA][missing]  # as an older Furokuya stored it
    assert scanner.sync_vndb_snapshot() and missing in scanner.cache[JA]
    assert not scanner.sync_vndb_snapshot()


def test_the_engine_is_that_of_the_newest_steam_release(tmp_path):
    scanner = scanner_with(tmp_path, {})
    row = {"vn_id": "v900001", "vn_title": "Sample VN"}
    rows = [
        {**row, "steam_released": 20200101, "engine": "Unity"}, {**row, "steam_released": 20150101, "engine": "KiriKiri"},
        {**row, "steam_released": 20210101, "engine": None}, {**row, "steam_released": 20220101, "engine": "X", "steam_patch": True},
        {**row, "vn_id": "v900002", "steam_released": 20230101, "engine": "Y"},
    ]
    assert scanner._record(JA, rows, 1.0)["engine"] == "Unity"


def test_a_non_steam_game_with_its_english_title_is_japanese(app, tmp_path):
    app.vndb_scanner.cache["900100"] = {
        "is_vn": True, "vn_id": "v900100", "vn_title": "Mihon no Akari", "steam_title": "Sample Lantern", "original_language": "ja",
    }
    app.service._include_in_library = lambda *_args: True
    found = app._build_supported_games({"-5": {"name": "Sample Lantern", "path": str(tmp_path), "is_non_steam": True}})
    assert app.library_tabs.origin_of(found["-5"]) == "japanese" and found["-5"]["name"] == "Sample Lantern"


# -- games the downloaded list does not have


def novel_row(vn_id="v900200", title="Mihon no Minato", aliases=("Lantern & Harbor",), language="ja"):
    return {"id": vn_id, "title": title, "aliases": list(aliases), "olang": language}


def answer_with(scanner, *answers):
    """VNDB gives these answers one after another. Returns the texts it was asked for."""
    asked, waiting = [], list(answers)

    def post(payload, **_kwargs):
        asked.append(payload["filters"][2])
        rows = waiting.pop(0)
        return None if rows is None else {"results": rows}

    scanner._post_query = post
    scanner.search_novels = SEARCH_NOVELS.__get__(scanner)
    return asked


def test_an_added_game_that_is_not_on_steam_is_looked_up_once(app, tmp_path):
    app.config_manager.note_added_shortcut(5, "Lantern And Harbor")
    games = {
        "5": {"name": "Lantern And Harbor", "path": str(tmp_path), "is_non_steam": True, "shortcut_app_id": "5"},
        "6": {"name": "Some Web Browser", "path": str(tmp_path), "is_non_steam": True, "shortcut_app_id": "6"},
        "900001": {"name": "Some Steam Game", "path": str(tmp_path)},
    }
    asked = answer_with(app.vndb_scanner, [novel_row()])
    assert app._names_to_ask(games) == ["Lantern And Harbor"]
    app.vndb_scanner.ask_for_names(app._names_to_ask(games))
    app.vndb_scanner.ask_for_names(app._names_to_ask(games))
    assert asked == ["lantern and harbor"]
    found = app._build_supported_games(games)
    assert app.library_tabs.origin_of(found["5"]) == "japanese"
    assert found["5"]["name"] == "Lantern And Harbor" and found["5"]["vndb"]["vn_id"] == "v900200"


def test_the_users_own_choice_is_not_looked_up(app, tmp_path):
    app.config_manager.note_added_shortcut(5, "Lantern And Harbor")
    app.config_manager.note_chosen_novel(5, {"vn_id": "v7", "vn_title": "Another"})
    games = {"5": {"name": "Lantern And Harbor", "path": str(tmp_path), "is_non_steam": True, "shortcut_app_id": "5"}}
    assert app._names_to_ask(games) == []


@pytest.mark.parametrize("rows", [
    [],
    [novel_row(aliases=["Lantern & Harbor 2"])],
    [novel_row(), novel_row("v900201", "Betsu no Minato")],
])
def test_an_uncertain_answer_names_no_novel_and_is_asked_again_later(tmp_path, rows):
    scanner = scanner_with(tmp_path, {})
    asked = answer_with(scanner, rows, [novel_row()])
    scanner.ask_for_names(["Lantern and Harbor"])
    scanner.ask_for_names(["Lantern and Harbor"])
    assert scanner.novel_named("Lantern and Harbor") is None and len(asked) == 1
    scanner.cache["_novels_by_name"]["lantern and harbor"]["cached_at"] -= scanner.NEGATIVE_TTL_SECONDS + 1
    scanner.ask_for_names(["Lantern and Harbor"])
    assert scanner.novel_named("Lantern and Harbor")["vn_id"] == "v900200"


def test_the_answers_outlast_a_failure_and_a_restart(tmp_path):
    scanner = scanner_with(tmp_path, {})
    asked = answer_with(scanner, [novel_row()], None)
    scanner.ask_for_names(["Lantern & Harbor"])
    scanner.cache["_novels_by_name"]["lantern & harbor"]["cached_at"] -= scanner.CACHE_TTL_SECONDS + 1
    scanner.ask_for_names(["Lantern & Harbor"])
    assert len(asked) == 2 and scanner.novel_named("Lantern & Harbor")["original_language"] == "ja"
    scanner._save_cache()
    assert scanner_with(tmp_path, {}).novel_named("LANTERN & Harbor")["vn_id"] == "v900200"


def test_two_processes_keep_each_others_answers(tmp_path):
    one, two = scanner_with(tmp_path, {}), scanner_with(tmp_path, {})
    answer_with(one, [novel_row()])
    answer_with(two, [novel_row("v900201", "Betsu no Minato", [])])
    one.ask_for_names(["Lantern & Harbor"])
    two.ask_for_names(["Betsu no Minato"])
    again = scanner_with(tmp_path, {})
    assert again.novel_named("Lantern & Harbor") and again.novel_named("Betsu no Minato")
