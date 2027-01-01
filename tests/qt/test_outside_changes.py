"""What the daemon or another Furokuya changes while the window is open: when the window looks, and what it does then."""

import threading
from types import SimpleNamespace

import pytest

from furokuya import steam_guard
from furokuya.qt import jobs, outside, steam_wait
from tests.qt.helpers import wait_until
from tests.qt.test_library_use import CLEAN, PATCHED, READY, filled, games, press
from furokuya.controller_manager import ACTION_SELECT

CLEAR = {"kind": "clear_luna", "wrapper_path": "/w/luna-launch"}


class Joined(threading.Thread):
    """Another thread still does it, but it is over when the call returns."""

    def start(self) -> None:
        super().start()
        self.join(20)


@pytest.fixture
def host(empty, monkeypatch, tmp_path):
    window = filled(empty, monkeypatch, tmp_path, games(tmp_path))
    host = window.host
    wait_until(lambda: not host._rescan_pending and not outside._busy(host))
    monkeypatch.setattr(outside, "threading", SimpleNamespace(Thread=Joined))
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    host.scans = []
    monkeypatch.setattr(host.repo, "refresh_patches", lambda **_kw: host.scans.append(1))
    return host


def look(host) -> None:
    """The window gets the focus, or half a minute is over."""
    host._outside_checked = -100.0
    outside.check(host)
    wait_until(lambda: host._gui_queue.empty() and not outside._busy(host))


def test_a_waiting_change_the_daemon_applied_reads_the_library_again(host):
    entry = steam_guard.queue_change(dict(CLEAR))
    look(host)
    assert host.scans == []  # it still waits
    steam_guard.withdraw_change(entry["id"])  # gone from the queue
    look(host)
    assert host.scans == [1] and host.status.message == outside.APPLIED_MESSAGE
    look(host)
    assert host.scans == [1]  # no scan after a scan


def test_a_waiting_change_that_failed_in_the_daemon_is_shown(host):
    entry = steam_guard.queue_change(dict(CLEAR))
    look(host)
    steam_guard._fail(entry, "The file is damaged.", None)
    look(host)
    assert "The file is damaged." in host.dialogs.top().body and host.scans == [1]


def test_only_the_game_the_daemon_patched_is_read_again(host, tmp_path):
    shown = host._all_supported_games
    before = shown[PATCHED]["status_info"]
    look(host)
    assert host.status.message == ""
    (tmp_path / CLEAN / ".patch_applied.json").write_text("{}", encoding="utf-8")
    look(host)
    assert shown[CLEAN]["status_info"]["is_patched"] and shown[PATCHED]["status_info"] is before
    assert host.status.message == "Sample D clean was changed in the background." and host.scans == []


def test_the_windows_own_changes_of_the_queue_are_no_news(host):
    entry = steam_guard.queue_change(dict(CLEAR))
    look(host)
    host._start_mutation(lambda: steam_guard.withdraw_change(entry["id"]))
    wait_until(lambda: not jobs.running(host))
    look(host)
    assert host.scans == []


def test_a_busy_window_does_not_look_and_one_that_just_looked_neither(host, monkeypatch):
    looks = []
    monkeypatch.setattr(host.non_steam_manager, "settle_hiding", lambda: looks.append(1))
    job = jobs.begin(host)
    host._outside_checked = -100.0
    outside.check(host)
    assert looks == []
    jobs.finished(host, job)
    outside.check(host)
    outside.check(host)
    assert looks == [1]


def test_the_window_looks_when_it_gets_the_focus(host, monkeypatch):
    looks, focus = [], [False]
    monkeypatch.setattr(outside, "check", looks.append)
    with monkeypatch.context() as other:
        other.setattr(host, "_window", SimpleNamespace(isActive=lambda: focus[0]))
        host._input.sync_pad()
        assert looks == []
        focus[0] = True
        host._input.sync_pad()
    assert looks == [host]


def test_an_open_window_applies_what_waits_once_steam_is_closed(host, monkeypatch):
    applied, running = [], [True]
    monkeypatch.setattr(host, "_apply_pending_steam_changes", lambda: applied.append(1))
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: running[0])

    def looks():
        outside.apply_when_closed(host)
        wait_until(lambda: not getattr(host, "_looking_at_steam", False))

    looks()  # nothing waits
    steam_guard.queue_change(dict(CLEAR))
    looks()
    assert applied == []
    running[0] = False
    looks()
    looks()  # it did not work: not tried again while Steam stays closed
    assert applied == [1]
    running[0] = True
    looks()
    running[0] = False
    looks()
    assert applied == [1, 1]


def test_a_damaged_queue_stops_nothing(host, monkeypatch):
    applied = []
    monkeypatch.setattr(host, "_apply_pending_steam_changes", lambda: applied.append(1))
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    steam_guard.pending_file().write_text("{damaged", encoding="utf-8")
    outside.apply_when_closed(host)
    wait_until(lambda: getattr(host, "_tried_when_closed", None) is False)
    look(host)
    assert applied == []


def test_waiting_changes_that_cannot_be_applied_are_said(host, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(steam_guard, "apply_pending_changes", lambda **_kw: (_ for _ in ()).throw(OSError("disk full")))
    steam_guard.queue_change(dict(CLEAR))
    host._apply_pending_steam_changes()
    wait_until(lambda: not jobs.running(host) and not host._scan_running)
    assert "disk full" in host.status.message


def test_the_start_scan_is_repeated_after_waiting_changes_were_applied(host, monkeypatch):
    """The first scan may have read the old shortcuts, so actions wait for the second."""
    gates, begun = [threading.Event(), threading.Event()], []

    def refresh(**_kw):
        begun.append(1)
        assert gates[len(begun) - 1].wait(20)

    monkeypatch.setattr(host.repo, "refresh_patches", refresh)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(steam_guard, "default_handlers", lambda *_a: {"clear_luna": lambda _change: (True, "ok")})
    steam_guard.queue_change(dict(CLEAR))
    host.refresh_data()
    wait_until(lambda: len(begun) == 1)
    host._apply_pending_steam_changes()
    said = "Applied 1 pending Steam change(s)."
    wait_until(lambda: not jobs.running(host) and host.status.message == said)
    gates[0].set()
    wait_until(lambda: len(begun) == 2)
    assert host._rescan_pending
    gates[1].set()
    wait_until(lambda: not host._scan_running and not host._rescan_pending)
    assert len(begun) == 2 and host.status.message == said


def test_nothing_is_read_again_when_nothing_was_applied(host, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(steam_guard, "default_handlers", lambda *_a: {"clear_luna": lambda _change: (False, "No")})
    steam_guard.queue_change(dict(CLEAR))
    host._apply_pending_steam_changes()
    wait_until(lambda: host.dialogs.top() is not None and not jobs.running(host))
    wait_until(lambda: not host._scan_running and not host._rescan_pending)
    assert host.scans == [] and "No" in host.dialogs.top().body
    press(SimpleNamespace(host=host), ACTION_SELECT)
    assert host.dialogs.top() is None and not steam_wait.show_steam_failures(host)  # told once


def test_more_than_one_game_is_counted(host, tmp_path):
    look(host)
    for app_id in (CLEAN, READY):
        (tmp_path / app_id / ".patch_applied.json").write_text("{}", encoding="utf-8")
    look(host)
    assert host.status.message == "2 games were changed in the background."


def test_it_looks_by_itself_again_and_again(host, monkeypatch):
    """Every half minute for what changed, and every other second for a Steam that closed."""
    looked, applied = [], []
    monkeypatch.setattr(outside, "INTERVAL_MS", 1)
    monkeypatch.setattr(outside, "WAITING_MS", 1)
    monkeypatch.setattr(outside, "check", looked.append)
    monkeypatch.setattr(outside, "apply_when_closed", applied.append)
    outside.start(host)
    wait_until(lambda: len(looked) > 2 and len(applied) > 2)
    assert set(looked) == set(applied) == {host}


def test_what_cannot_be_read_or_told_to_steam_stops_nothing(host, tmp_path, monkeypatch):
    def refuse(*_args, **_kw):
        raise OSError("the file is locked")

    look(host)
    monkeypatch.setattr(host.non_steam_manager, "settle_hiding", refuse)
    monkeypatch.setattr(steam_guard, "load_pending", refuse)
    outside.forget_waiting(host)
    (tmp_path / CLEAN / ".patch_applied.json").write_text("{}", encoding="utf-8")
    look(host)
    assert host.status.message == "Sample D clean was changed in the background." and host._seen_waiting is None
