"""One cover for a game with its add-ons, and one for the parts of a visual novel."""

import hashlib
import json
import struct
from unittest.mock import patch

import pytest
import vdf

from furokuya import steam_addons
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_NEXT_TAB, ACTION_SELECT, ACTION_UP
from furokuya.gui import hidden_games
from furokuya.gui.constants import SHOW_AGAIN
from furokuya.gui.patch_question import ask_lines, scan_note
from furokuya.ipc_service import FurokuyaService
from furokuya.novel_parts import find_novels, fold_addons, includes, part_name, shared_title
from furokuya.steam_addons import Addon, find_addons, starting_programs
from furokuya.steam_scanner import SteamScanner

from ._window import footer, make_game, open_window, show_library

GAME, SECOND, THIRD, OTHER = "900001", "900002", "900003", "900004"
APPS = {
    GAME: ("Game", "Sample VN - Season 1", ""),
    SECOND: ("DLC", "Sample VN - Season 2", GAME),
    THIRD: ("DLC", "Sample VN - Season 3", GAME),
    OTHER: ("Game", "Another VN", ""),
}


def _record(app_id, names):
    """The binary VDF of one app. ``names`` collects the keys when they are in a table."""

    def key(name):
        if names is None:
            return name.encode() + b"\0"
        if name not in names:
            names.append(name)
        return struct.pack("<I", names.index(name))

    kind, title, game = APPS[app_id]
    common = b"\1" + key("name") + title.encode() + b"\0" + b"\1" + key("type") + kind.encode() + b"\0"
    common += b"\7" + key("size") + bytes(8) + (b"\1" + key("parent") + game.encode() + b"\0" if game else b"")
    return b"\0" + key("appinfo") + b"\2" + key("appid") + struct.pack("<i", int(app_id)) + b"\0" + key("common") + common + b"\x08\x08\x08"


def _starts(names, *ways):
    """A game with these ways to start it: file, type, system and beta."""
    def key(name):
        if names is None:
            return name.encode() + b"\0"
        if name not in names:
            names.append(name)
        return struct.pack("<I", names.index(name))

    def text(name, value):
        return b"\1" + key(name) + value.encode() + b"\0" if value else b""

    launch = b""
    for number, (file, kind, system, beta) in enumerate(ways):
        more = b"\0" + key("config") + text("oslist", system) + text("betakey", beta) + b"\x08"
        launch += b"\0" + key(str(number)) + text("executable", file) + text("type", kind) + more + b"\x08"
    return b"\0" + key("appinfo") + b"\0" + key("config") + b"\0" + key("launch") + launch + b"\x08" * 4


WAYS = [
    ("tools\\config.exe", "config", "windows", ""), ("Second.exe", "option1", "windows", ""), ("bin\\Sample.exe", "default", "", ""),
    ("old.exe", "none", "windows", "beta"), ("sample.sh", "none", "linux", ""),
]


@pytest.mark.parametrize("magic", [0x07564427, 0x07564429, None])
def test_the_files_steam_starts_a_game_with(tmp_path, magic):
    def record(app_id, names):
        return _starts(names, *(WAYS if app_id == GAME else WAYS[:1]))

    _write_shards(tmp_path, record) if magic is None else _write_whole(tmp_path, magic, record)
    assert starting_programs(tmp_path, GAME, True) == ["Sample.exe", "Second.exe"]
    assert starting_programs(tmp_path, GAME, False) == ["sample.sh"]
    assert starting_programs(tmp_path, OTHER, True) == starting_programs(tmp_path, "900099", True) == []


def test_without_steams_list_it_is_not_known(tmp_path):
    assert starting_programs(tmp_path, GAME, True) == starting_programs(tmp_path, "3000000001", True) == []


def _write_whole(root, magic, record=_record):
    names = [] if magic == 0x07564429 else None
    body = b""
    for app_id in APPS:
        data = record(app_id, names)
        head = struct.pack("<IIQ20sI", 2, 0, 0, b"", 1)
        if magic != 0x07564427:
            head += hashlib.sha1(data).digest()
        body += struct.pack("<II", int(app_id), len(head) + len(data)) + head + data
    body += bytes(4)
    start = struct.pack("<II", magic, 1)
    if names is not None:
        start += struct.pack("<q", 16 + len(body))
        body += struct.pack("<I", len(names)) + b"".join(name.encode() + b"\0" for name in names)
    (root / "appcache").mkdir(parents=True, exist_ok=True)
    (root / "appcache" / "appinfo.vdf").write_bytes(start + body)


def _write_shards(root, record=_record):
    folder = root / "appcache" / "appinfo"
    folder.mkdir(parents=True)
    by_shard = {}
    for app_id in APPS:
        by_shard.setdefault(steam_addons._shard_of(int(app_id)), []).append(app_id)
    for shard, app_ids in by_shard.items():
        names, index, data = [], b"", b""
        for app_id in app_ids:
            data_of_app = record(app_id, names)
            kind, _title, game = APPS[app_id]
            rest = struct.pack("<IIQB20sII", 1, 0, 0, 0, b"", 32 if kind == "DLC" else 1, int(game or 0))
            rest += struct.pack("<BIiiiB", 0, 0, 0, 0, 0, 0) + b"\0"
            index += struct.pack("<4I", int(app_id), len(data), 20 + len(data_of_app), len(rest)) + rest
            data += hashlib.sha1(data_of_app).digest() + data_of_app
        table = b"".join(name.encode() + b"\0" for name in names)
        head = struct.pack("<9I", 0x0756442A, 1, shard, 256, len(app_ids), len(index), len(names), len(table), len(data))
        (folder / f"appinfo_{shard:02x}.vdf").write_bytes(head + bytes(8) + index + table + data)


@pytest.mark.parametrize("magic", [0x07564427, 0x07564428, 0x07564429, None])
def test_steam_says_what_is_an_addon_in_every_format(tmp_path, magic):
    _write_shards(tmp_path) if magic is None else _write_whole(tmp_path, magic)
    assert find_addons(tmp_path, {app_id: {} for app_id in (*APPS, "900099")}) == {
        SECOND: Addon(GAME, "Sample VN - Season 2"), THIRD: Addon(GAME, "Sample VN - Season 3"),
    }


@pytest.mark.parametrize("damage", [b"", b"\x29", b"\x29\x44\x56\x07\1\0\0\0" + b"\xff" * 30, b"unknown format"])
def test_a_damaged_file_leaves_the_games_apart(tmp_path, damage):
    (tmp_path / "appcache").mkdir()
    (tmp_path / "appcache" / "appinfo.vdf").write_bytes(damage)
    assert find_addons(tmp_path, {GAME: {}, SECOND: {}}) == {}


def test_the_manifest_of_the_game_also_names_its_addons(tmp_path):
    assert find_addons(tmp_path, {GAME: {"installed_addons": [SECOND]}, SECOND: {}}) == {SECOND: Addon(GAME, "")}


@pytest.mark.parametrize("names, title, parts", [
    (["Sample VN - Season 1", "Sample VN - Season 2"], "Sample VN", ["Season 1", "Season 2"]),
    (["Sample VN Ch.1 Lake", "Sample VN Ch.2 Hill"], "Sample VN", ["Ch.1 Lake", "Ch.2 Hill"]),
    (["SAMPLE;VN", "SAMPLE;VN ELITE"], "SAMPLE;VN", ["SAMPLE;VN", "ELITE"]),
    (["Sample VN: First (Part 1)", "Sample VN: Second"], "Sample VN", ["First (Part 1)", "Second"]),
    (["The Lake", "The Hill"], "", ["The Lake", "The Hill"]),
])
def test_what_names_share_and_what_each_adds(names, title, parts):
    assert shared_title(names) == title
    assert [part_name(name, title) for name in names] == parts


def test_addons_go_into_their_game():
    games = {
        GAME: {"name": "Sample VN - Season 1", "path": "/x", "installed_addons": [SECOND]},
        SECOND: {"name": "Sample VN", "path": ""}, THIRD: {"name": "Sample VN", "path": ""}, OTHER: {"name": "Another VN"},
    }
    fold_addons(games, {SECOND: Addon(GAME, "Sample VN - Season 2"), THIRD: Addon(GAME, "Sample VN - Season 3")})
    assert list(games) == [GAME, OTHER]
    assert games[GAME]["name"] == "Sample VN"
    assert games[GAME]["addons"] == ["Season 2"], "only what is installed is promised"
    assert includes(["Season 2", "Season 3"]) == "Includes Season 2 and Season 3."
    assert includes(["Season 2"]) == "Includes Season 2."


def test_an_addon_stays_when_its_game_is_not_listed_or_it_has_a_folder():
    alone = {SECOND: {"name": "Sample VN", "path": ""}}
    fold_addons(alone, {SECOND: Addon(GAME, "")})
    assert list(alone) == [SECOND]
    both = {GAME: {"name": "Sample VN: Deluxe"}, SECOND: {"name": "Sample VN: Extra", "path": "/y"}}
    fold_addons(both, {SECOND: Addon(GAME, "")})
    assert list(both) == [GAME, SECOND] and both[GAME]["name"] == "Sample VN: Deluxe"


def test_only_games_with_one_vndb_page_are_one_novel():
    def game(name, page, **more):
        return {"name": name, "vndb": {"vn_id": page, "vn_title": "Sample"}, **more}

    novels = find_novels({
        "3": game("Sample VN Ch.10", "v1"), "1": game("Sample VN Ch.1", "v1"), "2": game("Sample VN Ch.2", "v1"),
        "4": game("Sample VN Side Stories", "v2"), "5": {"name": "No page"}, "6": {"name": "No page either"},
        "7": game("Twice", "v3"), "8": game("Twice", "v3", is_non_steam=True),
    })
    assert set(novels) == {"1", "2", "3", "7", "8"}
    assert novels["1"].parts == (("1", "Ch.1"), ("2", "Ch.2"), ("3", "Ch.10"))
    assert dict(novels["7"].parts) == {"7": "Twice", "8": "Twice (not from Steam)"}


# ---------------------------------------------------------------- patches


@pytest.fixture
def steam(tmp_path, monkeypatch):
    """Season 1 installed with Season 2, and Season 3 in the library. The daemon's service on top."""
    root, patches = tmp_path / "Steam", tmp_path / "patches"
    game = root / "steamapps" / "common" / "Sample" / "game"
    game.mkdir(parents=True)
    (game / "scripts.rpa").write_text("original")
    (root / "steamapps" / f"appmanifest_{GAME}.acf").write_text(vdf.dumps({"AppState": {
        "appid": GAME, "name": "Sample VN - Season 1", "installdir": "Sample", "StateFlags": "4",
        "InstalledDepots": {"1": {"manifest": "5"}, "2": {"dlcappid": SECOND}},
    }}))
    config = root / "userdata" / "1" / "config"
    config.mkdir(parents=True)
    apps = {app_id: {} for app_id in (GAME, SECOND, THIRD)}
    (config / "localconfig.vdf").write_text(
        vdf.dumps({"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": apps}}}}})
    )
    _write_whole(root, 0x07564429)
    patches.mkdir()
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: root))
    manager = ConfigManager()
    manager.update_and_save({"mode": "local", "local_path": str(patches)})
    service = FurokuyaService(manager)
    monkeypatch.setattr(service, "_vn_info_for", lambda app_id: {"is_vn": True, "vn_id": "v1", "vn_title": "Sample VN"})

    def add_patch(name, **manifest):
        (patches / name).mkdir()
        (patches / name / "scripts.rpa").write_text(name)
        if manifest:
            step = {"type": "copy_file", "source": "scripts.rpa", "destination": "{game_dir}/game/"}
            (patches / name / "patch.json").write_text(json.dumps({"actions": [step], **manifest}))
        return str(patches / name)

    service.add_patch, service.script = add_patch, game / "scripts.rpa"
    return service


def test_the_daemon_lists_one_game_for_all_seasons(steam):
    (entry,) = steam.scan_games().values()
    assert (entry["app_id"], entry["name"], entry["addons"]) == (GAME, "Sample VN", ["Season 2"])


@pytest.mark.parametrize("manifest", [{}, {"steam_app_id": SECOND}])
def test_a_patch_for_a_season_goes_into_the_game_that_holds_it(steam, manifest):
    steam.add_patch("Sample VN Season 2", **manifest)
    assert steam.scan_games()[GAME]["has_local_patch"]
    assert steam.repo.available_patches[GAME]["steam_app_id"] == GAME
    assert steam.apply_patch(GAME, backup="none")["success"]
    assert steam.script.read_text() == "Sample VN Season 2"


def test_with_a_patch_for_two_seasons_the_user_chooses_and_can_change_it(steam):
    second, third = steam.add_patch("Sample VN Season 2"), steam.add_patch("Sample VN Season 3")
    entry = steam.scan_games()[GAME]
    assert not entry["has_local_patch"]
    assert [question["answer"] for question in entry["patch_questions"]] == [None, None]
    assert "one of 2 patches" in ask_lines(entry["patch_questions"][0])[0]

    for chosen, other in ((third, second), (second, third)):
        assert steam.repo.choose_patch_game(chosen, GAME)
        for _again in range(2):
            assert steam.repo.available_patches[GAME]["patch_source_dir"] == chosen
            assert {q["patch"]: q["answer"] for q in steam.repo.questions} == {chosen: GAME, other: ""}
            assert scan_note(steam.repo) == ""
            steam.scan_games()


def test_a_patch_json_for_the_game_settles_it(steam):
    steam.add_patch("Sample VN Season 2")
    named = steam.add_patch("Sample VN Season 3", steam_app_id=GAME)
    steam.scan_games()
    assert steam.repo.available_patches[GAME]["patch_source_dir"] == named
    assert steam.repo.questions == []


# ---------------------------------------------------------------- the window


@pytest.fixture
def library(tmp_path):
    """Three chapters of one novel, the second with a patch, and another game."""
    with open_window() as app:
        games = {}
        for app_id, name, word, page in (
            ("1", "Sample VN Ch.1 Lake", "Patched", "v1"), ("2", "Sample VN Ch.2 Hill", "Ready", "v1"),
            ("3", "Sample VN Ch.3 Town", "Missing", "v1"), ("4", "Zebra VN", "Clean", "v2"),
        ):
            info = {"vn_id": page, "vn_title": "Sample VN"}
            games[app_id] = {**make_game(tmp_path, app_id, name, word, vn_info=info), "vndb": info}
        app.geometry("1280x800")
        show_library(app, games)
        yield app


def _cards(app):
    return [str(entry["app_id"]) for entry in app._card_entries]


def test_the_parts_share_a_cover_that_opens_the_one_with_something_to_do(library):
    assert _cards(library) == ["2", "4"]
    assert library._filter_counts == {"all": 2, "ready": 1, "patched": 1, "missing": 1, "backup": 0, "hidden": 0}
    library._focus_card_of("3")
    scene = library._scene()
    assert (scene.app_id, scene.title, scene.facts) == ("2", "Sample VN", "Ch.2 Hill. One of 3 games.")
    library._select_filter("patched")
    assert _cards(library) == ["1"]
    library.filter_var.set("all")
    library.search_var.set("town")
    library._apply_filters_and_render()
    assert _cards(library) == ["3"]


def test_the_page_leads_to_every_part_and_the_cover_follows(library):
    page = library.open_game_detail("2", library._all_supported_games["2"])
    library.update()
    assert [button.cget("text") for button in page._parts_shown] == ["Ch.1 Lake", "Ch.2 Hill", "Ch.3 Town"]
    assert page._action_buttons[page._focused_btn_idx]._action_name == "Apply patch"

    library._handle_controller_action(ACTION_NEXT_TAB)
    page = library._game_page
    assert page.app_id == "3"
    library._handle_controller_action(ACTION_NEXT_TAB)
    assert library._game_page.app_id == "1", "around the end"

    page = library._game_page
    page._handle_controller_input(ACTION_UP)
    assert page._action_buttons[page._focused_btn_idx] in page._parts_shown
    page.focus_on("part 3")
    page._handle_controller_input(ACTION_SELECT)
    page = library._game_page
    assert page.app_id == "3"
    assert page._action_buttons[page._focused_btn_idx]._action_name == "part 3", "a second press starts nothing"

    library._close_game_page()
    library.update()
    assert _cards(library) == ["3", "4"]
    assert library._focused_card_app_id() == "3"


def test_the_choice_stays_away_while_the_page_asks(library):
    page = library.open_game_detail("1", library._all_supported_games["1"])
    page._reapply()
    library.update()
    page.next_part(1)
    assert library._game_page is page
    page._close_confirm()


def test_many_parts_show_the_ones_around_this(library, tmp_path):
    info = {"vn_id": "v1", "vn_title": "Sample VN"}
    games = {
        str(n): {**make_game(tmp_path, str(n), f"Sample VN Ch.{n}", "Clean", vn_info=info), "vndb": info} for n in range(1, 13)
    }
    show_library(library, games)
    library.open_game_detail("7", games["7"])
    library.update()
    page = library._game_page
    names = [button.cget("text") for button in page._parts_shown]
    assert "Ch.7" in names and 1 < len(names) < 12
    right = page._parts_shown[-1]
    assert right.winfo_x() + right.winfo_width() <= page.winfo_width()


def test_the_list_says_how_many_games_a_row_stands_for(library):
    from ._window import texts

    library._select_view("List")
    with patch.object(library, "_attach_mouse_wheel"):
        library.update()
    shown = [text for entry in library._card_entries for text in texts(entry["card"])]
    assert "Sample VN (3 games)" in shown and "Zebra VN" in shown


def test_the_window_lists_one_game_for_all_seasons(steam, tmp_path):
    with open_window() as app:
        with patch.object(app.service, "_vn_info_for", steam._vn_info_for):
            supported = app._build_supported_games(SteamScanner.get_owned_games())
        assert list(supported) == [GAME]
        assert supported[GAME]["name"] == "Sample VN"
        assert "season 2" in supported[GAME]["status_info"]["search_haystack"]
        show_library(app, supported)
        assert app._scene().facts == "Includes Season 2."


def test_a_cover_is_hidden_and_comes_back_with_all_its_games(library):
    library.open_game_detail("2", library._all_supported_games["2"])
    hidden_games.hide(library, "2", library._all_supported_games["2"])
    assert _cards(library) == ["4"] and "Sample VN is hidden." in footer(library)
    assert library._filter_counts["all"] == 1 and library._filter_counts["hidden"] == 1
    library._select_filter("hidden")
    assert _cards(library) == ["2"]
    page = library.open_game_detail("2", library._all_supported_games["2"])
    library.update()
    assert [row[0]._action_name for row in page._focus_rows()][:1] == [SHOW_AGAIN] and len(page._parts_shown) == 3
    assert page._action_buttons[page._focused_btn_idx]._action_name == "Apply patch"
    hidden_games.show_again(library, "2", library._all_supported_games["2"])
    assert library.config_manager.hidden_games() == {} and _cards(library) == ["2", "4"]


def test_a_game_bought_later_does_not_bring_the_hidden_ones_back(library):
    for app_id in ("1", "2"):
        library.config_manager.note_hidden_game(app_id, "Sample VN")
    library._apply_filters_and_render()
    assert _cards(library) == ["3", "4"] and library.novel_of("3") is None
    assert library._filter_counts["all"] == 2 and library._filter_counts["hidden"] == 1


def test_separate_libraries_count_covers(library):
    for app_id, game in library._all_supported_games.items():
        game["vndb"]["original_language"] = "en" if app_id == "4" else "ja"
    library.config_manager.update_and_save({"libraries": "separate"})
    library._apply_filters_and_render()
    assert _cards(library) == ["2"]
    assert [button.cget("text") for button in library.library_tabs.buttons[:2]] == ["Japanese 1", "Western 1"]
    library.config_manager.update_and_save({"libraries": "only_western"})
    library._apply_filters_and_render()
    assert _cards(library) == ["4"] and "1 other is left out." in footer(library)
