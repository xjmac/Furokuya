"""How old the list of visual novels is: Settings > Advanced, the warning, and the script that renews the bundled one."""

import json
import time
from unittest.mock import MagicMock, patch

import pytest
import requests

from furokuya.vndb_scanner import VNDBScanner
from scripts import make_vndb_list, refresh_vndb_list

DAY = 86400
APP_ID = "900001"
FAILS = requests.exceptions.HTTPError("400: no such column")


def _row(app_id=APP_ID):
    return {"steam_appid": app_id, "steam_rel_title": "Sample VN", "vn_id": "v1", "vn_title": "Sample VN", "olang": "ja"}


def _answer(scanner, rows):
    """What the list on GitHub is next: rows, or an error."""
    scanner._session = MagicMock()
    if isinstance(rows, Exception):
        scanner._session.get.side_effect = rows
    else:
        scanner._session.get.return_value.json.return_value = {"rows": rows}


@pytest.fixture
def scanner(tmp_path):
    (tmp_path / "bundled.json").write_text(json.dumps({APP_ID: {"is_vn": True, "vn_id": "v1", "cached_at": 1786712578}}))
    return VNDBScanner(tmp_path / "cache.json", tmp_path / "bundled.json", MagicMock())


# ------------------------------------------------------------ what the scanner remembers


def test_the_first_of_several_failures_counts_until_it_works_again(scanner, tmp_path):
    assert scanner.list_date() == (1786712578, False) and scanner.failing_since() is None
    _answer(scanner, FAILS)
    assert not scanner.sync_vndb_snapshot()
    first = scanner.failing_since()
    written = scanner.cache_file.stat().st_mtime_ns
    assert not scanner.sync_vndb_snapshot() and scanner.failing_since() == first
    assert scanner.cache_file.stat().st_mtime_ns == written
    again = VNDBScanner(tmp_path / "cache.json", tmp_path / "bundled.json", MagicMock())
    assert again.failing_since() == first
    _answer(again, [_row()])
    assert again.sync_vndb_snapshot() and again.failing_since() is None and again.list_date()[1]
    assert scanner.reload_if_changed() and scanner.failing_since() is None


def test_a_time_in_the_future_or_a_missing_list_says_nothing(scanner):
    scanner.cache["_sync_failing_since"] = time.time() + DAY
    assert scanner.failing_since() is None
    scanner.bundled_db = {}
    assert scanner.list_date() == (None, False)


def test_a_list_that_is_not_made_any_more_counts_as_a_failure(scanner):
    for days, works in ((8, False), (6, True)):
        _answer(scanner, [_row()])
        scanner._session.get.return_value.json.return_value["made_at"] = time.time() - days * DAY
        assert scanner.sync_vndb_snapshot(force=True) is works
        assert (scanner.failing_since() is None) is works


# ------------------------------------------------------------ the list that comes with Furokuya


def refresh(tmp_path, rows, old):
    file = tmp_path / "list.json"
    file.write_text(json.dumps(old))
    session = MagicMock()
    session.get.return_value.json.return_value = {"rows": rows}
    with patch("furokuya.vndb_scanner.requests.Session", return_value=session):
        code = refresh_vndb_list.main(["--file", str(file)])
    return code, json.loads(file.read_text())


def test_the_script_writes_a_fresh_list(tmp_path, capsys):
    old = {"900003": {"is_vn": True, "vn_id": "v3", "vn_title": "Gone"}, APP_ID: {"is_vn": True, "vn_id": "v1", "usual_engine": "X"}}
    code, new = refresh(tmp_path, [_row("900002"), _row()], old)
    assert code == 0 and list(new) == [APP_ID, "900002"] and "1 new, 1 gone" in capsys.readouterr().out
    assert new[APP_ID]["vn_title"] == "Sample VN" and "usual_engine" not in new[APP_ID]
    assert (tmp_path / "list.json").read_text().count("\n") == 4


@pytest.mark.parametrize("rows", [[], [_row()]], ids=["nothing", "far too few"])
def test_a_bad_answer_changes_nothing(tmp_path, capsys, rows):
    old = {str(900000 + number): {"is_vn": True, "vn_id": "v1"} for number in range(10)}
    code, new = refresh(tmp_path, rows, old)
    assert code == 1 and new == old and "Nothing was changed" in capsys.readouterr().err


def test_a_wrong_path_is_told(tmp_path, capsys):
    assert refresh_vndb_list.main(["--file", str(tmp_path / "none.json")]) == 1
    assert "there is no list" in capsys.readouterr().err


# ------------------------------------------------------------ the list every Furokuya downloads


def _release(number, **more):
    return {"id": f"r{number}", "title": "Sample VN", "extlinks": [{"name": "steam", "id": 900000 + number}],
            "vns": [{"id": f"v{number}", "title": "Sample VN", "olang": "ja", "rating": 75, "votecount": 9}], **more}


def test_the_list_from_the_api_is_one_the_app_can_use(scanner):
    patch_release = {"id": "r9", "title": "Sample VN Patch", "minage": 18, "languages": [{"lang": "en", "mtl": True}],
                     "released": "2024-01-01", "vns": [{"id": f"v{number}"} for number in (1, 2)]}
    pages = [
        {"results": [_release(1, released="TBA")], "more": True}, {"results": [_release(2, released="2023")], "more": False},
        {"results": [patch_release], "more": False},
    ]
    asked = []
    rows = make_vndb_list.make_rows(lambda payload: asked.append(payload) or pages[len(asked) - 1])
    assert asked[1]["filters"] == ["and", make_vndb_list.STEAM, ["id", ">", "r1"]] and "page" not in asked[1]
    _answer(scanner, rows)
    assert scanner.sync_vndb_snapshot()
    assert [scanner.cache[app_id]["has_18plus_en_patch"] for app_id in ("900001", "900002")] == [False, True]
    assert scanner.cache["900001"]["rating"] == 7.5


def test_nothing_is_written_when_vndb_does_not_answer_everything(tmp_path, capsys):
    refused = MagicMock(status_code=429, text="Throttled")
    with patch.object(make_vndb_list.requests, "post", return_value=refused) as post, patch.object(make_vndb_list.time, "sleep"):
        assert make_vndb_list.main([str(tmp_path / "new.json")]) == 1
    assert post.call_count == make_vndb_list.TRIES and list(tmp_path.iterdir()) == [] and "429" in capsys.readouterr().err
    few = MagicMock(status_code=200, **{"json.return_value": {"results": [_release(1)], "more": False}})
    with patch.object(make_vndb_list.requests, "post", return_value=few), patch.object(make_vndb_list.time, "sleep"):
        assert make_vndb_list.main([str(tmp_path / "new.json")]) == 1
    assert list(tmp_path.iterdir()) == [] and "far fewer" in capsys.readouterr().err
