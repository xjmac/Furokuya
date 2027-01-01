"""Whole ways through Furokuya with nothing but a controller: from a first press to what it leads to on the disk."""

import zipfile

import pytest

from furokuya import steam_guard, steam_live, steam_play
from furokuya.backup_choice import STEAM_KEY
from furokuya.config_manager import ConfigManager
from furokuya.qt import connection_question, jobs, luna_state
from furokuya.qt.luna_state import LunaState
from furokuya.steam_scanner import SteamScanner
from furokuya.types import BACKUP_LIGHT
from tests._games import make_steam_game
from tests.qt.helpers import wait_until
from tests.qt.pad import Pad
from tests.qt.test_artwork_page import asset, png
from tests.qt.started_games import APP_ID, make_steam, mapping
from tests.qt.test_library import _record


@pytest.fixture
def steam(tmp_path, monkeypatch):
    """Steam is closed, has four Proton versions and one game, which VNDB knows."""
    monkeypatch.setattr("furokuya.steam_compat.SYSTEM_TOOL_FOLDERS", ())
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    monkeypatch.setattr(steam_live, "connect", lambda: None)
    root = make_steam(tmp_path / "Steam")
    make_steam_game(tmp_path)
    monkeypatch.setattr(SteamScanner, "get_steam_root", staticmethod(lambda: root))
    return root


@pytest.fixture
def patches(tmp_path, monkeypatch):
    """The home folder, with a patch for the game among the downloads."""
    home = tmp_path / "home"
    folder = home / "Documents" / "Sample patches"
    folder.mkdir(parents=True)
    with zipfile.ZipFile(folder / "Sample VN patch.zip", "w") as archive:
        archive.writestr("game.exe", b"PATCHED")
    monkeypatch.setenv("HOME", str(home))
    return folder


@pytest.fixture
def pad(empty, steam, patches, monkeypatch):
    host = empty.host
    monkeypatch.setattr(luna_state, "read", lambda *_args: LunaState(False, False, True, ""))
    monkeypatch.setattr(host.non_steam_manager, "steam_root", steam)
    for name in ("clear_offline", "check_app_ids", "ask_for_names", "load_details", "novel_named"):
        monkeypatch.setattr(host.vndb_scanner, name, lambda *_args, **_kw: None)
    monkeypatch.setattr(host.vndb_scanner, "outdated_ids", lambda _ids: [])
    for name in ("download_cover", "download_hero", "adopt_art"):
        monkeypatch.setattr(host.cover_manager, name, lambda *_args, **_kw: False)
    host.vndb_scanner.cache[APP_ID] = _record(APP_ID, "Sample VN")
    return Pad(empty)


def scanned(host):
    wait_until(lambda: not host._scan_running and not host._rescan_pending and APP_ID in host._all_supported_games)


def status(host):
    return host._all_supported_games[APP_ID]["status_info"]["status_word"]


def test_from_the_first_start_to_a_library(pad, patches):
    host = pad.host
    host.refresh_data()
    wait_until(lambda: host.firstRun.shown)
    pad.choose("Choose folder").choose("Home").choose("Documents").choose("Sample patches").choose("Use this folder")
    scanned(host)
    assert host.config_manager.config["local_path"] == str(patches) and not host.firstRun.shown
    wait_until(lambda: status(host) == "Ready")
    pad.back_to_the_library()
    assert pad.go("card" + APP_ID).words() == "Open"


@pytest.fixture
def library(pad, patches):
    """Furokuya was used before: the library is there."""
    host = pad.host
    host.config_manager.update_and_save({"local_path": str(patches), "mode": "local"})
    host.refresh_data()
    scanned(host)
    wait_until(lambda: status(host) == "Ready")
    return pad


@pytest.fixture
def started(monkeypatch):
    """What Steam was asked to start."""
    commands = []

    class Steam:
        def __init__(self, command, **_kw):
            commands.append(command)

        @staticmethod
        def wait(_seconds):
            return 0

    monkeypatch.setattr(steam_play, "play_command", lambda game_id: ["steam", f"steam://rungameid/{game_id}"])
    monkeypatch.setattr(steam_play.subprocess, "Popen", Steam)
    return commands


def no_job(host):
    wait_until(lambda: not jobs.running(host) and not host._rescan_pending and not host._scan_running)


def test_patch_play_and_restore_a_game(library, steam, started):
    pad, host, game = library, library.host, steam / "steamapps" / "common" / "SampleVN"
    pad.choose("card" + APP_ID).choose("Apply patch").reads("Save a backup first?").choose("Full backup")
    no_job(host)
    wait_until(lambda: status(host) == "Patched")
    assert (game / "game.exe").read_bytes() == b"PATCHED"
    pad.choose("Back to library")
    assert pad.in_the_library()
    pad.choose("card" + APP_ID).choose("Play")
    wait_until(lambda: started and not host._game_starting, 10)
    assert started[0][-1] == f"steam://rungameid/{APP_ID}"
    pad.choose("Restore backup").choose("Restore")
    no_job(host)
    assert (game / "game.exe").read_bytes() == b"ORIGINAL-EXE" and status(host) == "Ready"
    pad.back_to_the_library()


def test_add_a_game_that_is_not_from_steam(library, patches, steam):
    pad, host = library, library.host
    folder = patches.parents[1] / "Games" / "Paper Boat"
    folder.mkdir(parents=True)
    (folder / "boat.exe").write_bytes(b"MZ")
    pad.choose("btnAdd")
    pad.choose("Home").choose("Games").choose("Paper Boat").choose("Use this folder").reads("Add this game to Steam?")
    pad.choose("Add to Steam")
    wait_until(lambda: len(host._all_supported_games) == 2, 10)
    assert [game["name"] for game in host._all_supported_games.values() if game.get("is_non_steam")] == ["Paper Boat"]
    pad.back_to_the_library()


def test_change_a_setting(library):
    pad = library
    pad.choose("btnSettings").choose("Backups").choose("Games from Steam: Light backup")
    assert ConfigManager().config[STEAM_KEY] == BACKUP_LIGHT
    pad.back_to_the_library()


def test_change_the_cover_of_a_game(library, steam, monkeypatch):
    pad, host = library, library.host
    client = host.steamgriddb_client
    monkeypatch.setattr(client, "has_api_key", lambda: True)
    monkeypatch.setattr(client, "get_game_by_steam_appid", lambda _app_id: 100)
    monkeypatch.setattr(client, "get_assets", lambda _game, kind, **_kw: [asset(f"{kind}{number}") for number in range(4)])
    monkeypatch.setattr(client, "get_fallback_assets", lambda **_kw: [])
    monkeypatch.setattr(client, "download_image_bytes", lambda _url, timeout=12: png())
    pad.choose("card" + APP_ID).choose("Artwork").reads("Artwork")
    pad.choose("Use this one")
    no_job(host)
    grid = steam / "userdata" / "1001" / "config" / "grid"
    assert [path.name for path in grid.iterdir()] == [f"{APP_ID}p.jpg"]
    pad.back_to_the_library()


def test_get_a_game_to_run_right(library, steam, started):
    pad, host = library, library.host
    host.config_manager.update_and_save({connection_question.ASKED_KEY: True})
    pad.choose("card" + APP_ID).choose("Doesn't run right?").choose("Videos").choose("Use it")
    no_job(host)
    assert mapping(steam)[APP_ID].startswith("GE-Proton")
    pad.choose("Play")
    wait_until(lambda: started and not host._game_starting, 10)
    pad.choose("Yes, fixed").choose("Done").back_to_the_library()
