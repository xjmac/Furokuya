"""The system's own file picker does not hold up the window, and presses made while it is open are lost."""

from unittest.mock import patch

import pytest

from tests._window import open_window, pump
from vnpatchmanager.controller_manager import ACTION_BACK, ACTION_DOWN, ACTION_SELECT
from vnpatchmanager.gui import dialogs


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        # A test window may never get the real focus, or lose it to another program.
        window._app_has_focus = lambda: True
        window.unbind_all("<FocusOut>")
        window._app_focused = True
        yield window


def press(app, *actions):
    """Like the pad's thread: the presses wait in the queue of the window."""
    for action in actions:
        app._gui_queue.put((app._handle_pad_action, (action,), {}))


@pytest.fixture
def picker(app, tmp_path):
    (tmp_path / "first").mkdir()
    answers = []
    dialog = dialogs.PathPicker(
        app, answers.append, title="Choose", roots=[("Places", tmp_path)], initial=tmp_path, allow_system=True
    )
    dialog.answers = answers
    names = [button.cget("text") for button in dialog.buttons]
    dialog.focus_index = len(dialog.items) + names.index("System picker…")
    return dialog


def test_presses_during_the_system_picker_are_lost_and_the_window_keeps_working(app, picker):
    before = picker.focus_index
    ran = []

    def native(**_kwargs):
        press(app, ACTION_BACK, ACTION_DOWN, ACTION_SELECT)
        app._gui_queue.put((ran.append, ("work of the window",), {}))
        pump(app, lambda: ran, 3)  # the native picker runs the event loop too
        return ""

    with patch("tkinter.filedialog.askdirectory", side_effect=native) as opened:
        press(app, ACTION_SELECT, ACTION_BACK)  # B comes before the picker is there
        pump(app, lambda: opened.called and not dialogs.native_dialog_active(app))
        for _ in range(20):
            app.update()
        opened.assert_called_once()
    assert ran and app._gui_queue.empty()
    assert picker.alive() and picker.focus_index == before and picker.answers == []
    press(app, ACTION_BACK)  # the pad works again
    pump(app, lambda: picker.focus_index != before or picker.cwd is None)


def test_the_folder_from_the_system_picker_is_used(app, picker, tmp_path):
    with patch("tkinter.filedialog.askdirectory", return_value=str(tmp_path / "first")):
        press(app, ACTION_SELECT)
        pump(app, lambda: picker.answers)
    assert picker.answers == [tmp_path / "first"] and not picker.alive()


def test_a_picker_closed_at_once_opens_no_system_picker(app, picker):
    with patch("tkinter.filedialog.askdirectory", return_value="") as native:
        picker.open_system_picker(dialogs.PICK_FOLDER)
        picker.open_system_picker(dialogs.PICK_FOLDER)  # a double click
        picker.cancel()
        pump(app, lambda: not dialogs.native_dialog_active(app))
        native.assert_not_called()
