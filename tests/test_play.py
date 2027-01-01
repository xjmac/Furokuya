"""How Steam is asked to start a game."""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from furokuya import steam_guard, steam_paths, steam_play
from furokuya.exceptions import SteamStartError

# ------------------------------------------------------------ asking Steam


@pytest.fixture
def programs(tmp_path, monkeypatch):
    """A folder with the only programs there are. ``add(name, code)`` puts one in that notes its arguments."""
    folder = tmp_path / "programs"
    folder.mkdir()
    monkeypatch.setattr(steam_play.shutil, "which", lambda name: str(folder / name) if (folder / name).exists() else None)
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda: [])
    monkeypatch.setattr(steam_paths, "resolve_steam_root", lambda: None)

    def add(name, then="exit 0"):
        script = folder / name
        script.write_text(f'#!/bin/sh\necho "{name} $*" >> "{folder}/asked"\n{then}\n')
        script.chmod(0o755)

    add.asked = lambda: (folder / "asked").read_text().splitlines()
    return add


@pytest.mark.parametrize("app_id, game, number", [
    ("900001", {}, "900001"),
    ("3000000000", {"shortcut_app_id": "2596069104"}, "11150031899869577216"),  # listed under another id
    ("2596069104", None, "11150031899869577216"),
    ("not a number", {}, ""),
])
def test_the_number_steam_starts_a_game_by(app_id, game, number):
    assert steam_play.steam_game_id(app_id, game) == number


def test_steam_is_asked(programs):
    programs("steam")
    programs("xdg-open")
    programs("flatpak")
    steam_play.play("900001")
    assert programs.asked() == ["steam steam://rungameid/900001"]


@pytest.mark.parametrize("clients, root, flatpak", [
    ([True], None, True),
    ([True, False], None, False),
    ([False], ".var/app/com.valvesoftware.Steam/.local/share/Steam", False),  # what runs counts
    ([], ".var/app/com.valvesoftware.Steam/.local/share/Steam", True),
    ([], ".local/share/Steam", False),
])
def test_the_steam_that_is_in_use_is_asked(programs, monkeypatch, clients, root, flatpak):
    programs("steam")
    programs("flatpak")
    running = [steam_guard.SteamClient(1, one) for one in clients]
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda: running)
    monkeypatch.setattr(steam_paths, "resolve_steam_root", lambda: root and Path("/home/user") / root)
    steam_play.play("900001")
    asked = "flatpak run com.valvesoftware.Steam" if flatpak else "steam"
    assert programs.asked() == [f"{asked} steam://rungameid/900001"]


def test_the_desktop_is_asked_without_a_steam_command(programs):
    programs("xdg-open")
    steam_play.play("900001")
    assert programs.asked() == ["xdg-open steam://rungameid/900001"]


def test_a_desktop_that_knows_no_steam_is_a_failure(programs):
    programs("xdg-open", "exit 3")
    with pytest.raises(SteamStartError, match="did not take the request"):
        steam_play.play("900001")


def test_the_code_of_steam_itself_says_nothing(programs):
    programs("steam", "exit 1")
    steam_play.play("900001")


def test_nothing_is_started_without_steam_or_a_number(programs):
    with pytest.raises(SteamStartError, match="could not find Steam"):
        steam_play.play("900001")
    with pytest.raises(SteamStartError, match="no number"):
        steam_play.play("x")


def test_a_steam_that_cannot_run_is_a_failure(programs, monkeypatch):
    programs("steam")
    monkeypatch.setattr(steam_play.subprocess, "Popen", MagicMock(side_effect=OSError("broken")))
    with pytest.raises(SteamStartError, match="broken"):
        steam_play.play("900001")


def test_steam_that_starts_only_now_is_not_waited_for(programs, monkeypatch):
    programs("steam")
    process = MagicMock()
    process.wait.side_effect = subprocess.TimeoutExpired("steam", 5)
    popen = MagicMock(return_value=process)
    monkeypatch.setattr(steam_play.subprocess, "Popen", popen)
    steam_play.play("900001")
    assert popen.call_args.kwargs["start_new_session"]  # it stays when the window closes
    process.kill.assert_not_called()
