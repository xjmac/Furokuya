"""'Stop waiting' really ends the wait for Steam, and says that Steam may still close."""

import threading
from types import SimpleNamespace

import pytest

from furokuya import steam_guard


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


def test_a_stopped_wait_does_not_ask_another_steam_to_exit(monkeypatch, steam):
    clients = [steam_guard.SteamClient(pid=1, flatpak=False), steam_guard.SteamClient(pid=2, flatpak=True)]
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda **_kw: clients)
    stop = threading.Event()
    stopped, message = steam_guard.shutdown_steam(runner=lambda *a, **k: (steam.asked.append(a), stop.set()), stop=stop)
    assert not stopped and len(steam.asked) == 1 and "may still close" in message


def test_giving_up_after_a_minute_says_steam_may_still_close(steam):
    stopped, message = steam_guard.shutdown_steam(timeout=0)
    assert not stopped and "Nothing was changed" in message and "may still close" in message
