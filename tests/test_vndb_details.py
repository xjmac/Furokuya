"""Developer, release, length and synopsis come from VNDB and are kept."""

import json
import time
from unittest.mock import MagicMock

import pytest
import requests

from tests._games import APP_ID
from furokuya.ipc_service import FurokuyaService
from furokuya.vndb_details import plain_text, read_details, usual_engine
from furokuya.vndb_scanner import VNDBScanner

DAY = 86400
NOVEL = {
    "id": "v1", "developers": [{"id": "p1", "name": "Sample Studio"}, {"id": "p2", "name": "Second Studio"}],
    "released": "2020-01-31", "length": 3, "length_minutes": 750, "description": "A town. [spoiler]It burns.[/spoiler]",
}
DETAILS = {
    "developer": "Sample Studio, Second Studio", "released": "2020-01-31", "length_str": "About 12 hours",
    "description": "A town.",
}


@pytest.fixture(autouse=True)
def vndb_details():
    """The real ones, unlike in the other tests."""


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr("furokuya.vndb_scanner.time.sleep", lambda _seconds: None)


def record(vn_id="v1", age=0.0, **values):
    return {"is_vn": True, "vn_id": vn_id, "vn_title": "Sample VN", "has_18plus_en_patch": True, "patch_releases": [],
            "cached_at": time.time() - age, **values}


def answers(scanner, novel=NOVEL, **options):
    """VNDB answers with this novel (None: it has none with that id)."""
    response = MagicMock(status_code=200)
    response.json.return_value = {"results": [novel] if novel else [], "more": False}
    scanner._session = MagicMock()
    scanner._session.post = MagicMock(return_value=response, **options)
    return scanner._session.post


@pytest.fixture
def make(tmp_path):
    def _make(cache=None, bundled=None):
        (tmp_path / "bundled.json").write_text(json.dumps(bundled or {}))
        if cache is not None:
            (tmp_path / "cache.json").write_text(json.dumps({"_schema_version": VNDBScanner.SCHEMA_VERSION, **cache}))
        scanner = VNDBScanner(tmp_path / "cache.json", tmp_path / "bundled.json")
        answers(scanner)
        return scanner
    return _make


def without_time(details):
    return {key: value for key, value in details.items() if key not in ("details_at", "usual_engine")}


# ------------------------------------------------------------ VNDB's markup


@pytest.mark.parametrize("markup, text", [
    ("[b]Bold[/b], [i]slanted[/i], [u]u[/u] and [s]s[/s]", "Bold, slanted, u and s"),
    ("See [url=https://example.com/a]this page[/url].", "See this page."),
    ("Before [spoiler]the end[/spoiler] after", "Before after"),
    ("[SPOILER]a[Spoiler]b[/spoiler]c[/SPOILER]d", "d"),
    ("Open [spoiler]to the end", "Open"),
    ("[spoiler][url=/v2]x[/url][raw][/spoiler][/raw]y[/spoiler]z", "z"),
    ("[raw][b]kept[/b][/raw] [code][spoiler]too[/code]", "[b]kept[/b] [spoiler]too"),
    ("[Sample] [url] [b=1] a[1]", "[Sample] [url] [b=1] a[1]"),
    ("stray [/spoiler]end[/b]", "stray end"),
    ("One.  \r\n\r\n\r\n\r\n  Two.", "One.\n\nTwo."),
    ("[quote]Said[/quote]", "Said"),
    ("", ""),
])
def test_plain_text(markup, text):
    assert plain_text(markup) == text


@pytest.mark.parametrize("novel, expected", [
    (NOVEL, DETAILS),
    ({}, {}),
    ({"developers": [], "released": "TBA", "length": None, "length_minutes": None, "description": None}, {}),
    ({"developers": [{"name": 7}, None, {"name": " "}], "released": 2020, "length": "x", "length_minutes": True, "description": 5}, {}),
    ({"released": "2020", "length": 2}, {"released": "2020", "length_str": "Short (2 to 10 hours)"}),
    ({"length_minutes": 40}, {"length_str": "About 40 minutes"}),
    ({"length_minutes": 65}, {"length_str": "About 1 hour"}),
    ({"length": 9}, {}),
])
def test_only_what_vndb_knows_is_there(novel, expected):
    assert read_details(novel) == expected


# ------------------------------------------------------------ asking and storing


def test_the_answer_is_stored_in_the_records_of_that_novel(make):
    scanner = make({APP_ID: record(), "900002": record("v2")}, {"900003": record()})
    assert without_time(scanner.load_details("v1")) == DETAILS
    asked, about_releases = scanner._session.post.call_args_list
    assert about_releases.args == ("https://api.vndb.org/kana/release",)
    assert about_releases.kwargs["json"]["filters"][1] == ["vn", "=", ["id", "=", "v1"]]
    assert asked.args == ("https://api.vndb.org/kana/vn",) and asked.kwargs["json"]["filters"] == ["id", "=", "v1"]
    assert asked.kwargs["timeout"] and "Sample" not in json.dumps(asked.kwargs["json"])

    again = make()  # from the disk
    for app_id in (APP_ID, "900003"):
        assert {**again.cache[app_id], **DETAILS} == again.cache[app_id]
        assert again.cache[app_id]["vn_title"] == "Sample VN"
    assert "developer" not in again.cache["900002"]
    assert without_time(again.load_details("v1")) == DETAILS
    again._session.post.assert_not_called()


@pytest.mark.parametrize("age, asks", [(6 * DAY, False), (8 * DAY, True), (-DAY, True)])
def test_old_details_are_asked_for_again(make, age, asks):
    scanner = make({APP_ID: record(developer="Old", length_str="Old", usual_engine="", details_at=time.time() - age)})
    answers(scanner, {**NOVEL, "length": None, "length_minutes": None})
    assert scanner.details_outdated("v1") is asks
    details = scanner.load_details("v1")
    assert scanner._session.post.called is asks
    assert details["developer"] == (DETAILS["developer"] if asks else "Old")
    assert ("length_str" in scanner.cache[APP_ID]) is not asks  # what VNDB no longer says goes


def test_a_novel_without_an_answer_is_not_asked_about_every_time(make):
    scanner = make({APP_ID: record()})
    post = answers(scanner, None)
    assert without_time(scanner.load_details("v1")) == {} and without_time(scanner.load_details("v1")) == {}
    assert post.call_count == 1


@pytest.mark.parametrize("engines, usual", [
    (["KiriKiri", None, "KiriKiri"], "KiriKiri"), (["KiriKiri", "Unity"], ""), ([None], ""), ([5, " "], ""), ([], ""),
])
def test_the_engine_all_releases_share(engines, usual):
    assert usual_engine([{"engine": engine} for engine in engines]) == usual


@pytest.mark.parametrize("before, kept", [({}, None), ({"usual_engine": "KiriKiri"}, "KiriKiri")])
def test_without_an_answer_about_the_releases_the_page_asks_again(make, before, kept):
    scanner = make({APP_ID: record(developer="Old", details_at=time.time() - 9 * DAY, **before)})
    good = MagicMock(status_code=200, **{"json.return_value": {"results": [NOVEL]}})
    scanner._session.post.side_effect = [good, requests.exceptions.ConnectionError("unreachable")]
    assert scanner.load_details("v1")["developer"] == DETAILS["developer"]
    assert scanner.stored_details("v1").get("usual_engine") == kept
    assert scanner.details_outdated("v1") is (kept is None)


def test_details_of_an_older_version_are_asked_for_again(make):
    assert make({APP_ID: record(developer="Old", details_at=time.time())}).details_outdated("v1")


@pytest.mark.parametrize("vn_id", ["", "1", "v1 or 1", "r5", "v"])
def test_only_the_id_of_a_novel_is_asked_for(make, vn_id):
    scanner = make({APP_ID: record(vn_id)})
    assert scanner.load_details(vn_id) is None
    scanner._session.post.assert_not_called()


def test_offline_keeps_what_is_there_and_is_remembered(make):
    scanner = make({APP_ID: record(developer="Old", details_at=time.time() - 9 * DAY)})
    post = answers(scanner, side_effect=requests.exceptions.ConnectionError("unreachable"))
    assert scanner.load_details("v1") is None and scanner.is_offline()
    assert scanner.load_details("v1") is None and post.call_count == 1
    assert scanner.stored_details("v1")["developer"] == "Old"


@pytest.mark.parametrize("answer", [None, [], {}, {"results": None}, {"results": "x"}])
def test_a_strange_answer_changes_nothing(make, answer):
    scanner = make({APP_ID: record()})
    scanner._session.post.return_value.json.return_value = answer
    assert scanner.load_details("v1") is None and "details_at" not in scanner.cache[APP_ID]


def test_a_game_vndb_does_not_know_any_more_is_not_brought_back(make):
    scanner = make({APP_ID: {"is_vn": False, "cached_at": time.time()}}, {APP_ID: record()})
    scanner.load_details("v1")
    assert scanner.cache[APP_ID]["is_vn"] is False


# ------------------------------------------------------------ they last


def row(vn_id="v1"):
    return {"steam_appid": APP_ID, "steam_rel_id": "r1", "steam_rel_title": "Sample VN", "vn_id": vn_id,
            "vn_title": "New title", "c_rating": 750, "c_votecount": 100}


@pytest.mark.parametrize("vn_id, stays", [("v1", True), ("v2", False)])
def test_a_new_record_keeps_the_details_of_the_same_novel(make, vn_id, stays):
    scanner = make({APP_ID: record()})
    scanner.load_details("v1")
    scanner._session.get.return_value.json.return_value = {"rows": [row(vn_id)]}
    assert scanner.sync_vndb_snapshot(force=True)
    new = scanner.cache[APP_ID]
    assert new["vn_title"] == "New title" and new["vn_id"] == vn_id
    assert ({**new, **DETAILS} == new) is stays and ("details_at" in new) is stays


@pytest.mark.parametrize("other_age", [0.0, -5.0, 5.0], ids=["same", "newer", "older"])
def test_a_save_of_another_process_keeps_the_details(make, other_age):
    ours = make({APP_ID: record(age=100)})
    other = make()
    other.cache[APP_ID] = {**other.cache[APP_ID], "cached_at": other.cache[APP_ID]["cached_at"] - other_age, "rating": 3.0}
    ours.load_details("v1")
    assert other._save_cache()
    assert {**make().cache[APP_ID], **DETAILS} == make().cache[APP_ID]


def test_another_process_that_knows_another_novel_does_not_get_them(make):
    ours = make({APP_ID: record(age=100)})
    other = make()
    other.cache[APP_ID] = record("v2")
    ours.load_details("v1")
    assert other._save_cache()
    assert make().cache[APP_ID]["vn_id"] == "v2" and "developer" not in make().cache[APP_ID]


def test_stored_details_of_the_wrong_kind_are_left_out(make):
    scanner = make({APP_ID: record(developer=5, released=[], description={}, length_str=1, details_at="x")})
    assert scanner.stored_details("v1") == {} and scanner.details_outdated("v1")


# ------------------------------------------------------------ the daemon


def test_scan_games_has_them_and_asks_nothing(monkeypatch):
    game = {"name": "Sample VN", "path": "", "is_installed": False}
    service = FurokuyaService()
    service.steam_scanner = MagicMock()
    service.steam_scanner.get_installed_games.return_value = {APP_ID: game}
    service.steam_scanner.get_owned_games.return_value = {}
    service.vndb_scanner.bundled_db = {}
    service.vndb_scanner.cache[APP_ID] = record()
    service.vndb_scanner.cache["_last_snapshot_sync"] = time.time()
    monkeypatch.setattr(VNDBScanner, "load_details", lambda *_a: pytest.fail("asked"))
    found = service.scan_games()[APP_ID]
    assert found["developer"] is None and found["released"] is None
    service.vndb_scanner.cache[APP_ID].update(DETAILS)
    found = service.scan_games()[APP_ID]
    assert (found["developer"], found["released"]) == (DETAILS["developer"], DETAILS["released"])
