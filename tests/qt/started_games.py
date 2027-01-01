"""A small Steam folder and one invented game in it, for the pages about how a game starts."""

import os
import time

import pytest
import vdf

from furokuya import game_starter, steam_compat, steam_guard, steam_live
from furokuya.qt import advanced_page, connection_question, fix_panel, jobs, luna_state
from furokuya.qt.advanced_page import AdvancedPage
from furokuya.qt.dialogs import open_overlays
from furokuya.qt.game_page import GamePage
from furokuya.qt.luna_state import LunaState
from tests.qt.helpers import page_says, wait_until

APP_ID = "900001"
ACCOUNT = 1001


def config(tools):
    mapping = {key: {"name": name, "config": "", "priority": "250"} for key, name in tools.items()}
    steam = {"AutoUpdateWindowEnabled": "0", "CompatToolMapping": mapping}
    return vdf.dumps({"InstallConfigStore": {"Software": {"Valve": {"Steam": steam}}}}, pretty=True)


def add_build(root, name, tool=""):
    folder = root / ("compatibilitytools.d" if tool else "steamapps/common") / name
    folder.mkdir(parents=True)
    (folder / "proton").write_text("#!/bin/sh\n")
    (folder / "proton").chmod(0o755)
    if tool:
        tools = {"compatibilitytools": {"compat_tools": {tool: {"install_path": ".", "display_name": tool}}}}
        (folder / "compatibilitytool.vdf").write_text(vdf.dumps(tools))


def mapping(root):
    """The Proton version of each game, as Steam has it."""
    data = vdf.loads((root / "config" / "config.vdf").read_text())
    tools = data["InstallConfigStore"]["Software"]["Valve"]["Steam"].get("CompatToolMapping", {})
    return {key: tool["name"] for key, tool in tools.items()}


def user_sets(root, tools):
    """As in Steam itself, later than anything Furokuya did."""
    path = root / "config" / "config.vdf"
    path.write_text(config(tools))
    os.utime(path, (time.time() + 60, time.time() + 60))


def local(root):
    return root / "userdata" / str(ACCOUNT) / "config" / "localconfig.vdf"


def write_options(root, text):
    apps = {APP_ID: {"LaunchOptions": text, "playtime": "3"}}
    local(root).write_text(vdf.dumps({"UserLocalConfigStore": {"Software": {"Valve": {"Steam": {"apps": apps}}}}}, pretty=True))


def options(root):
    return vdf.loads(local(root).read_text())["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"][APP_ID]["LaunchOptions"]


def with_starter():
    return f'gamemoderun "{game_starter.path()}" %command%'


def make_steam(folder):
    (folder / "config").mkdir(parents=True)
    (folder / "steamapps" / "compatdata" / APP_ID).mkdir(parents=True)
    add_build(folder, "Proton 9.0 (Beta)")
    add_build(folder, "Proton - Experimental")
    add_build(folder, "GE-Proton10-34", "GE-Proton10-34")
    add_build(folder, "GE-Proton11-3", "GE-Proton11-3")
    (folder / "config" / "config.vdf").write_text(config({"0": "proton_experimental"}))
    users = {"users": {str(76561197960265728 + ACCOUNT): {"AccountName": "sample", "MostRecent": "1"}}}
    (folder / "config" / "loginusers.vdf").write_text(vdf.dumps(users))
    local(folder).parent.mkdir(parents=True)
    write_options(folder, "gamemoderun %command%")
    return folder


@pytest.fixture
def steam(tmp_path, monkeypatch):
    """Steam is closed, has four Proton versions, and launch options of the user for the game."""
    monkeypatch.setattr(steam_compat, "SYSTEM_TOOL_FOLDERS", ())
    monkeypatch.setenv("FUROKUYA_SHARE_DIR", str(tmp_path / "share"))
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: False)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: False)
    monkeypatch.setattr(steam_live, "connect", lambda: None)
    return make_steam(tmp_path / "Steam")


@pytest.fixture
def game_mode(steam, monkeypatch):
    """Steam runs and cannot be closed from here."""
    monkeypatch.setattr(steam_guard, "is_steam_running", lambda **_kw: True)
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)


@pytest.fixture
def host(empty, steam, monkeypatch):
    """The window, with that Steam. A press counts at once, and nothing is really played."""
    host, show = empty.host, GamePage._show_running

    def shown(page, found):
        show(page, found)
        host.shown_run = page._asked["engine and Proton"]

    host.box, host.played, host.shown_run = empty, [], 0
    monkeypatch.setattr(GamePage, "_show_running", shown)
    monkeypatch.setattr(luna_state, "read", lambda *_args: LunaState(False, False, True, ""))
    monkeypatch.setattr(fix_panel, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(host.vndb_scanner, "details_outdated", lambda _vn: False)
    monkeypatch.setattr(host.vndb_scanner, "stored_details", lambda _vn: {})
    monkeypatch.setattr(host.steam_scanner, "get_steam_root", lambda: steam)
    monkeypatch.setattr(host.non_steam_manager, "steam_root", steam)
    monkeypatch.setattr(host.non_steam_manager, "is_hidden_in_steam", lambda _game: None)
    monkeypatch.setattr(host, "run_play", lambda app_id, _game: host.played.append(app_id))
    host.config_manager.config["local_path"] = "/home/deck/patches"
    host.config_manager.config[connection_question.ASKED_KEY] = True
    return host


def open_game(host, tmp_path, steam, engine="KiriKiri", **more):
    """Its page, once it says how the game runs."""
    folder = tmp_path / "Sample VN"
    folder.mkdir(exist_ok=True)
    info = {"status_word": "Ready", "status_text": "Ready", "is_installed": True, "has_local_patch": True, "is_patched": False,
            "has_vndb_18_patch": False, "has_clean_backup": False, "vn_info": {"engine": engine}}
    game = {"steam_app_id": APP_ID, "name": "Sample VN", "path": str(folder), "library_path": str(steam), "is_installed": True,
            "status_info": info, **more}
    host.library.populate({APP_ID: game})
    return open_again(host)


def open_again(host):
    host.library.press_card(APP_ID)
    host.game_page._no_clicks_until = 0.0
    return known(host)


def known(host):
    """The page, once everything it asked about how the game runs is read and shown."""
    page = host.game_page
    wait_until(lambda: page.is_open and not page.confirming and host.shown_run == page._asked["engine and Proton"])
    page._ready_at.clear()
    return page


def idle(host):
    wait_until(lambda: not jobs.busy(host))


def top(host):
    """The page that is in front of the page of the game."""
    return open_overlays(host)[-1]


def look(host):
    """Open "Advanced settings" and wait until it has read everything."""
    advanced_page.show(host, APP_ID, host.game_page.game_data)
    page = top(host)
    assert isinstance(page, AdvancedPage)
    wait_until(lambda: page.found is not None)
    return page


def press(page, name):
    next(item for item in page.items if item.name == name).press()


def strip_says(page):
    """The word, the lines and the buttons on the strip of a page with a column."""
    value = page.view.value
    return [value("word"), *value("stripLines").split("\n"), *(button["text"] for button in value("stripButtons"))]


def says(page):
    return " ".join([*strip_says(page), page_says(page), page.view.value("note")])


def buttons(page):
    return [item.key.removeprefix("strip ") for item in page.buttons]


def footer(host):
    return host.lbl_status.cget("text")
