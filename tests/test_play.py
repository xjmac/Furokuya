"""The Play button on the page of a game, and how Steam is asked to start it."""

import subprocess
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tests._window import APP_ID, body, footer, make_game, only_dialog, open_window, pump, show_library
from furokuya import steam_guard, steam_paths, steam_play
from furokuya.controller_manager import ACTION_SELECT
from furokuya.exceptions import SteamStartError
from furokuya.gui import dialogs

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


# ------------------------------------------------------------ the button


@pytest.fixture
def app(temp_config_dir):
    with open_window() as window:
        yield window


def open_page(app, tmp_path, word="Clean", **status):
    game = make_game(tmp_path, word=word, **status)
    show_library(app, {APP_ID: game})
    page = app.open_game_detail(APP_ID, game)
    app.update()
    return page


def strip_buttons(page):
    return [button.cget("text") for button in page._strip.buttons]


@pytest.mark.parametrize("word, status, buttons", [
    ("Clean", {}, ["Play"]),
    ("Backup", {}, ["Play"]),
    ("Checking", {}, ["Play"]),
    ("Ready", {}, ["Apply patch", "Play"]),
    ("Patched", {}, ["Play", "Re-apply"]),
    ("Missing", {"vn_info": {"vn_id": "v1"}}, ["Get the patch", "Play"]),
    ("Missing", {}, ["Play"]),
    ("Clean", {"is_installed": False}, []),
    ("Missing", {"is_installed": False, "vn_info": {"vn_id": "v1"}}, ["Get the patch"]),
])
def test_the_first_button_is_what_comes_next(app, tmp_path, word, status, buttons):
    page = open_page(app, tmp_path, word, **status)
    assert strip_buttons(page) == buttons
    if buttons:
        assert page.hints()[0] == ("A", buttons[0])


def test_a_game_with_an_open_question_can_be_played(app, tmp_path, monkeypatch):
    question = {"patch": "/p/a.zip", "name": "a.zip", "candidates": [{"app_id": APP_ID, "name": "Sample VN"}], "answer": None}
    monkeypatch.setattr(app.repo, "questions_for", lambda _app_id: [question])
    assert strip_buttons(open_page(app, tmp_path)) == ["Choose the game", "Play"]


def test_the_pad_starts_the_game(app, tmp_path, monkeypatch):
    go_on, asked = threading.Event(), []

    def play(app_id, game):
        asked.append((app_id, game["name"]))
        assert go_on.wait(20)

    monkeypatch.setattr(steam_play, "play", play)
    open_page(app, tmp_path)
    app._handle_controller_action(ACTION_SELECT)
    pump(app, lambda: asked)
    assert footer(app) == "Starting Sample VN…"
    app._handle_controller_action(ACTION_SELECT)
    assert footer(app) == "The game is already being started."
    go_on.set()
    pump(app, lambda: not app._game_starting)
    assert footer(app) == "Steam is starting Sample VN." and dialogs.open_dialogs(app) == []
    assert asked == [(APP_ID, "Sample VN")]


def test_the_window_says_why_a_game_did_not_start(app, tmp_path, monkeypatch):
    monkeypatch.setattr(steam_play, "play", MagicMock(side_effect=SteamStartError(steam_play.NO_STEAM)))
    open_page(app, tmp_path)._play()
    pump(app, lambda: dialogs.open_dialogs(app))
    assert body(only_dialog(app)) == f"Sample VN was not started {steam_play.NO_STEAM}"
    assert footer(app) == steam_play.NO_STEAM and not app._game_starting


@pytest.mark.parametrize("busy", ["_mutation_in_flight", "_rescan_pending", "_steam_gate_busy"])
def test_no_game_starts_while_furokuya_changes_something(app, tmp_path, monkeypatch, busy):
    play = MagicMock()
    monkeypatch.setattr(steam_play, "play", play)
    page = open_page(app, tmp_path)
    monkeypatch.setattr(app, busy, True, raising=False)
    page._play()
    assert not app._game_starting and "gain" in footer(app)
    monkeypatch.setattr(app, busy, False)
    play.assert_not_called()


def test_a_double_press_on_a_card_does_not_start_the_game(app, tmp_path):
    app.run_play = MagicMock()
    game = make_game(tmp_path, word="Clean")
    show_library(app, {APP_ID: game})
    app.press_card(APP_ID, game)
    app._handle_controller_action(ACTION_SELECT)
    app.run_play.assert_not_called()
    page = app._game_page
    pump(app, lambda: not page._apply_waits)
    app._handle_controller_action(ACTION_SELECT)
    app.run_play.assert_called_once_with(APP_ID, game)


def test_a_new_page_never_puts_the_focus_on_play(app, tmp_path):
    page = open_page(app, tmp_path)
    page.restore_focus((["gone", "Play", "Details"], 0))
    assert page.focus_place()[0][page._focused_btn_idx] == "Details"
