"""The library is there soon after the start: the slow parts are kept, prepared in a worker, or come afterwards."""

import json
from unittest.mock import MagicMock

import pytest

from furokuya import patch_titles
from furokuya.non_steam_manager import NonSteamManager
from furokuya.patch_titles import TitleIndex
from furokuya.vndb_scanner import VNDBScanner

NAMES = ["Sample VN", "Sample VN Vol. 2 Patch", "vn sample", "SampleVN", "Other Title 2 [English]", "Nothing like it"]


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
