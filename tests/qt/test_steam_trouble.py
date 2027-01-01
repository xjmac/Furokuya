"""What a change in Steam does when Steam, or the list of waiting changes, is in the way."""

from types import SimpleNamespace

import pytest

from furokuya import steam_guard, steam_live
from furokuya.qt import steam_adding, steam_gate

CHANGE = {"kind": "x", "app_name": "Sample VN", "appid_32": 5, "game_path": "/home/deck/game.exe", "novel": None, "no_patch": False, "hide": None}


def refuse(*_args, **_kw):
    raise OSError("the file is locked")


@pytest.fixture
def running(empty, monkeypatch):
    """Steam runs, and no older change waits."""
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_live, "available", lambda _root: True)
    monkeypatch.setattr(steam_guard, "shortcut_waits", lambda _change: False)
    return empty.host


def test_the_running_steam_is_asked_unless_an_older_change_waits(running, monkeypatch):
    assert steam_adding.steam_can_add(running, CHANGE) and steam_gate.steam_can_change(None, CHANGE)
    monkeypatch.setattr(steam_guard, "shortcut_waits", lambda _change: True)
    assert not steam_adding.steam_can_add(running, CHANGE) and not steam_gate.steam_can_change(None, CHANGE)
    monkeypatch.setattr(steam_guard, "shortcut_waits", refuse)
    assert not steam_adding.steam_can_add(running, CHANGE) and not steam_gate.steam_can_change(None, CHANGE)


def test_nothing_is_added_while_furokuya_waits_for_steam(running):
    running._steam_gate_busy = True
    assert not steam_adding.steam_can_add(running, CHANGE)


@pytest.mark.parametrize("titled, iconed, said, kinds", [
    (True, True, (True, False), []),
    (True, False, (True, True), [steam_guard.KIND_ICON]),
    (False, False, (False, True), ["x"]),
])
def test_what_steam_did_not_take_waits(monkeypatch, titled, iconed, said, kinds):
    queued = []
    monkeypatch.setattr(steam_guard, "drop_replaced", lambda _change: None)
    monkeypatch.setattr(steam_guard, "queue_change", lambda change, **_kw: queued.append(change))
    manager = SimpleNamespace(add_to_running_steam=lambda *_a: (7, titled, iconed), steam_root=None)
    assert steam_adding.add_while_it_runs(manager, CHANGE) == said
    assert [change["kind"] for change in queued] == kinds


def test_a_list_that_cannot_be_written_does_not_lose_the_game(monkeypatch):
    monkeypatch.setattr(steam_guard, "drop_replaced", refuse)
    monkeypatch.setattr(steam_guard, "queue_change", refuse)
    manager = SimpleNamespace(add_to_running_steam=lambda *_a: (7, True, False), steam_root=None)
    assert steam_adding.add_while_it_runs(manager, CHANGE) == (True, False)


def test_game_mode_says_when_a_change_cannot_wait(running, monkeypatch):
    given_up = []
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    monkeypatch.setattr(steam_guard, "queue_change", refuse)
    answer = steam_gate.gate_steam_write(running, CHANGE, lambda: pytest.fail("Steam runs"), action="This", on_cancel=lambda: given_up.append(1))
    assert answer == steam_gate.CANCELLED and given_up == [1]
    assert running.status.message == "Steam is running and the change could not be queued: the file is locked"


def test_a_question_that_cannot_be_shown_holds_nothing(running, monkeypatch):
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    monkeypatch.setattr(steam_gate, "ask_exit_steam", refuse)
    with pytest.raises(OSError):
        steam_gate.gate_steam_write(running, CHANGE, lambda: None, action="This")
    assert not steam_gate.steam_wait_active(running)
