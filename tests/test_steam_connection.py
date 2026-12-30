"""Turning Steam's debugging connection on and off, the question about it, and what the uninstaller leaves."""

import os
import socket
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from furokuya import steam_connection, steam_guard, steam_live
from furokuya.controller_manager import ACTION_BACK
from furokuya.gui import connection_question, dialogs, links, outside_changes
from furokuya.steamos_helper import SteamOSHelper
from tests._window import body, only_dialog, open_window, pump, setting, texts
from tests.test_uninstall_script import machine  # noqa: F401 - a fixture


@pytest.fixture
def root(tmp_path, temp_config_dir):
    folder = tmp_path / "Steam"
    folder.mkdir()
    return folder


def switch(root):
    return root / steam_connection.SWITCH


# ------------------------------------------------------------ the file


def test_on_and_off_again(root):
    assert not steam_connection.is_on(root) and not steam_connection.is_on(None)
    steam_connection.turn_on(root)
    assert switch(root).read_bytes() == b"" and steam_connection.is_on(root) and steam_connection.is_ours(root)
    assert steam_connection.turn_off(root)
    assert not switch(root).exists() and not steam_connection._note_file().exists()


def test_a_file_that_was_there_before_stays(root):
    switch(root).touch()
    steam_connection.turn_on(root)
    assert not steam_connection.is_ours(root) and not steam_connection.turn_off(root)
    assert switch(root).exists()


@pytest.mark.parametrize("since", ["touched", "decky"])
def test_a_file_that_others_need_too_stays(root, furokuya_isolation, since):
    steam_connection.turn_on(root)
    if since == "touched":
        os.utime(switch(root), ns=(1, 1))
    else:
        loader = furokuya_isolation.home / steam_connection.DECKY
        loader.parent.mkdir(parents=True)
        loader.touch()
    assert not steam_connection.turn_off(root) and switch(root).exists()


def test_without_the_note_nothing_is_turned_on(root, monkeypatch):
    monkeypatch.setattr(steam_connection, "atomic_write_text", MagicMock(side_effect=OSError("full")))
    with pytest.raises(OSError):
        steam_connection.turn_on(root)
    assert not switch(root).exists()


@pytest.mark.parametrize("on, runs, steam_answers, ports, state", [
    (False, False, False, "free", steam_connection.OFF),
    (True, False, False, "free", steam_connection.READY),
    (False, True, False, "free", steam_connection.OFF),
    (True, True, False, "free", steam_connection.RESTART),
    (True, True, False, "second free", steam_connection.RESTART),
    (True, True, False, "no second", steam_connection.TAKEN),
    (True, True, False, "taken", steam_connection.TAKEN),
    (True, True, True, "taken", steam_connection.ON),
    (False, True, True, "taken", steam_connection.ENDING),
])
def test_how_it_is_now(root, monkeypatch, on, runs, steam_answers, ports, state):
    if on:
        steam_connection.turn_on(root)
    monkeypatch.setattr(steam_live, "connect", lambda: MagicMock() if steam_answers else None)
    monkeypatch.setattr(socket, "create_connection", MagicMock(side_effect={
        "free": ConnectionRefusedError,
        "taken": None,
        "second free": [MagicMock(), ConnectionRefusedError],
        "no second": [MagicMock(), OSError("Cannot assign requested address")],
    }[ports]))
    assert steam_connection.state(root, runs) == state


# ------------------------------------------------------------ the question and the setting


@pytest.fixture
def app(root, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_connection, "state", lambda where, _runs: "restart" if steam_connection.is_on(where) else "off")
    monkeypatch.setattr(SteamOSHelper, "is_steam_deck", staticmethod(lambda: True))
    with open_window() as window:
        window.non_steam_manager.steam_root = root
        yield window


@pytest.mark.parametrize("answer", [True, False, None])
def test_it_asks_once_and_goes_on_whatever_the_answer_is(app, root, answer):
    go = MagicMock()
    connection_question.before_change(app, go)
    go.assert_not_called()
    dialog = only_dialog(app)
    assert "from Desktop Mode" in body(dialog) and "Keep Furokuya open" in body(dialog)
    if answer is None:
        app._handle_controller_action(ACTION_BACK)
    else:
        dialog.choose(answer)
    go.assert_called_once()
    assert steam_connection.is_on(root) is bool(answer)
    switch(root).unlink(missing_ok=True)
    connection_question.before_change(app, go)
    assert go.call_count == 2


def test_the_text_fits_the_device_and_the_service(app, monkeypatch):
    monkeypatch.setattr(SteamOSHelper, "is_steam_deck", staticmethod(lambda: False))
    path = connection_question.ipc_service._current_socket_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with socket.socket(socket.AF_UNIX) as service:
        service.bind(str(path))
        service.listen()
        text = connection_question.without_it()
    assert "Desktop Mode" not in text and "Keep Furokuya open" not in text


@pytest.mark.parametrize("case", ["closed", "on already", "no steam"])
def test_it_does_not_ask_without_need(app, root, monkeypatch, case):
    if case == "closed":
        monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    elif case == "on already":
        switch(root).touch()
    else:
        app.non_steam_manager.steam_root = None
    go = MagicMock()
    connection_question.before_change(app, go)
    go.assert_called_once()


def test_a_folder_that_cannot_be_written_is_told(app, monkeypatch):
    monkeypatch.setattr(steam_connection, "turn_on", MagicMock(side_effect=PermissionError("read-only")))
    go = MagicMock()
    connection_question.before_change(app, go)
    only_dialog(app).choose(True)
    assert "read-only" in body(only_dialog(app))
    only_dialog(app).choose(None)
    go.assert_called_once()


def test_the_guide_opens_and_the_question_stays(app, monkeypatch):
    monkeypatch.setattr(links.SteamOSHelper, "is_game_mode", lambda: True)
    monkeypatch.setattr(links.SteamOSHelper, "open_url_in_steam", MagicMock(return_value=True))
    go = MagicMock()
    connection_question.before_change(app, go)
    only_dialog(app).press("Open the guide")
    question, link = dialogs.open_dialogs(app)
    assert connection_question.GUIDE in body(link)
    link.choose(None)
    go.assert_not_called()
    assert only_dialog(app) is question and question.title == connection_question.TITLE
    question.press("Not now")
    go.assert_called_once()


def test_the_link_leads_to_the_part_of_the_guide():
    guide = (Path(__file__).parent.parent / "docs" / "GUIDE.md").read_text(encoding="utf-8")
    headings = [line.lstrip("# ").lower().replace(" ", "-") for line in guide.splitlines() if line.startswith("#")]
    assert connection_question.GUIDE.split("#")[1] in headings


def test_removing_a_game_asks_first(app):
    app.run_remove_non_steam("5", {"name": "Sample VN"})
    assert only_dialog(app).title == connection_question.TITLE


def said(app):
    return " ".join(texts(app._settings_page._side))


def test_the_switch_in_settings(app, root):
    app._open_settings("steam")
    pump(app, lambda: app.steam_connection.state == "off")
    setting(app, "Update Steam right away").press()
    assert steam_connection.is_on(root)
    pump(app, lambda: "Restart Steam once to finish" in said(app))
    setting(app, "Update Steam right away").press()
    assert not steam_connection.is_on(root)
    pump(app, lambda: app.steam_connection.state == "off")
    assert app.config_manager.config[connection_question.ASKED_KEY] is True


def test_settings_do_not_turn_off_what_others_need(app, root, monkeypatch):
    monkeypatch.setattr(steam_connection, "state", lambda *_a: steam_connection.TAKEN)
    switch(root).touch()
    app._open_settings("steam")
    pump(app, lambda: "Syncthing" in said(app))
    assert "Decky or another program" in said(app)
    assert [item.name for item in app._settings_page.items] == ["Open the guide"]


# ------------------------------------------------------------ what waits is applied when Steam is closed


def test_an_open_window_applies_what_waits_once_steam_is_closed(app, monkeypatch):
    app._apply_pending_steam_changes = MagicMock()

    def look():
        # The window looks by itself every other second. While it does, another look is left out.
        pump(app, lambda: not getattr(app, "_looking_at_steam", False))
        outside_changes.apply_when_closed(app)
        pump(app, lambda: not getattr(app, "_looking_at_steam", False))

    look()  # nothing waits
    steam_guard.queue_change({"kind": "clear_luna", "wrapper_path": "/w/luna-launch"})
    look()
    app._apply_pending_steam_changes.assert_not_called()
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    look()
    look()  # it did not work: not tried again while Steam stays closed
    app._apply_pending_steam_changes.assert_called_once()
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    look()
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    look()
    assert app._apply_pending_steam_changes.call_count == 2


def test_the_window_looks_by_itself_and_minds_no_damaged_queue(app, monkeypatch):
    app._apply_pending_steam_changes = MagicMock()
    steam_guard.pending_file().parent.mkdir(parents=True, exist_ok=True)
    steam_guard.pending_file().write_text("{damaged", encoding="utf-8")
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(outside_changes, "WAITING_MS", 5)
    outside_changes.start(app)
    pump(app, lambda: getattr(app, "_tried_when_closed", None) is False)
    app._apply_pending_steam_changes.assert_not_called()


# ------------------------------------------------------------ the uninstaller


@pytest.mark.parametrize("case", ["ours", "touched", "decky"])
def test_the_uninstaller_turns_off_only_what_furokuya_turned_on(machine, monkeypatch, case):  # noqa: F811
    monkeypatch.setattr(steam_connection.config_manager, "_get_config_dir", lambda: machine.config.parent)
    machine.native.mkdir(parents=True)
    steam_connection.turn_on(machine.native)
    if case == "touched":
        os.utime(switch(machine.native))
    elif case == "decky":
        loader = machine.home / steam_connection.DECKY
        loader.parent.mkdir(parents=True)
        loader.touch()
    result = machine.run()
    assert result.returncode == 0, result.stdout
    assert switch(machine.native).exists() is (case != "ours")
    assert ("Decky or another program" in result.stdout) is (case != "ours")
    assert not (machine.config.parent / steam_connection.NOTE).exists() and machine.config.exists()
