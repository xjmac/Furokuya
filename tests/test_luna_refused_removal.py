"""A LunaTranslator removal that does not happen leaves no queued Steam change (Game Mode)."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from vnpatchmanager import luna, steam_guard
from vnpatchmanager.gui import app_window
from vnpatchmanager.gui.app_window import VNPatchManagerApp


@pytest.fixture
def window(monkeypatch, tmp_path):
    exe = luna.luna_exe_path()
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    notes = []
    monkeypatch.setattr(app_window.dialogs, "notify", lambda app, title, body, **kw: notes.append(body))
    return SimpleNamespace(
        _mutation_in_flight=False,
        lbl_status=MagicMock(),
        progress_bar=MagicMock(),
        steam_scanner=SimpleNamespace(get_steam_root=lambda: tmp_path / "Steam"),
        config_manager=MagicMock(config={}),
        _stop_progress=lambda: None,
        _refresh_luna_settings=lambda: None,
        run_on_main_thread=lambda fn: fn(),
        _start_mutation=lambda task: task(),
        notes=notes,
    )


def test_nothing_is_queued_while_luna_runs(window, monkeypatch):
    monkeypatch.setattr(luna, "luna_is_running", lambda *_a: True)
    VNPatchManagerApp.run_luna_remove(window, wipe_userconfig=False)
    assert steam_guard.load_pending() == []
    assert luna.luna_is_installed()
    assert len(window.notes) == 1 and "LunaTranslator is running" in window.notes[0]


def test_a_removal_that_fails_takes_its_queued_clear_back(window, monkeypatch):
    monkeypatch.setattr(luna, "luna_is_running", lambda *_a: False)
    other = steam_guard.queue_change({"kind": "add_shortcut", "game_path": "/home/user/vn", "app_name": "Sample VN"})

    def fails(**_kw):
        assert [change["kind"] for change in steam_guard.load_pending()] == ["add_shortcut", "clear_luna"]
        raise OSError("read-only file system")

    monkeypatch.setattr(luna, "remove_luna", fails)
    VNPatchManagerApp.run_luna_remove(window, wipe_userconfig=False)
    assert [change["id"] for change in steam_guard.load_pending()] == [other["id"]]
    assert "read-only file system" in window.lbl_status.configure.call_args.kwargs["text"]
