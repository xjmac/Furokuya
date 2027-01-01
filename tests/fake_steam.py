"""A stand-in for Steam that runs.

Its ``steam`` command writes the shortcut as Steam does, and its debugging connection knows the calls Furokuya uses.
"""

import base64
import hashlib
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

from furokuya import steam_guard, steam_live
from furokuya.config_manager import ConfigManager
from furokuya.non_steam_manager import NonSteamManager
from furokuya.shortcuts_vdf import load_shortcuts_vdf, write_shortcuts_vdf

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
    known = True  # whether Steam itself has the shortcut, whatever its file says

    def __init__(self, steam):
        super().__init__(str(steam.root.parent / "debugger"), Page)
        self.steam = steam
        self.hidden = set()  # the ids in the list "Hidden" of Steam's library
        self.hides = True  # whether it takes a change of that
        self.stores = {"Exe": str, "StartDir": str}  # how it writes down a path it is given
        self.icons = []  # the colour in the middle of each icon Steam was given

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
        if (given := re.search(r"SetShortcut(Exe|StartDir)\((\d+), (\".*\")\)", code)) is not None:
            name, number, path = given.groups()
            data = load_shortcuts_vdf(self.steam.shortcuts)
            for entry in data["shortcuts"].values():
                if entry["appid"] % 2**32 == int(number):
                    entry[name] = self.stores[name](json.loads(path))
            write_shortcuts_vdf(self.steam.shortcuts, data)
        if "RemoveShortcut(" in code:
            number = int(re.search(r"RemoveShortcut\((\d+)\)", code).group(1))
            data = load_shortcuts_vdf(self.steam.shortcuts)
            data["shortcuts"] = {
                index: entry for index, entry in data["shortcuts"].items() if entry["appid"] % 2**32 != number
            }
            write_shortcuts_vdf(self.steam.shortcuts, data)
        if "SetShortcutIcon(" in code:
            number, icon = re.search(r"SetShortcutIcon\((\d+), (\".*\")\)", code).groups()
            path = Path(json.loads(icon))
            assert path.is_file()
            with Image.open(path) as picture:
                self.icons.append(picture.convert("RGBA").getpixel((picture.width // 2, picture.height // 2)))
            data = load_shortcuts_vdf(self.steam.shortcuts)
            for entry in data["shortcuts"].values():
                if entry["appid"] % 2**32 == int(number):
                    entry["icon"] = str(path)
            write_shortcuts_vdf(self.steam.shortcuts, data)
        if "collectionStore" in code:
            number = int(re.search(r"BIsHidden\?\.\((\d+)\)", code).group(1))
            asked = re.search(r"SetAppsAsHidden\(\[(\d+)\], (true|false)\)", code)
            if asked is None:
                return number in self.hidden
            assert int(asked.group(1)) == number
            if self.hides:
                (self.hidden.add if asked.group(2) == "true" else self.hidden.discard)(number)
            return self.hides
        if "GetAppOverviewByAppID(" in code:
            return self.known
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
