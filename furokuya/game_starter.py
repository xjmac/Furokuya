"""Starts a game with settings Furokuya keeps for it, such as the Japanese language.

Steam's launch options name one small script of Furokuya, ``furokuya-launch``, in front of ``%command%``. It looks up
the settings of the game in a file, so only the first change needs Steam: after that Furokuya changes its own file,
and that counts from the next start of the game, also while Steam runs.

The settings are environment variables. Proton reads ``HOST_LC_ALL`` in place of ``LC_ALL``, which Steam sets itself,
and Steam's container makes that language available to the game. Wine takes the time zone from ``TZ``.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, FrozenSet, Mapping, NamedTuple, Optional

from . import steam_guard, steam_live
from .exceptions import LunaError, ShortcutsVdfError, SteamFileError, SteamLiveError
from .launch_option_words import COMMAND_TOKEN, names_wrapper, split_words, strip_wrapper
from .safe_write import atomic_write_text
from .steam_launch_options import insert_wrapper, read_launch_options

logger = logging.getLogger(__name__)

NAME = "furokuya-launch"
JAPANESE = {"HOST_LC_ALL": "ja_JP.UTF-8", "TZ": "Asia/Tokyo"}
LANGUAGE, GRAPHICS = "language", "graphics"
# What can be turned on for a game. The second has Proton draw with WineD3D in place of DXVK.
SETS: Dict[str, Dict[str, str]] = {LANGUAGE: JAPANESE, GRAPHICS: {"PROTON_USE_WINED3D": "1"}}
_LANGUAGE = ("HOST_LC_ALL", "LC_ALL", "LANG")
_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.DOTALL)

SCRIPT = r"""#!/bin/sh
# furokuya-launch: starts a game with the settings Furokuya keeps for it. Written by Furokuya.
# Steam launch options:   "/path/to/furokuya-launch" %command%
# The settings of each game are in the folder "launch" beside "bin". Without any, this only starts the game.
if [ "$#" -eq 0 ]; then
    exit 0
fi
game="${STEAM_COMPAT_DATA_PATH%/}"
game="${game##*/}"
[ -n "$game" ] || game="$SteamAppId"
settings="${0%/*}/../launch/$game"
case "$game" in
    '' | *[!0-9]*) ;;
    *)
        if [ -f "$settings" ] && [ -r "$settings" ]; then
            while IFS= read -r line || [ -n "$line" ]; do
                case "${line%%=*}" in
                    "$line" | '' | [0-9]* | *[!A-Z0-9_]*) ;;
                    *) export "${line?}" ;;
                esac
            done < "$settings"
        fi
        ;;
esac
exec "$@"
"""


class State(NamedTuple):
    on: FrozenSet[str]  # of SETS: what Furokuya turned on
    own: FrozenSet[str]  # what the user set in the launch options
    waiting: Optional[bool]  # what the launch options get once Steam is closed: the starter, or no starter any more
    options: str  # the launch options, as Steam has them
    named: bool  # they name the starter


def path(share_dir: Optional[Path] = None) -> Path:
    return steam_guard.pending_file(share_dir).parent / "bin" / NAME


def _file(app_id: str, share_dir: Optional[Path]) -> Path:
    return steam_guard.pending_file(share_dir).parent / "launch" / str(int(app_id))


def settings(app_id: str, share_dir: Optional[Path] = None) -> Dict[str, str]:
    """What this game is started with, once its launch options name the starter."""
    try:
        lines = _file(app_id, share_dir).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("Could not read the start settings of %s: %s", app_id, exc)
        return {}
    return {match[1]: match[2] for match in map(_ASSIGNMENT.fullmatch, lines) if match}


def turned_on(app_id: str, share_dir: Optional[Path] = None) -> FrozenSet[str]:
    """What the file has for this game. It counts only while the launch options name the starter: see ``state``."""
    now = settings(app_id, share_dir)
    return frozenset(name for name, values in SETS.items() if values.items() <= now.items())


def change(app_id: str, values: Mapping[str, Optional[str]], share_dir: Optional[Path] = None) -> Dict[str, str]:
    """Set these, or take away those that are None. Returns all that are left. Raises OSError."""
    target, now = _file(app_id, share_dir), settings(app_id, share_dir)
    for name, value in values.items():
        now.pop(name, None)
        if value is not None:
            now[name] = value
    if now:
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, "".join(f"{name}={value}\n" for name, value in now.items()), mode=0o600)
    else:
        target.unlink(missing_ok=True)
    return now


def ensure(share_dir: Optional[Path] = None) -> None:
    """Make sure the starter is there before launch options name it. Raises SteamFileError."""
    target = path(share_dir)
    try:
        if not _is_current(target) or not os.access(target, os.X_OK):
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(target, SCRIPT, mode=0o755)
    except OSError as exc:
        raise SteamFileError(f"Furokuya's starter could not be written ({exc}), so nothing was changed.") from exc


def _is_current(target: Path) -> bool:
    try:
        return not target.is_symlink() and target.read_text(encoding="utf-8", errors="replace") == SCRIPT
    except FileNotFoundError:
        return False


def refresh(share_dir: Optional[Path] = None) -> None:
    """Bring a starter that an older Furokuya wrote up to date."""
    if path(share_dir).is_file():
        try:
            ensure(share_dir)
        except SteamFileError as exc:
            logger.warning("%s", exc)


# ---------------------------------------------------------------- the launch options


def set_by_user(options: str) -> Dict[str, str]:
    """The variables that the launch options themselves set for the game."""
    found: Dict[str, str] = {}
    for word in split_words(options) or []:
        if COMMAND_TOKEN in word.value:
            return found
        match = _ASSIGNMENT.fullmatch(word.value)
        if match:
            found[match[1]] = match[2]
    return {}  # without %command% it is text for the game


def state(steam_root: Path, app_id: str, is_non_steam: bool, share_dir: Optional[Path] = None) -> State:
    """Raises OSError when it cannot be read. Not for the Tk thread."""
    options = _options_of_running_steam(steam_root, app_id, is_non_steam)
    if options is None:
        try:
            options = read_launch_options(app_id, is_non_steam=is_non_steam, steam_root=steam_root)
        except (LunaError, ShortcutsVdfError) as exc:
            raise OSError(f"The launch options could not be read: {exc}") from exc
    named, waiting = names_wrapper(options, path(share_dir)), steam_guard.pending_starter(app_id, share_dir)
    own = set_by_user(options)
    by_user = {
        LANGUAGE: any(own.get(name, "").startswith("ja") for name in _LANGUAGE),
        GRAPHICS: own.get("PROTON_USE_WINED3D", "") not in ("", "0"),
    }
    return State(
        turned_on(app_id, share_dir) if (named if waiting is None else waiting) else frozenset(),
        frozenset(name for name, there in by_user.items() if there), waiting, options, named,
    )


_READ = steam_live.DETAILS + "const now = await details(); return now ? (now.%(field)s ?? '') : null;"
_WRITE = steam_live.DETAILS + """
await SteamClient.Apps.%(set)s(%(id)d, %(text)s);
for (let i = 0; i < 4; i++) {
  if (((await details())?.%(field)s ?? null) === %(text)s) return true;
  await new Promise((resolve) => setTimeout(resolve, 300));
}
return false;
"""


def _names(app_id: str, is_non_steam: bool) -> Dict[str, Any]:
    field, setter = ("strShortcutLaunchOptions", "SetShortcutLaunchOptions") if is_non_steam else (
        "strLaunchOptions", "SetAppLaunchOptions")
    return {"id": int(app_id), "field": field, "set": setter}


def _options_of_running_steam(steam_root: Path, app_id: str, is_non_steam: bool) -> Optional[str]:
    """The running Steam writes its files late, so ask it, when the debugging connection is there."""
    connection = steam_live.connect() if steam_guard.is_steam_running(steam_root=steam_root) else None
    if connection is None:
        return None
    try:
        answer = connection.run(_READ % _names(app_id, is_non_steam))
    except (OSError, ValueError) as exc:
        logger.info("Steam did not say the launch options of %s: %s", app_id, exc)
        return None
    finally:
        connection.close()
    return answer if isinstance(answer, str) else None


def tell_steam(app_id: str, enabled: bool, is_non_steam: bool, share_dir: Optional[Path] = None) -> None:
    """Have the Steam that runs put the starter in the launch options, or take it out.

    Raises SteamLiveError when it did not say that it has it.
    """
    connection = steam_live.connect()
    if connection is None:
        raise SteamLiveError("Steam's debugging connection is off.")
    names, starter = _names(app_id, is_non_steam), path(share_dir)
    try:
        now = connection.run(_READ % names)
        if not isinstance(now, str):
            raise SteamLiveError("Steam did not say the launch options of the game.")
        wanted = insert_wrapper(now, starter) if enabled else strip_wrapper(now, starter)
        if wanted != now and connection.run(_WRITE % {**names, "text": json.dumps(wanted)}) is not True:
            raise SteamLiveError("Steam did not change the launch options.")
    except (OSError, ValueError) as exc:
        raise SteamLiveError(f"Steam did not change the launch options ({exc}).") from exc
    finally:
        connection.close()
    steam_guard.drop_pending_starter(app_id, share_dir)
