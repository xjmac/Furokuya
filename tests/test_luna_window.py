"""What the window says about LunaTranslator: before a removal, after an update, and when a launch goes without it."""

import subprocess

import customtkinter as ctk
import pytest

from tests._window import APP_ID, make_game, open_window, pump
from vnpatchmanager import luna
from vnpatchmanager.gui import dialogs


@pytest.fixture
def app():
    with open_window() as window:
        yield window


def _shown_text(app) -> str:
    """The text of the one open dialog."""
    pump(app, lambda: dialogs.open_dialogs(app))
    (dialog,) = dialogs.open_dialogs(app)
    widgets, texts = [dialog.card], []
    while widgets:
        widget = widgets.pop()
        widgets += widget.winfo_children()
        if isinstance(widget, ctk.CTkLabel):
            texts.append(str(widget.cget("text")))
    return "\n".join(texts)


def test_the_removal_dialog_says_that_the_history_is_deleted_too(app, monkeypatch):
    shown = []
    monkeypatch.setattr(dialogs, "confirm", lambda _app, _title, _body, answer, **_kw: answer(True))
    monkeypatch.setattr(dialogs, "choose", lambda _app, _title, body, *_a, **_kw: shown.append(body))
    app._luna_remove_clicked()
    (body,) = shown
    assert "userconfig and cache" in body
    assert '"Delete settings" also deletes the translation history' in body


@pytest.mark.parametrize("action", ["update", "removal"])
def test_settings_that_were_found_are_named_in_a_dialog(app, monkeypatch, action):
    result = {"version": "v2", "removed": True, "notes": ["/home/user/found has other settings."]}
    monkeypatch.setattr(luna, "update_luna", lambda **_kw: result)
    monkeypatch.setattr(luna, "remove_luna", lambda **_kw: result)
    monkeypatch.setattr(luna, "luna_is_running", lambda *_a: False)
    app.run_luna_update() if action == "update" else app.run_luna_remove(wipe_userconfig=False)
    assert "/home/user/found has other settings." in _shown_text(app)


@pytest.mark.parametrize("code, reason", [(23, "protontricks-launch was not found"), (24, "did not start within 20 minutes")])
def test_the_window_says_why_a_game_runs_without_luna(app, tmp_path, monkeypatch, code, reason):
    started = []

    def launch(*_args):
        started.append(subprocess.Popen(["sh", "-c", f"read _; exit {code}"], stdin=subprocess.PIPE))
        return started[0]

    monkeypatch.setattr(luna, "launch_disabled_reason", lambda *_a: "")
    monkeypatch.setattr(luna, "launch_game_with_luna", launch)
    app.run_luna_launch(APP_ID, make_game(tmp_path))
    # The window works on while the wrapper waits for the game.
    pump(app, lambda: "Launching Sample VN" in app.lbl_status.cget("text"))
    assert not dialogs.open_dialogs(app) and not app._luna_launching
    started[0].stdin.close()
    text = _shown_text(app)
    assert reason in text and "Sample VN" in text
    assert reason in app.lbl_status.cget("text")


@pytest.mark.parametrize("code", [0, 143])
def test_nothing_is_said_after_a_normal_end(app, tmp_path, monkeypatch, code):
    process = subprocess.Popen(["sh", "-c", f"exit {code}"])
    monkeypatch.setattr(luna, "launch_disabled_reason", lambda *_a: "")
    monkeypatch.setattr(luna, "launch_game_with_luna", lambda *_a: process)
    app.run_luna_launch(APP_ID, make_game(tmp_path))
    pump(app, lambda: process.returncode is not None and "Launching" in app.lbl_status.cget("text"))
    app.update()
    assert not dialogs.open_dialogs(app)
