"""The daemon sees what the window learned from VNDB, without a restart and without the network."""

import fcntl
import json
import os
import threading
import time
from unittest.mock import MagicMock

import pytest

from furokuya.ipc_service import FurokuyaService
from furokuya.vndb_scanner import VNDBScanner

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
    service = FurokuyaService()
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
        return MagicMock(json=lambda: {"rows": [{"steam_appid": "900002", "vn_id": "v1", "vn_title": "Sample VN Two"}]})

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


# ------------------------------------------------------------ two processes that save


def _dated(age, title):
    return {"is_vn": True, "vn_title": title, "patch_releases": [], "cached_at": time.time() - age}


@pytest.mark.parametrize("mine, theirs, kept", [(100, 10, "theirs"), (10, 100, "mine"), (100, -90000, "mine"), (100, None, "mine")])
def test_the_newer_record_is_kept(window, mine, theirs, kept):
    """A process wrote its own old copy over what the other one had just learned."""
    other = VNDBScanner()
    window.cache["900001"] = _dated(theirs or 0, "theirs")
    if theirs is None:
        del window.cache["900001"]["cached_at"]
    assert window._save_cache() is True
    other.cache["900001"] = _dated(mine, "mine")
    assert other._save_cache() is True
    assert json.loads(window.cache_file.read_text())["900001"]["vn_title"] == kept
    assert other.cache["900001"]["vn_title"] == kept


@pytest.mark.parametrize("mine, theirs, kept", [(100, 10, 10), (10, 100, 10), (None, 100, 100), (100, -90000, 100), (100, "x", 100)])
def test_the_newer_time_of_the_last_sync_is_kept(window, mine, theirs, kept):
    now = time.time()
    other = VNDBScanner()
    window.cache["_last_snapshot_sync"] = theirs if isinstance(theirs, str) else now - theirs
    window._save_cache()
    if mine is not None:
        other.cache["_last_snapshot_sync"] = now - mine
    other._save_cache()
    assert json.loads(window.cache_file.read_text())["_last_snapshot_sync"] == now - kept


def test_a_save_does_not_wait_for_ever_and_loses_nothing(window, monkeypatch):
    monkeypatch.setattr(VNDBScanner, "LOCK_SECONDS", 0.1)
    other = VNDBScanner()
    lock = window.cache_file.with_name(window.cache_file.name + ".lock")
    before = window.cache_file.read_bytes()
    with open(lock, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        window.cache["900001"] = _dated(10, "not saved yet")
        assert window._save_cache() is False
    assert window.cache_file.read_bytes() == before

    other.cache["900002"] = _dated(10, "from the other process")
    assert other._save_cache() is True
    assert window.reload_if_changed() is True  # takes the new file, and keeps what is not in it
    assert {"900001", "900002"} <= set(window.cache)
    assert window._save_cache() is True
    assert {"900001", "900002"} <= set(json.loads(window.cache_file.read_text()))


def test_a_sync_that_could_not_be_saved_is_no_success(window, monkeypatch):
    window._session = MagicMock()
    window._session.get.return_value.json = lambda: {"rows": [{"steam_appid": "900002", "vn_id": "v1", "vn_title": "Sample VN Two"}]}
    with monkeypatch.context() as patched:
        patched.setattr("furokuya.vndb_scanner.atomic_write_text", MagicMock(side_effect=OSError("disk full")))
        assert window.sync_vndb_snapshot(force=True) is False
    assert window.cache["900002"]["is_vn"] is True
