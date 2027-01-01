"""The status line: where a message goes, how long it stays, and the button beside a problem."""

from furokuya.qt.theme import COLOR_ERROR, COLOR_WARNING
from furokuya.scan_status import FAILED, ScanStatus
from furokuya.qt.status import STATUS_MS

from tests.qt.helpers import click, find, resize, wait_until


def test_the_line_uses_the_gap_beside_the_hints(empty):
    resize(empty, 1280, 800)
    text = find(empty, "statusText")
    pills = find(empty, "hintPills")
    wait_until(lambda: pills.implicitWidth() > 50 and pills.width() >= pills.implicitWidth() - 1)
    wait_until(lambda: text.width() > 50 and 1 < empty.host.status._measured <= text.width() + 1)


def test_a_line_that_does_not_fit_moves_up_and_a_short_one_stays(empty):
    empty.host.status.noteRoom(80)
    empty.host.set_notice("Hi")
    assert empty.host.status.barText == "Hi"
    assert empty.host.status.stripVisible is False
    empty.host.set_notice("This sentence is far too long for eighty pixels beside the hints.")
    assert empty.host.status.stripVisible is True
    assert empty.host.status.barText == ""
    assert empty.host.status.stripAction == ""


def test_a_warning_moves_up_and_stays_when_the_time_runs_out(empty):
    empty.host.set_notice("Saved Sample VN.")
    timer = empty.host.status._timer
    assert timer.isActive()
    assert timer.interval() == STATUS_MS
    empty.host.status._time_is_up()
    assert empty.host.status.message == ""

    empty.host.set_notice("The patch failed.", COLOR_WARNING)
    assert empty.host.status.stripVisible is True
    assert empty.host.status.stripAction == "Dismiss"
    assert empty.host.status.barText == ""
    empty.host.status._time_is_up()
    assert empty.host.status.message == "The patch failed."
    assert empty.host.status.stripVisible is True


def test_a_busy_line_stays_in_the_bar_and_is_cut_short(empty):
    empty.host._scan_running = True
    empty.host.status.noteRoom(40)
    empty.host.set_notice("Looking through the patch folder for Sample VN")
    assert empty.host.status.stripVisible is False
    assert empty.host.status.barText.endswith("…")
    assert empty.host.status.barText != "Looking through the patch folder for Sample VN"
    empty.host.status._time_is_up()
    assert empty.host.status._timer.isActive()
    assert empty.host.status.message.startswith("Looking")


def test_a_missing_patch_folder_offers_settings(empty):
    message = "The patch folder was not found."
    empty.host.repo.scan_status = ScanStatus(state=FAILED, message=message)
    empty.host.set_notice(message + " What was known is kept.", COLOR_ERROR)
    assert empty.host.status.stripAction == "Open Settings"
    empty.host.status.press_action()
    wait_until(lambda: empty.host.pages.settingsOpen)
    empty.host.set_notice("Settings could not be saved.", COLOR_ERROR)
    assert empty.host.status.stripAction == "Dismiss"


def test_dismiss_does_not_leave_the_focus_on_a_strip_that_has_gone(empty):
    empty.host._config_text = "Settings file was damaged. A backup was loaded."
    empty.host._config_shown = True
    empty.host.configChanged.emit()
    button = find(empty, "configDismiss")
    wait_until(lambda: button.isVisible())
    button.forceActiveFocus()
    wait_until(lambda: empty.window.activeFocusItem() is button)
    click(button)
    wait_until(lambda: empty.host.configShown is False)
    focused = empty.window.activeFocusItem()
    assert focused is not button
    assert focused is find(empty, "libraryFocus")
