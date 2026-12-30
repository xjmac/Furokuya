"""What Furokuya keeps of VNDB's answers: damaged ones do no harm, records are renewed, and no game is lost."""

import itertools
import json
import time
from unittest.mock import MagicMock, patch

import pytest

from furokuya import FurokuyaApp
from furokuya.patch_titles import TitleIndex
from furokuya.vndb_scanner import VNDBScanner

APP_ID = "900001"
DAY = 86400


def _row(app_id=APP_ID, **values):
    return {
        "steam_appid": app_id, "steam_rel_id": "r1", "steam_rel_title": "Sample VN - Steam Edition", "steam_minage": None,
        "steam_uncensored": None, "steam_released": 20200101, "vn_id": "v1", "vn_title": "Sample VN", "c_rating": 750,
        "c_votecount": 100, "patch_release_id": None, "patch_title": None, "minage": None, "patch_released": None, **values,
    }


def _patched(number=9, **values):
    return _row(**{"patch_release_id": f"r{number}", "patch_title": "Sample VN 18+ Patch", "minage": 18,
                   "patch_released": 20200301, **values})


@pytest.fixture
def make(tmp_path):
    def _make(cache=None, bundled=None):
        (tmp_path / "bundled.json").write_text(json.dumps(bundled or {}))
        if cache is not None:
            data = {"_schema_version": VNDBScanner.SCHEMA_VERSION, **cache}
            (tmp_path / "cache.json").write_text(json.dumps(data))
        return VNDBScanner(tmp_path / "cache.json", tmp_path / "bundled.json", MagicMock())
    return _make


def _sync(scanner, answer, **options):
    scanner._session.get.return_value.json = lambda: {"rows": answer}
    return scanner.sync_vndb_snapshot(**options)


def _vn(age=0.0, **values):
    return {"is_vn": True, "vn_id": "v1", "vn_title": "Old title", "steam_title": "Sample VN", "rating": 5.0, "votecount": 1,
            "has_18plus_en_patch": True, "patch_releases": [{"id": "r5", "title": "Withdrawn patch"}],
            "cached_at": time.time() - age, **values}


# ------------------------------------------------------------ answers that cannot be right


@pytest.mark.parametrize(
    "answer", [[], {}, None, "error", {"error": "busy"}, [None, 7, "x"], [{"steam_appid": APP_ID}], [{"steam_appid": "x"}]],
    ids=str,
)
def test_an_empty_or_strange_snapshot_is_no_success(make, answer):
    scanner = make({APP_ID: _vn()})
    before = json.dumps(scanner.cache[APP_ID])
    assert _sync(scanner, answer) is False
    assert json.dumps(scanner.cache[APP_ID]) == before
    assert _sync(scanner, [_row()]) is True  # the next scan tries again


@pytest.mark.parametrize(
    "bad", [None, 7, {}, _row("900002", vn_id=None), _row("900002", c_rating="high"), _row("900002", steam_released="2020")],
    ids=str,
)
def test_one_bad_entry_does_not_stop_the_others(make, bad):
    scanner = make()
    assert _sync(scanner, [bad, _patched()]) is True
    assert scanner.cache[APP_ID]["has_18plus_en_patch"] is True and "900002" not in scanner.cache


def test_a_game_with_a_bad_entry_keeps_its_record(make):
    """The bad one may have been its patch."""
    scanner = make({APP_ID: _vn()})
    assert _sync(scanner, [_row(), _patched(patch_title=7)]) is True
    assert [patch["id"] for patch in scanner.cache[APP_ID]["patch_releases"]] == ["r5"]


# The id: each worker of ``pytest -n`` has to make the same names.
@pytest.mark.parametrize(
    "stamp", ["yesterday", None, [], True, float("inf"), pytest.param(time.time() + 9 * DAY, id="in nine days")]
)
def test_a_strange_time_of_the_last_sync_does_not_stop_syncing(make, stamp):
    scanner = make({"_last_snapshot_sync": stamp})
    assert _sync(scanner, [_row()]) is True
    assert _sync(scanner, [_row()]) is False  # done a moment ago


@pytest.mark.parametrize(
    "value", [{"patch_releases": None}, {"patch_releases": 5}, {"patch_releases": ["x", {"id": "r5"}]}, {"rating": "high"},
              {"vn_title": 7}, {"votecount": []}],
    ids=str,
)
@pytest.mark.parametrize("place", ["cache", "bundled"])
def test_stored_values_of_the_wrong_kind_are_left_out(make, value, place):
    scanner = make(**{place: {APP_ID: _vn(**value), "900002": "damaged"}})
    record = scanner.get_cached_vns()[APP_ID]
    assert all(isinstance(patch, dict) for patch in record["patch_releases"])
    assert isinstance(record.get("rating", 1.0), float) and isinstance(record.get("vn_title", ""), str)
    assert "900002" not in scanner.cache and "900002" not in scanner.bundled_db


# ------------------------------------------------------------ records are renewed


def test_a_snapshot_renews_the_whole_record(make):
    scanner = make({APP_ID: _vn(age=3 * DAY)})
    assert _sync(scanner, [_patched(9), _patched(10, patch_title="Sample VN Restoration")])
    record = scanner.cache[APP_ID]
    assert (record["vn_title"], record["rating"], record["votecount"]) == ("Sample VN", 7.5, 100)
    assert [patch["id"] for patch in record["patch_releases"]] == ["r9", "r10"]
    assert time.time() - record["cached_at"] < 60


def test_a_withdrawn_patch_goes(make):
    scanner = make({APP_ID: _vn()})
    assert _sync(scanner, [_row()])
    assert scanner.cache[APP_ID]["has_18plus_en_patch"] is False and scanner.cache[APP_ID]["patch_releases"] == []


def test_a_game_that_a_snapshot_does_not_list_stays(make):
    scanner = make({APP_ID: _vn(), "900002": _vn()})
    assert _sync(scanner, [_row()])
    assert scanner.cache["900002"]["vn_title"] == "Old title"


@pytest.mark.parametrize("place", ["cache", "bundled"])
def test_the_steam_title_is_kept(make, place):
    scanner = make(**{place: {APP_ID: _vn()}})
    assert _sync(scanner, [_row(steam_rel_title=None)])
    assert scanner.cache[APP_ID]["steam_title"] == "Sample VN"


def test_the_order_of_the_rows_makes_no_difference(make):
    """One Steam app with an all-ages and an 18+ release, and two novels."""
    rows = [
        _patched(steam_rel_id="r1"),
        _row(steam_rel_id="r2", steam_minage=18, steam_rel_title="Sample VN Bundle", steam_released=20210101),
        _row(steam_rel_id="r3", vn_id="v2", vn_title="Sample VN Two", c_votecount=900),
    ]
    records = []
    for order in itertools.permutations(rows):
        scanner = make()
        assert _sync(scanner, list(order))
        records.append({**scanner.cache[APP_ID], "cached_at": 0})
        (scanner.cache_file).unlink()
    assert all(record == records[0] for record in records)
    assert records[0]["is_natively_18"] is True and records[0]["has_18plus_en_patch"] is True
    assert records[0]["vn_id"] == "v2" and records[0]["steam_title"] == "Sample VN"


@pytest.mark.parametrize("marks, addon", [([True], True), ([True, False], False), ([None], False)])
def test_an_app_that_is_only_a_patch_is_an_addon(make, marks, addon):
    """A free 18+ DLC has a Steam id of its own. A game that a patch release links to as well stays a game."""
    scanner = make()
    assert _sync(scanner, [_row(steam_rel_id=f"r{number}", steam_patch=mark) for number, mark in enumerate(marks)])
    assert scanner.cache[APP_ID]["is_addon"] is addon


def test_a_bundle_stays_with_the_novel_it_was_shown_as(make):
    scanner = make({APP_ID: _vn()})
    assert _sync(scanner, [_row(vn_id="v2", vn_title="Sample VN Two", c_votecount=900), _row()])
    assert scanner.cache[APP_ID]["vn_id"] == "v1"


@pytest.mark.parametrize(
    "values, fits",
    [
        ({}, True),
        ({"patch_released": 20190101, "patch_title": "Sample VN Patch"}, False),
        ({"patch_released": 20190101, "patch_title": "Sample VN Steam Patch"}, True),
        ({"steam_rel_title": "Sample VN Vol. 1", "patch_title": "Sample VN Vol. 2 - 18+ Patch"}, False),
        ({"steam_rel_title": "Sample VN Vol. 2", "patch_title": "Sample VN Vol. 2 - 18+ Patch"}, True),
        ({"steam_rel_title": "Sample VN Vol. 1", "patch_title": "Sample VN Vol. 1 & 2 - 18+ Patch"}, True),
        ({"steam_minage": 18}, False),
        ({"steam_uncensored": True}, False),
    ],
    ids=str,
)
def test_only_a_patch_for_this_release_counts(make, values, fits):
    """The same rules for a snapshot and for a question about one game."""
    row = _patched(**values)
    scanner = make()
    assert _sync(scanner, [row])
    assert scanner.cache[APP_ID]["has_18plus_en_patch"] is fits

    asked = make()
    asked.cache.clear()
    day = lambda number: f"{number // 10000}-{number // 100 % 100:02}-{number % 100:02}"  # noqa: E731
    release = {
        "title": row["steam_rel_title"], "minage": row["steam_minage"], "uncensored": row["steam_uncensored"],
        "released": day(row["steam_released"]), "extlinks": [{"name": "steam", "id": int(APP_ID)}],
        "vns": [{"id": "v1", "title": "Sample VN", "rating": 75, "votecount": 100}],
    }
    found = {"id": "r9", "title": row["patch_title"], "minage": 18, "released": day(row["patch_released"]),
             "languages": [{"lang": "en"}], "vns": [{"id": "v1"}]}
    answers = [{"results": [release]}, {"results": [found]}]
    with patch.object(asked, "_post_query", side_effect=answers):
        asked.check_app_ids([APP_ID])
    assert {**asked.cache[APP_ID], "cached_at": 0} == {**scanner.cache[APP_ID], "cached_at": 0}


# ------------------------------------------------------------ old records are asked about again


def test_an_old_record_is_not_answered_from_the_older_database(make):
    old = _vn(age=8 * DAY, vn_title="From VNDB")
    scanner = make({APP_ID: old}, {APP_ID: _vn(age=90 * DAY, vn_title="Bundled")})
    with patch.object(scanner, "_post_query", return_value=None) as asked:
        assert scanner.check_app_ids([APP_ID])[APP_ID]["vn_title"] == "From VNDB"
    asked.assert_called_once()


@pytest.mark.parametrize("age, asked", [(0, []), (8 * DAY, [APP_ID]), (-9 * DAY, [APP_ID]), (-60, [])])
def test_old_records_and_those_from_the_future_are_outdated(make, age, asked):
    scanner = make({APP_ID: _vn(age=age)})
    assert scanner.outdated_ids([APP_ID]) == asked


def test_a_game_goes_only_when_vndb_does_not_list_it_twice(make):
    scanner = make({APP_ID: _vn(age=8 * DAY)})
    nothing = {"results": [], "more": False}
    with patch.object(scanner, "_post_query", return_value=nothing) as asked:
        assert APP_ID in scanner.check_app_ids([APP_ID])
        assert APP_ID in scanner.check_app_ids([APP_ID]) and asked.call_count == 1
        scanner.cache[APP_ID]["cached_at"] -= 8 * DAY
        assert scanner.check_app_ids([APP_ID]) == {}
    assert scanner.cache[APP_ID]["is_vn"] is False


@pytest.fixture
def app(temp_config_dir):
    with patch.object(FurokuyaApp, "refresh_data"):
        instance = FurokuyaApp()
    instance.withdraw()
    yield instance
    instance.destroy()


def test_the_window_asks_about_old_records_but_not_about_shortcuts(app):
    app._folder_missing = lambda: False
    app.repo.refresh_patches = MagicMock()
    games = {number: {"name": f"Sample {number}"} for number in ("900001", "900002", "900003")}
    games["3000000000"] = {"name": "Sample shortcut", "is_non_steam": True}
    app.steam_scanner.get_installed_games = MagicMock(return_value=games)
    app.steam_scanner.get_owned_games = MagicMock(return_value={})
    app.vndb_scanner.cache.update({"900001": _vn(), "900002": _vn(age=8 * DAY)})
    app.vndb_scanner.sync_vndb_snapshot = MagicMock(return_value=False)
    app.vndb_scanner.check_app_ids = MagicMock(return_value={})
    app.cover_manager.download_cover = app.cover_manager.download_hero = MagicMock(return_value=False)
    app.refresh_data()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (app._scan_running or not app.vndb_scanner.check_app_ids.called):
        app.update()
        time.sleep(0.01)
    app.vndb_scanner.check_app_ids.assert_called_once_with(["900002", "900003"])


@pytest.mark.parametrize("releases", [None, 5, [None, {"title": "Sample VN Adult Patch"}]], ids=str)
def test_strange_patches_in_the_database_do_not_stop_the_patch_scan(tmp_path, releases):
    database = tmp_path / "database.json"
    database.write_text(json.dumps({APP_ID: _vn(patch_releases=releases)}))
    titles = TitleIndex({}, {}, database)
    titles.load_database()
    assert titles.match("Sample VN").app_id == APP_ID


# ------------------------------------------------------------ which games are asked about first


def test_a_game_is_asked_about_again_when_its_patches_are_not_known(make):
    scanner = make()
    release = {"title": "Sample VN", "extlinks": [{"name": "steam", "id": int(APP_ID)}],
               "vns": [{"id": "v1", "title": "Sample VN", "rating": 75, "votecount": 100}]}
    releases = {"results": [release], "complete": True}
    patch_row = {"id": "r9", "title": "Sample VN 18+ Patch", "minage": 18, "languages": [{"lang": "en"}], "vns": [{"id": "v1"}]}
    for patches in (None, {"results": [], "complete": False}):
        with patch.object(scanner, "_post_query_all", side_effect=[releases, patches]):
            assert scanner.check_app_ids([APP_ID])[APP_ID]["vn_title"] == "Sample VN"
        assert APP_ID not in scanner.cache  # it would say "no patch" for a week
    with patch.object(scanner, "_post_query_all", side_effect=[releases, {"results": [patch_row], "complete": True}]):
        assert scanner.check_app_ids([APP_ID])[APP_ID]["has_18plus_en_patch"] is True
    assert scanner.cache[APP_ID]["has_18plus_en_patch"] is True


def _asked_ids(call):
    return [link[2][1] for link in call.args[0]["filters"][1:]]


def test_unknown_games_come_first_and_then_the_oldest(make):
    names = [str(900001 + number) for number in range(40)]
    cache = {name: _vn(age=(8 + number) * DAY) for number, name in enumerate(names[:20])}
    scanner = make(cache)
    nothing = {"results": [], "more": True}  # not complete, so nothing is learned
    with patch.object(scanner, "_post_query", side_effect=lambda query: nothing if "page" not in query else None) as asked:
        for _ in range(3):
            scanner.check_app_ids(names)
    turns = [_asked_ids(call) for call in asked.call_args_list if "page" not in call.args[0]]
    assert turns[0] == list(range(900021, 900036))
    assert turns[1] == [*range(900036, 900041), *range(900020, 900010, -1)]
    assert sorted(turns[2][:10]) == list(range(900001, 900011))


def test_shortcut_ids_take_no_place(make):
    scanner = make()
    with patch.object(scanner, "_post_query", return_value=None) as asked:
        scanner.check_app_ids(["3000000000", "non_steam_1", "0", APP_ID, APP_ID])
    assert _asked_ids(asked.call_args) == [900001]


def test_the_type_describes_what_is_stored(make):
    from furokuya.types import PatchRelease, VNInfo

    scanner = make({"900002": _vn(age=8 * DAY)})
    assert _sync(scanner, [_patched()])
    with patch.object(scanner, "_post_query", return_value={"results": []}):
        scanner.check_app_ids(["900002", "900003"])
    records = [entry for key, entry in scanner.cache.items() if not key.startswith("_")]
    records += list(VNDBScanner(scanner.cache_file.with_name("none.json")).bundled_db.values())  # the one Furokuya comes with
    assert len(records) > 1000
    assert set().union(*records) <= set(VNInfo.__annotations__)
    assert set().union(*(patch for entry in records for patch in entry.get("patch_releases", []))) <= set(PatchRelease.__annotations__)
