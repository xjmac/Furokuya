"""Japanese and Western visual novels: together, only one kind, or each in a library of its own."""

import json
from unittest.mock import MagicMock

import pytest

from furokuya import origin
from furokuya.vndb_scanner import VNDBScanner

SEARCH_NOVELS = VNDBScanner.search_novels  # conftest.py puts another in its place

JA, EN, ZH, UNKNOWN = "900001", "900002", "900003", "900004"


@pytest.mark.parametrize("language, library", [
    ("ja", "japanese"), ("en", "western"), ("ru", "western"), ("pt-br", "western"),
    ("zh-Hans", "other"), ("ko", "other"), (None, None), ("", None),
])
def test_the_language_tells_where_a_novel_belongs(language, library):
    assert origin.origin_of(language) == library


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
