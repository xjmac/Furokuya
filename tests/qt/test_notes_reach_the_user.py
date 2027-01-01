"""Notes from a patch or a restore are shown."""

from furokuya.qt.outcomes import show_notes

from tests.qt.helpers import find, seek, wait_until


def test_moved_files_are_a_note(empty):
    show_notes(empty.host, {"notes": ["A copy of the saves is in /home/deck/saves."]})
    wait_until(lambda: seek(empty, "dialogTitle") is not None)
    assert find(empty, "dialogTitle").property("text") == "Please note"
    assert find(empty, "dialogBody").property("text") == "A copy of the saves is in /home/deck/saves."


def test_several_notes_are_one_message(empty):
    show_notes(empty.host, {"notes": ["The first file was moved.", "The second file was moved."]})
    wait_until(lambda: seek(empty, "dialogBody") is not None)
    text = find(empty, "dialogBody").property("text")
    assert "The first file was moved." in text
    assert "The second file was moved." in text


def test_nothing_is_said_when_there_is_no_note(empty):
    show_notes(empty.host, {"notes": []})
    show_notes(empty.host, {})
    assert seek(empty, "dialogTitle") is None
