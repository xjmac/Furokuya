"""VNDB paging and cache ageing, title map refresh, SteamGridDB quoting and null authors."""
import json
import time
from unittest.mock import MagicMock, patch

from vnpatchmanager import ConfigManager, PatchRepository, VNDBScanner
from vnpatchmanager.steamgriddb_client import SteamGridDBClient


def _scanner(tmp_path, cache=None):
    cache_file = tmp_path / "vndb_cache.json"
    if cache is not None:
        cache_file.write_text(json.dumps({"_schema_version": VNDBScanner.SCHEMA_VERSION, **cache}))
    return VNDBScanner(cache_file=cache_file, bundled_db_path=tmp_path / "no_bundled.json")


def _release(n):
    return {
        "id": f"r{90000 + n}",
        "extlinks": [{"name": "steam", "id": 900000 + n}],
        "vns": [{"id": f"v{90000 + n}", "title": f"Sample VN {n}"}],
    }


# --- paging -----------------------------------------------------------------

def test_post_query_all_follows_more_pages(tmp_path):
    scanner = _scanner(tmp_path)
    pages = [
        {"results": [{"id": "a"}], "more": True},
        {"results": [{"id": "b"}], "more": True},
        {"results": [{"id": "c"}], "more": False},
    ]
    seen = []

    def fake(payload):
        seen.append(payload.get("page", 1))
        return pages[len(seen) - 1]

    with patch.object(scanner, "_post_query", side_effect=fake):
        data = scanner._post_query_all({"filters": []})

    assert [r["id"] for r in data["results"]] == ["a", "b", "c"]
    assert data["complete"] is True
    assert seen == [1, 2, 3]


def test_ids_beyond_the_first_page_are_found_not_cached_as_negative(tmp_path):
    scanner = _scanner(tmp_path)
    ids = [str(900000 + n) for n in range(1, 6)]
    pages = [
        {"results": [_release(1), _release(2)], "more": True},
        {"results": [_release(3), _release(4), _release(5)], "more": False},
    ]
    state = {"i": 0}

    def fake(payload):
        if "patch" in str(payload.get("filters", [])):
            return {"results": [], "more": False}
        page = pages[state["i"]]
        state["i"] += 1
        return page

    with patch.object(scanner, "_post_query", side_effect=fake):
        results = scanner.check_app_ids(ids)

    assert sorted(results) == sorted(ids)
    for aid in ids:
        assert scanner.cache[aid]["is_vn"] is True


def test_failed_later_page_does_not_write_negatives(tmp_path):
    scanner = _scanner(tmp_path)
    answers = [{"results": [_release(1)], "more": True}, None]

    def fake(payload):
        if "patch" in str(payload.get("filters", [])):
            return {"results": [], "more": False}
        return answers.pop(0)

    with patch.object(scanner, "_post_query", side_effect=fake):
        results = scanner.check_app_ids(["900001", "900002"])

    assert "900001" in results
    assert "900002" not in scanner.cache  # unknown, not "not a VN"


def test_failed_patch_query_is_not_cached_as_no_patch(tmp_path):
    scanner = _scanner(tmp_path)

    def fake(payload):
        if "patch" in str(payload.get("filters", [])):
            return None
        return {"results": [_release(1)], "more": False}

    with patch.object(scanner, "_post_query", side_effect=fake):
        results = scanner.check_app_ids(["900001"])

    assert "900001" in results
    assert "900001" not in scanner.cache


# --- TTL --------------------------------------------------------------------

def test_expired_negative_is_asked_again_and_can_turn_positive(tmp_path):
    old = time.time() - VNDBScanner.NEGATIVE_TTL_SECONDS - 60
    scanner = _scanner(tmp_path, {"900001": {"is_vn": False, "cached_at": old}})

    def fake(payload):
        if "patch" in str(payload.get("filters", [])):
            return {"results": [], "more": False}
        return {"results": [_release(1)], "more": False}

    with patch.object(scanner, "_post_query", side_effect=fake) as queried:
        results = scanner.check_app_ids(["900001"])

    assert queried.called
    assert "900001" in results
    assert scanner.cache["900001"]["is_vn"] is True


def test_fresh_negative_is_not_asked_again(tmp_path):
    scanner = _scanner(tmp_path, {"900001": {"is_vn": False, "cached_at": time.time()}})
    with patch.object(scanner, "_post_query") as queried:
        assert scanner.check_app_ids(["900001"]) == {}
    queried.assert_not_called()


def test_expired_positive_is_asked_again_and_kept_when_offline(tmp_path):
    old = time.time() - VNDBScanner.CACHE_TTL_SECONDS - 60
    entry = {"is_vn": True, "vn_id": "v90001", "cached_at": old}
    scanner = _scanner(tmp_path, {"900001": entry})

    with patch.object(scanner, "_post_query", return_value=None) as queried:
        results = scanner.check_app_ids(["900001"])

    assert queried.called
    assert results["900001"]["vn_id"] == "v90001"


# --- snapshot merge ---------------------------------------------------------

def test_snapshot_replaces_a_cached_negative(tmp_path):
    session = MagicMock()
    scanner = VNDBScanner(
        cache_file=tmp_path / "vndb_cache.json",
        bundled_db_path=tmp_path / "no_bundled.json",
        session=session,
    )
    scanner.cache["900001"] = {"is_vn": False, "cached_at": time.time()}
    session.get.return_value = MagicMock(
        status_code=200,
        json=lambda: [{
            "steam_appid": "900001", "vn_id": "v90001", "vn_title": "Sample VN",
            "c_rating": 700, "c_votecount": 10, "steam_released": 20200101,
        }],
    )

    assert scanner.sync_vndb_snapshot(force=True) is True
    assert scanner.cache["900001"]["is_vn"] is True
    assert scanner.cache["900001"]["vn_id"] == "v90001"


# --- title map --------------------------------------------------------------

def test_title_map_is_rebuilt_on_each_refresh(tmp_path, temp_config_dir):
    db = tmp_path / "db.json"
    db.write_text(json.dumps({"900001": {"vn_title": "Sample VN"}}))
    cm = ConfigManager()
    cm.config["mode"] = "local"
    cm.config["local_path"] = str(tmp_path / "patches")
    (tmp_path / "patches").mkdir()
    repo = PatchRepository(cm, bundled_db_path=db)

    assert repo.match_title_to_app_id("Sample VN")[0] == "900001"
    assert repo.match_title_to_app_id("Sample VN Two")[0] is None

    db.write_text(json.dumps({
        "900001": {"vn_title": "Sample VN"},
        "900002": {"vn_title": "Sample VN Two"},
    }))
    repo.refresh_patches()

    assert repo.match_title_to_app_id("Sample VN Two")[0] == "900002"


def test_duplicate_archives_resolve_to_the_same_folder_every_time(tmp_path, temp_config_dir):
    db = tmp_path / "db.json"
    db.write_text(json.dumps({"900001": {"vn_title": "Sample VN"}}))
    root = tmp_path / "patches"
    for name in ("zz_copy", "aa_copy", "mm_copy"):
        (root / name).mkdir(parents=True)
        (root / name / "Sample VN.zip").write_bytes(b"x")
    cm = ConfigManager()
    cm.config["mode"] = "local"
    cm.config["local_path"] = str(root)
    repo = PatchRepository(cm, bundled_db_path=db)

    real_scandir = __import__("os").scandir

    def reversed_scandir(path):
        entries = list(real_scandir(path))
        entries.reverse()

        class _Ctx:
            def __enter__(self_inner):
                return iter(entries)

            def __exit__(self_inner, *exc):
                return False

        return _Ctx()

    with patch("vnpatchmanager.patch_repository.os.scandir", reversed_scandir):
        repo.refresh_patches()

    assert repo.available_patches["900001"]["patch_source_dir"] == str(root / "aa_copy")


# --- SteamGridDB ------------------------------------------------------------

def test_search_quotes_slashes_in_the_title():
    session = MagicMock()
    session.get.return_value = MagicMock(status_code=200, json=lambda: {"success": True, "data": []})
    client = SteamGridDBClient(api_key="key", session=session)

    client.search_games("Sample VN/Part 2")

    url = session.get.call_args[0][0]
    assert url.endswith("/search/autocomplete/Sample%20VN%2FPart%202")


def test_null_author_does_not_drop_the_result_list():
    payload = {"success": True, "data": [
        {"id": 1, "url": "https://example.invalid/a.png", "author": None},
        {"id": 2, "url": "https://example.invalid/b.png", "author": {"name": "Someone"}},
        {"id": 3, "url": "https://example.invalid/c.png", "author": {"name": None}},
        {"id": 4, "url": "https://example.invalid/d.png"},
    ]}
    session = MagicMock()
    session.get.return_value = MagicMock(status_code=200, json=lambda: payload)
    client = SteamGridDBClient(api_key="key", session=session)

    assets = client.get_assets(1, "capsule")

    assert [a["id"] for a in assets] == [1, 2, 3, 4]
    assert [a["author"] for a in assets] == ["Community", "Someone", "Community", "Community"]
