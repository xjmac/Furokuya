"""Turns Steam's debugging connection on and off, which ``steam_live`` uses to change Steam while it runs.

Steam opens the connection at its start when an empty file with a certain name is in its folder. It then listens on
port 8080 of this device only (127.0.0.1, or ::1 when another program has that one), but every program on the device
can control Steam through it. So Furokuya asks first (``gui/connection_question.py``).

Decky needs the same file and makes it too. Furokuya therefore notes the file it made, with its time, and deletes only
that one. A program that makes or touches the file later gives it another time, and it then counts as theirs.
``uninstall.sh`` reads the same note.
"""

from __future__ import annotations

import logging
import socket
from pathlib import Path
from typing import Optional, Tuple

from . import config_manager, steam_live
from .safe_write import atomic_write_text

logger = logging.getLogger(__name__)

SWITCH = ".cef-enable-remote-debugging"
NOTE = "steam-connection"  # beside the settings: the time and the path of the file Furokuya made
DECKY = Path("homebrew") / "services" / "PluginLoader"

OFF = "off"
READY = "ready"  # on, and Steam is closed
RESTART = "restart"  # on, but the Steam that runs started before that
TAKEN = "taken"  # on, but Steam does not answer, and other programs hold the port at each address it could use
ON = "on"
ENDING = "ending"  # off, but the Steam that runs still has it


def _note_file() -> Path:
    return config_manager._get_config_dir() / NOTE


def _time(path: Path) -> str:
    """As ``stat -c %.9Y`` prints it."""
    seconds, rest = divmod(path.lstat().st_mtime_ns, 10**9)
    return f"{seconds}.{rest:09d}"


def is_on(steam_root: Optional[Path]) -> bool:
    """Whether Steam opens the connection at its next start."""
    return steam_root is not None and (Path(steam_root) / SWITCH).exists()


def is_ours(steam_root: Path) -> bool:
    """Whether Furokuya made the file and nothing else needs it."""
    path = Path(steam_root) / SWITCH
    try:
        noted = _note_file().read_text(encoding="utf-8").rstrip("\n")
        return noted == f"{_time(path)}\t{path}" and not (Path.home() / DECKY).exists()
    except (OSError, ValueError):
        return False


def turn_on(steam_root: Path) -> None:
    """Have Steam open the connection from its next start on. Raises OSError when the file cannot be made."""
    path = Path(steam_root) / SWITCH
    try:
        path.open("x").close()
    except FileExistsError:
        return  # on already; who made it stays as it is
    try:
        note = _note_file()
        note.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(note, f"{_time(path)}\t{path}\n", mode=0o600)
    except OSError:
        path.unlink(missing_ok=True)  # else nobody would ever delete it
        raise


def turn_off(steam_root: Path) -> bool:
    """The opposite, for the file Furokuya made. False when it is not Furokuya's. Raises OSError when it cannot be deleted."""
    if not is_ours(steam_root):
        return False
    (Path(steam_root) / SWITCH).unlink(missing_ok=True)
    _note_file().unlink(missing_ok=True)
    return True


def state(steam_root: Optional[Path], steam_runs: bool) -> str:
    """How the connection is now. Not for the Tk thread: it asks the Steam that runs."""
    on = is_on(steam_root)
    if not steam_runs:
        return READY if on else OFF
    connection = steam_live.connect()
    if connection is not None:
        connection.close()
        return ON if on else ENDING
    if not on:
        return OFF
    return RESTART if any(_is_free(address) for address in steam_live.DEBUGGERS) else TAKEN


def _is_free(address: Tuple[str, int]) -> bool:
    """Whether nothing listens there, so that Steam can. An address this device does not have is not free."""
    try:
        socket.create_connection(address, timeout=2).close()
    except ConnectionRefusedError:
        return True
    except OSError:
        pass
    return False
