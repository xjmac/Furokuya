"""Games are added, renamed and removed while Steam runs, against a stand-in for Steam."""

from unittest.mock import MagicMock

# ruff: noqa: F811 (a fixture that is imported and then asked for)
import pytest

from furokuya import steam_guard, steam_live
from furokuya.controller_manager import ACTION_SELECT
from furokuya.qt import add_page as module
from furokuya.qt import connection_question, jobs, steam_changes, steam_gate
from tests.fake_steam import APP_ID, debugger, game, manager, steam  # noqa: F401
from tests.qt.helpers import wait_until
from tests.qt.test_add_page import opened, press


@pytest.fixture
def app(empty, manager, monkeypatch):
    host = empty.host
    monkeypatch.setattr(host, "refresh_data", MagicMock())
    monkeypatch.setattr(host.steam_scanner, "get_steam_root", lambda: manager.steam_root)
    monkeypatch.setattr(host.non_steam_manager, "steam_root", manager.steam_root)
    monkeypatch.setattr(host.non_steam_manager, "cover_manager", manager.cover_manager)
    host.cover_manager.preview_cover = host.cover_manager.small_vndb_cover = lambda *_a: None
    host.config_manager.config[connection_question.ASKED_KEY] = True
    host._input.app_focused = True
    host._pad_in_hand = True
    return host


def add(app, game, title="Sample VN"):
    """The page for this game, after its button was pressed and the work is done."""
    page = opened(app, game, title)
    page.add()
    wait_until(lambda: not page.working() and not jobs.busy(app) and app._gui_queue.empty())
    return page


def never(*_args, **_kwargs):
    pytest.fail("Steam does not have to be closed")


def titles(steam):
    return [entry["AppName"] for entry in steam.entries()]


def test_the_page_adds_it_without_closing_steam(app, steam, debugger, game, monkeypatch):
    monkeypatch.setattr(module, "gate_steam_write", never)
    page = opened(app, game, "Sample VN")
    press(app, ACTION_SELECT)
    wait_until(lambda: not page.alive())
    wait_until(lambda: not jobs.busy(app))
    assert titles(steam) == ["Sample VN"] and steam_guard.load_pending() == []
    app.refresh_data.assert_called_once_with()


def test_only_the_title_waits_for_steam_to_close(app, steam, game, monkeypatch):
    add(app, game)
    [waiting] = steam_guard.load_pending()
    assert (waiting["app_name"], waiting["game_path"]) == ("Sample VN", str(game)) and titles(steam) != ["Sample VN"]
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda **_kw: [])
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    app._apply_pending_steam_changes()
    wait_until(lambda: titles(steam) == ["Sample VN"] and not jobs.busy(app))
    assert steam.entries()[0]["appid"] % 2**32 == APP_ID and steam_guard.load_pending() == []


def test_adding_a_game_again_does_not_close_steam(app, steam, debugger, game, monkeypatch):
    monkeypatch.setattr(module, "gate_steam_write", never)
    for title in ("Sample VN", "Sample VN", "Other title"):
        app._rescan_pending = False  # the scan after the one before, which is left out here
        add(app, game, title)
        assert titles(steam) == [title]


def test_the_question_says_why_steam_has_to_close(app, steam, game):
    app.non_steam_manager.add_to_running_steam(game, "Sample VN")
    page = opened(app, game, "Other title")
    page.add()
    wait_until(lambda: app._open_overlays[-1] is not page)
    assert "Steam has this game already, as “Game.exe”. Its title cannot be changed" in app._open_overlays[-1].value("body")


def test_when_steam_does_not_take_it_the_page_asks_as_before(app, steam, game, monkeypatch):
    monkeypatch.setattr(steam_live, "LISTED_SECONDS", 0.3)
    steam.answers("#!/bin/sh\nexit 0\n")
    asked = []
    monkeypatch.setattr(module, "gate_steam_write", lambda _app, change, *_a, **_kw: asked.append(change["app_name"]))
    page = add(app, game)
    assert asked == ["Sample VN"] and page.alive()
    app.refresh_data.assert_not_called()


def removal_of(game):
    return {"name": "Sample VN", "shortcut_app_id": str(APP_ID), "exe_path": str(game / "Game.exe"), "is_non_steam": True}


def test_the_window_removes_it_without_closing_steam(app, steam, debugger, game, monkeypatch):
    app.non_steam_manager.add_to_running_steam(game, "Sample VN")
    change = {"kind": "remove_shortcut", "app_name": "Sample VN", "appid_32": APP_ID, "exe_path": str(game / "Game.exe")}
    steam_guard.queue_change(change)  # asked for with an older version
    monkeypatch.setattr(steam_changes, "gate_steam_write", never)
    app.run_remove_non_steam(str(APP_ID), removal_of(game))
    wait_until(lambda: not jobs.busy(app) and app.refresh_data.called)
    assert steam.entries() == [] and steam_guard.load_pending() == []


def test_without_the_connection_the_removal_waits_as_before(app, steam, game, monkeypatch):
    app.non_steam_manager.add_to_running_steam(game, "Sample VN")
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    app.run_remove_non_steam(str(APP_ID), removal_of(game))
    wait_until(lambda: steam_guard.load_pending())
    assert [change["kind"] for change in steam_guard.load_pending()] == ["remove_shortcut"] and len(steam.entries()) == 1


@pytest.mark.parametrize("plugin", [True, False])
def test_what_waits_in_game_mode_names_who_applies_it(app, steam, monkeypatch, plugin):
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    if plugin:
        steam_guard.record_plugin_hello(["luna_option"])
    applied = []
    change = {"kind": "luna_option", "app_id": "900001", "enabled": True, "wrapper_path": "/home/deck/luna-launch"}
    outcome = steam_gate.gate_steam_write(app, change, lambda: applied.append(True), action="Changing this game's launch option")
    assert outcome == steam_gate.QUEUED and applied == []
    assert ("Decky plugin" in app.status.message) is plugin and app.status.message
