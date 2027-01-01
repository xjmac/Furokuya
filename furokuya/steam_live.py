"""Adds and removes games while Steam is running. Steam changes its shortcuts itself, so none of its files is written.

- Steam's "Add to Steam" link (``steam://addnonsteamgame/``) takes the path of a program and
  nothing else. Steam names the shortcut after the file and writes it down within a second.
- Steam's debugging connection can give the shortcut its title, icon and pictures at once. It is
  there only when something switched it on: Decky, or Furokuya when the user agreed
  (``steam_connection.py``), because any program on the device can control Steam through it.
- Removing a shortcut works only over that connection. Steam has no link for it.
- Steam shows a new icon at once when the shortcut has one already, or was added a moment ago.
  One that had none shows its first icon after Steam's next start. The authors of romm-tender
  measured that on a Steam Deck (docs/architecture/steam-non-steam-shortcuts.md there).

Tried on a Steam Deck with SteamOS 3.9.10 in Game Mode. ``SteamClient.Apps.AddShortcut`` is not
used: a game it added from a folder with spaces in its name did not start.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import io
import json
import logging
import os
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Collection, List, Optional, Tuple
from urllib.parse import quote, urlparse

from . import steam_guard
from .exceptions import SteamLiveError
from .grid_art import slot_files
from .pictures import open_picture
from .shortcuts_vdf import ShortcutsVdfError, field, find_entry_by_exe, load_shortcuts_vdf, normalize_exe, quote_path, shortcuts_key, stored_appid

logger = logging.getLogger(__name__)

SENTINEL = Path("/tmp/addnonsteamgamefile")  # Steam takes the path of a local file only while this one exists
# Steam listens on the first of these that is free. The other one can belong to any program.
DEBUGGERS = (("127.0.0.1", 8080), ("::1", 8080))
STEAM_PAGE = "SharedJSContext"
HAND_OVER_SECONDS = 15.0
LISTED_SECONDS = 20.0
CHANGED_SECONDS = 5.0
ANSWER_SECONDS = 10.0
MAX_ANSWER = 4 * 1024 * 1024
# The numbers SetCustomArtworkForApp has for the slots. The icon goes another way (``set_icon``).
ART_NUMBERS = {"capsule": 0, "hero": 1, "logo": 2, "wide": 3}


# ---------------------------------------------------------------- the link


def _command(steam_root: Optional[Path]) -> Optional[str]:
    """The program that hands a link to the Steam that runs, or None when Furokuya cannot use it."""
    clients = steam_guard.running_steam_clients(steam_root=steam_root)
    # The Flatpak has a /tmp of its own, and may not see the game at all.
    if not clients or any(client.flatpak for client in clients):
        return None
    return shutil.which("steam")


def available(steam_root: Optional[Path]) -> bool:
    """Whether a Steam runs that can be asked to add a game."""
    return _command(steam_root) is not None


def _entry_of(shortcuts_file: Path, exe: Path) -> Optional[dict[str, Any]]:
    """The shortcut that starts ``exe``. A file Steam is writing right now counts as one without it."""
    try:
        data = load_shortcuts_vdf(shortcuts_file)
    except (ShortcutsVdfError, OSError):
        return None
    shortcuts = data[shortcuts_key(data)]
    index = find_entry_by_exe(shortcuts, str(exe))
    return shortcuts[index] if index is not None else None


def _wait_until_added(shortcuts_file: Path, exe: Path, process: "subprocess.Popen[bytes]") -> Optional[int]:
    """The id of the new shortcut, as soon as Steam wrote it down.

    The command can take seconds longer to end than Steam to add the game, and a first icon has to follow at once.
    """
    end = time.monotonic() + HAND_OVER_SECONDS + LISTED_SECONDS
    ended = False
    while True:
        entry = _entry_of(shortcuts_file, exe)
        if entry is not None and (app_id := stored_appid(entry)):
            return app_id
        now = time.monotonic()
        if not ended and process.poll() is not None:
            ended, end = True, min(end, now + LISTED_SECONDS)
        if now >= end:
            return None
        time.sleep(0.05)


def _wait_for_entry(shortcuts_file: Path, exe: Path, seconds: float, title: str) -> Optional[dict[str, Any]]:
    """The shortcut of ``exe`` once Steam wrote it down with ``title``."""
    end = time.monotonic() + seconds
    while True:
        entry = _entry_of(shortcuts_file, exe)
        if entry is not None and stored_appid(entry) and title == field(entry, "AppName"):
            return entry
        if time.monotonic() >= end:
            return None
        time.sleep(0.25)


def add(exe: Path, shortcuts_file: Path, steam_root: Optional[Path]) -> int:
    """Have Steam add ``exe``. Returns the id of the new shortcut at once, so that its icon can follow.

    Raises SteamLiveError when Steam did not do it. Not for the Tk thread: it can take half a minute.
    """
    command = _command(steam_root)
    if command is None:
        raise SteamLiveError("Steam cannot be asked to add a game.")
    try:
        SENTINEL.touch()
        # In a session of its own: a command that had to start Steam becomes Steam, and outlives this window.
        process = subprocess.Popen(
            [command, f"steam://addnonsteamgame/{quote(str(exe), safe='')}"], start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise SteamLiveError(f"Steam could not be asked to add the game ({exc}).") from exc
    app_id = _wait_until_added(shortcuts_file, exe, process)
    if process.poll() is None:  # wait for its end elsewhere, or it stays in the list of processes
        threading.Thread(target=process.wait, name="FurokuyaSteamCommand", daemon=True).start()
    if app_id is None:
        raise SteamLiveError("Steam did not add the game.")
    return app_id


# ---------------------------------------------------------------- the debugging connection


def _host(address: Tuple[str, int]) -> str:
    """As it stands in a web address."""
    return f"[{address[0]}]:{address[1]}" if ":" in address[0] else f"{address[0]}:{address[1]}"


# What Steam knows about a game, for code that begins with it. ``%(id)d`` is the id of the game.
DETAILS = """
const details = () => new Promise((resolve) => {
  let watch, done = (value) => { setTimeout(() => watch?.unregister?.(), 0); resolve(value); };
  watch = SteamClient.Apps.RegisterForAppDetails(%(id)d, (found) => { if (found) done(found); });
  setTimeout(() => done(null), 1500);
});
"""


class Connection:
    """A WebSocket to Steam's own page, enough to run one line of code at a time."""

    def __init__(self, address: Tuple[str, int], path: str):
        self._socket = socket.create_connection(address, timeout=ANSWER_SECONDS)
        self._data = b""
        self._number = 0
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            self._socket.sendall((
                f"GET {path} HTTP/1.1\r\nHost: {_host(address)}\r\nUpgrade: websocket\r\n"
                f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode())
            while b"\r\n\r\n" not in self._data:
                self._more()
            head, self._data = self._data.split(b"\r\n\r\n", 1)
            if b" 101 " not in head.split(b"\r\n")[0]:
                raise OSError("Steam refused the connection")
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._socket.close()

    def _more(self) -> None:
        got = self._socket.recv(65536)
        if not got:
            raise OSError("Steam closed the connection")
        self._data += got
        if len(self._data) > MAX_ANSWER:
            raise OSError("Steam's answer is too long")

    def _take(self, count: int) -> bytes:
        while len(self._data) < count:
            self._more()
        got, self._data = self._data[:count], self._data[count:]
        return got

    def _send(self, kind: int, body: bytes) -> None:
        size = len(body)
        if size < 126:
            head = struct.pack("!BB", 0x80 | kind, 0x80 | size)
        elif size < 65536:
            head = struct.pack("!BBH", 0x80 | kind, 0xFE, size)
        else:
            head = struct.pack("!BBQ", 0x80 | kind, 0xFF, size)
        mask = os.urandom(4)
        stream = (mask * (size // 4 + 1))[:size]
        hidden = (int.from_bytes(body, "big") ^ int.from_bytes(stream, "big")).to_bytes(size, "big")
        self._socket.sendall(head + mask + hidden)

    def _message(self) -> Any:
        whole = b""
        while True:
            first, second = self._take(2)
            size = second & 0x7F
            if size == 126:
                size = struct.unpack("!H", self._take(2))[0]
            elif size == 127:
                size = struct.unpack("!Q", self._take(8))[0]
            body, kind = self._take(size), first & 0x0F
            if kind == 9:
                self._send(10, body)
            elif kind == 8:
                raise OSError("Steam closed the connection")
            elif kind in (0, 1):
                whole += body
                if first & 0x80:
                    return json.loads(whole)

    def run(self, code: str) -> Any:
        """What ``code``, the body of an async function, returns. Raises OSError or ValueError when it fails."""
        self._number += 1
        self._send(1, json.dumps({"id": self._number, "method": "Runtime.evaluate", "params": {
            "expression": f"(async () => {{ {code} }})()", "awaitPromise": True, "returnByValue": True,
        }}).encode())
        end = time.monotonic() + ANSWER_SECONDS
        while True:
            answer = self._message()
            if isinstance(answer, dict) and answer.get("id") == self._number:
                break
            if time.monotonic() > end:
                raise OSError("Steam did not answer")
        result = answer.get("result") or {}
        problem = answer.get("error") or result.get("exceptionDetails")
        if problem:
            raise OSError(f"Steam could not do it: {str(problem)[:300]}")
        return (result.get("result") or {}).get("value")


def connect() -> Optional[Connection]:
    """The connection to the Steam that runs, or None when it is off or only other programs answer there."""
    for address in DEBUGGERS:
        connection = _connect(address)
        if connection is not None:
            return connection
    return None


def _connect(address: Tuple[str, int]) -> Optional[Connection]:
    connection: Optional[Connection] = None
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://{_host(address)}/json", timeout=3) as answer:
            pages = json.loads(answer.read(MAX_ANSWER))
        page = next((p for p in pages if isinstance(p, dict) and p.get("title") == STEAM_PAGE), None)
        if page is None:
            return None
        connection = Connection(address, urlparse(str(page["webSocketDebuggerUrl"])).path)
        if connection.run("return typeof SteamClient !== 'undefined' && !!SteamClient.Apps?.SetShortcutName"):
            return connection
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
        logger.info("Steam's debugging connection is not at %s: %s", _host(address), exc)
    if connection is not None:
        connection.close()
    return None


def rename(connection: Connection, app_id: int, title: str, exe: Path, shortcuts_file: Path) -> bool:
    """Give the shortcut its title. True once Steam wrote it down."""
    try:
        connection.run(f"await SteamClient.Apps.SetShortcutName({int(app_id)}, {json.dumps(title)}); return true;")
    except (OSError, ValueError) as exc:
        logger.warning("Steam did not rename the shortcut %s: %s", app_id, exc)
        return False
    return _wait_for_entry(shortcuts_file, exe, CHANGED_SECONDS, title) is not None


def set_exe(connection: Connection, app_id: int, exe: str, folder: str, shortcuts_file: Path) -> bool:
    """Have the shortcut start ``exe`` in ``folder``. It keeps its id. True once Steam wrote both down as they should be.

    The authors of romm-tender changed the program of 826 shortcuts this way, and every id stayed (the document above).
    """
    def program_is_right(stored: str) -> bool:
        # Without the quotes, Steam takes what comes after a space for an argument.
        return stored == quote_path(exe) or (stored == exe and " " not in exe)

    def folder_is_right(stored: str) -> bool:
        return normalize_exe(stored).rstrip("/") == folder.rstrip("/")

    return (
        _set_path(connection, app_id, "SetShortcutExe", "Exe", exe, program_is_right, shortcuts_file)
        and _set_path(connection, app_id, "SetShortcutStartDir", "StartDir", folder, folder_is_right, shortcuts_file)
    )


def _set_path(
    connection: Connection, app_id: int, call: str, name: str, path: str, is_right: Callable[[str], bool], shortcuts_file: Path
) -> bool:
    """Hand Steam a path in quotes, as its own shortcuts have it. A Steam that adds quotes itself gets it without them."""
    for text in (quote_path(path), path):
        try:
            connection.run(f"await SteamClient.Apps.{call}({int(app_id)}, {json.dumps(text)}); return true;")
        except (OSError, ValueError) as exc:
            logger.warning("Steam did not take the %s of %s: %s", name, app_id, exc)
            return False
        end = time.monotonic() + CHANGED_SECONDS
        while True:
            with contextlib.suppress(ShortcutsVdfError, OSError):  # Steam may be writing it right now
                data = load_shortcuts_vdf(shortcuts_file)
                if any(
                    stored_appid(entry) == app_id and is_right(str(field(entry, name) or ""))
                    for entry in data[shortcuts_key(data)].values()
                ):
                    return True
            if time.monotonic() >= end:
                break
            time.sleep(0.25)
    logger.warning("Steam did not write down the %s of %s", name, app_id)
    return False


def set_icon(connection: Connection, app_id: int, icon: Path, shortcuts_file: Path) -> bool:
    """Point the shortcut at this picture, a PNG. Steam reads it again, also at the same path. True once Steam wrote it down.

    Steam can lose what is set before its own page knows a new shortcut, which takes it about a tenth of a second.
    """
    try:
        connection.run(
            f"const known = () => typeof appStore === 'undefined' || !!appStore.GetAppOverviewByAppID({int(app_id)}); "
            "for (let tries = 0; tries < 50 && !known(); tries++) await new Promise((resolve) => setTimeout(resolve, 20)); "
            f"await SteamClient.Apps.SetShortcutIcon({int(app_id)}, {json.dumps(str(icon))}); return true;"
        )
    except (OSError, ValueError) as exc:
        logger.warning("Steam did not take the icon of %s: %s", app_id, exc)
        return False
    end = time.monotonic() + CHANGED_SECONDS
    while True:
        with contextlib.suppress(ShortcutsVdfError, OSError):  # Steam may be writing it right now
            data = load_shortcuts_vdf(shortcuts_file)
            if any(
                stored_appid(entry) == app_id and field(entry, "icon") == str(icon)
                for entry in data[shortcuts_key(data)].values()
            ):
                return True
        if time.monotonic() >= end:
            logger.warning("Steam did not write down the icon of %s", app_id)
            return False
        time.sleep(0.25)


def log_icon(connection: Connection, app_id: int) -> None:
    """Note whether Steam's page has an icon for the shortcut now. Without one it shows after Steam's next start."""
    with contextlib.suppress(OSError, ValueError):
        has = connection.run(
            f"const app = typeof appStore === 'undefined' ? null : appStore.GetAppOverviewByAppID({int(app_id)}); "
            "return app ? !!(app.icon_data || app.icon_hash) : null;"
        )
        logger.info("Steam's page has an icon for the shortcut %s: %s", app_id, has)


def remove(connection: Connection, app_id: int, shortcuts_file: Path) -> bool:
    """Have Steam remove the shortcut with this id. True once it is gone from Steam's file."""
    try:
        connection.run(f"await SteamClient.Apps.RemoveShortcut({int(app_id)}); return true;")
    except (OSError, ValueError) as exc:
        logger.warning("Steam did not remove the shortcut %s: %s", app_id, exc)
        return False
    end = time.monotonic() + CHANGED_SECONDS
    while True:
        with contextlib.suppress(ShortcutsVdfError, OSError):  # Steam may be writing it right now
            data = load_shortcuts_vdf(shortcuts_file)
            if not any(stored_appid(entry) == app_id for entry in data[shortcuts_key(data)].values()):
                return True
        if time.monotonic() >= end:
            return _is_gone(connection, app_id)
        time.sleep(0.25)


def _is_gone(connection: Connection, app_id: int) -> bool:
    """Whether Steam itself does not know the shortcut any more, although its file still has it."""
    try:
        known = connection.run(
            f"return typeof appStore === 'undefined' ? null : !!appStore.GetAppOverviewByAppID({int(app_id)});"
        )
    except (OSError, ValueError) as exc:
        logger.warning("Steam did not say whether it still has the shortcut %s: %s", app_id, exc)
        return False
    logger.info("Steam's file still has the shortcut %s. Steam itself has it: %s", app_id, known)
    return known is False


# The list "Hidden" in Steam's library. ``IsHidden`` in shortcuts.vdf looks like it, but Steam ignores that.
_HIDING = """
const store = typeof collectionStore === 'undefined' ? null : collectionStore;
if (typeof store?.SetAppsAsHidden !== 'function') return null;
const pause = () => new Promise((resolve) => setTimeout(resolve, 250));
const hidden = () => !!store.BIsHidden?.(%(id)d)
  || [...(store.GetCollection?.('hidden')?.allApps ?? [])].some((app) => app.appid === %(id)d);
"""
_IS_HIDDEN = _HIDING + "return hidden();"
_SET_HIDDEN = _HIDING + """
for (let i = 0; i < 16 && !appStore.GetAppOverviewByAppID(%(id)d); i++) await pause();  // it was added a moment ago
if (hidden() === %(hide)s) return true;
await store.SetAppsAsHidden([%(id)d], %(hide)s);
for (let i = 0; i < 12; i++) {
  if (hidden() === %(hide)s) return true;
  await pause();
}
return false;
"""


def is_hidden(connection: Connection, app_id: int) -> Optional[bool]:
    """Whether Steam hides the game in its library. None when it does not say."""
    try:
        answer = connection.run(_IS_HIDDEN % {"id": int(app_id)})
    except (OSError, ValueError) as exc:
        logger.info("Steam did not say whether it hides %s: %s", app_id, exc)
        return None
    return answer if isinstance(answer, bool) else None


def set_hidden(connection: Connection, app_id: int, hide: bool) -> bool:
    """Hide the game in Steam's library, or show it again. True once Steam says that it is so."""
    try:
        answer = connection.run(_SET_HIDDEN % {"id": int(app_id), "hide": json.dumps(hide)})
    except (OSError, ValueError) as exc:
        logger.warning("Steam did not change whether it hides %s: %s", app_id, exc)
        return False
    if answer is not True:
        logger.warning("Steam did not change whether it hides %s: %s", app_id, "it cannot" if answer is None else "nothing happened")
    return answer is True


def show_pictures(connection: Connection, app_id: int, grid_dir: Path, slots: Collection[str] = tuple(ART_NUMBERS)) -> bool:
    """Hand Steam the pictures in its folder, which it otherwise reads only when it starts.

    Steam stores each as a PNG of its own. The same picture in another format then goes.
    True when it took all there are of ``slots``.
    """
    taken = True
    for slot in slots:
        number = ART_NUMBERS[slot]
        files = slot_files(grid_dir, str(app_id), slot)
        if not files:
            continue
        try:
            picture = files[0].read_bytes()
            if files[0].suffix != ".png":  # one that is there as a PNG may be a moving one, and goes as it is
                buffer = io.BytesIO()
                open_picture(picture).save(buffer, format="PNG")
                picture = buffer.getvalue()
            data = base64.b64encode(picture).decode()
            connection.run(
                f"await SteamClient.Apps.SetCustomArtworkForApp({int(app_id)}, '{data}', 'png', {number}); return true;"
            )
            _drop_doubles(grid_dir, app_id, slot, files)
        except (OSError, ValueError) as exc:  # the file stays, so the picture is there after Steam's next start
            logger.warning("Steam did not take the %s picture of %s: %s", slot, app_id, exc)
            taken = False
    return taken


def show_new_picture(app_id: int, slot: str, grid_dir: Path) -> bool:
    """Have the Steam that runs show the picture that was just put in its folder. Not for the Tk thread."""
    if slot not in ART_NUMBERS:
        return False
    connection = connect()
    if connection is None:
        return False
    try:
        return show_pictures(connection, app_id, grid_dir, (slot,))
    finally:
        connection.close()


def _drop_doubles(grid_dir: Path, app_id: int, slot: str, sent: List[Path]) -> None:
    if any(path.suffix == ".png" for path in sent):
        return  # Steam wrote over it
    end = time.monotonic() + 2.0
    while time.monotonic() < end:
        if any(path not in sent for path in slot_files(grid_dir, str(app_id), slot)):
            for path in sent:
                path.unlink(missing_ok=True)
            return
        time.sleep(0.1)
