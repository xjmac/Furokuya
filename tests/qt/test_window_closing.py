"""Close while idle, while a job runs, and while a Steam change waits."""

from furokuya.qt.closing import CLOSE_WHEN_FINISHED, CLOSE_WITHOUT_IT, KEEP_OPEN
from furokuya.qt.jobs import CLOSING_MESSAGE, Job
from furokuya.qt.theme import COLOR_TEXT_MUTED

from tests.qt.helpers import find, seek, wait_until


def _title(window) -> str:
    item = seek(window, "dialogTitle")
    return "" if item is None else item.property("text")


def test_an_idle_window_closes_at_once(empty):
    empty.host.requestClose()
    wait_until(lambda: empty.host.closed)
    assert empty.window.isVisible() is False


def test_a_job_is_never_cut_off(empty):
    empty.host._job = Job("Patching Sample VN")
    empty.host._mutation_in_flight = True
    empty.host.requestClose()
    wait_until(lambda: _title(empty) == "A job is still running")
    body = find(empty, "dialogBody").property("text")
    assert "Patching Sample VN" in body
    assert "cut it off" in body
    dialog = empty.host.dialogs.top()
    assert dialog.focus_index == 0
    assert dialog.button_texts() == [KEEP_OPEN, CLOSE_WHEN_FINISHED]
    empty.host.requestClose()
    assert empty.host.dialogs.top() is dialog
    assert empty.host.closed is False
    dialog.press(KEEP_OPEN)
    wait_until(lambda: seek(empty, "dialogTitle") is None)
    assert empty.host._close_requested is False
    assert empty.host.closed is False
    empty.host.requestClose()
    wait_until(lambda: _title(empty) == "A job is still running")
    empty.host.dialogs.top().press(CLOSE_WHEN_FINISHED)
    wait_until(lambda: CLOSING_MESSAGE in empty.host.status.message)
    assert empty.host.closed is False
    empty.host._mutation_in_flight = False
    empty.host._job = None
    from furokuya.qt import closing

    closing.close_if_done(empty.host)
    wait_until(lambda: empty.host.closed)


def test_a_second_question_names_the_plan_and_starts_on_close(empty):
    empty.host._job = Job("Restoring Sample VN")
    empty.host._close_requested = True
    empty.host.requestClose()
    wait_until(lambda: _title(empty) == "A job is still running")
    dialog = empty.host.dialogs.top()
    assert "Furokuya closes when this is done." in dialog.body
    assert dialog.focus_index == 1
    empty.host.handleAction("BACK")
    wait_until(lambda: empty.host.closed is False and empty.host._close_requested)
    assert CLOSING_MESSAGE in empty.host.status.message


def test_a_steam_change_is_asked_first_and_the_danger_is_not_focused(empty):
    empty.host._steam_gate_busy = True
    empty.host._steam_gate_action = "Hide Sample VN"
    empty.host._job = Job("Patching Sample VN")
    empty.host.requestClose()
    wait_until(lambda: _title(empty) == "A Steam change is not done yet")
    dialog = empty.host.dialogs.top()
    assert "Hide Sample VN" in dialog.body
    assert dialog.focus_index == 0
    assert dialog.options[1][2] == "danger"
    assert dialog.button_texts() == [KEEP_OPEN, CLOSE_WITHOUT_IT]
    empty.host.handleAction("SELECT")
    wait_until(lambda: seek(empty, "dialogTitle") is None)
    assert empty.host._steam_gate_busy is True
    assert empty.host.closed is False
    empty.host.requestClose()
    wait_until(lambda: empty.host.dialogs.top() is not None)
    empty.host.handleAction("RIGHT")
    assert empty.host.dialogs.top().focus_index == 1
    empty.host.handleAction("SELECT")
    wait_until(lambda: _title(empty) == "A job is still running")
    assert empty.host._steam_gate_busy is False


def test_a_side_job_is_waited_for_and_does_not_block_the_library(empty):
    from furokuya.qt import closing
    from furokuya.qt.action_state import game_action_blocked

    done = closing.start_side_job(empty.host, "Saving art for Sample VN")
    assert empty.host.job_running() is True
    assert game_action_blocked(empty.host) is False
    empty.host.requestClose()
    wait_until(lambda: _title(empty) == "A job is still running")
    assert "Saving art for Sample VN" in find(empty, "dialogBody").property("text")
    empty.host.dialogs.top().press(CLOSE_WHEN_FINISHED)
    wait_until(lambda: empty.host.status.message == CLOSING_MESSAGE)
    assert empty.host.closed is False
    done()
    wait_until(lambda: empty.host.closed)


def test_a_key_that_cannot_be_saved_is_read_before_the_window_closes(empty):
    empty.host.openSettings()
    page = empty.host._settings_page

    def fail() -> bool:
        page.key_problem = "This key was not saved. It is too short."
        return False

    page.save_key = fail
    assert empty.host.request_close_settings() is False
    assert empty.host.pages.settingsOpen is True
    assert empty.host.request_close_settings() is True
    assert empty.host.pages.settingsOpen is False

    empty.host.openSettings()
    page = empty.host._settings_page
    page.key_problem = ""
    page.save_key = lambda: False
    empty.host.requestClose()
    assert empty.host.closed is False
    page.key_problem = "This key was not saved. It is too short."
    page.save_key = lambda: False
    empty.host.requestClose()
    wait_until(lambda: empty.host.closed)


def test_a_signal_still_plans_the_close_without_a_dialog(empty):
    empty.host._job = Job("Patching Sample VN")
    empty.host._mutation_in_flight = True
    empty.host.close_from_signal()
    assert seek(empty, "dialogTitle") is None
    assert empty.host.status.message == CLOSING_MESSAGE
    assert empty.host.status.messageColor != COLOR_TEXT_MUTED
    assert empty.host.closed is False


def test_what_draws_the_window_goes_with_it():
    """Else its pages go on drawing, and ask for things that are being taken apart."""
    from tests.qt.helpers import close, opened

    window, gone = opened(), []
    window.engine.destroyed.connect(lambda *_args: gone.append(True))
    close(window)
    assert gone
