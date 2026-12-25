"""A waiting Steam change stays queued until it worked or failed for good, and a failure is always shown."""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import vdf

from vnpatchmanager import steam_files, steam_guard
from vnpatchmanager.gui import steam_gate
from vnpatchmanager.gui.app_window import VNPatchManagerApp
from vnpatchmanager.ipc_service import IPCServer, VNPMClient, VNPMService
from vnpatchmanager.non_steam_manager import NonSteamManager

REPO = Path(__file__).resolve().parent.parent
CLEAR = {"kind": "clear_luna", "wrapper_path": "/w/luna-launch"}


def _luna(app_id: str) -> dict:
    return {"kind": "luna_option", "app_id": app_id, "enabled": False, "wrapper_path": "/w/luna-launch"}


@pytest.fixture
def steam(monkeypatch):
    state = SimpleNamespace(running=False)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: state.running)
    return state


def _queued() -> list:
    return [change.get("app_id") or change["kind"] for change in steam_guard.load_pending()]


def _apply(handler) -> dict:
    return steam_guard.apply_pending_changes(handlers={kind: handler for kind in steam_guard.CHANGE_KINDS})


def test_a_change_is_in_the_queue_while_it_is_tried(steam):
    steam_guard.queue_change(_luna("1"))
    steam_guard.queue_change(_luna("2"))
    seen = []
    summary = _apply(lambda change: (seen.append((change["app_id"], _queued())), (True, "done"))[1])
    assert seen == [("1", ["1", "2"]), ("2", ["2"])]
    assert [item["message"] for item in summary["applied"]] == ["done", "done"] and _queued() == []


@pytest.mark.parametrize("message", [steam_guard.STEAM_RUNNING_MESSAGE, f"Refused. {steam_files.FILE_CHANGED_MESSAGE}"])
def test_steam_starting_in_the_middle_never_loses_a_change(steam, message):
    for app_id in ("1", "2", "3"):
        steam_guard.queue_change(_luna(app_id))
    tried = []

    def handler(change):
        tried.append(change["app_id"])
        return (True, "") if change["app_id"] == "1" else (False, message)

    summary = _apply(handler)
    assert tried == ["1", "2"], "what comes after it waits too, so the order stays"
    assert len(summary["applied"]) == 1 and summary["failed"] == [] and summary["pending"] == 2
    assert [item["reason"] for item in summary["waiting"]] == [message]
    assert summary["steam_running"] is (message == steam_guard.STEAM_RUNNING_MESSAGE)
    assert _queued() == ["2", "3"] and steam_guard.load_failures() == []
    assert len(_apply(lambda change: (True, ""))["applied"]) == 2


def test_steam_is_checked_between_two_changes(steam):
    for app_id in ("1", "2"):
        steam_guard.queue_change(_luna(app_id))

    def handler(change):
        steam.running = True
        return True, ""

    summary = _apply(handler)
    assert len(summary["applied"]) == 1 and summary["steam_running"] is True and _queued() == ["2"]


def test_a_final_failure_is_dropped_and_kept_as_a_notice(steam):
    for app_id in ("1", "2", "3"):
        steam_guard.queue_change(_luna(app_id))

    def handler(change):
        if change["app_id"] == "1":
            return False, "No such app"
        if change["app_id"] == "2":
            raise RuntimeError("broken")
        return True, ""

    summary = _apply(handler)
    assert [item["error"] for item in summary["failed"]] == ["No such app", "broken"]
    assert len(summary["applied"]) == 1 and _queued() == []
    assert [(item["change"], item["error"]) for item in steam_guard.load_failures()] == [
        ("Remove the LunaTranslator launch option for app 1", "No such app"),
        ("Remove the LunaTranslator launch option for app 2", "broken"),
    ]


def test_a_change_withdrawn_meanwhile_is_not_tried(steam):
    steam_guard.queue_change(_luna("1"))
    second = steam_guard.queue_change(_luna("2"))
    tried = []
    _apply(lambda change: (tried.append(change["app_id"]), steam_guard.withdraw_change(second["id"]), (True, ""))[2])
    assert tried == ["1"]


# ------------------------------------------------------------------ a crash between write and removal


CRASH = """
import os, sys
from pathlib import Path
from vnpatchmanager import steam_guard
from vnpatchmanager.cover_art_manager import CoverArtManager
CoverArtManager.download_cover = lambda *a, **k: None  # no network
steam_guard._done = lambda *a: os._exit(9)  # killed right after the write
steam_guard.apply_pending_changes(steam_root=Path(sys.argv[1]))
"""


def test_repeating_a_change_after_a_crash_is_harmless(steam, tmp_path, monkeypatch):
    monkeypatch.setattr(NonSteamManager, "find_game_executable", lambda self, path: Path(path) / "start.exe")
    root = tmp_path / "Steam"
    config = root / "userdata" / "10001" / "config"
    config.mkdir(parents=True)
    option = '"/w/luna-launch" %command%'
    apps = {"900001": {"LaunchOptions": option}, "900002": {"LaunchOptions": option}}
    (config / "localconfig.vdf").write_text(
        vdf.dumps({"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": apps}}}}}), encoding="utf-8"
    )
    (config / "shortcuts.vdf").write_bytes(vdf.binary_dumps({"shortcuts": {
        "0": {"appid": 5, "AppName": "Old VN", "Exe": '"/old/start.exe"'},
        "1": {"appid": 6, "AppName": "Same VN", "Exe": '"/other/start.exe"'},
    }}))
    game = tmp_path / "game"
    game.mkdir()
    (game / "start.exe").write_bytes(b"MZ")
    changes = [
        _luna("900001"), CLEAR, {"kind": "remove_shortcut", "app_name": "Old VN", "appid_32": 5},
        {"kind": "add_shortcut", "game_path": str(game), "app_name": "Same VN", "replace_same_name": True},
    ]
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    for change in changes:
        steam_guard.queue_change(change)
        crashed = subprocess.run([sys.executable, "-c", CRASH, str(root)], env=env, timeout=60, capture_output=True)
        assert crashed.returncode == 9, crashed.stderr.decode()
        assert len(steam_guard.load_pending()) == 1, "still queued after the crash"
        written = {path: path.read_bytes() for path in config.glob("*.vdf")}

        manager = NonSteamManager(root, SimpleNamespace(bundled_db={}), MagicMock())
        summary = steam_guard.apply_pending_changes(
            steam_root=root, handlers=steam_guard.default_handlers(root, lambda: manager)
        )
        assert len(summary["applied"]) == 1 and summary["failed"] == [], change["kind"]
        assert {path: path.read_bytes() for path in config.glob("*.vdf")} == written, change["kind"]
    assert steam_guard.load_pending() == [] and steam_guard.load_failures() == []


# ------------------------------------------------------------------ failures reach the user


@pytest.fixture
def notes(monkeypatch):
    shown = []
    monkeypatch.setattr(steam_gate.dialogs, "notify", lambda app, title, body, **kw: shown.append(body))
    return shown


def _app(root) -> SimpleNamespace:
    return SimpleNamespace(
        lbl_status=MagicMock(), steam_scanner=SimpleNamespace(get_steam_root=lambda: root),
        run_on_main_thread=lambda fn: fn(), _start_mutation=lambda task: task(),
    )


def _status(app) -> str:
    return app.lbl_status.configure.call_args.kwargs["text"]


def test_a_failure_in_the_daemon_at_start_is_shown_by_the_window_once(steam, tmp_path, notes):
    steam_guard.queue_change(_luna("900001"))
    service = VNPMService(config_manager=MagicMock(config={"mode": "local", "local_path": str(tmp_path)}))
    service.steam_scanner = SimpleNamespace(get_steam_root=lambda: tmp_path / "Steam")
    server = IPCServer(service=service, socket_path=tmp_path / "s.sock")
    server.start(background=True)
    try:
        client = VNPMClient(socket_path=tmp_path / "s.sock")
        job = client.wait_job(client.list_jobs()[0]["job_id"], timeout=5)
        assert len(job["result"]["failed"]) == 1
        status = client.steam_changes_status()
        assert status["changes"] == [] and [item["error"] for item in status["failed"]] == ["No Steam profile was found."]
    finally:
        server.stop()

    app = _app(None)
    VNPatchManagerApp._apply_pending_steam_changes(app)
    assert len(notes) == 1 and "No Steam profile was found." in notes[0] and "app 900001" in notes[0]
    assert "1 pending Steam change(s) failed" in _status(app)
    VNPatchManagerApp._apply_pending_steam_changes(app)
    assert len(notes) == 1


def test_the_plugin_can_dismiss_a_failure_it_has_shown(steam, tmp_path):
    steam_guard.queue_change(_luna("1"))
    _apply(lambda change: (False, "No such app"))
    server = IPCServer(service=MagicMock(), socket_path=tmp_path / "s.sock")
    server.start(background=True)
    try:
        client = VNPMClient(socket_path=tmp_path / "s.sock")
        failed = client.steam_changes_status()["failed"]
        assert client.steam_failures_dismiss([failed[0]["id"], "unknown"]) == {"dismissed": 1}
        assert client.steam_changes_status()["failed"] == []
        with pytest.raises(RuntimeError, match="ids"):
            client.call("steam_failures_dismiss", {"ids": "all"})
    finally:
        server.stop()


def test_the_window_shows_failures_also_while_steam_runs(steam, notes):
    for app_id in ("1", "2"):
        steam_guard.queue_change(_luna(app_id))
    steam_guard.apply_pending_changes(handlers={"luna_option": lambda c: (False, "No such app")})
    steam_guard.queue_change(_luna("3"))
    steam.running = True
    VNPatchManagerApp._apply_pending_steam_changes(_app(None))
    assert len(notes) == 1 and notes[0].count("No such app") == 2 and _queued() == ["3"]


def test_the_window_says_when_the_queue_cannot_be_read(steam, notes):
    steam_guard.queue_change(_luna("1"))
    path = steam_guard.pending_file()
    path.chmod(0)
    try:
        app = _app(None)
        VNPatchManagerApp._apply_pending_steam_changes(app)
    finally:
        path.chmod(0o600)
    assert len(notes) == 1 and "could not read the Steam changes" in notes[0] == _status(app)
