"""Choosing which visual novel a non-Steam game is: the search on VNDB, and what remembers the choice."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from furokuya import novel_search, steam_guard
from furokuya.config_manager import ConfigManager
from furokuya.non_steam_manager import NonSteamManager
from furokuya.steam_scanner import SteamScanner
from furokuya.vndb_scanner import VNDBScanner

ROW = {
    "id": "v900001", "title": "Sample no Uta", "alttitle": "見本の唄", "olang": "ja", "rating": 78.4, "votecount": 12,
    "released": "2003-12-26", "developers": [{"name": "Sample Studio"}],
    "image": {"url": "https://t.example/1.jpg", "thumbnail": "https://t.example/1.t.jpg", "sexual": 0.2},
}
LOAD_DETAILS, SEARCH_NOVELS = VNDBScanner.load_details, VNDBScanner.search_novels  # conftest.py puts others in their place
CHOSEN = {"vn_id": "v900001", "vn_title": "Sample no Uta", "rating": 7.8, "votecount": 12, "original_language": "ja",
          "other_titles": ["見本の唄"]}


def novels(*rows):
    return novel_search.read_novels({"results": list(rows)})


# ------------------------------------------------------------ the question and the answer


@pytest.mark.parametrize("text, filters", [
    ("  Saya  no Uta ", ["search", "=", "Saya no Uta"]),
    ("v97", ["id", "=", "v97"]),
    ("V97", ["id", "=", "v97"]),
    ("https://vndb.org/v97#main", ["id", "=", "v97"]),
    ("vndb.org/v97/tags", ["id", "=", "v97"]),
    ("97", ["search", "=", "97"]),
    ("v97 the game", ["search", "=", "v97 the game"]),
])
def test_what_vndb_is_asked(text, filters):
    query = novel_search.query_for(text)
    assert query["filters"] == filters
    assert ("sort" in query) is (filters[0] == "search")  # VNDB refuses this order without a search


def test_an_answer():
    novel, = novels(ROW)
    assert novel.record == CHOSEN and novel.about == "見本の唄 · Sample Studio, 2003"


def test_an_answer_says_by_which_other_name_it_was_found():
    novel, = novels({**ROW, "aliases": ["Song of Samples"], "titles": [{"title": "The Specimen", "latin": None}, 7]})
    assert novel.record["other_titles"] == ["見本の唄", "The Specimen", "Song of Samples"]
    assert novel.about_for("the specimen!") == "The Specimen · Sample Studio, 2003"
    assert novel.about_for("song of") == "Song of Samples · Sample Studio, 2003"
    assert novel.about_for("sample NO uta") == novel.about_for("something else") == novel.about


def test_damaged_answers():
    assert novel_search.read_novels(None) is None and novel_search.read_novels({"results": "x"}) is None
    bare, = novels(7, {"id": "v5"}, {"id": "p5", "title": "A maker"}, {"id": "v6", "title": "Bare", "rating": "x", "image": None})
    assert bare.record["vn_title"] == "Bare" and bare.record["rating"] is None and bare.about == "" and bare.image == {}


# ------------------------------------------------------------ the scanner


@pytest.fixture
def scanner(tmp_path, monkeypatch):
    monkeypatch.setattr(VNDBScanner, "load_details", LOAD_DETAILS)
    monkeypatch.setattr(VNDBScanner, "search_novels", SEARCH_NOVELS)
    database = tmp_path / "db.json"
    database.write_text(
        '{"20": {"is_vn": true, "is_addon": true, "vn_id": "v7", "vn_title": "On Steam"},'
        ' "300": {"is_vn": true, "vn_id": "v7", "vn_title": "On Steam", "rating": 8.0}}', encoding="utf-8")
    made = VNDBScanner(cache_file=tmp_path / "cache" / "vndb.json", bundled_db_path=database, session=MagicMock())
    made._post_query = MagicMock(return_value={"results": [ROW]})
    return made


def test_nothing_is_asked_for_no_name(scanner):
    assert scanner.search_novels("  ") == []
    scanner._post_query.assert_not_called()


def test_no_answer_is_not_nothing_found(scanner):
    scanner._post_query.return_value = None
    assert scanner.search_novels("Sample") is None
    scanner._post_query.return_value = {"results": []}
    assert scanner.search_novels("Sample") == []


def test_the_aliases_of_a_chosen_novel_are_kept(scanner):
    """One without a Steam release is in no list that Furokuya downloads."""
    chosen, = novels({**ROW, "aliases": ["Song of Samples"]})
    assert scanner.record_of(chosen.record)["other_titles"] == ["見本の唄", "Song of Samples"]


def test_a_novel_on_steam_has_the_record_of_its_game(scanner):
    assert scanner.steam_app_of("v7") == "300"
    assert scanner.record_of({"vn_id": "v7", "vn_title": "x"})["rating"] == 8.0


def test_the_details_of_a_novel_that_is_not_on_steam_are_kept(scanner, tmp_path):
    assert scanner.load_details("v900001")["developer"] == "Sample Studio"
    again = VNDBScanner(cache_file=scanner.cache_file, bundled_db_path=scanner.bundled_db_path, session=MagicMock())
    assert not again.details_outdated("v900001")
    record = again.record_of(CHOSEN)
    assert (record["developer"], record["vn_title"], record["is_vn"]) == ("Sample Studio", "Sample no Uta", True)
    assert record["vndb_url"] == "https://vndb.org/v900001"
    assert "v900001" not in again.get_cached_vns()  # it is no app


def test_two_processes_keep_the_details_of_each_other(scanner):
    other = VNDBScanner(cache_file=scanner.cache_file, bundled_db_path=scanner.bundled_db_path, session=MagicMock())
    other._post_query = MagicMock(return_value={"results": [{**ROW, "id": "v2"}]})
    scanner.load_details("v900001")
    other.load_details("v2")
    assert set(other._other_novels()) == {"v900001", "v2"}


@pytest.mark.parametrize("saved", [None, "v1", {"vn_id": "97", "vn_title": "x"}, {"vn_id": "v1"}, {"vn_id": "v1", "vn_title": " "}])
def test_a_damaged_choice_is_none(scanner, saved):
    assert scanner.record_of(saved) is None


# ------------------------------------------------------------ remembering it


@pytest.fixture
def steam(tmp_path, monkeypatch, temp_config_dir):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    root = tmp_path / "Steam"
    (root / "steamapps").mkdir(parents=True)
    (root / "userdata" / "10001" / "config").mkdir(parents=True)
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: root))
    game = tmp_path / "smp_en"
    game.mkdir()
    (game / "start.exe").write_bytes(b"MZ")
    return SimpleNamespace(root=root, game=game)


def manager(steam, scanner):
    return NonSteamManager(steam.root, scanner, MagicMock(), ConfigManager())


def test_the_choice_is_remembered_until_the_game_is_removed(steam, scanner):
    ours = manager(steam, scanner)
    ok, message, appid = ours.register_non_steam_game(steam.game, "My title", novel=CHOSEN)
    assert ok, message
    assert ConfigManager().chosen_novels() == {str(appid): CHOSEN}
    assert ours.cover_manager.download_cover.call_args.kwargs["game_data"]["vndb"]["vn_id"] == "v900001"
    assert ours.register_non_steam_game(steam.game, "Another title")[2] == appid  # without a choice it stays
    assert ConfigManager().chosen_novels() == {str(appid): CHOSEN}
    assert ours.cover_manager.download_cover.call_args.kwargs["game_data"]["vndb"]["vn_id"] == "v900001"
    assert ours.remove_non_steam_game("Another title", appid_32=appid)[0]
    assert ConfigManager().chosen_novels() == {}


def test_the_choice_goes_through_the_queue(steam):
    change = {"kind": "add_shortcut", "game_path": str(steam.game), "app_name": "My title", "novel": CHOSEN}
    assert steam_guard.validate_change(change)["novel"] == CHOSEN
    assert steam_guard.validate_change({**change, "novel": {"vn_id": 5}})["novel"] is None
    registered = MagicMock(return_value=(True, "Added", 5))
    write = steam_guard.default_handlers(steam.root, lambda: SimpleNamespace(register_non_steam_game=registered))["add_shortcut"]
    assert write(steam_guard.validate_change(change)) == (True, "Added")
    assert registered.call_args.kwargs["novel"] == CHOSEN


def test_a_game_that_needs_no_patch_is_remembered_until_it_is_removed(steam, scanner):
    ours = manager(steam, scanner)
    appid = ours.register_non_steam_game(steam.game, "My title", no_patch=True)[2]
    ours.register_non_steam_game(steam.game, "Another title")  # says nothing about it
    assert ConfigManager().no_patch_needed() == [str(appid)]
    ours.register_non_steam_game(steam.game, "Another title", no_patch=False)
    assert ConfigManager().no_patch_needed() == []
    ours.register_non_steam_game(steam.game, "Another title", no_patch=True)
    assert ours.remove_non_steam_game("Another title", appid_32=appid)[0]
    assert ConfigManager().no_patch_needed() == []


@pytest.mark.parametrize("said, kept", [(True, True), (False, False), ("yes", None)])
def test_that_a_game_needs_no_patch_goes_through_the_queue(steam, said, kept):
    change = {"kind": "add_shortcut", "game_path": str(steam.game), "app_name": "My title", "no_patch": said}
    registered = MagicMock(return_value=(True, "Added", 5))
    write = steam_guard.default_handlers(steam.root, lambda: SimpleNamespace(register_non_steam_game=registered))["add_shortcut"]
    write(steam_guard.validate_change(change))
    assert registered.call_args.kwargs["no_patch"] is kept


@pytest.mark.parametrize("said, kept", [(True, True), (False, False), ("yes", None)])
def test_hiding_it_in_steam_goes_through_the_queue(steam, said, kept):
    change = {"kind": "add_shortcut", "game_path": str(steam.game), "app_name": "My title", "hide": said}
    registered = MagicMock(return_value=(True, "Added", 5))
    write = steam_guard.default_handlers(steam.root, lambda: SimpleNamespace(register_non_steam_game=registered))["add_shortcut"]
    write(steam_guard.validate_change(change))
    assert registered.call_args.kwargs["hide"] is kept


def test_hiding_waits_while_steam_is_closed(steam, scanner):
    ours = manager(steam, scanner)
    appid = ours.register_non_steam_game(steam.game, "My title", hide=True)[2]
    assert ConfigManager().steam_hiding() == {str(appid): "hide"}


# ------------------------------------------------------------ the page that adds a game asks by itself


def said(page):
    return page.lbl_match.cget("text")


def test_the_question_for_many_novels():
    query = novel_search.query_for_ids(["v1", "v2"])
    assert query["filters"] == ["or", ["id", "=", "v1"], ["id", "=", "v2"]]


@pytest.mark.parametrize("name, count, found", [("one", 1, True), ("one", 2, False), ("on", 1, False), ("", 1, False)])
def test_only_one_novel_with_this_very_name_counts(name, count, found):
    novels = [SimpleNamespace(record={"vn_title": "One", "other_titles": []}, original_title="") for _ in range(count)]
    assert (novel_search.named(novels, name) is not None) is found
