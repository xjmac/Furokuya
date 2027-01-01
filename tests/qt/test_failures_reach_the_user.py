"""A failure is both a dialog and a footer line. A success is the footer line."""

from furokuya.qt.outcomes import tell
from furokuya.qt.theme import COLOR_ERROR, COLOR_SUCCESS

from tests.qt.helpers import find, seek, wait_until


def test_a_failure_is_a_dialog_and_a_footer_line(empty):
    tell(empty.host, None, "Could not patch Sample VN", "The patch stopped halfway.", worked=False)
    assert empty.host.status.message == "❌ The patch stopped halfway."
    assert empty.host.status.messageColor == COLOR_ERROR
    wait_until(lambda: seek(empty, "dialogTitle") is not None)
    assert find(empty, "dialogTitle").property("text") == "Could not patch Sample VN"
    assert find(empty, "dialogBody").property("text") == "The patch stopped halfway."
    assert empty.host.dialogs.top().level == "error"


def test_a_success_is_only_the_footer_line(empty):
    tell(empty.host, None, "Patched", "Sample VN was patched.", worked=True)
    assert empty.host.status.message == "✅ Sample VN was patched."
    assert empty.host.status.messageColor == COLOR_SUCCESS
    assert seek(empty, "dialogTitle") is None


def test_a_page_that_is_still_there_shows_the_result_itself(empty):
    shown = []
    tell(empty.host, lambda: shown.append(1), "Could not patch Sample VN", "It stopped.", worked=False)
    assert shown == [1]
    assert empty.host.status.message.startswith("❌ ")
    assert empty.host.dialogs.top() is None
