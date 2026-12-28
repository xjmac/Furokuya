"""Jobs, scans and cover downloads of the window overlap in real threads without mixing up their state."""

import threading
from unittest.mock import MagicMock, patch

import pytest

from tests._window import APP_ID, body, footer, make_game, only_dialog, open_window, pump, show_library
from furokuya.gui import dialogs, jobs
from furokuya.gui.action_state import BUSY_MESSAGE, LAUNCHING_MESSAGE, RESCAN_BUSY_MESSAGE, SCAN_QUEUED_MESSAGE, game_action_blocked


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        yield window


# ------------------------------------------------------------ the end of a job


def test_a_job_is_not_over_before_its_result_is_shown(app, tmp_path):
    game = make_game(tmp_path)
    app.service.apply_patch = MagicMock(return_value={"success": True, "logs": []})
    app.run_patch(game, {"steam_app_id": APP_ID})
    worker_ended = threading.Event()
    threading.Thread(target=lambda: (_wait(lambda: not app._mutation_in_flight), worker_ended.set())).start()
    assert worker_ended.wait(10)

    # The worker thread is done, but the window has not handled its result yet.
    app.run_patch(game, {"steam_app_id": APP_ID})
    assert footer(app) == BUSY_MESSAGE
    assert app.service.apply_patch.call_count == 1

    pump(app, lambda: not jobs.busy(app))
    assert footer(app) == "Patched Sample VN."


def _wait(done):
    pause = threading.Event()
    while not done():
        pause.wait(0.005)


def test_the_answer_to_a_refused_restore_may_start_the_next_job(app, tmp_path):
    from furokuya.ipc_service import BUILD_MISMATCH_ERROR_CODE

    game = make_game(tmp_path, word="Patched")
    app.service.restore_backup = MagicMock(
        return_value={"success": False, "error_code": BUILD_MISMATCH_ERROR_CODE, "logs": []}
    )
    app.service.restore_via_steam = MagicMock(return_value={"success": True, "logs": []})
    app.run_rollback(game)
    pump(app, lambda: dialogs.open_dialogs(app))
    # At once, whether or not the old worker has been tidied away.
    dialogs.open_dialogs(app)[0].press("Restore via Steam")
    pump(app, lambda: "Steam is restoring" in footer(app))
    assert app.service.restore_via_steam.call_count == 1


def test_a_late_worker_does_not_clear_the_flag_of_the_next_job(app):
    first = jobs.begin(app)
    jobs.over(app)
    second = jobs.begin(app)
    first.release(app)
    assert app._mutation_in_flight is True and jobs.current(app) is second
    jobs.finished(app, first)
    assert jobs.busy(app)
    jobs.finished(app, second)
    assert not jobs.busy(app)


# ------------------------------------------------------------ scans that overlap a job


def _library_of(app, *games):
    """Let the next scans find these games."""
    app.steam_scanner.get_installed_games = MagicMock(side_effect=lambda: {g["steam_app_id"]: dict(g) for g in games})
    app.repo.available_patches = {g["steam_app_id"]: {"steam_app_id": g["steam_app_id"], "actions": []} for g in games}
    app.service._include_in_library = lambda *_a: True


def _held_scan(app):
    """Start a scan that stops half-way. Returns the event that lets it go on."""
    inside, go_on = threading.Event(), threading.Event()

    def _hold(*_args, **_kwargs):
        inside.set()
        assert go_on.wait(20)

    app.repo.refresh_patches = _hold
    app.refresh_data()
    pump(app, inside.is_set)
    app.repo.refresh_patches = MagicMock()
    return go_on


def test_a_scan_from_before_a_patch_does_not_unblock_the_window(app, tmp_path):
    game = make_game(tmp_path)
    _library_of(app, game)
    show_library(app, {APP_ID: game})
    go_on = _held_scan(app)
    app.service.apply_patch = MagicMock(return_value={"success": True, "logs": []})
    refreshes = []
    with patch.object(app, "_refresh_after_action", side_effect=lambda: refreshes.append(1)):
        app.run_patch(game, {"steam_app_id": APP_ID})
        pump(app, lambda: not jobs.busy(app))
        go_on.set()
        pump(app, lambda: not app._scan_running)
        # The scan is over, but it may have read the game before the patch.
        assert footer(app) == "Patched Sample VN."
        assert game_action_blocked(app) and footer(app) == RESCAN_BUSY_MESSAGE
        pump(app, lambda: refreshes)

    app._refresh_after_action()
    pump(app, lambda: not app._scan_running)
    assert not game_action_blocked(app)
    assert footer(app) == "Patched Sample VN."


def test_a_scan_that_ends_during_a_job_leaves_its_footer_and_bar_alone(app, tmp_path):
    game = make_game(tmp_path)
    _library_of(app, game)
    go_on = _held_scan(app)
    started, release = threading.Event(), threading.Event()

    def _apply(*_args, **kwargs):
        kwargs["log_callback"]("Copying files 3/9")
        started.set()
        assert release.wait(20)
        return {"success": True, "logs": []}

    app.service.apply_patch = _apply
    app.run_patch(game, {"steam_app_id": APP_ID})
    pump(app, started.is_set)
    go_on.set()
    pump(app, lambda: not app._scan_running and app._all_supported_games)
    assert footer(app) == "Copying files 3/9"
    assert app.progress_bar.cget("mode") == "indeterminate"
    # Neither does looking around in the library.
    app.search_var.set("sample")
    app._apply_filters_and_render()
    assert footer(app) == "Copying files 3/9"

    release.set()
    pump(app, lambda: not jobs.busy(app))
    assert app.progress_bar.cget("mode") == "determinate"


def test_a_job_that_ends_during_a_scan_leaves_the_bar_running(app, tmp_path):
    game = make_game(tmp_path)
    go_on = _held_scan(app)
    app.service.fix_codecs = MagicMock(return_value={"success": True, "message": "Done."})
    app.run_fix_video(APP_ID, game)
    pump(app, lambda: not jobs.busy(app))
    assert app.progress_bar.cget("mode") == "indeterminate"
    go_on.set()
    pump(app, lambda: not app._scan_running)
    assert app.progress_bar.cget("mode") == "determinate"


# ------------------------------------------------------------ covers


def test_slow_covers_hold_up_neither_scans_nor_actions(app, tmp_path):
    _library_of(app, *(make_game(tmp_path, str(900001 + n), f"Sample {n}") for n in range(12)))
    fetching, release, asked = threading.Event(), threading.Event(), []

    def _slow(app_id, game_data=None):
        asked.append(app_id)
        fetching.set()
        assert release.wait(20)
        return False

    app.cover_manager.download_cover = _slow
    try:
        app.refresh_data()
        pump(app, fetching.is_set)
        pump(app, lambda: not app._scan_running)
        assert not game_action_blocked(app)
        assert app.progress_bar.cget("mode") == "determinate"
        first = app._cover_cancel

        app.manual_scan()  # starts at once, and ends the first round of downloads
        assert app._scan_running and first.is_set()
        pump(app, lambda: not app._scan_running)
    finally:
        release.set()
    app.cover_manager.download_cover = MagicMock(return_value=False)


def test_a_stopped_round_of_downloads_fetches_nothing_more(app, tmp_path):
    games = {str(900001 + n): make_game(tmp_path, str(900001 + n)) for n in range(40)}
    cancel, asked = threading.Event(), []

    def _fetch(app_id, game_data=None):
        asked.append(app_id)
        cancel.set()
        return False

    app.cover_manager.download_cover = _fetch
    app._prefetch_covers(games, cancel)
    assert 1 <= len(asked) < 40
    app.cover_manager.download_hero.assert_not_called()


def test_closing_the_window_stops_the_downloads(app, tmp_path):
    app._start_cover_prefetch({})
    cancel = app._cover_cancel
    app.destroy()
    assert cancel.is_set()


def test_a_scan_press_during_a_scan_says_that_it_is_queued(app):
    go_on = _held_scan(app)
    app.manual_scan()
    assert footer(app) == SCAN_QUEUED_MESSAGE
    app.lbl_status.configure(text="")
    app.refresh_data()  # not a press: nothing to say
    assert footer(app) == ""
    go_on.set()
    pump(app, lambda: not app._scan_running)
    app.repo.refresh_patches.assert_called_once_with(manual=True)


# ------------------------------------------------------------ results


@pytest.mark.parametrize("action", ["patch", "restore", "steam restore"])
def test_a_failed_action_says_why_and_reads_the_status_again(app, tmp_path, action):
    game = make_game(tmp_path, word="Ready")
    show_library(app, {APP_ID: game})
    app.open_game_detail(APP_ID, game)
    failure = MagicMock(return_value={"success": False, "error": "Disk full", "logs": []})
    app.service.apply_patch = app.service.restore_backup = app.service.restore_via_steam = failure
    # The failed job left the game patched.
    now = {**game["status_info"], "status_word": "Patched", "is_patched": True}
    with patch.object(app, "_compute_status_info", return_value=now):
        if action == "patch":
            app.run_patch(game, {"steam_app_id": APP_ID})
        elif action == "restore":
            app.run_rollback(game)
        else:
            app.run_steam_restore(game)
        if action != "patch":
            pump(app, lambda: dialogs.open_dialogs(app))
            assert "Disk full" in body(only_dialog(app))
        pump(app, lambda: not (app._patch_run or app._mutation_in_flight or app._rescan_pending))
    strip = app._game_page._strip
    if action == "patch":  # the page itself says it
        assert strip.word.cget("text") == "Patch failed" and strip.lines[0].cget("text") == "Disk full"
        assert not dialogs.open_dialogs(app)
    else:
        assert strip.buttons[0].cget("text") == "Re-apply"
        # "Showing 1 of 1" does not take the place of the reason.
        assert "Failed: Disk full" in footer(app)
    assert not game_action_blocked(app)


def test_a_failed_video_fix_opens_a_dialog(app, tmp_path):
    app.service.fix_codecs = MagicMock(return_value={"success": False, "error": "No prefix found"})
    app.run_fix_video(APP_ID, make_game(tmp_path))
    pump(app, lambda: dialogs.open_dialogs(app))
    assert "No prefix found" in body(only_dialog(app))


def test_the_message_after_removing_a_shortcut_survives_the_scan(app, tmp_path, monkeypatch):
    from furokuya import steam_guard

    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    game = make_game(tmp_path)
    _library_of(app, game)
    app.non_steam_manager.remove_non_steam_game = MagicMock(return_value=(True, "Removed Sample VN 2."))
    app.run_remove_non_steam("5", {"name": "Sample VN 2"})
    pump(app, lambda: app.steam_scanner.get_installed_games.called and not app._scan_running)
    assert app._all_supported_games
    assert "Removed Sample VN 2." in footer(app)


# ------------------------------------------------------------ launch with LunaTranslator


@pytest.fixture
def launches(monkeypatch):
    from furokuya import luna

    calls = MagicMock()
    monkeypatch.setattr(luna, "launch_disabled_reason", lambda *_a: "")
    monkeypatch.setattr(luna, "launch_game_with_luna", calls)
    return calls


def test_a_game_is_not_launched_while_a_job_runs(app, tmp_path, launches):
    job = jobs.begin(app)
    app.run_luna_launch(APP_ID, make_game(tmp_path))
    assert footer(app) == BUSY_MESSAGE
    jobs.finished(app, job)
    launches.assert_not_called()


def test_a_double_press_launches_the_game_once(app, tmp_path, launches):
    release = threading.Event()
    launches.side_effect = lambda *_a: release.wait(20)
    app.run_luna_launch(APP_ID, make_game(tmp_path))
    app.run_luna_launch(APP_ID, make_game(tmp_path))
    assert footer(app) == LAUNCHING_MESSAGE
    release.set()
    pump(app, lambda: not app._luna_launching)
    assert launches.call_count == 1 and "Launching Sample VN" in footer(app)


@pytest.mark.parametrize("error", [RuntimeError("No Proton prefix"), RuntimeError()])
def test_a_failed_launch_says_so_and_can_be_tried_again(app, tmp_path, launches, error):
    launches.side_effect = error
    app.run_luna_launch(APP_ID, make_game(tmp_path))
    pump(app, lambda: dialogs.open_dialogs(app))
    only_dialog(app).press("OK")
    launches.side_effect = None
    app.run_luna_launch(APP_ID, make_game(tmp_path))
    pump(app, lambda: "Launching Sample VN" in footer(app))
    assert launches.call_count == 2


def test_an_error_during_a_scan_is_shown_and_the_next_scan_works(app):
    app.steam_scanner.get_installed_games.side_effect = RuntimeError("Broken library")
    app.refresh_data()
    pump(app, lambda: not app._scan_running)
    assert "Broken library" in footer(app)
    app.steam_scanner.get_installed_games.side_effect = None
    app.refresh_data()
    pump(app, lambda: not app._scan_running)
    assert "Broken library" not in footer(app)
