"""Closing the window never cuts a job off, and never hides that one failed."""

import os
import signal
import subprocess
import sys
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from tests._isolation import has_display
from tests._window import APP_ID, body, footer, is_open, make_game, only_dialog, open_window, pump, show_library
from vnpatchmanager import luna, steam_guard, steam_launch_options
from vnpatchmanager.config_manager import ConfigManager
from vnpatchmanager.controller_manager import ACTION_BACK, ACTION_RIGHT, ACTION_SELECT
from vnpatchmanager.gui import closing, dialogs, jobs, steam_gate
from vnpatchmanager.gui.modals.artwork_browser import show_artwork_browser_modal
from vnpatchmanager.gui.modals.non_steam_modal import show_add_non_steam_modal
from vnpatchmanager.ipc_service import GAME_RUNNING_ERROR_CODE

DONE = {"success": True, "logs": [], "message": "Done."}


@pytest.fixture
def app(temp_config_dir, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    with open_window() as window:
        window.service.apply_patch = MagicMock(return_value=DONE)
        yield window


class Held:
    """A stand-in for the real work: it waits until the test lets it go."""

    def __init__(self, result=None):
        self.started, self.release, self.result = threading.Event(), threading.Event(), result

    def __call__(self, *_args, **_kwargs):
        self.started.set()
        assert self.release.wait(20)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def press_close(app):
    """What the window manager does when the user presses X."""
    app.tk.eval(app.protocol("WM_DELETE_WINDOW"))


def start(app, tmp_path, monkeypatch, kind, result=None):
    """Start a job of this kind. Returns the work it is held up in."""
    game = make_game(tmp_path, word="Patched")
    held = Held(result)
    if kind == "patch":
        app.service.apply_patch = held
        app.run_patch(game, {"steam_app_id": APP_ID})
    elif kind == "restore":
        app.service.restore_backup = held
        app.run_rollback(game)
    elif kind == "steam restore":
        app.service.restore_via_steam = held
        app.run_steam_restore(game)
    elif kind == "video fix":
        app.service.fix_codecs = held
        app.run_fix_video(APP_ID, game)
    elif kind in ("luna install", "luna update"):
        monkeypatch.setattr(luna, "install_luna", held)
        monkeypatch.setattr(luna, "update_luna", held)
        (app.run_luna_install if kind == "luna install" else app.run_luna_update)()
    elif kind == "luna remove":
        monkeypatch.setattr(luna, "remove_luna", held)
        app.run_luna_remove(wipe_userconfig=False)
    elif kind == "launch option":
        monkeypatch.setattr(steam_launch_options, "apply_luna_launch_option", held)
        app.run_luna_steam_option(APP_ID, game, False)
    elif kind == "waiting changes":
        monkeypatch.setattr(steam_guard, "default_handlers", lambda *_a: {"clear_luna": held})
        steam_guard.queue_change({"kind": "clear_luna", "wrapper_path": "/w/luna-launch"})
        app._apply_pending_steam_changes()
    elif kind == "remove shortcut":
        app.non_steam_manager.remove_non_steam_game = held
        app.run_remove_non_steam("5", {"name": "Sample VN"})
    elif kind == "add shortcut":
        (tmp_path / f"game_{APP_ID}" / "game.exe").write_bytes(b"MZ")
        app.non_steam_manager.register_non_steam_game = held
        app.non_steam_manager.equal_executables = lambda _path: []
        app.non_steam_manager.find_same_name_shortcuts = lambda *_a: []
        modal = show_add_non_steam_modal(app)
        modal._entry_path.insert(0, game["path"])
        modal._entry_title.insert(0, "Sample VN")
        modal._on_register()
    else:
        assert kind == "artwork"
        app.cover_manager.download_and_set_specific_asset = held
        app._banner_widgets = {}
        show_artwork_browser_modal(app, APP_ID, game)._apply_selected_asset("https://art.example/a.png", "hero")
    pump(app, held.started.is_set)
    return held


RESULTS = {
    "patch": DONE, "restore": DONE, "steam restore": DONE, "video fix": DONE,
    "luna install": {"version": "1"}, "luna update": {"version": "1"}, "luna remove": None,
    "launch option": DONE, "waiting changes": (True, ""), "remove shortcut": (True, "Removed"),
    "add shortcut": (True, "Added", {}), "artwork": True,
}


@pytest.mark.parametrize("kind", RESULTS)
def test_closing_waits_for_every_kind_of_job(app, tmp_path, monkeypatch, kind):
    held = start(app, tmp_path, monkeypatch, kind, RESULTS[kind])

    press_close(app)
    dialog = only_dialog(app)
    assert dialog.title == "A job is still running"
    assert dialog.button_texts() == ["Keep open", "Close when finished"]
    # The dialog names the job. Keep open has the focus.
    assert len(body(dialog).split("\n")[0]) > len(dialog.title) + 5
    app._handle_controller_action(ACTION_RIGHT)
    app._handle_controller_action(ACTION_SELECT)
    assert is_open(app) and footer(app) == jobs.CLOSING_MESSAGE

    held.release.set()
    pump(app, lambda: not is_open(app))


def test_an_idle_window_closes_at_once(app):
    press_close(app)
    assert not is_open(app)


@pytest.mark.parametrize("answer", [ACTION_SELECT, ACTION_BACK])
def test_keep_open_is_the_default(app, tmp_path, monkeypatch, answer):
    held = start(app, tmp_path, monkeypatch, "patch", DONE)
    press_close(app)
    app._handle_controller_action(answer)
    assert dialogs.open_dialogs(app) == []
    held.release.set()
    pump(app, lambda: not jobs.busy(app))
    assert is_open(app) and footer(app) == "Patched Sample VN."


def test_a_second_close_shows_the_choice_again(app, tmp_path, monkeypatch):
    held = start(app, tmp_path, monkeypatch, "patch", DONE)
    press_close(app)
    press_close(app)  # while the question is open: still one question
    only_dialog(app).press("Close when finished")
    press_close(app)
    assert "VNPM closes when this is done" in body(only_dialog(app))
    app._handle_controller_action(ACTION_BACK)  # B leaves the plan as it is
    assert jobs.closing(app)
    press_close(app)
    only_dialog(app).press("Keep open")
    assert not jobs.closing(app)
    held.release.set()
    pump(app, lambda: not jobs.busy(app))
    assert is_open(app)


def test_nothing_new_starts_before_the_window_closes(app, tmp_path, monkeypatch):
    held = start(app, tmp_path, monkeypatch, "artwork", True)
    closing.plan_close(app)
    with patch.object(app, "refresh_data") as scan:
        for action in (
            app.manual_scan,
            lambda: app.run_patch(make_game(tmp_path), {"steam_app_id": APP_ID}),
            app.run_luna_install,
            lambda: app.run_luna_steam_option(APP_ID, make_game(tmp_path), False),
        ):
            app.lbl_status.configure(text="")
            action()
            assert footer(app) == jobs.CLOSING_MESSAGE
    scan.assert_not_called()
    app.service.apply_patch.assert_not_called()
    assert not jobs.busy(app)
    held.release.set()
    pump(app, lambda: not is_open(app))


FAILURES = {
    "patch": RuntimeError("Disk full"), "restore": RuntimeError("Disk full"), "steam restore": RuntimeError("Disk full"),
    "video fix": RuntimeError("Disk full"), "luna install": RuntimeError("Disk full"),
    "luna remove": RuntimeError("Disk full"), "launch option": RuntimeError("Disk full"),
    "remove shortcut": (False, "Disk full"), "add shortcut": (False, "Disk full", {}), "artwork": RuntimeError("Disk full"),
}


@pytest.mark.parametrize("kind", FAILURES)
def test_a_failed_job_keeps_the_window_open(app, tmp_path, monkeypatch, kind):
    held = start(app, tmp_path, monkeypatch, kind, FAILURES[kind])
    closing.plan_close(app)
    held.release.set()
    pump(app, lambda: not jobs.running(app))
    pump(app, app._gui_queue.empty)
    assert is_open(app) and not jobs.closing(app)


def test_a_refusal_keeps_the_window_open_for_the_answer(app, tmp_path, monkeypatch):
    refused = {"success": False, "error_code": GAME_RUNNING_ERROR_CODE, "error": "Sample VN is running.", "logs": []}
    held = start(app, tmp_path, monkeypatch, "patch", refused)
    closing.plan_close(app)
    held.release.set()
    pump(app, lambda: dialogs.open_dialogs(app))
    assert only_dialog(app).title == "Close the game first"
    app._handle_controller_action(ACTION_SELECT)
    pump(app, lambda: not jobs.running(app))
    assert is_open(app) and not jobs.closing(app)


def test_notes_about_moved_files_are_read_before_the_window_closes(app, tmp_path, monkeypatch):
    held = start(app, tmp_path, monkeypatch, "restore", {**DONE, "notes": ["config.ini was moved."]})
    closing.plan_close(app)
    held.release.set()
    pump(app, lambda: dialogs.open_dialogs(app) and not jobs.running(app))
    assert "config.ini was moved." in body(only_dialog(app))
    app._handle_controller_action(ACTION_SELECT)
    pump(app, lambda: not is_open(app))


# ------------------------------------------------------------ waiting for Steam


@pytest.fixture
def waiting(app, monkeypatch):
    """A change that waits until Steam has exited. Holds what was done with it."""
    held = Held((True, "Steam has exited."))
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    monkeypatch.setattr(steam_guard, "shutdown_steam", held)
    held.applied, held.cancelled = [], []
    steam_gate.gate_steam_write(
        app, {"kind": "clear_luna", "wrapper_path": "/w"}, lambda: held.applied.append(1),
        action="Removing this shortcut", on_cancel=lambda: held.cancelled.append(1),
    )
    only_dialog(app).press(steam_gate.EXIT_STEAM_BUTTON)
    pump(app, held.started.is_set)
    yield held
    held.release.set()


def test_closing_names_the_steam_change_that_would_be_lost(app, waiting):
    press_close(app)
    question = dialogs.open_dialogs(app)[-1]
    assert "Removing this shortcut" in body(question) and "not made" in body(question)
    app._handle_controller_action(ACTION_SELECT)  # Keep open
    assert is_open(app) and steam_gate.steam_wait_active(app)

    press_close(app)
    dialogs.open_dialogs(app)[-1].press("Close without it")
    assert not is_open(app)
    assert waiting.cancelled == [1] and waiting.applied == []


def test_steam_exits_while_the_question_is_open(app, waiting):
    press_close(app)
    question = dialogs.open_dialogs(app)[-1]
    waiting.release.set()
    pump(app, lambda: waiting.applied)
    question.press("Close without it")  # too late: it is done, so nothing is lost
    assert waiting.cancelled == [] and not is_open(app)


# ------------------------------------------------------------ signals


@pytest.fixture
def signals(app):
    restore = closing.close_on_signals(app)
    yield
    restore()


def test_a_signal_lets_the_job_finish(app, tmp_path, monkeypatch, signals):
    held = start(app, tmp_path, monkeypatch, "patch", DONE)
    os.kill(os.getpid(), signal.SIGTERM)
    pump(app, lambda: jobs.closing(app))
    assert is_open(app) and dialogs.open_dialogs(app) == []
    held.release.set()
    pump(app, lambda: not is_open(app))


def test_a_signal_closes_an_idle_window(app, signals):
    os.kill(os.getpid(), signal.SIGHUP)
    pump(app, lambda: not is_open(app))


WAITING_PROCESS = """
import sys, tkinter, types
from vnpatchmanager.gui import closing
app = tkinter.Tk()
app.lbl_status = types.SimpleNamespace(configure=lambda **_kw: None)
app._mutation_in_flight = True  # a job that never ends
closing.close_on_signals(app)
def poll():
    if closing.jobs.closing(app) and not hasattr(app, "told"):
        app.told = print("planned", flush=True)
    app.after(10, poll)
poll()
print("ready", flush=True)
app.mainloop()
"""


@pytest.fixture
def waiting_process():
    """A process whose window waits for a job. A signal that ends it would end the tests too."""
    if not has_display():
        pytest.skip("no display; this process opens a window")
    process = subprocess.Popen([sys.executable, "-c", WAITING_PROCESS], stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline() == "ready\n"
        yield process
    finally:
        process.kill()
        process.communicate()


@pytest.mark.parametrize(
    "together",
    [(signal.SIGTERM, signal.SIGHUP), (signal.SIGHUP, signal.SIGTERM), (signal.SIGTERM, signal.SIGTERM)],
)
def test_signals_that_come_together_are_one_request(waiting_process, together):
    for signum in together:  # what systemd sends at a logout
        waiting_process.send_signal(signum)
    assert waiting_process.stdout.readline() == "planned\n"
    with pytest.raises(subprocess.TimeoutExpired):
        waiting_process.wait(0.3)


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_deliberate_second_signal_ends_vnpm_at_once(waiting_process, signum):
    waiting_process.send_signal(signum)
    assert waiting_process.stdout.readline() == "planned\n"
    time.sleep(closing.SECOND_SIGNAL_AFTER_S + 0.1)
    waiting_process.send_signal(signal.SIGHUP)  # a closed terminal is never the second one
    with pytest.raises(subprocess.TimeoutExpired):
        waiting_process.wait(0.2)
    waiting_process.send_signal(signum)
    assert waiting_process.wait(5) == -signum


@pytest.mark.parametrize("planned_again", [False, True])
@pytest.mark.parametrize("withdrawn_by", ["the user", "a failure"])
def test_a_signal_after_a_withdrawn_close_waits_for_the_next_job(
    app, tmp_path, monkeypatch, signals, withdrawn_by, planned_again
):
    ended = []
    monkeypatch.setattr(signal, "raise_signal", ended.append)
    held = start(app, tmp_path, monkeypatch, "patch", DONE if withdrawn_by == "the user" else RuntimeError("Broken"))
    os.kill(os.getpid(), signal.SIGTERM)
    pump(app, lambda: jobs.closing(app))
    if withdrawn_by == "the user":
        press_close(app)
        only_dialog(app).press("Keep open")
    held.release.set()
    pump(app, lambda: not jobs.running(app))
    app.update()
    assert is_open(app) and not jobs.closing(app)
    for dialog in dialogs.open_dialogs(app):
        dialog.close()
    pump(app, lambda: not app._rescan_pending)  # the next job may start

    monkeypatch.setattr(closing, "SECOND_SIGNAL_AFTER_S", 0)  # as if much time had passed
    held = start(app, tmp_path, monkeypatch, "restore", DONE)
    if planned_again:
        closing.plan_close(app)
    os.kill(os.getpid(), signal.SIGTERM)
    pump(app, lambda: jobs.closing(app) or ended)
    app.update()
    assert is_open(app) and ended == []
    held.release.set()
    pump(app, lambda: not is_open(app))


def test_the_library_can_be_used_while_closing_is_planned(app, tmp_path, monkeypatch):
    game = make_game(tmp_path)
    show_library(app, {APP_ID: game})
    held = start(app, tmp_path, monkeypatch, "patch", DONE)
    closing.plan_close(app)
    assert app.open_game_detail(APP_ID, game) is not None
    held.release.set()
    pump(app, lambda: not is_open(app))


# ------------------------------------------------------------ unsaved settings


@pytest.fixture
def edited(app):
    """Settings is open with an API key that is not saved."""
    app.refresh_data = MagicMock()
    app._open_settings()
    app.entry_sgdb_key.insert(0, "abc")
    return app


def stored_key(_app):
    return ConfigManager().config["steamgriddb_api_key"]


@pytest.mark.parametrize("answer, key", [("Save", "abc"), ("Discard", "")])
def test_closing_asks_about_unsaved_settings(edited, answer, key):
    press_close(edited)
    dialog = only_dialog(edited)
    assert dialog.title == "Unsaved settings" and dialog.button_texts() == ["Save", "Discard", "Keep editing"]
    dialog.press(answer)
    assert not is_open(edited) and stored_key(edited) == key


def test_keep_editing_keeps_the_window_and_the_text(edited):
    press_close(edited)
    press_close(edited)  # still one question
    edited._handle_controller_action(ACTION_BACK)
    assert is_open(edited) and edited._settings_open and edited.entry_sgdb_key.get() == "abc"
    press_close(edited)
    assert only_dialog(edited).title == "Unsaved settings"


def test_the_question_of_leaving_settings_is_taken_over(edited):
    edited._request_close_settings()
    press_close(edited)
    only_dialog(edited).press("Discard")
    assert not is_open(edited)


@pytest.mark.parametrize("answer, key, opens", [("Save", "abc", True), ("Discard", "", True), ("Keep editing", "", False)])
@pytest.mark.parametrize("way", ["open_game_detail", "card button"])
def test_a_game_beside_settings_asks_about_unsaved_settings(edited, tmp_path, way, answer, key, opens):
    game = make_game(tmp_path)
    if way == "open_game_detail":
        edited.open_game_detail(APP_ID, game)
    else:
        edited._run_card_primary(APP_ID, game)
    assert edited._settings_open and edited._game_page is None
    only_dialog(edited).press(answer)
    assert (edited._game_page is not None) is opens and edited._settings_open is not opens
    assert stored_key(edited) == key and edited.entry_sgdb_key.get() == ("" if answer == "Discard" else "abc")


def test_settings_without_edits_or_closed_ask_nothing(app):
    app._open_settings()
    press_close(app)
    assert not is_open(app)


def test_a_save_that_fails_keeps_the_window_open(edited):
    press_close(edited)
    with patch.object(edited.config_manager, "save_config", return_value=False):
        only_dialog(edited).press("Save")
    assert is_open(edited) and "could not be saved" in body(only_dialog(edited))


def test_settings_come_before_the_running_job(edited, tmp_path, monkeypatch):
    held = start(edited, tmp_path, monkeypatch, "patch", DONE)
    press_close(edited)
    only_dialog(edited).press("Save")
    assert only_dialog(edited).title == "A job is still running"
    only_dialog(edited).press("Close when finished")
    held.release.set()
    pump(edited, lambda: not is_open(edited))
    assert stored_key(edited) == "abc"


def test_settings_come_before_the_steam_change(app, waiting):
    app._open_settings()
    app.entry_sgdb_key.insert(0, "abc")
    press_close(app)
    dialogs.open_dialogs(app)[-1].press("Keep editing")
    assert steam_gate.steam_wait_active(app) and waiting.cancelled == []
    press_close(app)
    dialogs.open_dialogs(app)[-1].press("Discard")
    question = dialogs.open_dialogs(app)[-1]
    assert question.title == "A Steam change is not done yet"
    question.press("Close without it")
    assert not is_open(app)


@pytest.mark.parametrize("answer, stays", [("Save", False), ("Discard", False), ("Keep editing", True)])
def test_edits_typed_while_a_close_is_planned_are_asked_about(app, tmp_path, monkeypatch, answer, stays):
    app.refresh_data = MagicMock()
    held = start(app, tmp_path, monkeypatch, "patch", DONE)
    closing.plan_close(app)
    app._open_settings()
    app.entry_sgdb_key.insert(0, "abc")
    held.release.set()
    pump(app, lambda: dialogs.open_dialogs(app))
    only_dialog(app).press(answer)
    assert is_open(app) is stays
    if stays:
        assert not jobs.closing(app) and app.entry_sgdb_key.get() == "abc"


def test_a_signal_does_not_ask_about_settings(edited, signals):
    press_close(edited)  # not even when the question is open already
    os.kill(os.getpid(), signal.SIGTERM)
    pump(edited, lambda: not is_open(edited))


@pytest.mark.parametrize("asked", [False, True])
def test_a_signal_waits_for_the_job_only(edited, tmp_path, monkeypatch, signals, asked):
    held = start(edited, tmp_path, monkeypatch, "patch", DONE)
    if asked:
        press_close(edited)
    os.kill(os.getpid(), signal.SIGTERM)
    pump(edited, lambda: jobs.closing(edited))
    edited._request_close_settings()
    held.release.set()
    pump(edited, lambda: not is_open(edited))
