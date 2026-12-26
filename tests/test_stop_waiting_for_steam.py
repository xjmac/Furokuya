"""'Stop waiting' really ends the wait for Steam, and says that Steam may still close."""

import threading
import time
from types import SimpleNamespace

import pytest

from vnpatchmanager import steam_guard
from vnpatchmanager.gui import dialogs, steam_gate

CHANGE = {"kind": "clear_luna", "wrapper_path": "/w/luna-launch"}


@pytest.fixture
def steam(monkeypatch):
    """A Steam that ignores the request to exit until ``running`` is cleared."""
    state = SimpleNamespace(running=True, asked=[])
    client = steam_guard.SteamClient(pid=4242, flatpak=False)
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: state.running)
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda **_kw: [client] if state.running else [])
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    monkeypatch.setattr(steam_guard, "steam_shutdown_command", lambda flatpak=False: ["steam", "-shutdown"])
    monkeypatch.setattr(steam_guard.subprocess, "run", lambda command, **_kw: state.asked.append(command))
    return state


@pytest.fixture
def app(monkeypatch):
    """The gate's dialogs, answered by the test: ``app.answer`` and ``app.stop_waiting``."""
    fake = SimpleNamespace(texts=[], status=[], applied=[])
    fake.lbl_status = SimpleNamespace(configure=lambda text, text_color: fake.status.append(text))
    fake.run_on_main_thread = lambda fn: fn()

    def confirm(_app, _title, _body, on_answer, **_kw):
        fake.answer = on_answer

    def choose(_app, _title, body, _choices, on_choice, **_kw):
        fake.texts.append(body)
        fake.stop_waiting = lambda: on_choice("stop")
        return SimpleNamespace(close=lambda: None)

    monkeypatch.setattr(dialogs, "confirm", confirm)
    monkeypatch.setattr(dialogs, "choose", choose)
    monkeypatch.setattr(dialogs, "notify", lambda _app, _title, body, **_kw: fake.texts.append(body))
    return fake


def _waits() -> list:
    return [thread for thread in threading.enumerate() if thread.name == "VNPMSteamShutdown"]


def _wait_for(predicate, timeout=30.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    return predicate()


def _start(app, name="first"):
    steam_gate.gate_steam_write(app, CHANGE, lambda: app.applied.append(name), action="Removing LunaTranslator")
    app.answer(True)


def test_stop_waiting_ends_the_wait(steam, app):
    _start(app)
    assert _wait_for(lambda: steam.asked) and len(_waits()) == 1
    app.stop_waiting()
    assert _wait_for(lambda: not _waits(), timeout=2)
    steam.running = False
    assert app.applied == []
    assert "may still close" in app.texts[0]
    assert "nothing was changed" in app.status[-1] and "may still close" in app.status[-1]


def test_a_second_wait_never_runs_beside_a_stopped_one(steam, app):
    _start(app)
    app.stop_waiting()
    assert _wait_for(lambda: not _waits(), timeout=2)
    _start(app, "second")
    assert len(_waits()) == 1
    steam.running = False
    assert _wait_for(lambda: app.applied == ["second"])


def test_a_stopped_wait_does_not_ask_another_steam_to_exit(monkeypatch, steam):
    clients = [steam_guard.SteamClient(pid=1, flatpak=False), steam_guard.SteamClient(pid=2, flatpak=True)]
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda **_kw: clients)
    stop = threading.Event()
    stopped, message = steam_guard.shutdown_steam(runner=lambda *a, **k: (steam.asked.append(a), stop.set()), stop=stop)
    assert not stopped and len(steam.asked) == 1 and "may still close" in message


def test_giving_up_after_a_minute_says_steam_may_still_close(steam):
    stopped, message = steam_guard.shutdown_steam(timeout=0)
    assert not stopped and "Nothing was changed" in message and "may still close" in message


@pytest.mark.parametrize("answer, reason", [
    (lambda **_kw: (False, "Steam did not close in time."), "Steam did not close in time."),
    (lambda **_kw: (_ for _ in ()).throw(OSError("no steam command")), "no steam command"),
], ids=["steam stays open", "steam cannot be asked"])
def test_a_steam_that_stays_open_changes_nothing_and_gives_the_reason(monkeypatch, steam, app, answer, reason):
    given_up = []
    monkeypatch.setattr(steam_guard, "shutdown_steam", answer)
    steam_gate.gate_steam_write(
        app, CHANGE, lambda: app.applied.append("first"), action="Removing", on_cancel=lambda: given_up.append(True)
    )
    app.answer(True)
    assert _wait_for(lambda: given_up)
    assert app.applied == [] and app.status[-1] == app.texts[-1] == reason
    assert not steam_gate.steam_wait_active(app)
