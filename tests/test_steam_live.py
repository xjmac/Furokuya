"""Adding a game while Steam runs, against a stand-in for Steam.

Its ``steam`` command writes the shortcut as Steam does, and its debugging connection knows the two calls Furokuya uses.
"""

import base64
import hashlib
import io
import json
import re
import socket
import socketserver
import struct
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PIL import Image

from tests._window import add_page, open_window, pump
from furokuya import steam_guard, steam_live
from furokuya.config_manager import ConfigManager
from furokuya.exceptions import SteamLiveError
from furokuya.gui import add_page as module
from furokuya.gui import app_window, jobs
from furokuya.ipc_service import FurokuyaService
from furokuya.non_steam_manager import NonSteamManager
from furokuya.shortcuts_vdf import load_shortcuts_vdf, write_shortcuts_vdf

pytestmark = pytest.mark.usefixtures("steam_question_answered")

APP_ID = 2988863485
STEAM = """#!{python}
import sys
from pathlib import Path
from urllib.parse import unquote
sys.path.insert(0, {repository!r})
from furokuya.shortcuts_vdf import load_shortcuts_vdf, write_shortcuts_vdf
link = "steam://addnonsteamgame/"
if Path({sentinel!r}).exists() and sys.argv[1].startswith(link):
    Path({sentinel!r}).unlink()
    game, path = Path(unquote(sys.argv[1][len(link):])), Path({shortcuts!r})
    data = load_shortcuts_vdf(path)
    data["shortcuts"][str(len(data["shortcuts"]))] = {{
        "appid": {app_id} - 2**32, "AppName": game.name, "Exe": f'"{{game}}"', "StartDir": f"{{game.parent}}/",
        "LaunchOptions": "", "tags": {{}},
    }}
    write_shortcuts_vdf(path, data)
"""


class FakeSteam:
    def __init__(self, tmp_path):
        self.address = steam_live.DEBUGGERS[0]
        self.held = []
        self.other = None  # what a program at the other address answers with
        self.root = tmp_path / "Steam"
        self.config = self.root / "userdata" / "10001" / "config"
        self.shortcuts = self.config / "shortcuts.vdf"
        self.sentinel = tmp_path / "addnonsteamgamefile"
        self.config.mkdir(parents=True)
        self.command = tmp_path / "steam-bin" / "steam"
        self.command.parent.mkdir()
        self.answers(STEAM)

    def answers(self, script):
        self.command.write_text(script.format(
            python=sys.executable, repository=str(Path(__file__).parents[1]), sentinel=str(self.sentinel),
            shortcuts=str(self.shortcuts), app_id=APP_ID,
        ), encoding="utf-8")
        self.command.chmod(0o755)

    def entries(self):
        return list(load_shortcuts_vdf(self.shortcuts)["shortcuts"].values())


class Page(socketserver.StreamRequestHandler):
    """Steam's page: a list of pages, then a WebSocket."""

    def handle(self):
        asked = self.rfile.readline()
        head = {}
        while (line := self.rfile.readline().strip()):
            name, _, value = line.decode().partition(": ")
            head[name.lower()] = value
        assert head["host"] == steam_live._host(self.server.steam.address)
        if b" /json " in asked:
            pages = json.dumps([{"title": "Steam"}, {
                "title": self.server.title, "webSocketDebuggerUrl": "ws://127.0.0.1:1/devtools/page/7",
            }]).encode()
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(pages) + pages)
            return
        assert b" /devtools/page/7 " in asked
        accept = base64.b64encode(hashlib.sha1(
            (head["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
        self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        while (first := self.rfile.read(2)):
            size = first[1] & 0x7F
            if size > 125:
                size = struct.unpack("!H" if size == 126 else "!Q", self.rfile.read(2 if size == 126 else 8))[0]
            mask, body = self.rfile.read(4), self.rfile.read(size)
            question = json.loads(bytes(byte ^ mask[at % 4] for at, byte in enumerate(body)))
            try:
                result = {"result": {"value": self.server.run(question["params"]["expression"])}}
            except RuntimeError as exc:
                result = {"exceptionDetails": {"text": str(exc)}}
            self._say({"method": "Runtime.somethingElse"})
            self._say({"id": question["id"], "result": result})

    def _say(self, message):
        body = json.dumps(message).encode()
        self.wfile.write(bytes((0x81, 126)) + struct.pack("!H", len(body)) + body)


class LocalSocket(socket.socket):
    def setsockopt(self, *_options):
        """The options of TCP."""


class Debugger(socketserver.ThreadingUnixStreamServer):
    """On a local socket: the tests have no network, not even their own machine."""

    daemon_threads = True
    title = "SharedJSContext"
    broken = ""

    def __init__(self, steam):
        super().__init__(str(steam.root.parent / "debugger"), Page)
        self.steam = steam

    def run(self, code):
        if self.broken and self.broken in code:
            raise RuntimeError("it broke")
        if "SetShortcutName(" in code:
            number, title = re.search(r"SetShortcutName\((\d+), (\".*\")\)", code).groups()
            data = load_shortcuts_vdf(self.steam.shortcuts)
            for entry in data["shortcuts"].values():
                if entry["appid"] % 2**32 == int(number):
                    entry["AppName"] = json.loads(title)
            write_shortcuts_vdf(self.steam.shortcuts, data)
        if "RemoveShortcut(" in code:
            number = int(re.search(r"RemoveShortcut\((\d+)\)", code).group(1))
            data = load_shortcuts_vdf(self.steam.shortcuts)
            data["shortcuts"] = {
                index: entry for index, entry in data["shortcuts"].items() if entry["appid"] % 2**32 != number
            }
            write_shortcuts_vdf(self.steam.shortcuts, data)
        if "SetCustomArtworkForApp(" in code:
            number, picture, slot = re.search(r"ForApp\((\d+), '([^']+)', 'png', (\d)\)", code).groups()
            ending = {"0": "p", "1": "_hero", "2": "_logo", "3": ""}[slot]
            (self.steam.config / "grid" / f"{number}{ending}.png").write_bytes(base64.b64decode(picture))
        return True


@pytest.fixture
def steam(tmp_path, monkeypatch):
    made = FakeSteam(tmp_path)
    monkeypatch.setattr(steam_live, "SENTINEL", made.sentinel)
    monkeypatch.setattr(steam_live, "LISTED_SECONDS", 3.0)
    monkeypatch.setattr(steam_live, "CHANGED_SECONDS", 3.0)
    monkeypatch.setattr(steam_live.shutil, "which", lambda name: str(made.command) if name == "steam" else None)
    monkeypatch.setattr(steam_guard, "running_steam_clients", lambda **_kw: [steam_guard.SteamClient(5, False)])
    blocked = socket.create_connection

    def connect(address, *args, **kwargs):
        if tuple(address) not in steam_live.DEBUGGERS:
            return blocked(address, *args, **kwargs)
        if tuple(address) != made.address:
            if made.other is None:
                raise ConnectionRefusedError
            ours, theirs = socket.socketpair()
            theirs.sendall(made.other)
            theirs.shutdown(socket.SHUT_WR)
            made.held.append(theirs)
            client = LocalSocket(fileno=ours.detach())
            return client
        client = LocalSocket(socket.AF_UNIX)
        try:
            client.connect(str(tmp_path / "debugger"))
        except OSError:
            client.close()
            raise
        return client

    monkeypatch.setattr(socket, "create_connection", connect)
    return made


@pytest.fixture
def debugger(steam):
    with Debugger(steam) as server:
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def game(tmp_path):
    folder = tmp_path / "VN" / "Bunny's 100% Sample VN ü"
    folder.mkdir(parents=True)
    (folder / "Game.exe").write_bytes(b"MZ")
    return folder


@pytest.fixture
def manager(steam, temp_config_dir):
    covers = MagicMock()

    def fill(app_id, steam_root):
        Image.new("RGB", (600, 900), "green").save(steam_root.joinpath("userdata", "10001", "config", "grid", f"{app_id}p.jpg"))

    covers.fill_grid_from_cache.side_effect = fill
    scanner = MagicMock()
    scanner.bundled_db = {}
    return NonSteamManager(steam_root=steam.root, vndb_scanner=scanner, cover_manager=covers, config_manager=ConfigManager())


# ------------------------------------------------------------ Steam adds it


def test_with_the_connection_the_game_has_its_title_and_cover_at_once(steam, debugger, manager, game):
    title = "Sample \"VN\" ü \\ 'x'"
    assert manager.add_to_running_steam(game, title) == (APP_ID, True)
    [entry] = steam.entries()
    assert (entry["AppName"], entry["Exe"]) == (title, f'"{game / "Game.exe"}"')
    # One picture for the slot: Steam's own.
    [cover] = (steam.config / "grid").iterdir()
    assert cover.name == f"{APP_ID}p.png"
    with Image.open(io.BytesIO(cover.read_bytes())) as picture:
        assert (picture.format, picture.size) == ("PNG", (600, 900))
    assert manager.config_manager.added_shortcuts() == {str(APP_ID): title}


def test_without_the_connection_the_title_has_to_wait(steam, manager, game):
    assert manager.add_to_running_steam(game, "Sample VN") == (APP_ID, False)
    assert steam.entries()[0]["AppName"] == "Game.exe"
    assert [path.name for path in (steam.config / "grid").iterdir()] == [f"{APP_ID}p.jpg"]


@pytest.mark.parametrize("broken, titled, cover", [
    ("SetShortcutName(", False, "p.png"), ("SetCustomArtworkForApp(", True, "p.jpg"), ("typeof SteamClient", False, "p.jpg"),
])
def test_a_call_that_fails_leaves_the_game_added(steam, debugger, manager, game, broken, titled, cover):
    debugger.broken = broken
    assert manager.add_to_running_steam(game, "Sample VN") == (APP_ID, titled)
    assert [path.name for path in (steam.config / "grid").iterdir()] == [f"{APP_ID}{cover}"]


def test_another_program_at_that_port_is_left_alone(steam, debugger, manager, game):
    debugger.title = "Something else"
    assert manager.add_to_running_steam(game, "Sample VN") == (APP_ID, False)


@pytest.mark.parametrize("answer", [
    b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 15\r\nConnection: close\r\n\r\n<!doctype html>",
    b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
    b"SSH-2.0-Sample\r\n",
    None,
])
def test_steam_is_found_at_its_second_address(steam, debugger, manager, game, answer):
    steam.address, steam.other = ("::1", 8080), answer
    assert manager.add_to_running_steam(game, "Sample VN") == (APP_ID, True)


def test_a_steam_that_does_not_add_it(steam, manager, game, monkeypatch):
    monkeypatch.setattr(steam_live, "LISTED_SECONDS", 0.3)
    steam.answers("#!/bin/sh\nexit 0\n")
    with pytest.raises(SteamLiveError):
        manager.add_to_running_steam(game, "Sample VN")
    assert manager.config_manager.added_shortcuts() == {}


def test_a_game_steam_has_already_is_not_added_twice(steam, manager, game):
    manager.add_to_running_steam(game, "Sample VN")
    with pytest.raises(SteamLiveError):
        manager.add_to_running_steam(game, "Other title")
    assert len(steam.entries()) == 1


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
    assert steam_guard.drop_same_removals(change) == 1 and steam_guard.load_pending() == []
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
