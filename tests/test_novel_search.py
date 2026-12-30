"""Choosing which visual novel a non-Steam game is: the search on VNDB, and what remembers the choice."""

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf

from tests._window import APP_ID, add_page, make_game, only_dialog, open_window, pump, show_library, texts
from furokuya import novel_search, steam_guard
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_SELECT, ACTION_UP
from furokuya.gui import add_page as add_module
from furokuya.gui import novel_page
from furokuya.gui.novel_page import NovelPage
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


def test_the_search_in_the_library_finds_an_alias(temp_config_dir):
    with open_window() as app:
        novel = {"vn_id": "v7", "vn_title": "Kyonyuu Fantasy", "other_titles": ["KF", "Funbag Fantasy"]}
        game = {"name": "My game", "vndb": novel, "path": None}
        game["status_info"] = app._compute_status_info("5", game)
        for text in ("funbag", "kyonyuu", "my game", "v7"):
            assert app._search_finds(text, "5", game), text
        assert not app._search_finds("honeydew", "5", game)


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


def test_the_library_shows_the_chosen_novel(steam, scanner):
    ok, message, appid = manager(steam, scanner).register_non_steam_game(steam.game, "My title", novel=CHOSEN)
    assert ok, message
    (entry,) = vdf.binary_loads((steam.root / "userdata" / "10001" / "config" / "shortcuts.vdf").read_bytes())["shortcuts"].values()
    assert entry["AppName"] == "My title"
    with open_window() as app:
        (game,) = app._build_supported_games(SteamScanner.get_installed_games()).values()
    assert game["name"] == "My title"
    assert (game["vndb"]["vn_id"], game["status_info"]["vn_info"]["rating"]) == ("v900001", 7.8)


# ------------------------------------------------------------ the page


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        window.non_steam_manager.find_same_name_shortcuts = lambda *_a: []
        window.cover_manager.preview_cover = window.cover_manager.small_vndb_cover = lambda *_a: None
        window.vndb_scanner.load_details = lambda _id: {}
        yield window


def press(app, *actions):
    for action in actions:
        app._handle_controller_action(action)


def answers(app, *rows):
    """What VNDB answers from now on. Returns the names it was asked for."""
    asked = []

    def search(text):
        asked.append(text)
        return novels(*rows)

    app.vndb_scanner.search_novels = search
    return asked


def searched(app, page):
    pump(app, lambda: page._work is None and "typed" not in page._jobs)


def folder(tmp_path):
    game = tmp_path / "smp_en"
    game.mkdir()
    (game / "game.exe").write_bytes(b"MZ")
    return game


def type_name(page, text):
    page.entry.delete(0, "end")
    page.entry.insert(0, text)
    page._typed()


def test_choosing_a_novel_with_the_pad(app, tmp_path, monkeypatch):
    changes = []
    monkeypatch.setattr(add_module, "gate_steam_write", lambda _app, change, *_args, **_kw: changes.append(change))
    asked = answers(app, ROW, {**ROW, "id": "v900002", "title": "Sample no Uta 2"})
    page = add_module.AddPage(app, folder(tmp_path))
    press(app, ACTION_DOWN, ACTION_DOWN, ACTION_SELECT)
    search = only_dialog(app)
    searched(app, search)
    assert isinstance(search, NovelPage) and set(asked) == {page.title_now()}
    assert [item.name for item in search.items] == ["name", "v900001", "v900002"]
    press(app, ACTION_DOWN, ACTION_UP, ACTION_SELECT)  # the focus begins at the best answer
    assert not search.alive()
    press(app, ACTION_SELECT)  # the title that is suggested
    assert page.focused().name == "add"
    assert page.title_now() == "Sample no Uta" and "Found on VNDB" in page.lbl_match.cget("text")
    page.entry_title.insert("end", ", English")
    page._typed()
    assert "as “Sample no Uta”" in page.lbl_match.cget("text")  # another title is no other novel
    press(app, ACTION_SELECT)
    assert [(change["app_name"], change["novel"]) for change in changes] == [("Sample no Uta, English", CHOSEN)]


def test_a_title_the_user_typed_stays(app, tmp_path):
    answers(app, ROW)
    page = add_page(app, folder(tmp_path), title="My own title")
    page.choose_novel()
    search = only_dialog(app)
    searched(app, search)
    search.items[1].press()
    assert page.title_now() == "My own title" and page.novel == CHOSEN


def test_another_game_forgets_the_choice(app, tmp_path):
    page = add_page(app, folder(tmp_path))
    page.novel = CHOSEN
    page._take(tmp_path / "smp_en")
    assert page.novel is None


def test_leaving_the_search_changes_nothing(app, tmp_path):
    answers(app, ROW)
    page = add_page(app, folder(tmp_path))
    page.choose_novel()
    press(app, ACTION_BACK)
    assert page.alive() and page.novel is None and page.title_now() == "Sample VN"


def test_what_the_search_says(app):
    answers(app)
    page = NovelPage(app, "Sample", lambda _novel: None)
    searched(app, page)
    assert novel_page.NOTHING in texts(page.list) and page.focused().name == "name"
    app.vndb_scanner.search_novels = lambda _text: None
    type_name(page, "Sampl")
    searched(app, page)
    assert novel_page.NO_ANSWER in texts(page.list)
    type_name(page, " ")
    searched(app, page)
    assert novel_page.NO_NAME in texts(page.list)


def test_a_late_answer_to_an_older_name_is_not_shown(app):
    go_on = threading.Event()

    def search(text):
        if text == "old":
            assert go_on.wait(10)
            return novels(ROW)
        return novels({**ROW, "id": "v5", "title": "New"})

    app.vndb_scanner.search_novels = search
    page = NovelPage(app, "old", lambda _novel: None)
    type_name(page, "new")
    searched(app, page)
    go_on.set()
    for _ in range(20):
        app.update()
    assert [item.name for item in page.items] == ["name", "v5"]


def test_the_results_stay_in_another_size(app):
    asked = answers(app, ROW)
    page = NovelPage(app, "Sample", lambda _novel: None)
    searched(app, page)
    app.geometry("1000x610")
    pump(app, lambda: page.layout.compact)
    assert [item.name for item in page.items] == ["name", "v900001"] and len(asked) == 1
    assert page.entry.get() == "Sample" and page.focused().name == "v900001"


def test_covers_are_shown_and_adult_ones_follow_the_setting(app, tmp_path):
    from PIL import Image

    from furokuya.cover_art_manager import CoverArtManager

    path = tmp_path / "small.png"
    Image.new("RGB", (60, 90), (200, 10, 10)).save(path)
    covers = app.cover_manager
    covers.download_image_bytes = lambda *_a, **_kw: path.read_bytes()
    small = CoverArtManager.small_vndb_cover
    covers._wanted = lambda _setting: False
    assert small(covers, {**ROW["image"], "sexual": 1.9}) is None and small(covers, {}) is None
    covers.small_vndb_cover = lambda image: small(covers, image)
    answers(app, ROW)
    page = NovelPage(app, "Sample", lambda _novel: None)
    searched(app, page)
    for label in (page.cover, page.items[1].widget._sign):
        shown = label.cget("image").cget("light_image")
        assert shown.getpixel((shown.width // 2, shown.height // 2)) == (200, 10, 10)


# ------------------------------------------------------------ the page of a game


def on_page(app, tmp_path, **more):
    game = {**make_game(tmp_path), "is_non_steam": True, "shortcut_app_id": "2988863485", **more}
    show_library(app, {APP_ID: game})
    return app._open_game_page(APP_ID, game, game["status_info"])


def test_the_novel_is_changed_on_the_page_of_the_game(app, tmp_path):
    page = on_page(app, tmp_path)
    assert page._btn_novel.cget("text") == "Find on VNDB"
    assert page._action_buttons[:4] == [page._btn_mark, page._btn_title, page._btn_novel, page._btn_hide]
    assert page._action_buttons[page._focused_btn_idx] in page._strip.buttons
    app.refresh_data = MagicMock()
    answers(app, ROW)  # the page searches as soon as it opens
    page._btn_novel._press()
    only_dialog(app).choose(novels(ROW)[0])
    assert app.config_manager.chosen_novels() == {"2988863485": CHOSEN}
    assert app._game_page._novel()["vn_id"] == "v900001" and app._game_page._btn_novel.cget("text") == "Change novel"
    app.refresh_data.assert_called_once_with()


def test_a_game_from_steam_has_no_such_button(app, tmp_path):
    assert on_page(app, tmp_path, is_non_steam=False)._btn_novel is None


# ------------------------------------------------------------ the page that adds a game asks by itself

SIMILAR = {**ROW, "id": "v900002", "title": "Sample no Uta 2", "alttitle": None}


def adding(app, tmp_path, name, *rows):
    asked = answers(app, *rows)
    game = tmp_path / name
    game.mkdir()
    (game / "game.exe").write_bytes(b"MZ")
    page = add_module.AddPage(app, game)
    return page, asked


def settled(app, page):
    pump(app, lambda: page._work is None and "look" not in page._jobs)


def said(page):
    return page.lbl_match.cget("text")


def names_of(page):
    return [item.name for item in page.items]


def test_a_title_that_is_not_in_the_stored_list_is_found_by_itself(app, tmp_path, monkeypatch):
    changes = []
    monkeypatch.setattr(add_module, "gate_steam_write", lambda _app, change, *_args, **_kw: changes.append(change))
    row = {**ROW, "title": "Sample: My Song!"}
    page, asked = adding(app, tmp_path, "sample my song", SIMILAR, row)
    assert said(page) == add_module._ASKING and page.focused().name == "add"  # nothing waits for the answer
    settled(app, page)
    assert asked == ["Sample My Song"] and "Found on VNDB" in said(page)
    assert page.title_now() == "Sample: My Song!" and add_module._CONFIRM not in names_of(page)
    assert page.answer() is None  # the user said nothing that has to be remembered
    page.add()
    assert changes[0]["novel"]["vn_id"] == "v900001"


def test_a_similar_novel_is_only_suggested(app, tmp_path):
    page, _asked = adding(app, tmp_path, "Sample Uta", SIMILAR, ROW)
    press(app, ACTION_DOWN)
    page._focus("items", names_of(page).index("Search VNDB"))
    settled(app, page)
    assert page.focused().name == "Search VNDB"  # it moved down, and the focus with it
    assert names_of(page)[1] == add_module._CONFIRM and "not sure" in said(page)
    assert {"Sample no Uta 2", "Is it this one? Sample Studio, 2003"} <= set(texts(page.list))
    assert not page.match["vndb_id"] and page.novel is None and page._found is None
    page.items[1].press()
    assert page.novel["vn_id"] == "v900002" and "Found on VNDB" in said(page)
    assert page.title_now() == "Sample no Uta 2" and add_module._CONFIRM not in names_of(page)


def test_two_novels_with_the_name_are_not_told_apart(app, tmp_path):
    page, _asked = adding(app, tmp_path, "Sample no Uta", ROW, {**ROW, "id": "v900003"})
    settled(app, page)
    assert not page.match["vndb_id"] and page._maybe.record["vn_id"] == "v900001"


def test_nothing_found_and_no_answer(app, tmp_path):
    page, _asked = adding(app, tmp_path, "Sample no Uta")
    settled(app, page)
    assert said(page) == add_module._NOTHING
    page.close()
    app.vndb_scanner.search_novels = lambda _text: None
    page = add_module.AddPage(app, tmp_path / "Sample no Uta")
    settled(app, page)
    assert "does not know this title" in said(page)


def test_a_typed_title_is_asked_for_and_stays(app, tmp_path):
    page, asked = adding(app, tmp_path, "Sample Uta", ROW)
    settled(app, page)
    page.entry_title.delete(0, "end")
    page.entry_title.insert(0, "sample no uta")
    page._typed()
    assert page._maybe is None and add_module._CONFIRM not in names_of(page)
    settled(app, page)
    assert asked == ["Sample Uta", "sample no uta"]
    assert page.title_now() == "sample no uta" and page._found == CHOSEN
    page.entry_title.insert("end", " 7")
    page._typed()
    assert page._found is None and not page.match["vndb_id"]


def test_an_answer_for_an_older_title_is_dropped(app, tmp_path):
    page, _asked = adding(app, tmp_path, "Sample no Uta", ROW)
    page.entry_title.insert("end", " 7")  # no key was let go yet
    settled(app, page)
    assert page._found is None and not page.match["vndb_id"]
