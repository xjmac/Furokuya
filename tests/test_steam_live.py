"""Adding a game while Steam runs, against the stand-in for Steam."""

# ruff: noqa: F811 (a fixture that is imported and then asked for)
import base64
import contextlib
import io
import struct
import threading
from unittest.mock import MagicMock

import pytest
from PIL import Image

from tests.fake_steam import APP_ID, STEAM, Debugger, debugger, game, manager, steam  # noqa: F401
from tests._window import add_page, artwork_page, open_window, pump
from furokuya import exe_icon, steam_connection, steam_guard, steam_live
from furokuya.exceptions import SteamLiveError
from furokuya.gui import add_page as module
from furokuya.gui import app_window, jobs
from furokuya.gui.steam_adding import add_while_it_runs, new_shortcut
from furokuya.ipc_service import FurokuyaService
from furokuya.shortcuts_vdf import load_shortcuts_vdf, write_shortcuts_vdf

pytestmark = pytest.mark.usefixtures("steam_question_answered")


# ------------------------------------------------------------ Steam adds it


def test_with_the_connection_the_game_has_its_title_and_cover_at_once(steam, debugger, manager, game):
    title = "Sample \"VN\" ü \\ 'x'"
    assert manager.add_to_running_steam(game, title) == (APP_ID, True, True)
    [entry] = steam.entries()
    assert (entry["AppName"], entry["Exe"]) == (title, f'"{game / "Game.exe"}"')
    # One picture for the slot: Steam's own.
    [cover] = (steam.config / "grid").iterdir()
    assert cover.name == f"{APP_ID}p.png"
    with Image.open(io.BytesIO(cover.read_bytes())) as picture:
        assert (picture.format, picture.size) == ("PNG", (600, 900))
    assert manager.config_manager.added_shortcuts() == {str(APP_ID): title}


def test_without_the_connection_the_title_has_to_wait(steam, manager, game):
    assert manager.add_to_running_steam(game, "Sample VN") == (APP_ID, False, False)
    assert steam.entries()[0]["AppName"] == "Game.exe"
    assert [path.name for path in (steam.config / "grid").iterdir()] == [f"{APP_ID}p.jpg"]


@pytest.mark.parametrize("broken, titled, cover", [
    ("SetShortcutName(", False, "p.png"), ("SetCustomArtworkForApp(", True, "p.jpg"), ("typeof SteamClient", False, "p.jpg"),
])
def test_a_call_that_fails_leaves_the_game_added(steam, debugger, manager, game, broken, titled, cover):
    debugger.broken = broken
    assert manager.add_to_running_steam(game, "Sample VN")[:2] == (APP_ID, titled)
    assert [path.name for path in (steam.config / "grid").iterdir()] == [f"{APP_ID}{cover}"]


def test_another_program_at_that_port_is_left_alone(steam, debugger, manager, game):
    debugger.title = "Something else"
    assert manager.add_to_running_steam(game, "Sample VN") == (APP_ID, False, False)


@pytest.mark.parametrize("answer", [
    b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 15\r\nConnection: close\r\n\r\n<!doctype html>",
    b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
    b"SSH-2.0-Sample\r\n",
    None,
])
def test_steam_is_found_at_its_second_address(steam, debugger, manager, game, answer):
    steam.address, steam.other = ("::1", 8080), answer
    assert manager.add_to_running_steam(game, "Sample VN") == (APP_ID, True, True)


def test_a_steam_that_does_not_add_it(steam, manager, game, monkeypatch):
    monkeypatch.setattr(steam_live, "LISTED_SECONDS", 0.3)
    steam.answers("#!/bin/sh\nexit 0\n")
    with pytest.raises(SteamLiveError):
        manager.add_to_running_steam(game, "Sample VN")
    assert manager.config_manager.added_shortcuts() == {}


# ------------------------------------------------------------ hiding a game in Steam's library


def turn_connection_on(steam):
    (steam.root / steam_connection.SWITCH).touch()


def test_a_game_is_hidden_as_it_is_added(steam, debugger, manager, game):
    manager.add_to_running_steam(game, "Sample VN", hide=True)
    assert debugger.hidden == {APP_ID} and manager.config_manager.steam_hiding() == {str(APP_ID): "hidden"}
    manager.add_to_running_steam(game, "Sample VN")  # says nothing about it
    assert debugger.hidden == {APP_ID}
    manager.add_to_running_steam(game, "Sample VN", hide=False)
    assert debugger.hidden == set() and manager.config_manager.steam_hiding() == {}


def test_hiding_waits_for_a_steam_that_answers(steam, manager, game, request):
    turn_connection_on(steam)
    manager.add_to_running_steam(game, "Sample VN", hide=True)
    assert manager.config_manager.steam_hiding() == {str(APP_ID): "hide"} and manager.settle_hiding() == 0
    assert manager.is_hidden_in_steam(APP_ID)  # it will be
    debugger = request.getfixturevalue("debugger")
    assert manager.settle_hiding() == 1 and debugger.hidden == {APP_ID}
    assert manager.config_manager.steam_hiding() == {str(APP_ID): "hidden"} and manager.settle_hiding() == 0


def test_a_game_steam_does_not_hide_is_not_tried_for_ever(steam, debugger, manager):
    turn_connection_on(steam)
    debugger.hides = False
    manager.config_manager.note_steam_hiding(APP_ID, "hide")
    for _ in range(10):
        assert manager.settle_hiding() == 0
    debugger.hides = True
    assert manager.settle_hiding() == 0 and debugger.hidden == set()


def test_hiding_and_showing_later(steam, debugger, manager):
    assert manager.hide_in_steam(APP_ID, True) and debugger.hidden == {APP_ID}
    assert manager.hide_in_steam(APP_ID, False) and debugger.hidden == set()
    debugger.hides = False
    with pytest.raises(SteamLiveError):
        manager.hide_in_steam(APP_ID, True)
    assert manager.config_manager.steam_hiding() == {}


def test_what_the_user_changed_in_steam_counts(steam, debugger, manager):
    turn_connection_on(steam)
    debugger.hidden = {APP_ID}
    assert manager.is_hidden_in_steam(APP_ID) and manager.config_manager.hidden_in_steam(APP_ID)
    debugger.hidden = set()
    assert not manager.is_hidden_in_steam(APP_ID) and manager.config_manager.steam_hiding() == {}


def test_a_removed_game_is_not_hidden_any_more(steam, debugger, manager, game):
    manager.add_to_running_steam(game, "Sample VN", hide=True)
    manager.remove_from_running_steam("Sample VN", appid_32=APP_ID)
    assert manager.config_manager.steam_hiding() == {}


# ------------------------------------------------------------ a game Steam has already


def test_a_game_steam_has_already_gets_what_is_new(steam, debugger, manager, game):
    manager.add_to_running_steam(game, "Sample VN")
    data = load_shortcuts_vdf(steam.shortcuts)
    data["shortcuts"]["0"].update(LaunchOptions="-window", icon="")
    write_shortcuts_vdf(steam.shortcuts, data)
    (game / "Game.exe").write_bytes(program(icon("red")))
    novel = {"vn_id": "v7", "vn_title": "Sample VN"}
    assert manager.add_to_running_steam(game, "Other title", novel, True) == (APP_ID, True, True)
    [entry] = steam.entries()
    assert (entry["AppName"], entry["LaunchOptions"]) == ("Other title", "-window")
    assert entry["icon"].endswith(f"{APP_ID}_icon.png") and debugger.icons[-1] == RED
    assert manager.config_manager.chosen_novels()[str(APP_ID)]["vn_id"] == "v7"
    assert manager.config_manager.no_patch_needed() == [str(APP_ID)]


def test_its_own_icon_and_pictures_stay(steam, debugger, manager, game):
    manager.add_to_running_steam(game, "Sample VN")
    data = load_shortcuts_vdf(steam.shortcuts)
    data["shortcuts"]["0"]["icon"] = "/pictures/mine.png"
    write_shortcuts_vdf(steam.shortcuts, data)
    (game / "Game.exe").write_bytes(program(icon("red")))
    cover = steam.config / "grid" / f"{APP_ID}p.png"
    cover.write_bytes(b"mine")
    manager.cover_manager.fill_grid_from_cache.side_effect = None
    assert manager.add_to_running_steam(game, "Sample VN") == (APP_ID, True, True)
    assert steam.entries()[0]["icon"] == "/pictures/mine.png" and cover.read_bytes() == b"mine"


def test_nothing_new_needs_no_connection(steam, manager, game):
    """It was added with the title of its file, and that is the title it is to have."""
    manager.add_to_running_steam(game, "Game.exe")
    assert manager.add_to_running_steam(game, "Game.exe") == (APP_ID, True, True)
    with pytest.raises(SteamLiveError, match="as “Game.exe”.*debugger"):
        manager.add_to_running_steam(game, "Other title")
    assert manager.config_manager.added_shortcuts() == {str(APP_ID): "Game.exe"}


# ------------------------------------------------------------ the icon


RED = (255, 0, 0, 255)


def icon(color, size=48):
    """As a program has it: the picture, and its line in the group."""
    buffer = io.BytesIO()
    Image.new("RGBA", (size, size), color).save(buffer, format="PNG")
    return buffer.getvalue(), struct.pack("<BBBBHHI", size % 256, size % 256, 0, 0, 1, 32, len(buffer.getvalue()))


def program(*icons, address=0x3000):
    """A Windows program with these icons and nothing else."""
    group = struct.pack("<HHH", 0, 1, len(icons)) + b"".join(
        line + struct.pack("<H", number) for number, (_data, line) in enumerate(icons, 1))
    contents = [(3, number, data) for number, (data, _line) in enumerate(icons, 1)] + [(14, 1, group)]

    def table(leads):
        return struct.pack("<12xHH", 0, len(leads)) + b"".join(struct.pack("<II", *each) for each in leads)

    kinds = [(3, len(icons)), (14, 1)]
    first = 16 + 16
    second = {3: first, 14: first + 16 + 8 * len(icons)}
    third = second[14] + 24
    place = third + 24 * len(contents)
    data_at = place + 16 * len(contents)
    parts = [table([(kind, 0x80000000 | second[kind]) for kind, _count in kinds])]
    for kind, _count in kinds:
        parts.append(table([
            (number, 0x80000000 | third + 24 * at) for at, (each, number, _data) in enumerate(contents) if each == kind
        ]))
    parts += [table([(1033, place + 16 * at)]) for at in range(len(contents))]
    for _kind, _number, data in contents:
        parts.append(struct.pack("<IIII", address + data_at, len(data), 0, 0))
        data_at += len(data)
    resources = b"".join(parts) + b"".join(data for _kind, _number, data in contents)
    head = b"MZ".ljust(60, b"\0") + struct.pack("<I", 64) + struct.pack("<4sHH12xHH", b"PE\0\0", 0x8664, 1, 0, 0)
    head += struct.pack("<8sIIII16x", b".rsrc", len(resources), address, len(resources), 512)
    return head.ljust(512, b"\0") + resources


def test_the_largest_icon_of_a_program_is_taken(tmp_path):
    path = tmp_path / "Game.exe"
    path.write_bytes(program(icon("blue", 16), icon("red", 256), icon("green", 32)))
    with Image.open(io.BytesIO(exe_icon.icon_png(path))) as picture:
        assert (picture.format, picture.size, picture.convert("RGBA").getpixel((9, 9))) == ("PNG", (64, 64), RED)


def test_a_damaged_program_has_no_icon(tmp_path):
    path, whole = tmp_path / "Game.exe", program(icon("red"))
    for size in range(0, len(whole), 7):
        path.write_bytes(whole[:size])
        assert exe_icon.icon_png(path) is None
    path.write_bytes(program())
    assert exe_icon.icon_png(path) is None
    assert exe_icon.icon_png(tmp_path / "gone.exe") is None


def test_a_new_game_has_the_icon_of_its_program_at_once(steam, debugger, manager, game):
    (game / "Game.exe").write_bytes(program(icon("red")))
    assert manager.add_to_running_steam(game, "Sample VN") == (APP_ID, True, True)
    assert steam.entries()[0]["icon"] == str(steam.config / "grid" / f"{APP_ID}_icon.png")
    assert debugger.icons == [RED]


def test_the_icon_does_not_wait_for_the_steam_command(steam, debugger, manager, game):
    """Steam shows a first icon at once only when it follows the game closely. The command can end seconds later."""
    done = steam.root / "command-ended"
    steam.answers(STEAM + f"import time\ntime.sleep(3)\nPath({str(done)!r}).touch()\n")
    (game / "Game.exe").write_bytes(program(icon("red")))
    given = []
    run = debugger.run
    debugger.run = lambda code: (given.append(done.exists()) if "SetShortcutIcon(" in code else None, run(code))[1]
    assert manager.add_to_running_steam(game, "Sample VN") == (APP_ID, True, True)
    assert given == [False] and debugger.icons == [RED]


def test_a_program_without_an_icon_gets_one_from_the_cover(steam, debugger, manager, game):
    """Steam shows it only because it replaces another one: a clear picture that comes with the game."""
    def fill(app_id, steam_root):
        Image.new("RGB", (64, 64), "red").save(steam.config / "grid" / f"{app_id}_icon.png")

    manager.cover_manager.fill_grid_from_cache.side_effect = fill
    assert manager.add_to_running_steam(game, "Sample VN") == (APP_ID, True, True)
    assert debugger.icons == [(0, 0, 0, 0), RED]


def close_steam(monkeypatch):
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda **_kw: [])


def apply_what_waits(steam, manager):
    steam_guard.apply_pending_changes(steam_root=steam.root, handlers=steam_guard.default_handlers(steam.root, lambda: manager))


def test_an_icon_steam_did_not_take_waits(steam, debugger, manager, game, monkeypatch):
    (game / "Game.exe").write_bytes(program(icon("red")))
    debugger.broken = "SetShortcutIcon("
    change = new_shortcut(game, "Sample VN", None)
    assert add_while_it_runs(manager, change) == (True, True)
    [waiting] = steam_guard.load_pending()
    assert (waiting["kind"], waiting["appid_32"]) == ("shortcut_icon", APP_ID)
    close_steam(monkeypatch)
    apply_what_waits(steam, manager)
    assert steam.entries()[0]["icon"].endswith(f"{APP_ID}_icon.png") and steam_guard.load_pending() == []


def test_a_chosen_icon_reaches_the_shortcut(steam, manager, game, monkeypatch):
    grid = steam.config / "grid"
    manager.add_to_running_steam(game, "Sample VN")
    Image.new("RGB", (64, 64), "red").save(grid / f"{APP_ID}_icon.png")
    assert manager.show_icon(APP_ID, "Sample VN") == manager.ICON_WAITS  # no connection, and Steam has no path to it
    assert manager.show_icon(APP_ID, "Sample VN") == manager.ICON_WAITS
    assert [item["kind"] for item in steam_guard.load_pending()] == ["shortcut_icon"]
    with Debugger(steam) as server:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        assert manager.show_icon(APP_ID, "Sample VN") == manager.ICON_AFTER_START  # its first one
        assert manager.show_icon(APP_ID, "Sample VN") == manager.ICON_NOW
        server.shutdown()
        (steam.root.parent / "debugger").unlink()
    assert manager.show_icon(APP_ID, "Sample VN") == manager.ICON_AFTER_START  # Steam knows the path
    close_steam(monkeypatch)
    data = load_shortcuts_vdf(steam.shortcuts)
    data["shortcuts"]["0"]["icon"] = ""
    write_shortcuts_vdf(steam.shortcuts, data)
    assert manager.show_icon(APP_ID, "Sample VN") == manager.ICON_AFTER_START
    assert steam.entries()[0]["icon"] == str(grid / f"{APP_ID}_icon.png")


def test_a_game_added_without_an_icon_gets_it_later(steam, manager, game):
    manager.add_to_running_steam(game, "Sample VN")
    (game / "Game.exe").write_bytes(program(icon("red")))
    assert manager.give_missing_icons() == 0  # the connection is off
    with Debugger(steam) as server:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        assert (manager.give_missing_icons(), manager.give_missing_icons()) == (1, 0)
        assert server.icons == [RED]
        server.shutdown()


@pytest.mark.parametrize("clients", [[], [steam_guard.SteamClient(5, True)]])
def test_only_a_native_steam_that_runs_is_asked(steam, monkeypatch, clients):
    assert steam_live.available(steam.root)
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda **_kw: clients)
    assert not steam_live.available(steam.root)


def test_a_waiting_change_for_the_shortcut_goes_first(temp_config_dir):
    change = {"kind": "add_shortcut", "game_path": "/games/a", "app_name": "Sample VN"}
    assert not steam_guard.shortcut_waits(change)
    steam_guard.queue_change({"kind": "remove_shortcut", "app_name": "Other", "exe_path": "/games/a/Game.exe"})
    assert steam_guard.shortcut_waits(change)
    assert not steam_guard.shortcut_waits({**change, "game_path": "/games/b"})


# ------------------------------------------------------------ Steam removes it


def test_the_running_steam_removes_it_with_its_art_and_what_furokuya_noted(steam, debugger, manager, game):
    manager.add_to_running_steam(game, "Sample VN", {"vn_id": "v7", "vn_title": "Sample VN"})
    assert manager.config_manager.chosen_novels()
    assert "Sample VN" in manager.remove_from_running_steam("Sample VN", APP_ID, str(game / "Game.exe"))
    assert steam.entries() == [] and list((steam.config / "grid").iterdir()) == []
    assert manager.config_manager.added_shortcuts() == {} and manager.config_manager.chosen_novels() == {}


def test_what_steam_cannot_remove_stays_whole(steam, manager, game, monkeypatch):
    manager.add_to_running_steam(game, "Sample VN")
    with pytest.raises(SteamLiveError):  # the connection is off
        manager.remove_from_running_steam("Sample VN", APP_ID)
    monkeypatch.setattr(steam_live, "CHANGED_SECONDS", 0.3)
    with Debugger(steam) as server:
        server.broken = "RemoveShortcut("
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        with pytest.raises(SteamLiveError):
            manager.remove_from_running_steam("Sample VN", APP_ID)
        server.shutdown()
    assert len(steam.entries()) == 1 and list((steam.config / "grid").iterdir())
    assert manager.config_manager.added_shortcuts() == {str(APP_ID): "Sample VN"}


def test_the_running_steam_renames_it(steam, debugger, manager, game):
    manager.add_to_running_steam(game, "Sample VN")
    manager.rename_in_running_steam(APP_ID, "見本")
    assert steam.entries()[0]["AppName"] == "見本" and manager.config_manager.added_shortcuts() == {str(APP_ID): "見本"}
    with pytest.raises(SteamLiveError):
        manager.rename_in_running_steam(7, "Nobody")
    debugger.title = "Something else"
    with pytest.raises(SteamLiveError):
        manager.rename_in_running_steam(APP_ID, "Other")


def test_a_shortcut_that_is_gone_already_needs_no_closed_steam(steam, manager, game):
    """Removed in Steam itself, while the library still showed it."""
    manager.add_to_running_steam(game, "Sample VN")
    data = load_shortcuts_vdf(steam.shortcuts)
    write_shortcuts_vdf(steam.shortcuts, {**data, "shortcuts": {}})
    assert "did not have" in manager.remove_from_running_steam("Sample VN", APP_ID)
    assert manager.config_manager.added_shortcuts() == {} and list((steam.config / "grid").iterdir()) == []


@pytest.mark.parametrize("known, removed", [(False, True), (True, False), (None, False)])
def test_steam_itself_says_whether_it_removed_one_its_file_still_has(steam, debugger, manager, game, monkeypatch, known, removed):
    manager.add_to_running_steam(game, "Sample VN")
    monkeypatch.setattr(steam_live, "CHANGED_SECONDS", 0.3)
    connection = steam_live.connect()
    with contextlib.closing(connection):
        debugger.run = lambda code: known if "GetAppOverviewByAppID(" in code else True
        assert steam_live.remove(connection, APP_ID, steam.shortcuts) is removed


def test_a_connection_that_is_not_ready_is_tried_once_more(steam, manager, monkeypatch):
    answers = [None, "connected", None, None]
    monkeypatch.setattr(steam_live, "connect", lambda: answers.pop(0))
    monkeypatch.setattr("furokuya.non_steam_manager.time.sleep", lambda _seconds: None)
    (steam.root / steam_connection.SWITCH).touch()
    assert manager._connection() == "connected"
    (steam.root / steam_connection.SWITCH).unlink()
    assert manager._connection() is None and len(answers) == 1  # off: once is enough


def test_an_id_that_two_shortcuts_share_is_not_enough(steam, debugger, manager, game):
    manager.add_to_running_steam(game, "Sample VN")
    data = load_shortcuts_vdf(steam.shortcuts)
    data["shortcuts"]["1"] = {**data["shortcuts"]["0"], "Exe": '"/games/b.exe"'}
    write_shortcuts_vdf(steam.shortcuts, data)
    with pytest.raises(SteamLiveError):
        manager.remove_from_running_steam("Sample VN", APP_ID, "/games/b.exe")
    assert len(steam.entries()) == 2


def test_the_same_removal_that_waits_does_not_hold_it_up(temp_config_dir):
    change = {"kind": "remove_shortcut", "app_name": "Sample VN", "appid_32": 7, "exe_path": "/games/a/Game.exe"}
    steam_guard.queue_change(change)
    assert not steam_guard.shortcut_waits(change)
    assert steam_guard.drop_replaced(change) == 1 and steam_guard.load_pending() == []
    steam_guard.queue_change({"kind": "add_shortcut", "game_path": "/games/a", "app_name": "Sample VN"})
    assert steam_guard.shortcut_waits(change)


def moving_picture():
    buffer = io.BytesIO()
    frames = [Image.new("RGB", (60, 90), color) for color in ("red", "blue")]
    frames[0].save(buffer, format="PNG", save_all=True, append_images=frames[1:], duration=50)
    return buffer.getvalue()


@pytest.mark.parametrize("slot, ending", [("capsule", "p"), ("wide", ""), ("hero", "_hero"), ("logo", "_logo")])
def test_steam_shows_a_new_picture_at_once(steam, debugger, slot, ending):
    grid = steam.config / "grid"
    grid.mkdir(exist_ok=True)
    Image.new("RGB", (60, 90), "green").save(grid / f"400{ending}.jpg")
    assert steam_live.show_new_picture(400, slot, grid)
    assert [path.name for path in grid.iterdir()] == [f"400{ending}.png"]


def test_a_moving_picture_goes_as_it_is(steam, debugger):
    grid = steam.config / "grid"
    grid.mkdir(exist_ok=True)
    sent = []
    debugger.run = lambda code: sent.append(code) or True
    (grid / "400p.png").write_bytes(moving_picture())
    assert steam_live.show_new_picture(400, "capsule", grid)
    assert base64.b64encode(moving_picture()).decode() in sent[-1]


def test_a_picture_steam_does_not_take_stays_in_its_folder(steam, game):
    grid = steam.config / "grid"
    grid.mkdir(exist_ok=True)
    Image.new("RGB", (60, 90), "green").save(grid / "400p.jpg")
    assert not steam_live.show_new_picture(400, "capsule", grid)  # the connection is off
    with Debugger(steam) as server:
        server.broken = "SetCustomArtworkForApp("
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        assert not steam_live.show_new_picture(400, "capsule", grid)
        assert not steam_live.show_new_picture(400, "icon", grid)
        server.shutdown()
    assert [path.name for path in grid.iterdir()] == ["400p.jpg"]


# ------------------------------------------------------------ the window


@pytest.fixture
def app(manager, monkeypatch):
    with open_window() as window:
        window.non_steam_manager.steam_root = manager.steam_root
        window.non_steam_manager.cover_manager = manager.cover_manager
        window.steam_scanner = MagicMock(get_steam_root=lambda: manager.steam_root)
        window.refresh_data = MagicMock()
        yield window


def test_the_page_adds_it_without_closing_steam(app, steam, debugger, game, monkeypatch):
    monkeypatch.setattr(module, "gate_steam_write", lambda *_a, **_kw: pytest.fail("Steam does not have to be closed"))
    page = add_page(app, game, "Sample VN")
    page.add()
    pump(app, lambda: not jobs.busy(app))
    assert not page.alive() and steam.entries()[0]["AppName"] == "Sample VN"
    assert steam_guard.load_pending() == []
    app.refresh_data.assert_called_once_with()


def test_only_the_title_waits_for_steam_to_close(app, steam, game, monkeypatch):
    add_page(app, game, "Sample VN").add()
    pump(app, lambda: not jobs.busy(app))
    [waiting] = steam_guard.load_pending()
    assert (waiting["app_name"], waiting["game_path"]) == ("Sample VN", str(game))
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda **_kw: [])
    steam_guard.apply_pending_changes(
        steam_root=steam.root, handlers=steam_guard.default_handlers(steam.root, lambda: app.non_steam_manager))
    [entry] = steam.entries()
    assert (entry["AppName"], entry["appid"] % 2**32) == ("Sample VN", APP_ID)
    assert steam_guard.load_pending() == []


def test_adding_a_game_again_does_not_close_steam(app, steam, debugger, game, monkeypatch):
    monkeypatch.setattr(module, "gate_steam_write", lambda *_a, **_kw: pytest.fail("Steam does not have to be closed"))
    for title in ("Sample VN", "Sample VN", "Other title"):
        app._rescan_pending = False  # the scan after the one before, which this window does not make
        add_page(app, game, title).add()
        pump(app, lambda: not jobs.busy(app))
        assert [entry["AppName"] for entry in steam.entries()] == [title]


def test_the_question_says_why_steam_has_to_close(app, steam, game, monkeypatch):
    asked = MagicMock()
    monkeypatch.setattr("furokuya.gui.steam_gate.dialogs.confirm", asked)
    app.non_steam_manager.add_to_running_steam(game, "Sample VN")
    add_page(app, game, "Other title").add()
    pump(app, lambda: asked.called)
    assert asked.call_args.args[2].startswith("Steam has this game already, as “Game.exe”. Its title cannot be changed")


def test_a_game_from_steam_has_no_icon_to_choose(app):
    for entry, there in (({"name": "Sample VN", "is_non_steam": False}, False), ({"name": "Sample VN", "is_non_steam": True}, True)):
        page = artwork_page(app, game=entry)
        assert ("Icon" in [item.name for item in page.column]) is there
        page.close()


def test_when_steam_does_not_take_it_the_page_asks_as_before(app, steam, game, monkeypatch):
    monkeypatch.setattr(steam_live, "LISTED_SECONDS", 0.3)
    steam.answers("#!/bin/sh\nexit 0\n")
    asked = []
    monkeypatch.setattr(module, "gate_steam_write", lambda _app, change, *_a, **_kw: asked.append(change["app_name"]))
    page = add_page(app, game, "Sample VN")
    page.add()
    pump(app, lambda: not jobs.busy(app))
    assert asked == ["Sample VN"] and page.alive()
    app.refresh_data.assert_not_called()


def removal_of(game):
    return {"name": "Sample VN", "shortcut_app_id": str(APP_ID), "exe_path": str(game / "Game.exe"), "is_non_steam": True}


def test_the_window_removes_it_without_closing_steam(app, steam, debugger, game, monkeypatch):
    app.non_steam_manager.add_to_running_steam(game, "Sample VN")
    change = {"kind": "remove_shortcut", "app_name": "Sample VN", "appid_32": APP_ID, "exe_path": str(game / "Game.exe")}
    steam_guard.queue_change(change)  # asked for with an older version
    monkeypatch.setattr(app_window, "gate_steam_write", lambda *_a, **_kw: pytest.fail("Steam does not have to be closed"))
    app.run_remove_non_steam(str(APP_ID), removal_of(game))
    pump(app, lambda: not jobs.busy(app))
    assert steam.entries() == [] and steam_guard.load_pending() == []
    app.refresh_data.assert_called_once_with()


def test_without_the_connection_the_removal_waits_as_before(app, steam, game, monkeypatch):
    app.non_steam_manager.add_to_running_steam(game, "Sample VN")
    monkeypatch.setattr(steam_guard, "is_game_mode", lambda: True)
    app.run_remove_non_steam(str(APP_ID), removal_of(game))
    pump(app, lambda: not jobs.busy(app))
    assert [change["kind"] for change in steam_guard.load_pending()] == ["remove_shortcut"] and len(steam.entries()) == 1


def test_the_library_shows_the_title_that_waits(temp_config_dir):
    service = FurokuyaService()
    service.config_manager.note_added_shortcut(APP_ID, "Sample VN")
    shortcut = {"name": "Game.exe", "exe_path": "/games/a/Game.exe", "shortcut_app_id": str(APP_ID)}
    assert service.shortcut_title(shortcut) == "Sample VN"
    assert service.shortcut_title({**shortcut, "name": "Named in Steam"}) == "Named in Steam"
    assert service.shortcut_title({**shortcut, "shortcut_app_id": "2147483649"}) == "Game.exe"
