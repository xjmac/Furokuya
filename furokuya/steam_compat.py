"""Changes which Proton Steam starts a game with, and can take that back.

It is Steam's own setting, the one under Properties > Compatibility: an entry per game in ``CompatToolMapping``
of ``config/config.vdf``. An empty name means that Steam chooses.

- Steam runs: Steam is asked over its debugging connection, when something switched that on (see ``steam_live``).
  It then counts at once, but Steam writes the file only later.
- Steam is closed: the file is changed, like Steam's other files (see ``steam_files``).

What was set before Furokuya's first change is noted, so that it can be undone. A change the user made in Steam
after that is never undone.
"""

from __future__ import annotations

import json
import logging
import time
from io import StringIO
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional

import vdf

from . import steam_guard, steam_live
from .exceptions import SteamFileError, SteamLiveError
from .file_lock import file_lock
from .proton_builds import SYSTEM_TOOL_FOLDERS, ProtonBuild, configured_tool, custom_builds, installed_builds, made_by, order, shown_name
from .safe_write import atomic_write_text
from .steam_files import edit_steam_file, lossy_file_error
from .steam_launch_options import same_vdf
from .steam_paths import is_flatpak_root

logger = logging.getLogger(__name__)

NOTES_FILE = "proton-changes.json"
_LOCK_SECONDS = 5.0


class Place(NamedTuple):
    """Where Steam keeps what belongs to the Proton of one game."""

    steam_root: Path
    app_id: str  # the one Steam knows the game by. A shortcut has its own
    library: Path
    compatdata: Path


class Tool(NamedTuple):
    name: str  # in Steam's settings
    shown: str
    made: str = ""  # the version it says it has. The folder of a build may be named "Latest"


class Setting(NamedTuple):
    tool: str  # "": Steam chooses
    undo: Optional[str]  # what was set before Furokuya changed it. None: there is nothing to undo


def tools(steam_root: Path, library_path: Optional[Path] = None) -> List[Tool]:
    """The Proton versions that are installed, the newest first."""
    builds: List[ProtonBuild] = installed_builds(library_path, steam_root)
    if not is_flatpak_root(steam_root):
        builds += [build for folder in SYSTEM_TOOL_FOLDERS for build in custom_builds(folder)]
    found: Dict[str, Tool] = {}
    for build in sorted(builds, key=order, reverse=True):
        found.setdefault(build.steam_name.lower(), Tool(build.steam_name, shown_name(build.name), made_by(build)))
    return list(found.values())


# ---------------------------------------------------------------- what Furokuya changed


def _notes_path(share_dir: Optional[Path]) -> Path:
    return steam_guard.pending_file(share_dir).with_name(NOTES_FILE)


def _notes(share_dir: Optional[Path]) -> Dict[str, Dict[str, Any]]:
    try:
        stored = json.loads(_notes_path(share_dir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("Could not read what Proton games had before: %s", exc)
        return {}
    return {
        app_id: note for app_id, note in stored.items()
        if isinstance(note, dict) and isinstance(note.get("set"), str) and isinstance(note.get("before"), str)
        and isinstance(note.get("at"), (int, float))
    } if isinstance(stored, dict) else {}


def _note(app_id: str, before: str, tool: str, share_dir: Optional[Path]) -> None:
    """Remember what was there before the first of Furokuya's changes in a row."""
    path = _notes_path(share_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(path.with_name(path.name + ".lock"), _LOCK_SECONDS) as mine:
            if not mine:
                raise OSError("another Furokuya is using it")
            notes = _notes(share_dir)
            last = notes.get(app_id)
            first = last["before"] if last is not None and last["set"] == before else before
            notes[app_id] = {"set": tool, "before": first, "at": time.time()}
            atomic_write_text(path, json.dumps(notes, indent=1), mode=0o600)
    except OSError as exc:  # the change itself is made
        logger.warning("Could not note what Proton %s had before: %s", app_id, exc)


def setting(steam_root: Path, app_id: str, share_dir: Optional[Path] = None) -> Setting:
    """What is set for this game now, and what Furokuya can go back to."""
    tool, note = configured_tool(steam_root, app_id), _notes(share_dir).get(app_id)
    if note is None:
        return Setting(tool, None)
    try:
        written = (steam_root / "config" / "config.vdf").stat().st_mtime
    except OSError:
        written = 0.0
    if written < note["at"]:
        tool = note["set"]  # the Steam that runs knows it, and has not written it down yet
    return Setting(tool, note["before"] if tool == note["set"] != note["before"] else None)


# ---------------------------------------------------------------- the change


def _under(section: Dict[str, Any], name: str, create: bool = False) -> Dict[str, Any]:
    """The part of a section with this name, whatever its case."""
    for key, value in section.items():
        if key.lower() == name.lower() and isinstance(value, dict):
            return value
    if not create:
        raise SteamFileError("Steam's config.vdf has no settings of Steam in it, so nothing was changed.")
    made: Dict[str, Any] = {}
    section[name] = made
    return made


def _changed(raw: bytes, app_id: str, tool: str) -> Optional[bytes]:
    """The file with the new setting, or None when it has it already."""
    text = raw.decode("utf-8")
    data = vdf.loads(text)
    if not same_vdf(text, _written(data)):
        raise ValueError("it would not survive")
    steam = data
    for name in ("InstallConfigStore", "Software", "Valve", "Steam"):
        steam = _under(steam, name)
    mapping = _under(steam, "CompatToolMapping", create=True)
    entry = mapping.get(app_id)
    if not tool:
        if entry is None:
            return None
        del mapping[app_id]
    else:
        names = [key for key in entry if key.lower() == "name"] if isinstance(entry, dict) else []
        if not isinstance(entry, dict):
            mapping[app_id] = {"name": tool, "config": "", "priority": "250"}  # as Steam writes it for a choice of the user
        elif names and entry[names[0]] == tool:
            return None
        else:
            entry[names[0] if names else "name"] = tool
    return _written(data).encode("utf-8")


def _written(data: Dict[str, Any]) -> str:
    buffer = StringIO()
    vdf.dump(data, buffer, pretty=True)
    return buffer.getvalue()


def write(steam_root: Path, app_id: str, tool: str, share_dir: Optional[Path] = None) -> None:
    """Change the setting while Steam is closed. Raises SteamFileError, SteamRunningError or OSError."""
    path = steam_root / "config" / "config.vdf"

    def change(raw: Optional[bytes]) -> Optional[bytes]:
        if raw is None:
            raise SteamFileError("Steam has no config.vdf yet. Start Steam once, then try again.")
        try:
            return _changed(raw, app_id, tool)
        except SteamFileError:
            raise
        except Exception as exc:  # vdf raises several types on bad input
            logger.warning("Will not change %s: %s", path, exc)
            raise lossy_file_error(path) from exc

    before = setting(steam_root, app_id, share_dir).tool
    edit_steam_file(path, change, steam_root=steam_root)
    _note(app_id, before, tool, share_dir)


def steam_takes_it() -> bool:
    """Whether the Steam that runs can be asked. ``tell_steam`` does it.

    Another way to reach a running Steam belongs behind these two: nothing else knows how it is done.
    """
    connection = steam_live.connect()
    if connection is None:
        return False
    connection.close()
    return True


_ASK = steam_live.DETAILS + """
if (typeof SteamClient.Apps.SpecifyCompatTool !== 'function') return null;
await SteamClient.Apps.SpecifyCompatTool(%(id)d, %(tool)s);
let now = null;
for (let i = 0; i < 4; i++) {
  now = await details();
  // Without a choice of the user Steam names its default there, with a lower priority than that of a choice.
  if (now && (now.strCompatToolName ?? '') === %(tool)s) return true;
  if (now && %(tool)s === '' && now.nCompatToolPriority < 250) return true;
  await new Promise((resolve) => setTimeout(resolve, 300));
}
return now ? `Steam still has "${now.strCompatToolName}", priority ${now.nCompatToolPriority}` : 'Steam says nothing about the game';
"""


def tell_steam(steam_root: Path, app_id: str, tool: str, share_dir: Optional[Path] = None) -> None:
    """Have the Steam that runs change the setting. Raises SteamLiveError when it did not say that it has it."""
    before = setting(steam_root, app_id, share_dir).tool
    connection = steam_live.connect()
    if connection is None:
        raise SteamLiveError("Steam's debugging connection is off.")
    try:
        answer = connection.run(_ASK % {"id": int(app_id), "tool": json.dumps(tool)})
    except (OSError, ValueError) as exc:
        raise SteamLiveError(f"Steam did not change the Proton version ({exc}).") from exc
    finally:
        connection.close()
    if answer is not True:
        raise SteamLiveError(f"Steam did not change the Proton version ({answer}).")
    steam_guard.drop_pending_proton(app_id, share_dir)
    _note(app_id, before, tool, share_dir)
