"""The library is there soon after the start: the slow parts are kept, prepared in a worker, or come afterwards."""

import json
import threading
from unittest.mock import MagicMock

import pytest
from PIL import Image

from furokuya import patch_titles
from furokuya.cover_art_manager import CoverArtManager
from furokuya.gui import games_tab
from furokuya.non_steam_manager import NonSteamManager
from furokuya.patch_titles import TitleIndex
from furokuya.vndb_scanner import VNDBScanner
from tests._window import APP_ID, footer, make_game, open_window, pump

NAMES = ["Sample VN", "Sample VN Vol. 2 Patch", "vn sample", "SampleVN", "Other Title 2 [English]", "Nothing like it"]


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        yield window


@pytest.fixture
def titles(tmp_path, monkeypatch):
    """Matches names against a database file, as another start of Furokuya would."""
    monkeypatch.setattr(patch_titles, "_WORTH_KEEPING", 0)
    monkeypatch.setattr(patch_titles, "_titles_file", lambda: tmp_path / "titles.json")
    database = tmp_path / "db.json"

    def match(entries=None):
        if entries is not None:
            database.write_text(json.dumps(entries))
        monkeypatch.setattr(patch_titles._Database, "_loaded", {})
        index = TitleIndex({}, {}, database)
        index.load_database()
        return [index.match(name) for name in NAMES]

    match.kept = tmp_path / "titles.json"
    return match


ENTRIES = {
    "900001": {"vn_title": "Sample VN", "patch_releases": [{"title": "Sample VN Restoration Patch"}], "has_18plus_en_patch": True},
    "900002": {"vn_title": "Sample VN", "steam_title": "Sample VN Vol. 2"},
    "900003": {"vn_title": "Other Title II"},
}


def test_the_titles_are_worked_out_once_and_mean_the_same_afterwards(titles, monkeypatch):
    first = titles(ENTRIES)
    assert any(match.app_id for match in first)
    monkeypatch.setattr(patch_titles._Database, "_read", MagicMock(side_effect=AssertionError("worked out again")))
    assert titles() == first


def test_stored_titles_of_another_database_or_a_damaged_file_do_not_count(titles):
    first = titles(ENTRIES)
    renamed = {**ENTRIES, "900004": {"vn_title": "Nothing like it"}}
    assert titles(renamed)[-1].app_id == "900004"
    for damaged in ("{", "[]", "{}", json.dumps({**json.loads(titles.kept.read_text()), "titles": {}})):
        titles.kept.write_text(damaged)
        assert titles()[-1].app_id == "900004"
    assert titles(ENTRIES) == first


def test_the_titles_for_added_games_are_kept_until_another_novel_is_known(tmp_path):
    scanner = VNDBScanner(tmp_path / "cache.json")
    scanner.bundled_db = {"900001": {"is_vn": True, "vn_title": "Sample VN", "vn_id": "v900001"}}
    manager = NonSteamManager(tmp_path, scanner, MagicMock())
    assert manager.match_vn_metadata("Sample VN")["vndb_id"] == "v900001"
    index = manager._title_index
    scanner.cache["900005"] = {"is_vn": False}
    manager.match_vn_metadata("Sample VN")
    assert manager._title_index is index
    scanner.cache["900005"] = {"is_vn": True, "vn_title": "Other VN", "vn_id": "v900005"}
    assert manager.match_vn_metadata("Other VN")["vndb_id"] == "v900005"


def test_prepared_covers_are_the_ones_the_window_shows(tmp_path):
    manager = CoverArtManager(cache_dir=tmp_path)
    Image.new("RGB", (600, 900), "#336699").save(manager.get_cached_path("900001"))
    manager.get_cached_path("900002").write_bytes(b"no picture")
    manager.prepare_covers([("900001", "Missing"), ("900002", ""), ("900003", "Ready")], (152, 204))
    ready = len(manager._image_cache) + len(manager._fallback_cache)
    shown = manager.get_cover_image("900001", size=(152, 204), badge="Checking")  # neither word is drawn
    manager.get_cover_image("900003", size=(152, 204), badge="Ready")
    assert ready == len(manager._image_cache) + len(manager._fallback_cache) == 3
    assert shown.cget("light_image").size == (152, 204)


def _scan(app, tmp_path, ask):
    game = make_game(tmp_path)
    app.steam_scanner.get_installed_games.return_value = {APP_ID: {key: game[key] for key in ("name", "path", "is_installed")}}
    app.vndb_scanner.cache = {APP_ID: {"is_vn": True, "vn_title": "Sample VN", "vn_id": "v900001"}}
    app.vndb_scanner.sync_vndb_snapshot = ask
    app.refresh_data()


def test_the_scan_is_shown_before_vndb_answers(app, tmp_path):
    answer = threading.Event()
    app._rescan_pending = True  # game actions wait for the scan

    def _ask(**_options):
        assert answer.wait(30)
        app.vndb_scanner.cache[APP_ID] = {"is_vn": True, "vn_title": "Sample VN", "vn_id": "v900001", "rating": 8.5}
        return True

    _scan(app, tmp_path, _ask)
    pump(app, lambda: not app._rescan_pending)
    assert list(app._all_supported_games) == [APP_ID] and app._scan_running
    app.lbl_status.configure(text="Something the user did")
    answer.set()
    pump(app, lambda: not app._scan_running)
    assert app._all_supported_games[APP_ID]["status_info"]["rating"] == 8.5
    assert footer(app) == "Something the user did"


def test_nothing_is_drawn_again_when_vndb_has_no_news(app, tmp_path):
    app._show_vndb_news = MagicMock()
    _scan(app, tmp_path, MagicMock(return_value=False))
    pump(app, lambda: not app._scan_running)
    assert list(app._all_supported_games) == [APP_ID]
    app._show_vndb_news.assert_not_called()


@pytest.mark.parametrize("view", ["Posters", "List"])
def test_a_slow_computer_shows_a_screenful_at_once_and_keeps_the_place_after_a_scan(app, tmp_path, monkeypatch, view):
    monkeypatch.setattr(games_tab, "_BATCH_S", -1)
    games = {str(n): make_game(tmp_path, str(n), f"Sample VN {n:02}") for n in range(1, 31)}
    app.view_var.set(view)
    app._populate_game_list(games)
    assert len(app._card_entries) == games_tab._FIRST_BATCH
    pump(app, lambda: app._active_render_job is None)
    assert len(app._card_entries) == 30

    app._populate_game_list({app_id: dict(game) for app_id, game in games.items()})
    assert len(app._card_entries) == 30 and app._active_render_job is None, "the cards were all there already"
