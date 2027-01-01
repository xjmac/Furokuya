"""Closing while something runs: every kind of job is waited for, and what went wrong is read before the window goes."""

import threading
from unittest.mock import MagicMock

import pytest

from furokuya import luna, steam_guard, steam_launch_options, video_files
from furokuya.config_manager import ConfigManager
from furokuya.controller_manager import ACTION_BACK, ACTION_RIGHT, ACTION_SELECT
from furokuya.ipc_service import GAME_RUNNING_ERROR_CODE
from furokuya.qt import closing, jobs, steam_gate
from furokuya.qt.proton_choice import Place
from furokuya.qt.video_job import VideoJob
from tests._games import APP_ID, make_game
from tests.qt.helpers import wait_until
from tests.qt.test_patching import host, press, steam  # noqa: F401 - the fixture too

DONE = {"success": True, "logs": [], "message": "Done."}
KINDS = {
    "patch": DONE, "restore": DONE, "steam restore": DONE, "video fix": None, "luna install": {"version": "1"},
    "luna update": {"version": "1"}, "luna remove": {"removed": True}, "launch option": DONE, "waiting changes": (True, "ok"),
    "remove shortcut": (True, "Removed."), "side job": None,
}


class Held:
    """Stands for the real work, and waits until the test lets it go."""

    def __init__(self, result):
        self.release, self.result = threading.Event(), result

    def __call__(self, *_args, **_kwargs):
        assert self.release.wait(20)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def start(host, tmp_path, monkeypatch, kind, result):  # noqa: F811
    held = Held(result)
    game = steam(tmp_path / "SampleVN" if (tmp_path / "SampleVN").exists() else make_game(tmp_path))
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    if kind == "patch":
        host.service.apply_patch = held
        host.run_patch(game, {"steam_app_id": APP_ID}, backup="light")
    elif kind == "restore":
        host.service.restore_backup = held
        host.run_rollback(game)
    elif kind == "steam restore":
        host.service.restore_via_steam = held
        host.run_steam_restore(game)
    elif kind == "video fix":
        monkeypatch.setattr(video_files, "undo", held)
        VideoJob(host, Place(tmp_path, APP_ID, tmp_path, tmp_path), "Sample VN", lambda _how: None).undo()
    elif kind in ("luna install", "luna update"):
        monkeypatch.setattr(luna, "install_luna", held)
        monkeypatch.setattr(luna, "update_luna", held)
        (host.run_luna_install if kind == "luna install" else host.run_luna_update)()
    elif kind == "luna remove":
        monkeypatch.setattr(luna, "remove_luna", held)
        host.run_luna_remove(wipe_userconfig=False)
    elif kind == "launch option":
        monkeypatch.setattr(steam_launch_options, "apply_luna_launch_option", held)
        host.run_luna_steam_option(APP_ID, game, False)
    elif kind == "waiting changes":
        monkeypatch.setattr(steam_guard, "default_handlers", lambda *_a: {"clear_luna": held})
        steam_guard.queue_change({"kind": "clear_luna", "wrapper_path": "/w/luna-launch"})
        host._apply_pending_steam_changes()
    elif kind == "remove shortcut":
        monkeypatch.setattr(host.non_steam_manager, "remove_non_steam_game", held)
        host.run_remove_non_steam("5", {"name": "Sample VN"})
    else:
        over = closing.start_side_job(host, "Saving the cover of Sample VN")
        held.release.set = lambda set_it=held.release.set: (set_it(), over())
    assert jobs.running(host), kind
    return held


def body(host) -> str:  # noqa: F811
    return host.dialogs.top().body


@pytest.mark.parametrize("kind", list(KINDS))
def test_closing_waits_for_every_kind_of_job(host, tmp_path, monkeypatch, kind):  # noqa: F811
    held = start(host, tmp_path, monkeypatch, kind, KINDS[kind])
    host.requestClose()
    dialog = host.dialogs.top()
    assert dialog.title == "A job is still running"
    assert dialog.body.split("\n")[0] and "Furokuya is changing something" not in dialog.body  # it names the job
    press(host, ACTION_RIGHT, ACTION_SELECT)
    assert not host.closed and host.status.message == jobs.CLOSING_MESSAGE
    held.release.set()
    wait_until(lambda: host.closed)


@pytest.mark.parametrize("answer", [ACTION_SELECT, ACTION_BACK])
def test_keep_open_is_the_default(host, tmp_path, monkeypatch, answer):  # noqa: F811
    held = start(host, tmp_path, monkeypatch, "patch", DONE)
    host.requestClose()
    press(host, answer)
    assert host.dialogs.top() is None
    held.release.set()
    wait_until(lambda: not jobs.busy(host))
    assert not host.closed and host.status.message == "Patched Sample VN."


def test_nothing_new_starts_before_the_window_closes(host, tmp_path, monkeypatch):  # noqa: F811
    held = start(host, tmp_path, monkeypatch, "side job", None)
    closing.plan_close(host)
    scans, patched = [], MagicMock()
    monkeypatch.setattr(host, "refresh_data", lambda **_kw: scans.append(1))
    host.service.apply_patch = patched
    game = steam(tmp_path / "SampleVN")
    for action in (
        host.manual_scan,
        lambda: host.run_patch(game, {"steam_app_id": APP_ID}),
        host.run_luna_install,
        lambda: host.run_luna_steam_option(APP_ID, game, False),
    ):
        host.lbl_status.configure(text="")
        action()
        assert host.status.message == jobs.CLOSING_MESSAGE
    assert scans == [] and not patched.called and not jobs.busy(host)
    held.release.set()
    wait_until(lambda: host.closed)


@pytest.mark.parametrize("kind", ["patch", "restore", "luna install", "launch option", "remove shortcut"])
def test_a_failed_job_keeps_the_window_open(host, tmp_path, monkeypatch, kind):  # noqa: F811
    held = start(host, tmp_path, monkeypatch, kind, RuntimeError("Broken"))
    closing.plan_close(host)
    held.release.set()
    wait_until(lambda: not jobs.running(host) and host._gui_queue.empty())
    assert not host.closed and not jobs.closing(host)


def test_a_refusal_keeps_the_window_open_for_the_answer(host, tmp_path, monkeypatch):  # noqa: F811
    refused = {"success": False, "error_code": GAME_RUNNING_ERROR_CODE, "error": "Sample VN is running.", "logs": []}
    held = start(host, tmp_path, monkeypatch, "patch", refused)
    closing.plan_close(host)
    held.release.set()
    wait_until(lambda: host.dialogs.top() is not None)
    assert host.dialogs.top().title == "Close the game first"
    press(host, ACTION_SELECT)
    wait_until(lambda: not jobs.running(host))
    assert not host.closed and not jobs.closing(host)


def test_notes_about_moved_files_are_read_before_the_window_closes(host, tmp_path, monkeypatch):  # noqa: F811
    held = start(host, tmp_path, monkeypatch, "restore", {**DONE, "notes": ["config.ini was moved."]})
    closing.plan_close(host)
    held.release.set()
    wait_until(lambda: host.dialogs.top() is not None and not jobs.running(host))
    assert "config.ini was moved." in body(host) and not host.closed
    press(host, ACTION_SELECT)
    wait_until(lambda: host.closed)


def test_the_library_can_be_used_while_closing_is_planned(host, tmp_path, monkeypatch):  # noqa: F811
    held = start(host, tmp_path, monkeypatch, "patch", DONE)
    closing.plan_close(host)
    game = steam(tmp_path, vndb={}, status_info={"status_word": "Clean", "is_installed": True, "vn_info": {}})
    host.library.populate({"900009": game})
    host.library.press_card("900009")
    assert host.pages.gameOpen
    held.release.set()
    wait_until(lambda: host.closed)


@pytest.fixture
def waiting(host, monkeypatch):  # noqa: F811
    """Steam is asked to exit for a change, and takes its time."""
    release, applied, cancelled = threading.Event(), [], []
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: not release.is_set())
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    monkeypatch.setattr(steam_guard, "shutdown_steam", lambda *_a, **_kw: (release.wait(20), "Steam exited."))
    steam_gate.gate_steam_write(
        host, {"kind": "remove_shortcut", "app_id": "5"}, lambda: applied.append(1), action="Removing this shortcut",
        on_cancel=lambda: cancelled.append(1),
    )
    host.dialogs.top().press(steam_gate.EXIT_STEAM_BUTTON)
    host.release, host.applied, host.cancelled = release, applied, cancelled
    yield host
    release.set()


def test_closing_names_the_steam_change_that_would_be_lost(waiting):
    waiting.requestClose()
    assert "Removing this shortcut" in body(waiting) and "not made" in body(waiting)
    press(waiting, ACTION_SELECT)  # Keep open
    assert not waiting.closed and steam_gate.steam_wait_active(waiting)
    waiting.requestClose()
    waiting.dialogs.top().press("Close without it")
    wait_until(lambda: waiting.closed)
    assert (waiting.cancelled, waiting.applied) == ([1], [])


def test_steam_exits_while_the_question_is_open(waiting):
    waiting.requestClose()
    question = waiting.dialogs.top()
    waiting.release.set()
    wait_until(lambda: waiting.applied)
    question.press("Close without it")  # too late: it is done, so nothing is lost
    wait_until(lambda: waiting.closed)
    assert waiting.cancelled == []


@pytest.mark.parametrize("fails", [False, True])
def test_a_typed_key_is_saved_before_the_window_closes(host, tmp_path, monkeypatch, fails):  # noqa: F811
    held = start(host, tmp_path, monkeypatch, "patch", DONE)
    closing.plan_close(host)
    host._open_settings("artwork")
    host._settings_page.typed("key", "abc")
    if fails:
        monkeypatch.setattr(host.config_manager, "save_config", lambda **_kw: False)
    held.release.set()
    wait_until(lambda: host.closed or host.dialogs.top() is not None)
    assert host.closed is not fails
    if fails:
        assert not jobs.closing(host) and "could not be saved" in body(host)
        host.dialogs.top().press("OK")
    else:
        assert ConfigManager().config["steamgriddb_api_key"] == "abc"
