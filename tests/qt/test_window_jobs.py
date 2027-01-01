"""One job at a time, and the footer texts while it runs."""

import threading

from furokuya.qt import jobs
from furokuya.qt.action_state import (
    BUSY_MESSAGE,
    LAUNCHING_MESSAGE,
    RESCAN_BUSY_MESSAGE,
    SCAN_BUSY_MESSAGE,
    SCAN_QUEUED_MESSAGE,
    WAITING_FOR_STEAM_MESSAGE,
    game_action_blocked,
)
from furokuya.qt.theme import COLOR_TEXT_MUTED, COLOR_WARNING

from tests.qt.helpers import find, wait_until


def test_announce_and_begin_name_the_job_and_start_the_bar(empty):
    jobs.announce(empty.host, "Patching Sample VN")
    assert empty.host.status.message == "Patching Sample VN"
    assert empty.host.progress.busy is True
    assert find(empty, "statusText").property("text") == "Patching Sample VN"
    job = jobs.begin(empty.host)
    assert job.text == "Patching Sample VN"
    assert jobs.busy(empty.host)
    assert jobs.running(empty.host)
    jobs.library_status(empty.host, "3 games", COLOR_TEXT_MUTED)
    assert empty.host.status.message == "Patching Sample VN"
    jobs.over(empty.host)
    assert not jobs.busy(empty.host)
    jobs.library_status(empty.host, "3 games", COLOR_TEXT_MUTED)
    assert empty.host.status.message == "3 games"


def test_a_job_with_no_announcement_has_the_plain_sentence(empty):
    job = jobs.begin(empty.host)
    assert job.text == "Furokuya is changing something"
    jobs.finished(empty.host, job)
    assert not jobs.busy(empty.host)


def test_a_late_worker_does_not_clear_the_next_job(empty):
    first = jobs.begin(empty.host)
    jobs.over(empty.host)
    second = jobs.begin(empty.host)
    first.release(empty.host)
    assert empty.host._mutation_in_flight is True
    assert jobs.current(empty.host) is second
    jobs.finished(empty.host, first)
    assert jobs.busy(empty.host)
    jobs.finished(empty.host, second)
    assert not jobs.busy(empty.host)


def test_the_worker_reports_on_the_window_thread(empty):
    seen = []

    def worker() -> None:
        def done() -> None:
            seen.append(threading.current_thread() is threading.main_thread())

        jobs.on_main_thread(empty.host, done)()

    threading.Thread(target=worker).start()
    wait_until(lambda: seen == [True])


def test_a_change_waits_for_a_scan_that_starts_after_it(empty):
    empty.host._scan_generation = 4
    jobs.expect_rescan(empty.host, ("Sample VN was patched.", COLOR_TEXT_MUTED))
    assert empty.host._rescan_pending is True
    assert empty.host._rescan_floor == 5
    assert empty.host._pending_success_message == ("Sample VN was patched.", COLOR_TEXT_MUTED)


def test_a_press_says_why_it_did_nothing(empty):
    empty.host._job = jobs.Job("Patching Sample VN")
    assert game_action_blocked(empty.host)
    assert empty.host.status.message == BUSY_MESSAGE
    assert empty.host.status.messageColor == COLOR_WARNING
    jobs.over(empty.host)
    empty.host._rescan_pending = True
    assert game_action_blocked(empty.host)
    assert empty.host.status.message == RESCAN_BUSY_MESSAGE
    empty.host._rescan_pending = False
    empty.host._steam_gate_busy = True
    assert game_action_blocked(empty.host)
    assert empty.host.status.message == WAITING_FOR_STEAM_MESSAGE
    empty.host._steam_gate_busy = False
    empty.host._close_requested = True
    assert game_action_blocked(empty.host)
    assert empty.host.status.message == jobs.CLOSING_MESSAGE


def test_a_second_scan_is_queued(empty):
    empty.host._scan_running = True
    empty.host.manual_scan()
    assert empty.host._scan_requested is True
    assert empty.host.status.message == SCAN_QUEUED_MESSAGE
    empty.host._scan_running = False
    empty.host.manual_scan()
    assert empty.host.status.message == ""
    assert empty.host._empty_folder is True
    assert empty.host._scan_requested is True


def test_the_patch_line_follows_the_run_and_stops_when_it_ends(empty):
    class Run:
        ended = False
        share = 0.4

        def in_one_line(self) -> str:
            return "Patching Sample VN"

    empty.host._patch_run = Run()
    empty.host._tell_run()
    assert empty.host.progress.amount == 0.4
    assert empty.host.progress.busy is False
    assert empty.host.status.message == "Patching Sample VN"
    empty.host.pages.openGame("900001", "Sample VN")
    empty.host._game_page.run = empty.host._patch_run
    empty.host._tell_run()
    assert empty.host.status.message == ""
    empty.host._patch_run.ended = True
    empty.host._stop_progress()
    assert empty.host.progress.busy is False
    assert empty.host.progress.amount == 0


def test_the_refusal_sentences_stay_the_old_ones():
    assert BUSY_MESSAGE == "Another job is still running. Try again when it finishes."
    assert RESCAN_BUSY_MESSAGE == "Updating the library after the last change. Try again in a moment."
    assert SCAN_BUSY_MESSAGE == "Furokuya is still scanning. Try again when that has finished."
    assert LAUNCHING_MESSAGE == "The game is already being started."
    assert SCAN_QUEUED_MESSAGE == "Scan queued. It starts when the running one has finished."
    assert WAITING_FOR_STEAM_MESSAGE == "Furokuya is waiting for Steam to exit. Try again when that has finished."
    assert jobs.CLOSING_MESSAGE == "Furokuya closes when the running job is done."
