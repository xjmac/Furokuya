"""The file that starts a game, in "Advanced settings", and another one for a game that is not from Steam."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from furokuya import steam_addons, steam_guard
from furokuya.exceptions import SteamLiveError
from furokuya.qt import exe_choice, title_choice
from furokuya.qt.dialogs import open_dialogs, open_overlays
from furokuya.qt.file_picker import PathPicker
from furokuya.shortcuts_vdf import load_shortcuts_vdf, signed_appid, write_shortcuts_vdf
from tests.qt.helpers import page_rows, wait_until
from tests.qt.started_games import ACCOUNT, APP_ID, footer, game_mode, host, idle, look, open_game, press, steam, top  # noqa: F401

pytestmark = pytest.mark.usefixtures("steam")


def shortcuts(steam):  # noqa: F811
    return steam / "userdata" / str(ACCOUNT) / "config" / "shortcuts.vdf"


def started(steam):  # noqa: F811
    return load_shortcuts_vdf(shortcuts(steam))["shortcuts"]["0"]["Exe"]


@pytest.fixture
def files(host, tmp_path, steam, monkeypatch):  # noqa: F811
    """The page of a game that Steam starts with the wrong file."""
    wrong, right = tmp_path / "Sample VN" / "Settings.exe", tmp_path / "Sample VN" / "Sample.exe"
    wrong.parent.mkdir()
    wrong.write_bytes(b"MZ")
    right.write_bytes(b"MZ")
    entry = {"appid": signed_appid(int(APP_ID)), "AppName": "Sample VN", "Exe": f'"{wrong}"', "StartDir": f'"{wrong.parent}/"'}
    write_shortcuts_vdf(shortcuts(steam), {"shortcuts": {"0": entry}})
    monkeypatch.setattr(host, "refresh_data", MagicMock())
    open_game(host, tmp_path, steam, is_non_steam=True, shortcut_app_id=APP_ID, exe_path=str(wrong))
    return wrong, right


def program(page):
    return next(row for row in page_rows(page) if row.get("name") in ("The .exe it starts with", "The file it starts with"))


def choose(host, file):  # noqa: F811
    """Press "Change", and pick this file."""
    page = look(host)
    next(item for item in page.items if item.name == "The .exe it starts with").press()
    picker = top(host)
    assert isinstance(picker, PathPicker)
    picker.finish(file)
    return page


def test_another_file_while_steam_is_closed(host, steam, files):  # noqa: F811
    wrong, right = files
    row = program(look(host))
    assert (row["below"], row["end"]) == ("Settings.exe", "Change")
    top(host).close()
    page = choose(host, right)
    assert page.closed
    idle(host)
    wait_until(lambda: host.refresh_data.called)
    assert started(steam) == f'"{right}"' and "Sample VN starts with Sample.exe from now on." in footer(host)


def test_cancel_leads_back_to_the_settings(host, steam, files):  # noqa: F811
    page = choose(host, None)
    assert not page.closed and top(host) is page and started(steam) == f'"{files[0]}"'


def test_in_game_mode_it_waits_and_can_be_given_up(host, steam, files, game_mode):  # noqa: F811
    wrong, right = files
    choose(host, right)
    wait_until(lambda: steam_guard.pending_exe(int(APP_ID)))
    assert "pending until Steam is closed" in footer(host) and started(steam) == f'"{wrong}"'
    assert program(look(host))["below"] == "Sample.exe once Steam is closed"
    top(host).close()
    choose(host, wrong)
    assert steam_guard.pending_exe(int(APP_ID)) is None and "Settings.exe, as before" in footer(host)


def test_a_title_changed_meanwhile_is_for_the_file_that_waits(host, files, game_mode):  # noqa: F811
    wrong, right = files
    choose(host, right)
    wait_until(lambda: steam_guard.pending_exe(int(APP_ID)))
    idle(host)
    title_choice._chosen(host, APP_ID, host.game_page.game_data, "Another title")
    wait_until(lambda: len(steam_guard.load_pending()) == 2)
    assert steam_guard.load_pending()[1]["game_path"] == str(right)


def test_the_running_steam_does_it(host, files, monkeypatch):  # noqa: F811
    wrong, right = files
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    asked = MagicMock()
    monkeypatch.setattr(host.non_steam_manager, "change_exe_in_running_steam", asked)
    choose(host, right)
    wait_until(lambda: host.refresh_data.called)
    asked.assert_called_once_with(int(APP_ID), right, str(wrong))
    assert not steam_guard.load_pending()


def test_a_steam_that_does_not_do_it_has_to_be_closed(host, files, monkeypatch):  # noqa: F811
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(host.non_steam_manager, "change_exe_in_running_steam", MagicMock(side_effect=SteamLiveError("It is off.")))
    choose(host, files[1])
    wait_until(lambda: open_dialogs(host))
    assert open_dialogs(host)[-1].title == "Steam is running"


def test_what_keeps_it_from_being_changed_is_said(host, steam, files, monkeypatch):  # noqa: F811
    monkeypatch.setattr(host.non_steam_manager, "change_exe", lambda *_args: (False, "'Other VN' starts with it"))
    choose(host, files[1])
    wait_until(lambda: open_dialogs(host))
    assert "The file was not changed: 'Other VN' starts with it" in footer(host) and not host.refresh_data.called


@pytest.mark.parametrize("yes", [True, False])
def test_a_patched_game_is_not_lost_without_a_question(host, steam, files, yes):  # noqa: F811
    wrong, right = files
    below = right.parent / "bin" / "Sample.exe"
    below.parent.mkdir()
    below.write_bytes(b"MZ")
    host.game_page.game_data["status_info"]["has_clean_backup"] = True
    page = choose(host, below)
    wait_until(lambda: open_dialogs(host))
    assert open_dialogs(host)[-1].title == "This file is in another folder"
    open_dialogs(host)[-1].choose(yes)
    idle(host)
    wait_until(lambda: host.refresh_data.called is yes)
    assert started(steam) == f'"{below if yes else wrong}"' and page.closed is yes


@pytest.mark.parametrize("status, folder, asks", [
    ({"is_patched": True}, "bin", True), ({"is_patched": True}, "", False), ({}, "bin", False),
    ({"is_patched": True, "no_patch_needed": True}, "bin", False),
])
def test_when_the_folder_matters(status, folder, asks):
    game = Path("/games/Sample VN")
    assert exe_choice._leaves_patched_folder({"status_info": status}, str(game / "a.exe"), game / folder / "b.exe") is asks


@pytest.mark.parametrize("names, name, below", [
    (["Sample.exe"], "The .exe it starts with", "Sample.exe. Steam chooses it"),
    (["Sample.exe", "Second.exe"], "The .exe it starts with", "Steam has several: Sample.exe, Second.exe"),
    (["sample.sh"], "The file it starts with", "sample.sh. Steam chooses it"),
    ([], "The .exe it starts with", "Steam's choice"),
])
def test_steam_decides_for_its_own_games(host, tmp_path, steam, monkeypatch, names, name, below):  # noqa: F811
    monkeypatch.setattr(steam_addons, "starting_programs", lambda *_args: names)
    open_game(host, tmp_path, steam)
    page = look(host)
    row = program(page)
    assert (row["name"], row["below"], row["does"]) == (name, below, False)
    assert not any(item.name == name for item in page.items) and len(open_overlays(host)) == 1
