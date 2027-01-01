"""Another program for a game that is not from Steam: its id stays, and so does all that Steam keeps under it."""

# ruff: noqa: F811 (a fixture that is imported and then asked for)
from pathlib import Path

import pytest

from furokuya import non_steam_manager, steam_guard, steam_live
from furokuya.exceptions import SteamFileError, SteamLiveError
from furokuya.shortcuts_vdf import computed_appid, load_shortcuts_vdf, signed_appid, write_shortcuts_vdf
from tests.fake_steam import APP_ID, debugger, game, manager, steam  # noqa: F401

USERS = {"LaunchOptions": "gamemoderun %command%", "LastPlayTime": 7, "icon": "/home/deck/own.png", "tags": {"0": "Mine"}}


@pytest.fixture
def files(steam, game, monkeypatch):
    """The wrong program, which Steam has, and the right one in a folder below. Each has an icon of its own."""
    monkeypatch.setattr(steam_live, "CHANGED_SECONDS", 0.3)
    monkeypatch.setattr(non_steam_manager, "icon_png", lambda exe: exe.name.encode() if exe.is_file() else None)
    wrong, right = game / "Game.exe", game / "the game" / "Sample VN.exe"
    right.parent.mkdir()
    right.write_bytes(b"MZ")
    has(steam, entry(wrong))
    return wrong, right


def entry(exe, app_id=APP_ID, **more):
    return {"appid": signed_appid(app_id), "AppName": "Sample VN", "Exe": f'"{exe}"', "StartDir": f'"{exe.parent}/"', **USERS, **more}


def has(steam, *entries):
    write_shortcuts_vdf(steam.shortcuts, {"shortcuts": {str(at): each for at, each in enumerate(entries)}})


@pytest.fixture
def closed(monkeypatch):
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda **_kw: [])


def update(wrong, right, name="Sample VN"):
    return {"kind": "shortcut_exe", "appid_32": APP_ID, "app_name": name, "exe_path": str(wrong), "new_exe": str(right)}


def test_only_the_program_and_its_folder_change(steam, closed, manager, files):
    wrong, right = files
    assert manager.change_exe(APP_ID, right, str(wrong)) == (True, "The game starts with Sample VN.exe now.")
    assert steam.entries() == [entry(right)]


def test_an_id_that_steam_only_made_from_the_old_program_is_written_down(steam, closed, manager, files):
    wrong, right = files
    old = entry(wrong)
    del old["appid"]
    has(steam, old)
    assert manager.change_exe(computed_appid(old), right, str(wrong))[0]
    assert steam.entries()[0]["appid"] == signed_appid(computed_appid(old)) != signed_appid(computed_appid(steam.entries()[0]))


def test_the_icon_of_the_wrong_program_goes_and_one_of_the_user_stays(steam, closed, manager, files):
    wrong, right = files
    icon = steam.config / "grid" / f"{APP_ID}_icon.png"
    has(steam, entry(wrong, icon=""))
    assert manager.change_exe(APP_ID, right, str(wrong))[0]
    assert icon.read_bytes() == b"Sample VN.exe" and steam.entries()[0]["icon"] == str(icon)
    assert manager.change_exe(APP_ID, wrong, str(right))[0] and icon.read_bytes() == b"Game.exe"
    icon.write_bytes(b"chosen")
    assert manager.change_exe(APP_ID, right, str(wrong))[0] and icon.read_bytes() == b"chosen"


def test_a_program_another_game_has_is_refused(steam, debugger, manager, files):
    wrong, right = files
    both = [entry(wrong), entry(right, 3000000001, AppName="Other VN")]
    has(steam, *both)
    with pytest.raises(SteamFileError, match="'Other VN' in Steam starts with Sample VN.exe already"):
        manager.change_exe_in_running_steam(APP_ID, right, str(wrong))
    assert steam.entries() == both


def test_a_steam_that_runs_is_not_written_over(steam, manager, files):
    wrong, right = files
    worked, why = manager.change_exe(APP_ID, right, str(wrong))
    assert not worked and steam_guard.is_temporary_failure(why) and steam.entries() == [entry(wrong)]


@pytest.mark.parametrize("stores", [str, lambda path: f'"{path}"'], ids=["as it is", "adds quotes"])
def test_the_running_steam_changes_it_itself(steam, debugger, manager, files, stores):
    wrong, right = files
    debugger.stores["Exe"] = stores
    manager.change_exe_in_running_steam(APP_ID, right, str(wrong))
    assert steam.entries() == [entry(right)]


def test_a_path_steam_would_not_start_is_taken_back(steam, debugger, manager, files):
    wrong, right = files
    debugger.stores["Exe"] = lambda path: path.strip('"')  # the folder has spaces
    with pytest.raises(SteamLiveError, match="did not take"):
        manager.change_exe_in_running_steam(APP_ID, right, str(wrong))
    assert steam.entries()[0]["Exe"].strip('"') == str(wrong)


def test_a_folder_steam_does_not_take_brings_the_old_program_back(steam, debugger, manager, files):
    wrong, right = files
    debugger.stores["StartDir"] = lambda _path: f'"{wrong.parent}/"'
    with pytest.raises(SteamLiveError):
        manager.change_exe_in_running_steam(APP_ID, right, str(wrong))
    assert steam.entries() == [entry(wrong)]


def test_without_the_connection_steam_has_to_be_closed(steam, manager, files):
    wrong, right = files
    with pytest.raises(SteamLiveError, match="debugger is off"):
        manager.change_exe_in_running_steam(APP_ID, right, str(wrong))


# ------------------------------------------------------------ waiting until Steam is closed


def apply(manager):
    return steam_guard.apply_pending_changes(
        steam_root=manager.steam_root, handlers=steam_guard.default_handlers(manager.steam_root, lambda: manager))


def test_only_the_last_choice_waits(steam, manager, files, monkeypatch):
    wrong, right = files
    steam_guard.queue_change(update(wrong, wrong.with_name("Other.exe")), steam_root=steam.root)
    waiting = steam_guard.queue_change(update(wrong, right), steam_root=steam.root)
    assert steam_guard.describe_change(waiting) == "Start 'Sample VN' with Sample VN.exe"
    assert steam_guard.pending_exe(APP_ID) == str(right) and steam_guard.pending_exe(5) is None
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda **_kw: [])
    assert len(apply(manager)["applied"]) == 1 and steam.entries() == [entry(right)]
    assert steam_guard.pending_exe(APP_ID) is None


def test_a_title_that_waits_comes_first(steam, manager, files):
    """It names the game by its old program, so the running Steam must not change that before."""
    wrong, right = files
    title = {"kind": "add_shortcut", "game_path": str(wrong), "app_name": "Another title"}
    steam_guard.queue_change(title, steam_root=steam.root)
    assert steam_guard.shortcut_waits(update(wrong, right))


def test_a_game_that_was_removed_meanwhile_needs_nothing(steam, closed, manager, files):
    wrong, right = files
    steam_guard.queue_change(update(wrong, right), steam_root=steam.root)
    has(steam)
    assert apply(manager)["failed"] == [] and load_shortcuts_vdf(steam.shortcuts) == {"shortcuts": {}}


@pytest.mark.parametrize("bad", [{"appid_32": "x"}, {"new_exe": ""}, {"exe_path": None}])
def test_a_change_that_names_no_program_is_refused(bad):
    with pytest.raises(ValueError):
        steam_guard.validate_change({**update(Path("/a.exe"), Path("/b.exe")), **bad})
