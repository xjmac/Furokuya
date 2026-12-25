"""The daemon sees what the window learned from VNDB, without a restart and without the network."""

import json
import os
import threading
from unittest.mock import MagicMock

import pytest

from vnpatchmanager.ipc_service import VNPMService
from vnpatchmanager.vndb_scanner import VNDBScanner

GAME = {"900001": {"name": "Sample VN", "path": "", "is_installed": False}}


def _entry(rating=8.0):
    return {"is_vn": True, "has_18plus_en_patch": True, "rating": rating}


@pytest.fixture
def window():
    scanner = VNDBScanner()
    scanner.cache["900009"] = _entry()
    scanner._save_cache()
    return scanner


@pytest.fixture
def service(window):
    service = VNPMService()
    service.steam_scanner = MagicMock()
    service.steam_scanner.get_installed_games.return_value = GAME
    service.steam_scanner.get_owned_games.return_value = {}
    service.vndb_scanner.bundled_db = {}
    return service


def test_the_daemon_lists_a_game_the_window_learned_about(service, window):
    assert service.scan_games() == {}
    window.cache["900001"] = _entry()
    window._save_cache()
    assert list(service.scan_games()) == ["900001"]


def test_two_changes_within_a_second_are_both_seen(service, window):
    path = window.cache_file
    for rating in (7.0, 6.0):  # the same size and time in seconds, in the same file
        before = path.stat()
        window.cache["900001"] = _entry(rating)
        path.write_text(json.dumps(window.cache))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1000))
        assert service.scan_games()["900001"]["vndb_rating"] == rating


def test_an_unchanged_file_is_not_read_again(service, monkeypatch):
    monkeypatch.setattr(VNDBScanner, "_read_cache_file", lambda self: pytest.fail("read again"))
    service.scan_games()


def test_a_damaged_or_missing_file_keeps_what_is_known(service, window, caplog):
    window.cache["900001"] = _entry()
    window._save_cache()
    assert list(service.scan_games()) == ["900001"]
    for damaged in ("{", "[]", '{"_schema_version": 1}'):
        window.cache_file.write_text(damaged)
        assert list(service.scan_games()) == ["900001"]
    window.cache_file.write_text('{"broken')
    caplog.clear()
    service.scan_games()
    service.scan_games()
    assert caplog.text.count("Failed to load cache") == 1
    window.cache_file.unlink()
    assert list(service.scan_games()) == ["900001"]


def test_a_reader_of_the_old_data_is_not_disturbed(service, window):
    old = service.vndb_scanner.cache
    reading = iter(old.items())
    next(reading)
    window.cache["900001"] = _entry()
    window._save_cache()
    service.scan_games()
    assert "900001" in service.vndb_scanner.cache and "900001" not in old
    list(reading)


def test_nothing_is_replaced_under_a_sync(service, window):
    """The window syncs into the same dict in another thread."""
    scanner = service.vndb_scanner
    asked, answer = threading.Event(), threading.Event()

    def get(*_args, **_kwargs):
        asked.set()
        answer.wait(5)
        return MagicMock(json=lambda: [{"steam_appid": "900002", "vn_id": "v1", "vn_title": "Sample VN Two"}])

    scanner._session = MagicMock(get=get)
    synced = []
    thread = threading.Thread(target=lambda: synced.append(scanner.sync_vndb_snapshot(force=True)))
    thread.start()
    assert asked.wait(5)
    cache = scanner.cache
    window.cache["900001"] = _entry()
    window._save_cache()
    assert scanner.reload_if_changed() is False and scanner.cache is cache
    answer.set()
    thread.join(5)
    assert synced == [True]
    assert {"900001", "900002"} <= set(scanner.cache)  # the save took over what the window had written
