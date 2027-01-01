"""The error log of one game: a file the user can give to someone who may know what is wrong. Nothing is sent.

It says how the game and the computer are set, and ends with the log Proton wrote. Proton writes one only when it is
asked to, so ``game_starter.record`` turns that on for one start. Names, folders and the Steam account are taken out
of everything before anyone sees it, see ``Cleaner``.
"""

from __future__ import annotations

import logging
import os
import platform
import pwd
import re
import socket
import subprocess
import time
from pathlib import Path
from typing import Iterable, List, NamedTuple, Optional, Pattern, Sequence

from . import game_fixes, game_starter, steam_compat, steam_paths, steam_guard, video_files
from .install_folder import desktop_folder
from .proton_builds import ProtonUse, used_by
from .safe_write import atomic_write_text
from .steam_compat import Place
from .version import get_version

logger = logging.getLogger(__name__)

REMOVED = "removed"
FIRST, LAST = 1024 * 1024, 4 * 1024 * 1024  # what is kept of a long log, in bytes
_SHORT = 3  # a name of so few letters is part of many words
# What such a name says about nobody. SteamOS calls every user "deck", and every game in Proton runs as "steamuser".
_NOBODY = frozenset({
    "computer", "deck", "desktop", "fedora", "game", "games", "gamer", "home", "linux", "localhost", "none", "proton", "root", "steam",
    "steamdeck", "steamos", "steamuser", "ubuntu", "user", "users", "windows", "wine",
})
_BETWEEN = r"(?:/|\\{1,4})"  # Wine writes C:\\folder
_DRIVE = r"(?:\b[A-Za-z]:)?"
_NUMBERS = (r"(?<!\d)7656119\d{10}(?!\d)", r"\[U:\d:\d+\]", r"STEAM_\d:\d:\d+", r"(?<=userdata/)\d+", r"(?<=userdata\\\\)\d+")
_EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"


# ---------------------------------------------------------------- what is taken out


def _spellings(text: str) -> str:
    r"""A pattern for the text as it is, and as Wine writes it: every letter that is not plain ASCII as ``\x3042``."""
    wine = "".join(
        char if " " <= char <= "~" else "".join(f"\\x{int.from_bytes(pair, 'big'):04x}" for pair in _pairs(char)) for char in text
    )
    return re.escape(text) if wine == text else f"(?:{re.escape(text)}|{re.escape(wine)})"


def _pairs(char: str) -> List[bytes]:
    raw = char.encode("utf-16-be", "surrogatepass")
    return [raw[at:at + 2] for at in range(0, len(raw), 2)]


def _folder(path: Path) -> str:
    return _DRIVE + "".join(_BETWEEN + _spellings(part) for part in path.parts[1:])


def _both(paths: Iterable[Path]) -> List[Path]:
    """Also where links lead to, the longest first. Folders that everybody has are left out."""
    found = {way for path in paths for way in (Path(path), Path(os.path.realpath(path))) if len(way.parts) > 1}
    return sorted(found, key=lambda path: (-len(path.parts), str(path)))


class Cleaner:
    """Takes the names, the numbers and the folders of the user out of a text."""

    def __init__(self, names: Iterable[str], numbers: Iterable[str], kept: Iterable[Path], private: Iterable[Path]):
        """What stands inside a ``kept`` folder stays, only the way to it goes. Of a ``private`` one nothing stays."""
        ends = r"(?=[/\\\"':;,)\]]|$)"
        ways = "|".join(_folder(path) for path in _both(kept))
        self._kept: Optional[Pattern[str]] = re.compile(f"(?:{ways}){ends}", re.IGNORECASE | re.MULTILINE) if ways else None
        anyones = (rf"{_DRIVE}{_BETWEEN}(?:var{_BETWEEN})?home{_BETWEEN}", rf"{_DRIVE}{_BETWEEN}(?:run{_BETWEEN})?media{_BETWEEN}",
                   rf"{_DRIVE}{_BETWEEN}mnt{_BETWEEN}", r"(?:(?<!\w)~|\$HOME|\$\{HOME\})/")
        ways = "|".join((*(_folder(path) + ends for path in _both(private)), *anyones))
        # In quotes everything up to the closing one goes. Without them a space may be part of the name, so all of the line goes.
        self._private = re.compile(
            rf"(?<=\")(?:{ways})[^\"\n]*|(?<=')(?:{ways})(?:[^'\n]|'(?=\w))*|(?:{ways})(?:[^\":\n]|:(?![/\d\s]|$))*",
            re.IGNORECASE | re.MULTILINE,
        )
        words = [re.escape(number) if not number.isdigit() else rf"(?<!\d){number}(?!\d)" for number in sorted(set(numbers)) if number]
        for name in sorted({name.strip() for name in names}, key=lambda name: (-len(name), name)):
            if name and name.lower() not in _NOBODY:
                words.append(_spellings(name) if len(name) > _SHORT else rf"(?<!\w){_spellings(name)}(?!\w)")
        self._words = re.compile("|".join((_EMAIL, *_NUMBERS, *words)), re.IGNORECASE)

    def __call__(self, text: str) -> str:
        if self._kept is not None:
            text = self._kept.sub(REMOVED, text)
        return self._words.sub(REMOVED, self._private.sub(REMOVED, text))


class Game(NamedTuple):
    """What the page of the game knows."""

    title: str
    engine: str
    patch: str
    path: Optional[Path]
    non_steam: bool


def cleaner(game: Game, place: Place) -> Cleaner:
    home, names, numbers = Path.home(), [Path.home().name, socket.gethostname()], []
    try:
        user = pwd.getpwuid(os.getuid())
        whole = user.pw_gecos.split(",")[0]
        names += [user.pw_name, whole, *whole.split()]
    except KeyError:  # a container without a name for the user
        logger.debug("This user has no name")
    for steam_id, account in steam_paths.read_login_users(place.steam_root).items():
        numbers += [steam_id, steam_paths.account_id_from_steam_id(steam_id) or ""]
        names += [str(account.get(field) or "") for field in ("accountname", "personaname")]
    numbers += [folder.name for folder in steam_paths.profile_dirs(place.steam_root)]
    libraries = [place.library, *steam_paths.library_folders(place.steam_root)]
    kept = [
        place.compatdata, steam_guard.pending_file().parent, place.steam_root / "compatibilitytools.d",
        *(path for library in libraries for path in sorted((library / "steamapps" / "common").glob("Proton*"))),
        *(path for library in libraries for path in sorted((library / "steamapps" / "common").glob("SteamLinuxRuntime*"))),
    ]
    private = [home, place.steam_root, *libraries]
    if game.path is not None:
        kept.append(game.path)
        if len(game.path.parts) > 3:  # such as /games/My novels, and not /games
            private.append(game.path.parent)
    return Cleaner(names, numbers, kept, private)


# ---------------------------------------------------------------- Proton's log


class Recorded(NamedTuple):
    path: Path
    when: float  # it was written last
    ours: bool  # Furokuya asked for it


def recorded(app_id: str, non_steam: bool, share_dir: Optional[Path] = None) -> Optional[Recorded]:
    """The newest log of this game: the one Furokuya asked for, or one the user turned on in the launch options."""
    game_id = int(app_id) << 32 | 0x02000000 if non_steam else int(app_id)
    found: List[Recorded] = []
    ways = [(path, True) for path in game_starter.log_folder(app_id, share_dir).glob("steam-*.log")]
    for path, ours in (*ways, (Path.home() / f"steam-{game_id}.log", False)):
        try:
            info = path.stat()
        except OSError:
            continue
        if info.st_size:
            found.append(Recorded(path, info.st_mtime, ours))
    return max(found, key=lambda one: one.when, default=None)


def forget(app_id: str, share_dir: Optional[Path] = None) -> None:
    """Delete the logs Furokuya asked for, which can be large. One that Proton still writes stays."""
    if game_starter.being_recorded(app_id, share_dir):
        return
    for path in game_starter.log_folder(app_id, share_dir).glob("steam-*.log"):
        try:
            path.unlink()
        except OSError as exc:
            logger.warning("Could not delete the log %s: %s", path, exc)


def _read(path: Path) -> str:
    """All of it, or the start and the end when it is long."""
    with open(path, "rb") as file:
        size = file.seek(0, os.SEEK_END)
        file.seek(0)
        if size <= FIRST + LAST:
            return file.read().decode("utf-8", "replace")
        first = file.read(FIRST).rpartition(b"\n")[0]
        file.seek(size - LAST)
        last = file.read(LAST).partition(b"\n")[2]
    left_out = f"\n\n[Furokuya left out {(size - FIRST - LAST) / 1024 / 1024:.1f} MB here]\n\n"
    return first.decode("utf-8", "replace") + left_out + last.decode("utf-8", "replace")


# ---------------------------------------------------------------- the rest of the file


def _first_line(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip().partition("\n")[0]
    except OSError:
        return ""


def _field(path: str, name: str, sign: str) -> str:
    """The value of the first line ``name<sign>value`` of a file of the system."""
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return next((value.strip().strip('"') for key, _sign, value in (line.partition(sign) for line in lines) if key.strip() == name), "")


def _graphics() -> str:
    try:
        shown = subprocess.run(["lspci"], capture_output=True, text=True, errors="replace", timeout=5, env={**os.environ, "LC_ALL": "C"}).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        logger.info("lspci did not name the graphics card: %s", exc)
        shown = ""
    cards = re.findall(r"^\S+ (?:VGA compatible|3D|Display) controller: (.+)$", shown, re.MULTILINE)
    return ", ".join(cards) or "not known"


def _computer(proton: Optional[ProtonUse]) -> List[str]:
    system = _field("/etc/os-release", "PRETTY_NAME", "=") or platform.system()
    version, memory = _field("/etc/os-release", "VERSION_ID", "="), re.match(r"\d+", _field("/proc/meminfo", "MemTotal", ":"))
    return [
        f"System: {system}{f' {version}' if version and version not in system else ''}, Linux {platform.release()}",
        f"Device: {' '.join(filter(None, map(_first_line, ('/sys/class/dmi/id/sys_vendor', '/sys/class/dmi/id/product_name')))) or 'not known'}",
        f"Graphics card: {_graphics()}",
        f"Processor: {_field('/proc/cpuinfo', 'model name', ':') or platform.machine()}",
        f"Memory: {round(int(memory[0]) / 1024 / 1024)} GB" if memory else "Memory: not known",
        f"Session: {os.environ.get('XDG_CURRENT_DESKTOP') or 'not known'}, {os.environ.get('XDG_SESSION_TYPE') or 'not known'}",
        f"Proton version: {proton.name if proton is not None else 'not known, or the game does not use it'}",
        f"Furokuya: {get_version()}",
    ]


_SAID = {
    game_fixes.TRYING: "not answered yet", game_fixes.YES: "fixed it", game_fixes.PARTLY: "helped in part", game_fixes.NO: "did not help",
    game_fixes.SKIPPED: "skipped",
}
_SETTINGS = {game_starter.LANGUAGE: "Japanese language and time", game_starter.GRAPHICS: "Older graphics mode (WineD3D)"}


def _fixes(place: Place, non_steam: bool) -> List[str]:
    lines: List[str] = []
    try:
        state = game_starter.state(place.steam_root, place.app_id, non_steam)
    except OSError as exc:
        logger.warning("%s", exc)
        lines.append("The launch options could not be read")
    else:
        for what, name in _SETTINGS.items():
            on = "on, by Furokuya" if what in state.on else "on, by the user" if what in state.own else "off"
            lines.append(f"{name}: {on}")
        lines.append(f"Launch options in Steam: {state.options or 'none'}")
    files = video_files.status(place.compatdata)
    lines.append(f"Microsoft's video files: {'installed by Furokuya' if files.ours else 'installed' if files.there else 'not installed'}")
    tries = game_fixes.tries(place.app_id)
    lines.append(f"Tried with Furokuya:{'' if tries else ' nothing'}")
    lines.extend(f"  {one.problem}: {one.shown or one.fix}, {_SAID.get(one.said, one.said)}" for one in tries)
    return lines


def _part(head: str, lines: Sequence[str]) -> str:
    return "\n".join((f"== {head}", *lines, ""))


def write(game: Game, place: Place) -> str:
    """The whole file, with everything private taken out. Not for the Tk thread. Raises OSError."""
    clean, log = cleaner(game, place), recorded(place.app_id, game.non_steam)
    proton = used_by(steam_compat.setting(place.steam_root, place.app_id).tool, place.compatdata)
    known = [
        f"Title: {game.title}", f"Steam: {'not a Steam game' if game.non_steam else f'app {place.app_id}'}",
        f"Engine: {game.engine or 'not known'}", f"Patch: {game.patch}",
    ]
    if log is not None:
        name, text = f"Proton's log, written {_time(log.when)}", clean(_read(log.path))
        if log.ours and game_starter.being_recorded(place.app_id):
            name += ", while the game still ran"
    else:
        name, text = "Proton's log", "None was recorded."
    return "\n".join((
        f"Error log from Furokuya, {_time(time.time())}",
        f'Names, folders and the Steam account were taken out. Where they stood, it says "{REMOVED}".', "",
        _part("The game", known), clean(_part("Fixes and launch options", _fixes(place, game.non_steam))),
        clean(_part("The computer", _computer(proton))), _part(name, (text.rstrip(),)),
    ))


def _time(when: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(when))


def save(text: str, title: str) -> Path:
    """Put it in the downloads, beside earlier ones. Raises OSError."""
    folder = desktop_folder("DOWNLOAD", Path.home(), "Downloads")
    folder.mkdir(parents=True, exist_ok=True)
    name = " ".join(re.sub(r'[\x00-\x1f/\\:*?"<>|]', " ", title).split())[:60].strip(". ") or "game"
    stem, number = f"Error log {name} {time.strftime('%Y-%m-%d')}", 1
    path = folder / f"{stem}.txt"
    while path.exists():
        number += 1
        path = folder / f"{stem} ({number}).txt"
    atomic_write_text(path, text, mode=0o644)
    return path
