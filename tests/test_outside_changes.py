"""An open window notices what the daemon did, without scanning in a loop."""

from unittest.mock import MagicMock

import pytest

from tests._window import APP_ID, body, footer, make_game, only_dialog, open_window, pump, show_library
from vnpatchmanager import steam_guard
from vnpatchmanager.gui import jobs, outside_changes

OTHER = "900002"


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(outside_changes, "_MIN_SECONDS_BETWEEN", 0.0)
    with open_window() as window:
        yield window


def _look(app):
    """What focus and the timer do. Returns when the look is over."""
    threads = []
    real = outside_changes.threading.Thread
    outside_changes.threading.Thread = lambda **kw: threads.append(real(**kw)) or threads[-1]
    try:
        outside_changes.check(app)
    finally:
        outside_changes.threading.Thread = real
    for thread in threads:
        thread.join(10)
    pump(app, lambda: app._gui_queue.empty() and not app._scan_running and not app._rescan_pending)
    return len(threads)


def _show(app, tmp_path):
    games = {key: make_game(tmp_path, key, f"Sample {key}") for key in (APP_ID, OTHER)}
    show_library(app, games)
    for key, game in games.items():
        game["status_info"] = app._compute_status_info(key, game)
    app.refresh_data = MagicMock(wraps=app.refresh_data)
    app.steam_scanner.get_installed_games = MagicMock(side_effect=lambda: {k: dict(g) for k, g in games.items()})
    app.service._include_in_library = lambda *_a: True
    return games


def test_a_waiting_change_the_daemon_applied_reads_the_library_again(app, tmp_path):
    _show(app, tmp_path)
    entry = steam_guard.queue_change({"kind": "clear_luna", "wrapper_path": "/w/luna-launch"})
    _look(app)
    app.refresh_data.assert_not_called()  # it still waits

    steam_guard.withdraw_change(entry["id"])  # gone from the queue
    _look(app)
    app.refresh_data.assert_called_once()
    assert footer(app) == outside_changes.APPLIED_MESSAGE

    _look(app)
    app.refresh_data.assert_called_once()  # no scan loop


def test_a_waiting_change_that_failed_in_the_daemon_is_shown(app, tmp_path):
    _show(app, tmp_path)
    entry = steam_guard.queue_change({"kind": "clear_luna", "wrapper_path": "/w/luna-launch"})
    _look(app)
    steam_guard._fail(entry, "The file is damaged.", None)
    _look(app)
    assert "The file is damaged." in body(only_dialog(app))
    app.refresh_data.assert_called_once()


def test_a_game_the_daemon_patched_gets_its_new_status(app, tmp_path):
    games = _show(app, tmp_path)
    before = games[OTHER]["status_info"]
    assert not games[APP_ID]["status_info"]["is_patched"]
    _look(app)
    assert footer(app).startswith("Showing 2 of 2")

    (tmp_path / f"game_{APP_ID}" / ".patch_applied.json").write_text("{}", encoding="utf-8")
    _look(app)
    assert games[APP_ID]["status_info"]["is_patched"]
    assert games[OTHER]["status_info"] is before
    assert footer(app) == f"Sample {APP_ID} was changed in the background."
    app.refresh_data.assert_not_called()


def test_the_windows_own_queue_changes_are_no_news(app, tmp_path):
    _show(app, tmp_path)
    entry = steam_guard.queue_change({"kind": "clear_luna", "wrapper_path": "/w/luna-launch"})
    _look(app)
    app._start_mutation(lambda: steam_guard.withdraw_change(entry["id"]))
    pump(app, lambda: not jobs.running(app))
    _look(app)
    app.refresh_data.assert_not_called()


def test_a_busy_window_does_not_look(app, tmp_path):
    _show(app, tmp_path)
    job = jobs.begin(app)
    assert _look(app) == 0
    jobs.finished(app, job)
    assert _look(app) == 1


def test_focus_makes_the_window_look(app, tmp_path, monkeypatch):
    _show(app, tmp_path)
    looks = []
    monkeypatch.setattr(outside_changes, "check", looks.append)
    app._app_has_focus = lambda: False
    app._sync_pad_focus()
    assert looks == []
    app._app_has_focus = lambda: True
    app._sync_pad_focus()
    assert looks == [app]
